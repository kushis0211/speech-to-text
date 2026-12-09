import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from .. import crud, stt
from ..database import SessionLocal
from ..schemas import ALLOWED_LANGUAGES, TranscriptionCreate

logger = logging.getLogger(__name__)

router = APIRouter(tags=["realtime"])

BYTES_PER_SECOND = stt.SAMPLE_RATE * 2  # 16 kHz mono 16-bit PCM
LOCAL_PARTIAL_INTERVAL_SECONDS = 2.0
GROQ_PARTIAL_INTERVAL_SECONDS = 4.0
WINDOW_SECONDS = 10
OVERLAP_SECONDS = 1
OVERLAP_BYTES = 16000 * 2
AUTO_DETECT_SECONDS = 5
WINDOW_BYTES = WINDOW_SECONDS * BYTES_PER_SECOND
MIN_PARTIAL_BYTES = int(1.0 * BYTES_PER_SECOND)
AUTO_DETECT_BYTES = AUTO_DETECT_SECONDS * BYTES_PER_SECOND
MAX_SESSION_SECONDS = 300
MAX_BUFFER_BYTES = MAX_SESSION_SECONDS * BYTES_PER_SECOND


async def _send_json(websocket: WebSocket, payload: dict) -> None:
    if websocket.client_state == WebSocketState.CONNECTED:
        await websocket.send_json(payload)


def _save_transcription(text: str, language: str, duration_seconds: float):
    db = SessionLocal()
    try:
        saved_lang = "hi" if language == "hinglish" else language
        if saved_lang not in ALLOWED_LANGUAGES:
            saved_lang = "auto"
        data = TranscriptionCreate(
            text=text,
            language=saved_lang[:20],
            duration_seconds=round(duration_seconds, 2),
        )
        return crud.create_transcription(db, data)
    finally:
        db.close()


async def _run_partial(
    websocket: WebSocket, pcm_window: bytes, session_state: dict
) -> None:
    loop = asyncio.get_running_loop()
    effective_lang = session_state["locked_language"] or session_state["language"]

    try:
        text, locked_code = await loop.run_in_executor(
            None, stt.transcribe_partial_pcm16, pcm_window, effective_lang
        )
        if locked_code and session_state["locked_language"] is None:
            session_state["locked_language"] = locked_code
            await _send_json(websocket, {"type": "language", "code": locked_code})
        if text:
            await _send_json(websocket, {"type": "partial", "text": text})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Partial transcription failed")


async def _finalize_session(
    websocket: WebSocket, audio_bytes: bytes, session_state: dict
) -> None:
    duration = round(len(audio_bytes) / BYTES_PER_SECOND, 2)
    loop = asyncio.get_running_loop()
    effective_lang = session_state["locked_language"] or session_state["language"]

    try:
        text, detected_lang = await loop.run_in_executor(
            None, stt.transcribe_final_pcm16, audio_bytes, effective_lang
        )
    except Exception:
        logger.exception("Final transcription failed")
        await _send_json(websocket, {"type": "error", "detail": "Transcription failed"})
        return

    if (
        session_state["language"] == "auto"
        and session_state["locked_language"] is None
        and detected_lang != "auto"
    ):
        session_state["locked_language"] = detected_lang
        await _send_json(websocket, {"type": "language", "code": detected_lang})

    if not text:
        await _send_json(
            websocket,
            {
                "type": "final",
                "id": None,
                "text": "",
                "language": detected_lang,
                "duration": duration,
            },
        )
        return

    try:
        saved = await loop.run_in_executor(
            None, _save_transcription, text, detected_lang, duration
        )
        await _send_json(
            websocket,
            {
                "type": "final",
                "id": saved.id,
                "text": saved.text,
                "language": saved.language,
                "duration": saved.duration_seconds,
            },
        )
    except Exception:
        logger.exception("Failed to save transcription")
        await _send_json(
            websocket, {"type": "error", "detail": "Failed to save transcription"}
        )


@router.websocket("/ws/transcribe")
async def websocket_transcribe(websocket: WebSocket):
    await websocket.accept()

    active = False
    session_state = {"language": "auto", "locked_language": None}
    audio_buffer = bytearray()
    started_at = 0.0
    last_partial_at = 0.0
    partial_task: asyncio.Task | None = None

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break

            if message.get("text") is not None:
                try:
                    data = json.loads(message["text"])
                except json.JSONDecodeError:
                    await _send_json(
                        websocket, {"type": "error", "detail": "Invalid JSON message"}
                    )
                    continue

                if not isinstance(data, dict):
                    await _send_json(
                        websocket, {"type": "error", "detail": "Message must be JSON object"}
                    )
                    continue

                msg_type = data.get("type")
                if msg_type == "start":
                    raw_lang = str(data.get("language", "auto")).strip().lower()
                    chosen = raw_lang if raw_lang in ALLOWED_LANGUAGES else "auto"
                    session_state = {
                        "language": chosen,
                        "locked_language": None if chosen == "auto" else chosen,
                    }
                    audio_buffer.clear()
                    started_at = time.monotonic()
                    last_partial_at = started_at
                    active = True
                    continue

                if msg_type == "stop":
                    if not active:
                        continue
                    active = False
                    if partial_task and not partial_task.done():
                        await partial_task
                    await _finalize_session(websocket, bytes(audio_buffer), session_state)
                    audio_buffer.clear()
                    continue

                await _send_json(
                    websocket, {"type": "error", "detail": f"Unknown message type: {msg_type}"}
                )
                continue

            chunk = message.get("bytes")
            if chunk is not None and active:
                remaining = MAX_BUFFER_BYTES - len(audio_buffer)
                if remaining > 0:
                    audio_buffer.extend(chunk[:remaining])

                now = time.monotonic()
                if now - started_at >= MAX_SESSION_SECONDS or len(audio_buffer) >= MAX_BUFFER_BYTES:
                    active = False
                    if partial_task and not partial_task.done():
                        await partial_task
                    await _finalize_session(websocket, bytes(audio_buffer), session_state)
                    audio_buffer.clear()
                    await _send_json(
                        websocket,
                        {"type": "error", "detail": "Maximum session length (5 min) reached"},
                    )
                    continue

                # In local auto mode, wait for ~5s of audio before running detection once.
                is_groq = stt.get_provider() == "groq"
                partial_interval = (
                    GROQ_PARTIAL_INTERVAL_SECONDS
                    if is_groq
                    else LOCAL_PARTIAL_INTERVAL_SECONDS
                )
                min_bytes = (
                    AUTO_DETECT_BYTES
                    if (not is_groq and session_state["locked_language"] is None)
                    else MIN_PARTIAL_BYTES
                )
                if (
                    now - last_partial_at >= partial_interval
                    and len(audio_buffer) >= min_bytes
                    and (partial_task is None or partial_task.done())
                ):
                    last_partial_at = now
                    start_idx = max(0, len(audio_buffer) - WINDOW_BYTES)
                    if start_idx > OVERLAP_BYTES:
                        start_idx -= OVERLAP_BYTES
                    window = bytes(audio_buffer[start_idx:])
                    partial_task = asyncio.create_task(
                        _run_partial(websocket, window, session_state)
                    )

    except WebSocketDisconnect:
        pass
    finally:
        if partial_task and not partial_task.done():
            partial_task.cancel()

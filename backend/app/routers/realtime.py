import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from .. import crud, stt
from ..database import SessionLocal
from ..schemas import TranscriptionCreate

logger = logging.getLogger(__name__)

router = APIRouter(tags=["realtime"])

BYTES_PER_SECOND = stt.SAMPLE_RATE * 2  # 16 kHz mono 16-bit PCM
PARTIAL_INTERVAL_SECONDS = 2.0
WINDOW_SECONDS = 8
WINDOW_BYTES = WINDOW_SECONDS * BYTES_PER_SECOND
MIN_PARTIAL_BYTES = int(0.5 * BYTES_PER_SECOND)
MAX_SESSION_SECONDS = 300
MAX_BUFFER_BYTES = MAX_SESSION_SECONDS * BYTES_PER_SECOND
VALID_LANGUAGES = {"auto", "hi", "en"}


async def _send_json(websocket: WebSocket, payload: dict) -> None:
    if websocket.client_state == WebSocketState.CONNECTED:
        await websocket.send_json(payload)


def _save_transcription(text: str, language: str, duration_seconds: float):
    db = SessionLocal()
    try:
        data = TranscriptionCreate(
            text=text,
            language=language[:20],
            duration_seconds=round(duration_seconds, 2),
        )
        return crud.create_transcription(db, data)
    finally:
        db.close()


async def _run_partial(
    websocket: WebSocket, pcm_window: bytes, language: str
) -> None:
    loop = asyncio.get_running_loop()
    try:
        text, _ = await loop.run_in_executor(
            None, stt.transcribe_pcm16, pcm_window, language
        )
        if text:
            await _send_json(websocket, {"type": "partial", "text": text})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Partial transcription failed")


async def _finalize_session(
    websocket: WebSocket, audio_bytes: bytes, language: str
) -> None:
    duration = round(len(audio_bytes) / BYTES_PER_SECOND, 2)
    loop = asyncio.get_running_loop()

    try:
        text, detected_lang = await loop.run_in_executor(
            None, stt.transcribe_pcm16, audio_bytes, language
        )
    except Exception:
        logger.exception("Final transcription failed")
        await _send_json(websocket, {"type": "error", "detail": "Transcription failed"})
        return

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
    language = "auto"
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
                    language = raw_lang if raw_lang in VALID_LANGUAGES else "auto"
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
                    await _finalize_session(websocket, bytes(audio_buffer), language)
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
                    await _finalize_session(websocket, bytes(audio_buffer), language)
                    audio_buffer.clear()
                    await _send_json(
                        websocket,
                        {"type": "error", "detail": "Maximum session length (5 min) reached"},
                    )
                    continue

                if (
                    now - last_partial_at >= PARTIAL_INTERVAL_SECONDS
                    and len(audio_buffer) >= MIN_PARTIAL_BYTES
                    and (partial_task is None or partial_task.done())
                ):
                    last_partial_at = now
                    window = bytes(audio_buffer[-WINDOW_BYTES:])
                    partial_task = asyncio.create_task(
                        _run_partial(websocket, window, language)
                    )

    except WebSocketDisconnect:
        pass
    finally:
        if partial_task and not partial_task.done():
            partial_task.cancel()

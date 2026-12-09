import logging
import os
import threading

import numpy as np
from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# Mixed Hindi + English prompt guides Whisper to preserve code-switched Hinglish.
HINGLISH_PROMPT = (
    "Namaste, today we are testing real-time Hindi and English speech. "
    "आज हम हिंदी और इंग्लिश में बात कर रहे हैं।"
)

_model: WhisperModel | None = None
_model_lock = threading.Lock()
_transcribe_lock = threading.Lock()


def load_model() -> WhisperModel:
    """Load and cache the faster-whisper model once per process."""
    global _model
    if _model is not None:
        return _model

    with _model_lock:
        if _model is None:
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            model_name = os.getenv("WHISPER_MODEL", "base").strip() or "base"
            logger.info("Loading Whisper model '%s' (cpu, int8)...", model_name)
            _model = WhisperModel(model_name, device="cpu", compute_type="int8")
            logger.info("Whisper model '%s' ready.", model_name)
    return _model


def pcm16_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """Convert mono 16-bit little-endian PCM bytes to float32 in [-1.0, 1.0]."""
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len <= 0:
        return np.empty(0, dtype=np.float32)
    samples = np.frombuffer(pcm_bytes[:even_len], dtype="<i2")
    return samples.astype(np.float32) / 32768.0


def transcribe_audio(audio: np.ndarray, language: str = "auto") -> tuple[str, str]:
    """Transcribe a 16 kHz float32 numpy array and return (text, detected_language)."""
    if audio.size < int(0.1 * SAMPLE_RATE):
        return "", (language if language in ("hi", "en") else "auto")

    model = load_model()
    lang_arg = language if language in ("hi", "en") else None

    # Serialize inference so concurrent sessions don't thrash a 2 vCPU host.
    with _transcribe_lock:
        segments, info = model.transcribe(
            audio,
            language=lang_arg,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=HINGLISH_PROMPT,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    detected = lang_arg or getattr(info, "language", None) or "auto"
    return text, detected


def transcribe_pcm16(pcm_bytes: bytes, language: str = "auto") -> tuple[str, str]:
    """Convert raw PCM16 bytes and transcribe them."""
    return transcribe_audio(pcm16_to_float32(pcm_bytes), language=language)

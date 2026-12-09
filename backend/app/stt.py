import logging
import os
import threading
import unicodedata

import numpy as np
from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
SILENCE_RMS_THRESHOLD = 0.008
AUTO_LOCK_MIN_PROB = 0.6
SUPPORTED_MODELS = {"base", "small", "medium", "large-v3-turbo", "large-v3"}

# Short natural sentence per language in its own script so Whisper stays in-script.
INITIAL_PROMPTS = {
    "en": "Hello, this is a clear English voice recording.",
    "hi": "नमस्ते, यह हिंदी में एक स्पष्ट आवाज की रिकॉर्डिंग है।",
    "kn": "ನಮಸ್ಕಾರ, ಇದು ಕನ್ನಡದಲ್ಲಿ ಸ್ಪಷ್ಟವಾದ ಧ್ವನಿ ಮುದ್ರಣವಾಗಿದೆ.",
    "hinglish": "Namaste, aaj hum Hindi aur English mix karke baat kar rahe hain.",
}

PHANTOM_PHRASES = (
    "thanks for watching",
    "thank you for watching",
    "subtitles by",
    "amara.org",
    "please subscribe",
    "like and subscribe",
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
            model_name = os.getenv("WHISPER_MODEL", "small").strip() or "small"
            if model_name not in SUPPORTED_MODELS:
                supported = ", ".join(sorted(SUPPORTED_MODELS))
                raise ValueError(
                    f"Unsupported WHISPER_MODEL '{model_name}'. Choose one of: {supported}"
                )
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


def audio_rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(audio * audio)))


def _is_punctuation_only(text: str) -> bool:
    return all(unicodedata.category(ch).startswith(("P", "Z", "S")) for ch in text)


def _has_triple_repeat(text: str) -> bool:
    words = text.lower().split()
    if len(words) < 3:
        return False
    for size in range(1, min(5, len(words) // 3 + 1)):
        for i in range(len(words) - size * 3 + 1):
            phrase = words[i : i + size]
            if (
                phrase
                == words[i + size : i + size * 2]
                == words[i + size * 2 : i + size * 3]
            ):
                return True
    return False


def _filter_segments(segments) -> str:
    kept = []
    for seg in segments:
        text = seg.text.strip()
        if not text or _is_punctuation_only(text) or _has_triple_repeat(text):
            continue
        no_speech = getattr(seg, "no_speech_prob", 0.0) or 0.0
        lowered = text.lower()
        if no_speech > 0.5 and any(phrase in lowered for phrase in PHANTOM_PHRASES):
            continue
        kept.append(text)
    return " ".join(kept).strip()


def _resolve_whisper_args(language: str) -> tuple[str | None, str | None]:
    """Map UI/session language choice to (whisper_language, initial_prompt)."""
    if language == "hinglish":
        return "hi", INITIAL_PROMPTS["hinglish"]
    if language in ("en", "hi", "kn"):
        return language, INITIAL_PROMPTS[language]
    return None, None


def _normalize_detected(code: str | None) -> str:
    if code in ("en", "hi", "kn"):
        return code
    # Whisper occasionally tags spoken Hindi as Urdu; keep it within supported codes.
    if code == "ur":
        return "hi"
    return "auto"


def transcribe_partial_pcm16(
    pcm_bytes: bytes, language: str = "auto"
) -> tuple[str, str | None]:
    """Fast partial pass for live preview.

    Returns (text, locked_code) where locked_code is set only when auto-detect
    reaches >= AUTO_LOCK_MIN_PROB.
    """
    audio = pcm16_to_float32(pcm_bytes)
    if audio.size < int(0.25 * SAMPLE_RATE) or audio_rms(audio) < SILENCE_RMS_THRESHOLD:
        return "", None

    model = load_model()
    lang_arg, prompt = _resolve_whisper_args(language)

    with _transcribe_lock:
        segments, info = model.transcribe(
            audio,
            language=lang_arg,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=prompt,
        )
        text = _filter_segments(segments)

    locked_code = None
    if lang_arg is None:
        prob = getattr(info, "language_probability", 0.0) or 0.0
        candidate = _normalize_detected(getattr(info, "language", None))
        if prob >= AUTO_LOCK_MIN_PROB and candidate != "auto":
            locked_code = candidate

    return text, locked_code


def transcribe_final_pcm16(pcm_bytes: bytes, language: str = "auto") -> tuple[str, str]:
    """High-accuracy final pass on the full recording."""
    audio = pcm16_to_float32(pcm_bytes)
    lang_arg, prompt = _resolve_whisper_args(language)
    if audio.size < int(0.15 * SAMPLE_RATE) or audio_rms(audio) < SILENCE_RMS_THRESHOLD:
        return "", (lang_arg or "auto")

    model = load_model()
    with _transcribe_lock:
        segments, info = model.transcribe(
            audio,
            language=lang_arg,
            beam_size=5,
            best_of=5,
            temperature=(0.0, 0.2, 0.4),
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 300},
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
            initial_prompt=prompt,
        )
        text = _filter_segments(segments)

    resolved_lang = lang_arg or _normalize_detected(getattr(info, "language", None))
    return text, resolved_lang

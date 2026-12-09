import io
import logging
import os
import threading
import time
import unicodedata
import wave

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
SILENCE_RMS_THRESHOLD = 0.008
AUTO_LOCK_MIN_PROB = 0.6
SUPPORTED_PROVIDERS = {"local", "groq"}
SUPPORTED_MODELS = {"base", "small", "medium", "large-v3-turbo", "large-v3"}
GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"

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

_model = None
_model_lock = threading.Lock()
_transcribe_lock = threading.Lock()


def get_provider() -> str:
    provider = os.getenv("STT_PROVIDER", "local").strip().lower() or "local"
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported STT_PROVIDER '{provider}'. Choose 'local' or 'groq'."
        )
    return provider


def load_model():
    """Initialize STT provider once at startup.

    In 'local' mode this imports and caches faster-whisper.
    In 'groq' mode it validates GROQ_API_KEY without importing faster-whisper.
    """
    provider = get_provider()
    if provider == "groq":
        if not os.getenv("GROQ_API_KEY", "").strip():
            raise RuntimeError("GROQ_API_KEY must be set when STT_PROVIDER=groq")
        groq_model = os.getenv("GROQ_MODEL", "whisper-large-v3-turbo").strip()
        logger.info("STT provider 'groq' ready (model=%s).", groq_model or "whisper-large-v3-turbo")
        return None

    global _model
    if _model is not None:
        return _model

    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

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


def pcm16_to_wav_bytes(pcm_bytes: bytes) -> bytes:
    """Wrap raw 16 kHz mono PCM16 bytes in an in-memory WAV container."""
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes[:even_len])
    return buf.getvalue()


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


def filter_transcript_text(text: str, no_speech_prob: float = 0.0) -> str:
    """Drop blank, punctuation-only, triple-repeated, or phantom outputs."""
    cleaned = text.strip()
    if not cleaned or _is_punctuation_only(cleaned) or _has_triple_repeat(cleaned):
        return ""
    lowered = cleaned.lower()
    if no_speech_prob > 0.5 and any(phrase in lowered for phrase in PHANTOM_PHRASES):
        return ""
    if lowered.rstrip(".!?, ") in PHANTOM_PHRASES:
        return ""
    return cleaned


def _filter_segments(segments) -> str:
    kept = []
    for seg in segments:
        no_speech = getattr(seg, "no_speech_prob", 0.0) or 0.0
        cleaned = filter_transcript_text(seg.text, no_speech_prob=no_speech)
        if cleaned:
            kept.append(cleaned)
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


def _transcribe_groq(
    pcm_bytes: bytes, language: str, *, is_final: bool
) -> str:
    import httpx

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set")
    model_name = os.getenv("GROQ_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo"

    lang_arg, prompt = _resolve_whisper_args(language)
    wav_bytes = pcm16_to_wav_bytes(pcm_bytes)

    form_data = {
        "model": model_name,
        "response_format": "json",
        "temperature": "0",
    }
    if lang_arg:
        form_data["language"] = lang_arg
    if prompt:
        form_data["prompt"] = prompt

    timeout = httpx.Timeout(30.0 if is_final else 15.0, connect=5.0)
    headers = {"Authorization": f"Bearer {api_key}"}

    attempts = 2 if is_final else 1
    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    GROQ_TRANSCRIPTION_URL,
                    headers=headers,
                    data=form_data,
                    files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                )
            if resp.status_code == 429:
                logger.warning("Groq rate limit (429) on %s pass", "final" if is_final else "partial")
                if is_final and attempt + 1 < attempts:
                    time.sleep(1.5)
                    continue
                if not is_final:
                    return ""
                resp.raise_for_status()
            resp.raise_for_status()
            payload = resp.json()
            return filter_transcript_text(payload.get("text", ""))
        except httpx.HTTPError as exc:
            if not is_final:
                logger.warning("Groq partial request skipped: %s", exc)
                return ""
            if attempt + 1 < attempts:
                time.sleep(1.0)
                continue
            raise

    return ""


def transcribe_partial_pcm16(
    pcm_bytes: bytes, language: str = "auto"
) -> tuple[str, str | None]:
    """Fast partial pass for live preview.

    Returns (text, locked_code) where locked_code is set only when local
    auto-detect reaches >= AUTO_LOCK_MIN_PROB.
    """
    audio = pcm16_to_float32(pcm_bytes)
    if audio.size < int(0.25 * SAMPLE_RATE) or audio_rms(audio) < SILENCE_RMS_THRESHOLD:
        return "", None

    if get_provider() == "groq":
        return _transcribe_groq(pcm_bytes, language, is_final=False), None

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

    if get_provider() == "groq":
        text = _transcribe_groq(pcm_bytes, language, is_final=True)
        return text, (lang_arg or "auto")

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

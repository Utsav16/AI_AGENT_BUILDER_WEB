"""Private voice input: speech to text on this computer with a local Whisper model (faster-whisper).

    pip install "webpilot[voice]"     # faster-whisper; the first use downloads the model (~75 MB for tiny.en)

The Deck records your voice in the browser as 16 kHz PCM and hands the WAV to Python, which
transcribes it here (no audio decoder needed). Nothing is sent anywhere. Set WEBPILOT_WHISPER to choose the model
(tiny.en, base.en, small.en, …); tiny.en is fast enough on a laptop CPU for short commands.
"""

from __future__ import annotations

import os
from typing import Any

_MODEL: Any = None


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def model_name() -> str:
    return os.environ.get("WEBPILOT_WHISPER", "tiny.en")


def wav_samples(data: bytes):
    """A PCM WAV file -> mono float32 samples at 16 kHz (what Whisper expects), with no audio decoder."""
    import io
    import wave

    import numpy as np

    with wave.open(io.BytesIO(data), "rb") as w:
        rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("expected 16-bit PCM audio")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and len(x):
        n = int(round(len(x) * 16000 / rate))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


def transcribe(audio: bytes) -> str:
    """16-bit PCM WAV bytes (the Deck records them in the browser) -> text."""
    global _MODEL
    from faster_whisper import WhisperModel

    if _MODEL is None:
        _MODEL = WhisperModel(model_name(), device="cpu", compute_type="int8")
    segments, _info = _MODEL.transcribe(wav_samples(audio), beam_size=1, vad_filter=True, language="en")
    return " ".join(s.text.strip() for s in segments).strip()

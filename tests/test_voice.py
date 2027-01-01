"""Private voice input: WAV parsing everywhere; real transcription where faster-whisper and a voice exist."""

import io
import subprocess
import sys
import wave

import pytest

np = pytest.importorskip("numpy")  # comes with the optional voice extra (faster-whisper)

from webpilot.voice import available, wav_samples  # noqa: E402


def _wav(samples: np.ndarray, rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def test_wav_samples_resamples_to_16k_mono():
    t = np.linspace(0, 1, 22050, endpoint=False)
    x = wav_samples(_wav(np.sin(2 * np.pi * 440 * t), 22050))
    assert x.dtype == np.float32 and abs(len(x) - 16000) <= 1 and 0.9 < x.max() <= 1.0
    stereo = np.stack([np.ones(800) * 0.5, np.zeros(800)], axis=1).reshape(-1)
    assert np.allclose(wav_samples(_wav(stereo, 16000, channels=2)), 0.25, atol=1e-3)


@pytest.mark.skipif(sys.platform != "win32" or not available(), reason="needs Windows speech and faster-whisper")
def test_local_transcription_of_a_spoken_command(tmp_path):
    from webpilot.deck.router import route
    from webpilot.voice import transcribe

    out = tmp_path / "cmd.wav"
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.SetOutputToWaveFile('{out}'); $s.Speak('Is the Laptop Stand cheaper on DemoShop or MarketPlace?'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, timeout=120)
    text = transcribe(out.read_bytes())
    assert "laptop stand" in text.lower() and "cheaper" in text.lower()
    assert route(text).kind == "compare"  # the spoken request routes like the typed one

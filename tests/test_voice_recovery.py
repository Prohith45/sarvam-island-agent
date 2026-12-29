import subprocess
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest

from core import sarvam_voice as voice


@pytest.mark.parametrize("volume", ["Volume: 0.45", "Volume: 1.00 [MUTED]"])
def test_startup_normalizes_mic(monkeypatch, volume):
    commands = []
    monkeypatch.setattr(voice.subprocess, "check_output", lambda *_a, **_k: volume)
    monkeypatch.setattr(voice.subprocess, "run", lambda args, **_kw: commands.append(args))
    voice.prepare_microphone()
    assert commands == [
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SOURCE@", "0.90"],
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"],
    ]


def test_startup_with_missing_wpctl(monkeypatch):
    def missing(*_a, **_kw):
        raise FileNotFoundError
    monkeypatch.setattr(subprocess, "check_output", missing)
    voice.prepare_microphone()


def test_manual_stop_in_silence_does_not_write_audio(monkeypatch, tmp_path):
    from contextlib import nullcontext

    mic = SimpleNamespace(read=lambda count: (np.zeros((count, 1), dtype="int16"), False))
    monkeypatch.setattr(voice.sd, "InputStream", lambda **_kw: nullcontext(mic))
    stop = Event()
    stop.set()
    output = tmp_path / "silent.wav"
    with pytest.raises(voice.EmptyTranscriptError, match="Didn't catch that"):
        voice.record_until_silence(str(output), stop_event=stop)
    assert not output.exists()


def test_saaras_whitespace_is_an_empty_transcript(monkeypatch, tmp_path):
    result = SimpleNamespace(transcript="  \n")
    client = SimpleNamespace(speech_to_text=SimpleNamespace(transcribe=lambda **_kw: result))
    monkeypatch.setattr(voice, "get_sarvam_client", lambda: client)
    path = tmp_path / "clip.wav"
    path.write_bytes(b"fixture PCM container")
    with pytest.raises(voice.EmptyTranscriptError):
        voice.transcribe_audio(str(path))

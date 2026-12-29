"""Microphone capture and the three Sarvam APIs used by the voice loop."""

from collections.abc import Callable
from functools import cache
import os
import re
import subprocess
from pathlib import Path
from threading import Event

import numpy as np
import sounddevice as sd
import soundfile as sf
from dotenv import dotenv_values
from sarvamai import SarvamAI
from sarvamai.play import save


ENV_PATH = Path(__file__).resolve().parents[1] / ".env"


class EmptyTranscriptError(RuntimeError):
    """Saaras completed the request but returned no text."""


def prepare_microphone() -> None:
    """Bring a quiet or muted PipeWire source to the demo recording level."""
    source = "@DEFAULT_AUDIO_SOURCE@"
    try:
        volume = subprocess.check_output(
            ["wpctl", "get-volume", source], text=True, stderr=subprocess.DEVNULL, timeout=2,
        )
        level = re.search(r"Volume:\s+([0-9]+(?:\.[0-9]+)?)", volume)
        if not level or (float(level[1]) >= 0.80 and "[MUTED]" not in volume):
            return
        for args in (("set-volume", source, "0.90"), ("set-mute", source, "0")):
            subprocess.run(["wpctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=2, check=True)
    except (OSError, subprocess.SubprocessError):
        pass


@cache
def get_sarvam_client() -> SarvamAI:
    api_key = (os.environ.get("SARVAM_API_KEY") or dotenv_values(ENV_PATH).get("SARVAM_API_KEY") or "").strip()
    if api_key in {"", "your_key_here"}:
        raise RuntimeError("Set SARVAM_API_KEY in the project's .env file.")
    # The SDK reads its constructor's environment default when it is imported.
    return SarvamAI(api_subscription_key=api_key, timeout=12.0)


def record_until_silence(
    out_wav: str, sample_rate: int = 16000, max_seconds: int = 7,
    *, on_rms: Callable[[float], None] | None = None,
    stop_event: Event | None = None,
) -> str:
    """Capture up to seven seconds of mono PCM, including audio before a manual stop."""
    if sample_rate <= 0 or max_seconds <= 0:
        raise ValueError("Sample rate and recording duration must be positive.")

    block_frames = max(1, sample_rate // 100)
    frames_remaining = min(max_seconds, 7) * sample_rate
    room_frames = min(frames_remaining, max(1, round(0.25 * sample_rate)))
    silence_frames = max(1, round(0.75 * sample_rate))
    fixed_floor = 250  # On the signed 16-bit PCM scale.
    threshold = fixed_floor
    room_levels = []
    peak_rms = 0.0
    quiet_frames = 0
    heard_speech = False
    chunks = []

    with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=block_frames) as mic:
        while frames_remaining:
            # A toggle during mic startup still produces a valid, nonempty WAV.
            if chunks and stop_event is not None and stop_event.is_set():
                break
            frame_count = min(block_frames, frames_remaining, room_frames or block_frames)
            chunk, overflowed = mic.read(frame_count)
            if overflowed:
                raise RuntimeError("The microphone dropped samples. Try recording again.")
            chunks.append(chunk)
            frames_remaining -= frame_count

            # Convert before squaring to avoid overflow in the PCM samples.
            rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float32))))
            peak_rms = max(peak_rms, rms)
            if on_rms is not None:
                on_rms(rms / 32768)
            if room_frames:
                room_levels.append((rms, frame_count))
                room_frames -= frame_count
                if room_frames:
                    continue
                # A low percentile resists speech that begins during calibration.
                noise_floor = float(np.percentile([level for level, _ in room_levels], 20))
                threshold = max(fixed_floor, noise_floor * 2.2)
                levels = room_levels
            else:
                levels = [(rms, frame_count)]
            for level, count in levels:
                if level > threshold:
                    heard_speech = True
                    quiet_frames = 0
                elif heard_speech:
                    quiet_frames += count
            if quiet_frames >= silence_frames:
                break

    # A manually cut recording can end inside calibration. Keep audible clips
    # from that window, while rejecting silence before sending any audio.
    early_manual_speech = room_frames and stop_event is not None and stop_event.is_set() and peak_rms > fixed_floor
    if not heard_speech and not early_manual_speech:
        raise EmptyTranscriptError("Didn't catch that")

    sf.write(out_wav, np.concatenate(chunks), sample_rate, format="WAV", subtype="PCM_16")
    return out_wav


def transcribe_audio(wav_path: str, *, language_code: str | None = None) -> tuple[str, str]:
    client = get_sarvam_client()
    language_options = {"language_code": language_code} if language_code else {}
    with open(wav_path, "rb") as audio_file:
        result = client.speech_to_text.transcribe(
            file=audio_file,
            model="saaras:v4",
            mode="codemix",
            **language_options,
        )
    transcript = (result.transcript or "").strip()
    if not transcript:
        raise EmptyTranscriptError("Saaras returned an empty transcript. Try a clearer recording.")
    return transcript, result.language_code or "unknown"


def chat_reply(prompt: str) -> str:
    client = get_sarvam_client()
    response = client.chat.completions(
        model="sarvam-105b",
        messages=[
            {
                "role": "system",
                "content": (
                    "Answer in at most two short plain-text sentences without Markdown. "
                    "Use the same language or mix of languages as the user unless asked otherwise."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        reasoning_effort=None,
    )
    content = response.choices[0].message.content if response.choices else None
    if not content or not content.strip():
        raise RuntimeError("Sarvam 105B returned no reply. Try a short question.")
    return content.strip()


def speak_text(
    text: str, language_code: str = "en-IN", out_wav: str = "reply.wav",
    *, on_playback: Callable[[], None] | None = None, cancel: Event | None = None,
) -> str:
    if cancel is not None and cancel.is_set():
        raise InterruptedError
    client = get_sarvam_client()
    response = client.text_to_speech.convert(
        text=text,
        language_code=language_code,
        model="bulbul:v4-flash",
        speaker="shubh_enhi_ads",
        output_audio_codec="wav",
    )
    if cancel is not None and cancel.is_set():
        raise InterruptedError
    if not response.audios:
        raise RuntimeError("Bulbul returned no audio. Try sending a short reply.")
    save(response, out_wav)
    samples, sample_rate = sf.read(out_wav, dtype="float32")
    if on_playback is not None:
        on_playback()
    if cancel is None:
        sd.play(samples, sample_rate, blocking=True)
    else:
        samples = samples.reshape(len(samples), -1)
        frames = max(1, sample_rate // 50)
        with sd.OutputStream(
            samplerate=sample_rate, channels=samples.shape[1], dtype="float32",
            blocksize=frames, latency="low",
        ) as speaker:
            for start in range(0, len(samples), frames):
                if cancel.is_set():
                    speaker.abort()
                    raise InterruptedError
                speaker.write(samples[start:start + frames])
    return out_wav

"""Microphone capture and the three Sarvam APIs used by the voice loop."""

from functools import cache
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf
from dotenv import dotenv_values
from sarvamai import SarvamAI
from sarvamai.play import save


ENV_PATH = Path(__file__).resolve().parents[1] / ".env"


class EmptyTranscriptError(RuntimeError):
    """Saaras completed the request but returned no text."""


@cache
def get_sarvam_client() -> SarvamAI:
    api_key = (dotenv_values(ENV_PATH).get("SARVAM_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Set SARVAM_API_KEY in the project's .env file.")
    # The SDK reads its constructor's environment default when it is imported.
    return SarvamAI(api_subscription_key=api_key)


def record_until_silence(
    out_wav: str, sample_rate: int = 16000, max_seconds: int = 25
) -> str:
    """Capture mono PCM and stop after 1.5 seconds of quiet following speech."""
    if sample_rate <= 0 or max_seconds <= 0:
        raise ValueError("Sample rate and recording duration must be positive.")

    block_frames = max(1, sample_rate // 20)
    max_frames = min(max_seconds, 25) * sample_rate
    silence_frames = int(1.5 * sample_rate)
    speech_rms_threshold = 250  # On the signed 16-bit PCM scale.
    frames_remaining = max_frames
    quiet_frames = 0
    heard_speech = False
    chunks = []

    with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16") as mic:
        while frames_remaining:
            frame_count = min(block_frames, frames_remaining)
            chunk, overflowed = mic.read(frame_count)
            if overflowed:
                raise RuntimeError("The microphone dropped samples. Try recording again.")
            chunks.append(chunk)
            frames_remaining -= frame_count

            # Convert before squaring to avoid overflow in the PCM samples.
            rms = np.sqrt(np.mean(np.square(chunk, dtype=np.float32)))
            if rms >= speech_rms_threshold:
                heard_speech = True
                quiet_frames = 0
            elif heard_speech:
                quiet_frames += frame_count
                if quiet_frames >= silence_frames:
                    break

    if not heard_speech:
        raise RuntimeError("No speech detected. Check your default microphone and speak closer to it.")

    sf.write(out_wav, np.concatenate(chunks), sample_rate, format="WAV", subtype="PCM_16")
    return out_wav


def transcribe_audio(wav_path: str) -> tuple[str, str]:
    client = get_sarvam_client()
    with open(wav_path, "rb") as audio_file:
        result = client.speech_to_text.transcribe(
            file=audio_file,
            model="saaras:v4",
            mode="codemix",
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


def speak_text(text: str, language_code: str = "en-IN", out_wav: str = "reply.wav") -> str:
    client = get_sarvam_client()
    response = client.text_to_speech.convert(
        text=text,
        language_code=language_code,
        model="bulbul:v4-flash",
        speaker="shubh_enhi_ads",
        output_audio_codec="wav",
    )
    if not response.audios:
        raise RuntimeError("Bulbul returned no audio. Try sending a short reply.")
    save(response, out_wav)
    samples, sample_rate = sf.read(out_wav, dtype="float32")
    sd.play(samples, sample_rate, blocking=True)
    return out_wav

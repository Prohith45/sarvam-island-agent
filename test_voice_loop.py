"""Run one live Sarvam voice turn on the default microphone and speakers."""

import sys

from httpx import RequestError
from sarvamai.core.api_error import ApiError
from sounddevice import PortAudioError

from core.sarvam_voice import (
    chat_reply,
    get_sarvam_client,
    record_until_silence,
    speak_text,
    transcribe_audio,
)


BULBUL_LANGUAGES = {
    "bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN",
    "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN",
}


def api_error_hint(status: int | None) -> str:
    if status in (401, 403):
        return "Check the key in .env and confirm it has access to this model."
    if status in (400, 404, 413, 415, 422):
        return "Check the model ID and request settings. For Saaras, use a short PCM WAV."
    if status == 402:
        return "Check the project's remaining Sarvam credits."
    if status == 429:
        return "Check your credits and rate limits, then retry in a moment."
    if status is not None and status >= 500:
        return "Sarvam is temporarily unavailable. Retry in a moment."
    return "Check the Sarvam project dashboard and retry."


def main() -> int:
    stage = "Sarvam configuration"
    try:
        get_sarvam_client()

        stage = "Microphone"
        print("Listening now. Ask a short question, then pause.", flush=True)
        wav_path = record_until_silence("input.wav", max_seconds=9)

        stage = "Saaras v4"
        print("Transcribing with Saaras v4 (codemix)…", flush=True)
        transcript, detected_language = transcribe_audio(wav_path)
        print("Saaras v4 returned a transcript.", flush=True)

        stage = "Sarvam 105B"
        language = detected_language
        prompt = transcript
        if language not in BULBUL_LANGUAGES:
            language = "en-IN"
            prompt = f"Answer this question in English:\n{transcript}"
        reply = chat_reply(prompt)
        print("Sarvam 105B returned a reply.", flush=True)

        stage = "Bulbul v4 Flash playback"
        print(f"Synthesizing and playing the reply with Bulbul v4 Flash ({language})…", flush=True)
        speak_text(reply, language)
        print("Voice loop complete. Saved input.wav and reply.wav.")
    except ApiError as error:
        status = f" (HTTP {error.status_code})" if error.status_code is not None else ""
        print(f"{stage}{status} failed. {api_error_hint(error.status_code)}", file=sys.stderr)
    except RequestError:
        print(f"{stage} could not reach Sarvam. Check your connection and retry.", file=sys.stderr)
    except PortAudioError:
        print(f"{stage} failed. Check your default input and output devices.", file=sys.stderr)
    except OSError:
        print(f"{stage} could not read or write a local file. Check permissions and disk space.", file=sys.stderr)
    except RuntimeError as error:
        print(f"{stage}: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Voice loop cancelled.", file=sys.stderr)
        return 130
    else:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

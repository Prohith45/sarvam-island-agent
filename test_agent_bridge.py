"""Live Sarvam and Tier 1 integration checks on an Ubuntu desktop."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch

import soundfile as sf
from dotenv import dotenv_values

from core import agent_bridge
from core.sarvam_voice import (
    ENV_PATH, EmptyTranscriptError, record_until_silence, speak_text, transcribe_audio,
)
from skills import fast_actions


class AgentBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.calls = self.directory / "calls"
        self.wav = self.directory / "reply.wav"
        self.enterContext(patch.dict(os.environ, {
            "PATH": f"{self.directory}{os.pathsep}{os.environ['PATH']}",
        }))
        self.speak = self.enterContext(
            patch.object(agent_bridge, "speak_text", side_effect=self._play_reply)
        )

    def _play_reply(self, text: str, language_code: str) -> str:
        return speak_text(text, language_code, out_wav=str(self.wav))

    def _record_launch(self, executable: str, target: str | None = None) -> None:
        script = self.directory / executable
        log = shlex.quote(str(self.calls))
        source = f'#!/bin/sh\nprintf "%s %s\\n" {executable} "$*" >> {log}\n'
        if target:
            source += f'exec {shlex.quote(target)} "$@"\n'
        script.write_text(source)
        script.chmod(0o700)

    def _assert_spoken(self, reply: str, max_sentences: int) -> None:
        self.assertTrue(reply)
        self.assertNotRegex(reply, r"[\u0900-\u097f\u0c00-\u0c7f]")
        self.assertNotRegex(reply, r"[*`#_•]")
        self.assertLessEqual(len(re.split(r"(?<=[.!?।॥])\s+", reply)), max_sentences)
        self.speak.assert_called_once_with(reply, "en-IN")
        self.assertGreater(sf.info(self.wav).duration, 0)

    def test_a_youtube(self) -> None:
        # Observe the exact xdg-open dispatch without streaming third-party media.
        self._record_launch("xdg-open")
        result = agent_bridge.handle_user_command("Go to YouTube and play today's best Telugu songs")
        self.assertEqual(result["tool_used"], "play_youtube")
        self.assertTrue(self.calls.exists(), result["reply"])
        dispatch = self.calls.read_text().strip()
        self.assertRegex(dispatch, r"^xdg-open https://www\.youtube\.com/watch\?v=[\w-]{11}$")
        self._assert_spoken(result["reply"], max_sentences=2)
        print(f"A | {dispatch} (captured launch) | Bulbul: {result['reply']}", flush=True)

    def test_b_gpu_and_disk(self) -> None:
        for executable in ("nvidia-smi", "df"):
            target = shutil.which(executable)
            self.assertIsNotNone(target, f"{executable} is required for this live check")
            self._record_launch(executable, target)
        result = agent_bridge.handle_user_command("Check my GPU status and disk space")
        self.assertEqual(result["tool_used"], "run_safe_command")
        self.assertTrue(self.calls.exists(), result["reply"])
        commands = [line.rstrip() for line in self.calls.read_text().splitlines()]
        self.assertCountEqual(commands, ["nvidia-smi", "df -h"])
        self._assert_spoken(result["reply"], max_sentences=1)
        print(f"B | {', '.join(commands)} | Bulbul: {result['reply']}", flush=True)

    def test_c_app_alias(self) -> None:
        aliases = {
            "Chrome": "google-chrome", " Google  Chrome ": "google-chrome",
            "browser": "google-chrome", "VS Code": "code", "vscode": "code",
            "files": "nautilus", "file manager": "nautilus",
            "terminal": "gnome-terminal", "notes": "gnome-text-editor",
            "text editor": "gnome-text-editor", "editor": "gnome-text-editor",
            "firefox": "firefox", "Spotify": "spotify",
        }
        for name, executable in aliases.items():
            with self.subTest(app=name), patch.object(fast_actions.subprocess, "Popen") as launch:
                self.assertEqual(fast_actions.open_app(name), f"Launched {executable}")
                self.assertEqual(launch.call_args.args, ([executable],))
                self.assertTrue(launch.call_args.kwargs["start_new_session"])

    def test_d_open_url(self) -> None:
        self._record_launch("xdg-open")
        self.assertEqual(fast_actions.open_url("https://chatgpt.com"), "Opened https://chatgpt.com")
        self.assertEqual(self.calls.read_text().strip(), "xdg-open https://chatgpt.com")
        self.assertEqual(
            agent_bridge._spoken_reply("I opened https://chatgpt.com in your browser."),
            "I opened chatgpt.com in your browser.",
        )
        for url in ("file:///tmp/test", "javascript:alert(1)", "chatgpt.com"):
            with self.subTest(url=url), self.assertRaises(fast_actions.ActionError):
                fast_actions.open_url(url)

    def test_e_chatgpt_app_alias(self) -> None:
        for name in ("ChatGPT", "chat gpt"):
            with self.subTest(app=name), patch.object(fast_actions, "open_url") as launch:
                launch.return_value = "Opened https://chatgpt.com"
                self.assertEqual(fast_actions.open_app(name), "Opened https://chatgpt.com")
                launch.assert_called_once_with("https://chatgpt.com")

    def test_f_spoken_diagnostic_omits_mount_path(self) -> None:
        self.assertEqual(
            agent_bridge._spoken_reply(
                "The GPU is available. The main disk (/dev/nvme0n1p2) has 241 gigabytes free.",
                single_sentence=True,
            ),
            "The GPU is available, and the main disk has 241 gigabytes free.",
        )


@contextmanager
def _measure(timings: dict[str, float], stage: str):
    start = perf_counter()
    try:
        yield
    finally:
        timings[stage] = perf_counter() - start


def _voice_check() -> int:
    timings = {}
    try:
        with TemporaryDirectory() as directory:
            print("Listening now. Ask a short question, then pause.", flush=True)
            with _measure(timings, "record_s"):
                audio = record_until_silence(str(Path(directory) / "input.wav"), max_seconds=9)
            with _measure(timings, "stt_s"):
                transcript, language = transcribe_audio(audio)
            key = os.environ.get("SARVAM_API_KEY") or dotenv_values(ENV_PATH).get("SARVAM_API_KEY")
            display = transcript.replace(key.strip(), "[redacted]") if key and key.strip() else transcript
            print(f"Saaras transcript ({language}): {display}", flush=True)
            with _measure(timings, "agent_s"):
                result = agent_bridge.handle_user_command(transcript, language, speak=False)
            print(f"Tool used: {result['tool_used'] or 'none'}")
            print(f"Bulbul: {result['reply']}", flush=True)
            tts_language = language if language in agent_bridge.BULBUL_LANGUAGES else "en-IN"
            with _measure(timings, "tts_s"):
                speak_text(result["reply"], tts_language)
    except EmptyTranscriptError as error:
        print(str(error), file=sys.stderr)
        return 1
    finally:
        stages = ("record_s", "stt_s", "agent_s", "tts_s")
        print(" ".join(
            f"{stage}={timings[stage]:.2f}" if stage in timings else f"{stage}=n/a"
            for stage in stages
        ), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", action="store_true", help="Run one live microphone turn.")
    args = parser.parse_args()
    if args.voice:
        return _voice_check()
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(AgentBridgeTests)
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

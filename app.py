"""Run the Sarvam Dynamic Island on the Ubuntu desktop."""

import argparse
import json
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Event, Thread
from time import monotonic
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from PyQt6.QtCore import QCoreApplication, QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication
from sarvamai.core.api_error import ApiError
from dotenv import dotenv_values
import httpx

from core import agent_bridge, sarvam_voice
from core.wake_word import WakeWordListener
from ui.desktop_hotkey import install_hotkey, install_stop_hotkey
from ui.dynamic_island import DynamicIsland, LANGUAGES
from ui.island_widgets import IslandWorker


ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".openclaw"
SOCKET = f"sarvam-island-{os.getuid()}"
log = logging.getLogger("sarvam-island")
ACTION_LABELS = {
    "desktop_script": "Running a local shortcut",
    "find_file": "Finding a file",
    "take_note": "Saving a note",
    "read_notes": "Reading notes",
    "add_deadline": "Saving a deadline",
    "list_deadlines": "Checking deadlines",
    "finish_deadline": "Completing a deadline",
    "set_timer": "Starting a timer",
    "focus_session": "Starting a focus session",
    "run_routine": "Running a routine",
    "draft_email": "Opening a Gmail draft",
    "media_control": "Controlling media",
    "youtube_control": "Controlling YouTube",
    "gmail_navigate": "Opening Gmail section",
    "whatsapp_message": "Preparing WhatsApp message",
    "browser_click_text": "Clicking browser control",
    "play_youtube": "Opening a YouTube video",
    "open_app": "Launching an app",
    "open_url": "Opening a website",
    "run_safe_command": "Checking the system",
    "desktop_observe": "Observing the desktop",
    "desktop_act": "Interacting with the window",
    "overlay_annotate": "Highlighting the desktop",
    "session_status": "Checking the desktop session",
    "session_resume": "Checking desktop control",
    "session_stop": "Stopping desktop control",
}


class GatewayStartup(QThread):
    available = pyqtSignal(bool, str)

    def __init__(self):
        super().__init__()
        self.process = None

    def run(self) -> None:
        try:
            sarvam_voice.prepare_microphone()
            if self.isInterruptionRequested():
                return
            config = STATE / "openclaw.json"
            port = 18827
            if config.is_file():
                port = json.loads(config.read_text()).get("gateway", {}).get("port", port)
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    log.info("Reusing the existing OpenClaw gateway.")
            except ConnectionRefusedError:
                STATE.mkdir(mode=0o700, exist_ok=True)
                with (STATE / "island-gateway.log").open("ab") as output:
                    self.process = subprocess.Popen(
                        ["bash", "openclaw/setup.sh", "--gateway"], cwd=ROOT,
                        stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                        start_new_session=True,
                    )
                log.info("Starting the project OpenClaw gateway.")

            opener = build_opener(ProxyHandler({}))
            deadline = monotonic() + 55
            while not self.isInterruptionRequested() and monotonic() < deadline:
                if self.process is not None and self.process.poll() is not None:
                    raise RuntimeError("Gateway startup failed. See .openclaw/island-gateway.log.")
                try:
                    with opener.open(f"http://127.0.0.1:{port}/readyz", timeout=0.8) as response:
                        if json.load(response).get("ready"):
                            self.available.emit(True, "")
                            return
                except (OSError, ValueError):
                    pass
                self.msleep(200)
            if not self.isInterruptionRequested():
                raise RuntimeError("Timed out waiting for the OpenClaw gateway.")
        except (OSError, RuntimeError, ValueError) as error:
            self.available.emit(False, str(error))

    def stop_owned_gateway(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
            self.process.wait(timeout=10)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()


class VoiceTurn(QThread):
    stage = pyqtSignal(str, str, str)
    level = pyqtSignal(float)
    detected = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, language: str, text: str | None, wake: WakeWordListener | None):
        super().__init__()
        self.language, self.text, self.wake = language, text, wake
        self.cancel = Event()
        self.recording_stop = Event()
        self.agent_running = Event()
        self.used_deskdive = Event()
        self.session_key = f"agent:main:voice-{uuid4().hex}"

    def _check_stop(self) -> None:
        if self.cancel.is_set():
            raise InterruptedError

    def _level(self, rms: float) -> None:
        self._check_stop()
        self.level.emit(rms)

    def run(self) -> None:
        try:
            if self.wake is not None and not self.wake.wait_for_mic():
                raise RuntimeError("The wake-word listener still has the microphone.")
            self._check_stop()
            with TemporaryDirectory(prefix="sarvam-turn-") as directory:
                selected = None if self.language == "auto" else self.language
                if self.text is None:
                    audio = sarvam_voice.record_until_silence(
                        str(Path(directory) / "input.wav"), on_rms=self._level,
                        stop_event=self.recording_stop,
                    )
                    self._check_stop()
                    self.stage.emit("THINKING", "Saaras v4 transcribing", "")
                    transcript, detected = sarvam_voice.transcribe_audio(audio, language_code=selected)
                    self.detected.emit(detected)
                else:
                    transcript, detected = self.text, "en-IN"
                key = (os.environ.get("SARVAM_API_KEY") or dotenv_values(sarvam_voice.ENV_PATH).get("SARVAM_API_KEY") or "").strip()
                if key:
                    transcript = transcript.replace(key, "[redacted]")
                language = selected or detected
                if language not in agent_bridge.BULBUL_LANGUAGES:
                    language = "en-IN"

                def show_tool(name: str) -> None:
                    tool = name.removeprefix("deskdive__")
                    group = "Fast actions"
                    if tool != name:
                        self.used_deskdive.set()
                        group = "DeskDive"
                    elif tool == "desktop_script":
                        group = "Tier 0"
                    self.stage.emit("EXECUTING", f"{group} · {ACTION_LABELS.get(tool, tool)}", transcript)

                self._check_stop()
                self.stage.emit("THINKING", "Sarvam 105B thinking", transcript)
                self.agent_running.set()
                try:
                    result = agent_bridge.handle_user_command(
                        transcript, language, speak=False, on_tool=show_tool,
                        session_key=self.session_key, cancel=self.cancel,
                    )
                finally:
                    self.agent_running.clear()
                self._check_stop()
                reply = result["reply"]

                def show_speaking() -> None:
                    self._check_stop()
                    self.stage.emit("SPEAKING", "Bulbul v4 Flash", reply)

                sarvam_voice.speak_text(
                    reply, language, str(Path(directory) / "reply.wav"), on_playback=show_speaking, cancel=self.cancel,
                )
        except InterruptedError:
            pass
        except sarvam_voice.EmptyTranscriptError:
            self.failed.emit("Didn't catch that")
        except httpx.TimeoutException:
            self.failed.emit("The voice service timed out.")
        except httpx.RequestError:
            self.failed.emit("Could not reach the voice service.")
        except ApiError as error:
            self.failed.emit(f"Sarvam API request failed (HTTP {error.status_code}).")
        except (RuntimeError, ValueError, OSError) as error:
            self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(f"Voice turn failed ({type(error).__name__}).")


class StopTurn(QThread):
    def __init__(self, session_key: str, abort_agent: bool, used_deskdive: bool):
        super().__init__()
        self.session_key = session_key
        self.abort_agent = abort_agent
        self.used_deskdive = used_deskdive

    def run(self) -> None:
        actions = []
        if self.abort_agent:
            actions.append(Thread(target=agent_bridge.abort_gateway_turn, args=(self.session_key,)))
        actions.append(Thread(
            target=agent_bridge.stop_desktop_session, kwargs={"active_only": not self.used_deskdive},
        ))
        for action in actions:
            action.start()
        for action in actions:
            action.join()


class GnomeEscape(QThread):
    """Apply tray and voice Escape bindings without running gsettings on the UI thread."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.condition = Condition()
        self.requested = False
        self.closing = False

    def set_active(self, active: bool) -> None:
        with self.condition:
            self.requested = active
            self.condition.notify()

    def close(self) -> None:
        with self.condition:
            self.closing = True
            self.condition.notify()

    def run(self) -> None:
        shortcut = None
        active = False
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closing or active != self.requested)
                    if self.closing:
                        break
                    active = self.requested
                if active:
                    shortcut = install_stop_hotkey(
                        self.callback, [sys.executable, str(ROOT / "app.py"), "--stop-turn"],
                    )
                elif shortcut is not None:
                    shortcut.close()
                    shortcut = None
        finally:
            if shortcut is not None:
                shortcut.close()


class IslandController(QObject):
    wake_detected = pyqtSignal()

    def __init__(self, qt: QApplication, options, server: QLocalServer):
        super().__init__()
        self.qt = qt
        self.options = options
        self.pill = DynamicIsland(options.language)
        self.hud = IslandWorker(self)
        self.gateway = GatewayStartup()
        self.server = server
        self.ready = False
        self.busy = False
        self.closing = False
        self.turn = None
        self.wake = None
        self.hotkey = None
        self.stop_hotkey = None
        self.gnome_escape = None
        if (os.environ.get("XDG_SESSION_TYPE") == "wayland"
                and "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()):
            self.gnome_escape = GnomeEscape(self._escape)
            self.gnome_escape.start()
        self.stop_worker = None
        self.stopped = False
        self.cooldown = QTimer(self, singleShot=True, interval=1500)
        self.cooldown.timeout.connect(self._idle)
        self.pill.listen_requested.connect(self.toggle_listening)
        self.pill.quit_requested.connect(self.shutdown)
        self.pill.stop_requested.connect(self.stop_turn)
        self.pill.expanded_changed.connect(self._tray_changed)
        self.pill.launch_requested.connect(self._launch_from_tray)
        self.pill.media_requested.connect(self._media_from_tray)
        self.hud.snapshot.connect(self.pill.update_hud)
        self.hud.weather.connect(self.pill.update_weather)
        self.wake_detected.connect(self.start_turn)
        self.gateway.available.connect(self._gateway_result)
        self.server.newConnection.connect(self._accept_shortcut)
        self.pill.show()
        self._stage("IDLE", "Starting…", "")
        self.gateway.start()
        self.hud.start()

    def _launch_from_tray(self, name: str) -> None:
        if not self.busy and self.pill.expanded and self.hud.launch(name) and name != "Focus":
            self.pill.set_expanded(False)

    def _media_from_tray(self, action: str) -> None:
        if not self.busy and self.pill.expanded and self.pill.hud.media:
            self.hud.media_action(self.pill.hud.media, action)

    def _arm_escape(self) -> None:
        if self.gnome_escape is not None:
            self.gnome_escape.set_active(True)
        elif self.stop_hotkey is None:
            self.stop_hotkey = install_stop_hotkey(
                self._escape, [sys.executable, str(ROOT / "app.py"), "--stop-turn"],
            )

    def _tray_changed(self, expanded: bool) -> None:
        if expanded:
            self._arm_escape()
        elif not self.busy:
            self._release_stop_hotkey()

    def _escape(self) -> None:
        if self.pill.expanded:
            self.pill.set_expanded(False)
        else:
            self.stop_turn()

    def _accept_shortcut(self) -> None:
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            def activate(connection=client) -> None:
                message = bytes(connection.readAll()).strip()
                if message == b"listen":
                    self.toggle_listening()
                elif message == b"stop":
                    self._escape()
                connection.disconnectFromServer()
            client.readyRead.connect(activate)
            client.disconnected.connect(client.deleteLater)
            if client.bytesAvailable():
                activate()

    @pyqtSlot(bool, str)
    def _gateway_result(self, ready: bool, message: str) -> None:
        if self.closing:
            return
        self.ready = ready
        if not ready:
            log.error("%s", message)
            self.pill.show_state("IDLE", "Gateway offline")
            self.pill.setToolTip(message)
            return
        log.info("OpenClaw gateway ready.")
        self.pill.show_state("IDLE")
        self.hotkey = install_hotkey(self.toggle_listening, [sys.executable, str(ROOT / "app.py"), "--activate"])
        if not self.options.no_wake:
            self.wake = WakeWordListener(self.wake_detected.emit)
            self.wake.start()
        if self.options.text is not None:
            QTimer.singleShot(250, lambda: self.start_turn(self.options.text))

    @pyqtSlot()
    def toggle_listening(self) -> None:
        if self.pill.state == "LISTENING" and self.turn is not None:
            self.turn.recording_stop.set()
            self._stage("THINKING", "Finishing recording", "")
        else:
            self.start_turn()

    @pyqtSlot()
    def start_turn(self, text: str | None = None) -> None:
        if not self.ready or self.busy or self.closing:
            return
        self.busy = True
        self.stopped = False
        self._arm_escape()
        self.pill.set_expanded(False)
        self.pill.setToolTip("")
        if self.wake is not None:
            self.wake.pause()
        if text is None:
            self._stage("LISTENING", "Listening…", "")
        self.turn = VoiceTurn(self.pill.language, text, self.wake)
        self.turn.stage.connect(self._stage)
        self.turn.level.connect(self.pill.add_mic_level)
        self.turn.detected.connect(self.pill.set_detected_language)
        self.turn.failed.connect(self._voice_error)
        self.turn.finished.connect(self._finished)
        self.turn.start()

    @pyqtSlot(str, str, str)
    def _stage(self, state: str, caption: str, detail: str) -> None:
        if not self.closing and (not self.stopped or state == "IDLE"):
            if state != self.pill.state or state in {"IDLE", "EXECUTING"}:
                log.info("%s%s", state, f" · {caption}" if caption else "")
            self.pill.show_state(state, caption, detail)

    @pyqtSlot(str)
    def _voice_error(self, message: str) -> None:
        if self.stopped or self.closing:
            return
        log.warning("%s", message)
        caption = message if message == "Didn't catch that" else "Action unavailable"
        self.pill.show_notice(caption, message)

    @pyqtSlot()
    def _finished(self) -> None:
        self.turn.deleteLater()
        self.turn = None
        if self.stopped:
            self._finish_stop()
        elif not self.closing:
            self.cooldown.start()

    def _release_stop_hotkey(self) -> None:
        if self.gnome_escape is not None:
            self.gnome_escape.set_active(False)
        elif self.stop_hotkey is not None:
            self.stop_hotkey.close()
            self.stop_hotkey = None

    @pyqtSlot()
    def stop_turn(self) -> None:
        if not self.busy or self.stopped:
            return
        self.stopped = True
        self.cooldown.stop()
        if self.turn is not None:
            abort_agent = self.turn.agent_running.is_set()
            self.turn.cancel.set()
            used_deskdive = self.turn.used_deskdive.is_set()
            if abort_agent or used_deskdive:
                self.stop_worker = StopTurn(self.turn.session_key, abort_agent, used_deskdive)
                self.stop_worker.finished.connect(self._stop_worker_finished)
                self.stop_worker.start()
        self._stage("IDLE", "Stopped", "")
        self._release_stop_hotkey()
        self._finish_stop()

    @pyqtSlot()
    def _stop_worker_finished(self) -> None:
        self.stop_worker.deleteLater()
        self.stop_worker = None
        self._finish_stop()

    def _finish_stop(self) -> None:
        if self.turn is None and self.stop_worker is None and not self.closing:
            self.busy = False
            if self.wake is not None:
                self.wake.resume()

    def _idle(self) -> None:
        self._release_stop_hotkey()
        self.busy = False
        self.pill.setToolTip("")
        self._stage("IDLE", "", "")
        if self.wake is not None:
            self.wake.resume()

    def shutdown(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.pill.hide()
        self.hud.close()
        self.cooldown.stop()
        if self.hotkey is not None:
            self.hotkey.close()
        if self.wake is not None:
            self.wake.stop()
        self.stop_turn()
        self._release_stop_hotkey()
        if self.gnome_escape is not None:
            self.gnome_escape.close()
        self.gateway.requestInterruption()
        self.server.close()
        self._finish_shutdown()

    def wait_for_shutdown(self) -> None:
        """Reap owned workers even if Qt is already leaving its event loop."""
        self.shutdown()
        for worker in (self.gateway, self.turn, self.stop_worker, self.gnome_escape):
            if worker is not None:
                worker.wait()
        self.gateway.stop_owned_gateway()

    def _finish_shutdown(self) -> None:
        if (self.gateway.isRunning() or self.turn is not None or self.stop_worker is not None
                or (self.gnome_escape is not None and self.gnome_escape.isRunning())):
            QTimer.singleShot(100, self._finish_shutdown)
            return
        self.gateway.stop_owned_gateway()
        self.qt.quit()


def _shortcut_client(message: bytes | None = None) -> bool:
    client = QLocalSocket()
    client.connectToServer(SOCKET)
    if not client.waitForConnected(500):
        return False
    if message:
        client.write(message + b"\n")
        client.flush()
        if client.bytesToWrite():
            client.waitForBytesWritten(500)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-wake", action="store_true", help="Disable the wake-word microphone listener.")
    parser.add_argument("--language", choices=LANGUAGES, default="auto")
    parser.add_argument("--text", help="Run one typed request as soon as the pill is ready.")
    parser.add_argument("--activate", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--stop-turn", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--demo-check", action="store_true", help="Check demo readiness and exit.")
    options = parser.parse_args()
    if options.text is not None and not options.text.strip():
        parser.error("--text requires a request.")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if options.activate or options.stop_turn:
        qt = QCoreApplication([sys.argv[0]])
        return 0 if _shortcut_client(b"stop" if options.stop_turn else b"listen") else 1
    if options.demo_check:
        from core.demo_check import demo_check

        return demo_check(set(LANGUAGES))

    os.environ.setdefault("SARVAM_ISLAND_GATEWAY", "1")
    if os.environ.get("DISPLAY") and (
        os.environ.get("XDG_SESSION_TYPE") == "x11" or os.environ.get("WAYLAND_DISPLAY")
    ):
        # Native Wayland top levels cannot choose their own screen position.
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    qt = QApplication([sys.argv[0]])
    qt.setQuitOnLastWindowClosed(False)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(SOCKET):
        if _shortcut_client():
            log.error("Sarvam Island is already running.")
            return 1
        QLocalServer.removeServer(SOCKET)
        if not server.listen(SOCKET):
            log.error("Could not open the local shortcut socket.")
            return 1

    controller = IslandController(qt, options, server)
    qt.aboutToQuit.connect(controller.shutdown)
    signal.signal(signal.SIGINT, lambda *_: controller.shutdown())
    signal.signal(signal.SIGTERM, lambda *_: controller.shutdown())
    try:
        return qt.exec()
    finally:
        controller.wait_for_shutdown()


if __name__ == "__main__":
    raise SystemExit(main())

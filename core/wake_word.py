"""Optional ONNX wake-word listener with explicit microphone handoff."""

from collections.abc import Callable
import logging
import sys
from threading import Event, Lock, Thread

import sounddevice as sd


log = logging.getLogger(__name__)


class WakeWordListener:
    def __init__(self, on_wake: Callable[[], None]):
        self.on_wake = on_wake
        self._enabled = Event()
        self._stopped = Event()
        self._mic_idle = Event()
        self._mic_idle.set()
        self._handoff = Lock()
        self._thread = Thread(target=self._listen, name="wake-word", daemon=True)

    def start(self) -> None:
        self.resume()
        self._thread.start()

    def pause(self) -> None:
        with self._handoff:
            self._enabled.clear()

    def resume(self) -> None:
        if not self._stopped.is_set():
            self._enabled.set()

    def wait_for_mic(self, timeout: float = 2) -> bool:
        return self._mic_idle.wait(timeout)

    def stop(self) -> None:
        self._stopped.set()
        self.pause()

    def _listen(self) -> None:
        try:
            from openwakeword.model import Model
            from openwakeword.utils import download_models

            download_models(["hey_jarvis"])
            model = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
            while not self._stopped.is_set():
                if not self._enabled.wait(0.15):
                    continue
                with self._handoff:
                    if not self._enabled.is_set() or self._stopped.is_set():
                        continue
                    self._mic_idle.clear()
                detected = False
                try:
                    model.reset()
                    with sd.InputStream(samplerate=16000, channels=1, dtype="int16") as mic:
                        while self._enabled.is_set() and not self._stopped.is_set():
                            block, overflowed = mic.read(1280)
                            if overflowed:
                                model.reset()
                                continue
                            scores = model.predict(block[:, 0])
                            if any(name.startswith("hey_jarvis") and score >= 0.55
                                   for name, score in scores.items()):
                                self.pause()
                                detected = True
                                break
                finally:
                    self._mic_idle.set()
                if detected and not self._stopped.is_set():
                    self.on_wake()
        except ModuleNotFoundError as error:
            log.warning(
                "Wake word unavailable: %s is missing on Python %s. Use Alt+Space or click the pill.",
                error.name, sys.version.split()[0],
            )
        except Exception as error:
            log.warning(
                "Wake word unavailable (%s). Use Alt+Space or click the pill.",
                type(error).__name__,
            )

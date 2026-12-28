"""Temporary X11 and GNOME shortcuts for push-to-talk and emergency stop."""

import ast
from collections.abc import Callable
import logging
import os
import shlex
import subprocess
from time import sleep

from PyQt6.QtCore import QSocketNotifier


log = logging.getLogger(__name__)
GNOME_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
WINDOW_KEYS = "org.gnome.desktop.wm.keybindings"
CUSTOM_DIR = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
SHORTCUT = "<Alt>space"
XFCE_WINDOW_MENU = f"/xfwm4/custom/{SHORTCUT}"


def _settings(*args: str) -> str:
    return subprocess.check_output(
        ["gsettings", *args], text=True, stderr=subprocess.DEVNULL, timeout=3,
    ).strip()


def _bindings(schema: str, key: str) -> list[str]:
    return ast.literal_eval(_settings("get", schema, key).removeprefix("@as "))


class GnomeHotkey:
    def __init__(self, command: list[str], *, stop: bool = False):
        shortcut = "Escape" if stop else SHORTCUT
        kind = "stop" if stop else "talk"
        label = "Sarvam Island stop" if stop else "Sarvam Island toggle recording"
        self.path = f"{CUSTOM_DIR}sarvam-island-{kind}-{os.getpid()}/"
        self.schema = f"{GNOME_KEYS}.custom-keybinding:{self.path}"
        self.replaced = []
        paths = _bindings(GNOME_KEYS, "custom-keybindings")
        for path in paths:
            binding = _settings("get", f"{GNOME_KEYS}.custom-keybinding:{path}", "binding")
            if binding.strip("'").casefold() == shortcut.casefold():
                raise RuntimeError(f"{shortcut} already belongs to a custom GNOME shortcut.")
        try:
            _settings("set", self.schema, "name", label)
            _settings("set", self.schema, "command", shlex.join(command))
            _settings("set", self.schema, "binding", shortcut)
            window_menu = [] if stop else _bindings(WINDOW_KEYS, "activate-window-menu")
            replaced = [key for key in window_menu if key.casefold() == SHORTCUT.casefold()]
            if replaced:
                _settings("set", WINDOW_KEYS, "activate-window-menu",
                          repr([key for key in window_menu if key not in replaced]))
                self.replaced = replaced
            _settings("set", GNOME_KEYS, "custom-keybindings", repr([*paths, self.path]))
        except (OSError, subprocess.SubprocessError, ValueError):
            self.close()
            raise

    def close(self) -> None:
        try:
            paths = _bindings(GNOME_KEYS, "custom-keybindings")
            if self.path in paths:
                _settings("set", GNOME_KEYS, "custom-keybindings",
                          repr([path for path in paths if path != self.path]))
            for key in ("name", "command", "binding"):
                _settings("reset", self.schema, key)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            log.warning("Could not remove the Sarvam desktop shortcut (%s).", type(error).__name__)
        finally:
            if self.replaced:
                try:
                    current = _bindings(WINDOW_KEYS, "activate-window-menu")
                    missing = [key for key in self.replaced if key not in current]
                    if missing:
                        _settings("set", WINDOW_KEYS, "activate-window-menu", repr([*missing, *current]))
                except (OSError, subprocess.SubprocessError, ValueError) as error:
                    log.warning("Could not restore the GNOME window-menu shortcut (%s).", type(error).__name__)
                self.replaced = []


class X11GrabConflict(RuntimeError):
    """The window manager or another client already owns the shortcut."""


class X11Hotkey:
    def __init__(self, activate: Callable[[], None], *, stop: bool = False):
        from Xlib import X, XK, display, error

        self.display = display.Display()
        self.keycode = self.display.keysym_to_keycode(XK.string_to_keysym("Escape" if stop else "space"))
        modifier = 0 if stop else X.Mod1Mask
        root = self.display.screen().root
        capture_error = error.CatchError(error.BadAccess)
        for locks in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
            root.grab_key(self.keycode, modifier | locks, False,
                          X.GrabModeAsync, X.GrabModeAsync, onerror=capture_error)
        self.display.sync()
        if capture_error.get_error():
            self.display.close()
            raise X11GrabConflict("This shortcut is already grabbed by another X11 client.")
        self.notifier = QSocketNotifier(self.display.fileno(), QSocketNotifier.Type.Read)
        self.notifier.activated.connect(self._on_event)
        self.activate = activate
        self._key_press = X.KeyPress
        self._key_release = X.KeyRelease
        self._released_at = None
        self._pressed = False
        self.restore_window_menu = None

    def _on_event(self, *_args) -> None:
        while self.display.pending_events():
            event = self.display.next_event()
            if event.type not in (self._key_press, self._key_release) or event.detail != self.keycode:
                continue
            if event.type == self._key_release:
                self._released_at = event.time
                self._pressed = False
            elif not self._pressed and event.time != self._released_at:
                self._pressed = True
                self.activate()
                if not self.notifier.isEnabled():
                    return

    def close(self) -> None:
        self.notifier.setEnabled(False)
        try:
            self.display.close()
        finally:
            if self.restore_window_menu is not None:
                self.restore_window_menu()


def _xfce_window_menu(*options: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["xfconf-query", "--channel", "xfce4-keyboard-shortcuts", "--property", XFCE_WINDOW_MENU, *options],
        capture_output=True, text=True, timeout=3,
    )


def _restore_xfce_window_menu() -> None:
    try:
        if _xfce_window_menu().returncode:
            _xfce_window_menu("--create", "--type", "string", "--set", "popup_menu_key").check_returncode()
    except (OSError, subprocess.SubprocessError):
        log.warning("Could not restore the Xfce window-menu shortcut.")


def _install_x11_talk(activate: Callable[[], None]) -> X11Hotkey:
    try:
        return X11Hotkey(activate)
    except X11GrabConflict:
        if ("xfce" not in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
                or _xfce_window_menu().stdout.strip() != "popup_menu_key"):
            raise
    # Xfce normally grabs Alt+Space for its window menu. Release only that binding.
    _xfce_window_menu("--reset").check_returncode()
    try:
        for attempt in range(10):
            try:
                shortcut = X11Hotkey(activate)
                shortcut.restore_window_menu = _restore_xfce_window_menu
                return shortcut
            except X11GrabConflict:
                if attempt == 9:
                    raise
                sleep(0.025)
    except Exception:
        _restore_xfce_window_menu()
        raise


def _session_type() -> str:
    return os.environ.get("XDG_SESSION_TYPE") or ("wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11")


def install_hotkey(activate: Callable[[], None], desktop_command: list[str]) -> GnomeHotkey | X11Hotkey | None:
    session = _session_type()
    if session == "x11" and os.environ.get("DISPLAY"):
        try:
            shortcut = _install_x11_talk(activate)
            log.info("Alt+Space registered on X11.")
            return shortcut
        except Exception as error:
            log.warning("X11 hotkey unavailable (%s). Click the mic button to speak.", error)
            return None
    if session == "wayland" and "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
        try:
            shortcut = GnomeHotkey(desktop_command)
            log.info("Alt+Space registered as a GNOME desktop shortcut.")
            return shortcut
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as error:
            log.warning("GNOME hotkey unavailable (%s). Click the pill to speak.", error)
            return None
    log.warning("Global hotkey unavailable. Click the pill to speak.")
    return None


def install_stop_hotkey(stop: Callable[[], None], desktop_command: list[str]) -> GnomeHotkey | X11Hotkey | None:
    session = _session_type()
    if session == "x11" and os.environ.get("DISPLAY"):
        try:
            return X11Hotkey(stop, stop=True)
        except Exception:
            pass
    if session == "wayland" and "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
        try:
            return GnomeHotkey(desktop_command, stop=True)
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
            pass
    log.warning("Global Esc unavailable. Use the stop button on the pill.")
    return None

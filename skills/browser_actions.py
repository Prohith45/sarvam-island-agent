"""Wayland-safe browser controls for a dedicated local Chrome profile."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError, expect, sync_playwright


CDP_URL = "http://127.0.0.1:9222"
YOUTUBE_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com"}
GMAIL_SECTIONS = {"inbox", "spam", "sent", "drafts", "starred"}
YOUTUBE_CONTROLS = {
    "skip_ad": ".ytp-skip-ad-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button",
    "fullscreen": ".ytp-fullscreen-button",
    "exit_fullscreen": ".ytp-fullscreen-button",
    "play_pause": ".ytp-play-button",
    "mute": ".ytp-mute-button",
    "next": ".ytp-next-button",
    "previous": ".ytp-prev-button",
}


class BrowserActionError(RuntimeError):
    """A browser action failed or could not be verified safely."""


def launch_chrome(url: str = "about:blank") -> subprocess.Popen:
    profile = Path.home() / ".config" / "sarvam-chrome-profile"
    try:
        profile.mkdir(parents=True, mode=0o700, exist_ok=True)
        process = subprocess.Popen(
            ["google-chrome", "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9222",
             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", url],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
            env={key: value for key, value in os.environ.items() if key != "SARVAM_API_KEY"},
        )
    except OSError as error:
        raise BrowserActionError("Could not start the Sarvam Chrome profile.") from error
    Thread(target=process.wait, daemon=True).start()
    return process


def _cdp_listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 9222), timeout=0.25):
            return True
    except OSError:
        return False


@contextmanager
def _chrome():
    if not _cdp_listening():
        launch_chrome()
        deadline = monotonic() + 6
        while not _cdp_listening():
            if monotonic() >= deadline:
                raise BrowserActionError("The Sarvam Chrome profile did not open its local connection.")
            sleep(0.1)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CDP_URL, timeout=3500)
            if not browser.contexts:
                raise BrowserActionError("Chrome has no browser profile available.")
            yield browser.contexts[0]
    except TimeoutError as error:
        raise BrowserActionError("Chrome timed out. Check the tab before retrying.") from error
    except Error as error:
        raise BrowserActionError("Chrome could not complete the request. Check the Sarvam profile.") from error


def focus_chrome() -> None:
    with _chrome() as context:
        pages = context.pages
        (_visible_page(pages) or (pages[-1] if pages else context.new_page())).bring_to_front()


def control_active_youtube(action: str) -> None:
    """Only use the CDP fallback for an existing, visible YouTube player."""
    if action not in YOUTUBE_CONTROLS or not _cdp_listening():
        return
    with _chrome() as context:
        page = _visible_page(context.pages)
        if page is not None and _host(page) in YOUTUBE_HOSTS:
            _youtube_action(page, action)


def _host(page) -> str | None:
    url = urlsplit(page.url)
    return url.hostname if url.scheme in {"http", "https"} else None


def _visible_page(pages):
    for page in reversed(pages):
        if not page.is_closed() and page.evaluate("document.visibilityState === 'visible'"):
            return page
    return None


def _site(context, hosts: set[str], home: str | None = None):
    pages = [page for page in context.pages if _host(page) in hosts]
    page = _visible_page(pages) or (pages[-1] if pages else None)
    if page is None:
        if not home:
            raise BrowserActionError("Open a YouTube video in the Sarvam Chrome profile first.")
        page = context.new_page()
        page.goto(home, wait_until="domcontentloaded", timeout=7000)
    page.bring_to_front()
    return page


def _unique_visible(locator, message: str):
    matches = locator.filter(visible=True)
    matches.first.wait_for(state="visible", timeout=4000)
    if matches.count() != 1:
        raise BrowserActionError(message)
    return matches


def youtube_control(action: str) -> str:
    action = action.strip().lower()
    if action not in YOUTUBE_CONTROLS:
        raise BrowserActionError("Unknown YouTube control.")
    with _chrome() as context:
        return _youtube_action(_site(context, YOUTUBE_HOSTS), action)


def _youtube_action(page, action: str) -> str:
    if action in {"fullscreen", "exit_fullscreen"}:
        active = page.locator("#movie_player").evaluate(
            "player => player.classList.contains('ytp-fullscreen') || Boolean(document.fullscreenElement)",
            timeout=3000,
        )
        if active == (action == "fullscreen"):
            return "YouTube is already in the requested display mode."
    if action == "mute" and page.locator("#movie_player video").first.evaluate(
        "video => video.muted || video.volume === 0", timeout=3000,
    ):
        return "YouTube is already muted."
    control = page.locator(YOUTUBE_CONTROLS[action]).filter(visible=True).first
    try:
        control.click(timeout=3500)
    except TimeoutError as error:
        if action == "skip_ad":
            raise BrowserActionError("No skippable YouTube ad is visible.") from error
        raise
    return {
        "skip_ad": "Skipped the YouTube ad.", "fullscreen": "Entered YouTube fullscreen.",
        "exit_fullscreen": "Exited YouTube fullscreen.", "play_pause": "Toggled YouTube playback.",
        "mute": "Muted YouTube.", "next": "Opened the next YouTube video.",
        "previous": "Opened the previous YouTube video.",
    }[action]


def gmail_navigate(section: str) -> str:
    section = section.strip().lower()
    if section not in GMAIL_SECTIONS:
        raise BrowserActionError("Choose inbox, spam, sent, drafts, or starred.")
    with _chrome() as context:
        page = _site(context, {"mail.google.com"}, "https://mail.google.com/mail/")
        account = re.match(r"/mail/u/(\d+)(?:/|$)", urlsplit(page.url).path)
        number = account[1] if account else "0"
        destination = f"https://mail.google.com/mail/u/{number}/#{section}"
        page.goto(destination, wait_until="domcontentloaded", timeout=7000)
        if _host(page) != "mail.google.com":
            raise BrowserActionError("Sign in to Gmail in the Sarvam Chrome profile first.")
        if urlsplit(page.url).fragment != section:
            raise BrowserActionError("Gmail did not open the requested section.")
    return f"Opened Gmail {section}."


def whatsapp_message(contact: str, message: str, send: bool = False) -> str:
    contact = contact.strip()
    if not contact or not message.strip() or len(contact) > 120 or len(message) > 4000 or type(send) is not bool:
        raise BrowserActionError("Provide one WhatsApp contact and a nonempty message.")
    with _chrome() as context:
        page = _site(context, {"web.whatsapp.com"}, "https://web.whatsapp.com/")
        search = page.locator('#side [role="textbox"][contenteditable="true"]').first
        try:
            search.fill(contact, timeout=4500)
        except TimeoutError as error:
            raise BrowserActionError("Open or link WhatsApp Web in the Sarvam Chrome profile first.") from error
        exact = re.compile(r"^" + re.escape(contact) + r"$")
        entry = page.locator("#pane-side").get_by_text(exact)
        _unique_visible(entry, "Multiple WhatsApp chats match that contact.").click(timeout=3000)
        header = page.locator("#main header").get_by_text(exact).filter(visible=True).first
        header.wait_for(state="visible", timeout=4000)
        composer = page.locator('#main footer [role="textbox"][contenteditable="true"]').filter(visible=True)
        if composer.inner_text(timeout=3500).strip():
            raise BrowserActionError("This chat already has a draft. Review it before replacing it.")
        composer.fill(message, timeout=3500)
        if send:
            composer.press("Enter", timeout=3000)
            try:
                expect(composer).to_have_text(re.compile(r"^\s*$"), timeout=2500)
            except AssertionError as error:
                raise BrowserActionError("Check the WhatsApp chat before retrying the send.") from error
            return "Sent the WhatsApp message."
    return "WhatsApp draft is ready for review."


def browser_click_text(target_text: str) -> str:
    target = target_text.strip()
    if not target or len(target) > 180:
        raise BrowserActionError("Provide the exact visible browser label.")
    if re.match(r"^(send|submit|pay|purchase|buy|delete|confirm)(?:\W|$)", target, re.I):
        raise BrowserActionError("Review and confirm that action directly in Chrome.")
    with _chrome() as context:
        page = _visible_page([page for page in context.pages if _host(page)])
        if page is None:
            raise BrowserActionError("Open the target tab in the Sarvam Chrome profile first.")
        buttons = page.get_by_role("button", name=target, exact=True)
        links = page.get_by_role("link", name=target, exact=True)
        controls = buttons.or_(links).filter(visible=True)
        candidate = controls if controls.count() else page.get_by_text(target, exact=True)
        _unique_visible(candidate, "Multiple browser controls match that label.").click(timeout=3000)
    return "Clicked the requested browser control."

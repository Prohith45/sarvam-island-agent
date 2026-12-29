from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest
from playwright.sync_api import TimeoutError

from skills import browser_actions as actions


def fake_page(monkeypatch, page):
    monkeypatch.setattr(actions, "_chrome", lambda: nullcontext(object()))
    monkeypatch.setattr(actions, "_site", lambda *_args: page)


def test_youtube_controls_use_player_button(monkeypatch):
    page = Mock()
    fake_page(monkeypatch, page)
    assert actions.youtube_control("skip_ad") == "Skipped the YouTube ad."
    assert ".ytp-skip-ad-button" in page.locator.call_args.args[0]
    button = page.locator.return_value.filter.return_value.first
    button.click.assert_called_once()
    button.click.side_effect = TimeoutError("No matching control")
    with pytest.raises(actions.BrowserActionError, match="No skippable"):
        actions.youtube_control("skip_ad")


def test_youtube_mute_does_not_unmute(monkeypatch):
    page = Mock()
    fake_page(monkeypatch, page)
    page.locator.return_value.first.evaluate.return_value = True
    assert actions.youtube_control("mute") == "YouTube is already muted."
    page.locator.return_value.filter.assert_not_called()


def test_gmail_reuses_selected_account(monkeypatch):
    page = Mock(url="https://mail.google.com/mail/u/2/#inbox")
    page.goto.side_effect = lambda url, **_options: setattr(page, "url", url)
    fake_page(monkeypatch, page)
    assert actions.gmail_navigate("spam") == "Opened Gmail spam."
    assert page.goto.call_args.args[0] == "https://mail.google.com/mail/u/2/#spam"


@pytest.mark.parametrize("send", [False, True])
def test_whatsapp_only_sends_when_requested(monkeypatch, send):
    page = Mock()
    fake_page(monkeypatch, page)
    composer = page.locator.return_value.filter.return_value
    composer.inner_text.return_value = ""
    with patch.object(actions, "_unique_visible"), patch.object(actions, "expect") as expect:
        result = actions.whatsapp_message("Alice", "Hello", **({"send": True} if send else {}))
    composer.fill.assert_called_once_with("Hello", timeout=3500)
    if send:
        composer.press.assert_called_once_with("Enter", timeout=3000)
        assert expect.called and result == "Sent the WhatsApp message."
    else:
        composer.press.assert_not_called()
        assert "draft" in result


def test_duplicate_exact_click_is_refused():
    locator = Mock()
    locator.filter.return_value.count.return_value = 2
    with pytest.raises(actions.BrowserActionError, match="Multiple"):
        actions._unique_visible(locator, "Multiple controls match.")


def test_click_cannot_be_used_as_send_shortcut():
    with pytest.raises(actions.BrowserActionError, match="confirm"):
        actions.browser_click_text("Send")


def test_cdp_connection_is_loopback_and_driver_detaches(monkeypatch):
    browser = Mock(contexts=[object()])
    driver = Mock()
    driver.chromium.connect_over_cdp.return_value = browser
    monkeypatch.setattr(actions, "_cdp_listening", lambda: True)
    monkeypatch.setattr(actions, "sync_playwright", lambda: nullcontext(driver))
    with actions._chrome() as context:
        assert context is browser.contexts[0]
    driver.chromium.connect_over_cdp.assert_called_once_with("http://127.0.0.1:9222", timeout=3500)
    browser.close.assert_not_called()

"""Logging in through instatree's own Chrome, Edge or Brave profile, with a fake browser."""

from pathlib import Path
from typing import ClassVar

import pytest

from instatree import browser_login


class FakeBrowser:
    """Answers cookie requests from a script; each instance is one browser start."""

    started: ClassVar[list] = []

    def __init__(self, script):
        self.script = script

    def __call__(self, executable, profile, headless):
        FakeBrowser.started.append(headless)
        self.closed = False
        return self

    def cookies(self):
        return self.script.pop(0) if len(self.script) > 1 else self.script[0]

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def installed(monkeypatch, tmp_path):
    FakeBrowser.started = []
    monkeypatch.setattr(browser_login, "find_browser", lambda name: Path("browser.exe"))
    monkeypatch.setattr(browser_login, "profile_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(browser_login.time, "sleep", lambda _: None)


def test_a_logged_in_profile_needs_no_window():
    fake = FakeBrowser([{"sessionid": "1%3Aabc", "csrftoken": "t"}])
    waited = []
    cookies = browser_login.browser_cookies("chrome", on_wait=lambda: waited.append(1), open_browser=fake)
    assert cookies["sessionid"] == "1%3Aabc"
    assert FakeBrowser.started == [True]  # only the hidden check
    assert not waited and fake.closed


def test_opens_a_window_and_waits_for_the_login():
    fake = FakeBrowser([{}, {"csrftoken": "t"}, {"csrftoken": "t"}, {"sessionid": "2%3Ax", "csrftoken": "t"}])
    waited = []
    cookies = browser_login.browser_cookies("edge", on_wait=lambda: waited.append(1), open_browser=fake)
    assert cookies["sessionid"] == "2%3Ax"
    assert FakeBrowser.started == [True, False]
    assert waited == [1] and fake.closed


def test_gives_up_after_the_wait():
    fake = FakeBrowser([{}])
    with pytest.raises(ValueError, match="No Instagram login"):
        browser_login.browser_cookies("brave", wait=0, open_browser=fake)
    assert fake.closed


def test_missing_browser(monkeypatch):
    monkeypatch.setattr(browser_login, "find_browser", lambda name: None)
    with pytest.raises(ValueError, match="Edge is not installed"):
        browser_login.browser_cookies("edge")


def test_only_instagram_cookies_are_kept(monkeypatch):
    browser = browser_login.Browser.__new__(browser_login.Browser)
    browser.socket_url = "ws://127.0.0.1:1/devtools/browser/x"
    cookies = [
        {"name": "sessionid", "value": "s", "domain": ".instagram.com"},
        {"name": "csrftoken", "value": "c", "domain": "www.instagram.com"},
        {"name": "SID", "value": "google", "domain": ".google.com"},
        {"name": "x", "value": "evil", "domain": "notinstagram.com.evil.example"},
        {"name": "y", "value": "evil", "domain": "fakeinstagram.com"},
    ]
    monkeypatch.setattr(browser_login, "_call", lambda url, method, params=None: {"cookies": cookies})
    assert browser.cookies() == {"sessionid": "s", "csrftoken": "c"}

"""Log in through a Chrome, Edge or Brave window of instatree's own, then keep its cookies.

On Windows these browsers lock their cookies to themselves (app-bound encryption), so they
cannot be read from disk the way Firefox's are. Instead instatree starts the browser with
a profile folder of its own and its DevTools connection on 127.0.0.1, which the browsers
allow only for a non-default profile, and asks it for the instagram.com cookies once you
have logged in. The profile is kept, so the next login finds you still logged in.

While that window is open, other programs on this computer could also reach that profile
through the connection, so instatree closes the browser as soon as it has the cookies.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import requests

LOGIN_URL = "https://www.instagram.com/accounts/login/"
NAMES = ("chrome", "edge", "brave")
_TITLES = {"chrome": "Chrome", "edge": "Edge", "brave": "Brave"}


def _windows_paths(name: str) -> list[Path]:
    roots = [os.environ.get(key) for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    tail = {
        "chrome": "Google/Chrome/Application/chrome.exe",
        "edge": "Microsoft/Edge/Application/msedge.exe",
        "brave": "BraveSoftware/Brave-Browser/Application/brave.exe",
    }[name]
    return [Path(root) / tail for root in roots if root]


_MAC = {
    "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "edge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "brave": "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
}
_LINUX = {
    "chrome": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
    "edge": ("microsoft-edge", "microsoft-edge-stable"),
    "brave": ("brave-browser", "brave"),
}


def find_browser(name: str) -> Path | None:
    """Where browser `name` (chrome, edge or brave) is installed, or None."""
    if sys.platform == "win32":
        return next((p for p in _windows_paths(name) if p.is_file()), None)
    if sys.platform == "darwin":
        path = Path(_MAC[name])
        return path if path.is_file() else None
    found = next((shutil.which(command) for command in _LINUX[name] if shutil.which(command)), None)
    return Path(found) if found else None


def installed() -> list[str]:
    """The supported browsers found on this computer, in the order of NAMES."""
    return [name for name in NAMES if find_browser(name)]


def title(name: str) -> str:
    return _TITLES[name]


def profile_dir(name: str) -> Path:
    """instatree's own profile folder for browser `name`."""
    from instatree.session import session_dir

    return session_dir() / f"{name}-profile"


class Browser:
    """A browser running on one profile, reached through its DevTools connection."""

    def __init__(self, executable: Path, profile: Path, headless: bool) -> None:
        self.profile = profile
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "DevToolsActivePort").unlink(missing_ok=True)
        args = [
            str(executable),
            f"--user-data-dir={profile}",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",  # any free port; the browser writes it to DevToolsActivePort
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if headless:
            args.append("--headless=new")
        args.append(LOGIN_URL if not headless else "about:blank")
        self.process = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
        )
        try:
            self.socket_url = _socket_url(profile)
        except OSError:
            self.process.kill()
            raise

    def cookies(self) -> dict[str, str]:
        """The instagram.com cookies, sessionid included (pages never see that one)."""
        reply = _call(self.socket_url, "Storage.getCookies")
        return {
            cookie["name"]: cookie["value"]
            for cookie in reply.get("cookies", [])
            if _is_instagram(cookie.get("domain", ""))
        }

    def close(self) -> None:
        try:
            _call(self.socket_url, "Browser.close")
            self.process.wait(timeout=10)
        except Exception:  # noqa: BLE001 - closing must not hide the result
            self.process.kill()


def _is_instagram(domain: str) -> bool:
    domain = domain.lstrip(".")
    return domain == "instagram.com" or domain.endswith(".instagram.com")


def _socket_url(profile: Path, timeout: float = 20.0) -> str:
    """The browser's DevTools address, once it has started."""
    port_file = profile / "DevToolsActivePort"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            port = int(port_file.read_text().split()[0])
            reply = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=2)
            return reply.json()["webSocketDebuggerUrl"]
        except (OSError, ValueError, IndexError, KeyError, requests.RequestException):
            time.sleep(0.25)
    raise OSError("the browser did not open its DevTools connection; close other windows of it and try again")


def _call(socket_url: str, method: str, params: dict | None = None) -> dict:
    """One DevTools command on the browser connection, and its result."""
    import websocket

    # No Origin header: the browser accepts connections without one from 127.0.0.1.
    connection = websocket.create_connection(socket_url, timeout=10, suppress_origin=True)
    try:
        connection.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
        for _ in range(100):  # events can come before the answer
            message = json.loads(connection.recv())
            if message.get("id") == 1:
                if "error" in message:
                    raise OSError(f"{method} failed: {message['error'].get('message')}")
                return message.get("result", {})
    except websocket.WebSocketConnectionClosedException:
        if method == "Browser.close":
            return {}
        raise OSError("the browser closed the DevTools connection") from None
    finally:
        connection.close()
    raise OSError(f"no answer to {method}")


def browser_cookies(
    name: str,
    wait: float = 300.0,
    on_wait: Callable[[], None] | None = None,
    open_browser: Callable[[Path, Path, bool], Browser] = Browser,
) -> dict[str, str]:
    """Instagram cookies from instatree's own profile of browser `name`.

    First a hidden browser checks whether that profile is still logged in. If it is not, a
    window opens on Instagram's login page, and this waits up to `wait` seconds for the login.
    """
    executable = find_browser(name)
    if executable is None:
        raise ValueError(f"{title(name)} is not installed (looked for it in the usual places).")
    profile = profile_dir(name)
    browser = open_browser(executable, profile, True)
    try:
        cookies = browser.cookies()
    finally:
        browser.close()
    if "sessionid" in cookies:
        return cookies
    if on_wait:
        on_wait()
    browser = open_browser(executable, profile, False)
    try:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            cookies = browser.cookies()
            if "sessionid" in cookies:
                return cookies
            time.sleep(2)
    finally:
        browser.close()
    raise ValueError(f"No Instagram login in the {title(name)} window after {round(wait)} seconds.")


def login_from_browser(username: str, name: str, on_wait: Callable[[], None] | None = None) -> Path:
    """Log in through browser `name`, then check and save the session like any other login."""
    from instatree.session import login_with_cookies

    return login_with_cookies(username, browser_cookies(name, on_wait=on_wait))

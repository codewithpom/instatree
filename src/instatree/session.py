"""Saved Instagram sessions: log in from a browser cookie, reopen later."""

import os
import pickle
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import unquote

import requests
from instaloader import Instaloader
from instaloader.exceptions import (
    AbortDownloadException,
    BadCredentialsException,
    ConnectionException,
    InstaloaderException,
    InvalidArgumentException,
    LoginException,
    TwoFactorAuthRequiredException,
)
from platformdirs import user_config_dir

from instatree.instagram import PacedRateController, Pacer
from instatree.models import Blocked

_PREFIX = "session-"
_CONFIRM = (
    "Instagram wants to confirm it is you. Approve the login in the Instagram app, then run login again."
)
_INVALID = "That session is not valid; log in to Instagram in the browser and copy a fresh sessionid."


def session_dir() -> Path:
    """Where saved sessions live."""
    return Path(user_config_dir("instatree"))


def session_file(username: str) -> Path:
    """The saved session of `username`."""
    return session_dir() / f"{_PREFIX}{username.lower()}"


def new_loader(pacer: Pacer | None = None) -> Instaloader:
    """A quiet `Instaloader` that downloads nothing."""
    return Instaloader(
        quiet=True,
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        rate_controller=(None if pacer is None else lambda context: PacedRateController(context, pacer)),
    )


def login_with_password(
    username: str,
    password: str,
    two_factor: Callable[[], str],
    loader: Instaloader | None = None,
) -> Path:
    """Log in with a password, asking for a 2FA code if needed; only the session is saved."""
    loader = loader or new_loader()
    with _login_errors(username):
        try:
            loader.login(username, password)
        except TwoFactorAuthRequiredException:
            loader.two_factor_login(two_factor())
    return _save(username, loader, _CONFIRM)


def login_with_sessionid(username: str, sessionid: str, loader: Instaloader | None = None) -> Path:
    """Check a browser's `sessionid` cookie and save it."""
    sessionid = unquote(sessionid.strip().strip("\"'"))
    return _login(username, {"sessionid": sessionid}, loader or new_loader())


def login_with_cookies(username: str, cookies: dict[str, str], loader: Instaloader | None = None) -> Path:
    """Check browser cookies that include `sessionid` and save them."""
    return _login(username, cookies, loader or new_loader())


def login_from_firefox(username: str, profile_dir: Path | None = None) -> Path:
    """Take the Instagram cookies of a logged-in Firefox, check and save them."""
    profiles = [profile_dir] if profile_dir else _firefox_profiles()
    for profile in profiles:
        cookies = _instagram_cookies(profile / "cookies.sqlite")
        if "sessionid" in cookies:
            return _login(username, cookies, new_loader())
    raise ValueError("No Instagram sessionid found in Firefox; log in to instagram.com there first.")


def open_loader(username: str | None, pacer: Pacer | None) -> Instaloader:
    """A loader with a saved session; `username` may be omitted if only one is saved."""
    username, path = _saved_session(username)
    loader = new_loader(pacer)
    loader.load_session_from_file(username, str(path))
    return loader


def load_cookies(username: str | None) -> tuple[str, dict]:
    """The account and cookies of a saved session."""
    username, path = _saved_session(username)
    # Instaloader saves a session as a pickled cookie dict.
    with path.open("rb") as file:
        saved = pickle.load(file)
    # Firefox's cookies for the same account are fresher than the saved copy.
    return username, _live_firefox_cookies(saved.get("ds_user_id")) or saved


def _live_firefox_cookies(account_id: str | None) -> dict | None:
    for profile in _firefox_profiles():
        cookies = _instagram_cookies(profile / "cookies.sqlite")
        if "sessionid" in cookies and cookies.get("ds_user_id") == account_id:
            return cookies
    return None


def account_name(path: Path) -> str:
    """The account a session file belongs to."""
    return path.name.removeprefix(_PREFIX)


def _saved_session(username: str | None) -> tuple[str, Path]:
    """Account and session file; `username` may be omitted if only one is saved."""
    if username is None:
        names = sorted(p.name.removeprefix(_PREFIX) for p in session_dir().glob(f"{_PREFIX}*"))
        if len(names) != 1:
            saved = ", ".join(names) or "none"
            raise ValueError(f"Choose an account (saved: {saved}); add one: instatree login NAME")
        username = names[0]
    path = session_file(username)
    if not path.is_file():
        raise ValueError(f"No saved session for {username}; run `instatree login {username}`.")
    return username, path


def _login(username: str, cookies: dict[str, str], loader: Instaloader) -> Path:
    # Instaloader needs the csrftoken key, and test_login needs ds_user_id,
    # which is the first part of a sessionid.
    user_id = unquote(cookies["sessionid"]).split(":")[0]
    loader.load_session(username, {"csrftoken": "", "ds_user_id": user_id, **cookies})
    return _save(username, loader, _INVALID)


@contextmanager
def _login_errors(username: str) -> Iterator[None]:
    """Readable password login errors that never repeat the password or code."""
    try:
        yield
    except BadCredentialsException:
        raise ValueError("Wrong username or password.") from None
    except InvalidArgumentException:
        raise ValueError(f"No Instagram account named {username}.") from None
    except LoginException as error:
        raise ValueError(_CONFIRM if _wants_confirmation(error) else str(error)) from None
    except ConnectionException as error:
        if _wants_confirmation(error):
            raise ValueError(_CONFIRM) from None
        raise Blocked(str(error)) from None
    except (InstaloaderException, AbortDownloadException, requests.RequestException) as error:
        raise Blocked(str(error)) from None
    except KeyError:
        raise Blocked("unexpected response from Instagram during login") from None


def _wants_confirmation(error: Exception) -> bool:
    message = str(error).lower()
    return "checkpoint" in message or "challenge" in message


def _save(username: str, loader: Instaloader, invalid: str) -> Path:
    """Check that the loader is logged in, then save its session."""
    try:
        user = loader.test_login()
    except (InstaloaderException, AbortDownloadException, requests.RequestException) as error:
        raise Blocked(str(error)) from error
    if not user:
        raise ValueError(invalid)
    # Save under the account Instagram reports, so a session is never filed under a wrong name.
    path = session_file(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    loader.save_session_to_file(str(path))
    return path


def _firefox_profiles() -> list[Path]:
    """Profiles that have cookies, default ones first, then most recently used."""
    if appdata := os.environ.get("APPDATA"):
        root = Path(appdata) / "Mozilla" / "Firefox" / "Profiles"
    else:
        root = Path.home() / ".mozilla" / "firefox"
    return sorted(
        (path.parent for path in root.glob("*/cookies.sqlite")),
        key=lambda p: (".default" in p.name, (p / "cookies.sqlite").stat().st_mtime),
        reverse=True,
    )


def _instagram_cookies(database: Path) -> dict[str, str]:
    """instagram.com cookies, read from a copy because Firefox locks the original."""
    if not database.is_file():
        return {}
    with tempfile.TemporaryDirectory() as temp:
        # Recent cookies may still be in the write-ahead log.
        for source in (database, database.with_name(database.name + "-wal")):
            if source.is_file():
                shutil.copy(source, temp)
        with closing(sqlite3.connect(Path(temp) / database.name)) as connection:
            rows = connection.execute(
                "SELECT name, value FROM moz_cookies "
                "WHERE host = 'instagram.com' OR host LIKE '%.instagram.com'"
            ).fetchall()
    return dict(rows)

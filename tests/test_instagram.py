"""The Instaloader source, pacing and login, with Instaloader replaced by stubs (no network)."""

from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest
from instaloader.exceptions import (
    BadCredentialsException,
    ConnectionException,
    ProfileNotExistsException,
    QueryReturnedBadRequestException,
    TooManyRequestsException,
    TwoFactorAuthRequiredException,
)

from instatree import instagram, session
from instatree.models import Blocked, Person, PrivateAccount
from instatree.store import CachedSource, Store

_ids = count(1)


class StubProfile:
    """Mimics the parts of instaloader.Profile that the source uses."""

    by_name: dict = {}  # noqa: RUF012 - reset by the fixture before each test
    lookups = 0

    def __init__(self, username, followers=10, followees=20, private=False, followed=False, fail=None):
        self.userid, self.username = next(_ids), username
        self.followers, self.followees = followers, followees
        self.is_private, self.followed_by_viewer = private, followed
        self.fans: list = []
        self.follows: list = []
        self.fail = fail
        StubProfile.by_name[username] = self

    @classmethod
    def from_username(cls, context, name):
        cls.lookups += 1
        if name not in cls.by_name:
            raise ProfileNotExistsException(name)
        profile = cls.by_name[name]
        if profile.fail == "lookup":
            raise TooManyRequestsException("429")
        return profile

    @classmethod
    def from_id(cls, context, id):
        cls.lookups += 1
        return next(p for p in cls.by_name.values() if p.userid == id)

    def get_followers(self):
        yield from self.fans

    def get_followees(self):
        for i, p in enumerate(self.follows):
            if self.fail == "midway" and i == 1:
                raise ConnectionException("connection reset")
            if self.fail == "checkpoint":
                raise QueryReturnedBadRequestException("checkpoint required")
            yield p


@pytest.fixture
def ig(monkeypatch):
    StubProfile.by_name, StubProfile.lookups = {}, 0
    monkeypatch.setattr(instagram, "Profile", StubProfile)
    loader = SimpleNamespace(context=SimpleNamespace(username="me"))
    names = ["me", "alice", "bob", "carol", "priv", "privf", "busy", "flaky", "stuck"]
    p = {n: StubProfile(n) for n in names}
    p["me"].is_private = True
    p["priv"].is_private = True
    p["privf"].is_private = p["privf"].followed_by_viewer = True
    p["bob"].is_private = True
    p["alice"].fans = [p["bob"], p["carol"], p["me"]]
    p["alice"].follows = [p["bob"], p["me"]]
    for name in ("me", "priv", "privf"):
        p[name].follows = [p["alice"]]
    p["busy"].fail = "lookup"
    p["flaky"].fail = "midway"
    p["flaky"].follows = [p["alice"], p["bob"]]
    p["stuck"].fail = "checkpoint"
    p["stuck"].follows = [p["alice"]]
    return instagram.InstaloaderSource(loader), p


def test_profile_mapping_and_ids(ig):
    source, p = ig
    alice = source.profile("alice")
    assert alice == Person(str(p["alice"].userid), "alice", 10, 20, False)
    assert source.viewer == "me"
    assert source.profile(alice.id).username == "alice"
    with pytest.raises(KeyError):
        source.profile("nobody_here")


def test_lists_keep_privacy_but_not_counts(ig):
    source, p = ig
    alice = source.profile("alice").id
    assert [x.username for x in source.followers(alice, 2)] == ["bob", "carol"]
    following = source.following(alice)
    assert following[0] == Person(str(p["bob"].userid), "bob", None, None, True)
    assert len(following) == 2


def test_private_accounts(ig):
    source, _ = ig
    with pytest.raises(PrivateAccount):
        source.following(source.profile("priv").id)
    assert [x.username for x in source.following(source.profile("privf").id)] == ["alice"]
    assert [x.username for x in source.following(source.profile("me").id)] == ["alice"]


def test_profiles_are_looked_up_once(ig):
    source, _ = ig
    alice = source.profile("alice").id
    before = StubProfile.lookups
    source.following(alice)
    source.followers(alice, 10)
    assert StubProfile.lookups == before


@pytest.mark.parametrize("name", ["busy", "flaky", "stuck"])
def test_instagram_errors_become_blocked(ig, name):
    source, _ = ig
    with pytest.raises(Blocked):
        source.following(source.profile(name).id) if name != "busy" else source.profile(name)


def test_blocked_keeps_what_was_fetched(ig):
    source, _ = ig
    cached = CachedSource(source, Store(":memory:"))
    alice = cached.profile("alice").id
    first = cached.following(alice)
    with pytest.raises(Blocked):
        cached.following(cached.profile("flaky").id)
    before = StubProfile.lookups
    assert cached.following(alice) == first and cached.has(alice)
    assert StubProfile.lookups == before


def test_pacer_sleeps_and_stops_at_the_cap():
    naps = []
    pacer = instagram.Pacer((3.0, 6.0), 2, sleep=naps.append, uniform=lambda a, b: (a + b) / 2)
    pacer.wait()
    pacer.wait()
    with pytest.raises(Blocked):
        pacer.wait()
    assert naps == [4.5, 4.5] and pacer.count == 2
    unlimited = instagram.Pacer((0.0, 0.0), None, sleep=naps.append)
    for _ in range(50):
        unlimited.wait()
    assert unlimited.count == 50


class FakeLoader:
    def __init__(self, user):
        self.user, self.saved, self.loaded = user, None, None

    def load_session(self, username, data):
        self.loaded = (username, data)

    def test_login(self):
        return self.user

    def save_session_to_file(self, path):
        self.saved = path
        Path(path).write_text("session", encoding="utf-8")


def test_session_lives_outside_the_project():
    project = Path(__file__).resolve().parents[1]
    assert project not in session.session_file("someone").resolve().parents


def test_login_with_sessionid(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "session_dir", lambda: tmp_path / "cfg")
    loader = FakeLoader("someone")
    path = session.login_with_sessionid("someone", "SECRET123", loader=loader)
    assert Path(loader.saved) == path and path.exists() and tmp_path in path.parents
    assert loader.loaded[0] == "someone" and loader.loaded[1]["sessionid"] == "SECRET123"
    encoded = FakeLoader("someone")
    session.login_with_sessionid("someone", ' "123%3Aab%3A13" ', loader=encoded)
    assert encoded.loaded[1]["sessionid"] == "123:ab:13" and encoded.loaded[1]["ds_user_id"] == "123"
    with pytest.raises(ValueError) as err:
        session.login_with_sessionid("someone", "SECRET123", loader=FakeLoader(None))
    assert "SECRET123" not in str(err.value)


class PasswordLoader(FakeLoader):
    def __init__(self, user, error=None, two_factor=False):
        super().__init__(user)
        self.error, self.two_factor, self.code = error, two_factor, None

    def login(self, username, password):
        if self.error:
            raise self.error
        if self.two_factor:
            raise TwoFactorAuthRequiredException("2FA required")

    def two_factor_login(self, code):
        self.code = code


def test_password_login(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "session_dir", lambda: tmp_path / "cfg")
    plain = PasswordLoader("someone")
    assert session.login_with_password("someone", "PASS123", lambda: "x", loader=plain).exists()
    twofa = PasswordLoader("someone", two_factor=True)
    session.login_with_password("someone", "PASS123", lambda: "654321", loader=twofa)
    assert twofa.code == "654321" and twofa.saved


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (BadCredentialsException("bad"), "Wrong username or password"),
        (ConnectionException("Login: Checkpoint required. challenge"), "confirm it is you"),
    ],
)
def test_password_login_errors_hide_secrets(tmp_path, monkeypatch, error, says):
    monkeypatch.setattr(session, "session_dir", lambda: tmp_path / "cfg")
    with pytest.raises(ValueError) as err:
        session.login_with_password("someone", "PASS123", lambda: "654321", loader=PasswordLoader("someone", error))
    assert says in str(err.value) and "PASS123" not in str(err.value)

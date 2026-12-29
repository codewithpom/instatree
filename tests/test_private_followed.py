"""Private accounts the logged-in account follows have readable lists; others stay closed."""

import pytest

from instatree.crawl import crawl
from instatree.models import Person, PrivateAccount
from instatree.store import CachedSource, Store
from instatree.web import error_for

VIEWER = "900"


class Login:
    """Hub 100 with fans 1..4. 2 and 3 are private; the viewer (900) follows 2 but not 3."""

    viewer_id = VIEWER

    def __init__(self):
        self.follows = {
            "100": {"1"}, "1": {"100", "2", "3"}, "2": {"100", "1", "4"}, "3": {"100", "1"},
            "4": {"100", "2"}, VIEWER: {"2", "4"},
        }  # fmt: skip
        self.private = {"2", "3"}
        self.allowed: set[str] = set()
        self.log: list[tuple[str, str]] = []

    def profile(self, key):
        id = key.removeprefix("user")
        return Person(id, f"user{id}", private=id in self.private)

    def allow_private(self, id):
        self.allowed.add(id)

    def _visible(self, id):
        # Instagram itself: a private list only for its own account or an accepted follower.
        if id in self.private and id != VIEWER and id not in self.follows[VIEWER]:
            raise PrivateAccount(id)
        # The web source refuses private lists it was not told to read.
        if id in self.private and id not in self.allowed:
            raise PrivateAccount(id)

    def following(self, id):
        self.log.append(("following", id))
        self._visible(id)
        return [Person(i, f"user{i}", private=i in self.private) for i in sorted(self.follows[id])]

    def followers(self, id, limit):
        self.log.append(("followers", id))
        self._visible(id)
        fans = sorted(i for i, f in self.follows.items() if id in f and i != VIEWER)
        return [Person(i, f"user{i}", private=i in self.private) for i in fans][:limit]


def test_followed_private_accounts_are_expanded(tmp_path):
    source, store = Login(), Store(tmp_path / "t.db")
    net = crawl(CachedSource(source, store), "user100", 10, mode="hub")
    assert "2" in net.expanded  # private, but followed by the login
    assert net.follows["2"] == {"100", "1", "4"}
    assert "3" not in net.expanded and "3" in net.private  # private and not followed
    assert ("following", "3") not in source.log  # never asked for
    assert source.log.count(("following", VIEWER)) == 1  # the login's own list, once
    assert store.has_list(VIEWER, "following")


def test_the_logins_list_is_reused_from_the_cache(tmp_path):
    path = tmp_path / "t.db"
    crawl(CachedSource(Login(), Store(path)), "user100", 10, mode="hub")
    again = Login()
    store = Store(path)
    store.put_person(Person("5", "user5", private=True))
    assert CachedSource(again, store).can_read("2")
    assert not CachedSource(again, store).can_read("5")
    assert ("following", VIEWER) not in again.log


def test_a_refusal_is_remembered(tmp_path):
    source, store = Login(), Store(tmp_path / "t.db")
    store.put_person(Person("2", "user2", private=True))
    cached = CachedSource(source, store)
    source.follows[VIEWER].discard("2")  # unfollowed since the login's list was saved
    cached._viewer_follows = {"2", "4"}
    with pytest.raises(PrivateAccount):
        cached.following("2")
    assert store.refused("2")
    assert not CachedSource(source, store).can_read("2")


def test_without_a_known_login_private_lists_stay_closed(tmp_path):
    source, store = Login(), Store(tmp_path / "t.db")
    source.viewer_id = None
    net = crawl(CachedSource(source, store), "user100", 10, mode="hub")
    assert not ({"2", "3"} & net.expanded)
    assert ("following", VIEWER) not in source.log


def test_instagram_refusal_is_private_not_blocked():
    error = error_for(400, '{"message": "Not authorized to view user", "status": "fail"}')
    assert isinstance(error, PrivateAccount)


def test_web_source_reads_a_private_list_only_once_allowed():
    from instatree.web import WebSource

    calls = []

    def get(url, params):
        calls.append(url)
        return {"users": [], "next_max_id": None}

    web = WebSource(get, "me", viewer_id=VIEWER)
    web.remember(Person("2", "user2", private=True))
    with pytest.raises(PrivateAccount):
        web.following("2")
    assert not calls
    web.allow_private("2")
    assert web.following("2") == []
    assert calls == ["https://www.instagram.com/api/v1/friendships/2/following/"]

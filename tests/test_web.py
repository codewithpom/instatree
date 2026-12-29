"""The website-endpoint source, with the HTTP layer replaced by a scripted fake (no network)."""

import pytest

from instatree.instagram import Pacer
from instatree.models import Blocked, Person, PrivateAccount
from instatree.store import CachedSource, Store
from instatree.web import WebSource, error_for

BASE = "https://www.instagram.com/api/v1"


def entry(id, name, private=False):
    return {"pk": id, "username": name, "is_private": private}


class FakeInstagram:
    """Answers the follower lists and profile pages, and logs every request."""

    def __init__(self):
        self.log = []
        self.ids = {"batch_page": 1, "secret": 2, "friendo": 3}
        fans = [entry(10 + i, f"fan{i}", private=i == 1) for i in range(7)]
        self.pages = {
            ("1", "followers"): [fans[:3], fans[3:6], fans[6:]],
            ("3", "following"): [[entry(1, "batch_page")]],
        }
        self.fail = None

    def get(self, url, params):
        self.log.append((url, dict(params)))
        if self.fail:
            raise self.fail
        id, kind = url.rstrip("/").split("/")[-2:]
        pages = self.pages[(id, kind)]
        page = int(params.get("max_id", 0))
        nxt = str(page + 1) if page + 1 < len(pages) else None
        return {"users": pages[page], "next_max_id": nxt}

    def page(self, url):
        self.log.append((url, {}))
        if self.fail:
            raise self.fail
        name = url.rstrip("/").split("/")[-1]
        if name not in self.ids:
            raise KeyError(name)
        return f'<html>..."page_id":"profilePage_{self.ids[name]}"...</html>'


def make(fake, pacer=None, page_size=3):
    return WebSource(fake.get, "me", pacer=pacer, page_size=page_size, page=fake.page)


@pytest.fixture
def ig():
    fake = FakeInstagram()
    naps = []
    pacer = Pacer((3.0, 6.0), None, sleep=naps.append, uniform=lambda a, b: a)
    return make(fake, pacer), fake, naps


def test_username_needs_one_page_load_and_ids_none(ig):
    source, fake, _ = ig
    assert source.profile("batch_page") == Person("1", "batch_page")
    assert fake.log == [("https://www.instagram.com/batch_page/", {})]
    assert source.profile("batch_page").id == "1"
    assert source.profile("1").username == "batch_page"
    assert source.profile("77") == Person("77", "77")
    assert len(fake.log) == 1, "no profile endpoint is ever called"
    with pytest.raises(KeyError):
        source.profile("nobody_here")


def test_lists_page_through_and_stop_at_limit(ig):
    source, fake, naps = ig
    fans = source.followers("1", 100)
    assert [p.username for p in fans] == [f"fan{i}" for i in range(7)]
    assert fans[1] == Person("11", "fan1", None, None, True)
    assert [c[0] for c in fake.log] == [f"{BASE}/friendships/1/followers/"] * 3
    assert [c[1].get("max_id") for c in fake.log] == [None, "1", "2"]
    assert all(c[1]["count"] == 3 for c in fake.log)
    assert len(naps) == len(fake.log) and set(naps) == {3.0}
    assert source.profile("fan0").id == "10", "names seen in lists need no page load"
    assert len(fake.log) == 3

    fake.log.clear()
    assert len(source.followers("1", 4)) == 4
    assert len(fake.log) == 2


def test_private_accounts_from_lists_are_skipped(ig):
    source, fake, _ = ig
    source.followers("1", 100)
    before = len(fake.log)
    with pytest.raises(PrivateAccount):
        source.following("11")
    assert len(fake.log) == before
    assert [p.username for p in source.following("3")] == ["batch_page"]


def test_blocked_keeps_what_was_fetched(ig):
    source, fake, _ = ig
    cached = CachedSource(source, Store(":memory:"))
    page = cached.profile("batch_page").id
    fans = cached.followers(page, 100)
    fake.fail = Blocked("feedback_required")
    with pytest.raises(Blocked):
        cached.following("3")
    assert cached.followers(page, 100) == fans


def test_request_cap():
    fake = FakeInstagram()
    source = make(fake, Pacer((0, 0), 2, sleep=lambda s: None))
    source.profile("batch_page")
    with pytest.raises(Blocked):
        source.followers("1", 100)
    assert len(fake.log) == 2


@pytest.mark.parametrize(
    ("status", "text", "kind"),
    [
        (200, '{"users": [], "status": "ok"}', None),
        (200, '{"status": "fail", "message": "feedback_required"}', Blocked),
        (400, '{"message": "feedback_required", "status": "fail"}', Blocked),
        (400, '{"message": "checkpoint_required"}', Blocked),
        (401, "", Blocked),
        (403, '{"message": "login_required"}', Blocked),
        (429, "Please wait a few minutes before you try again.", Blocked),
        (500, "", Blocked),
        (404, "", KeyError),
    ],
)
def test_error_mapping(status, text, kind):
    error = error_for(status, text)
    assert (error is None) if kind is None else isinstance(error, kind)


def test_blocked_run_renders_from_a_countless_cache(ig):
    source, fake, _ = ig
    cached = CachedSource(source, Store(":memory:"))
    cached.followers(cached.profile("batch_page").id, 100)
    fake.fail = Blocked("request cap reached")
    assert cached.profile("batch_page").id == "1"


def test_countless_profile_keeps_the_listed_username():
    fake = FakeInstagram()
    store = Store(":memory:")
    CachedSource(make(fake), store).followers("1", 100)
    fresh = CachedSource(make(fake), store)  # a new run knows no names
    assert fresh.profile("10").username == "fan0"

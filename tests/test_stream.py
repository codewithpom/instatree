"""Lists saved page by page: partial lists, resuming from a cursor, refreshing, profiles on demand."""

import pytest

from instatree.models import Blocked, Person
from instatree.store import CachedSource, Store
from instatree.web import WebSource


class Paged:
    """`a` follows ten people, served three per page; can be told to fail on a page."""

    def __init__(self):
        self.lists = {"a": [f"p{i}" for i in range(10)]}
        self.calls = []
        self.fail_on = None

    def profile(self, key):
        return Person(key, key)

    def following(self, id, on_page=None, cursor=None):
        return self._pages(id, on_page, cursor)

    def followers(self, id, limit, on_page=None, cursor=None):
        return self._pages(id, on_page, cursor)[:limit]

    def _pages(self, id, on_page, cursor):
        names, start, people = self.lists[id], int(cursor or 0), []
        for page in range(start, (len(names) + 2) // 3):
            self.calls.append((id, page))
            if page == self.fail_on:
                raise Blocked("feedback_required")
            chunk = [Person(n, n) for n in names[page * 3 : page * 3 + 3]]
            people += chunk
            nxt = str(page + 1) if (page + 1) * 3 < len(names) else None
            if on_page:
                on_page(chunk, nxt)
        return people


class Offline:
    def profile(self, key):
        raise Blocked("offline")

    def following(self, id, on_page=None, cursor=None):
        raise Blocked("offline")

    def followers(self, id, limit, on_page=None, cursor=None):
        raise Blocked("offline")


def names(people):
    return sorted(p.id for p in people)


def test_pages_are_reported_as_they_arrive():
    seen = []
    people = CachedSource(Paged(), Store(":memory:")).following("a", on_page=lambda page, cursor: seen.append(
        (names(page), cursor)))
    assert len(people) == 10
    assert seen[0] == (["p0", "p1", "p2"], "1") and seen[-1] == (["p9"], None)


def test_a_block_keeps_pages_and_resumes_from_the_cursor():
    source, store = Paged(), Store(":memory:")
    source.fail_on = 2
    with pytest.raises(Blocked):
        CachedSource(source, store).following("a")
    assert names(CachedSource(Offline(), store, partial=True).following("a")) == [f"p{i}" for i in range(6)]
    with pytest.raises(Blocked):
        CachedSource(Offline(), store).following("a")

    source.fail_on, source.calls = None, []
    assert len(CachedSource(source, store).following("a")) == 10
    assert source.calls == [("a", 2), ("a", 3)], "resumed at the saved cursor"
    assert len(CachedSource(Offline(), store).following("a")) == 10


def test_fresh_refetch_adds_new_people_and_keeps_the_rest():
    source, store = Paged(), Store(":memory:")
    CachedSource(source, store).following("a")
    source.lists["a"] = ["p0", "p1", "new"]
    assert names(CachedSource(source, store).following("a")) == [f"p{i}" for i in range(10)], "cached"
    CachedSource(source, store).following("a", fresh=True)
    # Instagram's lists leave people out, so a shorter list never removes anyone.
    assert names(CachedSource(Offline(), store).following("a")) == ["new"] + [f"p{i}" for i in range(10)]


def test_forced_profile_reloads_the_page():
    calls = []

    class Profiles(Paged):
        def details(self, id):
            calls.append(id)
            return Person(id, id, bio=f"bio {len(calls)}")

    store = Store(":memory:")
    cached = CachedSource(Profiles(), store)
    assert cached.details("a").bio == "bio 1"
    assert cached.details("a").bio == "bio 1"
    assert cached.details("a", force=True).bio == "bio 2"
    assert store.person("a").bio == "bio 2"


PAGE = (
    '<meta property="og:image" content="https://scontent.cdninstagram.com/v/p.jpg?a=1&amp;b=2">'
    '<meta property="og:description" content="10 Followers, 20 Following, 3 Posts - See Instagram photos and'
    ' videos from Hidden One (&#064;hidden)">"page_id":"profilePage_42"'
)


def test_page_gives_picture_and_works_for_private_people():
    def get(url, params):
        return {"users": [{"pk": 42, "username": "hidden", "is_private": True}]}

    source = WebSource(get, "me", page=lambda url: PAGE)
    source.followers("1", 10)
    person = source.details("42")
    assert person.pic_url == "https://scontent.cdninstagram.com/v/p.jpg?a=1&b=2"
    assert (person.followers, person.following, person.private) == (10, 20, True)


def test_web_lists_call_back_once_per_page_and_start_at_a_cursor():
    log = []

    def get(url, params):
        log.append(params.get("max_id"))
        page = int(params.get("max_id") or 0)
        return {"users": [{"pk": page, "username": f"u{page}"}], "next_max_id": str(page + 1) if page < 2 else None}

    seen = []
    people = WebSource(get, "me").following("1", on_page=lambda page, cursor: seen.append(cursor), cursor="1")
    assert [p.id for p in people] == ["1", "2"]
    assert log == ["1", "2"] and seen == ["2", None]

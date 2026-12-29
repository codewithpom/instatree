"""Follower search sweeps that recover people Instagram leaves out of the list."""

import pytest

from instatree.models import Blocked, Person
from instatree.store import SWEEP_QUERIES, CachedSource, Store
from instatree.web import WebSource


class Hidden:
    """Page `1` lists a0 and b0, but searching also finds the hidden a1 and z9."""

    def __init__(self):
        self.listed = ["a0", "b0"]
        self.everyone = ["a0", "a1", "b0", "z9"]
        self.queries = []
        self.fail_at = None

    def profile(self, key):
        return Person(key, key)

    def following(self, id):
        return []

    def followers(self, id, limit):
        return [Person(n, n) for n in self.listed][:limit]

    def search_followers(self, id, query):
        self.queries.append(query)
        if query == self.fail_at:
            raise Blocked("feedback_required")
        return [Person(n, n) for n in self.everyone if query in n]


def test_queries_cover_letters_digits_and_symbols():
    assert len(SWEEP_QUERIES) == 38
    assert {"a", "z", "0", "9", "_", "."} <= set(SWEEP_QUERIES)


def test_sweep_adds_hidden_followers_and_reports_progress():
    source, store = Hidden(), Store(":memory:")
    cached = CachedSource(source, store)
    cached.followers("1", 100)
    seen = []
    new = cached.sweep_followers("1", on_query=lambda q, i, total, found: seen.append((q, i, total, found)))
    assert new == {"a1", "z9"}
    assert names(cached.followers("1", 100)) == ["a0", "a1", "b0", "z9"]
    assert source.queries == list(SWEEP_QUERIES)
    assert seen[0][1:3] == (1, 38) and seen[-1] == (".", 38, 38, 2)


def test_sweep_never_removes_and_a_second_sweep_finds_nothing_new():
    source, store = Hidden(), Store(":memory:")
    cached = CachedSource(source, store)
    cached.followers("1", 100)
    cached.sweep_followers("1")
    source.everyone = ["a1"]
    assert cached.sweep_followers("1") == set()
    assert names(cached.followers("1", 100)) == ["a0", "a1", "b0", "z9"]


def test_a_block_keeps_what_the_sweep_found():
    source, store = Hidden(), Store(":memory:")
    cached = CachedSource(source, store)
    cached.followers("1", 100)
    source.fail_at = "c"
    with pytest.raises(Blocked):
        cached.sweep_followers("1")
    assert "a1" in names(cached.followers("1", 100))


def test_sources_without_search_are_skipped():
    class Plain:
        def profile(self, key):
            return Person(key, key)

    assert CachedSource(Plain(), Store(":memory:")).sweep_followers("1") == set()


def test_web_search_sends_the_query_and_reads_entries():
    calls = []

    def get(url, params):
        calls.append((url, dict(params)))
        return {"users": [{"pk": 5, "username": "hidden_one"}], "status": "ok"}

    people = WebSource(get, "me").search_followers("1", "h")
    assert [p.username for p in people] == ["hidden_one"]
    url, params = calls[0]
    assert url.endswith("/friendships/1/followers/")
    assert params["query"] == "h" and params["search_surface"] == "follow_list_page"


def names(people):
    return sorted(p.id for p in people)

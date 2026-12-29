"""Crawling, caching, merging and rendering, on fake networks."""

import json
from collections import Counter
from itertools import combinations

import pytest

from instatree.crawl import crawl
from instatree.fake import make_fake
from instatree.models import Person, PrivateAccount
from instatree.render import to_json, write_html
from instatree.score import score_links
from instatree.store import CachedSource, Store
from instatree.tree import build_tree, find_roles


class TinySource:
    """Everyone's follows written out by hand; records each call."""

    def __init__(self, follows: dict[str, str], private=(), sizes=None):
        self.follows = {i: set(f.split()) for i, f in follows.items()}
        self.private, self.sizes, self.log = set(private), sizes or {}, []

    def profile(self, key):
        self.log.append(("profile", key))
        return Person(key, key, self.sizes.get(key, 100), len(self.follows[key]), key in self.private)

    def followers(self, id, limit):
        self.log.append(("followers", id))
        return [Person(i, i) for i in sorted(self.follows) if id in self.follows[i]][:limit]

    def following(self, id):
        self.log.append(("following", id))
        if id in self.private:
            raise PrivateAccount(id)
        return [Person(i, i) for i in sorted(self.follows[id])]


def cached(source, path=":memory:"):
    return CachedSource(source, Store(path))


@pytest.fixture(scope="module")
def fake():
    return make_fake()


@pytest.fixture(scope="module")
def full(fake):
    return crawl(cached(fake), fake.hub_username, budget=1000)


def test_auto_mode():
    fans = {f"f{i}": "s" for i in range(4)}
    assert crawl(cached(TinySource({"s": "f0", **fans})), "s", 0).mode == "hub"
    assert crawl(cached(TinySource({"s": "f0 f1 f2", **fans})), "s", 0).mode == "person"
    assert crawl(cached(TinySource({"s": "f0 f1 f2", **fans})), "s", 0, mode="hub").mode == "hub"
    with pytest.raises(ValueError):
        crawl(cached(TinySource({"s": ""})), "s", 0, mode="nope")


def test_budget_and_resume_without_refetching(tmp_path):
    db = tmp_path / "c.db"
    source = make_fake()
    first = crawl(cached(source, db), source.hub_username, budget=20)
    assert len(first.expanded) == 21  # the seed is free; privacy shows in lists, so private accounts cost nothing
    calls = source.calls
    again = crawl(cached(source, db), source.hub_username, budget=0)
    assert source.calls == calls
    assert again.expanded == first.expanded and again.private == first.private
    more = crawl(cached(source, db), source.hub_username, budget=20)
    assert len(more.expanded) == 41
    assert first.expanded <= more.expanded


def test_goes_deep_and_expands_big_accounts():
    chain = [f"p{i}" for i in range(8)]
    follows = {p: " ".join(chain[max(0, i - 1) : i] + chain[i + 1 : i + 2]) for i, p in enumerate(chain)}
    source = TinySource(follows, sizes={"p3": 1_000_000})
    net = crawl(cached(source), "p0", budget=20)
    assert net.expanded == set(chain)
    assert net.people["p3"].followers == 1_000_000
    assert [c for c in source.log if c[0] == "followers"] == [("followers", "p0")]


def test_strong_links_are_expanded_first():
    source = TinySource({"s": "a z", "a": "s", "z": "", "b": "s"})
    assert crawl(cached(source), "s", budget=1, mode="person").expanded == {"s", "a"}


@pytest.mark.parametrize(("votes", "expanded"), [(4, False), (5, True)])
def test_hub_outsider_needs_five_votes(votes, expanded):
    fans = {f"f{i}": "s out" if i < votes else "s" for i in range(8)}
    net = crawl(cached(TinySource({"s": "", "out": "", **fans})), "s", budget=50, mode="hub")
    assert ("out" in net.expanded) is expanded
    assert "out" in net.people


def test_private_is_unknown_not_friendless():
    source = TinySource({"s": "a p", "a": "s p", "p": "s a"}, private=["p"])
    src = cached(source)
    net = crawl(src, "s", budget=10, mode="person")
    assert net.private == {"p"} and "p" not in net.expanded
    link = next(k for k in score_links(net) if {k.a, k.b} == {"a", "p"})
    assert link.kind == "unconfirmed"
    calls = len(source.log)
    assert crawl(src, "s", budget=10, mode="person").private == {"p"}
    assert len(source.log) == calls


def test_fake_network_is_deterministic_and_realistic(fake):
    other = make_fake()
    assert other.follows == fake.follows and other.people == fake.people
    hub = fake.profile(fake.hub_username)
    assert len(fake.followers(hub.id, 5000)) == 139
    assert all(p.following >= len(fake.follows.get(i, ())) for i, p in fake.people.items())


def test_full_run_recovers_groups_and_outsiders(fake, full):
    assert full.mode == "hub"
    hub_fans = {i for i, f in fake.follows.items() if full.seed in f}
    outsiders = set().union(*fake.groups) - hub_fans
    assert outsiders and outsiders <= full.expanded
    links = score_links(full)
    assert all(0 <= k.score <= 100 for k in links)
    parents = build_tree(full, links)
    assert set(parents) == set(full.people)

    found = find_roles(full, links)["groups"]
    planted = {m: g for g, members in enumerate(fake.groups) for m in members if m in found}
    same = [(planted[a] == planted[b], found[a] == found[b]) for a, b in combinations(sorted(planted), 2)]
    tally = Counter(same)
    assert tally[True, True] / (tally[True, True] + tally[True, False]) > 0.8
    assert tally[True, True] / (tally[True, True] + tally[False, True]) > 0.8


def test_merge_matches_by_id_and_keeps_counts(tmp_path):
    source = TinySource({"s": "a", "a": "s", "p": ""}, private=["p"])
    src = cached(source)
    src.profile("a")
    with pytest.raises(PrivateAccount):
        src.following("p")
    export = tmp_path / "me.json"
    people = [{"id": "p", "username": "p"}, {"id": "a", "username": "a"}]
    export.write_text(json.dumps({"people": people, "follows": {"p": ["a"]}}))
    assert src.store.merge(export) == 1
    calls = len(source.log)
    assert [p.id for p in src.following("p")] == ["a"]
    assert src.profile("a").followers == 100
    assert len(source.log) == calls


def test_merged_private_account_is_used_by_crawl(tmp_path):
    source = TinySource({"s": "p", "p": "s a", "a": "p"}, private=["p"])
    src = cached(source)
    export = tmp_path / "me.json"
    people = [{"id": i, "username": i, "private": i == "p"} for i in "spa"]
    export.write_text(json.dumps({"people": people, "follows": {"p": ["s", "a"]}}))
    src.store.merge(export)
    net = crawl(src, "s", budget=10, mode="person")
    assert "p" in net.expanded and net.follows["p"] == {"s", "a"}


def test_html_is_safe_and_complete(tmp_path, full):
    links = score_links(full)
    data = to_json(full, links, build_tree(full, links), find_roles(full, links))
    assert len(data["nodes"]) == len(full.people) and len(data["links"]) == len(links)
    data["nodes"][0]["username"] = "</script><script>alert(1)</script>"
    page = tmp_path / "index.html"
    write_html(data, page)
    html = page.read_text(encoding="utf-8")
    assert "</script><script>alert(1)" not in html
    body = html.split('id="data"', 1)[1].split(">", 1)[1].split("</script>", 1)[0]
    assert json.loads(body) == json.loads(json.dumps(data))

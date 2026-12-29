"""Richer people: stored names, pictures and bios, profile pages, pinned people."""

import sqlite3

from instatree.crawl import crawl
from instatree.models import Blocked, Person
from instatree.render import to_json, write_html
from instatree.score import score_links
from instatree.store import CachedSource, Store
from instatree.tree import build_tree, find_roles
from instatree.web import WebSource

PAGE = (
    '<html><meta property="og:description" content="1,234 Followers, 56 Following, 7 Posts - '
    'See Instagram photos and videos from Test Person (&#064;tester)">'
    '<script>{"user":{"biography":"hello \\u003Cb\\u003E world","username":"tester"}}</script></html>'
)


class Hub:
    """A hub `s` with members m1..m3 who follow each other, and an outsider `x` only m1 follows."""

    def __init__(self):
        self.follows = {"s": set(), "m1": {"s", "m2", "m3", "x"}, "m2": {"s", "m1"}, "m3": {"s", "m1"},
                        "x": {"m1"}}
        self.log = []

    def profile(self, key):
        return Person(key, key, 100, len(self.follows[key]))

    def followers(self, id, limit):
        self.log.append(("followers", id))
        return [Person(i, i) for i in sorted(self.follows) if id in self.follows[i]][:limit]

    def following(self, id):
        self.log.append(("following", id))
        return [Person(i, i) for i in sorted(self.follows[id])]

    def details(self, id):
        self.log.append(("details", id))
        return Person(id, id, 10, 20, bio=f"bio of {id}")


class Offline:
    def profile(self, key):
        raise Blocked("offline")

    def followers(self, id, limit):
        raise Blocked("offline")

    def following(self, id):
        raise Blocked("offline")


def test_old_database_is_migrated_in_place(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.executescript(
            "CREATE TABLE people (id TEXT PRIMARY KEY, username TEXT NOT NULL, followers INTEGER,"
            " following INTEGER, private INTEGER NOT NULL DEFAULT 0);"
            "CREATE TABLE follows (owner TEXT NOT NULL, target TEXT NOT NULL, PRIMARY KEY (owner, target));"
            "CREATE TABLE fetched (kind TEXT NOT NULL, id TEXT NOT NULL, cap INTEGER NOT NULL,"
            " PRIMARY KEY (kind, id));"
            "INSERT INTO people VALUES ('1', 'old_name', 5, 6, 0);"
        )
    store = Store(path)
    assert store.person("1") == Person("1", "old_name", 5, 6, False)
    store.put_person(Person("1", "old_name", full_name="Old Name"))
    assert Store(path).person("1").full_name == "Old Name"


def test_known_values_are_never_wiped():
    store = Store(":memory:")
    store.put_person(Person("1", "a", 10, 20, full_name="A", pic_url="https://p/1", bio="hi", verified=True))
    store.put_person(Person("1", "a"))
    assert store.person("1") == Person("1", "a", 10, 20, False, "A", "https://p/1", "hi", True)
    store.put_person(Person("1", "a", pic_url="https://p/2"))
    assert store.person("1").pic_url == "https://p/2"


def test_pins():
    store = Store(":memory:")
    assert store.pinned() == set()
    store.pin("7")
    store.pin("7")
    store.pin("8")
    assert store.pinned() == {"7", "8"}


def test_list_entries_keep_name_picture_and_badge():
    def get(url, params):
        return {"users": [{"pk": 5, "username": "e", "full_name": "E Five", "is_private": False,
                           "is_verified": True, "profile_pic_url": "https://scontent.cdninstagram.com/e.jpg"}]}

    [person] = WebSource(get, "me").followers("1", 10)
    assert person == Person("5", "e", None, None, False, "E Five", "https://scontent.cdninstagram.com/e.jpg",
                            None, True)


def test_profile_page_gives_counts_name_and_bio():
    pages = {"https://www.instagram.com/tester/": PAGE}
    source = WebSource(lambda url, params: {"users": [{"pk": 9, "username": "tester"}]}, "me",
                       page=pages.__getitem__)
    source.followers("1", 10)
    person = source.details("9")
    assert (person.followers, person.following) == (1234, 56)
    assert person.full_name == "Test Person"
    assert person.bio == "hello <b> world"

    short = PAGE.replace("1,234 Followers", "1.2K Followers").replace('"biography"', '"other"')
    source = WebSource(lambda url, params: {"users": [{"pk": 9, "username": "tester"}]}, "me",
                       page=lambda url: short)
    source.followers("1", 10)
    person = source.details("9")
    assert person.followers == 1200 and person.bio is None


def test_a_page_without_profile_data_gives_none():
    source = WebSource(lambda url, params: {"users": [{"pk": 9, "username": "tester"}]}, "me",
                       page=lambda url: "<html>nothing</html>")
    source.followers("1", 10)
    assert source.details("9") is None
    assert source.details("404404") is None, "an unknown id costs no request"


def test_details_are_fetched_once_and_stored():
    hub, store = Hub(), Store(":memory:")
    assert CachedSource(hub, store).details("m1").bio == "bio of m1"
    assert CachedSource(hub, store).details("m1").bio == "bio of m1"
    assert hub.log.count(("details", "m1")) == 1
    assert store.person("m1").bio == "bio of m1"


def test_crawl_loads_details_of_each_expanded_person():
    hub = Hub()
    net = crawl(CachedSource(hub, Store(":memory:")), "s", 10, mode="hub")
    for id in net.expanded - {"s"}:
        assert hub.log.count(("details", id)) == 1
        assert net.people[id].bio == f"bio of {id}"


def test_pinned_outsider_is_expanded_and_stays_expanded_offline():
    store = Store(":memory:")
    live = crawl(CachedSource(Hub(), store), "s", 10, mode="hub", include={"x"})
    assert "x" in live.expanded
    offline = crawl(CachedSource(Offline(), store), "s", 10**9, mode="hub", include={"x"})
    assert "x" in offline.expanded
    assert "x" not in crawl(CachedSource(Offline(), store), "s", 10**9, mode="hub").expanded


def test_rendered_nodes_carry_new_fields_safely(tmp_path):
    hub = Hub()
    net = crawl(CachedSource(hub, Store(":memory:")), "s", 10, mode="hub")
    net.people["m1"].bio = "</script><script>alert(1)</script>"
    links = score_links(net)
    data = to_json(net, links, build_tree(net, links), find_roles(net, links), pinned={"m1"})
    node = next(n for n in data["nodes"] if n["id"] == "m1")
    assert {"full_name", "pic_url", "verified", "bio", "pinned"} <= node.keys()
    assert node["pinned"] is True and data["live"] is False
    write_html(data, tmp_path / "p.html")
    assert "</script><script>alert" not in (tmp_path / "p.html").read_text(encoding="utf-8")

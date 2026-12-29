"""The live server, on a loopback port with fake sources (no Instagram)."""

import json
import queue
import threading
import time
import urllib.error
import urllib.request

import pytest

from instatree.crawl import crawl
from instatree.models import Blocked, Person
from instatree.serve import make_server
from instatree.store import CachedSource, Store

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Batch:
    """Hub 100 with members 1..5 (5 is private); lists come two per page."""

    def __init__(self):
        self.follows = {"100": set(), "1": {"100", "2", "3"}, "2": {"100", "1"}, "3": {"100", "1"},
                        "4": {"100", "1", "2", "3"}, "5": {"100"}, "6": {"1"}}
        self.log = []
        self.gate = None
        self.fail = None

    def profile(self, key):
        id = key.removeprefix("user")
        return Person(id, f"user{id}", private=id == "5")

    def details(self, id):
        self.log.append(("details", id))
        return Person(id, f"user{id}", 10, 20, id == "5", bio=f"bio of {id}")

    def lookup(self, username):
        id = username.removeprefix("user")
        if id not in self.follows:
            raise KeyError(username)
        return self.details(id)

    def following(self, id, on_page=None, cursor=None):
        return self._pages(id, "following", sorted(self.follows[id]), on_page, cursor)

    def followers(self, id, limit, on_page=None, cursor=None):
        fans = sorted(i for i in self.follows if id in self.follows[i])
        return self._pages(id, "followers", fans, on_page, cursor)[:limit]

    def _pages(self, id, kind, ids, on_page, cursor):
        self.log.append((kind, id))
        if self.gate:
            self.gate.wait(5)
        if self.fail:
            raise self.fail
        people = []
        for start in range(int(cursor or 0), len(ids), 2):
            chunk = [Person(i, f"user{i}", private=i == "5") for i in ids[start : start + 2]]
            people += chunk
            if on_page:
                on_page(chunk, str(start + 2) if start + 2 < len(ids) else None)
        return people


class Events:
    """Collects Server-Sent Events from /api/events in a background thread."""

    def __init__(self, base):
        self.items = queue.Queue()
        self.seen = []
        self.response = OPENER.open(base + "/api/events", timeout=15)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        name, data = None, []
        try:
            for raw in self.response:
                line = raw.decode().rstrip("\r\n")
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line and name:
                    self.items.put((name, json.loads("\n".join(data))))
                    name, data = None, []
        except Exception:  # noqa: BLE001, S110 - the stream closes when the test ends
            pass

    def wait(self, name, check=lambda data: True, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                event = self.items.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                break
            self.seen.append(event)
            if event[0] == name and check(event[1]):
                return event[1]
        raise AssertionError(f"no {name} event; saw {[e[0] for e in self.seen]}")


@pytest.fixture
def live(tmp_path):
    path, source = tmp_path / "t.db", Batch()
    store = Store(path)
    crawl(CachedSource(source, store), "user100", 0, mode="hub")
    store.put_person(Person("7", "pic_ok", pic_url="https://scontent-x.cdninstagram.com/7.jpg"))
    store.put_person(Person("8", "pic_bad", pic_url="https://evil.example.com/8.jpg"))
    fetched = []

    def fetch(url):
        fetched.append(url)
        return b"\xff\xd8jpeg"

    server = make_server(store, "user100", "hub", lambda: source, 0, tmp_path / "pics", fetch=fetch)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, source, path, fetched
    if source.gate:
        source.gate.set()
    server.shutdown()
    server.server_close()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                     headers={"content-type": "application/json"})
    try:
        with OPENER.open(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def node(graph, id):
    return next((n for n in graph["nodes"] if n["id"] == id), None)


def test_page_and_graph(live):
    base, *_ = live
    status, page = call(base + "/")
    assert status == 200 and b'"live":true' in page
    status, graph = call(base + "/api/graph")
    assert status == 200 and json.loads(graph)["live"] is True


def test_expand_streams_pages_then_finishes(live):
    base, source, path, _ = live
    events = Events(base)
    status, body = call(base + "/api/expand", {"id": "4"})
    assert status == 202 and json.loads(body)["queued"] is True
    progress = events.wait("progress", lambda d: d["step"] == "following")
    assert progress["id"] == "4" and progress["page"] >= 1
    events.wait("graph")
    events.wait("done", lambda d: d["id"] == "4" and d["action"] == "expand")
    graph = json.loads(call(base + "/api/graph")[1])
    assert node(graph, "4")["expanded"] and node(graph, "4")["pinned"]
    assert node(graph, "4")["bio"] == "bio of 4", "an expand always loads the profile"
    assert ("details", "4") in source.log and ("followers", "4") in source.log
    assert "4" in Store(path).pinned()


def test_jobs_queue_and_duplicates_are_ignored(live):
    base, source, *_ = live
    source.gate = threading.Event()
    events = Events(base)
    assert json.loads(call(base + "/api/expand", {"id": "4"})[1])["queued"] is True
    assert json.loads(call(base + "/api/expand", {"id": "4"})[1])["queued"] is False
    assert json.loads(call(base + "/api/expand", {"id": "3"})[1])["queued"] is True
    jobs = events.wait("queue", lambda d: len(d["jobs"]) == 2)["jobs"]
    assert [job["id"] for job in jobs] == ["4", "3"]
    source.gate.set()
    events.wait("done", lambda d: d["id"] == "3")


def test_a_block_reports_and_keeps_what_was_saved(live):
    base, source, path, _ = live
    source.fail = Blocked("feedback_required")
    events = Events(base)
    call(base + "/api/expand", {"id": "4"})
    error = events.wait("error")
    assert "saved" in error["message"].lower()
    assert "4" not in Store(path).pinned()


def test_bad_requests(live):
    base, *_ = live
    assert call(base + "/api/expand", {"id": "999"})[0] == 404
    assert call(base + "/api/profile", {"id": "999"})[0] == 404
    assert call(base + "/api/add", {"username": "no spaces!"})[0] == 400


def test_profile_loads_a_private_persons_bio(live):
    base, _, path, _ = live
    events = Events(base)
    assert call(base + "/api/profile", {"id": "5"})[0] == 202
    events.wait("done", lambda d: d["id"] == "5" and d["action"] == "profile")
    assert Store(path).person("5").bio == "bio of 5"


def test_add_by_username(live):
    base, *_ = live
    events = Events(base)
    assert call(base + "/api/add", {"username": "@user_nobody"})[0] in (202, 400)
    call(base + "/api/add", {"username": "user_nobody"})
    assert "not found" in events.wait("error")["message"].lower()
    call(base + "/api/add", {"username": "user6"})
    events.wait("done", lambda d: d["action"] in ("add", "expand"))
    graph = json.loads(call(base + "/api/graph")[1])
    assert node(graph, "6") and node(graph, "6")["pinned"]


def test_refresh_finds_a_new_follower_of_the_page(live):
    base, source, *_ = live
    source.follows["9"] = {"100"}
    events = Events(base)
    assert node(json.loads(call(base + "/api/graph")[1]), "9") is None
    assert call(base + "/api/refresh", {"id": "100"})[0] == 202
    events.wait("done", lambda d: d["id"] == "100")
    assert node(json.loads(call(base + "/api/graph")[1]), "9") is not None


def test_pictures_only_from_instagram_and_cached(live):
    base, _, _, fetched = live
    assert call(base + "/pic/8")[0] == 404
    assert call(base + "/pic/abc")[0] == 404
    assert call(base + "/pic/9")[0] == 404
    status, body = call(base + "/pic/7")
    assert status == 200 and body == b"\xff\xd8jpeg"
    assert call(base + "/pic/7")[1] == b"\xff\xd8jpeg"
    assert fetched == ["https://scontent-x.cdninstagram.com/7.jpg"]


def test_gender_corrections(live):
    base, _, path, _ = live
    events = Events(base)
    events.wait("queue")
    assert call(base + "/api/gender", {"id": "1", "gender": "female"})[0] == 200
    graph = events.wait("graph", lambda g: node(g, "1")["gender_from"] == "fix")
    assert node(graph, "1")["gender"] == "female"
    assert Store(path).gender_fixes() == {"1": "female"}
    assert call(base + "/api/gender", {"id": "1", "gender": None})[0] == 200
    assert Store(path).gender_fixes() == {}
    assert call(base + "/api/gender", {"id": "1", "gender": "other"})[0] == 400
    assert call(base + "/api/gender", {"id": "404", "gender": "male"})[0] == 404
    assert call(base + "/api/gender", ["not", "an", "object"])[0] == 400

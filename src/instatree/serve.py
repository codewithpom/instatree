"""The viewer on 127.0.0.1, with live expansion and cached profile pictures."""

import json
import queue
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import requests
from platformdirs import user_cache_dir

from instatree.cli import graph_data, offline_network
from instatree.config import DEFAULT
from instatree.models import Blocked, Person, PrivateAccount, Source
from instatree.render import render_html
from instatree.store import NO_LIMIT, CachedSource, Store

HOST = "127.0.0.1"
PIC_DIR = Path(user_cache_dir("instatree")) / "pics"
PIC_HOSTS = (".cdninstagram.com", ".fbcdn.net")
MAX_PIC_BYTES = 2_000_000
GRAPH_EVERY = 1.5  # seconds between graph events while pages arrive
KEEP_ALIVE = 15.0
_USERNAME = re.compile(r"[A-Za-z0-9._]{1,30}")
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"


def fetch_picture(url: str) -> bytes:
    """Download one picture. Redirects are refused: they could leave the allowed hosts."""
    with requests.get(
        url, headers={"user-agent": _USER_AGENT}, timeout=20, stream=True, allow_redirects=False
    ) as response:
        if response.status_code != 200:
            raise ValueError("picture not available")
        data = b""
        for chunk in response.iter_content(65536):
            data += chunk
            if len(data) > MAX_PIC_BYTES:
                raise ValueError("picture too large")
        return data


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    # Backslashes are read differently by different URL parsers.
    return "\\" not in url and parts.scheme == "https" and (parts.hostname or "").endswith(PIC_HOSTS)


@dataclass
class _Job:
    action: str  # "expand" | "profile" | "refresh" | "add" | "sweep"
    id: str | None  # unknown for "add" until the username is looked up
    username: str

    def key(self) -> tuple[str, str]:
        return self.action, self.username.lower() if self.action == "add" else self.id

    def data(self) -> dict:
        return {"id": self.id, "username": self.username, "action": self.action}


def _event(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


def _message(error: Exception) -> str:
    if isinstance(error, Blocked):
        reason = re.sub(r"https?://\S+", "(url)", str(error))
        return f"Instagram stopped us: {reason}. Everything fetched so far is saved."
    if isinstance(error, PrivateAccount):
        return "private: lists hidden"
    if isinstance(error, KeyError):
        return "not found"
    # The type only: messages can quote headers or URLs.
    return f"request failed: {type(error).__name__}"


class _App:
    """What the routes do, and the one worker that talks to Instagram.

    Each use opens its own store: SQLite connections stay in one thread.
    """

    def __init__(
        self,
        db_path: str,
        seed: str,
        mode: str,
        source_factory: Callable[[], Source],
        pic_dir: Path,
        fetch: Callable[[str], bytes],
    ) -> None:
        self.db_path, self.seed, self.mode = db_path, seed, mode
        self.source_factory, self.pic_dir, self.fetch = source_factory, pic_dir, fetch
        self.source: Source | None = None  # opened by the first job, so the request cap spans the run
        self.lock = threading.Condition()  # guards jobs and clients
        self.jobs: list[_Job] = []  # the first one is running
        self.clients: set[queue.Queue] = set()
        self.closed = False
        self.graph_sent = 0.0

    @contextmanager
    def store(self) -> Iterator[Store]:
        store = Store(self.db_path)
        try:
            yield store
        finally:
            store.close()

    def graph(self) -> dict:
        """The current tree, built from the cache only."""
        with self.lock:
            running = {job.id for job in self.jobs[:1] if job.id}
        with self.store() as store:
            net = offline_network(store, self.seed, self.mode, running)
            return graph_data(net, store.pinned(), live=True, gender_fixes=store.gender_fixes())

    def person(self, id: str) -> Person | None:
        with self.store() as store:
            person = store.person(id)
        return person if person and person.id == id else None

    # ---- events

    def subscribe(self) -> queue.Queue:
        events: queue.Queue = queue.Queue()
        with self.lock:
            self.clients.add(events)
            events.put(self._queue_event())
        return events

    def unsubscribe(self, events: queue.Queue) -> None:
        with self.lock:
            self.clients.discard(events)

    def emit(self, name: str, data: dict) -> None:
        with self.lock:
            self._emit(_event(name, data))

    def _emit(self, event: bytes | None) -> None:
        for client in self.clients:
            client.put(event)

    def _queue_event(self) -> bytes:
        return _event("queue", {"jobs": [job.data() for job in self.jobs]})

    def emit_graph(self, every: float = 0.0) -> None:
        if not self.clients or time.monotonic() - self.graph_sent < every:
            return
        try:
            self.emit("graph", self.graph())
        except Exception as e:  # noqa: BLE001
            print(f"graph failed: {type(e).__name__}")
        self.graph_sent = time.monotonic()

    # ---- jobs

    def submit(self, job: _Job) -> bool:
        """Queue a job unless the same one is already waiting or running."""
        with self.lock:
            if any(other.key() == job.key() for other in self.jobs):
                return False
            self.jobs.append(job)
            self._emit(self._queue_event())
            self.lock.notify_all()
        return True

    def work(self) -> None:
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.jobs or self.closed)
                if self.closed:
                    return
                job = self.jobs[0]
            self._finish(job, self._attempt(job))

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self._emit(None)
            self.lock.notify_all()

    def _attempt(self, job: _Job) -> Exception | None:
        try:
            self._run(job)
        except Exception as e:  # noqa: BLE001
            return e
        return None

    def _finish(self, job: _Job, error: Exception | None) -> None:
        with self.lock:
            # Once Instagram stops us, whatever is waiting would be refused too.
            dropped = isinstance(error, Blocked)
            self.jobs = [] if dropped else self.jobs[1:]
        self.emit_graph()
        done = {"id": job.id, "action": job.action}
        if error:
            self.emit("error", done | {"message": _message(error)})
        else:
            self.emit("done", done)
        with self.lock:
            self._emit(self._queue_event())

    def _run(self, job: _Job) -> None:
        self.source = self.source or self.source_factory()
        with self.store() as store:
            cached = CachedSource(self.source, store)
            if job.action == "add":
                self._add(job, cached)
                return
            if job.action == "sweep":
                self._sweep(job, cached)
                return
            if job.action != "refresh":
                self._profile(job, cached)
            if job.action == "profile":
                return
            self._lists(job, cached, fresh=job.action == "refresh")
            if job.action == "expand":
                store.pin(job.id)

    def _add(self, job: _Job, cached: CachedSource) -> None:
        self._progress(job, "profile", 0, 0)
        person = cached.lookup(job.username)
        with self.lock:
            job.id, job.username = person.id, person.username
            self._emit(self._queue_event())
        cached.store.pin(person.id)
        self.emit_graph()
        self._lists(job, cached)

    def _profile(self, job: _Job, cached: CachedSource) -> None:
        self._progress(job, "profile", 0, 0)
        with suppress(KeyError):
            cached.details(job.id, force=True)
        self.emit_graph(GRAPH_EVERY)

    def _lists(self, job: _Job, cached: CachedSource, fresh: bool = False) -> None:
        if cached.store.private(job.id):
            raise PrivateAccount(job.username)
        for step, limit in (("following", NO_LIMIT), ("followers", DEFAULT.seed_followers_limit)):
            on_page = self._on_page(job, step)
            if step == "following":
                cached.following(job.id, on_page=on_page, fresh=fresh)
            else:
                cached.followers(job.id, limit, on_page=on_page, fresh=fresh)

    def _sweep(self, job: _Job, cached: CachedSource) -> None:
        def on_query(query: str, index: int, total: int, new: int) -> None:
            self._progress(job, "search", index, new, query=query, total=total)
            self.emit_graph(GRAPH_EVERY)

        cached.sweep_followers(job.id, on_query)

    def _on_page(self, job: _Job, step: str) -> Callable[[list[Person], str | None], None]:
        pages = total = 0

        def on_page(people: list[Person], cursor: str | None) -> None:
            nonlocal pages, total
            pages, total = pages + 1, total + len(people)
            self._progress(job, step, pages, total)
            self.emit_graph(GRAPH_EVERY)

        return on_page

    def _progress(self, job: _Job, step: str, page: int, people: int, **extra: object) -> None:
        self.emit("progress", job.data() | {"step": step, "page": page, "people": people} | extra)

    def picture(self, id: str) -> bytes | None:
        """A profile picture from the cache, or downloaded into it."""
        if not (id.isascii() and id.isdigit()):
            return None
        path = self.pic_dir / f"{id}.jpg"
        if path.is_file():
            return path.read_bytes()
        with self.store() as store:
            person = store.person(id)
        if person is None or person.id != id or not person.pic_url or not _allowed(person.pic_url):
            return None
        data = self.fetch(person.pic_url)
        if len(data) > MAX_PIC_BYTES:
            return None
        self.pic_dir.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(f".{threading.get_ident()}.part")
        partial.write_bytes(data)
        try:
            partial.replace(path)
        except OSError:  # another request saved it first
            partial.unlink(missing_ok=True)
        return data


class _Handler(BaseHTTPRequestHandler):
    app: _App

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def log_message(self, format: str, *args: object) -> None:
        """Stay quiet: request lines are noise in the terminal."""

    def _answer(self, route: Callable[[], None]) -> None:
        # Another website could point its own name at 127.0.0.1 and read the graph.
        if self.headers.get("host", "").rsplit(":", 1)[0] not in (HOST, "localhost"):
            self._json(403, {"error": "forbidden"})
            return
        try:
            route()
        except ConnectionError:
            pass  # the browser went away
        except Exception as e:  # noqa: BLE001
            # The type only: messages can quote headers or URLs.
            print(f"request failed: {type(e).__name__}")
            self._json(500, {"error": f"request failed: {type(e).__name__}"})

    def _get(self) -> None:
        if self.path == "/":
            self._send(200, "text/html; charset=utf-8", render_html(self.app.graph()).encode())
        elif self.path == "/api/graph":
            self._json(200, self.app.graph())
        elif self.path == "/api/events":
            self._events()
        elif self.path.startswith("/pic/") and (picture := self.app.picture(self.path[5:])):
            self._send(200, "image/jpeg", picture)
        else:
            self._json(404, {"error": "not found"})

    def _events(self) -> None:
        """Server-sent events until the browser leaves or the server closes."""
        events = self.app.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                try:
                    event = events.get(timeout=KEEP_ALIVE)
                except queue.Empty:
                    event = b": keep-alive\n\n"
                if event is None:
                    return
                self.wfile.write(event)
                self.wfile.flush()
        except OSError:
            pass  # the browser went away
        finally:
            self.app.unsubscribe(events)

    def _post(self) -> None:
        action = self.path.removeprefix("/api/")
        if action == "gender":
            self._gender()
            return
        if action not in ("expand", "profile", "refresh", "add", "sweep"):
            self._json(404, {"error": "not found"})
            return
        # A JSON content type cannot be sent across origins without a preflight, which is never granted.
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "send JSON"})
            return
        field = "username" if action == "add" else "id"
        try:
            length = int(self.headers.get("content-length", 0))
            value = json.loads(self.rfile.read(min(max(length, 0), 1000)))[field]
        except (ValueError, KeyError, TypeError):
            value = None
        if not isinstance(value, str) or (action == "add" and not _USERNAME.fullmatch(value)):
            self._json(400, {"error": f'expected {{"{field}": "..."}}'})
            return
        if action == "add":
            job = _Job(action, None, value)
        elif person := self.app.person(value):
            job = _Job(action, person.id, person.username)
        else:
            self._json(404, {"error": "unknown person"})
            return
        self._json(202, {"queued": self.app.submit(job)})

    def _body(self) -> dict | None:
        """The posted JSON object, or None after answering with an error."""
        # A JSON content type cannot be sent across origins without a preflight, which is never granted.
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "send JSON"})
            return None
        try:
            length = int(self.headers.get("content-length", 0))
            body = json.loads(self.rfile.read(min(max(length, 0), 1000)))
        except (ValueError, TypeError):
            body = None
        if not isinstance(body, dict):
            self._json(400, {"error": "expected a JSON object"})
            return None
        return body

    def _gender(self) -> None:
        """Save a gender correction: {"id", "gender": "female" | "male" | "unknown" | null}."""
        body = self._body()
        if body is None:
            return
        id, gender = body.get("id"), body.get("gender")
        if not isinstance(id, str) or gender not in ("female", "male", "unknown", None):
            self._json(400, {"error": 'expected {"id": "...", "gender": "female" | "male" | "unknown" | null}'})
            return
        if self.app.person(id) is None:
            self._json(404, {"error": "unknown person"})
            return
        with self.app.store() as store:
            store.fix_gender(id, gender)
        self._json(200, {"ok": True})
        self.app.emit_graph()

    def _json(self, status: int, body: dict) -> None:
        self._send(status, "application/json", json.dumps(body).encode())

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    app: _App

    def server_close(self) -> None:
        if hasattr(self, "app"):  # also called when the port cannot be bound
            self.app.close()
        super().server_close()


def make_server(
    store: Store,
    seed: str,
    mode: str,
    source_factory: Callable[[], Source],
    port: int,
    pic_dir: Path,
    fetch: Callable[[str], bytes] | None = None,
) -> ThreadingHTTPServer:
    """A server on 127.0.0.1. Raises if the seed cannot be built from the cache."""
    db_path = store.db.execute("PRAGMA database_list").fetchone()[2]
    app = _App(db_path, seed, mode, source_factory, Path(pic_dir), fetch or fetch_picture)
    app.graph()
    handler = type("Handler", (_Handler,), {"app": app})
    server = _Server((HOST, port), handler)
    server.app = app
    threading.Thread(target=app.work, daemon=True).start()
    return server

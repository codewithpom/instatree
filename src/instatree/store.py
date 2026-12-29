"""SQLite cache of profiles and follow lists, and the CachedSource wrapper."""

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from inspect import signature
from pathlib import Path

from instatree.models import Blocked, Person, PrivateAccount, Source

NO_LIMIT = 2**62
# Follower searches that together reach most usernames and names.
SWEEP_QUERIES = (*"abcdefghijklmnopqrstuvwxyz0123456789_.",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    followers INTEGER,
    following INTEGER,
    private INTEGER NOT NULL DEFAULT 0,
    full_name TEXT,
    pic_url TEXT,
    bio TEXT,
    verified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS people_username ON people (username);
CREATE TABLE IF NOT EXISTS follows (
    owner TEXT NOT NULL,
    target TEXT NOT NULL,
    PRIMARY KEY (owner, target)
);
CREATE INDEX IF NOT EXISTS follows_target ON follows (target);
CREATE TABLE IF NOT EXISTS fetched (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    cap INTEGER NOT NULL,
    cursor TEXT,
    PRIMARY KEY (kind, id)
);
CREATE TABLE IF NOT EXISTS stale (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    other TEXT NOT NULL,
    PRIMARY KEY (kind, id, other)
);
CREATE TABLE IF NOT EXISTS pinned (
    id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS scans (
    username TEXT PRIMARY KEY,  -- the starting account, lower case
    mode TEXT NOT NULL,
    budget INTEGER NOT NULL,  -- people to look at in the whole scan
    spent INTEGER NOT NULL,  -- people looked at so far
    speed TEXT NOT NULL,
    finished INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gender_fix (
    id TEXT PRIMARY KEY,
    gender TEXT NOT NULL  -- "female", "male" or "unknown"
);
"""

# Columns added since the first release; older databases get them on open.
ADDED_COLUMNS = {
    "people": {
        "full_name": "TEXT",
        "pic_url": "TEXT",
        "bio": "TEXT",
        "verified": "INTEGER NOT NULL DEFAULT 0",
    },
    "fetched": {"cursor": "TEXT"},  # set while a list is only partly fetched
}

# The column of a follow edge that names the list's owner, and the one naming its members.
ENDS = {"following": ("owner", "target"), "followers": ("target", "owner")}

# Known values and flags are never overwritten by missing ones.
UPSERT = """
INSERT INTO people (id, username, followers, following, private, full_name, pic_url, bio, verified)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (id) DO UPDATE SET
    username = CASE WHEN excluded.username = '' THEN people.username ELSE excluded.username END,
    followers = COALESCE(excluded.followers, people.followers),
    following = COALESCE(excluded.following, people.following),
    private = MAX(excluded.private, people.private),
    full_name = COALESCE(excluded.full_name, people.full_name),
    pic_url = COALESCE(excluded.pic_url, people.pic_url),
    bio = COALESCE(excluded.bio, people.bio),
    verified = MAX(excluded.verified, people.verified)
"""


@dataclass
class Scan:
    """A crawl that can be paused and resumed: how far it got toward its budget."""

    username: str
    mode: str
    budget: int
    spent: int
    speed: str
    finished: bool = False

    @property
    def left(self) -> int:
        return max(self.budget - self.spent, 0)


def _person(row: sqlite3.Row) -> Person:
    return Person(
        row["id"],
        row["username"],
        row["followers"],
        row["following"],
        bool(row["private"]),
        row["full_name"],
        row["pic_url"],
        row["bio"],
        bool(row["verified"]),
    )


def _scan(row: sqlite3.Row) -> Scan:
    return Scan(row["username"], row["mode"], row["budget"], row["spent"], row["speed"], bool(row["finished"]))


class Store:
    """Local cache. Every write commits, so an interrupted run resumes."""

    def __init__(self, path: str | Path) -> None:
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        with self.db:
            for table, columns in ADDED_COLUMNS.items():
                present = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                for name, kind in columns.items():
                    if name not in present:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

    def pin(self, id: str) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO pinned (id) VALUES (?)", (id,))

    def pinned(self) -> set[str]:
        return {row[0] for row in self.db.execute("SELECT id FROM pinned")}

    def save_scan(self, scan: Scan) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO scans (username, mode, budget, spent, speed, finished) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (scan.username.lower(), scan.mode, scan.budget, scan.spent, scan.speed, int(scan.finished)),
            )

    def scan(self, username: str) -> Scan | None:
        row = self.db.execute("SELECT * FROM scans WHERE username = ?", (username.lower(),)).fetchone()
        return _scan(row) if row else None

    def paused_scans(self) -> list[Scan]:
        """Scans that stopped before their budget was used, most of the way done first."""
        rows = self.db.execute("SELECT * FROM scans WHERE finished = 0 ORDER BY spent * 1.0 / budget DESC")
        return [_scan(row) for row in rows]

    def fix_gender(self, id: str, gender: str | None) -> None:
        """Save a correction ("female", "male" or "unknown"), or drop it with None."""
        if gender not in (None, "female", "male", "unknown"):
            raise ValueError(f"gender must be female, male or unknown, not {gender!r}")
        with self.db:
            if gender is None:
                self.db.execute("DELETE FROM gender_fix WHERE id = ?", (id,))
            else:
                self.db.execute("INSERT OR REPLACE INTO gender_fix (id, gender) VALUES (?, ?)", (id, gender))

    def gender_fixes(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT id, gender FROM gender_fix").fetchall())

    def person(self, key: str) -> Person | None:
        row = self.db.execute(
            "SELECT * FROM people WHERE id = ? OR username = ? LIMIT 1", (key, key)
        ).fetchone()
        return _person(row) if row else None

    def private(self, id: str) -> bool:
        row = self.db.execute("SELECT private FROM people WHERE id = ?", (id,)).fetchone()
        return bool(row and row[0])

    def mark_private(self, id: str) -> None:
        with self.db:
            self._upsert(Person(id, "", private=True))

    def put_person(self, person: Person) -> None:
        with self.db:
            self._upsert(person)

    def has_list(self, owner: str, kind: str) -> bool:
        """Whether the list was fetched to its end."""
        row = self.db.execute(
            "SELECT 1 FROM fetched WHERE kind = ? AND id = ? AND cursor IS NULL", (kind, owner)
        ).fetchone()
        return row is not None

    def cursor(self, owner: str, kind: str) -> str | None:
        """Where a partly fetched list continues, or None."""
        row = self.db.execute(
            "SELECT cursor FROM fetched WHERE kind = ? AND id = ?", (kind, owner)
        ).fetchone()
        return row[0] if row else None

    def in_progress(self) -> set[str]:
        """Ids with a partly fetched list."""
        return {row[0] for row in self.db.execute("SELECT id FROM fetched WHERE cursor IS NOT NULL")}

    def list_of(self, owner: str, kind: str, limit: int, partial: bool = False) -> list[Person] | None:
        """Cached list (kind is 'following' or 'followers'), or None if it must be fetched.

        With `partial`, a list still in progress is returned as far as it got.
        """
        row = self.db.execute(
            "SELECT cap, cursor FROM fetched WHERE kind = ? AND id = ?", (kind, owner)
        ).fetchone()
        if row is None:
            return None
        unusable = row["cap"] < limit if row["cursor"] is None else not partial
        if unusable:
            return None
        mine, theirs = ENDS[kind]
        sql = (
            f"SELECT p.* FROM follows f JOIN people p ON p.id = f.{theirs} "
            f"WHERE f.{mine} = ? ORDER BY f.rowid LIMIT ?"
        )
        return [_person(r) for r in self.db.execute(sql, (owner, limit))]

    def known_followers(self, id: str) -> list[Person]:
        """Everyone with a saved link to `id`, however it was found."""
        sql = "SELECT p.* FROM follows f JOIN people p ON p.id = f.owner WHERE f.target = ? ORDER BY f.rowid"
        return [_person(r) for r in self.db.execute(sql, (id,))]

    def put_search(self, id: str, followers: Iterable[Person]) -> None:
        """Save followers found by search and remember that `id` was swept."""
        with self.db:
            for p in followers:
                self._upsert(p)
                self._edge(id, p.id, "followers")
            self._mark_fetched(id, "sweep", 0)

    def mark_refused(self, id: str) -> None:
        """Remember that Instagram refused a private account's lists to this login."""
        with self.db:
            self._mark_fetched(id, "refused", 0)

    def refused(self, id: str) -> bool:
        return self.has_list(id, "refused")

    def swept(self) -> set[str]:
        return {row[0] for row in self.db.execute("SELECT id FROM fetched WHERE kind = 'sweep'")}

    def put_list(self, owner: str, kind: str, people: Iterable[Person], cap: int) -> None:
        """Save a whole list at once."""
        self.put_page(owner, kind, people, cap, None)
        self.finish_list(owner, kind, cap)

    def start_list(self, owner: str, kind: str, fresh: bool) -> None:
        """Begin a pass from the top. A `fresh` one notes who is listed now, to spot who left."""
        mine, theirs = ENDS[kind]
        with self.db:
            self.db.execute("DELETE FROM stale WHERE kind = ? AND id = ?", (kind, owner))
            if fresh:
                self.db.execute(
                    f"INSERT INTO stale (kind, id, other) SELECT ?, ?, {theirs} FROM follows WHERE {mine} = ?",
                    (kind, owner, owner),
                )

    def put_page(
        self, owner: str, kind: str, people: Iterable[Person], cap: int, cursor: str | None
    ) -> None:
        """Save one page; a `cursor` marks the list as in progress."""
        with self.db:
            for p in people:
                self._upsert(p)
                self._edge(owner, p.id, kind)
                self.db.execute(
                    "DELETE FROM stale WHERE kind = ? AND id = ? AND other = ?", (kind, owner, p.id)
                )
            if cursor is not None:
                self._mark_fetched(owner, kind, cap, cursor)

    def seen_in_pass(self, owner: str, kind: str) -> int:
        """How many people the running pass has listed so far."""
        mine, _ = ENDS[kind]
        total = self.db.execute(f"SELECT COUNT(*) FROM follows WHERE {mine} = ?", (owner,)).fetchone()[0]
        stale = self.db.execute(
            "SELECT COUNT(*) FROM stale WHERE kind = ? AND id = ?", (kind, owner)
        ).fetchone()[0]
        return total - stale

    def finish_list(self, owner: str, kind: str, cap: int) -> None:
        """Mark a list complete.

        Nobody is removed: Instagram's lists leave people out (a page with 167
        followers lists about 120), so missing from one pass does not mean gone.
        """
        with self.db:
            self.db.execute("DELETE FROM stale WHERE kind = ? AND id = ?", (kind, owner))
            self._mark_fetched(owner, kind, cap)

    def merge(self, json_path: str | Path) -> int:
        """Save a {"people", "follows"} file by ID. Returns the number of following lists merged."""
        data = json.loads(Path(json_path).read_text(encoding="utf-8"))
        follows: dict[str, list[str]] = data.get("follows", {})
        with self.db:
            for p in data.get("people", []):
                self._upsert(
                    Person(
                        p["id"],
                        p["username"],
                        p.get("followers"),
                        p.get("following"),
                        bool(p.get("private", False)),
                        p.get("full_name"),
                        p.get("pic_url"),
                        p.get("bio"),
                        bool(p.get("verified", False)),
                    )
                )
            for owner, targets in follows.items():
                self._upsert(Person(owner, ""))
                # A saved following list means the account exported its own data, so it is not private.
                self.db.execute("UPDATE people SET private = 0 WHERE id = ?", (owner,))
                for target in targets:
                    self._upsert(Person(target, ""))
                    self._edge(owner, target, "following")
                self._mark_fetched(owner, "following", NO_LIMIT)
        return len(follows)

    def put_details(self, id: str, person: Person | None) -> None:
        """Save what a profile page said and remember that it was read, found or not."""
        with self.db:
            if person:
                self._upsert(person)
            self._mark_fetched(id, "profile", 0)

    def _upsert(self, p: Person) -> None:
        self.db.execute(
            UPSERT,
            (
                p.id,
                p.username,
                p.followers,
                p.following,
                int(p.private),
                p.full_name,
                p.pic_url,
                p.bio,
                int(p.verified),
            ),
        )

    def _mark_fetched(self, id: str, kind: str, cap: int, cursor: str | None = None) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO fetched (kind, id, cap, cursor) VALUES (?, ?, ?, ?)",
            (kind, id, cap, cursor),
        )

    def _edge(self, owner: str, other: str, kind: str) -> None:
        """Following edges run owner -> other; follower edges run other -> owner."""
        pair = (owner, other) if kind == "following" else (other, owner)
        self.db.execute("INSERT OR IGNORE INTO follows (owner, target) VALUES (?, ?)", pair)


class CachedSource:
    """Answers from the store first and saves whatever it fetches from the source.

    With `partial`, lists still in progress count as they are, for rebuilding from the cache.
    """

    def __init__(self, source: Source, store: Store, partial: bool = False) -> None:
        self.source = source
        self.store = store
        self.partial = partial
        self._viewer_follows: set[str] | None = None
        # Told about each fetch, for progress: on_event("list", id, kind=, page=, people=) or ("profile", id).
        self.on_event: Callable[..., None] | None = None

    def _tell(self, event: str, id: str, **info: object) -> None:
        if self.on_event:
            self.on_event(event, id, **info)

    def has(self, id: str) -> bool:
        started = self.partial and self.store.cursor(id, "following") is not None
        return started or self.store.has_list(id, "following") or not self.can_read(id)

    def can_read(self, id: str) -> bool:
        """Whether this login can read the account's lists: it is public, the login's own, or followed by it.

        The login's own following list is fetched once (and saved) the first time a private account comes up.
        """
        if not self.store.private(id):
            return True
        viewer = getattr(self.source, "viewer_id", None)
        if viewer is None or self.store.refused(id):
            return False
        if id == viewer:
            return True
        if self._viewer_follows is None:
            self._viewer_follows = {p.id for p in self.following(viewer)}
        return id in self._viewer_follows

    def _unlock(self, id: str) -> None:
        """Raise `PrivateAccount` unless the lists can be read, and tell the source when a private one can."""
        if not self.can_read(id):
            raise PrivateAccount(id)
        if self.store.private(id) and (allow := getattr(self.source, "allow_private", None)):
            allow(id)

    def _refused(self, id: str) -> None:
        """Instagram would not show the lists: private, and not (or no longer) followed."""
        self.store.mark_private(id)
        if getattr(self.source, "viewer_id", None):
            self.store.mark_refused(id)

    def profile(self, key: str) -> Person:
        cached = self.store.person(key)
        if cached and (cached.private or cached.followers is not None or cached.following is not None):
            return cached
        try:
            person = self.source.profile(key)
        except Blocked:
            # Sources that never give counts leave people incomplete; known still beats nothing.
            if cached:
                return cached
            raise
        if cached and person.followers is None and person.following is None:
            return cached  # nothing new, and list entries carry the real username
        self.store.put_person(person)
        return person

    def details(self, id: str, force: bool = False) -> Person | None:
        """Counts, name and bio from the profile page, loaded once per person unless forced."""
        if not force and self.store.has_list(id, "profile"):
            return self.store.person(id)
        fetch = getattr(self.source, "details", None)
        if fetch is None:
            return None
        self._tell("profile", id)
        self._remember(id)
        try:
            person = fetch(id)
        except KeyError:
            person = None
        self.store.put_details(id, person)
        return person

    def _remember(self, id: str) -> None:
        """A resumed run has not listed this person, so tell the source who they are."""
        remember = getattr(self.source, "remember", None)
        if remember and (cached := self.store.person(id)) and cached.username:
            remember(cached)

    def sweep_followers(
        self, id: str, on_query: Callable | None = None, queries: tuple[str, ...] = SWEEP_QUERIES
    ) -> set[str]:
        """Search the followers for each query, saving as it goes, and return the new ids.

        `on_query(query, index, total, new)` follows each search; `index` starts at 1.
        """
        search = getattr(self.source, "search_followers", None)
        if search is None:
            return set()
        self._unlock(id)
        self._remember(id)
        before = {p.id for p in self.store.known_followers(id)}
        new: set[str] = set()
        for index, query in enumerate(queries, 1):
            try:
                people = search(id, query)
            except PrivateAccount:
                self._refused(id)
                raise
            self.store.put_search(id, people)
            new |= {p.id for p in people} - before
            if on_query:
                on_query(query, index, len(queries), len(new))
        return new

    def lookup(self, username: str) -> Person:
        """Find someone by username, reading their profile page, and store them."""
        fetch = getattr(self.source, "lookup", None)
        person = fetch(username) if fetch else self.source.profile(username)
        self.store.put_details(person.id, person)
        return self.store.person(person.id)

    def followers(
        self, id: str, limit: int, on_page: Callable | None = None, fresh: bool = False
    ) -> list[Person]:
        return self._list(id, "followers", limit, on_page, fresh)

    def following(self, id: str, on_page: Callable | None = None, fresh: bool = False) -> list[Person]:
        return self._list(id, "following", NO_LIMIT, on_page, fresh)

    def _list(
        self, id: str, kind: str, limit: int, on_page: Callable | None, fresh: bool
    ) -> list[Person]:
        """A list, saved page by page so that a stopped fetch continues where it was."""
        if not fresh:
            cached = self.store.list_of(id, kind, limit, self.partial)
            if cached is not None:
                return cached
        self._unlock(id)
        fetch = getattr(self.source, kind)
        paged = "on_page" in signature(fetch).parameters
        cursor = None if fresh else self.store.cursor(id, kind)
        if cursor is None:
            self.store.start_list(id, kind, fresh)
        resumed = paged and cursor is not None
        wanted = limit - self.store.seen_in_pass(id, kind) if resumed else limit

        pages = 0
        self._tell("list", id, kind=kind, page=0, people=self.store.seen_in_pass(id, kind) if resumed else 0)

        def save(people: list[Person], next_cursor: str | None) -> None:
            nonlocal pages
            pages += 1
            self.store.put_page(id, kind, people, limit, next_cursor)
            self._tell("list", id, kind=kind, page=pages, people=self.store.seen_in_pass(id, kind))
            if on_page:
                on_page(people, next_cursor)

        args = (id, wanted) if kind == "followers" else (id,)
        people: list[Person] = []
        try:
            if wanted > 0:
                people = fetch(*args, on_page=save, cursor=cursor) if paged else fetch(*args)
        except PrivateAccount:
            self._refused(id)
            raise
        if not paged:
            save(people, None)
        self.store.finish_list(id, kind, limit)
        return self.store.list_of(id, kind, limit) if resumed else people

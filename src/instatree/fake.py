"""Deterministic fake Instagram network: one hub, friend groups and special accounts."""

from __future__ import annotations

import random

from .models import Person, PrivateAccount

HUB_ID = "hub"
HUB_USERNAME = "batch_page"
PICKY_ID = "picky"
EVERYONE_ID = "everyone"
OUTSIDERS = 6
CELEBS = 5
PRIVATE_SHARE = 0.08
HUB_FOLLOWBACK = 0.3
FIRST_NAMES = (
    "ravi", "priya", "arjun", "neha", "karan", "pooja", "rohit", "anjali", "amit", "sneha",
    "vikas", "divya", "sahil", "kavya", "nikhil", "shreya", "aman", "ritika", "rahul", "meera",
    "manish", "ishita", "ajay", "tanvi", "vivek", "nisha", "harsh", "simran", "tarun", "deepak",
)


class FakeSource:
    """In-memory Source with a planted friend network around one hub account."""

    def __init__(self, people: int, seed: int) -> None:
        self.rng = random.Random(seed)
        self.calls = 0
        self.hub_username = HUB_USERNAME
        self.people: dict[str, Person] = {}
        self.follows: dict[str, set[str]] = {}
        self.groups: list[set[str]] = []
        self._by_name: dict[str, str] = {}
        self._followers_of: dict[str, list[str]] = {}
        self._build(people)

    # public Source API

    def profile(self, key: str) -> Person:
        """Profile by id or username, with counts; works for private accounts."""
        self.calls += 1
        person = self.people[self._resolve(key)]
        return Person(person.id, person.username, person.followers, person.following, person.private)

    def followers(self, id: str, limit: int) -> list[Person]:
        """Up to `limit` followers sorted by id, without counts."""
        self.calls += 1
        pid = self._checked(id)
        return [self._stub(x) for x in self._followers_of[pid][:limit]]

    def following(self, id: str) -> list[Person]:
        """Everyone the account follows, sorted by id, without counts."""
        self.calls += 1
        pid = self._checked(id)
        return [self._stub(x) for x in sorted(self.follows[pid])]

    # helpers

    def _resolve(self, key: str) -> str:
        if key in self.people:
            return key
        if key in self._by_name:
            return self._by_name[key]
        raise KeyError(key)

    def _checked(self, key: str) -> str:
        pid = self._resolve(key)
        if self.people[pid].private:
            raise PrivateAccount(self.people[pid].username)
        return pid

    def _stub(self, pid: str) -> Person:
        person = self.people[pid]
        return Person(person.id, person.username, None, None, person.private)

    def _add(self, pid: str, username: str) -> None:
        self.people[pid] = Person(id=pid, username=username)
        self.follows[pid] = set()
        self._by_name[username] = pid

    def _link(self, a: str, b: str) -> None:
        if a != b:
            self.follows[a].add(b)

    def _mutual(self, a: str, b: str) -> None:
        self._link(a, b)
        self._link(b, a)

    def _one_way(self, a: str, b: str) -> None:
        if self.rng.random() < 0.5:
            a, b = b, a
        self._link(a, b)

    # generation

    def _build(self, n: int) -> None:
        rng = self.rng
        ordinary = [f"m{i:05d}" for i in range(n - 2)]
        outsiders = [f"o{i}" for i in range(OUTSIDERS)]
        celebs = [f"c{i}" for i in range(1, CELEBS + 1)]
        fans = sorted(ordinary + [PICKY_ID, EVERYONE_ID])
        members = ordinary + outsiders

        self._add(HUB_ID, HUB_USERNAME)
        self._add(PICKY_ID, "fake_popular_picky")
        self._add(EVERYONE_ID, "fake_follows_everyone")
        for i, pid in enumerate(ordinary):
            self._add(pid, f"fake_{FIRST_NAMES[i % len(FIRST_NAMES)]}{i}")
        for j, pid in enumerate(outsiders):
            self._add(pid, f"fake_batch_{j}")
        for i, pid in enumerate(celebs, 1):
            self._add(pid, f"star_{i}")

        private = rng.sample(ordinary, round(PRIVATE_SHARE * len(ordinary)))
        for pid in private:
            self.people[pid].private = True
        public = [m for m in ordinary if not self.people[m].private]

        self._build_groups(ordinary, outsiders)
        self._build_friendships()

        for pid in fans:
            self._link(pid, HUB_ID)
        self.follows[HUB_ID] = set(rng.sample(fans, round(HUB_FOLLOWBACK * len(fans))))

        for pid in outsiders:
            for fan in rng.sample(public, rng.randint(5, 8)):
                self._link(fan, pid)

        for m in rng.sample(public, 6):
            self._mutual(PICKY_ID, m)

        for m in members:
            if rng.random() < 0.9:
                self._link(EVERYONE_ID, m)
                if rng.random() < 0.4:
                    self._link(m, EVERYONE_ID)

        for c in celebs:
            for m in ordinary:
                if rng.random() < 0.6:
                    self._link(m, c)

        self._index()
        self._counts(n, celebs, ordinary + outsiders)

    def _build_groups(self, ordinary: list[str], outsiders: list[str]) -> None:
        shuffled = ordinary[:]
        self.rng.shuffle(shuffled)
        count = max(1, round(len(shuffled) / 11))
        lists = [shuffled[i::count] for i in range(count)]
        for pid in outsiders:
            lists[self.rng.randrange(count)].append(pid)
        self.groups = [set(g) for g in lists]
        self._sorted_groups = [sorted(g) for g in lists]

    def _build_friendships(self) -> None:
        rng = self.rng
        groups = self._sorted_groups
        for ids in groups:
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    r = rng.random()
                    if r < 0.65:
                        self._mutual(a, b)
                    elif r < 0.75:
                        self._one_way(a, b)
        if len(groups) < 2:
            return
        for gi, ids in enumerate(groups):
            others = [gj for gj in range(len(groups)) if gj != gi]
            for _ in range(2):
                other = groups[rng.choice(others)]
                self._mutual(rng.choice(ids), rng.choice(other))
            other = groups[rng.choice(others)]
            self._one_way(rng.choice(ids), rng.choice(other))

    def _index(self) -> None:
        rev: dict[str, list[str]] = {pid: [] for pid in self.people}
        for a in self.people:
            for b in self.follows[a]:
                rev[b].append(a)
        self._followers_of = {pid: sorted(v) for pid, v in rev.items()}

    def _counts(self, n: int, celebs: list[str], plain: list[str]) -> None:
        rng = self.rng
        for pid in plain:
            p = self.people[pid]
            p.followers = max(rng.randint(100, 1200), len(self._followers_of[pid]))
            p.following = max(rng.randint(100, 800), len(self.follows[pid]))

        hub = self.people[HUB_ID]
        hub.followers = n
        hub.following = max(rng.randint(150, 400), len(self.follows[HUB_ID]))

        for pid in celebs:
            p = self.people[pid]
            p.followers = 1_000_000 + rng.randint(0, 4_000_000)
            p.following = max(rng.randint(10, 150), len(self.follows[pid]))

        picky = self.people[PICKY_ID]
        picky.followers = max(50_000 + rng.randint(-3000, 3000), len(self._followers_of[PICKY_ID]))
        picky.following = max(200, len(self.follows[PICKY_ID]))

        everyone = self.people[EVERYONE_ID]
        everyone.followers = max(5000, len(self._followers_of[EVERYONE_ID]))
        everyone.following = max(5000, len(self.follows[EVERYONE_ID]))


def make_fake(people: int = 139, seed: int = 7) -> FakeSource:
    """Build a fake network with `people` hub followers."""
    return FakeSource(people, seed)

"""Best-first crawl outward from a seed account, under an expansion budget."""

import heapq
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from math import log2

from .config import DEFAULT, Config
from .models import Network, Person, PrivateAccount
from .store import CachedSource


def crawl(
    source: CachedSource,
    username: str,
    budget: int,
    mode: str = "auto",
    cfg: Config = DEFAULT,
    progress: Callable[[int, int], None] | None = None,
    include: set[str] | frozenset = frozenset(),
) -> Network:
    """Expand the most promising people until the budget and the cache are used up.

    Ids in `include` are expanded without needing hub votes.
    """
    if mode not in ("auto", "hub", "person"):
        raise ValueError(f"unknown mode: {mode!r}")
    return _Crawl(source, username, mode, cfg, include).run(budget, progress)


class _Crawl:
    """Queue state of one crawl."""

    def __init__(
        self,
        source: CachedSource,
        username: str,
        mode: str,
        cfg: Config,
        include: set[str] | frozenset,
    ) -> None:
        self.source, self.cfg, self.include = source, cfg, include
        seed = source.profile(username)
        followers = source.followers(seed.id, cfg.seed_followers_limit)
        following = source.following(seed.id)  # a private seed raises PrivateAccount
        follower_ids = {p.id for p in followers} - {seed.id}
        following_ids = {p.id for p in following} - {seed.id}
        if mode == "auto":
            back = len(follower_ids & following_ids)
            is_hub = back < cfg.hub_follow_back * len(follower_ids)
            mode = "hub" if is_hub else "person"

        self.net = Network(seed.id, mode, {}, {seed.id: set(following_ids)}, {seed.id}, set())
        for person in (seed, *followers, *following):
            self._add(person)
        for follower in follower_ids:
            self.net.follows.setdefault(follower, set()).add(seed.id)

        self.votes: Counter[str] = Counter()
        self.done = {seed.id}
        self.queue: list[tuple[float, str]] = []
        # ids that need no votes to be queued
        self.direct = follower_ids if mode == "hub" else follower_ids | following_ids
        self.strength = {i: self._link(seed.id, i) for i in follower_ids | following_ids}
        if mode == "hub":
            self.strength.update(dict.fromkeys(follower_ids, 1.0))
        for person_id in self.direct | (self.strength.keys() & include):
            self._push(person_id)

    def run(self, budget: int, progress: Callable[[int, int], None] | None = None) -> Network:
        """Drain the queue; once the budget is spent only cached people are used."""
        total = budget
        while self.queue:
            priority, person_id = heapq.heappop(self.queue)
            if person_id in self.done or -priority != self._priority(person_id):
                continue  # stale entry
            self.done.add(person_id)
            free = self.source.has(person_id)
            if free or budget > 0:
                budget -= not free
                self._expand(person_id)
                if progress and not free:
                    progress(total - budget, total)
        return self.net

    def _add(self, person: Person) -> None:
        """Record a person without replacing known values with unknown ones."""
        known = self.net.people.setdefault(person.id, person)
        known.username = person.username or known.username
        known.private = known.private or person.private
        if person.followers is not None:
            known.followers = person.followers
        if person.following is not None:
            known.following = person.following
        known.full_name = person.full_name or known.full_name
        known.pic_url = person.pic_url or known.pic_url
        known.bio = known.bio if person.bio is None else person.bio
        known.verified = known.verified or person.verified

    def _expand(self, person_id: str) -> None:
        """Fetch one person's profile and following list, then requeue their followees."""
        if hasattr(self.source, "details"):
            with suppress(KeyError):
                if details := self.source.details(person_id):
                    self._add(details)
        with suppress(PrivateAccount):
            self._add(self.source.profile(person_id))
        try:
            following = self.source.following(person_id)
        except PrivateAccount:
            self.net.people[person_id].private = True
            self.net.private.add(person_id)
            return
        for person in following:
            self._add(person)
        followees = {p.id for p in following} - {person_id}
        self.net.follows.setdefault(person_id, set()).update(followees)
        self.net.expanded.add(person_id)
        for other in followees:
            self.votes[other] += 1
            path = self.strength[person_id] * self._link(person_id, other)
            self.strength[other] = max(self.strength.get(other, 0.0), path)
            self._push(other)

    def _link(self, a: str, b: str) -> float:
        """Cheap link strength from the follows known so far."""
        follows = self.net.follows
        mutual = b in follows.get(a, ()) and a in follows.get(b, ())
        return self.cfg.path_mutual if mutual else self.cfg.path_one_way

    def _priority(self, person_id: str) -> float:
        return self.strength[person_id] * (1 + log2(max(self.votes[person_id], 1)))

    def _push(self, person_id: str) -> None:
        """Queue a person if they are still open and eligible."""
        if person_id in self.done:
            return
        min_votes = self.cfg.hub_min_votes if self.net.mode == "hub" else 1
        wanted = person_id in self.direct or person_id in self.include
        if wanted or self.votes[person_id] >= min_votes:
            heapq.heappush(self.queue, (-self._priority(person_id), person_id))

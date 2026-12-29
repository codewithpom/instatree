"""Core data types shared by every module."""

from dataclasses import dataclass
from typing import Protocol


@dataclass
class Person:
    id: str
    username: str
    followers: int | None = None
    following: int | None = None
    private: bool = False
    full_name: str | None = None
    pic_url: str | None = None
    bio: str | None = None
    verified: bool = False


@dataclass
class Network:
    """What a crawl knows. `follows` is complete only for ids in `expanded`."""

    seed: str
    mode: str  # "hub" | "person"
    people: dict[str, Person]
    follows: dict[str, set[str]]
    expanded: set[str]
    private: set[str]


@dataclass
class Link:
    a: str
    b: str
    kind: str  # "mutual" | "one_way" | "unconfirmed"
    score: float
    label: str
    shared: int


class PrivateAccount(Exception):
    """Raised when a private account's lists are requested."""


class Blocked(Exception):
    """Instagram stopped us; what was fetched is cached.

    `retry` says whether waiting may help: "throttle" (rate limited), "transient"
    (a server or network hiccup) or None (a checkpoint, a login problem, the request cap).
    """

    def __init__(self, message: str = "", retry: str | None = None) -> None:
        super().__init__(message)
        self.retry = retry


class Source(Protocol):
    def profile(self, key: str) -> Person:
        """Profile by id or username, with counts."""
        ...

    def followers(self, id: str, limit: int) -> list[Person]:
        """Up to `limit` followers. Counts are None, as on Instagram."""
        ...

    def following(self, id: str) -> list[Person]:
        """Everyone the account follows. Counts are None, as on Instagram."""
        ...

"""Instagram as a `Source`, through Instaloader, paced and capped."""

import random
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import islice

import requests
from instaloader import Instaloader, InstaloaderContext, Profile, RateController
from instaloader.exceptions import (
    AbortDownloadException,
    InstaloaderException,
    PrivateProfileNotFollowedException,
    ProfileNotExistsException,
)

from instatree.models import Blocked, Person, PrivateAccount


class _Retries:
    """Waits that double from `first` to `most` seconds, given up after `hits` in a row."""

    def __init__(self, first: float, most: float, hits: int) -> None:
        self.first, self.most, self.hits = first, most, hits
        self.count = 0
        self.wait = 0.0

    def next(self) -> float | None:
        """The next wait, or None once there have been too many."""
        self.count += 1
        if self.count > self.hits:
            return None
        self.wait = min(2 * self.wait, self.most) if self.wait else self.first
        return self.wait

    def reset(self) -> None:
        self.count, self.wait = 0, 0.0


# The Follower Export Tool's numbers: rate limits wait 2.5 to 30 minutes and slow every later
# request by 1.5x a time, up to 3x, until 30 quiet minutes pass; hiccups wait 30 s to 5 minutes.
THROTTLE = (150.0, 1800.0, 6)
TRANSIENT = (30.0, 300.0, 8)
SLOWDOWN_STEP, SLOWDOWN_MAX, QUIET_RESET = 1.5, 3.0, 1800.0


class Pacer:
    """Random delay before every request, with an optional cap on the total, and backoff.

    After a rate limit, `back_off` waits it out and makes every later delay longer.
    """

    def __init__(
        self,
        delay: tuple[float, float],
        max_requests: int | None,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.delay = delay
        self.max_requests = max_requests
        self.count = 0
        self.waiting_until = 0.0  # clock() at which the current wait ends, for progress displays
        self.slow = 1.0  # multiplies every delay after rate limits
        self.status = ""  # what a long wait is for, for progress displays
        self._sleep = sleep
        self._uniform = uniform
        self._clock = clock
        self._throttle = _Retries(*THROTTLE)
        self._transient = _Retries(*TRANSIENT)
        self._last_limit = 0.0

    def wait(self) -> None:
        """Sleep and count one request; raise `Blocked` once the cap is reached."""
        if self.max_requests is not None and self.count >= self.max_requests:
            raise Blocked("request cap reached")
        self._calm_down()
        delay = self._uniform(*self.delay) * self.slow
        self.waiting_until = self._clock() + delay
        self._sleep(delay)
        self.count += 1

    def back_off(self, kind: str) -> bool:
        """Wait after a refused request ("throttle" or "transient"); False means give up."""
        if kind == "throttle":
            self._calm_down()
            retries, what = self._throttle, "Instagram is limiting requests"
        else:
            retries, what = self._transient, "Instagram or the network had a hiccup"
        wait = retries.next()
        if wait is None:
            return False
        wait *= self._uniform(0.8, 1.2)
        if kind == "throttle":
            self.slow = min(self.slow * SLOWDOWN_STEP, SLOWDOWN_MAX)
            self._last_limit = self._clock() + wait
        self.status = f"{what}; retrying (try {retries.count} of {retries.hits})"
        self.waiting_until = self._clock() + wait
        try:
            self._sleep(wait)
        finally:
            self.status = ""
        return True

    def succeeded(self) -> None:
        """A request went through: hiccups are forgotten at once, rate limits after quiet time."""
        self._transient.reset()
        self._calm_down()

    def _calm_down(self) -> None:
        if self._last_limit and self._clock() - self._last_limit > QUIET_RESET:
            self._throttle.reset()
            self._last_limit, self.slow = 0.0, 1.0


class PacedRateController(RateController):
    """Instaloader's own rate limiting, followed by the pacer.

    `Blocked` is not an Instaloader or requests error, so Instaloader lets it through.
    """

    def __init__(self, context: InstaloaderContext, pacer: Pacer) -> None:
        super().__init__(context)
        self._pacer = pacer

    def wait_before_query(self, query_type: str) -> None:
        super().wait_before_query(query_type)
        self._pacer.wait()


@contextmanager
def _translated() -> Iterator[None]:
    """Turn Instaloader errors into the ones the crawler understands."""
    try:
        yield
    except ProfileNotExistsException as error:
        raise KeyError(str(error)) from error
    except PrivateProfileNotFollowedException as error:
        raise PrivateAccount(str(error)) from error
    except (InstaloaderException, AbortDownloadException, requests.RequestException) as error:
        raise Blocked(str(error)) from error


class InstaloaderSource:
    """`Source` backed by a logged-in `Instaloader`."""

    def __init__(self, loader: Instaloader) -> None:
        self.loader = loader
        self.viewer = loader.context.username
        self._profiles: dict[str, Profile] = {}

    def profile(self, key: str) -> Person:
        """Profile by id or username, with counts."""
        with _translated():
            profile = self._profile(key)
            return Person(
                str(profile.userid),
                profile.username,
                profile.followers,
                profile.followees,
                profile.is_private,
            )

    def followers(self, id: str, limit: int) -> list[Person]:
        """Up to `limit` followers."""
        return self._people(id, lambda profile: islice(profile.get_followers(), limit))

    def following(self, id: str) -> list[Person]:
        """Everyone the account follows."""
        return self._people(id, lambda profile: profile.get_followees())

    def _profile(self, key: str) -> Profile:
        if key in self._profiles:
            return self._profiles[key]
        context = self.loader.context
        if key.isdigit():
            profile = Profile.from_id(context, int(key))
        else:
            profile = Profile.from_username(context, key)
        self._profiles[str(profile.userid)] = profile
        return profile

    def _people(self, id: str, fetch: Callable[[Profile], Iterator[Profile]]) -> list[Person]:
        with _translated():
            profile = self._profile(id)
            own = profile.username.lower() == (self.viewer or "").lower()
            if profile.is_private and not own and not profile.followed_by_viewer:
                raise PrivateAccount(profile.username)
            try:
                return [Person(str(p.userid), p.username, None, None, p.is_private) for p in fetch(profile)]
            except (KeyError, TypeError) as error:
                raise Blocked(f"unexpected response from Instagram: {error!r}") from error

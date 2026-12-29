"""Every tunable number in one place."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    # Scoring
    mutual_base: float = 50.0
    mutual_base_min: float = 35.0
    busy_from: int = 1000
    busy_to: int = 5000
    ratio_points: tuple[tuple[float, float], ...] = (
        (-1.0, 5.0),
        (-0.5, 15.0),
        (0.0, 20.0),
        (0.5, 25.0),
        (1.0, 30.0),
    )
    unknown_ratio_points: float = 15.0
    circle_max: float = 35.0
    circle_scale: float = 1.5
    picky_max: float = 15.0
    picky_full: int = 150
    picky_zero: int = 1000
    one_way_cap: float = 45.0
    close_at: float = 75.0
    friends_at: float = 50.0
    likely_at: float = 40.0
    popular_share: float = 0.5
    popular_min_expanded: int = 20

    # Crawl
    hub_follow_back: float = 0.5
    hub_min_votes: int = 5
    seed_followers_limit: int = 5000
    path_mutual: float = 0.5
    path_one_way: float = 0.15

    # Instagram: seconds to wait before each request
    request_delay: tuple[float, float] = (3.0, 6.0)
    # Accounts per follower/following page on the website's endpoints ("careful" speed)
    page_size: int = 12  # what the website asks for


DEFAULT = Config()

# Instagram's follower pages are read at most this many at a time; the Follower Export
# Tool extension caps them at the same number, though following pages go up to 50.
FOLLOWER_PAGE_MAX = 25


@dataclass(frozen=True)
class Speed:
    """How hard one run pushes Instagram. Faster means more chance of being limited."""

    page_size: int  # accounts per following page; follower pages stop at FOLLOWER_PAGE_MAX
    delay: tuple[float, float]  # seconds to wait before each request
    max_requests: int  # requests per run unless --max-requests says otherwise
    about: str


SPEEDS = {
    "careful": Speed(12, (3.0, 6.0), 300, "12 per page, 3-6 s apart, 300 requests: like the website itself"),
    "faster": Speed(50, (2.0, 5.0), 600, "25-50 per page, 2-5 s apart, 600 requests: about 4x quicker"),
    "fastest": Speed(50, (2.0, 3.0), 1000, "25-50 per page, 2-3 s apart, 1000 requests: most likely to be limited"),
}

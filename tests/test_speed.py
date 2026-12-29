"""Speed presets: page sizes, waits and request caps."""

from instatree import cli
from instatree.config import FOLLOWER_PAGE_MAX, SPEEDS
from instatree.web import WebSource


def counts(page_size):
    asked = []

    def get(url, params):
        asked.append((url.rsplit("/", 2)[-2], params["count"]))
        return {"users": [], "next_max_id": None}

    web = WebSource(get, "me", page_size=page_size)
    web.followers("1", 1000)
    web.following("1")
    return dict(asked)


def test_follower_pages_stop_at_25_following_pages_do_not():
    assert counts(50) == {"followers": FOLLOWER_PAGE_MAX, "following": 50}
    assert counts(12) == {"followers": 12, "following": 12}


def test_presets_get_faster():
    careful, faster, fastest = SPEEDS["careful"], SPEEDS["faster"], SPEEDS["fastest"]
    assert careful.page_size == 12 and careful.delay == (3.0, 6.0) and careful.max_requests == 300
    assert careful.max_requests < faster.max_requests < fastest.max_requests
    assert fastest.delay[1] < faster.delay[1] < careful.delay[1]


def test_open_source_uses_the_speed(monkeypatch):
    from instatree import session

    monkeypatch.setattr(session, "load_cookies", lambda user: ("me", {"sessionid": "900%3Ax"}))
    source = cli.open_source(None, None, speed="faster")
    assert source.pacer.delay == SPEEDS["faster"].delay
    assert source.pacer.max_requests == SPEEDS["faster"].max_requests
    assert source._page_size == SPEEDS["faster"].page_size
    assert source.viewer_id == "900"
    assert cli.open_source(None, 42, speed="fastest").pacer.max_requests == 42  # --max-requests wins

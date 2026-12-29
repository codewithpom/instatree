"""The live crawl status and the fetch events behind it."""

import time

from rich.console import Console
from test_serve import Batch  # pytest puts this folder on the path

from instatree.crawl import crawl
from instatree.instagram import Pacer
from instatree.progress import CrawlStatus
from instatree.store import CachedSource, Store


def shown(status):
    console = Console(width=120, color_system=None, record=True)
    console.print(status)
    return console.export_text()


def test_events_follow_every_page_and_profile(tmp_path):
    source, store = Batch(), Store(tmp_path / "t.db")
    cached = CachedSource(source, store)
    events = []
    cached.on_event = lambda event, id, **info: events.append((event, id, info))
    crawl(cached, "user100", 5, mode="hub")
    pages = [e for e in events if e[0] == "list" and e[1] == "100" and e[2]["kind"] == "followers"]
    assert pages[0][2]["page"] == 0  # announced before the first request
    assert [p[2]["people"] for p in pages[1:]] == [2, 4, 5]  # two per page, running total
    assert any(e[0] == "profile" for e in events)


def test_status_text(tmp_path):
    store = Store(tmp_path / "t.db")
    from instatree.models import Person

    store.put_person(Person("1", "hub_page", followers=1240))
    store.put_person(Person("2", "priya"))
    pacer = Pacer((3, 6), 300, sleep=lambda _: None)
    pacer.count, pacer.waiting_until = 47, time.monotonic() + 4
    status = CrawlStatus(store, 50, pacer)
    status.event("list", "1", kind="followers", page=14, people=168)
    text = shown(status)
    assert "Reading @hub_page's followers · page 14 · 168 of ~1,240 people" in text
    assert "not counted" in text and "requests 47/300" in text and "next in" in text
    status.expanded(7, 50)
    status.event("profile", "2")
    text = shown(status)
    assert "7/50" in text and "Opening @priya's profile" in text and "person 8 of 50" in text


def test_pacer_records_its_wait():
    pacer = Pacer((2, 2), None, sleep=lambda _: None)
    pacer.wait()
    assert pacer.count == 1 and pacer.waiting_until > time.monotonic()

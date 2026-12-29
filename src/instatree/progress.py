"""A live status for a crawl: who is being read, which page, and how the request budget stands."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from rich.console import Group
from rich.progress import ProgressColumn, Task
from rich.table import Table
from rich.text import Text

from instatree.banner import colour_at

if TYPE_CHECKING:
    from instatree.instagram import Pacer
    from instatree.store import Store

_WHAT = {"followers": "followers", "following": "following list"}


def gradient_bar(done: float, total: float | None, width: int = 32) -> Text:
    """A bar filled with the Instagram gradient, yellow to blue, like the banner."""
    share = min(max(done / total, 0.0), 1.0) if total else 0.0
    filled = share * width
    bar = Text(no_wrap=True)
    for i in range(width):
        colour = colour_at(i / max(width - 1, 1))
        if i + 1 <= filled:
            bar.append("\u2501", style=colour)
        elif i < filled:  # the cell the bar ends in: half drawn
            bar.append("\u257a" if filled - i < 0.5 else "\u2501", style=colour)
        else:
            bar.append("\u2501", style="grey23")
    return bar


class GradientBarColumn(ProgressColumn):
    """`gradient_bar` as a column of a rich Progress."""

    def __init__(self, width: int = 40) -> None:
        super().__init__()
        self.width = width

    def render(self, task: Task) -> Text:
        return gradient_bar(task.completed, task.total, self.width)


def _clock(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


class CrawlStatus:
    """What a crawl is doing, drawn by rich.

    `event` and `expanded` are called from the crawling thread and only store text;
    drawing (from rich's refresh thread) never touches the database.
    """

    def __init__(self, store: Store, budget: int, pacer: Pacer | None = None, done: int = 0) -> None:
        """`budget` is the whole scan's; `done` is how many a paused scan had already looked at."""
        self.store, self.budget, self.pacer = store, budget, pacer
        self.done = done
        self.spent = done
        self.started = time.monotonic()
        self.seed_phase = True  # until the first person is looked at
        self.step = "Opening the starting account"
        self.note = ""

    def _name(self, id: str) -> str:
        person = self.store.person(id)
        return f"@{person.username}" if person and person.username else id

    def event(self, event: str, id: str, **info: object) -> None:
        """Something the cache is fetching: "list" (with kind, page, people) or "profile"."""
        if event == "profile":
            self.seed_phase = False
            self.step = f"Opening {self._name(id)}'s profile"
            self.note = f"person {self.spent + 1} of {self.budget}"
            return
        if event != "list":
            return
        list_kind, page, people = info["kind"], int(info["page"]), int(info["people"])
        person = self.store.person(id)
        expected = None
        if person:
            expected = person.followers if list_kind == "followers" else person.following
        count = f"{people:,} of ~{expected:,} people" if expected else f"{people:,} people"
        where = f"page {page}" if page else "starting"
        self.step = f"Reading {self._name(id)}'s {_WHAT[list_kind]} \u00b7 {where} \u00b7 {count}"
        if self.seed_phase:
            self.note = "the starting account comes first; it is not counted in the people looked at"

    def expanded(self, spent: int, total: int) -> None:
        self.spent = self.done + spent
        self.seed_phase = False

    def __rich__(self) -> Group:
        grid = Table.grid(padding=(0, 1))
        grid.add_column(style="bold")
        grid.add_column()
        grid.add_column(style="bold")
        bar = gradient_bar(self.spent, self.budget)
        grid.add_row("People looked at", bar, f"{self.spent}/{self.budget}")
        lines = [grid, Text(self.step, style="cyan")]
        if self.note:
            lines.append(Text(self.note, style="dim"))
        lines.append(Text(self._requests(), style="dim"))
        return Group(*lines)

    def _requests(self) -> str:
        parts = []
        pacer = self.pacer
        if pacer is not None:
            cap = f"/{pacer.max_requests}" if pacer.max_requests is not None else ""
            parts.append(f"requests {pacer.count}{cap}")
            left = pacer.waiting_until - time.monotonic()
            if pacer.status:
                return f"{pacer.status} in {_clock(max(left, 0))}"
            parts.append(f"next in {left:.0f}s (paced to look human)" if left > 0.5 else "fetching\u2026")
            if pacer.slow > 1:
                parts.append(f"slowed {pacer.slow:.1f}x after a rate limit")
        parts.append(f"{_clock(time.monotonic() - self.started)} elapsed")
        return " \u00b7 ".join(parts)

"""Waiting out rate limits like the Follower Export Tool, and pausing and resuming scans."""

import json

import pytest
from typer.testing import CliRunner

from instatree import cli
from instatree.instagram import Pacer
from instatree.models import Blocked, Person
from instatree.store import Scan, Store
from instatree.web import WebSource, error_for


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(round(seconds))
        self.now += seconds

    def __call__(self):
        return self.now


def pacer(clock, cap=None):
    # Fixed 2 s waits and no jitter, so the backoff numbers are exact.
    return Pacer(
        (2, 2), cap, sleep=clock.sleep, uniform=lambda a, b: 1.0 if (a, b) == (0.8, 1.2) else a, clock=clock
    )


def test_which_errors_are_worth_waiting_out():
    assert error_for(429, "").retry == "throttle"
    assert (
        error_for(400, '{"message": "Please wait a few minutes before you try again."}').retry == "throttle"
    )
    assert error_for(503, "").retry == "transient"
    assert error_for(400, '{"message": "checkpoint_required"}').retry is None
    assert Blocked("request cap reached").retry is None


def test_rate_limits_double_the_wait_and_slow_everything_down():
    clock = Clock()
    p = pacer(clock)
    waits = []
    for _ in range(6):
        assert p.back_off("throttle")
        waits.append(clock.slept[-1])
    assert waits == [150, 300, 600, 1200, 1800, 1800]  # 2.5 minutes, doubling, at most 30
    assert p.slow == 3.0  # 1.5x a time, at most 3x
    assert not p.back_off("throttle")  # the 7th: give up
    p.wait()
    assert clock.slept[-1] == 6  # 2 s, three times slower


def test_quiet_time_brings_the_speed_back():
    clock = Clock()
    p = pacer(clock)
    p.back_off("throttle")
    p.succeeded()
    assert p.slow == 1.5
    clock.now += 1801  # 30 quiet minutes
    p.succeeded()
    assert p.slow == 1.0
    p.back_off("throttle")
    assert clock.slept[-1] == 150  # starts over


def test_hiccups_reset_after_a_success():
    clock = Clock()
    p = pacer(clock)
    p.back_off("transient")
    p.back_off("transient")
    assert clock.slept[-2:] == [30, 60]
    p.succeeded()
    p.back_off("transient")
    assert clock.slept[-1] == 30
    assert p.slow == 1.0  # hiccups never slow things down


def test_web_source_retries_through_a_rate_limit():
    clock = Clock()
    answers = [Blocked("HTTP 429 from Instagram", "throttle"), {"users": [{"pk": "5", "username": "five"}]}]

    def get(url, params):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    web = WebSource(get, "me", pacer=pacer(clock))
    assert [p.username for p in web.following("1")] == ["five"]
    assert 150 in clock.slept


def test_web_source_does_not_retry_a_checkpoint():
    def get(url, params):
        raise Blocked("Instagram says checkpoint_required (HTTP 400)")

    with pytest.raises(Blocked):
        WebSource(get, "me", pacer=pacer(Clock())).following("1")


class Interrupting:
    """A fake Instagram where the user presses Ctrl+C after `stop_after` following lists."""

    def __init__(self, stop_after):
        self.stop_after = stop_after
        self.lists = 0
        self.viewer_id = None
        self.pacer = None

    def profile(self, key):
        id = key.removeprefix("user")
        return Person(id, f"user{id}")

    def followers(self, id, limit):
        return [Person(str(i), f"user{i}") for i in range(1, 9)] if id == "0" else []

    def following(self, id):
        if id != "0":
            self.lists += 1
            if self.lists > self.stop_after:
                raise KeyboardInterrupt
        return [Person("0", "user0")]


def run_crawl(monkeypatch, tmp_path, source, *args):
    monkeypatch.setattr(cli, "open_source", lambda *a, **k: source)
    db, out = tmp_path / "t.db", tmp_path / "out"
    return CliRunner().invoke(cli.app, ["crawl", "user0", "--db", str(db), "--out", str(out), *args]), db, out


def test_ctrl_c_pauses_and_resume_finishes_the_budget(monkeypatch, tmp_path):
    result, db, out = run_crawl(
        monkeypatch, tmp_path, Interrupting(stop_after=3), "--budget", "6", "--mode", "hub"
    )
    assert result.exit_code == 0, result.output
    assert "Paused 3 of 6 people looked at" in result.output and "--resume" in result.output
    assert (out / "index.html").is_file()  # the tree so far is drawn
    store = Store(db)
    assert store.scan("user0") == Scan("user0", "hub", 6, 3, "careful", finished=False)
    store.close()

    result, db, out = run_crawl(monkeypatch, tmp_path, Interrupting(stop_after=99), "--resume")
    assert result.exit_code == 0, result.output
    assert "Resuming user0: 3 of 6" in result.output and "Looked at 6 of 6 people." in result.output
    store = Store(db)
    assert store.scan("user0").finished and store.paused_scans() == []
    store.close()
    nodes = json.loads((out / "graph.json").read_text(encoding="utf-8"))["nodes"]
    assert sum(n["expanded"] for n in nodes) == 7  # the seed and 6 people


def test_resume_needs_a_paused_scan(monkeypatch, tmp_path):
    result, _, _ = run_crawl(monkeypatch, tmp_path, Interrupting(99), "--resume")
    assert result.exit_code == 1 and "No paused scan of user0" in result.output

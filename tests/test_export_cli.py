"""export-me, merging an export, and the crawl, export-me, login and demo commands (no network)."""

import json

from test_crawl import TinySource
from typer.testing import CliRunner

from instatree import cli, session
from instatree.crawl import crawl
from instatree.export import export_me
from instatree.models import Blocked
from instatree.store import CachedSource, Store

runner = CliRunner()


def circle(viewer="me", **extra):
    """s is the seed page; me follows a (in the circle), x (follows me back), y (stranger) and s."""
    follows = {"s": "", "a": "s me", "b": "s", "me": "s a x y", "x": "me", "y": "", **extra}
    source = TinySource(follows, private=["me"])
    source.viewer = viewer
    return source


class Flaky:
    """Passes calls to a source, then raises Blocked from call number `after` on."""

    def __init__(self, source, after):
        self.source, self.after, self.calls = source, after, 0
        self.viewer = getattr(source, "viewer", None)

    def __getattr__(self, name):
        method = getattr(self.source, name)  # only what the source has

        def call(*args):
            self.calls += 1
            if self.calls >= self.after:
                raise Blocked("429 Too Many Requests")
            return method(*args)

        return call


def test_export_keeps_only_circle_and_mutuals():
    source = circle()
    source.private = set()  # the viewer can always read their own lists
    data = export_me(source, "s")
    assert data["version"] == 1 and data["seed"] == "s" and data["exporter"] == "me"
    assert data["follows"] == {"me": ["a", "s", "x"]}
    people = {p["id"]: p for p in data["people"]}
    assert set(people) == {"me", "a", "s", "x"}
    assert data["people"][0]["id"] == "me" and data["people"][0]["followers"] == 100


def test_private_exporter_is_merged_and_crawled(tmp_path):
    exporter = circle()
    exporter.private = set()
    export = tmp_path / "me.json"
    export.write_text(json.dumps(export_me(exporter, "s")), encoding="utf-8")

    crawler = circle()  # me is private to everyone else
    store = Store(tmp_path / "c.db")
    store.merge(export)
    net = crawl(CachedSource(crawler, store), "s", budget=10, mode="hub")
    assert "me" in net.expanded and net.follows["me"] == {"a", "s", "x"}


def test_crawl_command_saves_progress_when_blocked(tmp_path, monkeypatch):
    big = {"s": "", **{f"f{i}": "s" for i in range(12)}}
    for i in range(12):
        big[f"f{i}"] += f" f{(i + 1) % 12}"
    flaky = Flaky(TinySource(big), after=10)
    monkeypatch.setattr(cli, "open_source", lambda *args, **kwargs: flaky)
    db, out = tmp_path / "c.db", tmp_path / "out"
    args = ["crawl", "s", "--db", str(db), "--out", str(out), "--budget", "50", "--mode", "hub"]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Stopped" in result.output and "429" in result.output
    assert (out / "index.html").exists() and (out / "graph.json").exists()
    calls = flaky.calls
    graph = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert 1 < len(graph["nodes"]) <= 13 and flaky.calls == calls

    flaky.after = 10**6
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0 and "Stopped" not in result.output
    graph = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert len(graph["nodes"]) == 13


def test_crawl_command_with_nothing_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "open_source", lambda *args, **kwargs: Flaky(circle(), after=1))
    result = runner.invoke(cli.app, ["crawl", "s", "--db", str(tmp_path / "c.db"), "--out", str(tmp_path)])
    assert result.exit_code == 1 and "Nothing cached yet" in result.output


def test_export_me_command(tmp_path, monkeypatch):
    source = circle()
    source.private = set()
    monkeypatch.setattr(cli, "open_source", lambda *args, **kwargs: source)
    out = tmp_path / "me.json"
    result = runner.invoke(cli.app, ["export-me", "s", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["follows"] == {"me": ["a", "s", "x"]}

    monkeypatch.setattr(cli, "open_source", lambda *args, **kwargs: Flaky(circle(), after=1))
    assert runner.invoke(cli.app, ["export-me", "s", "--out", str(out)]).exit_code == 1


def test_login_never_echoes_secrets(tmp_path, monkeypatch):
    seen = {}

    def fake_cookie(username, sessionid, loader=None):
        seen["cookie"] = sessionid
        return tmp_path / "session-someone"

    def fake_password(username, password, two_factor, loader=None):
        seen["password"], seen["code"] = password, two_factor()
        return tmp_path / "session-someone"

    def fake_firefox(username, profile_dir=None):
        seen["firefox"] = username
        return tmp_path / "session-someone"

    monkeypatch.setattr(session, "login_with_sessionid", fake_cookie)
    monkeypatch.setattr(session, "login_with_password", fake_password)
    monkeypatch.setattr(session, "login_from_firefox", fake_firefox)

    result = runner.invoke(cli.app, ["login", "someone"], input="PASS123\n654321\n")
    assert result.exit_code == 0, result.output
    assert seen["password"] == "PASS123" and seen["code"] == "654321"
    result = runner.invoke(cli.app, ["login", "someone", "--cookie"], input="SECRET123\n")
    assert result.exit_code == 0 and seen["cookie"] == "SECRET123"
    assert runner.invoke(cli.app, ["login", "someone", "--firefox"]).exit_code == 0
    assert seen["firefox"] == "someone"
    for secret in ("PASS123", "654321", "SECRET123"):
        assert secret not in result.output
    assert "Logged in as someone" in result.output
    assert runner.invoke(cli.app, ["login", "someone", "--firefox", "--cookie"]).exit_code != 0


def test_demo_output_is_unchanged(tmp_path):
    result = runner.invoke(cli.app, ["demo", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "mode=hub people=151 expanded=140 private=11 links=1169 groups=12" in result.output

"""Saving trees by name, and the gradient progress bar."""

import json
from datetime import datetime

from typer.testing import CliRunner

from instatree import cli
from instatree.banner import colour_at
from instatree.progress import gradient_bar
from instatree.saves import find_saved, save_tree, saved_trees, slug

runner = CliRunner()


def make_tree(out, account="priya.k", people=3):
    out.mkdir(parents=True, exist_ok=True)
    nodes = [
        {"id": str(i), "username": account if i == 0 else f"p{i}", "group": i % 2} for i in range(people)
    ]
    links = [{"source": "0", "target": "1"}]
    (out / "graph.json").write_text(json.dumps({"seed": "0", "nodes": nodes, "links": links}))
    (out / "index.html").write_text(f"<p>{people}</p>")


def test_saves_keep_old_trees_and_list_newest_first(tmp_path):
    out, root = tmp_path / "out", tmp_path / "saves"
    make_tree(out, people=3)
    first = save_tree(out, "College friends", root, datetime(2026, 1, 1, 10, 0))
    make_tree(out, people=5)  # a later scan replaces out/
    second = save_tree(out, "After the trip", root, datetime(2026, 2, 1, 10, 0))
    assert second.people == 5
    assert (first.path / "index.html").read_text() == "<p>3</p>"  # the old tree is untouched
    assert [s.name for s in saved_trees(root)] == ["After the trip", "College friends"]
    assert (first.account, first.people, first.links, first.groups) == ("priya.k", 3, 1, 2)
    assert first.path.name == "college-friends"
    assert find_saved("college-friends", root).name == "College friends"


def test_same_name_replaces_and_clashing_folders_get_numbers(tmp_path):
    out, root = tmp_path / "out", tmp_path / "saves"
    make_tree(out, people=3)
    save_tree(out, "trip", root)
    make_tree(out, people=4)
    again = save_tree(out, "trip", root)
    other = save_tree(out, "Trip!", root)  # same folder name, different save
    assert again.path.name == "trip" and again.people == 4
    assert other.path.name == "trip-2"
    assert len(saved_trees(root)) == 2
    assert slug("  !!  ") == "tree"


def test_save_and_saved_commands(tmp_path, monkeypatch):
    out, root = tmp_path / "out", tmp_path / "saves"
    assert runner.invoke(cli.app, ["save", "x", "--out", str(out), "--saves", str(root)]).exit_code == 1
    make_tree(out)
    result = runner.invoke(cli.app, ["save", "college friends", "--out", str(out), "--saves", str(root)])
    assert result.exit_code == 0 and 'Saved as "college friends"' in result.output
    listed = runner.invoke(cli.app, ["saved", "--saves", str(root)]).output
    assert "college friends \u00b7 @priya.k \u00b7 3 people" in listed
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert runner.invoke(cli.app, ["saved", "college friends", "--saves", str(root)]).exit_code == 0
    assert opened and opened[0].endswith("college-friends/index.html")
    assert runner.invoke(cli.app, ["saved", "nope", "--saves", str(root)]).exit_code == 1


def test_progress_bar_runs_through_the_instagram_gradient():
    full = gradient_bar(10, 10, width=10)
    colours = [str(span.style) for span in full.spans]
    assert colours[0] == colour_at(0) and colours[-1] == colour_at(1)  # yellow to blue
    assert len(set(colours)) == 10
    half = gradient_bar(5, 10, width=10)
    assert [str(s.style) for s in half.spans][5:] == ["grey23"] * 5
    assert gradient_bar(0, 0, width=4).plain == "\u2501" * 4

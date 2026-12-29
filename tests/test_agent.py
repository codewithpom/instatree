"""The questions behind `instatree mcp`, on the fake network."""

import asyncio
import json
import shutil

import pytest
from typer.testing import CliRunner

from instatree.agent import AgentError, Analyst
from instatree.cli import app
from instatree.fake import HUB_USERNAME, make_fake
from instatree.mcp_server import build_server
from instatree.models import Blocked
from instatree.saves import save_tree


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    assert CliRunner().invoke(app, ["demo", "--out", str(folder)]).exit_code == 0
    return folder


@pytest.fixture
def analyst(demo, tmp_path):
    for name in ("graph.json", "index.html", "demo-139.db"):
        shutil.copy(demo / name, tmp_path / name)
    fake = make_fake()
    return Analyst(tmp_path / "demo-139.db", tmp_path, tmp_path / "saves", source=lambda cap: fake)


def _two_friends(analyst):
    """Two linked people other than the hub."""
    tree = analyst.tree()
    link = next(
        l for l in tree.data["links"] if tree.seed["id"] not in (l["a"], l["b"]) and l["kind"] == "mutual"
    )
    return tree.by_id[link["a"]]["username"], tree.by_id[link["b"]]["username"]


def test_trees_are_listed_and_found_by_name_save_or_account(analyst, tmp_path):
    save_tree(tmp_path, "college friends", tmp_path / "saves")
    listed = analyst.list_trees()
    assert [t["name"] for t in listed["trees"]] == ["latest", "college friends"]
    assert listed["people_in_cache"] > 100
    latest = analyst.tree()
    assert len(analyst.tree("College Friends").data["nodes"]) == len(latest.data["nodes"])
    # An account in the cache is drawn on the spot.
    assert analyst.tree("@" + HUB_USERNAME.upper()).seed["username"] == HUB_USERNAME
    with pytest.raises(AgentError, match="list_trees"):
        analyst.tree("nobody_here")


def test_overview_person_and_friends(analyst):
    overview = analyst.overview(None)
    assert overview["account"] == HUB_USERNAME
    assert overview["people"] > 100 and overview["groups"]
    assert set(overview["gender_mix"]) >= {"female", "male", "unknown"}
    a, _ = _two_friends(analyst)
    person = analyst.person(f" @{a.upper()} ", None, 5)
    assert person["username"] == a
    assert len(person["strongest_links"]) <= 5
    strengths = [row["strength"] for row in person["strongest_links"]]
    assert strengths == sorted(strengths, reverse=True)
    assert person["gender"]["likely"] in ("female", "male", "unknown")
    friends = analyst.friends(a, None, 100, 50, None)
    assert all(row["strength"] >= 50 for row in friends["links"])


def test_names_that_are_not_exact_get_suggestions(analyst):
    a, _ = _two_friends(analyst)
    with pytest.raises(AgentError, match="Did you mean"):
        analyst.person(a[:-1], None, 5)
    with pytest.raises(AgentError, match="find_people"):
        analyst.person("zzzz_nobody", None, 5)
    assert analyst.find_people(a[:-1], None, 5)["matches"]


def test_mutual_friends_paths_groups_and_rankings(analyst):
    a, b = _two_friends(analyst)
    mutual = analyst.mutual(a, b, None, 10)
    assert mutual["direct_link"]["kind"] == "mutual"
    path = analyst.path(a, b, None)
    assert path["path"][0]["from"] == a and path["path"][-1]["to"] == b
    group = analyst.group(None, a, None, 500)
    assert a in [m["username"] for m in group["members"]]
    assert analyst.gender_mix(None, a, None)["people"] == analyst.person(a, None, 1)["links"]
    top = analyst.rank(None, "links", 3)["people"]
    assert top[0]["links"] >= top[-1]["links"]
    with pytest.raises(AgentError):
        analyst.rank(None, "height", 3)


def test_old_trees_get_todays_guesses_and_your_corrections(analyst, tmp_path):
    path = tmp_path / "graph.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    node = data["nodes"][1]
    node.update(full_name="Sagnik Ghosh", gender=None, gender_p=0, gender_from="")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert analyst.person(node["username"], None, 1)["gender"]["likely"] == "male"


def test_lists_come_from_the_cache_or_instagram(analyst):
    cached = analyst.fetch_list(HUB_USERNAME, "following", 5, False, 10)
    assert cached["read_from"] == "cache" and cached["complete"] and cached["returned"] <= 5
    outsider = next(p for p in make_fake().people.values() if p.username == "fake_batch_0")
    fetched = analyst.fetch_list(outsider.username, "followers", 50, False, 10)
    assert fetched["read_from"] == "instagram" and fetched["username"] == outsider.username
    again = analyst.fetch_list(outsider.username, "followers", 50, False, 10)
    assert again["read_from"] == "cache"
    with pytest.raises(AgentError, match="following or followers"):
        analyst.fetch_list(HUB_USERNAME, "likes", 5, False, 10)


def test_a_refused_fetch_says_how_far_it_got(analyst):
    class Refusing:
        def profile(self, key):
            raise Blocked("request cap reached")

        followers = following = profile

    analyst._open_source = lambda cap: Refusing()
    with pytest.raises(AgentError, match="refused"):
        analyst.fetch_list("someone_new", "following", 5, False, 1)
    hub = analyst.fetch_list(HUB_USERNAME, "following", 5, True, 1)
    assert hub["complete"] is False and "call again" in hub["note"]


def test_offline_server_never_reads_instagram(analyst):
    analyst._open_source = None
    with pytest.raises(AgentError, match="turned off"):
        analyst.fetch_profile("someone_new", False)


def test_mcp_server_lists_tools_and_reports_errors_readably(analyst):
    from mcp.server.mcpserver.exceptions import ToolError

    server = build_server(analyst)

    async def run():
        tools = {t.name for t in await server.list_tools()}
        assert {"tree_overview", "person", "fetch_following", "fetch_followers", "connection_path"} <= tools
        result = await server.call_tool("tree_overview", {})
        assert json.loads(result.content[0].text)["account"] == HUB_USERNAME
        with pytest.raises(ToolError, match="find_people"):
            await server.call_tool("person", {"username": "zzzz_nobody"})

    asyncio.run(run())


def test_redraw_uses_the_cache_only(analyst, tmp_path):
    result = CliRunner().invoke(
        app, ["redraw", "--db", str(tmp_path / "demo-139.db"), "--out", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    empty = CliRunner().invoke(
        app, ["redraw", "--db", str(tmp_path / "none.db"), "--out", str(tmp_path / "x")]
    )
    assert empty.exit_code == 1

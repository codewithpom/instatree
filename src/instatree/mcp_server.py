"""`instatree mcp`: the trees as tools for an AI agent (Claude Code, Claude Desktop, any MCP client).

It runs on this computer over stdio. Analysis tools read only local files. The two fetch
tools read Instagram with your saved login, paced like a careful crawl and capped per call.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from instatree.agent import AgentError, Analyst
from instatree.models import Source
from instatree.saves import SAVES

INSTRUCTIONS = """\
instatree maps who is friends with whom around one Instagram account. A tree is people
(nodes) and scored links between them: strength 0-100, labelled close friends, friends,
likely friends or follows; mutual follows score higher. Groups are friend circles found
in the links. Gender is a guess from names, usernames and bios: say "likely" and never
present it as fact about a person.

Start with list_trees, then tree_overview. Most tools take `tree`: a saved tree's name,
a cached account's username, or nothing for the last tree built. Usernames may be given
with or without @. fetch_profile and fetch_list read Instagram itself: use them only when
the cache lacks what is needed, and keep max_requests small.
"""

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
LIVE = ToolAnnotations(read_only_hint=True, open_world_hint=True, idempotent_hint=True)

TreeArg = Annotated[
    str | None,
    Field(description="Saved tree name, cached account username, or omit for the last tree built."),
]
User = Annotated[str, Field(description="Instagram username, with or without @ (a display name also works).")]
Limit = Annotated[int, Field(ge=1, le=500, description="Most rows to return.")]


def _ask(question: Callable[..., dict], *args) -> dict:
    """Run one question; a question that cannot be answered reaches the agent as a readable error."""
    try:
        return question(*args)
    except AgentError as e:
        raise ToolError(str(e)) from None


def build_server(analyst: Analyst) -> MCPServer:
    server = MCPServer("instatree", instructions=INSTRUCTIONS)

    @server.tool(annotations=READ)
    def list_trees() -> dict:
        """The trees there are to analyse: the last one built, saved trees, and accounts in the cache."""
        return _ask(analyst.list_trees)

    @server.tool(annotations=READ)
    def tree_overview(tree: TreeArg = None) -> dict:
        """Size, link kinds, friend groups, roles (connector, most followed), gender mix, best-connected people."""
        return _ask(analyst.overview, tree)

    @server.tool(annotations=READ)
    def find_people(
        query: Annotated[str, Field(description="Part of a username or display name.")],
        tree: TreeArg = None,
        limit: Limit = 20,
    ) -> dict:
        """Search a tree by part of a username or name."""
        return _ask(analyst.find_people, query, tree, limit)

    @server.tool(annotations=READ)
    def person(username: User, tree: TreeArg = None, limit: Limit = 10) -> dict:
        """One person: profile, likely gender, group, place in the tree and strongest links."""
        return _ask(analyst.person, username, tree, limit)

    @server.tool(annotations=READ)
    def friends(
        username: User,
        tree: TreeArg = None,
        limit: Limit = 50,
        min_strength: Annotated[float, Field(ge=0, le=100, description="Leave out weaker links.")] = 0,
        gender: Annotated[
            Literal["female", "male", "unknown"] | None,
            Field(description="Only people likely of this gender."),
        ] = None,
    ) -> dict:
        """Someone's links in the tree, strongest first."""
        return _ask(analyst.friends, username, tree, limit, min_strength, gender)

    @server.tool(annotations=READ)
    def mutual_friends(a: User, b: User, tree: TreeArg = None, limit: Limit = 30) -> dict:
        """People linked to both, and how the two are linked to each other."""
        return _ask(analyst.mutual, a, b, tree, limit)

    @server.tool(annotations=READ)
    def connection_path(a: User, b: User, tree: TreeArg = None) -> dict:
        """How two people are connected, through the strongest links."""
        return _ask(analyst.path, a, b, tree)

    @server.tool(annotations=READ)
    def group_members(
        group: Annotated[int | None, Field(description="Group number from tree_overview.")] = None,
        username: Annotated[str | None, Field(description="Or: someone in the group.")] = None,
        tree: TreeArg = None,
        limit: Limit = 100,
    ) -> dict:
        """Who is in a friend group, best connected first."""
        return _ask(analyst.group, group, username, tree, limit)

    @server.tool(annotations=READ)
    def gender_mix(
        tree: TreeArg = None,
        username: Annotated[str | None, Field(description="Only this person's links.")] = None,
        group: Annotated[int | None, Field(description="Only this group.")] = None,
    ) -> dict:
        """Likely women, men and unknown: in the whole tree, someone's links, or a group."""
        return _ask(analyst.gender_mix, tree, username, group)

    @server.tool(annotations=READ)
    def top_people(
        by: Annotated[
            Literal["links", "strength", "followers", "following"], Field(description="What to rank by.")
        ] = "links",
        tree: TreeArg = None,
        limit: Limit = 20,
    ) -> dict:
        """The most connected, most strongly connected, or most followed people in a tree."""
        return _ask(analyst.rank, tree, by, limit)

    @server.tool(annotations=LIVE)
    def fetch_profile(
        username: User,
        refresh: Annotated[bool, Field(description="Read Instagram even if the profile is cached.")] = False,
    ) -> dict:
        """A profile (name, bio, counts, private or not), from the cache or Instagram. One request."""
        return _ask(analyst.fetch_profile, username, refresh)

    @server.tool(annotations=LIVE)
    def fetch_following(
        username: User,
        limit: Limit = 200,
        refresh: Annotated[
            bool, Field(description="Read Instagram again even if the list is cached.")
        ] = False,
        max_requests: Annotated[int, Field(ge=1, le=100, description="Instagram requests allowed.")] = 20,
    ) -> dict:
        """Everyone an account follows, from the cache or Instagram (saved and continued across calls)."""
        return _ask(analyst.fetch_list, username, "following", limit, refresh, max_requests)

    @server.tool(annotations=LIVE)
    def fetch_followers(
        username: User,
        limit: Limit = 200,
        refresh: Annotated[
            bool, Field(description="Read Instagram again even if the list is cached.")
        ] = False,
        max_requests: Annotated[int, Field(ge=1, le=100, description="Instagram requests allowed.")] = 20,
    ) -> dict:
        """An account's followers (up to `limit`), from the cache or Instagram."""
        return _ask(analyst.fetch_list, username, "followers", limit, refresh, max_requests)

    return server


def serve(
    db: Path,
    out: Path,
    saves: Path = SAVES,
    source: Callable[[int], Source] | None = None,
) -> None:
    build_server(Analyst(db, out, saves, source)).run("stdio")

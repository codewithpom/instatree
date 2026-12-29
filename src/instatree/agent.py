"""Let an AI agent read and analyse trees: the questions behind the `instatree mcp` tools.

Everything here answers from files on this computer (the cache, the last tree and saved
trees), except `fetch_profile` and `fetch_list`, which read Instagram with the saved
login, paced and capped like a crawl. Gender is always a guess and is labelled so.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import networkx as nx

from instatree.gender import guess
from instatree.models import Blocked, Person, PrivateAccount, Source
from instatree.saves import SAVES, find_saved, saved_trees
from instatree.store import NO_LIMIT, CachedSource, Store

LATEST = "latest"
NOT_FOUND = "No one called {name!r} in this tree."


class AgentError(Exception):
    """A question that cannot be answered as asked; the message says what to do instead."""


def clean(name: str) -> str:
    """ "@Riya.Sharma " -> "riya.sharma"."""
    return name.strip().lstrip("@").strip().lower()


def _mix(nodes: list[dict]) -> dict:
    counts = Counter(n.get("gender") or "unknown" for n in nodes)
    total = len(nodes) or 1
    return {
        g: {"people": counts[g], "share": round(counts[g] / total, 3)} for g in ("female", "male", "unknown")
    } | {"note": "Likely gender, guessed from names, usernames and bios. Guesses can be wrong."}


def _gender(node: dict) -> dict:
    if not node.get("gender"):
        return {"likely": "unknown", "from": node.get("gender_from") or None}
    return {"likely": node["gender"], "confidence": node.get("gender_p"), "from": node.get("gender_from")}


@dataclass
class Tree:
    """One tree's data (the viewer's graph.json), indexed for questions."""

    data: dict
    source: str  # where it came from, for the agent to quote
    by_id: dict[str, dict] = field(init=False)
    by_name: dict[str, dict] = field(init=False)
    adjacent: dict[str, list[tuple[str, dict]]] = field(init=False)

    fixes: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Trees keep the guesses of the day they were built; guess again with today's tables.
        for node in self.data["nodes"]:
            person = Person(
                node["id"], node.get("username") or "", full_name=node.get("full_name"), bio=node.get("bio")
            )
            g = guess(person, self.fixes.get(node["id"]))
            node["gender"], node["gender_p"], node["gender_from"] = g.gender, g.confidence, g.source
        self.by_id = {n["id"]: n for n in self.data["nodes"]}
        self.by_name = {n["username"].lower(): n for n in self.data["nodes"] if n.get("username")}
        self.adjacent = {id: [] for id in self.by_id}
        for link in self.data["links"]:
            if link["a"] in self.by_id and link["b"] in self.by_id:
                self.adjacent[link["a"]].append((link["b"], link))
                self.adjacent[link["b"]].append((link["a"], link))
        for links in self.adjacent.values():
            links.sort(key=lambda pair: -pair[1]["score"])

    @property
    def seed(self) -> dict | None:
        return self.by_id.get(self.data["seed"]) or self.by_name.get(str(self.data["seed"]).lower())

    def find(self, name: str) -> dict:
        """A person by username, ID or display name; ambiguous or unknown names raise `AgentError`."""
        key = clean(name)
        if not key:
            raise AgentError("Give a username.")
        if node := self.by_name.get(key) or self.by_id.get(key):
            return node
        named = [n for n in self.data["nodes"] if (n.get("full_name") or "").strip().lower() == key]
        if len(named) == 1:
            return named[0]
        close = named or self.search(key, 8)
        if not close:
            raise AgentError(NOT_FOUND.format(name=name) + " Try find_people with part of the name.")
        names = ", ".join(
            f"@{n['username']}" + (f" ({n['full_name']})" if n.get("full_name") else "") for n in close
        )
        raise AgentError(f"{name!r} is not an exact username here. Did you mean: {names}?")

    def search(self, query: str, limit: int) -> list[dict]:
        """People whose username or display name contains `query`, best known first."""
        q = clean(query)
        hits = [
            n
            for n in self.data["nodes"]
            if q in n["username"].lower() or q in (n.get("full_name") or "").lower()
        ]
        hits.sort(key=lambda n: (not n["username"].lower().startswith(q), -len(self.adjacent[n["id"]])))
        return hits[:limit]

    def brief(self, node: dict) -> dict:
        """Who someone is, in a few fields."""
        return {
            "username": node["username"],
            "name": node.get("full_name"),
            "gender": _gender(node),
            "group": node.get("group"),
            "links": len(self.adjacent[node["id"]]),
        }

    def link_row(self, node: dict, link: dict) -> dict:
        return self.brief(node) | {
            "strength": round(link["score"], 1),
            "label": link["label"],
            "kind": link["kind"],
            "shared_connections": link["shared"],
        }

    def groups(self) -> dict[int, list[dict]]:
        groups: dict[int, list[dict]] = {}
        for node in self.data["nodes"]:
            if node.get("group") is not None:
                groups.setdefault(node["group"], []).append(node)
        for members in groups.values():
            members.sort(key=lambda n: -len(self.adjacent[n["id"]]))
        return groups


class Analyst:
    """Answers questions about trees from the cache, the last tree and saved trees."""

    def __init__(
        self,
        db: Path = Path("instatree.db"),
        out: Path = Path("out"),
        saves: Path = SAVES,
        source: Callable[[int], Source] | None = None,
    ) -> None:
        self.db, self.out, self.saves = db, out, saves
        self._open_source = source  # max_requests -> a live, paced Instagram source
        self._built: dict[str, tuple[float, Tree]] = {}

    # ---- trees

    def tree(self, name: str | None = None) -> Tree:
        """The last tree built, a saved tree by name, or a fresh tree from the cache for an account."""
        name = (name or LATEST).strip()
        if name.lower() == LATEST:
            path = self.out / "graph.json"
            if not path.is_file():
                raise AgentError(
                    "No tree has been built yet. Name a saved tree or a cached account (list_trees)."
                )
            return Tree(
                json.loads(path.read_text(encoding="utf-8")), f"the last tree built ({path})", self._fixes()
            )
        if saved := find_saved(name, self.saves):
            data = json.loads((saved.path / "graph.json").read_text(encoding="utf-8"))
            when = saved.saved_at[:16].replace("T", " ")
            return Tree(data, f'saved tree "{saved.name}" from {when}', self._fixes())
        return self._from_cache(clean(name))

    def _fixes(self) -> dict[str, str]:
        """The user's own gender corrections, which always win over a guess."""
        if not self.db.is_file():
            return {}
        store = Store(self.db)
        try:
            return store.gender_fixes()
        finally:
            store.close()

    def _from_cache(self, account: str) -> Tree:
        if not self.db.is_file():
            raise AgentError(f"No tree or cached account called {account!r}, and no cache at {self.db}.")
        stamp = self.db.stat().st_mtime
        if (hit := self._built.get(account)) and hit[0] == stamp:
            return hit[1]
        from instatree.cli import graph_data, offline_network

        store = Store(self.db)
        try:
            if store.person(account) is None:
                raise AgentError(f"No saved tree or cached account called {account!r}. See list_trees.")
            try:
                net = offline_network(store, account, "auto")
            except (Blocked, PrivateAccount):
                raise AgentError(
                    f"@{account} is cached, but none of their lists are, so there is no tree."
                ) from None
            store_fixes = store.gender_fixes()
            data = graph_data(net, store.pinned(), gender_fixes=store_fixes)
        finally:
            store.close()
        tree = Tree(data, f"the cache, built now for @{account}", store_fixes)
        self._built[account] = (stamp, tree)
        return tree

    def list_trees(self) -> dict:
        trees = []
        if (self.out / "graph.json").is_file():
            data = json.loads((self.out / "graph.json").read_text(encoding="utf-8"))
            seed = Tree(data, "").seed
            trees.append({"name": LATEST, "account": seed and seed["username"], "people": len(data["nodes"])})
        for saved in saved_trees(self.saves):
            trees.append(
                {
                    "name": saved.name,
                    "account": saved.account,
                    "people": saved.people,
                    "saved_at": saved.saved_at,
                }
            )
        accounts = []
        if self.db.is_file():
            store = Store(self.db)
            try:
                rows = store.db.execute(
                    "SELECT username, spent, budget, finished FROM scans ORDER BY rowid DESC"
                )
                accounts = [
                    {
                        "account": r["username"],
                        "scanned": f"{r['spent']} of {r['budget']} people",
                        "paused": not r["finished"],
                    }
                    for r in rows
                ]
                people = store.db.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            finally:
                store.close()
        else:
            people = 0
        return {
            "trees": trees,
            "cached_accounts": accounts,
            "people_in_cache": people,
            "how_to_use": "Pass a tree's name, or a cached account's username, as `tree` to other tools. "
            "Leave it out for the last tree built.",
        }

    # ---- questions

    def overview(self, tree: str | None) -> dict:
        t = self.tree(tree)
        groups = t.groups()
        others = [n for n in t.data["nodes"] if n is not t.seed]
        roles = {
            key: t.by_id[id]["username"]
            for key, id in t.data.get("roles", {}).items()
            if id and id in t.by_id
        }
        return {
            "tree": t.source,
            "account": t.seed and t.seed["username"],
            "people": len(t.data["nodes"]),
            "links": len(t.data["links"]),
            "link_kinds": dict(Counter(link["label"] for link in t.data["links"])),
            "private_accounts": sum(1 for n in others if n.get("private")),
            "expanded": sum(1 for n in others if n.get("expanded")),
            "roles": roles,
            "gender_mix": _mix(others),
            "groups": [
                {
                    "group": g,
                    "people": len(members),
                    "best_connected": [m["username"] for m in members[:5]],
                    "gender_mix": _mix(members),
                }
                for g, members in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:20]
            ],
            "most_connected": [
                t.brief(n) for n in sorted(others, key=lambda n: -len(t.adjacent[n["id"]]))[:10]
            ],
        }

    def find_people(self, query: str, tree: str | None, limit: int) -> dict:
        t = self.tree(tree)
        return {"tree": t.source, "matches": [t.brief(n) for n in t.search(query, limit)]}

    def person(self, username: str, tree: str | None, limit: int) -> dict:
        t = self.tree(tree)
        node = t.find(username)
        parent = t.by_id.get(node.get("parent") or "")
        links = t.adjacent[node["id"]]
        return {
            "tree": t.source,
            "username": node["username"],
            "name": node.get("full_name"),
            "bio": node.get("bio"),
            "followers": node.get("followers"),
            "following": node.get("following"),
            "private": node.get("private"),
            "verified": node.get("verified"),
            "lists_read": node.get("expanded"),
            "gender": _gender(node),
            "group": node.get("group"),
            "tree_parent": parent and parent["username"],
            "is_seed": node is t.seed,
            "links": len(links),
            "links_gender_mix": _mix([t.by_id[o] for o, _ in links]),
            "strongest_links": [t.link_row(t.by_id[o], link) for o, link in links[:limit]],
            "instagram": f"https://www.instagram.com/{node['username']}/",
        }

    def friends(
        self, username: str, tree: str | None, limit: int, min_strength: float, gender: str | None
    ) -> dict:
        t = self.tree(tree)
        node = t.find(username)
        rows = [
            t.link_row(t.by_id[o], link)
            for o, link in t.adjacent[node["id"]]
            if link["score"] >= min_strength
            and (not gender or (t.by_id[o].get("gender") or "unknown") == gender)
        ]
        return {"tree": t.source, "username": node["username"], "total": len(rows), "links": rows[:limit]}

    def mutual(self, a: str, b: str, tree: str | None, limit: int) -> dict:
        t = self.tree(tree)
        x, y = t.find(a), t.find(b)
        xs = {o: link for o, link in t.adjacent[x["id"]]}
        ys = {o: link for o, link in t.adjacent[y["id"]]}
        direct = xs.get(y["id"])
        both = sorted(set(xs) & set(ys), key=lambda o: -(xs[o]["score"] + ys[o]["score"]))
        return {
            "tree": t.source,
            "between": [x["username"], y["username"]],
            "direct_link": direct and {k: direct[k] for k in ("label", "kind", "score", "shared")},
            "in_common": len(both),
            "people": [
                t.brief(t.by_id[o])
                | {
                    f"strength_with_{x['username']}": round(xs[o]["score"], 1),
                    f"strength_with_{y['username']}": round(ys[o]["score"], 1),
                }
                for o in both[:limit]
            ],
        }

    def path(self, a: str, b: str, tree: str | None) -> dict:
        t = self.tree(tree)
        x, y = t.find(a), t.find(b)
        graph = nx.Graph()
        for link in t.data["links"]:
            # Strong links are short, so the path goes through real friendships.
            graph.add_edge(link["a"], link["b"], weight=101 - link["score"], link=link)
        try:
            ids = nx.shortest_path(graph, x["id"], y["id"], weight="weight")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return {
                "tree": t.source,
                "between": [x["username"], y["username"]],
                "path": None,
                "note": "They are not connected by any link in this tree.",
            }
        steps = [
            {
                "from": t.by_id[p]["username"],
                "to": t.by_id[q]["username"],
                "label": graph[p][q]["link"]["label"],
                "strength": round(graph[p][q]["link"]["score"], 1),
            }
            for p, q in pairwise(ids)
        ]
        return {
            "tree": t.source,
            "between": [x["username"], y["username"]],
            "hops": len(steps),
            "path": steps,
        }

    def group(self, group: int | None, username: str | None, tree: str | None, limit: int) -> dict:
        t = self.tree(tree)
        if group is None:
            if not username:
                raise AgentError("Give a group number or a username in the group.")
            group = t.find(username).get("group")
            if group is None:
                raise AgentError(f"@{clean(username)} is not in any group.")
        members = t.groups().get(group)
        if not members:
            raise AgentError(f"There is no group {group}. tree_overview lists the groups.")
        ids = {m["id"] for m in members}
        inside = sum(1 for link in t.data["links"] if link["a"] in ids and link["b"] in ids)
        return {
            "tree": t.source,
            "group": group,
            "people": len(members),
            "links_inside": inside,
            "gender_mix": _mix(members),
            "members": [t.brief(m) for m in members[:limit]],
        }

    def gender_mix(self, tree: str | None, username: str | None, group: int | None) -> dict:
        t = self.tree(tree)
        if username:
            node = t.find(username)
            people, about = [t.by_id[o] for o, _ in t.adjacent[node["id"]]], f"links of @{node['username']}"
        elif group is not None:
            people, about = t.groups().get(group, []), f"group {group}"
        else:
            people, about = [n for n in t.data["nodes"] if n is not t.seed], "everyone in the tree"
        sources = Counter(n.get("gender_from") or "none" for n in people)
        return {
            "tree": t.source,
            "about": about,
            "people": len(people),
            "mix": _mix(people),
            "guessed_from": dict(sources),
        }

    def rank(self, tree: str | None, by: str, limit: int) -> dict:
        t = self.tree(tree)
        keys = {
            "links": lambda n: len(t.adjacent[n["id"]]),
            "strength": lambda n: sum(link["score"] for _, link in t.adjacent[n["id"]]),
            "followers": lambda n: n.get("followers") or 0,
            "following": lambda n: n.get("following") or 0,
        }
        if by not in keys:
            raise AgentError(f"by must be one of {', '.join(keys)}.")
        people = sorted((n for n in t.data["nodes"] if n is not t.seed), key=keys[by], reverse=True)
        return {
            "tree": t.source,
            "by": by,
            "people": [t.brief(n) | {by: round(keys[by](n), 1)} for n in people[:limit]],
        }

    # ---- Instagram (live, with the saved login)

    def _live(self, max_requests: int) -> Source:
        if self._open_source is None:
            raise AgentError("Reading Instagram is turned off for this server.")
        try:
            return self._open_source(max_requests)
        except (OSError, ValueError, KeyError) as e:
            raise AgentError(
                f"Could not use the saved Instagram login ({e}). Log in first: instatree login"
            ) from None

    def fetch_profile(self, username: str, refresh: bool) -> dict:
        key = clean(username)
        store = Store(self.db)
        try:
            cached = store.person(key)
            if cached and not refresh and store.has_list(cached.id, "profile"):
                return self._profile_row(cached, store, "cache")
            source = CachedSource(self._live(3), store)
            try:
                person = source.lookup(key)
            except KeyError:
                raise AgentError(f"Instagram has no account @{key}.") from None
            except Blocked as e:
                if cached:
                    return self._profile_row(cached, store, f"cache (Instagram refused: {e})")
                raise AgentError(f"Instagram refused the request: {e}. Try again later.") from None
            return self._profile_row(person, store, "instagram")
        finally:
            store.close()

    def _profile_row(self, p: Person, store: Store, read_from: str) -> dict:
        g = guess(p, store.gender_fixes().get(p.id))
        return {
            "username": p.username,
            "name": p.full_name,
            "bio": p.bio,
            "followers": p.followers,
            "following": p.following,
            "private": p.private,
            "verified": p.verified,
            "gender": {
                "likely": g.gender or "unknown",
                "confidence": g.confidence or None,
                "from": g.source or None,
            },
            "read_from": read_from,
            "following_cached": store.has_list(p.id, "following"),
            "followers_cached": store.list_of(p.id, "followers", 1) is not None,
        }

    def fetch_list(self, username: str, kind: str, limit: int, refresh: bool, max_requests: int) -> dict:
        """Someone's following or followers: from the cache, else from Instagram, paced.

        A list longer than `max_requests` pages stops early; what was read is kept, and the
        next call continues where it stopped.
        """
        if kind not in ("following", "followers"):
            raise AgentError("kind must be following or followers.")
        key = clean(username)
        store = Store(self.db)
        try:
            person = store.person(key)
            cached = (
                person
                and not refresh
                and store.list_of(person.id, kind, limit if kind == "followers" else NO_LIMIT)
            )
            note, complete = None, True
            if cached:
                people, read_from = cached, "cache"
            else:
                source = CachedSource(self._live(max_requests), store)
                read_from = "instagram"
                try:
                    if person is None:
                        person = source.lookup(key)
                    if kind == "followers":
                        people = source.followers(person.id, limit, fresh=refresh)
                    else:
                        people = source.following(person.id, fresh=refresh)
                except KeyError:
                    raise AgentError(f"Instagram has no account @{key}.") from None
                except PrivateAccount:
                    raise AgentError(f"@{key} is private and your login does not follow them.") from None
                except Blocked as e:
                    if person is None:
                        raise AgentError(f"Instagram refused the request: {e}. Try again later.") from None
                    people = store.list_of(person.id, kind, NO_LIMIT, partial=True) or []
                    complete = False
                    note = (
                        f"Stopped after the request cap or a refusal ({e}). {len(people)} read so far and saved; "
                        "call again to continue from there."
                    )
            fixes = store.gender_fixes()
            rows = []
            for p in people[:limit]:
                g = guess(p, fixes.get(p.id))
                rows.append(
                    {
                        "username": p.username,
                        "name": p.full_name,
                        "private": p.private,
                        "verified": p.verified,
                        "gender": g.gender or "unknown",
                    }
                )
            mix = Counter(r["gender"] for r in rows)
            return {
                "username": person.username,
                "kind": kind,
                "read_from": read_from,
                "complete": complete,
                "total_known": len(people),
                "returned": len(rows),
                "gender_mix_returned": dict(mix),
                "note": note,
                "people": rows,
            }
        finally:
            store.close()

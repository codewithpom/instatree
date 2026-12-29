"""Turn a scored network into the viewer's JSON and a single HTML page."""

from __future__ import annotations

import json
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Link, Network

PLACEHOLDER = "__INSTATREE_DATA__"


def to_json(
    net: Network,
    links: list[Link],
    parents: dict[str, str | None],
    roles: dict,
    pinned: set[str] = frozenset(),
    live: bool = False,
    gender_fixes: dict[str, str] | None = None,
) -> dict:
    """Build the data the viewer reads."""
    from .gender import guess_all

    groups = roles.get("groups", {})
    genders = guess_all(net.people, gender_fixes or {})
    return {
        "seed": net.seed,
        "mode": net.mode,
        "live": live,
        "nodes": [
            {
                "id": pid,
                "username": p.username,
                "full_name": p.full_name,
                "pic_url": p.pic_url,
                "verified": p.verified,
                "bio": p.bio,
                "pinned": pid in pinned,
                "followers": p.followers,
                "following": p.following,
                "private": p.private or pid in net.private,
                "expanded": pid in net.expanded,
                "group": groups.get(pid),
                "parent": parents.get(pid),
                "gender": genders[pid].gender,
                "gender_p": genders[pid].confidence,
                "gender_from": genders[pid].source,
            }
            for pid, p in net.people.items()
        ],
        "links": [asdict(link) for link in links],
        "roles": {key: roles.get(key) for key in ("connector", "most_followed")},
    }


def render_html(data: dict) -> str:
    """The viewer page with `data` embedded, safe inside a script element."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # "<" only occurs inside strings; escaped, it cannot close or comment out the script.
    payload = payload.replace("<", "\\u003c")
    page = files(__package__).joinpath("viewer.html").read_text(encoding="utf-8")
    return page.replace(PLACEHOLDER, payload, 1)


def write_html(data: dict, path: str | Path) -> None:
    """Write the viewer with `data` embedded."""
    Path(path).write_text(render_html(data), encoding="utf-8")

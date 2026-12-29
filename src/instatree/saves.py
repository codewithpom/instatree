"""Trees saved under a name, so older scans stay around to open again.

A save is a folder under saves/ holding a copy of the tree as it was (graph.json and
index.html) and meta.json with its name, account, date and size. The cache keeps
growing between scans; a save does not change after it is made.
"""

import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SAVES = Path("saves")


@dataclass
class Saved:
    name: str
    account: str
    saved_at: str  # ISO date and time, local
    people: int
    links: int
    groups: int
    path: Path

    @property
    def page(self) -> Path:
        return self.path / "index.html"

    @property
    def label(self) -> str:
        when = self.saved_at[:16].replace("T", " ")
        return f"{self.name} \u00b7 @{self.account} \u00b7 {self.people} people \u00b7 {when}"


def slug(name: str) -> str:
    """A folder name for `name`: lower case letters, digits and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "tree"


def default_name(account: str, now: datetime | None = None) -> str:
    return f"{account} {(now or datetime.now()):%Y-%m-%d %H%M}"


def _load(folder: Path) -> Saved | None:
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        return Saved(
            meta["name"],
            meta["account"],
            meta["saved_at"],
            meta["people"],
            meta["links"],
            meta["groups"],
            folder,
        )
    except (OSError, KeyError, ValueError):
        return None


def save_tree(out: Path, name: str, root: Path = SAVES, now: datetime | None = None) -> Saved:
    """Copy the tree in `out` into a save called `name`; the same name again replaces it."""
    name = name.strip()
    if not name:
        raise ValueError("A save needs a name.")
    data = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    seed = next((n for n in data["nodes"] if n["id"] == data.get("seed")), None)
    account = (seed or {}).get("username") or str(data.get("seed") or "unknown")
    base = slug(name)
    folder = root / base
    number = 2
    while folder.exists() and (_load(folder) is None or _load(folder).name != name):
        folder = root / f"{base}-{number}"
        number += 1
    folder.mkdir(parents=True, exist_ok=True)
    for file in ("graph.json", "index.html"):
        shutil.copyfile(out / file, folder / file)
    saved = Saved(
        name=name,
        account=account,
        saved_at=(now or datetime.now()).isoformat(timespec="seconds"),
        people=len(data["nodes"]),
        links=len(data["links"]),
        groups=len({n.get("group") for n in data["nodes"]} - {None}),
        path=folder,
    )
    meta = {k: v for k, v in saved.__dict__.items() if k != "path"}
    (folder / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return saved


def saved_trees(root: Path = SAVES) -> list[Saved]:
    """Every save, newest first."""
    if not root.is_dir():
        return []
    found = [s for s in (_load(f) for f in root.iterdir() if f.is_dir()) if s]
    return sorted(found, key=lambda s: s.saved_at, reverse=True)


def find_saved(name: str, root: Path = SAVES) -> Saved | None:
    """A save by its exact name, or by its folder name."""
    trees = saved_trees(root)
    return next((s for s in trees if s.name == name), None) or next(
        (s for s in trees if s.path.name == slug(name)), None
    )

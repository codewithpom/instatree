"""Command line entry points."""

import json
import sqlite3
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from urllib.parse import unquote

import typer
from rich.progress import MofNCompleteColumn, Progress, TextColumn

from instatree.config import DEFAULT, SPEEDS
from instatree.crawl import crawl
from instatree.export import export_me
from instatree.fake import make_fake
from instatree.models import Blocked, Network, Person, PrivateAccount
from instatree.progress import GradientBarColumn
from instatree.render import to_json, write_html
from instatree.saves import SAVES, find_saved, save_tree, saved_trees
from instatree.score import score_links
from instatree.store import NO_LIMIT, SWEEP_QUERIES, CachedSource, Scan, Store
from instatree.tree import build_tree, find_roles

if TYPE_CHECKING:
    from instatree.progress import CrawlStatus

app = typer.Typer(help="Build a scored friendship tree from one Instagram account.")


class SourceKind(StrEnum):
    WEB = "web"
    INSTALOADER = "instaloader"


class Browser(StrEnum):
    CHROME = "chrome"
    EDGE = "edge"
    BRAVE = "brave"


SourceOption = Annotated[SourceKind, typer.Option("--source", help="How to read Instagram.")]

SessionUser = Annotated[str | None, typer.Option("--session-user", help="Account whose saved login to use.")]
MaxRequests = Annotated[
    int | None,
    typer.Option("--max-requests", help="Stop after this many requests (default: set by --speed)."),
]


class SpeedKind(StrEnum):
    CAREFUL = "careful"
    FASTER = "faster"
    FASTEST = "fastest"


SpeedOption = Annotated[
    SpeedKind,
    typer.Option(
        "--speed",
        help="careful: 12 per page, 3-6 s apart, 300 requests. faster: 25-50 per page, 2-5 s, 600. "
        "fastest: 25-50 per page, 2-3 s, 1000. Faster runs are more likely to be limited by Instagram.",
    ),
]


@app.callback(invoke_without_command=True)
def _main(ctx: typer.Context) -> None:
    """Open the menus when no command is given."""
    if ctx.invoked_subcommand is None:
        from instatree import menu

        menu.run()


def open_source(
    session_user: str | None, max_requests: int | None, kind: str = "web", speed: str = "careful"
):
    """The real Instagram source, paced and capped as `speed` says; `max_requests` overrides its cap."""
    from instatree.session import Pacer, load_cookies, open_loader

    pace = SPEEDS[speed]
    pacer = Pacer(pace.delay, pace.max_requests if max_requests is None else max_requests)
    if kind == "instaloader":
        from instatree.instagram import InstaloaderSource

        source = InstaloaderSource(open_loader(session_user, pacer))
        source.pacer = pacer  # read by progress displays
        return source
    from instatree.web import WebSource, http_get, http_page, new_web_session

    viewer, cookies = load_cookies(session_user)
    session = new_web_session(cookies)
    # A sessionid starts with the account's id, as does the ds_user_id cookie.
    viewer_id = cookies.get("ds_user_id") or unquote(cookies.get("sessionid", "")).split(":")[0] or None
    return WebSource(
        http_get(session), viewer, pacer, pace.page_size, page=http_page(session), viewer_id=viewer_id
    )


class _Offline:
    """A source that refuses everything, so a crawl runs from the cache only."""

    def profile(self, key: str) -> Person:
        raise Blocked("offline")

    def followers(self, id: str, limit: int) -> list[Person]:
        raise Blocked("offline")

    def following(self, id: str) -> list[Person]:
        raise Blocked("offline")


def add_pinned(net: Network, store: Store, ids: set[str] = frozenset()) -> None:
    """Add what was fetched for pinned and swept people (and `ids`), wherever the crawl did not get to.

    Expanding in the viewer also fetched followers, which the crawl does not read, and someone
    added by username may not be connected to the seed at all.
    """
    swept = store.swept()
    for id in store.pinned() | swept | ids:
        owner = store.person(id)
        if owner is None:
            continue
        net.people.setdefault(id, owner)
        if owner.private:
            net.private.add(id)
        following = store.list_of(id, "following", NO_LIMIT, partial=True)
        if following is not None:
            net.expanded.add(id)
            for person in following:
                net.people.setdefault(person.id, person)
                net.follows.setdefault(id, set()).add(person.id)
        # A sweep saves followers without there being a list of them.
        if id in swept:
            followers = store.known_followers(id)
        else:
            followers = store.list_of(id, "followers", DEFAULT.seed_followers_limit, partial=True) or []
        for person in followers:
            net.people.setdefault(person.id, person)
            net.follows.setdefault(person.id, set()).add(id)


def offline_network(store: Store, username: str, mode: str, running: set[str] = frozenset()) -> Network:
    """The network as far as the cache knows it, lists still in progress included."""
    wanted = store.in_progress() | running
    # Budget 0: only cached lists are read, so nothing is ever fetched here.
    offline = CachedSource(_Offline(), store, partial=True)
    net = crawl(offline, username, 0, mode=mode, include=store.pinned() | wanted)
    add_pinned(net, store, wanted)
    return net


def graph_data(
    net: Network, pinned: set[str] = frozenset(), live: bool = False, gender_fixes: dict | None = None
) -> dict:
    """Score the network and build the viewer's data."""
    links = score_links(net)
    parents = build_tree(net, links)
    roles = find_roles(net, links)
    return to_json(net, links, parents, roles, pinned=pinned, live=live, gender_fixes=gender_fixes)


def _publish(net: Network, out: Path, pinned: set[str], gender_fixes: dict | None = None) -> None:
    """Write graph.json and index.html, and print a summary."""
    out.mkdir(parents=True, exist_ok=True)
    data = graph_data(net, pinned, gender_fixes=gender_fixes)
    (out / "graph.json").write_text(json.dumps(data), encoding="utf-8")
    write_html(data, out / "index.html")
    groups = len({node["group"] for node in data["nodes"]} - {None})
    typer.echo(
        f"mode={net.mode} people={len(net.people)} expanded={len(net.expanded)} "
        f"private={len(net.private)} links={len(data['links'])} groups={groups}"
    )
    typer.echo(f"Wrote {out / 'graph.json'} and {out / 'index.html'}")


def _crawl_with_bar(source: CachedSource, username: str, scan: Scan, status: "CrawlStatus") -> Network:
    """Crawl what is left of `scan`, showing who is being read, which page, and the requests used."""
    from rich.live import Live

    include = source.store.pinned()
    source.on_event = status.event
    try:
        with Live(status, refresh_per_second=4, transient=True):
            return crawl(
                source, username, scan.left, mode=scan.mode, progress=status.expanded, include=include
            )
    finally:
        source.on_event = None


PRIVATE = "That account is private and your login cannot see its lists."


def _fail(message: str) -> typer.Exit:
    typer.echo(message)
    return typer.Exit(1)


@app.command()
def demo(
    people: Annotated[int, typer.Option("--people", help="Size of the fake network.")] = 139,
    budget: Annotated[int, typer.Option("--budget", help="Number of new expansions allowed.")] = 300,
    mode: Annotated[str, typer.Option("--mode", help="auto, hub or person.")] = "auto",
    out: Annotated[Path, typer.Option("--out", help="Output folder.")] = Path("out"),
) -> None:
    """Crawl a fake network and write graph.json and index.html."""
    out.mkdir(parents=True, exist_ok=True)
    fake = make_fake(people=people)
    store = Store(out / f"demo-{people}.db")
    try:
        pinned, fixes = store.pinned(), store.gender_fixes()
        net = crawl(CachedSource(fake, store), fake.hub_username, budget, mode=mode, include=pinned)
    finally:
        store.close()
    _publish(net, out, pinned, fixes)


@app.command("crawl")
def crawl_command(
    username: Annotated[str, typer.Argument(help="Account to start from.")],
    budget: Annotated[int, typer.Option("--budget", help="Number of new expansions allowed.")] = 20,
    mode: Annotated[str, typer.Option("--mode", help="auto, hub or person.")] = "auto",
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
    out: Annotated[Path, typer.Option("--out", help="Output folder.")] = Path("out"),
    max_requests: MaxRequests = None,
    session_user: SessionUser = None,
    source_kind: SourceOption = SourceKind.WEB,
    speed: SpeedOption = SpeedKind.CAREFUL,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue a paused scan with its own budget, mode and speed.")
    ] = False,
    save: Annotated[
        str | None, typer.Option("--save", help="Also keep this tree under a name; see: instatree saved")
    ] = None,
) -> None:
    """Crawl Instagram from one account and write graph.json and index.html.

    Ctrl+C pauses: what was fetched is kept, the tree is drawn, and --resume continues.
    """
    from instatree.progress import CrawlStatus

    username = username.lstrip("@")
    store = Store(db)
    try:
        if resume:
            scan = store.scan(username)
            if scan is None or scan.finished:
                raise _fail(f"No paused scan of {username}. Start one: instatree crawl {username}")
            speed = SpeedKind(scan.speed)
            typer.echo(f"Resuming {username}: {scan.spent} of {scan.budget} people already looked at.")
        else:
            scan = Scan(username, mode, budget, 0, speed.value)
        mode = scan.mode
        store.save_scan(scan)
        status = None
        try:
            source = CachedSource(open_source(session_user, max_requests, source_kind, speed), store)
            status = CrawlStatus(store, scan.budget, getattr(source.source, "pacer", None), scan.spent)
            net = _crawl_with_bar(source, username, scan, status)
            scan.spent, scan.finished = status.spent, True
            typer.echo(f"Looked at {scan.spent} of {scan.budget} people.")
        except (Blocked, KeyboardInterrupt) as e:
            scan.spent = status.spent if status else scan.spent
            paused = isinstance(e, KeyboardInterrupt)
            why = "Paused" if paused else f"Stopped: {e}."
            typer.echo(
                f"{why} {scan.spent} of {scan.budget} people looked at; everything fetched is saved in {db}.\n"
                f"Resume with: instatree crawl {username} --resume  (or Resume in the menu)"
            )
            try:
                net = offline_network(store, username, mode)
            except Blocked:
                raise _fail("Nothing cached yet.") from None
        finally:
            store.save_scan(scan)
    except PrivateAccount:
        raise _fail(PRIVATE) from None
    else:
        add_pinned(net, store)
        pinned = store.pinned()
    finally:
        fixes = store.gender_fixes()
        store.close()
    _publish(net, out, pinned, fixes)
    if save:
        _save(out, save)


def redraw(out: Path, db: Path, username: str | None = None) -> bool:
    """Draw the tree in `out` again from the cache, with today's scoring and gender guesses.

    Without `username`, the account and mode of the tree already in `out`. No requests are
    made. False when there is nothing to draw from.
    """
    mode = "auto"
    if username is None:
        try:
            data = json.loads((out / "graph.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        seed = next((n for n in data["nodes"] if n["id"] == data["seed"]), None)
        if seed is None:
            return False
        username, mode = seed["username"], data.get("mode", "auto")
    if not db.is_file():
        return False
    store = Store(db)
    try:
        try:
            net = offline_network(store, username.lstrip("@").lower(), mode)
        except (Blocked, PrivateAccount):
            return False
        add_pinned(net, store)
        pinned, fixes = store.pinned(), store.gender_fixes()
    finally:
        store.close()
    _publish(net, out, pinned, fixes)
    return True


@app.command("redraw")
def redraw_command(
    username: Annotated[
        str | None, typer.Argument(help="Account to draw (default: the last tree's).")
    ] = None,
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
    out: Annotated[Path, typer.Option("--out", help="Output folder.")] = Path("out"),
) -> None:
    """Draw a tree again from the cache, with the newest name tables. Reads nothing from Instagram."""
    if not redraw(out, db, username):
        raise _fail("Nothing to redraw: build a tree first (instatree crawl USERNAME).")


def _save(out: Path, name: str, root: Path = SAVES) -> None:
    saved = save_tree(out, name, root)
    typer.echo(f'Saved as "{saved.name}" in {saved.path}')


@app.command("save")
def save_command(
    name: Annotated[str, typer.Argument(help='A name for the tree, such as "college friends".')],
    out: Annotated[Path, typer.Option("--out", help="Folder of the tree to save.")] = Path("out"),
    saves: Annotated[Path, typer.Option("--saves", help="Folder of saved trees.")] = SAVES,
) -> None:
    """Keep the last tree under a name, so later scans don't replace it."""
    if not (out / "graph.json").is_file():
        raise _fail(f"No tree in {out}. Build one first: instatree crawl USERNAME")
    _save(out, name, saves)


@app.command("saved")
def saved_command(
    name: Annotated[str | None, typer.Argument(help="Open this saved tree in the browser.")] = None,
    saves: Annotated[Path, typer.Option("--saves", help="Folder of saved trees.")] = SAVES,
) -> None:
    """List saved trees, or open one by name."""
    import webbrowser

    if name is None:
        trees = saved_trees(saves)
        if not trees:
            typer.echo("No saved trees yet. Keep one with: instatree save NAME")
        for tree in trees:
            typer.echo(tree.label)
        return
    tree = find_saved(name, saves)
    if tree is None:
        raise _fail(f"No saved tree called {name!r}. See them all: instatree saved")
    typer.echo(f"Opening {tree.page}")
    webbrowser.open(tree.page.resolve().as_uri())


@app.command("sweep")
def sweep_command(
    username: Annotated[str, typer.Argument(help="Cached account whose followers to search.")],
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
    out: Annotated[Path, typer.Option("--out", help="Output folder.")] = Path("out"),
    session_user: SessionUser = None,
    max_requests: MaxRequests = None,
    mode: Annotated[str, typer.Option("--mode", help="auto, hub or person.")] = "auto",
    speed: SpeedOption = SpeedKind.CAREFUL,
) -> None:
    """Search an account's followers to find ones its follower list leaves out."""
    store = Store(db)
    try:
        person = store.person(username.lower())
        if person is None:
            raise _fail(f"{username} is not cached. Run: instatree crawl {username} --db {db}")
        found = 0
        try:
            source = CachedSource(open_source(session_user, max_requests, speed=speed), store)
            columns = (TextColumn("{task.description}"), GradientBarColumn(), MofNCompleteColumn())
            with Progress(*columns, transient=True) as bar:
                task = bar.add_task("Searching followers", total=len(SWEEP_QUERIES))

                def on_query(query: str, index: int, total: int, new: int) -> None:
                    nonlocal found
                    found = new
                    bar.update(task, completed=index, description=f'"{query}" \u00b7 {new} new')

                source.sweep_followers(person.id, on_query)
        except Blocked as e:
            typer.echo(f"Stopped: {e}. Everything found so far is saved in {db}.")
        except PrivateAccount:
            raise _fail(PRIVATE) from None
        typer.echo(f"found {found} hidden followers")
        try:
            net = offline_network(store, person.username, mode)
        except Blocked:
            typer.echo(f"Saved in {db}. No cached tree starts at {person.username}, so nothing was rendered.")
            return
        pinned, fixes = store.pinned(), store.gender_fixes()
    finally:
        store.close()
    _publish(net, out, pinned, fixes)


@app.command("serve")
def serve_command(
    username: Annotated[str, typer.Argument(help="Account the tree starts from.")],
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
    port: Annotated[int, typer.Option("--port", help="Port on 127.0.0.1.")] = 8765,
    mode: Annotated[str, typer.Option("--mode", help="auto, hub or person.")] = "auto",
    max_requests: MaxRequests = None,
    session_user: SessionUser = None,
    source_kind: SourceOption = SourceKind.WEB,
    speed: SpeedOption = SpeedKind.CAREFUL,
) -> None:
    """Show the cached tree in the browser, with live Expand buttons."""
    from instatree.serve import PIC_DIR, make_server

    store = Store(db)
    try:
        server = make_server(
            store,
            username,
            mode,
            lambda: open_source(session_user, max_requests, source_kind, speed),
            port,
            PIC_DIR,
        )
    except Blocked:
        raise _fail(f"Nothing cached yet. Run: instatree crawl {username} --db {db}") from None
    except PrivateAccount:
        raise _fail(PRIVATE) from None
    except OSError as e:
        raise _fail(f"Cannot use port {port}: {e.strerror}") from None
    finally:
        store.close()
    typer.echo(f"Serving http://127.0.0.1:{server.server_port}/  (Ctrl+C stops)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@app.command("mcp")
def mcp_command(
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
    out: Annotated[Path, typer.Option("--out", help="Folder of the last tree built.")] = Path("out"),
    saves: Annotated[Path, typer.Option("--saves", help="Folder of saved trees.")] = SAVES,
    session_user: SessionUser = None,
    speed: SpeedOption = SpeedKind.CAREFUL,
    offline: Annotated[
        bool, typer.Option("--offline", help="Never read Instagram; answer from local files only.")
    ] = False,
) -> None:
    """Serve the trees to an AI agent over MCP (stdio), e.g. Claude Code or Claude Desktop."""
    from instatree.mcp_server import serve

    def source(max_requests: int):
        return open_source(session_user, max_requests, "web", speed.value)

    serve(db, out, saves, None if offline else source)


@app.command("export-me")
def export_me_command(
    seed: Annotated[str, typer.Argument(help="Account the tree starts from.")],
    out: Annotated[Path, typer.Option("--out", help="File to write.")] = Path("me.json"),
    session_user: SessionUser = None,
    max_requests: MaxRequests = 100,
    source_kind: SourceOption = SourceKind.WEB,
) -> None:
    """Save your own links inside the seed's circle, to send to the tree builder."""
    try:
        data = export_me(open_source(session_user, max_requests, source_kind), seed)
    except Blocked as e:
        raise _fail(f"Stopped: {e}. Nothing was written; try again later.") from None
    except PrivateAccount:
        raise _fail(PRIVATE) from None
    out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    typer.echo(f"Kept {len(data['people']) - 1} people in {out}.")
    typer.echo("Send this file to whoever builds the tree; they run: instatree merge DB me.json")


@app.command()
def login(
    username: Annotated[str, typer.Argument(help="Account to log in as.")],
    firefox: Annotated[bool, typer.Option("--firefox", help="Read the cookie from Firefox.")] = False,
    cookie: Annotated[bool, typer.Option("--cookie", help="Paste a sessionid cookie.")] = False,
    firefox_profile: Annotated[
        Path | None, typer.Option("--firefox-profile", help="Firefox profile folder.")
    ] = None,
    browser: Annotated[
        Browser | None,
        typer.Option("--browser", help="Log in in a window of Chrome, Edge or Brave that instatree opens."),
    ] = None,
) -> None:
    """Save a login session for later commands. Asks for the password by default."""
    from instatree import session

    if sum((firefox, cookie, browser is not None)) > 1:
        raise _fail("Use only one of --firefox, --cookie and --browser.")
    try:
        if browser is not None:
            from instatree.browser_login import login_from_browser, title

            def waiting() -> None:
                typer.echo(
                    f"Log in to Instagram in the {title(browser.value)} window that opened (5 minutes)."
                )

            path = login_from_browser(username, browser.value, on_wait=waiting)
        elif firefox:
            path = session.login_from_firefox(username, firefox_profile)
        elif cookie:
            sessionid = typer.prompt("Paste your Instagram sessionid cookie", hide_input=True)
            path = session.login_with_sessionid(username, sessionid)
        else:
            password = typer.prompt("Password", hide_input=True)
            path = session.login_with_password(
                username, password, two_factor=lambda: typer.prompt("Two-factor code")
            )
    except (ValueError, OSError, sqlite3.Error, Blocked) as e:
        raise _fail(f"Login failed: {e}") from None
    typer.echo(f"Logged in as {session.account_name(path)}. Session saved to {path}.")


class GenderFix(StrEnum):
    FEMALE = "female"
    MALE = "male"
    UNKNOWN = "unknown"
    CLEAR = "clear"


@app.command("gender")
def gender_command(
    username: Annotated[str, typer.Argument(help="Cached account to correct.")],
    gender: Annotated[GenderFix, typer.Argument(help="female, male, unknown, or clear to guess again.")],
    db: Annotated[Path, typer.Option("--db", help="Cache file.")] = Path("instatree.db"),
) -> None:
    """Correct a gender guess. Guesses come from names and bios and can be wrong."""
    store = Store(db)
    try:
        person = store.person(username.lstrip("@").lower())
        if person is None:
            raise _fail(f"{username} is not in {db}.")
        store.fix_gender(person.id, None if gender is GenderFix.CLEAR else gender.value)
    finally:
        store.close()
    done = "will be guessed again" if gender is GenderFix.CLEAR else f"is now {gender.value}"
    typer.echo(f"{person.username} {done}. Rebuild the tree to see it.")


@app.command()
def merge(
    db: Annotated[Path, typer.Argument(help="Store file to merge into.")],
    files: Annotated[list[Path], typer.Argument(help="JSON files with people and follows.")],
) -> None:
    """Merge exported follow lists into a store."""
    store = Store(db)
    try:
        total = sum(store.merge(f) for f in files)
    finally:
        store.close()
    typer.echo(f"Merged {total} following lists into {db}")


if __name__ == "__main__":
    app()

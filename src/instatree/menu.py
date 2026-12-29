"""Arrow-key menus over the command line functions."""

import sqlite3
import sys
import webbrowser
from pathlib import Path

import questionary
import typer
from prompt_toolkit.output import create_output
from rich.console import Console

from instatree import banner, cli, session
from instatree.config import SPEEDS
from instatree.models import Blocked
from instatree.saves import SAVES, default_name, save_tree, saved_trees
from instatree.store import Store

console = Console()

DB = Path("instatree.db")
SAVES_DIR = SAVES
OUT = Path("out")
EXPORTS = Path("exports")

BUILD = "Build a tree from an account"
RESUME = "Resume a paused scan"
SAVED = "Open a saved tree"
LOGIN = "Log in"
EXPORT = "Make my export for a friend"
MERGE = "Add friends' exports"
OPEN = "Open the last tree"
DEMO = "Try the demo"
QUIT = "Quit"
NO_CONSOLE = (
    "The menu needs PowerShell, cmd or Windows Terminal (in Git Bash use `winpty instatree`). "
    "Every action is also a command: instatree --help"
)
PASSWORD, FIREFOX, COOKIE = "Password (default)", "Firefox", "Session cookie"

_STYLE = questionary.Style(
    [("qmark", "fg:ansimagenta bold"), ("pointer", "fg:ansimagenta bold"), ("answer", "fg:ansicyan")]
)


class Prompter:
    """Questionary prompts with one style; a cancelled prompt raises KeyboardInterrupt."""

    def _run(self, question: questionary.Question):
        answer = question.unsafe_ask()
        if answer is None:
            raise KeyboardInterrupt
        return answer

    def select(self, message: str, choices: list[str]) -> str:
        """Pick one choice with the arrow keys."""
        return self._run(questionary.select(message, choices=choices, style=_STYLE))

    def text(self, message: str, default: str = "") -> str:
        """Ask for a line of text."""
        return self._run(questionary.text(message, default=default, style=_STYLE))

    def number(self, message: str, default: int) -> int:
        """Ask until a whole number of at least zero is entered."""
        while True:
            answer = self.text(message, str(default)).strip()
            if answer.isdecimal():
                return int(answer)
            _error("Please enter a whole number, 0 or more.")

    def confirm(self, message: str, default: bool = True) -> bool:
        """Ask yes or no."""
        return self._run(questionary.confirm(message, default=default, style=_STYLE))

    def password(self, message: str) -> str:
        """Ask for a hidden line of text."""
        return self._run(questionary.password(message, style=_STYLE))

    def checkbox(self, message: str, choices: list[str]) -> list[str]:
        """Pick any number of choices with space."""
        return self._run(questionary.checkbox(message, choices=choices, style=_STYLE))


def _error(message: str) -> None:
    console.print(message, style="red", markup=False)


def _success(message: str) -> None:
    console.print(message, style="green", markup=False)


def _account(ask: Prompter, message: str) -> str:
    """Ask for an account name; a leading @ is dropped."""
    name = ask.text(message).strip().lstrip("@")
    if not name:
        _error("No account name given.")
    return name


def _saved_login(ask: Prompter) -> str | None:
    """Ask which saved login to use, only when there is more than one."""
    names = sorted(p.name.removeprefix("session-") for p in session.session_dir().glob("session-*"))
    return ask.select("Which saved login?", names) if len(names) > 1 else None


def _open_tree() -> None:
    page = OUT / "index.html"
    if page.is_file():
        # Drawn again from the cache first, so it shows the newest guesses; no requests are made.
        cli.redraw(OUT, DB)
        webbrowser.open(page.resolve().as_uri())
    else:
        _error("No tree yet. Build one or try the demo first.")


def _offer_open(ask: Prompter) -> None:
    _success("Your tree is ready.")
    if ask.confirm("Open the tree in your browser?"):
        _open_tree()


def _offer_save(ask: Prompter, account: str) -> None:
    """Keep the new tree under a name, so the next scan doesn't replace it."""
    if not (OUT / "graph.json").is_file():
        return
    name = ask.text("Save this tree as (leave empty to skip)", default_name(account)).strip()
    if name:
        saved = save_tree(OUT, name, SAVES_DIR)
        _success(f'Saved as "{saved.name}". Open it any time from "{SAVED}".')


def _open_saved(ask: Prompter) -> None:
    trees = {tree.label: tree for tree in saved_trees(SAVES_DIR)}
    if not trees:
        _error("No saved trees yet.")
        return
    tree = trees[ask.select("Which tree?", list(trees))]
    webbrowser.open(tree.page.resolve().as_uri())


def _build(ask: Prompter) -> None:
    username = _account(ask, "Which account?")
    if not username:
        return
    console.print("auto picks for you; hub suits big accounts; person suits friends.", style="dim")
    mode = ask.select("Mode", ["auto", "hub", "person"])
    budget = ask.number("How many people to look at?", 50)
    speeds = {f"{name} ({pace.about})": name for name, pace in SPEEDS.items()}
    speed = speeds[ask.select("Speed", list(speeds))]
    console.print("Press Ctrl+C at any time to pause; you can resume from this menu.", style="dim")
    cli.crawl_command(
        username=username,
        budget=budget,
        mode=mode,
        db=DB,
        out=OUT,
        session_user=_saved_login(ask),
        speed=cli.SpeedKind(speed),
    )
    _offer_save(ask, username)
    _offer_open(ask)


def _paused() -> list:
    """Scans in the cache that stopped before their budget was used."""
    if not DB.is_file():
        return []
    store = Store(DB)
    try:
        return store.paused_scans()
    finally:
        store.close()


def _resume(ask: Prompter) -> None:
    scans = {f"@{s.username} \u00b7 {s.spent} of {s.budget} people \u00b7 {s.speed}": s for s in _paused()}
    if not scans:
        _error("No paused scans.")
        return
    scan = scans[ask.select("Which scan?", list(scans))]
    console.print("Press Ctrl+C at any time to pause again.", style="dim")
    cli.crawl_command(username=scan.username, resume=True, db=DB, out=OUT, session_user=_saved_login(ask))
    _offer_save(ask, scan.username)
    _offer_open(ask)


def _login(ask: Prompter) -> None:
    username = _account(ask, "Your username")
    if not username:
        return
    from instatree.browser_login import installed, title

    browsers = {f"{title(name)} (opens a login window)": name for name in installed()}
    method = ask.select("How do you want to log in?", [PASSWORD, FIREFOX, *browsers, COOKIE])
    browser = browsers.get(method)
    cli.login(
        username=username,
        firefox=method == FIREFOX,
        cookie=method == COOKIE,
        browser=cli.Browser(browser) if browser else None,
    )


def _export(ask: Prompter) -> None:
    seed = _account(ask, "Which account does the tree start from?")
    if not seed:
        return
    out = Path(ask.text("Save to which file?", "me.json").strip() or "me.json")
    cli.export_me_command(seed=seed, out=out, session_user=_saved_login(ask))


def _merge(ask: Prompter) -> None:
    files = sorted(str(p) for p in EXPORTS.glob("*.json"))
    if not files:
        _error(f"No .json files in the {EXPORTS} folder. Put your friends' files there first.")
        return
    chosen = ask.checkbox("Which exports? (space to select)", files)
    if chosen:
        cli.merge(db=DB, files=[Path(f) for f in chosen])


def _demo(ask: Prompter) -> None:
    cli.demo(out=OUT)
    _offer_open(ask)


_ACTIONS = {
    BUILD: _build,
    RESUME: _resume,
    SAVED: _open_saved,
    LOGIN: _login,
    EXPORT: _export,
    MERGE: _merge,
    OPEN: lambda ask: _open_tree(),
    DEMO: _demo,
}


def _perform(choice: str, ask: Prompter) -> None:
    """Run one action; failures and Ctrl+C lead back to the menu."""
    try:
        _ACTIONS[choice](ask)
    except (typer.Exit, typer.Abort, KeyboardInterrupt):
        pass  # the command already said why, or the user cancelled
    except (typer.exceptions.TyperException, ValueError, OSError, sqlite3.Error, Blocked) as e:
        _error(str(e))


def _has_console() -> bool:
    """Whether arrow-key prompts can work in this terminal."""
    if not sys.stdin.isatty():
        return False
    try:
        create_output()  # fails in mintty: NoConsoleScreenBufferError, which only imports on Windows
    except Exception:  # noqa: BLE001
        return False
    return True


def run(ask: Prompter | None = None) -> None:
    """Show the main menu until the user quits."""
    if ask is None:
        if not _has_console():
            _error(NO_CONSOLE)
            raise typer.Exit(1)
        ask = Prompter()
    banner.show(console)
    while True:
        try:
            shown = [
                action
                for action in _ACTIONS
                if (action != RESUME or _paused()) and (action != SAVED or saved_trees(SAVES_DIR))
            ]
            choice = ask.select("What would you like to do?", [*shown, QUIT])
        except KeyboardInterrupt:
            return
        if choice == QUIT:
            return
        _perform(choice, ask)

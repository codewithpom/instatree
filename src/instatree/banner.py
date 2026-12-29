"""The start-up banner: a tree of nodes over the name, in Instagram's gradient, drawn in."""

from __future__ import annotations

import os
import time

from rich.console import Console, Group
from rich.text import Text

# Instagram's logo gradient, from its yellow corner to its blue one.
GRADIENT = ("#FEDA75", "#FA7E1E", "#D62976", "#962FBF", "#4F5BD5")

TREE = (
    "                                   ●",
    "                        ╭──────────┼──────────╮",
    "                        ●          ●          ●",
    "                    ╭───┴───╮      │      ╭───┴───╮",
    "                    ●       ●      ●      ●       ●",
)
WORDMARK = (
    "██╗███╗   ██╗███████╗████████╗ █████╗ ████████╗██████╗ ███████╗███████╗",
    "██║████╗  ██║██╔════╝╚══██╔══╝██╔══██╗╚══██╔══╝██╔══██╗██╔════╝██╔════╝",
    "██║██╔██╗ ██║███████╗   ██║   ███████║   ██║   ██████╔╝█████╗  █████╗  ",
    "██║██║╚██╗██║╚════██║   ██║   ██╔══██║   ██║   ██╔══██╗██╔══╝  ██╔══╝  ",
    "██║██║ ╚████║███████║   ██║   ██║  ██║   ██║   ██║  ██║███████╗███████╗",
    "╚═╝╚═╝  ╚═══╝╚══════╝   ╚═╝   ╚═╝  ╚═╝   ╚═╝   ╚═╝  ╚═╝╚══════╝╚══════╝",
)
# For terminals narrower than the big letters.
SMALL = (
    " _         _        _               ",
    "(_)_ _  __| |_ __ _| |_ _ _ ___ ___ ",
    "| | ' \\(_-<  _/ _` |  _| '_/ -_) -_)",
    "|_|_||_/__/\\__\\__,_|\\__|_| \\___\\___|",
)
TAGLINE = "friendship trees from instagram  ·  followers  ·  connectors"
WIDTH = len(WORDMARK[0])


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    return int(hex_colour[1:3], 16), int(hex_colour[3:5], 16), int(hex_colour[5:7], 16)


def colour_at(position: float) -> str:
    """The gradient's colour at `position`, 0 (yellow) to 1 (blue)."""
    position = min(max(position, 0.0), 1.0) * (len(GRADIENT) - 1)
    index = min(int(position), len(GRADIENT) - 2)
    share = position - index
    a, b = _rgb(GRADIENT[index]), _rgb(GRADIENT[index + 1])
    r, g, bl = (round(x + (y - x) * share) for x, y in zip(a, b, strict=True))
    return f"#{r:02x}{g:02x}{bl:02x}"


def _paint(lines: tuple[str, ...], width: int, shown_columns: int | None = None, lift: int = 0) -> Text:
    """Lines coloured along the gradient, diagonally; columns past `shown_columns` stay blank."""
    text = Text(no_wrap=True, overflow="crop")
    for row, line in enumerate(lines):
        for column, char in enumerate(line):
            if char == " " or (shown_columns is not None and column >= shown_columns):
                text.append(" ")
                continue
            # Lower rows run a little ahead, so the gradient slants like the logo's.
            text.append(char, style=f"bold {colour_at((column + 2 * (row + lift)) / (width + 12))}")
        text.append("\n")
    text.right_crop(1)  # the group puts each part on its own line already
    return text


def _can_draw(encoding: str) -> bool:
    """Whether the output can carry the block letters (a cp1252 pipe cannot)."""
    try:
        "".join(TREE + WORDMARK + (TAGLINE,)).encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def frames(width: int = WIDTH, unicode: bool = True) -> list[Group]:
    """The banner as it is drawn in: the tree row by row, then the name from left to right."""
    big = width >= WIDTH and unicode
    letters = WORDMARK if big else SMALL
    span = len(letters[0])
    tree = TREE if big else ()
    tagline = Text(TAGLINE if big else "friendship trees from instagram", style="dim")
    result = []
    for rows in range(1, len(tree) + 1):
        result.append(Group(_paint(tree[:rows], span)))
    top = [_paint(tree, span), Text("")] if tree else []
    for shown in range(0, span + 1, 6):
        result.append(Group(*top, _paint(letters, span, shown, len(tree))))
    result.append(Group(*top, _paint(letters, span, lift=len(tree)), tagline, Text("")))
    return result


def show(console: Console, animate: bool | None = None, delay: float = 0.035) -> None:
    """Draw the banner, animated in a real terminal unless INSTATREE_NO_BANNER is set."""
    if os.environ.get("INSTATREE_NO_BANNER"):
        return
    pictures = frames(console.width, _can_draw(console.encoding))
    if animate is None:
        animate = console.is_terminal and not console.is_dumb_terminal
    if not animate:
        console.print(pictures[-1])
        return
    from rich.live import Live

    with Live(pictures[0], console=console, auto_refresh=False, transient=False) as live:
        try:
            for picture in pictures[1:]:
                live.update(picture, refresh=True)
                # The tree grows more slowly than the letters are written.
                time.sleep(delay * (2 if len(picture.renderables) == 1 else 1))
        except KeyboardInterrupt:
            live.update(pictures[-1], refresh=True)

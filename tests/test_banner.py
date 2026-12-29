"""The start-up banner."""

import io

from rich.console import Console

from instatree import banner


def console(width=100, encoding="utf-8", terminal=False):
    file = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    colours = "truecolor" if terminal else None  # without colour codes the letters stay together
    return Console(file=file, width=width, force_terminal=terminal, color_system=colours), file


def text(file):
    file.flush()
    file.seek(0)
    return file.read()


def test_gradient_runs_from_yellow_to_blue():
    assert banner.colour_at(0) == banner.GRADIENT[0].lower()
    assert banner.colour_at(1) == banner.GRADIENT[-1].lower()
    assert banner.colour_at(-5) == banner.colour_at(0)


def test_frames_grow_the_tree_then_write_the_name():
    pictures = banner.frames()
    assert len(pictures[0].renderables) == 1  # one row of the tree
    assert len(pictures) == len(banner.TREE) + len(range(0, banner.WIDTH + 1, 6)) + 1


def test_prints_the_last_frame_when_not_animated():
    out, file = console()
    banner.show(out, animate=False)
    printed = text(file)
    assert "██╗" in printed and "●" in printed and banner.TAGLINE in printed


def test_narrow_or_plain_terminals_get_plain_letters():
    for out, file in (console(width=60), console(encoding="cp1252")):
        banner.show(out, animate=False)
        printed = text(file)
        assert "██" not in printed and "|_|_||_/" in printed


def test_animates_in_a_terminal(monkeypatch):
    monkeypatch.setattr(banner.time, "sleep", lambda _: None)
    out, file = console(terminal=True)
    banner.show(out)
    assert banner.TAGLINE in text(file)


def test_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("INSTATREE_NO_BANNER", "1")
    out, file = console()
    banner.show(out, animate=False)
    assert text(file) == ""

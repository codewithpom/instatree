"""The arrow-key menu, driven by a scripted prompter (no terminal, no network)."""

import typer

from instatree import cli, menu, session

CAREFUL, FASTER = (f"{name} ({menu.SPEEDS[name].about})" for name in ("careful", "faster"))


class Script:
    """Answers prompts in order and records what was asked."""

    def __init__(self, *answers):
        self.answers, self.asked, self.choices = list(answers), [], []

    def _next(self, message):
        self.asked.append(message)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def select(self, message, choices):
        self.choices.append(list(choices))
        answer = self._next(message)
        assert answer in choices, (answer, choices)
        return answer

    def text(self, message, default=""):
        return self._next(message)

    def number(self, message, default):
        return self._next(message)

    def confirm(self, message, default=True):
        return self._next(message)

    def password(self, message):
        return self._next(message)

    def checkbox(self, message, choices):
        return self._next(message)


def test_menu_builds_logs_in_survives_errors_and_quits(tmp_path, monkeypatch):
    monkeypatch.setattr(menu, "DB", tmp_path / "menu.db")  # never the real cache
    monkeypatch.setattr(session, "session_dir", lambda: tmp_path)
    calls = []

    def fake_crawl(**kwargs):
        calls.append(("crawl", kwargs))
        if kwargs["username"] == "broken":
            raise typer.Exit(1)

    monkeypatch.setattr(cli, "crawl_command", fake_crawl)
    monkeypatch.setattr(cli, "login", lambda **kwargs: calls.append(("login", kwargs)))
    script = Script(
        menu.BUILD, "@batch_page", "hub", 20, FASTER, False,
        menu.LOGIN, "me", "Firefox",
        menu.BUILD, "broken", "auto", 5, CAREFUL,
        menu.QUIT,
    )
    menu.run(script)
    assert not script.answers
    crawl = calls[0][1]
    assert (crawl["username"], crawl["mode"], crawl["budget"]) == ("batch_page", "hub", 20)
    assert crawl["speed"] == "faster"
    assert calls[1] == ("login", {"username": "me", "firefox": True, "cookie": False, "browser": None})
    assert calls[2][1]["username"] == "broken"


def test_ctrl_c_inside_an_action_returns_to_menu_and_at_menu_quits(tmp_path, monkeypatch):
    monkeypatch.setattr(menu, "DB", tmp_path / "menu.db")  # never the real cache
    monkeypatch.setattr(session, "session_dir", lambda: tmp_path)
    script = Script(menu.BUILD, KeyboardInterrupt(), KeyboardInterrupt())
    menu.run(script)
    assert not script.answers


def test_resume_is_offered_only_for_paused_scans(tmp_path, monkeypatch):
    from instatree.store import Scan, Store

    db = tmp_path / "menu.db"
    monkeypatch.setattr(menu, "DB", db)
    monkeypatch.setattr(menu.session, "session_dir", lambda: tmp_path)  # no saved logins to choose from
    calls = []
    monkeypatch.setattr(cli, "crawl_command", lambda **kwargs: calls.append(kwargs))
    store = Store(db)
    store.save_scan(Scan("done_page", "hub", 10, 10, "careful", finished=True))
    store.save_scan(Scan("batch_page", "hub", 50, 12, "faster"))
    store.close()
    label = "@batch_page \u00b7 12 of 50 people \u00b7 faster"
    script = Script(menu.RESUME, label, False, menu.QUIT)
    menu.run(script)
    assert calls == [{"username": "batch_page", "resume": True, "db": db, "out": menu.OUT, "session_user": None}]
    store = Store(db)
    store.save_scan(Scan("batch_page", "hub", 50, 50, "faster", finished=True))
    store.close()
    script = Script(menu.QUIT)
    menu.run(script)
    assert script.choices[0] == [*[a for a in menu._ACTIONS if a != menu.RESUME], menu.QUIT]

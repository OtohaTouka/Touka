"""主視窗的更新列（ADR-0358 B）。要真的 Tk，只在 Windows 跑。"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_update_desk import Desk
from touka_local import versions
from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.display import DisplayScale
from touka_local.presence import NativeDialogs

if sys.platform == "win32":
    import tkinter
    from tkinter import ttk

    from touka_local import update_panel as panel_module
    from touka_local.update_panel import UpdatePanel

if TYPE_CHECKING:
    from conftest import VersionMaker

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")


class Row:
    def __init__(self, maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> None:
        self.desk = Desk(maker)
        self.said: list[str] = []
        self.told: list[str] = []
        self.asked: list[dict[str, Any]] = []
        self.versions_shown = 0
        self.answer = True
        self.dialogs = NativeDialogs()
        self.root = tkinter.Tk()
        self.root.withdraw()
        monkeypatch.setattr(panel_module.messagebox, "askokcancel", self._ask)
        self.panel = UpdatePanel(
            ttk.Frame(self.root),
            root=self.root,
            display=DisplayScale(),
            desk=self.desk.desk,
            dialogs=self.dialogs,
            say=self.said.append,
            notify=self.told.append,
            show_versions=self._show_versions,
            wrap=740,
        )

    def _show_versions(self) -> None:
        self.versions_shown += 1

    def _ask(self, _title: str, text: str, **options: Any) -> bool:
        assert self.dialogs.active
        self.asked.append({"text": text, **options})
        return self.answer

    def found(self, version: str = "0.10.1", **fields: Any) -> Any:
        release = self.desk.github.publish(version, **fields)
        self.panel.refresh()
        self.settle()
        return release

    def settle(self) -> None:
        self.desk.work()
        self.panel.refresh()
        self.desk.later(APPROVE_DELAY_SECONDS)
        self.panel.refresh()

    def can_check(self) -> bool:
        return str(self.panel.check.cget("state")) == "normal"

    def button(self) -> tuple[str, bool]:
        button = self.panel.button
        return str(button.cget("text")), str(button.cget("state")) == "normal"


@pytest.fixture
def row(maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> Any:
    made = Row(maker, monkeypatch)
    yield made
    made.root.destroy()


def test_nothing_starts_before_the_window_runs(row: Row) -> None:
    assert row.desk.jobs == []
    row.root.update()
    assert len(row.desk.jobs) == 1


def test_one_press_updates(row: Row) -> None:
    assert row.button() == ("更新", False)
    row.panel.refresh()
    assert not row.can_check()
    release = row.found()
    assert row.button() == ("更新到 0.10.1", True)
    assert row.can_check()
    assert "這版改了什麼" in str(row.panel.label.cget("text"))
    assert len(row.told) == 1
    row.panel.button.invoke()
    row.settle()
    assert row.asked == []
    assert row.desk.pointer().current == release.digest
    assert row.versions_shown == 1
    assert not row.button()[1]
    assert not row.can_check()


def test_the_button_is_not_ready_right_away(row: Row) -> None:
    row.desk.github.publish("0.10.1")
    row.panel.refresh()
    row.desk.work()
    row.panel.refresh()
    assert row.button() == ("更新到 0.10.1", False)


@pytest.mark.parametrize("answer", [True, False])
def test_an_update_without_a_way_back_asks_first(row: Row, answer: bool) -> None:
    release = row.found(state_format=2)
    row.answer = answer
    row.panel.button.invoke()
    row.settle()
    assert len(row.asked) == 1
    assert row.asked[0]["default"] == "cancel"
    assert "不能換回 0.10.0" in row.asked[0]["text"]
    assert (row.desk.pointer().current == release.digest) == answer


def test_a_check_that_cannot_start_says_why(row: Row) -> None:
    """這一版剛壞掉時查不了：不能只剩「上次查到：剛剛」，看起來像查成功。"""
    row.found()
    running = row.desk.helper / versions.folder_name(row.desk.running)
    (running / "touka_local" / "app.py").unlink()
    row.panel.check.invoke()
    row.panel.refresh()
    assert "現在查不了：這一版的檔案不完整" in str(row.panel.label.cget("text"))
    assert row.button() == ("更新", False)


def test_another_open_dialog_wins(row: Row) -> None:
    row.found()
    with row.dialogs.showing():
        row.panel.button.invoke()
    row.settle()
    assert row.desk.pointer().current == row.desk.running


def test_choosing_a_branch_looks_there(row: Row) -> None:
    row.found()
    row.panel.branch.set("main")
    row.panel._choose()
    assert row.desk.choices.branch == "main"
    row.settle()
    assert "main 還沒有" in str(row.panel.label.cget("text"))


def test_a_choice_that_cannot_be_saved_is_put_back(
    row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(**_choice: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(row.desk.choices, "choose", full)
    row.panel.branch.set("main")
    row.panel.auto.set(False)
    row.panel._choose()
    assert (row.panel.branch.get(), row.panel.auto.get()) == ("dev", True)
    assert len(row.said) == 1


def test_the_poll_goes_on_after_an_error(row: Row, monkeypatch: pytest.MonkeyPatch) -> None:
    later: list[Any] = []
    monkeypatch.setattr(row.root, "after", lambda _ms, work: later.append(work))

    def broken(**_options: Any) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(row.desk.desk, "tick", broken)
    with pytest.raises(RuntimeError):
        row.panel._poll()
    assert later == [row.panel._poll]

"""主視窗的版本列與確認框（ADR-0358）。要真的 Tk，只在 Windows 跑。"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import versions
from touka_local.display import DisplayScale
from touka_local.presence import NativeDialogs
from touka_local.rollback import VERSION_CHANGED, VersionBook
from touka_local.versions import Pointer
from touka_local.view import refusal_text

if sys.platform == "win32":
    import tkinter
    from tkinter import ttk

    from touka_local import rollback_panel as panel_module
    from touka_local.rollback_panel import RollbackPanel

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import VersionMaker

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")


class Row:
    def __init__(self, maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> None:
        self.helper = maker.helper
        self.old = maker.add("old", version="0.9.0")
        self.new = maker.add("new", version="0.9.1")
        maker.point(self.new, self.old)
        self.said: list[str] = []
        self.asked: list[dict[str, Any]] = []
        self.dialogs = NativeDialogs()
        self.meanwhile: Callable[[], object] = lambda: None
        self.answer = True
        self.root = tkinter.Tk()
        self.root.withdraw()
        monkeypatch.setattr(panel_module.messagebox, "askokcancel", self._ask)
        monkeypatch.setattr(panel_module, "__version__", "0.9.1")
        self.panel = RollbackPanel(
            ttk.Frame(self.root),
            root=self.root,
            display=DisplayScale(),
            book=VersionBook(maker.helper, self.new),
            dialogs=self.dialogs,
            say=self.said.append,
            wrap=800,
        )

    def _ask(self, _title: str, text: str, **options: Any) -> bool:
        assert self.dialogs.active
        self.asked.append({"text": text, **options})
        self.meanwhile()
        return self.answer

    def shown(self) -> tuple[str, str, bool]:
        button = self.panel.button
        return (
            str(self.panel.label.cget("text")),
            str(button.cget("text")),
            str(button.cget("state")) == "normal",
        )

    def pointer(self) -> Pointer:
        return versions.read_pointer(self.helper)


@pytest.fixture
def row(maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> Any:
    made = Row(maker, monkeypatch)
    yield made
    made.root.destroy()


def test_pressing_asks_then_switches(row: Row) -> None:
    assert row.shown() == ("小幫手 0.9.1", "換回 0.9.0", True)
    row.panel.button.invoke()
    assert row.asked[0]["default"] == "cancel"
    assert row.pointer() == Pointer(row.old, row.new)
    text, _label, enabled = row.shown()
    assert "再打開才生效" in text
    assert not enabled
    row.panel.button.invoke()
    assert len(row.asked) == 1


def test_cancel_changes_nothing(row: Row) -> None:
    row.answer = False
    row.panel.button.invoke()
    assert row.pointer() == Pointer(row.new, row.old)
    assert row.shown()[2]


def test_a_change_while_asking_is_said(row: Row, maker: VersionMaker) -> None:
    newest = maker.add("newest", version="0.9.2")
    row.meanwhile = lambda: maker.point(newest, row.new)
    row.panel.button.invoke()
    assert row.pointer() == Pointer(newest, row.new)
    assert row.said == [refusal_text(VERSION_CHANGED)]


def test_a_change_before_asking_is_said_without_asking(row: Row, maker: VersionMaker) -> None:
    maker.point(maker.add("newest", version="0.9.2"), row.new)
    row.panel.button.invoke()
    assert row.asked == []
    assert row.said == [refusal_text(VERSION_CHANGED)]
    assert not row.shown()[2]


def test_the_version_that_was_shown_is_the_one_that_opens(row: Row, maker: VersionMaker) -> None:
    """確認框開著時，上一版被換成別的：不能照新的那份換。"""
    other = maker.add("other", version="0.8.9")
    row.meanwhile = lambda: maker.point(row.new, other)
    row.panel.button.invoke()
    assert row.pointer() == Pointer(row.new, other)
    assert row.said == [refusal_text(VERSION_CHANGED)]


def test_another_open_dialog_wins(row: Row) -> None:
    with row.dialogs.showing():
        row.panel.button.invoke()
    assert row.asked == []
    assert row.pointer() == Pointer(row.new, row.old)

"""主視窗的「正在跑的程式」（ADR-0353 PR 4d）：一格從頭到尾只給同一個程式。

要真的 Tk，只在 Windows 跑（和 test_local_helper_lease_panel.py 一樣）。
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest
from touka_local.display import DisplayScale
from touka_local.runs import Running

if sys.platform == "win32":
    import tkinter
    from tkinter import ttk

    from touka_local.programs_panel import EMPTY_SECONDS, ProgramsPanel

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")


class Panel:
    def __init__(self) -> None:
        self.now = 100.0
        self.programs: list[Running] = []
        self.stopped: list[str] = []
        self.root = tkinter.Tk()
        frame = ttk.Frame(self.root)
        frame.pack()
        self.panel = ProgramsPanel(
            frame,
            display=DisplayScale(),
            programs=lambda: self.programs,
            stop=self.stopped.append,
            clock=lambda: self.now,
            wrap=740,
        )

    def tick(self, *names: str) -> list[str]:
        """現在在跑的是這幾個；回看得到的每一格的第一行。"""
        self.programs = [
            Running(id=name, command=f"run {name}", place="ComfyUI", seconds=61, stopping=False)
            for name in names
        ]
        self.panel.tick()
        self.root.update()
        slots = [slot for slot in self.panel.slots if slot.row.winfo_ismapped()]
        return [str(slot.label.cget("text")).split("\n")[0] for slot in slots]


@pytest.fixture
def panel() -> Iterator[Panel]:
    made = Panel()
    yield made
    made.root.destroy()


def test_nothing_is_shown_while_nothing_runs(panel: Panel) -> None:
    assert panel.tick() == []
    assert not panel.panel.title.winfo_ismapped()


def test_each_program_has_a_line_and_its_own_button(panel: Panel) -> None:
    assert panel.tick("a", "b") == ["「run a」", "「run b」"]
    assert panel.panel.title.winfo_ismapped()
    assert "ComfyUI" in panel.panel.slots[0].label.cget("text")
    assert "1 分" in panel.panel.slots[0].label.cget("text")
    panel.panel.slots[1].button.invoke()
    assert panel.stopped == ["b"]


def test_the_others_do_not_move_up_when_one_ends(panel: Panel) -> None:
    """人正要按第二格時第一格結束：往上移的話，停到的是別的。"""
    panel.tick("a", "b", "c")
    before = panel.panel.slots[1].row.winfo_rooty()
    assert panel.tick("b", "c")[1:] == ["「run b」", "「run c」"]
    assert panel.panel.slots[1].row.winfo_rooty() == before
    assert panel.panel.slots[0].button.cget("text") == "結束了"
    panel.panel.slots[0].button.invoke()
    assert panel.stopped == []
    panel.panel.slots[1].button.invoke()
    assert panel.stopped == ["b"]


def test_an_empty_line_waits_before_it_is_given_away(panel: Panel) -> None:
    panel.tick("a", "b")
    panel.tick("b")
    panel.now += EMPTY_SECONDS - 0.1
    assert "「run c」" in panel.tick("b", "c")[2:]
    panel.now += 0.1
    assert panel.tick("b", "c", "d") == ["「run d」", "「run b」", "「run c」"]


def test_lines_at_the_end_go_away(panel: Panel) -> None:
    panel.tick("a", "b")
    panel.tick("a")
    panel.now += EMPTY_SECONDS
    assert panel.tick("a") == ["「run a」"]


def test_the_whole_area_goes_away_afterwards(panel: Panel) -> None:
    """跑完之後不能留一塊空白，把下面的一直往下推（DEV-B）。"""
    panel.tick("a", "b")
    area = panel.panel.title.master
    assert area.winfo_height() > 40
    panel.tick()
    panel.now += EMPTY_SECONDS
    assert panel.tick() == []
    panel.root.update()
    assert area.winfo_height() <= 1


def test_one_that_is_being_stopped_says_so(panel: Panel) -> None:
    panel.tick("a")
    panel.programs = [Running("a", "run a", "ComfyUI", 5, stopping=True)]
    panel.panel.tick()
    slot = panel.panel.slots[0]
    assert "正在停" in slot.button.cget("text")
    assert str(slot.button.cget("state")) == "disabled"


def test_one_that_has_not_started_says_so(panel: Panel) -> None:
    """還在等上一個收乾淨：寫「跑了多久」會讓人以為已經在跑。"""
    panel.tick("a")
    panel.programs = [Running("a", "run a", "ComfyUI", 5, stopping=False, starting=True)]
    panel.panel.tick()
    slot = panel.panel.slots[0]
    assert "還沒開始" in slot.label.cget("text")
    assert "跑了" not in slot.label.cget("text")
    assert str(slot.button.cget("state")) == "normal"


def test_more_than_there_are_lines_are_kept_waiting(panel: Panel) -> None:
    """上一個剛結束、格子還空著時又開了一個：晚一點才有位置，不會擠掉別的。"""
    shown = panel.tick("a", "b", "c", "d")
    assert len(shown) == 4
    panel.tick("b", "c", "d", "e")
    assert all("run e" not in slot.label.cget("text") for slot in panel.panel.slots)
    panel.now += EMPTY_SECONDS
    assert panel.tick("b", "c", "d", "e")[0] == "「run e」"


def test_names_that_could_fool_the_eye_are_spelled_out(panel: Panel) -> None:
    panel.programs = [Running("a", "echo \u05d0", "Comfy\u00a0UI", 5, stopping=False)]
    panel.panel.tick()
    text = panel.panel.slots[0].label.cget("text")
    assert "\u05d0" not in text
    assert "\u00a0" not in text

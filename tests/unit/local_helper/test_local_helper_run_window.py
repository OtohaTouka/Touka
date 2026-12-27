"""要人按的指令的視窗（ADR-0353 PR 4d）：看到最後才按得了，鍵盤與連點滑鼠按不到。

要真的 Tk，只在 Windows 跑（和 test_local_helper_lease_panel.py 一樣）。
"""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from touka_local.approval import PendingApproval
from touka_local.display import DisplayScale
from touka_local.protocol import Decision, Job
from touka_local.run_request import MAX_ASKED_CHARS, WHY_SWITCH, WHY_TOUKA, RunRequest
from touka_local.run_text import ACTS, FOLDED, LINE, ODD, SPELLED
from touka_local.run_until import RunWindow

if sys.platform == "win32":
    import tkinter

    from touka_local import run_window
    from touka_local.run_window import RunRequestWindow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

PLACE = "ComfyUI/custom_nodes"


def _pending(
    command: str, given: str = "", *, place: str = PLACE, soul: str = "小明", why: str = WHY_SWITCH
) -> PendingApproval:
    decision = Decision(nonce="n", digest="d", shown="", decided_by="yolo", signature="s")
    request = RunRequest(
        job=Job(id="job-1", action="run", args={}, requester="", decide_within=540.0),
        args={"command": command, "input": given, "soul": soul},
        decision=decision,
        why=why,
        place=place,
        window=RunWindow(allowed=True, stops=0, going=True, cuts=0),
        stops=0,
        cage="c",
        cage_number=1,
    )
    return PendingApproval("job-1", request, "", 0.0, 540.0)


class Shown:
    """開著的視窗。滑鼠的位置用假的：真的滑鼠可能剛好在那裡。"""

    def __init__(self) -> None:
        self.root = tkinter.Tk()
        self.root.withdraw()
        self.pressed: list[str] = []
        self.pointer = (-1, -1)
        self.window: RunRequestWindow | None = None

    def open(self, *args: str, scale: float = 1.0, **changes: str) -> RunRequestWindow:
        self.window = RunRequestWindow(
            self.root,
            _pending(*args, **changes),
            on_approve=lambda: self.pressed.append("approve"),
            on_reject=lambda: self.pressed.append("reject"),
            display=DisplayScale(factor=scale),
        )
        self.window.pointer = lambda: self.pointer
        return self.window

    def settle(self, seconds: float = 1.6) -> None:
        """像主視窗那樣一直更新，過了這麼久。"""
        assert self.window is not None
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.window.show_countdown(500)
            self.root.update()
            time.sleep(0.02)

    def ready(self) -> bool:
        assert self.window is not None
        return str(self.window.approve.cget("state")) == "normal"

    def comes_true(self, want: Callable[[], bool], seconds: float = 10.0) -> bool:
        """等到變成這樣；電腦很忙時畫得慢。"""
        end = time.monotonic() + seconds
        while not want() and time.monotonic() < end:
            self.settle(0.05)
        return want()

    def becomes_ready(self, seconds: float = 10.0) -> bool:
        return self.comes_true(self.ready, seconds)

    def read_all(self) -> None:
        assert self.window is not None
        for box in self.window.boxes:
            box.text.see("end")
        self.settle(0.2)


@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> Iterator[Shown]:
    # 1.5 秒的等待另外測；其他的不用每一個都等
    monkeypatch.setattr(run_window, "APPROVE_DELAY_SECONDS", 0.05)
    made = Shown()
    yield made
    made.root.destroy()


def _tagged(window: RunRequestWindow, tag: str) -> list[str]:
    """每一格裡標成這一種的字。"""
    found = []
    for box in window.boxes:
        ranges = [str(one) for one in box.text.tag_ranges(tag)]
        found += [
            box.text.get(start, end) for start, end in zip(ranges[::2], ranges[1::2], strict=True)
        ]
    return found


def _everything(window: RunRequestWindow) -> str:
    return "\n".join(box.text.get("1.0", "end-1c") for box in window.boxes)


def test_a_short_command_can_be_pressed_without_scrolling(shown: Shown) -> None:
    window = shown.open("python a.py", "x = 1\nprint(x)\n")
    assert shown.becomes_ready()
    window.approve.invoke()
    assert shown.pressed == ["approve"]


def test_it_waits_before_it_can_be_pressed(shown: Shown, monkeypatch) -> None:
    monkeypatch.setattr(run_window, "APPROVE_DELAY_SECONDS", 1.5)
    window = shown.open("python a.py")
    shown.settle(0.6)
    assert not shown.ready()
    window.approve.invoke()
    assert shown.pressed == []
    assert shown.becomes_ready()


def test_what_a_person_needs_is_on_it(shown: Shown) -> None:
    window = shown.open("python a.py && del b", "print(1)", why=WHY_TOUKA)
    shown.settle(0.2)
    text = _everything(window)
    for part in (WHY_TOUKA, PLACE, "小明", "可能不準", "有 1 組 &", "python a.py && del b"):
        assert part in text
    assert "   1 print(1)" in text


@pytest.mark.parametrize(
    ("command", "given"),
    [
        ("python -", "\n".join(f"line {n}" for n in range(110))),
        # 一行 4,000 字：剛畫出來時，捲軸會說已經到底了
        ("echo " + "x" * (MAX_ASKED_CHARS - 5), ""),
        ("echo " + "x" * 2_000, "\n".join("y" * 18 for _ in range(100))),
    ],
    ids=["long input", "long line", "both"],
)
def test_every_box_has_to_be_read_to_the_end(shown: Shown, command: str, given: str) -> None:
    window = shown.open(command, given)
    window.show_countdown(500)
    assert not shown.ready()
    shown.settle(0.4)
    assert not shown.ready()
    assert "看到最後" in window.hint.cget("text")
    long = [box for box in window.boxes if not box.seen]
    assert long
    for box in long:
        shown.settle(0.1)
        assert not shown.ready()
        box.text.see("end")
        shown.settle(0.2)
    assert shown.becomes_ready()
    # 看過就算數：捲回去不會又按不了
    long[0].text.see("1.0")
    shown.settle(0.1)
    assert shown.ready()


_LAST = (0, 20, 9, 9, 7)


@pytest.mark.parametrize(
    ("viewable", "last_line", "bottom", "top"),
    [(0, _LAST, 1.0, 0), (1, None, 1.0, 0), (1, _LAST, 0.98, 0), (1, _LAST, 1.0, 72)],
)
def test_each_sign_alone_is_not_enough(
    shown: Shown, viewable: int, last_line: tuple[int, ...] | None, bottom: float, top: int
) -> None:
    """很長的一行剛畫出來時，捲軸說已經到底；最後一行只露出一點點時，Tk 說它在畫面上；

    視窗太矮時，格子自己什麼都好，其實被外框切掉了（DEV-B）。
    """
    box = shown.open("python a.py").boxes[0]
    box.text = SimpleNamespace(
        winfo_viewable=lambda: viewable,
        dlineinfo=lambda _index: last_line,
        yview=lambda: (0.0, bottom),
        winfo_rooty=lambda: top,
    )
    box.area = SimpleNamespace(winfo_rooty=lambda: 0, winfo_height=lambda: 100)
    assert not box.look()
    box.text.winfo_viewable = lambda: 1
    box.text.dlineinfo = lambda _index: _LAST
    box.text.yview = lambda: (0.0, 1.0)
    box.text.winfo_rooty = lambda: 71
    assert box.look()


def test_a_box_without_room_is_not_seen(shown: Shown) -> None:
    window = shown.open("python a.py", "print(1)")
    window.window.geometry("300x60")
    shown.settle(0.4)
    assert not shown.ready()
    window.window.geometry("860x700")
    assert shown.becomes_ready()


def test_a_box_cut_off_by_the_window_is_not_seen(shown: Shown) -> None:
    """第一格看完了、輸入內容那格整個在外框下面：不能按，拉大才行（DEV-B 實測）。"""
    window = shown.open("python a.py", "print(1)")
    window.window.geometry("860x230")
    shown.settle(0.2)
    window.boxes[0].text.see("end")
    window.boxes[1].text.see("end")
    shown.settle(0.3)
    assert not window.boxes[2].seen
    assert not shown.ready()
    assert "拉大" in window.hint.cget("text")
    window.window.geometry("860x700")
    assert shown.becomes_ready()


def test_why_a_press_did_nothing_is_said_on_the_window(shown: Shown) -> None:
    """主視窗多半收著：只寫在那裡的話，人會一直按，不知道為什麼沒反應（DEV-B）。"""
    window = shown.open("python a.py")
    assert shown.becomes_ready()
    window.tell("等一下再按")
    shown.settle(0.1)
    assert window.hint.cget("text") == "等一下再按"


def test_it_stays_on_top_with_the_focus_on_no(shown: Shown) -> None:
    window = shown.open("python a.py")
    shown.settle(0.1)
    assert window.window.attributes("-topmost")
    assert str(window.window.focus_lastfor()) == str(window.reject)


def test_the_buttons_stay_when_the_window_is_small(shown: Shown) -> None:
    window = shown.open("python a.py && x", "\n".join("y" * 30 for _ in range(100)))
    window.window.geometry("500x260")
    shown.settle(0.3)
    bottom = window.window.winfo_rooty() + window.window.winfo_height()
    for widget in (window.approve, window.reject):
        assert widget.winfo_ismapped()
        assert widget.winfo_rooty() + widget.winfo_height() <= bottom


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_it_fits_the_screen_and_can_still_be_read(shown: Shown, scale: float) -> None:
    window = shown.open("a ^ b % c | d & e > f < 'g' for", "x\n" * 100, scale=scale)
    shown.settle(0.3)
    assert window.window.winfo_height() <= window.window.winfo_screenheight()
    assert window.window.winfo_width() <= window.window.winfo_screenwidth()
    shown.read_all()
    assert shown.becomes_ready()


def _bar_parts(box: run_window._Box) -> list[str]:
    """捲軸由上到下，每一點是哪個零件。"""
    bar = box.scrollbar
    middle = bar.winfo_width() // 2
    return [str(bar.identify(middle, y)).rsplit(".", 1)[-1] for y in range(bar.winfo_height())]


def test_a_short_box_keeps_a_whole_scrollbar(shown: Shown) -> None:
    """格子很矮時，兩個箭頭就把捲軸佔滿，滑塊缺一截（維護者實測）：收掉箭頭，拉高了再放回來。"""
    arrows = {"uparrow", "downarrow"}
    scale = shown.root.winfo_fpixels("1i") / 96
    window = shown.open("echo " + "x" * 2_000, scale=scale)
    command = window.boxes[1]
    assert shown.comes_true(lambda: arrows | {"thumb"} <= set(_bar_parts(command)))
    whole = window.window.geometry()
    window.window.geometry("860x280")
    assert shown.comes_true(lambda: not arrows & set(_bar_parts(command)))
    assert 0 < command.scrollbar.winfo_height() < command.scrollbar.winfo_width() * 4
    top = _bar_parts(command).index("thumb")

    def dragged_to_the_end() -> bool:
        # 人拖捲軸時 Tk 做的事；剛變窄時每一行多高還在算，所以會多拖幾次
        shown.root.tk.call(str(command.scrollbar.cget("command")), "moveto", "1.0")
        return command.text.yview()[1] >= 1.0 and _bar_parts(command).index("thumb") > top

    assert shown.comes_true(dragged_to_the_end)
    window.window.geometry(whole)
    assert shown.comes_true(lambda: arrows | {"thumb"} <= set(_bar_parts(command)))


def test_it_does_not_become_ready_under_the_pointer(shown: Shown, monkeypatch) -> None:
    """正在連點滑鼠時視窗跳出來，而且游標剛好在那裡：先移開才變成可以按。"""
    monkeypatch.setattr(run_window, "APPROVE_DELAY_SECONDS", 0.3)
    window = shown.open("python a.py")
    shown.settle(0.1)
    shown.pointer = (window.approve.winfo_rootx() + 3, window.approve.winfo_rooty() + 3)
    shown.settle(0.5)
    assert not shown.ready()
    assert "移開" in window.hint.cget("text")
    shown.pointer = (-1, -1)
    assert shown.becomes_ready()
    # 可以按了之後，移回來當然還是可以按
    shown.pointer = (window.approve.winfo_rootx() + 3, window.approve.winfo_rooty() + 3)
    shown.settle(0.1)
    assert shown.ready()


def test_the_keyboard_cannot_reach_the_button(shown: Shown) -> None:
    window = shown.open("python a.py")
    assert shown.becomes_ready()
    reached, widget = set(), window.reject
    for _ in range(12):
        widget = widget.tk_focusNext()
        reached.add(str(widget))
    assert str(window.reject) in reached
    assert str(window.approve) not in reached


def test_closing_it_is_a_no(shown: Shown) -> None:
    window = shown.open("python a.py")
    shown.settle(0.1)
    window.window.tk.call(window.window.protocol("WM_DELETE_WINDOW"))
    assert shown.pressed == ["reject"]
    window.reject.invoke()
    assert shown.pressed == ["reject", "reject"]


def test_the_colours_are_on_the_right_letters(shown: Shown) -> None:
    window = shown.open(
        "echo “a” & b\u00a0c" + " " * 60 + "d", "x = “1”，\n\n\n\n\ny", place="D\u3000E"
    )
    shown.settle(0.1)
    assert _tagged(window, ACTS) == ["&"]
    assert _tagged(window, ODD) == ["“", "”", "“", "”"]
    assert _tagged(window, SPELLED) == ["⟦特殊空白 U+3000⟧", "⟦特殊空白 U+00A0⟧"]
    assert _tagged(window, FOLDED) == ["⟦空白 60 個⟧", "⟦這裡有 4 行空白⟧"]
    assert _tagged(window, LINE) == ["   1 ", "2～5 ", "   6 "]
    assert "另有中文標點 1 個" in _everything(window)


def test_input_for_cmd_is_coloured_like_a_command(shown: Shown) -> None:
    window = shown.open("cmd /q", "rem: a & b")
    shown.settle(0.1)
    assert _tagged(window, ACTS) == ["&"]
    assert "輸入內容看起來像註解" in _everything(window)


def test_the_longest_names_have_to_be_read_too(shown: Shown) -> None:
    """全部要寫成編號的位置與名稱：整段看得到，看到最後才按得了。"""
    odd = "a\u05d0\u00a0" * 80
    window = shown.open("python a.py", place=odd, soul=odd[:200])
    shown.settle(0.4)
    assert not shown.ready()
    assert "\u05d0" not in window.boxes[0].text.get("1.0", "end")
    shown.read_all()
    assert shown.becomes_ready()


def test_without_input_it_says_so(shown: Shown) -> None:
    window = shown.open("python a.py")
    shown.settle(0.1)
    assert len(window.boxes) == 2
    texts: list[str] = []

    def walk(widget: tkinter.Misc, see: Callable[[str], None]) -> None:
        for child in widget.winfo_children():
            if "text" in child.keys():
                see(str(child.cget("text")))
            walk(child, see)

    walk(window.window, texts.append)
    assert any("沒有輸入內容" in text for text in texts)


def test_it_counts_down_and_closes(shown: Shown) -> None:
    window = shown.open("python a.py")
    window.show_countdown(125)
    assert "2:05" in window.countdown.cget("text")
    window.close()
    assert not window.window.winfo_exists()

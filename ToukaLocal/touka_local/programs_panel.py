"""主視窗的「正在跑的程式」（ADR-0353 PR 4d）：每個程式一列，各有自己的「停止」。

一列從頭到尾只給同一個程式：別的結束了不往上移，空出來的也先空一下。不然人按下去的那一刻，畫面
剛好換成別的，停到的就不是要停的那一個。
"""

from __future__ import annotations

from tkinter import ttk
from typing import TYPE_CHECKING, Final

from touka_local.run_text import duration_text, flat
from touka_local.runs import MAX_RUNNING

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.runs import Running

# 程式結束後，這一列空這麼久才給下一個
EMPTY_SECONDS: Final = 2.0
_TITLE: Final = "靈魂正在跑的程式"
_STOP: Final = "停止"
_STOPPING: Final = "正在停…"
_ENDED: Final = "結束了"
_COMMAND_CHARS: Final = 60
_PLACE_CHARS: Final = 80


class _Slot:
    """一列。"""

    def __init__(
        self, parent: ttk.Frame, at: int, stop: Callable[[str], object], wrap: int
    ) -> None:
        self.run = ""
        self.free_at = 0.0
        self.at = at
        self.row = ttk.Frame(parent)
        # 按的是畫面上寫的那一個
        self.button = ttk.Button(self.row, command=lambda: stop(self.run))
        self.button.pack(side="right", anchor="n")
        self.label = ttk.Label(self.row, wraplength=wrap)
        self.label.pack(side="left")

    def show(self, one: Running) -> None:
        self.run = one.id
        command, place = flat(one.command, _COMMAND_CHARS), flat(one.place, _PLACE_CHARS)
        time = "還沒開始" if one.starting else f"跑了 {duration_text(one.seconds)}"
        self.label.configure(text=f"「{command}」\n在 {place}，{time}")
        self.button.configure(
            text=_STOPPING if one.stopping else _STOP,
            state="disabled" if one.stopping else "normal",
        )

    def end(self, now: float) -> None:
        self.run, self.free_at = "", now + EMPTY_SECONDS
        # 字不動：高度變了，下面的就會往上移
        self.button.configure(text=_ENDED, state="disabled")

    def place(self, *, shown: bool) -> None:
        if shown:
            self.row.grid(row=self.at, column=0, sticky="ew", pady=(0, 4))
        else:
            self.row.grid_remove()


class ProgramsPanel:
    """全部在 Tk 執行緒上跑。沒有程式時整區不見。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        display: DisplayScale,
        programs: Callable[[], list[Running]],
        stop: Callable[[str], object],
        clock: Callable[[], float],
        wrap: int,
    ) -> None:
        self._programs = programs
        self._clock = clock
        area = ttk.Frame(parent)
        area.pack(fill="x")
        area.columnconfigure(0, weight=1)
        # 一直留著一列看不見的：全部收掉的話，Tk 不會把外框縮回去，會剩一塊空白
        ttk.Frame(area, height=1).grid(row=MAX_RUNNING + 1, column=0)
        self.title = ttk.Label(area, text=_TITLE)
        self.slots = [
            _Slot(area, at, stop, display.px(wrap - 110)) for at in range(1, MAX_RUNNING + 1)
        ]

    def tick(self) -> None:
        """主視窗每一輪呼叫：更新顯示。"""
        now = self._clock()
        running = {one.id: one for one in self._programs()}
        for slot in self.slots:
            if slot.run:
                one = running.pop(slot.run, None)
                slot.show(one) if one is not None else slot.end(now)
        free = [slot for slot in self.slots if not slot.run and now >= slot.free_at]
        # 沒有位置的晚一點才看得到，不擠掉別的
        for slot, one in zip(free, running.values(), strict=False):
            slot.show(one)
        # 中間空著的也留著位置；後面都空了才收起來
        last = max((s.at for s in self.slots if s.run or now < s.free_at), default=0)
        for slot in self.slots:
            slot.place(shown=slot.at <= last)
        if last:
            self.title.grid(row=0, column=0, sticky="w")
        else:
            self.title.grid_remove()

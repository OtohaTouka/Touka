"""要人按的指令的視窗（ADR-0353 PR 4d）。字怎麼顯示、要小心什麼在 ``run_text.py``。

``ReadFirstWindow`` 是共用的（工作區設定也用，ADR-0383）：

- 每一格都看到最後一行，「核准」才變成可以按。只看捲軸不夠：很長的一行剛畫出來時，Tk 會說已經到底；
  視窗拉得太小時，格子會被外框切掉，它自己卻不知道。
- 「核准」只能用滑鼠按。要變成可以按的那一刻游標已經在上面的話先不變：正在連點滑鼠時視窗跳出來，
  按下去的不是要按它。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Final

from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.run_text import (
    ACTS,
    FOLDED,
    LABEL,
    LINE,
    ODD,
    READ_FIRST,
    SPELLED,
    about_pieces,
    command_pieces,
    given_pieces,
    input_runs,
    size_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.approval import PendingApproval
    from touka_local.display import DisplayScale
    from touka_local.run_request import RunRequest
    from touka_local.run_text import Piece

_SIZE: Final = (860, 720)
# 標題列與工作列佔的高度：螢幕放不下時矮一點
_SCREEN_MARGIN: Final = 90
_PADDING: Final = 12
_TITLE: Final = "靈魂想在你的電腦上跑一個指令"
_COMMAND: Final = "整個指令，交給 Windows 的命令列（cmd）跑："
_INPUT: Final = "輸入內容，會交給這個指令；指令是 python、cmd 這類的話，這些就是要跑的程式碼："
_NO_INPUT: Final = "沒有輸入內容。"
_SEE_ALL: Final = "先把上面每一格看到最後，才能按「{}」。看不到的話，把視窗拉大。"
_MOVE_AWAY: Final = "把滑鼠從「{}」上移開，再回來按。"
_MONO: Final = "Consolas"
_MONO_SIZE: Final = 10
# 折到下一列的往裡面縮，和行號一樣寬：看得出來不是新的一行
_FOLD_CHARS: Final = "00000"
# 一格最少留幾行的高度
_LEAST_LINES: Final = 2
# 高度不到寬度的這麼多倍時，兩個箭頭就快把捲軸佔滿，滑塊會缺一截：收掉箭頭
_SHORT_BAR_SQUARES: Final = 4
_SHORT_BAR: Final = "Short.Vertical.TScrollbar"
_THUMB: Final = ("Vertical.Scrollbar.thumb", {"expand": 1, "sticky": "nswe"})
_SHORT_BAR_PARTS: Final = [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [_THUMB]})]
# 字色和底色一起設：高對比的佈景也看得到
_LOOKS: Final = {
    ACTS: {"foreground": "#000000", "background": "#bcd8ff"},
    ODD: {"foreground": "#000000", "background": "#ffe97a"},
    SPELLED: {"foreground": "#7a0000", "background": "#ffd0d0"},
    FOLDED: {"foreground": "#404040", "background": "#dddddd"},
    LINE: {"foreground": "#404040", "background": "#eeeeee"},
}


class _Box:
    """一格捲得動的字，改不了。"""

    def __init__(self, area: ttk.Frame, row: int, found: list[Piece], lines: int) -> None:
        holder = ttk.Frame(area)
        holder.grid(row=row, column=0, sticky="nsew", pady=(0, 6))
        ttk.Style(area).layout(_SHORT_BAR, _SHORT_BAR_PARTS)
        self.scrollbar = ttk.Scrollbar(holder, orient="vertical")
        self.scrollbar.pack(side="right", fill="y")
        self.scrollbar.bind("<Configure>", self._fit_bar)
        mono = _mono_font(area)
        self.text = tk.Text(
            holder,
            height=lines,
            width=1,
            wrap="char",
            font=mono,
            foreground="#000000",
            background="#ffffff",
            yscrollcommand=self.scrollbar.set,
        )
        self.scrollbar.configure(command=self.text.yview)
        self.text.pack(side="left", fill="both", expand=True)
        bold = mono.copy()
        bold.configure(weight="bold")
        for tag, look in _LOOKS.items():
            self.text.tag_configure(tag, **look)
        for tag in (ACTS, LABEL):
            self.text.tag_configure(tag, font=bold)
        for piece in found:
            self.text.insert("end", piece.shown, piece.tag)
        self.text.tag_configure("all", lmargin2=mono.measure(_FOLD_CHARS))
        self.text.tag_add("all", "1.0", "end")
        self.text.configure(state="disabled")
        # 字型沒有人留著的話，Tk 會把它收掉
        self._fonts = (mono, bold)
        self.seen = False
        self.area = area
        area.rowconfigure(row, weight=lines, minsize=mono.metrics("linespace") * _LEAST_LINES)

    def _fit_bar(self, event: tk.Event[ttk.Scrollbar]) -> None:
        short = event.height < event.width * _SHORT_BAR_SQUARES
        self.scrollbar.configure(style=_SHORT_BAR if short else "")

    def look(self) -> bool:
        """最後一行有沒有畫在畫面上過；看過就算數。"""
        line = self.text.dlineinfo("end-1c") if self.text.winfo_viewable() else None
        if line is not None and self.text.yview()[1] >= 1.0:
            end = self.text.winfo_rooty() + line[1] + line[3]
            self.seen |= end <= self.area.winfo_rooty() + self.area.winfo_height()
        return self.seen


class ReadFirstWindow:
    """置頂、預設焦點在「拒絕」、按 × 等於拒絕。"""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        title: str,
        intro: str,
        parts: list[tuple[str, list[Piece], int]],
        labels: tuple[str, str],
        on_approve: Callable[[], object] | None,
        on_reject: Callable[[], object],
        display: DisplayScale,
    ) -> None:
        """``parts`` 是每一格的（標題、內容、幾行高），沒有內容的只有標題。

        ``labels`` 是兩個鍵的字；``on_approve`` 是 None 的只有拒絕那個鍵。
        """
        self._waited = False
        self._can_press = on_approve is None
        self._label = labels[0]
        self.window = tk.Toplevel(parent)
        self.window.title(title)
        width = min(display.px(_SIZE[0]), self.window.winfo_screenwidth())
        screen = self.window.winfo_screenheight() - display.px(_SCREEN_MARGIN)
        self.window.geometry(f"{width}x{min(display.px(_SIZE[1]), screen)}")
        self.window.protocol("WM_DELETE_WINDOW", on_reject)
        self.window.attributes("-topmost", True)
        wrap = width - display.px(_PADDING * 3)

        frame = ttk.Frame(self.window, padding=display.px(_PADDING))
        frame.pack(fill="both", expand=True)
        # 下面的先排，視窗縮小時按鈕才不會被擠掉
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        self.reject = ttk.Button(buttons, text=labels[1], command=on_reject)
        self.reject.pack(side="right")
        self.approve = ttk.Button(
            buttons, text=self._label, command=on_approve or "", state="disabled", takefocus=False
        )
        if on_approve is not None:
            self.approve.pack(side="right", padx=(0, 8))
        self.countdown = ttk.Label(buttons, text="")
        self.countdown.pack(side="left")
        self.hint = ttk.Label(frame, text="")
        self.hint.pack(side="bottom", anchor="w", pady=(0, 4))

        area = ttk.Frame(frame)
        area.pack(side="top", fill="both", expand=True)
        area.columnconfigure(0, weight=1)
        texts = [(title, display.font(12, "bold")), (intro, "TkDefaultFont")]
        texts += [(heading, "TkDefaultFont") for heading, _found, _lines in parts]
        # 大標題、說明；再來每一格的標題在雙數列，內容在它的下一列
        for row, (text, font) in zip((0, 1, *range(2, 99, 2)), texts, strict=False):
            if text:
                label = ttk.Label(area, text=text, font=font, wraplength=wrap)
                label.grid(row=row, column=0, sticky="w", pady=(0, 2))
        self.boxes = [
            _Box(area, 3 + 2 * at, found, lines)
            for at, (_heading, found, lines) in enumerate(parts)
            if found
        ]
        self.reject.focus_set()
        self.window.after(int(APPROVE_DELAY_SECONDS * 1000), self._wait_over)

    def _wait_over(self) -> None:
        self._waited = True

    def pointer(self) -> tuple[int, int]:
        """滑鼠在螢幕上的位置。"""
        return self.window.winfo_pointerxy()

    def _pointer_on_approve(self) -> bool:
        x = self.pointer()[0] - self.approve.winfo_rootx()
        y = self.pointer()[1] - self.approve.winfo_rooty()
        return 0 <= x < self.approve.winfo_width() and 0 <= y < self.approve.winfo_height()

    def show_countdown(self, remaining: float) -> None:
        """主視窗每一輪叫：更新剩餘時間，看完了沒有。"""
        seconds = max(0, int(remaining))
        self.countdown.configure(text=f"{seconds // 60}:{seconds % 60:02d} 後自動拒絕")
        if self._can_press:
            return
        # 每一格都問一次：後面的先看完也算
        seen = [box.look() for box in self.boxes]
        if not all(seen):
            self.hint.configure(text=_SEE_ALL.format(self._label))
        elif self._pointer_on_approve():
            self.hint.configure(text=_MOVE_AWAY.format(self._label))
        elif self._waited:
            self._can_press = True
            self.hint.configure(text="")
            self.approve.configure(state="normal")

    def tell(self, text: str) -> None:
        """按了卻沒有反應的原因。主視窗多半收著，只寫在那裡看不到。"""
        self.hint.configure(text=text)

    def close(self) -> None:
        """關掉視窗。"""
        self.window.destroy()


class RunRequestWindow(ReadFirstWindow):
    """靈魂要跑的指令。"""

    def __init__(self, parent: tk.Misc, pending: PendingApproval, **settings: Any) -> None:
        request: RunRequest = pending.plan
        command, given = request.args["command"], request.args["input"]
        about = about_pieces(request.why or "", request.place, request.args["soul"], command, given)
        lines = given_pieces(given, runs=input_runs(command)) if given else []
        super().__init__(
            parent,
            title=_TITLE,
            intro=READ_FIRST,
            parts=[
                ("", about, 8),
                (f"{_COMMAND}（{size_text(command, given)}）", command_pieces(command), 5),
                (_INPUT if given else _NO_INPUT, lines, 12),
            ],
            labels=("核准", "拒絕"),
            **settings,
        )


def _mono_font(parent: tk.Misc) -> tkfont.Font:
    """等寬的字：``l`` 和 ``1``、``O`` 和 ``0`` 分得清楚。"""
    if _MONO in tkfont.families(parent):
        return tkfont.Font(parent, family=_MONO, size=_MONO_SIZE)
    return tkfont.nametofont("TkFixedFont", root=parent).copy()

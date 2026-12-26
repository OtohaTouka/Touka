"""幾個視窗共用的零件。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Final

WARNING_COLOR: Final = "#b00020"


def scrolled_text(holder: ttk.Frame, *, height: int = 24, text: str = "") -> tk.Text:
    """捲得動、改不了的一格字，填滿 ``holder``。"""
    scrollbar = ttk.Scrollbar(holder, orient="vertical")
    box = tk.Text(holder, height=height, wrap="char", yscrollcommand=scrollbar.set)
    scrollbar.configure(command=box.yview)
    scrollbar.pack(side="right", fill="y")
    box.pack(side="left", fill="both", expand=True)
    put_text(box, text)
    return box


def put_text(box: tk.Text, text: str) -> None:
    """整格換成這些字。"""
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("1.0", text)
    box.configure(state="disabled")

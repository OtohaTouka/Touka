"""這一輪的 ``execute_command`` 在哪裡跑（ADR-0386、0387）：告訴靈魂環境與檔案位置之前先問這裡."""

from __future__ import annotations

from typing import Any, Literal

from src.services.isolation.status import isolation_monitor
from src.services.project_place import PROJECT_ELSEWHERE

type CommandPlace = Literal["executor", "here", "nowhere"]


def command_place(ctx: Any, offered: frozenset[str]) -> CommandPlace:
    """``executor``：在執行器裡；``here``：和 Touka 同一台；``nowhere``：這一輪跑不了，或不在這邊.

    ``offered`` 是伺服器自己列出的工具（用戶端自帶的同名工具不在這裡跑）；專案在使用者電腦上時程式
    由小幫手跑，也不算。專案進不了執行器、由人核准後在 proxy 容器裡跑的照樣算 ``executor``：兩邊是
    同一個映像，看到的設定資料夾也一樣。
    """
    if "execute_command" not in offered or ctx.get(PROJECT_ELSEWHERE):
        return "nowhere"
    return "executor" if isolation_monitor.snapshot().level == "executor" else "here"

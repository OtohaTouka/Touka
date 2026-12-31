"""這一輪的 ``execute_command`` 在哪裡跑（ADR-0388、0389）：告訴靈魂環境與檔案位置之前先問這裡."""

from __future__ import annotations

from typing import Any, Final, Literal

from src.services.isolation.status import PROBE_PENDING, isolation_monitor
from src.services.project_place import PROJECT_ELSEWHERE

type CommandRule = Literal["runs", "asks", "refused"]
type CommandPlace = Literal["executor", "here", "nowhere"]
PROJECT_SPACE: Final = "project_space"  # ContextLayer 寫進 ctx：專案在不在專用空間（ProjectScope）


def command_place(ctx: Any, offered: frozenset[str]) -> CommandPlace:
    """``executor``：在執行器裡；``here``：和 Touka 同一台；``nowhere``：這一輪跑不了，或不在這邊.

    ``offered`` 是伺服器自己列出的工具（用戶端自帶的同名工具不在這裡跑）；專案在使用者電腦上時程式
    由小幫手跑，也不算。專案進不了執行器、由人核准後在 proxy 容器裡跑的照樣算 ``executor``：兩邊是
    同一個映像，看到的設定資料夾也一樣。
    """
    if "execute_command" not in offered or ctx.get(PROJECT_ELSEWHERE):
        return "nowhere"
    return "executor" if isolation_monitor.snapshot().level == "executor" else "here"


def every_command_asks(ctx: Any) -> bool:
    """一般專案（不在專用空間）：有設執行器時，這段對話的每一條指令都要人按（ADR-0332）.

    執行器只掛專用空間，``isolation_monitor.level_for`` 對這種專案是 none。靈魂拿不到根的專案
    （登記在工作區外）例外：指令照個人空間分級，``ContextLayer`` 不記 ``PROJECT_SPACE``。
    """
    space = ctx.get(PROJECT_SPACE)
    if space is None or space.dedicated:
        return False
    return isolation_monitor.snapshot().expected == "executor"


def unisolated() -> bool:
    """沒有隔離環境；還沒檢查完的不算，跑指令前會先檢查."""
    snapshot = isolation_monitor.snapshot()
    return snapshot.level == "none" and snapshot.reason != PROBE_PENDING


def command_rule(ctx: Any) -> CommandRule:
    """這一輪的指令照模式的規則跑、每一條都要人按，還是每一條都被拒絕（ADR-0332、0377）."""
    if ctx.get(PROJECT_ELSEWHERE) or _refused_in_space(ctx):
        return "refused"
    if not (unisolated() or every_command_asks(ctx)):
        return "runs"
    return "refused" if ctx.get("heartbeat_run") else "asks"


def _refused_in_space(ctx: Any) -> bool:
    space = ctx.get(PROJECT_SPACE)
    if space is None or not space.dedicated:
        return False
    issue = ctx.get("heartbeat_run") or space.reason or isolation_monitor.dedicated_executor_issue()
    pending = issue == PROBE_PENDING and isolation_monitor.snapshot().expected == "executor"
    return bool(issue) and not pending


def files_place(ctx: Any, offered: frozenset[str]) -> CommandPlace:
    """這一輪的指令讀不讀得到 Touka 這邊的檔：``command_place``，再扣掉每一條都會被拒絕的時候.

    專用空間的專案只在執行器跑，心跳（沒人在場）在專案裡不能跑（ADR-0332、0393）；位置不對、執行器
    用不了或沒掛那個空間也直接拒絕。有設執行器、只是剛重開還沒檢查過的不算用不了：跑指令前會先檢查。
    ``<execution_environment>`` 講的是這台有哪些程式：有人在場時只看 ``command_place``，心跳看這裡。
    """
    place = command_place(ctx, offered)
    if place == "nowhere" or command_rule(ctx) == "refused":
        return "nowhere"
    space = ctx.get(PROJECT_SPACE)
    return "executor" if space and space.dedicated else place

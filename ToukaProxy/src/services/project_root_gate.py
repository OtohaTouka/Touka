"""共用專案根閘門：專案檔案工具、git 工具、回合追蹤與畫面端點都經這一道（讀 git，ADR-0341）.

從 ``tools/project_tools.py`` 搬來，檔案工具的行為不變：

- 代理人（含 Debugger 與管理員擁有的靈魂）的專案根路上有連結一律拒絕：檔案工具會跟著連結寫，代理人在
  上層專案裡把下層專案根換成指向 ``config/hooks/`` 的連結，就能改寫不經隔離執行的 hook 程式
  （禁令 66 ③）。查的是翻譯後的路徑（容器裡的連結也看得到）。人類照舊。
- 一般使用者的靈魂，專案根不能是 Touka 保護的地方（``profiles.project_root_reason``，ADR-0292）；
  每次呼叫都查，登記後才改的也擋。
- ``structural=True`` 時另外看專用空間的結構層（ADR-0332）：``refused`` 一律拒絕（git 與之後的
  呼叫端用；檔案工具不帶，行為不變）。

只解析一次：有沒有連結和是不是受保護的地方，看的是同一次的結果。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.services import tool_errors
from src.services.authorization_gateway import only_admins_own
from src.services.isolation import profiles
from src.services.isolation.project_space import structural_scope
from src.services.resource_manager import bypasses_project_jail, resource_manager
from src.utils import async_db
from src.utils.touka_dirs import LINKED_ROOT

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

ROOT_NOT_FOUND = "root_not_found"
OUTSIDE_WORKSPACE = "outside_workspace"  # 和登記時（ui_sessions）拒絕的原因同名


@dataclass(frozen=True)
class ProjectRootVerdict:
    """``reason`` 是 None 才能用；``root`` 是 ``get_project_path`` 給的（解析前）."""

    root: str | None
    agent: bool
    reason: str | None


async def check_project_root(
    project_id: str, identity: AgentIdentity | None, *, structural: bool = False
) -> ProjectRootVerdict:
    """查這個身分能不能用這個專案根（規則見模組說明）."""
    agent = not (identity and identity.is_human)
    # identity 缺漏時 get_project_path 退回 System 身分 → 受限（fail-safe）
    root = await resource_manager.get_project_path(project_id, identity)
    if not root:
        return ProjectRootVerdict(None, agent, ROOT_NOT_FOUND)
    try:
        real = Path(root).resolve()
    except (OSError, RuntimeError):  # 連結迴圈：當成拒絕
        return ProjectRootVerdict(root, agent, LINKED_ROOT)
    if agent and profiles.has_link(Path(root), real):
        logger.warning("Project %s root goes through a link; refused for an agent.", project_id)
        return ProjectRootVerdict(root, agent, LINKED_ROOT)
    if not (identity and (bypasses_project_jail(identity) or only_admins_own(identity))):
        reason = await profiles.project_root_reason(real, profiles.current_layout())
        if reason:
            logger.warning("Project %s root refused (%s).", project_id, reason)
            return ProjectRootVerdict(root, agent, reason)
    if structural:
        scope = structural_scope(root, profiles.configured_projects_root())
        if scope.kind == "refused":
            logger.warning("Project %s root refused (%s).", project_id, scope.reason)
            return ProjectRootVerdict(root, agent, scope.reason)
    return ProjectRootVerdict(root, agent, None)


async def missing_root_error(project_id: str) -> str:
    """檔案工具回不出專案根時給模型的訊息；只決定怎麼說，不改判斷（開發者通道回報 #2）.

    登記了、但根在工作區外（``_resolve_project_path`` 因此拒絕）時說碰不到、請使用者把專案搬進來，
    不說「找不到」；訊息不帶路徑（A-fix）。沒登記或別的原因回不出，照舊說找不到。
    """
    registered = await async_db.get_project_root_path(project_id)
    if not registered or await resource_manager.is_within_workspace(registered):
        return f"Error: Project root for '{project_id}' not found."
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Project '{project_id}' is registered, but its folder is outside what Touka can reach.",
        suggestion=(
            "Do not retry with other paths. Ask the user to move the project into Touka's "
            "workspace (with Docker: the dedicated project space touka-projects, see "
            "README_QUICKSTART.md) and register it again."
        ),
        reason=OUTSIDE_WORKSPACE,
    )

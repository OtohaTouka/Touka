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

from src.services.authorization_gateway import only_admins_own
from src.services.isolation import profiles
from src.services.isolation.project_space import structural_scope
from src.services.resource_manager import bypasses_project_jail, resource_manager
from src.utils.touka_dirs import LINKED_ROOT

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

ROOT_NOT_FOUND = "root_not_found"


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

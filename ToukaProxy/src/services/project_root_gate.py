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

資料夾在使用者電腦上的專案（ADR-0378）沒有專案根：誰來問都拒絕，原因是 ``project_place`` 的那一個。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.services import tool_errors
from src.services.authorization_gateway import only_admins_own
from src.services.isolation import profiles
from src.services.isolation.project_space import (
    PROJECT_LINKED,
    PROJECT_NAME_UNSAFE,
    PROJECT_NOT_TOP_LEVEL,
    PROJECT_SPACE_ROOT,
    PROJECT_SPACE_UNAVAILABLE,
    structural_scope,
)
from src.services.project_place import PLACE_REFUSALS, place_of
from src.services.resource_manager import bypasses_project_jail, resource_manager
from src.utils import async_db
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

ROOT_NOT_FOUND = "root_not_found"
OUTSIDE_WORKSPACE = "outside_workspace"  # 登記時（ui_sessions）拒絕的原因也用這個
# 專用空間的位置不對：（專案根怎麼了, 請使用者怎麼做）
_SPACE_PROBLEMS = {
    PROJECT_SPACE_ROOT: (
        "is the dedicated project space (touka-projects) itself, not a folder in it",
        "Ask the user to register one folder directly inside it.",
    ),
    PROJECT_NOT_TOP_LEVEL: (
        "is deeper than the first level of the dedicated project space (touka-projects)",
        "Ask the user to register the folder directly inside touka-projects.",
    ),
    PROJECT_NAME_UNSAFE: (
        "has a folder name Touka cannot use",
        "Ask the user to rename the folder, then register it again.",
    ),
    PROJECT_LINKED: (
        "goes through a link or '..' in the dedicated project space",
        "Ask the user to register the folder's real path, without links.",
    ),
    PROJECT_SPACE_UNAVAILABLE: (
        "uses the name touka-projects, but this Touka has no dedicated project space",
        "Ask the user to update the Docker compose setup (see README_QUICKSTART.md), or to "
        "register a folder whose path does not contain that name.",
    ),
}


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
        elsewhere = (await place_of(project_id)).refusal
        return ProjectRootVerdict(None, agent, elsewhere or ROOT_NOT_FOUND)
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


@dataclass(frozen=True)
class RootRefusal:
    """專案根不能用時給模型的說法（不帶路徑）；``reason`` 是代碼."""

    message: str
    suggestion: str
    reason: str

    def as_tool_error(self) -> str:
        """一律是 ``permission_denied``：換個寫法也不會好."""
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            self.message,
            suggestion=self.suggestion,
            reason=self.reason,
        )


async def root_refusal(project_id: str, verdict: ProjectRootVerdict) -> RootRefusal | None:
    """專案根不能用時怎麼說；檔案工具與 ``git`` 共用.

    **只決定怎麼說**：擋不擋由呼叫端看 ``verdict``，不能拿這裡的 None 當成可以用。沒登記、別的
    原因回不出根時回 None（呼叫端照自己的說法）。登記了、但根在工作區外
    （``_resolve_project_path`` 因此拒絕）時說碰不到、請使用者把專案搬進來，不說「找不到」
    （開發者通道回報 #2）。訊息不帶路徑（A-fix）。
    """
    if verdict.reason in PLACE_REFUSALS:
        return RootRefusal(*PLACE_REFUSALS[verdict.reason], verdict.reason)
    if verdict.root is not None:
        return _reason_refusal(project_id, verdict.reason) if verdict.reason else None
    registered = await async_db.get_project_root_path(project_id)
    if not registered or await resource_manager.is_within_workspace(registered):
        return None
    return RootRefusal(
        f"Project '{project_id}' is registered, but its folder is outside what Touka can reach.",
        "Do not retry with other paths. Ask the user to move the project into Touka's "
        "workspace (with Docker: the dedicated project space touka-projects, see "
        "README_QUICKSTART.md) and register it again.",
        OUTSIDE_WORKSPACE,
    )


def _reason_refusal(project_id: str, reason: str) -> RootRefusal:
    """受保護、路上有連結、專用空間的結構層，或（容器裡）還沒查完."""
    if reason == PROTECTED_LOCATION:
        message = f"Project root for '{project_id}' is in a location Touka protects."
        suggestion = "Ask the user to choose a project folder outside Touka's own folders."
    elif reason == LINKED_ROOT:
        message = (
            f"Project root for '{project_id}' is not its real path: it goes through a symbolic "
            "link or junction, or is written another way (for example with '..', a trailing "
            "space or dot, or a short 8.3 name). Agents cannot use it because a link can be "
            "changed to point elsewhere."
        )
        suggestion = "Ask the user to register the folder's full real path, without links."
    elif reason in _SPACE_PROBLEMS:
        problem, suggestion = _SPACE_PROBLEMS[reason]
        message = f"Project root for '{project_id}' {problem}."
    else:
        message = (
            f"Touka could not finish checking the project root for '{project_id}' "
            "(too many folders, a folder it cannot read, or the check is still running)."
        )
        suggestion = "Try again shortly; if it keeps failing, ask the user for a smaller folder."
    return RootRefusal(message, suggestion, reason)

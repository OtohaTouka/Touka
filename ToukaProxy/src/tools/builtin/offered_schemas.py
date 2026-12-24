"""ToolLayer 的內建工具來源（ADR-0343）：一串過濾規則，加規則不改 ToolLayer（OCP）.

每條規則回這一輪要藏起來的工具名稱：

- 開發者通道這一輪不能用（ADR-0335）。
- 無痕對話不提供任務清單（ADR-0343）：無痕不留紀錄，也不能蓋掉正事的清單。判斷和 ToolLayer 的
  無痕相同：ctx 或請求任一個是無痕。
- 請審查員看使用者的話只在 Auto、有人在場、對話掛著專案時列（ADR-0357）：其他時候沒有審查員會看。
  專案的資料夾在使用者電腦上時也不列（ADR-0378）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from src.models.safety import CITE_TOOL
from src.services.project_place import PROJECT_ELSEWHERE
from src.tools.builtin.dev_channel_tool import DEV_CHANNEL_TOOL, dev_channel_offered
from src.tools.builtin.schemas import builtin_tools_schema
from src.tools.mission_tools import MISSION_TOOLS_SCHEMA
from src.utils.auth_mode import normalize_auth_mode, request_is_incognito
from src.utils.presence import is_human_present

if TYPE_CHECKING:
    from collections.abc import Callable

MISSION_TOOL: Final = MISSION_TOOLS_SCHEMA["function"]["name"]


def _dev_channel_unavailable(ctx: Any, request: Any) -> frozenset[str]:
    return frozenset() if dev_channel_offered(ctx, request) else frozenset({DEV_CHANNEL_TOOL})


def _task_list_in_incognito(ctx: Any, request: Any) -> frozenset[str]:
    incognito = bool(ctx.get("incognito")) or request_is_incognito(request)
    return frozenset({MISSION_TOOL}) if incognito else frozenset()


def _nobody_to_cite_for(ctx: Any, request: Any) -> frozenset[str]:
    reviewed = (
        normalize_auth_mode(ctx.get("auth_level")) == "Auto"
        and is_human_present(ctx)
        and ctx.get("project_authorized")
        and getattr(request, "project_id", None)
        and not ctx.get(PROJECT_ELSEWHERE)
    )
    return frozenset() if reviewed else frozenset({CITE_TOOL})


_HIDING_RULES: Final[tuple[Callable[[Any, Any], frozenset[str]], ...]] = (
    _dev_channel_unavailable,
    _task_list_in_incognito,
    _nobody_to_cite_for,
)


def offered_builtin_schemas(ctx: Any, request: Any) -> list[dict[str, Any]]:
    """這一輪可以列出的內建工具（之後照舊經政策與角色權限過濾）."""
    hidden = frozenset().union(*(rule(ctx, request) for rule in _HIDING_RULES))
    return [schema for schema in builtin_tools_schema if schema["function"]["name"] not in hidden]

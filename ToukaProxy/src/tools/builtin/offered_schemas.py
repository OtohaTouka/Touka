"""ToolLayer 的內建工具來源（ADR-0340）：一串過濾規則，加規則不改 ToolLayer（OCP）.

每條規則回這一輪要藏起來的工具名稱：

- 開發者通道這一輪不能用（ADR-0335）。
- 無痕對話不提供任務清單（ADR-0340）：無痕不留紀錄，也不能蓋掉正事的清單。判斷和 ToolLayer 的
  無痕相同：ctx 或請求任一個是無痕。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from src.tools.builtin.dev_channel_tool import DEV_CHANNEL_TOOL, dev_channel_offered
from src.tools.builtin.schemas import builtin_tools_schema
from src.tools.mission_tools import MISSION_TOOLS_SCHEMA
from src.utils.auth_mode import request_is_incognito

if TYPE_CHECKING:
    from collections.abc import Callable

MISSION_TOOL: Final = MISSION_TOOLS_SCHEMA["function"]["name"]


def _dev_channel_unavailable(ctx: Any, request: Any) -> frozenset[str]:
    return frozenset() if dev_channel_offered(ctx, request) else frozenset({DEV_CHANNEL_TOOL})


def _task_list_in_incognito(ctx: Any, request: Any) -> frozenset[str]:
    incognito = bool(ctx.get("incognito")) or request_is_incognito(request)
    return frozenset({MISSION_TOOL}) if incognito else frozenset()


_HIDING_RULES: Final[tuple[Callable[[Any, Any], frozenset[str]], ...]] = (
    _dev_channel_unavailable,
    _task_list_in_incognito,
)


def offered_builtin_schemas(ctx: Any, request: Any) -> list[dict[str, Any]]:
    """這一輪可以列出的內建工具（之後照舊經政策與角色權限過濾）."""
    hidden = frozenset().union(*(rule(ctx, request) for rule in _HIDING_RULES))
    return [schema for schema in builtin_tools_schema if schema["function"]["name"] not in hidden]

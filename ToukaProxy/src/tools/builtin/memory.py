"""記憶管家轉發器 (Memory Gateway) 模組.

負責將 Agent 的記憶讀寫請求轉發至實體 `memory_server` 模組.
這是 Touka 記憶主權的一部分，透過此門戶可以存取向量資料庫中的對話歷史與知識片段.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from memory_server.factual import SupersedeTargetError
from memory_server.models.conversation_search import ConversationSearchError
from memory_server.services.event_recorder import notes_done
from memory_server.vector import SemanticSearchUnavailableError
from src.services.continuity_events import events_scope
from src.services.conversation_beside import beside_for
from src.services.conversation_photos import PhotoNotShownError
from src.services.memory_source_resolver import MemorySourceResolver
from src.services.memory_teller import before_save, refuse_secret, who_asks
from src.services.notes_in_view import drop_copies
from src.services.tool_errors import (
    INTERNAL_ERROR,
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    build_tool_error,
)
from src.tools.execution_context import EXECUTION_CONTEXT_KWARG_NAMES
from src.utils.turn_notices import own_notes_notice

if TYPE_CHECKING:
    from memory_server.services.event_recorder import Done

logger = logging.getLogger(__name__)

# 記憶來源的記下與查回（單例；閘道持有，不在 main.py 注入）
_SOURCE_RESOLVER = MemorySourceResolver()
# 可信參數：只由閘道依執行器注入的 kwargs 組成；外面帶進來的同名參數一律剝掉
_TRUSTED_SOURCE_KWARGS = frozenset({"source_context", "source_resolver", "beside", "teller"})
# 會看到或動到筆記的動作：先問替哪一位主人（ADR-0401）；對話、統計、重建索引不看這個
_NOTE_ACTIONS = frozenset({"save", "query", "update", "forget", "random", "manage_dups"})
# 那一段動不了的原因 → 怎麼說、下一步；不把編號念回去，看不到的和沒有的同一句
_WHY_NOT: Final = {
    "not_found": (
        "You have no note with that ID.", "Query again and copy the ID from the result.",
    ),
    "replaced": (
        "Nothing saved: that part was already changed.",
        "Query that ID to see the whole note, then use the ID of its current part.",
    ),
    "put_away": (
        "Nothing saved: that note was put away.",
        "If he wants it back, use update with kind=bring_back. If this is something new, "
        "save it as a new note.",
    ),
}

# --- [依賴管理：SSOT Import] ---
try:
    # 嘗試匯入外部記憶伺服器工具
    from memory_server.tools import memory_tools as external_memory_tools
except ImportError:
    external_memory_tools = None

# ToolExecutor 會注入一批與記憶子系統無關的中繼 kwargs（請求/事件/身分中繼資料）。
# 記憶管家的 save/query/forget 為嚴格方法簽章（不收 **kwargs）→ 轉發前須過濾，否則
# 觸發 TypeError（如 query_memory() got an unexpected keyword argument 'request_id'）。
# 註：記憶動作不需要 resource_proxy（向量/事實庫經 get_resource_proxy() 單例自取）；
# 只有 vault 動作需要，且 vault 走另一條 dispatcher 路徑。
_NON_MEMORY_KWARGS = EXECUTION_CONTEXT_KWARG_NAMES | {"resource_proxy"} | _TRUSTED_SOURCE_KWARGS


async def _trusted(
    action: str, fields: dict[str, Any], kwargs: dict[str, Any]
) -> dict[str, Any] | str:
    """閘道自己蓋上的參數，只由執行器注入的執行資訊組成；字串＝不往下做，直接回給靈魂."""
    if action == "conversations":
        beside = beside_for(kwargs)
        return beside if isinstance(beside, str) else {"beside": beside}
    if action not in _NOTE_ACTIONS:
        return {}
    where = (kwargs.get("identity"), kwargs.get("_ctx"))
    run = {name: kwargs.get(name) for name in ("session_id", "request_id")}
    if fields.get("content") is not None:  # 有新的字要存（save、改、補充、一步取代）
        return await before_save(_SOURCE_RESOLVER, fields, *where, **run)
    if refused := refuse_secret(fields):  # 只改標題、標籤
        return refused
    teller = await who_asks(_SOURCE_RESOLVER, *where, **run)
    if isinstance(teller, str):
        return teller
    trusted: dict[str, Any] = {"teller": teller}
    if fields.get("include_sources"):
        trusted["source_resolver"] = _SOURCE_RESOLVER
    if fields.get("he_asked"):  # 他不在場，就不是他這時候叫的
        trusted["he_asked"] = bool((kwargs.get("_ctx") or {}).get("human_principal_id"))
    return trusted


async def _show(done: list[Done], kwargs: dict[str, Any]) -> None:
    """真的寫成的，一件送一則灰字（ADR-0403）；沒有畫面在收、送不出去都不影響記憶工具."""
    emit, soul = kwargs.get("_emit_event"), kwargs.get("identity")
    if emit is None or soul is None:
        return
    try:
        for one in done:
            await emit(own_notes_notice(soul.agent_id, one))
    except Exception:
        logger.warning("What was noted could not be shown.", exc_info=True)


async def memory_tools(action: str, **kwargs: Any) -> str:
    """記憶管家轉發入口.

    將指定的核心操作 (如 search, save, forget) 轉發至外部實例化的記憶模組.

    Args:
        action (str): 執行動作 (例如：'search', 'save', 'list_tags').
        **kwargs (Any): 動作所需的參數 (例如：'query', 'content', 'tags').

    Returns:
        str: 記憶系統的回傳結果或錯誤訊息.
    """
    if (kwargs.get("_ctx") or {}).get("incognito"):  # 工具本來就不列；這是第二層
        return build_tool_error(
            PERMISSION_DENIED,
            "Memory is unavailable in incognito.",
            reason="incognito",
            action=action,
        )
    if external_memory_tools is None:
        logger.error("❌ MEMORY SYSTEM MISSING: memory_server.tools could not be loaded.")
        return build_tool_error(
            INTERNAL_ERROR,
            "The memory system is not loaded.",
            suggestion="Tell the user the memory system is unavailable; do not retry.",
            action=action,
        )

    try:
        # 過濾掉執行器中繼 kwargs（與 resource_proxy），只轉發 identity ＋ 領域參數。
        clean_kwargs = {k: v for k, v in kwargs.items() if k not in _NON_MEMORY_KWARGS}
        trusted = await _trusted(action, clean_kwargs, kwargs)
        if isinstance(trusted, str):
            return trusted
        clean_kwargs.update(trusted)
        # 無痕、子代理、派工的記憶事件不記（記憶工具本身的行為不變）
        with events_scope(kwargs.get("_ctx")), notes_done() as done:
            try:
                return await external_memory_tools(action=action, **clean_kwargs)
            finally:  # 存成了、後面才出錯的也要說
                await _show(done, kwargs)
    except SupersedeTargetError as exc:
        says, next_step = _WHY_NOT[exc.reason]
        return build_tool_error(
            RESOURCE_NOT_FOUND, says, suggestion=next_step, reason=exc.reason, action=action
        )
    except PhotoNotShownError as exc:
        return build_tool_error(VALIDATION_ERROR, str(exc), reason="photo_not_shown", action=action)
    except ConversationSearchError as exc:
        if exc.reason == RESOURCE_NOT_FOUND:  # 沒有、看不到、改過或刪了都是同一句
            return build_tool_error(
                RESOURCE_NOT_FOUND,
                "None of the messages you can search has that message_ref.",
                suggestion="Search again and copy the message_ref from the new results.",
                action=action,
            )
        return build_tool_error(
            exc.reason,
            "Conversation search could not be completed.",
            action=action,
        )
    except SemanticSearchUnavailableError:  # 語意查詢沒做成（目前只有重複掃描會到這裡）
        return build_tool_error(
            UPSTREAM_ERROR,
            "Semantic search is unavailable, so this action could not finish.",
            suggestion=(
                "Do not treat this as finding nothing (for a duplicate scan: not as no "
                "duplicates); tell the user it failed."
            ),
            action=action,
        )
    except Exception:
        if action != "conversations":
            logger.exception("🔥 Memory Gateway Error")
        return build_tool_error(
            INTERNAL_ERROR,
            "The memory system failed while handling this action.",
            suggestion="Do not treat this as having no memories; tell the user it failed.",
            action=action,
        )
    finally:  # 沒做成的也丟：只是下一輪多重算一次
        if action in {"forget", "manage_dups"} and (soul := kwargs.get("identity")):
            drop_copies(soul)

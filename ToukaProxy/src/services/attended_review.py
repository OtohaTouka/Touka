"""Auto 審查員的新標準什麼時候能用（禁令 64 ③ 的例外）.

人在場、從網頁自己開始的那一輪，在專用空間的專案裡做事時，審查員改成「預設放行、有風險才轉人」，
也看得到更多人說過的話。能不能用只在這裡判斷一次，結果是 ``AttendedContext``；審查員只看有沒有它，
不看工具名稱。每個條件都看伺服器的情境，不看模型的參數；任何一個不成立、或查的時候出錯，就回 None，
用原本的標準審。互審的驗證指令、子代理、群聊、心跳都不經過這裡或過不了條件。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.services.isolation.policy import session_project_root
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.review_grants import GrantDesk
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service
from src.utils.interrupted_turn import CONTINUE_TURN_KEY
from src.utils.isolation_policy import GIT_WRITE_TOOL
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.owner_message import SENT_STATE_KEY, OwnMessage, SentState, latest_usable
from src.utils.presence import TURN_STREAM_ID, attended_turn, presence_lapsed, turn_lapsed

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.services.isolation.project_space import ProjectScope
    from src.utils.user_intent import AttendedIntent

logger = logging.getLogger(__name__)

SUBAGENT_TOOL: Final = "dispatch_subagent"
SUBAGENT_GROUP_TOOL: Final = "dispatch_subagent_group"


@dataclass(frozen=True)
class ActionFacts:
    """要審的動作裡，判斷能不能用新標準要看的部分（模型給的原始參數，還沒驗證）."""

    tool: str
    arguments: dict[str, Any]
    builtin: bool
    terminal: bool


@dataclass(frozen=True)
class AttendedContext:
    """這次審查用新標準：多給審查員看的東西，和「人有沒有又開口」的查詢."""

    intent: AttendedIntent
    project_root: str
    default_model: str | None  # 主代理現在的模型；派子代理寫同名的就是用預設
    # 這一輪進行中人又說了幾次話；None＝那一輪已經結束。審查前後各問一次，不能只記當時的值
    human_inputs: Callable[[], int | None]
    # 這一輪那則現在還算不算他親口說的（專案換了、換了資料夾、正在還原都不算）；讀不到當成不算
    still_owned: Callable[[], Awaitable[bool]]
    # 授權清單與這一輪引用的話（ADR-0357）：問模型前讀、判決定案後寫
    desk: GrantDesk


def own_web_turn(ctx: Any) -> bool:
    """你本人從網頁開始、有人在場的那一輪；群聊、無痕的不算（是不是你的對話見 ``full_intent``）."""
    requester = ctx.get("ui_requester")
    return (
        attended_turn(ctx)
        and ctx.get("ui_authorized") is True
        and isinstance(requester, AgentIdentity)
        and requester.is_human
        and bool(ctx.get("source_message_id"))
        and not ctx.get("incognito")
        and not ctx.get(GROUP_MEMBER_FLAG)
    )


def own_web_turn_present(ctx: Any, now: float) -> bool:
    """``own_web_turn``，而且還沒超過 1 小時沒操作（ADR-0366）."""
    return own_web_turn(ctx) and not presence_lapsed(ctx, now)


def full_intent(ctx: Any) -> AttendedIntent | None:
    """開始這一輪時算好的原意，而且這一輪那則看得到全文；不是你的對話、點擊送出的沒有原意.

    沒有那則、太長或中間有附件標記也不用新標準。按「繼續」開始的一輪一律不用（ADR-0367）：那則是
    伺服器寫的提示，送出紀錄本來就沒有，這裡再擋一次。
    """
    if ctx.get(CONTINUE_TURN_KEY):
        return None
    sent = ctx.get(SENT_STATE_KEY)
    intent = sent.intent if isinstance(sent, SentState) else None
    if intent is None or intent.latest_missing or intent.latest_truncated:
        return None
    return intent


def own_latest(ctx: Any, sent: SentState, text: str) -> OwnMessage:
    """這一輪那則，寫成和較早的話同一種型別."""
    return OwnMessage(
        node_id=ctx["source_message_id"],
        root_node_id=sent.edit_root_node_id,
        seq=sent.seq,
        project_id=sent.project_id,
        scope_token=sent.scope_token,
        text=text,
        has_attachment=sent.has_attachment,
    )


def _default_model(spec: Any, model: str) -> bool:
    """這個子任務用的是主代理現在的模型（省略、空白或同名）；形狀不對一律不算."""
    if not isinstance(spec, dict):
        return False
    chosen = spec.get("sub_model")
    if chosen is None:
        return True
    return isinstance(chosen, str) and chosen.strip() in {"", model}


def _covered_action(facts: ActionFacts, model: str | None) -> bool:
    """終端指令、git 工具，或每一個都用預設模型的子代理."""
    if not facts.builtin:
        return False
    if facts.terminal or facts.tool == GIT_WRITE_TOOL:
        return True
    if model is None:
        return False
    if facts.tool == SUBAGENT_TOOL:
        return _default_model(facts.arguments, model)
    if facts.tool == SUBAGENT_GROUP_TOOL:
        subtasks = facts.arguments.get("subtasks")
        return (
            isinstance(subtasks, list)
            and bool(subtasks)
            and all(_default_model(spec, model) for spec in subtasks)
        )
    return False


async def _turn_project(ctx: Any, session_id: str | None) -> ProjectScope:
    """這一輪的專案在不在專用空間（和執行指令時同一套判斷）."""
    root = await session_project_root(ctx, session_id)
    return structural_scope(root, configured_projects_root())


async def attended_context_for(
    ctx: Any, facts: ActionFacts, session_id: str | None, *, now: float
) -> AttendedContext | None:
    """條件全部成立才回 ``AttendedContext``；其他情況回 None，照原本的標準審.

    這一輪超過 1 小時沒操作（ADR-0366）時不用新標準。
    """
    if turn_lapsed(ctx, now) or not _covered_action(facts, _turn_model(ctx)):
        return None
    return await attended_turn_context(ctx, session_id)


def _turn_model(ctx: Any) -> str | None:
    named = ctx.get("model")
    return (named.strip() or None) if isinstance(named, str) else None


async def attended_turn_context(ctx: Any, session_id: str | None) -> AttendedContext | None:
    """不看動作，只看這一輪能不能用新標準；請審查員看較早的話（``owner_citation``）也用這個."""
    intent = full_intent(ctx)
    if intent is None or not own_web_turn(ctx):
        return None
    try:
        scope = await _turn_project(ctx, session_id)
    except Exception:
        logger.warning("Project lookup for the attended review failed", exc_info=True)
        return None
    # refused 也算 dedicated，所以只認 ok
    if scope.kind != "ok" or scope.path is None:
        return None
    sent, requester_id = ctx.get(SENT_STATE_KEY), ctx["ui_requester"].agent_id

    async def still_owned() -> bool:
        try:
            return latest_usable(
                sent, requester_id, await session_service.project_scope_now(session_id)
            )
        except Exception:
            logger.warning("Sent-message scope could not be read", exc_info=True)
            return False

    if session_id is None or intent.latest is None or not await still_owned():
        return None
    latest = own_latest(ctx, sent, intent.latest)
    stream_id = ctx.get(TURN_STREAM_ID)

    def human_inputs() -> int | None:
        return stream_buffer_service.human_inputs(session_id, stream_id)

    citations = stream_buffer_service.citations(session_id, stream_id)
    if human_inputs() != 0 or citations is None:
        return None
    # 引用複製一份：送審當下有幾則就是幾則，之後才引用的給下一個動作
    desk = GrantDesk(session_id, requester_id, latest, tuple(citations.cited))
    return AttendedContext(
        intent, str(scope.path), _turn_model(ctx), human_inputs, still_owned, desk
    )

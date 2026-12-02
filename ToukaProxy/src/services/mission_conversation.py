"""任務清單用哪段對話（ADR-0340）：一處決定，工具、每輪注入、現在時間區塊、互審共用.

對話編號是用戶端帶來的（網頁新對話是 ``session-<毫秒>``，猜得到），所以自己核對、不沿用
SoulLayer 的 ``session_bound``（排程叫醒不經它，自訂模型的對話也不設）：

- 對話要存在（只查綁定的嚴格查詢；出錯不當成不存在）、綁的代理人（正規化後）是看板擁有者、
  呼叫者能驅動它（和 SoulLayer 同一個 ``can_drive_soul``）。
- 發請求的人要能用這段對話（ADR-0340 PR 3）：網頁與排程叫醒的呼叫者已換成靈魂，「能驅動」恆真。
  網頁請求者照讀取入口的 ``can_access_session``；沒有網頁請求者、但有人類 principal（IDE、直接打
  API）時要是那段對話的擁有者；排程叫醒、內部呼叫沒有人類，對話由伺服器選，照舊。
- 唯一的放寬：持久模式的網頁回合、執行的靈魂就是看板擁有者時，當成綁在它身上。換靈魂後的第一輪，
  對話要等 dispatcher 准入時才改綁；准入失敗這一輪就不會開始，工具也不會跑。
- 對不上回 ``None``，落到不屬於任何對話的那張，免得把清單塞進別人的對話。
- 查詢出錯丟 ``ConversationLookupError``，不當成對不上（DEV-B 修正）：落到 ``""`` 再寫入會改到
  別張還回成功。寫入的工具一律拒絕；只讀的路徑（每輪注入、現在時間區塊）當成沒有清單。

結果記在 ctx（鍵含看板擁有者、對話與請求），同一次請求只查一次。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from memory_server.services.mission_manager import is_valid_conversation_key

from src.models.identity import AgentIdentity
from src.services.agent_service import agent_service
from src.services.authorization_gateway import can_access_session, can_drive_soul
from src.utils.async_db import SessionPersistenceError, session_service

if TYPE_CHECKING:
    from src.utils.async_db import SessionBinding

logger = logging.getLogger(__name__)

CACHE_KEY: Final = "mission_conversation_cache"
# 每輪注入時查不到這段對話綁給誰：告訴模型這一輪沒讀到，免得它以為沒有清單而整張換新（ADR-0340）
BOARD_NOT_READ_NOTE: Final = (
    "The task list of this conversation could not be read this turn. It may still exist: "
    "do not start a new one; check it with get_board later."
)


class ConversationLookupError(Exception):
    """查不到這段對話綁給誰（資料庫出錯）；訊息固定、給模型看."""

    MESSAGE: Final = (
        "The conversation of this task list could not be checked, so nothing was read or saved."
    )

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


def _switching_turn(ctx: Any, owner: AgentIdentity) -> bool:
    """持久模式的網頁回合、執行的靈魂就是看板擁有者（換靈魂後第一輪的放寬條件）.

    ``ui_persistent_turn`` 只在聊天端點核對過持久模式之後設；子代理的 ctx 從父 ctx 複製，派工時
    會重設 ``ui_authorized``，這裡再多擋一次。
    """
    return (
        ctx.get("ui_authorized") is True
        and ctx.get("ui_persistent_turn") is True
        and ctx.get("is_toukasoul") is True
        and ctx.get("subagent_run") is not True
        and ctx.get("agent_id") == owner.agent_id
    )


def _bound_to_owner(bound: str | None, owner: AgentIdentity) -> bool:
    if not bound:
        return False
    passport = agent_service.identify_agent(bound)
    return (passport["agent_id"] if passport else bound) == owner.agent_id


def _requester_may_use(ctx: Any, binding: SessionBinding) -> bool:
    """發這個請求的人能用這段對話.

    網頁請求者照 ``can_access_session``（對話沒有擁有者時也一樣跑）；只有人類 principal 時要是
    對話擁有者本人，對話沒有擁有者（舊資料）就照舊只看綁定。
    """
    requester = ctx.get("ui_requester")
    if isinstance(requester, AgentIdentity):
        return can_access_session(requester, binding.agent_id, binding.owner_user_id)
    principal = ctx.get("human_principal_id")
    return not (principal and binding.owner_user_id) or principal == binding.owner_user_id


async def _checked_conversation(ctx: Any, owner: AgentIdentity, session_id: Any) -> str | None:
    if not isinstance(session_id, str) or not session_id:
        return None
    if not is_valid_conversation_key(session_id):
        logger.info("Task list: session id not usable as a key; using the shared list")
        return None
    try:
        binding = await session_service.session_binding(session_id)
    except SessionPersistenceError as exc:
        logger.warning("Task list: session lookup failed")
        raise ConversationLookupError from exc
    caller = ctx.get("identity")
    if (
        binding is None
        or not isinstance(caller, AgentIdentity)
        or not can_drive_soul(caller, owner)
        or not _requester_may_use(ctx, binding)
        or not (_bound_to_owner(binding.agent_id, owner) or _switching_turn(ctx, owner))
    ):
        logger.info("Task list of %s: session does not match; shared list used", owner.agent_id)
        return None
    return session_id


async def board_conversation(ctx: Any, owner: Any) -> str | None:
    """這一輪 ``owner`` 的任務清單用哪段對話；``None`` 是不屬於任何對話的那張.

    查詢出錯丟 ``ConversationLookupError``（不記進快取，下次重查）。
    """
    if ctx is None or not isinstance(owner, AgentIdentity):
        return None
    session_id = ctx.get("session_id")
    key = (owner.agent_id, session_id, ctx.get("request_id"))
    cached = ctx.get(CACHE_KEY)
    if isinstance(cached, tuple) and cached[0] == key:
        return cached[1]
    conversation = await _checked_conversation(ctx, owner, session_id)
    ctx[CACHE_KEY] = (key, conversation)
    return conversation

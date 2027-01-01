"""靈魂用自己的筆記之前：替哪一位主人、看得到哪幾段；存的時候再看該不該記、是不是他說的（ADR-0401）.

只由記憶閘道叫。結果是可信參數，模型帶的同名參數已經先剝掉。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.teller import Teller
from memory_server.services.notes import threads
from memory_server.tools import get_manager

from src.services.auth_service import AuthService
from src.services.human_voice import said_this_turn
from src.services.recall_talks import Viewer, may_bring_up
from src.services.running_commands import RUNS_FOR_KEY
from src.services.tool_errors import PERMISSION_DENIED, VALIDATION_ERROR, build_tool_error
from src.utils.agent_spellings import owns
from src.utils.his_words import his_words, said_by_him
from src.utils.own_words import own_words
from src.utils.presence import TURN_STREAM_ID
from src.utils.secrets import looks_private
from src.utils.user_intent import said_in

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.identity import AgentIdentity
    from src.services.memory_source_resolver import Captured, MemorySourceResolver

_SECRET: Final = build_tool_error(
    VALIDATION_ERROR,
    "Not saved: this looks like a password, key, card number or ID number.",
    suggestion=(
        "Say you do not keep these. You may note where it is kept instead, without the value."
    ),
    reason="looks_like_secret",
)
_NOT_HIS: Final = (
    "他最近打的字裡對不到這句，所以記成「分不清是誰說的」；"
    "真的是他說的，就用 update 的 changed 換成他的說法。"
)


def refuse_secret(fields: Mapping[str, Any]) -> str | None:
    """要寫進去的字（本文、標題、標籤、心情）像密碼、金鑰、卡號就不存；沒有就回 None."""
    # 標題和本文接起來看：「網站密碼」和那串值拆開，分開看都不像
    written = ["：".join(filter(None, (fields.get("title"), fields.get("content"))))]
    written += [*(fields.get("tags") or ()), *(fields.get("emotions") or ())]
    return _SECRET if any(looks_private(one) for one in written if one) else None


async def before_save(
    resolver: MemorySourceResolver,
    fields: Mapping[str, Any],
    identity: AgentIdentity,
    ctx: Any,
    *,
    session_id: str | None,
    request_id: str | None,
) -> dict[str, Any] | str:
    """要蓋進參數的來源、哪一位主人、怎麼知道的；字串＝沒存成，直接回給靈魂."""
    ctx = ctx or {}
    if refused := refuse_secret(fields):
        return refused
    captured = await resolver.capture(
        identity, ctx, session_id=session_id, request_id=request_id
    )
    teller = await _who_told(identity, ctx, captured)
    if isinstance(teller, str):
        return teller
    trusted: dict[str, Any] = {"teller": teller}
    if captured.source is not None:
        trusted["source_context"] = captured.source
    # 好幾位主人、沒有人在場、對話又沒有主人：看不出前面的字是誰打的
    whose = ctx.get("human_principal_id") or captured.owner or not teller.shared
    if fields.get("origin") == "he_said" and not (
        whose and said_by_him(fields.get("content") or "", _his(ctx, captured, session_id))
    ):
        trusted |= {"origin": "unsure", "teller": replace(teller, note=_NOT_HIS)}
    return trusted


async def who_asks(
    resolver: MemorySourceResolver, identity: AgentIdentity, ctx: Any, **run: str | None
) -> Teller | str:
    """不存新的字的時候（找、忘、放回）：替誰、看得到哪幾段；字串＝現在不能用，直接回給靈魂."""
    captured = await resolver.capture(identity, ctx, **run)
    return await _who_told(identity, ctx or {}, captured)


async def teller_in_view(
    identity: AgentIdentity, ctx: Any, session_id: str | None, owner: str | None
) -> Teller | None:
    """放在靈魂眼前的是哪一位的（還沒補上以前的舊筆記）；分不出來、不是他的對話回 None（ADR-0402）.

    共用的靈魂在一段沒有主人的對話裡也不放：別位主人打得開同一段。哪一段由呼叫端給，自己醒來的
    第一個脈衝，``ctx`` 裡還沒有。
    """
    who = await _which_owner(identity, ctx, owner)
    if isinstance(who, str) or (who.shared and session_id and not owner):
        return None
    return who


async def with_his_old_notes(identity: AgentIdentity, who: Teller) -> Teller:
    """共用的靈魂：補上更新以前記的、沒寫是誰說的裡面，哪幾段是他的."""
    if not who.shared:
        return who
    return replace(who, unlabelled=await _his_unlabelled(identity, who.person))


async def _who_told(identity: AgentIdentity, ctx: Any, captured: Captured) -> Teller | str:
    """這一次是哪一位主人，看得到哪幾段."""
    who = await _which_owner(identity, ctx, captured.owner or ctx.get("session_owner"))
    return who if isinstance(who, str) else await with_his_old_notes(identity, who)


async def _which_owner(identity: AgentIdentity, ctx: Any, talk: str | None) -> Teller | str:
    """這一次是哪一位主人；``talk`` 是對話的主人。分不出來就先不能用（記了、講了，都可能給錯人）."""
    users = await asyncio.to_thread(AuthService().get_all_users)  # 讀不到就往外丟：等於沒存
    owners = {one.id: one.is_active for one in users if owns(one.owned_agents, identity.agent_id)}
    here = ctx.get("human_principal_id") or ctx.get(RUNS_FOR_KEY)
    if here and talk and here != talk:
        return build_tool_error(
            PERMISSION_DENIED,
            "Your notes are closed here: this conversation belongs to someone other than "
            "the person you are here for.",
            suggestion="Say that you cannot look up or take notes here.",
            reason="someone_elses_conversation",
        )
    person = here or talk or (next(iter(owners)) if len(owners) == 1 else None)
    if not here and not owners.get(person):  # 沒有人在場：要是啟用中的主人
        if owners:
            return build_tool_error(
                PERMISSION_DENIED,
                "Your notes are closed here: it is unclear which of your owners this run is for.",
                suggestion="Tell them next time you talk, or do it then.",
                reason="unknown_person",
            )
        person = None  # 沒有主人的（診斷、測試）照存
    return Teller(person, shared=bool(owners.keys() - {person}))


async def _his_unlabelled(identity: AgentIdentity, person: str | None) -> frozenset[str]:
    """更新以前記的沒寫是誰說的：照自動想起的規則看來源，一條的每一段都要過才算他的."""
    store = get_manager().get_factual_store()  # 只讀，不排記憶工作者的隊
    rows = await asyncio.to_thread(store.query_facts, identity, include_archived=True)
    old = {
        note.parts[0]["id"]: [part for part in note.parts if not part.get("told_by")]
        for note in threads(rows)
    }
    told = {key: [part.get("sources") for part in parts] for key, parts in old.items() if parts}
    his = await may_bring_up(Viewer(identity, person or "", shared=True), told)
    return frozenset(part["id"] for key in his for part in old[key])


def _his(ctx: Any, captured: Captured, session_id: str | None) -> list[str]:
    """他親手打的：存下的最近幾則（沒有存下的對話時看這一輪的），加上這一輪插的話."""
    said, _ = said_this_turn(session_id, ctx.get(TURN_STREAM_ID))
    typed = [own_words(said_in({"role": "user", "content": one})) for one in said]
    message_id = ctx.get("source_message_id")
    if message_id:  # 該有卻讀不到時不拿請求裡的字代替：分不出是不是按鈕送的
        return typed + his_words(captured.nodes, message_id)
    return typed + [own_words(one) for one in ctx.get("said_just_now") or ()]

"""靈魂存自己的筆記之前：該不該記、是哪一位主人、是不是他說的（ADR-0401）.

只由記憶閘道叫。結果是可信參數，模型帶的同名參數已經先剝掉。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.teller import Teller

from src.services.auth_service import AuthService
from src.services.human_voice import said_this_turn
from src.services.running_commands import RUNS_FOR_KEY
from src.services.tool_errors import PERMISSION_DENIED, VALIDATION_ERROR, build_tool_error
from src.utils.his_words import his_words, said_by_him
from src.utils.own_words import own_words
from src.utils.presence import TURN_STREAM_ID
from src.utils.secrets import looks_private
from src.utils.user_intent import said_in

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.identity import AgentIdentity
    from src.services.memory_source_resolver import Captured, MemorySourceResolver

_NOT_HIS: Final = (
    "他最近打的字裡對不到這句，所以記成「分不清是誰說的」；"
    "真的是他說的，就用 manage_dups 的 supersede 換成他的說法。"
)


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
    content = fields.get("content") or ""
    written = (content, *(fields.get("tags") or ()), *(fields.get("emotions") or ()))
    if any(looks_private(one) for one in written):
        return build_tool_error(
            VALIDATION_ERROR,
            "Not saved: this looks like a password, key, card number or ID number.",
            suggestion=(
                "Say you do not keep these. You may note where it is kept instead, "
                "without the value."
            ),
            reason="looks_like_secret",
        )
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
        whose and said_by_him(content, _his(ctx, captured, session_id))
    ):
        trusted |= {"origin": "unsure", "teller": replace(teller, note=_NOT_HIS)}
    return trusted


async def _who_told(identity: AgentIdentity, ctx: Any, captured: Captured) -> Teller | str:
    """這一次是哪一位主人；分不出來的先不記（記了，之後給誰看都可能不對）."""
    users = await asyncio.to_thread(AuthService().get_all_users)  # 讀不到就往外丟：等於沒存
    owners = {one.id: one.is_active for one in users if identity.agent_id in one.owned_agents}
    here = ctx.get("human_principal_id") or ctx.get(RUNS_FOR_KEY)
    talk = captured.owner or ctx.get("session_owner")
    if here and talk and here != talk:
        return build_tool_error(
            PERMISSION_DENIED,
            "Not saved: this conversation belongs to someone else.",
            suggestion="Say that you cannot take notes here.",
            reason="someone_elses_conversation",
        )
    person = here or talk or (next(iter(owners)) if len(owners) == 1 else None)
    if not here and not owners.get(person):  # 沒有人在場：要是啟用中的主人
        if owners:
            return build_tool_error(
                PERMISSION_DENIED,
                "Not saved: it is unclear which of your owners this run is for.",
                suggestion="Tell them next time you talk, or save it then.",
                reason="unknown_person",
            )
        person = None  # 沒有主人的（診斷、測試）照存
    return Teller(person, shared=bool(owners.keys() - {person}))


def _his(ctx: Any, captured: Captured, session_id: str | None) -> list[str]:
    """他親手打的：存下的最近幾則（沒有存下的對話時看這一輪的），加上這一輪插的話."""
    said, _ = said_this_turn(session_id, ctx.get(TURN_STREAM_ID))
    typed = [own_words(said_in({"role": "user", "content": one})) for one in said]
    message_id = ctx.get("source_message_id")
    if message_id:  # 該有卻讀不到時不拿請求裡的字代替：分不出是不是按鈕送的
        return typed + his_words(captured.nodes, message_id)
    return typed + [own_words(one) for one in ctx.get("said_just_now") or ()]

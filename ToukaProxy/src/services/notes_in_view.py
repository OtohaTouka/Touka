"""靈魂記下的事整理成兩份短檔，放在它眼前（ADR-0402）.

兩份排在前情後面、會變的東西前面，改一個字後面的快取就要重算。所以每一輪都讀、都組，但只有這時候
換：快取反正要重算（過期、前情變了），或眼前印著的已經不對（收起來、別段對話改了、別段對話有新的
要緊事）。誰看得到問 ``memory_teller``。出任何錯都照常回答，並讓靈魂知道這一輪看不到。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from memory_server.services.front import InView, read_in_view
from memory_server.tools import get_manager
from memory_server.utils.historical_data import (
    neutralize_historical_tags,
    neutralize_tags,
    wrap_historical_data,
)

from src.services import destructive_ops
from src.services.memory_teller import teller_in_view, with_his_old_notes
from src.services.prompt_blocks import ALL_BLOCK_TAGS, OWN_NOTES, wrap_block
from src.services.recall_service import until
from src.services.sliding_window_config import notes_in_view
from src.services.soul_service import append_system_block
from src.utils.model_text import blank_control_chars
from src.utils.session_scope import is_sns_channel
from src.utils.time_utils import get_current_epoch_ms, get_monotonic_ms

if TYPE_CHECKING:
    from memory_server.models.teller import Teller

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

OPENING_FAILED: Final = (
    "你記下的事這一輪打不開。別說他沒說過，也別說你沒記過；先用 query 找找看，或問他。"
)
CLOSED: Final = "這裡看不到你的筆記，被問到就這樣說。"
WAIT_MS: Final = 1_000  # 從問是誰到組好，最多讓他等這麼久
MOST_COPIES: Final = 20
CLAUDE_KEEPS_MS: Final = 300_000  # 廠商的快取留多久
OTHERS_KEEP_MS: Final = 1_800_000
ONE_DAY_MS: Final = 86_400_000  # 一直熱著也換一次：別段對話的小事不會永遠進不來
_NOTHING: Final = InView("", "", frozenset(), frozenset(), {})
_GONE: Final = object()
_LOGGED: Final = re.compile(rf'<{OWN_NOTES}>((?:[^"\\]|\\.)*?)</{OWN_NOTES}>')  # 不跨過一段字串


@dataclass
class _Copy:
    """一段對話眼前的那一份."""

    view: InView
    block: str  # 送出去的整段，一字不動；一件都沒有時是空的
    beside: object  # 那時的前情是哪幾段
    good_until: float
    warm_until: float = 0  # 叫完模型才往後推

    def still_good(self, new: InView, beside: object, session_id: str | None) -> bool:
        """印著的都還對、也沒有少了別段對話的要緊事；這段對話裡說的還在眼前，不為它重算."""

        def fine(part_id: str) -> bool:
            counts, talk = new.parts.get(part_id, (False, _GONE))
            return counts or talk == session_id

        return (
            get_monotonic_ms() < min(self.warm_until, self.good_until)
            and beside == self.beside
            and all(map(fine, self.view.shown))
            and all(new.parts[one][1] == session_id for one in new.top - self.view.shown)
        )


_copies: OrderedDict[tuple[Any, ...], _Copy] = OrderedDict()  # 最近用的排最後；不寫檔
_forgotten: Counter[str] = Counter()  # 每個靈魂忘掉過幾次


async def put_in_view(
    request: Any, identity: AgentIdentity, ctx: Any, *, mode: str, owner: str | None,
    session_id: str | None, beside: object, keep: bool,
) -> None:
    """接在前情後面；開關關著、子代理什麼都不加，外人看得到的地方只說這裡看不到.

    ``keep``：請求帶著這段對話的歷史，才可以用上次那一份；沒帶的每次都用新的。
    """
    ctx["notes_in_view"], ctx["notes_copy"] = False, None
    room = 0 if ctx.get("subagent_run") else notes_in_view()
    if not room:
        return
    nobody = mode == "chat" and not ctx.get("human_principal_id")  # 下面這幾種不問是誰
    closed = mode == "group" or ctx.get("sns_source") or nobody or is_sns_channel(session_id or "")
    began, kept = get_monotonic_ms(), None
    try:
        who = None if closed else await until(
            began + WAIT_MS, teller_in_view(identity, ctx, session_id, owner))
        if who is None:
            append_system_block(request, wrap_block(OWN_NOTES, CLOSED))
            return
        soul, run = identity.agent_id.casefold(), destructive_ops.generation(identity)
        key = (soul, run, _forgotten[soul], session_id, who.person)
        kept = _copies.get(key) if keep else None
        new = await until(began + WAIT_MS, _read(identity, who, room)) or _NOTHING
        if not (kept and kept.still_good(new, beside, session_id)):
            kept = _Copy(new, _block(new), beside, began + ONE_DAY_MS)
        if keep and run is not None:
            _copies[key] = kept
            _copies.move_to_end(key)
            if len(_copies) > MOST_COPIES:
                _copies.popitem(last=False)
    except Exception as exc:
        spent = get_monotonic_ms() - began
        logger.warning("Own notes not opened after %.0f ms: %s", spent, type(exc).__name__)
        if not (kept and kept.block):
            append_system_block(request, wrap_block(OWN_NOTES, OPENING_FAILED))
            return
    if kept.block:
        append_system_block(request, kept.block)
    ctx["notes_in_view"], ctx["notes_copy"] = bool(kept.block), kept


async def _read(identity: AgentIdentity, who: Teller, room: int) -> InView | None:
    """只讀，不排記憶工作者的隊：剛重開時那條隊可能要等幾十秒."""
    who = await with_his_old_notes(identity, who)
    store, now_ms = get_manager().get_factual_store(), get_current_epoch_ms()
    return await asyncio.to_thread(read_in_view, store, identity, who, now_ms=now_ms, room=room)


def _block(view: InView) -> str:
    """他親口說的稱呼與相處在界線外面，其他都是以前記的資料."""
    if view is _NOTHING:
        return ""
    manner, rest = (blank_control_chars(one).rstrip("\n") for one in (view.manner, view.rest))
    manner = neutralize_tags(neutralize_historical_tags(manner), ALL_BLOCK_TAGS)
    rest = wrap_historical_data(OWN_NOTES, rest, extra_tags=ALL_BLOCK_TAGS)
    return wrap_block(OWN_NOTES, f"{manner}\n\n{rest}")


def model_was_called(ctx: Any, provider: str | None) -> None:
    """這一輪剛叫過模型：帶著的那一份又熱了；子代理的 ctx 是複製來的，不算."""
    kept = ctx.get("notes_copy")
    if kept is not None and not ctx.get("subagent_run"):
        keeps = CLAUDE_KEEPS_MS if provider == "Anthropic" else OTHERS_KEEP_MS
        kept.warm_until = get_monotonic_ms() + keeps


def drop_copies(identity: AgentIdentity) -> None:
    """忘掉一件成功之後：這個靈魂留著的都不能再拿出來，正在組的那幾輪等一下存進去的也是."""
    soul = identity.agent_id.casefold()
    _forgotten[soul] += 1
    for key in [one for one in _copies if one[0] == soul]:  # 忘掉的字也不留在記憶體裡
        del _copies[key]


def without_notes(line: str) -> str:
    """紀錄檔的一行：眼前的筆記只留有幾個字."""

    def size(found: re.Match[str]) -> str:
        return f"［{len(json.loads(f'"{found[1]}"'))} 字，紀錄裡不放內容］"

    return _LOGGED.sub(size, line)

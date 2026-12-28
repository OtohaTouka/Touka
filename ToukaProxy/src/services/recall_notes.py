"""自動想起：靈魂自己記下的事（ADR-0385）.

照舊話同一套挑選規則、當成他親口說的那樣看重（限制、怕、答應過的先放），但拿這個靈魂的記憶自己算
少見度：記憶是整理過的短句，和對話混在一起算，常提到的東西永遠過不了線。只讀事實庫這個正本，
不碰向量庫、不載入模型，也不排記憶工作者的隊（ADR-0288 本來就沒有包住只讀事實庫的）。
能不能放給他看，由 ``recall_talks.may_bring_up`` 對回「哪段對話、誰說了話之後記的」；靈魂改寫過的連
舊的每一版一起對：新的那一版只記這一次的來源，只看它，別人告訴它的事改寫一次就變成他的了。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from memory_server.tools import get_manager

from src.services.recall_talks import may_bring_up
from src.utils import recall_select

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.identity import AgentIdentity
    from src.services.recall_talks import Viewer

MOST: Final = 2  # 一次最多幾件
VERSIONS: Final = 1000  # 改寫過的往前看幾版；更多的當成分不出是誰的


class Note(NamedTuple):
    """要放的一件."""

    text: str
    made: int  # 記下的時間，毫秒；不明是 0
    at: int  # 從第幾個字開始對到


def _matching(
    soul: AgentIdentity, ask: recall_select.Ask
) -> tuple[recall_select.Weights | None, dict[str, dict[str, Any]]]:
    """有對到字的記憶：（每個詞的少見度, 編號 → 記憶）；封存的、有安全標記的不算."""
    facts = get_manager().get_factual_store().query_facts(soul, exclude_flagged=True)
    asked, found, seen = {word for _, word in ask.words}, {}, Counter[str]()
    for fact in facts:
        have = asked & {*recall_select.tokens(fact["content"], by_him=False).split()}
        seen.update(have)
        if have:
            found[fact["id"]] = fact
    return recall_select.weigh(ask, seen, len(facts)), found


def _told_before(soul: AgentIdentity, keys: list[str]) -> dict[str, list[Any]]:
    """編號 → 被它取代的每一版的來源."""
    store, told = get_manager().get_factual_store(), {}
    for key in keys:
        versions = store.superseded_history(soul, key, VERSIONS)
        told[key] = [one["sources"] for one in versions] + [None] * (len(versions) == VERSIONS)
    return told


async def notes_about(
    viewer: Viewer, ask: recall_select.Ask, shown: Callable[[str], bool]
) -> list[Note]:
    """和他這句有關、可以放到他面前的幾件；``shown``：這段文字已經在這次要送的內容裡."""
    weights, facts = await asyncio.to_thread(_matching, viewer.soul, ask)
    if weights is None:
        return []
    # 記憶庫還是舊版的沒有 sources 這一欄，分不出是誰的：在這裡丟例外，整塊不放
    allowed = await may_bring_up(viewer, {key: [one["sources"]] for key, one in facts.items()})
    pool = [
        recall_select.Piece(("", key), int(one["created_at"] or 0) * 1000, True, one["content"])
        for key, one in facts.items() if key in allowed
    ]
    hits = (await asyncio.to_thread(recall_select.choose, ask, weights, pool, shown)).hits
    # 只查挑中的這幾件：每一件都查，記憶多的時候來不及
    told = await asyncio.to_thread(_told_before, viewer.soul, [hit.piece.key[1] for hit in hits])
    allowed = await may_bring_up(viewer, told)
    hits = [hit for hit in hits if hit.piece.key[1] in allowed]
    return [Note(hit.piece.text, hit.piece.order, hit.at) for hit in hits[:MOST]]

"""靈魂自己的筆記：同一件事的每一段怎麼組成一條（ADR-0401）.

純函式，記憶與 Proxy 共用。哪幾段能給誰看先由 ``Teller.may_see`` 篩過，再拿來組。以前忘掉的（還
不能放回來的時候）不是頭、也沒有別段接得到它，所以永遠不會出現。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Final

from memory_server.factual import FactStatus

HIDDEN_SAYS: Final = {
    FactStatus.HIDDEN_BY_HIM.value: "他叫你收的",
    FactStatus.HIDDEN_BY_SOUL.value: "你收的",
}


@dataclass(frozen=True)
class Note:
    """同一件事的每一段，舊到新."""

    parts: tuple[dict[str, Any], ...]

    @property
    def current(self) -> list[dict[str, Any]]:
        """還算數的；空的＝整條收起來了."""
        return [part for part in self.parts if not part["archived"]]

    @property
    def put_away(self) -> list[dict[str, Any]]:
        """收起來的頭：放回整條時要一起放的（單獨收起來的舊段不算）."""
        return [part for part in self.parts if _is_hidden(part) and not part.get("superseded_by")]


def _is_hidden(part: dict[str, Any]) -> bool:
    return part.get("status") in HIDDEN_SAYS  # 記憶庫不是目前版本時沒有這一欄


def threads(rows: list[dict[str, Any]]) -> list[Note]:
    """組成一條一條；``rows`` 要新到舊，回的也是（收起來的也在裡面，由呼叫端決定怎麼說）.

    頭是沒被取代、還算數或收起來的，``thread_id`` 一樣的頭算同一條；再從每個頭沿
    ``superseded_by`` 往回接。收起來的舊段只接它自己：更早的跟著看不到，放回它才又接得到。
    """
    order = {row["id"]: at for at, row in enumerate(rows)}
    replaced_by: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    heads: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("superseded_by"):
            if _is_hidden(row) or row.get("status") == FactStatus.SUPERSEDED:
                replaced_by[row["superseded_by"]].append(row)
        elif not row["archived"] or _is_hidden(row):
            heads[row.get("thread_id") or row["id"]].append(row)
    for parts in heads.values():
        for part in parts:  # 邊走邊接：接進來的也要往回看
            if not (_is_hidden(part) and part.get("superseded_by")):
                parts += replaced_by[part["id"]]
        parts.sort(key=lambda part: order[part["id"]], reverse=True)
    return [Note(tuple(parts)) for parts in heads.values()]

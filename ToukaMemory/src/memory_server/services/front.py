"""把靈魂記下的事組成兩份短檔，放在它眼前：``USER.md`` 關於這位主人、``MEMORY.md`` 它的筆記.

誰看得到只問 ``read_notes`` 那一道門；讀不到、不是目前版本都往外丟，不能說成一件都沒有。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from memory_server.factual import FactsSchemaNotReadyError, FactsSchemaStatus
from memory_server.services.notes import read_notes

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

    from memory_server.factual import FactualStore
    from memory_server.models.teller import Teller
    from memory_server.services.notes import Note


@dataclass(frozen=True)
class InView:
    """組好的兩份檔：``manner`` 靈魂照著做，``rest`` 是以前記的資料."""

    manner: str  # 從「# USER.md」到他說的「稱呼與相處」最後一行
    rest: str  # 後面全部
    shown: frozenset[str]  # 每一條、還算數的每一段的 id
    top: frozenset[str]  # manner、always 的，最新那一段
    # 看得到的每一段 → (還算數, 那一條最新那段在哪段對話說的)
    parts: dict[str, tuple[bool, str | None]]


def compose(notes: list[Note], *, shared: bool, now_ms: int, room: int) -> InView:
    """純函式，不讀時鐘、不讀檔；同樣的筆記、同一天，組出來一字不差."""
    del notes, shared, now_ms, room  # 還沒排：先回固定的字，接的人照這個樣子接
    empty: frozenset[str] = frozenset()
    return InView("# USER.md：關於這位主人\n", "# MEMORY.md：你的筆記\n", empty, empty, {})


def read_in_view(
    factual: FactualStore, identity: AgentIdentity, teller: Teller, *, now_ms: int, room: int
) -> InView | None:
    """讀出來再組；他看得到的一件都沒有（連收起來的也沒有）回 None.

    不是目前版本、讀不到、或是備份旁邊的全新空庫，丟 ``FactsSchemaNotReadyError``。
    """
    notes = read_notes(factual, identity, teller)  # 先讀：讀得到了，「讀不到過」才會清掉
    status = factual.current_schema_status()
    if not notes and factual.new_store_beside_backups and not factual.count_agent_facts(identity):
        status = FactsSchemaStatus.UNREADABLE  # 以前記的還在備份裡，不是從來沒記過
    if status is not FactsSchemaStatus.CURRENT:
        raise FactsSchemaNotReadyError(status)
    return compose(notes, shared=teller.shared, now_ms=now_ms, room=room) if notes else None

"""測試直接在事實庫改一段、收起來一段（產品要經 ``services/lifecycle.py``）；不經記憶庫組一條."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

from memory_server.factual import FactStatus, PartKind
from memory_server.services.notes import Note
from memory_server.utils.legacy_time import taipei_day_start

if TYPE_CHECKING:
    from memory_server.factual import FactualStore
    from src.models.identity import AgentIdentity


def change_note(
    store: FactualStore, identity: AgentIdentity, fact_id: str, content: str, **more: Any
) -> str:
    """改成 ``content``：舊的那段標成被取代；回新的那段的 ID."""
    [old] = [fact for fact in store.query_facts(identity) if fact["id"] == fact_id]
    thread = old["thread_id"] or fact_id
    changed = PartKind.CHANGED
    return store.add_part(identity, fact_id, content, kind=changed, thread=thread, **more)["id"]


def put_away(store: FactualStore, identity: AgentIdentity, fact_id: str) -> None:
    """收起來（靈魂自己收的）."""
    store.mark_parts(identity, [fact_id], archived=True, status=FactStatus.HIDDEN_BY_SOUL)


_NUMBER = itertools.count()
_HOUR = 3_600


def part(day: str | int, content: str, **more: Any) -> dict[str, Any]:
    """記憶庫讀出來的一段；``day`` 是台北的日期（算晚上八點）或秒，沒寫的是他說的、3 分."""
    at = day if isinstance(day, int) else taipei_day_start(day) + 20 * _HOUR
    plain = {
        "id": f"fact_{next(_NUMBER):012x}", "content": content, "tags": [], "importance": "3",
        "emotions": None, "created_at": at, "updated_at": at, "archived": False,
        "sources": [{"session_id": "talk", "captured_at": at}], "status": None,
        "superseded_by": None, "safety_flags": [], "thread_id": None, "part_kind": None,
        "told_by": "him", "origin": "he_said", "title": None, "lasting": None,
    }  # fmt: skip
    assert more.keys() <= plain.keys(), more
    return plain | more


def one(day: str | int, content: str, **more: Any) -> Note:
    """只有一段的一條."""
    return Note((part(day, content, **more),))

"""測試直接在事實庫改一段筆記、收起來一段（產品要經 ``services/lifecycle.py``）."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from memory_server.factual import FactStatus, PartKind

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

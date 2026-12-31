"""Public memory arguments: what the soul is told, and what is still accepted (ADR-0401)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import create_autospec

import pytest
from memory_server import tools as memory_gateway
from memory_server.services.manager import MemoryManager
from memory_server.tools import diag
from memory_server.tools.schemas import MEMORY_TOOLS_SCHEMA
from src.models.identity import AgentIdentity
from src.tools.contracts import validate_native_arguments

TOLD = ["save", "query", "update", "forget", "random", "conversations"]
# 沒列給靈魂、但以前學會的照樣叫得動
UNTOLD: dict[str, dict[str, Any]] = {
    "manage_dups": {"operation": "scan"},
    "diagnostics": {},
    "reindex": {},
}
PARAMETERS = MEMORY_TOOLS_SCHEMA["function"]["parameters"]
TOLD_CHARS = 3_860  # 2027-01-01：以前是 4,500 多


@pytest.mark.parametrize(
    "field",
    [
        "emotions",
        "date_start",
        "date_end",
        "fact_id_to_archive",
        "he_asked",
        "fact_id",
        "kind",
        "content",
        "origin",
    ],
)
def test_memory_public_schema_exposes_supported_field(field: str) -> None:
    assert field in PARAMETERS["properties"]


def test_the_soul_is_told_only_the_six_actions() -> None:
    assert PARAMETERS["properties"]["action"]["enum"] == TOLD
    told = json.dumps(MEMORY_TOOLS_SCHEMA, ensure_ascii=False)
    assert [name for name in (*UNTOLD, "operation", "target_id", "supersede") if name in told] == []


@pytest.mark.parametrize(("action", "more"), UNTOLD.items())
def test_the_untold_actions_are_still_accepted(action: str, more: dict[str, Any]) -> None:
    accepted, refused = validate_native_arguments("memory_tools", {"action": action, **more})
    assert refused is None
    assert accepted == {"action": action, **more}


@pytest.mark.parametrize("gone", ["tags", "emotions", "is_recent", "include_history"])
def test_a_field_query_no_longer_has_is_refused_not_ignored(gone: str) -> None:
    from_before = {"tags": ["a"], "emotions": ["a"], "is_recent": True, "include_history": True}
    asked = {"action": "query", "query": "x", gone: from_before[gone]}
    accepted, refused = validate_native_arguments("memory_tools", asked)
    assert accepted == {}
    assert json.loads(refused or "{}")["error_class"] == "validation_error"


def test_what_the_soul_reads_every_round_does_not_grow() -> None:
    """每一輪都要送：要多寫一句，先拿掉一句."""
    assert len(json.dumps(MEMORY_TOOLS_SCHEMA, ensure_ascii=False)) <= TOLD_CHARS


def test_shared_memory_field_descriptions_retain_action_specific_meanings() -> None:
    importance = PARAMETERS["properties"]["importance"]["description"]
    assert "save:" in importance and "query:" in importance
    content = PARAMETERS["properties"]["content"]["description"]
    assert "save:" in content and "update:" in content


def test_action_description_retains_required_hints_without_combinators() -> None:
    description = PARAMETERS["properties"]["action"]["description"]
    assert "save" in description and "content" in description
    assert "update" in description and "fact_id" in description
    assert "forget" in description and "fact_id_to_archive" in description


@pytest.mark.asyncio
async def test_manage_dups_resolve_uses_distinct_public_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = AgentIdentity.for_role(agent_id="DebugAgent", role="Owner")
    manager = create_autospec(MemoryManager, instance=True)
    monkeypatch.setattr(memory_gateway, "_global_manager", manager)
    forgot: list[tuple[Any, ...]] = []

    def forget(*args: Any, **_kwargs: Any) -> str:
        forgot.append(args)
        return "put away the selected one"

    monkeypatch.setattr(diag, "forget_note", forget)

    result = await memory_gateway.memory_tools(
        action="manage_dups", operation="resolve", target_id="selected-fact", identity=identity
    )

    assert result == "put away the selected one"
    assert forgot == [(manager, identity, "selected-fact")]
    manager.find_duplicates.assert_not_called()

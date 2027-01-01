"""Public memory arguments: what the soul is told, and what is still accepted (ADR-0401)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import create_autospec

import pytest
from memory_server import tools as memory_gateway
from memory_server.services.manager import MemoryManager
from memory_server.tools import diag
from memory_server.tools.contracts import (
    MEMORY_ACTION_CONTRACTS,
    MemorySaveInput,
    MemoryUpdateInput,
    action_parameters,
    public_parameters,
)
from memory_server.tools.schemas import MEMORY_TOOLS_SCHEMA, MEMORY_TOOLS_SCHEMA_IN_VIEW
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
IN_VIEW_CHARS = 4_300  # 「放在眼前」開著時
# 31f05f6dd 送給模型的那一份，逐字存下來的；「放在眼前」的開關關著時一個字都不能差
TOLD_BEFORE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "memory_tools_told_notes_off.json"
)
IN_VIEW_ONLY = {"title", "lasting"}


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
    assert len(json.dumps(MEMORY_TOOLS_SCHEMA_IN_VIEW, ensure_ascii=False)) <= IN_VIEW_CHARS


def test_with_the_switch_off_the_soul_is_told_word_for_word_what_it_was_before() -> None:
    told = json.dumps(MEMORY_TOOLS_SCHEMA, ensure_ascii=False, indent=1)
    assert told + "\n" == TOLD_BEFORE.read_text(encoding="utf-8")
    everything = json.dumps(action_parameters(MEMORY_ACTION_CONTRACTS), ensure_ascii=False)
    assert "lasting" not in everything and "tidy" not in everything


def test_with_the_switch_on_only_three_fields_and_who_said_it_read_differently() -> None:
    plain, in_view = MEMORY_TOOLS_SCHEMA["function"], MEMORY_TOOLS_SCHEMA_IN_VIEW["function"]
    assert plain | {"parameters": {}} == in_view | {"parameters": {}}
    off, on = plain["parameters"], in_view["parameters"]
    assert on["properties"].keys() - off["properties"].keys() == IN_VIEW_ONLY
    now, before = on["properties"]["kind"], off["properties"]["kind"]
    assert now["enum"] == [*before["enum"], "tidy"]
    assert now["description"].removeprefix(before["description"]) == (
        "；tidy 只改標題、lasting、標籤、重要性，字不動"
    )
    said, asked = (one["properties"]["origin"]["description"] for one in (off, on))
    assert asked == said.replace("save/update: ", "save: 一定要寫：") + (
        "; update: changed、added 一定要寫；其他不能帶"  # tidy、bring_back 帶了會退回
    )
    for name in off["properties"].keys() - {"kind", "origin"}:
        assert on["properties"][name] == off["properties"][name], name
    assert {key: value for key, value in on.items() if key != "properties"} == {
        key: value for key, value in off.items() if key != "properties"
    }


def test_a_field_called_title_is_not_dropped_from_the_description() -> None:
    """pydantic 自動加的標題是字串，要拿掉；名叫 title 的欄位是一整段說明，要留著."""
    fields = public_parameters(MemorySaveInput)["properties"]
    assert fields["title"]["type"] == "string" and "15 字內" in fields["title"]["description"]
    assert "title" not in fields["title"] and "title" not in fields["content"]
    assert fields["lasting"]["enum"] == ["manner", "always", "open", "passes"]


NOTE_ID = {"action": "update", "fact_id": "fact_1"}


@pytest.mark.parametrize(
    "sent",
    [
        {"action": "save", "content": "芒果會腫", "title": "芒果會腫", "lasting": "always"},
        {"action": "save", "content": "芒果會腫"},  # 沒寫標題也照存
        {**NOTE_ID, "kind": "changed", "content": "是蝦子", "title": "蝦子", "lasting": "always"},
        {**NOTE_ID, "kind": "added", "content": "有問過店家"},
        {**NOTE_ID, "kind": "tidy", "title": "蝦子過敏"},
        {**NOTE_ID, "kind": "tidy", "lasting": "passes"},
        {**NOTE_ID, "kind": "tidy", "tags": []},
        {**NOTE_ID, "kind": "tidy", "importance": "5"},
        {**NOTE_ID, "kind": "bring_back"},
    ],
)
def test_what_the_labels_take(sent: dict[str, Any]) -> None:
    """收不收和開關無關：關著時只是不寫給靈魂看."""
    assert validate_native_arguments("memory_tools", sent) == (sent, None)


@pytest.mark.parametrize(
    "sent",
    [
        {"action": "save", "content": "芒果會腫", "lasting": "forever"},
        {"action": "save", "title": "芒果會腫"},
        {**NOTE_ID, "kind": "changed", "title": "蝦子過敏"},  # 沒有新的字
        {**NOTE_ID, "kind": "tidy"},  # 什麼都沒帶
        {**NOTE_ID, "kind": "tidy", "title": "蝦子", "content": "他對蝦子過敏"},
        {**NOTE_ID, "kind": "tidy", "title": "蝦子", "emotions": ["怕"]},
        {**NOTE_ID, "kind": "tidy", "title": "蝦子", "origin": "he_said"},
        {**NOTE_ID, "kind": "bring_back", "title": "蝦子過敏"},
        {**NOTE_ID, "kind": "bring_back", "lasting": "always"},
        {"action": "query", "title": "蝦子過敏"},
    ],
)
def test_what_the_labels_refuse(sent: dict[str, Any]) -> None:
    accepted, refused = validate_native_arguments("memory_tools", sent)
    assert accepted == {}
    assert json.loads(refused or "{}")["error_class"] == "validation_error"


def test_a_tidy_with_too_much_is_told_what_it_takes() -> None:
    sent = {**NOTE_ID, "kind": "tidy", "lasting": "always", "origin": "he_said"}
    _, refused = validate_native_arguments("memory_tools", sent)
    assert "tidy_takes_only_title_lasting_tags_importance" in (refused or "")


def test_every_field_of_an_update_has_a_rule_for_each_kind() -> None:
    """多一欄卻沒有想到 tidy、bring_back 收不收，這裡會紅."""
    assert MemoryUpdateInput.model_fields.keys() == {
        "action", "fact_id", "kind", "content", "title", "lasting", "tags", "importance",
        "emotions", "origin",
    }  # fmt: skip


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

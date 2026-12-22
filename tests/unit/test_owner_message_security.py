"""「一則存下的訊息算不算某個人親口說的」的純判斷（第二批 PR-B0；禁令 18）."""

from __future__ import annotations

import ast
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from src.utils import sent_messages_db
from src.utils.owner_message import (
    ProjectScopeNow,
    SentState,
    content_fingerprint,
    in_current_scope,
    latest_usable,
)

from tests.support.sent_messages import SCOPE_NOW, sent_state

_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"


def test_the_fingerprint_is_exact() -> None:
    assert content_fingerprint("跑測試") == content_fingerprint("跑測試")
    assert content_fingerprint("跑測試") != content_fingerprint("跑測試 ")
    assert content_fingerprint("\ud800") is not None  # 單獨的代理字元也算得出來、不丟例外


@pytest.mark.parametrize("value", [None, 3, ["跑測試"], {"text": "跑測試"}])
def test_only_text_has_a_fingerprint(value: object) -> None:
    assert content_fingerprint(value) is None


def test_the_newest_typed_message_counts() -> None:
    assert latest_usable(sent_state("me"), "me", SCOPE_NOW)
    assert latest_usable(sent_state("me", is_latest=False), "me", SCOPE_NOW)  # 這一輪剛寫的
    assert latest_usable(sent_state("me", written_now=False), "me", SCOPE_NOW)  # 最新一筆


@pytest.mark.parametrize(
    "changes",
    [
        {"author_user_id": "other"},
        {"content_matches": False},
        {"written_now": False, "is_latest": False},
        {"project_id": "other"},
        {"project_id": None},
        {"scope_token": "token-0"},
        {"scope_token": None},
    ],
    ids=str,
)
def test_each_condition_is_needed(changes: dict[str, Any]) -> None:
    assert not latest_usable(sent_state("me", **changes), "me", SCOPE_NOW)


@pytest.mark.parametrize("state", [None, "me", {"author_user_id": "me"}, True])
def test_only_the_server_type_counts(state: object) -> None:
    assert not latest_usable(state, "me", SCOPE_NOW)


def test_nobody_is_not_an_author() -> None:
    assert not latest_usable(sent_state(""), "", SCOPE_NOW)


@pytest.mark.parametrize(
    "scope",
    [
        None,
        ProjectScopeNow("game", "token-1", folder_matches=False),
        ProjectScopeNow("game", "token-2", folder_matches=True),
        ProjectScopeNow("other", "token-1", folder_matches=True),
    ],
    ids=["none", "folder", "token", "project"],
)
def test_the_generation_must_match_now(scope: ProjectScopeNow | None) -> None:
    assert not in_current_scope(sent_state(), scope)


@pytest.mark.parametrize("empty", [None, ""])
def test_an_empty_token_never_matches(empty: str | None) -> None:
    scope = ProjectScopeNow("game", empty, folder_matches=True)
    assert not in_current_scope(sent_state(scope_token=empty), scope)


def _calls(name: str, *, imports: bool = True) -> set[str]:
    """``ToukaProxy/src`` 裡呼叫 ``name`` 的檔案；匯入的也算（可能當參數交出去），型別除外."""
    found = set()
    for path in _SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            called = isinstance(node, ast.Call) and (
                getattr(node.func, "id", None) == name or getattr(node.func, "attr", None) == name
            )
            imported = isinstance(node, ast.ImportFrom) and name in {a.name for a in node.names}
            if called or (imports and imported):
                found.add(path.relative_to(_SRC).as_posix())
    return found


def test_only_the_turn_admission_creates_a_state_or_a_record() -> None:
    """守衛：狀態只在算紀錄的地方建立；寫紀錄只從開始一輪進來；清空只從還原失效進來."""
    assert len(fields(SentState)) == 13
    assert _calls("SentState", imports=False) == {"utils/sent_messages_db.py"}
    # 開始一輪的入口。多了新的要先決定：主人的話寫送出紀錄，還是經 human_voice 留記號（ADR-0357）
    # SNS 是外人、計分卡與心跳不是人說話；網頁與其他路徑都走 proxy_service 的共同入口
    assert _calls("process_proxy_request") == {
        "routers/proxy.py", "services/scorecard/runner.py", "services/sns_gateway.py",
    }  # fmt: skip
    assert _calls("dispatch_request") == {"routers/heartbeat.py", "services/proxy_service.py"}
    assert _calls("spoke_outside_web") == {"services/proxy_service.py"}
    assert _calls("note_human_spoke") == {"services/human_voice.py"}
    assert _calls("note_spoke") == {"utils/async_db.py", "utils/sent_messages_db.py"}
    # 一輪進行中等人回答的地方。多了新的要先決定算不算開口：聊天的核准卡與提問算（human_voice）；
    # MCP 表單、舊終端通道的核准不算（ADR-0356 已知限制）
    waits = _calls("wait_for_resolution") | _calls("wait_for_answer") | _calls("request_approval")
    assert waits == {
        "protocols/mcp/interaction.py", "services/approval_flow.py",
        "services/approval_service.py", "tools/builtin/evolution.py",
        "tools/builtin/interaction.py", "tools/builtin/system.py", "tools/terminal.py",
    }  # fmt: skip
    # 審查員看到的話只有一個來源：開始那一輪時存下的對話。一輪內整理（ADR-0369）只借同一套挑選規則，
    # 挑出來的只放進送給模型的那一份，不進審查員（test_in_turn_compaction 釘住審查員不碰 compactor）
    assert _calls("chat_intent_attended") == {
        "services/compactor.py", "utils/sent_messages_db.py",
    }  # fmt: skip
    assert _calls("record_turn") == {"utils/async_db.py"}
    assert _calls("forget_all") == {"utils/async_db.py"}
    source = (_SRC / "utils" / "async_db.py").read_text(encoding="utf-8")
    assert source.count("sent_messages_db.record_turn(") == 1
    assert source.count("sent_messages_db.forget_all(") == 1
    # 授權清單的讀取不看還原標記：只能經 SessionService.current_review_grants
    assert _calls("list_current") == {"utils/async_db.py"}


def test_the_table_is_only_touched_by_its_own_module() -> None:
    """守衛：紀錄表的名字只出現在自己的模組；沒有改寫紀錄的 SQL."""
    named = {
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if "human_sent_messages" in path.read_text(encoding="utf-8")
    }
    assert named <= {"utils/sent_messages_db.py", "utils/owner_message.py"}
    source = (_SRC / "utils" / "sent_messages_db.py").read_text(encoding="utf-8")
    assert "UPDATE human_sent_messages" not in source
    assert "REPLACE INTO human_sent_messages" not in source
    # 唯一會更新的是「進行中開口」那一列：節點與作者是寫死的空字串，碰不到任何人的紀錄
    assert source.count("DO UPDATE") == 1
    assert "VALUES (?, '', '', '', ?, ?, 'typed', '')" in sent_messages_db._NOTE_SPOKE
    assert "ON CONFLICT (session_id, node_id) DO UPDATE SET seq" in sent_messages_db._NOTE_SPOKE

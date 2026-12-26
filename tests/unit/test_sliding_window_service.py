"""Unit tests for SlidingWindowService (TDD — RED before implementation).

Tests cover pure functions (count_rounds, should_trim) and
the async check_and_trim method with full mocking for ACID safety scenarios.

All tests use DebugAgent as identity; no real session/file I/O is performed.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from memory_server.services import legacy_store as legacy_store_module
from memory_server.services.legacy_store import LegacyStore
from memory_server.services.legacy_sync import LegacySyncService
from memory_server.services.manager import MemoryManager
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import SavedResult, UnknownResult
from src.models.sliding_window import SlidingWindowConfig
from src.services import sliding_window_service as sliding
from src.services import soul_prelude_service
from src.services.sliding_window_service import SlidingWindowService
from src.utils.async_db import SessionSnapshot
from src.utils.history_manager import TreeMessageManager, archived_node
from src.utils.tool_record_marks import TOOL_RECORD_HEADER
from src.utils.tree_cut import cut_tree, trunk_places

from tests.support.whole_messages import (
    UNSEEN,
    archived,
    expected_whole,
    stored_count,
    whole_messages,
)

# ── helpers ────────────────────────────────────────────────────────────────

DEBUG_IDENTITY = AgentIdentity.for_role(agent_id="DebugAgent", role="Debugger", is_human=False)
_sqlite3 = legacy_store_module.sqlite3  # 只讀 tmp_path 的舊對話庫（同 test_legacy_archive）


def _msgs(*roles: str) -> list[dict]:
    """Build a minimal linear message list with the given roles."""
    out = []
    for i, role in enumerate(roles):
        out.append(
            {
                "id": f"m{i}",
                "role": role,
                "content": f"content_{i}",
                "parentId": f"m{i - 1}" if i > 0 else None,
            }
        )
    return out


def _make_tree(linear: list[dict]) -> dict:
    """Pack a linear list into a minimal TreeHistory dict."""
    if not linear:
        return {"messages": {}, "currentId": None}
    msgs_map = {m["id"]: m for m in linear}
    return {"messages": msgs_map, "currentId": linear[-1]["id"]}


def _make_session(linear: list[dict]) -> dict:
    """Build a minimal session dict (mirrors async_db.get_session_by_id output)."""
    return {
        "id": "sess-1",
        "title": "Test",
        "messages": _make_tree(linear),
        "is_home": 1,  # 只剪家對話
    }


@pytest.fixture(autouse=True)
def archive(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """剪下的對話直接歸檔進舊對話庫：換成假的並記錄呼叫（不寫沙盒的舊對話庫）。"""
    manager = MagicMock()
    payload = manager.get_legacy_sync_service.return_value.archive_payload
    payload.side_effect = stored_count
    monkeypatch.setattr(sliding, "get_manager", lambda: manager)
    return payload


# ── count_rounds ───────────────────────────────────────────────────────────


def test_count_rounds_empty():
    svc = SlidingWindowService()
    assert svc.count_rounds([]) == 0


def test_count_rounds_complete_pairs():
    svc = SlidingWindowService()
    msgs = _msgs("user", "assistant", "user", "assistant")
    assert svc.count_rounds(msgs) == 2


def test_count_rounds_trailing_user_not_counted():
    """Trailing user message without a following assistant is not a complete round."""
    svc = SlidingWindowService()
    msgs = _msgs("user", "assistant", "user")  # last user has no response yet
    assert svc.count_rounds(msgs) == 1


def test_count_rounds_skips_non_conversation_roles():
    """System/nudge messages between pairs should not break round counting."""
    svc = SlidingWindowService()
    msgs = _msgs("user", "assistant", "system", "user", "assistant")
    assert svc.count_rounds(msgs) == 2


# ── should_trim ────────────────────────────────────────────────────────────


def test_should_trim_below_trigger():
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, trigger_pct=90, target_floor_pct=50)
    assert svc.should_trim(89.0, cfg) is False


def test_should_trim_at_trigger():
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, trigger_pct=90, target_floor_pct=50)
    assert svc.should_trim(90.0, cfg) is True


def test_should_trim_above_trigger():
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, trigger_pct=90, target_floor_pct=50)
    assert svc.should_trim(97.5, cfg) is True


def test_should_trim_disabled():
    """When enabled=False, trim is always suppressed regardless of usage."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=False, trigger_pct=90, target_floor_pct=50)
    assert svc.should_trim(100.0, cfg) is False


# ── check_and_trim (async, ACID safety) ────────────────────────────────────


@pytest.mark.asyncio
async def test_check_and_trim_disabled_noop():
    """When config.enabled=False, check_and_trim returns False immediately."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=False, keep_rounds=2, upper_limit_rounds=3)
    with patch.object(svc, "load_config", return_value=cfg):
        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")
    assert result is False


@pytest.mark.asyncio
async def test_check_and_trim_below_limit_noop(archive: MagicMock):
    """Session below upper_limit → returns False, no writes."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, keep_rounds=2, upper_limit_rounds=5)

    # 3 complete rounds (below upper_limit=5)
    linear = _msgs("user", "assistant", "user", "assistant", "user", "assistant")
    session = _make_session(linear)

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is False
    archive.assert_not_called()
    mock_ss.conditional_save_session.assert_not_called()


@pytest.mark.asyncio
async def test_check_and_trim_above_limit_writes_legacy_then_updates_session(
    archive: MagicMock,
):
    """ACID Step A then B: legacy written first, session updated after."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, keep_rounds=2, upper_limit_rounds=3)

    # 4 complete rounds (above upper_limit=3)
    linear = _msgs(
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    )
    session = _make_session(linear)

    call_order: list[str] = []

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(
            return_value=SavedResult(status="saved", representation="full", revision="after")
        )
        archive.side_effect = lambda *a: call_order.append("legacy") or stored_count(*a)
        mock_ss.conditional_save_session.side_effect = lambda *a, **k: (
            call_order.append("session")
            or SavedResult(status="saved", representation="full", revision="after")
        )

        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is True
    assert call_order == ["legacy", "session"], "Legacy must be written before session update"


@pytest.mark.asyncio
async def test_check_and_trim_legacy_fail_aborts(archive: MagicMock):
    """ACID: if legacy export fails, session must NOT be modified."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, keep_rounds=2, upper_limit_rounds=3)
    linear = _msgs(
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    )
    session = _make_session(linear)

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(
            return_value=SavedResult(status="saved", representation="full", revision="after")
        )
        archive.side_effect = OSError("disk full")

        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is False
    mock_ss.conditional_save_session.assert_not_called()


@pytest.mark.asyncio
async def test_check_and_trim_session_fail_safe(archive: MagicMock):
    """ACID: if session update fails, legacy already saved; returns False but data preserved."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, keep_rounds=2, upper_limit_rounds=3)
    linear = _msgs(
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    )
    session = _make_session(linear)

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(
            return_value=UnknownResult(status="unknown", error_code=1302)
        )  # DB outcome not confirmed

        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is False
    archive.assert_called_once()  # Legacy was archived (data preserved)


# ── compute_split_by_tokens (ADR-0092 Phase C) ──────────────────────────────


def _cfg_pct(**kw) -> SlidingWindowConfig:
    base = {"enabled": True, "trigger_pct": 90, "target_floor_pct": 50, "min_keep_pairs": 2}
    base.update(kw)
    return SlidingWindowConfig(**base)


def test_split_by_tokens_partition_and_anchor():
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))  # 6 pairs
    legacy, kept = svc.compute_split_by_tokens(msgs, "", window=100, config=_cfg_pct())
    assert len(legacy) + len(kept) == len(msgs)
    assert legacy, "should trim something when over budget"
    assert kept[0]["parentId"] is None
    assert kept[0]["role"] == "user"  # 完整 pair 邊界


def test_split_by_tokens_keeps_min_pairs_when_overhead_huge():
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))
    # 極小窗 → 預算極小 → 保底 min_keep_pairs。
    _, kept = svc.compute_split_by_tokens(msgs, "", window=10, config=_cfg_pct(min_keep_pairs=2))
    assert svc.count_rounds(kept) == 2


def test_split_by_tokens_nothing_to_trim_when_few_pairs():
    svc = SlidingWindowService()
    msgs = _msgs("user", "assistant", "user", "assistant")  # 2 pairs = min_keep_pairs
    legacy, kept = svc.compute_split_by_tokens(
        msgs, "", window=10, config=_cfg_pct(min_keep_pairs=2)
    )
    assert legacy == []
    assert len(kept) == len(msgs)


def test_split_by_tokens_authoritative_overhead_trims_more():
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))
    cfg = _cfg_pct(target_floor_pct=80)
    # 高 current_total（overhead 大）→ 預算更小 → 保留更少。
    _, kept_low = svc.compute_split_by_tokens(msgs, "", 200, cfg, current_total=None)
    _, kept_high = svc.compute_split_by_tokens(msgs, "", 200, cfg, current_total=10000)
    assert len(kept_high) <= len(kept_low)


def test_split_by_tokens_exact_retained_pairs(monkeypatch):
    """釘死精確保留對數（先前測試只驗相對/保底，從未鎖定確切對數）。

    固定每則 10 tok（保留 k 對 = 後綴 20k tok）。窗 200 × 地板 30% → 預算 60 tok
    → 後綴 20×3=60 ≤ 60 成立、20×4=80 不成立 → 正好保留 3 對。
    殺死 `suffix_at[split_idx] <= budget` 的 `<=`→`<` 邊界與 keep_count 算術變異。
    """
    monkeypatch.setattr(
        "src.services.sliding_window_service.estimate_messages_tokens",
        lambda msgs, model: 10 * len(msgs),
    )
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))  # 6 對 = 12 則
    cfg = _cfg_pct(target_floor_pct=30, min_keep_pairs=2)
    legacy, kept = svc.compute_split_by_tokens(msgs, "", window=200, config=cfg)
    assert svc.count_rounds(kept) == 3  # 精確 3 對（非僅 ">=2" 或相對）
    assert len(legacy) == 6  # 砍掉最舊 3 對
    assert kept[0]["parentId"] is None

    # 地板 40% → 預算 80 → 後綴 20×4=80 ≤ 80 成立 → 正好 4 對（釘死遞增步階）。
    cfg2 = _cfg_pct(target_floor_pct=40, min_keep_pairs=2)
    _, kept2 = svc.compute_split_by_tokens(msgs, "", window=200, config=cfg2)
    assert svc.count_rounds(kept2) == 4


@pytest.mark.parametrize(
    ("current_total", "kept_pairs"),
    [
        (None, 5),  # 沒有權威用量：overhead 0，預算 100 → 5 對
        (50, 5),  # 權威用量比對話還小：overhead 不會變負，預算仍 100
        (160, 3),  # overhead 40：預算 100 − 40 = 60 → 正好 3 對
        (400, 2),  # overhead 280：預算為負 → 保底 min_keep_pairs
    ],
)
def test_split_by_tokens_subtracts_the_authoritative_overhead_exactly(
    monkeypatch, current_total, kept_pairs
):
    """預算 = 地板 − overhead（overhead = 權威用量 − 對話估算，不小於 0），釘死確切對數.

    每則 10 tok、6 對 = 對話 120；窗 200 × 地板 50% = 100。
    overhead 不扣（一律 0）時 160 與 400 都會留 5 對；
    反向加進預算時 160 與 400 都留 6 對（不剪）。
    """
    monkeypatch.setattr(
        "src.services.sliding_window_service.estimate_messages_tokens",
        lambda msgs, model: 10 * len(msgs),
    )
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))
    cfg = _cfg_pct(target_floor_pct=50, min_keep_pairs=2)
    legacy, kept = svc.compute_split_by_tokens(
        msgs, "", window=200, config=cfg, current_total=current_total
    )
    assert svc.count_rounds(kept) == kept_pairs
    assert len(legacy) == 2 * (6 - kept_pairs)


# ── 換模型冷卻 ───────────────────────────────────────────────────────────────


def test_check_model_cooldown():
    svc = SlidingWindowService()
    assert svc._check_model_cooldown("s1", "claude") is False  # 首次：無冷卻
    assert svc._check_model_cooldown("s1", "claude") is False  # 同模型：無冷卻
    assert svc._check_model_cooldown("s1", "gemini") is True  # 換模型：冷卻
    assert svc._check_model_cooldown("s1", "gemini") is False  # 已穩定：恢復


@pytest.mark.asyncio
async def test_check_and_trim_skips_the_round_right_after_a_model_switch(archive: MagicMock):
    """主流程照冷卻的結果走：剛換模型那輪不剪、不歸檔，下一輪同模型才剪."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, trigger_pct=90, target_floor_pct=50)
    linear = _msgs(*(["user", "assistant"] * 4))
    linear[-1]["model"] = "new-model"
    session = _make_session(linear)
    svc._last_seen_model["sess-1"] = "old-model"

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(return_value=_SAVED)

        assert await svc.check_and_trim(DEBUG_IDENTITY, "sess-1") is False  # 冷卻這輪
        archive.assert_not_called()
        mock_ss.conditional_save_session.assert_not_called()
        assert svc._last_seen_model["sess-1"] == "new-model"

        assert await svc.check_and_trim(DEBUG_IDENTITY, "sess-1") is True  # 同模型：照剪
    archive.assert_called_once()
    mock_ss.conditional_save_session.assert_awaited_once()


# ── per-session 鎖（ADR-0092 Phase D / 禁令 57）───────────────────────────────


def test_get_lock_same_per_session_distinct_across():
    svc = SlidingWindowService()
    assert svc._get_lock("s1") is svc._get_lock("s1")  # 同 session 同鎖
    assert svc._get_lock("s1") is not svc._get_lock("s2")  # 不同 session 不同鎖


# ── pct 不變式 validator ─────────────────────────────────────────────────────


def test_pct_invariant_rejects_floor_plus_summary_ge_trigger():
    # Pydantic v2 將 model_validator 的 ValueError 包成 ValidationError（ValueError 子類）。
    with pytest.raises(ValueError, match="trigger_pct"):
        SlidingWindowConfig(
            enabled=True, trigger_pct=50, target_floor_pct=45, summary_budget_pct=10
        )


def test_pct_invariant_accepts_valid():
    cfg = SlidingWindowConfig(trigger_pct=95, target_floor_pct=45, summary_budget_pct=10)
    assert cfg.trigger_pct == 95


# ── 摘要整合（ADR-0092 Phase D）──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_check_and_trim_summarizes_into_a_prelude_segment():
    """summary_budget_pct>0 → 摘要寫成前情段落（同一交易），不改 context_summary（ADR-0305）。"""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(
        enabled=True, trigger_pct=90, target_floor_pct=50, summary_budget_pct=10
    )
    linear = _msgs(*(["user", "assistant"] * 4))
    session = _make_session(linear)

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
        patch(
            "src.services.sliding_window_service.summarize_dialogue",
            new=AsyncMock(return_value="摘要要點"),
        ) as mock_sum,
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(
            return_value=SavedResult(status="saved", representation="full", revision="after")
        )

        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is True
    mock_sum.assert_awaited_once()
    assert mock_sum.await_args.args[0] is DEBUG_IDENTITY  # 摘要記帳到滑動視窗手上的身分
    args = mock_ss.conditional_save_session.await_args.args
    assert args[:2] == ("sess-1", "before")
    assert args[3] is DEBUG_IDENTITY
    assert "context_summary" not in args[2].model_fields_set
    segment = mock_ss.conditional_save_session.await_args.kwargs["after_write"].keywords["seg"]
    assert (segment.kind, segment.source_session, segment.content) == (
        "home_trim",
        "sess-1",
        "摘要要點",
    )


@pytest.mark.asyncio
async def test_check_and_trim_no_summary_when_budget_zero():
    """summary_budget_pct=0（預設）→ 不呼叫摘要，前情只寫一行來源註記（純無損剪裁）。"""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(
        enabled=True, trigger_pct=90, target_floor_pct=50, summary_budget_pct=0
    )
    linear = _msgs(*(["user", "assistant"] * 4))
    session = _make_session(linear)

    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
        patch(
            "src.services.sliding_window_service.summarize_dialogue",
            new=AsyncMock(return_value="不該被用"),
        ) as mock_sum,
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(
            return_value=SavedResult(status="saved", representation="full", revision="after")
        )

        result = await svc.check_and_trim(DEBUG_IDENTITY, "sess-1")

    assert result is True
    mock_sum.assert_not_awaited()
    args = mock_ss.conditional_save_session.await_args.args
    assert args[:2] == ("sess-1", "before")
    assert args[3] is DEBUG_IDENTITY
    assert "context_summary" not in args[2].model_fields_set
    segment = mock_ss.conditional_save_session.await_args.kwargs["after_write"].keywords["seg"]
    assert segment.content == soul_prelude_service.trim_note(4)


# ── helper methods: _resolve_model / _current_total_tokens / archive_cut ────────


def test_resolve_model_returns_most_recent_nonempty_model():
    """Iterates reversed → returns the model of the LAST message carrying a
    non-empty string model (not the first)."""
    linear = [
        {"id": "m0", "role": "user", "model": "claude"},
        {"id": "m1", "role": "assistant", "model": "gemini"},
        {"id": "m2", "role": "user"},  # no model → skipped
    ]
    assert SlidingWindowService._resolve_model(linear) == "gemini"


def test_resolve_model_empty_when_none_have_model():
    """No message carries a model → returns '' (empty string, not None)."""
    linear = _msgs("user", "assistant", "user")
    assert SlidingWindowService._resolve_model(linear) == ""


def test_resolve_model_skips_empty_string_and_non_dict_entries():
    """Empty-string model and non-dict entries are skipped; the earlier
    non-empty model wins."""
    linear = [
        {"id": "m0", "role": "user", "model": "claude"},
        {"id": "m1", "role": "assistant", "model": ""},  # empty → skipped
        "not-a-dict",  # non-dict → skipped
        {"id": "m2", "role": "user"},  # missing model → skipped
    ]
    assert SlidingWindowService._resolve_model(linear) == "claude"


def test_current_total_tokens_uses_authoritative_usage():
    """Most-recent authoritative progress.token_usage.total_tokens wins and is
    returned as int (estimate fallback must NOT be consulted)."""
    linear = [
        {
            "id": "m0",
            "role": "assistant",
            "progress": {"token_usage": {"total_tokens": 111}},
        },
        {
            "id": "m1",
            "role": "assistant",
            "progress": {"token_usage": {"total_tokens": 4242}},
        },
    ]
    with patch(
        "src.services.sliding_window_service.estimate_messages_tokens",
        return_value=999999,
    ) as mock_est:
        total = SlidingWindowService._current_total_tokens(linear, "claude")
    assert total == 4242
    mock_est.assert_not_called()


def test_current_total_tokens_falls_back_to_estimate():
    """No authoritative usage (total_tokens absent / not > 0) → falls back to
    estimate_messages_tokens(linear, model)."""
    linear = [
        {"id": "m0", "role": "user"},  # no progress
        {
            "id": "m1",
            "role": "assistant",
            "progress": {"token_usage": {"total_tokens": 0}},  # 0 → not authoritative
        },
    ]
    with patch(
        "src.services.sliding_window_service.estimate_messages_tokens",
        return_value=777,
    ) as mock_est:
        total = SlidingWindowService._current_total_tokens(linear, "claude")
    assert total == 777
    mock_est.assert_called_once_with(linear, "claude")


def _with_branches() -> dict:
    """六輪的主線 m0～m11，剪掉段與留下段各有一則沒走的版本，另有第二個起點、孤兒與心跳接的."""
    tree = _make_tree(_msgs(*(["user", "assistant"] * 6)))
    nodes = tree["messages"]
    for key, parent in (("old-version", "m0"), ("new-version", "m10"), ("root2", None),
                        ("orphan", "gone")):
        nodes[key] = {"id": key, "role": "assistant", "content": f"text {key}", "parentId": parent}
    TreeMessageManager.append_node(tree, "assistant", "beat", parent_id="m2")
    tree["currentId"] = "m11"
    return {**_make_session([]), "messages": tree}


@pytest.mark.parametrize(
    ("title", "branches"), [("My Title", "（沒走的版本）My Title"), (None, "（沒走的版本）")]
)
def test_archive_cut_puts_the_branches_under_their_own_id(
    archive: MagicMock, title: str | None, branches: str
) -> None:
    """主線照舊在原編號；沒走的那些在 ``~branches``，標題說得出來。每則是整則、記著怎麼搬的."""
    asked, reply = whole_messages()
    other = {**reply, "id": "other", "content": "it is a dog"}
    last = {"id": "last", "role": "user", "content": "thanks", "parentId": "reply"}
    tree = {"messages": {n["id"]: n for n in (asked, reply, other, last)}, "currentId": "last"}
    session = {"id": "sess-xyz", "title": title, "messages": tree}
    before = copy.deepcopy(session)

    count, size = sliding.archive_cut(
        DEBUG_IDENTITY, session, cut_tree(tree, 2), how="trim", label="label.json"
    )

    archive.assert_called_once()
    identity, payload, label = archive.call_args.args
    assert (identity, label, count) == (DEBUG_IDENTITY, "label.json", 3)
    assert payload == [
        {"id": "sess-xyz", "title": title, "messages": [
            expected_whole(node, archived_cut="trim") for node in (asked, reply)
        ]},
        {"id": "sess-xyz~branches", "title": branches,
         "messages": [expected_whole(other, archived_cut="trim")]},
    ]
    assert size == len(json.dumps(payload, ensure_ascii=False).encode())
    assert session == before  # 剪裁之後還要用這幾則寫摘要：不能就地改


def test_archive_cut_without_branches_sends_one_conversation(archive: MagicMock) -> None:
    tree = _make_tree(_msgs("user", "assistant", "user"))
    session = {"id": "s", "title": "t", "messages": tree}
    sliding.archive_cut(DEBUG_IDENTITY, session, cut_tree(tree, 2), how="trim", label="x")
    assert [item["id"] for item in archive.call_args.args[1]] == ["s"]


@pytest.mark.parametrize("off_by", [-1, 1])
def test_archive_cut_refuses_a_count_that_does_not_match_the_tree(
    archive: MagicMock, off_by: int
) -> None:
    """該有幾則從樹算，不從送去的那批算：送的時候就漏了，或存的時候少了，都不能當成存好."""
    session = _with_branches()
    archive.side_effect = lambda *a: stored_count(*a) + off_by
    cut = cut_tree(session["messages"], 6)
    with pytest.raises(ToukaException) as caught:
        sliding.archive_cut(DEBUG_IDENTITY, session, cut, how="trim", label="x")
    assert caught.value.code == ErrorCode.SYSTEM_ERROR

    archive.side_effect = stored_count
    short = cut._replace(branches=cut.branches[1:])  # 切的人漏了一則
    with pytest.raises(ToukaException):
        sliding.archive_cut(DEBUG_IDENTITY, session, short, how="trim", label="x")


@pytest.mark.parametrize("node", [{"content": None}, {}], ids=["none", "missing"])
def test_a_message_without_text_is_exported_with_empty_text(node: dict) -> None:
    """只有圖片或步驟的那則：內容是空字串，不能因為沒有字就整則不存。"""
    message = {"id": "m0", "role": "assistant", "parentId": None, **node}
    assert archived_node(message) == expected_whole(message, content="")


@pytest.mark.parametrize("how", [None, "trim", "split"])
def test_marks_a_message_brought_along_do_not_count(how: Any) -> None:
    """節點收得下任意欄位：它自己帶的記號一律去掉，只有搬它的人寫的才算."""
    message = {"id": "m0", "role": "user", "content": "x", "parentId": None,
               "archived_cut": "forged", "archived_whole": "forged", "childrenIds": ["m1"]}
    plain = {"id": "m0", "role": "user", "content": "x", "parentId": None}
    assert archived_node(message, how) == expected_whole(
        plain, **({"archived_cut": how} if how else {})
    )
    assert message["archived_cut"] == "forged"


# ── 批⑤-D E49（ADR-0092）：per-session 鎖真併發序列化（禁令 57） ────────────────


def _concurrency_probe(svc: SlidingWindowService) -> dict:
    """把 _check_and_trim_inner 換成併發探針：記錄同時在臨界區內的最大數。"""
    state = {"now": 0, "max": 0}

    async def _slow_inner(identity: AgentIdentity, session_id: str, _abandon=None) -> bool:
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.05)  # 撐開重疊視窗
        state["now"] -= 1
        return False

    svc._check_and_trim_inner = _slow_inner  # 實例層 shadow；鎖與入口皆走真實碼
    return state


@pytest.mark.asyncio
async def test_check_and_trim_serializes_same_session() -> None:
    """同 session 兩併發 check_and_trim 必序列化（heartbeat＋chat 雙觸發點競態）。

    既有唯一鎖測試只斷言 _get_lock 物件身分、從不真併發；變異移 :306 的
    `async with self._get_lock(...)` 直呼 inner → 臨界區重疊（max==2）→ 紅。
    """
    svc = SlidingWindowService()
    state = _concurrency_probe(svc)
    await asyncio.gather(
        svc.check_and_trim(DEBUG_IDENTITY, "sess-1"),
        svc.check_and_trim(DEBUG_IDENTITY, "sess-1"),
    )
    assert state["max"] == 1


@pytest.mark.asyncio
async def test_check_and_trim_parallel_across_sessions() -> None:
    """不同 session 不互擋（鎖是 per-session 非全域——防過度序列化回歸）。"""
    svc = SlidingWindowService()
    state = _concurrency_probe(svc)
    await asyncio.gather(
        svc.check_and_trim(DEBUG_IDENTITY, "sess-a"),
        svc.check_and_trim(DEBUG_IDENTITY, "sess-b"),
    )
    assert state["max"] == 2


# ── 剪下的對話直接歸檔進舊對話庫（legacy/ 受保護，不寫中繼 JSON 檔）──────────────


_SAVED = SavedResult(status="saved", representation="full", revision="after")
_UNKNOWN = UnknownResult(status="unknown", error_code=1302)


@pytest.mark.parametrize(
    ("archive_result", "save_result", "trimmed", "saved"),
    [
        (stored_count, _SAVED, True, True),  # 歸檔成功 → 剪
        (stored_count, _UNKNOWN, False, True),  # 存 session 結果不明 → 回 False；歸檔已在
        (OSError("database is locked"), _SAVED, False, False),  # 歸檔失敗 → 不剪、不摘要
        (lambda *_a: 0, _SAVED, False, False),  # 什麼都沒歸檔到 → 不剪（剪了會遺失）
        (lambda *a: stored_count(*a) - 1, _SAVED, False, False),  # 少一則也一樣
    ],
    ids=["stored", "save-unknown", "archive-error", "nothing", "one-short"],
)
@pytest.mark.asyncio
async def test_trim_archives_into_legacy_store_before_cutting(
    archive: MagicMock, archive_result, save_result, trimmed, saved
):
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=True, trigger_pct=90, target_floor_pct=50,
                              summary_budget_pct=10)
    session = _with_branches()
    archive.side_effect = archive_result
    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
        patch("src.services.sliding_window_service.summarize_dialogue",
              new=AsyncMock(return_value="s")) as mock_sum,
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(return_value=save_result)
        assert await svc.check_and_trim(DEBUG_IDENTITY, "sess-1") is trimmed

    identity, payload, label = archive.call_args.args
    assert identity is DEBUG_IDENTITY
    assert [item["id"] for item in payload] == ["sess-1", "sess-1~branches"]
    assert label.startswith("DebugAgent_sw_") and label.endswith(".json")
    assert mock_ss.conditional_save_session.await_count == (1 if saved else 0)
    assert mock_sum.await_count == (1 if saved else 0)


# ── 真的舊對話庫（tmp_path）：歸檔照實（舊審查報告乙-1） ─────────────────────────


@pytest.fixture
def real_archive(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """剪裁改用真的 LegacySyncService，舊對話庫寫在 tmp_path（不碰沙盒的舊對話庫）。"""
    memory = create_autospec(MemoryManager, instance=True)
    memory.get_legacy_dir.return_value = tmp_path
    service = LegacySyncService(memory)
    manager = MagicMock()
    manager.get_legacy_sync_service.return_value = service
    monkeypatch.setattr(sliding, "get_manager", lambda: manager)
    return tmp_path


def _legacy_rows(directory) -> list[tuple[str, str, dict]]:
    with contextlib.closing(_sqlite3.connect(directory / "legacy_history.db")) as conn:
        rows = conn.execute("SELECT id, content, metadata FROM messages").fetchall()
    return [(msg_id, content, json.loads(meta or "{}")) for msg_id, content, meta in rows]


async def _trim(
    svc: SlidingWindowService, session: dict, *results, saved: list[dict] | None = None
) -> list[bool]:
    """每個 ``results`` 剪一次；存回的樹依序放進 ``saved``."""
    cfg = SlidingWindowConfig(enabled=True, keep_rounds=2, upper_limit_rounds=3)
    outcomes = []
    with (
        patch.object(svc, "load_config", return_value=cfg),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.services.sliding_window_service.get_home_window", return_value=10),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(session, "before")
        )
        mock_ss.conditional_save_session = AsyncMock(side_effect=list(results))
        for _ in results:
            outcomes.append(await svc.check_and_trim(DEBUG_IDENTITY, "sess-1"))
        if saved is not None:
            calls = mock_ss.conditional_save_session.await_args_list
            saved.extend(call.args[2].messages for call in calls)
    return outcomes


@pytest.mark.asyncio
async def test_a_retry_after_an_unknown_save_still_trims(real_archive) -> None:
    """存 session 結果不明後重剪：這批訊息已經在庫，仍算確認在庫，第二輪照常剪成.

    「回這次實際插入的筆數」的改法會讓第二輪拿到 0、永遠不剪；這裡釘住。
    """
    session = _make_session(_msgs(*(["user", "assistant"] * 4)))

    assert await _trim(SlidingWindowService(), session, _UNKNOWN, _SAVED) == [False, True]

    rows = _legacy_rows(real_archive)
    ids = [msg_id for msg_id, _, _ in rows]
    assert len(ids) == len(set(ids)) > 0
    assert not [meta for _, _, meta in rows if "version_of" in meta]


@pytest.mark.asyncio
async def test_an_archived_message_with_other_content_is_kept_as_a_version(real_archive) -> None:
    """庫裡已有同 id、不同內容的訊息：舊的不變，剪下的這則另存成版本，照常剪（乙-1 甲案）."""
    LegacyStore(str(real_archive / "legacy_history.db")).archive(
        DEBUG_IDENTITY,
        [{"id": "sess-1", "filename": "f", "title": "t", "created_at": 1, "updated_at": 1}],
        [{"id": "m0", "session_id": "sess-1", "role": "user", "content": "earlier text"}],
    )
    session = _make_session(_msgs(*(["user", "assistant"] * 4)))

    assert await _trim(SlidingWindowService(), session, _SAVED) == [True]

    rows = _legacy_rows(real_archive)
    assert ("m0", "earlier text") in [(msg_id, content) for msg_id, content, _ in rows]
    versions = [content for _, content, meta in rows if meta.get("version_of") == "m0"]
    assert versions == ["content_0"]


# ── 剪下的整則留著：圖片、步驟、思考都在（ADR-0264 修訂） ───────────────────────


def _whole_session(*first: dict) -> dict:
    """最前面那幾則由測試給（會被剪掉），後面接三輪普通的."""
    rest = _msgs(*(["user", "assistant"] * 3))
    rest[0]["parentId"] = first[-1]["id"]
    return _make_session([*first, *rest])


def _archived(directory: Path) -> dict[str, dict]:
    return archived(directory / "legacy_history.db")


@pytest.mark.asyncio
async def test_a_trimmed_message_keeps_everything_it_carried(real_archive) -> None:
    """存進去再拿出來，一欄不少；插話不併進內容，已經遮掉的字照樣是遮掉的."""
    asked, reply = whole_messages()

    assert await _trim(SlidingWindowService(), _whole_session(asked, reply), _SAVED) == [True]

    rows = _archived(real_archive)
    assert rows["ask"] == expected_whole(asked, archived_cut="trim")
    assert rows["reply"] == expected_whole(reply, archived_cut="trim")
    assert rows["reply"]["content"] == "it is a cat"
    assert rows["reply"]["steps"][0]["args"]["header"] == "Authorization: [REDACTED]"


@pytest.mark.asyncio
async def test_trimming_the_same_part_again_adds_nothing(real_archive) -> None:
    """存進舊對話庫了、對話沒剪成，之後再剪：每則仍然只有一列，內容不變."""
    svc, session = SlidingWindowService(), _whole_session(*whole_messages())

    assert await _trim(svc, session, _UNKNOWN) == [False]
    first = _archived(real_archive)
    assert await _trim(svc, session, _UNKNOWN, _SAVED) == [False, True]

    assert _archived(real_archive) == first
    assert {"ask", "reply"} <= set(first)


@pytest.mark.parametrize(
    "how", ["trimmed as text", "synced from an exported file", "whole, before its steps came"]
)
@pytest.mark.asyncio
async def test_a_message_kept_before_with_the_same_text_is_filled_in(
    real_archive, how: str
) -> None:
    """庫裡已有文字相同的同一則：補成整則，不多一份；只有它有的欄位、它的上一則與時間照舊."""
    asked, reply = whole_messages()
    text = {key: reply[key] for key in ("id", "role", "content", "timestamp")}
    exported = {**text, "parentId": "ask", "childrenIds": ["next"], "models": ["m"]}
    without_steps = {key: value for key, value in expected_whole(reply).items() if key != "steps"}
    earlier = {
        "trimmed as text": {"messages": [text]},
        "synced from an exported file": {"chat": {"history": {"messages": {"reply": exported}}}},
        "whole, before its steps came": {"messages": [without_steps]},
    }[how]
    sync = sliding.get_manager().get_legacy_sync_service()
    payload = [{"id": "sess-1", "title": "t", **earlier}]
    assert sync.archive_payload(DEBUG_IDENTITY, payload, "x.json") == 1
    before = _archived(real_archive)["reply"]
    assert "steps" not in before
    svc, session = SlidingWindowService(), _whole_session(asked, reply)

    assert await _trim(svc, session, _UNKNOWN, _UNKNOWN, _SAVED) == [False, False, True]

    rows = _archived(real_archive)
    whole = expected_whole(reply, archived_cut="trim")
    assert rows["reply"] == {**before, **whole, "parentId": before["parentId"]}
    assert rows["ask"] == expected_whole(asked, archived_cut="trim")
    assert not [row_id for row_id in rows if "~v" in row_id]


@pytest.mark.asyncio
async def test_a_message_changed_between_two_trims_is_kept_once_more(real_archive) -> None:
    """兩次剪裁之間內容改了：原本那份不動，另存一份整則的；再剪幾次都不會再多."""
    svc = SlidingWindowService()
    asked, reply = whole_messages()
    assert await _trim(svc, _whole_session(asked, reply), _UNKNOWN) == [False]
    changed = {**reply, "content": "it is a dog", "thinking": "second thought"}

    session = _whole_session(asked, changed)
    assert await _trim(svc, session, _UNKNOWN, _UNKNOWN, _SAVED) == [False, False, True]

    rows = _archived(real_archive)
    assert rows["reply"] == expected_whole(reply, archived_cut="trim")
    (version,) = [row_id for row_id in rows if row_id.startswith("reply~v")]
    assert rows[version] == expected_whole(
        changed, id=version, version_of="reply", archived_cut="trim"
    )


_CLASHING = {
    "title": "node title", "agent_id": "someone else", "metadata": {"a": 1}, "parent_id": "p",
    "filename": "f.json", "messages": [1], "chat": {"messages": []}, "history": {},
    "exported_at": 5, "updated_at": 6,
}


@pytest.mark.asyncio
async def test_fields_named_like_columns_are_kept_and_do_not_change_the_columns(
    real_archive,
) -> None:
    asked, reply = whole_messages()
    clashing = {**reply, **_CLASHING}

    assert await _trim(SlidingWindowService(), _whole_session(asked, clashing), _SAVED) == [True]

    assert _archived(real_archive)["reply"] == expected_whole(clashing, archived_cut="trim")
    with contextlib.closing(_sqlite3.connect(real_archive / "legacy_history.db")) as conn:
        sessions = conn.execute("SELECT id, agent_id, title FROM sessions").fetchall()
    assert sessions == [("sess-1", "DebugAgent", "Test")]


@pytest.mark.asyncio
async def test_several_large_images_do_not_stop_the_trim(real_archive) -> None:
    asked, reply = whole_messages()
    image = "data:image/png;base64," + "B" * 4_000_000
    asked["attachments"] = [{"type": "image", "url": f"{image}{i}"} for i in range(4)]

    assert await _trim(SlidingWindowService(), _whole_session(asked, reply), _SAVED) == [True]

    assert _archived(real_archive)["ask"] == expected_whole(asked, archived_cut="trim")


@pytest.mark.asyncio
async def test_values_json_cannot_hold_are_kept_as_text(real_archive) -> None:
    """存檔讀出來的都能轉成 JSON；萬一有不能轉的，存成文字、照常剪，不會因此永遠剪不了."""
    asked, reply = whole_messages()
    when = datetime(2026, 5, 13, tzinfo=UTC)
    reply["odd"] = {"when": when, "raw": b"\x00\xff", "path": Path("a")}

    assert await _trim(SlidingWindowService(), _whole_session(asked, reply), _SAVED) == [True]

    kept = {"when": str(when), "raw": str(b"\x00\xff"), "path": "a"}
    assert _archived(real_archive)["reply"] == expected_whole(
        reply, odd=kept, archived_cut="trim"
    )


@pytest.mark.asyncio
async def test_the_log_has_the_size_and_none_of_the_content(real_archive, caplog) -> None:
    """記下這次存了多少位元組（中文算實際的位元組），內容一個字都不記."""
    asked, reply = whole_messages()
    reply["thinking"] = "UNSEEN" + "想" * 10_000

    with caplog.at_level("INFO"):
        assert await _trim(SlidingWindowService(), _whole_session(asked, reply), _SAVED) == [True]

    (line,) = [r.getMessage() for r in caplog.records if "archived" in r.getMessage()]
    found = re.search(r"archived (\d+) msgs \((\d+) bytes\)", line)
    assert found is not None
    rows = _archived(real_archive)
    stored = sum(len(json.dumps(row, ensure_ascii=False).encode()) for row in rows.values())
    assert int(found[1]) == len(rows)
    assert stored <= int(found[2]) <= stored + 1_000  # 只多外層的 id、標題與時間
    assert UNSEEN not in caplog.text
    assert "it is a cat" not in caplog.text
    assert "想" not in caplog.text


# ── 沒走的版本也留著（ADR-0264 修訂）：剪完「存檔裡的＋舊對話庫裡的」等於剪之前的全部 ────


def _conversations(directory: Path) -> dict[str, list[str]]:
    """舊對話庫裡每段對話有哪些訊息（照存進去的先後）."""
    with contextlib.closing(_sqlite3.connect(directory / "legacy_history.db")) as conn:
        rows = conn.execute("SELECT session_id, id FROM messages ORDER BY rowid").fetchall()
    out: dict[str, list[str]] = {}
    for session_id, message_id in rows:
        out.setdefault(session_id, []).append(message_id)
    return out


@pytest.mark.asyncio
async def test_after_a_trim_every_message_is_still_somewhere(real_archive) -> None:
    session = _with_branches()
    before = copy.deepcopy(session["messages"])
    (beat,) = [key for key, node in before["messages"].items() if node["content"] == "beat"]
    saved: list[dict] = []

    assert await _trim(SlidingWindowService(), session, _SAVED, saved=saved) == [True]

    (kept,) = saved
    stored = _conversations(real_archive)
    trunk = [f"m{index}" for index in range(8)]
    assert stored == {
        "sess-1": trunk, "sess-1~branches": ["old-version", "root2", "orphan", beat]
    }
    assert set(kept["messages"]) == {"m8", "m9", "m10", "m11", "new-version"}
    everything = [*kept["messages"], *(mid for ids in stored.values() for mid in ids)]
    assert sorted(everything) == sorted(before["messages"])
    assert kept["messages"]["m10"]["childrenIds"] == ["m11", "new-version"]
    assert kept["currentId"] == "m11"
    with contextlib.closing(_sqlite3.connect(real_archive / "legacy_history.db")) as conn:
        titles = dict(conn.execute("SELECT id, title FROM sessions").fetchall())
    assert titles == {"sess-1": "Test", "sess-1~branches": "（沒走的版本）Test"}
    assert _archived(real_archive)["old-version"] == expected_whole(
        before["messages"]["old-version"], archived_cut="trim",
        timestamp=_archived(real_archive)["old-version"]["timestamp"],
    )


@pytest.mark.asyncio
async def test_an_unknown_save_then_another_trim_adds_no_row(real_archive) -> None:
    session, svc = _with_branches(), SlidingWindowService()
    assert await _trim(svc, session, _UNKNOWN) == [False]
    first = _archived(real_archive)
    assert await _trim(svc, session, _UNKNOWN, _SAVED) == [False, True]
    assert _archived(real_archive) == first


@pytest.mark.asyncio
async def test_what_a_message_gained_after_an_unsaved_trim_is_kept_too(real_archive) -> None:
    """歸檔好了、對話沒存回，那兩則後來多了步驟與附件再剪：這時樹裡沒有了，庫裡要有."""
    session, svc = _with_branches(), SlidingWindowService()
    assert await _trim(svc, session, _UNKNOWN) == [False]
    first = _archived(real_archive)
    nodes = session["messages"]["messages"]
    nodes["m1"]["steps"] = [{"id": "late"}]
    nodes["old-version"]["attachment"] = {"type": "image", "url": "data:image/png;base64,AA"}

    assert await _trim(svc, session, _SAVED) == [True]

    after = _archived(real_archive)
    assert after.pop("m1") == {**first.pop("m1"), "steps": [{"id": "late"}]}
    assert after.pop("old-version") == {
        **first.pop("old-version"), "attachment": nodes["old-version"]["attachment"]
    }
    assert after == first


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["m1", "old-version"])
@pytest.mark.parametrize("time", [{"timestamp": 10**19}, {"createdAt": 1e300}], ids=str)
async def test_a_time_sqlite_cannot_store_does_not_stop_the_trim(
    real_archive, key: str, time: dict
) -> None:
    """時間大到存不進資料庫的一則（主線或分支）：照樣剪，存最大的那個數，不能整段一直剪不了."""
    session = _with_branches()
    session["messages"]["messages"][key].update(time)
    assert await _trim(SlidingWindowService(), session, _SAVED) == [True]
    assert _archived(real_archive)[key]["timestamp"] == 2**63 - 1


@pytest.mark.asyncio
async def test_two_trims_with_the_heartbeat_between_them_lose_nothing(real_archive) -> None:
    """剪完、心跳接上兩輪、再剪一次：主線、目前位置、留下的分支都對，每一則都還在."""
    session, svc, saved = _with_branches(), SlidingWindowService(), []
    assert await _trim(svc, session, _SAVED, saved=saved) == [True]
    tree = saved[-1]
    for role in ("user", "assistant", "user", "assistant"):
        TreeMessageManager.append_node(tree, role, f"beat {role}")
    everything = {*session["messages"]["messages"], *tree["messages"]}
    trunk = trunk_places(tree)[0]
    assert trunk[:4] == ["m8", "m9", "m10", "m11"]

    assert await _trim(svc, {**session, "messages": tree}, _SAVED, saved=saved) == [True]

    kept = saved[-1]
    assert trunk_places(kept)[0] == trunk[4:]
    assert set(kept["messages"]) == set(trunk[4:])
    assert kept["currentId"] == tree["currentId"]
    stored = _conversations(real_archive)
    assert stored["sess-1"] == [f"m{index}" for index in range(12)]
    assert stored["sess-1~branches"][-1] == "new-version"
    assert everything == {*kept["messages"], *stored["sess-1"], *stored["sess-1~branches"]}


def test_split_by_tokens_costs_what_is_sent(monkeypatch):
    """token 照送出時的樣子估（含工具紀錄，ADR-0319），切的仍是存檔那串."""
    monkeypatch.setattr(
        "src.services.sliding_window_service.estimate_messages_tokens",
        lambda msgs, model: sum(20 if m.get("sent") else 10 for m in msgs),
    )
    svc = SlidingWindowService()
    msgs = _msgs(*(["user", "assistant"] * 6))
    sent = [{**m, "sent": True} for m in msgs]
    cfg = _cfg_pct(target_floor_pct=30, min_keep_pairs=1)
    _, kept = svc.compute_split_by_tokens(msgs, "", window=200, config=cfg)
    _, kept_sent = svc.compute_split_by_tokens(msgs, "", window=200, config=cfg, sent=sent)
    assert svc.count_rounds(kept) == 3
    assert svc.count_rounds(kept_sent) == 1  # 每對 40：預算 60 只放得下一對
    assert not any("sent" in m for m in kept_sent)


def _linear_with_steps() -> list[dict]:
    linear = _msgs("user", "assistant", "user", "assistant")
    linear[1]["steps"] = [{"id": "s", "tool": "search", "status": "success", "result": "found"}]
    return linear


@pytest.mark.asyncio
@pytest.mark.parametrize("total", [0, 10**9], ids=["below", "above"])
async def test_the_local_estimate_counts_the_tool_records(monkeypatch, total):
    """沒有權威用量時，估算與切點都看含工具紀錄的那份（ADR-0319）；存檔那串不變."""
    svc = SlidingWindowService()
    seen: dict = {}

    def current_total(linear, model):
        seen["total"] = linear
        return total

    def split(messages, model, window, config, current_total=None, sent=None):
        seen["split"] = (messages, sent)
        return ([], list(messages))

    monkeypatch.setattr(svc, "_current_total_tokens", current_total)
    monkeypatch.setattr(svc, "compute_split_by_tokens", split)
    monkeypatch.setattr(sliding, "get_home_window", lambda _m: 1000)
    linear = _linear_with_steps()
    with (
        patch.object(svc, "load_config", return_value=SlidingWindowConfig(enabled=True)),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(_make_session(linear), "before")
        )
        assert await svc.check_and_trim(DEBUG_IDENTITY, "sess-records") is False
    assert seen["total"][1]["content"].startswith(TOOL_RECORD_HEADER)
    if total:
        messages, sent = seen["split"]
        assert [m["content"] for m in messages] == [m["content"] for m in linear]
        assert sent[1]["content"].startswith(TOOL_RECORD_HEADER)
    else:  # 用量沒到觸發點：連切點都不算
        assert "split" not in seen


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "trims"), [("claude-opus-4-8", True),
                                              ("gemini-2.5-pro", False)])
async def test_home_trim_uses_home_window_for_claude_1m(monkeypatch, model, trims):
    """Claude 1M 型號的家對話照 200K 剪（ADR-0369）：185K 時剪，同樣的量換成 Gemini 不剪."""
    svc = SlidingWindowService()
    windows: list[int] = []

    def split(messages, _model, window, config, current_total=None, sent=None):
        windows.append(window)
        return ([], list(messages))

    monkeypatch.setattr(svc, "_current_total_tokens", lambda _linear, _model: 185_000)
    monkeypatch.setattr(svc, "_resolve_model", staticmethod(lambda _linear: model))
    monkeypatch.setattr(svc, "_check_model_cooldown", lambda _sid, _model: False)
    monkeypatch.setattr(svc, "compute_split_by_tokens", split)
    with (
        patch.object(svc, "load_config", return_value=SlidingWindowConfig(enabled=True)),
        patch("src.services.sliding_window_service.session_service") as mock_ss,
        patch("src.utils.config_utils.read_config_json", return_value=None),
    ):
        mock_ss.read_persistence_snapshot = AsyncMock(
            return_value=SessionSnapshot(_make_session(_linear_with_steps()), "before")
        )
        await svc.check_and_trim(DEBUG_IDENTITY, f"sess-home-{model}")
    assert windows == ([200_000] if trims else [])

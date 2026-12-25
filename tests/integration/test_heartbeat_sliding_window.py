"""Integration tests for Heartbeat PostHeartbeat sliding-window hook (TDD — RED first).

Verifies that:
1. Sub-sessions never trigger check_and_trim.
2. Home sessions trigger check_and_trim after all pulses complete.
3. check_and_trim is called with the correct identity and session_id.
4. Heartbeat is not affected if the sliding-window hook raises an exception.

Tests invoke _process_heartbeat_loop directly with all dependencies mocked to
avoid real I/O. Only DebugAgent is used as identity; no production data is touched.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.sliding_window import SlidingWindowConfig
from src.routers.heartbeat import _process_heartbeat_loop
from src.services import destructive_ops
from src.services.sliding_window_service import SlidingWindowService

DEBUG_IDENTITY = AgentIdentity.for_role(agent_id="DebugAgent", role="Debugger", is_human=False)
_SESSION_ID = "home_DebugAgent_test"


def _make_ctx() -> PipelineContext:
    return PipelineContext(
        agent_id="DebugAgent",
        session_id=_SESSION_ID,
        auth_level="SafeAuto",
        enable_autonomy=True,
    )


def _patch_pulse(turns: int = 1):
    """Patch _execute_single_pulse to return a fixed turn count without real I/O."""
    return patch(
        "src.routers.heartbeat._execute_single_pulse",
        new=AsyncMock(return_value=turns),
    )


def _patch_health():
    """Patch model health check to be a no-op."""
    return patch(
        "src.routers.heartbeat.model_manager.check_models_health",
        new=AsyncMock(),
    )


# ── Sub-session: no sliding-window ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_sub_session_does_not_trigger_check_and_trim():
    """When is_home_mode=False, check_and_trim must NOT be called."""
    with (
        _patch_pulse(),
        _patch_health(),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            new=AsyncMock(return_value=False),
        ) as mock_trim,
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID,
            identity=DEBUG_IDENTITY,
            model_override=None,
            ctx=_make_ctx(),
            pulse_count=1,
            pulse_slots=1,
            t0=0.0,
            init_prompt="test",
            is_home_mode=False,  # ← sub-session
        )

    mock_trim.assert_not_called()


# ── Home session: sliding-window runs ──────────────────────────────────────


@pytest.mark.asyncio
async def test_home_session_triggers_check_and_trim():
    """When is_home_mode=True, check_and_trim must be called after all pulses."""
    with (
        _patch_pulse(),
        _patch_health(),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            new=AsyncMock(return_value=False),
        ) as mock_trim,
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID,
            identity=DEBUG_IDENTITY,
            model_override=None,
            ctx=_make_ctx(),
            pulse_count=1,
            pulse_slots=1,
            t0=0.0,
            init_prompt="test",
            is_home_mode=True,  # ← home session
        )

    mock_trim.assert_awaited_once()
    assert mock_trim.await_args.args[:2] == (DEBUG_IDENTITY, _SESSION_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("busy", "trims"),
    [((True, True), 0), ((False, True), 1), ((True, False), 1)],
    ids=["every_pulse_skipped", "last_pulse_skipped", "first_pulse_skipped"],
)
async def test_a_busy_home_is_not_trimmed(busy: tuple[bool, ...], trims: int):
    """禁令 28：有一輪正在跑時不剪；沒有整個略過的，剪裁每一步之前再問一次還忙不忙."""
    answers = list(busy)
    with (
        _patch_pulse(),
        _patch_health(),
        patch("src.routers.heartbeat.asyncio.sleep", new=AsyncMock()),
        patch(
            "src.routers.heartbeat.stream_buffer_service.is_busy",
            side_effect=lambda _sid, *, incognito: not incognito and (
                answers.pop(0) if answers else busy[-1]),
        ),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            new=AsyncMock(return_value=False),
        ) as mock_trim,
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID, identity=DEBUG_IDENTITY, model_override=None,
            ctx=_make_ctx(), pulse_count=2, pulse_slots=1, t0=0.0, init_prompt="",
            is_home_mode=True,
        )
        assert mock_trim.await_count == trims
        if trims:
            abandon = mock_trim.await_args.args[2]
            assert abandon(None) is busy[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sizes", "handed"), [((40_000, 90_000), 90_000), ((40_000, None), 0)],
    ids=["last_pulse_counts", "last_pulse_reported_nothing"],
)
async def test_a_pulse_does_not_reuse_the_last_opening(sizes: tuple, handed: int):
    """各脈衝共用 ctx：剪裁拿最後一個脈衝開頭送出多少；它沒寫就是 0，不留上一個的（B5a）."""
    ctx = _make_ctx()
    left = list(sizes)

    async def _pulse(*_args, **_kwargs):
        size = left.pop(0)
        if size is not None:  # 主迴圈只在正常結束時寫
            ctx["opening_input_tokens"] = size
        return 1

    with (
        patch("src.routers.heartbeat._execute_single_pulse", side_effect=_pulse),
        patch("src.routers.heartbeat.asyncio.sleep", new=AsyncMock()),
        _patch_health(),
        _patch_trim() as mock_trim,
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID, identity=DEBUG_IDENTITY, model_override=None,
            ctx=ctx, pulse_count=2, pulse_slots=1, t0=0.0, init_prompt="", is_home_mode=True,
        )
    assert mock_trim.await_args.kwargs == {"opening": handed}


@pytest.mark.asyncio
async def test_check_and_trim_called_with_correct_args():
    """check_and_trim receives the correct identity and session_id."""
    captured: list[tuple] = []

    async def _fake_trim(identity, session_id, _abandon, *, opening):
        captured.append((identity, session_id))
        return False

    with (
        _patch_pulse(turns=3),
        _patch_health(),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            side_effect=_fake_trim,
        ),
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID,
            identity=DEBUG_IDENTITY,
            model_override=None,
            ctx=_make_ctx(),
            pulse_count=2,
            pulse_slots=1,
            t0=0.0,
            init_prompt="test",
            is_home_mode=True,
        )

    assert len(captured) == 1
    used_identity, used_session_id = captured[0]
    assert used_identity.agent_id == "DebugAgent"
    assert used_session_id == _SESSION_ID


@pytest.mark.asyncio
async def test_check_and_trim_called_after_all_pulses():
    """check_and_trim must fire AFTER all pulses complete, not during."""
    call_order: list[str] = []

    async def _fake_pulse(*args, **kwargs):
        call_order.append("pulse")
        return 1

    async def _fake_trim(identity, session_id, _abandon, *, opening):
        call_order.append("trim")
        return False

    with (
        patch("src.routers.heartbeat._execute_single_pulse", side_effect=_fake_pulse),
        _patch_health(),
        patch("src.routers.heartbeat.asyncio.sleep", new=AsyncMock()),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            side_effect=_fake_trim,
        ),
    ):
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID,
            identity=DEBUG_IDENTITY,
            model_override=None,
            ctx=_make_ctx(),
            pulse_count=3,
            pulse_slots=1,
            t0=0.0,
            init_prompt="test",
            is_home_mode=True,
        )

    # All 3 pulses must run before trim
    assert call_order == ["pulse", "pulse", "pulse", "trim"]


# ── Hook failure isolation ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_hook_failure_does_not_fail_heartbeat():
    """If check_and_trim raises, _process_heartbeat_loop must complete normally."""
    with (
        _patch_pulse(),
        _patch_health(),
        patch(
            "src.routers.heartbeat.sliding_window_service.check_and_trim",
            side_effect=RuntimeError("simulated hook failure"),
        ),
    ):
        # Must not raise
        await _process_heartbeat_loop(
            final_session_id=_SESSION_ID,
            identity=DEBUG_IDENTITY,
            model_override=None,
            ctx=_make_ctx(),
            pulse_count=1,
            pulse_slots=1,
            t0=0.0,
            init_prompt="test",
            is_home_mode=True,
        )


# ── Window disabled ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_window_disabled_trim_not_called_with_trim_result():
    """When config.enabled=False, check_and_trim returns False (no-op)."""
    svc = SlidingWindowService()
    cfg = SlidingWindowConfig(enabled=False, keep_rounds=2, upper_limit_rounds=3)
    with patch.object(svc, "load_config", return_value=cfg):
        result = await svc.check_and_trim(DEBUG_IDENTITY, "any-session")
    assert result is False


# ── 前情維護的排程（3d PR 2b，ADR-0307；禁令 28 同兩處）──────────

_SCHEDULE = "src.routers.heartbeat.home_handover.schedule"
_IS_SOUL = "src.routers.heartbeat.soul_service.is_toukasoul"


async def _run_loop(*, is_home: bool = True, pulse_count: int = 1) -> None:
    await _process_heartbeat_loop(
        final_session_id=_SESSION_ID,
        identity=DEBUG_IDENTITY,
        model_override=None,
        ctx=_make_ctx(),
        pulse_count=pulse_count,
        pulse_slots=1,
        t0=0.0,
        init_prompt="test",
        is_home_mode=is_home,
    )


def _patch_trim():
    return patch(
        "src.routers.heartbeat.sliding_window_service.check_and_trim",
        new=AsyncMock(return_value=False),
    )


@pytest.fixture(autouse=True)
def _heartbeats_of_a_soul(monkeypatch: pytest.MonkeyPatch) -> None:
    """這個檔的心跳都當成靈魂的；不是靈魂的有專門的測試。"""
    monkeypatch.setattr(_IS_SOUL, lambda _identity: True)


@pytest.mark.asyncio
async def test_a_heartbeat_of_a_non_soul_schedules_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_IS_SOUL, lambda _identity: False)
    with _patch_pulse(), _patch_health(), _patch_trim(), patch(_SCHEDULE) as schedule:
        await _run_loop()
    schedule.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_home", [True, False], ids=["home", "child"])
async def test_a_finished_pulse_schedules_maintenance(is_home: bool):
    with _patch_pulse(), _patch_health(), _patch_trim(), patch(_SCHEDULE) as schedule:
        await _run_loop(is_home=is_home)
    schedule.assert_called_once_with(DEBUG_IDENTITY, channel=_SESSION_ID)  # 頻道就順便回報


@pytest.mark.asyncio
async def test_maintenance_is_scheduled_once_the_heartbeat_has_ended():
    """排的時候這次心跳已經拿掉登記：維護才不會以為舊家還在跑。"""
    seen: list[bool] = []

    def _record(identity: AgentIdentity, **_kwargs: object) -> None:
        seen.append(_SESSION_ID in destructive_ops.running_heartbeats(identity))

    with _patch_pulse(), _patch_health(), _patch_trim(), patch(_SCHEDULE, side_effect=_record):
        await _run_loop()
    assert seen == [False]


@pytest.mark.asyncio
async def test_no_finished_pulse_schedules_nothing():
    with (
        _patch_pulse(turns=None),
        _patch_health(),
        _patch_trim(),
        patch(_SCHEDULE) as schedule,
    ):
        await _run_loop()
    schedule.assert_not_called()


@pytest.mark.asyncio
async def test_a_failure_after_a_finished_pulse_still_schedules():
    pulses = AsyncMock(side_effect=[1, RuntimeError("boom")])
    with (
        patch("src.routers.heartbeat._execute_single_pulse", new=pulses),
        patch("src.routers.heartbeat.asyncio.sleep", new=AsyncMock()),
        patch("src.routers.heartbeat.session_service.append_message_to_session", new=AsyncMock()),
        _patch_health(),
        _patch_trim(),
        patch(_SCHEDULE) as schedule,
    ):
        await _run_loop(pulse_count=2)
    schedule.assert_called_once_with(DEBUG_IDENTITY, channel=_SESSION_ID)


@pytest.mark.asyncio
async def test_a_reset_during_the_heartbeat_schedules_nothing():
    async def _pulse(*_args, **_kwargs):
        destructive_ops.hold(DEBUG_IDENTITY)
        return 1

    with (
        patch("src.routers.heartbeat._execute_single_pulse", side_effect=_pulse),
        _patch_health(),
        _patch_trim(),
        patch(_SCHEDULE) as schedule,
    ):
        try:
            await _run_loop()
        finally:
            destructive_ops.release(DEBUG_IDENTITY)
    schedule.assert_not_called()

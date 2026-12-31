"""本機小幫手通道（ADR-0312）：佇列、期限、兩段確認、換配對。

全部用假時鐘與假小幫手，不連任何東西。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from src.models.local_bridge import (
    MAX_JOB_RESULT_BYTES,
    MAX_PICTURE_RESULT_BYTES,
    LocalDecision,
    LocalJobResult,
)
from src.services import local_bridge as module
from src.services.local_bridge import LocalBridge, host_mount_roots

GENERATION = 1
OK = LocalJobResult(status="ok", data={"done": True})
REFUSED = LocalJobResult(status="refused", code="rejected")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def bridge(clock: Clock) -> LocalBridge:
    return LocalBridge(clock=clock, check_interval=0.001)


async def _poll(bridge: LocalBridge, generation: int = GENERATION):
    return await bridge.poll(generation, "1.0", hold=0)


async def _start(bridge: LocalBridge, action: str = "read", **more: object) -> asyncio.Task:
    task = asyncio.create_task(bridge.submit(action, {"path": "a", **more}, "Soul"))
    await asyncio.sleep(0)
    return task


async def _finish(task: asyncio.Task) -> LocalJobResult:
    return await asyncio.wait_for(task, 2)


async def _advance_online(bridge: LocalBridge, clock: Clock, seconds: float) -> None:
    """往前走時間，途中持續 poll，小幫手算在線。"""
    step = module.ONLINE_WINDOW_SECONDS / 2
    remaining = seconds
    while remaining > 0:
        clock.now += min(step, remaining)
        remaining -= step
        await _poll(bridge)
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_offline_submit_is_refused_and_queues_nothing(bridge: LocalBridge) -> None:
    result = await bridge.submit("read", {"path": "a"}, "Soul")
    assert (result.status, result.code) == ("error", module.CODE_OFFLINE)
    response = await _poll(bridge)
    assert response is not None and response.job is None


@pytest.mark.asyncio
async def test_job_round_trip(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.action == "read"
    assert response.job.args == {"path": "a"}
    assert response.job.requester == "Soul"
    assert bridge.deliver(response.job.id, GENERATION, OK) is True
    assert await _finish(task) == OK


@pytest.mark.asyncio
async def test_a_job_is_handed_out_only_once(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge)
    first = await _poll(bridge)
    second = await _poll(bridge)
    assert first is not None and first.job is not None
    assert second is not None and second.job is None
    bridge.deliver(first.job.id, GENERATION, OK)
    await _finish(task)


@pytest.mark.asyncio
async def test_queue_limit(bridge: LocalBridge) -> None:
    await _poll(bridge)
    tasks = [await _start(bridge) for _ in range(module.MAX_PENDING_JOBS)]
    result = await bridge.submit("read", {"path": "a"}, "Soul")
    assert (result.status, result.code) == ("error", module.CODE_BUSY)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_read_times_out(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge)
    await _advance_online(bridge, clock, module.READ_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_TIMED_OUT)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create_file", "create_folder"])
async def test_a_create_that_was_handed_over_is_unknown_on_timeout(
    bridge: LocalBridge, clock: Clock, action: str
) -> None:
    await _poll(bridge)
    task = await _start(bridge, action)
    await _poll(bridge)
    await _advance_online(bridge, clock, module.READ_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
async def test_a_create_that_was_handed_over_is_unknown_when_the_helper_vanishes(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge)
    task = await _start(bridge, "create_file")
    await _poll(bridge)
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
async def test_a_create_never_handed_over_times_out_plainly(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge)
    task = await _start(bridge, "create_file")
    await asyncio.sleep(0)
    bridge._queue.clear()
    await _advance_online(bridge, clock, module.READ_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_TIMED_OUT)


@pytest.mark.asyncio
async def test_helper_decides_before_touka_stops_waiting(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decide_within == pytest.approx(
        module.DECISION_WAIT_SECONDS - module.HELPER_DECISION_MARGIN_SECONDS
    )
    assert response.job.decide_within < module.DECISION_WAIT_SECONDS
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_propose_without_decision_changes_nothing(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    await _poll(bridge)
    await _advance_online(bridge, clock, module.DECISION_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_NO_DECISION)


@pytest.mark.asyncio
async def test_confirm_switches_to_execution_deadline(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    await _advance_online(bridge, clock, module.DECISION_WAIT_SECONDS - 10)
    assert bridge.confirm(response.job.id, GENERATION) is True
    await _advance_online(bridge, clock, module.EXECUTION_WAIT_SECONDS - 20)
    assert not task.done()
    assert bridge.deliver(response.job.id, GENERATION, OK) is True
    assert await _finish(task) == OK


@pytest.mark.asyncio
async def test_touka_waits_longer_than_the_helper_executes() -> None:
    assert module.EXECUTION_WAIT_SECONDS > module.HELPER_EXECUTION_LIMIT_SECONDS


@pytest.mark.asyncio
async def test_timeout_after_confirm_is_unknown(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    bridge.confirm(response.job.id, GENERATION)
    await _advance_online(bridge, clock, module.EXECUTION_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
async def test_confirm_refused_cases(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    assert bridge.confirm("unknown", GENERATION) is False

    read = await _start(bridge, "read")
    read_job = (await _poll(bridge)).job
    assert bridge.confirm(read_job.id, GENERATION) is False
    bridge.deliver(read_job.id, GENERATION, OK)
    await _finish(read)

    propose = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    assert bridge.confirm(job.id, GENERATION + 1) is False
    assert bridge.confirm(job.id, GENERATION) is True
    assert bridge.confirm(job.id, GENERATION) is False
    bridge.deliver(job.id, GENERATION, OK)
    await _finish(propose)

    expired = await _start(bridge, "propose")
    expired_job = (await _poll(bridge)).job
    clock.now += module.DECISION_WAIT_SECONDS + 1
    assert bridge.confirm(expired_job.id, GENERATION) is False
    await _poll(bridge)
    await _finish(expired)


@pytest.mark.asyncio
async def test_confirm_refused_for_a_job_not_handed_out(
    bridge: LocalBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module.secrets, "token_urlsafe", lambda _size: "known-id")
    await _poll(bridge)
    task = await _start(bridge, "propose")
    assert bridge.confirm("known-id", GENERATION) is False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_only_the_read_that_asked_may_send_a_picture_back(bridge: LocalBridge) -> None:
    """換過配對的也不放寬（ADR-0399）；其他幾種從端點測。"""
    await _poll(bridge)
    task = await _start(bridge, "read", pictures=True)
    job = (await _poll(bridge)).job
    picture = LocalJobResult(status="ok", data={"picture": "AAAA", "size": 3})
    assert bridge.result_limit(job.id, GENERATION, picture) == MAX_PICTURE_RESULT_BYTES
    assert bridge.result_limit(job.id, GENERATION + 1, picture) == MAX_JOB_RESULT_BYTES
    assert bridge.result_limit(job.id, GENERATION, OK) == MAX_JOB_RESULT_BYTES
    task.cancel()


async def test_deliver_refused_cases(bridge: LocalBridge) -> None:
    await _poll(bridge)
    assert bridge.deliver("unknown", GENERATION, OK) is False

    task = await _start(bridge)
    job = (await _poll(bridge)).job
    assert bridge.deliver(job.id, GENERATION + 1, OK) is False
    assert bridge.deliver(job.id, GENERATION, OK) is True
    assert bridge.deliver(job.id, GENERATION, OK) is False
    await _finish(task)


@pytest.mark.asyncio
async def test_propose_success_requires_confirm(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    assert bridge.deliver(job.id, GENERATION, OK) is False
    assert bridge.deliver(job.id, GENERATION, REFUSED) is True
    assert await _finish(task) == REFUSED


@pytest.mark.asyncio
async def test_cancelled_job_reaches_helper_and_cannot_be_confirmed(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    response = await _poll(bridge)
    assert response is not None and response.cancelled == [job.id]
    assert bridge.confirm(job.id, GENERATION) is False
    assert (await _poll(bridge)).cancelled == []


@pytest.mark.asyncio
async def test_cancel_after_confirm_still_tells_helper(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    bridge.confirm(job.id, GENERATION)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert (await _poll(bridge)).cancelled == [job.id]


@pytest.mark.asyncio
async def test_new_generation_voids_waiting_poll_and_jobs(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5))
    await asyncio.sleep(0)

    bridge.invalidate(GENERATION + 1)

    assert await asyncio.wait_for(waiting, 2) is None
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_PAIRING_CHANGED)
    assert bridge.online is False
    assert bridge.confirm(job.id, GENERATION + 1) is False


@pytest.mark.asyncio
async def test_new_generation_during_a_confirmed_list_is_unknown(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    assert bridge.confirm(job.id, GENERATION) is True

    bridge.invalidate(GENERATION + 1)

    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
async def test_new_generation_during_a_handed_over_create_is_unknown(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "create_file")
    await _poll(bridge)

    bridge.invalidate(GENERATION + 1)

    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
async def test_a_pairing_change_with_the_same_number_voids_a_waiting_poll(
    bridge: LocalBridge,
) -> None:
    """配對檔不見重建時，世代號可能剛好和舊的一樣。"""
    await _poll(bridge)
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5))
    await asyncio.sleep(0)

    bridge.invalidate(GENERATION)

    response = await asyncio.wait_for(waiting, 2)
    assert response is not None and response.job is None
    assert bridge.online is False


@pytest.mark.asyncio
async def test_a_generation_that_went_backwards_is_accepted(bridge: LocalBridge) -> None:
    """配對檔不見重建時世代號會歸零，新的配對要連得上。"""
    await _poll(bridge, GENERATION + 4)
    bridge.invalidate(GENERATION)
    assert await _poll(bridge, GENERATION) is not None
    assert await _poll(bridge, GENERATION + 4) is None


@pytest.mark.asyncio
async def test_a_very_long_requester_does_not_break_polling(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = asyncio.create_task(bridge.submit("read", {"path": "a"}, "x" * 500))
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert len(response.job.requester) == module.MAX_REQUESTER_CHARS
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_new_generation_keeps_new_jobs_from_old_poll(bridge: LocalBridge) -> None:
    await _poll(bridge)
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5))
    await asyncio.sleep(0)
    bridge.invalidate(GENERATION + 1)
    await _poll(bridge, GENERATION + 1)
    task = await _start(bridge)
    assert await asyncio.wait_for(waiting, 2) is None
    response = await _poll(bridge, GENERATION + 1)
    assert response is not None and response.job is not None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_old_generation_poll_starts_void(bridge: LocalBridge) -> None:
    await _poll(bridge, GENERATION + 1)
    assert await bridge.poll(GENERATION, "1.0", hold=0) is None


@pytest.mark.asyncio
async def test_later_poll_replaces_earlier_one(bridge: LocalBridge) -> None:
    first = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5))
    await asyncio.sleep(0)
    second = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=0.05))
    await asyncio.sleep(0)
    earlier = await asyncio.wait_for(first, 2)
    assert earlier is not None and earlier.job is None
    await asyncio.wait_for(second, 2)


@pytest.mark.asyncio
async def test_poll_returns_when_a_job_arrives(bridge: LocalBridge) -> None:
    await _poll(bridge)
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5))
    await asyncio.sleep(0)
    task = await _start(bridge)
    response = await asyncio.wait_for(waiting, 2)
    assert response is not None and response.job is not None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_online_window(bridge: LocalBridge, clock: Clock) -> None:
    assert bridge.online is False
    await _poll(bridge)
    assert bridge.online is True
    assert bridge.helper_version == "1.0"
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    assert bridge.online is False


@pytest.mark.asyncio
async def test_poll_hold_is_shorter_than_docker_stop() -> None:
    assert module.POLL_HOLD_SECONDS <= 5  # Docker 的 10 秒還要留給關機清理
    assert module.ONLINE_WINDOW_SECONDS > module.POLL_HOLD_SECONDS


@pytest.mark.asyncio
async def test_helper_lost_before_confirm(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    await _poll(bridge)
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_OFFLINE)


@pytest.mark.asyncio
async def test_helper_lost_after_confirm_is_unknown(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    job = (await _poll(bridge)).job
    bridge.confirm(job.id, GENERATION)
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.parametrize(
    ("workspace", "data", "expected"),
    [
        ("/srv/workspace", "", []),
        ("../work", "", ["../work"]),
        ("", "./data", ["./data"]),
        ("../work", "../data", ["../work", "../data"]),
        ("/srv/workspace", "./data", ["./data"]),
        ("D:/Work", "", ["D:/Work"]),  # noqa: PATH_LITERAL_SSOT
        ("D:\\Work", "E:\\Data", ["D:\\Work", "E:\\Data"]),  # noqa: PATH_LITERAL_SSOT
        ("/c/Users/me/work", "", ["C:/Users/me/work"]),  # noqa: PATH_LITERAL_SSOT
        ("/mnt/d/Projects", "", ["D:/Projects"]),  # noqa: PATH_LITERAL_SSOT
        ("/run/desktop/mnt/host/e/x", "", ["E:/x"]),  # noqa: PATH_LITERAL_SSOT
        ("/host_mnt/f/x", "", ["F:/x"]),  # noqa: PATH_LITERAL_SSOT
        ("/d", "", ["D:/"]),  # noqa: PATH_LITERAL_SSOT
        ("/app/d/x", "", []),  # noqa: PATH_LITERAL_SSOT
        ("//d/x", "", ["D:/x"]),  # noqa: PATH_LITERAL_SSOT
        ("/d:/x", "", ["D:/x"]),  # noqa: PATH_LITERAL_SSOT
        ("/mnt/host/d/x", "", ["D:/x"]),  # noqa: PATH_LITERAL_SSOT
        ("//server/share", "", []),
        ("  ", "  ", []),
    ],
)
def test_host_mount_roots(workspace: str, data: str, expected: list[str]) -> None:
    assert host_mount_roots(workspace, data) == expected


def test_every_source_passed_in_is_checked() -> None:
    assert host_mount_roots("../work", "/srv/x", "./memory", "") == ["../work", "./memory"]


def test_every_configurable_compose_mount_is_reported() -> None:
    """新增可設定的掛載來源時，要一起回報給小幫手，否則那個資料夾擋不到。"""
    root = Path(__file__).resolve().parents[2]
    sources: set[str] = set()
    for name in ("docker-compose.yml", "docker-compose.ghcr.yml"):
        text = (root / name).read_text(encoding="utf-8")
        sources |= set(re.findall(r'^\s*(?:-|source:)\s*"?\$\{([A-Z_]+)[:}]', text, re.MULTILINE))
    assert sources == {
        "WORKSPACE_ROOT",
        "SANCTUARY_DATA_PATH",
        "MEMORY_SYSTEM_SRC_DIR",
        "HEARTBEAT_CONFIG_DIR",
    }


# --- 預覽與照模式的決定（ADR-0317）---


def _decision_for(job_id: str) -> LocalDecision:
    return LocalDecision(
        nonce="n" * 22,
        digest="a" * 64,
        shown="b" * 64,
        decided_by="yolo",
        signature=(job_id.encode().hex() * 64)[:64],
    )


@pytest.mark.asyncio
async def test_the_decision_is_signed_for_the_job_that_carries_it(bridge: LocalBridge) -> None:
    await _poll(bridge)
    seen: list[str] = []

    def signer(job_id: str) -> LocalDecision:
        seen.append(job_id)
        return _decision_for(job_id)

    task = asyncio.create_task(bridge.submit("propose", {"items": []}, "Soul", signer=signer))
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert seen == [response.job.id]
    assert response.job.decision == _decision_for(response.job.id)
    task.cancel()


@pytest.mark.asyncio
async def test_jobs_without_a_signer_carry_no_decision(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "propose")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decision is None
    task.cancel()


@pytest.mark.asyncio
async def test_a_preview_gets_the_longer_scan_time(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge)
    task = await _start(bridge, "preview")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decide_within == module.PREVIEW_WAIT_SECONDS
    await _advance_online(bridge, clock, module.READ_WAIT_SECONDS + 1)
    assert not task.done()
    await _advance_online(bridge, clock, module.PREVIEW_WAIT_SECONDS)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_TIMED_OUT)


def test_preview_fits_inside_the_one_time_number_lifetime() -> None:
    # 預覽、卡片、審查員都要在小幫手記得那個號碼的時間內做完
    assert module.PREVIEW_WAIT_SECONDS < 540


# --- 開放請求（ADR-0320） ---


@pytest.mark.asyncio
async def test_an_open_request_gives_the_helper_its_window_time(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "request_open")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decide_within == module.OPEN_DECISION_SECONDS
    assert module.OPEN_DECISION_SECONDS < module.OPEN_WAIT_SECONDS
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_open_request_handed_over_is_unknown_on_timeout(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge)
    task = await _start(bridge, "request_open")
    await _poll(bridge)
    await _advance_online(bridge, clock, module.OPEN_DECISION_SECONDS + 1)
    assert not task.done()
    await _advance_online(bridge, clock, module.OPEN_WAIT_SECONDS - module.OPEN_DECISION_SECONDS)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


# --- 一整份工作區設定（ADR-0384） ---


async def _poll_as(bridge: LocalBridge, version: str):
    response = await bridge.poll(GENERATION, version, hold=0)
    assert response is not None
    return response


@pytest.mark.asyncio
async def test_settings_handed_over_are_unknown_on_timeout(
    bridge: LocalBridge, clock: Clock
) -> None:
    """人在小幫手的視窗按的：Touka 不等了也不能說沒有改."""
    await _poll_as(bridge, "0.19.0")
    task = await _start(bridge, "request_workspace")
    response = await _poll_as(bridge, "0.19.0")
    assert response.job is not None
    assert response.job.decide_within == module.WORKSPACE_DECISION_SECONDS
    assert not bridge.confirm(response.job.id, GENERATION)
    await _advance_online(bridge, clock, module.WORKSPACE_DECISION_SECONDS + 1)
    assert not task.done()
    rest = module.WORKSPACE_WAIT_SECONDS - module.WORKSPACE_DECISION_SECONDS
    await _advance_online(bridge, clock, rest)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_RESULT_UNKNOWN)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["0.18.0", "0.18.99", "1.0", "e2e"])
async def test_settings_are_not_handed_to_an_older_helper(
    bridge: LocalBridge, version: str
) -> None:
    """看的是正在輪詢的這一個；後面的工作照樣送，也不會叫它撤回一件沒看過的工作."""
    await _poll_as(bridge, "0.19.0")
    asked, reading = await _start(bridge, "request_workspace"), await _start(bridge)
    response = await _poll_as(bridge, version)
    assert response.job is not None
    assert response.job.action == "read"
    result = await _finish(asked)
    assert (result.status, result.code) == ("error", module.CODE_HELPER_TOO_OLD)
    assert (await _poll_as(bridge, version)).cancelled == []
    assert bridge.deliver(response.job.id, GENERATION, OK)
    await _finish(reading)


@pytest.mark.asyncio
async def test_a_folder_to_make_is_not_handed_to_0_19(bridge: LocalBridge) -> None:
    """送的時候是 0.20.0，來拿的卻換回 0.19.0：它看不懂多的那一格，會說成章不對（ADR-0398）."""
    await _poll_as(bridge, "0.20.0")
    asked = await _start(bridge, "request_workspace", create=True)
    plain = await _start(bridge, "request_workspace")
    response = await _poll_as(bridge, "0.19.0")
    assert response.job is not None
    assert response.job.args == {"path": "a"}
    result = await _finish(asked)
    assert (result.status, result.code) == ("error", module.CODE_HELPER_TOO_OLD)
    assert bridge.deliver(response.job.id, GENERATION, OK)
    await _finish(plain)
    # 新的收得到
    again = await _start(bridge, "request_workspace", create=True)
    response = await _poll_as(bridge, "0.20.0")
    assert response.job is not None
    assert bridge.deliver(response.job.id, GENERATION, OK)
    assert await _finish(again) == OK


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["0.19.0", "0.20.1", "1.0.0"])
async def test_settings_reach_a_new_enough_helper(bridge: LocalBridge, version: str) -> None:
    await _poll_as(bridge, version)
    task = await _start(bridge, "request_workspace")
    response = await _poll_as(bridge, version)
    assert response.job is not None
    assert bridge.deliver(response.job.id, GENERATION, OK)
    assert await _finish(task) == OK


@pytest.mark.asyncio
async def test_an_open_request_never_handed_over_times_out_plainly(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge)
    task = await _start(bridge, "request_open")
    await asyncio.sleep(0)
    bridge._queue.clear()
    await _advance_online(bridge, clock, module.OPEN_WAIT_SECONDS + 1)
    result = await _finish(task)
    assert (result.status, result.code) == ("error", module.CODE_TIMED_OUT)


@pytest.mark.asyncio
async def test_an_open_request_needs_no_confirm(bridge: LocalBridge) -> None:
    await _poll(bridge)
    task = await _start(bridge, "request_open")
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    job_id = response.job.id
    assert not bridge.confirm(job_id, GENERATION)
    assert bridge.deliver(job_id, GENERATION, OK)
    assert (await _finish(task)).data == {"done": True}

"""在使用者電腦上跑程式的通道（ADR-0353 PR 6a）：章、派工、啟動前的確認、一定送得到的停止。

章用小幫手那邊先定好的同一組固定測資；確認的回覆交給真的小幫手程式核對。
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from src.models.local_bridge import (
    LocalJobResult,
    LocalLeaseReport,
    LocalRunAnswer,
    LocalRunConfirm,
    helper_runs_commands,
)
from src.services import local_bridge as module
from src.services.local_bridge import LocalBridge, RunTicket, run_signer
from src.utils.local_bridge_signing import args_digest, sign_run, sign_run_confirm
from touka_local.protocol import Decision, says_start
from touka_local.signing import run_confirm_signature_ok, run_signature_ok

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = bytes(range(32))
NONCE = "n" * 22
HELPER_NONCE = "H" * 22
ARGS = {
    "command": "python -",
    "input": 'print("完成")\n',
    "folder": "ComfyUI",
    "path": "相片/家 2026",
    "subfolder": "",
    "lease": "L" * 22,
    "account": "a" * 64,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}
DIGEST = "26c8a67aa990cd3e9d33f8485566b8c9266bba3fc1e4582b2dce2dac29a3b29b"
SIGNATURE = "81e71841abb423a35a224b82e67f81957ca91f1e73d40de56c38ea201e9a752d"
CONFIRM_BODY = (
    b'{"act":"run_confirm","helper_nonce":"HHHHHHHHHHHHHHHHHHHHHH","job":"job-1",'
    b'"nonce":"nnnnnnnnnnnnnnnnnnnnnn","start":true}'
)
CONFIRM_SIGNATURE = "482704a5cdaa900821bf60fe1ab96fa9441d4646911a9733a7c991898522bbc8"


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


# --- 章 ---


def test_the_stamps_match_the_vectors_the_helper_uses() -> None:
    assert args_digest(ARGS) == DIGEST
    stamp = sign_run(KEY, job_id="job-1", nonce=NONCE, digest=DIGEST, decided_by="auto_review")
    assert stamp == SIGNATURE
    assert sign_run_confirm(KEY, nonce=HELPER_NONCE, body=CONFIRM_BODY) == CONFIRM_SIGNATURE


@pytest.mark.parametrize("decided_by", ["auto_review", "yolo", "helper_prompt"])
def test_the_helper_accepts_what_touka_signs(decided_by: str) -> None:
    signed = run_signer(KEY, ARGS, NONCE, decided_by)("job-9")
    decision = Decision(**signed.model_dump(), shown="")
    assert run_signature_ok(KEY, "job-9", ARGS, decision)
    assert not run_signature_ok(KEY, "job-8", ARGS, decision)
    assert not run_signature_ok(KEY, "job-9", {**ARGS, "input": "x"}, decision)


def test_the_helper_accepts_the_answer_touka_gives() -> None:
    for start in (True, False):
        body = LocalRunAnswer(
            job="job-1", nonce=NONCE, helper_nonce=HELPER_NONCE, start=start
        ).raw()
        stamp = sign_run_confirm(KEY, nonce=HELPER_NONCE, body=body)
        assert run_confirm_signature_ok(KEY, HELPER_NONCE, body, stamp)
        said = says_start(body, job_id="job-1", nonce=NONCE, helper_nonce=HELPER_NONCE)
        assert said is start


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"nonce": NONCE},
        {"nonce": NONCE, "helper_nonce": HELPER_NONCE, "more": 1},
        {"nonce": "n" * 21, "helper_nonce": HELPER_NONCE},
        {"nonce": NONCE, "helper_nonce": "短"},
    ],
)
def test_a_confirm_without_the_exact_numbers_is_refused(body: dict) -> None:
    with pytest.raises(ValueError, match="validation error"):
        LocalRunConfirm.model_validate(body)


@pytest.mark.parametrize(
    ("version", "runs"),
    [
        ("0.17.0", True),
        ("0.18.1", True),
        ("1.0.0", True),
        ("0.16.9", False),
        ("0.9.99", False),
        ("0.17", False),
        ("", False),
        ("0.17.0-beta", False),
        (None, False),
    ],
)
def test_only_helpers_that_check_for_themselves_get_commands(
    version: str | None, runs: bool
) -> None:
    assert helper_runs_commands(version) is runs


# --- 派工與確認 ---


async def _poll(bridge: LocalBridge, generation: int = 1):
    return await bridge.poll(generation, "0.17.0", hold=0)


def _ticket(
    bridge: LocalBridge,
    final: Callable[[str], bool] = lambda _job: True,
    *,
    ready: bool = True,
    before: Callable[[], None] = lambda: None,
) -> RunTicket:
    async def check() -> Callable[[str], bool] | None:
        await asyncio.sleep(0)
        before()
        return final if ready else None

    return RunTicket(nonce=NONCE, check=check)


async def _send(bridge: LocalBridge, ticket: RunTicket) -> tuple[asyncio.Task, str]:
    await _poll(bridge)
    task = asyncio.create_task(
        bridge.submit("run", ARGS, "Soul", signer=run_signer(KEY, ARGS, NONCE, "yolo"), run=ticket)
    )
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.action == "run"
    return task, response.job.id


@pytest.mark.asyncio
async def test_a_command_starts_once_after_touka_says_yes(bridge: LocalBridge) -> None:
    started: list[str] = []
    task, job = await _send(bridge, _ticket(bridge, lambda one: started.append(one) is None))
    assert await bridge.confirm_run(job, 1, NONCE) is True
    assert await bridge.confirm_run(job, 1, NONCE) is False
    assert started == [job]
    assert bridge.deliver(job, 1, LocalJobResult(status="ok", data={"run": "r1"})) is True
    assert (await task).data == {"run": "r1"}


@pytest.mark.asyncio
async def test_two_questions_at_once_get_one_yes(bridge: LocalBridge) -> None:
    task, job = await _send(bridge, _ticket(bridge))
    answers = await asyncio.gather(*(bridge.confirm_run(job, 1, NONCE) for _ in range(3)))
    assert sorted(answers) == [False, False, True]
    task.cancel()


@pytest.mark.asyncio
async def test_a_no_stays_a_no(bridge: LocalBridge) -> None:
    """回過「不要」，之後情況又好了也不改口：小幫手只問一次，再問的不是它原本那一次."""
    answers = iter([False, True])
    task, job = await _send(bridge, _ticket(bridge, lambda _job: next(answers)))
    assert await bridge.confirm_run(job, 1, NONCE) is False
    assert await bridge.confirm_run(job, 1, NONCE) is False
    task.cancel()


@pytest.mark.asyncio
async def test_the_other_confirm_does_not_start_a_command(bridge: LocalBridge) -> None:
    task, job = await _send(bridge, _ticket(bridge))
    assert bridge.confirm(job, 1) is False
    assert bridge.is_run(job) is True
    assert bridge.is_run("someone else") is False
    task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["nonce", "generation", "not ready", "final no", "unknown job"])
async def test_anything_off_means_no(bridge: LocalBridge, how: str) -> None:
    ticket = _ticket(bridge, lambda _job: how != "final no", ready=how != "not ready")
    task, job = await _send(bridge, ticket)
    asked = await bridge.confirm_run(
        "other" if how == "unknown job" else job,
        2 if how == "generation" else 1,
        "m" * 22 if how == "nonce" else NONCE,
    )
    assert asked is False
    # 沒有確認過的不能回報成功
    assert bridge.deliver(job, 1, LocalJobResult(status="ok", data={"run": "r1"})) is False
    assert bridge.deliver(job, 1, LocalJobResult(status="refused", code="run_not_confirmed"))
    assert (await task).code == "run_not_confirmed"


@pytest.mark.asyncio
async def test_a_command_taken_back_while_touka_checks_does_not_start(bridge: LocalBridge) -> None:
    started: list[str] = []
    tasks: list[asyncio.Task] = []
    ticket = _ticket(
        bridge,
        lambda one: started.append(one) is None,
        before=lambda: tasks[0].cancel(),
    )
    task, job = await _send(bridge, ticket)
    tasks.append(task)

    async def take_back() -> None:
        with pytest.raises(asyncio.CancelledError):
            await task

    slow = replace(ticket, check=_slow(ticket))
    bridge._jobs[job].run = slow
    answer, _ = await asyncio.gather(bridge.confirm_run(job, 1, NONCE), take_back())
    assert answer is False
    assert started == []


def _slow(ticket: RunTicket):
    async def check():
        final = await ticket.check()
        await asyncio.sleep(0.02)  # 撤回在這段時間發生
        return final

    return check


@pytest.mark.asyncio
async def test_a_command_waits_long_enough_for_a_person(bridge: LocalBridge) -> None:
    """誰決定的都一樣：小幫手自己也可能改成要人按。"""
    await _poll(bridge)
    task = asyncio.create_task(bridge.submit("run", ARGS, "Soul", run=_ticket(bridge)))
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decide_within == module.RUN_DECISION_SECONDS == 540
    assert module._touka_wait("run") == module.RUN_WAIT_SECONDS == 630
    task.cancel()


@pytest.mark.asyncio
async def test_a_short_time_can_be_given(bridge: LocalBridge) -> None:
    await _poll(bridge)
    ticket = replace(_ticket(bridge), decide_within=30.0)
    task = asyncio.create_task(bridge.submit("run", ARGS, "Soul", run=ticket))
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.decide_within == 30.0
    task.cancel()


@pytest.mark.asyncio
async def test_a_confirmed_command_with_no_word_back_is_unknown(
    bridge: LocalBridge, clock: Clock
) -> None:
    task, job = await _send(bridge, _ticket(bridge))
    assert await bridge.confirm_run(job, 1, NONCE)
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    assert (await asyncio.wait_for(task, 2)).code == module.CODE_RESULT_UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("run_stop", {"run": "", "job": "j"}),
        # 拿掉資料夾、關掉上網也一樣：一直讀大資料夾，不能讓人收不回來
        ("revoke", {"name": "a", "path": "b", "change": "remove"}),
    ],
)
async def test_a_stop_is_not_held_back_by_waiting_jobs(
    bridge: LocalBridge, action: str, args: dict[str, str]
) -> None:
    await _poll(bridge)
    waiting = [
        asyncio.create_task(bridge.submit("read", {"path": "a"}, "Soul"))
        for _ in range(module.MAX_PENDING_JOBS)
    ]
    await asyncio.sleep(0)
    stop = asyncio.create_task(bridge.submit(action, args, "Soul"))
    await asyncio.sleep(0)
    response = await _poll(bridge)
    assert response is not None and response.job is not None
    assert response.job.action == action  # 還排在最前面
    for task in (*waiting, stop):
        task.cancel()
    await asyncio.gather(*waiting, stop, return_exceptions=True)


# --- 租約 ---


async def _with_lease(bridge: LocalBridge, lease_id: str = "L" * 22) -> None:
    await bridge.poll(
        1, "0.17.0", hold=0, lease=LocalLeaseReport(id=lease_id, remaining_seconds=100)
    )


@pytest.mark.asyncio
async def test_a_lease_that_is_being_ended_is_no_lease(bridge: LocalBridge, clock: Clock) -> None:
    assert bridge.lease_for_run() is None
    await _with_lease(bridge)
    assert bridge.lease_for_run() == "L" * 22
    assert bridge.request_end_lease("L" * 22)
    assert bridge.lease_active()  # 設定頁還看得到，小幫手還沒回報
    assert bridge.lease_for_run() is None
    await _with_lease(bridge, "M" * 22)
    assert bridge.lease_for_run() == "M" * 22
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    assert bridge.lease_for_run() is None


def test_the_shared_text_is_the_sorted_compact_json() -> None:
    body = LocalRunAnswer(job="job-1", nonce=NONCE, helper_nonce=HELPER_NONCE, start=True).raw()
    assert body == CONFIRM_BODY
    assert hashlib.sha256(body).hexdigest() != DIGEST

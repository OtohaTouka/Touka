"""在使用者電腦上開始過的程式（ADR-0353 PR 6a）：只給開它的人、停止一定送到、輸出先遮再截."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from src.models.local_bridge import LocalJobResult
from src.services import human_voice
from src.services import local_bridge as bridge_module
from src.services import local_execution as execution_module
from src.services import local_runs as module
from src.services.hooks.stopping import stop_baseline
from src.services.local_runs import PAGE_BYTES, LocalRuns
from src.services.rhythm_service import rhythm_service
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.local_bridge_gate import LOCAL_TURN_KEY, LocalTurn

from tests.support.local_turn import (
    FOLDER,
    LEASE,
    MARK,
    PERSON,
    PLAIN,
    SESSION,
    FakeHelper,
    Program,
    local_rig,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from src.models.local_bridge import LocalJob

    from tests.support.local_turn import LocalRig


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async def noted(*_which: Any) -> None:
        return None

    monkeypatch.setattr(human_voice, "remember_spoken", noted)
    async with local_rig(tmp_path, monkeypatch) as made:
        made.ctx |= stop_baseline(SESSION)
        yield made
    rhythm_service.reload_all()


async def _running(rig: LocalRig) -> str:
    """開始一個還沒跑完的；回它的編號."""
    rig.helper.program = Program(running=True)
    assert "still running" in await rig.run()
    return f"run-{len(rig.helper.named('run'))}"


async def _until(done: Any, seconds: float = 2.0) -> None:
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.002)


async def _rest(rig: LocalRig) -> int:
    """再等一下，回現在送過幾次停止."""
    await asyncio.sleep(0.05)
    return len(rig.helper.named("run_stop"))


# --- 誰的 -------------------------------------------------------------------------


@pytest.mark.parametrize("what", ["person", "soul", "conversation"])
@pytest.mark.parametrize("action", ["result", "stop"])
async def test_only_who_started_it(
    rig: LocalRig, what: str, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _running(rig)
    runs = execution_module.get_local_runs()
    (record,) = runs._runs.values()
    setattr(
        record, {"person": "person", "soul": "soul", "conversation": "session_id"}[what], "other"
    )
    asked = len(rig.helper.jobs)
    assert "no such run" in await rig.call({"action": action, "run": run})
    assert "no such run" in await rig.call({"action": action, "run": "made-up"})
    assert len(rig.helper.jobs) == asked


async def test_a_later_turn_of_the_same_lease_can_look_and_stop(rig: LocalRig) -> None:
    run = await _running(rig)
    entry = await stream_buffer_service.create(SESSION, identity=rig.ctx["ui_requester"])
    rig.ctx["turn_stream_id"] = entry.stream_id
    assert "still running" in await rig.call({"action": "result", "run": run})
    assert "confirmed" in await rig.call({"action": "stop", "run": run})


@pytest.mark.parametrize("changed", ["mark", "lease"])
async def test_another_lease_or_account_cannot_read_but_can_stop(
    rig: LocalRig, changed: str
) -> None:
    run = await _running(rig)
    turn = {"mark": MARK, "lease": LEASE} | {changed: "z" * 22}
    rig.ctx[LOCAL_TURN_KEY] = LocalTurn(PERSON, turn["mark"], turn["lease"])
    assert "no such run" in await rig.call({"action": "result", "run": run})
    assert rig.helper.named("run_output")[-1].args["lease"] == LEASE
    assert "confirmed" in await rig.call({"action": "stop", "run": run})


async def test_stopping_needs_no_lease_and_no_folder(rig: LocalRig) -> None:
    run = await _running(rig)
    assert rig.bridge.request_end_lease(LEASE)
    assert "no such run" in await rig.call({"action": "result", "run": run})
    assert "confirmed" in await rig.call({"action": "stop", "run": run})


async def test_only_finished_runs_are_forgotten(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "MAX_REMEMBERED_RUNS", 2)
    first, second = await _running(rig), await _running(rig)
    assert "too_many" in await rig.run()  # 都還在跑：記不下就不開始
    assert rig.helper.answers == [True, True, False]
    await rig.call({"action": "stop", "run": first})
    rig.helper.program = Program(running=True)
    assert "still running" in await rig.run()
    assert "confirmed" in await rig.call({"action": "stop", "run": second})


# --- 停止 -------------------------------------------------------------------------


async def test_pressing_stop_ends_what_this_turn_started(rig: LocalRig) -> None:
    await _running(rig)
    (job,) = rig.helper.named("run")
    rhythm_service.interrupt_session(SESSION)
    await _until(lambda: rig.helper.named("run_stop"))
    assert rig.helper.named("run_stop")[0].args == {"run": "run-1", "job": job.id}
    assert await _rest(rig) == 1


async def test_a_turn_that_ends_normally_leaves_it_running(rig: LocalRig) -> None:
    await _running(rig)
    await stream_buffer_service.finish(SESSION)
    assert await _rest(rig) == 0
    # 之後的那一輪按停止，不關前一輪的事
    rhythm_service.interrupt_session(SESSION)
    assert await _rest(rig) == 0


async def test_a_turn_that_is_replaced_leaves_it_running(rig: LocalRig) -> None:
    await _running(rig)
    await stream_buffer_service.create(SESSION, identity=rig.ctx["ui_requester"])
    assert await _rest(rig) == 0


async def test_stopping_while_it_is_starting(rig: LocalRig) -> None:
    """Touka 答應之後、小幫手回報之前按的停止：還沒有執行編號，用工作編號停."""
    asked = asyncio.Event()

    async def slow(job: LocalJob) -> LocalJobResult:
        await rig.helper.ask(job)
        asked.set()
        await asyncio.sleep(0.05)
        return LocalJobResult(status="ok", data={"run": "run-1"})

    rig.helper.on["run"] = slow
    rig.helper.program = Program(running=True)
    started = asyncio.create_task(rig.run())
    await asked.wait()
    rhythm_service.interrupt_session(SESSION)
    await _until(lambda: rig.helper.named("run_stop"))
    (job,) = rig.helper.named("run")
    assert rig.helper.named("run_stop")[0].args["job"] == job.id
    await started


@pytest.mark.parametrize("code", ["helper_busy", "bad_request", "helper_closing"])
async def test_an_answer_that_is_not_ok_is_not_a_stop(rig: LocalRig, code: str) -> None:
    run = await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code=code)
    assert "has not answered yet" in await rig.call({"action": "stop", "run": run})
    await _until(lambda: len(rig.helper.named("run_stop")) >= 4)
    del rig.helper.on["run_stop"]
    asked = len(rig.helper.named("run_stop"))
    await _until(lambda: len(rig.helper.named("run_stop")) > asked)
    settled = await _rest(rig)
    assert await _rest(rig) == settled


async def test_it_keeps_asking_while_the_helper_is_away(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """電腦睡著就是這樣：離線多久都不放棄，回來了就送到."""
    run = await _running(rig)
    monkeypatch.setattr(bridge_module, "ONLINE_WINDOW_SECONDS", -1.0)
    record = execution_module.get_local_runs()._runs[rig.helper.named("run")[0].id]
    assert await execution_module.get_local_runs().stop(record) is False
    await asyncio.sleep(0.05)
    assert rig.helper.named("run_stop") == []
    monkeypatch.setattr(bridge_module, "ONLINE_WINDOW_SECONDS", 20.0)
    await _until(lambda: rig.helper.named("run_stop"))
    assert rig.helper.named("run_stop")[0].args["run"] == run


@pytest.mark.parametrize("how", ["another lease", "another pairing", "lease is over"])
async def test_it_gives_up_when_the_helper_has_ended_it_itself(rig: LocalRig, how: str) -> None:
    await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    runs = execution_module.get_local_runs()
    (record,) = runs._runs.values()
    assert await runs.stop(record) is False
    if how == "another lease":
        rig.helper.lease = "M" * 22
    elif how == "another pairing":
        rig.bridge.invalidate(2)
    else:
        record.until = 0
    await _until(lambda: record.finished)
    settled = await _rest(rig)
    assert await _rest(rig) == settled


async def test_a_lease_that_is_not_reported_is_not_over(rig: LocalRig) -> None:
    """暫停中、剛重開的小幫手不回報租約：還不能當成停了."""
    await _running(rig)
    runs = execution_module.get_local_runs()
    (record,) = runs._runs.values()
    rig.helper.lease = None
    await _until(lambda: rig.bridge.lease_for_run() is None)
    assert runs._over(record) is False


# --- 輸出 -------------------------------------------------------------------------


class _Alone:
    """直接問 ``LocalRuns``，不經執行器."""

    def __init__(self, program: Program) -> None:
        self.program = program
        self.asked: list[int] = []
        self.generation = 1

    async def submit(self, _action: str, args: dict[str, Any], _soul: str) -> LocalJobResult:
        self.asked.append(args["start"])
        return FakeHelper.output_of(self.program, args["start"])

    def lease_replaced(self, _lease: str) -> bool:
        return False


def _alone(output: bytes, **state: Any) -> tuple[LocalRuns, Any, _Alone, list[str]]:
    bridge = _Alone(Program(output, **state))
    runs = LocalRuns(lambda: bridge)  # type: ignore[arg-type, return-value]
    run = module.LocalRun("j", PERSON, "s", SESSION, MARK, LEASE, 1, 1e12, id="r")
    return runs, run, bridge, []


async def _latest(output: bytes, **state: Any) -> tuple[Any, str, _Alone]:
    runs, run, bridge, shown = _alone(output, **state)

    async def show(text: str) -> None:
        shown.append(text)

    return await runs.latest(run, seconds=0, show=show), "".join(shown), bridge


async def test_it_reads_until_it_has_caught_up() -> None:
    part = 384 * 1024
    output = b"x" * (2 * part) + "最後\n".encode()
    seen, shown, bridge = await _latest(output)
    assert bridge.asked == [0, part, 2 * part, len(output)]
    assert seen.text.endswith("最後\n")
    assert len(seen.text) == PAGE_BYTES
    assert seen.earlier is True
    assert len(shown) == module.MAX_STREAMED_CHARS


async def test_a_character_cut_between_two_parts() -> None:
    part = 384 * 1024
    output = b"x" * (part - 1) + "中\n".encode()
    seen, _shown, _bridge = await _latest(output)
    assert seen.text.endswith("x中\n")
    assert "\ufffd" not in seen.text


async def test_nothing_earlier_is_claimed_when_all_of_it_is_shown() -> None:
    all_of_it = "中\n".encode() * 8_000  # 超過 30,000 位元組，不到 30,000 字
    seen, _shown, _bridge = await _latest(all_of_it)
    assert seen.text == all_of_it.decode()
    assert seen.earlier is False


async def test_bytes_that_are_not_text() -> None:
    seen, shown, _bridge = await _latest(b"ok \xff\xfe end")
    assert seen.text == shown == "ok \ufffd\ufffd end"


_KEY = "sk-" + "a1B2" * 12


async def test_secrets_are_covered_before_anything_is_cut() -> None:
    seen, shown, _bridge = await _latest(f"key {_KEY} end".encode())
    assert _KEY not in seen.text
    assert _KEY not in shown
    # 剛好跨在給模型的那一頁的開頭：先遮再截，露不出半截
    tail = b"\n" + b"y" * (PAGE_BYTES - 20)
    seen, _shown, _bridge = await _latest(b"x " * 50 + _KEY.encode() + tail)
    assert _KEY[-19:] not in seen.text


async def test_a_page_from_the_beginning() -> None:
    lines = b"".join(b"line %05d\n" % n for n in range(10_000))
    runs, run, _bridge, _shown = _alone(lines)
    first = await runs.page(run, 0, seconds=0)
    assert not isinstance(first, LocalJobResult)
    assert first.text.startswith("line 00000\n")
    assert first.text.endswith("\n")
    assert len(first.text) <= PAGE_BYTES
    second = await runs.page(run, first.last.next, seconds=0)
    assert not isinstance(second, LocalJobResult)
    assert first.text + second.text == lines[: second.last.next].decode()


async def test_a_page_without_line_breaks_keeps_characters_whole() -> None:
    runs, run, _bridge, _shown = _alone(b"x" + "中".encode() * PAGE_BYTES)
    seen = await runs.page(run, 0, seconds=0)
    assert not isinstance(seen, LocalJobResult)
    assert "\ufffd" not in seen.text
    assert seen.last.next == 1 + 3 * (len(seen.text) - 1)


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {"data": "", "next": 0, "running": False, "code": 0, "why": "ended"},
        {"data": "", "next": 0, "running": 0, "code": 0, "why": "ended", "cut": False},
        {"data": "", "next": 5, "running": False, "code": 0, "why": "ended", "cut": False},
        {"data": "**", "next": 0, "running": False, "code": 0, "why": "ended", "cut": False},
        {"data": "", "next": 0, "running": False, "code": "0", "why": "ended", "cut": False},
        {"data": "", "next": 0, "running": False, "code": True, "why": "ended", "cut": False},
        {"data": "", "next": 0, "running": False, "code": 0, "why": None, "cut": False},
        {"data": "", "next": 0, "running": False, "code": 0, "why": "", "cut": False, "x": 1},
    ],
)
async def test_an_answer_we_cannot_read_is_not_an_ending(rig: LocalRig, data: Any) -> None:
    run = await _running(rig)
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="ok", data=data)
    text = await rig.call({"action": "result", "run": run})
    assert "error_class" in text
    (record,) = execution_module.get_local_runs()._runs.values()
    assert record.finished is False


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ({"code": 0}, "ended with exit code 0"),
        ({"code": 3}, "❌ Run run-1 ended with exit code 3"),
        ({"why": "stopped"}, "❌ Run run-1 did not finish: the user stopped it"),
        ({"why": "paused"}, "❌ Run run-1 did not finish: the lease ended"),
        ({"why": "folder"}, "its folder is no longer open"),
        ({"code": 0, "cut": True}, "more than the local helper keeps"),
        ({"code": None, "why": "something new"}, "❌ Run run-1 ended with exit code None"),
    ],
)
async def test_how_it_ended(rig: LocalRig, state: dict[str, Any], said: str) -> None:
    rig.helper.program = Program(**state)
    assert said in await rig.run()


async def test_reading_on_from_where_it_stopped(rig: LocalRig) -> None:
    rig.helper.program = Program(b"one\n", running=True)
    text = await rig.run()
    assert "start=4" in text
    rig.helper.program.output += b"two\n"
    text = await rig.call({"action": "result", "run": "run-1", "start": 4})
    assert "two" in text
    assert "one" not in text


async def test_waiting_for_the_end(rig: LocalRig) -> None:
    run = await _running(rig)

    async def ends() -> None:
        await asyncio.sleep(0.05)
        rig.helper.program.output, rig.helper.program.running = b"done\n", False

    ending = asyncio.create_task(ends())
    text = await rig.call({"action": "result", "run": run, "wait_seconds": 5})
    await ending
    assert "done" in text
    assert "exit code 0" in text


async def test_seeing_that_the_person_stopped_it_counts_once(rig: LocalRig) -> None:
    run = await _running(rig)
    rig.helper.program.running, rig.helper.program.why = False, "stopped"
    assert "the user stopped it" in await rig.call({"action": "result", "run": run})
    answers = stream_buffer_service.answers(SESSION, rig.stream_id)
    assert answers is not None and answers.refused
    answers.refused = False
    await rig.call({"action": "result", "run": run})
    assert answers.refused is False


async def test_the_run_is_on_the_turn_it_was_started_in(rig: LocalRig) -> None:
    """要人按的等了很久，那一輪早就結束：不會開始."""
    rig.helper.before_confirm = lambda: stream_buffer_service.create(
        SESSION, identity=rig.ctx["ui_requester"]
    )
    await rig.call({"action": "run", "folder": FOLDER, "command": PLAIN}, mode="Manual")
    assert rig.helper.answers == [False]

"""在使用者電腦上開始過的程式（ADR-0353 PR 6a）：只給開它的人、停止一定送到、輸出先遮再截."""

from __future__ import annotations

import asyncio
import re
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
from src.services.running_commands import (
    EVERYTHING,
    running_commands,
    session_scope,
    soul_scope,
    user_scope,
)
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.local_bridge_gate import LOCAL_TURN_KEY, LocalTurn
from src.utils.secrets import PRIVATE_KEY_TO_END

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    LEASE,
    MARK,
    MAY_USE,
    PERSON,
    PLAIN,
    SESSION,
    TICK,
    VERSION,
    FakeHelper,
    Program,
    ended_row,
    lease_seen,
    local_rig,
    run_report,
    run_row,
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
            await asyncio.sleep(TICK)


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


async def test_a_stop_goes_on_when_whoever_asked_is_gone(rig: LocalRig) -> None:
    """第一次還沒送到，叫它停的那一輪就被收掉：照樣一直送."""
    await _running(rig)
    (record,) = execution_module.get_local_runs()._runs.values()
    waiting, let_go = asyncio.Event(), asyncio.Event()

    async def slow(_job: LocalJob) -> LocalJobResult:
        waiting.set()
        await let_go.wait()
        return LocalJobResult(status="refused", code="helper_busy")

    rig.helper.on["run_stop"] = slow
    asking = asyncio.create_task(rig.call({"action": "stop", "run": record.id}))
    await waiting.wait()
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    del rig.helper.on["run_stop"]
    let_go.set()
    await _until(lambda: record.stopped)
    assert rig.helper.program.running is False


async def test_a_turn_that_goes_away_while_it_starts(rig: LocalRig) -> None:
    """Touka 答應了、還沒拿到編號，那一輪就沒了：之後沒有人看得到它，一定要停掉."""
    asked = asyncio.Event()

    async def slow(job: LocalJob) -> None:
        await rig.helper.ask(job)
        rig.helper.program = Program(running=True)
        asked.set()

    rig.helper.on["run"] = slow
    started = asyncio.create_task(rig.run())
    await asked.wait()
    started.cancel()
    with pytest.raises(asyncio.CancelledError):
        await started
    await _until(lambda: rig.helper.named("run_stop"))
    (job,) = rig.helper.named("run")
    assert rig.helper.named("run_stop")[0].args == {"run": "", "job": job.id}


@pytest.mark.parametrize(
    "scope", [session_scope(SESSION), soul_scope(SOUL), user_scope(PERSON), EVERYTHING]
)
async def test_it_stops_with_everything_else_of_that_owner(rig: LocalRig, scope: str) -> None:
    """刪對話、靈魂換主人、停權、還原：和容器裡的指令一樣停，那一輪早就結束也算."""
    await _running(rig)
    await stream_buffer_service.finish(SESSION)
    await running_commands.stop([scope])
    await _until(lambda: rig.helper.named("run_stop"))
    (record,) = execution_module.get_local_runs()._runs.values()
    await _until(lambda: record.stopped)
    assert running_commands._commands == set()


async def test_resetting_the_soul_stops_it(rig: LocalRig) -> None:
    await _running(rig)
    await running_commands.stop_agent(SOUL, ValueError())
    await _until(lambda: rig.helper.named("run_stop"))


async def test_somebody_elses_scope_leaves_it_running(rig: LocalRig) -> None:
    await _running(rig)
    await running_commands.stop([session_scope("other"), user_scope("other")])
    assert await _rest(rig) == 0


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
    run = module.LocalRun("j", PERSON, "s", SESSION, MARK, LEASE, 1, 1e12, MAY_USE, id="r")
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
    assert bridge.asked == [0, part, 2 * part]
    assert seen.text.endswith("最後\n")
    assert len(seen.text) == PAGE_BYTES - 4  # 留的是位元組，「最後」兩個字佔六個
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


async def test_half_a_key_at_the_front_is_never_shown() -> None:
    """中文一個字三個位元組：留下來的一段不到一頁的字，開頭切一半的金鑰也不能露出來."""
    kept = module._KEPT_BYTES
    rest = _KEY[-30:].encode() + "\n中文的輸出".encode() * 5_000
    rest = rest[:30] + rest[-(kept - 30) :]
    seen, _shown, _bridge = await _latest(b"x" * 9 + _KEY[:-30].encode() + rest)
    assert _KEY[-30:] not in seen.text
    assert _KEY[-12:] not in seen.text
    assert seen.earlier is True
    assert seen.text.endswith("中文的輸出")


_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    + "".join(f"BODY{n:04d}{'q' * 50}\n" for n in range(40))
    + "-----END RSA PRIVATE KEY-----\n"
)


async def test_a_private_key_just_before_what_is_shown() -> None:
    """遮掉的比原本短：後面的輸出照樣一個字都不少，開頭切一半的金鑰還是露不出來."""
    front = f"{_KEY[-30:]}\n{_PEM}".encode()
    rest = front + (b"after\n" * 7_000)[-(module._KEPT_BYTES - len(front)) :]
    seen, _shown, _bridge = await _latest(b"x" * 9 + _KEY[:-30].encode() + rest)
    same = seen.text == rest[-PAGE_BYTES:].decode()  # 三萬字的差異 pytest 要比很久
    assert (same, len(seen.text), seen.earlier) == (True, PAGE_BYTES, True)


async def test_a_private_key_that_covers_everything_shown() -> None:
    """私鑰在顯示的那一段之前就開始、還沒結束：說明遮掉了，不能看起來像沒有輸出."""
    seen, _shown, _bridge = await _latest(b"old\n" * 3_000 + _PEM[:900].encode() + b"q\n" * 18_000)
    assert seen.text == PRIVATE_KEY_TO_END


@pytest.mark.parametrize("before", [0, 100, PAGE_BYTES - 1_000, PAGE_BYTES - 40, PAGE_BYTES])
async def test_a_private_key_across_two_pages(before: int) -> None:
    """照 ``next`` 一頁一頁翻到最後，整把私鑰都看不到；其他的一個字都不少."""
    lines = (b"line\n" * before)[:before]
    runs, run, _bridge, _shown = _alone(lines + _PEM.encode() + b"after\n" * 6_000)
    text, start, later = "", 0, True
    while later:
        seen = await runs.page(run, start, seconds=0)
        assert not isinstance(seen, LocalJobResult)
        assert seen.last.next > start
        text, start, later = text + seen.text, seen.last.next, seen.later
    assert "BODY" not in text
    assert text.count("after\n") == 6_000
    assert text.startswith(lines.decode())


@pytest.mark.parametrize("running", [True, False])
async def test_a_private_key_that_is_not_finished(running: bool) -> None:
    half = b"before\n" + _PEM[:900].encode()
    seen, _shown, _bridge = await _latest(half, running=running)
    assert "BODY" not in seen.text
    assert seen.text.startswith("before\n")
    runs, run, bridge, _ = _alone(half, running=running)
    first = await runs.page(run, 0, seconds=0)
    assert not isinstance(first, LocalJobResult)
    assert first.text == "before\n" + PRIVATE_KEY_TO_END
    assert first.last.next == (7 if running else len(half))
    second = await runs.page(run, 7, seconds=0)
    assert not isinstance(second, LocalJobResult)
    assert "BODY" not in second.text
    # 印完了再看同一段：整把遮掉，後面的看得到
    bridge.program.output = b"before\n" + _PEM.encode() + b"after\n"
    third = await runs.page(run, 7, seconds=0)
    assert not isinstance(third, LocalJobResult)
    assert "BODY" not in third.text
    assert "after\n" in third.text


@pytest.mark.parametrize("by_page", [True, False])
async def test_a_private_key_that_is_still_being_printed(by_page: bool) -> None:
    """一邊印一邊讀，每次都從 Touka 說的位置接下去：整把看不到，後面的一個字都不少."""
    everything = b"before\n" + _PEM.encode() + f"key {_KEY} end\nafter\n".encode()
    runs, run, bridge, _shown = _alone(b"", running=True)

    async def show(_text: str) -> None:
        return None

    text, start = "", 0
    for printed in (*range(0, len(everything), 7), len(everything)):
        bridge.program.output = everything[:printed]
        bridge.program.running = printed < len(everything)
        seen = await runs.page(run, start, seconds=0)
        latest = await runs.latest(run, seconds=0, show=show)
        assert not isinstance(seen, LocalJobResult) and not isinstance(latest, LocalJobResult)
        assert "BODY" not in seen.text + latest.text
        assert _KEY[-19:] not in seen.text + latest.text
        text += seen.text
        start = seen.last.next if by_page or latest.last.next < start else latest.last.next
    assert "BODY" not in text
    assert "key <redacted> end\n" in text
    assert text.endswith("after\n")


def _key(kind: str, lines: int = 40) -> str:
    """每一種私鑰的樣子；本體的每一行都有 ``BODY``."""
    body = "".join(f"BODY{n:05d}{'q' * 50}\n" for n in range(lines))
    first, last = {
        "pem": ("-----BEGIN OPENSSH PRIVATE KEY-----", "-----END OPENSSH PRIVATE KEY-----"),
        "pgp": ("-----BEGIN PGP PRIVATE KEY BLOCK-----", "-----END PGP PRIVATE KEY BLOCK-----"),
        "ssh2": (
            "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
            "---- END SSH2 ENCRYPTED PRIVATE KEY ----",
        ),
        "putty": ("PuTTY-User-Key-File-3: ssh-ed25519", f"Private-MAC: {'0a' * 32}"),
        "putty 1": ("PuTTY-User-Key-File-1: ssh-rsa", f"Private-Hash: {'0a' * 20}"),
    }[kind]
    return f"{first}\n{body}{last}\n"


_KINDS = ["pem", "pgp", "ssh2", "putty", "putty 1"]


@pytest.mark.parametrize("kind", _KINDS)
async def test_every_kind_of_private_key_is_covered(kind: str) -> None:
    """只遮那一段：前後的照樣看得到；還沒印完的才遮到最後."""
    output = f"before\n{_key(kind)}middle\n{_key(kind)}after\n".encode()
    seen, shown, _bridge = await _latest(output)
    runs, run, _bridge, _ = _alone(output)
    page = await runs.page(run, 0, seconds=0)
    assert not isinstance(page, LocalJobResult)
    for text in (seen.text, shown, page.text):
        assert text == "before\n<redacted>\nmiddle\n<redacted>\nafter\n"
    seen, shown, _bridge = await _latest(output[: output.rfind(b"BODY")])
    assert seen.text == f"before\n<redacted>\nmiddle\n{PRIVATE_KEY_TO_END}"
    assert "BODY" not in shown


@pytest.mark.parametrize("kind", ["putty", "putty 1"])
async def test_half_an_ending_line_is_not_an_ending(kind: str) -> None:
    """PuTTY 的最後一行還沒印完：還在私鑰裡，下次從它的開頭讀."""
    output = f"before\n{_key(kind)}".encode()[:-12]
    seen, _shown, _bridge = await _latest(output, running=True)
    assert seen.text == f"before\n{PRIVATE_KEY_TO_END}"
    assert seen.last.next == len(b"before\n")


@pytest.mark.parametrize("other", _KINDS[1:])
async def test_only_its_own_ending_ends_a_private_key(other: str) -> None:
    """夾在中間的別種結尾不算：算了的話，後半把會露出來."""
    ending = _key(other).splitlines()[-1]
    output = _key("pem").replace("BODY00020", f"{ending}\nBODY00020") + "after\n"
    seen, shown, _bridge = await _latest(output.encode())
    assert seen.text == shown == "<redacted>\nafter\n"


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("step", [1, 7, 64, 1_000])
async def test_the_screen_never_shows_a_key_that_comes_in_pieces(kind: str, step: int) -> None:
    """一次來一點，開頭與結尾的標記也會被切開；中間隔很多段，照樣記得還在私鑰裡."""
    output = f"前面\n{_key(kind)}中間 -----BEGIN CERTIFICATE-----\n{_key(kind)}後面\n".encode()
    runs, run, bridge, shown = _alone(b"", running=True)
    pieces = iter([*range(step, len(output), step), len(output)])

    async def more(_seconds: float) -> None:
        printed = next(pieces, len(output))
        bridge.program.output = output[:printed]
        bridge.program.running = printed < len(output)

    async def show(text: str) -> None:
        shown.append(text)

    runs._pause = more  # type: ignore[method-assign]
    seen = await runs.latest(run, seconds=1e9, show=show)
    assert not isinstance(seen, LocalJobResult)
    wanted = "前面\n<redacted>\n中間 -----BEGIN CERTIFICATE-----\n<redacted>\n後面\n"
    assert "".join(shown) == wanted
    assert seen.text == wanted


async def test_half_a_marker_is_shown_when_nothing_follows() -> None:
    """扣著的半個標記，程式結束或這次不等了就照樣顯示."""
    for running in (True, False):
        _seen, shown, _bridge = await _latest(b"a\n-----BEGIN RSA", running=running)
        assert shown == "a\n-----BEGIN RSA"


@pytest.mark.parametrize("kind", _KINDS)
async def test_a_private_key_longer_than_what_is_kept(kind: str) -> None:
    """開頭早就丟掉了、結尾在顯示的那一段裡：整把還是看不到，後面的看得到."""
    huge = _key(kind, 1_500)  # 大約 90,000 位元組
    for cut in (0, 1, 30, 60):  # 丟掉的那一段停在標記中間也一樣
        after = b"after\n" * 1_000 + b"y" * cut
        seen, shown, _bridge = await _latest(b"x\n" * 100 + huge.encode() + after)
        assert "BODY" not in seen.text + shown
        assert seen.text.endswith("after\n" + "y" * cut)
        assert seen.text.count("after\n") == 1_000


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("into", [3, 12, 24])
async def test_what_is_kept_never_starts_inside_a_marker(kind: str, into: int) -> None:
    """保留的那一段剛好從標記中間開始：開頭認不出來會露出本體，結尾認不出來會吃掉後面的."""
    key = _key(kind, 400).encode()  # 比開頭不給看的那一段長
    after = b"a\n" * ((module._KEPT_BYTES + into - len(key)) // 2)
    seen, shown, _bridge = await _latest(b"x\n" * 9_000 + key + after)
    assert "BODY" not in seen.text + shown
    assert seen.text.endswith("a\n" * 1_000)
    last = key.splitlines(keepends=True)[-1]
    seen, _shown, _bridge = await _latest(
        b"x\n" * 9_000 + key + b"z" * (module._KEPT_BYTES + into - len(last) - 6) + b"\nafter"
    )
    assert "BODY" not in seen.text
    assert seen.text.endswith("zz\nafter")


@pytest.mark.parametrize("into", [3, 12, 24])
async def test_the_hidden_front_never_ends_inside_a_marker(into: int) -> None:
    """不給看的那一段剛好停在標記中間：算錯長度的話，後面的輸出會少掉幾個字."""
    key = _key("pem", 300).encode()
    front = b"x" * (module._MARGIN_BYTES - into - 1) + b"\n"
    after = b"a" * (module._KEPT_BYTES - len(front) - len(key))
    seen, _shown, _bridge = await _latest(b"hidden\n" * 100 + front + key + after)
    assert seen.text == "<redacted>\n" + after.decode()


@pytest.mark.parametrize("kind", _KINDS)
async def test_a_long_key_at_the_very_end_does_not_look_like_nothing(kind: str) -> None:
    """只印了一把很長的私鑰：看得出有東西被遮掉，不能像沒有輸出."""
    output = _key(kind, 1_500).encode()
    seen, _shown, _bridge = await _latest(output)
    assert seen.text == "<redacted>\n"
    runs, run, _bridge, _shown = _alone(output)
    pages, start, later = [], 0, True
    while later:
        part = await runs.page(run, start, seconds=0)
        assert not isinstance(part, LocalJobResult)
        pages, start, later = [*pages, part.text], part.last.next, part.later
    assert pages == [PRIVATE_KEY_TO_END] * (len(pages) - 1) + ["<redacted>\n"]
    assert len(pages) > 2


async def test_a_key_name_with_a_hyphen_is_a_key_name() -> None:
    body = "BODY00001qqqq"
    names = ("ML-DSA-44 ", "X509-ENCRYPTED ")
    output = "".join(
        f"-----BEGIN {name}PRIVATE KEY-----\n{body}\n-----END {name}PRIVATE KEY-----\nafter\n"
        for name in names
    ).encode()
    seen, shown, _bridge = await _latest(output)
    assert seen.text == shown == "<redacted>\nafter\n" * 2


@pytest.mark.parametrize("between", ["", " ", "x"])
@pytest.mark.parametrize("kind", ["pem", "pgp", "ssh2"])
async def test_two_keys_on_the_same_line_are_both_hidden(kind: str, between: str) -> None:
    """兩個金鑰檔接起來印，前一個最後沒有換行：後一把的開頭不能被當成前一把的結尾."""
    key = _key(kind, 3).rstrip("\n")
    output = f"{key}{between}{key}\nafter\n".encode()
    seen, shown, _bridge = await _latest(output)
    runs, run, _bridge, _shown = _alone(output)
    page = await runs.page(run, 0, seconds=0)
    assert not isinstance(page, LocalJobResult)
    for text in (seen.text, shown, page.text):
        assert text == f"<redacted>{between}<redacted>\nafter\n"


async def test_a_short_key_on_one_line_at_the_very_end() -> None:
    """整把都在最後一行、沒有換行：扣著的那一段也要遮."""
    line = b"before\n-----BEGIN PRIVATE KEY-----\\nBODY00001"
    for running in (True, False):
        seen, shown, _bridge = await _latest(line, running=running)
        assert "BODY" not in seen.text + shown
        assert shown == "before\n<redacted>"


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("running", [True, False])
async def test_a_private_key_longer_than_a_page(kind: str, running: bool) -> None:
    """一頁放不下的：照 ``next`` 翻下去，中間幾頁沒有任何標記，也要記得還在裡面."""
    output = f"before\n{_key(kind, 1_500)}after\n".encode()
    runs, run, _bridge, _shown = _alone(output, running=running)
    text, start = "", 0
    for _page in range(20):
        seen = await runs.page(run, start, seconds=0)
        assert not isinstance(seen, LocalJobResult)
        text += seen.text
        if seen.last.next == start or not (seen.later or running):
            break
        start = seen.last.next
    assert "BODY" not in text
    assert text.startswith("before\n")
    assert text.endswith("after\n")


async def test_a_key_that_crosses_a_page_moves_to_the_next_one() -> None:
    """放得下一頁的：整把留給下一頁，讀得出它在哪裡結束."""
    front = "x\n" * (PAGE_BYTES // 2 - 100)
    runs, run, _bridge, _shown = _alone(f"{front}{_key('pem')}after\n".encode())
    first = await runs.page(run, 0, seconds=0)
    assert not isinstance(first, LocalJobResult)
    assert first.text == front
    second = await runs.page(run, first.last.next, seconds=0)
    assert not isinstance(second, LocalJobResult)
    assert second.text == "<redacted>\nafter\n"


@pytest.mark.parametrize("into", [3, 12, 24])
async def test_a_page_without_line_breaks_never_ends_inside_a_marker(into: int) -> None:
    """整份輸出只有一行（例如 JSON 裡的私鑰）：下一頁認不出半個標記，就會露出本體."""
    key = _key("pem").replace("\n", "\\n")
    output = "x" * (PAGE_BYTES - into) + key + "y" * 100
    runs, run, _bridge, _shown = _alone(output.encode())
    text, start, later = "", 0, True
    while later:
        seen = await runs.page(run, start, seconds=0)
        assert not isinstance(seen, LocalJobResult)
        text, start, later = text + seen.text, seen.last.next, seen.later
    assert text == "x" * (PAGE_BYTES - into) + "<redacted>\\n" + "y" * 100


async def test_reading_on_inside_a_key_that_is_still_being_printed() -> None:
    """留下來的一段整個都是還沒印完的私鑰：從 Touka 說的位置接著讀，也還是看不到."""
    runs, run, bridge, _shown = _alone(_key("pgp", 1_500)[:80_000].encode(), running=True)

    async def show(_text: str) -> None:
        return None

    first = await runs.latest(run, seconds=0, show=show)
    assert not isinstance(first, LocalJobResult)
    assert first.text == PRIVATE_KEY_TO_END
    bridge.program.output = _key("pgp", 1_500).encode() + b"after\n"
    bridge.program.running = False
    text, start, later = "", first.last.next, True
    while later:
        seen = await runs.page(run, start, seconds=0)
        assert not isinstance(seen, LocalJobResult)
        text, start, later = text + seen.text, seen.last.next, seen.later
    assert "BODY" not in text
    assert text.endswith("after\n")


async def test_a_page_that_is_all_key_does_not_stand_still() -> None:
    """一頁裡只有開頭、沒有結尾，後面還有：遮掉往下走，不會一直停在同一個地方."""
    runs, run, _bridge, _shown = _alone(_PEM[:40].encode() + b"q\n" * PAGE_BYTES, running=True)
    seen = await runs.page(run, 0, seconds=0)
    assert not isinstance(seen, LocalJobResult)
    assert seen.last.next > 0


async def test_half_a_line_is_not_news(rig: LocalRig) -> None:
    """還在印的那一行下次會整行再給，所以等的時候不能只看到它就馬上回來."""
    rig.helper.program = Program(b"one\nworking", running=True)
    assert "start=4;" in await rig.run()

    async def ends() -> None:
        await asyncio.sleep(0.05)
        rig.helper.program.output += b" done\n"

    ending = asyncio.create_task(ends())
    text = await rig.call({"action": "result", "run": "run-1", "start": 4, "wait_seconds": 5})
    await ending
    assert "working done" in text


async def test_where_to_read_on_is_never_inside_a_character() -> None:
    """還在印：小幫手剛好收到半個字，下一段從那個字的開頭讀."""
    half = "好\n了嗎".encode()[:-1]
    runs, run, bridge, _shown = _alone(half, running=True)
    page = await runs.page(run, 0, seconds=0)
    seen, _, _ = await _latest(half, running=True)
    assert not isinstance(page, LocalJobResult)
    assert page.last.next == seen.last.next == 4
    assert page.text == seen.text == "好\n了"
    bridge.program.output += "嗎".encode()[-1:]
    page = await runs.page(run, 4, seconds=0)
    assert not isinstance(page, LocalJobResult)
    assert page.text == "了嗎"


async def test_a_very_long_line_still_moves_on() -> None:
    """一直沒有換行：不到一頁就停在原地等整行，超過一頁就往下走."""
    runs, run, bridge, _shown = _alone(b"x" * 100, running=True)
    seen = await runs.page(run, 0, seconds=0)
    assert not isinstance(seen, LocalJobResult)
    assert (len(seen.text), seen.last.next) == (100, 0)
    bridge.program.output = b"x" * (PAGE_BYTES + 1)
    seen = await runs.page(run, 0, seconds=0)
    assert not isinstance(seen, LocalJobResult)
    assert seen.last.next == PAGE_BYTES


async def test_a_program_that_never_stops_printing_does_not_hold_the_call() -> None:
    """一直有新的輸出：時間到了、追上了就回來."""
    runs, run, bridge, _shown = _alone(b"x" * 10, running=True)

    async def more(action: str, args: dict[str, Any], soul: str) -> LocalJobResult:
        bridge.program.output += b"y" * 10
        return await _Alone.submit(bridge, action, args, soul)

    bridge.submit = more

    async def show(_text: str) -> None:
        return None

    async with asyncio.timeout(1):
        seen = await runs.latest(run, seconds=0, show=show)
    assert not isinstance(seen, LocalJobResult)
    assert len(bridge.asked) == 1


async def test_reading_all_of_a_long_output(rig: LocalRig) -> None:
    """跑完之後照靈魂看到的字一頁一頁翻，翻得到最後."""
    lines = b"".join(b"line %05d\n" % n for n in range(6_000))
    rig.helper.program = Program(lines)
    assert "read it with start=0" in await rig.run()
    start, pages = 0, 0
    while True:
        text = await rig.call({"action": "result", "run": "run-1", "start": start})
        pages += 1
        on = re.search(r"read on with start=(\d+)", text)
        if on is None:
            break
        start = int(on[1])
    assert "line 05999" in text
    assert pages == 3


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
        ({"code": 3}, "❌ Run run-1 (internet allowed) ended with exit code 3"),
        ({"why": "stopped"}, "❌ Run run-1 (internet allowed) did not finish: the user stopped it"),
        ({"why": "paused"}, "❌ Run run-1 (internet allowed) did not finish: the lease ended"),
        ({"why": "folder"}, "or the user changed whether it may reach the internet"),
        ({"code": 0, "cut": True}, "more than the local helper keeps"),
        (
            {"code": None, "why": "something new"},
            "❌ Run run-1 (internet allowed) ended with exit code None",
        ),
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


def _stopped_by_him(rig: LocalRig) -> None:
    rig.helper.program.running, rig.helper.program.why = False, "stopped"


def _answers(rig: LocalRig) -> Any:
    found = stream_buffer_service.answers(SESSION, rig.stream_id)
    assert found is not None
    return found


async def test_stopping_after_the_person_did_is_still_his_no(rig: LocalRig) -> None:
    """人先停掉，靈魂沒看輸出就自己叫停：還是他的「不」，下一個要他按."""
    run = await _running(rig)
    _stopped_by_him(rig)
    text = await rig.call({"action": "stop", "run": run})
    assert "the user stopped it" in text
    assert _answers(rig).refused is True
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


@pytest.mark.parametrize("together", ["stop and run", "stop and look"])
async def test_stopping_and_something_else_at_once(rig: LocalRig, together: str) -> None:
    """人停掉之後，同一則回覆同時叫了停止和別的：他的「不」還是算，指令等停止有回覆才決定."""
    run = await _running(rig)
    _stopped_by_him(rig)
    usual = rig.helper._usual

    async def slow(job: LocalJob) -> LocalJobResult:
        await asyncio.sleep(0.05)
        return usual(job)

    rig.helper.on["run_stop"] = slow
    stopping = asyncio.create_task(rig.call({"action": "stop", "run": run}))
    await _until(lambda: rig.helper.named("run_stop"))
    if together == "stop and look":
        await rig.call({"action": "result", "run": run})
    await rig.run()
    assert "the user stopped it" in await stopping
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_the_person_pressed_stop_just_before_touka_did(rig: LocalRig) -> None:
    """人按了、程式還沒收完，Touka 也叫停：小幫手說是人先停的，就算他說了不（ADR-0353 PR 6b）。"""
    run = await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(
        status="ok", data={"stopped": True, "by_person": True}
    )
    assert "the user stopped it" in await rig.call({"action": "stop", "run": run})
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_a_stop_that_comes_while_touka_is_looking(rig: LocalRig) -> None:
    """指令送出前正在問狀態，停止才進來：一樣等它的回覆，人停的還是算."""
    run = await _running(rig)
    _stopped_by_him(rig)
    asked, let_go = asyncio.Event(), asyncio.Event()

    async def slow(job: LocalJob) -> LocalJobResult:
        asked.set()
        await let_go.wait()
        return rig.helper.output_of(rig.helper.program, job.args["start"])

    rig.helper.on["run_output"] = slow
    running = asyncio.create_task(rig.run())
    await asked.wait()
    stopping = asyncio.create_task(rig.call({"action": "stop", "run": run}))
    await _until(lambda: rig.helper.named("run_stop"))
    let_go.set()
    await asyncio.gather(running, stopping)
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_a_second_stop_while_waiting_for_the_first(rig: LocalRig) -> None:
    """等 A 的停止回覆時，人早就停掉的 C 又被叫停：兩個的回覆都等到才決定."""
    first, second = await _running(rig), await _running(rig)
    let_go = {first: asyncio.Event(), second: asyncio.Event()}

    async def stop(job: LocalJob) -> LocalJobResult:
        await let_go[job.args["run"]].wait()
        return LocalJobResult(status="ok", data={"stopped": job.args["run"] == first})

    def output(job: LocalJob) -> LocalJobResult:
        his = job.args["run"] == second
        return rig.helper.output_of(Program(running=not his, why="stopped"), job.args["start"])

    rig.helper.on |= {"run_stop": stop, "run_output": output}
    stops = [asyncio.create_task(rig.call({"action": "stop", "run": first}))]
    await _until(lambda: len(rig.helper.named("run_stop")) == 1)
    asked = len(rig.helper.named("run_output"))
    third = asyncio.create_task(rig.run())
    await _until(lambda: len(rig.helper.named("run_output")) > asked)
    await asyncio.sleep(0.02)
    stops.append(asyncio.create_task(rig.call({"action": "stop", "run": second})))
    await _until(lambda: len(rig.helper.named("run_stop")) == 2)
    let_go[first].set()
    await asyncio.sleep(0.05)
    assert len(rig.sent) == 2  # 還在等第二個
    let_go[second].set()
    await asyncio.gather(third, *stops)
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_a_stop_that_did_not_arrive_is_not_touka_stopping_it(rig: LocalRig) -> None:
    """停止沒送到，接著看到它停了：不是 Touka 停的，就是人停的."""
    run = await _running(rig)
    _stopped_by_him(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    await rig.call({"action": "stop", "run": run})
    assert "the user stopped it" in await rig.call({"action": "result", "run": run})
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_looking_while_touka_stops_it_is_nobodys_no(rig: LocalRig) -> None:
    """Touka 的停止已經停掉它、回覆還在路上，同時看了輸出：不能算成人停的."""
    run = await _running(rig)
    usual = rig.helper._usual

    async def slow(job: LocalJob) -> LocalJobResult:
        answer = usual(job)
        await asyncio.sleep(0.1)
        return answer

    rig.helper.on["run_stop"] = slow
    stopping = asyncio.create_task(rig.call({"action": "stop", "run": run}))
    await _until(lambda: rig.helper.program.running is False)
    assert "Touka stopped it" in await rig.call({"action": "result", "run": run})
    assert "confirmed" in await stopping
    assert _answers(rig).refused is False
    rig.helper.program = Program()
    await rig.run()
    assert rig.sent[-1] == ("yolo", "")


async def test_a_stop_that_is_not_confirmed_leaves_it_open(rig: LocalRig) -> None:
    """停止還沒送到：不知道它是不是早就被人停了，下一個要他按；送到之後就不用."""
    run = await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    assert "has not answered yet" in await rig.call({"action": "stop", "run": run})
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "unsure")
    del rig.helper.on["run_stop"]
    (record, _later) = execution_module.get_local_runs()._runs.values()
    await _until(lambda: record.stopped)
    rig.helper.program = Program(running=True)  # 假的小幫手只有一份狀態：第二個還在跑
    await rig.run()
    assert rig.sent[-1] == ("yolo", "")


@pytest.mark.parametrize("how", ["seen before", "another lease"])
async def test_what_was_already_over_is_not_called_his(rig: LocalRig, how: str) -> None:
    """Touka 看過它正常結束，或租約換過了：問不到也不能說成是人停的."""
    run = await _running(rig)
    rig.helper.program.running = False
    if how == "seen before":
        await rig.call({"action": "result", "run": run})
    else:
        rig.helper.lease = "M" * 22
        await _until(lambda: rig.bridge.lease_for_run() == "M" * 22)
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    assert "the user stopped it" not in await rig.call({"action": "stop", "run": run})
    assert _answers(rig).refused is False


@pytest.mark.parametrize(("code", "counted"), [("helper_busy", True), ("run_unknown", False)])
async def test_when_touka_cannot_see_who_stopped_it(
    rig: LocalRig, code: str, counted: bool
) -> None:
    run = await _running(rig)
    _stopped_by_him(rig)
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="refused", code=code)
    await rig.call({"action": "stop", "run": run})
    assert _answers(rig).refused is counted


@pytest.mark.parametrize("why", ["ended", "paused"])
async def test_stopping_what_ended_by_itself_is_nobodys_no(rig: LocalRig, why: str) -> None:
    run = await _running(rig)
    rig.helper.program.running, rig.helper.program.why = False, why
    assert "confirmed" in await rig.call({"action": "stop", "run": run})
    assert _answers(rig).refused is False


async def test_a_stop_we_saw_but_did_not_count_is_counted_later(rig: LocalRig) -> None:
    """看到結束的那一次沒來得及記（後面的讀取失敗、那一輪被收掉）：下一個指令之前補記."""
    await _running(rig)
    _stopped_by_him(rig)
    runs = execution_module.get_local_runs()
    (record,) = runs._runs.values()
    await runs.read(record, 0)
    assert record.finished is True
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="error", code="helper_busy")
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_a_run_the_helper_forgot_is_asked_about_once(rig: LocalRig) -> None:
    """小幫手重開過：問不到的那一次要人按，之後不再每次都要他按."""
    await _running(rig)
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="refused", code="run_unknown")
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "unsure")
    for record in execution_module.get_local_runs()._runs.values():
        assert record.finished is True
    await rig.run()
    assert rig.sent[-1] == ("yolo", "")


@pytest.mark.parametrize("code", ["timed_out", "helper_offline", "helper_busy", "bad_result"])
async def test_a_program_that_started_is_never_called_not_started(rig: LocalRig, code: str) -> None:
    """開始了，第一次讀輸出卻失敗：靈魂要知道編號、知道不能重送，也看得到誰核准的."""
    rig.helper.program = Program(running=True)
    rig.helper.on["run_output"] = lambda _job: LocalJobResult(status="error", code=code)
    text = await rig.run(mode="Manual")
    assert "Run run-1 has started" in text
    assert "do not send the command again" in text
    assert "pressed approve" in text
    assert "nothing was changed" not in text
    assert "error_class" not in text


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


# --- 設定頁（ADR-0353 PR 7a） ------------------------------------------------------


_HE_PRESSED = (
    "The user pressed stop for this run in Touka's settings page. "
    "Do not start it again on your own."
)


def _runs() -> LocalRuns:
    return execution_module.get_local_runs()


async def _press(ident: str, person: str = PERSON, generation: int = 1) -> str:
    """配對的人在設定頁按停止."""
    return await _runs().stop_from_page(ident, person, generation)


def _record() -> module.LocalRun:
    return next(reversed(_runs()._runs.values()))


async def test_the_page_can_open_the_conversation_touka_remembers(rig: LocalRig) -> None:
    run = await _running(rig)
    job = _record().job
    rows = {"running": [run_row(job, run), run_row("unknown", "run-9")], "recent": [ended_row()]}
    rig.bridge.accept_run_report(1, run_report(**rows))
    listed = _runs().listed(PERSON)
    assert [row.session_id for row in listed.running or []] == [SESSION, None]
    assert [row.session_id for row in listed.recent or []] == [None]
    assert [row.session_id for row in _runs().listed("other").running or []] == [None, None]
    _record().generation = 2
    assert [row.session_id for row in _runs().listed(PERSON).running or []] == [None, None]


@pytest.mark.parametrize("by", ["job", "run"])
async def test_the_page_stops_one(rig: LocalRig, by: str) -> None:
    run = await _running(rig)
    job = _record().job
    assert await _press(job if by == "job" else run, PERSON) == "stopped"
    assert rig.helper.named("run_stop")[0].args == {"run": run, "job": job}
    text = await rig.call({"action": "result", "run": run})
    assert "did not finish: Touka stopped it." in text
    assert _HE_PRESSED in text
    assert await _press(job, PERSON) == "stopped"
    assert await _rest(rig) == 1


@pytest.mark.parametrize("who", ["another person", "another pairing", "made up"])
async def test_the_no_is_only_for_his_own(rig: LocalRig, who: str) -> None:
    """不是他這個配對開的：只問小幫手，別人的紀錄與「不」都不動."""
    run = await _running(rig)
    record = _record()
    if who == "another pairing":
        record.generation = 2
    rig.helper.program.running = False
    ident = {"made up": "nothing", "another pairing": record.job}.get(who, run)
    person = "other" if who == "another person" else PERSON
    looked = len(rig.helper.named("run_output"))
    assert await _press(ident, person) == "gone"
    assert len(rig.helper.named("run_output")) == looked, "不認得的不去讀它的輸出"
    assert (record.said_no, record.stopping) == (False, None)
    assert record in _runs()._runs.values(), "他的紀錄還在"
    assert _answers(rig).refused is False
    assert [job.args for job in rig.helper.named("run_stop")] == [{"run": ident, "job": ident}]


async def test_a_stop_while_it_is_still_getting_ready(rig: LocalRig) -> None:
    """小幫手還在等上一個收完：說是他按的停止，不能說成 Touka 收回去."""
    asked, let_go = asyncio.Event(), asyncio.Event()

    async def slow(job: LocalJob) -> LocalJobResult:
        await rig.helper.ask(job)
        asked.set()
        await let_go.wait()
        return LocalJobResult(status="refused", code="run_withdrawn")

    rig.helper.on["run"] = slow
    rig.helper.program = Program(running=True)
    starting = asyncio.create_task(rig.run())
    await asked.wait()
    assert await _press(_record().job, PERSON) == "stopped"
    let_go.set()
    text = await starting
    assert "The user pressed stop for this command" in text
    assert "took this command back" not in text
    assert _answers(rig).refused is True


async def test_a_press_after_the_soul_stopped_it_is_not_the_reason(rig: LocalRig) -> None:
    """靈魂先停的：不能說成是人停掉的，只說他也按過."""
    run = await _running(rig)
    assert "confirmed it" in await rig.call({"action": "stop", "run": run})
    assert await _press(run, PERSON) == "stopped"
    text = await rig.call({"action": "result", "run": run})
    assert "did not finish: Touka stopped it." in text
    assert "the user stopped it" not in text
    assert _HE_PRESSED in text


async def test_stopping_from_the_page_is_a_no_at_once(rig: LocalRig) -> None:
    """按下的那一刻就算，不等小幫手回：同時要送出的指令也要人按."""
    run = await _running(rig)
    let_go = asyncio.Event()

    async def slow(_job: LocalJob) -> LocalJobResult:
        await let_go.wait()
        return LocalJobResult(status="ok", data={"stopped": True, "by_person": False})

    rig.helper.on["run_stop"] = slow
    pressing = asyncio.create_task(_press(run, PERSON))
    await asyncio.sleep(0)
    assert _answers(rig).refused is True
    sending = asyncio.create_task(rig.run())
    await asyncio.sleep(0.05)
    let_go.set()
    assert await pressing == "stopped"
    await sending
    assert rig.sent[-1] == ("helper_prompt", "refused")


@pytest.mark.parametrize("ended", [False, True])
async def test_without_a_turn_the_no_waits_for_the_next_one(rig: LocalRig, *, ended: bool) -> None:
    """那一輪早就結束了：下一輪第一個照模式放行的指令改成要人按，只算一次；剛好跑完的也算."""
    run = await _running(rig)
    await stream_buffer_service.finish(SESSION)
    if ended:
        rig.helper.program.running = False
    assert await _press(run, PERSON) == ("gone" if ended else "stopped")
    entry = await stream_buffer_service.create(SESSION, identity=rig.ctx["ui_requester"])
    rig.ctx["turn_stream_id"] = entry.stream_id
    rig.helper.program = Program()
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")
    entry = await stream_buffer_service.create(SESSION, identity=rig.ctx["ui_requester"])
    rig.ctx["turn_stream_id"] = entry.stream_id
    await rig.run()
    assert rig.sent[-1] == ("yolo", "")


async def test_it_ended_just_before_the_press(rig: LocalRig) -> None:
    """按的時候已經跑完：照實寫結束碼，另外說他按過；不能說成被停掉."""
    run = await _running(rig)
    rig.helper.program = Program(b"done\n", code=3)
    assert await _press(run, PERSON) == "gone"
    text = await rig.call({"action": "result", "run": run})
    assert "ended with exit code 3" in text
    assert _HE_PRESSED in text
    assert "did not finish" not in text


async def test_the_soul_hears_about_a_stop_that_is_not_done_yet(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "PAGE_STOP_WAIT_SECONDS", 0.05)
    run = await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    assert await _press(run, PERSON) == "asked"
    text = await rig.call({"action": "result", "run": run})
    assert "still running" in text
    assert "The user pressed stop for this run" in text
    assert "has not answered yet" in await rig.call({"action": "stop", "run": run})
    del rig.helper.on["run_stop"]
    await _until(lambda: _record().stopped)
    text = await rig.call({"action": "stop", "run": run})
    assert "The user pressed stop for this run" in text


async def test_the_page_does_not_wait_forever(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小幫手遲遲不回：先回「已經去說了」，背景照樣送到."""
    monkeypatch.setattr(module, "PAGE_STOP_WAIT_SECONDS", 0.05)
    run = await _running(rig)
    let_go = asyncio.Event()

    async def slow(job: LocalJob) -> LocalJobResult:
        await let_go.wait()
        return rig.helper._usual(job)

    rig.helper.on["run_stop"] = slow
    for _ in range(2):  # 連按兩次只送一條
        async with asyncio.timeout(1):
            assert await _press(run, PERSON) == "asked"
    let_go.set()
    await _until(lambda: _record().stopped)
    assert await _rest(rig) == 1


async def test_pressing_again_after_touka_gave_up_sends_again(rig: LocalRig) -> None:
    run = await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    _record().until = 0
    assert await _press(run, PERSON) == "asked"
    await _until(lambda: _record().finished)
    before = await _rest(rig)
    del rig.helper.on["run_stop"]
    assert await _press(run, PERSON) == "stopped"
    assert await _rest(rig) == before + 1


@pytest.mark.parametrize("report", ["none", "with a made-up job", "without it"])
@pytest.mark.parametrize("lease", ["open", "paused"])
async def test_after_a_restart_the_helper_is_asked(rig: LocalRig, report: str, lease: str) -> None:
    """Touka 重開後什麼都不記得：照他按的編號直接問小幫手，回報怎麼寫都一樣；不算「不」."""
    rows = [] if report == "without it" else [run_row("job-forged", "run-7")]
    if report != "none":
        rig.bridge.accept_run_report(1, run_report(running=rows))
    if lease == "paused":
        rig.helper.lease = None
        await _until(lambda: rig.bridge.lease_for_run() is None)
    rig.helper.program = Program(running=True)
    turns = {"n": 0}

    def busy_once(job: LocalJob) -> LocalJobResult:
        turns["n"] += 1
        if turns["n"] == 1:
            return LocalJobResult(status="refused", code="helper_busy")
        return rig.helper._usual(job)

    rig.helper.on["run_stop"] = busy_once
    assert await _press("run-7", PERSON) == "asked"
    await _until(lambda: _record().stopped)  # 第一次沒成，照樣重送
    sent = [job.args for job in rig.helper.named("run_stop")]
    assert sent == [{"run": "run-7", "job": "run-7"}] * 2
    assert _answers(rig).refused is False
    assert await _press("run-7", PERSON) == "stopped"
    assert await _rest(rig) == 2, "只送停止，不去讀它的輸出"
    assert rig.helper.named("run_output") == []


async def test_a_run_that_touka_does_not_know_is_not_asked_about_forever(rig: LocalRig) -> None:
    """送不到就停在一分鐘；再按一次又重新算，還是沒送到也照樣重送（獨立審查）."""
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    for _ in range(2):
        assert await _press("run-7", PERSON) == "asked"
        assert 0 < _record().until - module._seconds() <= module.STOP_UNKNOWN_SECONDS
        _record().until = 0
        await _until(lambda: _record().finished)
        settled = await _rest(rig)
        assert await _rest(rig) == settled
    assert await _press("run-7", PERSON) == "asked"
    _record().until = module._seconds() + 0.5
    assert await _press("run-7", PERSON) == "asked"
    assert _record().until - module._seconds() > 50, "還在送的時候再按，也重新算一分鐘"
    del rig.helper.on["run_stop"]
    await _until(lambda: _record().stopped)
    assert await _rest(rig) >= settled + 2


async def test_pressing_many_times_asks_once(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Touka 早就看到它結束了、小幫手回得慢：連按不會一次送好幾件."""
    monkeypatch.setattr(module, "PAGE_STOP_WAIT_SECONDS", 0.02)
    run = await _running(rig)
    _runs().close(_record())
    let_go = asyncio.Event()

    async def slow(job: LocalJob) -> LocalJobResult:
        await let_go.wait()
        return rig.helper._usual(job)

    rig.helper.on["run_stop"] = slow
    assert [await _press(run) for _ in range(4)] == ["asked"] * 4
    let_go.set()
    await _until(lambda: _record().stopped)
    assert await _rest(rig) == 1


async def _press_before_the_helper_is_back(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> str:
    """Touka 剛重開、小幫手還沒來過就按；假的小幫手不會剛好搶先來輪詢."""
    with monkeypatch.context() as restarted:
        restarted.setattr(type(rig.bridge), "online", property(lambda _bridge: False))
        rig.bridge._generation = None
        return await _press("run-7")


async def test_a_new_pairing_ends_a_stop_from_before_the_helper_was_back(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剛重開時按的是舊配對的：換了配對就不送給新的."""
    assert await _press_before_the_helper_is_back(rig, monkeypatch) == "asked"
    rig.helper.gone = True
    rig.bridge.invalidate(2)
    new_helper = asyncio.create_task(rig.bridge.poll(2, VERSION, hold=60))
    await _until(lambda: _record().finished)
    assert not new_helper.done(), "新配對的小幫手收到了舊配對的停止"
    new_helper.cancel()


async def test_a_stop_before_the_helper_is_back_is_still_sent(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Touka 剛重開、小幫手還沒來過就按：它來了之後要送到，不能當成換了配對（獨立審查）."""
    rig.helper.program = Program(running=True)
    assert await _press_before_the_helper_is_back(rig, monkeypatch) == "asked"
    rig.bridge._generation = None
    assert _runs()._over(_record()) is False, "還沒來過的不算換了配對，等多久都一樣"
    await _until(lambda: _record().stopped)
    assert rig.helper.named("run_stop")[0].args["run"] == "run-7"
    assert await _press("run-7", PERSON) == "stopped"


async def test_a_run_whose_number_never_arrived_is_found_by_its_job(rig: LocalRig) -> None:
    """開始時的回覆沒收到，Touka 只有工作編號：頁面給執行編號也認得出來，算他的「不」."""
    await _running(rig)
    record = _record()
    record.id = ""
    rig.bridge.accept_run_report(1, run_report(running=[run_row(record.job, "run-1")]))
    assert await _press("run-1", PERSON) == "stopped"
    assert (record.said_no, record.stopped) == (True, True)
    assert _answers(rig).refused is True


@pytest.mark.parametrize("over", [False, True])
async def test_a_forged_row_does_not_stop_another_one(rig: LocalRig, *, over: bool) -> None:
    """回報說 run-7 是別的工作（還在跑的，或沒有編號、早就結束的）：照他按的編號問，不能停錯."""
    await _running(rig)
    record = _record()
    if over:
        record.id = ""
        _runs().close(record)
    rig.bridge.accept_run_report(1, run_report(running=[run_row(record.job, "run-7")]))
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="ok", data={"stopped": False})
    assert await _press("run-7", PERSON) == "gone"
    assert rig.helper.named("run_stop")[0].args == {"run": "run-7", "job": "run-7"}
    assert (record.said_no, record.stopping) == (False, None)


@pytest.mark.parametrize("report", ["none", "almost over", "paused", "ended", "old"])
async def test_what_the_helper_shows_changes_nothing_about_a_run(
    rig: LocalRig, report: str
) -> None:
    """回報只給人看：期限、停止有沒有送到，都不看它（有權杖的人能假造）."""
    seen = {
        "almost over": run_report(lease=lease_seen(seconds=1)),
        "old": run_report(lease=lease_seen(seconds=1)),
        "paused": run_report(lease=lease_seen("paused", seconds=1)),
        "ended": run_report(lease=lease_seen("none", last_end={"id": LEASE, "reason": "expired"})),
    }.get(report)
    if seen is not None:
        rig.bridge.accept_run_report(1, seen)
    if report == "old":
        rig.bridge._run_report = module.replace(rig.bridge._run_report, received_at=-1e9)
    run = await _running(rig)
    assert _record().until - module._seconds() > 3000
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="refused", code="helper_busy")
    assert "has not answered yet" in await rig.call({"action": "stop", "run": run})
    await _until(lambda: len(rig.helper.named("run_stop")) >= 3)
    del rig.helper.on["run_stop"]
    await _until(lambda: _record().stopped)

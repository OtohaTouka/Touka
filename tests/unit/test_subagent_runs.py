"""子代理做了什麼記得下來（ADR-0359 PR 2）：三條派工路都記步驟與完整輸出，只給畫面看.

子代理的串流是假的（固定的 SSE），其他都是真的；全在 sandbox，不連網路。
誰看得到見 ``tests/proxy/test_subagent_runs_security.py``。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.session_activity import ACTIVITY_LABEL_CHARS
from src.services import auto_reviewer, continuity_service, subagent_outputs
from src.services import subagent_runs as runs
from src.services.dispatch_callback_store import _reset_callback_store, get_callback_store
from src.services.hooks.stopping import stop_baseline
from src.services.resource_manager import resource_manager
from src.services.rhythm_service import rhythm_service
from src.services.temp_records import record_name
from src.tools import subagent_tools as st
from src.utils import tool_records
from src.utils.time_utils import get_monotonic_ms
from src.utils.tool_step_collector import MAX_STORED_STEPS, TRUNCATED_NOTE, ToolStepCollector

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Iterator

SESSION = "sess-runs"
CALL = "call_1"
KEY = (SESSION, CALL)
GUARD_S = 10.0
KEY_TEXT = "sk-" + "a1B2c3D4" * 6
SOUL = AgentIdentity.for_role("Sumi", "Owner", capabilities=["*"])
HUMAN = AgentIdentity.for_role("user-a", "normal", is_human=True, owned_agents=["Sumi"])


def _sse(event: dict[str, Any]) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


def _text(text: str) -> str:
    return _sse({"choices": [{"delta": {"content": text}}]})


def _start(call_id: str = "s1", **args: Any) -> str:
    return _sse({"type": "tool_start", "id": call_id, "tool": "read", "args": args})


def _result(call_id: str = "s1", result: Any = "看到了", **extra: Any) -> str:
    event = {"type": "tool_result", "id": call_id, "tool": "read", "result": result}
    return _sse({"status": "success", **event, **extra})


class _FakeRequest:
    tools: list[dict[str, Any]] | None = None
    model = "grok-4"


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    _reset_callback_store()
    resource_manager.remove_dir(runs._runs_dir(), missing_ok=True)
    yield
    _reset_callback_store()
    resource_manager.remove_dir(runs._runs_dir(), missing_ok=True)


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """換掉子代理的串流：照順序吐出這些段；段是 ``asyncio.Event`` 就停在那裡等它."""

    def _use(*chunks: Any) -> None:
        async def _chunks() -> AsyncGenerator[str]:
            for chunk in chunks:
                if isinstance(chunk, asyncio.Event):
                    await chunk.wait()
                else:
                    yield chunk

        async def _factory(*_args: Any, **_kw: Any) -> AsyncGenerator[str]:
            return _chunks()

        async def _assemble(**_kw: Any) -> _FakeRequest:
            return _FakeRequest()

        monkeypatch.setattr(st, "get_stream_generator", _factory)
        monkeypatch.setattr(st, "_assemble_subagent_request", _assemble)

    return _use


def _ctx(**extra: Any) -> dict[str, Any]:
    rhythm_service.clear_interrupt(SESSION)
    return {"session_id": SESSION, **stop_baseline(SESSION), **extra}


async def _waited(ctx: dict[str, Any]) -> dict[str, Any]:
    answer = await st._dispatch_and_wait(
        goal="g", identity=SOUL, request_id="r", base_ctx=ctx, model=None, task_id="t",
        read_only=False, call_id=CALL,
    )  # fmt: skip
    return json.loads(answer)["result"]


async def _grouped(ctx: dict[str, Any]) -> dict[str, Any]:
    (result,) = await st.run_subagent_group(
        subtasks=[{"goal": "g", "task_id": "t"}], parent_identity=SOUL,
        parent_request_id="r", base_ctx=ctx, model=None, call_id=CALL,
    )  # fmt: skip
    return result


async def _background(ctx: dict[str, Any]) -> dict[str, Any]:
    answer = await st.dispatch_subagent(
        goal="g", task_id="t", identity=SOUL, request_id="r", _ctx=ctx, _call_id=CALL
    )
    token = json.loads(answer)["callback_token"]
    return await get_callback_store().wait_for_result(token, timeout=GUARD_S)


WAYS = {
    "等它做完": (_waited, KEY),
    "群組": (_grouped, (SESSION, CALL + "#1")),
    "背景": (_background, KEY),
}
EACH_WAY = pytest.mark.parametrize("way", WAYS)


def _files() -> list[str]:
    return sorted(rel for rel, _size, _mtime in resource_manager.stat_files(runs._runs_dir()))


async def _open(**extra: Any) -> runs.SubagentRun:
    args = {"parent_agent_id": "Sumi", "label": "t", "incognito": False, "requester": None}
    run = runs.open_run(SESSION, CALL, **{**args, **extra})
    assert run is not None
    return run


# --- 三條派工路都記 ---------------------------------------------------------------------------- #


@EACH_WAY
async def test_every_way_of_dispatching_records_steps_and_output(
    way: str, stream: Callable[..., None]
) -> None:
    dispatch, key = WAYS[way]
    stream(_text("先看一下。"), _start(path="a.txt"), _result(finished_at=5, duration_ms=3),
           _text("做完了。"))  # fmt: skip
    payload = await dispatch(_ctx())
    assert runs.held_run(key) is None  # 結束後讀硬碟，不留在記憶體
    record = await runs.stored_run(key)
    assert record is not None
    (step,) = record.steps
    assert (step["id"], step["tool"], step["args"]) == ("s1", "read", {"path": "a.txt"})
    assert (step["status"], step["result"], step["finishedAt"]) == ("success", "看到了", 5)
    assert record.output == "先看一下。做完了。" == payload["result_summary"]
    assert record.output_chars == len(record.output)
    assert (record.label, record.parent_agent_id) == ("t", "Sumi")
    assert record.outcome == "partial"  # 沒附回報塊
    assert 0 < record.started_at <= record.finished_at


async def test_the_steps_so_far_can_be_seen_while_it_runs(stream: Callable[..., None]) -> None:
    gate = asyncio.Event()
    stream(_start(), gate, _result(), _text("好了"))
    task = asyncio.create_task(_waited(_ctx()))
    async with asyncio.timeout(GUARD_S):
        while not ((run := runs.held_run(KEY)) and run.steps.steps):
            await asyncio.sleep(0)
    assert run.record is None
    assert [step["status"] for step in run.steps.steps] == ["running"]
    assert await runs.stored_run(KEY) is None
    gate.set()
    await asyncio.wait_for(task, GUARD_S)
    record = await runs.stored_run(KEY)
    assert record is not None
    assert [step["status"] for step in record.steps] == ["success"]


@EACH_WAY
async def test_a_model_error_keeps_the_reason_and_everything_it_wrote(
    way: str, stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """結果欄只放結尾 4000 字；畫面看的完整輸出連開頭都在."""
    dispatch, key = WAYS[way]
    long = "開頭記號" + "字" * 6000 + "結尾"
    stream(_start(), _text(long))
    original = st._drain_text

    async def _drain(*args: Any) -> str:
        raise st.SubagentModelError("rate_limit", await original(*args))

    monkeypatch.setattr(st, "_drain_text", _drain)
    payload = await dispatch(_ctx())
    assert payload["status"] == "FAILED"
    assert "開頭記號" not in payload["result_summary"]
    record = await runs.stored_run(key)
    assert record is not None
    assert record.outcome == "failed"
    assert record.output.startswith("模型錯誤（rate_limit）")
    assert "開頭記號" in record.output
    assert len(record.steps) == 1


async def test_stopping_the_conversation_is_recorded_as_cancelled(
    stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(st, "STOP_CHECK_SECONDS", 0.01)
    stream(_text("寫到一半"), _start(), asyncio.Event())
    task = asyncio.create_task(_waited(_ctx()))
    async with asyncio.timeout(GUARD_S):
        while not ((run := runs.held_run(KEY)) and run.steps.steps):
            await asyncio.sleep(0)
    rhythm_service.interrupt_session(SESSION)
    payload = await asyncio.wait_for(task, GUARD_S)
    assert payload["status"] == "CANCELLED"
    record = await runs.stored_run(KEY)
    assert record is not None
    assert record.outcome == "cancelled"
    assert "寫到一半" in record.output


async def test_a_blocked_step_and_its_notices_are_kept(stream: Callable[..., None]) -> None:
    stream(
        _sse({"type": "tool_result", "id": "b1", "tool": "write", "status": "error",
              "error_class": "permission_denied", "result": "需要核准"}),
        _sse({"type": "turn_notice", "kind": "approval_blocked",
              "params": {"call_id": "b1", "tool": "write", "detail": f"用 {KEY_TEXT} 寫"}}),
        _text("沒寫成"),
    )  # fmt: skip
    await _waited(_ctx())
    record = await runs.stored_run(KEY)
    assert record is not None
    (step,) = record.steps
    assert step["blocked"] is True
    assert step["errorClass"] == "permission_denied"
    (notice,) = record.notices
    assert notice["kind"] == "approval_blocked"
    assert (notice["params"]["call_id"], notice["params"]["tool"]) == ("b1", "write")
    assert KEY_TEXT not in str(notice)  # 小提示也遮過


async def test_too_many_steps_are_counted(stream: Callable[..., None]) -> None:
    stream(*(_start(f"s{n}") for n in range(MAX_STORED_STEPS + 3)), _text("好"))
    await _waited(_ctx())
    record = await runs.stored_run(KEY)
    assert record is not None
    assert (len(record.steps), record.steps_dropped) == (MAX_STORED_STEPS, 3)


@pytest.mark.parametrize("missing", ["session", "call"])
async def test_without_a_conversation_or_a_call_id_nothing_is_recorded(
    missing: str, stream: Callable[..., None]
) -> None:
    stream(_start(), _text("好"))
    ctx = _ctx() if missing == "call" else {}
    call_id = None if missing == "call" else CALL
    await st._dispatch_and_wait(
        goal="g", identity=SOUL, request_id="r", base_ctx=ctx, model=None, task_id="t",
        read_only=False, call_id=call_id,
    )  # fmt: skip
    assert not runs._live
    assert not runs._kept
    assert _files() == []


# --- 不進主代理 -------------------------------------------------------------------------------- #


@EACH_WAY
async def test_the_parent_gets_nothing_new(
    way: str, stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """交回的結果和沒有記步驟時完全一樣：沒有多欄位，也沒有子代理的工具、參數或結果."""
    chunks = (_start(path="secret-place.txt"), _result(result="工具讀到的內容"), _text("做完了"))
    stream(*chunks)
    recorded = await WAYS[way][0](_ctx())
    monkeypatch.setattr(st, "open_run", lambda *_a, **_kw: None)
    stream(*chunks)
    assert recorded == await WAYS[way][0](_ctx())
    text = json.dumps(recorded, ensure_ascii=False)
    for private in ("read", "secret-place", "工具讀到的內容"):
        assert private not in text


@pytest.mark.parametrize("module", [auto_reviewer, continuity_service, tool_records])
def test_what_the_model_reads_never_touches_the_records(module: Any) -> None:
    assert "subagent_runs" not in inspect.getsource(module)


# --- 無痕、失敗與取消只留記憶體 ---------------------------------------------------------------- #


@EACH_WAY
async def test_incognito_never_touches_the_disk(way: str, stream: Callable[..., None]) -> None:
    dispatch, key = WAYS[way]
    stream(_start(), _result(), _text("做完了"))
    await dispatch(_ctx(incognito=True, ui_requester=HUMAN))
    assert _files() == []
    run = runs.held_run(key)
    assert run is not None
    assert run.record is not None
    assert (run.incognito, run.requester) == (True, HUMAN)
    assert (run.record.outcome, run.record.output) == ("partial", "做完了")


async def test_a_disk_error_keeps_it_in_memory_and_still_hands_back_the_result(
    stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full(*_args: Any, **_kw: Any) -> None:
        raise OSError

    monkeypatch.setattr(resource_manager, "write_json", _full)
    stream(_start(), _text("做完了"))
    assert (await _waited(_ctx()))["result_summary"] == "做完了"
    run = runs.held_run(KEY)
    assert run is not None
    assert run.record is not None
    assert run.record.output == "做完了"


async def test_a_record_that_cannot_be_finished_is_dropped(
    stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """留著沒有結果的紀錄，畫面會一直寫「還在跑」."""

    def _boom(_text: str) -> str:
        raise KeyError

    monkeypatch.setattr(runs, "mask_text", _boom)
    stream(_text("做完了"))
    assert (await _waited(_ctx()))["result_summary"] == "做完了"
    assert runs.held_run(KEY) is None


async def test_tearing_the_turn_down_leaves_a_cancelled_record_in_memory(
    stream: Callable[..., None],
) -> None:
    stream(_start(), asyncio.Event())
    task = asyncio.create_task(_waited(_ctx()))
    async with asyncio.timeout(GUARD_S):
        while not ((run := runs.held_run(KEY)) and run.steps.steps):
            await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    run = runs.held_run(KEY)
    assert run is not None
    assert run.record is not None
    assert (run.record.outcome, len(run.record.steps)) == ("cancelled", 1)
    assert _files() == []


async def test_a_cancelled_record_that_cannot_be_finished_still_lets_the_cancel_through(
    stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """整理紀錄時出錯蓋掉取消的話，等結果的一方會空等，紀錄也會一直寫「還在跑」."""

    def _boom(_step: Any) -> Any:
        raise RecursionError

    stream(_start(), asyncio.Event())
    task = asyncio.create_task(_waited(_ctx()))
    async with asyncio.timeout(GUARD_S):
        while not ((run := runs.held_run(KEY)) and run.steps.steps):
            await asyncio.sleep(0)
    monkeypatch.setattr(runs, "mask_step", _boom)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runs.held_run(KEY) is None


async def test_a_step_that_cannot_be_recorded_does_not_stop_the_subagent(
    stream: Callable[..., None],
) -> None:
    """參數巢狀太深時收集器會出錯：少記一步，子代理照樣做完."""
    deep = '{"a": ' * 1_500 + "1" + "}" * 1_500
    broken = 'data: {"type": "tool_start", "id": "s1", "tool": "read", "args": ' + deep + "}\n\n"
    stream(broken, _start("s2"), _result("s2"), _text("做完了"))
    assert (await _waited(_ctx()))["result_summary"] == "做完了"
    record = await runs.stored_run(KEY)
    assert record is not None
    assert [step["id"] for step in record.steps] == ["s2"]


async def test_characters_that_cannot_be_stored_do_not_lose_the_record(
    stream: Callable[..., None],
) -> None:
    stream(_start(path="a\udcff.txt"), _result(result="\ud83d"), _text("檔名有怪字 \udcff"))
    await _waited(_ctx())
    record = await runs.stored_run(KEY)
    assert record is not None
    assert record.output == "檔名有怪字 ?"
    record.model_dump_json()


async def test_saving_never_leaves_a_moment_without_a_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """先寫好硬碟才從記憶體拿掉；寫檔不在事件迴圈的執行緒上."""
    run, saved, close = await _open(), [], runs._close

    def _write(*args: Any) -> bool:
        assert threading.get_ident() != loop_thread
        assert runs.held_run(KEY) is run
        return write(*args)

    def _closing(*args: Any, **kw: Any) -> None:
        saved.append(_files())
        close(*args, **kw)

    loop_thread, write = threading.get_ident(), runs._write
    monkeypatch.setattr(runs, "_write", _write)
    monkeypatch.setattr(runs, "_close", _closing)
    await runs.finish_run(run, "done", "x")
    assert saved == [[record_name(*KEY)]]
    assert runs.held_run(KEY) is None


async def test_being_cancelled_while_saving_does_not_leave_it_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writing, go_on = threading.Event(), threading.Event()
    write = runs._write

    def _slow(*args: Any) -> bool:
        writing.set()
        go_on.wait(GUARD_S)
        return write(*args)

    monkeypatch.setattr(runs, "_write", _slow)
    task = asyncio.create_task(runs.finish_run(await _open(), "done", "x"))
    assert await asyncio.to_thread(writing.wait, GUARD_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runs.held_run(KEY) is None
    go_on.set()
    async with asyncio.timeout(GUARD_S):  # 檔照樣寫完，紀錄不會整筆不見
        while await runs.stored_run(KEY) is None:
            await asyncio.sleep(0.01)


async def test_saving_does_not_hold_a_place_in_the_group(
    stream: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """第一個還在存檔時，第二個就能開始跑."""
    second_started, real = asyncio.Event(), runs.finish_run

    async def _finish(run: Any, *args: Any) -> None:
        if run.key[1].endswith("#1"):
            async with asyncio.timeout(GUARD_S):
                await second_started.wait()
        else:
            second_started.set()
        await real(run, *args)

    monkeypatch.setattr(st, "finish_run", _finish)
    stream(_text("做完了"))
    results = await st.run_subagent_group(
        subtasks=[{"goal": "a"}, {"goal": "b"}], parent_identity=SOUL, parent_request_id="r",
        base_ctx=_ctx(), model=None, call_id=CALL, concurrency=1,
    )  # fmt: skip
    assert [result["result_summary"] for result in results] == ["做完了", "做完了"]


async def test_recording_closes_the_stream_it_wraps() -> None:
    closed = []

    async def _stream() -> AsyncGenerator[str]:
        try:
            yield _text("一")
            yield _text("二")
        finally:
            closed.append(True)

    wrapped = st._recorded(_stream(), ToolStepCollector())
    await anext(wrapped)
    await wrapped.aclose()
    assert closed == [True]


async def test_records_in_memory_are_limited_in_time_and_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = runs.get_current_epoch()
    for number in range(runs.MEMORY_KEEP + 1):
        run = runs.open_run(SESSION, f"c{number}", parent_agent_id="Sumi", label="t",
                            incognito=True, requester=HUMAN)  # fmt: skip
        await runs.finish_run(run, "done", "x")
    assert runs.held_run((SESSION, "c0")) is None
    assert runs.held_run((SESSION, "c1")) is not None
    later = started + runs.MEMORY_KEEP_SECONDS + 60
    monkeypatch.setattr(runs, "get_current_epoch", lambda: later)
    assert runs.held_run((SESSION, "c1")) is None


# --- 同一個編號又派一次 ------------------------------------------------------------------------ #


async def test_a_new_dispatch_with_the_same_call_id_replaces_the_old_record() -> None:
    await runs.finish_run(await _open(label="舊"), "done", "舊的")
    new = await _open(label="新")
    assert runs.held_run(KEY) is new
    await runs.finish_run(new, "done", "新的")
    record = await runs.stored_run(KEY)
    assert record is not None
    assert (record.label, record.output) == ("新", "新的")


async def test_the_old_record_does_not_come_back_when_the_new_one_is_memory_only() -> None:
    """新的那次被取消、只留在記憶體：過期之後不能又查到上一次的."""
    await runs.finish_run(await _open(), "done", "舊")
    assert _files() == [record_name(*KEY)]
    runs.abandon_run(await _open())
    assert _files() == []


async def test_an_old_run_still_saving_does_not_bring_its_record_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """舊的正在整理紀錄時派了新的：舊的整理完不再寫檔."""
    preparing, go_on = threading.Event(), threading.Event()
    finished = runs._finished

    def _slow(*args: Any) -> Any:
        preparing.set()
        go_on.wait(GUARD_S)
        return finished(*args)

    monkeypatch.setattr(runs, "_finished", _slow)
    saving = asyncio.create_task(runs.finish_run(await _open(), "done", "舊"))
    assert await asyncio.to_thread(preparing.wait, GUARD_S)
    newer = await _open()
    go_on.set()
    await saving
    assert _files() == []
    assert runs.held_run(KEY) is newer


@pytest.mark.parametrize("error", [PermissionError, ValueError])
async def test_an_old_file_that_cannot_be_removed_does_not_stop_the_dispatch(
    error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _locked(*_args: Any) -> None:
        raise error

    monkeypatch.setattr(resource_manager, "remove_file", _locked)
    assert runs.held_run((await _open()).key) is not None


async def test_the_name_is_short_and_masked() -> None:
    label = "長" * (ACTIVITY_LABEL_CHARS - 12) + f" {KEY_TEXT}"  # 截在金鑰中間，留下的太短認不出來
    await runs.finish_run(await _open(label=label), "done", "x")
    record = await runs.stored_run(KEY)
    assert record is not None
    assert KEY_TEXT[:9] not in record.label
    assert record.label.startswith("長長")
    assert len(record.label) <= ACTIVITY_LABEL_CHARS


async def test_a_key_cut_where_the_scan_stops_is_dropped() -> None:
    """前面一長段遮短之後，切在第 1,000 字的半把金鑰會移進看得到的 80 字."""
    long_value = "A_TOKEN=" + "a" * (runs._LABEL_SCAN_CHARS - 20) + " "
    run = await _open(label=long_value + KEY_TEXT)
    assert KEY_TEXT[:9] not in run.shown_label


async def test_a_huge_name_is_not_scanned_to_the_end_every_time() -> None:
    """代號是模型寫的、沒有上限；畫面每幾秒讀一次，遮罩在事件迴圈上跑."""
    run = await _open(label="password='" * 100_000)
    started = get_monotonic_ms()
    for _ in range(20):
        assert len(run.shown_label) <= ACTIVITY_LABEL_CHARS
    assert get_monotonic_ms() - started < 2_000


async def test_an_older_run_finishing_late_never_overwrites_the_newer_one() -> None:
    old = await _open(label="舊")
    new = await _open(label="新")
    await runs.finish_run(old, "done", "舊的")
    assert runs.held_run(KEY) is new
    assert _files() == []
    await runs.finish_run(new, "done", "新的")
    await runs.finish_run(old, "done", "舊的")
    runs.abandon_run(old)
    record = await runs.stored_run(KEY)
    assert record is not None
    assert record.output == "新的"
    assert runs.held_run(KEY) is None


# --- 硬碟上的紀錄 ------------------------------------------------------------------------------ #


async def test_the_file_is_in_system_temp_and_its_name_hides_the_ids() -> None:
    await runs.finish_run(await _open(), "done", "x")
    assert _files() == [record_name(SESSION, CALL)]
    assert SESSION not in _files()[0]
    assert runs._runs_dir().as_posix().endswith("/temp/subagent_runs")


@pytest.mark.parametrize("content", ["不是 JSON", "[]", '{"label": "t"}'])
async def test_a_file_that_makes_no_sense_counts_as_missing(content: str) -> None:
    await runs.finish_run(await _open(), "done", "x")
    resource_manager.write_file_text(runs._run_path(KEY), content)
    assert await runs.stored_run(KEY) is None


async def test_records_are_kept_for_seven_days(monkeypatch: pytest.MonkeyPatch) -> None:
    await runs.finish_run(await _open(), "done", "x")
    started = runs.get_current_epoch()
    monkeypatch.setattr(runs, "get_current_epoch", lambda: started + 7 * 86400 - 60)
    assert await runs.stored_run(KEY) is not None
    monkeypatch.setattr(runs, "get_current_epoch", lambda: started + 7 * 86400 + 60)
    assert await runs.stored_run(KEY) is None
    assert _files() == [record_name(*KEY)]  # 讀的時候不掃資料夾，存下一筆或重啟時才刪


async def test_saving_prunes_old_records_and_survives_a_failing_prune(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await runs.finish_run(await _open(), "done", "舊")
    started = runs.get_current_epoch()
    monkeypatch.setattr(runs, "get_current_epoch", lambda: started + 8 * 86400)
    newer = runs.open_run(SESSION, "call_2", parent_agent_id="Sumi", label="t",
                          incognito=True, requester=HUMAN)  # fmt: skip
    await runs.finish_run(newer, "done", "新")  # 無痕不碰硬碟，也不清
    assert _files() == [record_name(*KEY)]
    third = runs.open_run(SESSION, "call_3", parent_agent_id="Sumi", label="t",
                          incognito=False, requester=None)  # fmt: skip
    await runs.finish_run(third, "done", "新")
    assert _files() == [record_name(SESSION, "call_3")]  # 舊的清掉了

    def _broken(*_args: Any) -> int:
        raise OSError

    monkeypatch.setattr(runs, "prune_older_than", _broken)
    await runs.finish_run(await _open(), "done", "x")
    assert len(_files()) == 2


async def test_a_huge_output_keeps_both_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subagent_outputs, "MAX_OUTPUT_CHARS", 100)
    await runs.finish_run(await _open(), "done", "頭" + "x" * 500 + "尾")
    record = await runs.stored_run(KEY)
    assert record is not None
    assert (record.output[0], record.output[-1]) == ("頭", "尾")
    assert record.output_chars == 502 != len(record.output)


# --- 遮金鑰 ------------------------------------------------------------------------------------ #


async def test_keys_are_masked_before_anything_is_stored(stream: Callable[..., None]) -> None:
    stream(
        _start(path="a", password="hunter2-hunter2", text=f"用 {KEY_TEXT} 登入"),
        _result(result=f'{{"token": "plain-value-123"}} Authorization: Bearer {KEY_TEXT}'),
        _text(f"金鑰是 {KEY_TEXT}，其他照舊"),
    )
    await _waited(_ctx())
    stored = resource_manager.read_file_text(runs._run_path(KEY))
    for secret in (KEY_TEXT, "hunter2-hunter2", "plain-value-123"):
        assert secret not in stored
    record = await runs.stored_run(KEY)
    assert record is not None
    assert record.steps[0]["args"]["path"] == "a"
    assert record.output.startswith("金鑰是 ")
    assert record.output.endswith("，其他照舊")


async def test_half_a_key_at_the_cut_is_masked(stream: Callable[..., None]) -> None:
    """收集器截到 2000 字剛好切在金鑰中間：半把也不留."""
    stream(_start(), _result(result="x" * 1990 + " " + KEY_TEXT), _text("好"))
    await _waited(_ctx())
    record = await runs.stored_run(KEY)
    assert record is not None
    result = record.steps[0]["result"]
    assert result.endswith(TRUNCATED_NOTE)
    assert KEY_TEXT[:9] not in result

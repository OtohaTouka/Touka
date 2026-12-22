"""ADR-0081 游標續傳可恢復串流 — StreamBufferService 契約測試（先 Red 後 Green）。

緩衝服務＝進行中互動串流的 per-session SSOT：
- create 建 entry（同 session 已 active → 取消舊串流再建，防競態）
- append 依序累積 chunk（seq = index）
- subscribe(starting_after) 重播既有 chunk → Condition 跟流新 chunk → 終態收尾
- cancel 取消 producer task 並喚醒訂閱者
- TTL 清掃（完成後保留 STREAM_BUFFER_TTL_SECONDS）
- MAX_CHUNKS 上限保險（超限終結為 error）
"""

import asyncio
import json

import pytest
from src.models import session_persistence as contract
from src.models.identity import AgentIdentity
from src.services import stream_buffer_service as buffer_module
from src.services.stream_buffer_service import (
    STREAM_ACTIVE_MAX_SECONDS,
    STREAM_BUFFER_MAX_CHUNKS,
    STREAM_BUFFER_TTL_SECONDS,
    StreamBufferService,
    StreamOwnershipError,
)

OWNER = AgentIdentity.for_role(agent_id="synthetic-owner", role="normal", is_human=True)
OTHER = AgentIdentity.for_role(agent_id="synthetic-other", role="normal", is_human=True)


def _ui_admission(*, incognito=False):
    model = getattr(
        contract, "IncognitoStreamAdmission" if incognito else "PersistedStreamAdmission", None
    )
    assert model is not None, "explicit UI persistence admission is missing"
    fields = {
        "mode": "incognito" if incognito else "persistent",
        "user_parent_id": "user",
        "assistant_node_id": "assistant",
    }
    if not incognito:
        fields["revision"] = "synthetic-revision"
    return model(**fields)


def _events(entry):
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in entry.chunks
        if chunk.startswith("data: {")
    ]


@pytest.mark.parametrize("replacement", ["other", "agent_same_id", "legacy"])
@pytest.mark.asyncio
async def test_ui_replacement_cannot_cancel_another_principal(svc, replacement):
    original = await svc.create("private", identity=OWNER, admission=_ui_admission(incognito=True))
    producer = asyncio.create_task(asyncio.Event().wait())
    svc.attach_task("private", producer, stream_id=original.stream_id)
    before = list(original.chunks)
    options = (
        {}
        if replacement == "legacy"
        else {
            "identity": OTHER if replacement == "other" else AgentIdentity(agent_id=OWNER.agent_id),
            "admission": _ui_admission(incognito=True),
        }
    )
    try:
        with pytest.raises(StreamOwnershipError):
            await svc.create("private", **options)
        assert svc._streams["private"] is original
        assert original.chunks == before and original.terminal is None
        assert original.status == "active" and not producer.cancelling()
        assert svc.is_owned_by("private", OWNER)
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


@pytest.mark.asyncio
async def test_ui_terminal_and_status_are_atomic_and_first_terminal_wins(svc):
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    saved = contract.SavedResult(status="saved", representation="text", revision="next")
    await svc.finish("ui", "done", stream_id=entry.stream_id, persistence=saved)
    await svc.finish("ui", "error", stream_id=entry.stream_id)
    state = svc.get_state("ui")
    events = _events(entry)
    assert state["status"] == "done" and events[0]["type"] == "touka_stream_started"
    assert len(events) == 2 and events[1] == state["terminal"]
    assert events[1]["generation"] == "completed" and events[1]["persistence"]["revision"] == "next"
    assert events[0]["assistant_node_id"] == events[1]["assistant_node_id"] == "assistant"


@pytest.mark.asyncio
async def test_ui_old_or_missing_fence_cannot_append_finish_or_attach_replacement(svc):
    first = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    second = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    task = asyncio.create_task(asyncio.Event().wait())
    svc.attach_task("ui", task, stream_id=first.stream_id)
    await asyncio.sleep(0)
    assert task.cancelled() and second.task is None
    for fence in (None, first.stream_id):
        await svc.append("ui", "data: bad\n\n", stream_id=fence)
        await svc.finish("ui", "done", stream_id=fence)
    assert second.status == "active" and len(second.chunks) == 1
    assert first.status == "cancelled" and _events(first)[-1]["generation"] == "cancelled"
    assert [chunk async for chunk in svc.subscribe("ui", stream_id=first.stream_id)] == []
    await svc.cancel("ui", stream_id=second.stream_id)


@pytest.mark.asyncio
async def test_ui_concurrent_create_leaves_one_active_generation(svc):
    entries = await asyncio.gather(
        *[svc.create("ui", identity=OWNER, admission=_ui_admission()) for _ in range(3)]
    )
    assert sum(entry.status == "active" for entry in entries) == 1
    assert len({entry.stream_id for entry in entries}) == 3
    for entry in entries[:-1]:
        assert _events(entry)[-1]["generation"] == "cancelled"
    assert svc.get_state("ui")["stream_id"] == entries[-1].stream_id
    await svc.cancel("ui", stream_id=entries[-1].stream_id)


@pytest.mark.asyncio
async def test_ui_orphan_sync_sweep_emits_terminal_and_wakes_two_waiters(svc, monkeypatch):
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    readied = [asyncio.Event(), asyncio.Event()]

    async def reader(ready):
        output = []
        async for chunk in svc.subscribe("ui", stream_id=entry.stream_id):
            output.append(chunk)
            ready.set()
        return output

    readers = [asyncio.create_task(reader(ready)) for ready in readied]
    await asyncio.gather(*(ready.wait() for ready in readied))
    monkeypatch.setattr(
        buffer_module, "get_current_epoch", lambda: entry.started_at + STREAM_ACTIVE_MAX_SECONDS + 1
    )
    state = svc.get_state("ui")
    assert state["status"] == "error" and state["terminal"]["generation"] == "error"
    outputs = await asyncio.wait_for(asyncio.gather(*readers), timeout=1)
    assert outputs[0] == outputs[1] == entry.chunks
    assert [event["type"] for event in _events(entry)] == [
        "touka_stream_started", "touka_progress", "touka_stream_terminal"
    ]


@pytest.mark.asyncio
async def test_ui_capacity_reserves_terminal_and_cancels_producer(svc, monkeypatch):
    monkeypatch.setattr(buffer_module, "STREAM_BUFFER_MAX_CHUNKS", 5)
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    task = asyncio.create_task(asyncio.Event().wait())
    svc.attach_task("ui", task, stream_id=entry.stream_id)
    assert await svc.append("ui", "data: partial\n\n", stream_id=entry.stream_id)
    assert not await svc.append("ui", "data: overflow\n\n", stream_id=entry.stream_id)
    await asyncio.sleep(0)
    assert task.cancelled()
    # 碰到上限的那一格照收、原因在後面；終態留給收尾的人（producer）存好之後送
    assert entry.chunks[2] == "data: overflow\n\n"
    assert _events(entry)[-1]["error_type"] == "turn_buffer_full"
    assert entry.status == "active" and entry.terminal is None
    await svc.finish("ui", "error", stream_id=entry.stream_id)
    assert len(entry.chunks) == 5 and _events(entry)[-1]["type"] == "touka_stream_terminal"


@pytest.mark.parametrize("incognito", [False, True])
@pytest.mark.asyncio
async def test_ui_entry_is_principal_owned_and_cancel_is_not_proof_of_no_commit(svc, incognito):
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission(incognito=incognito))
    assert svc.is_owned_by("ui", OWNER) is True
    assert svc.is_owned_by("ui", OTHER) is False
    await svc.cancel("ui", stream_id=entry.stream_id)
    result = _events(entry)[-1]["persistence"]
    assert result == (
        {"status": "skipped", "reason": "incognito"}
        if incognito
        else {
            "status": "unknown",
            "error_code": result["error_code"],
        }
    )


@pytest.fixture
def svc() -> StreamBufferService:
    return StreamBufferService()


async def _collect(gen, n: int | None = None) -> list[str]:
    """收集訂閱者輸出（n=None 收到終止為止）。"""
    out: list[str] = []
    async for chunk in gen:
        out.append(chunk)
        if n is not None and len(out) >= n:
            break
    return out


@pytest.mark.asyncio
async def test_create_returns_active_entry_with_stream_id(svc):
    entry = await svc.create("sess-1")
    assert entry.session_id == "sess-1"
    assert entry.status == "active"
    assert isinstance(entry.stream_id, str) and len(entry.stream_id) > 8

    state = svc.get_state("sess-1")
    assert state is not None
    assert state["status"] == "active"
    assert state["last_seq"] == -1


@pytest.mark.asyncio
async def test_append_and_replay_from_start(svc):
    await svc.create("sess-1")
    await svc.append("sess-1", "data: a\n\n")
    await svc.append("sess-1", "data: b\n\n")
    await svc.finish("sess-1", "done")

    out = await _collect(svc.subscribe("sess-1", starting_after=-1))
    assert out == ["data: a\n\n", "data: b\n\n"]
    assert svc.get_state("sess-1")["last_seq"] == 1


@pytest.mark.asyncio
async def test_subscribe_starting_after_slices(svc):
    await svc.create("sess-1")
    for i in range(4):
        await svc.append("sess-1", f"data: {i}\n\n")
    await svc.finish("sess-1", "done")

    out = await _collect(svc.subscribe("sess-1", starting_after=1))
    assert out == ["data: 2\n\n", "data: 3\n\n"]


@pytest.mark.asyncio
async def test_subscribe_follows_live_appends(svc):
    """訂閱者先就位，之後的 append 仍會逐一收到（Condition 跟流）。"""
    await svc.create("sess-1")
    await svc.append("sess-1", "data: first\n\n")

    collected: list[str] = []

    async def reader():
        async for chunk in svc.subscribe("sess-1", starting_after=-1):
            collected.append(chunk)

    task = asyncio.create_task(reader())
    await asyncio.sleep(0.05)  # 讓訂閱者重播並進入等待
    await svc.append("sess-1", "data: second\n\n")
    await asyncio.sleep(0.05)
    await svc.finish("sess-1", "done")
    await asyncio.wait_for(task, timeout=2)

    assert collected == ["data: first\n\n", "data: second\n\n"]


@pytest.mark.asyncio
async def test_two_subscribers_receive_identical_sequences(svc):
    await svc.create("sess-1")
    await svc.append("sess-1", "data: x\n\n")

    a: list[str] = []
    b: list[str] = []

    async def reader(sink):
        async for chunk in svc.subscribe("sess-1", starting_after=-1):
            sink.append(chunk)

    t1 = asyncio.create_task(reader(a))
    t2 = asyncio.create_task(reader(b))
    await asyncio.sleep(0.05)
    await svc.append("sess-1", "data: y\n\n")
    await svc.finish("sess-1", "done")
    await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2)

    assert a == b == ["data: x\n\n", "data: y\n\n"]


@pytest.mark.asyncio
async def test_cancel_marks_cancelled_cancels_task_and_wakes_subscribers(svc):
    await svc.create("sess-1")

    async def fake_producer():
        await asyncio.sleep(60)

    task = asyncio.create_task(fake_producer())
    svc.attach_task("sess-1", task)

    done = asyncio.Event()

    async def reader():
        async for _chunk in svc.subscribe("sess-1", starting_after=-1):
            pass
        done.set()

    rtask = asyncio.create_task(reader())
    await asyncio.sleep(0.05)

    await svc.cancel("sess-1")
    await asyncio.wait_for(done.wait(), timeout=2)
    await asyncio.sleep(0.05)

    assert task.cancelled()
    state = svc.get_state("sess-1")
    assert state["status"] == "cancelled"
    rtask.cancel()


@pytest.mark.asyncio
async def test_create_replaces_existing_active_stream(svc):
    """同 session 開新串流：舊串流取消（含 producer task）、新 entry 取代。"""
    old = await svc.create("sess-1")

    async def fake_producer():
        await asyncio.sleep(60)

    old_task = asyncio.create_task(fake_producer())
    svc.attach_task("sess-1", old_task)

    new = await svc.create("sess-1")
    await asyncio.sleep(0.05)

    assert new.stream_id != old.stream_id
    assert old.status == "cancelled"
    assert old_task.cancelled()
    assert svc.get_state("sess-1")["stream_id"] == new.stream_id


@pytest.mark.asyncio
async def test_ttl_sweep_removes_expired_finished_entries(svc, monkeypatch):
    """完成超過 TTL 的 entry 在下次操作時被清掃。"""
    now = 1_000_000.0
    monkeypatch.setattr("src.services.stream_buffer_service.get_current_epoch", lambda: now)
    await svc.create("sess-1")
    await svc.finish("sess-1", "done")
    assert svc.get_state("sess-1") is not None

    # 時間前進超過 TTL → 清掃
    monkeypatch.setattr(
        "src.services.stream_buffer_service.get_current_epoch",
        lambda: now + STREAM_BUFFER_TTL_SECONDS + 1,
    )
    assert svc.get_state("sess-1") is None
    assert svc.list_active() == []


@pytest.mark.asyncio
async def test_list_active_only_returns_active(svc):
    await svc.create("sess-a")
    await svc.create("sess-b")
    await svc.finish("sess-b", "done")

    active = svc.list_active()
    assert [s["session_id"] for s in active] == ["sess-a"]
    assert active[0]["status"] == "active"


@pytest.mark.asyncio
async def test_append_beyond_max_chunks_finishes_as_error(svc, monkeypatch):
    """超過 MAX_CHUNKS 上限：終結為 error（記憶體保險），不再累積。"""
    monkeypatch.setattr("src.services.stream_buffer_service.STREAM_BUFFER_MAX_CHUNKS", 3)
    await svc.create("sess-1")
    for i in range(5):
        await svc.append("sess-1", f"data: {i}\n\n")

    state = svc.get_state("sess-1")
    assert state["status"] == "error"
    assert state["last_seq"] <= 2
    assert STREAM_BUFFER_MAX_CHUNKS > 1000  # 真實上限必須遠大於測試替身值


@pytest.mark.asyncio
async def test_append_to_finished_stream_is_noop(svc):
    await svc.create("sess-1")
    await svc.finish("sess-1", "done")
    await svc.append("sess-1", "data: late\n\n")
    assert svc.get_state("sess-1")["last_seq"] == -1


# --------------------------------------------------------------------------- #
# 批⑤-E E43（ADR-0081）：孤兒 active 串流收割（_sweep elif 分支從不被觸及）
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_sweep_reaps_orphan_active_stream(svc, monkeypatch):
    """active 超過 STREAM_ACTIVE_MAX_SECONDS 未 finish → 收割：cancel producer＋標 error。

    變異 :201 `elif now - entry.started_at > ...` → `elif False:` → 孤兒永不收割 → 紅。
    """
    now = 1_000_000.0
    monkeypatch.setattr("src.services.stream_buffer_service.get_current_epoch", lambda: now)
    entry = await svc.create("sess-orphan")

    async def _hang() -> None:
        await asyncio.sleep(3600)

    producer = asyncio.create_task(_hang())
    entry.task = producer

    # 推時鐘超過 active 上限、刻意不 finish（模擬 handler 卡死）
    monkeypatch.setattr(
        "src.services.stream_buffer_service.get_current_epoch",
        lambda: now + STREAM_ACTIVE_MAX_SECONDS + 1,
    )
    await svc.create("sess-trigger")  # 公開路徑：create 進場先 _sweep

    assert entry.status == "error"
    assert entry.finished_at is not None
    await asyncio.sleep(0)  # 讓 cancellation 傳遞
    assert producer.cancelled()


# --------------------------------------------------------------------------- #
# 還在做的一輪沒有 1 小時牆；系統結束先給原因、存好才送終態（ADR-NNNN）
# --------------------------------------------------------------------------- #

HOUR = 3600


class _Clock:
    def __init__(self, monkeypatch):
        self.now = 1_000_000.0
        monkeypatch.setattr(buffer_module, "get_current_epoch", lambda: self.now)


async def _live(svc, session_id="ui"):
    """開一輪網頁串流，producer 一直在等（等卡、等指令、等子代理在這裡都一樣：沒有新片段）。"""
    entry = await svc.create(session_id, identity=OWNER, admission=_ui_admission())
    task = asyncio.create_task(asyncio.Event().wait())
    svc.attach_task(session_id, task, stream_id=entry.stream_id)
    await asyncio.sleep(0)
    return entry, task


async def _drop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_live_turn_survives_past_one_hour(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    clock.now += 11 * HOUR
    assert svc.get_state("ui")["status"] == "active"
    assert svc.is_stream_active("ui", entry.stream_id)
    await asyncio.sleep(0)
    assert not task.done()
    await _drop(task)


@pytest.mark.asyncio
async def test_finished_task_with_active_state_is_an_orphan(svc):
    entry, task = await _live(svc)
    await _drop(task)
    assert svc.get_state("ui")["status"] == "error"
    assert entry.terminal is not None


@pytest.mark.asyncio
async def test_stream_without_a_task_waits_for_the_limit(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    await svc.create("ui", identity=OWNER, admission=_ui_admission())
    clock.now += 11 * HOUR
    assert svc.get_state("ui")["status"] == "active"
    clock.now += HOUR + 1
    assert svc.get_state("ui")["status"] == "error"


@pytest.mark.asyncio
async def test_twelve_hours_ends_on_a_keepalive_without_subscribers(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    assert await svc.append("ui", ": heartbeat\n\n", stream_id=entry.stream_id)
    clock.now += 12 * HOUR + 1
    assert not await svc.append("ui", ": heartbeat\n\n", stream_id=entry.stream_id)
    assert _events(entry)[-1]["error_type"] == "turn_time_limit"
    await _drop(task)


@pytest.mark.asyncio
async def test_twelve_hours_ends_with_a_reason_before_the_terminal(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    clock.now += 12 * HOUR + 1
    assert svc.is_busy("ui")  # 還在存檔
    assert task.cancelling()
    assert svc.active_stream_id("ui") is None  # 等著的卡、還沒開始的動作當成結束
    assert svc.system_end("ui", entry.stream_id)["error_type"] == "turn_time_limit"
    assert svc.system_end("ui", "another") is None
    assert entry.terminal is None and [s["session_id"] for s in svc.list_active()] == ["ui"]
    await svc.finish("ui", "error", stream_id=entry.stream_id)
    kinds = [event["type"] for event in _events(entry)]
    assert kinds[-2:] == ["touka_progress", "touka_stream_terminal"]
    assert not svc.is_busy("ui")


@pytest.mark.asyncio
async def test_the_frame_that_crosses_the_limit_is_kept(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    clock.now += 12 * HOUR + 1
    assert not await svc.append("ui", "data: result\n\n", stream_id=entry.stream_id)
    assert entry.chunks[-2] == "data: result\n\n"
    await _drop(task)


@pytest.mark.parametrize("limit", ["time", "chunks", "bytes"])
@pytest.mark.asyncio
async def test_settling_ignores_time_and_size_limits(svc, monkeypatch, limit):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    entry.started_at = clock.now - 12 * HOUR + 1
    svc.begin_settling("ui", entry.stream_id)
    if limit == "time":
        clock.now += 60
    else:
        name = "MAX_CHUNKS" if limit == "chunks" else "MAX_BYTES"
        monkeypatch.setattr(buffer_module, f"STREAM_BUFFER_{name}", 1)
    assert await svc.append("ui", "data: card\n\n", stream_id=entry.stream_id)
    assert svc.is_stream_active("ui", entry.stream_id)  # 正常收尾中，編號照舊
    assert svc.system_end("ui", entry.stream_id) is None and not task.cancelling()
    await _drop(task)


@pytest.mark.asyncio
async def test_settling_that_never_finishes_is_closed_after_the_grace(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    svc.begin_settling("ui", entry.stream_id)
    clock.now += buffer_module.SETTLE_GRACE_SECONDS
    assert svc.is_busy("ui")
    clock.now += 1
    assert not svc.is_busy("ui")
    assert entry.status == "error" and task.cancelling()
    await _drop(task)


@pytest.mark.asyncio
async def test_stop_while_settling_after_a_system_end_does_not_cancel_the_save(svc, monkeypatch):
    clock = _Clock(monkeypatch)
    entry, task = await _live(svc)
    clock.now += 12 * HOUR + 1
    svc.get_state("ui")
    before = task.cancelling()
    assert await svc.cancel("ui", stream_id=entry.stream_id) is False
    assert entry.status == "active" and task.cancelling() == before
    await _drop(task)


@pytest.mark.asyncio
async def test_keepalive_is_not_stored_but_wakes_subscribers(svc):
    entry, task = await _live(svc)
    before = svc.get_state("ui")["last_seq"]
    for _ in range(10_000):
        assert await svc.append("ui", ": heartbeat\n\n", stream_id=entry.stream_id)
    assert svc.get_state("ui")["last_seq"] == before

    got = []

    async def reader():
        async for chunk in svc.subscribe("ui", stream_id=entry.stream_id, starting_after=before):
            got.append(chunk)

    reading = asyncio.create_task(reader())
    await asyncio.sleep(0)
    await svc.append("ui", ": heartbeat\n\n", stream_id=entry.stream_id)
    await asyncio.sleep(0.01)
    assert got == [": heartbeat\n\n"]
    await svc.finish("ui", "done", stream_id=entry.stream_id)
    await asyncio.wait_for(reading, timeout=1)
    assert len(got) == 2 and "touka_stream_terminal" in got[1]
    await _drop(task)


@pytest.mark.asyncio
async def test_a_producer_that_missed_the_cancel_stops_at_its_next_frame(svc, monkeypatch):
    """producer 自己查狀態時滿 12 小時（不取消自己），或取消被吞掉：下一格要讓它知道該收尾."""
    clock = _Clock(monkeypatch)
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission())
    going = []

    async def producer():
        clock.now += 12 * HOUR + 1
        assert not svc.is_stream_active("ui", entry.stream_id)
        for _ in range(2):
            going.append(await svc.append("ui", "data: x\n\n", stream_id=entry.stream_id))

    task = asyncio.create_task(producer())
    svc.attach_task("ui", task, stream_id=entry.stream_id)
    await task
    assert going == [False, False] and entry.chunks[-1] == "data: x\n\n"  # 收下，但叫它停
    assert entry.status == "active"  # 還要存檔


@pytest.mark.asyncio
async def test_a_legacy_stream_ends_without_an_extra_line(svc):
    await svc.create("old")
    await svc.append("old", "data: a\n\n")
    got = []

    async def reader():
        async for chunk in svc.subscribe("old"):
            got.append(chunk)

    reading = asyncio.create_task(reader())
    await asyncio.sleep(0.01)
    await svc.finish("old", "done")
    await asyncio.wait_for(reading, timeout=1)
    assert got == ["data: a\n\n"]


@pytest.mark.asyncio
async def test_byte_cap_ends_the_turn(svc, monkeypatch):
    monkeypatch.setattr(buffer_module, "STREAM_BUFFER_MAX_BYTES", 30)
    entry, task = await _live(svc)
    assert await svc.append("ui", "data: 十個字十個字\n\n", stream_id=entry.stream_id)
    assert entry.size == len("data: 十個字十個字\n\n".encode())
    assert await svc.append("ui", "data: more\n\n", stream_id=entry.stream_id)
    assert not await svc.append("ui", "data: last\n\n", stream_id=entry.stream_id)
    assert _events(entry)[-1]["error_type"] == "turn_buffer_full"
    await _drop(task)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.asyncio
async def test_overflow_does_not_cancel_its_own_task(svc, monkeypatch, legacy):
    monkeypatch.setattr(buffer_module, "STREAM_BUFFER_MAX_CHUNKS", 4)
    kwargs = {} if legacy else {"identity": OWNER, "admission": _ui_admission()}
    entry = await svc.create("ui", **kwargs)
    fence = {} if legacy else {"stream_id": entry.stream_id}
    after = []

    async def producer():
        while await svc.append("ui", "data: x\n\n", **fence):
            pass
        await asyncio.sleep(0)  # 被取消的話走不到下一行（後面的收尾就會被打斷）
        after.append(asyncio.current_task().cancelling())

    task = asyncio.create_task(producer())
    svc.attach_task("ui", task, **fence)
    await asyncio.gather(task, return_exceptions=True)
    assert after == [0]


@pytest.mark.asyncio
async def test_the_presence_frame_leaves_room_for_the_ending(svc, monkeypatch):
    monkeypatch.setattr(buffer_module, "STREAM_BUFFER_MAX_CHUNKS", 5)
    presence = buffer_module.TurnPresence(last_action_at=float(buffer_module.get_current_epoch()))
    entry = await svc.create("ui", identity=OWNER, admission=_ui_admission(), presence=presence)
    assert len(entry.chunks) == 2  # 開始＋起始倒數
    for _ in range(5):
        svc.note_owner_action("ui", entry.stream_id, OWNER)
    assert len(entry.chunks) == 2 and presence.touches == 5


@pytest.mark.asyncio
async def test_incognito_does_not_count_when_only_saved_turns_matter(svc):
    """心跳要問的是「有沒有會存檔的一輪」：無痕的沒有會被移走的基底（ADR-NNNN）."""
    await svc.create("ui", identity=OWNER, admission=_ui_admission(incognito=True))
    await svc.create("ide", incognito=True)
    with svc.pending_request("waiting", OWNER, incognito=True):
        for sid in ("ui", "ide", "waiting"):
            assert svc.is_busy(sid)
            assert not svc.is_busy(sid, incognito=False)
            with svc.pending_request(sid, OTHER):  # 同一段對話另外有會存檔的：照樣算
                assert svc.is_busy(sid, incognito=False)
    await svc.create("saved", identity=OWNER, admission=_ui_admission())
    await svc.create("ide-saved")
    assert svc.is_busy("saved", incognito=False) and svc.is_busy("ide-saved", incognito=False)


def test_the_limits_are_pinned():
    assert STREAM_ACTIVE_MAX_SECONDS == 43_200
    assert buffer_module.STREAM_RESERVED_FRAMES == 3
    assert buffer_module.STREAM_BUFFER_MAX_BYTES == 64 * 1024 * 1024
    assert buffer_module.SETTLE_GRACE_SECONDS == 120


# --------------------------------------------------------------------------- #
# 停用、刪除、登出所有地方、改密碼：停掉那個人自己開的輪（ADR-NNNN）
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_losing_access_ends_only_that_persons_turns(svc, monkeypatch):
    stopped = []
    monkeypatch.setattr(
        buffer_module.rhythm_service, "interrupt_session", stopped.append
    )
    me, them = frozenset({f"user:{OWNER.agent_id}"}), frozenset({f"user:{OTHER.agent_id}"})
    mine = await svc.create("mine", identity=OWNER, admission=_ui_admission(), scopes=me)
    # 管理員代打靈魂：看真正的人，不看請求者
    acting = await svc.create(
        "acting", identity=AgentIdentity(agent_id="soul"), admission=_ui_admission(incognito=True),
        scopes=me | {"soul:soul"},
    )
    ide = await svc.create("ide", scopes=me)
    # 靈魂換了主人：原主人（和別人）用那個靈魂開的輪也停
    handed_over = await svc.create("handed", scopes=them | {"soul:moved"})
    other = await svc.create(
        "other", identity=OTHER, admission=_ui_admission(), scopes=them | {"soul:kept"}
    )
    nobody = await svc.create("nobody")
    settling = await svc.create(
        "settling", identity=OWNER, admission=_ui_admission(), scopes=me
    )
    svc.begin_settling("settling", settling.stream_id)
    svc.end_turns_soon({*me, "unattended:soul", "soul:moved"})
    await asyncio.sleep(0)
    for entry in (mine, acting, ide, handed_over):
        assert any(event.get("error_type") == "turn_signed_out" for event in _events(entry))
        assert not svc.is_stream_active(entry.session_id, entry.stream_id)
    assert sorted(stopped) == ["acting", "handed", "ide", "mine"]
    for entry in (other, nobody, settling):
        assert svc.is_stream_active(entry.session_id, entry.stream_id)


def test_ending_turns_without_an_event_loop_does_nothing(svc):
    svc.end_turns_soon({"user:anyone"})

"""Real HB auth, storage and scheduler transitions against owned fixtures."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ToukaHeartbeat import awaken
from ToukaHeartbeat.errors import HeartbeatError
from ToukaHeartbeat.models import DEFAULT_WAKE_PROMPT, HeartbeatSchedule, schedules_revision
from ToukaHeartbeat.proxy_client import ProxyClient
from ToukaHeartbeat.storage_service import StorageService
from ToukaHeartbeat.token_provider import StorageTokenProvider

SERVICE_TOKEN = "synthetic-heartbeat-transaction"  # noqa: S105


@pytest.fixture
def transaction_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "config.json"
    storage = StorageService(path, env_token=SERVICE_TOKEN)
    storage.save_config({"heartbeat_token": SERVICE_TOKEN, "schedules": []})
    engine = AsyncIOScheduler(timezone=awaken.TAIPEI_TZ)
    monkeypatch.setattr(awaken, "storage", storage)
    provider = StorageTokenProvider(storage)
    monkeypatch.setattr(awaken, "token_provider", provider)
    monkeypatch.setattr(awaken, "proxy_client", ProxyClient(provider))
    monkeypatch.setattr(awaken, "scheduler", engine)
    outbound = AsyncMock(return_value=200)
    monkeypatch.setattr(awaken.proxy_client, "trigger_heartbeat", outbound)
    client = TestClient(awaken.app, raise_server_exceptions=False)
    yield client, storage, engine, outbound
    outbound.assert_not_called()


def headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {SERVICE_TOKEN}"}


def create(client: TestClient, identifier: str = "one", **fields) -> dict:
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": identifier, "agent_id": "DebugAgent", "interval_minutes": 10, **fields},
    )
    assert response.status_code == 200, response.text
    return response.json()


def error_reason(response) -> str:
    assert response.status_code == 503, response.text
    return response.json()["detail"]["reason"]


def test_engine_failure_restores_original_bytes_and_exact_jobs(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, storage, engine, _outbound = transaction_app
    create(client)
    old = storage.config_file.read_bytes()
    old_jobs = [(job.id, job.trigger.interval, job.kwargs) for job in engine.get_jobs()]
    real_add = engine.add_job
    attempts = []

    def fail_first(*args, **kwargs):
        attempts.append(kwargs["id"])
        if len(attempts) == 1:
            raise RuntimeError("synthetic-engine-secret")
        return real_add(*args, **kwargs)

    monkeypatch.setattr(engine, "add_job", fail_first)
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": "one", "agent_id": "DebugAgent", "interval_minutes": 30},
    )
    assert error_reason(response) == "schedule_apply_failed"
    assert "synthetic-engine-secret" not in response.text
    assert storage.config_file.read_bytes() == old
    assert [(job.id, job.trigger.interval, job.kwargs) for job in engine.get_jobs()] == old_jobs


def test_failed_engine_compensation_degrades_and_blocks_further_mutations(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, storage, engine, _outbound = transaction_app
    create(client)
    monkeypatch.setattr(engine, "add_job", Mock(side_effect=RuntimeError("owned-engine-failure")))
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": "one", "agent_id": "DebugAgent", "interval_minutes": 30},
    )
    assert error_reason(response) == "schedule_recovery_required"
    assert client.get("/status").json()["status"] == "degraded"
    retained = storage.config_file.read_bytes()
    assert (
        error_reason(client.delete("/v1/schedules/one", headers=headers()))
        == "schedule_recovery_required"
    )
    assert storage.config_file.read_bytes() == retained


@pytest.mark.asyncio
async def test_failed_persistence_compensation_keeps_unknown_and_blocks_job_dispatch(
    transaction_app, monkeypatch
) -> None:
    client, storage, engine, outbound = transaction_app
    create(client)
    old = storage.config_file.read_bytes()
    old_job = engine.get_jobs()[0]
    real_add = engine.add_job
    calls = []

    def fail_first(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("owned-apply-failure")
        return real_add(*args, **kwargs)

    monkeypatch.setattr(engine, "add_job", fail_first)
    monkeypatch.setattr(
        storage, "restore_bytes", Mock(side_effect=OSError("owned-restore-failure"))
    )
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": "one", "agent_id": "DebugAgent", "interval_minutes": 40},
    )
    assert error_reason(response) == "schedule_recovery_required"
    assert response.json()["detail"]["persisted"] == "UNKNOWN"
    assert storage.config_file.read_bytes() != old
    assert await old_job.func(*old_job.args, **old_job.kwargs) == 503
    assert outbound.await_count == 0


def test_precommit_save_failure_has_structured_failure_and_no_engine_changes(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, storage, engine, _outbound = transaction_app
    create(client)
    old = storage.config_file.read_bytes()
    jobs = engine.get_jobs()
    monkeypatch.setattr(
        storage,
        "save_config",
        Mock(side_effect=HeartbeatError("config_write_failed", phase="write")),
    )
    response = client.delete("/v1/schedules/one", headers=headers())
    assert error_reason(response) == "config_write_failed"
    assert storage.config_file.read_bytes() == old
    assert engine.get_jobs() == jobs


@pytest.mark.parametrize(
    ("fields", "mode"),
    [
        ({"interval_minutes": 10}, "interval"),
        ({"mode": "daily", "daily_times": ["08:30"]}, "daily"),
        ({"mode": "daily", "daily_times": ["08:30"], "weekdays": []}, "daily"),
        ({"mode": "daily", "daily_times": ["08:30"], "weekdays": [0, 4]}, "weekly"),
        # 換過模式的那筆可能還留著星期幾：沒有作用，也不說成每週幾
        ({"interval_minutes": 10, "weekdays": [0]}, "interval"),
    ],
)
def test_scheduled_jobs_say_they_come_from_a_schedule(transaction_app, fields, mode) -> None:
    """心跳-3（ADR-0322 PR 3）：排程叫醒時帶 trigger 與排程種類，Proxy 才寫得出被誰叫醒。"""
    client, _storage, engine, _outbound = transaction_app
    create(client, **fields)
    kwargs = engine.get_jobs()[0].kwargs
    assert (kwargs["trigger"], kwargs["schedule_mode"]) == ("schedule", mode)


def test_similar_schedule_ids_never_remove_each_others_jobs(transaction_app) -> None:
    client, _storage, engine, _outbound = transaction_app
    create(client, "foo")
    create(client, "foo_bar")
    before = {job.id for job in engine.get_jobs()}
    assert len(before) == 2
    response = client.delete("/v1/schedules/foo", headers=headers())
    assert response.status_code == 200
    assert len(engine.get_jobs()) == 1
    assert {job.id for job in engine.get_jobs()} < before
    assert client.get("/v1/schedules", headers=headers()).json()[0]["id"] == "foo_bar"


def test_revision_conflict_has_no_storage_or_engine_side_effect(transaction_app) -> None:
    client, storage, engine, _outbound = transaction_app
    before = client.get("/v1/schedules", headers=headers())
    revision = before.headers.get("ETag")
    assert revision is not None
    create(client)
    current = storage.config_file.read_bytes()
    jobs = engine.get_jobs()
    response = client.post(
        "/v1/schedules",
        headers={**headers(), "If-Match": revision},
        json={"id": "another", "agent_id": "DebugAgent"},
    )
    assert response.status_code == 409
    assert storage.config_file.read_bytes() == current
    assert engine.get_jobs() == jobs


def test_invalid_model_errors_do_not_echo_original_input(transaction_app) -> None:
    client, storage, engine, _outbound = transaction_app
    old = storage.config_file.read_bytes()
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"agent_id": "DebugAgent", "interval_minutes": "synthetic-secret-input"},
    )
    assert response.status_code == 422
    assert "synthetic-secret-input" not in response.text
    assert storage.config_file.read_bytes() == old
    assert engine.get_jobs() == []


def test_invalid_existing_configuration_starts_degraded_without_jobs(transaction_app) -> None:
    _client, storage, engine, _outbound = transaction_app
    original = b'{"heartbeat_token":"synthetic-retained",'
    storage.config_file.write_bytes(original)
    with TestClient(awaken.app, raise_server_exceptions=False) as client:
        response = client.get("/status")
        assert response.status_code == 200
        assert response.json()["status"] == "degraded"
    assert storage.config_file.read_bytes() == original
    assert engine.get_jobs() == []


def test_update_retains_compatible_schedule_fields_and_presence(transaction_app) -> None:
    client, storage, _engine, _outbound = transaction_app
    create(client, extension={"retain": None})
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": "one", "agent_id": "DebugAgent", "active": False},
    )
    assert response.status_code == 200
    persisted = json.loads(storage.config_file.read_bytes())["schedules"][0]
    assert persisted["extension"] == {"retain": None}
    assert persisted["interval_minutes"] == 10


def test_running_job_restoration_keeps_trigger_next_run_time_and_options(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _storage, _engine, _outbound = transaction_app
    engine = BackgroundScheduler(timezone=awaken.TAIPEI_TZ)
    monkeypatch.setattr(awaken, "scheduler", engine)
    create(client)
    engine.start(paused=True)
    try:
        previous = engine.get_jobs()[0]
        assert previous.args == (previous.trigger,)
        snapshot = (
            previous.args,
            previous.trigger,
            previous.next_run_time,
            previous.kwargs,
            previous.coalesce,
            previous.max_instances,
            previous.misfire_grace_time,
        )
        real_add = engine.add_job
        attempts = []

        def fail_once(*args, **kwargs):
            attempts.append(kwargs["id"])
            if len(attempts) == 1:
                raise RuntimeError("owned-apply-failure")
            return real_add(*args, **kwargs)

        monkeypatch.setattr(engine, "add_job", fail_once)
        response = client.post(
            "/v1/schedules",
            headers=headers(),
            json={"id": "one", "agent_id": "DebugAgent", "interval_minutes": 30},
        )
        assert error_reason(response) == "schedule_apply_failed"
        restored = engine.get_jobs()[0]
        assert (
            restored.args,
            restored.trigger,
            restored.next_run_time,
            restored.kwargs,
            restored.coalesce,
            restored.max_instances,
            restored.misfire_grace_time,
        ) == snapshot
    finally:
        engine.shutdown(wait=False)


@pytest.mark.parametrize("recovery_fails", [False, True])
def test_directory_sync_failure_reports_compensation_result(
    transaction_app, monkeypatch: pytest.MonkeyPatch, recovery_fails: bool
) -> None:
    client, storage, engine, _outbound = transaction_app
    create(client)
    old = storage.config_file.read_bytes()
    old_ids = [job.id for job in engine.get_jobs()]
    calls = []

    def fail_sync():
        calls.append(True)
        if recovery_fails or len(calls) == 1:
            raise OSError("owned-directory-sync")
        return "DIRECTORY_FSYNC_UNSUPPORTED"

    monkeypatch.setattr(storage, "_sync_directory", fail_sync)
    response = client.delete("/v1/schedules/one", headers=headers())
    assert error_reason(response) == (
        "schedule_recovery_required" if recovery_fails else "config_write_failed"
    )
    assert response.json()["detail"]["committed"] is True
    assert storage.config_file.read_bytes() == old
    assert [job.id for job in engine.get_jobs()] == old_ids
    if recovery_fails:
        assert response.json()["detail"]["persisted"] == "UNKNOWN"
        assert client.get("/status").json()["status"] == "degraded"
    else:
        assert response.json()["detail"]["persisted"] == "OLD"


def test_parallel_local_updates_keep_both_successful_changes(transaction_app) -> None:
    client, storage, engine, _outbound = transaction_app
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda identifier: create(client, identifier), ["first", "second"]))
    assert {row["id"] for row in results} == {"first", "second"}
    assert {row["id"] for row in storage.load_config()["schedules"]} == {"first", "second"}
    assert len(engine.get_jobs()) == 2


def test_revision_preserves_returned_presence_and_ignores_service_token(transaction_app) -> None:
    client, storage, _engine, _outbound = transaction_app
    config = {
        "heartbeat_token": SERVICE_TOKEN,
        "schedules": [{"id": "one", "agent_id": "DebugAgent", "init_prompt": None}],
    }
    storage.save_config(config)
    response = client.get("/v1/schedules", headers=headers())
    assert response.json() == config["schedules"]
    previous_revision = response.headers["ETag"]
    config["heartbeat_token"] = "synthetic-another-token"  # noqa: S105
    storage.save_config(config)
    assert client.get("/v1/schedules", headers=headers()).headers["ETag"] == previous_revision


def test_scheduler_start_failure_keeps_api_degraded_and_starts_no_jobs(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, storage, engine, _outbound = transaction_app
    storage.save_config({"schedules": [{"id": "one", "agent_id": "DebugAgent"}]})
    original = storage.config_file.read_bytes()
    monkeypatch.setattr(engine, "start", Mock(side_effect=RuntimeError("owned-start-failure")))
    with TestClient(awaken.app, raise_server_exceptions=False) as client:
        assert client.get("/status").json()["status"] == "degraded"
    assert storage.config_file.read_bytes() == original
    assert engine.get_jobs() == []


@pytest.mark.asyncio
async def test_failed_physical_pause_still_blocks_new_dispatch_from_real_job(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, storage, _engine, outbound = transaction_app
    engine = BackgroundScheduler(timezone=awaken.TAIPEI_TZ)
    monkeypatch.setattr(awaken, "scheduler", engine)
    create(client)
    engine.start(paused=True)
    try:
        job = engine.get_jobs()[0]
        monkeypatch.setattr(engine, "pause", Mock(side_effect=RuntimeError("owned-pause-failure")))
        storage.config_file.write_bytes(b"broken owned config")
        response = client.get("/v1/schedules", headers=headers())
        assert response.status_code == 503
        assert client.get("/status").json()["engine"] == "UNKNOWN"
        result = await job.func(*job.args, **job.kwargs)
        calls = outbound.await_count
        outbound.reset_mock()
        assert result == 503
        assert calls == 0
    finally:
        engine.shutdown(wait=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("failure", ["parse", "read"])
async def test_mutation_read_failure_degrades_existing_engine(
    transaction_app, monkeypatch, method, failure
) -> None:
    client, storage, engine, outbound = transaction_app
    create(client)
    assert client.get("/status").json()["persisted"] == "CURRENT"
    job = engine.get_jobs()[0]
    original = b"broken owned config"
    if failure == "parse":
        storage.config_file.write_bytes(original)
    else:
        monkeypatch.setattr(
            storage, "read_snapshot", Mock(side_effect=HeartbeatError("config_read_failed"))
        )
    if method == "POST":
        response = client.post(
            "/v1/schedules", headers=headers(), json={"id": "one", "agent_id": "DebugAgent"}
        )
    elif method == "DELETE":
        response = client.delete("/v1/schedules/one", headers=headers())
    else:
        response = client.get("/v1/schedules", headers=headers())
    assert response.status_code == 503
    assert client.get("/status").json()["status"] == "degraded"
    assert client.get("/status").json()["persisted"] == "UNKNOWN"
    assert await job.func(*job.args, **job.kwargs) == 503
    assert outbound.await_count == 0
    if failure == "parse":
        assert storage.config_file.read_bytes() == original


# --------------------------------------------------------------------------- #
# 每週幾（0＝週一、空的＝每天，照台北時間）
# --------------------------------------------------------------------------- #

MONDAY = datetime(2026, 12, 28, tzinfo=awaken.TAIPEI_TZ)


def fire_times(engine, start: datetime, count: int) -> list[datetime]:
    """從 start 起，接下來幾次會在什麼時候到點；看得到的只有工作的時間表，和現在幾點無關。"""
    trigger = engine.get_jobs()[0].trigger
    found: list[datetime] = []
    while len(found) < count:
        after = found[-1] + timedelta(seconds=1) if found else start
        found.append(trigger.get_next_fire_time(None, after))
    return found


@pytest.mark.parametrize("day", range(7))
def test_each_weekday_runs_on_that_day_only(transaction_app, day) -> None:
    client, _storage, engine, _outbound = transaction_app
    create(client, mode="daily", daily_times=["08:30"], weekdays=[day])
    first = MONDAY + timedelta(days=day, hours=8, minutes=30)
    assert fire_times(engine, MONDAY, 2) == [first, first + timedelta(days=7)]
    assert first.weekday() == day


@pytest.mark.parametrize(
    ("times", "weekdays", "start", "expected"),
    [
        # 選的順序不影響
        (["09:00"], [4, 0], (2026, 12, 21), [(2026, 12, 21, 9), (2026, 12, 25, 9)]),
        # 跨年：週四接週五，再來是下一週
        (["08:00"], [3, 4], (2026, 12, 31), [(2026, 12, 31, 8), (2027, 1, 1, 8), (2027, 1, 7, 8)]),
        # 午夜前後：照台北那一刻算星期幾
        (["23:30"], [6], (2027, 1, 3), [(2027, 1, 3, 23, 30), (2027, 1, 10, 23, 30)]),
        (["00:10"], [0], (2027, 1, 3, 23, 59), [(2027, 1, 4, 0, 10), (2027, 1, 11, 0, 10)]),
        # 沒選就是每天
        (["08:00"], [], (2027, 1, 1), [(2027, 1, 1, 8), (2027, 1, 2, 8), (2027, 1, 3, 8)]),
    ],
)
def test_weekday_schedules_follow_the_taipei_calendar(
    transaction_app, times, weekdays, start, expected
) -> None:
    client, _storage, engine, _outbound = transaction_app
    create(client, mode="daily", daily_times=times, weekdays=weekdays)
    found = fire_times(engine, datetime(*start, tzinfo=awaken.TAIPEI_TZ), len(expected))
    assert found == [datetime(*when, tzinfo=awaken.TAIPEI_TZ) for when in expected]


# 停用的不會交給排程引擎，引擎擋不到：要靠排程自己的檢查。重複的和每日的時間一樣，打開時才擋
@pytest.mark.parametrize(
    ("weekdays", "active"),
    [
        *(
            (bad, on)
            for bad in ([7], [-1], ["0"], [True], [1.5], "0", None)
            for on in (True, False)
        ),
        ([0, 0], True),
    ],
)
def test_unusable_weekdays_are_rejected_without_side_effects(
    transaction_app, weekdays, active
) -> None:
    client, storage, engine, _outbound = transaction_app
    old = storage.config_file.read_bytes()
    response = client.post(
        "/v1/schedules",
        headers=headers(),
        json={
            "agent_id": "DebugAgent",
            "mode": "daily",
            "daily_times": ["08:00"],
            "weekdays": weekdays,
            "active": active,
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "HEARTBEAT_SCHEDULE_INVALID"
    assert storage.config_file.read_bytes() == old
    assert engine.get_jobs() == []


def test_leaving_daily_clears_the_weekdays_and_an_older_page_keeps_them(transaction_app) -> None:
    client, storage, engine, _outbound = transaction_app
    create(client, mode="daily", daily_times=["08:00"], weekdays=[0, 2])
    create(client, mode="daily", daily_times=["09:00"])  # 還開著的舊分頁不會送這一欄
    assert storage.load_config()["schedules"][0]["weekdays"] == [0, 2]
    create(client, mode="interval", weekdays=[])
    create(client, mode="daily", daily_times=["09:00"])
    assert storage.load_config()["schedules"][0]["weekdays"] == []
    days = [when.weekday() for when in fire_times(engine, MONDAY, 7)]
    assert days == list(range(7))


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({}, '{"interval_minutes":60,"mode":"interval"}'),
        (
            {"mode": "daily", "daily_times": ["08:00"], "weekdays": [0]},
            '{"daily_times":["08:00"],"mode":"daily","weekdays":[0]}',
        ),
        (
            {"mode": "once", "once_datetime": 1_767_139_200_000},
            '{"mode":"once","once_datetime":1767139200000}',
        ),
    ],
)
def test_the_time_setting_is_one_text_with_only_the_fields_its_mode_uses(fields, text) -> None:
    """Both services compare this text, so left-over fields of another mode never count."""
    leftovers = {"daily_times": ["23:59"], "weekdays": [6], "once_datetime": 5}
    assert HeartbeatSchedule(agent_id="DebugAgent", **{**leftovers, **fields}).when() == text


def test_an_empty_prompt_and_the_default_one_wake_a_soul_with_the_same_words() -> None:
    assert DEFAULT_WAKE_PROMPT == "這是妳的「自主心跳時間」，請檢查是否有需要處理的事項？"
    for empty in (None, ""):
        schedule = HeartbeatSchedule(agent_id="DebugAgent", init_prompt=empty)
        assert schedule.wake_prompt() == DEFAULT_WAKE_PROMPT
    assert HeartbeatSchedule(agent_id="DebugAgent", init_prompt="看信").wake_prompt() == "看信"


def test_status_says_whether_this_build_knows_weekdays(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Docker 只掛 awaken.py：映像沒重建時，新的 awaken.py 配到的是舊模型。"""

    class OlderSchedule(BaseModel):
        daily_times: list[str]

    client, _storage, _engine, _outbound = transaction_app
    assert client.get("/status").json()["knows_weekdays"] is True
    monkeypatch.setattr(awaken, "HeartbeatSchedule", OlderSchedule)
    assert client.get("/status").json()["knows_weekdays"] is False


def test_a_config_from_before_this_version_still_loads_unchanged(frozen_app) -> None:
    _client, storage, engine, _outbound = frozen_app
    rows = [
        {"id": "every", "agent_id": "DebugAgent", "interval_minutes": 10},
        {"id": "day", "agent_id": "DebugAgent", "mode": "daily", "daily_times": ["9:00", "22:00"]},
        {"id": "past", "agent_id": "DebugAgent", "mode": "once", "once_datetime": PAST_MS},
        {"id": "off", "agent_id": "DebugAgent", "active": False, "mode": "once"},
    ]
    storage.save_config({"schedules": rows})
    before = storage.config_file.read_bytes()
    with TestClient(awaken.app, raise_server_exceptions=False) as client:
        assert client.get("/status").json()["status"] == "running"
        listed = client.get("/v1/schedules", headers=headers())
        assert (listed.json(), listed.headers["ETag"]) == (rows, schedules_revision(rows))
        assert {job.id.rsplit(":", 1)[-1] for job in engine.get_jobs()} == {
            "interval",
            "0900",
            "2200",
        }
    assert storage.config_file.read_bytes() == before


# --------------------------------------------------------------------------- #
# 到點時說得出是哪個排程、原定幾點（ADR-0400）
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"interval_minutes": 90},
        {"mode": "daily", "daily_times": ["08:30", "21:00"]},
        {"mode": "daily", "daily_times": ["23:30"], "weekdays": [2]},
        {"mode": "once", "once_datetime": 1_998_691_200_123},
    ],
    ids=["interval", "daily", "weekly", "once"],
)
async def test_a_due_job_says_which_schedule_and_which_moment_it_was_meant_for(
    transaction_app, monkeypatch: pytest.MonkeyPatch, fields
) -> None:
    """晚一點才跑到、或同一次再送，說的都是同一個原定時間：Proxy 才認得出是同一次。"""
    client, _storage, engine, outbound = transaction_app
    saved = create(client, **{"interval_minutes": 60, **fields})
    job = engine.get_jobs()[0]
    today = datetime.fromtimestamp(awaken.get_schedule_service().current_epoch(), awaken.TAIPEI_TZ)
    due = job.trigger.get_next_fire_time(None, today + timedelta(days=9))
    clock: list[float] = []
    monkeypatch.setattr(awaken.get_schedule_service(), "current_epoch", lambda: clock[-1])
    for late in (0, 0.2, 90, 3600):
        clock.append(due.timestamp() + late)
        assert await job.func(*job.args, **job.kwargs) == 200
    sent = [call.kwargs for call in outbound.await_args_list]
    outbound.reset_mock()
    assert {row["due_at"] for row in sent} == {round(due.timestamp() * 1000)}
    assert {row["schedule_id"] for row in sent} == {"one"}
    assert {row["when"] for row in sent} == {HeartbeatSchedule.model_validate(saved).when()}


@pytest.mark.asyncio
async def test_after_a_long_block_a_short_interval_reports_its_latest_moment(
    transaction_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _storage, engine, outbound = transaction_app
    create(client, interval_minutes=10)
    job = engine.get_jobs()[0]
    first = job.trigger.start_date
    monkeypatch.setattr(
        awaken.get_schedule_service(), "current_epoch", lambda: first.timestamp() + 25 * 60
    )
    await job.func(*job.args, **job.kwargs)
    due_at = outbound.await_args.kwargs["due_at"]
    outbound.reset_mock()
    assert due_at == round((first + timedelta(minutes=20)).timestamp() * 1000)


# --------------------------------------------------------------------------- #
# 單次的時間已經過了
# --------------------------------------------------------------------------- #

NOW_MS = int(datetime(2026, 12, 30, 12, tzinfo=awaken.TAIPEI_TZ).timestamp() * 1000)
PAST_MS = NOW_MS - 1
FUTURE_MS = NOW_MS + 1000


@pytest.fixture
def frozen_app(transaction_app, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(awaken.get_schedule_service(), "current_epoch", lambda: NOW_MS / 1000)
    return transaction_app


def save(client: TestClient, identifier: str, **fields):
    return client.post(
        "/v1/schedules",
        headers=headers(),
        json={"id": identifier, "agent_id": "DebugAgent", **fields},
    )


def assert_refused_as_past(response) -> None:
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "HEARTBEAT_ONCE_IN_PAST"
    assert response.json()["detail"]["committed"] is False


@pytest.mark.parametrize("when", [PAST_MS, NOW_MS])
def test_a_one_time_schedule_that_already_passed_is_refused(frozen_app, when) -> None:
    client, storage, engine, _outbound = frozen_app
    old = storage.config_file.read_bytes()
    assert_refused_as_past(save(client, "one", mode="once", once_datetime=when))
    assert storage.config_file.read_bytes() == old
    assert engine.get_jobs() == []
    assert save(client, "one", mode="once", once_datetime=FUTURE_MS).status_code == 200
    assert len(engine.get_jobs()) == 1


def test_a_passed_one_time_schedule_can_be_kept_off_but_not_turned_on(frozen_app) -> None:
    client, storage, engine, _outbound = frozen_app
    off = {"mode": "once", "once_datetime": PAST_MS, "active": False}
    assert save(client, "one", **off).status_code == 200
    assert_refused_as_past(save(client, "one", active=True))
    assert storage.load_config()["schedules"][0]["active"] is False
    assert engine.get_jobs() == []


def test_one_passed_schedule_does_not_block_the_others(frozen_app) -> None:
    client, storage, engine, _outbound = frozen_app
    storage.save_config(
        {
            "schedules": [
                {"id": "past", "agent_id": "DebugAgent", "mode": "once", "once_datetime": PAST_MS},
                {"id": "other", "agent_id": "DebugAgent"},
            ]
        }
    )
    assert save(client, "other", interval_minutes=5).status_code == 200
    assert save(client, "new", interval_minutes=7).status_code == 200
    assert save(client, "other", active=False).status_code == 200
    assert client.delete("/v1/schedules/other", headers=headers()).status_code == 200
    assert_refused_as_past(save(client, "past", init_prompt="still in the past"))
    assert save(client, "past", active=False).status_code == 200
    assert [job.id for job in engine.get_jobs()] == ["hb:3:new:interval"]

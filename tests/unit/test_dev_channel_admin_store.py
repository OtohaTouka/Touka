"""開發者通道 PR 1b 的存檔（ADR-0335）：開關、憑證、列回報、標狀態、發公告.

全部在 tmp_path，不碰實體 data。檢查都在鎖裡做，繞過入口直接呼叫也一樣擋得住。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from src.models.dev_channel import MAX_ANNOUNCEMENTS
from src.services import dev_channel_store as store_module
from src.services.dev_channel_store import (
    REFUSED_BACKWARDS,
    REFUSED_BUSY,
    REFUSED_CLOSED,
    REFUSED_NOT_ENABLER,
    REFUSED_NOT_FOUND,
    REFUSED_OFF,
    REFUSED_STORAGE,
    DevChannelStore,
)
from src.utils.local_bridge_token import token_matches

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_800_000_000.0
ADMIN = "admin-1"
OTHER = "admin-2"


@pytest.fixture(autouse=True)
def _clock() -> Any:
    with patch.object(store_module, "get_current_epoch", return_value=NOW):
        yield


def _store(tmp_path: Path) -> DevChannelStore:
    return DevChannelStore(directory=tmp_path / "dev_channel")


def _state_file(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "dev_channel" / "state.json").read_text(encoding="utf-8"))


def _report(report_id: int, status: str = "new") -> dict[str, Any]:
    return {
        "id": report_id,
        "created_at": NOW,
        "agent_id": "Hana",
        "category": "bug",
        "what_happened": f"report {report_id}",
        "status": status,
    }


async def _open(store: DevChannelStore) -> str:
    """打開開關、產生憑證，回傳雜湊（開發者寫入要帶，存檔在鎖裡再對一次）。"""
    await store.set_switch(ADMIN, enabled=True)
    await store.create_credential(ADMIN)
    return store.state().token_hash or ""


class _FailingLock:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def __aenter__(self) -> None:
        raise self.error

    async def __aexit__(self, *_args: object) -> bool:
        return False


def _write_reports(tmp_path: Path, reports: list[dict[str, Any]]) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"next_report_id": len(reports) + 1, "reports": reports}
    (folder / "channel.json").write_text(json.dumps(data), encoding="utf-8")


# --- 開關 ---


@pytest.mark.asyncio
async def test_switch_on_records_the_admin_and_off_keeps_the_credential(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert (await store.set_switch(ADMIN, enabled=True)).value.enabled_by == ADMIN
    token = (await store.create_credential(ADMIN)).value
    off = (await store.set_switch(ADMIN, enabled=False)).value
    assert off.enabled is False
    assert token_matches(token, _state_file(tmp_path)["token_hash"])
    assert _state_file(tmp_path)["enabled_at"] == NOW


@pytest.mark.asyncio
async def test_a_different_admin_turning_it_on_revokes_the_credential(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.set_switch(ADMIN, enabled=True)
    await store.create_credential(ADMIN)
    await store.set_switch(ADMIN, enabled=False)
    await store.set_switch(OTHER, enabled=True)
    saved = _state_file(tmp_path)
    assert saved["enabled_by"] == OTHER
    assert saved["token_hash"] is None


@pytest.mark.asyncio
async def test_turning_off_without_a_file_creates_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert (await store.set_switch(ADMIN, enabled=False)).value.enabled is False
    assert (await store.revoke_credential()).refusal is None
    assert not (tmp_path / "dev_channel").exists()


# --- 憑證 ---


@pytest.mark.asyncio
async def test_only_the_enabler_gets_a_credential_while_it_is_on(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert (await store.create_credential(ADMIN)).refusal == REFUSED_OFF
    assert not (tmp_path / "dev_channel").exists()  # 沒打開過：不建資料夾
    await store.set_switch(ADMIN, enabled=True)
    assert (await store.create_credential(OTHER)).refusal == REFUSED_NOT_ENABLER
    first = (await store.create_credential(ADMIN)).value
    second = (await store.create_credential(ADMIN)).value
    saved = _state_file(tmp_path)["token_hash"]
    assert token_matches(second, saved)
    assert not token_matches(first, saved)
    assert first not in (tmp_path / "dev_channel" / "state.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_the_enabler_check_is_inside_the_lock(tmp_path: Path) -> None:
    """入口查完、儲存服務還沒寫之前換人打開：舊的開啟者拿不到有效憑證。"""
    store = _store(tmp_path)
    await store.set_switch(ADMIN, enabled=True)
    real_lock = store._lock

    def _lock_after_takeover() -> Any:
        state_path = tmp_path / "dev_channel" / "state.json"
        taken = json.loads(state_path.read_text(encoding="utf-8")) | {"enabled_by": OTHER}
        state_path.write_text(json.dumps(taken), encoding="utf-8")
        return real_lock()

    with patch.object(store, "_lock", _lock_after_takeover):
        assert (await store.create_credential(ADMIN)).refusal == REFUSED_NOT_ENABLER
    assert _state_file(tmp_path).get("token_hash") is None


@pytest.mark.asyncio
async def test_revoke_clears_the_hash(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.set_switch(ADMIN, enabled=True)
    token = (await store.create_credential(ADMIN)).value
    await store.revoke_credential()
    assert _state_file(tmp_path)["token_hash"] is None
    assert not token_matches(token, store.state().token_hash or "")


# --- 列回報、看一則、標狀態 ---


def test_list_reports_after_an_id_with_a_limit_and_status(tmp_path: Path) -> None:
    _write_reports(tmp_path, [_report(i, "handled" if i == 2 else "new") for i in range(1, 6)])
    store = _store(tmp_path)
    reports, latest = store.list_reports(after=1, limit=2)
    assert [r.id for r in reports] == [2, 3]
    assert latest == 5
    assert [r.id for r in store.list_reports(after=0, limit=10, status="new")[0]] == [1, 3, 4, 5]
    assert store.get_report(4).what_happened == "report 4"
    assert store.get_report(99) is None


def test_listing_without_a_file_creates_nothing(tmp_path: Path) -> None:
    assert _store(tmp_path).list_reports(after=0, limit=10) == ([], 0)
    assert not (tmp_path / "dev_channel").exists()


@pytest.mark.asyncio
async def test_status_only_moves_forward(tmp_path: Path) -> None:
    _write_reports(tmp_path, [_report(1)])
    store = _store(tmp_path)
    hashed = await _open(store)
    seen = (await store.set_report_status(1, "seen", credential_hash=hashed)).value
    assert (seen.status, seen.status_at) == ("seen", NOW)
    with patch.object(store_module, "get_current_epoch", return_value=NOW + 99):
        again = (await store.set_report_status(1, "seen", credential_hash=hashed)).value
        assert again.status_at == NOW  # 同一個狀態不更新時間（保留期不被延長）
        handled = (await store.set_report_status(1, "handled", credential_hash=hashed)).value
    assert handled.status_at == NOW + 99
    back = await store.set_report_status(1, "seen", credential_hash=hashed)
    assert back.refusal == REFUSED_BACKWARDS
    missing = await store.set_report_status(7, "seen", credential_hash=hashed)
    assert missing.refusal == REFUSED_NOT_FOUND


# --- 公告 ---


@pytest.mark.asyncio
async def test_announcements_get_increasing_ids_and_the_oldest_are_dropped(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hashed = await _open(store)
    first = (await store.add_announcement("hello", None, credential_hash=hashed)).value
    second = (await store.add_announcement("for Hana", ["Hana"], credential_hash=hashed)).value
    assert (first, second) == (1, 2)
    saved = json.loads((tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8"))
    assert saved["announcements"][1]["targets"] == ["Hana"]
    saved["announcements"] = [
        {"id": i, "created_at": NOW, "text": str(i)} for i in range(1, MAX_ANNOUNCEMENTS + 1)
    ]
    saved["next_announcement_id"] = MAX_ANNOUNCEMENTS + 1
    (tmp_path / "dev_channel" / "channel.json").write_text(json.dumps(saved), encoding="utf-8")
    await store.add_announcement("newest", None, credential_hash=hashed)
    kept = json.loads((tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8"))
    ids = [a["id"] for a in kept["announcements"]]
    assert len(ids) == MAX_ANNOUNCEMENTS
    assert ids[0] == 2
    assert ids[-1] == MAX_ANNOUNCEMENTS + 1


# --- 開發者寫入在鎖裡再確認、等鎖逾時與存不了 ---


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoke", "new_credential", "switch_off", "other_admin"])
async def test_dev_writes_recheck_the_switch_and_credential_inside_the_lock(
    tmp_path: Path, change: str
) -> None:
    """閘看過之後、拿到鎖之前被關掉或作廢：寫入要被拒絕，什麼都不寫。"""
    _write_reports(tmp_path, [_report(1)])
    store = _store(tmp_path)
    hashed = await _open(store)
    if change == "revoke":
        await store.revoke_credential()
    elif change == "new_credential":
        await store.create_credential(ADMIN)
    elif change == "switch_off":
        await store.set_switch(ADMIN, enabled=False)
    else:
        await store.set_switch(OTHER, enabled=True)
    before = (tmp_path / "dev_channel" / "channel.json").read_bytes()
    status = await store.set_report_status(1, "seen", credential_hash=hashed)
    assert status.refusal == REFUSED_CLOSED
    announced = await store.add_announcement("hi", None, credential_hash=hashed)
    assert announced.refusal == REFUSED_CLOSED
    assert (tmp_path / "dev_channel" / "channel.json").read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "refusal"),
    [(store_module.Timeout("lock"), REFUSED_BUSY), (OSError("disk full"), REFUSED_STORAGE)],
    ids=["timeout", "storage"],
)
async def test_lock_timeout_is_busy_and_storage_errors_are_reported(
    tmp_path: Path, error: BaseException, refusal: str
) -> None:
    store = _store(tmp_path)
    with patch.object(store, "_lock", lambda: _FailingLock(error)):
        assert (await store.set_switch(ADMIN, enabled=True)).refusal == refusal


# --- 管理員看的歷史（PR 2）---


def test_history_without_files_is_empty_and_creates_nothing(tmp_path: Path) -> None:
    history = _store(tmp_path).history()
    assert (history.reports, history.announcements) == ([], [])
    assert (history.unreadable, history.set_aside_files) == (False, 0)
    assert not (tmp_path / "dev_channel").exists()


def test_history_lists_everything_old_to_new_without_the_read_marks(tmp_path: Path) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    channel = {
        "next_report_id": 3,
        "reports": [_report(2, "seen"), _report(1)],
        "next_announcement_id": 3,
        "announcements": [
            {"id": 2, "created_at": NOW, "text": "b", "targets": ["Hana"]},
            {"id": 1, "created_at": NOW, "text": "a"},
        ],
        "seen": {"Hana": [1]},
    }
    (folder / "channel.json").write_text(json.dumps(channel), encoding="utf-8")
    history = _store(tmp_path).history()
    assert [r.id for r in history.reports] == [1, 2]
    assert [a.id for a in history.announcements] == [1, 2]
    assert (history.unreadable, history.set_aside_files) == (False, 0)
    assert set(history.model_dump()) == {
        "reports",
        "announcements",
        "unreadable",
        "set_aside_files",
    }


@pytest.mark.parametrize("content", ["{broken", '{"reports": "not a list"}'])
def test_history_says_when_the_file_is_unreadable(tmp_path: Path, content: str) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "channel.json").write_text(content, encoding="utf-8")
    history = _store(tmp_path).history()
    assert history.unreadable is True
    assert (history.reports, history.announcements) == ([], [])
    assert sorted(p.name for p in folder.iterdir()) == ["channel.json"]  # 讀取不搬、不建


def test_history_warns_once_per_breakage(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    channel = folder / "channel.json"
    store = _store(tmp_path)

    def broken_reads() -> int:
        caplog.clear()
        channel.write_text("{broken", encoding="utf-8")
        store.history()
        store.history()
        return sum("unreadable" in r.getMessage() for r in caplog.records)

    assert broken_reads() == 1
    channel.write_text("{}", encoding="utf-8")
    assert store.history().unreadable is False
    assert broken_reads() == 1  # 修好後再壞，要再記一次


def test_history_says_when_the_file_cannot_be_read(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with patch.object(store, "_read_text", side_effect=OSError("denied")):
        assert store.history().unreadable is True


def test_history_counts_channel_files_set_aside(tmp_path: Path) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    for name in (
        "channel.json.corrupt-1",
        "channel.json.corrupt-2",
        "state.json.corrupt-3",
        "other.txt",
    ):
        (folder / name).write_text("x", encoding="utf-8")
    history = _store(tmp_path).history()
    assert (history.unreadable, history.set_aside_files) == (False, 2)
    assert len(list(folder.iterdir())) == 4  # 讀取不建任何東西

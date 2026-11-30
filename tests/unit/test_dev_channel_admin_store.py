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
    REFUSED_NOT_ENABLER,
    REFUSED_NOT_FOUND,
    REFUSED_OFF,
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
    seen = (await store.set_report_status(1, "seen")).value
    assert (seen.status, seen.status_at) == ("seen", NOW)
    with patch.object(store_module, "get_current_epoch", return_value=NOW + 99):
        again = (await store.set_report_status(1, "seen")).value
        assert again.status_at == NOW  # 同一個狀態不更新時間（保留期不被延長）
        handled = (await store.set_report_status(1, "handled")).value
    assert handled.status_at == NOW + 99
    assert (await store.set_report_status(1, "seen")).refusal == REFUSED_BACKWARDS
    assert (await store.set_report_status(7, "seen")).refusal == REFUSED_NOT_FOUND


# --- 公告 ---


@pytest.mark.asyncio
async def test_announcements_get_increasing_ids_and_the_oldest_are_dropped(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = (await store.add_announcement("hello", None)).value
    second = (await store.add_announcement("for Hana", ["Hana"])).value
    assert (first, second) == (1, 2)
    saved = json.loads((tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8"))
    assert saved["announcements"][1]["targets"] == ["Hana"]
    saved["announcements"] = [
        {"id": i, "created_at": NOW, "text": str(i)} for i in range(1, MAX_ANNOUNCEMENTS + 1)
    ]
    saved["next_announcement_id"] = MAX_ANNOUNCEMENTS + 1
    (tmp_path / "dev_channel" / "channel.json").write_text(json.dumps(saved), encoding="utf-8")
    await store.add_announcement("newest", None)
    kept = json.loads((tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8"))
    ids = [a["id"] for a in kept["announcements"]]
    assert len(ids) == MAX_ANNOUNCEMENTS
    assert ids[0] == 2
    assert ids[-1] == MAX_ANNOUNCEMENTS + 1

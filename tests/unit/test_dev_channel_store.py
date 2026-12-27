"""開發者通道的儲存與遮罩（ADR-0335）：上限、清理、壞檔、公告、開關關著不建東西。

全部在 tmp_path，不碰實體 data。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from src.models.dev_channel import (
    HANDLED_RETENTION_SECONDS,
    MAX_REPORTS,
    RECENT_ANNOUNCEMENTS,
    REPORTS_PER_HOUR_TOTAL,
    REPORTS_PER_SOUL_PER_HOUR,
)
from src.models.identity import AgentIdentity
from src.services import dev_channel_store as store_module
from src.services.dev_channel_store import (
    REFUSED_BUSY,
    REFUSED_FULL,
    REFUSED_RATE_SOUL,
    REFUSED_RATE_TOTAL,
    DevChannelStore,
)
from src.utils import dev_channel_redact as redact_module
from src.utils.dev_channel_redact import redact_report_text
from src.utils.secrets import MASK, SecretScanIncompleteError
from src.utils.tool_records import MAX_SCAN_CHARS

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_800_000_000.0


def _soul(agent_id: str = "Hana") -> AgentIdentity:
    return AgentIdentity.for_role(agent_id, "Owner")


def _store(tmp_path: Path) -> DevChannelStore:
    return DevChannelStore(directory=tmp_path / "dev_channel")


def _report(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "session_id": "s1",
        "via_subagent": False,
        "category": "bug",
        "doing": "building the title screen",
        "what_happened": "write failed twice",
        "tool_name": "write",
        "expected": "",
        "recent_failures": [],
    }
    fields.update(overrides)
    return fields


async def _add(store: DevChannelStore, agent: str = "Hana", **overrides: Any) -> Any:
    return await store.add_report(_soul(agent), **_report(**overrides))


def _write_channel(tmp_path: Path, data: dict[str, Any]) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "channel.json").write_text(json.dumps(data), encoding="utf-8")


def _read_channel(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8"))


def _old_report(report_id: int, *, status: str, at: float, agent: str = "Hana") -> dict[str, Any]:
    return {
        "id": report_id,
        "created_at": at,
        "agent_id": agent,
        "session_id": "s0",
        "via_subagent": False,
        "category": "bug",
        "doing": "d",
        "what_happened": "w",
        "tool_name": "",
        "expected": "",
        "recent_failures": [],
        "status": status,
        "status_at": at,
    }


@pytest.fixture(autouse=True)
def _fixed_clock():
    with patch.object(store_module, "get_current_epoch", return_value=NOW):
        yield


# --- 開關 ---


def test_state_is_off_without_a_file_and_creates_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.state().enabled is False
    assert store.unread_count(_soul("Hana")) == 0
    assert store.recent(_soul("Hana")) == []
    assert not (tmp_path / "dev_channel").exists()


def test_state_reads_the_switch(tmp_path: Path) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "state.json").write_text(
        json.dumps({"enabled": True, "enabled_by": "owner-1", "enabled_at": NOW}),
        encoding="utf-8",
    )
    state = _store(tmp_path).state()
    assert state.enabled is True
    assert state.enabled_by == "owner-1"


@pytest.mark.parametrize("content", ["{not json", '{"enabled": "maybe"}', "[]"])
def test_broken_state_counts_as_off(tmp_path: Path, content: str) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "state.json").write_text(content, encoding="utf-8")
    assert _store(tmp_path).state().enabled is False


def test_gate_state_tells_an_unreadable_switch_file_apart(tmp_path: Path) -> None:
    """讀檔出錯（這裡是開關檔變成資料夾）時，給開發者閘的是「讀不到」；其他用途照舊當成關。"""
    (tmp_path / "dev_channel" / "state.json").mkdir(parents=True)
    store = _store(tmp_path)
    assert store.gate_state() is None
    assert store.state().enabled is False


def test_gate_state_refuses_a_linked_switch_file(tmp_path: Path) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    real = tmp_path / "elsewhere.json"
    real.write_text(
        json.dumps({"enabled": True, "enabled_by": "owner-1", "enabled_at": NOW}),
        encoding="utf-8",
    )
    try:
        (folder / "state.json").symlink_to(real)
    except OSError:
        pytest.skip("this system cannot create symlinks")
    assert _store(tmp_path).gate_state() is None


@pytest.mark.parametrize("content", [None, b"{not json", b'{"enabled": "maybe"}', b"\xff\xfe"])
def test_gate_state_without_a_file_or_with_broken_content_is_off(
    tmp_path: Path, content: bytes | None
) -> None:
    """沒有檔、內容壞掉（含不是 UTF-8）不算讀不到：當成關、沒有憑證。"""
    if content is not None:
        folder = tmp_path / "dev_channel"
        folder.mkdir()
        (folder / "state.json").write_bytes(content)
    state = _store(tmp_path).gate_state()
    assert state is not None
    assert (state.enabled, state.token_hash) == (False, None)


def test_gate_state_treats_a_file_removed_after_the_check_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "state.json").write_text(
        json.dumps({"enabled": True, "enabled_by": "owner-1", "enabled_at": NOW}),
        encoding="utf-8",
    )
    original = store_module.resource_manager.read_file_text_no_follow

    def _removed(path: Any, *args: Any, **kwargs: Any) -> str:
        if str(path).endswith("state.json"):
            raise FileNotFoundError(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(store_module.resource_manager, "read_file_text_no_follow", _removed)
    state = _store(tmp_path).gate_state()
    assert state is not None
    assert state.enabled is False


# --- 回報 ---


@pytest.mark.asyncio
async def test_add_report_stores_it_with_increasing_ids(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = await _add(store)
    second = await _add(store, via_subagent=True)
    assert (first.report_id, second.report_id) == (1, 2)
    saved = _read_channel(tmp_path)["reports"]
    assert [r["id"] for r in saved] == [1, 2]
    assert saved[0]["status"] == "new"
    assert saved[0]["created_at"] == NOW
    assert saved[1]["via_subagent"] is True


@pytest.mark.asyncio
async def test_ids_keep_increasing_when_writing_fails_after_setting_aside(tmp_path: Path) -> None:
    """壞檔改名後寫新檔失敗：下次看到改名的壞檔，照壞檔重建從 epoch 秒數接續，不從 1 重來。"""
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "channel.json").write_text("{broken", encoding="utf-8")
    store = _store(tmp_path)
    with patch.object(store, "_write", side_effect=OSError("disk full")):
        assert (await _add(store)).report_id is None
    assert not (folder / "channel.json").exists()
    with patch.object(store_module, "get_current_epoch", return_value=NOW + 60):
        later = await _add(store)
    assert later.report_id == int(NOW) + 60


@pytest.mark.asyncio
async def test_report_text_is_redacted_before_it_is_stored(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await _add(
        store,
        what_happened="ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnop\nDEBUG=true",
        doing='{"password": "hunter2hunter2"}',
        recent_failures=[
            {
                "tool": "bash",
                "error_class": "password=hunter3hunter3 " + "X" * 5000,
                "args": "curl -H 'Authorization: Bearer abcdefghijklmnop'",
                "result": "",
                "at": NOW,
            }
        ],
    )
    text = (tmp_path / "dev_channel" / "channel.json").read_text(encoding="utf-8")
    assert "sk-ant-abcdefghijklmnop" not in text
    assert "hunter2hunter2" not in text
    assert "abcdefghijklmnop" not in text
    assert "hunter3hunter3" not in text
    assert _read_channel(tmp_path)["reports"][0]["recent_failures"][0]["error_class"] == "failed"
    assert "DEBUG=true" in text


@pytest.mark.asyncio
async def test_soul_hourly_limit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(REPORTS_PER_SOUL_PER_HOUR):
        assert (await _add(store)).report_id is not None
    refused = await _add(store)
    assert refused.report_id is None
    assert refused.refusal == REFUSED_RATE_SOUL
    other = await _add(store, "Mei")
    assert other.report_id is not None


@pytest.mark.asyncio
async def test_total_hourly_limit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    souls = [f"soul{i}" for i in range(REPORTS_PER_HOUR_TOTAL)]
    for soul in souls:
        assert (await _add(store, soul)).report_id is not None
    refused = await _add(store, "late")
    assert refused.refusal == REFUSED_RATE_TOTAL


@pytest.mark.asyncio
async def test_old_reports_do_not_count_against_the_hourly_limits(tmp_path: Path) -> None:
    old = [_old_report(i, status="new", at=NOW - 3601) for i in range(1, 30)]
    _write_channel(tmp_path, {"next_report_id": 30, "reports": old})
    assert (await _add(_store(tmp_path))).report_id == 30


@pytest.mark.asyncio
async def test_full_store_drops_the_oldest_handled_report(tmp_path: Path) -> None:
    reports = [_old_report(1, status="new", at=NOW - 7200)]
    reports += [_old_report(i, status="handled", at=NOW - 7200 + i) for i in range(2, 4)]
    reports += [_old_report(i, status="new", at=NOW - 7200) for i in range(4, MAX_REPORTS + 1)]
    _write_channel(tmp_path, {"next_report_id": MAX_REPORTS + 1, "reports": reports})
    result = await _add(_store(tmp_path))
    assert result.report_id == MAX_REPORTS + 1
    ids = [r["id"] for r in _read_channel(tmp_path)["reports"]]
    assert len(ids) == MAX_REPORTS
    assert 2 not in ids
    assert 1 in ids
    assert 3 in ids


@pytest.mark.asyncio
async def test_full_store_of_unhandled_reports_refuses(tmp_path: Path) -> None:
    reports = [_old_report(i, status="new", at=NOW - 7200) for i in range(1, MAX_REPORTS + 1)]
    _write_channel(tmp_path, {"next_report_id": MAX_REPORTS + 1, "reports": reports})
    result = await _add(_store(tmp_path))
    assert result.refusal == REFUSED_FULL
    assert len(_read_channel(tmp_path)["reports"]) == MAX_REPORTS


@pytest.mark.asyncio
async def test_handled_reports_past_retention_are_cleared(tmp_path: Path) -> None:
    reports = [
        _old_report(1, status="handled", at=NOW - HANDLED_RETENTION_SECONDS - 1),
        _old_report(2, status="new", at=NOW - HANDLED_RETENTION_SECONDS - 1),
        _old_report(3, status="handled", at=NOW - 10),
    ]
    _write_channel(tmp_path, {"next_report_id": 4, "reports": reports})
    await _add(_store(tmp_path))
    assert [r["id"] for r in _read_channel(tmp_path)["reports"]] == [2, 3, 4]


@pytest.mark.asyncio
async def test_long_stored_fields_do_not_make_the_file_broken(tmp_path: Path) -> None:
    long_report = _old_report(1, status="new", at=NOW - 7200)
    long_report["what_happened"] = "x" * 50_000
    _write_channel(
        tmp_path,
        {
            "next_report_id": 2,
            "reports": [long_report],
            "announcements": [{"id": 1, "created_at": NOW, "text": "y" * 9000, "targets": None}],
        },
    )
    store = _store(tmp_path)
    assert (await _add(store)).report_id == 2
    assert store.unread_count(_soul("Hana")) == 1


@pytest.mark.asyncio
async def test_broken_channel_file_is_set_aside_and_ids_keep_increasing(tmp_path: Path) -> None:
    folder = tmp_path / "dev_channel"
    folder.mkdir()
    (folder / "channel.json").write_text("{broken", encoding="utf-8")
    store = _store(tmp_path)
    assert store.unread_count(_soul("Hana")) == 0
    result = await _add(store)
    assert result.report_id == int(NOW)
    aside = [p.name for p in folder.iterdir() if p.name.startswith("channel.json.corrupt-")]
    assert aside == [f"channel.json.corrupt-{int(NOW)}"]
    assert (folder / aside[0]).read_text(encoding="utf-8") == "{broken"


def test_broken_channel_file_is_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_channel(tmp_path, {"reports": "nope"})
    store = _store(tmp_path)
    store.unread_count(_soul("Hana"))
    store.unread_count(_soul("Hana"))
    store.recent(_soul("Hana"))
    assert sum("dev channel file" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_lock_timeout_is_a_busy_refusal(tmp_path: Path) -> None:
    class _Stuck:
        async def __aenter__(self) -> None:
            raise store_module.Timeout(str(tmp_path))

        async def __aexit__(self, *_exc: object) -> None:
            return None

    store = _store(tmp_path)
    with patch.object(store, "_lock", return_value=_Stuck()):
        result = await _add(store)
    assert result.refusal == REFUSED_BUSY


@pytest.mark.asyncio
async def test_linked_folder_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    try:
        (tmp_path / "dev_channel").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this system cannot create symlinks")
    result = await _add(_store(tmp_path))
    assert result.report_id is None
    assert not (real / "channel.json").exists()


def test_data_root_is_resolved_but_the_channel_folder_is_not(tmp_path: Path) -> None:
    """data 根路徑上可以有連結（同 get_retired_dir）；dev_channel 這一段不解析，連結由讀寫拒絕。"""
    real = tmp_path / "real-data"
    real.mkdir()
    try:
        (tmp_path / "linked-data").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this system cannot create symlinks")
    folder = store_module.channel_dir_under(str(tmp_path / "linked-data"))
    assert folder == real.resolve() / "dev_channel"


# --- 公告 ---


def _announcements(tmp_path: Path, items: list[dict[str, Any]], seen: dict | None = None) -> None:
    _write_channel(
        tmp_path,
        {"next_announcement_id": len(items) + 1, "announcements": items, "seen": seen or {}},
    )


def _ann(ann_id: int, text: str, targets: list[str] | None = None) -> dict[str, Any]:
    return {"id": ann_id, "created_at": NOW + ann_id, "text": text, "targets": targets}


@pytest.mark.asyncio
async def test_targeted_announcements_reach_only_their_soul(tmp_path: Path) -> None:
    _announcements(
        tmp_path, [_ann(1, "all"), _ann(2, "for Hana", ["Hana"]), _ann(3, "for Mei", ["Mei"])]
    )
    store = _store(tmp_path)
    assert store.unread_count(_soul("Hana")) == 2
    assert store.unread_count(_soul("hana")) == 1  # 逐字編號，不 casefold
    read = await store.read_unread(_soul("Hana"))
    assert [a.text for a in read] == ["all", "for Hana"]
    assert [a.text for a in store.recent(_soul("Mei"))] == ["for Mei", "all"]


@pytest.mark.asyncio
async def test_reading_marks_seen_and_recent_still_lists(tmp_path: Path) -> None:
    _announcements(tmp_path, [_ann(1, "one"), _ann(2, "two")], seen={"Hana": [1, 99]})
    store = _store(tmp_path)
    assert store.unread_count(_soul("Hana")) == 1
    assert [a.text for a in await store.read_unread(_soul("Hana"))] == ["two"]
    assert store.unread_count(_soul("Hana")) == 0
    assert await store.read_unread(_soul("Hana")) == []
    assert [a.text for a in store.recent(_soul("Hana"))] == ["two", "one"]
    assert _read_channel(tmp_path)["seen"]["Hana"] == [1, 2]


def test_recent_is_capped(tmp_path: Path) -> None:
    _announcements(tmp_path, [_ann(i, f"a{i}") for i in range(1, RECENT_ANNOUNCEMENTS + 5)])
    recent = _store(tmp_path).recent(_soul("Hana"))
    assert len(recent) == RECENT_ANNOUNCEMENTS
    assert recent[0].text == f"a{RECENT_ANNOUNCEMENTS + 4}"


# --- 遮罩 ---


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("TOUKA_AUTH_SECRET=abcdef123456", "abcdef123456"),
        ("export OPENAI_KEY=plainvalue42", "plainvalue42"),
        ("  DATABASE_PASSWORD = p4ssw0rd-long", "p4ssw0rd-long"),
        ('{"api_key": "AIzaSyD-1234567890abcdefghijklmnopqrstu"}', "AIzaSyD-1234567890"),
        ("Authorization: Bearer abcdefghijklmnopqrstu", "abcdefghijklmnopqrstu"),
        ("token sk-proj-abcdefghijklmnop", "sk-proj-abcdefghijklmnop"),
        ("git clone https://alice:hunter2pass@example.com/r.git", "hunter2pass"),
        ("run with key=ABCDEFGH12345678 now", "ABCDEFGH12345678"),
        ("password: correct-horse", "correct-horse"),
        ("GET /api?token=abcdef0123456789", "abcdef0123456789"),
        # 只有「內容裡的憑證形狀」那一步遮得到的
        ("pushed with ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("aws AKIAIOSFODNN7EXAMPLE leaked", "AKIAIOSFODNN7EXAMPLE"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
            "MIIEowIBAAKCAQEA",
        ),
        # 只有 JSON「鍵名: 值」那一步遮得到的
        ('{"Authorization": "abcdef123456"}', "abcdef123456"),
        ('{"STRIPE_KEY": "rawvalue99"}', "rawvalue99"),
        # 只有逐行「金鑰樣名稱＝值」那一步遮得到的
        ("DEPLOY_CREDENTIAL=s3cr3tval", "s3cr3tval"),
        ("AWS_ACCESS_KEY=abc123", "abc123"),
    ],
)
def test_redaction_hides_secrets(text: str, secret: str) -> None:
    assert secret not in redact_report_text(text, 500)


def test_redaction_keeps_ordinary_values_and_newlines() -> None:
    text = "DEBUG=true\nPORT=8080\nstep two"
    assert redact_report_text(text, 500) == text


def test_redaction_truncates_by_code_point() -> None:
    assert redact_report_text("遊戲畫面" * 10, 5) == "遊戲畫面…"


def test_redaction_scans_only_a_bounded_prefix() -> None:
    """正規式只掃前面一段（超大參數或結果不會卡住事件迴圈）。"""
    seen: list[int] = []

    def _spy(text: str) -> str:
        seen.append(len(text))
        return text

    with patch.object(redact_module, "mask_found_secrets", _spy):
        assert redact_report_text("x" * 1_000_000, 80).endswith("…")
    assert seen == [80 + MAX_SCAN_CHARS]


@pytest.mark.parametrize("label", ["RSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "PRIVATE KEY"])
@pytest.mark.parametrize("ending", ["", "\n-----END", "\n-----END PUBLIC KEY-----\nMIIBody2"])
def test_a_private_key_without_its_end_is_hidden(label: str, ending: str) -> None:
    """失敗紀錄常被截斷，私鑰只剩開頭標記：從標記遮到最後，前面的照留."""
    body = "MIIBody1" * 6
    text = f"cat failed:\n-----BEGIN {label}-----\n{body}{ending}"
    shown = redact_report_text(text, 500)
    assert shown.startswith("cat failed:\n")
    assert "MIIBody" not in shown


def test_a_private_key_past_the_limit_is_hidden_too() -> None:
    """要顯示的長度以內就開始的私鑰，結尾在掃描範圍外."""
    body = "MIIBody1\n" * MAX_SCAN_CHARS
    text = f"-----BEGIN PRIVATE KEY-----\n{body}-----END PRIVATE KEY-----"
    assert "MIIBody" not in redact_report_text(text, 80)


def test_a_scan_that_did_not_finish_shows_nothing() -> None:
    with patch.object(redact_module, "mask_found_secrets", side_effect=SecretScanIncompleteError):
        assert redact_report_text("some text", 80) == MASK

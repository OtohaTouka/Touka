"""開發者通道的入口（ADR-0335 PR 1b）：管理員入口只給人類管理員；開發者入口只認憑證.

憑證不轉成任何身分（禁令 16），拿它打其他入口一律被拒。全部在 tmp_path，不碰實體 data。
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import dev_channel as router_module
from src.services import dev_channel_auth
from src.services.dev_channel_store import (
    REFUSED_BUSY,
    REFUSED_CLOSED,
    REFUSED_STORAGE,
    DevChannelStore,
    Outcome,
)
from src.services.identity_router import get_verified_identity

if TYPE_CHECKING:
    from collections.abc import Iterator

ADMIN = AgentIdentity.for_role("owner-1", "admin", is_human=True)
OTHER_ADMIN = AgentIdentity.for_role("owner-2", "admin", is_human=True)
ORIGIN = {"Origin": "http://localhost:3001"}
ADMIN_BASE = "/v1/dev-channel/admin"
DEV_BASE = "/v1/dev-channel/dev"
_CHAT = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DevChannelStore:
    channel = DevChannelStore(directory=tmp_path / "dev_channel")
    for module in (router_module, dev_channel_auth):
        for name in (
            "get_dev_channel_store",
            "get_dev_channel_admin_store",
            "get_dev_channel_dev_store",
        ):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, lambda: channel)
    monkeypatch.setattr(dev_channel_auth, "is_active_admin", lambda human_id: True)
    return channel


@pytest.fixture
def as_who() -> Iterator[Any]:
    def _set(identity: AgentIdentity | None) -> None:
        app.dependency_overrides[get_verified_identity] = lambda: identity

    yield _set
    app.dependency_overrides.clear()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def _turn_on_with_token(client: TestClient, as_who: Any) -> str:
    as_who(ADMIN)
    assert (
        client.post(f"{ADMIN_BASE}/switch", json={"enabled": True}, headers=ORIGIN).status_code
        == 200
    )
    created = client.post(f"{ADMIN_BASE}/credential", headers=ORIGIN)
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    as_who(None)
    return created.json()["token"]


def _dev(token: str) -> dict[str, str]:
    return {"X-Touka-Dev-Token": token}


# --- 管理員入口 ---


@pytest.mark.parametrize(
    "who",
    [
        None,
        AgentIdentity.for_role("Hana", "Owner"),
        AgentIdentity.for_role("user-1", "normal", is_human=True),
        AgentIdentity.for_role("owner-1", "admin", is_human=False),  # 管理員代打
    ],
)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/status"),
        ("post", "/switch"),
        ("post", "/credential"),
        ("delete", "/credential"),
        ("get", "/history"),
    ],
)
def test_admin_endpoints_are_for_human_admins_only(
    store: DevChannelStore, as_who: Any, client: TestClient, who: Any, method: str, path: str
) -> None:
    as_who(who)
    kwargs: dict[str, Any] = {"headers": ORIGIN}
    if path == "/switch":
        kwargs["json"] = {"enabled": True}
    response = client.request(method.upper(), f"{ADMIN_BASE}{path}", **kwargs)
    assert response.status_code in (401, 403)
    assert not (store._dir()).exists()


def test_status_creates_nothing_and_hides_the_hash(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    as_who(ADMIN)
    body = client.get(f"{ADMIN_BASE}/status").json()
    assert body == {
        "enabled": False,
        "enabled_by": None,
        "enabled_at": None,
        "has_credential": False,
    }
    assert not store._dir().exists()
    _turn_on_with_token(client, as_who)
    as_who(ADMIN)
    body = client.get(f"{ADMIN_BASE}/status").json()
    assert body["enabled"] is True
    assert body["has_credential"] is True
    assert "token_hash" not in body


@pytest.mark.parametrize(
    ("method", "path"), [("post", "/switch"), ("post", "/credential"), ("delete", "/credential")]
)
def test_untrusted_origin_is_refused(
    store: DevChannelStore, as_who: Any, client: TestClient, method: str, path: str
) -> None:
    """三個寫入都查 Origin；開關先開著，確保被擋的是 Origin 而不是開關。"""
    token = _turn_on_with_token(client, as_who)
    as_who(ADMIN)
    bad = {"Origin": "https://evil.example"}
    kwargs: dict[str, Any] = {"headers": bad}
    if path == "/switch":
        kwargs["json"] = {"enabled": False}
    assert client.request(method.upper(), f"{ADMIN_BASE}{path}", **kwargs).status_code == 403
    as_who(None)
    assert client.get(f"{DEV_BASE}/reports", headers=_dev(token)).status_code == 200


def test_credential_needs_the_switch_and_the_enabler(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    as_who(ADMIN)
    off = client.post(f"{ADMIN_BASE}/credential", headers=ORIGIN)
    assert (off.status_code, off.json()["detail"]["code"]) == (409, "DEV_CHANNEL_SWITCH_OFF")
    client.post(f"{ADMIN_BASE}/switch", json={"enabled": True}, headers=ORIGIN)
    as_who(OTHER_ADMIN)
    other = client.post(f"{ADMIN_BASE}/credential", headers=ORIGIN)
    assert (other.status_code, other.json()["detail"]["code"]) == (403, "DEV_CHANNEL_NOT_ENABLER")


def test_another_admin_turning_it_on_revokes_the_credential(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    as_who(OTHER_ADMIN)
    client.post(f"{ADMIN_BASE}/switch", json={"enabled": True}, headers=ORIGIN)
    as_who(None)
    assert client.get(f"{DEV_BASE}/reports", headers=_dev(token)).status_code == 401


def test_revoke_makes_the_credential_useless(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    as_who(OTHER_ADMIN)  # 作廢是降低風險的動作，任何人類管理員都可以
    assert client.delete(f"{ADMIN_BASE}/credential", headers=ORIGIN).status_code == 200
    as_who(None)
    assert client.get(f"{DEV_BASE}/reports", headers=_dev(token)).status_code == 401


# --- 開發者入口 ---


@pytest.mark.parametrize("token", ["", "wrong-token-value-1234567890"])
def test_missing_or_wrong_credential_is_401(
    store: DevChannelStore, as_who: Any, client: TestClient, token: str
) -> None:
    _turn_on_with_token(client, as_who)
    response = client.get(f"{DEV_BASE}/reports", headers=_dev(token) if token else {})
    assert (response.status_code, response.json()["detail"]["code"]) == (
        401,
        "DEV_CHANNEL_INVALID_TOKEN",
    )


def test_a_wrong_credential_does_not_reveal_the_switch(
    store: DevChannelStore, client: TestClient
) -> None:
    response = client.get(f"{DEV_BASE}/reports", headers=_dev("wrong-token-value-1234567890"))
    assert response.status_code == 401
    assert not store._dir().exists()


def test_switch_off_is_404_even_with_a_good_credential(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    as_who(ADMIN)
    client.post(f"{ADMIN_BASE}/switch", json={"enabled": False}, headers=ORIGIN)
    as_who(None)
    response = client.get(f"{DEV_BASE}/reports", headers=_dev(token))
    assert (response.status_code, response.json()["detail"]["code"]) == (404, "DEV_CHANNEL_OFF")


def test_an_unreadable_switch_file_is_busy_not_a_bad_credential(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    """讀不到開關檔時憑證可能沒事：回 503 忙（小工具會重試），不回 401 叫人重新產生。"""
    token = _turn_on_with_token(client, as_who)
    state_file = store._dir() / "state.json"
    saved = state_file.read_bytes()
    state_file.unlink()
    state_file.mkdir()
    for headers in (_dev(token), _dev("wrong-token-value-1234567890"), {}):
        response = client.get(f"{DEV_BASE}/reports", headers=headers)
        assert (response.status_code, response.json()["detail"]["code"]) == (
            503,
            "DEV_CHANNEL_BUSY",
        )
    state_file.rmdir()
    state_file.write_bytes(saved)
    assert client.get(f"{DEV_BASE}/reports", headers=_dev(token)).status_code == 200


def test_a_broken_switch_file_still_means_no_credential(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    """內容壞掉不是暫時的（寫入是整份置換）：照舊 401，要重開開關、重新產生憑證。"""
    token = _turn_on_with_token(client, as_who)
    (store._dir() / "state.json").write_text("{not json", encoding="utf-8")
    response = client.get(f"{DEV_BASE}/reports", headers=_dev(token))
    assert (response.status_code, response.json()["detail"]["code"]) == (
        401,
        "DEV_CHANNEL_INVALID_TOKEN",
    )


def test_an_enabler_who_is_no_longer_an_active_admin_turns_it_off(
    store: DevChannelStore, as_who: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _turn_on_with_token(client, as_who)
    monkeypatch.setattr(dev_channel_auth, "is_active_admin", lambda human_id: False)
    assert client.get(f"{DEV_BASE}/reports", headers=_dev(token)).status_code == 404


def test_the_credential_is_not_an_identity(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    """登入身分換成「沒有」：只帶憑證打聊天、設定與管理員入口都被拒（沙盒的本機降級身分不算數）。"""
    token = _turn_on_with_token(client, as_who)
    as_who(None)
    headers = _dev(token)
    assert client.post("/v1/chat/completions", json=_CHAT, headers=headers).status_code in (
        401,
        403,
    )
    assert client.get("/v1/local-bridge/status", headers=headers).status_code in (401, 403)
    assert client.get(f"{ADMIN_BASE}/status", headers=headers).status_code in (401, 403)
    assert client.get(f"{ADMIN_BASE}/history", headers=headers).status_code in (401, 403)


# --- 管理員看的歷史（PR 2）---


def test_history_without_files_is_empty_creates_nothing_and_is_not_cached(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    as_who(ADMIN)
    response = client.get(f"{ADMIN_BASE}/history")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "reports": [],
        "announcements": [],
        "unreadable": False,
        "set_aside_files": 0,
    }
    assert not store._dir().exists()


@pytest.mark.asyncio
async def test_history_shows_reports_and_announcements_even_when_switched_off(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    soul = AgentIdentity.for_role("Hana", "Owner")
    for text in ("first", "second"):
        await store.add_report(
            soul, session_id="s1", via_subagent=True, category="bug", doing="",
            what_happened=text, tool_name="", expected="", recent_failures=[],
        )  # fmt: skip
    client.post(f"{DEV_BASE}/announcements", json={"text": "fixed"}, headers=_dev(token))
    assert await store.read_unread(soul)  # 有「看過」紀錄，歷史也不帶出來
    as_who(ADMIN)
    client.post(f"{ADMIN_BASE}/switch", json={"enabled": False}, headers=ORIGIN)
    body = client.get(f"{ADMIN_BASE}/history").json()
    assert [(r["id"], r["what_happened"], r["via_subagent"]) for r in body["reports"]] == [
        (1, "first", True),
        (2, "second", True),
    ]
    assert [(a["id"], a["text"]) for a in body["announcements"]] == [(1, "fixed")]
    assert "seen" not in body
    assert (body["unreadable"], body["set_aside_files"]) == (False, 0)


@pytest.mark.asyncio
async def test_history_shows_an_unreadable_file_then_the_copy_set_aside(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    folder = store._dir()
    folder.mkdir(parents=True)
    (folder / "channel.json").write_text("{broken", encoding="utf-8")
    as_who(ADMIN)
    body = client.get(f"{ADMIN_BASE}/history").json()
    assert (body["reports"], body["unreadable"], body["set_aside_files"]) == ([], True, 0)
    await store.add_report(
        AgentIdentity.for_role("Hana", "Owner"), session_id=None, via_subagent=False,
        category="bug", doing="", what_happened="after", tool_name="", expected="",
        recent_failures=[],
    )  # fmt: skip
    body = client.get(f"{ADMIN_BASE}/history").json()
    assert [r["what_happened"] for r in body["reports"]] == ["after"]
    assert (body["unreadable"], body["set_aside_files"]) == (False, 1)


@pytest.mark.asyncio
async def test_reports_status_announcements_and_activity(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    soul = AgentIdentity.for_role("Hana", "Owner")
    for text in ("first", "second"):
        await store.add_report(
            soul, session_id="s1", via_subagent=False, category="bug", doing="",
            what_happened=text, tool_name="", expected="", recent_failures=[],
        )  # fmt: skip
    headers = _dev(token)
    page = client.get(f"{DEV_BASE}/reports", params={"after": 1}, headers=headers).json()
    assert ([r["id"] for r in page["reports"]], page["latest_id"]) == ([2], 2)
    assert client.get(f"{DEV_BASE}/reports/1", headers=headers).json()["what_happened"] == "first"
    missing = client.get(f"{DEV_BASE}/reports/9", headers=headers)
    assert missing.json()["detail"]["code"] == "DEV_CHANNEL_REPORT_NOT_FOUND"
    status = f"{DEV_BASE}/reports/1/status"
    assert (
        client.post(status, json={"status": "handled"}, headers=headers).json()["status"]
        == "handled"
    )
    back = client.post(status, json={"status": "seen"}, headers=headers)
    assert (back.status_code, back.json()["detail"]["code"]) == (
        409,
        "DEV_CHANNEL_STATUS_BACKWARDS",
    )
    new = client.post(
        f"{DEV_BASE}/announcements",
        json={"text": "fixed #1\nuse it", "targets": ["Hana"]},
        headers=headers,
    )
    assert new.json() == {"announcement_id": 1}
    assert store.unread_count(soul) == 1
    activity = client.get(f"{DEV_BASE}/activity", headers=headers).json()
    assert activity["total"] == sum(v for k, v in activity.items() if k != "total")


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": "   "},
        {"text": "bell \u0007"},
        {"text": "flip \u202e text"},
        {"text": "x" * 2001},
        {"text": "zero" + chr(0x200B) + "width"},
        {"text": "arabic mark" + chr(0x061C)},
        {"text": "tag" + chr(0xE0041)},
        {"text": chr(0xFEFF) + "bom"},
        {"text": "word" + chr(0x2060) + "joiner"},
        {"text": "line" + chr(0x2028) + "separator"},  # Zl
        {"text": "paragraph" + chr(0x2029) + "separator"},  # Zp
        {"text": "private" + chr(0xE000) + "use"},  # Co
        {"text": "unassigned" + chr(0x0378)},  # Cn
        {"text": "ok", "targets": ["Ha" + chr(0x200D) + "na"]},
        {"text": "ok", "targets": ["Ha" + chr(9) + "na"]},
        {"text": "ok", "targets": []},
        {"text": "ok", "targets": [""]},
        {"text": "ok", "targets": [f"s{i}" for i in range(21)]},
        {"text": "ok", "extra": 1},
    ],
)
def test_bad_announcements_are_refused(
    store: DevChannelStore, as_who: Any, client: TestClient, body: dict[str, Any]
) -> None:
    token = _turn_on_with_token(client, as_who)
    assert (
        client.post(f"{DEV_BASE}/announcements", json=body, headers=_dev(token)).status_code == 422
    )


def test_report_page_limit_is_bounded(
    store: DevChannelStore, as_who: Any, client: TestClient
) -> None:
    token = _turn_on_with_token(client, as_who)
    too_many = client.get(f"{DEV_BASE}/reports", params={"limit": 201}, headers=_dev(token))
    assert too_many.status_code == 422


def test_activity_counts_a_restore_in_progress(
    store: DevChannelStore, as_who: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _turn_on_with_token(client, as_who)
    monkeypatch.setattr(router_module, "restore_in_progress", lambda: True)
    activity = client.get(f"{DEV_BASE}/activity", headers=_dev(token)).json()
    assert activity["maintenance"] >= 1


def test_activity_runs_on_the_event_loop() -> None:
    """串流與核准的登記表只能在事件迴圈上碰；同步 def 會被丟到執行緒池。"""
    assert inspect.iscoroutinefunction(router_module.activity)


@pytest.mark.parametrize(
    ("refusal", "status", "code"),
    [
        (REFUSED_BUSY, 503, "DEV_CHANNEL_BUSY"),
        (REFUSED_STORAGE, 500, "SYSTEM_ERROR"),
        (REFUSED_CLOSED, 404, "DEV_CHANNEL_OFF"),
    ],
)
def test_store_refusals_map_to_error_codes(
    store: DevChannelStore,
    as_who: Any,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    refusal: str,
    status: int,
    code: str,
) -> None:
    token = _turn_on_with_token(client, as_who)
    monkeypatch.setattr(store, "add_announcement", AsyncMock(return_value=Outcome(refusal=refusal)))
    response = client.post(f"{DEV_BASE}/announcements", json={"text": "hi"}, headers=_dev(token))
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code)


def test_only_the_dev_gate_reads_the_credential_header() -> None:
    """憑證標頭只有開發者閘讀；別的地方讀到就可能把它當成身分（禁令 16）。"""
    source_root = Path(router_module.__file__).resolve().parents[1]
    readers = sorted(
        path.relative_to(source_root).as_posix()
        for path in source_root.rglob("*.py")
        if "x_touka_dev_token" in path.read_text(encoding="utf-8").lower().replace("-", "_")
    )
    assert readers == ["services/dev_channel_auth.py"]

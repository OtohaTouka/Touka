"""小幫手通道的安全（協議第 5 版）：先打招呼確認是 Touka、poll 回覆原文蓋章、租約只能要求結束。

打招呼沒有驗證身分：只回章與 Touka 的版號，不改任何狀態、不記版本不符。
章用配對鑰匙推導出的鑰匙蓋，和決定、開放、拿掉的章不能互用。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_bridge import (
    ACCOUNT_BLOCKED,
    ACCOUNT_UNKNOWN,
    MAX_LEASE_SECONDS,
    PROTOCOL_VERSION,
    LocalPairingRecord,
)
from src.routers import local_bridge as router_module
from src.services import local_bridge_log
from src.services.identity_router import get_verified_identity
from src.services.local_bridge import LocalBridge
from src.services.local_bridge_log import Refusal
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.local_lease_signal import read_paired_account
from src.utils.local_bridge_signing import key_id, sign_hello, sign_poll
from src.utils.local_bridge_token import hash_token
from touka_local.protocol import SIGNATURE_HEADER, error_name

from tests.support.local_turn import lease_seen, run_report

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

ADMIN = AgentIdentity.for_role("Owner", "admin", is_human=True)
OTHER = AgentIdentity.for_role("Other", "admin", is_human=True)
HEADER = "X-Touka-Local-Token"
HELLO_URL = "/v1/local-bridge/hello"
POLL_URL = "/v1/local-bridge/poll"
LEASE_URL = "/v1/local-bridge/lease"
END_URL = "/v1/local-bridge/lease/end"
OPEN_URL = "/v1/local-bridge/open-requests"
ORIGIN = {"Origin": "http://localhost:3001"}
NONCE = "N" * 22
LEASE_ID = "L" * 22
MARK = "a" * 64
# 看得懂帳號標記的第一版小幫手，與 Owner 12/15 裝的那一版
NEW_HELPER = "0.8.3"
OLD_HELPER = "0.8.1"


@pytest.fixture
def wired(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalPairingStore]:
    bridge = LocalBridge()
    store = LocalPairingStore(path=tmp_path / "pairing.json")
    monkeypatch.setattr(router_module, "get_local_bridge", lambda: bridge)
    monkeypatch.setattr(router_module, "get_local_pairing_store", lambda: store)
    monkeypatch.setattr(router_module, "POLL_HOLD_SECONDS", 0)
    # 預設配對的人帳號能用；要看別的情況的測試再換掉
    monkeypatch.setattr(router_module, "read_paired_account", lambda _human: MARK)
    yield store
    app.dependency_overrides.clear()


@pytest.fixture
def client(wired: LocalPairingStore) -> Iterator[TestClient]:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    # 小幫手連的是 127.0.0.1；TestClient 預設的 Host 是 testserver
    with TestClient(app, base_url="http://127.0.0.1:8000") as test_client:
        yield test_client


def _pair(client: TestClient) -> tuple[str, bytes]:
    code = client.post("/v1/local-bridge/pairing").json()["code"]
    token, _, key_text = code.partition(".")
    return token, base64.urlsafe_b64decode(key_text + "=")


def _hello(
    client: TestClient, key: bytes, *, protocol: int = PROTOCOL_VERSION, **headers: str
) -> Any:
    body = {"protocol": protocol, "helper_nonce": NONCE, "key_id": key_id(key)}
    return client.post(HELLO_URL, json=body, headers=headers)


def _poll(
    client: TestClient,
    token: str,
    *,
    nonce: str = NONCE,
    lease: dict[str, Any] | None = None,
    version: str = NEW_HELPER,
) -> Any:
    body = {
        "protocol": PROTOCOL_VERSION,
        "helper_version": version,
        "helper_nonce": nonce,
        "lease": lease,
    }
    return client.post(POLL_URL, json=body, headers={HEADER: token})


def _code(response: Any) -> str:
    return response.json()["detail"]["code"]


# --- 打招呼 ---


def test_hello_proves_touka_holds_the_pairing_key(client: TestClient) -> None:
    token, key = _pair(client)
    response = _hello(client, key)
    assert response.status_code == 200
    assert response.json() == {
        "protocol": PROTOCOL_VERSION,
        "proof": sign_hello(key, nonce=NONCE, protocol=PROTOCOL_VERSION),
    }
    assert token not in response.text


@pytest.mark.parametrize("protocol", [PROTOCOL_VERSION - 1, PROTOCOL_VERSION + 1, 99])
def test_hello_answers_any_version_and_records_nothing(client: TestClient, protocol: int) -> None:
    """打招呼的格式永久不變：以後的版本也先證明身分；沒驗證身分，不能改設定頁的顯示。"""
    _token, key = _pair(client)
    response = _hello(client, key, protocol=protocol)
    assert response.status_code == 200
    assert response.json()["protocol"] == PROTOCOL_VERSION
    status = client.get("/v1/local-bridge/status").json()
    assert status["online"] is False
    assert status["version_problem"] is None


def test_hello_before_pairing(client: TestClient) -> None:
    response = _hello(client, bytes(32))
    assert response.status_code == 409
    assert _code(response) == "LOCAL_HELPER_NOT_PAIRED"


def test_hello_after_pairing_changed(client: TestClient) -> None:
    _token, old_key = _pair(client)
    _pair(client)
    response = _hello(client, old_key)
    assert response.status_code == 409
    assert _code(response) == "LOCAL_HELPER_PAIRING_CHANGED"


def _write_keyless_pairing(tmp_path: Path, token: str) -> None:
    """2026-11-16 以前的配對檔沒有鑰匙（測試沙盒裡的假配對檔）。"""
    record = LocalPairingRecord(
        generation=1, token_hash=hash_token(token), human_id=ADMIN.agent_id, decision_key=None
    )
    (tmp_path / "pairing.json").write_text(record.model_dump_json(), encoding="utf-8")


def test_hello_with_a_keyless_pairing(client: TestClient, tmp_path: Path) -> None:
    _write_keyless_pairing(tmp_path, "t" * 43)
    response = _hello(client, bytes(32))
    assert response.status_code == 409
    assert _code(response) == "LOCAL_HELPER_NEEDS_NEW_PAIRING"


@pytest.mark.parametrize(
    "body",
    [
        {"protocol": 5, "helper_nonce": "short", "key_id": "0" * 16},
        {"protocol": 5, "helper_nonce": NONCE, "key_id": "0" * 15},
        {"protocol": 5, "helper_nonce": NONCE},
        {"protocol": 5, "helper_nonce": NONCE, "key_id": "0" * 16, "token": "x"},
    ],
)
def test_hello_refuses_odd_shapes(client: TestClient, body: dict[str, Any]) -> None:
    _pair(client)
    assert client.post(HELLO_URL, json=body).status_code == 422


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost", "LOCALHOST:8000", "[::1]:1"])
def test_hello_answers_loopback_hosts(client: TestClient, host: str) -> None:
    _token, key = _pair(client)
    assert _hello(client, key, Host=host).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example:8000", "touka-proxy"])
def test_hello_refuses_other_hosts(client: TestClient, host: str) -> None:
    """網頁用 DNS 重新綁定連到本機時，Host 是它自己的網域：不回章。"""
    _token, key = _pair(client)
    response = _hello(client, key, Host=host)
    assert response.status_code == 400
    assert _code(response) == "LOCAL_HELPER_BAD_REQUEST"
    assert "proof" not in response.text


@pytest.mark.parametrize(
    ("setup", "name"),
    [("none", "LOCAL_HELPER_NOT_PAIRED"), ("changed", "LOCAL_HELPER_PAIRING_CHANGED")],
)
def test_the_helper_reads_the_real_error_body(client: TestClient, setup: str, name: str) -> None:
    """小幫手解析 409 用的函式，拿 Touka 真的錯誤回應核對（兩邊不能各寫各的假資料）。"""
    key = bytes(32)
    if setup == "changed":
        _token, key = _pair(client)
        _pair(client)
    response = _hello(client, key)
    assert error_name(response.content) == name


# --- poll 回覆原文蓋章 ---


def test_the_poll_reply_is_signed_over_its_bytes(client: TestClient) -> None:
    token, key = _pair(client)
    response = _poll(client, token)
    assert response.status_code == 200
    assert response.headers[SIGNATURE_HEADER] == sign_poll(key, nonce=NONCE, body=response.content)
    assert response.json()["end_lease"] is None
    changed = response.content.replace(b"[]", b"[ ]", 1)
    assert sign_poll(key, nonce=NONCE, body=changed) != response.headers[SIGNATURE_HEADER]


def test_each_poll_is_bound_to_its_nonce(client: TestClient) -> None:
    token, _key = _pair(client)
    first = _poll(client, token, nonce="A" * 22)
    second = _poll(client, token, nonce="B" * 22)
    assert first.content == second.content
    assert first.headers[SIGNATURE_HEADER] != second.headers[SIGNATURE_HEADER]


def test_a_job_with_text_and_numbers_is_signed_byte_for_byte(client: TestClient) -> None:
    """工作的參數有中文、期限是浮點數：核對的是送出的位元組，兩邊不必重新序列化。"""
    token, key = _pair(client)
    _poll(client, token)  # 小幫手先上線，開放請求才送得出去
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, OPEN_URL, json={"path": "相片/家 2026"}, headers=ORIGIN)
        signed: Any = None
        for _ in range(200):
            response = _poll(client, token)
            if response.json()["job"] is not None:
                signed = response
                break
            time.sleep(0.01)
        assert signed is not None
        job = signed.json()["job"]
        assert job["args"] == {"path": "相片/家 2026"}
        assert isinstance(job["decide_within"], float)
        assert signed.headers[SIGNATURE_HEADER] == sign_poll(key, nonce=NONCE, body=signed.content)
        client.post(
            f"/v1/local-bridge/jobs/{job['id']}/result",
            json={"status": "refused", "code": "not_opened", "message": None, "data": None},
            headers={HEADER: token},
        )
        pending.result(10)


def test_a_v5_poll_needs_a_nonce(client: TestClient) -> None:
    token, _key = _pair(client)
    body = {"protocol": PROTOCOL_VERSION, "helper_version": "0.8.0"}
    response = client.post(POLL_URL, json=body, headers={HEADER: token})
    assert response.status_code == 400
    assert _code(response) == "LOCAL_HELPER_BAD_REQUEST"


def test_a_keyless_pairing_never_gets_an_unsigned_reply(client: TestClient, tmp_path: Path) -> None:
    _write_keyless_pairing(tmp_path, "t" * 43)
    response = _poll(client, "t" * 43)
    assert response.status_code == 409
    assert _code(response) == "LOCAL_HELPER_NEEDS_NEW_PAIRING"
    assert client.get("/v1/local-bridge/status").json()["online"] is False


# --- 租約：只能看、只能要求結束 ---


def test_the_lease_seen_from_settings(client: TestClient) -> None:
    token, _key = _pair(client)
    nothing = {
        "state": "unknown",
        "lease_id": None,
        "remaining_seconds": None,
        "paused": [],
        "last_end": None,
        "blocked": [],
    }
    assert client.get(LEASE_URL).json() == nothing
    _poll(client, token, lease={"id": LEASE_ID, "remaining_seconds": 3600})
    status = client.get(LEASE_URL)
    assert status.headers["Cache-Control"] == "no-store"
    assert status.json() == {
        **nothing,
        "state": "active",
        "lease_id": LEASE_ID,
        "remaining_seconds": 3600,
    }


def test_a_paused_lease_can_be_ended_from_settings(client: TestClient) -> None:
    """暫停中的小幫手 poll 不帶租約，靠回報才知道是哪一個（ADR-0353 PR 7a）."""
    token, _key = _pair(client)
    _poll(client, token, lease=None)
    report = run_report(lease=lease_seen("paused")).model_dump()
    client.post("/v1/local-bridge/run-report", json=report, headers={HEADER: token})
    seen = client.get(LEASE_URL).json()
    assert (seen["state"], seen["paused"]) == ("paused", ["locked"])
    ended = client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    assert ended.json() == {"status": "ending"}
    assert client.get(LEASE_URL).json()["state"] == "ending"
    assert _poll(client, token, lease=None).json()["end_lease"] == {"lease_id": LEASE_ID}


def test_ending_the_lease_reaches_the_helper(client: TestClient) -> None:
    token, _key = _pair(client)
    _poll(client, token, lease={"id": LEASE_ID, "remaining_seconds": 3600})
    ended = client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    assert ended.json() == {"status": "ending"}
    reply = _poll(client, token, lease={"id": LEASE_ID, "remaining_seconds": 3590})
    assert reply.json()["end_lease"] == {"lease_id": LEASE_ID}
    reply = _poll(client, token, lease=None)
    assert reply.json()["end_lease"] == {"lease_id": LEASE_ID}, "沒回報不代表放掉了"
    reply = _poll(client, token, lease={"id": "M" * 22, "remaining_seconds": 3600})
    assert reply.json()["end_lease"] is None


@pytest.mark.parametrize("reported", [None, "M" * 22])
def test_ending_a_lease_that_changed(client: TestClient, reported: str | None) -> None:
    token, _key = _pair(client)
    lease = None if reported is None else {"id": reported, "remaining_seconds": 60}
    _poll(client, token, lease=lease)
    ended = client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    assert ended.json() == {"status": "changed"}
    assert _poll(client, token, lease=lease).json()["end_lease"] is None


def test_ending_needs_a_trusted_origin(client: TestClient) -> None:
    _pair(client)
    response = client.post(
        END_URL, json={"lease_id": LEASE_ID}, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(("method", "url"), [("get", LEASE_URL), ("post", END_URL)])
def test_only_the_paired_human_sees_or_ends_the_lease(
    client: TestClient, method: str, url: str
) -> None:
    _pair(client)
    app.dependency_overrides[get_verified_identity] = lambda: OTHER
    kwargs: dict[str, Any] = {"headers": ORIGIN}
    if method == "post":
        kwargs["json"] = {"lease_id": LEASE_ID}
    response = getattr(client, method)(url, **kwargs)
    assert response.status_code == 403
    assert _code(response) == "LOCAL_HELPER_NOT_PAIRED_HUMAN"


@pytest.mark.parametrize(
    "lease",
    [
        {"id": "short", "remaining_seconds": 60},
        {"id": LEASE_ID, "remaining_seconds": 0},
        {"id": LEASE_ID, "remaining_seconds": MAX_LEASE_SECONDS + 1},
        {"id": LEASE_ID},
    ],
)
def test_a_malformed_lease_report_is_refused(client: TestClient, lease: dict[str, Any]) -> None:
    token, _key = _pair(client)
    assert _poll(client, token, lease=lease).status_code == 422


def test_a_seven_day_lease_is_accepted(client: TestClient) -> None:
    token, _key = _pair(client)
    lease = {"id": LEASE_ID, "remaining_seconds": 7 * 24 * 3600}
    assert _poll(client, token, lease=lease).status_code == 200
    assert client.get(LEASE_URL).json()["remaining_seconds"] == 7 * 24 * 3600


# --- 帳號標記（ADR-0353 PR 3c-2） ---

LEASE = {"id": LEASE_ID, "remaining_seconds": 3600}


def _answering(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str | None]:
    """帳號標記照順序回這幾個（最後一個一直用），並記下問了誰。"""
    asked: list[str | None] = []
    left = list(answers)

    def _account(human_id: str | None) -> str:
        asked.append(human_id)
        return left.pop(0) if len(left) > 1 else left[0]

    monkeypatch.setattr(router_module, "read_paired_account", _account)
    return asked


@pytest.mark.parametrize("account", [MARK, ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN])
def test_the_account_is_in_the_signed_reply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, account: str
) -> None:
    token, key = _pair(client)
    asked = _answering(monkeypatch, account)
    reply = _poll(client, token)
    assert reply.json()["account"] == account
    assert reply.headers[SIGNATURE_HEADER] == sign_poll(key, nonce=NONCE, body=reply.content)
    assert asked == [ADMIN.agent_id]


def _with_a_job(client: TestClient, token: str, version: str) -> Any:
    with ThreadPoolExecutor() as pool:
        asking = pool.submit(client.post, OPEN_URL, json={"path": "相片/家 2026"}, headers=ORIGIN)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            reply = _poll(client, token, version=version)
            if reply.json()["job"] is not None:
                break
        client.delete("/v1/local-bridge/pairing")
        asking.result(10)
    return reply


def _with_an_end(client: TestClient, token: str, version: str) -> Any:
    # 只有看得懂標記的小幫手，租約才算有效、設定頁才要求得了結束
    _poll(client, token, lease=LEASE)
    client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    return _poll(client, token, lease=LEASE, version=version)


def _with_a_cancel(client: TestClient, token: str, version: str) -> Any:
    router_module.get_local_bridge()._cancelled.append("x1")
    return _poll(client, token, version=version)


@pytest.mark.parametrize("version", [OLD_HELPER, "0.8.2", "e2e"])
@pytest.mark.parametrize("ask", [_poll, _with_a_job, _with_a_cancel, _with_an_end])
def test_an_older_helper_gets_exactly_the_old_fields(
    client: TestClient, ask: Callable[..., Any], version: str
) -> None:
    """協議版號沒有變，舊的小幫手看到多一個或少一個欄位就整個斷線（DEV-A 實跑）。

    欄位寫死在這裡，不從模型或小幫手的常數推：那兩個會跟著一起改。
    """
    token, _key = _pair(client)
    _poll(client, token, version=version)
    reply = ask(client, token, version=version)
    assert reply.status_code == 200
    body = reply.json()
    assert set(body) == {"job", "cancelled", "host_mount_roots", "end_lease"}
    assert (body["job"] is not None) == (ask is _with_a_job)
    assert body["cancelled"] == (["x1"] if ask is _with_a_cancel else [])
    assert body["end_lease"] == ({"lease_id": LEASE_ID} if ask is _with_an_end else None)


def test_the_new_helper_gets_one_more_field(client: TestClient) -> None:
    token, _key = _pair(client)
    assert set(_poll(client, token).json()) == {
        "job",
        "cancelled",
        "host_mount_roots",
        "end_lease",
        "account",
    }


@pytest.mark.parametrize("account", [ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN])
def test_a_lease_without_a_usable_account_is_not_active(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, account: str
) -> None:
    """不記成有效：設定頁與之後的閘門都不會把它當成還在。結束是小幫手自己看標記做的。"""
    token, _key = _pair(client)
    asked = _answering(monkeypatch, account)
    reply = _poll(client, token, lease=LEASE)
    assert reply.json()["end_lease"] is None
    assert client.get(LEASE_URL).json()["state"] == "unknown"
    assert asked == [ADMIN.agent_id] * 2
    _answering(monkeypatch, MARK)
    _poll(client, token, lease=LEASE)
    assert client.get(LEASE_URL).json()["state"] == "active"


def test_an_end_survives_an_unreadable_account(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """按了結束、回了 ``ending``，下一次剛好讀不到帳號：要求還在（兩位 DEV-B 都重現過）。"""
    token, _key = _pair(client)
    _poll(client, token, lease=LEASE)
    ended = client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    assert ended.json()["status"] == "ending"
    _answering(monkeypatch, ACCOUNT_UNKNOWN)
    assert _poll(client, token, lease=LEASE).json()["end_lease"] == {"lease_id": LEASE_ID}
    assert _poll(client, token).json()["end_lease"] == {"lease_id": LEASE_ID}
    _answering(monkeypatch, MARK)
    assert _poll(client, token, lease=LEASE).json()["end_lease"] == {"lease_id": LEASE_ID}


def test_a_lease_from_an_older_helper_is_never_active(client: TestClient) -> None:
    """舊的小幫手收不到標記，改了密碼也不會自己結束。"""
    token, _key = _pair(client)
    _poll(client, token, lease=LEASE, version="0.8.2")
    assert client.get(LEASE_URL).json()["state"] == "unknown"


def test_the_account_sent_is_read_after_the_wait(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """等工作的那幾秒可能剛好改密碼：送出的是回覆前一刻的。"""
    token, _key = _pair(client)
    asked = _answering(monkeypatch, MARK, ACCOUNT_BLOCKED)
    assert _poll(client, token, lease=LEASE).json()["account"] == ACCOUNT_BLOCKED
    assert len(asked) == 2


def test_the_account_is_read_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀使用者檔是阻塞的檔案讀取：放到執行緒，不卡住其他請求。"""
    where: list[str] = []

    def _account(_human_id: str | None) -> str:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            where.append("thread")
        else:
            where.append("event loop")
        return MARK

    monkeypatch.setattr(router_module, "read_paired_account", _account)
    token, _key = _pair(client)
    _poll(client, token, lease=LEASE)
    assert where == ["thread", "thread"]


def test_the_real_lookup_is_wired(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """沙盒的使用者檔裡沒有這個人：真的查詢不會給出標記。"""
    token, _key = _pair(client)
    monkeypatch.setattr(router_module, "read_paired_account", read_paired_account)
    assert _poll(client, token).json()["account"] in (ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN)


# --- 連線紀錄：只寫日誌，不改回應與設定頁 ---

# 特別的名字：在整份日誌裡找得到就一定是這裡寫進去的
PAIRER = AgentIdentity.for_role("Zephyrine-Qx", "admin", is_human=True)


@pytest.fixture
def logged(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    """讀走到目前為止的連線紀錄。"""
    caplog.set_level(logging.DEBUG)

    def read() -> list[str]:
        name = local_bridge_log.logger.name
        found = [r.getMessage() for r in caplog.records if r.name == name]
        caplog.clear()
        return found

    return read


def _refused(reason: Refusal) -> str:
    return f"Local helper refused: {reason.value}"


def test_pairing_and_unpairing_are_logged(
    client: TestClient, logged: Callable[[], list[str]]
) -> None:
    _pair(client)
    _pair(client)
    assert logged() == [
        "Local helper pairing 1 created; any earlier pairing stopped working",
        "Local helper pairing 2 created; any earlier pairing stopped working",
    ]
    assert client.delete("/v1/local-bridge/pairing").status_code == 200
    assert logged() == ["Local helper pairing removed"]


def test_a_connecting_helper_is_logged(client: TestClient, logged: Callable[[], list[str]]) -> None:
    token, _key = _pair(client)
    logged()
    _poll(client, token)
    _poll(client, token)
    assert logged() == [f"Local helper connected (version {NEW_HELPER})"]


def test_bad_tokens_are_logged_once(client: TestClient, logged: Callable[[], list[str]]) -> None:
    _pair(client)
    logged()
    for token in ("", "wrong", "wrong again"):
        assert _poll(client, token).status_code == 401
    assert client.post("/v1/local-bridge/jobs/x/confirm").status_code == 401
    assert logged() == [_refused(Refusal.UNAUTHENTICATED)]


def test_the_token_is_read_off_the_event_loop_and_logged_on_it(
    client: TestClient, wired: LocalPairingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀配對檔會阻塞，放到執行緒；通道與日誌沒有鎖，只能在事件迴圈用。"""
    where: dict[str, str] = {}

    def _note(step: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            where[step] = "thread"
        else:
            where[step] = "event loop"

    monkeypatch.setattr(wired, "authenticate", lambda _token: _note("read"))
    log = router_module.get_local_bridge().log
    monkeypatch.setattr(log, "refused", lambda _reason: _note("log"))
    assert _poll(client, "wrong").status_code == 401
    assert where == {"read": "thread", "log": "event loop"}


def test_refused_greetings_say_why(
    client: TestClient, logged: Callable[[], list[str]], tmp_path: Path
) -> None:
    assert _hello(client, bytes(32)).status_code == 409
    assert logged() == [_refused(Refusal.NOT_PAIRED)]
    _token, old_key = _pair(client)
    _pair(client)
    logged()
    assert _hello(client, old_key).status_code == 409
    assert logged() == [_refused(Refusal.OLD_PAIRING)]
    _write_keyless_pairing(tmp_path, "t" * 43)
    assert _hello(client, bytes(32)).status_code == 409
    assert logged() == [_refused(Refusal.NO_KEY)]


@pytest.mark.parametrize("newer", [PROTOCOL_VERSION + 1, 10**20])
def test_a_helper_newer_than_touka_is_logged_at_the_greeting(
    client: TestClient, logged: Callable[[], list[str]], newer: int
) -> None:
    """Touka 比較舊時，小幫手打完招呼就停、不送 poll：這裡不記，日誌就一行都沒有。"""
    _token, key = _pair(client)
    logged()
    for protocol in (PROTOCOL_VERSION, PROTOCOL_VERSION - 1):
        assert _hello(client, key, protocol=protocol).status_code == 200
    assert logged() == []
    assert _hello(client, key, protocol=newer).status_code == 200
    assert logged() == [_refused(Refusal.TOUKA_OLDER)]
    assert client.get("/v1/local-bridge/status").json()["version_problem"] is None


def test_a_lease_that_does_not_count_is_logged_once(
    client: TestClient, logged: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _key = _pair(client)
    _poll(client, token, lease=LEASE)
    logged()
    _answering(monkeypatch, ACCOUNT_BLOCKED)
    for lease in (LEASE, LEASE, None):
        _poll(client, token, lease=lease)
    found = logged()
    assert len(found) == 1
    assert found[0].startswith("Local helper reports lease LLLLLL, which does not count: ")


def test_a_poll_whose_pairing_changed_is_logged(
    client: TestClient, logged: Callable[[], list[str]]
) -> None:
    token, _key = _pair(client)
    router_module.get_local_bridge().invalidate(99)
    logged()
    assert _poll(client, token, lease=LEASE).status_code == 401
    assert logged() == [_refused(Refusal.PAIRING_CHANGED)]


def test_looking_at_the_status_before_any_helper_came(
    client: TestClient, logged: Callable[[], list[str]]
) -> None:
    _pair(client)
    logged()
    assert client.get("/v1/local-bridge/status").status_code == 200
    assert logged() == []


def test_the_connection_log_has_no_secrets_or_names(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """走過每一種紀錄，整份日誌（不只連線紀錄）都找不到秘密、完整租約編號、配對的人。"""
    app.dependency_overrides[get_verified_identity] = lambda: PAIRER
    caplog.set_level(logging.DEBUG)
    _hello(client, bytes(32))
    old_token, old_key = _pair(client)
    token, key = _pair(client)
    _hello(client, old_key)
    _hello(client, key, protocol=PROTOCOL_VERSION + 1)
    _poll(client, old_token)
    _poll(client, token, lease=LEASE)
    client.post(END_URL, json={"lease_id": LEASE_ID}, headers=ORIGIN)
    _answering(monkeypatch, ACCOUNT_BLOCKED)
    _poll(client, token, lease=LEASE)
    client.delete("/v1/local-bridge/pairing")
    text = caplog.text
    assert text.count("Local helper ") >= 9
    secrets: list[str] = [LEASE_ID, MARK, PAIRER.agent_id]
    for one_token, one_key in ((old_token, old_key), (token, key)):
        key_text = base64.urlsafe_b64encode(one_key).decode().rstrip("=")
        secrets += [one_token, key_text, one_key.hex(), key_id(one_key), hash_token(one_token)]
    assert [secret for secret in secrets if secret in text] == []

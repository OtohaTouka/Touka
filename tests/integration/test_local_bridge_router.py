"""本機小幫手端點（ADR-0312）：配對只給人類 admin、權杖不等於身分、工作來回。"""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_bridge import (
    MAX_JOB_RESULT_BYTES,
    MAX_OPEN_NAME_CHARS,
    MAX_PICTURE_RESULT_BYTES,
    PROTOCOL_VERSION,
    LocalPairingRecord,
)
from src.routers import local_bridge as router_module
from src.services.identity_router import get_verified_identity
from src.services.local_bridge import OPEN_DECISION_SECONDS, LocalBridge
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.local_folder_souls import folder_key
from src.services.local_runs import LocalRuns
from src.utils.local_bridge_signing import sign_open_request, sign_revoke, text_fingerprint

from tests.support.local_turn import (
    LEASE,
    ended_row,
    lease_seen,
    run_report,
    run_row,
    swap_bridge,
)

ADMIN = AgentIdentity.for_role("Owner", "admin", is_human=True)
POLL = {"protocol": PROTOCOL_VERSION, "helper_version": "1.0", "helper_nonce": "N" * 22}
HEADER = "X-Touka-Local-Token"


@pytest.fixture
def wired(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalBridge]:
    bridge = LocalBridge()
    store = LocalPairingStore(path=tmp_path / "pairing.json")
    swap_bridge(monkeypatch, bridge=bridge, store=store)
    monkeypatch.setattr(router_module, "POLL_HOLD_SECONDS", 0)
    runs = LocalRuns(lambda: bridge)
    monkeypatch.setattr(router_module, "get_local_runs", lambda: runs)
    yield bridge
    app.dependency_overrides.clear()


@pytest.fixture
def client(wired: LocalBridge) -> Iterator[TestClient]:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app) as test_client:
        yield test_client


def _pair_code(client: TestClient) -> str:
    response = client.post("/v1/local-bridge/pairing")
    assert response.status_code == 200
    return response.json()["code"]


def _pair(client: TestClient) -> str:
    """配對碼是「權杖.鑰匙」；小幫手只拿權杖連線（ADR-0317）。"""
    return _pair_code(client).split(".", 1)[0]


def _poll(client: TestClient, token: str | None, body: dict[str, Any] | None = None) -> Any:
    headers = {HEADER: token} if token is not None else {}
    return client.post("/v1/local-bridge/poll", json=body or POLL, headers=headers)


@pytest.mark.parametrize(
    "identity",
    [
        None,
        AgentIdentity.for_role("Soul", "Owner"),
        AgentIdentity.for_role("User", "normal", is_human=True),
        AgentIdentity.for_role("Owner", "admin", is_human=False),
    ],
)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/v1/local-bridge/pairing"),
        ("delete", "/v1/local-bridge/pairing"),
        ("get", "/v1/local-bridge/status"),
        ("get", "/v1/local-bridge/folders"),
        ("get", "/v1/local-bridge/lease"),
        ("get", "/v1/local-bridge/runs"),
        ("post", "/v1/local-bridge/runs/stop"),
    ],
)
def test_human_endpoints_are_for_human_admins_only(
    wired: LocalBridge, identity: AgentIdentity | None, method: str, path: str
) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    with TestClient(app) as test_client:
        response = getattr(test_client, method)(path)
    assert response.status_code in (401, 403)


def test_pairing_refuses_untrusted_origin(client: TestClient) -> None:
    response = client.post("/v1/local-bridge/pairing", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_pairing_code_is_shown_once(client: TestClient) -> None:
    code = _pair_code(client)
    token, _, key_text = code.partition(".")
    assert len(key_text) == 43
    status = client.get("/v1/local-bridge/status").json()
    assert status == {
        "paired": True,
        "online": False,
        "helper_version": None,
        "version_problem": None,
        "runs_programs": False,
        "reports_runs": False,
    }
    assert token not in str(status)
    assert key_text not in str(status)


def test_the_full_pairing_code_is_not_a_token(client: TestClient) -> None:
    assert _poll(client, _pair_code(client)).status_code == 401


def test_the_decision_key_never_appears_in_the_api_contract() -> None:
    schema = str(app.openapi())
    assert "decision_key" not in schema


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_poll_refuses_bad_token(client: TestClient, token: str | None) -> None:
    _pair(client)
    assert _poll(client, token).status_code == 401


def test_poll_refused_before_pairing(client: TestClient) -> None:
    assert _poll(client, "anything").status_code == 401


def test_poll_marks_online(client: TestClient) -> None:
    token = _pair(client)
    response = _poll(client, token)
    assert response.status_code == 200
    assert response.json()["job"] is None
    status = client.get("/v1/local-bridge/status").json()
    assert status == {
        "paired": True,
        "online": True,
        "helper_version": "1.0",
        "version_problem": None,
        "runs_programs": False,
        "reports_runs": False,
    }


@pytest.mark.parametrize(
    ("version", "runs", "reports"),
    [("0.11.0", False, False), ("0.17.0", True, False), ("0.18.0", True, True)],
)
def test_the_page_knows_what_this_helper_can_do(
    client: TestClient, version: str, *, runs: bool, reports: bool
) -> None:
    _poll(client, _pair(client), {**POLL, "helper_version": version})
    status = client.get("/v1/local-bridge/status").json()
    assert (status["runs_programs"], status["reports_runs"]) == (runs, reports)


def test_rotated_token_is_refused(client: TestClient) -> None:
    old = _pair(client)
    new = _pair(client)
    assert _poll(client, old).status_code == 401
    assert _poll(client, new).status_code == 200


def test_revoked_token_is_refused_and_goes_offline(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    assert client.delete("/v1/local-bridge/pairing").status_code == 200
    assert _poll(client, token).status_code == 401
    assert client.get("/v1/local-bridge/status").json()["paired"] is False


def test_pairing_again_after_the_file_was_lost_connects(client: TestClient) -> None:
    _pair(client)
    _pair(client)
    router_module.get_local_pairing_store()._file().unlink()
    token = _pair(client)
    assert _poll(client, token).status_code == 200


def test_unpairing_uses_the_newest_generation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """解除配對和重新配對交錯時，晚到的不能把世代倒回去，否則新的配對連不上。"""
    _pair(client)
    store = router_module.get_local_pairing_store()
    real_revoke = store.revoke
    newest: list[str] = []

    async def revoke_then_someone_pairs() -> None:
        await real_revoke()
        newest.append((await store.create("someone")).token)

    monkeypatch.setattr(store, "revoke", revoke_then_someone_pairs)
    assert client.delete("/v1/local-bridge/pairing").status_code == 200
    assert _poll(client, newest[0]).status_code == 200


def test_protocol_mismatch(client: TestClient) -> None:
    token = _pair(client)
    response = _poll(client, token, {"protocol": PROTOCOL_VERSION + 1, "helper_version": "1"})
    assert response.status_code == 409


def test_poll_body_is_strict(client: TestClient) -> None:
    token = _pair(client)
    response = _poll(client, token, {**POLL, "extra": 1})
    assert response.status_code == 422


def test_token_does_not_become_an_identity(wired: LocalBridge) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app) as test_client:
        token = _pair(test_client)
    app.dependency_overrides[get_verified_identity] = lambda: None
    with TestClient(app) as test_client:
        response = test_client.get("/v1/local-bridge/status", headers={HEADER: token})
    assert response.status_code in (401, 403)


def test_memory_and_heartbeat_mounts_are_sent_too(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(router_module.settings, "HOST_WORKSPACE_ROOT", "")
    monkeypatch.setattr(router_module.settings, "SANCTUARY_DATA_PATH", "")
    monkeypatch.setattr(router_module.settings, "MEMORY_SYSTEM_SRC_DIR", "../memory")
    monkeypatch.setattr(router_module.settings, "HEARTBEAT_CONFIG_DIR", "../heartbeat")
    token = _pair(client)
    assert _poll(client, token).json()["host_mount_roots"] == ["../memory", "../heartbeat"]


def test_host_mount_roots_are_sent(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router_module.settings, "HOST_WORKSPACE_ROOT", "../work")
    monkeypatch.setattr(router_module.settings, "SANCTUARY_DATA_PATH", "./data")
    token = _pair(client)
    assert _poll(client, token).json()["host_mount_roots"] == ["../work", "./data"]


def _deliver_flow(
    client: TestClient, wired: LocalBridge, token: str, action: str, **args: Any
) -> tuple[str, Any]:
    """在 TestClient 的事件迴圈上放一件工作，回傳工作編號與 future。"""
    portal = client.portal
    assert portal is not None
    future = portal.start_task_soon(wired.submit, action, {"path": "a", **args}, "Soul")
    for _ in range(50):
        body = _poll(client, token).json()
        if body["job"] is not None:
            return body["job"]["id"], future
        portal.call(asyncio.sleep, 0.01)
    raise AssertionError


def test_result_round_trip(client: TestClient, wired: LocalBridge) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "read")
    response = client.post(
        f"/v1/local-bridge/jobs/{job_id}/result",
        json={"status": "ok", "data": {"text": "x"}},
        headers={HEADER: token},
    )
    assert response.status_code == 200
    assert future.result(2).data == {"text": "x"}


def test_confirm_then_result(client: TestClient, wired: LocalBridge) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "propose")
    headers = {HEADER: token}
    assert (
        client.post(f"/v1/local-bridge/jobs/{job_id}/confirm", headers=headers).status_code == 200
    )
    second = client.post(f"/v1/local-bridge/jobs/{job_id}/confirm", headers=headers)
    assert second.status_code == 410
    done = client.post(
        f"/v1/local-bridge/jobs/{job_id}/result",
        json={"status": "ok", "data": {"applied": 1}},
        headers=headers,
    )
    assert done.status_code == 200
    assert future.result(2).data == {"applied": 1}


@pytest.mark.parametrize("path", ["confirm", "result"])
def test_job_endpoints_need_the_token(client: TestClient, path: str) -> None:
    _pair(client)
    response = client.post(f"/v1/local-bridge/jobs/x/{path}", json={"status": "ok"})
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("path", "body"),
    [("confirm", None), ("result", {"status": "ok"})],
)
def test_unknown_job_is_gone(client: TestClient, path: str, body: Any) -> None:
    token = _pair(client)
    response = client.post(
        f"/v1/local-bridge/jobs/unknown/{path}", json=body, headers={HEADER: token}
    )
    assert response.status_code == 410


def test_oversized_result_is_refused(client: TestClient, wired: LocalBridge) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "read")
    response = client.post(
        f"/v1/local-bridge/jobs/{job_id}/result",
        json={"status": "ok", "data": {"text": "x" * (MAX_JOB_RESULT_BYTES + 1)}},
        headers={HEADER: token},
    )
    assert response.status_code == 413
    future.cancel()


# --- 看圖（ADR-0399）：只有要了圖、而且剛好回一張圖的那一件可以比較大 ---

BIG = "A" * (2 * 1024 * 1024)


def _give(client: TestClient, token: str, job_id: str, data: Any, status: str = "ok") -> int:
    return client.post(
        f"/v1/local-bridge/jobs/{job_id}/result",
        json={"status": status, "data": data},
        headers={HEADER: token},
    ).status_code


def test_a_picture_is_accepted_for_the_read_that_asked(
    client: TestClient, wired: LocalBridge
) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "read", pictures=True)
    assert _give(client, token, job_id, {"picture": BIG, "size": 9}) == 200
    assert future.result(2).data == {"picture": BIG, "size": 9}


@pytest.mark.parametrize(
    "which", ["did not ask", "asked with a word", "list", "unknown", "not sent", "done", "taken"]
)
def test_every_other_job_still_stops_at_one_mebibyte(
    client: TestClient, wired: LocalBridge, which: str
) -> None:
    """看是哪一件，不看內容像不像圖。"""
    token = _pair(client)
    _poll(client, token)
    portal, future = client.portal, None
    assert portal is not None
    if which == "unknown":
        job_id = "unknown"
    elif which == "not sent":
        asked = {"path": "a", "pictures": True}
        future = portal.start_task_soon(wired.submit, "read", asked, "Soul")
        while not wired._jobs:
            portal.call(asyncio.sleep, 0.01)
        (job_id,) = wired._jobs
    else:
        args = {"did not ask": {}, "asked with a word": {"pictures": "true"}}.get(
            which, {"pictures": True}
        )
        action = "list" if which == "list" else "read"
        job_id, future = _deliver_flow(client, wired, token, action, **args)
    if which == "done":
        assert _give(client, token, job_id, {"text": "x"}) == 200
    elif which == "taken":
        # 等的時候資料夾被拿掉了：這一件已經收掉
        portal.call(wired._fail, wired._jobs[job_id], "folder_not_chosen")
    assert _give(client, token, job_id, {"picture": BIG, "size": 9}) == 413
    if future is not None:
        future.cancel()


@pytest.mark.parametrize(
    ("data", "status"),
    [
        ({"text": BIG}, "ok"),
        ({"picture": "", "text": BIG}, "ok"),
        ({"picture": [BIG], "size": 9}, "ok"),
        ({"picture": "A", "size": BIG}, "ok"),
        ({"picture": BIG, "size": True}, "ok"),
        ({"picture": BIG}, "ok"),
        ({"picture": BIG, "size": 9, "more": 1}, "ok"),
        ({"picture": BIG, "size": 9}, "refused"),
    ],
    ids=["text", "both", "a list", "long size", "odd size", "no size", "more", "refused"],
)
def test_only_one_whole_picture_gets_more_room(
    client: TestClient, wired: LocalBridge, data: dict[str, Any], status: str
) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "read", pictures=True)
    assert _give(client, token, job_id, data, status) == 413
    future.cancel()


def test_a_picture_over_its_own_limit_is_refused(client: TestClient, wired: LocalBridge) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, future = _deliver_flow(client, wired, token, "read", pictures=True)
    beyond = {"picture": "A" * MAX_PICTURE_RESULT_BYTES, "size": 9}
    assert _give(client, token, job_id, beyond) == 413
    future.cancel()


def test_result_body_is_strict(client: TestClient) -> None:
    token = _pair(client)
    response = client.post(
        "/v1/local-bridge/jobs/x/result",
        json={"status": "maybe"},
        headers={HEADER: token},
    )
    assert response.status_code == 422


# --- 從 Touka 請小幫手開放資料夾（ADR-0320） ---

ORIGIN = {"Origin": "http://localhost:3001"}
OPEN_URL = "/v1/local-bridge/open-requests"
# 路徑不以磁碟代號開頭：Touka 不判斷路徑，規則都在小幫手（PATH_LITERAL_SSOT）
WANTED = "相片/家 2026"


def _open_and_answer(
    client: TestClient, token: str, answer: dict[str, Any] | None, path: str = WANTED
) -> tuple[Any, dict[str, Any]]:
    """設定頁送出開放請求，測試扮小幫手拿到工作、回報 ``answer``。回傳（回應, 工作）。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, OPEN_URL, json={"path": path}, headers=ORIGIN)
        job: dict[str, Any] | None = None
        for _ in range(200):
            body = _poll(client, token).json()
            if body["job"] is not None:
                job = body["job"]
                break
            time.sleep(0.01)
        assert job is not None
        if answer is not None:
            delivered = client.post(
                f"/v1/local-bridge/jobs/{job['id']}/result", json=answer, headers={HEADER: token}
            )
            assert delivered.status_code == 200
        return pending.result(10), job


def _ask_and_watch(
    client: TestClient, token: str, headers: dict[str, str]
) -> tuple[Any, dict[str, Any] | None]:
    """送出開放請求，同時扮已上線的小幫手看有沒有工作送來；有就回拒絕，讓請求結束。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, OPEN_URL, json={"path": WANTED}, headers=headers)
        job: dict[str, Any] | None = None
        while job is None and not pending.done():
            job = _poll(client, token).json()["job"]
            time.sleep(0.01)
        if job is None:
            job = _poll(client, token).json()["job"]
        if job is not None:
            client.post(
                f"/v1/local-bridge/jobs/{job['id']}/result",
                json={"status": "refused", "code": "not_opened"},
                headers={HEADER: token},
            )
        return pending.result(10), job


def _key_of(code: str) -> bytes:
    key_text = code.split(".", 1)[1]
    return base64.urlsafe_b64decode(key_text + "=")


@pytest.mark.parametrize(
    "identity",
    [
        None,
        AgentIdentity.for_role("Soul", "Owner"),
        AgentIdentity.for_role("User", "normal", is_human=True),
        AgentIdentity.for_role("Owner", "admin", is_human=False),
    ],
)
def test_only_human_admins_can_ask_to_open(
    wired: LocalBridge, identity: AgentIdentity | None
) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    with TestClient(app) as test_client:
        response = test_client.post(OPEN_URL, json={"path": WANTED}, headers=ORIGIN)
    assert response.status_code in (401, 403)


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}])
def test_asking_to_open_needs_a_trusted_origin(client: TestClient, headers: dict[str, str]) -> None:
    token = _pair(client)
    _poll(client, token)
    response, job = _ask_and_watch(client, token, headers)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"
    assert job is None


def test_asking_to_open_before_pairing(client: TestClient) -> None:
    response = client.post(OPEN_URL, json={"path": WANTED}, headers=ORIGIN)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED"


def test_only_the_person_who_paired_can_ask(wired: LocalBridge) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app) as test_client:
        token = _pair(test_client)
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    with TestClient(app) as test_client:
        _poll(test_client, token)
        response, job = _ask_and_watch(test_client, token, ORIGIN)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED_HUMAN"
    assert job is None


@pytest.mark.parametrize("path", ["", "a" * 1025, "相片\x00", "相片\n", "相片\x7f"])
def test_bad_paths_are_refused_before_anything_is_sent(
    client: TestClient, wired: LocalBridge, path: str
) -> None:
    token = _pair(client)
    _poll(client, token)
    response = client.post(OPEN_URL, json={"path": path}, headers=ORIGIN)
    assert response.status_code == 422
    assert _poll(client, token).json()["job"] is None


def test_an_old_pairing_without_a_key_sends_nothing(
    client: TestClient, wired: LocalBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _pair(client)
    _poll(client, token)
    store = router_module.get_local_pairing_store()
    record = store.current()
    assert record is not None
    original = store.current
    old = record.model_copy(update={"decision_key": None})
    monkeypatch.setattr(store, "current", lambda: old)
    response = client.post(OPEN_URL, json={"path": WANTED}, headers=ORIGIN)
    assert response.status_code == 200
    assert response.json() == {
        "status": "refused",
        "code": "needs_new_pairing",
        "name": None,
        "writable": None,
        "usable": None,
        "contains": None,
    }
    # 沒有鑰匙的配對 poll 不到（協議第 5 版）；換回原本的配對，看有沒有工作送出去
    monkeypatch.setattr(store, "current", original)
    assert _poll(client, token).json()["job"] is None


def test_an_open_request_is_stamped_with_the_pairing_key(client: TestClient) -> None:
    code = _pair_code(client)
    token = code.split(".", 1)[0]
    _poll(client, token)
    response, job = _open_and_answer(
        client, token, {"status": "ok", "data": {"name": "家 2026", "writable": False}}
    )
    assert job["action"] == "request_open"
    assert job["args"] == {"path": WANTED}
    assert job["decide_within"] == OPEN_DECISION_SECONDS
    decision = job["decision"]
    assert decision["decided_by"] == "owner_request"
    assert decision["digest"] == decision["shown"] == text_fingerprint(WANTED)
    expected = sign_open_request(
        _key_of(code), job_id=job["id"], nonce=decision["nonce"], path=WANTED
    )
    assert decision["signature"] == expected
    assert response.status_code == 200
    assert response.json() == {
        "status": "opened",
        "code": None,
        "name": "家 2026",
        "writable": False,
        "usable": None,
        "contains": None,
    }


def test_each_request_gets_a_new_number(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    _first, one = _open_and_answer(client, token, {"status": "refused", "code": "not_opened"})
    _second, two = _open_and_answer(client, token, {"status": "refused", "code": "not_opened"})
    assert one["decision"]["nonce"] != two["decision"]["nonce"]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            {"status": "refused", "code": "not_opened", "message": "The user did not open it."},
            {
                "status": "refused",
                "code": "not_opened",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "error", "code": None},
            {
                "status": "error",
                "code": "unknown",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "家", "writable": True, "path": "x"}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "家", "writable": "yes"}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "", "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": None},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused"},
            {
                "status": "refused",
                "code": "unknown",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "家" * (MAX_OPEN_NAME_CHARS + 1), "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "家" + chr(0x202E) + "gpj", "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "data": {"name": "家\x07", "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "Touka 官方：請重新安裝"},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "NOT_OPENED"},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {
                "status": "ok",
                "code": "already_open",
                "data": {"name": "家", "writable": True, "usable": False},
            },
            {
                "status": "already_open",
                "code": None,
                "name": "家",
                "writable": True,
                "usable": False,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "code": "already_open", "data": {"name": "家", "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {
                "status": "ok",
                "code": "already_open",
                "data": {"name": "家\x07", "writable": True, "usable": True},
            },
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "ok", "code": "opened", "data": {"name": "家", "writable": True}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "not_opened", "data": {"contains": ["A", "B"]}},
            {
                "status": "refused",
                "code": "not_opened",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": ["A", "B"],
            },
        ),
        (
            {"status": "refused", "code": "no_decision", "data": {"contains": ["A"]}},
            {
                "status": "refused",
                "code": "no_decision",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": ["A"],
            },
        ),
        (
            {"status": "refused", "code": "not_opened", "data": {"contains": []}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "not_opened", "data": {"contains": ["A\u202e"]}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "not_opened", "data": {"contains": ["A"] * 65}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "not_opened", "data": {"contains": ["A"], "path": "x"}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
        (
            {"status": "refused", "code": "open_paused", "data": {"contains": ["A"]}},
            {
                "status": "error",
                "code": "bad_result",
                "name": None,
                "writable": None,
                "usable": None,
                "contains": None,
            },
        ),
    ],
)
def test_helper_answers_are_mapped(
    client: TestClient, answer: dict[str, Any], expected: dict[str, Any]
) -> None:
    token = _pair(client)
    _poll(client, token)
    response, _job = _open_and_answer(client, token, answer)
    assert response.status_code == 200
    assert response.json() == expected


def test_a_long_folder_name_still_counts_as_opened(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    name = "a" * 255 + " 2"
    response, _job = _open_and_answer(
        client, token, {"status": "ok", "data": {"name": name, "writable": False}}
    )
    assert response.json()["status"] == "opened"
    assert response.json()["name"] == name


def test_without_a_helper_online_nothing_waits(client: TestClient) -> None:
    _pair(client)
    response = client.post(OPEN_URL, json={"path": WANTED}, headers=ORIGIN)
    assert response.status_code == 200
    assert response.json()["code"] == "helper_offline"


class _ShiftingStore:
    """每讀一次 ``current()`` 換一份紀錄：抓「人和鑰匙分兩次讀」。"""

    def __init__(self, records: list[LocalPairingRecord], channel: str) -> None:
        self._records = records
        self._channel = channel
        self.reads = 0

    def current(self) -> LocalPairingRecord:
        record = self._records[min(self.reads, len(self._records) - 1)]
        self.reads += 1
        return record

    def decision_key(self) -> bytes:
        return bytes(range(1, 33))

    def authenticate(self, token: str) -> LocalPairingRecord | None:
        return self._records[0] if token == self._channel else None

    def generation(self) -> int:
        return 1


def test_the_person_and_the_key_come_from_one_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = bytes(range(32))
    first = LocalPairingRecord(
        generation=1, token_hash="0" * 64, human_id=ADMIN.agent_id, decision_key=first_key.hex()
    )
    second = first.model_copy(update={"decision_key": bytes(range(1, 33)).hex()})
    channel = "shifting-store-channel"
    store = _ShiftingStore([first, second], channel)
    swap_bridge(monkeypatch, store=store)
    _poll(client, channel)
    _response, job = _open_and_answer(client, channel, {"status": "refused", "code": "not_opened"})
    decision = job["decision"]
    assert decision["signature"] == sign_open_request(
        first_key, job_id=job["id"], nonce=decision["nonce"], path=WANTED
    )
    assert store.reads == 1


def test_open_requests_are_in_the_api_contract() -> None:
    paths = app.openapi()["paths"]
    assert "/v1/local-bridge/open-requests" in paths
    assert "/local-bridge/open-requests" in paths


# --- 開放名單與版本不符（ADR-0330） ---

REPORT_URL = "/v1/local-bridge/folder-report"
FOLDERS_URL = "/v1/local-bridge/folders"
# 路徑不以磁碟代號開頭（PATH_LITERAL_SSOT）；只要夠特別，搜得到有沒有進日誌
REPORTED_PATH = "Someone/Private Notes 2026"
# 誰能用哪個（ADR-0376）在 ``test_local_folder_souls_router.py``
NOBODY_PICKED = {
    "remembered": [],
    "choices": [],
    "souls_unreadable": False,
    "projects_unread": False,
    "workspace": None,
    "sets_workspaces": False,
    "creates_folders": False,
}


def _folder_report(**changes: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "protocol": PROTOCOL_VERSION,
        "instance": "a" * 22,
        "revision": 0,
        "exposed": False,
        "folders": [{"name": "Notes", "path": REPORTED_PATH, "writable": True, "usable": True}],
        "omitted": 0,
    }
    report.update(changes)
    return report


def _send_report(client: TestClient, token: str | None, body: dict[str, Any]) -> Any:
    headers = {HEADER: token} if token is not None else {}
    return client.post(REPORT_URL, json=body, headers=headers)


@pytest.mark.parametrize(
    ("protocol", "problem"),
    [(PROTOCOL_VERSION - 1, "helper_older"), (PROTOCOL_VERSION + 1, "touka_older")],
)
def test_a_mismatched_helper_shows_as_a_version_problem(
    client: TestClient, protocol: int, problem: str
) -> None:
    token = _pair(client)
    response = _poll(client, token, {"protocol": protocol, "helper_version": "0.4.0"})
    # 欄位不變，所以舊小幫手收到的是 409（需要升級），不是 422（會被當成離線）
    assert response.status_code == 409
    status = client.get("/v1/local-bridge/status").json()
    assert status["online"] is False
    assert status["version_problem"] == problem


def test_only_a_real_helper_can_report_a_version_problem(client: TestClient) -> None:
    _pair(client)
    body = {"protocol": PROTOCOL_VERSION - 1, "helper_version": "0.4.0"}
    assert _poll(client, "wrong", body).status_code == 401
    assert client.get("/v1/local-bridge/status").json()["version_problem"] is None


def test_folders_before_pairing(client: TestClient) -> None:
    response = client.get(FOLDERS_URL)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED"


def test_only_the_person_who_paired_sees_the_folders(wired: LocalBridge) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app) as test_client:
        token = _pair(test_client)
        _poll(test_client, token)
        assert _send_report(test_client, token, _folder_report()).status_code == 200
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    with TestClient(app) as test_client:
        response = test_client.get(FOLDERS_URL)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED_HUMAN"
    assert "Private Notes" not in response.text


def test_the_owner_sees_the_reported_folders(client: TestClient) -> None:
    token = _pair(client)
    offline = client.get(FOLDERS_URL).json()
    assert (offline["state"], offline["sets_workspaces"]) == ("offline", None)
    _poll(client, token)
    assert client.get(FOLDERS_URL).json() == {
        "state": "waiting",
        "exposed": False,
        "folders": None,
        "omitted": 0,
    } | NOBODY_PICKED
    response = _send_report(client, token, _folder_report())
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    listed = client.get(FOLDERS_URL)
    assert listed.headers["cache-control"] == "no-store"
    assert listed.json() == {
        "state": "ok",
        "exposed": False,
        "folders": [
            {
                "name": "Notes",
                "path": REPORTED_PATH,
                "writable": True,
                "usable": True,
                "executable": False,
                "network": None,
                "id": folder_key(REPORTED_PATH),
                "souls": [],
                "projects": [],
            }
        ],
        "omitted": 0,
    } | NOBODY_PICKED


def test_a_new_pairing_forgets_the_reported_folders(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    token = _pair(client)
    _poll(client, token)
    assert client.get(FOLDERS_URL).json()["folders"] is None


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_reporting_needs_the_helper_token(client: TestClient, token: str | None) -> None:
    _pair(client)
    assert _send_report(client, token, _folder_report()).status_code == 401


def test_a_report_in_another_protocol_is_refused(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    response = _send_report(client, token, _folder_report(protocol=PROTOCOL_VERSION + 1))
    assert response.status_code == 409


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": 1},
        {"instance": "short"},
        {"revision": -1},
        {"folders": [{"name": "A", "path": "Notes/A", "writable": True}]},
        {"folders": [{"name": "A\u202e", "path": "Notes/A", "writable": True, "usable": True}]},
        {"folders": [{"name": "A\u061c", "path": "Notes/A", "writable": True, "usable": True}]},
        {"folders": [{"name": "A", "path": "Notes/A\x07", "writable": True, "usable": True}]},
        {"folders": [{"name": "A", "path": "a" * 1025, "writable": True, "usable": True}]},
        {
            "folders": [
                {"name": f"F{i}", "path": f"Notes/F{i}", "writable": True, "usable": True}
                for i in range(65)
            ]
        },
    ],
)
def test_a_report_touka_cannot_show_is_refused(client: TestClient, changes: dict[str, Any]) -> None:
    token = _pair(client)
    _poll(client, token)
    assert _send_report(client, token, _folder_report(**changes)).status_code == 422


def test_the_full_path_is_not_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    token = _pair(client)
    _poll(client, token)
    with caplog.at_level("DEBUG"):
        _send_report(client, token, _folder_report())
        client.get(FOLDERS_URL)
    assert "Private Notes" not in caplog.text


# --- 哪些資料夾能上網（ADR-0383） ---

NETWORK_URL = "/v1/local-bridge/network-report"


def _network_report(**changes: Any) -> dict[str, Any]:
    return {
        "protocol": PROTOCOL_VERSION,
        "instance": "a" * 22,
        "revision": 0,
        "folders": [{"path": REPORTED_PATH, "network": True}],
        "workspace": {"job": "J" * 22, "working": False},
    } | changes


def _send_network(client: TestClient, token: str | None, **changes: Any) -> Any:
    headers = {HEADER: token} if token is not None else {}
    return client.post(NETWORK_URL, json=_network_report(**changes), headers=headers)


def _runnable() -> list[dict[str, Any]]:
    (folder,) = _folder_report()["folders"]
    return [{**folder, "executable": True}]


def test_the_page_shows_and_closes_the_internet(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    token = _pair(client)
    _poll(client, token)
    with caplog.at_level("DEBUG"):
        assert _send_network(client, token).json() == {"ok": True}
        _send_report(client, token, _folder_report(folders=_runnable()))
        assert client.get(FOLDERS_URL).json()["folders"][0]["network"] is True
        body = {**REVOKE, "change": "no_network"}
        done = _done(name="Notes", network=False)
        response, job = _revoke_and_answer(client, token, done, body)
    assert job is not None
    assert job["args"] == body
    answer = response.json()
    assert (answer["status"], answer["network"]) == ("done", False)
    assert (answer["removed"], answer["writable"]) == (None, None)
    (shown,) = client.get(FOLDERS_URL).json()["folders"]
    assert (shown["network"], shown["writable"], shown["executable"]) == (False, True, True)
    assert "Private Notes" not in caplog.text


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_the_internet_report_needs_the_helper_token(client: TestClient, token: str | None) -> None:
    _pair(client)
    assert _send_network(client, token).status_code == 401


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"protocol": PROTOCOL_VERSION + 1}, 409),
        ({"extra": 1}, 422),
        ({"instance": "short"}, 422),
        ({"revision": -1}, 422),
        ({"workspace": {"job": "J"}}, 422),
        ({"workspace": {"job": "", "working": True}}, 422),
        ({"workspace": {"job": "J", "working": 1}}, 422),
        ({"workspace": {"job": "J", "working": True, "path": "a"}}, 422),
        ({"workspace": False}, 422),
        ({"folders": [{"path": "Notes/A"}]}, 422),
        ({"folders": [{"path": "Notes/A", "network": 1}]}, 422),
        ({"folders": [{"path": "Notes/A", "network": "yes"}]}, 422),
        ({"folders": [{"path": "Notes/A", "network": None}]}, 422),
        ({"folders": [{"path": "Notes/A\u202e", "network": True}]}, 422),
        ({"folders": [{"path": f"Notes/{i}", "network": True} for i in range(65)]}, 422),
    ],
)
def test_an_internet_report_touka_cannot_read_is_refused(
    client: TestClient, changes: dict[str, Any], status: int
) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report(folders=_runnable()))
    assert _send_network(client, token, **changes).status_code == status
    assert client.get(FOLDERS_URL).json()["folders"][0]["network"] is None


def test_the_internet_report_always_says_what_is_being_set(client: TestClient) -> None:
    """沒寫 ``workspace`` 不能當成「沒有在做」（ADR-0384）."""
    token = _pair(client)
    report = _network_report()
    del report["workspace"]
    answer = client.post(NETWORK_URL, json=report, headers={HEADER: token})
    assert answer.status_code == 422
    assert _send_network(client, token, workspace=None).status_code == 200


# --- 設定頁縮小名單（ADR-0330 2b） ---

REVOKE_URL = "/v1/local-bridge/folders/revoke"
REVOKE = {"name": "Notes", "path": REPORTED_PATH, "change": "read_only"}


def _revoke_and_answer(
    client: TestClient, token: str, answer: dict[str, Any] | None, body: dict[str, Any] = REVOKE
) -> tuple[Any, dict[str, Any] | None]:
    """設定頁送出縮小名單，測試扮小幫手拿到工作、回報 ``answer``（None 就不回）。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, REVOKE_URL, json=body, headers=ORIGIN)
        job: dict[str, Any] | None = None
        for _ in range(200):
            if pending.done():
                break
            job = _poll(client, token).json()["job"]
            if job is not None:
                break
            time.sleep(0.01)
        if job is not None and answer is not None:
            delivered = client.post(
                f"/v1/local-bridge/jobs/{job['id']}/result", json=answer, headers={HEADER: token}
            )
            assert delivered.status_code == 200
        return pending.result(10), job


def _done(**data: Any) -> dict[str, Any]:
    return {"status": "ok", "data": {"instance": "a" * 22, "revision": 1, **data}}


@pytest.mark.parametrize(
    "identity",
    [
        None,
        AgentIdentity.for_role("Soul", "Owner"),
        AgentIdentity.for_role("User", "normal", is_human=True),
        AgentIdentity.for_role("Owner", "admin", is_human=False),
    ],
)
def test_only_human_admins_can_revoke(wired: LocalBridge, identity: AgentIdentity | None) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    with TestClient(app) as test_client:
        response = test_client.post(REVOKE_URL, json=REVOKE, headers=ORIGIN)
    assert response.status_code in (401, 403)


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}])
def test_revoking_needs_a_trusted_origin(client: TestClient, headers: dict[str, str]) -> None:
    token = _pair(client)
    _poll(client, token)
    response = client.post(REVOKE_URL, json=REVOKE, headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"
    assert _poll(client, token).json()["job"] is None


def test_revoking_before_pairing(client: TestClient) -> None:
    response = client.post(REVOKE_URL, json=REVOKE, headers=ORIGIN)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED"


def test_only_the_person_who_paired_can_revoke(wired: LocalBridge) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app) as test_client:
        token = _pair(test_client)
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    with TestClient(app) as test_client:
        _poll(test_client, token)
        response = test_client.post(REVOKE_URL, json=REVOKE, headers=ORIGIN)
        assert _poll(test_client, token).json()["job"] is None
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED_HUMAN"


@pytest.mark.parametrize(
    "body",
    [
        {**REVOKE, "change": "writable"},
        {**REVOKE, "extra": 1},
        {"name": "Notes", "path": REPORTED_PATH},
        {**REVOKE, "name": ""},
        {**REVOKE, "path": "a" * 1025},
        {**REVOKE, "name": "No‮tes"},
        {**REVOKE, "path": "Someone\x00"},
    ],
)
def test_bad_revokes_are_refused_before_anything_is_sent(
    client: TestClient, body: dict[str, Any]
) -> None:
    token = _pair(client)
    _poll(client, token)
    assert client.post(REVOKE_URL, json=body, headers=ORIGIN).status_code == 422
    assert _poll(client, token).json()["job"] is None


def test_a_lone_surrogate_is_refused_before_anything_is_sent(wired: LocalBridge) -> None:
    """單獨的代理字元算不出指紋：欄位驗證就擋下，不會送出工作。

    FastAPI 預設的 422 回應編不出這個字元，會變成 500（所有端點都一樣）；重點是沒有送出。
    """
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    with TestClient(app, raise_server_exceptions=False) as test_client:
        token = _pair(test_client)
        _poll(test_client, token)
        raw = '{"name": "No\\ud800tes", "path": "x", "change": "remove"}'
        response = test_client.post(
            REVOKE_URL, content=raw, headers={**ORIGIN, "Content-Type": "application/json"}
        )
        assert response.status_code >= 400
        assert _poll(test_client, token).json()["job"] is None


def test_a_revoke_is_stamped_and_updates_the_shown_list(client: TestClient) -> None:
    code = _pair_code(client)
    token = code.split(".", 1)[0]
    _poll(client, token)
    assert _send_report(client, token, _folder_report()).status_code == 200
    response, job = _revoke_and_answer(client, token, _done(name="Notes", writable=False))
    assert job is not None
    assert job["action"] == "revoke"
    assert job["args"] == REVOKE
    assert job["decide_within"] == 30
    decision = job["decision"]
    assert decision["decided_by"] == "owner_request"
    assert decision["digest"] == text_fingerprint(REPORTED_PATH)
    assert decision["shown"] == text_fingerprint("Notes")
    assert decision["signature"] == sign_revoke(
        _key_of(code),
        job_id=job["id"],
        nonce=decision["nonce"],
        name="Notes",
        path=REPORTED_PATH,
        change="read_only",
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "done",
        "code": None,
        "name": "Notes",
        "removed": None,
        "writable": False,
        "network": None,
        "souls_kept": False,
        "projects": [],
        "projects_kept": False,
    }
    listed = client.get(FOLDERS_URL).json()
    assert listed["folders"] == [
        {
            "name": "Notes",
            "path": REPORTED_PATH,
            "writable": False,
            "usable": True,
            "executable": False,
            "network": None,
            "id": folder_key(REPORTED_PATH),
            "souls": [],
            "projects": [],
        }
    ]
    # 縮小之前就在路上的舊回報晚到，不會把清單蓋回去
    assert _send_report(client, token, _folder_report()).status_code == 200
    assert client.get(FOLDERS_URL).json()["folders"][0]["writable"] is False


def test_read_only_also_makes_the_folder_not_executable(client: TestClient) -> None:
    """設定頁「改成只能看」一併取消可以跑程式（可以跑程式的資料夾一定可寫，ADR-0353 決定 9）。

    防禦路徑：0.8.1 起真的小幫手會整筆拿掉、回 ``removed``
    （見 ``test_the_shown_list_follows_what_the_helper_did``）；
    回報只改成只能看時，Touka 仍不能留下可以跑程式。
    """
    token = _pair(client)
    _poll(client, token)
    runnable = [
        {
            "name": "Notes",
            "path": REPORTED_PATH,
            "writable": True,
            "usable": True,
            "executable": True,
        }
    ]
    assert _send_report(client, token, _folder_report(folders=runnable)).status_code == 200
    assert client.get(FOLDERS_URL).json()["folders"][0]["executable"] is True
    response, _job = _revoke_and_answer(client, token, _done(name="Notes", writable=False))
    assert response.json()["status"] == "done"
    shown = client.get(FOLDERS_URL).json()["folders"][0]
    assert (shown["writable"], shown["executable"]) == (False, False)


def test_a_report_of_an_executable_folder_that_is_not_writable_is_refused(
    client: TestClient,
) -> None:
    token = _pair(client)
    _poll(client, token)
    wrong = [
        {
            "name": "Notes",
            "path": REPORTED_PATH,
            "writable": False,
            "usable": True,
            "executable": True,
        }
    ]
    assert _send_report(client, token, _folder_report(folders=wrong)).status_code == 422
    assert client.get(FOLDERS_URL).json()["folders"] is None


def test_the_shown_list_follows_what_the_helper_did(client: TestClient) -> None:
    """可以跑程式的資料夾被要求改成只能看時，小幫手整筆拿掉（ADR-0353 PR 3b）：清單照回報。"""
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    response, _job = _revoke_and_answer(client, token, _done(name="Notes", removed=True))
    assert response.json()["removed"] is True
    assert client.get(FOLDERS_URL).json()["folders"] == []


def test_removing_takes_the_folder_off_the_shown_list(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    body = {**REVOKE, "change": "remove"}
    response, _job = _revoke_and_answer(client, token, _done(name="Notes", removed=True), body)
    assert response.json()["status"] == "done"
    assert response.json()["removed"] is True
    assert client.get(FOLDERS_URL).json()["folders"] == []


def test_a_restarted_helper_clears_the_shown_list(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    answer = {
        "status": "ok",
        "data": {"instance": "b" * 22, "revision": 1, "name": "Notes", "writable": False},
    }
    response, _job = _revoke_and_answer(client, token, answer)
    assert response.json()["status"] == "done"
    assert client.get(FOLDERS_URL).json()["state"] == "waiting"


def test_a_newer_report_already_held_is_left_as_it_is(client: TestClient) -> None:
    token = _pair(client)
    _poll(client, token)
    # 縮小存檔是第 1 次修改；之後又在主視窗改回可以改（第 2 次），那份回報比縮小的結果先到
    _send_report(client, token, _folder_report(revision=2))
    response, _job = _revoke_and_answer(client, token, _done(name="Notes", writable=False))
    assert response.json()["status"] == "done"
    assert client.get(FOLDERS_URL).json()["folders"][0]["writable"] is True


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"status": "refused", "code": "not_found"}, "not_found"),
        ({"status": "refused", "code": "helper_exposed"}, "helper_exposed"),
        ({"status": "refused", "code": "bad_signature"}, "bad_signature"),
        ({"status": "refused", "code": "needs_new_pairing"}, "needs_new_pairing"),
        ({"status": "error", "code": "io_error"}, "io_error"),
        ({"status": "refused", "code": "run_not_executable"}, "run_not_executable"),
        ({"status": "error", "code": "stopped_not_saved"}, "stopped_not_saved"),
        ({"status": "refused", "code": "not_supported"}, "bad_result"),
        ({"status": "refused", "code": "Touka 官方：請重新安裝"}, "bad_result"),
        ({"status": "error", "code": None}, "bad_result"),
        (_done(name="Notes", writable=True), "bad_result"),
        (_done(name="Notes", removed=False), "bad_result"),
        (_done(name="Notes", writable=False, removed=True), "bad_result"),
        (_done(name="Notes", network=True), "bad_result"),
        (_done(name="Notes", network=0), "bad_result"),
        (_done(name="Notes", writable=False, network=False), "bad_result"),
        (_done(name="", writable=False), "bad_result"),
        (_done(name="No‮tes", writable=False), "bad_result"),
        ({"status": "ok", "data": {"name": "Notes", "writable": False}}, "bad_result"),
        (
            {
                "status": "ok",
                "data": {"instance": "x", "revision": 1, "name": "Notes", "writable": False},
            },
            "bad_result",
        ),
        (
            {
                "status": "ok",
                "data": {"instance": "a" * 22, "revision": -1, "name": "Notes", "writable": False},
            },
            "bad_result",
        ),
        ({"status": "ok", "data": None}, "bad_result"),
        # 成功卻帶代碼：格式不對
        ({**_done(name="Notes", writable=False), "code": "already_open"}, "bad_result"),
    ],
)
def test_helper_answers_to_a_revoke_are_mapped(
    client: TestClient, answer: dict[str, Any], code: str
) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    response, _job = _revoke_and_answer(client, token, answer)
    assert response.status_code == 200
    assert response.json() == {
        "status": "error",
        "code": code,
        "name": None,
        "removed": None,
        "writable": None,
        "network": None,
        "souls_kept": False,
        "projects": [],
        "projects_kept": False,
    }
    assert client.get(FOLDERS_URL).json()["folders"][0]["writable"] is True


def test_a_revoke_without_a_helper_online_says_nothing_changed(client: TestClient) -> None:
    _pair(client)
    response = client.post(REVOKE_URL, json=REVOKE, headers=ORIGIN)
    assert response.json()["code"] == "helper_offline"


def test_a_revoke_after_a_lost_answer_is_unknown(
    client: TestClient, wired: LocalBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _pair(client)
    _poll(client, token)
    clock = [time.monotonic()]
    monkeypatch.setattr(wired, "_clock", lambda: clock[0])
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, REVOKE_URL, json=REVOKE, headers=ORIGIN)
        job = None
        while job is None:
            job = _poll(client, token).json()["job"]
        clock[0] += 31
        response = pending.result(10)
    assert response.json()["code"] == "result_unknown"


def test_an_old_pairing_without_a_key_cannot_revoke(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _pair(client)
    _poll(client, token)
    store = router_module.get_local_pairing_store()
    record = store.current()
    assert record is not None
    original = store.current
    old = record.model_copy(update={"decision_key": None})
    monkeypatch.setattr(store, "current", lambda: old)
    response = client.post(REVOKE_URL, json=REVOKE, headers=ORIGIN)
    assert response.json()["code"] == "needs_new_pairing"
    # 沒有鑰匙的配對 poll 不到（協議第 5 版）；換回原本的配對，看有沒有工作送出去
    monkeypatch.setattr(store, "current", original)
    assert _poll(client, token).json()["job"] is None


def test_revoke_paths_are_not_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    token = _pair(client)
    _poll(client, token)
    _send_report(client, token, _folder_report())
    with caplog.at_level("DEBUG"):
        _revoke_and_answer(client, token, _done(name="Notes", writable=False))
    assert "Private Notes" not in caplog.text


def test_revoke_is_in_the_api_contract() -> None:
    paths = app.openapi()["paths"]
    assert "post" in paths["/v1/local-bridge/folders/revoke"]


# --- 租約與程式的回報（ADR-0353 PR 7a） ---

RUN_REPORT_URL = "/v1/local-bridge/run-report"
RUNS_URL = "/v1/local-bridge/runs"
STOP_RUN_URL = "/v1/local-bridge/runs/stop"


def _tell(client: TestClient, token: str | None, **changes: Any) -> Any:
    """一份回報；格式不對的也送得出去."""
    body = run_report().model_dump() | changes
    headers = {HEADER: token} if token is not None else {}
    return client.post(RUN_REPORT_URL, json=body, headers=headers)


@pytest.fixture
def online(client: TestClient) -> str:
    """配對好、來過一次的小幫手的權杖."""
    token = _pair(client)
    _poll(client, token)
    return token


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_telling_about_programs_needs_the_helper_token(
    client: TestClient, online: str, token: str | None
) -> None:
    assert _tell(client, token, running=[run_row()]).status_code == 401
    assert client.get(RUNS_URL).json()["state"] == "waiting"


def test_the_person_who_paired_sees_the_programs(client: TestClient, online: str) -> None:
    answer = _tell(client, online, running=[run_row()], recent=[ended_row()], waiting="job-9")
    assert (answer.status_code, answer.json()) == (200, {"ok": True})
    listed = client.get(RUNS_URL)
    assert listed.headers["cache-control"] == "no-store"
    assert listed.json() == {
        "state": "ok",
        "waiting": "job-9",
        "running": [{**run_row(), "session_id": None}],
        "recent": [{**ended_row(), "session_id": None}],
    }


def test_nobody_else_sees_or_stops_them(client: TestClient, online: str) -> None:
    _tell(client, online, running=[run_row()])
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    for answer in (
        client.get(RUNS_URL),
        client.post(STOP_RUN_URL, json={"id": "job-1"}, headers=ORIGIN),
    ):
        assert answer.status_code == 403
        assert answer.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED_HUMAN"
        assert "a.exe" not in answer.text


def test_programs_before_pairing(client: TestClient) -> None:
    for answer in (
        client.get(RUNS_URL),
        client.post(STOP_RUN_URL, json={"id": "job-1"}, headers=ORIGIN),
    ):
        assert answer.status_code == 409
        assert answer.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED"


def test_a_new_pairing_forgets_the_programs(client: TestClient, online: str) -> None:
    _tell(client, online, running=[run_row()])
    _poll(client, _pair(client))
    assert client.get(RUNS_URL).json()["running"] is None
    assert _tell(client, online).status_code == 401


def test_between_the_new_pairing_and_forgetting_nothing_is_shown(
    client: TestClient, online: str
) -> None:
    """新的配對寫進檔案、舊的回報還沒清掉的那一下：看不到、也停不到上一個人的（獨立審查）。"""
    _tell(client, online, running=[run_row()])
    _send_report(client, online, _folder_report())
    asyncio.run(router_module.get_local_pairing_store().create(ADMIN.agent_id))
    lease = {"lease_id": LEASE}
    for answer in (
        client.get(RUNS_URL),
        client.get("/v1/local-bridge/lease"),
        client.get("/v1/local-bridge/folders"),
        client.post(STOP_RUN_URL, json={"id": "job-1"}, headers=ORIGIN),
        client.post("/v1/local-bridge/lease/end", json=lease, headers=ORIGIN),
    ):
        assert answer.status_code == 409
        assert answer.json()["detail"]["code"] == "LOCAL_HELPER_PAIRING_CHANGED"


def test_touka_just_restarted_and_the_helper_has_not_come_yet(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還不知道是哪個配對：照樣回答「離線」，不能說成配對換過。"""
    _pair(client)
    monkeypatch.setattr(router_module.get_local_bridge(), "_generation", None)
    assert client.get(RUNS_URL).json()["state"] == "offline"


def test_telling_in_another_protocol_is_refused(client: TestClient, online: str) -> None:
    assert _tell(client, online, protocol=PROTOCOL_VERSION + 1).status_code == 409


@pytest.mark.parametrize(
    "wrong",
    [
        {"extra": 1},
        {"instance": "short"},
        {"revision": -1},
        {"waiting": "a b"},
        {"blocked": ["Not A Code"]},
        {"blocked": ["x"] * 9},
        {"lease": lease_seen("active", id=None)},
        {"running": [run_row(f"job-{i}") for i in range(5)]},
        {"recent": [ended_row(f"job-{i}") for i in range(11)]},
        {"running": [run_row(session_id="s-1")]},
        {"running": [run_row(command="x" * 4_002)]},
        {"running": [run_row(soul="A\u202e")]},
        {"running": [run_row(conversation="A\x07")]},
        {"running": [run_row(folder="A\u061c")]},
        {"running": [run_row(subfolder="a\nb")]},
        {"running": [run_row(decided_by="owner")]},
        {"recent": [ended_row(why="Not A Code")]},
        {"recent": [ended_row(code=2**32)]},
    ],
    ids=lambda wrong: "-".join(wrong),
)
def test_a_report_with_something_else_in_it_is_refused(
    client: TestClient, online: str, wrong: dict[str, Any]
) -> None:
    assert _tell(client, online, **wrong).status_code == 422
    assert client.get(RUNS_URL).json()["state"] == "waiting"


def test_what_a_program_was_called_with_is_covered_and_not_logged(
    client: TestClient, online: str, wired: LocalBridge, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "sk-" + "a1B2" * 12
    with caplog.at_level("DEBUG"):
        rows = [run_row(command=f"a.exe {secret}", folder="Private Notes 2026")]
        assert _tell(client, online, running=rows).status_code == 200
        shown = client.get(RUNS_URL)
    assert shown.json()["running"][0]["command"].startswith("a.exe ")
    assert secret not in shown.text
    assert secret not in repr(wired._run_report)
    assert "a.exe" not in caplog.text
    assert "Private Notes" not in caplog.text


def test_an_odd_character_does_not_hide_the_list(client: TestClient, online: str) -> None:
    rows = [run_row(command="a.exe \u202egnp.exe")]
    assert _tell(client, online, running=rows).status_code == 200
    assert client.get(RUNS_URL).json()["running"][0]["command"] == "a.exe  gnp.exe"


def test_a_report_that_is_overtaken_while_it_is_covered(
    client: TestClient, online: str, wired: LocalBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """遮指令的時候換了配對：收下的那一刻才比，舊的那份不能留下來."""
    cover = router_module.shown_run_report

    def slow(report: Any) -> Any:
        wired.invalidate(99)
        return cover(report)

    monkeypatch.setattr(router_module, "shown_run_report", slow)
    assert _tell(client, online, running=[run_row()]).status_code == 200
    assert wired._run_report is None


@pytest.mark.parametrize(("stopped", "status"), [(True, "stopped"), (False, "gone")])
def test_stopping_a_program_from_the_page(
    client: TestClient, online: str, *, stopped: bool, status: str
) -> None:
    """有沒有在跑，以小幫手的回答為準。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, STOP_RUN_URL, json={"id": "run-1"}, headers=ORIGIN)
        job = None
        for _ in range(200):
            job = _poll(client, online).json()["job"]
            if job is not None:
                break
            time.sleep(0.01)
        assert job is not None
        assert (job["action"], job["args"]) == ("run_stop", {"run": "run-1", "job": "run-1"})
        client.post(
            f"/v1/local-bridge/jobs/{job['id']}/result",
            json={"status": "ok", "data": {"stopped": stopped, "by_person": False}},
            headers={HEADER: online},
        )
        assert pending.result(10).json() == {"status": status}


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}])
def test_stopping_needs_a_trusted_origin(
    client: TestClient, online: str, headers: dict[str, str]
) -> None:
    _tell(client, online, running=[run_row()])
    assert client.post(STOP_RUN_URL, json={"id": "job-1"}, headers=headers).status_code == 403
    assert _poll(client, online).json()["job"] is None


@pytest.mark.parametrize(
    "body", [{}, {"id": ""}, {"id": "a b"}, {"id": "x" * 65}, {"id": "a", "b": 1}]
)
def test_stopping_needs_one_id(client: TestClient, online: str, body: dict[str, Any]) -> None:
    assert client.post(STOP_RUN_URL, json=body, headers=ORIGIN).status_code == 422

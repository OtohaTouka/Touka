"""設定頁送一整份工作區設定給小幫手（ADR-0383）：誰能送、送什麼、蓋什麼章、怎麼回.

測試扮已經上線的小幫手；不開任何視窗、不碰任何資料夾。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalHelperStatus
from src.routers import local_bridge as router_module
from src.services.identity_router import get_verified_identity
from src.services.local_bridge import WORKSPACE_DECISION_SECONDS
from src.utils.local_bridge_signing import args_digest, sign_workspace
from src.utils.step_up_routes import ROUTE_LEVELS

from tests.integration.test_local_bridge_router import (
    ADMIN,
    HEADER,
    ORIGIN,
    POLL,
    _key_of,
    _pair,
    _pair_code,
)
from tests.integration.test_local_bridge_router import client as client
from tests.integration.test_local_bridge_router import wired as wired

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.services.local_bridge import LocalBridge

URL = "/v1/local-bridge/workspaces"
NEW, OLD = "0.19.0", "0.18.0"
# 路徑不以磁碟代號開頭：Touka 不判斷路徑，規則都在小幫手（PATH_LITERAL_SSOT）
PLACE = "相片/家 2026"
SETTINGS = {
    "path": PLACE, "writable": True, "executable": True, "network": False, "python": True,
}  # fmt: skip
ACCEPTED = {"status": "ok", "code": "accepted"}


def _poll(client: TestClient, token: str, version: str = NEW) -> dict[str, Any] | None:
    body = {**POLL, "helper_version": version}
    reply = client.post("/v1/local-bridge/poll", json=body, headers={HEADER: token})
    assert reply.status_code == 200
    return reply.json()["job"]


def _send(
    client: TestClient,
    token: str,
    answer: Mapping[str, Any] = ACCEPTED,
    *,
    body: Mapping[str, Any] = SETTINGS,
    headers: Mapping[str, str] = ORIGIN,
    version: str = NEW,
) -> tuple[Any, dict[str, Any] | None]:
    """設定頁送出，測試扮小幫手拿工作、回 ``answer``。回（回應, 工作）；沒有送來就是 ``None``。"""
    _poll(client, token, version)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, URL, json=dict(body), headers=dict(headers))
        job: dict[str, Any] | None = None
        while job is None and not pending.done():
            job = _poll(client, token, version)
            time.sleep(0.01)
        job = job or _poll(client, token, version)
        if job is not None:
            done = f"/v1/local-bridge/jobs/{job['id']}/result"
            assert client.post(done, json=answer, headers={HEADER: token}).status_code == 200
        return pending.result(10), job


@pytest.mark.parametrize(
    "identity",
    [
        None,
        AgentIdentity.for_role("Soul", "Owner"),
        AgentIdentity.for_role("User", "normal", is_human=True),
        AgentIdentity.for_role("Owner", "admin", is_human=False),
    ],
)
def test_only_human_admins_can_send_settings(
    wired: LocalBridge, identity: AgentIdentity | None
) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    with TestClient(app) as test_client:
        assert test_client.post(URL, json=SETTINGS, headers=ORIGIN).status_code in (401, 403)


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}])
def test_settings_need_a_trusted_origin(client: TestClient, headers: dict[str, str]) -> None:
    response, job = _send(client, _pair(client), headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"
    assert job is None


def test_sending_settings_before_pairing(client: TestClient) -> None:
    response = client.post(URL, json=SETTINGS, headers=ORIGIN)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED"


def test_only_the_person_who_paired_can_send(client: TestClient) -> None:
    token = _pair(client)
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    response, job = _send(client, token)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "LOCAL_HELPER_NOT_PAIRED_HUMAN"
    assert job is None


@pytest.mark.parametrize(
    "wrong",
    [
        {"path": ""},
        {"path": "a" * 1025},
        {"path": "相片\n"},
        {"writable": "yes"},
        {"network": 1},
        {"python": None},
        {"extra": True},
        {"souls": []},  # W3 還沒有這一格，不能默默丟掉
        {"writable": False},  # 可以跑程式一定要能寫
        {"executable": False},  # 要放 Python，卻不能跑程式
        {"executable": False, "python": False, "network": True},
    ],
    ids=repr,
)
def test_settings_that_make_no_sense_are_never_sent(
    client: TestClient, wrong: dict[str, Any]
) -> None:
    response, job = _send(client, _pair(client), body={**SETTINGS, **wrong})
    assert response.status_code == 422
    assert job is None


@pytest.mark.parametrize("field", sorted(SETTINGS))
def test_every_setting_has_to_be_said(client: TestClient, field: str) -> None:
    """少一格不能當成「否」：畫面寫錯時，要看得出來."""
    body = {name: value for name, value in SETTINGS.items() if name != field}
    response, job = _send(client, _pair(client), body=body)
    assert response.status_code == 422
    assert job is None


def test_the_whole_setting_is_stamped(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    code = _pair_code(client)
    with caplog.at_level("DEBUG"):
        response, job = _send(client, code.split(".", 1)[0])
    assert job is not None
    assert (job["action"], job["requester"]) == ("request_workspace", ADMIN.agent_id)
    assert job["args"] == {**SETTINGS, "souls": []}
    assert job["decide_within"] == WORKSPACE_DECISION_SECONDS
    decision, digest = job["decision"], args_digest(job["args"])
    assert (decision["digest"], decision["shown"]) == (digest, digest)
    assert decision["decided_by"] == "owner_request"
    assert decision["signature"] == sign_workspace(
        _key_of(code), job_id=job["id"], nonce=decision["nonce"], digest=digest
    )
    assert response.status_code == 200
    assert response.json() == {"status": "accepted", "code": None}
    assert PLACE not in caplog.text


def test_each_time_gets_a_new_number(client: TestClient) -> None:
    token = _pair(client)
    jobs = [_send(client, token)[1] for _ in range(2)]
    assert len({job["decision"]["nonce"] for job in jobs if job is not None}) == 2


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"status": "ok", "code": "no_change"}, ("no_change", None)),
        ({"status": "refused", "code": "not_opened", "message": "No."}, ("refused", "not_opened")),
        ({"status": "refused", "code": "python_only_new"}, ("refused", "python_only_new")),
        ({"status": "error", "code": "io_error"}, ("error", "io_error")),
        # 之後的小幫手可能有新的原因：照樣轉給設定頁，由它說「不確定」
        ({"status": "refused", "code": "some_new_code"}, ("refused", "some_new_code")),
        # 不認得的都是「不確定」，不能說成同意或沒有改
        ({"status": "ok"}, ("error", "bad_result")),
        ({"status": "ok", "code": "done"}, ("error", "bad_result")),
        ({"status": "ok", "code": "accepted", "data": {"name": "a"}}, ("error", "bad_result")),
        ({"status": "refused"}, ("error", "bad_result")),
        ({"status": "refused", "code": "No Such <b>"}, ("error", "bad_result")),
        ({"status": "refused", "code": "not_opened", "data": {}}, ("error", "bad_result")),
    ],
    ids=repr,
)
def test_what_the_page_is_told(
    client: TestClient, answer: dict[str, Any], expected: tuple[str, str | None]
) -> None:
    response, _job = _send(client, _pair(client), answer)
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["code"]) == expected


def test_an_older_helper_never_gets_it(client: TestClient) -> None:
    """舊的小幫手看不懂這件工作，會整個斷線：在 Touka 這邊就停下來，說它太舊."""
    response, job = _send(client, _pair(client), version=OLD)
    assert job is None
    assert response.json() == {"status": "error", "code": "helper_too_old"}


def test_an_old_pairing_without_a_key_sends_no_settings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _pair(client)
    _poll(client, token)
    store = router_module.get_local_pairing_store()
    record, original = store.current(), store.current
    assert record is not None
    old = record.model_copy(update={"decision_key": None})
    monkeypatch.setattr(store, "current", lambda: old)
    response = client.post(URL, json=SETTINGS, headers=ORIGIN)
    assert response.json() == {"status": "refused", "code": "needs_new_pairing"}
    monkeypatch.setattr(store, "current", original)
    assert _poll(client, token) is None


def test_nobody_connected(client: TestClient) -> None:
    _pair(client)
    assert LocalHelperStatus(**client.get("/v1/local-bridge/status").json()).online is False
    response = client.post(URL, json=SETTINGS, headers=ORIGIN)
    assert response.json() == {"status": "error", "code": "helper_offline"}


def test_sending_settings_needs_the_person_right_now() -> None:
    """放寬：和請小幫手開放資料夾同一級，每次都要當下驗證."""
    levels = {name.rpartition(".")[2]: level for name, level in ROUTE_LEVELS.items()}
    assert levels["request_workspace"] is levels["request_open"]
    assert levels["request_workspace"] is not levels["revoke_folder"]


def test_both_addresses_are_in_the_api_contract() -> None:
    paths = app.openapi()["paths"]
    assert {URL, URL.removeprefix("/v1")} <= set(paths)

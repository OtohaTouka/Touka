"""跑程式的工作走真的端點（ADR-0353 PR 6a）：小幫手自己的程式讀得懂 Touka 送的位元組、核對得過.

舊的小幫手對搬移、刪除送 ``{}``，不能因為多了跑程式就壞掉。
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import pytest
from src.services.local_bridge import RunTicket, run_signer
from touka_local.protocol import (
    SIGNATURE_HEADER,
    parse_poll_response,
    run_confirm_request,
    says_start,
)
from touka_local.signing import poll_signature_ok, run_confirm_signature_ok, run_signature_ok

from tests.integration.test_local_bridge_router import (
    HEADER,
    POLL,
    _deliver_flow,
    _pair,
    _pair_code,
    _poll,
    client,  # noqa: F401
    wired,  # noqa: F401
)
from tests.unit.test_local_run_channel_security import ARGS, NONCE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from concurrent.futures import Future

    from fastapi.testclient import TestClient
    from src.services.local_bridge import LocalBridge

ASKED = "H" * 22


@pytest.fixture(autouse=True)
def _let_go(client: TestClient, wired: LocalBridge) -> Iterator[None]:  # noqa: F811
    """還在等的工作全部放掉，不然關掉測試伺服器時會一直等它們."""
    yield
    assert client.portal is not None
    client.portal.call(wired.invalidate, 99)


@pytest.mark.parametrize("body", [None, {}, {"nonce": "x"}, {"anything": 1}])
def test_moving_files_still_confirms_like_before(
    client: TestClient, wired: LocalBridge, body: dict[str, Any] | None  # noqa: F811
) -> None:
    token = _pair(client)
    _poll(client, token)
    job_id, _future = _deliver_flow(client, wired, token, "propose")
    path = f"/v1/local-bridge/jobs/{job_id}/confirm"
    sent = {} if body is None else {"json": body}
    answer = client.post(path, headers={HEADER: token}, **sent)
    assert (answer.status_code, answer.json()) == (200, {"ok": True})
    assert SIGNATURE_HEADER not in answer.headers


def _a_run(
    client: TestClient, wired: LocalBridge, *, yes: bool = True  # noqa: F811
) -> tuple[str, bytes, str, Future[Any]]:
    """一件 ``run`` 交到小幫手手上：原文給小幫手自己的程式讀、核對章."""
    token, _, key_text = _pair_code(client).partition(".")
    key = base64.urlsafe_b64decode(key_text + "=")
    _poll(client, token)

    async def check() -> Callable[[str], bool]:
        return lambda _job: yes

    async def submit() -> Any:
        return await wired.submit(
            "run", ARGS, "Soul", signer=run_signer(key, ARGS, NONCE, "helper_prompt"),
            run=RunTicket(nonce=NONCE, check=check),
        )  # fmt: skip

    portal = client.portal
    assert portal is not None
    future = portal.start_task_soon(submit)
    for _ in range(50):
        reply = _poll(client, token, {**POLL, "helper_version": "0.17.0"})
        if reply.json()["job"] is not None:
            break
    stamp = reply.headers[SIGNATURE_HEADER]
    assert poll_signature_ok(key, POLL["helper_nonce"], reply.content, stamp)
    job = parse_poll_response(reply.json()).job
    assert job is not None and job.decision is not None
    assert job.decide_within == 540
    assert run_signature_ok(key, job.id, job.args, job.decision)
    return token, key, job.id, future


@pytest.mark.parametrize("yes", [True, False])
def test_the_helper_reads_the_signed_answer(
    client: TestClient, wired: LocalBridge, yes: bool  # noqa: F811
) -> None:
    token, key, job_id, _future = _a_run(client, wired, yes=yes)
    path = f"/v1/local-bridge/jobs/{job_id}/confirm"
    answer = client.post(path, json=run_confirm_request(NONCE, ASKED), headers={HEADER: token})
    assert answer.status_code == 200
    stamp = answer.headers[SIGNATURE_HEADER]
    assert run_confirm_signature_ok(key, ASKED, answer.content, stamp)
    numbers = {"job_id": job_id, "nonce": NONCE, "helper_nonce": ASKED}
    assert says_start(answer.content, **numbers) is yes
    # 再問一次一定是不要，章照樣是對的
    again = client.post(path, json=run_confirm_request(NONCE, ASKED), headers={HEADER: token})
    assert run_confirm_signature_ok(key, ASKED, again.content, again.headers[SIGNATURE_HEADER])
    assert says_start(again.content, **numbers) is False


@pytest.mark.parametrize("body", [None, {}, {"nonce": NONCE}, {"nonce": NONCE, "helper_nonce": ""}])
def test_a_run_needs_both_numbers(
    client: TestClient, wired: LocalBridge, body: dict[str, Any] | None  # noqa: F811
) -> None:
    token, _key, job_id, _future = _a_run(client, wired)
    sent = {} if body is None else {"json": body}
    path = f"/v1/local-bridge/jobs/{job_id}/confirm"
    assert client.post(path, headers={HEADER: token}, **sent).status_code == 400
    # 問錯了不算問過
    good = client.post(path, json=run_confirm_request(NONCE, ASKED), headers={HEADER: token})
    assert good.json()["start"] is True


def test_without_the_token_nothing_is_answered(
    client: TestClient, wired: LocalBridge  # noqa: F811
) -> None:
    _token, _key, job_id, _future = _a_run(client, wired)
    path = f"/v1/local-bridge/jobs/{job_id}/confirm"
    body = run_confirm_request(NONCE, ASKED)
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={HEADER: "wrong"}).status_code == 401

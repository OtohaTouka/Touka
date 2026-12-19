"""看子代理做了什麼的兩個讀取入口：誰看得到（ADR-0359 PR 2，沿用 ADR-0342 決定 14）.

看不到的人收到的和「沒有這筆紀錄」逐字相同。擁有權判斷全用真的；沙箱沒有 users.json，只替換
``AuthService.get_user_by_id``。紀錄怎麼來的見 ``tests/unit/test_subagent_runs.py``。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.subagent_run import MAX_CALL_ID_CHARS
from src.models.user import User
from src.services import subagent_runs as runs
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager
from src.services.subagent_outputs import MAX_OUTPUT_CHARS, shortened

if TYPE_CHECKING:
    from collections.abc import Iterator

USERS = {
    name: User(id=name, email=f"{name}@test.com", hashed_password="...", owned_agents=[agent])
    for name, agent in (("user-a", "Alice"), ("user-b", "Bob"), ("user-c", "Alice"))
}
ADMIN = AgentIdentity.for_role("admin-user", "admin", is_human=True)
DEBUGGER = AgentIdentity.for_role("DebugAgent", "Debugger")
ALICE = AgentIdentity.for_role("Alice", "Owner")
BOB = AgentIdentity.for_role("Bob", "Owner")
KEY_TEXT = "sk-" + "a1B2c3D4" * 6
SESSION = "sess-alice"
BASE = f"/v1/ui/sessions/{SESSION}/subagent-run"
NOTHING = {
    "steps": [], "steps_dropped": 0, "notices": [], "state": "none", "label": "",
    "outcome": None, "started_at": None, "finished_at": None, "output_chars": 0,
}  # fmt: skip
NO_OUTPUT = {"state": "none", "text": "", "total_chars": 0, "cut": False}


def _human(user_id: str) -> AgentIdentity:
    return AgentIdentity.for_role(
        user_id, "normal", is_human=True, owned_agents=list(USERS[user_id].owned_agents)
    )


SENDER = _human("user-a")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(AuthService, "get_user_by_id", lambda _self, user_id: USERS.get(user_id))
    resource_manager.remove_dir(runs._runs_dir(), missing_ok=True)
    with TestClient(app) as test_client:
        try:
            yield test_client
        finally:
            app.dependency_overrides.clear()
            resource_manager.remove_dir(runs._runs_dir(), missing_ok=True)


def _open(call_id: str = "call_1", **extra: Any) -> runs.SubagentRun:
    args = {"parent_agent_id": "Alice", "label": "look-1", "incognito": False, "requester": SENDER}
    run = runs.open_run(SESSION, call_id, **{**args, **extra})
    assert run is not None
    run.steps.feed({
        "type": "tool_start", "id": "s1", "tool": "read",
        "args": {"path": "a.txt", "note": f"key {KEY_TEXT}"},
    })  # fmt: skip
    return run


def _finish(run: runs.SubagentRun, text: str = "做完了") -> None:
    asyncio.run(runs.finish_run(run, "done", text))


def _get(client: TestClient, identity: AgentIdentity, url: str, call_id: str = "call_1") -> Any:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    response = client.get(url, params={"call_id": call_id})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _sees(client: TestClient, identity: AgentIdentity, call_id: str = "call_1") -> bool:
    """看得到回 True；看不到時兩個入口都要和沒有紀錄一字不差."""
    run = _get(client, identity, BASE, call_id)
    output = _get(client, identity, BASE + "/output", call_id)
    if run["state"] == "none" or output["state"] == "none":
        assert (run, output) == (NOTHING, NO_OUTPUT)
        return False
    return True


def test_no_record_answers_none(client: TestClient) -> None:
    assert not _sees(client, SENDER)


def test_running_shows_the_steps_so_far(client: TestClient) -> None:
    run = _open()
    body = _get(client, SENDER, BASE)
    assert (body["state"], body["label"], body["outcome"]) == ("running", "look-1", None)
    assert (body["started_at"], body["finished_at"]) == (run.started_at, None)
    (step,) = body["steps"]
    assert (step["tool"], step["status"], step["args"]["path"]) == ("read", "running", "a.txt")
    assert KEY_TEXT not in str(body)  # 跑的時候也遮過
    run.label = KEY_TEXT
    assert KEY_TEXT not in str(_get(client, SENDER, BASE))
    assert _get(client, SENDER, BASE + "/output") == {**NO_OUTPUT, "state": "running"}


def test_finished_comes_from_the_disk_and_the_text_is_separate(client: TestClient) -> None:
    run = _open()
    _finish(run, "全文 " + "字" * 5000)
    assert runs.held_run(run.key) is None
    body = _get(client, SENDER, BASE)
    assert set(body) == set(NOTHING)  # 沒有派它的靈魂，也沒有全文
    assert (body["state"], body["outcome"], body["output_chars"]) == ("finished", "done", 5003)
    assert "Alice" not in str(body)
    output = _get(client, SENDER, BASE + "/output")
    assert output == {
        "state": "finished", "text": "全文 " + "字" * 5000, "total_chars": 5003, "cut": False,
    }  # fmt: skip


def test_a_cut_output_says_so_even_when_the_length_happens_to_match(client: TestClient) -> None:
    """省略說明剛好和省略的字一樣長：只比長度看不出來."""
    text = next(
        long for extra in range(1, 100)
        if len(shortened(long := "字" * (MAX_OUTPUT_CHARS + extra)).text) == len(long)
    )  # fmt: skip
    _finish(_open(), text)
    output = _get(client, SENDER, BASE + "/output")
    assert (output["cut"], len(output["text"])) == (True, output["total_chars"])


def test_a_record_that_is_ready_but_still_in_memory_shows_as_finished(client: TestClient) -> None:
    """寫完檔、還沒從「還在跑」拿掉的那一刻."""
    run = _open()
    run.record = runs._finished(run, "done", "全文")
    assert _get(client, SENDER, BASE)["state"] == "finished"
    assert _get(client, SENDER, BASE + "/output")["text"] == "全文"


def test_the_root_path_works_too(client: TestClient) -> None:
    _finish(_open())
    assert _get(client, SENDER, BASE.removeprefix("/v1"))["state"] == "finished"


def test_a_group_member_has_its_own_record(client: TestClient) -> None:
    _finish(_open("call_1#2"))
    assert _sees(client, SENDER, "call_1#2")
    assert not _sees(client, SENDER, "call_1#1")
    assert not _sees(client, SENDER)


@pytest.mark.parametrize("finished", [False, True])
def test_only_people_who_can_open_the_souls_chats_see_it(
    client: TestClient, finished: bool
) -> None:
    run = _open()
    if finished:
        _finish(run)
    for viewer in (SENDER, _human("user-c"), ADMIN, DEBUGGER, ALICE):
        assert _sees(client, viewer), viewer.agent_id
    for viewer in (_human("user-b"), BOB):
        assert not _sees(client, viewer), viewer.agent_id


@pytest.mark.parametrize("finished", [False, True])
def test_incognito_is_only_for_the_person_who_sent_it(client: TestClient, finished: bool) -> None:
    """同一個靈魂的其他主人、管理員、診斷員與靈魂自己都看不到."""
    run = _open(incognito=True)
    if finished:
        _finish(run)
    assert _sees(client, SENDER)
    for viewer in (_human("user-c"), _human("user-b"), ADMIN, DEBUGGER, ALICE):
        assert not _sees(client, viewer), viewer.agent_id


@pytest.mark.parametrize("requester", [ALICE, None])
def test_incognito_sent_as_an_agent_is_for_nobody(
    client: TestClient, requester: AgentIdentity | None
) -> None:
    _open(incognito=True, requester=requester)
    for viewer in (SENDER, _human("user-c"), ADMIN, ALICE):
        assert not _sees(client, viewer), viewer.agent_id


def test_an_incognito_sender_who_lost_the_soul_sees_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(incognito=True)
    lost = User(id="user-a", email="a@test.com", hashed_password="...", owned_agents=[])
    monkeypatch.setitem(USERS, "user-a", lost)
    assert not _sees(client, _human("user-a"))


@pytest.mark.parametrize("url", [BASE, BASE + "/output"])
@pytest.mark.parametrize(
    "params", [{}, {"call_id": ""}, {"call_id": "x" * (MAX_CALL_ID_CHARS + 1)}]
)
def test_a_bad_call_id_is_rejected(client: TestClient, url: str, params: dict[str, str]) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: SENDER
    assert client.get(url, params=params).status_code == 422


@pytest.mark.parametrize("url", [BASE, BASE + "/output"])
def test_signed_out_is_refused(client: TestClient, url: str) -> None:
    _finish(_open())
    response = client.get(
        url, params={"call_id": "call_1"}, headers={"Authorization": "Bearer not-a-card"}
    )
    assert response.status_code == 401
    assert "做完了" not in response.text

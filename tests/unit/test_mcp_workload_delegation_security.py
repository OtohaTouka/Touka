"""工作授權：填錯、逾時或換人之後不會卡死，誰的委託由誰收回（ADR-0207 修訂）.

功能在程式裡固定關閉，但管理端點碰得到。經真的端點與資料庫；``ready()`` 是 ``False`` 就是整個卡住。
"""

from __future__ import annotations

import aiosqlite
import pytest

from tests.support.mcp_oauth_stack import (
    WORKLOAD_KEY,
    WorkloadSide,
    user,
    workload_profile,
)


@pytest.fixture
async def touka(tmp_path, monkeypatch):
    side = await WorkloadSide(tmp_path).start(monkeypatch)
    await side.connect("owner-1", "Alice")
    return side


# ── 委託的版本 ────────────────────────────────────────


async def test_delegate_and_withdraw_again_and_again(touka):
    for generation in (1, 2, 3):
        made = await touka.delegate("owner-1", "Alice")
        assert (made.status_code, made.json()["generation"]) == (200, generation)
        assert (await touka.withdraw("owner-1", "Alice")).json()["status"] == "completed"
    assert await touka.ready()
    assert await touka.disconnect() == 200


async def test_an_older_file_put_back(touka):
    await touka.delegate("owner-1", "Alice")
    first = touka.delegations_file.read_bytes()
    for _ in range(2):
        await touka.delegate("owner-1", "Alice")
    touka.delegations_file.write_bytes(first)
    await touka.restart()
    made = await touka.delegate("owner-1", "Alice")
    assert (made.status_code, made.json()["generation"]) == (200, 4)
    assert await touka.ready()
    assert await touka.disconnect() == 200  # 再委託一次之後，帳號就中斷得了
    assert await touka.grants() == ["tombstoned"]


async def test_a_file_newer_than_the_database(touka, tmp_path):
    for _ in range(2):
        await touka.delegate("owner-1", "Alice")
    async with aiosqlite.connect(tmp_path / "mcp_oauth_workload.sqlite3") as db:
        await db.execute("DELETE FROM workload_delegations")
        await db.commit()
    made = await touka.delegate("owner-1", "Alice")
    assert (made.status_code, made.json()["generation"]) == (200, 3)


# ── 誰的委託 ──────────────────────────────────────────


@pytest.mark.parametrize("still_an_owner", [True, False])
async def test_the_person_who_delegated_can_withdraw(touka, still_an_owner):
    await touka.delegate("owner-1", "Alice")
    owned = ["Alice"] if still_an_owner else []
    touka.users = [user("owner-1", *owned), user("owner-2", "Bob", "Alice")]
    assert await touka.listed("owner-2", "Alice") == 0
    assert (await touka.withdraw("owner-2", "Alice")).status_code == 403
    assert await touka.listed("owner-1", "Alice") == 1
    assert (await touka.withdraw("owner-1", "Alice")).json()["status"] == "completed"
    assert (await touka.delegate("owner-1", "Alice")).status_code == 403  # 新增仍要唯一主人
    assert await touka.ready()


async def test_a_second_owner_does_not_stop_disconnecting(touka):
    await touka.delegate("owner-1", "Alice")
    touka.users = [user("owner-1", "Alice"), user("owner-2", "Bob", "Alice")]
    assert await touka.disconnect() == 200
    assert await touka.grants() == ["tombstoned"]


async def test_someone_elses_delegation_is_not_replaced(touka):
    touka.users = [user("owner-1", "Alice", "Carol"), user("owner-2", "Bob")]
    await touka.connect("owner-1", "Carol")
    await touka.connect("owner-2", "Bob")
    await touka.delegate("owner-1", "Alice")
    assert (await touka.delegate("owner-2", "Bob")).status_code == 422
    assert await touka.ready()
    assert await touka.listed("owner-1", "Alice") == 1
    assert (await touka.delegate("owner-1", "Carol")).status_code == 200  # 自己的可以改給別的靈魂
    later = touka.control._clock() + 86_401
    touka.control._clock = lambda: later
    made = await touka.delegate("owner-2", "Bob")  # 到期後可以取代
    assert (made.status_code, made.json()["generation"]) == (200, 3)


@pytest.mark.parametrize("how", ["agent moved", "suspended", "account deleted"])
async def test_a_former_owners_delegation_does_not_block_the_new_owner(touka, how):
    await touka.delegate("owner-1", "Alice", days=30)
    former = {
        "agent moved": [user("owner-1")],
        "suspended": [user("owner-1", "Alice", active=False)],
        "account deleted": [],
    }[how]
    touka.users = [*former, user("owner-2", "Alice")]
    await touka.connect("owner-2", "Alice")
    made = await touka.delegate("owner-2", "Alice")
    assert (made.status_code, made.json()["generation"]) == (200, 2)
    assert await touka.ready()


# ── 填錯、逾時、對帳 ──────────────────────────────────


async def test_a_wrong_profile_number_changes_nothing(touka):
    async def save(generation: int, **changes: object) -> int:
        body = workload_profile(generation, **changes)
        return (await touka.admin("PUT", "/profiles/direct-a", json=body)).status_code

    assert await save(5) == 422
    assert await touka.ready()
    assert await save(1) == 200
    assert await save(1, enabled=False) == 422
    assert (await touka.admin("GET", "/recovery")).json() == []
    assert await save(2) == 200
    assert await touka.ready()


async def test_retry_finishes_a_withdrawal_that_timed_out(touka):
    touka.give_up_quickly()
    await touka.admin("PUT", "/profiles/direct-a", json=workload_profile(1))
    permit = await touka.send_in_flight()
    gone = await touka.admin("DELETE", "/profiles/direct-a?expected_generation=1")
    assert gone.json()["status"] == "revocation_pending"
    waiting = await touka.admin("POST", "/recovery/retry")
    assert waiting.status_code == 200
    assert [item["status"] for item in waiting.json()] == ["revocation_pending"]
    assert not await touka.ready()  # 工作還在跑：門仍關著
    await touka.workload.permits.release(permit.permit_id)
    done = await touka.admin("POST", "/recovery/retry")
    assert (done.status_code, done.json()) == (200, [])
    assert await touka.ready()


async def test_retry_waits_even_when_the_pending_record_was_not_saved(touka, monkeypatch):
    touka.give_up_quickly()
    await touka.admin("PUT", "/profiles/direct-a", json=workload_profile(1))
    permit = await touka.send_in_flight()

    async def database_is_busy(**_kwargs: object) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(touka.workload.store, "record_pending_revocation", database_is_busy)
        await touka.admin("DELETE", "/profiles/direct-a?expected_generation=1")
    assert (await touka.admin("POST", "/recovery/retry")).status_code == 409
    assert not await touka.ready()
    await touka.workload.permits.release(permit.permit_id)
    assert (await touka.admin("POST", "/recovery/retry")).status_code == 200
    again = await touka.admin("PUT", "/profiles/direct-a", json=workload_profile(1))
    assert again.status_code == 200


async def test_reconciling_while_work_runs_can_be_finished_later(touka, monkeypatch):
    touka.give_up_quickly()
    profiles = touka.control._profiles
    real = profiles.put
    permit = await touka.send_in_flight()

    async def saved_but_no_answer(*args: object, **kwargs: object) -> None:
        await real(*args, **kwargs)
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(profiles, "put", saved_but_no_answer)
        await touka.admin("PUT", "/profiles/direct-a", json=workload_profile(1))
    [item] = (await touka.admin("GET", "/recovery")).json()
    path = f"/recovery/transitions/{item['recovery_id']}/reconcile"
    answer = await touka.admin("POST", path, json={"resolution": "confirm_present"})
    assert (answer.status_code, answer.json()["status"]) == (200, "recovery_required")
    assert len((await touka.admin("GET", "/recovery")).json()) == 1
    await touka.workload.permits.release(permit.permit_id)
    done = await touka.admin("POST", "/recovery/retry")
    assert (done.status_code, done.json()) == (200, [])
    assert await touka.ready()


# ── 換金鑰 ────────────────────────────────────────────


async def test_a_key_change_waits_for_someone_elses_work(touka):
    touka.give_up_quickly()
    await touka.admin("PUT", "/profiles/direct-a", json=workload_profile(1))
    await touka.send_in_flight()
    await touka.admin("DELETE", "/profiles/direct-a?expected_generation=1")
    assert (await touka.admin("POST", "/keys/rotation")).status_code == 409


async def test_a_key_only_in_the_container_is_refused_and_nothing_is_closed(touka):
    await touka.restart()
    saved, touka.env = touka.env, {}
    refused = await touka.admin("POST", "/keys/rotation")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "MCP_OAUTH_KEY_ROTATION_UNAVAILABLE"
    assert await touka.ready()
    touka.env = {WORKLOAD_KEY: saved[WORKLOAD_KEY]}
    done = await touka.admin("POST", "/keys/rotation")
    assert (done.status_code, done.json()["phase"], done.json()["epoch"]) == (200, "stable", 2)

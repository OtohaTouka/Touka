"""回合存檔點（A1）的資安邊界：存的是一半的內容、跨重啟、有擁有權問題.

- 刪對話、重置靈魂（重置清理的 sessions 那一步）清掉；還原失效整張表換新；還原還沒收尾時
  不建、不合併。
- 登出所有地方、停權、刪帳號不刪（改的是 ``users.json``，不和資料庫同一筆交易）：重啟合併時只寫回
  原本那段對話，擁有者、綁的靈魂或範圍版本變了就丟；舊家不合併。
- 「上次未完成」只給那一輪的請求者本人看，不帶內容、不帶請求者。

全部離線：SQLite 只在測試沙盒。
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

import pytest
from src.models.session_persistence import PersistedStreamAdmission
from src.models.user import User
from src.services import turn_checkpoints, user_service
from src.services.agent_reset.primitives import PROXY_STORES
from src.services.auth_service import revoke_all_sessions
from src.services.isolation.project_binding import clear_owned_projects
from src.utils import async_db, sent_messages_db, turn_checkpoints_db
from src.utils.time_utils import get_current_epoch

from tests.support.session_scope import ADMIN, HUMAN, A, B, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "marker")]

service = async_db.session_service
BASE = {
    "messages": {"u": {"id": "u", "role": "user", "content": "private", "parentId": None}},
    "currentId": "u",
}


@pytest.fixture
def marker(tmp_path, monkeypatch):
    path = tmp_path / "restore-mark"
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: path)
    monkeypatch.setattr(turn_checkpoints, "_interrupted", {})
    return path


async def begun(sid: str = "chat", *, requester: AgentIdentity = HUMAN, node: str = "a") -> str:
    """開始一輪（擁有者 HUMAN、綁 A）並寫一次進度；回傳 token."""
    snapshot = await service.read_persistence_snapshot(sid, requester)
    admission = PersistedStreamAdmission(
        mode="persistent", revision=snapshot.revision, user_parent_id="u", assistant_node_id=node
    )
    admitted = await service.admit_ui_stream(sid, admission, requester, None, turn_model="m")
    assert isinstance(admitted, async_db.SessionSnapshot) and admitted.checkpoint
    token = admitted.checkpoint
    await service.mark_turn_began(sid, node, token)
    await service.save_turn_progress(
        sid,
        node,
        token,
        "half an answer",
        {"steps": [{"id": "c1", "tool": "exec", "args": {}, "status": "running"}]},
    )
    return token


async def rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM turn_checkpoints")
        return [dict(row) for row in await cursor.fetchall()]


async def nodes(sid: str = "chat") -> dict[str, Any]:
    row = await raw_row(sid)
    return json.loads(row["messages"])["messages"]


async def start_chat(sid: str = "chat", identity: AgentIdentity = A) -> None:
    await seed(sid, identity, tree=copy.deepcopy(BASE))


@pytest.mark.parametrize("how", ["conditional", "plain"])
async def test_deleting_the_conversation_deletes_its_checkpoint(how: str) -> None:
    await start_chat()
    await start_chat("kept")
    token = await begun()
    await begun("kept")
    if how == "conditional":
        snapshot = await service.read_persistence_snapshot("chat", HUMAN)
        result = await service.conditional_delete_session("chat", snapshot.revision, HUMAN)
        assert result.status == "saved"
    else:
        assert await service.delete_session("chat")
    assert [row["session_id"] for row in await rows()] == ["kept"]
    # 晚到的 producer 只能改，不能把列寫回來
    await service.save_turn_progress("chat", "a", token, "late", {})
    await service.mark_turn_began("chat", "a", token)
    assert [row["session_id"] for row in await rows()] == ["kept"]


async def test_soul_reset_sessions_step_removes_checkpoints() -> None:
    await start_chat("a-chat", A)
    await start_chat("b-chat", B)
    await begun("a-chat")
    await begun("b-chat")
    (sessions_step,) = [store for store in PROXY_STORES if store.name == "sessions"]
    # 重置協調器呼叫的就是這一步（guard 在這裡放行，正式由 assert_agent_resettable 把關）
    assert await sessions_step.purge(A.agent_id, lambda candidate: candidate) == 1
    assert [row["session_id"] for row in await rows()] == ["b-chat"]


async def test_released_conversation_is_not_merged() -> None:
    await start_chat()
    await begun()
    released = await service.release_agent_sessions(A)
    assert released.sessions == 1
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert "a" not in await nodes()
    assert await rows() == []


class _UsersFile:
    """``users.json`` 的替身：原子寫入只改記憶體裡這份."""

    def __init__(self) -> None:
        self.users = [
            User(id=ADMIN.agent_id, email="admin@example.com", hashed_password="x", role="admin"),
            User(id="admin-2", email="admin2@example.com", hashed_password="x", role="admin"),
        ]

    def _atomic_users_write(self, mutate: Any) -> None:
        mutate(self.users)


@pytest.mark.parametrize("change", ["logout_everywhere", "suspend", "delete_account"])
async def test_account_changes_keep_the_row_and_merge_by_ownership(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start_chat()
    await begun(requester=ADMIN)
    users = _UsersFile()
    accounts = user_service.UserService(users)  # type: ignore[arg-type]
    monkeypatch.setattr(user_service.avatar_service, "delete_avatar", lambda _user_id: None)
    if change == "logout_everywhere":
        revoke_all_sessions(users.users[0], int(get_current_epoch()))
    elif change == "suspend":
        accounts.admin_update_user(ADMIN.agent_id, {"status": "suspended"})
        assert users.users[0].status == "suspended"
    else:
        accounts.delete_user(ADMIN.agent_id)
        await clear_owned_projects(ADMIN.agent_id)  # 管理員刪帳號的端點接著做的
        assert [user.id for user in users.users] == ["admin-2"]
    assert len(await rows()) == 1
    (turn,) = await turn_checkpoints.merge_interrupted_turns()
    assert turn.requester_id == ADMIN.agent_id
    assert (await nodes())["a"]["interrupted"] is True


async def test_admin_turn_in_someone_elses_chat_merges_by_ownership() -> None:
    await start_chat()
    await begun(requester=ADMIN)  # 管理員在別人的對話裡跑的一輪
    assert len(await rows()) == 1
    (turn,) = await turn_checkpoints.merge_interrupted_turns()
    assert turn.requester_id == ADMIN.agent_id
    row = await raw_row()
    assert row["owner_user_id"] == HUMAN.agent_id and row["agent_id"] == A.agent_id
    assert (await nodes())["a"]["interrupted"] is True
    runs = await turn_checkpoints.interrupted_turns_for(ADMIN)
    assert [run["session_id"] for run in runs] == ["chat"]
    assert await turn_checkpoints.interrupted_turns_for(HUMAN) == []


@pytest.mark.parametrize(
    ("column", "value"),
    [("owner_user_id", "someone-else"), ("agent_id", B.agent_id), ("session_scope_version", 0)],
)
async def test_merge_drops_when_owner_agent_or_scope_changed(column: str, value: Any) -> None:
    await start_chat()
    await begun()
    async with async_db.get_async_db() as db:
        await db.execute(
            {
                "owner_user_id": "UPDATE user_sessions SET owner_user_id = ? WHERE id = 'chat'",
                "agent_id": "UPDATE user_sessions SET agent_id = ? WHERE id = 'chat'",
                "session_scope_version": (
                    "UPDATE user_sessions SET session_scope_version = ? WHERE id = 'chat'"
                ),
            }[column],
            (value,),
        )
        await db.commit()
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert "a" not in await nodes()
    assert await rows() == []


async def test_opening_an_old_talk_for_recall_does_not_drop_the_turn() -> None:
    await start_chat()
    await set_marker(0)
    await begun()
    await set_marker(2)  # 這一輪途中，主人讓靈魂想得起這段（ADR-0277）
    (turn,) = await turn_checkpoints.merge_interrupted_turns()
    assert turn.session_id == "chat"
    assert (await nodes())["a"]["interrupted"] is True


async def set_marker(value: int) -> None:
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET session_scope_version = ?", (value,))
        await db.commit()


async def test_old_home_is_not_merged() -> None:
    await start_chat("X")
    await start_chat("Y")
    assert await service.set_home("X", A, True)
    await begun("X")  # 開始一輪＝新家開始用
    assert await service.set_home("Y", A, True)
    assert await service.is_old_home("X")
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert "a" not in await nodes("X")
    assert await rows() == []


async def test_restore_invalidation_empties_checkpoints() -> None:
    await start_chat()
    await begun()
    service.mark_restore_pending()
    await service.invalidate_restored_sessions()
    assert await rows() == []
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        triggers = {row[0] for row in await cursor.fetchall()}
    assert triggers == set(sent_messages_db.KNOWN_TRIGGERS)
    assert "turn_checkpoints_follow_session" in triggers
    # 重建的觸發器照樣有效
    await start_chat("fresh")
    async with async_db.get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        session = await async_db._strict_session_row(db, "fresh")
        admission = PersistedStreamAdmission(
            mode="persistent", revision="r", user_parent_id="u", assistant_node_id="a"
        )
        assert await turn_checkpoints_db.open_checkpoint(
            db, session, admission, HUMAN.agent_id, "m"
        )
        await db.commit()
    assert await service.delete_session("fresh")
    assert await rows() == []


async def test_forget_all_alone_replaces_a_stale_trigger_of_the_same_name() -> None:
    """``forget_all`` 自己就把觸發器換成自己建的，不靠呼叫端先刪（審查發現）.

    觸發器掛在 ``user_sessions`` 上，刪 ``turn_checkpoints`` 表不會帶走它；同名的舊觸發器留著，
    ``CREATE TRIGGER IF NOT EXISTS`` 就不建，刪對話時存檔點不會跟著刪。
    """
    await start_chat("fresh")
    async with async_db.get_async_db() as db:
        await db.execute("DROP TRIGGER IF EXISTS turn_checkpoints_follow_session")
        await db.execute(
            "CREATE TRIGGER turn_checkpoints_follow_session AFTER DELETE ON user_sessions "
            "BEGIN SELECT 1; END"
        )
        await db.execute("BEGIN IMMEDIATE")
        await turn_checkpoints_db.forget_all(db)
        session = await async_db._strict_session_row(db, "fresh")
        admission = PersistedStreamAdmission(
            mode="persistent", revision="r", user_parent_id="u", assistant_node_id="a"
        )
        assert await turn_checkpoints_db.open_checkpoint(
            db, session, admission, HUMAN.agent_id, "m"
        )
        await db.commit()
    assert len(await rows()) == 1
    assert await service.delete_session("fresh")
    assert await rows() == []


async def test_merge_waits_while_a_restore_is_pending(marker) -> None:
    await start_chat()
    await begun()
    service.mark_restore_pending()
    assert marker.exists()
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert len(await rows()) == 1
    snapshot = await service.read_persistence_snapshot("chat", HUMAN)
    admission = PersistedStreamAdmission(
        mode="persistent", revision=snapshot.revision, user_parent_id="u", assistant_node_id="b"
    )
    admitted = await service.admit_ui_stream("chat", admission, HUMAN, None, turn_model="m")
    assert isinstance(admitted, async_db.SessionSnapshot) and admitted.checkpoint is None
    assert [row["assistant_node_id"] for row in await rows()] == ["a"]


async def test_stats_never_exposes_content_or_requester() -> None:
    await start_chat()
    await begun()
    await turn_checkpoints.merge_interrupted_turns()
    (run,) = await turn_checkpoints.interrupted_turns_for(HUMAN)
    assert set(run) == {"kind", "session_id", "agent", "started_at", "steps_unknown"}
    assert run["kind"] == "turn" and run["agent"] == A.agent_id and run["steps_unknown"] == 1
    assert "half an answer" not in json.dumps(run) and HUMAN.agent_id not in json.dumps(run)
    assert await turn_checkpoints.interrupted_turns_for(A) == []  # 不是人
    assert await turn_checkpoints.interrupted_turns_for(ADMIN) == []  # 管理員也看不到別人的

"""授權清單的存放、列出與刪除（第二批 PR-B1，ADR-0357）：真的沙盒資料庫，端點直接呼叫函式.

- 人只能看和刪，而且只有人類的專案主人或人類管理員；沒有新增、修改的端點。
- 刪除是留下撤銷紀錄：同一則原話之後不能再當依據，所以那一列不能消失。
- 換資料夾、刪專案、還原之後，先前的清單都不算。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import review_grants, ui_sessions
from src.services.authorization_gateway import require_authenticated
from src.services.isolation import project_binding
from src.utils import async_db, review_grants_db, sent_messages_db

from tests.support.review_grants import PROJECT, add_grant, grants, sql
from tests.support.session_scope import ADMIN, HUMAN, A, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import Awaitable

_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"
OTHER = AgentIdentity.for_role("other-human", "normal", is_human=True)
ADMIN_ACTING = AgentIdentity(agent_id=A.agent_id, human_role="admin", is_human=False)
SAME_NAME_AGENT = AgentIdentity.for_role(HUMAN.agent_id, "Owner")
DEBUGGER = AgentIdentity.for_role("DebugAgent", "Debugger")
LEGACY = "legacy"  # 沒有主人的舊專案

pytestmark = pytest.mark.usefixtures("project")


@pytest.fixture(autouse=True)
def _own_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-pending")


async def _save_project(root: str = "/projects/game", project_id: str = PROJECT) -> None:
    project = ui_sessions.ProjectModel(id=project_id, name="game", root_path=root)
    await ui_sessions._write_project(project, HUMAN)


@pytest.fixture
async def project(scope_db: object) -> None:
    await _save_project()
    await sql(
        "INSERT INTO projects (id, name, root_path, updatedAt, scope_token, scope_root) "
        "VALUES (?, 'old', '/projects/old', 1, 'legacy-token', '/projects/old')",
        (LEGACY,),
    )


async def _listed(project_id: str = PROJECT, who: AgentIdentity = HUMAN) -> list[str]:
    return [item.id for item in (await review_grants.list_review_grants(project_id, who)).grants]


async def _delete(grant_id: str, project_id: str = PROJECT, who: AgentIdentity = HUMAN) -> Any:
    return await review_grants.delete_review_grant(project_id, grant_id, who)


async def _refused(call: Awaitable[Any]) -> ErrorCode:
    with pytest.raises(ToukaException) as caught:
        await call
    return caught.value.code


async def _restore() -> None:
    async_db.session_service.mark_restore_pending()
    await async_db.session_service.invalidate_restored_sessions()


# --- 列出 --------------------------------------------------------------------


async def test_the_owner_sees_every_current_grant_newest_first() -> None:
    assert await _listed() == []
    long_quote = "以後 npm 不用問。" * 100
    await add_grant("g1", seq=3, quote=long_quote, session_only_id="chat")
    await add_grant("g2", seq=10, created_at=2000)
    view = (await review_grants.list_review_grants(PROJECT, HUMAN)).grants
    assert [item.id for item in view] == ["g2", "g1"]
    assert view[1].model_dump() == {
        "id": "g1",
        "quote": long_quote,  # 完整原話，不節錄
        "scope_text": "在這個專案跑 npm test",
        "session_only": True,
        "source_session_id": "chat",
        "created_at": 1000,
    }
    assert view[0].session_only is False


async def test_grants_that_no_longer_count_are_not_listed() -> None:
    await add_grant("revoked", seq=1, revoked_seq=2, revoked_at=5, revoked_by="reviewer")
    await add_grant("old-scope", seq=3, scope_token="earlier")
    await add_grant("elsewhere", seq=4, project_id=LEGACY)
    await add_grant("current", seq=5)
    assert await _listed() == ["current"]
    # 專案換了主人：清單是原本那位主人說的話
    await sql("UPDATE projects SET owner_user_id = 'someone-else' WHERE id = ?", (PROJECT,))
    assert await _listed(who=ADMIN) == []
    await sql("UPDATE projects SET owner_user_id = ? WHERE id = ?", (HUMAN.agent_id, PROJECT))
    assert await _listed() == ["current"]
    # 在沒有這個功能的舊版本換過資料夾：記號沒換，但資料夾已經不是當時那個
    await sql("UPDATE projects SET root_path = '/projects/moved' WHERE id = ?", (PROJECT,))
    assert await _listed() == []


async def test_the_export_has_every_row_made_from_my_words() -> None:
    """個人資料匯出：含先前世代的；撤銷過的只剩出處；不含別人說的，也不帶內部的世代記號."""
    await add_grant("g1", seq=1, scope_token="earlier")
    await add_grant("g2", seq=2, source_session_id="other")
    await add_grant("theirs", seq=3, created_by="someone-else")
    await _delete("g2")
    first, second = await async_db.session_service.review_grants_said_by(HUMAN.agent_id)
    assert (first["quote"], first["revoked_at"]) == ("以後 npm test 不用問", None)
    assert (second["quote"], second["source_session_id"]) == ("", "other")
    assert second["revoked_at"] > 0
    assert "scope_token" not in first


# --- 刪除＝撤銷 ---------------------------------------------------------------


async def test_deleting_leaves_a_revocation_record_without_the_words() -> None:
    await sql("UPDATE review_seq SET value = 41")
    await add_grant("g1", seq=7)
    await add_grant("g2", seq=8)
    assert await _delete("g1") == {"status": "success"}
    assert await _listed() == ["g2"]
    row = (await grants())["g1"]
    assert row["revoked_seq"] == 42  # 和送出紀錄共用的序號
    assert row["revoked_at"] > 0
    assert row["revoked_by"] == HUMAN.agent_id
    assert (row["source_session_id"], row["source_root_node_id"]) == ("chat", "g1-node")
    # 只留出處與先後；原話還在那段對話裡，這裡不再留一份
    assert (row["quote"], row["scope_text"], row["reason"]) == ("", "", "")


async def test_a_grant_can_only_be_deleted_once_and_only_from_its_own_project() -> None:
    await add_grant("g1")
    assert await _refused(_delete("g1", LEGACY, ADMIN)) is ErrorCode.SESSION_NOT_FOUND
    assert await _refused(_delete("missing")) is ErrorCode.SESSION_NOT_FOUND
    assert (await grants())["g1"]["revoked_seq"] is None
    assert await sql("SELECT value FROM review_seq") == [{"value": 0}]  # 沒刪到就不佔號
    await _delete("g1")
    first = (await grants())["g1"]
    assert await _refused(_delete("g1", who=ADMIN)) is ErrorCode.SESSION_NOT_FOUND
    assert (await grants())["g1"] == first


async def test_without_a_sequence_nothing_is_revoked() -> None:
    """先後比不出來的撤銷不能存：整筆失敗，清單照舊."""
    await add_grant("g1")
    await sql("DELETE FROM review_seq")
    with pytest.raises(sent_messages_db.SentRecordError):
        await _delete("g1")
    assert (await grants())["g1"]["revoked_seq"] is None


# --- 誰能看、誰能刪 ------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "project_id"),
    [
        (OTHER, PROJECT),
        (A, PROJECT),
        (DEBUGGER, PROJECT),
        (ADMIN_ACTING, PROJECT),
        (SAME_NAME_AGENT, PROJECT),
        (HUMAN, LEGACY),
        (OTHER, "no-such-project"),
    ],
)
async def test_nobody_else_can_see_or_delete(who: AgentIdentity, project_id: str) -> None:
    await add_grant("g1", project_id=LEGACY if project_id == LEGACY else PROJECT)
    listing = review_grants.list_review_grants(project_id, who)
    assert await _refused(listing) is ErrorCode.AUTH_PERMISSION_DENIED
    assert await _refused(_delete("g1", project_id, who)) is ErrorCode.AUTH_PERMISSION_DENIED
    assert (await grants())["g1"]["revoked_seq"] is None


async def test_a_conversation_in_the_project_is_not_enough() -> None:
    """依對話推算出的主人看得到專案，但清單是別人說過的話，不給看."""
    await seed(tree={"messages": {}, "currentId": None}, project_id=LEGACY)
    await add_grant("g1", project_id=LEGACY)
    assert (await raw_row()) is not None
    listing = review_grants.list_review_grants(LEGACY, HUMAN)
    assert await _refused(listing) is ErrorCode.AUTH_PERMISSION_DENIED


async def test_a_human_admin_can_see_and_delete_any_projects_grants() -> None:
    await add_grant("g1")
    assert await _listed(who=ADMIN) == ["g1"]
    await _delete("g1", who=ADMIN)
    assert (await grants())["g1"]["revoked_by"] == ADMIN.agent_id


def test_both_endpoints_need_a_login(monkeypatch: pytest.MonkeyPatch) -> None:
    reached = AsyncMock()
    monkeypatch.setattr(review_grants, "_refuse_unless_manager", reached)
    # 真正的外部位址：文件專用的網段會被當成本機私網，首裝時拿得到 DebugAgent（那條由上面的權限擋）
    client = TestClient(app, client=("8.8.8.8", 50000))
    path = f"/ui/projects/{PROJECT}/review-grants"
    assert client.get(path).status_code == 401
    assert client.delete(f"{path}/g1").status_code == 401
    reached.assert_not_awaited()


def test_there_is_no_way_to_add_or_change_a_grant_over_http() -> None:
    """清單只有審查員能新增：人（和拿著人的憑證的程式）只能看與刪."""
    methods = {
        method
        for route in app.routes
        if isinstance(route, APIRoute) and "review-grants" in route.path
        for method in route.methods
    }
    assert methods == {"GET", "DELETE"}
    assert all(
        any(dep.call is require_authenticated for dep in route.dependant.dependencies)
        for route in app.routes
        if isinstance(route, APIRoute) and "review-grants" in route.path
    )


# --- 專案變了，先前的清單就不算 -------------------------------------------------


async def test_moving_the_project_folder_revokes_its_grants() -> None:
    await add_grant("g1")
    await add_grant("other", project_id=LEGACY)
    await _save_project()  # 同一個資料夾：改名稱、說明不影響
    assert await _listed() == ["g1"]
    await _save_project("/projects/new")
    rows = await grants()
    assert (rows["g1"]["revoked_by"], rows["g1"]["revoked_seq"]) == ("folder_changed", 1)
    assert rows["g1"]["quote"] == ""
    assert rows["other"]["revoked_seq"] is None
    await _save_project()  # 換回來也不會復活
    assert await _listed() == []


async def test_a_folder_moved_by_an_older_version_is_caught_on_the_next_save() -> None:
    await add_grant("g1")
    await sql("UPDATE projects SET root_path = '/projects/moved' WHERE id = ?", (PROJECT,))
    await _save_project("/projects/moved")
    assert (await grants())["g1"]["revoked_by"] == "folder_changed"
    assert await _listed() == []


async def _delete_by_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _nothing(_roots: object) -> None:
        return None

    monkeypatch.setattr(project_binding, "forget_bindings", _nothing)
    await ui_sessions.delete_project(PROJECT, HUMAN)


async def _delete_with_the_account(_monkeypatch: pytest.MonkeyPatch) -> None:
    assert await async_db.session_service.clear_projects_owned_by(HUMAN.agent_id) == 1


@pytest.mark.parametrize("remove", [_delete_by_endpoint, _delete_with_the_account])
async def test_deleting_the_project_revokes_but_keeps_the_record(
    remove: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_grant("g1")
    await add_grant("earlier", seq=2, revoked_seq=3, revoked_at=4, revoked_by="reviewer")
    await add_grant("other", project_id=LEGACY)
    await sql("UPDATE review_seq SET value = 8")
    await remove(monkeypatch)
    assert await sql("SELECT id FROM projects") == [{"id": LEGACY}]
    rows = await grants()
    assert (rows["g1"]["revoked_by"], rows["g1"]["revoked_seq"]) == ("project_deleted", 9)
    assert rows["g1"]["quote"] == ""
    assert (rows["earlier"]["revoked_by"], rows["earlier"]["revoked_seq"]) == ("reviewer", 3)
    assert rows["other"]["revoked_seq"] is None
    await _save_project()  # 同一個編號再建回來：是新的一代，撤銷紀錄還在
    assert await _listed() == []
    assert (await grants())["g1"]["revoked_seq"] == 9


@pytest.mark.parametrize("remove", [_delete_by_endpoint, _delete_with_the_account])
async def test_a_project_that_cannot_revoke_is_not_deleted(
    remove: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """撤銷和刪專案在同一個交易：沒有序號、撤銷不了，專案也還在."""
    await add_grant("g1")
    await sql("DELETE FROM review_seq")
    with pytest.raises((ToukaException, sent_messages_db.SentRecordError)):
        await remove(monkeypatch)
    assert {row["id"] for row in await sql("SELECT id FROM projects")} == {PROJECT, LEGACY}
    assert await _listed() == ["g1"]


@pytest.mark.parametrize("remove", [_delete_by_endpoint, _delete_with_the_account])
async def test_a_missing_table_does_not_block_projects(
    remove: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剛還原進來的舊備份、還沒重啟：沒有這張表就沒有東西要撤銷."""
    await sql("DROP TABLE project_review_grants")
    await _save_project("/projects/new")
    await remove(monkeypatch)
    assert await sql("SELECT id FROM projects") == [{"id": LEGACY}]


async def test_a_failed_project_save_keeps_the_grants() -> None:
    """撤銷和換資料夾在同一個交易：存檔失敗就都沒發生."""
    await add_grant("g1")
    await sql(
        "CREATE TRIGGER refuse BEFORE UPDATE ON projects BEGIN SELECT RAISE(ABORT, 'no'); END"
    )
    with pytest.raises(ToukaException):
        await _save_project("/projects/new")
    assert await _listed() == ["g1"]
    await sql("DROP TRIGGER refuse")
    await sql("DELETE FROM review_seq")  # 反過來：撤銷不了，資料夾也不換
    with pytest.raises(ToukaException):
        await _save_project("/projects/new")
    assert await _listed() == ["g1"]


# --- 還原 ---------------------------------------------------------------------


async def test_a_restore_revokes_everything_and_starts_over() -> None:
    await add_grant("g1", seq=900)
    await add_grant("g2", seq=901, revoked_seq=902, revoked_at=3, revoked_by="scope-human")
    await _restore()
    # 還原清掉全部送出紀錄，舊的話本來就不能再當依據；序號從頭算，留著舊號碼反而會擋住之後的
    assert await grants() == {}
    assert not async_db.get_restore_pending_path().exists()
    await add_grant("again")
    assert await _listed() == ["again"]


async def test_grants_do_not_count_while_a_restore_is_unfinished() -> None:
    """還原進來的清單和專案記號是一起回來的，兩邊相符：收尾之前不能當成有效，刪也不能說成功."""
    await add_grant("g1")
    await sql("CREATE VIEW planted AS SELECT 1")  # 收尾會失敗，標記留著
    with pytest.raises(ToukaException):
        await _restore()
    listing = review_grants.list_review_grants(PROJECT, HUMAN)
    assert await _refused(listing) is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS
    assert await _refused(_delete("g1")) is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS
    assert (await grants())["g1"]["revoked_seq"] is None  # 說沒刪成就真的沒寫
    await sql("DROP VIEW planted")
    await async_db.session_service.recover_pending_restore()
    assert await _listed() == []


@pytest.mark.parametrize("step", ["list_current", "revoke_one"])
async def test_a_restore_that_starts_halfway_is_noticed(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀或刪的途中資料庫被換掉：做完再看一次標記."""
    await add_grant("g1")
    original = getattr(review_grants_db, step)

    async def _swapped(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        async_db.session_service.mark_restore_pending()
        return result

    monkeypatch.setattr(review_grants_db, step, _swapped)
    listing = step == "list_current"
    call = review_grants.list_review_grants(PROJECT, HUMAN) if listing else _delete("g1")
    assert await _refused(call) is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS


async def test_a_restore_that_finishes_halfway_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    """讀到備份裡的清單之後，收尾剛好做完、標記已經拿掉：開始前就看過標記才擋得到."""
    await add_grant("g1")
    async_db.session_service.mark_restore_pending()
    read = review_grants_db.list_current

    async def _finished(*args: Any) -> Any:
        result = await read(*args)
        await async_db.session_service.invalidate_restored_sessions()
        return result

    monkeypatch.setattr(review_grants_db, "list_current", _finished)
    listing = review_grants.list_review_grants(PROJECT, HUMAN)
    assert await _refused(listing) is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS


async def test_the_restored_table_is_replaced_by_our_own() -> None:
    """還原進來的表可能缺欄位、沒有限制條件（例如同一則原話能再建一次）：不沿用，也不擋啟動."""
    await sql("DROP TABLE project_review_grants")
    await sql("CREATE TABLE project_review_grants (id TEXT)")
    async_db.session_service.mark_restore_pending()
    await async_db.init_db_async()  # 命令列還原後的順序：先準備資料表，再收尾
    await async_db.session_service.recover_pending_restore()
    assert not async_db.get_restore_pending_path().exists()
    await add_grant("g1")
    with pytest.raises(Exception, match="UNIQUE constraint failed"):
        await add_grant("g2", source_root_node_id="g1-node")


async def test_a_backup_from_before_this_feature_restores_cleanly() -> None:
    await sql("DROP TABLE project_review_grants")
    await _restore()
    assert await _listed() == []


async def test_an_existing_database_gets_the_table_at_startup() -> None:
    await sql("DROP TABLE project_review_grants")
    await async_db.init_db_async()
    await add_grant("g1")
    await async_db.init_db_async()  # 再啟動一次不會清掉
    assert await _listed() == ["g1"]


# --- 資料表自己擋的 -------------------------------------------------------------


async def test_one_message_can_only_ever_back_one_grant() -> None:
    """撤銷過的也算，換到別的專案也一樣：不然刪掉之後拿同一句話又能建回來."""
    await add_grant("g1")
    await _delete("g1")
    with pytest.raises(Exception, match="UNIQUE constraint failed"):
        await add_grant("g2", project_id=LEGACY, source_root_node_id="g1-node")


@pytest.mark.parametrize(
    "half",
    [
        {"revoked_at": 5},
        {"revoked_seq": 5},
        {"revoked_by": "reviewer"},
        {"revoked_at": 5, "revoked_seq": 5},
    ],
)
async def test_a_half_written_revocation_is_rejected(half: dict[str, Any]) -> None:
    with pytest.raises(Exception, match="CHECK constraint failed"):
        await add_grant("g1", **half)


# --- 守衛 ---------------------------------------------------------------------


def test_the_table_is_only_touched_by_its_own_module() -> None:
    named = {
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if "project_review_grants" in path.read_text(encoding="utf-8")
    }
    assert named == {"utils/review_grants_db.py"}
    source = Path(review_grants_db.__file__).read_text(encoding="utf-8")
    assert "DELETE FROM" not in source  # 撤銷的列要留著


async def test_the_project_list_does_not_mention_grants() -> None:
    await add_grant("g1")
    (row,) = [item for item in await ui_sessions.list_projects(HUMAN) if item["id"] == PROJECT]
    assert not {key for key in row if "grant" in key or "scope" in key}

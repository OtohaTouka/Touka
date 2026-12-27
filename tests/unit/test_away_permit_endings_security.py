"""離開許可什麼時候結束（D4a-2，ADR-0374）：改了對話、專案、靈魂、名單、角色就馬上結束，改回來也不復活.

每一條都走真的寫入路徑（存檔、開始一輪、「繼續」、改專案、刪靈魂、匯入設定、改使用者），中間沒有人
查許可。SQLite 在 tmp_path，使用者清單是假人。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from src.models.session_persistence import PersistedStreamAdmission
from src.models.user import User
from src.routers import admin as admin_router
from src.routers import system as system_router
from src.routers import ui_sessions
from src.services.isolation import project_binding
from src.utils import async_db, away_permits_db

from tests.helpers.bare_request import bare_request
from tests.support.away import (
    CHAT,
    LISTED,
    OTHER_PROJECT,
    OWNER,
    PROJECT,
    execute,
    install_service,
    permit_rows,
)
from tests.support.away import away as away
from tests.support.session_scope import ADMIN, EMPTY, HUMAN, A, B, raw_row, seed, ui_save
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from tests.support.away import Away

pytestmark = pytest.mark.asyncio

service = async_db.session_service


@pytest.fixture(autouse=True)
def _one_service(away: Away, monkeypatch: pytest.MonkeyPatch) -> None:
    install_service(monkeypatch, away.service)
    monkeypatch.setattr(ui_sessions, "_is_registered_agent", lambda _id: True)


async def _saved(result: Any) -> None:
    assert result.persistence.status == "saved", result


async def _start_turn(target: Any) -> None:
    """開始一輪（可能換靈魂）：這條路不經過存檔."""
    snapshot = await service.read_persistence_snapshot(CHAT, HUMAN)
    tree = {
        "messages": {"q": {"id": "q", "role": "user", "content": "做事", "parentId": None}},
        "currentId": "q",
    }
    await _saved(await ui_save(messages=tree))
    snapshot = await service.read_persistence_snapshot(CHAT, HUMAN)
    admission = PersistedStreamAdmission(
        mode="persistent", revision=snapshot.revision, user_parent_id="q", assistant_node_id="r"
    )
    result = await service.admit_ui_stream(CHAT, admission, HUMAN, target)
    assert isinstance(result, async_db.SessionSnapshot), result


# --- 對話 ----------------------------------------------------------------------------------------


async def test_saving_as_manual_and_back_does_not_revive_it(away: Away) -> None:
    await away.open()
    await _saved(await ui_save(auth_level="Manual"))
    assert await away.ended() == (True, "manual_mode")
    await _saved(await ui_save(auth_level="Auto"))
    assert await away.valid() is None


async def test_the_switch_to_manual_button_ends_it(away: Away) -> None:
    await away.open()
    await _saved(await ui_sessions.downgrade_session_to_manual(CHAT, HUMAN))
    assert await away.ended() == (True, "manual_mode")


async def test_auto_to_yolo_keeps_it(away: Away) -> None:
    await away.open()
    await _saved(await ui_save(auth_level="YOLO"))
    assert await away.valid() is not None


async def test_moving_to_another_project_and_back(away: Away) -> None:
    await away.open()
    await _saved(await ui_save(project_id=OTHER_PROJECT))
    assert await away.ended() == (True, "project_changed")
    await _saved(await ui_save(project_id=PROJECT))
    assert await away.valid() is None


async def test_switching_the_soul_by_starting_a_turn_and_back(away: Away) -> None:
    await away.open()
    await _start_turn(A)
    assert await away.valid() is not None  # 同一個靈魂開始一輪不算換
    await _start_turn(B)
    assert (await raw_row())["agent_id"] == B.agent_id
    assert await away.ended() == (True, "conversation_changed")
    await _start_turn(A)
    assert await away.valid() is None


async def test_switching_the_soul_by_saving_and_back(away: Away) -> None:
    await seed("draft", A, EMPTY, project_id=PROJECT, auth_level="Auto")
    await away.open("draft")
    await _saved(await ui_save("draft", agent_id=B))
    assert await away.ended("draft") == (True, "conversation_changed")
    await _saved(await ui_save("draft", agent_id=A))
    assert await away.valid("draft") is None


async def test_an_ordinary_save_and_other_conversations_leave_it(away: Away) -> None:
    await seed("second", A, project_id=PROJECT, auth_level="Auto")
    await away.open()
    await _saved(await ui_save(title="改個名字"))
    await _saved(await ui_save("second", auth_level="Manual"))
    assert await away.valid() is not None


async def test_an_ended_permit_keeps_its_reason(away: Away) -> None:
    await away.open()
    await away.service.end(CHAT, "stopped")
    await _saved(await ui_save(auth_level="Manual"))
    assert await away.ended() == (True, "stopped")


async def test_a_save_that_is_rolled_back_does_not_end_it(
    away: Away, monkeypatch: pytest.MonkeyPatch
) -> None:
    await away.open()
    real = away_permits_db.end_if_changed

    async def then_fail(*args: Any, **kwargs: Any) -> None:
        await real(*args, **kwargs)
        raise aiosqlite.OperationalError

    monkeypatch.setattr(away_permits_db, "end_if_changed", then_fail)
    assert (await ui_save(auth_level="Manual")).persistence.status != "saved"
    assert "Manual" not in (await raw_row()).values()
    assert await away.valid() is not None


async def test_a_database_without_the_table_still_saves(away: Away) -> None:
    """還原到舊備份、還沒重啟：沒有許可這張表，存檔、存專案、刪專案、刪靈魂都照常."""
    await execute("DROP TABLE away_permits")
    await _saved(await ui_save(auth_level="Manual"))
    await _save_project(away, OTHER_PROJECT)
    await away.service.end_not_allowed()
    await service.invalidate_agent_sessions(B)
    await ui_sessions.delete_project(PROJECT, HUMAN)
    await service.release_agent_sessions(A)
    assert (await raw_row())["agent_id"] is None


# --- 專案 ----------------------------------------------------------------------------------------


async def _save_project(away: Away, folder: str, project_id: str = PROJECT) -> None:
    project = ui_sessions.ProjectModel(
        id=project_id, name="遊戲", root_path=str(away.spaces / folder), updatedAt=5
    )
    await ui_sessions._write_project(project, HUMAN)


async def test_pointing_the_project_elsewhere_and_back(away: Away) -> None:
    await away.open()
    await _save_project(away, PROJECT)  # 只改名稱：同一個資料夾
    assert await away.valid() is not None
    await _save_project(away, OTHER_PROJECT)
    assert await away.ended() == (True, "project_changed")
    await _save_project(away, PROJECT)
    assert await away.valid() is None


async def test_pointing_one_project_elsewhere_leaves_the_others(away: Away) -> None:
    await seed("second", A, project_id=OTHER_PROJECT, auth_level="Auto")
    await away.open()
    await away.open("second")
    await _save_project(away, PROJECT, OTHER_PROJECT)
    assert await away.ended("second") == (True, "project_changed")
    assert await away.valid() is not None


async def test_clearing_my_projects_leaves_nothing(away: Away) -> None:
    await away.open()
    await project_binding.clear_owned_projects(OWNER)
    assert await permit_rows() == []


# --- 靈魂 ----------------------------------------------------------------------------------------


async def test_a_deleted_soul_takes_its_permits_along(away: Away) -> None:
    """對話會留著、解除綁定；同名的新靈魂不接手."""
    await seed("second", B, project_id=OTHER_PROJECT, auth_level="Auto")
    await away.open()
    await away.open("second", soul=B)
    await service.release_agent_sessions(A)
    assert [row["session_id"] for row in await permit_rows()] == ["second"]
    assert (await raw_row())["agent_id"] is None
    await execute("UPDATE user_sessions SET agent_id = ? WHERE id = ?", A.agent_id, CHAT)
    assert await away.valid() is None


async def test_a_new_soul_of_the_same_name_does_not_get_an_old_permit(away: Away) -> None:
    """刪除沒做完、對話還綁著舊名字時，建同名靈魂也不接手."""
    await away.open()
    await service.invalidate_agent_sessions(A)
    assert await permit_rows() == []


async def test_deleting_the_conversation_deletes_it(away: Away) -> None:
    await away.open()
    assert await service.delete_session(CHAT)
    assert await permit_rows() == []


# --- 管理員 ---------------------------------------------------------------------------------------


async def _update_user(away: Away, **fields: Any) -> None:
    """改使用者的端點；``UserService`` 是假的，直接改假人."""
    users = MagicMock()

    def change(user_id: str, data: dict[str, Any], *, actor_id: str | None) -> Any:
        assert user_id == OWNER
        away.users[:] = [
            user.model_copy(update=data) if user.id == user_id else user for user in away.users
        ]
        return away.owner

    users.admin_update_user = change
    request = admin_router.AdminUpdateUserRequest(**fields)
    await admin_router.update_user(OWNER, request, bare_request(), ADMIN, users)


async def test_losing_admin_and_getting_it_back(
    away: Away, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_router, "acting_user_id", AsyncMock(return_value="admin"))
    away.configure({"enabled": True, "accounts": {}})
    await _update_user(away, role="admin")
    await away.open(max_total_usd=500)
    await _update_user(away, display_name="改名")
    assert await away.valid() is not None
    await _update_user(away, role="normal")
    assert await away.ended() == (True, "not_allowed")
    await _update_user(away, role="admin")
    assert await away.valid() is None


async def test_being_suspended_and_back(away: Away, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_router, "acting_user_id", AsyncMock(return_value="admin"))
    await away.open()
    await _update_user(away, status="suspended")
    assert await away.ended() == (True, "account_changed")
    await _update_user(away, status="active")
    assert await away.valid() is None


async def test_losing_the_soul_and_getting_it_back(
    away: Away, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_router, "acting_user_id", AsyncMock(return_value="admin"))
    await away.open()
    await _update_user(away, owned_agents=[B.agent_id])
    assert await away.ended() == (True, "account_changed")
    await _update_user(away, owned_agents=[A.agent_id, B.agent_id])
    assert await away.valid() is None


def _unlisted(monkeypatch: pytest.MonkeyPatch, trouble: str) -> None:
    if trouble == "marker":
        service.mark_restore_pending()
    else:
        monkeypatch.setattr(away_permits_db, "_OPEN", "SELECT nothing FROM nowhere")


@pytest.mark.parametrize("trouble", ["marker", "database", "config"])
async def test_a_saved_user_is_not_reported_as_failed(
    away: Away, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, trouble: str
) -> None:
    """人已經改好了：許可查不到只記錄（每次用到都會再查），不回錯誤."""
    monkeypatch.setattr(admin_router, "acting_user_id", AsyncMock(return_value="admin"))
    if trouble == "config":
        await away.open()
        away.config_unreadable()
    else:
        _unlisted(monkeypatch, trouble)
    caplog.clear()
    await _update_user(away, display_name="改名")
    assert away.owner.display_name == "改名"
    assert any("could not be" in r.message for r in caplog.records)


@pytest.fixture
def importing(away: Away, monkeypatch: pytest.MonkeyPatch) -> Any:
    """匯入設定的端點：備份與套用是假的，``section`` 是匯入後生效的離開許可設定."""
    monkeypatch.setattr(system_router, "verify_origin", lambda _r: None)
    monkeypatch.setattr(system_router, "require_fresh_now", AsyncMock())
    monkeypatch.setattr(system_router, "create_backup", lambda: {"success": True, "message": "m"})
    monkeypatch.setattr(system_router, "notify_config_change", lambda _s: None)
    auth = MagicMock()
    auth.verify_password.return_value = True
    boss = User(id="boss", email="boss@example.com", role="admin", hashed_password="h")
    auth.get_user_by_id.return_value = boss  # 驗完密碼會重讀一次

    async def run(section: Any, *, dry_run: bool = False) -> dict[str, Any]:
        def apply(*_a: Any, **_k: Any) -> dict[str, Any]:
            if not dry_run:
                away.configure(section)
            return {"applied": ["autonomy"], "dry_run": dry_run, "warnings": []}

        monkeypatch.setattr(system_router, "apply_snapshot", apply)
        request = system_router.SettingsImportRequest(
            snapshot={}, dry_run=dry_run, current_password="x"
        )
        return await system_router.import_settings(request, bare_request(), boss, auth)

    return run


async def test_importing_it_off_and_on_again(
    away: Away, importing: Any, caplog: pytest.LogCaptureFixture
) -> None:
    await away.open()
    await importing({**LISTED, "enabled": False}, dry_run=True)
    await importing(LISTED)
    assert await away.valid() is not None
    assert "away permit settings" not in caplog.text  # 名單沒變就不多寫一行
    await importing({"enabled": True, "accounts": {}})
    assert await away.ended() == (True, "not_allowed")
    lines = [r.message for r in caplog.records if "away permit settings" in r.message]
    assert len(lines) == 1 and lines[0].startswith("AUDIT: admin boss")
    await importing(LISTED)
    assert await away.valid() is None


@pytest.mark.parametrize("trouble", ["marker", "database", "users"])
async def test_an_import_that_cannot_be_checked_says_so(
    away: Away, importing: Any, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    """設定已經匯入了：結果與匯入前的備份照樣給，查不到寫在警告."""
    if trouble == "users":
        await away.open()
        away.users.clear()  # 使用者檔讀不到（空的不等於刪光）
    else:
        _unlisted(monkeypatch, trouble)
    result = await importing(LISTED)
    assert result["applied"] == ["autonomy"] and "pre_import_backup" in result
    assert len(result["warnings"]) == 1 and "離開許可" in result["warnings"][0]

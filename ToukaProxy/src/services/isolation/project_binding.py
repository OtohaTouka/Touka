"""專用空間的專案登記（ADR-0332）：一資料夾一專案、綁定前清 HOME、刪除後盡力清.

登記順序寫死：權限 → 根目錄檢查（呼叫端）→ 結構層 → 寫法 → 資料夾存在 → 重複 → 上一位主人 → 停掉
新資料夾的指令 → 清 HOME → 寫入 → 停掉它在舊資料夾的指令（``leave_folder``）。被拒絕時什麼都不停，
免得有人填別人的資料夾來停掉別人的指令；資料夾沒變（包括只是換個寫法）也不停（ADR-0363）。
從權限起整段在 ``binding_lock`` 裡（proxy 是單一程序；呼叫端在鎖外先查一次權限、拿到鎖
再查一次）；清除不放在資料庫交易裡（最長 60 秒，其他存檔要等鎖）。被拒的登記不會清到任何 HOME。
專用空間外的專案完全照舊。被拒時拋 ``BindingRefusedError``（錯誤碼的名稱與原因），呼叫端用
``as_touka_error`` 轉成 ``ToukaException``。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Final

from src.core.exceptions import ErrorCode, ToukaException
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.home_wipe import HomeWipeError, wipe_project_home
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import (
    OUTSIDE,
    is_project_folder,
    structural_scope,
)
from src.services.local_folder_recheck import look_again_soon, taken_from_project
from src.services.project_place import folders_of
from src.services.resource_manager import resource_manager
from src.services.running_commands import folder_scope, running_commands
from src.services.running_commands import project_scope as project_scope_id
from src.utils import folder_owners_db, project_folders_db
from src.utils.async_db import get_async_db, session_service

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from src.models.identity import AgentIdentity
    from src.services.isolation.project_space import ProjectScope
    from src.services.local_folder_recheck import Taken

logger = logging.getLogger(__name__)

binding_lock = asyncio.Lock()
# 在錨點底下，但不是工作區根的寫法（靈魂與子代理過不了工作區檢查）
PROJECT_PATH_FORM = "project_path_form"
_SPACE_RULE = (
    "Projects in the dedicated project space must be a folder directly inside it, written "
    "under the workspace root (for example <workspace root>/touka-projects/<folder>)."
)


# 登記著它的專案改到使用者電腦上了，專案清單上看不出來（ADR-0378）
LEFT_FOR_COMPUTER: Final = "left_for_computer"
# 上一位主人是別人：他的檔案還在裡面
LEFT_BY_SOMEONE: Final = "left_by_someone_else"


class BindingRefusedError(Exception):
    """登記被拒：``code`` 是 errors.json 的錯誤碼名稱，``reason`` 只是代碼（不帶路徑）."""

    def __init__(self, code: str, reason: str | None = None, *, detail: str | None = None) -> None:
        super().__init__(code)
        self.code, self.reason, self.detail = code, reason, detail


def as_touka_error(exc: BindingRefusedError) -> ToukaException:
    """轉成錯誤碼；原因只是代碼，畫面靠它挑說明."""
    extra = {"reason": exc.reason} if exc.reason else {}
    return ToukaException(ErrorCode[exc.code], detail_override=exc.detail, **extra)


async def project_scope(root_path: str | None) -> ProjectScope:
    """登記的根目錄翻譯成這個部署的路徑後的結構層範圍."""
    if not root_path:
        return OUTSIDE
    translated = await resource_manager.translate_path(root_path)
    return structural_scope(Path(translated), configured_projects_root())


async def space_to_register_under() -> str | None:
    """專用空間在登記時要寫的位置（工作區根的寫法），給專案頁當範例.

    沒有專用空間、它不在目前設定的工作區根底下，或路上有連結（照著寫也登記不了）時回 None。
    """
    written = (await resource_manager.get_workspace_jail_root() / PROJECT_ROOT_NAME).as_posix()
    here = Path(await resource_manager.translate_path(written)).absolute()
    return written if here == configured_projects_root() else None


async def prepare_binding(
    project_id: str, root_path: str | None, who: AgentIdentity | None
) -> None:
    """寫入前的檢查與清除（呼叫端拿著 ``binding_lock``）；不合格拋 ``BindingRefusedError``.

    ``who`` 是送出的人；``None`` 只給 Touka 剛建好的新資料夾用（裡面沒有別人的東西）。
    """
    scope = await project_scope(root_path)
    if scope.kind == "outside":
        return
    in_workspace = await resource_manager.is_within_workspace(root_path or "")
    if scope.kind == "refused" or not in_workspace:
        reason = scope.reason or PROJECT_PATH_FORM
        raise BindingRefusedError("VALIDATION_ERROR", reason, detail=_SPACE_RULE)
    if not is_project_folder(scope):
        raise BindingRefusedError("PROJECT_FOLDER_MISSING")
    if await _already_bound(project_id, scope):
        return
    if who is not None and await _kept_from(who, scope):
        raise BindingRefusedError("PROJECT_FOLDER_TAKEN", LEFT_BY_SOMEONE)
    try:
        await _stop_and_wipe(scope)
    except HomeWipeError as exc:
        raise BindingRefusedError("PROJECT_HOME_NOT_CLEARED", exc.reason) from exc


async def _stop_and_wipe(scope: ProjectScope) -> None:
    """這個資料夾的指令先停（proxy 這邊的紀錄與 relay），再清 HOME（執行器那邊由它停乾淨）."""
    name = scope.name or ""
    await running_commands.stop({folder_scope(name)})
    await wipe_project_home(name, scope.path or Path())


async def _same_folder(one: str | None, other: str | None) -> bool:
    """兩種寫法翻譯成這個部署的路徑後是不是同一個資料夾."""
    if not one or not other:
        return (one or "") == (other or "")
    first, second = [Path(await resource_manager.translate_path(p)) for p in (one, other)]
    return first == second


async def leave_folder(project_id: str, old_root: str | None, new_root: str | None) -> None:
    """專案改指別的資料夾、寫入之後：停掉它在舊資料夾的指令（呼叫端拿著 ``binding_lock``）.

    這個專案開的一律停（專用空間以外的也拿著舊資料夾的讀寫權）。專用空間的舊資料夾沒有人綁著了，
    裡面其他的也停（舊資料可能有別的專案也綁著）；登記已經改好，出錯只記 log，HOME 等下次登記再清。
    """
    if await _same_folder(old_root, new_root):
        return
    await running_commands.stop({project_scope_id(project_id)})
    try:
        scope = await project_scope(old_root)
        if scope.kind == "ok" and not await _claims(scope):
            await running_commands.stop({folder_scope(scope.name or "")})
    except Exception:
        logger.exception("Commands in the previous project folder were not stopped")


async def _claims(scope: ProjectScope) -> list[tuple[str, str]]:
    """登記裡綁著這個資料夾的（專案編號, 資料夾名稱）；名稱不分大小寫比（偏嚴）.

    比結構層解析出的名稱，不比字串：寫法不同、結尾斜線都算同一個。讀不到登記就拋錯
    （不當成沒有重複）。
    """
    async with get_async_db() as db, db.execute("SELECT id, root_path FROM projects") as cursor:
        rows = [(row["id"], row["root_path"]) for row in await cursor.fetchall()]
    return await _in_folder(scope, rows)


async def _left_by_another(project_id: str | None, scope: ProjectScope) -> bool:
    """別的專案改到使用者電腦上之前是不是在這個資料夾：檔案還在裡面，不能給人用（ADR-0378）.

    ``None`` 是還沒有專案：哪一個都算別的。
    """
    async with get_async_db() as db:
        left = await project_folders_db.listed_rows(db)
    rows = [(row["project_id"], row["touka_root"]) for row in left]
    return any(other_id != project_id for other_id, _name in await _in_folder(scope, rows))


async def _in_folder(
    scope: ProjectScope, rows: list[tuple[str, str | None]]
) -> list[tuple[str, str]]:
    name = (scope.name or "").casefold()
    claims = []
    for other_id, other_root in rows:
        other = await project_scope(other_root)
        if other.kind == "ok" and (other.name or "").casefold() == name:
            claims.append((other_id, other.name or ""))
    return claims


async def owns_folder(project_id: str, scope: ProjectScope) -> bool:
    """登記裡只有這個專案綁著這個資料夾（名稱完全相同）；舊資料裡別的專案也綁著就不算."""
    return await _claims(scope) == [(project_id, scope.name or "")]


async def is_bound(root_path: str) -> bool:
    """登記裡有沒有專案綁著這個資料夾；讀不到登記就拋錯."""
    return bool(await _claims(await project_scope(root_path)))


async def refuse_if_bound(root_path: str) -> None:
    """還沒建的資料夾：登記還綁著這個名稱就拒絕（資料夾不見了、原本的專案改到電腦上）."""
    scope = await project_scope(root_path)
    if await _claims(scope):
        raise BindingRefusedError("PROJECT_FOLDER_TAKEN")
    if await _left_by_another(None, scope):
        raise BindingRefusedError("PROJECT_FOLDER_TAKEN", LEFT_FOR_COMPUTER)


async def _already_bound(project_id: str, scope: ProjectScope) -> bool:
    """這個資料夾已經是這個專案（不用再清）；別的專案綁著就拒絕（``PROJECT_FOLDER_TAKEN``）.

    只有名稱完全相同才算自己的：HOME 依實際名稱分，大小寫不同的是另一個資料夾，要清。
    """
    claims = await _claims(scope)
    if any(other_id != project_id for other_id, _name in claims):
        raise BindingRefusedError("PROJECT_FOLDER_TAKEN")
    if any(name == scope.name for _id, name in claims):
        return True
    if await _left_by_another(project_id, scope):
        raise BindingRefusedError("PROJECT_FOLDER_TAKEN", LEFT_FOR_COMPUTER)
    return False


async def _kept_from(who: AgentIdentity, scope: ProjectScope) -> bool:
    """留下這個資料夾的是別人：只有他自己和人類管理員能再登記；讀不到記錄就拋錯.

    沒有記錄的（更新前就刪掉專案的）照舊可以；只差大小寫的，這個名稱自己沒有記錄時也算同一個。
    """
    if who.is_admin_human():
        return False
    async with get_async_db() as db:
        rows = await folder_owners_db.all_rows(db)
    known = await _in_folder(scope, rows)
    owners = [who_had for who_had, name in known if name == scope.name] or [o for o, _ in known]
    return bool(owners) and not (who.is_human and who.agent_id == owners[-1])


async def forget_bindings(root_paths: Iterable[str | None]) -> None:
    """專案列刪掉之後盡力清它們的 HOME；失敗只記 log，不擋刪除（下次登記會再清）.

    拿到鎖之後再看一次：等鎖的時候別的專案已經登記了這個資料夾，那是它的 HOME，不清。刪除已經
    完成，讀不到登記或判定出錯也只記 log（呼叫端接著還要清別的東西）。
    """
    for root_path in root_paths:
        scope = await project_scope(root_path)
        if not is_project_folder(scope):
            continue
        async with binding_lock:
            try:
                if await _claims(scope):
                    continue
                await _stop_and_wipe(scope)
            except HomeWipeError as exc:
                logger.warning("Project space home of %s not cleared: %s", scope.name, exc.reason)
            except Exception:
                logger.exception("Project space home of %s not cleared", scope.name)


async def _projects_of(user_id: str) -> tuple[dict[str, str | None], list[Taken]]:
    """這個使用者的專案在 Touka 裡的位置，和用著的電腦資料夾；讀不到就拋錯.

    改到電腦上的，位置是原本那個（HOME 還在）。
    """
    async with get_async_db() as db:
        listed = await project_folders_db.listed_rows(db)
        cursor = await db.execute(
            "SELECT id, root_path FROM projects WHERE owner_user_id = ?", (user_id,)
        )
        rows = await cursor.fetchall()
    left = {row["project_id"]: row["touka_root"] for row in listed}
    roots = {row["id"]: (row["root_path"] or "").strip() or left.get(row["id"]) for row in rows}
    chosen = [folders_of(row["project_id"], row) for row in listed if row["project_id"] in roots]
    return roots, [one for folders in chosen for one in taken_from_project(folders, None)]


async def clear_owned_projects(user_id: str, *, account_gone: bool = False) -> int:
    """刪掉這個使用者擁有的專案列（``clear_projects_owned_by``）、停掉它們的指令、盡力清 HOME.

    先記下有哪些專案、在哪裡；讀不到就不刪，刪了就停不到還在跑的指令。帳號已經刪掉的
    （``account_gone``）照樣刪列：他和他的靈魂的指令那時就停了，留著的也沒有人能再清一次。
    """
    try:
        roots, taken = await _projects_of(user_id) if user_id else ({}, [])
    except Exception:
        if not account_gone:
            raise
        logger.exception("Could not read where the projects of deleted user %s were", user_id)
        roots, taken = {}, []
    cleared = await session_service.clear_projects_owned_by(user_id)
    look_again_soon(taken)  # 在他電腦上跑的（ADR-0378）
    await project_deleted(roots)
    if account_gone:
        async with get_async_db() as db:
            await folder_owners_db.forget_person(db, user_id)
            await db.commit()
    return cleared


async def project_deleted(roots: Mapping[str, str | None]) -> None:
    """專案列刪掉之後（專案編號 → 根目錄）：停掉它們的指令，再清專用空間的 HOME.

    專用空間以外的專案，指令從個人空間開始跑、沒有專案資料夾可以認，所以照專案編號停（ADR-0363）。
    """
    await running_commands.stop({project_scope_id(project_id) for project_id in roots})
    await forget_bindings(roots.values())

"""專案頁「建一個新資料夾」（ADR-0395）：在專用空間建一層資料夾，並登記成專案.

之後別的入口也用 ``check`` 與 ``create``。呼叫端要負責兩件事：``owner`` 是按下按鈕的那個人；先
``check``、再做當下驗證，最後才 ``create``（名稱重複、執行器沒開，不用先驗證才知道）。

- 只有人類；一次只建一層，不給模式、不改擁有者：和 ``docker compose exec touka-proxy mkdir`` 一樣。
- 已經有同名的東西就請人換一個，不跟過去、不改動；建好之後失敗只收回空的，永遠不遞迴刪。
- 沒有再做一次一般帳號登記時的根目錄檢查：位置是這裡算的，一定在工作區裡；名稱擋掉了 Touka 自己的
  目錄名；清 HOME 前又對每個人用同一套固定規則看過一次。讓呼叫端自己給路徑的話，這個理由就不成立。
"""

from __future__ import annotations

import errno
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from src.core.exceptions import ErrorCode, ToukaException
from src.models.projects import NewFolderState, NotCreated, ProjectCreated, ProjectModel
from src.services import project_workspaces
from src.services.autonomy import autonomy_service
from src.services.isolation import project_binding
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.status import isolation_monitor
from src.services.resource_manager import resource_manager
from src.utils.isolation_policy import is_skill_segment

if TYPE_CHECKING:
    from pathlib import Path

    from src.models.identity import AgentIdentity
    from src.models.projects import NewFolderProject

logger = logging.getLogger(__name__)

BAD_NAME: Final = "new_folder_name"
_WHY: Final = {
    errno.EROFS: NotCreated.NOT_WRITABLE,
    errno.EACCES: NotCreated.NOT_WRITABLE,
    errno.EPERM: NotCreated.NOT_WRITABLE,
    errno.ENOSPC: NotCreated.FULL,
    errno.EDQUOT: NotCreated.FULL,
}


@dataclass(frozen=True)
class NewFolder:
    """同一個資料夾的兩種寫法：``written`` 是登記用的（工作區根的寫法，可能是主機上的路徑）.

    ``path`` 是這個行程裡真正的位置，建、看、收回都用它。
    """

    written: str
    path: Path


def _refused(why: NotCreated) -> ToukaException:
    return ToukaException(ErrorCode.PROJECT_FOLDER_NOT_CREATED, reason=why.value)


async def _space() -> tuple[str, Path] | NotCreated:
    """專用空間（登記的寫法、真正的位置）；現在不能建就是原因。只看、不寫，也不問執行器."""
    if not autonomy_service.relaxations().new_project_folder:
        return NotCreated.SWITCHED_OFF
    written, anchor = await project_binding.space_to_register_under(), configured_projects_root()
    if written is None or anchor is None:
        return NotCreated.NO_SPACE
    try:
        usable = resource_manager.can_write_dir(anchor)
    except OSError as exc:  # 上一層進不去、磁碟讀不到：連是不是資料夾都問不到
        logger.warning("The project space could not be looked at: %s", exc)
        usable = False
    return (written, anchor) if usable else NotCreated.NOT_WRITABLE


async def state() -> NewFolderState:
    """專案頁一打開就要知道能不能建、不能是為什麼."""
    found = await _space()
    why = found if isinstance(found, NotCreated) else None
    return NewFolderState(available=why is None, reason=why)


async def check(folder: str) -> NewFolder:
    """這個名稱現在建不建得了；不行就丟出原因，什麼都沒做."""
    found = await _space()
    if isinstance(found, NotCreated):
        raise _refused(found)
    if not is_skill_segment(folder):
        raise ToukaException(ErrorCode.VALIDATION_ERROR, reason=BAD_NAME)
    written, anchor = found
    try:
        there = {name.casefold() for name in resource_manager.list_child_names(anchor)}
    except OSError as exc:  # 列不完：不能說沒有同名的
        logger.warning("The project space could not be listed: %s", exc)
        raise _refused(NotCreated.NOT_WRITABLE) from exc
    if folder.casefold() in there:
        raise ToukaException(ErrorCode.PROJECT_FOLDER_EXISTS)
    new = NewFolder(f"{written}/{folder}", anchor / folder)
    try:
        await project_binding.refuse_if_bound(new.written)
    except project_binding.BindingRefusedError as exc:
        raise project_binding.as_touka_error(exc) from exc
    await isolation_monitor.ensure_ready()
    if issue := isolation_monitor.dedicated_executor_issue():
        raise ToukaException(ErrorCode.PROJECT_HOME_NOT_CLEARED, reason=issue)
    return new


def make_folder(path: Path) -> None:
    """建這一層；已經有任何東西（含斷掉的連結）就拒絕."""
    try:
        resource_manager.make_dir(path, parents=False, exist_ok=False)
    except FileExistsError as exc:
        raise ToukaException(ErrorCode.PROJECT_FOLDER_EXISTS) from exc
    except OSError as exc:
        logger.warning("Project folder %s was not made: %s", path.name, exc)
        raise _refused(_WHY.get(exc.errno, NotCreated.FAILED)) from exc


async def create(owner: AgentIdentity, wanted: NewFolderProject) -> ProjectCreated:
    """建資料夾、清掉同名的舊 HOME、登記；失敗就收回."""
    if not owner.is_human:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    async with project_binding.binding_lock:
        new = await check(wanted.folder)  # 等驗證、等鎖的時候可能變了
        make_folder(new.path)
        project = ProjectModel(
            id=f"proj-{uuid.uuid4()}", name=wanted.name, root_path=new.written,
            description=wanted.description,
        )  # fmt: skip
        try:
            await project_binding.prepare_binding(project.id, new.written, None)
            await project_workspaces.write_project(project, owner, None)
        except Exception as exc:
            await _take_back(new)
            if isinstance(exc, project_binding.BindingRefusedError):
                raise project_binding.as_touka_error(exc) from exc
            raise
    logger.warning(
        "AUDIT: %s made project folder %s as project %s", owner.agent_id, wanted.folder, project.id
    )
    return ProjectCreated(project_id=project.id, root_path=new.written)


async def _take_back(new: NewFolder) -> None:
    """登記裡確定沒有它才收回空的；收不回只記 log，不蓋掉原本的錯誤."""
    try:
        if not await project_binding.is_bound(new.written):
            resource_manager.remove_empty_dir(new.path)
    except Exception:
        logger.exception("New project folder %s was left behind", new.path.name)

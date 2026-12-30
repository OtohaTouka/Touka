"""設定頁：每個開放的資料夾給哪些靈魂用（ADR-0376）.

給靈魂要對上小幫手新鮮的回報；拿掉不用（只會變窄），先存名單，再停掉它在那裡跑的、收回等人按的。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.models.environment import ChangedBy, ChangeKind
from src.models.local_folder_souls import (
    LocalFolderPage,
    LocalFolderRemembered,
    LocalFolderSoulsResult,
    LocalFolderView,
    LocalSoulChoice,
)
from src.services.authorization_gateway import souls_of_others
from src.services.environment_record import get_environment_record
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_access import open_folders
from src.services.local_folder_recheck import Taken, look_again, look_again_soon
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.local_workspace_wishes import get_local_workspace_wishes
from src.services.soul_service import soul_service
from src.utils import soul_io
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.soul_tool_selection import ToolSelection

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from src.models.local_bridge import LocalFolderList
    from src.models.local_folder_souls import LocalFolderProject

logger = logging.getLogger(__name__)

LOCAL_TOOLS = ("local_files", LOCAL_TERMINAL_TOOL)


def _choice(soul: str, *, shared: bool) -> LocalSoulChoice:
    """設定讀不出來的靈魂照樣列（列工具時也當成沒有另外勾選）."""
    config: dict[str, Any] = {}
    try:
        config = soul_service.get_soul_config(soul)
    except Exception:
        logger.exception("The settings of %s could not be read", soul)
    ticked = config.get("enabled_tools")
    selection = ToolSelection.parse(ticked or [])
    return LocalSoulChoice(
        id=soul,
        shared=shared,
        missing_tools=[t for t in LOCAL_TOOLS if ticked and not selection.selects(t)],
    )


def folder_page(
    person: str, listed: LocalFolderList, using: Mapping[str, list[LocalFolderProject]] | None
) -> LocalFolderPage:
    """設定頁看的；清單上沒有的也列（沒有開放、沒有回報），才看得到還記得給誰、可以清掉.

    ``listed`` 由呼叫端在事件迴圈上取：通道沒有鎖，這裡讀檔、可以放到執行緒。
    ``using``：哪些專案在用（路徑的指紋 → 專案），讀不到是 ``None``。
    """
    store, projects = get_local_folder_souls(), using or {}
    kept = {entry.key: entry for entry in store.entries(person)}
    folders = None
    if listed.folders is not None:
        folders = []
        for one in listed.folders:
            entry = kept.pop(folder_key(one.path), None)
            folders.append(
                LocalFolderView(
                    **one.model_dump(),
                    id=folder_key(one.path),
                    souls=entry.souls if entry is not None else [],
                    projects=projects.get(folder_key(one.path), []),
                )
            )
    others = souls_of_others(person)
    return LocalFolderPage(
        **listed.model_dump(exclude={"folders"}),
        folders=folders,
        remembered=[
            LocalFolderRemembered(
                id=one.key, name=one.name, souls=one.souls, projects=projects.get(one.key, [])
            )
            for one in kept.values()
        ],
        choices=[_choice(s, shared=s in others) for s in sorted(soul_io.list_soul_ids())],
        souls_unreadable=store.unreadable,
        projects_unread=using is None,
    )


def check_souls(person: str, souls: Iterable[str]) -> None:
    """都還在、都沒有別的擁有者，才挑得到."""
    if not set(souls) <= set(soul_io.list_soul_ids()) - souls_of_others(person):
        raise ToukaException(ErrorCode.LOCAL_HELPER_SOUL_NOT_ALLOWED)


async def let_use(
    person: str, folder: str, souls: list[str], check: Callable[[], None] = lambda: None
) -> None:
    """讓這些靈魂也能用這個資料夾。``check`` 也在存的那一刻叫，不行就丟例外."""

    def name_now() -> str:
        """這個資料夾現在的開放名稱；沒有開放就拒絕."""
        for one in open_folders() or []:
            if folder_key(one.path) == folder:
                return one.name
        raise ToukaException(ErrorCode.LOCAL_HELPER_FOLDER_NOT_LISTED)

    def still_allowed() -> None:
        """輪到它存的那一刻再看：等的時候可能換了配對、拿掉了資料夾、靈魂多了擁有者或刪掉了."""
        pairing = get_local_pairing_store().current()
        if pairing is None or pairing.human_id != person:
            raise ToukaException(ErrorCode.LOCAL_HELPER_PAIRING_CHANGED)
        check_souls(person, souls)
        name_now()
        check()
        get_environment_record().mark(person, ChangeKind.GIVEN, ChangedBy.USER)

    await get_local_folder_souls().add(person, folder, name_now(), souls, still_allowed)
    await get_environment_record().look()


async def take_away(person: str, folder: str, souls: Iterable[str]) -> LocalFolderSoulsResult:
    """拿掉這些靈魂；回還有幾個程式沒確認停下來，和看不看得到小幫手在跑什麼."""
    store = get_local_folder_souls()
    name = next((one.name for one in store.entries(person) if one.key == folder), "")
    get_environment_record().mark(person, ChangeKind.GIVEN, ChangedBy.USER)
    gone = await store.drop(person, folder, souls)
    left = await look_again([Taken(person, folder, name, frozenset(gone))] if gone else [])
    await get_environment_record().look()
    return LocalFolderSoulsResult(still_stopping=left.still_stopping, unseen=left.unseen)


async def forget_shared() -> None:
    """靈魂多了別的擁有者：從名單拿掉，之後要重新挑（本來就馬上不能用了）.

    人已經改好了，這裡不成只記錄：每次呼叫都會再查有沒有別的擁有者（已經在等人按的那一張除外）。
    沒挑過、靠專案用的靈魂也算，不管在哪個資料夾：Touka 重開過就只剩小幫手的回報認得它。
    """
    pairing = get_local_pairing_store().current()
    if pairing is None or pairing.human_id is None:
        return
    person, store, shared = pairing.human_id, get_local_folder_souls(), frozenset()
    get_environment_record().mark(person, ChangeKind.GIVEN, ChangedBy.TOUKA)
    try:
        shared = frozenset(await asyncio.to_thread(souls_of_others, person))
        # 等開放的還沒寫進名單檔，不能只看檔案裡有沒有
        get_local_workspace_wishes().forget_souls(shared)
        if any(shared.intersection(entry.souls) for entry in store.entries(person)):
            await store.forget_souls(shared)
    except Exception:
        logger.exception("Souls with another owner were not removed from the local folders")
    look_again_soon([Taken(person, None, "", shared)] if shared else [])
    await get_environment_record().look()

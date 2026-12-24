"""設定頁：每個開放的資料夾給哪些靈魂用（ADR-0376）.

給靈魂要對上小幫手新鮮的回報；拿掉不用（只會變窄），先存名單，再停掉它在那裡跑的、收回等人按的。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_folder_souls import (
    LocalFolderPage,
    LocalFolderRemembered,
    LocalFolderSoulsResult,
    LocalFolderView,
    LocalSoulChoice,
)
from src.services.authorization_gateway import souls_of_others
from src.services.local_bridge import get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_execution import shown_name
from src.services.local_folder_access import open_folders
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.local_runs import FolderGone, get_local_runs
from src.services.soul_service import soul_service
from src.utils import soul_io
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.soul_tool_selection import ToolSelection

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.models.local_bridge import LocalFolderList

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


def folder_page(person: str, listed: LocalFolderList) -> LocalFolderPage:
    """設定頁看的；清單上沒有的也列（沒有開放、沒有回報），才看得到還記得給誰、可以清掉.

    ``listed`` 由呼叫端在事件迴圈上取：通道沒有鎖，這裡讀檔、可以放到執行緒。
    """
    store = get_local_folder_souls()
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
                )
            )
    others = souls_of_others(person)
    return LocalFolderPage(
        **listed.model_dump(exclude={"folders"}),
        folders=folders,
        remembered=[
            LocalFolderRemembered(id=entry.key, name=entry.name, souls=entry.souls)
            for entry in kept.values()
        ],
        choices=[_choice(s, shared=s in others) for s in sorted(soul_io.list_soul_ids())],
        souls_unreadable=store.unreadable,
    )


async def let_use(person: str, folder: str, souls: list[str]) -> None:
    """讓這些靈魂也能用這個資料夾."""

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
        if not set(souls) <= set(soul_io.list_soul_ids()) - souls_of_others(person):
            raise ToukaException(ErrorCode.LOCAL_HELPER_SOUL_NOT_ALLOWED)
        name_now()

    await get_local_folder_souls().add(person, folder, name_now(), souls, still_allowed)


async def take_away(
    person: str, generation: int, folder: str, souls: Iterable[str]
) -> LocalFolderSoulsResult:
    """拿掉這些靈魂；回還有幾個程式沒確認停下來，和看不看得到小幫手在跑什麼."""
    store, bridge = get_local_folder_souls(), get_local_bridge()
    named = [entry.name for entry in store.entries(person) if entry.key == folder]
    # 開放名稱改過時，回報裡的是現在的名稱
    listed = [one for one in open_folders() or [] if folder_key(one.path) == folder]
    named += [one.name for one in listed]
    gone = await store.drop(person, folder, souls)
    bridge.withdraw_refused()
    if not gone:
        return LocalFolderSoulsResult()
    shown = frozenset(shown_name(soul, "-") for soul in gone)
    names = frozenset(name.casefold() for name in named)
    left = await get_local_runs().stop_refused(person, generation, FolderGone(names, shown))
    runs = not listed or listed[0].executable
    return LocalFolderSoulsResult(
        still_stopping=left, unseen=runs and bridge.run_list().running is None
    )


async def forget_shared() -> None:
    """靈魂多了別的擁有者：從名單拿掉，之後要重新挑（本來就馬上不能用了）.

    人已經改好了，這裡不成只記錄：每次呼叫都會再查有沒有別的擁有者（已經在等人按的那一張除外）。
    """
    pairing = get_local_pairing_store().current()
    if pairing is None or pairing.human_id is None:
        return
    person, store = pairing.human_id, get_local_folder_souls()
    souls = {soul for entry in store.entries(person) for soul in entry.souls}
    try:
        shared = souls & await asyncio.to_thread(souls_of_others, person)
        if shared:
            await store.forget_souls(shared)
    except Exception:
        logger.exception("Souls with another owner were not removed from the local folders")
    get_local_bridge().withdraw_refused()

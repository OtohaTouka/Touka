"""設定頁：每個開放的資料夾給哪些靈魂用（ADR-0375）.

給靈魂要對上小幫手新鮮的回報；拿掉不用（只會變窄），先存名單，再停掉它在那裡跑的、收回等人按的。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.local_folder_souls import (
    LocalFolderPage,
    LocalFolderRemembered,
    LocalFolderView,
    LocalSoulChoice,
)
from src.services.authorization_gateway import has_another_owner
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


def _choice(person: str, soul: str) -> LocalSoulChoice:
    """設定讀不出來的靈魂照樣列（列工具時也當成沒有另外勾選）."""
    config: dict[str, Any] = {}
    try:
        config = soul_service.get_soul_data(soul)[1]
    except Exception:
        logger.exception("The settings of %s could not be read", soul)
    ticked = config.get("enabled_tools")
    selection = ToolSelection.parse(ticked or [])
    return LocalSoulChoice(
        id=soul,
        shared=has_another_owner(AgentIdentity(agent_id=soul), person),
        missing_tools=[t for t in LOCAL_TOOLS if ticked and not selection.selects(t)],
    )


def folder_page(person: str, listed: LocalFolderList) -> LocalFolderPage:
    """設定頁看的；現在沒有開放的也列，才看得到還記得給誰、可以清掉.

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
    # 有省略的時候，沒列出來的可能其實開著：不說成沒有開放
    settled = folders is not None and not listed.omitted
    return LocalFolderPage(
        **listed.model_dump(exclude={"folders"}),
        folders=folders,
        remembered=[
            LocalFolderRemembered(id=entry.key, name=entry.name, souls=entry.souls)
            for entry in kept.values()
        ]
        if settled
        else [],
        choices=[_choice(person, soul) for soul in sorted(soul_io.list_soul_ids())],
        souls_unreadable=store.unreadable,
    )


async def let_use(person: str, folder: str, souls: list[str]) -> None:
    """讓這些靈魂也能用這個資料夾."""
    entry = next((one for one in open_folders() or [] if folder_key(one.path) == folder), None)
    if entry is None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_FOLDER_NOT_LISTED)
    known = set(soul_io.list_soul_ids())
    for soul in souls:
        if soul not in known or has_another_owner(AgentIdentity(agent_id=soul), person):
            raise ToukaException(ErrorCode.LOCAL_HELPER_SOUL_NOT_ALLOWED)
    await get_local_folder_souls().add(person, folder, entry.name, souls)


async def take_away(
    person: str, generation: int, folder: str, souls: Iterable[str] | None
) -> int:
    """拿掉這些靈魂（``None`` 是整個資料夾）；回還有幾個程式沒確認停下來."""
    store = get_local_folder_souls()
    named = [entry.name for entry in store.entries(person) if entry.key == folder]
    # 開放名稱改過時，回報裡的是現在的名稱
    named += [one.name for one in open_folders() or [] if folder_key(one.path) == folder]
    gone = await store.remove(person, folder, souls)
    get_local_bridge().withdraw_refused()
    if not gone:
        return 0
    shown = frozenset(shown_name(soul, "-") for soul in gone)
    names = frozenset(name.casefold() for name in named)
    return await get_local_runs().stop_refused(person, generation, FolderGone(names, shown))


async def forget_shared() -> None:
    """靈魂多了別的擁有者：從名單拿掉，之後要重新挑（本來就馬上不能用了）.

    人已經改好了，這裡不成只記錄：每次使用都會再查有沒有別的擁有者。
    """
    pairing = get_local_pairing_store().current()
    if pairing is None or pairing.human_id is None:
        return
    person, store = pairing.human_id, get_local_folder_souls()
    souls = {soul for entry in store.entries(person) for soul in entry.souls}
    shared = [s for s in souls if has_another_owner(AgentIdentity(agent_id=s), person)]
    try:
        if shared:
            await store.forget_souls(shared)
    except ToukaException:
        logger.exception("Souls with another owner were not removed from the local folders")
    get_local_bridge().withdraw_refused()

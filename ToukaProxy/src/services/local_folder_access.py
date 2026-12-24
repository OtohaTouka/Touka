"""這個靈魂現在能用電腦上的哪些資料夾（ADR-0376）：小幫手新鮮的回報，對上使用者挑的名單.

列工具、每次執行、開始跑程式前最後一次、人核准搬移清單之後都問這裡，不各寫一份。只看路徑的指紋和
名單，不改變小幫手自己的檢查：資料夾開不開放、能不能寫，仍然由它決定。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.core.exceptions import ErrorCode, ToukaException
from src.services import tool_errors
from src.services.local_bridge import get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.utils.local_bridge_gate import (
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_PROGRAMS_ONLY,
    AVAILABILITY_SEE_HELPER,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from src.models.identity import AgentIdentity
    from src.models.local_bridge import LocalFolderEntry, LocalPairingRecord

NO_REPORT: Final = tool_errors.build_tool_error(
    tool_errors.UPSTREAM_ERROR,
    "The local helper has not told Touka which folders are open yet, so nothing was done.",
    suggestion="Try again in a moment. If it keeps happening, tell the user to look at the helper.",
    reason="folders_unknown",
)
SEE_HELPER: Final = tool_errors.build_tool_error(
    tool_errors.PERMISSION_DENIED,
    "The folder on the user's computer cannot be used right now: it is paused, or the local "
    "helper left it out of its list.",
    suggestion="Ask the user to look at the local helper's main window; it says why. Do not try "
    "another way.",
    reason="folder_paused",
)
_LEFT_OUT: Final = (
    " The local helper left some open folders out of its list, and this may be one of them: its "
    "main window says why."
)


def pairing_of(admin: AgentIdentity) -> LocalPairingRecord:
    """配對紀錄，而且這個人就是產生配對碼的那位（ADR-0312 決定 5）。

    人和鑰匙只讀這一次，不會一個來自舊配對、一個來自新配對。
    """
    record = get_local_pairing_store().current()
    if record is None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_NOT_PAIRED)
    if record.human_id != admin.agent_id:
        raise ToukaException(ErrorCode.LOCAL_HELPER_NOT_PAIRED_HUMAN)
    if get_local_bridge().generation not in (None, record.generation):
        # 新的配對剛寫進檔案，記憶體裡還是上一個人的：不能給他看，也不能替他停
        raise ToukaException(ErrorCode.LOCAL_HELPER_PAIRING_CHANGED)
    return record


@dataclass(frozen=True)
class FolderPass:
    """一次呼叫用到的資料夾。每次呼叫都重看：配對的人沒換，而且名單上還有這個靈魂."""

    person: str
    soul: str
    keys: tuple[str, ...]

    def __call__(self) -> bool:
        """``LocalBridge.submit`` 的 ``guard``；不能等別的."""
        pairing = get_local_pairing_store().current()
        return (
            pairing is not None
            and pairing.human_id == self.person
            and get_local_folder_souls().allows(self.person, self.soul, *self.keys)
        )


def pass_for(person: str, soul: str, folders: Iterable[LocalFolderEntry]) -> FolderPass:
    """這幾個資料夾的通行證."""
    return FolderPass(person, soul, tuple(folder_key(one.path) for one in folders))


def open_folders() -> list[LocalFolderEntry] | None:
    """小幫手現在開放的；離線、還沒回報、太久沒回報是 ``None``，不能當成一個都沒有."""
    return get_local_bridge().folder_list().folders


def folders_for(person: str, soul: str) -> list[LocalFolderEntry] | None:
    """開放中、而且名單上有這個靈魂的；沒有新鮮的回報是 ``None``."""
    folders = open_folders()
    if folders is None:
        return None
    mine = get_local_folder_souls().folders_of(person, soul)
    return [one for one in folders if folder_key(one.path) in mine]


def by_name(folders: Iterable[LocalFolderEntry], name: str) -> LocalFolderEntry | None:
    """用開放名稱找，不分大小寫，和小幫手同一套."""
    return next((one for one in folders if one.name.casefold() == name.casefold()), None)


def not_open(message: str, folders: Iterable[LocalFolderEntry]) -> str:
    """沒有開放、和沒有給這個靈魂，說法一樣；只列它能用的."""
    return tool_errors.build_tool_error(
        tool_errors.RESOURCE_NOT_FOUND,
        message + (_LEFT_OUT if get_local_bridge().folder_list().omitted else ""),
        suggestion="Use one of open_folders. The user picks which souls may use a folder in "
        "Touka's settings, under 本機小幫手.",
        open_folders=[one.name for one in folders],
    )


def pass_for_files(person: str, soul: str, args: Mapping[str, Any]) -> FolderPass | str | None:
    """``local_files`` 這次碰到的每一個資料夾；不能用就回給模型看的錯誤.

    搬移清單的來源與目的地都算。沒有指名資料夾（列出全部）是 ``None``，回來的再用 ``only_mine`` 濾。
    """
    folders = folders_for(person, soul)
    if folders is None:
        return NO_REPORT
    named = [args, *(args.get("items") or [])]
    paths = [str(one[at]) for one in named for at in ("path", "to") if one.get(at) is not None]
    used = []
    for name in dict.fromkeys(path.split("/", 1)[0] for path in paths):
        folder = by_name(folders, name)
        if folder is None or folder.executable:
            message = "No folder with that name is open to this soul for files."
            if folder is not None:
                message = "That folder runs programs, so only local_terminal can read it."
            return not_open(message, [one for one in folders if not one.executable])
        if not folder.usable:
            return SEE_HELPER
        used.append(folder)
    return pass_for(person, soul, used) if used else None


def only_mine(person: str, soul: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """列出全部開放的資料夾時，只留這個靈魂能用的."""
    mine = folders_for(person, soul) or []
    roots = [one for one in data.get("roots") or [] if by_name(mine, str(one.get("name")))]
    return {**data, "roots": roots}


def _without_report(person: str, soul: str) -> str:
    """回報還沒到：挑過它就先列工具，執行時再請它稍等，不說成沒有資料夾."""
    chosen = get_local_folder_souls().folders_of(person, soul)
    return AVAILABILITY_OFFERED if chosen else AVAILABILITY_NOT_CHOSEN


def _nothing_for(person: str, soul: str, others: list[LocalFolderEntry]) -> str:
    """它一個都沒有。給它的可能就是小幫手沒列出來的那個：那時不叫人去勾、去開放."""
    listed = get_local_bridge().folder_list()
    given = get_local_folder_souls().folders_of(person, soul)
    unlisted = given - {folder_key(one.path) for one in listed.folders or []}
    if listed.omitted and (unlisted or not others):
        return AVAILABILITY_SEE_HELPER
    return AVAILABILITY_NOT_CHOSEN if others else AVAILABILITY_NO_FOLDER


def files_state(identity: AgentIdentity, person: str) -> str:
    """``local_files`` 有沒有資料夾可用."""
    folders = folders_for(person, identity.agent_id)
    if folders is None:
        return _without_report(person, identity.agent_id)
    if any(not one.executable for one in folders):
        return AVAILABILITY_OFFERED
    if folders:
        return AVAILABILITY_PROGRAMS_ONLY
    return _nothing_for(person, identity.agent_id, open_folders() or [])


def programs_state(identity: AgentIdentity, person: str) -> str:
    """``local_terminal`` 有沒有資料夾可用."""
    folders = folders_for(person, identity.agent_id)
    if folders is None:
        return _without_report(person, identity.agent_id)
    mine = [one for one in folders if one.executable]
    if any(one.usable for one in mine):
        return AVAILABILITY_OFFERED
    if mine:
        return AVAILABILITY_SEE_HELPER
    others = [one for one in open_folders() or [] if one.executable]
    return _nothing_for(person, identity.agent_id, others)

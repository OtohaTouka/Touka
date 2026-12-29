"""這個靈魂現在能用電腦上的哪些資料夾（ADR-0376、ADR-0378）.

小幫手新鮮的回報，對上兩種依據：使用者挑給它的名單；它在專案主人自己的專案對話裡時，那個專案選的
資料夾。依據只在 ``basis_of`` 算。列工具、每次執行、開始跑程式前最後一次、人核准搬移清單之後都問
這裡，不各寫一份。只看路徑的指紋，不改變小幫手自己的檢查：資料夾開不開放、能不能寫，仍然由它決定。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Any, Final

from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_bridge import (
    LocalJobResult,
    helper_is_always_online,
    helper_shows_program_folders,
)
from src.services import tool_errors
from src.services.authorization_gateway import souls_of_others
from src.services.local_bridge import CODE_FOLDER_UNCLEAR, get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_bridge_results import failure_text
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.project_place import folders_of
from src.utils import soul_io
from src.utils.async_db import PLACEHOLDER_PROJECT_ID, conversation_project
from src.utils.local_bridge_gate import (
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_PROGRAMS_ONLY,
    AVAILABILITY_SEE_HELPER,
    MayUse,
    ask_again,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from src.models.identity import AgentIdentity
    from src.models.local_bridge import LocalFolderSeen, LocalPairingRecord
    from src.models.project_local_folders import ProjectFolders
    from src.utils.local_bridge_gate import Asker

logger = logging.getLogger(__name__)

# 這一輪列工具時問到的 ``Basis``，沒有問是 ``None``：附名單用同一份。執行時不看它，一律重新問
LOCAL_BASIS_KEY: Final = "local_folder_basis"
# 資料庫剛好忙：沒有做，稍後再試。不說成沒有這個資料夾
UNCLEAR: Final = failure_text(LocalJobResult(status="error", code=CODE_FOLDER_UNCLEAR))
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
VIEW_ONLY: Final = tool_errors.build_tool_error(
    tool_errors.PERMISSION_DENIED,
    "local_files can only list and read that folder, because programs run there. Nothing was "
    "changed.",
    suggestion="Change files there by running a program with local_terminal. If you do not have "
    "that tool this turn, do not try another way: tell the user, who can start a lease from the "
    "local helper's tray icon, or tick local_terminal for this soul.",
    reason="folder_view_only",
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


class Seen:
    """這一次問的時候讀過的，同一段對話、同一個人只讀一次。呼叫端明著傳，用完就丟."""

    def __init__(self) -> None:
        self._projects: dict[Asker, ProjectFolders | None] = {}
        self._souls: dict[str, frozenset[str]] = {}

    def project(self, asker: Asker) -> ProjectFolders | None:
        """這段對話的專案選的資料夾：對話、專案、清單都要是這個人的。讀不到丟例外."""
        if asker not in self._projects:
            self._projects[asker] = _project_of(asker)
        return self._projects[asker]

    def only_theirs(self, asker: Asker) -> bool:
        """靈魂還在，而且沒有別的擁有者：他看得到這個靈魂的對話和記憶."""
        if asker.person not in self._souls:
            others = souls_of_others(asker.person)
            self._souls[asker.person] = frozenset(soul_io.list_soul_ids()) - others
        return asker.soul in self._souls[asker.person]


def _project_of(asker: Asker) -> ProjectFolders | None:
    row = conversation_project(asker.conversation)
    if row is None or row["project_id"] == PLACEHOLDER_PROJECT_ID:
        return None
    if row["talker"] != asker.person or row["project_owner"] != asker.person:
        return None
    folders = folders_of(row["project_id"], row)
    return folders if folders is not None and folders.person == asker.person else None


@dataclass(frozen=True)
class Basis:
    """憑什麼能用，都是路徑的指紋；不看小幫手開不開放。``unsure``：有一種現在讀不到."""

    own: frozenset[str]
    project: tuple[str, ...]
    main: str | None
    unsure: bool

    @property
    def keys(self) -> frozenset[str]:
        """兩種加起來."""
        return self.own.union(self.project)


def basis_of(asker: Asker, seen: Seen | None = None, *, enough: Collection[str] = ()) -> Basis:
    """這個靈魂替這個人問。``enough`` 是要用的那幾個：名單上都有就不用查專案.

    讀的時候出任何錯都是不知道。例外不能丟出去：通道裡的工作會不見，人剛按的核准會作廢。
    """
    own = get_local_folder_souls().folders_of(asker.person, asker.soul)
    unsure, project = own is None, None
    if asker.conversation and not (enough and own is not None and own.issuperset(enough)):
        seen = seen or Seen()
        try:
            project = seen.project(asker)
            if project is not None and not seen.only_theirs(asker):
                project = None
        except Exception:
            logger.warning("Could not read what this conversation's project uses", exc_info=True)
            unsure, project = True, None
    return Basis(
        own=own or frozenset(),
        project=tuple(one.key for one in project.folders) if project is not None else (),
        main=project.main if project is not None else None,
        unsure=unsure,
    )


async def basis_ready(asker: Asker) -> Basis:
    """同上，讀不到時稍等再問；等完還是讀不到，照樣帶著 ``unsure``."""
    return await ask_again(lambda: basis_of(asker), lambda basis: not basis.unsure)


@dataclass(frozen=True)
class FolderPass:
    """一次呼叫用到的資料夾。每次呼叫都重看：配對的人沒換，而且每一個都還有依據."""

    asker: Asker
    keys: tuple[str, ...]

    def __call__(self, seen: Seen | None = None) -> MayUse:
        """``LocalBridge.submit`` 的 ``guard``；不能等別的."""
        pairing = get_local_pairing_store().current()
        if pairing is None or pairing.human_id != self.asker.person or not self.keys:
            return MayUse.NO
        basis = basis_of(self.asker, seen, enough=self.keys)
        if basis.keys.issuperset(self.keys):
            return MayUse.YES
        return MayUse.UNKNOWN if basis.unsure else MayUse.NO


def pass_for(asker: Asker, folders: Iterable[LocalFolderSeen]) -> FolderPass:
    """這幾個資料夾的通行證."""
    return FolderPass(asker, tuple(folder_key(one.path) for one in folders))


def open_folders() -> list[LocalFolderSeen] | None:
    """小幫手現在開放的；離線、還沒回報、太久沒回報是 ``None``，不能當成一個都沒有."""
    return get_local_bridge().folder_list().folders


class Source(IntEnum):
    """憑哪一種；兩種都有的算專案的。值越小越前面."""

    PROJECT_MAIN = 1
    PROJECT = 2
    OWN = 3


@dataclass(frozen=True)
class Mine:
    """現在開放、而且這個靈魂能用的。``unsure``：有一種依據現在讀不到，可能沒列全."""

    folders: list[tuple[LocalFolderSeen, Source]]
    unsure: bool

    @property
    def entries(self) -> list[LocalFolderSeen]:
        """只要資料夾，專案的在前面."""
        return [one for one, _source in self.folders]


def _mine(folders: Iterable[LocalFolderSeen], basis: Basis) -> Mine:
    given = []
    for one in folders:
        key = folder_key(one.path)
        if key in basis.project:
            given.append((one, Source.PROJECT_MAIN if key == basis.main else Source.PROJECT))
        elif key in basis.own:
            given.append((one, Source.OWN))
    return Mine(sorted(given, key=lambda one: one[1]), basis.unsure)


def folders_by(basis: Basis) -> Mine | None:
    """照已經問到的依據，現在能用的；沒有新鮮的回報是 ``None``."""
    folders = open_folders()
    return None if folders is None else _mine(folders, basis)


def folders_for(asker: Asker) -> Mine | None:
    """這個靈魂現在能用的；沒有新鮮的回報是 ``None``."""
    folders = open_folders()
    return None if folders is None else _mine(folders, basis_of(asker))


async def folders_ready(asker: Asker, names: Collection[str] = ()) -> Mine | None:
    """同上，讀不到時稍等再問。要用的（``names``）都找得到了就不等."""

    def enough(mine: Mine | None) -> bool:
        if mine is None or not mine.unsure:
            return True
        return bool(names) and all(by_name(mine.entries, name) for name in names)

    return await ask_again(lambda: folders_for(asker), enough)


def may_go_online(folder: LocalFolderSeen) -> bool | None:
    """裡面的程式能不能上網（ADR-0383）；小幫手沒說是 ``None``，還沒有這個設定的一律可以."""
    if folder.network is None and helper_is_always_online(get_local_bridge().helper_version):
        return True
    return folder.network


def network_now(path: str) -> bool | None:
    """這個位置現在能不能上網；沒說、讀不到是 ``None``."""
    return next((may_go_online(one) for one in open_folders() or [] if one.path == path), None)


def offline_now(path: str) -> bool:
    """小幫手確定說不能上網；沒說、讀不到都不算."""
    return network_now(path) is False


def by_name(folders: Iterable[LocalFolderSeen], name: str) -> LocalFolderSeen | None:
    """用開放名稱找，不分大小寫，和小幫手同一套."""
    return next((one for one in folders if one.name.casefold() == name.casefold()), None)


def can_look(folder: LocalFolderSeen) -> bool:
    """``local_files`` 看不看得到；可以跑程式的只能看，而且小幫手要夠新."""
    return not folder.executable or helper_shows_program_folders(get_local_bridge().helper_version)


def not_open(message: str, folders: Iterable[LocalFolderSeen]) -> str:
    """沒有開放、和沒有給這個靈魂，說法一樣；只列它能用的."""
    return tool_errors.build_tool_error(
        tool_errors.RESOURCE_NOT_FOUND,
        message + (_LEFT_OUT if get_local_bridge().folder_list().omitted else ""),
        suggestion="Use one of open_folders. The user picks which souls may use a folder in "
        "Touka's settings, under 本機小幫手, or adds the folder to this conversation's project.",
        open_folders=[one.name for one in folders],
    )


async def pass_for_files(
    asker: Asker, args: Mapping[str, Any], *, look: bool = False
) -> FolderPass | str | None:
    """``local_files`` 這次碰到的每一個資料夾；不能用就回給模型看的錯誤.

    搬移清單的來源與目的地都算。沒有指名資料夾（列出全部）是 ``None``，回來的再用 ``only_mine`` 濾。
    ``look`` 是只看不改；沒說的話，可以跑程式的資料夾一律不行。
    """
    named = [args, *(args.get("items") or [])]
    paths = [str(one[at]) for one in named for at in ("path", "to") if one.get(at) is not None]
    names = list(dict.fromkeys(path.split("/", 1)[0] for path in paths))
    if not names:
        return NO_REPORT if open_folders() is None else None
    mine = await folders_ready(asker, names)
    if mine is None:
        return NO_REPORT
    folders, used = mine.entries, []
    for name in names:
        folder = by_name(folders, name)
        if folder is None and mine.unsure:
            return UNCLEAR
        shown = folder is not None and can_look(folder)
        if folder is not None and folder.executable and shown and not look:
            return VIEW_ONLY
        if folder is None or not shown:
            message = "No folder with that name is open to this soul for files."
            if folder is not None:
                message = "That folder runs programs, so only local_terminal can read it."
            return not_open(
                message, [o for o in folders if (look and can_look(o)) or not o.executable]
            )
        if not folder.usable:
            return SEE_HELPER
        used.append(folder)
    return pass_for(asker, used)


async def only_mine(asker: Asker, data: Mapping[str, Any]) -> dict[str, Any]:
    """列出全部開放的資料夾時，只留這個靈魂能用的；可能沒列全時說出來."""
    mine = await folders_ready(asker)
    folders = mine.entries if mine is not None else []
    roots = [one for one in data.get("roots") or [] if by_name(folders, str(one.get("name")))]
    told = {"may_be_incomplete": True} if mine is not None and mine.unsure else {}
    return {**data, "roots": roots, **told}


def _nothing_for(basis: Basis, others: list[LocalFolderSeen]) -> str:
    """它一個都沒有。給它的可能就是小幫手沒列出來的那個：那時不叫人去勾、去開放."""
    listed = get_local_bridge().folder_list()
    unlisted = basis.keys - {folder_key(one.path) for one in listed.folders or []}
    if listed.omitted and (unlisted or not others):
        return AVAILABILITY_SEE_HELPER
    return AVAILABILITY_NOT_CHOSEN if others else AVAILABILITY_NO_FOLDER


def _state(asker: Asker, basis: Basis | None, *, programs: bool) -> str:
    """有沒有這一種資料夾可用。查不到時照樣列工具，執行時再查.

    ``basis`` 是剛替他等到的（``basis_ready``），只有列工具時給；沒給就現在問。
    """
    basis, opened = basis or basis_of(asker), open_folders()
    if opened is None:
        # 回報還沒到：給過它就先列，執行時再請它稍等，不說成沒有資料夾
        return AVAILABILITY_OFFERED if basis.keys or basis.unsure else AVAILABILITY_NOT_CHOSEN
    folders = _mine(opened, basis).entries
    right = [one for one in folders if (one.executable if programs else can_look(one))]
    if any(one.usable or not one.executable for one in right) or basis.unsure:
        return AVAILABILITY_OFFERED
    if right:
        return AVAILABILITY_SEE_HELPER
    if folders and not programs:
        return AVAILABILITY_PROGRAMS_ONLY
    return _nothing_for(basis, [one for one in opened if one.executable or not programs])


def files_state(asker: Asker, basis: Basis | None = None) -> str:
    """``local_files`` 有沒有資料夾可用."""
    return _state(asker, basis, programs=False)


def programs_state(asker: Asker, basis: Basis | None = None) -> str:
    """``local_terminal`` 有沒有資料夾可用."""
    return _state(asker, basis, programs=True)

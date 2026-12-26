"""電腦上的哪個資料夾給哪些靈魂用：名單檔的讀寫（ADR-0376）.

放在配對檔旁邊、另開一個檔：配對檔不收多出來的欄位，退回舊版會變成沒配對。每次都從磁碟讀，還原備份
馬上就算。

- 沒有紀錄＝誰都不能用。檔案不見、讀不懂、是別人配對時存的都一樣；讀不懂的不自動覆寫，人重新挑了
  才換新的。
- 磁碟讀不到（和讀不懂不同）時不能寫：會把沒看到的那些一起弄丟。問誰能用時是不知道：照樣不給用，
  但不當成被拿掉了（ADR-0378）。
"""

from __future__ import annotations

import hashlib
import logging
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final

from filelock import AsyncFileLock, Timeout  # noqa: FILELOCK_ASYNC_SSOT

from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_folder_souls import MAX_SOULS_PER_FOLDER, FolderSouls, FolderSoulsRecord
from src.services.local_workspace_wishes import get_local_workspace_wishes
from src.services.resource_manager import resource_manager
from src.utils.agent_spellings import legacy_spellings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

MAX_REMEMBERED_FOLDERS: Final = 1000
_LOCK_TIMEOUT_SECONDS: Final = 30


def folder_key(path: str) -> str:
    """路徑的指紋；大小寫不同是同一個資料夾，和小幫手的 ``exec_records`` 同一種算法."""
    return hashlib.sha256(path.casefold().encode("utf-8", "surrogatepass")).hexdigest()


class LocalFolderSoulsStore:
    """名單檔。``folders_of`` 是同步的：開始跑程式前的最後一次確認中間不能等別的."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._problem_noted = False

    def _file(self) -> Path:
        if self._path is not None:
            return self._path
        return Path(resource_manager.get_base_path()) / "local_bridge" / "folder_souls.json"

    def _load(self) -> FolderSoulsRecord | None:
        """沒有檔案是 ``None``；讀不懂丟 ``ValueError``，磁碟的錯照原樣丟."""
        path = self._file()
        if not resource_manager.exists(path):
            return None
        return FolderSoulsRecord.model_validate_json(resource_manager.read_file_text(path))

    def _read(self) -> FolderSoulsRecord | None:
        """讀不懂當成沒有；磁碟的錯照原樣丟."""
        try:
            record = self._load()
        except (OSError, ValueError) as exc:
            if not self._problem_noted:
                self._problem_noted = True
                logger.warning("The souls picked for local folders are unusable; none may use one")
            if isinstance(exc, OSError):
                raise
            return None
        self._problem_noted = False
        return record

    @property
    def unreadable(self) -> bool:
        """檔案在，但讀不出來或讀不懂."""
        try:
            self._load()
        except (OSError, ValueError):
            return True
        return False

    def entries(self, person: str) -> list[FolderSouls]:
        """這個人配對時挑過的每一個資料夾；讀不到當成沒有，要分的看 ``picked``."""
        return self.picked(person) or []

    def picked(self, person: str) -> list[FolderSouls] | None:
        """同上；磁碟剛好讀不到是 ``None``，不知道."""
        try:
            record = self._read()
        except OSError:
            return None
        return record.folders if _is_of(record, person) else []

    def folders_of(self, person: str, soul: str) -> frozenset[str] | None:
        """這個靈魂能用的資料夾；磁碟剛好讀不到是 ``None``."""
        picked = self.picked(person)
        if picked is None:
            return None
        return frozenset(entry.key for entry in picked if soul in entry.souls)

    async def _change(
        self, change: Callable[[FolderSoulsRecord | None], FolderSoulsRecord | None]
    ) -> None:
        """鎖內讀、改、寫；``change`` 回 ``None`` 是不用寫。存不成丟 ``SOULS_NOT_SAVED``."""
        path = self._file()
        try:
            resource_manager.make_dir(path.parent)
            async with AsyncFileLock(f"{path}.lock", timeout=_LOCK_TIMEOUT_SECONDS):
                try:
                    record = self._load()
                except ValueError:
                    record = None
                changed = change(record)
                if changed is not None:
                    resource_manager.write_json(path, changed.model_dump())
        except (OSError, Timeout) as exc:
            logger.exception("The list of souls for local folders was not saved")
            raise ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED) from exc

    async def add(
        self,
        person: str,
        key: str,
        name: str,
        souls: Iterable[str],
        check: Callable[[], None] = lambda: None,
    ) -> None:
        """讓這些靈魂也能用這個資料夾；別人配對時存的、讀不懂的從空的開始.

        ``check`` 在鎖裡、寫之前叫，不行就丟例外：已經換了配對、刪了靈魂之後，不會再存進舊的。
        """

        def change(record: FolderSoulsRecord | None) -> FolderSoulsRecord:
            check()
            folders = {e.key: e for e in record.folders} if _is_of(record, person) else {}
            already = folders[key].souls if key in folders else []
            together = list(dict.fromkeys([*already, *souls]))
            count = len({*folders, key})
            if count > MAX_REMEMBERED_FOLDERS or len(together) > MAX_SOULS_PER_FOLDER:
                raise ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED)
            folders[key] = FolderSouls(key=key, name=name, souls=together)
            return FolderSoulsRecord(human_id=person, folders=list(folders.values()))

        await self._change(change)

    async def drop(self, person: str, key: str, souls: Iterable[str] | None) -> list[str]:
        """拿掉這些靈魂（``None`` 是整個資料夾）；回真的拿掉了誰."""
        wishes, gone = get_local_workspace_wishes(), list[str]()
        # 等開放的也要，而且在等鎖之前：不然剛拿掉的又會被存回來（ADR-0383）
        if souls is None:
            wishes.forget_folder(key)
        else:
            souls = set(souls)
            wishes.forget_souls(souls, key)

        def change(record: FolderSoulsRecord | None) -> FolderSoulsRecord | None:
            if not _is_of(record, person):
                return None
            entry = next((one for one in record.folders if one.key == key), None)
            if entry is None:
                return None
            wanted = set(entry.souls if souls is None else souls)
            gone.extend(soul for soul in entry.souls if soul in wanted)
            return _without(record, lambda one, soul: one.key == key and soul in wanted)

        await self._change(change)
        return gone

    async def forget_souls(self, names: Iterable[str]) -> None:
        """從每一個資料夾拿掉這些靈魂；沒有檔案、讀不懂時沒有事要做（本來就誰都不能用）."""
        gone = set(names)
        get_local_workspace_wishes().forget_souls(gone)
        await self._change(
            lambda record: _without(record, lambda _one, soul: soul in gone) if record else None
        )

    async def forget_soul(self, identity: AgentIdentity) -> None:
        """靈魂刪掉、或用同一個名字重新建立：新的不沿用舊的."""
        await self.forget_souls(legacy_spellings(identity.agent_id))

    async def keep_only(self, person: str) -> None:
        """換成別人配對就清掉；同一個人換配對碼時留著."""
        await self._change(
            lambda record: (
                FolderSoulsRecord(human_id=person, folders=[])
                if record is not None and record.human_id != person
                else None
            )
        )


def _is_of(record: FolderSoulsRecord | None, person: str) -> bool:
    return record is not None and record.human_id == person


def _without(
    record: FolderSoulsRecord, drop: Callable[[FolderSouls, str], bool]
) -> FolderSoulsRecord | None:
    """拿掉 ``drop`` 說要拿的；一個都不剩的資料夾整筆不留。沒有變就回 ``None``."""
    kept = []
    for entry in record.folders:
        souls = [soul for soul in entry.souls if not drop(entry, soul)]
        if souls:
            kept.append(entry.model_copy(update={"souls": souls}))
    changed = FolderSoulsRecord(human_id=record.human_id, folders=kept)
    return None if changed == record else changed


@lru_cache(maxsize=1)
def get_local_folder_souls() -> LocalFolderSoulsStore:
    """全行程共用的一份."""
    return LocalFolderSoulsStore()

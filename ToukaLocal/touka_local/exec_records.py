"""可以跑程式的資料夾的兩份紀錄（ADR-0353 PR 3b）.

- **曾經可以跑程式的位置**：開放確認時、名單存檔之前就記下；收回後同一個位置（相同、裡面、
  上層）要再開放都要先走訪。紀錄滿了不丟舊的，讀不懂一律往拒絕的方向。
- **自動執行檔的基準**：人在視窗上看過的那幾個檔與雜湊；定期檢查（``cage_watch.py``）拿來比有沒有
  新出現或被改。沒有基準就是收回過，不能再用。

每次都重新讀檔，不在記憶體留一份：檔案在執行中壞掉也會馬上看到。
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.fsops import (
    durable_write_text,
    previous_path,
    read_durable_text,
    temporary_path,
)
from touka_local.paths import is_same_or_inside, related, same_path

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

# 人看過的：（相對路徑, 是不是「開放給別人」那一筆）→ 雜湊
Baseline = dict[tuple[str, bool], str]
REVOKED_FILE: Final = "exec_revoked.json"
BASELINE_FOLDER: Final = "exec_baseline"
# 收回過的位置最多記這麼多；滿了不丟舊的，改成拒絕再開放新的可以跑程式資料夾
MAX_REVOKED_RECORDS: Final = 64
# 讀的時候容許比上限多：收回時紀錄滿了照樣補記（上限只擋新開放），不能因此變成讀不懂
_MAX_STORED_RECORDS: Final = 4 * MAX_REVOKED_RECORDS
_FORMAT: Final = 1


class RecordsUnreadable(Exception):
    """紀錄檔讀不懂：每個開放都要先走訪，可以跑程式的開放全部拒絕，直到人重設。"""


class ExecRecords:
    """存在小幫手資料夾底下的 ``folder``。"""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    # --- 曾經可以跑程式的位置 ---

    def paths(self) -> tuple[str, ...]:
        """記著的位置。讀不懂時丟 ``RecordsUnreadable``；檔案不存在是空的。"""
        file = self._folder / REVOKED_FILE
        try:
            text = read_durable_text(file)
        except FileNotFoundError:
            return ()
        except (OSError, ValueError) as exc:
            # ValueError：不是 UTF-8（例如記事本存成 UTF-16）
            raise RecordsUnreadable from exc
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise RecordsUnreadable from exc
        if (
            not isinstance(payload, dict)
            or payload.get("v") != _FORMAT
            or not isinstance(payload.get("paths"), list)
            or not all(isinstance(p, str) and p for p in payload["paths"])
            or len(payload["paths"]) > _MAX_STORED_RECORDS
        ):
            raise RecordsUnreadable
        return tuple(payload["paths"])

    def readable(self) -> bool:
        """紀錄讀得懂。"""
        try:
            self.paths()
        except RecordsUnreadable:
            return False
        return True

    def needs_scan(self, path: str) -> bool:
        """開放這個位置之前要不要先走訪：和任何紀錄相關，或紀錄讀不懂。"""
        try:
            recorded = self.paths()
        except RecordsUnreadable:
            return True
        return any(related(path, old) for old in recorded)

    def remember(self, path: str) -> None:
        """記下一個位置（已經記著就不重寫）。滿了丟 ``Refused("records_full")``。"""
        recorded = self.paths()
        if any(same_path(path, old) for old in recorded):
            return
        if len(recorded) >= MAX_REVOKED_RECORDS:
            raise Refused("records_full")
        self._write([*recorded, path])

    def check_room(self, path: str) -> None:
        """記得下這個位置嗎（已經記著，或還沒滿）。滿了丟 ``Refused("records_full")``。"""
        recorded = self.paths()
        if len(recorded) >= MAX_REVOKED_RECORDS and not any(
            same_path(path, old) for old in recorded
        ):
            raise Refused("records_full")

    def is_recorded(self, path: str) -> bool:
        """這個位置本身記著。讀不懂時當作沒記，讓收回那一刻補記（補記會因為讀不懂而失敗）。"""
        try:
            return any(same_path(path, old) for old in self.paths())
        except RecordsUnreadable:
            return False

    def forget_covered(self, path: str) -> None:
        """走訪並開放了 ``path``：拿掉等於它或在它裡面的紀錄（走訪範圍蓋得住的那幾筆）。"""
        recorded = self.paths()
        kept = [old for old in recorded if not is_same_or_inside(old, path)]
        if len(kept) != len(recorded):
            self._write(kept)

    def forget(self, path: str) -> None:
        """人在主視窗按「忘掉這個位置」。"""
        recorded = self.paths()
        kept = [old for old in recorded if not same_path(old, path)]
        if len(kept) != len(recorded):
            self._write(kept)

    def reset(self, current: Iterable[str]) -> None:
        """紀錄讀不懂時人按「重設紀錄」：用目前名單上的可以跑程式資料夾重建。"""
        self._write(list(dict.fromkeys(current)))

    def _write(self, paths: list[str]) -> None:
        payload = {"v": _FORMAT, "paths": paths}
        # ensure_ascii：NTFS 允許孤立代理字元，寫成 UTF-8 會失敗
        durable_write_text(self._folder / REVOKED_FILE, json.dumps(payload, ensure_ascii=True))

    # --- 自動執行檔的基準 ---

    def _baseline_file(self, path: str) -> Path:
        # surrogatepass：NTFS 的名稱可以有孤立代理字元
        digest = hashlib.sha256(path.casefold().encode("utf-8", "surrogatepass")).hexdigest()
        return self._folder / BASELINE_FOLDER / f"{digest}.json"

    def save_baseline(self, path: str, seen: Mapping[tuple[str, bool], str]) -> None:
        """存下人看過的自動執行檔。"""
        payload = {
            "v": _FORMAT,
            "path": path,
            "acl_applied": True,
            "entries": [
                {"rel": rel, "opened": opened, "sha256": digest}
                for (rel, opened), digest in seen.items()
            ],
        }
        durable_write_text(
            self._baseline_file(path), json.dumps(payload, ensure_ascii=True, indent=1)
        )

    def load_baseline(self, path: str) -> Baseline:
        """人看過的。讀不懂就當成什麼都沒看過（全部再列一次）；一時讀不到丟 ``OSError``。"""
        try:
            payload = json.loads(read_durable_text(self._baseline_file(path)))
            return {
                (str(one["rel"]), one["opened"] is True): str(one["sha256"])
                for one in payload["entries"]
            }
        except (ValueError, TypeError, KeyError, RecursionError):
            return {}

    def has_baseline(self, path: str) -> bool:
        """基準還在；收回時一定先刪掉它。讀不到就當成沒有。

        寫的時候有一瞬間正式檔不在，換下來的與剛寫好的都在：那也算有，不然正在核對的指令會被拒絕。
        只看換下來的那一份不行，它偶爾刪不掉。最後再看一次：剛好在這中間換好了。
        """
        file = self._baseline_file(path)
        try:
            between = previous_path(file), temporary_path(file)
            return file.exists() or all(one.exists() for one in between) or file.exists()
        except OSError:
            return False

    def drop_baseline(self, path: str) -> None:
        """收回時刪掉基準；刪不掉不影響收回（沒有名單的基準不會用）。"""
        file = self._baseline_file(path)
        for leftover in (file, temporary_path(file), previous_path(file)):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                continue

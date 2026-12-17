"""開放名單（ADR-0312）：使用者在這台電腦上開放了哪些資料夾，每次使用都重新核對。

ADR-0353 PR 3b 起多一種「可以跑程式」：只能在主視窗開放（``add_executable``），檔案工具看不到
（``find``、``usable`` 排除），Touka 與主視窗收回時整筆拿掉，並記成曾經可以跑程式。
"""

from __future__ import annotations

import contextlib
import json
import ntpath
import threading
import time
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.exec_records import RecordsUnreadable
from touka_local.executable_scan import scan_folder
from touka_local.fsops import durable_write_text, read_durable_text
from touka_local.paths import (
    anchor_of,
    check_segment_syntax,
    is_plain_absolute,
    is_same_or_inside,
    join,
    normalize_folder,
    parts_of,
    related,
    same_path,
)
from touka_local.revoke import CHANGE_REMOVE, REVOKE_CHANGES
from touka_local.rules import GIT_FOLDER, is_protected_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path

    from touka_local.exec_records import ExecRecords
    from touka_local.executable_scan import ScanResult
    from touka_local.fsops import Fs

# 系統資料夾的名稱（不分大小寫）；開放請求判斷「已經開放」時也用這一份（ADR-0330 2b）
SYSTEM_FOLDER_NAMES: Final = frozenset({"$recycle.bin", "system volume information", "appdata"})
_ONEDRIVE_PREFIX: Final = "onedrive"
_DRIVE_FIXED: Final = "fixed"
# 走訪完到人按確認，最多隔這麼久；超過就要重走（ADR-0353 PR 3b）
SCAN_VALID_SECONDS: Final = 600.0
_BASE_FIELDS: Final = frozenset({"name", "path", "writable"})
_EXEC_FIELDS: Final = frozenset({*_BASE_FIELDS, "executable"})


@dataclass(frozen=True)
class Environment:
    """這台電腦上不能開放的位置。"""

    user_profile: str
    windows_dir: str
    program_files: tuple[str, ...]
    program_data: str
    app_data: str
    local_app_data: str
    helper_dir: str
    code_paths: tuple[str, ...]
    touka_folder: str


@dataclass(frozen=True)
class Grant:
    """一個開放的資料夾。代理人只看得到 ``name``。"""

    name: str
    path: str
    writable: bool
    # 可以跑程式（ADR-0353 PR 3b）：一定可以改；只能在主視窗開，收回就整筆拿掉
    executable: bool = False


def resolve_mount_root(value: str, touka_folder: str, user_profile: str) -> str | None:
    """把 Touka 回報的掛載來源換成主機路徑；相對路徑以 Touka 資料夾為準，``~`` 是使用者資料夾。"""
    text = value.strip()
    if not text:
        return None
    if text == "~" or text.startswith(("~/", "~\\")):
        return ntpath.normpath(ntpath.join(user_profile, text[1:].lstrip("/\\")))
    pure = PureWindowsPath(text)
    if pure.anchor:
        return ntpath.normpath(text) if is_plain_absolute(text) else None
    return ntpath.normpath(ntpath.join(touka_folder, text))


def _load(file: Path) -> list[Grant]:
    try:
        payload = json.loads(read_durable_text(file))
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("grants"), list):
        return []
    grants: list[Grant] = []
    for entry in payload["grants"]:
        grant = _parse_entry(entry)
        if grant is None:
            return []
        grants.append(grant)
    return grants


def _parse_entry(entry: object) -> Grant | None:
    if not isinstance(entry, dict) or set(entry) not in (_BASE_FIELDS, _EXEC_FIELDS):
        return None
    name, path, writable = entry["name"], entry["path"], entry["writable"]
    if not (isinstance(name, str) and isinstance(path, str) and isinstance(writable, bool)):
        return None
    # 第四欄只在可以跑程式時才寫，一定是 true，而且一定可以改；其他寫法整份當讀不懂
    executable = "executable" in entry
    if executable and (entry["executable"] is not True or not writable):
        return None
    try:
        check_segment_syntax(name)
    except Refused:
        return None
    return Grant(name=name, path=path, writable=writable, executable=executable)


def _entry(grant: Grant) -> dict[str, object]:
    """存檔的一筆：沒有可以跑程式時和 3a 以前完全一樣，降回舊版只影響有可以跑程式的名單。"""
    entry: dict[str, object] = {"name": grant.name, "path": grant.path, "writable": grant.writable}
    if grant.executable:
        entry["executable"] = True
    return entry


class GrantBook:
    """開放名單。檔案壞掉就當作什麼都沒開放。"""

    def __init__(
        self,
        file: Path,
        *,
        fs: Fs,
        env: Environment,
        drive_type: Callable[[str], str],
        # 走訪結果的時間會存進基準，用真實時間；倒退時結果算過期（往安全的方向）。
        # 小幫手載入不到 time_utils，同 operations.py 的 wall_clock（ADR-0312）
        clock: Callable[[], float] = time.time,  # noqa: TID251
        exec_locations: Callable[[str, Sequence[str]], None] | None = None,
        exec_records: ExecRecords | None = None,
    ) -> None:
        self._file = file
        self._fs = fs
        self._env = env
        self._drive_type = drive_type
        self._clock = clock
        # 可以跑程式的位置規則（exec_locations.py）與紀錄；任一個沒有就不能開放成可以跑程式
        self._exec_locations = exec_locations
        self._exec_records = exec_records
        self._lock = threading.RLock()
        self._mounts: tuple[str, ...] = ()
        # 收到 Touka 回報的掛載位置之前，不知道哪裡會被容器碰到：不能開放成可以跑程式
        self._mounts_known = False
        self._grants = _load(file)
        # 這次啟動以來存檔成功的次數；回報給 Touka 時用來判斷新舊（ADR-0330）
        self._revision = 0

    @property
    def revision(self) -> int:
        """名單改過幾次（這次啟動以來）。"""
        with self._lock:
            return self._revision

    def grants(self) -> list[Grant]:
        """名單上的全部，包含暫停的。"""
        with self._lock:
            return list(self._grants)

    def snapshot(self) -> tuple[int, list[tuple[Grant, bool]]]:
        """修改次數和名單一起取（同一把鎖），再算每一個現在能不能用（讀磁碟，不拿鎖）。"""
        with self._lock:
            revision, grants = self._revision, list(self._grants)
        return revision, [(grant, self._is_usable(grant)) for grant in grants]

    def usable(self) -> list[Grant]:
        """檔案工具現在可以用的；可以跑程式的資料夾不給檔案工具（ADR-0353 PR 3b）。"""
        return [g for g in self.grants() if not g.executable and self._is_usable(g)]

    def paused_names(self) -> list[str]:
        """名單上有、但現在不合規則的。"""
        return [grant.name for grant in self.grants() if not self._is_usable(grant)]

    def find(self, name: str) -> Grant | None:
        """給檔案工具用名稱找開放的資料夾，不分大小寫；不合規則或可以跑程式的當作沒有。"""
        key = name.casefold()
        for grant in self.grants():
            if grant.name.casefold() == key:
                usable = not grant.executable and self._is_usable(grant)
                return grant if usable else None
        return None

    def check_can_add(self, path: str) -> str:
        """能不能開放：和 ``add`` 同一套規則，只是不存檔。回傳正規化後的路徑。

        讀磁碟的檢查不拿名單的鎖：磁碟慢時輪詢與主視窗不會被卡住，
        Touka 也就量不到檢查花多久（ADR-0320）。
        """
        normalized = normalize_folder(path)
        self._check_folder(normalized)
        with self._lock:
            self._check_overlap(normalized, self._grants)
        return normalized

    def check_can_request(self, path: str) -> str:
        """Touka 的開放請求：一般開放的規則，再加上曾經可以跑程式的位置一律不能從這裡開。

        那些位置要在主視窗走訪、看過清單才能開放（ADR-0353 PR 3b）；請求照樣跳視窗，標不能開放。
        """
        normalized = self.check_can_add(path)
        records = self._exec_records
        if records is not None and not records.readable():
            raise Refused("records_unreadable")
        if records is not None and records.needs_scan(normalized):
            raise Refused("once_executable")
        return normalized

    def scan(
        self,
        path: str,
        *,
        pathext: Sequence[str],
        special_acl: Callable[[str], bool],
        cancelled: Callable[[], bool],
        progress: Callable[[int], None],
    ) -> ScanResult:
        """開放前的唯讀走訪；用名單自己的檔案系統與時鐘，確認時才比得出有沒有過期。"""
        return scan_folder(
            normalize_folder(path),
            fs=self._fs,
            clock=self._clock,
            pathext=pathext,
            special_acl=special_acl,
            cancelled=cancelled,
            progress=progress,
        )

    def add(self, path: str, *, writable: bool, scan: ScanResult | None = None) -> Grant:
        """開放一個資料夾（只能看或可以改）。

        曾經可以跑程式的位置（相同、裡面、上層），或紀錄讀不懂時，要先走訪這個資料夾、
        人看過清單（``scan``）才開放；開放後拿掉走訪範圍蓋得住的紀錄。
        """
        with self._lock:
            normalized = self.check_can_add(path)
            records = self._exec_records
            scanned = scan is not None and self._scan_matches(scan, normalized)
            if records is not None and records.needs_scan(normalized) and not scanned:
                raise Refused("needs_scan")
            grant = Grant(
                name=self._unique_name(PureWindowsPath(normalized).name),
                path=normalized,
                writable=writable,
            )
            self._commit([*self._grants, grant])
            if records is not None and scanned:
                # 拿不掉只是下次再走訪一次，不影響這次開放
                with contextlib.suppress(OSError, RecordsUnreadable):
                    records.forget_covered(normalized)
        return grant

    def add_executable(self, scan: ScanResult) -> Grant:
        """開放成可以跑程式（只有主視窗會叫）。``scan`` 是人看過清單的那次走訪。

        重跑位置規則與整條路徑檢查，不重新走訪內容；先記「曾經可以跑程式」與基準，再存名單。
        同一個路徑已經是一般開放的，就地改成可以跑程式。
        """
        normalized = self.check_can_add_executable(scan.path)
        if not self._scan_matches(scan, normalized):
            raise Refused("scan_stale")
        records = self._exec_records
        if records is None:
            raise Refused("exec_unavailable")
        with self._lock:
            same = [g for g in self._grants if same_path(g.path, normalized)]
            self._check_overlap(normalized, [g for g in self._grants if g not in same])
            try:
                records.remember(normalized)
                records.save_baseline(scan)
            except RecordsUnreadable as exc:
                raise Refused("records_unreadable") from exc
            except OSError as exc:
                raise Refused("io_error") from exc
            name = same[0].name if same else self._unique_name(PureWindowsPath(normalized).name)
            grant = Grant(name=name, path=normalized, writable=True, executable=True)
            if same:
                grants = [grant if g in same else g for g in self._grants]
            else:
                grants = [*self._grants, grant]
            self._commit(grants)
            return grant

    def check_can_add_executable(self, path: str) -> str:
        """能不能開放成可以跑程式（主視窗走訪之前先看；確認時再看一次）。回傳正規化後的路徑。

        讀磁碟與登錄的檢查不拿名單的鎖，和 ``check_can_add`` 一樣。同一個路徑已經是一般開放的
        不算重疊（就地改）。
        """
        normalized = normalize_folder(path)
        self._check_records(normalized)
        self._check_folder(normalized, git_inside_ok=True)
        self._check_exec_location(normalized)
        with self._lock:
            others = [g for g in self._grants if not same_path(g.path, normalized)]
            self._check_overlap(normalized, others)
        return normalized

    def _check_records(self, path: str) -> None:
        """紀錄讀得懂、記得下這個位置。"""
        records = self._exec_records
        if self._exec_locations is None or records is None:
            raise Refused("exec_unavailable")
        try:
            records.check_room(path)
        except RecordsUnreadable as exc:
            raise Refused("records_unreadable") from exc

    def _scan_matches(self, scan: ScanResult, normalized: str) -> bool:
        """走訪的是同一個資料夾，而且還沒過期。"""
        age = self._clock() - scan.finished_at
        return same_path(scan.path, normalized) and 0 <= age <= SCAN_VALID_SECONDS

    def _take_back(self, grant: Grant) -> None:
        """收回可以跑程式的資料夾之前：確定記著這個位置（開放時已經記過，重設後才要補）。

        補記寫不進去就不收回，不留下沒紀錄的收回。紀錄滿了照樣寫（上限只擋新開放）；
        紀錄已經讀不懂時本來就每個開放都要走訪，直接收回。
        """
        records = self._exec_records
        if records is None or records.is_recorded(grant.path):
            return
        try:
            records.remember(grant.path)
        except Refused:
            records.reset([*records.paths(), grant.path])
        except RecordsUnreadable:
            return
        except OSError as exc:
            raise Refused("io_error") from exc

    def _drop_baseline(self, grant: Grant) -> None:
        if self._exec_records is not None:
            self._exec_records.drop_baseline(grant.path)

    def shrink(self, name: str, path: str, change: str) -> tuple[Grant, int, bool]:
        """Touka 設定頁縮小名單（ADR-0330 2b）：名稱（不分大小寫）和路徑都對上同一筆才改。

        只能拿掉或改成只能讀，沒有任何輸入能讓資料夾變成可以改或讓名單變多；已經只能讀的
        不寫檔。可以跑程式的那一筆，兩種改法都整筆拿掉（ADR-0353 PR 3b）。
        回傳那一筆（改之前的）、改完的修改次數、是不是拿掉了。
        """
        if change not in REVOKE_CHANGES:
            raise Refused("bad_request")
        key = name.casefold()
        with self._lock:
            found = next(
                (g for g in self._grants if g.name.casefold() == key and same_path(g.path, path)),
                None,
            )
            if found is None:
                raise Refused("not_found")
            removed = change == CHANGE_REMOVE or found.executable
            if found.executable:
                self._take_back(found)
            if removed:
                self._commit([g for g in self._grants if g is not found])
            elif found.writable:
                self._commit(
                    [
                        Grant(name=g.name, path=g.path, writable=False) if g is found else g
                        for g in self._grants
                    ]
                )
            if found.executable:
                self._drop_baseline(found)
            return found, self._revision, removed

    def is_usable(self, grant: Grant) -> bool:
        """這一筆現在能不能用（讀磁碟：它本身與每一層上層）。"""
        return self._is_usable(grant)

    def remove(self, name: str) -> None:
        """從名單拿掉；可以跑程式的先確定記著這個位置、拿掉後刪基準。"""
        key = name.casefold()
        with self._lock:
            hit = [g for g in self._grants if g.name.casefold() == key]
            for grant in hit:
                if grant.executable:
                    self._take_back(grant)
            self._commit([g for g in self._grants if g not in hit])
            for grant in hit:
                if grant.executable:
                    self._drop_baseline(grant)

    def set_writable(self, name: str, *, writable: bool) -> None:
        """切換唯讀或可以改。可以跑程式的只能拿掉（收回後不能直接變一般開放）。"""
        key = name.casefold()
        with self._lock:
            if any(g.executable for g in self._grants if g.name.casefold() == key):
                raise Refused("exec_remove_only")
            self._commit(
                [
                    Grant(name=g.name, path=g.path, writable=writable)
                    if g.name.casefold() == key
                    else g
                    for g in self._grants
                ]
            )

    def create_exec_folder(self, parent: str, name: str) -> str:
        """主視窗「新建空資料夾並開放成可以跑程式」：在 ``parent`` 建空資料夾，回傳路徑。

        新資料夾照一般開放與可以跑程式的位置規則（上層路徑也不能有連結或 ``.git``）；
        建好之後照樣走訪、看清單、確認才開放。
        """
        check_segment_syntax(name)
        base = normalize_folder(parent)
        made = normalize_folder(join(base, name))
        self._check_records(made)
        self._check_place(made)
        self._check_chain(base)
        with self._lock:
            if not self._mounts_known:
                raise Refused("mounts_unknown")
            self._check_overlap(made, self._grants)
        self._check_exec_location(made)
        try:
            self._fs.mkdir(made)
        except FileExistsError as exc:
            raise Refused("exists") from exc
        except OSError as exc:
            raise Refused("mkdir_failed") from exc
        return made

    def exec_record_paths(self) -> tuple[str, ...]:
        """曾經可以跑程式的位置（主視窗顯示用）。讀不懂丟 ``RecordsUnreadable``。"""
        return () if self._exec_records is None else self._exec_records.paths()

    def reset_exec_records(self) -> None:
        """紀錄讀不懂時人按「重設紀錄」：用目前名單上的可以跑程式資料夾重建。讀得懂就不重設。"""
        records = self._exec_records
        if records is None:
            return
        with self._lock:
            if records.readable():
                raise Refused("records_readable")
            records.reset([g.path for g in self._grants if g.executable])

    def forget_exec_record(self, path: str) -> None:
        """人在主視窗按「忘掉這個位置」；目前還是可以跑程式的位置不能忘。"""
        if self._exec_records is None:
            return
        with self._lock:
            if any(g.executable and same_path(g.path, path) for g in self._grants):
                raise Refused("exec_still_open")
            self._exec_records.forget(path)

    def set_mount_roots(self, values: Iterable[str]) -> None:
        """Touka 回報的掛載來源，只用來多擋，不會讓任何資料夾變得能開放。"""
        env = self._env
        named = tuple(value for value in values if value.strip())
        resolved = tuple(resolve_mount_root(v, env.touka_folder, env.user_profile) for v in named)
        with self._lock:
            self._mounts = tuple(r for r in resolved if r is not None)
            self._places = tuple(r or v for r, v in zip(resolved, named, strict=True))
            self._mounts_known = True

    def mount_roots(self) -> tuple[str, ...] | None:
        """Touka 回報的掛載來源；還沒收到過是 None。換不成本機路徑的（網路路徑）照原樣留著。"""
        with self._lock:
            return self._places if self._mounts_known else None

    def mounts_known(self) -> bool:
        """收到過 Touka 回報的掛載來源了沒（小幫手一啟動是還沒）。"""
        with self._lock:
            return self._mounts_known

    def helper_is_exposed(self) -> bool:
        """小幫手啟動時會載入的東西在容器碰得到的地方：代理人改得到，下次啟動就是在這台電腦上跑它的程式。"""
        env = self._env
        with self._lock:
            mounts = self._mounts
        own_code = (env.helper_dir, *env.code_paths)
        # 掛載來源是使用者設的，上下層都算；Touka 資料夾掛進去的只有它自己
        return any(is_same_or_inside(own, env.touka_folder) for own in own_code) or any(
            related(own, mount) for own in own_code for mount in mounts
        )

    def needs_onedrive_hint(self, grant: Grant) -> bool:
        """OneDrive 接管的資料夾，裡面的雲端佔位檔都會被擋。"""
        return any(p.casefold().startswith(_ONEDRIVE_PREFIX) for p in parts_of(grant.path)[1:])

    def _commit(self, grants: list[Grant]) -> None:
        """先存檔，存成功才算數；視窗上看到的永遠是檔案裡的內容。"""
        payload = {"grants": [_entry(grant) for grant in grants]}
        durable_write_text(self._file, json.dumps(payload, ensure_ascii=False, indent=2))
        self._grants = grants
        self._revision += 1

    def _unique_name(self, base: str) -> str:
        taken = {grant.name.casefold() for grant in self._grants}
        if base.casefold() not in taken:
            return base
        number = 2
        while f"{base} {number}".casefold() in taken:
            number += 1
        return f"{base} {number}"

    def _is_usable(self, grant: Grant) -> bool:
        try:
            normalize_folder(grant.path)
            self._check_folder(grant.path, git_inside_ok=grant.executable)
            if grant.executable:
                self._check_exec_location(grant.path)
            with self._lock:
                others = [g for g in self._grants if g.name != grant.name]
            self._check_overlap(grant.path, others)
        except (Refused, OSError):
            return False
        return True

    def _blocked_folders(self) -> list[str]:
        """這些資料夾本身、裡面和上層都不能開放；使用者資料夾本身是 AppData 的上層。"""
        env = self._env
        with self._lock:
            mounts = self._mounts
        return [
            env.windows_dir,
            *env.program_files,
            env.program_data,
            env.app_data,
            env.local_app_data,
            join(env.user_profile, "AppData"),
            join(env.user_profile, ".ssh"),
            join(env.user_profile, ".aws"),
            join(env.user_profile, ".gnupg"),
            env.helper_dir,
            env.touka_folder,
            *mounts,
        ]

    def _check_exec_location(self, path: str) -> None:
        """可以跑程式的位置規則；每次判斷能不能用都重跑（PATH 之類會變）。"""
        with self._lock:
            known = self._mounts_known
        if self._exec_locations is None:
            raise Refused("exec_unavailable")
        if not known:
            raise Refused("mounts_unknown")
        self._exec_locations(path, [*self._blocked_folders(), *self._env.code_paths])

    def _check_folder(self, path: str, *, git_inside_ok: bool = False) -> None:
        self._check_place(path)
        self._check_chain(path, git_inside_ok=git_inside_ok)

    def _check_place(self, path: str) -> None:
        """只看路徑字串與磁碟種類的規則（不讀這個資料夾本身）。"""
        for part in parts_of(path)[1:]:
            if is_protected_name(part):
                raise Refused("protected")
            if part.casefold() in SYSTEM_FOLDER_NAMES:
                raise Refused("system_folder")
        if same_path(path, anchor_of(path)):
            raise Refused("blocked")
        if any(related(path, blocked) for blocked in self._blocked_folders()):
            raise Refused("blocked")
        if self._drive_type(anchor_of(path)) != _DRIVE_FIXED:
            raise Refused("drive_type")

    def _check_chain(self, path: str, *, git_inside_ok: bool = False) -> None:
        """每一層都不能是連結；上層有 ``.git`` 就拒絕。可以跑程式的資料夾本身可以是 git clone。"""
        parts = parts_of(path)
        info = None
        for depth in range(1, len(parts) + 1):
            level = join(*parts[:depth])
            info = self._fs.lstat(level)
            if info is None:
                raise Refused("not_found")
            if info.is_reparse:
                raise Refused("link")
            itself = depth == len(parts)
            if self._fs.lstat(join(level, GIT_FOLDER)) is not None and not (
                itself and git_inside_ok
            ):
                raise Refused("git_project")
        if info is None or not info.is_dir:
            raise Refused("not_a_folder")

    @staticmethod
    def _check_overlap(path: str, others: Iterable[Grant]) -> None:
        if any(related(path, other.path) for other in others):
            raise Refused("overlap")

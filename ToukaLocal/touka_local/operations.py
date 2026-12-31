"""小幫手的固定動作（ADR-0312、ADR-0317）。這裡沒有執行程式的能力，動作只有這幾個。"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import islice
from typing import TYPE_CHECKING, Any, Final

from touka_local.errors import InUse, Linked, Refused
from touka_local.floors import (
    HOUR_SECONDS,
    VACATED_SECONDS,
    History,
    ModeBatch,
    is_vacated,
    plan_entries,
    vacated_key,
)
from touka_local.fsops import (
    TEMPORARY_SUFFIX,
    durable_write_text,
    previous_path,
    read_durable_text,
    temporary_path,
)
from touka_local.paths import (
    anchor_of,
    check_segment_syntax,
    folded_key,
    is_too_long,
    join,
    same_path,
    split_request_path,
)
from touka_local.protocol import MAX_PICTURE_BYTES, PICTURE_FIELD, PICTURES_FIELD
from touka_local.rules import (
    GIT_FOLDER,
    check_created_file_name,
    check_move_names,
    check_new_segments,
    check_segment_allowed,
    is_protected_name,
    is_secret_name,
    is_unusual_file,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from touka_local.cages import Cage
    from touka_local.fsops import Clock, EntryInfo, Fs, LookFs, Trash
    from touka_local.grants import Grant, GrantBook

MAX_LIST_ENTRIES: Final = 1000
MAX_LIST_DEPTH: Final = 3
MAX_READ_BYTES: Final = 512 * 1024
MAX_CREATE_CHARS: Final = 256 * 1024
MAX_PROPOSE_ITEMS: Final = 200
MAX_REASON_CHARS: Final = 300
MAX_TREE_ENTRIES: Final = 20_000
UNUSUAL_FOLDER_ENTRIES: Final = 100
# 在小幫手視窗核准的批，超過 7 天後只留最新這麼多批
MAX_JOURNALS: Final = 50
# 照 Touka 的模式做掉的批留 30 天，不會因為數量被擠掉；所有批至少留 7 天（7 天檢查要用）
JOURNAL_KEEP_SECONDS: Final = 30 * 24 * 3600.0
# 7 天檢查要看的狀態：還沒做完、失敗（可能只刪了一部分）也算被清空
# aborted：永久刪除做到一半被取消時，可能已經刪掉一部分
_VACATING_STATUSES: Final = frozenset({"pending", "failed", "done", "aborted"})
_VACATING_OPS: Final = frozenset({"move", "delete"})
# 復原一項搬移的結果；資料夾已經拿掉、只能讀或暫停中的另外算（ADR-0330 2b）
_UNDO_RESTORED: Final = "restored"
_UNDO_SKIPPED: Final = "skipped"
_UNDO_GRANT_GONE: Final = "grant_gone"
_GRANT_GONE_CODES: Final = frozenset({"not_open", "read_only"})

logger = logging.getLogger(__name__)

_BATCH_ID: Final = re.compile(r"[0-9a-f]{32}")
_JOURNAL_SUFFIX: Final = ".json"
_UTF16_MARKS: Final = (b"\xff\xfe", b"\xfe\xff")
_TEXT_ENCODINGS: Final = ("utf-8-sig", "cp950")


@dataclass(frozen=True)
class _Target:
    grant: Grant
    parts: tuple[str, ...]
    text: str
    full: str
    fs: LookFs


@dataclass
class _Left:
    """沒列出來的：不給看、看不到狀態或路徑太長的幾個，還有是不是太多、沒看完。"""

    omitted: int = 0
    cut: bool = False


@dataclass(frozen=True)
class _Tree:
    entries: tuple[tuple[str, bool, int, int], ...]
    size: int
    contained: int
    has_executable: bool
    has_hidden: bool
    has_secret: bool


@dataclass(frozen=True)
class PlanItem:
    """清單裡的一項，內容都是小幫手自己查到的。"""

    op: str
    source_text: str
    destination_text: str | None
    source_full: str
    destination_full: str | None
    size: int
    is_folder: bool
    contained: int
    unusual: tuple[str, ...]
    mtime_ns: int
    snapshot: tuple[tuple[str, bool, int, int], ...]
    # 所在的開放資料夾（完整路徑），跨資料夾搬移要人按（ADR-0317）
    source_root: str = ""
    destination_root: str | None = None


@dataclass(frozen=True)
class Plan:
    """給人核准的清單。``digest`` 把內容和當下的快照綁在一起。"""

    items: tuple[PlanItem, ...]
    reason: str
    digest: str


@dataclass(frozen=True)
class ApplyLimits:
    """執行時可以提早停下來的條件。"""

    should_stop: Callable[[], bool]
    deadline: float


@contextmanager
def _about(path: object) -> Iterator[None]:
    """拒絕時帶上請求裡的路徑，模型才知道是哪一項。"""
    try:
        yield
    except Refused as exc:
        if exc.detail:
            raise
        raise Refused(exc.code, path if isinstance(path, str) else "") from exc


@contextmanager
def _said() -> Iterator[None]:
    """看的那一刻才發現的：說得出是連結、有人占著還是不見了。"""
    try:
        yield
    except Linked as exc:
        raise Refused("link") from exc
    except InUse as exc:
        raise Refused("in_use") from exc
    except FileNotFoundError as exc:
        raise Refused("not_found") from exc


def _digest(items: tuple[PlanItem, ...], reason: str) -> str:
    payload = [
        reason,
        [[item.op, item.source_full, item.destination_full, item.snapshot] for item in items],
    ]
    return hashlib.sha256(json.dumps(payload).encode("utf-8")).hexdigest()


def _decode(data: bytes) -> str:
    if data.startswith(_UTF16_MARKS):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise Refused("not_text") from exc
    if b"\0" in data:
        raise Refused("not_text")
    for encoding in _TEXT_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise Refused("not_text")


def _is_picture(data: bytes) -> bool:
    """開頭是 PNG、JPEG、WebP。只看開頭，不解開；和 Touka 的 ``detect_image`` 相同。"""
    return data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
        len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    )


def _check_read_size(size: int, limit: int, *, pictures: bool) -> None:
    """太大的不給。Touka 沒說看得到圖時，說法和以前一樣。"""
    if size <= limit:
        return
    if pictures:
        raise Refused("read_too_large")
    raise Refused("too_large")


class Operations:
    """看、讀、新建、提出清單、照核准的清單執行、復原。"""

    def __init__(
        self,
        *,
        fs: Fs,
        grants: GrantBook,
        trash: Trash,
        clock: Clock,
        journal_dir: Path,
        wall_clock: Clock = time.time,
        look: Callable[[Cage, str], AbstractContextManager[LookFs]] | None = None,
    ) -> None:
        # 可以跑程式的資料夾要用這個看（``cage_files.look_at``）；沒有的話就看不到
        self._look = look
        self._fs = fs
        self._grants = grants
        self._trash = trash
        self._clock = clock
        self._journal_dir = journal_dir
        self._wall_clock = wall_clock
        # Windows 上別的執行緒開著檔案時刪不掉，視窗在讀紀錄時批次不能換檔
        self._journal_lock = threading.Lock()
        # 沒變的紀錄檔不重讀：檔名 → (mtime_ns, 大小, 內容)
        self._journal_cache: dict[str, tuple[int, int, dict[str, Any]]] = {}

    def wall_time(self) -> float:
        """紀錄用的系統時間（底線比對紀錄時用同一個時鐘）。"""
        return self._wall_clock()

    # --- 路徑 ---

    def _locate(self, raw: object, *, look: bool = False) -> _Target:
        root, parts = split_request_path(raw)
        grant = self._grants.find(root, look=look)
        if grant is None:
            raise Refused("not_open")
        for part in parts:
            check_segment_allowed(part)
        full = join(grant.path, *parts)
        if is_too_long(full):
            raise Refused("bad_path")
        return _Target(grant, parts, "/".join((grant.name, *parts)), full, self._fs)

    @contextmanager
    def _looking(self, raw: object) -> Iterator[_Target]:
        """找到要看的。可以跑程式的資料夾，裡面的程式可能正在換東西，所以只從拿著的把手看。"""
        with _about(raw), _said():
            target = self._locate(raw, look=self._look is not None)
            path = target.grant.path
            cage = self._grants.cage_of(path)
            if self._look is None or not target.grant.executable:
                yield target
            elif cage is None:
                raise Refused("not_open")
            else:
                with self._look(cage, path) as inside:
                    yield replace(target, fs=inside)
                # 看到一半被拿掉、停用的話，看到的不交出去
                if not self._grants.still_watched(cage):
                    raise Refused("not_open")

    def _locate_writable(self, raw: object) -> _Target:
        target = self._locate(raw)
        if not target.parts:
            raise Refused("bad_target")
        if not target.grant.writable:
            raise Refused("read_only")
        return target

    def _walk(self, target: _Target, *, allow_missing: bool = False) -> EntryInfo | None:
        """逐段檢查，碰到連結或 Git 專案就拒絕。回傳最後一段的狀態。"""
        current = target.grant.path
        info = target.fs.lstat(current)
        if info is None:
            raise Refused("not_found")
        for index, part in enumerate(target.parts):
            current = join(current, part)
            info = target.fs.lstat(current)
            if info is None:
                if allow_missing and index == len(target.parts) - 1:
                    return None
                raise Refused("not_found")
            if info.is_reparse:
                raise Refused("link")
            if info.is_dir and self._is_git_project(target, current):
                raise Refused("git_project")
            if not info.is_dir and index < len(target.parts) - 1:
                raise Refused("not_found")
        return info

    @staticmethod
    def _is_git_project(target: _Target, folder: str) -> bool:
        """檔案工具不碰的 Git 專案。可以跑程式的資料夾裡本來就會有下載來的專案，看得到它的檔。"""
        if target.grant.executable:
            return False
        return target.fs.lstat(join(folder, GIT_FOLDER)) is not None

    # --- 看與讀 ---

    def list(self, args: dict[str, Any]) -> dict[str, Any]:
        """列出開放的資料夾，或某個資料夾裡的項目。"""
        path = args.get("path")
        if path is None:
            return {
                "roots": [
                    {
                        "name": g.name,
                        "access": "write" if g.writable and not g.executable else "read",
                    }
                    for g in self._grants.usable(look=self._look is not None)
                ]
            }
        depth = args.get("depth", 1)
        if type(depth) is not int or not 1 <= depth <= MAX_LIST_DEPTH:
            raise Refused("bad_request")
        with self._looking(path) as target:
            info = self._walk(target)
            if info is None or not info.is_dir:
                raise Refused("not_a_folder")
            left = _Left()
            found = [*islice(self._entries(target, depth, left), MAX_LIST_ENTRIES + 1)]
            kept = found[:MAX_LIST_ENTRIES]
        return {
            "entries": sorted(kept, key=lambda entry: entry["path"].split("/")),
            "truncated": left.cut or len(found) > len(kept),
            "omitted": left.omitted,
        }

    def _entries(self, target: _Target, depth: int, left: _Left) -> Iterator[dict[str, Any]]:
        """一層一層往下，放不下的時候少掉的是深處的，不是排在後面的。"""
        room = MAX_TREE_ENTRIES
        level: list[tuple[str, dict[str, Any]]] = [(target.full, {"path": target.text})]
        for depth_now in range(depth):
            deeper: list[tuple[str, dict[str, Any]]] = []
            for folder, entry in level:
                try:
                    names = target.fs.children(folder)
                except OSError:
                    if not depth_now:
                        # 指名要看的就是它：要說得出原因
                        raise
                    entry["unlisted"] = True
                    continue
                for name in names[:room]:
                    full, text = join(folder, name), f"{entry['path']}/{name}"
                    try:
                        found = self._entry(target, name, full, text)
                    except (OSError, Refused):
                        left.omitted += 1
                        continue
                    if found is None:
                        continue
                    yield found
                    if found["type"] == "folder":
                        deeper.append((full, found))
                if len(names) > room:
                    left.cut = True
                    return
                room -= len(names)
            level = deeper

    def _entry(self, target: _Target, name: str, full: str, text: str) -> dict[str, Any] | None:
        """清單裡的一項，剛好不見的是 None；不能列的（之後也讀不了）丟 ``Refused``。"""
        if not self._listable(name) or is_too_long(full):
            raise Refused("bad_path")
        info = target.fs.lstat(full)
        if info is None:
            return None
        if info.is_reparse:
            return {"path": text, "type": "link"}
        if not info.is_dir:
            return {"path": text, "type": "file", "size": info.size}
        return {
            "path": text,
            "type": "git_project" if self._is_git_project(target, full) else "folder",
        }

    @staticmethod
    def _listable(name: str) -> bool:
        try:
            split_request_path(name)
        except Refused:
            return False
        return not is_protected_name(name)

    def read(self, args: dict[str, Any]) -> dict[str, Any]:
        """讀一個文字檔；Touka 說看得到圖時，圖片整張回去（ADR-0399）。"""
        path = args.get("path")
        pictures = args.get(PICTURES_FIELD) is True
        limit = MAX_PICTURE_BYTES if pictures else MAX_READ_BYTES
        with self._looking(path) as target:
            if not target.parts:
                raise Refused("bad_target")
            if is_secret_name(target.parts[-1]):
                raise Refused("secret_name")
            info = self._walk(target)
            if info is None or info.is_dir:
                raise Refused("not_a_file")
            _check_read_size(info.size, limit, pictures=pictures)
            data = target.fs.read(target.full, limit + 1)
            _check_read_size(len(data), limit, pictures=pictures)
            if pictures and _is_picture(data):
                encoded = base64.b64encode(data).decode("ascii")
                return {PICTURE_FIELD: encoded, "size": len(data)}
            _check_read_size(len(data), MAX_READ_BYTES, pictures=pictures)
            return {"text": _decode(data), "size": len(data)}

    # --- 新建 ---

    def create_folder(self, args: dict[str, Any]) -> dict[str, Any]:
        """新建資料夾，已存在就拒絕。"""
        path = args.get("path")
        with _about(path):
            target = self._locate_writable(path)
            check_new_segments(target.parts)
            self._check_not_vacated(target.full)
            if self._walk(target, allow_missing=True) is not None:
                raise Refused("exists")
            try:
                self._fs.mkdir(target.full)
            except FileExistsError as exc:
                raise Refused("exists") from exc
            return {"created": target.text}

    def create_file(self, args: dict[str, Any]) -> dict[str, Any]:
        """新建文字檔，絕不覆蓋。"""
        path = args.get("path")
        content = args.get("content")
        with _about(path):
            if not isinstance(content, str):
                raise Refused("bad_request")
            if len(content) > MAX_CREATE_CHARS:
                raise Refused("too_large")
            target = self._locate_writable(path)
            check_created_file_name(target.parts[-1])
            check_new_segments(target.parts)
            self._check_not_vacated(target.full)
            if self._walk(target, allow_missing=True) is not None:
                raise Refused("exists")
            try:
                data = content.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise Refused("bad_request") from exc
            try:
                self._fs.create_new(target.full, data)
            except FileExistsError as exc:
                raise Refused("exists") from exc
            return {"created": target.text}

    def _check_not_vacated(self, full: str) -> None:
        """7 天內被搬走或刪掉的位置不能新建，避免悄悄換掉內容；紀錄讀不懂時也不建。"""
        history = self.history(self._wall_clock())
        if not history.readable:
            raise Refused("journal_unreadable")
        if is_vacated(full, history.vacated):
            raise Refused("recently_vacated")

    # --- 清單 ---

    def plan(self, args: dict[str, Any]) -> Plan:
        """把代理人的提議變成給人看的清單。有一項不行，整份都不行。"""
        raw_items = args.get("items")
        reason = args.get("reason")
        if not isinstance(raw_items, list) or not raw_items or not isinstance(reason, str):
            raise Refused("bad_request")
        if len(raw_items) > MAX_PROPOSE_ITEMS:
            raise Refused("too_many")
        items = tuple(self._plan_item(raw) for raw in raw_items)
        self._check_conflicts(items)
        trimmed = reason[:MAX_REASON_CHARS]
        return Plan(items=items, reason=trimmed, digest=_digest(items, trimmed))

    def _plan_item(self, raw: object) -> PlanItem:
        if not isinstance(raw, dict) or raw.get("op") not in ("move", "delete"):
            raise Refused("bad_request")
        path = raw.get("path")
        with _about(path):
            source = self._locate_writable(path)
            info = self._walk(source)
            if info is None:
                raise Refused("not_found")
            tree = self._read_tree(source.full, info)
            destination = self._plan_destination(raw, source) if raw["op"] == "move" else None
        return PlanItem(
            op=raw["op"],
            source_text=source.text,
            destination_text=destination.text if destination else None,
            source_full=source.full,
            destination_full=destination.full if destination else None,
            size=tree.size,
            is_folder=info.is_dir,
            contained=tree.contained,
            unusual=self._marks(source.parts[-1], info, tree),
            mtime_ns=info.mtime_ns,
            snapshot=tree.entries,
            source_root=source.grant.path,
            destination_root=destination.grant.path if destination else None,
        )

    def _plan_destination(self, raw: dict[str, Any], source: _Target) -> _Target:
        destination = self._locate_writable(raw.get("to"))
        check_new_segments(destination.parts, kept_name=source.parts[-1])
        check_move_names(source.parts[-1], destination.parts[-1])
        if self._walk(destination, allow_missing=True) is not None:
            raise Refused("exists")
        if not same_path(anchor_of(source.full), anchor_of(destination.full)):
            raise Refused("cross_drive")
        return destination

    def _read_tree(self, full: str, info: EntryInfo) -> _Tree:
        if not info.is_dir:
            entry = ("", False, info.size, info.mtime_ns)
            return _Tree((entry,), info.size, 0, False, False, False)
        entries = [("", True, 0, info.mtime_ns)]
        size = 0
        has_executable = False
        has_hidden = False
        has_secret = False
        stack = [(full, "")]
        while stack:
            folder, prefix = stack.pop()
            for name in self._fs.children(folder):
                self._check_tree_name(name)
                path = join(folder, name)
                child = self._fs.lstat(path)
                if child is None:
                    raise Refused("changed")
                if child.is_reparse:
                    raise Refused("link")
                relative = join(prefix, name) if prefix else name
                entries.append((relative, child.is_dir, child.size, child.mtime_ns))
                if len(entries) - 1 > MAX_TREE_ENTRIES:
                    raise Refused("too_many")
                has_executable = has_executable or is_unusual_file(name)
                has_hidden = has_hidden or child.is_hidden
                has_secret = has_secret or is_secret_name(name)
                if child.is_dir:
                    stack.append((path, relative))
                else:
                    size += child.size
        return _Tree(
            tuple(sorted(entries)), size, len(entries) - 1, has_executable, has_hidden, has_secret
        )

    @staticmethod
    def _check_tree_name(name: str) -> None:
        if name.casefold() == GIT_FOLDER:
            raise Refused("git_project")
        if is_protected_name(name):
            raise Refused("protected")
        try:
            check_segment_syntax(name)
        except Refused as exc:
            raise Refused("odd_name_inside") from exc

    @staticmethod
    def _marks(name: str, info: EntryInfo, tree: _Tree) -> tuple[str, ...]:
        marks: list[str] = []
        if is_unusual_file(name) or tree.has_executable:
            marks.append("executable")
        if info.is_hidden or tree.has_hidden:
            marks.append("hidden")
        if is_secret_name(name) or tree.has_secret:
            marks.append("secret")
        if info.is_dir and tree.contained > UNUSUAL_FOLDER_ENTRIES:
            marks.append("many_items")
        return tuple(marks)

    @staticmethod
    def _check_conflicts(items: tuple[PlanItem, ...]) -> None:
        keys = sorted(
            folded_key(path)
            for item in items
            for path in (item.source_full, item.destination_full)
            if path is not None
        )
        for first, second in zip(keys, keys[1:], strict=False):
            if second[: len(first)] == first:
                raise Refused("conflict")

    # --- 執行 ---

    def apply(self, plan: Plan, limits: ApplyLimits, *, by_mode: bool = False) -> dict[str, Any]:
        """照核准的清單做，每項做之前重新確認；有變動的跳過。

        紀錄寫不進去就不再往下做：沒有紀錄的搬移沒辦法復原。``by_mode`` 是小幫手自己
        判斷的「照 Touka 的模式做、沒跳視窗」，一小時總量只看它。
        """
        if _digest(plan.items, plan.reason) != plan.digest:
            raise Refused("changed")
        journal = self._new_journal(plan, by_mode=by_mode)
        self._write_journal(journal)
        try:
            self._prune_journals()
        except OSError:
            logger.exception("old batch records could not be removed")
        results: list[dict[str, str]] = []
        stopped = False
        recorded = True
        for item, entry in zip(plan.items, journal["entries"], strict=True):
            stopped = (
                stopped or not recorded or limits.should_stop() or self._clock() >= limits.deadline
            )
            status = "not_done" if stopped else self._run_item(item)
            entry["status"] = status
            recorded = self._record(journal)
            results.append({"path": item.source_text, "status": status})
        report: dict[str, Any] = {"batch": journal["batch"], "items": results}
        if not recorded:
            report["journal_incomplete"] = True
        return report

    def _record(self, journal: dict[str, Any]) -> bool:
        try:
            self._write_journal(journal)
        except OSError:
            logger.exception("the batch record could not be saved")
            return False
        return True

    def _run_item(self, item: PlanItem) -> str:
        try:
            if not self._still_valid(item):
                return "changed"
            if item.op == "move" and item.destination_full is not None:
                self._fs.rename(item.source_full, item.destination_full)
                return "done"
            if item.op == "delete":
                return {"ok": "done", "aborted": "aborted"}.get(
                    self._trash.send(item.source_full), "failed"
                )
        except FileExistsError:
            return "changed"
        except OSError:
            return "failed"
        return "failed"

    def _still_valid(self, item: PlanItem) -> bool:
        try:
            source = self._locate_writable(item.source_text)
            if not same_path(source.full, item.source_full):
                return False
            info = self._walk(source)
            if info is None or self._read_tree(source.full, info).entries != item.snapshot:
                return False
            if item.destination_text is None or item.destination_full is None:
                return True
            destination = self._locate_writable(item.destination_text)
            return (
                same_path(destination.full, item.destination_full)
                and self._walk(destination, allow_missing=True) is None
            )
        except Refused:
            return False

    # --- 紀錄與復原 ---

    def _new_journal(self, plan: Plan, *, by_mode: bool) -> dict[str, Any]:
        return {
            "batch": secrets.token_hex(16),
            "sequence": self._next_sequence(),
            "created_at": self._wall_clock(),
            "by_mode": by_mode,
            "entry_total": plan_entries(plan),
            "reason": plan.reason,
            "entries": [
                {
                    "op": item.op,
                    "path": item.source_text,
                    "to": item.destination_text,
                    "source": item.source_full,
                    "destination": item.destination_full,
                    "is_dir": item.is_folder,
                    "size": item.size,
                    "mtime_ns": item.mtime_ns,
                    "status": "pending",
                }
                for item in plan.items
            ],
        }

    def _journal_path(self, batch: str) -> Path:
        return self._journal_dir / f"{batch}{_JOURNAL_SUFFIX}"

    def _write_journal(self, journal: dict[str, Any]) -> None:
        # 檔名可能有 UTF-8 寫不出來的字元，用跳脫的寫法才不會整批紀錄寫失敗
        text = json.dumps(journal, ensure_ascii=True)
        with self._journal_lock:
            durable_write_text(self._journal_path(journal["batch"]), text)

    def _all_journals(self) -> list[dict[str, Any]]:
        return self._scan_journals()[0]

    def _scan_journals(self) -> tuple[list[dict[str, Any]], list[str]]:
        """所有讀得懂的紀錄（新的在前），以及讀不懂的紀錄檔。"""
        if not self._journal_dir.is_dir():
            return [], []
        # 當機在刪舊檔和改名之間時，只剩暫存檔
        batches = {
            path.name.split(".", 1)[0]
            for path in self._journal_dir.iterdir()
            if path.name.endswith((_JOURNAL_SUFFIX, f"{_JOURNAL_SUFFIX}{TEMPORARY_SUFFIX}"))
        }
        journals: list[dict[str, Any]] = []
        unreadable: list[str] = []
        for batch in sorted(batches):
            path = self._journal_path(batch)
            journal = self._read_journal(path)
            if journal is None:
                unreadable.append(str(path))
            else:
                journals.append(journal)
        journals.sort(key=lambda journal: journal["sequence"], reverse=True)
        return journals, unreadable

    def history(self, now: float) -> History:
        """底線要看的紀錄：最近一小時照模式做掉的批、7 天內被清空的位置。

        時間在未來的紀錄也算（時鐘被往回調不能歸零）；讀不懂的紀錄讓底線一律跳視窗。
        """
        try:
            journals, unreadable = self._scan_journals()
        except OSError:
            return History(readable=False)
        batches: list[ModeBatch] = []
        vacated: list[tuple[str, ...]] = []
        for journal in journals:
            at = journal.get("created_at")
            path = str(self._journal_path(journal["batch"]))
            if type(at) not in (int, float):
                unreadable.append(path)
                continue
            entries = journal["entries"]
            if journal.get("by_mode") is True and at >= now - HOUR_SECONDS:
                total = journal.get("entry_total")
                batches.append(
                    ModeBatch(
                        at=at,
                        items=len(entries),
                        entries=total if type(total) is int and total >= 0 else len(entries),
                    )
                )
            if at < now - VACATED_SECONDS:
                continue
            for entry in entries:
                if entry.get("op") not in _VACATING_OPS:
                    continue
                source = entry.get("source")
                if not isinstance(source, str):
                    unreadable.append(path)
                elif entry.get("status") in _VACATING_STATUSES:
                    vacated.append(vacated_key(source))
        return History(
            mode_batches=tuple(batches),
            vacated=tuple(vacated),
            readable=not unreadable,
            unreadable=tuple(dict.fromkeys(unreadable)),
        )

    def _read_journal(self, path: Path) -> dict[str, Any] | None:
        try:
            stat = path.stat()
        except OSError:
            stat = None
        # 只省下讀檔；每次都重新解析，呼叫端改了內容也不會汙染快取
        cached = self._journal_cache.get(path.name)
        try:
            if (
                stat is not None
                and cached is not None
                and cached[:2]
                == (
                    stat.st_mtime_ns,
                    stat.st_size,
                )
            ):
                text = cached[2]
            else:
                with self._journal_lock:
                    text = read_durable_text(path)
                if stat is not None:
                    self._journal_cache[path.name] = (stat.st_mtime_ns, stat.st_size, text)
            journal = json.loads(text)
        except (OSError, ValueError):
            return None
        if (
            not isinstance(journal, dict)
            or journal.get("batch") != path.name.removesuffix(_JOURNAL_SUFFIX)
            or _BATCH_ID.fullmatch(journal["batch"]) is None
            or type(journal.get("sequence")) is not int
            or not isinstance(journal.get("entries"), list)
            or not all(isinstance(entry, dict) for entry in journal["entries"])
        ):
            return None
        return journal

    def _next_sequence(self) -> int:
        journals = self._all_journals()
        return journals[0]["sequence"] + 1 if journals else 1

    def _keep_journal(self, journal: dict[str, Any], now: float, window_rank: int) -> bool:
        """超過 30 天就刪；照模式的批留滿 30 天；視窗核准的批 7 天內都留，之後只留最新 50 批。"""
        at = journal.get("created_at")
        if type(at) not in (int, float):
            return window_rank < MAX_JOURNALS
        age = now - at
        if age > JOURNAL_KEEP_SECONDS:
            return False
        if journal.get("by_mode") is True or age <= VACATED_SECONDS:
            return True
        return window_rank < MAX_JOURNALS

    def _prune_journals(self) -> None:
        now = self._wall_clock()
        window_rank = 0
        for journal in self._all_journals():
            keep = self._keep_journal(journal, now, window_rank)
            if journal.get("by_mode") is not True:
                window_rank += 1
            if keep:
                continue
            path = self._journal_path(journal["batch"])
            self._journal_cache.pop(path.name, None)
            with self._journal_lock:
                for file in (path, temporary_path(path), previous_path(path)):
                    file.unlink(missing_ok=True)
        for leftover in self._journal_dir.glob(f"*{_JOURNAL_SUFFIX}{TEMPORARY_SUFFIX}"):
            real = leftover.with_name(leftover.name.removesuffix(TEMPORARY_SUFFIX))
            if real.exists() or self._read_journal(real) is None:
                with self._journal_lock:
                    leftover.unlink(missing_ok=True)

    def recent_batches(self) -> list[dict[str, Any]]:
        """最近的批次，新的在前。"""
        return [
            {
                "batch": journal["batch"],
                "reason": journal.get("reason", ""),
                "created_at": journal.get("created_at"),
                "total": len(journal["entries"]),
                "done": sum(1 for e in journal["entries"] if e.get("status") == "done"),
                "undoable": sum(
                    1
                    for e in journal["entries"]
                    if e.get("op") == "move" and e.get("status") == "done"
                ),
            }
            for journal in self._all_journals()
        ]

    def undo(self, batch: str) -> dict[str, int]:
        """把一批的搬移反向做回去。丟到回收桶的要從回收桶還原。"""
        if _BATCH_ID.fullmatch(batch) is None:
            raise Refused("not_found")
        journal = self._read_journal(self._journal_path(batch))
        if journal is None:
            raise Refused("not_found")
        counts = {"restored": 0, "skipped": 0, "not_undoable": 0}
        for entry in reversed(journal["entries"]):
            if entry.get("op") == "delete":
                if entry.get("status") == "done":
                    counts["not_undoable"] += 1
            elif entry.get("status") in ("done", "pending"):
                outcome = self._undo_move(entry)
                if outcome == _UNDO_RESTORED:
                    entry["status"] = "undone"
                counts[outcome] = counts.get(outcome, 0) + 1
        if not self._record(journal):
            counts["journal_incomplete"] = 1
        return counts

    def _undo_move(self, entry: dict[str, Any]) -> str:
        """復原一項搬移，回傳 ``restored``、``skipped`` 或 ``grant_gone``。

        ``grant_gone``：資料夾已經拿掉、只能讀或暫停中（ADR-0330 2b：主視窗要說得出為什麼沒復原）。
        """
        try:
            moved = self._locate_writable(entry["to"])
            original = self._locate_writable(entry["path"])
        except Refused as exc:
            return _UNDO_GRANT_GONE if exc.code in _GRANT_GONE_CODES else _UNDO_SKIPPED
        except (KeyError, TypeError):
            return _UNDO_SKIPPED
        try:
            if not same_path(moved.full, entry["destination"]):
                return _UNDO_SKIPPED
            if not same_path(original.full, entry["source"]):
                return _UNDO_SKIPPED
            info = self._walk(moved)
            if info is None or self._walk(original, allow_missing=True) is not None:
                return _UNDO_SKIPPED
            if info.is_dir != entry["is_dir"] or info.mtime_ns != entry["mtime_ns"]:
                return _UNDO_SKIPPED
            if not info.is_dir and info.size != entry["size"]:
                return _UNDO_SKIPPED
            self._fs.rename(moved.full, original.full)
        except (Refused, OSError, KeyError, TypeError):
            return _UNDO_SKIPPED
        return _UNDO_RESTORED

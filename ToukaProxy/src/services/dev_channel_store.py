"""開發者通道的儲存（ADR-0335，暫時功能）.

``data/dev_channel/`` 下兩個檔：``state.json``（開關）、``channel.json``（回報、公告、已看紀錄）。

- 讀：不拿鎖、不建資料夾（開關關著時 data 裡不會多出任何東西），用不跟隨連結的方法。
- 寫：先確認路上沒有連結、建資料夾、拿 ``AsyncFileLock``，原子置換寫入（禁令 21、37）。
- ``channel.json`` 讀不出來：讀取當成空的、同一個壞檔只記一次；寫入時把壞檔改名成
  ``channel.json.corrupt-<epoch>`` 留著給人救，從空的開始，編號從當下的 epoch 秒數接續
  （改名後寫入失敗也一樣：資料夾裡留著改名的壞檔就這樣接續），實際上比之前的大，開發者那邊
  「某編號之後」不會漏。其他新檔從 1 開始。
- ``state.json`` 沒有或內容壞掉：當成關。讀檔出錯（權限、連結、被換成資料夾等）時一般用途也當成關，
  開發者閘拿到「讀不到」、回忙（憑證可能沒事）。
- 靈魂一律用逐字的正式編號（``identity.agent_id``），指定公告與已看紀錄都不 casefold。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

from filelock import AsyncFileLock, Timeout

from src.models.dev_channel import (
    FAILURE_SNIPPET_CHARS,
    HANDLED_RETENTION_SECONDS,
    MAX_ANNOUNCEMENTS,
    MAX_DOING_CHARS,
    MAX_EXPECTED_CHARS,
    MAX_REPORTS,
    MAX_TOOL_NAME_CHARS,
    MAX_WHAT_HAPPENED_CHARS,
    RATE_WINDOW_SECONDS,
    RECENT_ANNOUNCEMENTS,
    REPORT_STATUS_ORDER,
    REPORTS_PER_HOUR_TOTAL,
    REPORTS_PER_SOUL_PER_HOUR,
    Announcement,
    ChannelData,
    DevChannelHistory,
    DevChannelState,
    DevReport,
    FailureNote,
)
from src.services.resource_manager import resource_manager
from src.utils.atomic_file import read_again, really_missing
from src.utils.dev_channel_redact import known_error_class, redact_report_text
from src.utils.local_bridge_token import hash_token, new_token
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from src.models.dev_channel import ReportStatus
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

STATE_FILE: Final = "state.json"
CHANNEL_FILE: Final = "channel.json"
LOCK_FILE: Final = ".lock"
CORRUPT_INFIX: Final = ".corrupt-"
LOCK_TIMEOUT_SECONDS: Final = 10

REFUSED_RATE_SOUL: Final = "rate_soul"
REFUSED_RATE_TOTAL: Final = "rate_total"
REFUSED_FULL: Final = "full"
REFUSED_BUSY: Final = "busy"
REFUSED_STORAGE: Final = "storage"
# PR 1b
REFUSED_OFF: Final = "off"
REFUSED_NOT_ENABLER: Final = "not_enabler"
REFUSED_NOT_FOUND: Final = "not_found"
REFUSED_BACKWARDS: Final = "backwards"
# 開發者寫入在鎖裡重新確認時，開關已關或憑證已換
REFUSED_CLOSED: Final = "closed"


def dev_channel_dir() -> Path:
    """開發者通道資料夾的唯一來源（data 根底下，代理人碰不到）。"""
    return channel_dir_under(resource_manager.get_base_path())


def channel_dir_under(base: str) -> Path:
    """只解析 data 根（路徑上可以有人做的連結，同 ``get_retired_dir``）；``dev_channel`` 不解析.

    ``dev_channel`` 是連結時由不跟隨的讀寫拒絕。
    """
    return Path(base).resolve() / "dev_channel"


@dataclass(frozen=True)
class AddResult:
    """存下了就有 ``report_id``；沒存就有 ``refusal``（本模組的 ``REFUSED_*``）。"""

    report_id: int | None = None
    refusal: str | None = None


@dataclass(frozen=True)
class Outcome[T]:
    """寫入的結果：成功有 ``value``；沒做有 ``refusal``（本模組的 ``REFUSED_*``）。"""

    value: T | None = None
    refusal: str | None = None


class DevChannelAdminStore(Protocol):
    """管理員入口用：開關與憑證。"""

    def state(self) -> DevChannelState:
        """開關。"""
        ...

    async def set_switch(self, human_id: str, *, enabled: bool) -> Outcome[DevChannelState]:
        """打開或關閉。"""
        ...

    async def create_credential(self, human_id: str) -> Outcome[str]:
        """產生開發者憑證。"""
        ...

    async def revoke_credential(self) -> Outcome[bool]:
        """作廢開發者憑證。"""
        ...

    def history(self) -> DevChannelHistory:
        """全部回報與公告（只讀、不建檔）。"""
        ...


class DevChannelDevStore(Protocol):
    """開發者入口用：開關、回報與公告。"""

    def gate_state(self) -> DevChannelState | None:
        """開發者閘用的開關；讀檔出錯回 None。"""
        ...

    def list_reports(
        self, *, after: int, limit: int, status: str | None = None
    ) -> tuple[list[DevReport], int]:
        """某編號之後的回報與最新編號。"""
        ...

    def get_report(self, report_id: int) -> DevReport | None:
        """一則回報。"""
        ...

    async def set_report_status(
        self, report_id: int, status: ReportStatus, *, credential_hash: str | None
    ) -> Outcome[DevReport]:
        """標狀態（``credential_hash`` 是閘看到的憑證雜湊，鎖裡再對一次）。"""
        ...

    async def add_announcement(
        self, text: str, targets: list[str] | None, *, credential_hash: str | None
    ) -> Outcome[int]:
        """發公告（同上）。"""
        ...


class DevChannelStoreProtocol(Protocol):
    """工具、提醒層與開發者入口依賴的合約（測試可替換）。"""

    def state(self) -> DevChannelState:
        """開關。"""
        ...

    async def add_report(
        self,
        identity: AgentIdentity,
        *,
        session_id: str | None,
        via_subagent: bool,
        category: str,
        doing: str,
        what_happened: str,
        tool_name: str,
        expected: str,
        recent_failures: Sequence[FailureNote | dict[str, Any]],
    ) -> AddResult:
        """存一則回報。"""
        ...

    def unread_count(self, identity: AgentIdentity) -> int:
        """沒看的公告數。"""
        ...

    async def read_unread(self, identity: AgentIdentity) -> list[Announcement] | None:
        """回沒看的公告並標已看。"""
        ...

    def recent(
        self, identity: AgentIdentity, limit: int = RECENT_ANNOUNCEMENTS
    ) -> list[Announcement]:
        """最近的公告。"""
        ...


def _visible(announcement: Announcement, identity: AgentIdentity) -> bool:
    return announcement.targets is None or identity.agent_id in announcement.targets


def _clean_failure(note: FailureNote | dict[str, Any]) -> FailureNote:
    failure = note if isinstance(note, FailureNote) else FailureNote.model_validate(note)
    return failure.model_copy(
        update={
            "tool": redact_report_text(failure.tool, MAX_TOOL_NAME_CHARS),
            "error_class": known_error_class(failure.error_class),
            "args": redact_report_text(failure.args, FAILURE_SNIPPET_CHARS),
            "result": redact_report_text(failure.result, FAILURE_SNIPPET_CHARS),
        }
    )


def _after_corruption(now: float) -> ChannelData:
    """壞檔重建時編號從 epoch 秒數接續：實際上比之前的大（回報每小時最多 60 則，時鐘走 3600）。"""
    return ChannelData(next_report_id=int(now), next_announcement_id=int(now))


def _within_retention(report: DevReport, now: float) -> bool:
    if report.status != "handled":
        return True
    return (report.status_at or report.created_at) >= now - HANDLED_RETENTION_SECONDS


def _rate_refusal(reports: list[DevReport], identity: AgentIdentity, now: float) -> str | None:
    recent = [r for r in reports if r.created_at > now - RATE_WINDOW_SECONDS]
    if len(recent) >= REPORTS_PER_HOUR_TOTAL:
        return REFUSED_RATE_TOTAL
    if sum(r.agent_id == identity.agent_id for r in recent) >= REPORTS_PER_SOUL_PER_HOUR:
        return REFUSED_RATE_SOUL
    return None


def _make_room(reports: list[DevReport]) -> list[DevReport] | None:
    """滿了就去掉最舊的「已處理」；全是未處理的回 None（絕不刪未處理的）。"""
    kept = list(reports)
    while len(kept) >= MAX_REPORTS:
        handled = [r for r in kept if r.status == "handled"]
        if not handled:
            return None
        oldest = min(handled, key=lambda r: r.status_at or r.created_at).id
        kept = [r for r in kept if r.id != oldest]
    return kept


def _log_failure(what: str, exc: BaseException) -> None:
    """只記例外類別：例外訊息可能帶檔案內容或路徑。"""
    logger.error("Could not %s (%s).", what, type(exc).__name__)


class DevChannelStore:
    """開發者通道的檔案；``directory`` 只給測試注入。"""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._warned: set[str] = set()

    def _dir(self) -> Path:
        return self._directory if self._directory is not None else dev_channel_dir()

    # --- 讀（不拿鎖、不建資料夾）---

    def _read_text(self, name: str) -> str | None:
        path = self._dir() / name
        if really_missing(path, resource_manager.exists):
            return None
        return read_again(resource_manager.read_file_text_no_follow, path)

    def _warn_once(self, name: str) -> None:
        if name not in self._warned:
            self._warned.add(name)
            logger.error(
                "The dev channel file %s is unreadable; reading it as empty "
                "(the developer gate answers busy for state.json).",
                name,
            )

    def _load_state(self) -> DevChannelState | None:
        """沒有檔（含檢查後才被刪）或內容壞掉當成關；讀檔出錯回 None。"""
        try:
            text = self._read_text(STATE_FILE)
            state = DevChannelState() if text is None else DevChannelState.model_validate_json(text)
        except FileNotFoundError:
            return DevChannelState()
        except ValueError:
            self._warn_once(STATE_FILE)
            return DevChannelState()
        except OSError:
            self._warn_once(STATE_FILE)
            return None
        self._warned.discard(STATE_FILE)
        return state

    def state(self) -> DevChannelState:
        """開關；沒有檔、讀不到或格式不對都當成關。"""
        loaded = self._load_state()
        return DevChannelState() if loaded is None else loaded

    def gate_state(self) -> DevChannelState | None:
        """開發者閘用的開關：讀檔出錯回 None（憑證可能沒事，閘回忙、小工具會重試）。"""
        return self._load_state()

    def _parse_channel(self) -> ChannelData | None:
        """沒有檔回 None；內容壞了丟 ValueError（含 ValidationError），讀不到丟 OSError。"""
        text = self._read_text(CHANNEL_FILE)
        return None if text is None else ChannelData.model_validate_json(text)

    def _channel_for_read(self) -> ChannelData:
        try:
            data = self._parse_channel()
        except (OSError, ValueError):
            self._warn_once(CHANNEL_FILE)
            return ChannelData()
        self._warned.discard(CHANNEL_FILE)
        return data or ChannelData()

    def unread_count(self, identity: AgentIdentity) -> int:
        """這個靈魂還沒看的公告數。"""
        data = self._channel_for_read()
        seen = set(data.seen.get(identity.agent_id, []))
        return sum(_visible(a, identity) and a.id not in seen for a in data.announcements)

    def recent(
        self, identity: AgentIdentity, limit: int = RECENT_ANNOUNCEMENTS
    ) -> list[Announcement]:
        """這個靈魂看得到的最近公告（新的在前，看過的也列）。"""
        visible = [a for a in self._channel_for_read().announcements if _visible(a, identity)]
        return sorted(visible, key=lambda a: a.id, reverse=True)[:limit]

    def history(self) -> DevChannelHistory:
        """管理員看的全部回報與公告（舊到新）；讀不到時標 ``unreadable``，不當成沒有回報。"""
        unreadable = False
        try:
            data = self._parse_channel() or ChannelData()
        except (OSError, ValueError):
            self._warn_once(CHANNEL_FILE)
            data, unreadable = ChannelData(), True
        else:
            self._warned.discard(CHANNEL_FILE)  # 讀得到了：之後再壞要再記一次
        folder = self._dir()
        set_aside = (
            len(resource_manager.glob_search(folder, f"{CHANNEL_FILE}{CORRUPT_INFIX}*"))
            if resource_manager.exists(folder)
            else 0
        )
        return DevChannelHistory(
            reports=sorted(data.reports, key=lambda r: r.id),
            announcements=sorted(data.announcements, key=lambda a: a.id),
            unreadable=unreadable,
            set_aside_files=set_aside,
        )

    # --- 寫（拿鎖）---

    def _lock(self) -> AsyncFileLock:
        folder = self._dir()
        resource_manager.ensure_no_links(folder)
        resource_manager.make_dir(folder)
        return AsyncFileLock(str(folder / LOCK_FILE), timeout=LOCK_TIMEOUT_SECONDS)

    def _write(self, data: ChannelData) -> None:
        resource_manager.write_file_text_no_follow(
            self._dir() / CHANNEL_FILE, data.model_dump_json(indent=1)
        )

    def _channel_for_write(self, now: float) -> ChannelData:
        try:
            data = self._parse_channel()
        except ValueError:
            return self._set_aside(now)
        return data or self._new_channel(now)

    def _new_channel(self, now: float) -> ChannelData:
        """沒有檔：從 1 開始；留著改名的壞檔（改名後寫入失敗）時照壞檔重建接續編號。"""
        if resource_manager.glob_search(self._dir(), f"{CHANNEL_FILE}{CORRUPT_INFIX}*"):
            return _after_corruption(now)
        return ChannelData()

    def _set_aside(self, now: float) -> ChannelData:
        """壞檔改名留著，從空的開始；編號從 epoch 秒數接續（實際上比之前的大）。"""
        path = self._dir() / CHANNEL_FILE
        aside = path.with_name(f"{CHANNEL_FILE}{CORRUPT_INFIX}{int(now)}")
        resource_manager.move_file(path, aside)
        logger.error("The dev channel file was unreadable; moved it aside to %s.", aside.name)
        self._warned.discard(CHANNEL_FILE)
        return _after_corruption(now)

    async def add_report(
        self,
        identity: AgentIdentity,
        *,
        session_id: str | None,
        via_subagent: bool,
        category: str,
        doing: str,
        what_happened: str,
        tool_name: str,
        expected: str,
        recent_failures: Sequence[FailureNote | dict[str, Any]],
    ) -> AddResult:
        """遮罩後存一則回報；超過上限或存不了時回拒收原因。"""
        report = {
            "agent_id": identity.agent_id,
            "session_id": session_id,
            "via_subagent": via_subagent,
            "category": category,
            "doing": redact_report_text(doing, MAX_DOING_CHARS),
            "what_happened": redact_report_text(what_happened, MAX_WHAT_HAPPENED_CHARS),
            "tool_name": redact_report_text(tool_name, MAX_TOOL_NAME_CHARS),
            "expected": redact_report_text(expected, MAX_EXPECTED_CHARS),
            "recent_failures": [_clean_failure(note) for note in recent_failures],
        }
        try:
            async with self._lock():
                return self._add_locked(identity, report)
        except Timeout:
            return AddResult(refusal=REFUSED_BUSY)
        except OSError as exc:
            failure = exc
        _log_failure("store a dev channel report", failure)
        return AddResult(refusal=REFUSED_STORAGE)

    def _add_locked(self, identity: AgentIdentity, report: dict[str, Any]) -> AddResult:
        now = get_current_epoch()
        data = self._channel_for_write(now)
        retained = [r for r in data.reports if _within_retention(r, now)]
        refusal = _rate_refusal(retained, identity, now)
        room = None if refusal is not None else _make_room(retained)
        if room is None:
            return AddResult(refusal=refusal or REFUSED_FULL)
        stored = DevReport.model_validate({**report, "id": data.next_report_id, "created_at": now})
        data.reports = [*room, stored]
        data.next_report_id += 1
        self._write(data)
        return AddResult(report_id=stored.id)

    async def read_unread(self, identity: AgentIdentity) -> list[Announcement] | None:
        """回這個靈魂還沒看的公告並標成已看；暫時讀寫不了時回 None。"""
        if not resource_manager.exists(self._dir() / CHANNEL_FILE):
            return []
        try:
            async with self._lock():
                return self._read_unread_locked(identity)
        except (Timeout, OSError) as exc:
            failure = exc
        _log_failure("read dev channel announcements", failure)
        return None

    # --- PR 1b：開關、憑證、回報與公告（檢查都在鎖裡）---

    async def _locked[T](self, what: str, operation: Callable[[], Outcome[T]]) -> Outcome[T]:
        try:
            async with self._lock():
                return operation()
        except Timeout:
            return Outcome(refusal=REFUSED_BUSY)
        except OSError as exc:
            failure = exc
        _log_failure(what, failure)
        return Outcome(refusal=REFUSED_STORAGE)

    def _state_for_write(self) -> DevChannelState:
        try:
            text = self._read_text(STATE_FILE)
            return DevChannelState() if text is None else DevChannelState.model_validate_json(text)
        except ValueError:
            return DevChannelState()  # 壞檔：照關著處理，這次寫入覆蓋

    def _write_state(self, state: DevChannelState) -> None:
        resource_manager.write_file_text_no_follow(
            self._dir() / STATE_FILE, state.model_dump_json(indent=1)
        )

    async def set_switch(self, human_id: str, *, enabled: bool) -> Outcome[DevChannelState]:
        """打開記下這位管理員；換一位管理員打開時舊憑證作廢。關閉留著憑證（關著時沒用）。"""
        if not enabled and not resource_manager.exists(self._dir() / STATE_FILE):
            return Outcome(value=DevChannelState())

        def _switch() -> Outcome[DevChannelState]:
            state = self._state_for_write()
            if enabled:
                keep = state.token_hash if state.enabled_by == human_id else None
                now = get_current_epoch()
                state = state.model_copy(
                    update={"enabled_by": human_id, "enabled_at": now, "token_hash": keep}
                )
            state = state.model_copy(update={"enabled": enabled})
            self._write_state(state)
            return Outcome(value=state)

        return await self._locked("switch the dev channel", _switch)

    async def create_credential(self, human_id: str) -> Outcome[str]:
        """開關開著、而且是開啟者本人才產生；舊憑證立刻失效，明文只回這一次。"""
        if not resource_manager.exists(self._dir() / STATE_FILE):
            return Outcome(refusal=REFUSED_OFF)  # 沒打開過：不建資料夾

        def _create() -> Outcome[str]:
            state = self._state_for_write()
            if not state.enabled:
                return Outcome(refusal=REFUSED_OFF)
            if state.enabled_by != human_id:
                return Outcome(refusal=REFUSED_NOT_ENABLER)
            token = new_token()
            self._write_state(state.model_copy(update={"token_hash": hash_token(token)}))
            return Outcome(value=token)

        return await self._locked("create a dev channel credential", _create)

    async def revoke_credential(self) -> Outcome[bool]:
        """作廢憑證（清掉雜湊）。"""
        if not resource_manager.exists(self._dir() / STATE_FILE):
            return Outcome(value=True)

        def _revoke() -> Outcome[bool]:
            self._write_state(self._state_for_write().model_copy(update={"token_hash": None}))
            return Outcome(value=True)

        return await self._locked("revoke the dev channel credential", _revoke)

    def list_reports(
        self, *, after: int, limit: int, status: str | None = None
    ) -> tuple[list[DevReport], int]:
        """編號大於 ``after`` 的回報（舊到新，最多 ``limit`` 則）與目前最新的編號。"""
        reports = sorted(self._channel_for_read().reports, key=lambda r: r.id)
        latest = reports[-1].id if reports else 0
        picked = [r for r in reports if r.id > after and (status is None or r.status == status)]
        return picked[:limit], latest

    def get_report(self, report_id: int) -> DevReport | None:
        """一則回報；沒有回 None。"""
        return next((r for r in self._channel_for_read().reports if r.id == report_id), None)

    def _closed_for(self, credential_hash: str | None) -> bool:
        """開發者寫入在鎖裡再確認一次：開關還開著、憑證沒換（閘到拿到鎖之間可能被關或作廢）。"""
        state = self._state_for_write()
        return not state.enabled or not state.token_hash or state.token_hash != credential_hash

    async def set_report_status(
        self, report_id: int, status: ReportStatus, *, credential_hash: str | None
    ) -> Outcome[DevReport]:
        """只往前（new → seen → handled）；同一個狀態不做事、不更新時間。"""

        def _set() -> Outcome[DevReport]:
            if self._closed_for(credential_hash):
                return Outcome(refusal=REFUSED_CLOSED)
            data = self._channel_for_write(get_current_epoch())
            report = next((r for r in data.reports if r.id == report_id), None)
            if report is None:
                return Outcome(refusal=REFUSED_NOT_FOUND)
            current = REPORT_STATUS_ORDER.index(report.status)
            wanted = REPORT_STATUS_ORDER.index(status)
            if wanted < current:
                return Outcome(refusal=REFUSED_BACKWARDS)
            if wanted == current:
                return Outcome(value=report)
            updated = report.model_copy(update={"status": status, "status_at": get_current_epoch()})
            data.reports = [updated if r.id == report_id else r for r in data.reports]
            self._write(data)
            return Outcome(value=updated)

        return await self._locked("set a dev report status", _set)

    async def add_announcement(
        self, text: str, targets: list[str] | None, *, credential_hash: str | None
    ) -> Outcome[int]:
        """存一則公告；超過 ``MAX_ANNOUNCEMENTS`` 時去掉最舊的（公告不是使用者資料）。"""

        def _add() -> Outcome[int]:
            if self._closed_for(credential_hash):
                return Outcome(refusal=REFUSED_CLOSED)
            now = get_current_epoch()
            data = self._channel_for_write(now)
            new = Announcement(
                id=data.next_announcement_id, created_at=now, text=text, targets=targets
            )
            data.announcements = [*data.announcements, new][-MAX_ANNOUNCEMENTS:]
            data.next_announcement_id += 1
            self._write(data)
            return Outcome(value=new.id)

        return await self._locked("store a dev announcement", _add)

    def _read_unread_locked(self, identity: AgentIdentity) -> list[Announcement]:
        try:
            data = self._parse_channel()
        except ValueError:
            self._warn_once(CHANNEL_FILE)
            return []
        if data is None:
            return []
        seen = set(data.seen.get(identity.agent_id, []))
        unread = [a for a in data.announcements if _visible(a, identity) and a.id not in seen]
        if unread:
            existing = {a.id for a in data.announcements}
            data.seen[identity.agent_id] = sorted((seen | {a.id for a in unread}) & existing)
            self._write(data)
        return unread


@lru_cache(maxsize=1)
def _shared_store() -> DevChannelStore:
    return DevChannelStore()


def get_dev_channel_store() -> DevChannelStoreProtocol:
    """程序裡共用的那一份（agent 這一側：工具、提醒層）。"""
    return _shared_store()


def get_dev_channel_admin_store() -> DevChannelAdminStore:
    """同一份，管理員入口只看得到開關與憑證。"""
    return _shared_store()


def get_dev_channel_dev_store() -> DevChannelDevStore:
    """同一份，開發者入口只看得到開關（給閘）、回報與公告。"""
    return _shared_store()

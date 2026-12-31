"""Touka 和使用者電腦上小幫手之間的工作佇列（ADR-0312）.

小幫手主動來拿工作（長輪詢），電腦上不開連線入口。佇列只在記憶體，和 ``ask_user_store``
一樣假設單一行程；Touka 重啟後舊工作全部作廢，小幫手的 confirm 會失敗，不會執行。

搬移、刪除要人在小幫手的視窗核准。按下核准後小幫手要先 ``confirm``，Touka 回成功才動手，
所以工作被取消、逾時、Touka 重啟時都不會執行。
"""

from __future__ import annotations

import asyncio
import math
import re
import secrets
from collections import deque
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from src.models.local_bridge import (
    INSTANCE_PATTERN,
    MAX_CONTAINED_NAMES,
    MAX_JOB_RESULT_BYTES,
    MAX_OPEN_NAME_CHARS,
    MAX_PICTURE_RESULT_BYTES,
    MAX_REQUESTER_CHARS,
    MAX_RESULT_CODE_CHARS,
    PICTURES_FIELD,
    PROTOCOL_VERSION,
    UNSAFE_TEXT_PATTERN,
    LocalDecision,
    LocalEndLease,
    LocalFolderList,
    LocalFolderSeen,
    LocalJob,
    LocalJobResult,
    LocalLeaseSeen,
    LocalLeaseStatus,
    LocalOpenResult,
    LocalPollResponse,
    LocalRevokeResult,
    LocalRunDecision,
    LocalRunEndedView,
    LocalRunList,
    LocalRunView,
    LocalWorkspaceResult,
    helper_reports_runs,
    helper_takes_workspace,
)
from src.services.local_bridge_log import HelperConnectionLog
from src.utils.command_preview import shown_command
from src.utils.local_bridge_gate import MayUse, settled
from src.utils.local_bridge_signing import (
    DECIDED_BY_OPEN_REQUEST,
    args_digest,
    sign_open_request,
    sign_revoke,
    sign_run,
    sign_workspace,
    text_fingerprint,
)
from src.utils.time_utils import get_current_epoch_ms, get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from src.models.local_bridge import (
        LocalFolderEntry,
        LocalFolderReport,
        LocalLeaseReport,
        LocalNetworkReport,
        LocalRevokeRequest,
        LocalRunReport,
        LocalWorkspaceSeen,
        WorkspaceLease,
    )
    from src.services.local_folder_access import Seen

MAX_PENDING_JOBS: Final = 8
MAX_CANCELLED_IDS: Final = 32

READ_WAIT_SECONDS: Final = 30.0
# 預覽要掃整份清單，資料夾很大時比讀檔久；要在小幫手記得預覽號碼的 540 秒內（ADR-0317）
PREVIEW_WAIT_SECONDS: Final = 120.0
DECISION_WAIT_SECONDS: Final = 600.0
# 小幫手比 Touka 早放棄，才不會 Touka 回「沒核准」之後小幫手還按得下去
HELPER_DECISION_MARGIN_SECONDS: Final = 60.0
HELPER_EXECUTION_LIMIT_SECONDS: Final = 300.0
# 跑程式（ADR-0353）：小幫手最多等人 540 秒；誰決定的都給一樣久，小幫手自己也可能改成要人按
RUN_DECISION_SECONDS: Final = 540.0
RUN_WAIT_SECONDS: Final = 630.0
# 比小幫手的執行上限寬，結果才送得回來
EXECUTION_WAIT_SECONDS: Final = 330.0
# Docker 預設 10 秒就強殺，輪詢結束後還要留時間給關機清理
POLL_HOLD_SECONDS: Final = 5.0
ONLINE_WINDOW_SECONDS: Final = 20.0
CHECK_INTERVAL_SECONDS: Final = 1.0
# 這麼久沒來輪詢才說「小幫手沒連上」（ADR-0397）；比上線的判斷寬，偶爾慢一點不算
AWAY_SECONDS: Final = 120.0
# 開放名單（ADR-0330）：小幫手名單沒變也每 30 秒送一次，超過這麼久沒有新的就當作沒有
FOLDER_REPORT_MAX_AGE_SECONDS: Final = 75.0
# 記下被拒絕的輪詢帶的版本號，只收這個範圍
_MIN_NOTED_PROTOCOL: Final = 1
_MAX_NOTED_PROTOCOL: Final = 99

CODE_OFFLINE: Final = "helper_offline"
CODE_BUSY: Final = "helper_busy"
CODE_NO_DECISION: Final = "no_decision"
CODE_TIMED_OUT: Final = "timed_out"
CODE_RESULT_UNKNOWN: Final = "result_unknown"
CODE_PAIRING_CHANGED: Final = "pairing_changed"
# 正在連線的小幫手看不懂這件工作；沒有交給它
CODE_HELPER_TOO_OLD: Final = "helper_too_old"
# 等的時候，這個靈魂被拿掉了那個資料夾（ADR-0376）；一定什麼都沒做
CODE_FOLDER_TAKEN: Final = "folder_taken"
# 現在查不到還能不能用（資料庫剛好忙，ADR-0378）；一定什麼都沒做，稍後可以再試
CODE_FOLDER_UNCLEAR: Final = "folder_unclear"
_WHY_NOT: Final = {MayUse.NO: CODE_FOLDER_TAKEN, MayUse.UNKNOWN: CODE_FOLDER_UNCLEAR}
# 還沒送出去、查不到的：每隔這麼久再看，超過這麼久就不等了（等到工作的期限會變成沒有人決定）
UNCLEAR_LOOK_SECONDS: Final = 0.5
UNCLEAR_SECONDS: Final = 10.0

ACTION_NEEDING_CONFIRM: Final = "propose"
ACTION_PREVIEW: Final = "preview"
ACTION_REQUEST_OPEN: Final = "request_open"
ACTION_REVOKE: Final = "revoke"
ACTION_REQUEST_WORKSPACE: Final = "request_workspace"
ACTION_RUN: Final = "run"
ACTION_RUN_OUTPUT: Final = "run_output"
ACTION_RUN_STOP: Final = "run_stop"
ACTION_RUN_PRESENCE: Final = "run_presence"
_NEEDING_CONFIRM: Final = frozenset({ACTION_NEEDING_CONFIRM, ACTION_RUN})
# 交給小幫手之後就可能已經做了（開放請求、工作區設定是人在小幫手視窗按的，縮小名單驗章就做，
# 都不經 confirm；ADR-0320、ADR-0384、ADR-0330）
_MUTATING_WITHOUT_CONFIRM: Final = frozenset(
    {"create_folder", "create_file", ACTION_REQUEST_OPEN, ACTION_REQUEST_WORKSPACE, ACTION_REVOKE}
)

# 開放請求（ADR-0320）：小幫手視窗開這麼久（小幫手自己也定同一個值，parity 測試核對），
# Touka 多等 30 秒給加名單與回報
OPEN_DECISION_SECONDS: Final = 120.0
OPEN_WAIT_SECONDS: Final = 150.0
# 一整份工作區設定（ADR-0384）：使用守則長，要看得到最後才按得下去
WORKSPACE_DECISION_SECONDS: Final = 300.0
WORKSPACE_WAIT_SECONDS: Final = 330.0
WORKSPACE_OK_CODES: Final = frozenset({"accepted", "no_change"})
CODE_NEEDS_NEW_PAIRING: Final = "needs_new_pairing"
CODE_BAD_RESULT: Final = "bad_result"
CODE_UNKNOWN: Final = "unknown"
_OPENED_FIELDS: Final = frozenset({"name", "writable"})
# 已經在開放的資料夾裡、包住了已開放的資料夾（ADR-0330 2b）
CODE_ALREADY_OPEN: Final = "already_open"
_ALREADY_OPEN_FIELDS: Final = frozenset({"name", "writable", "usable"})
_CONTAINS_FIELDS: Final = frozenset({"contains"})
# 縮小名單（ADR-0330 2b）：小幫手回的錯誤代碼只認這幾個，其他一律當成不確定有沒有改
_REVOKE_HELPER_CODES: Final = frozenset(
    {
        "not_found",
        "helper_exposed",
        "bad_signature",
        CODE_NEEDS_NEW_PAIRING,
        "io_error",
        # 改不成「關掉上網」：名單已經變了；和「停掉了，但小幫手沒存成」（ADR-0383）
        "run_not_executable",
        "stopped_not_saved",
    }
)
# 沒有說成功，但可能已經改了
REVOKE_UNSURE: Final = (CODE_RESULT_UNKNOWN, CODE_BAD_RESULT, "io_error", "stopped_not_saved")
_REVOKE_STAMP_FIELDS: Final = frozenset({"name", "instance", "revision"})
_INSTANCE: Final = re.compile(INSTANCE_PATTERN)
# 小幫手回的代碼與名稱會顯示在設定頁：代碼只收小寫英數與底線，名稱不收控制字元與改變顯示方向的字元
_RESULT_CODE: Final = re.compile(rf"[a-z0-9_]{{1,{MAX_RESULT_CODE_CHARS}}}")
_UNSAFE_NAME_CHAR: Final = re.compile(UNSAFE_TEXT_PATTERN)


# Windows 磁碟在 Git Bash、WSL、Docker Desktop 裡的寫法
_POSIX_DRIVE: Final = re.compile(
    r"//?(?:mnt/(?:host/)?|run/desktop/mnt/host/|host_mnt/)?([A-Za-z]):?(/.*)?"
)


def _as_host_path(value: str) -> str | None:
    """POSIX 寫法的 Windows 磁碟換成磁碟路徑；其他 POSIX 絕對路徑是容器裡的預設值，當作取不到。"""
    if not PurePosixPath(value).is_absolute():
        return value
    drive = _POSIX_DRIVE.fullmatch(value)
    if drive is None:
        return None
    return f"{drive.group(1).upper()}:{drive.group(2) or '/'}"


def host_mount_roots(*sources: str) -> list[str]:
    """主機上已經掛進容器的路徑。小幫手只拿來多擋，不會因此多開放。"""
    converted = (_as_host_path(source.strip()) for source in sources if source.strip())
    return [path for path in converted if path is not None]


def _monotonic_seconds() -> float:
    return get_monotonic_ms() / 1000


_TOUKA_WAITS: Final = {
    ACTION_NEEDING_CONFIRM: DECISION_WAIT_SECONDS,
    ACTION_PREVIEW: PREVIEW_WAIT_SECONDS,
    ACTION_REQUEST_OPEN: OPEN_WAIT_SECONDS,
    ACTION_REQUEST_WORKSPACE: WORKSPACE_WAIT_SECONDS,
    ACTION_RUN: RUN_WAIT_SECONDS,
}
_HELPER_WAITS: Final = {
    ACTION_NEEDING_CONFIRM: DECISION_WAIT_SECONDS - HELPER_DECISION_MARGIN_SECONDS,
    ACTION_PREVIEW: PREVIEW_WAIT_SECONDS,
    ACTION_REQUEST_OPEN: OPEN_DECISION_SECONDS,
    ACTION_REQUEST_WORKSPACE: WORKSPACE_DECISION_SECONDS,
}


def _touka_wait(action: str) -> float:
    """Touka 等這件工作多久。"""
    return _TOUKA_WAITS.get(action, READ_WAIT_SECONDS)


def _helper_wait(action: str) -> float:
    """小幫手要在幾秒內決定；比 Touka 早放棄，才不會 Touka 不等了小幫手還在做。"""
    return _HELPER_WAITS.get(action, READ_WAIT_SECONDS)


def _failure(code: str) -> LocalJobResult:
    return LocalJobResult(status="error", code=code)


# 收掉的開放視窗可能帶「包住了哪些」（ADR-0330 2b）
_CONTAINS_CODES: Final = frozenset({"not_opened", CODE_NO_DECISION})
# Touka 自己判斷的縮小名單失敗：沒交出去的（離線、忙、逾時、配對換了）和交出去後不確定的
_REVOKE_TOUKA_CODES: Final = frozenset(
    {CODE_OFFLINE, CODE_BUSY, CODE_TIMED_OUT, CODE_PAIRING_CHANGED, CODE_RESULT_UNKNOWN}
)


@dataclass(frozen=True)
class RunTicket:
    """跑一個程式另外要帶的：一次性號碼，與小幫手問「還要不要」時 Touka 怎麼查（ADR-0353）。

    ``check`` 把要等的（讀檔、讀資料庫）做完，回一個馬上就有答案的函式，None 是不要。那個函式收工作
    編號，答應的同時登記這件工作；它和通道自己的檢查一口氣做完，中間沒有別的事插得進來。
    """

    nonce: str
    check: Callable[[], Awaitable[Callable[[str], bool] | None]]
    decide_within: float = RUN_DECISION_SECONDS


@dataclass
class _Job:
    id: str
    action: str
    args: dict[str, Any]
    requester: str
    deadline: float
    decision: LocalDecision | LocalRunDecision | None = None
    run: RunTicket | None = None
    guard: Callable[..., MayUse] | None = None  # 這個靈魂還能不能用那個資料夾
    unclear_since: float | None = None
    sent: bool = False
    asked: bool = False  # 小幫手問過了：跑程式只回答一次
    confirmed: bool = False
    result: LocalJobResult | None = field(default=None)

    @property
    def may_have_run(self) -> bool:
        """小幫手可能已經動手了，失敗時不能說沒事。"""
        return self.confirmed or (self.sent and self.action in _MUTATING_WITHOUT_CONFIRM)

    def standing(self, *seen: Seen) -> MayUse:
        """靈魂還能不能用那個資料夾；可能已經動手的照舊等結果，不再問。"""
        if self.guard is None or self.may_have_run:
            return MayUse.YES
        return self.guard(*seen)


@dataclass(frozen=True)
class _FolderReport:
    """小幫手最近一次回報的開放名單，只在記憶體。"""

    generation: int
    instance: str
    revision: int
    exposed: bool
    folders: tuple[LocalFolderEntry, ...]
    omitted: int
    received_at: float
    # 小幫手自己說的次數；``revision`` 在 Touka 縮小名單時會先往後調
    told: int


@dataclass(frozen=True)
class _NetworkReport:
    """哪些資料夾能上網（路徑 → 能不能）、最後一份有人同意的設定做到哪裡，只在記憶體。"""

    instance: str
    revision: int
    folders: Mapping[str, bool]
    workspace: LocalWorkspaceSeen | None


@dataclass(frozen=True)
class _RunReport:
    """小幫手最近一次回報的租約與程式，指令已經遮過；只在記憶體。"""

    told: LocalRunReport
    received_at: float


class HelperNow(NamedTuple):
    """小幫手現在的樣子，記設定變動用（ADR-0397）；能不能做什麼都不看它。``None`` 是還不知道。"""

    online: bool | None = None
    version: str | None = None
    since_ms: int | None = None  # 這次連上的時間；沒連上時是最後一次來的時間
    gone_ms: int | None = None  # 這次連上之前，最後一次來的時間
    lease: LocalLeaseSeen | None = None
    lease_ends_ms: int | None = None  # 最後一個租約到期的時間


class LocalBridge:
    """一次只服務一個小幫手；後來的輪詢取代先前的。"""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = _monotonic_seconds,
        check_interval: float = CHECK_INTERVAL_SECONDS,
    ) -> None:
        self._clock = clock
        self._check_interval = check_interval
        self._generation: int | None = None
        self._jobs: dict[str, _Job] = {}
        self._queue: deque[_Job] = deque()
        self._cancelled: deque[str] = deque(maxlen=MAX_CANCELLED_IDS)
        self._waiters: set[asyncio.Event] = set()
        self._poll_seq = 0
        self._last_poll: float | None = None
        self._helper_version: str | None = None
        # 開放名單與版本不符（ADR-0330），都只在記憶體；換配對時清掉
        self._report: _FolderReport | None = None
        self._network: _NetworkReport | None = None
        self._mismatch: tuple[float, int] | None = None
        # 租約與程式現在怎麼樣（ADR-0353 PR 7a），只拿來顯示與告訴靈魂什麼時候變
        self._run_report: _RunReport | None = None
        # 小幫手回報的租約（編號, 用 Touka 時鐘算的到期時間）與「要結束哪個」，只在記憶體。
        # 只供參考：真正決定能不能跑的是小幫手；有權杖的人也能假造回報。
        self._lease: tuple[str, float] | None = None
        # 配對的人要結束的租約（編號、它自己到期的時間）
        self._end_lease: tuple[str, float] | None = None
        self._forget_contact()
        self.log = HelperConnectionLog(clock)

    def _forget_contact(self) -> None:
        """``helper_now`` 要的：從什麼時候開始等它來、連上沒有、最後說的租約。時間是 epoch。"""
        self._watched_from = self._clock()
        self._last_poll_ms: int | None = None
        self._connected: tuple[int, int | None] | None = None
        self._lease_seen: LocalLeaseSeen | None = None
        self._lease_ends_ms: int | None = None

    def _seen_recently(self) -> bool:
        return (
            self._last_poll is not None and self._clock() - self._last_poll <= ONLINE_WINDOW_SECONDS
        )

    @property
    def online(self) -> bool:
        """最近有沒有來輪詢。發現斷線時寫一行日誌（沒有計時器，有人看才知道）。"""
        online = self._seen_recently()
        if not online and self._last_poll is not None:
            self.log.offline(self._last_poll)
        return online

    @property
    def helper_version(self) -> str | None:
        """上線中的小幫手版本。"""
        return self._helper_version if self.online else None

    @property
    def version_problem(self) -> str | None:
        """最近被拒絕的輪詢是哪一邊版本舊；連線中、或超過上線期限就不算。"""
        mismatch = self._mismatch
        if self.online or mismatch is None:
            return None
        noted_at, protocol = mismatch
        if self._clock() - noted_at > ONLINE_WINDOW_SECONDS:
            return None
        return "helper_older" if protocol < PROTOCOL_VERSION else "touka_older"

    def note_mismatch(self, protocol: int) -> None:
        """權杖對、版本不同的輪詢。呼叫端要先驗過權杖，別人留不下紀錄。"""
        if protocol != PROTOCOL_VERSION and _MIN_NOTED_PROTOCOL <= protocol <= _MAX_NOTED_PROTOCOL:
            self._mismatch = (self._clock(), protocol)
            self.log.mismatch(protocol)

    def lease_active(self) -> bool:
        """小幫手在線、回報有租約、還沒到期。

        只反映小幫手的回報（配對的帳號不能用時路由不記租約）。PR 6 的閘門用它之外，派工當下
        還要另外嚴格查帳號，並把帳號標記與租約編號綁進工作的章（ADR-0353）。
        """
        lease = self._lease
        return self.online and lease is not None and self._clock() < lease[1]

    def lease_for_run(self) -> str | None:
        """現在可以拿來跑程式的租約編號。配對的人要結束、小幫手還沒回報的，就算沒有了。"""
        lease = self._lease
        if lease is None or not self.lease_active() or self._end_lease is not None:
            return None
        return lease[0]

    def lease_replaced(self, lease_id: str) -> bool:
        """小幫手回報的是別的租約了。沒有回報不算：暫停中、剛重開、離線時都不回報。"""
        return self._lease is not None and self._lease[0] != lease_id

    @property
    def generation(self) -> int | None:
        """現在的配對世代；換過就不是同一個小幫手了。"""
        return self._generation

    def lease_seconds_left(self) -> int:
        """租約還剩幾秒；只看 poll 回報的，沒有是 0。"""
        lease = self._lease
        return math.ceil(lease[1] - self._clock()) if lease and self.lease_active() else 0

    def _held_lease(self) -> tuple[str, float] | None:
        """現在開著的租約：poll 帶的，沒帶就看回報（暫停中的不帶）。只給人看、只能要求結束。"""
        if self.lease_active():
            return self._lease
        fresh = self._fresh_run_report()
        if fresh is None or fresh.told.lease.id is None:
            return None
        end = fresh.received_at + (fresh.told.lease.remaining_seconds or 0)
        return (fresh.told.lease.id, end) if self.online and self._clock() < end else None

    def lease_view(self) -> LocalLeaseStatus:
        """設定頁看的租約狀態（只給配對的人）。poll 說有就有；它沒說時，回報才說得出是哪一種。"""
        if not self.online:
            return LocalLeaseStatus(state="unknown")
        fresh, held, polled = self._fresh_run_report(), self._held_lease(), self.lease_active()
        seen = None if fresh is None else fresh.told.lease
        asked = None if self._end_lease is None else self._end_lease[0]
        status = LocalLeaseStatus(
            state="unknown",
            last_end=None if seen is None else seen.last_end,
            blocked=[] if fresh is None else list(fresh.told.blocked),
        )
        # 手上可能還是上一次 poll 的租約：小幫手說結束了，就不能又說有效。檔案還沒寫好、
        # 讀不到的不算結束；已經又開了一個的要看得到新的
        if seen and seen.state == "none" and seen.last_end and seen.last_end.id == asked:
            status.state, status.lease_id = "ended", asked
        elif held is not None and (polled or (seen is not None and seen.state == "paused")):
            status.state = "ending" if asked == held[0] else "active" if polled else "paused"
            status.lease_id = held[0]
            status.remaining_seconds = math.ceil(held[1] - self._clock())
            status.paused = [] if polled or seen is None else list(seen.paused)
        elif seen is not None and seen.id is None:
            status.state = seen.state
        return status

    def request_end_lease(self, lease_id: str) -> bool:
        """配對的人要小幫手結束這個租約（暫停中的也可以）。不是目前這一個就不記，回 False。"""
        lease = self._held_lease()
        if lease is None or lease[0] != lease_id:
            return False
        if self._end_lease is None:
            self.log.write("was asked to end lease %.6s from the settings page", lease_id)
        self._end_lease = lease
        self._notify()
        return True

    def _note_lease(self, lease: LocalLeaseReport | None, refused: LocalLeaseReport | None) -> None:
        """記下這次 poll 回報的租約。

        「要結束」留到小幫手回報別的編號、換配對，或那個租約到期。沒回報不代表放掉了：暫停中、
        剛重開的小幫手也不回報。
        """
        self.log.lease(None if self._lease is None else self._lease[0], lease, refused)
        if self._connected is None or self._away():  # （又）連上了：斷線前說的租約不算，等它再說
            self._connected = (get_current_epoch_ms(), self._last_poll_ms)
            self._lease_seen = None
        if lease is None:
            self._lease = None
            if not helper_reports_runs(self._helper_version):  # 太舊的不說是暫停還是結束
                self._lease_seen = None
        else:
            self._lease = (lease.id, self._clock() + lease.remaining_seconds)
            told = {"id": lease.id, "remaining_seconds": lease.remaining_seconds}
            told |= {"state": "active", "paused": [], "last_end": None}
            self._lease_seen = LocalLeaseSeen.model_validate(told)
            self._lease_ends_ms = get_current_epoch_ms() + lease.remaining_seconds * 1000
        reported = lease or refused
        if reported is not None and self._end_lease and reported.id != self._end_lease[0]:
            self._end_lease = None

    def _away(self) -> bool:
        """太久沒來輪詢；從沒來過的，從開始等它算起。"""
        since = self._watched_from if self._last_poll is None else self._last_poll
        return self._clock() - since > AWAY_SECONDS

    def helper_now(self) -> HelperNow:
        """現在的樣子。剛啟動、剛換配對、還沒來過的不算沒連上。"""
        if self._away():
            return HelperNow(online=False, since_ms=self._last_poll_ms)
        if self._connected is None:
            return HelperNow()
        told = (self._lease_seen, self._lease_ends_ms)
        return HelperNow(True, self._helper_version, *self._connected, *told)

    def _end_lease_reply(self) -> LocalEndLease | None:
        end = self._end_lease
        if end is None or self._clock() >= end[1]:
            return None
        return LocalEndLease(lease_id=end[0])

    def accept_report(self, generation: int, report: LocalFolderReport) -> None:
        """收下小幫手回報的開放名單。別的配對的、同一次啟動裡較舊的都不收。"""
        if generation != self._generation or _is_older(report, self._report):
            return
        self._report = _FolderReport(
            generation=generation,
            instance=report.instance,
            revision=report.revision,
            exposed=report.exposed,
            folders=tuple(report.folders),
            omitted=report.omitted,
            received_at=self._clock(),
            told=report.revision,
        )

    def accept_network(self, generation: int, report: LocalNetworkReport) -> None:
        """收下小幫手回報的能不能上網（ADR-0383）。不收的和 ``accept_report`` 一樣。"""
        if generation != self._generation or _is_older(report, self._network):
            return
        folders = {entry.path: entry.network for entry in report.folders}
        self._network = _NetworkReport(report.instance, report.revision, folders, report.workspace)

    def workspace_seen(self, job_id: str | None) -> bool | None:
        """有人按了同意的這一件還在不在做；做完了（``False``）的，手上的名單一定已經有結果。

        ``None`` 是不知道：沒提到這一件、名單還沒跟上或是別次啟動的、太久沒回報（ADR-0384）。
        """
        report, known = self._report, self._network
        if self.folder_list().state != "ok" or report is None or known is None:
            return None
        if known.workspace is None or known.workspace.job != job_id:
            return None
        if report.instance != known.instance:
            return None
        if known.workspace.working:
            return True
        return None if report.told < known.revision else False

    def workspace_lease(self, job_id: str | None) -> WorkspaceLease | None:
        """做完的這一件，小幫手說順便開的租約怎樣了；還不能算數的、沒說的是 ``None``。"""
        if self.workspace_seen(job_id) is not False or self._network is None:
            return None
        told = self._network.workspace
        return None if told is None else told.lease

    def is_waiting(self, job_id: str) -> bool:
        """這一件還排著，小幫手還沒拿走。"""
        job = self._jobs.get(job_id)
        return job is not None and not job.sent

    @property
    def helper_start(self) -> str | None:
        """小幫手現在是哪一次啟動；兩份回報還不是同一次送的，是 ``None``。"""
        report, known = self._report, self._network
        same = report is not None and known is not None and report.instance == known.instance
        return known.instance if same and known is not None else None

    def _network_as_of(self, report: _FolderReport) -> Mapping[str, bool]:
        """和這份名單對得上的；比名單舊、別次啟動的都不算，當成不確定。"""
        known = self._network
        if known is None or known.instance != report.instance or known.revision < report.revision:
            return {}
        return known.folders

    def folder_list(self) -> LocalFolderList:
        """設定頁看的開放名單：離線、還沒回報、太久沒回報都不給清單。"""
        if not self.online:
            return LocalFolderList(state="offline")
        report = self._report
        if report is None or report.generation != self._generation:
            return LocalFolderList(state="waiting")
        if self._clock() - report.received_at > FOLDER_REPORT_MAX_AGE_SECONDS:
            return LocalFolderList(state="stale")
        network = self._network_as_of(report)
        folders = [
            LocalFolderSeen(**entry.model_dump(), network=network.get(entry.path))
            for entry in report.folders
        ]
        return LocalFolderList(
            state="ok", exposed=report.exposed, folders=folders, omitted=report.omitted
        )

    def accept_run_report(self, generation: int, report: LocalRunReport) -> None:
        """收下回報的租約與程式（指令要先遮過）。不收的和 ``accept_report`` 一樣。

        只和還沒過時的比：假造一份次數很大的，最多擋到它過時。
        """
        current = self._fresh_run_report()
        if generation != self._generation or _is_older(report, current.told if current else None):
            return
        self._run_report = _RunReport(report, self._clock())
        if report.lease.state != "active":
            # 還開著的照 poll 說的：帳號一時讀不到時 poll 不算數，但不是結束
            self._lease_seen = report.lease

    def _fresh_run_report(self) -> _RunReport | None:
        """這個配對的、沒有過時的回報。"""
        report = self._run_report
        if report is None or self._clock() - report.received_at > FOLDER_REPORT_MAX_AGE_SECONDS:
            return None
        return report

    @property
    def waiting_job(self) -> str | None:
        """小幫手的視窗正在等人按的工作編號。只影響畫面，不能當成有沒有核准。"""
        fresh = self._fresh_run_report()
        return None if fresh is None else fresh.told.waiting

    def run_list(self) -> LocalRunList:
        """設定頁看的程式：離線、還沒回報、太久沒回報都不給清單。"""
        if not self.online:
            return LocalRunList(state="offline")
        if self._run_report is None:
            return LocalRunList(state="waiting")
        fresh = self._fresh_run_report()
        if fresh is None:
            return LocalRunList(state="stale")
        passed = int(self._clock() - fresh.received_at)
        running = [LocalRunView(**row.model_dump()) for row in fresh.told.running]
        recent = [LocalRunEndedView(**row.model_dump()) for row in fresh.told.recent]
        for row in running:
            row.seconds += passed
        for row in recent:
            row.ended_seconds_ago += passed
        return LocalRunList(state="ok", waiting=fresh.told.waiting, running=running, recent=recent)

    def _notify(self) -> None:
        for waiter in self._waiters:
            waiter.set()

    async def _wait(self, timeout: float) -> None:
        waiter = asyncio.Event()
        self._waiters.add(waiter)
        try:
            await asyncio.wait_for(waiter.wait(), timeout)
        except TimeoutError:
            pass
        finally:
            self._waiters.discard(waiter)

    def apply_revoke(
        self,
        generation: int,
        request: LocalRevokeRequest,
        stamp: tuple[str, int],
        done: LocalRevokeResult,
    ) -> None:
        """縮小名單成功後，記憶體裡的清單跟著改（ADR-0330 2b），設定頁重新讀就是新的。

        照小幫手**回報**做了什麼改（``done``），不照請求的改法：可以跑程式的資料夾要改成只能讀，
        也是整筆拿掉（ADR-0353 PR 3b）。

        ``stamp`` 是小幫手存檔後的（啟動編號, 修改次數）：縮小之前就在路上的舊回報晚到時會被
        丟掉。啟動編號和手上那份不同（小幫手剛重開、新的回報還沒到）就不改，直接清掉。手上那份
        比這次縮小還新（之後又在主視窗改過，而且先到）時，它已經含這次的改動，照它不動。
        """
        report = self._report
        if generation != self._generation or report is None:
            return
        instance, revision = stamp
        if report.instance != instance:
            self._report = None
            return
        if report.revision > revision:
            return
        same = [
            entry.name == request.name and entry.path == request.path for entry in report.folders
        ]
        if done.removed:
            folders = tuple(e for e, hit in zip(report.folders, same, strict=True) if not hit)
        elif done.network is False:
            folders = report.folders
        else:
            # 改成只能讀時一併不可執行（可以跑程式的資料夾一定可寫）
            folders = tuple(
                e.model_copy(update={"writable": False, "executable": False}) if hit else e
                for e, hit in zip(report.folders, same, strict=True)
            )
        self._report = replace(report, folders=folders, revision=revision)
        known = self._network
        if known is None or known.instance != instance or known.revision >= revision:
            return
        # 中間還有別的改動：別的資料夾能不能上網要等下一份回報才知道
        network = dict(known.folders) if known.revision == revision - 1 else {}
        if done.network is False:
            network[request.path] = False
        self._network = replace(known, revision=revision, folders=network)

    def invalidate(self, generation: int) -> None:
        """換權杖或解除配對：掛著的輪詢作廢、工作全部失敗、上線狀態清掉。

        配對檔不見重建時世代號會變小，所以這裡不比大小；呼叫端要傳當下最新的世代號。
        """
        self._generation = generation
        self._poll_seq += 1
        self._last_poll = None
        self._helper_version = None
        self._report = None
        self._network = None
        self._run_report = None
        self._mismatch = None
        self._lease = None
        self._end_lease = None
        self._forget_contact()
        self.log.reset()
        for job in self._jobs.values():
            job.result = _failure(CODE_RESULT_UNKNOWN if job.may_have_run else CODE_PAIRING_CHANGED)
        self._jobs.clear()
        self._queue.clear()
        self._cancelled.clear()
        self._notify()

    def _next_job(self) -> _Job | None:
        """能送的第一件。查不到能不能用的留在原來的位置，後面的先送；太久就不等了。"""
        unclear, found = [], None
        while self._queue and found is None:
            job = self._queue.popleft()
            if job.id not in self._jobs:
                continue
            if job.action == ACTION_REQUEST_WORKSPACE and not helper_takes_workspace(
                self._helper_version,
                new_fields=bool(job.args.get("create") or job.args.get("start_lease")),
            ):  # 看正在輪詢的這一個：排進來之後可能換回舊的，它收到看不懂的工作會斷線
                self._fail(job, CODE_HELPER_TOO_OLD)
                continue
            answer = job.standing()
            if answer is MayUse.YES:
                job.sent, found = True, job
                continue
            if job.unclear_since is None:
                job.unclear_since = self._clock()
            waited = self._clock() - job.unclear_since
            if answer is MayUse.UNKNOWN and waited < UNCLEAR_SECONDS:
                unclear.append(job)
            else:  # 名單剛改、還沒叫收回的也在這裡
                self._refuse(job, answer)
        self._queue.extendleft(reversed(unclear))
        return found

    def _drain_cancelled(self) -> list[str]:
        cancelled = list(self._cancelled)
        self._cancelled.clear()
        return cancelled

    @staticmethod
    def _describe(job: _Job) -> LocalJob:
        return LocalJob(
            id=job.id,
            action=job.action,
            args=job.args,
            requester=job.requester,
            decide_within=job.run.decide_within if job.run else _helper_wait(job.action),
            decision=job.decision,
        )

    async def poll(
        self,
        generation: int,
        helper_version: str,
        *,
        hold: float = POLL_HOLD_SECONDS,
        lease: LocalLeaseReport | None = None,
        refused_lease: LocalLeaseReport | None = None,
    ) -> LocalPollResponse | None:
        """等下一件工作。回 None 表示這個權杖世代已經作廢。

        小幫手回報了要結束的租約時馬上回，不等；沒回報時照樣帶著，但照平常等。
        ``refused_lease`` 是小幫手回報、但不算數的租約，只寫日誌。
        """
        if self._generation is None:
            self._generation = generation
        if generation == self._generation:
            self._note_lease(lease, refused_lease)
        self._poll_seq += 1
        mine = self._poll_seq
        self._notify()
        deadline = self._clock() + hold
        started = _monotonic_seconds()
        while True:
            if generation != self._generation:
                return None
            if mine != self._poll_seq:
                return LocalPollResponse()
            before = self._helper_version
            self.log.polled(self._seen_recently(), self._last_poll, before, helper_version)
            self._last_poll, self._last_poll_ms = self._clock(), get_current_epoch_ms()
            self._helper_version = helper_version
            job = self._next_job()
            cancelled = self._drain_cancelled()
            end_lease = self._end_lease_reply()
            # 回報了別的租約時要求已經清掉，所以還在就是同一個
            ending = end_lease is not None and (lease or refused_lease) is not None
            # 假時鐘不會自己走，實際經過時間也算，測試和實際都不會卡住
            elapsed = _monotonic_seconds() - started
            remaining = min(deadline - self._clock(), hold - elapsed)
            if job is not None or cancelled or ending or remaining <= 0:
                return LocalPollResponse(
                    job=self._describe(job) if job is not None else None,
                    cancelled=cancelled,
                    end_lease=end_lease,
                )
            await self._wait(min(remaining, UNCLEAR_LOOK_SECONDS) if self._queue else remaining)

    async def submit(
        self,
        action: str,
        args: dict[str, Any],
        requester: str,
        *,
        signer: Callable[[str], LocalDecision | LocalRunDecision] | None = None,
        run: RunTicket | None = None,
        guard: Callable[..., MayUse] | None = None,
    ) -> LocalJobResult:
        """交一件工作給小幫手，等結果。呼叫端被取消時，小幫手下次輪詢會知道。

        ``signer`` 拿到這件工作的編號後蓋章（ADR-0317）；鑰匙不進通道。``run`` 只有跑程式才有。
        ``guard`` 說這個靈魂還能不能用那個資料夾（ADR-0376），不能等別的；查不到時在這裡稍等再問。
        停止程式、縮小名單不受件數限制，也排在最前面：一直讀大資料夾，不能讓人停不掉、收不回來。
        """
        stopping = action in {ACTION_RUN_STOP, ACTION_REVOKE}
        # 查過之後、送到這裡之前可能被拿掉。先等完這一個，下面到排進去之前都沒有 await
        allowed = await settled(guard) if guard is not None else MayUse.YES
        if not self.online:
            return _failure(CODE_OFFLINE)
        if len(self._jobs) >= MAX_PENDING_JOBS and not stopping:
            return _failure(CODE_BUSY)
        if allowed is not MayUse.YES:
            return _failure(_WHY_NOT[allowed])
        job_id = secrets.token_urlsafe(16)
        job = _Job(
            id=job_id,
            action=action,
            args=args,
            requester=requester[:MAX_REQUESTER_CHARS],
            deadline=self._clock() + _touka_wait(action),
            decision=signer(job_id) if signer is not None else None,
            run=run,
            guard=guard,
        )
        self._jobs[job.id] = job
        (self._queue.appendleft if stopping else self._queue.append)(job)
        self._notify()
        try:
            result = await self._await_outcome(job)
        except asyncio.CancelledError:
            self._abandon(job)
            raise
        if result.status != "ok":
            return result
        after = await settled(job.standing)  # 等的時候被拿掉了：看到的內容不給
        return result if after is MayUse.YES else _failure(_WHY_NOT[after])

    def _abandon(self, job: _Job) -> None:
        if self._jobs.pop(job.id, None) is not None and job.sent:
            self._cancelled.append(job.id)
            self._notify()

    def withdraw_refused(self, *seen: Seen) -> bool:
        """名單改了：還沒動手、靈魂已經不能用的收回來；可能做了的、查不到的照舊等。回有沒有查不到的。"""
        answers = [(job, job.standing(*seen)) for job in self._jobs.values()]
        for job, answer in answers:
            if answer is MayUse.NO:
                self._refuse(job, answer)
        return any(answer is MayUse.UNKNOWN for _job, answer in answers)

    def _refuse(self, job: _Job, answer: MayUse) -> None:
        self._fail(job, _WHY_NOT[answer])

    def _fail(self, job: _Job, code: str) -> None:
        job.result = _failure(code)
        self._abandon(job)
        self._notify()

    def _stalled_outcome(self, job: _Job) -> LocalJobResult | None:
        if self._clock() >= job.deadline:
            if job.may_have_run:
                return _failure(CODE_RESULT_UNKNOWN)
            return _failure(CODE_NO_DECISION if job.action in _NEEDING_CONFIRM else CODE_TIMED_OUT)
        if not self.online:
            return _failure(CODE_RESULT_UNKNOWN if job.may_have_run else CODE_OFFLINE)
        return None

    async def _await_outcome(self, job: _Job) -> LocalJobResult:
        while job.result is None:
            outcome = self._stalled_outcome(job)
            if outcome is not None:
                self._abandon(job)
                return outcome
            await self._wait(self._check_interval)
        return job.result

    def confirm(self, job_id: str, generation: int) -> bool:
        """人按了核准。只有還等得到結果的搬移、刪除清單才回 True，回 False 就不能動手。"""
        job = self._waiting(job_id, generation, ACTION_NEEDING_CONFIRM)
        if job is None:
            return False
        answer = job.standing()
        if answer is not MayUse.YES:
            self._refuse(job, answer)
            return False
        self._confirmed(job)
        return True

    async def settle(self, job_id: str) -> None:
        """``confirm`` 之前叫：人剛按的核准，不因為資料庫忙一下就作廢。"""
        job = self._jobs.get(job_id)
        if job is not None:
            await settled(job.standing)

    def is_run(self, job_id: str) -> bool:
        """這件工作是不是跑程式；確認的問法與回法不同。"""
        job = self._jobs.get(job_id)
        return job is not None and job.action == ACTION_RUN

    async def confirm_run(self, job_id: str, generation: int, nonce: str) -> bool:
        """小幫手要啟動程式了，還要不要（ADR-0353）。只回答一次，有一樣不對就是不要。"""
        job = self._waiting(job_id, generation, ACTION_RUN)
        if job is None or job.run is None or job.asked:
            return False
        if not secrets.compare_digest(job.run.nonce, nonce):
            return False
        job.asked = True
        final = await job.run.check()
        # 從這裡到回答之間沒有 await：等的時候被撤回、過期、換配對的都不算
        if final is None or self._waiting(job_id, generation, ACTION_RUN) is not job:
            return False
        if not final(job_id):
            return False
        self._confirmed(job)
        return True

    def _waiting(self, job_id: str, generation: int, action: str) -> _Job | None:
        """還在等確認的那件工作。"""
        job = self._jobs.get(job_id)
        if (
            job is None
            or generation != self._generation
            or job.action != action
            or not job.sent
            or job.confirmed
            or self._clock() >= job.deadline
        ):
            return None
        return job

    def _confirmed(self, job: _Job) -> None:
        job.confirmed = True
        job.deadline = self._clock() + EXECUTION_WAIT_SECONDS
        self._notify()

    def result_limit(self, job_id: str, generation: int, result: LocalJobResult) -> int:
        """這份結果最多多大。還在等、要了圖的 ``read``，剛好回一張圖，才放寬（ADR-0399）。"""
        job = self._jobs.get(job_id)
        asked = (
            job is not None
            and generation == self._generation
            and job.sent
            and job.action == "read"
            and job.args.get(PICTURES_FIELD) is True
        )
        if asked and result.is_one_picture():
            return MAX_PICTURE_RESULT_BYTES
        return MAX_JOB_RESULT_BYTES

    def deliver(self, job_id: str, generation: int, result: LocalJobResult) -> bool:
        """小幫手回報結果。清單與程式沒有經過 confirm 就不能回報成功。"""
        job = self._jobs.get(job_id)
        if job is None or generation != self._generation or not job.sent:
            return False
        if job.action in _NEEDING_CONFIRM and result.status == "ok" and not job.confirmed:
            return False
        job.result = result
        del self._jobs[job_id]
        self._notify()
        return True


def _is_older(
    report: LocalFolderReport | LocalNetworkReport | LocalRunReport,
    current: _FolderReport | _NetworkReport | LocalRunReport | None,
) -> bool:
    """同一次啟動裡，比手上這份舊。"""
    return (
        current is not None
        and current.instance == report.instance
        and report.revision < current.revision
    )


def shown_run_report(report: LocalRunReport) -> LocalRunReport:
    """指令換成給人看的開頭（遮過金鑰、沒有怪字元）：收下之前就換，原文不留。可能慢，放執行緒。"""

    def shown(command: str) -> str:
        return _UNSAFE_NAME_CHAR.sub(" ", shown_command(command)) or " "

    return report.model_copy(
        update={
            "running": [
                row.model_copy(update={"command": shown(row.command)}) for row in report.running
            ],
            "recent": [
                row.model_copy(update={"command": shown(row.command)}) for row in report.recent
            ],
        }
    )


def open_request_signer(key: bytes, path: str) -> Callable[[str], LocalDecision]:
    """開放請求的章（ADR-0320）：拿到工作編號後才蓋，每次一個新的一次性號碼。鑰匙不進通道。"""
    fingerprint = text_fingerprint(path)

    def sign(job_id: str) -> LocalDecision:
        nonce = secrets.token_urlsafe(16)
        return LocalDecision(
            nonce=nonce,
            digest=fingerprint,
            shown=fingerprint,
            decided_by=DECIDED_BY_OPEN_REQUEST,
            signature=sign_open_request(key, job_id=job_id, nonce=nonce, path=path),
        )

    return sign


def run_signer(
    key: bytes, args: Mapping[str, str], nonce: str, decided_by: str
) -> Callable[[str], LocalRunDecision]:
    """跑一個程式的章（ADR-0353）：拿到工作編號後才蓋。號碼由呼叫端產生，確認時要對同一個。"""
    digest = args_digest(args)

    def sign(job_id: str) -> LocalRunDecision:
        return LocalRunDecision(
            nonce=nonce,
            digest=digest,
            decided_by=decided_by,
            signature=sign_run(
                key, job_id=job_id, nonce=nonce, digest=digest, decided_by=decided_by
            ),
        )

    return sign


def _shown_name(value: object) -> bool:
    """小幫手回的資料夾名稱能不能顯示在設定頁：長度、控制字元與改變顯示方向的字元、單獨的代理字元。"""
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_OPEN_NAME_CHARS
        and _UNSAFE_NAME_CHAR.search(value) is None
        and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)
    )


def _contained_names(data: object) -> list[str] | None:
    """「包住了哪些」：1～64 個能顯示的名稱，格式不對回 None。"""
    if not isinstance(data, dict) or set(data) != _CONTAINS_FIELDS:
        return None
    names = data["contains"]
    if not isinstance(names, list) or not 1 <= len(names) <= MAX_CONTAINED_NAMES:
        return None
    return names if all(_shown_name(name) for name in names) else None


_BAD_OPEN_RESULT: Final = LocalOpenResult(status="error", code=CODE_BAD_RESULT)


def _refused_open_result(result: LocalJobResult) -> LocalOpenResult:
    code = result.code or CODE_UNKNOWN
    if _RESULT_CODE.fullmatch(code) is None:
        return _BAD_OPEN_RESULT
    if result.data is None:
        return LocalOpenResult(status=result.status, code=code)
    contains = _contained_names(result.data) if code in _CONTAINS_CODES else None
    if contains is None:
        return _BAD_OPEN_RESULT
    return LocalOpenResult(status=result.status, code=code, contains=contains)


def open_result_from(result: LocalJobResult) -> LocalOpenResult:
    """小幫手的回報換成設定頁看的結果。格式不對的當成錯誤，不回給模型看的英文說明。"""
    if result.status != "ok":
        return _refused_open_result(result)
    data = result.data
    if not isinstance(data, dict) or not _shown_name(data.get("name")):
        return _BAD_OPEN_RESULT
    if result.code == CODE_ALREADY_OPEN and set(data) == _ALREADY_OPEN_FIELDS:
        if isinstance(data["writable"], bool) and isinstance(data["usable"], bool):
            return LocalOpenResult(
                status="already_open",
                name=data["name"],
                writable=data["writable"],
                usable=data["usable"],
            )
    elif result.code is None and set(data) == _OPENED_FIELDS and isinstance(data["writable"], bool):
        return LocalOpenResult(status="opened", name=data["name"], writable=data["writable"])
    return _BAD_OPEN_RESULT


def revoke_signer(key: bytes, name: str, path: str, change: str) -> Callable[[str], LocalDecision]:
    """縮小名單的章（ADR-0330 2b）：拿到工作編號後才蓋，每次一個新的一次性號碼。"""

    def sign(job_id: str) -> LocalDecision:
        nonce = secrets.token_urlsafe(16)
        return LocalDecision(
            nonce=nonce,
            digest=text_fingerprint(path),
            shown=text_fingerprint(name),
            decided_by=DECIDED_BY_OPEN_REQUEST,
            signature=sign_revoke(
                key, job_id=job_id, nonce=nonce, name=name, path=path, change=change
            ),
        )

    return sign


def workspace_signer(key: bytes, args: Mapping[str, object]) -> Callable[[str], LocalDecision]:
    """工作區設定的章（ADR-0384）：路徑、每一格設定、靈魂名單都綁進去，每次一個新的一次性號碼。"""
    digest = args_digest(args)

    def sign(job_id: str) -> LocalDecision:
        nonce = secrets.token_urlsafe(16)
        return LocalDecision(
            nonce=nonce,
            digest=digest,
            shown=digest,
            decided_by=DECIDED_BY_OPEN_REQUEST,
            signature=sign_workspace(key, job_id=job_id, nonce=nonce, digest=digest),
        )

    return sign


def workspace_result_from(result: LocalJobResult) -> LocalWorkspaceResult:
    """小幫手的回報換成設定頁看的結果。看不懂的都是不確定，不會說成同意了或沒有改。

    格式對、只是沒看過的代碼照樣轉出去，由畫面說「不確定」（ADR-0384「給 W4 的規則」）。
    """
    code = result.code or ""
    if result.data is None:
        if result.status != "ok" and _RESULT_CODE.fullmatch(code):
            return LocalWorkspaceResult(status=result.status, code=code)
        if result.status == "ok" and code in WORKSPACE_OK_CODES:
            return LocalWorkspaceResult(status=code)
    return LocalWorkspaceResult(status="error", code=CODE_BAD_RESULT)


_BAD_REVOKE_RESULT: Final = LocalRevokeResult(status="error", code=CODE_BAD_RESULT)


def _revoke_done(data: object) -> tuple[LocalRevokeResult, tuple[str, int]] | None:
    """成功的回報，格式不對回 None。

    名稱，拿掉（removed 是 True）、改成只能讀（writable 是 False）、關掉上網（network 是 False）
    擇一，加上存檔後的啟動編號與修改次數。
    """
    if not isinstance(data, dict) or not _shown_name(data.get("name")):
        return None
    instance, revision = data.get("instance"), data.get("revision")
    if (
        not isinstance(instance, str)
        or _INSTANCE.fullmatch(instance) is None
        or type(revision) is not int
        or revision < 0
    ):
        return None
    keys = set(data)
    if keys == _REVOKE_STAMP_FIELDS | {"removed"} and data["removed"] is True:
        done = LocalRevokeResult(status="done", name=data["name"], removed=True)
    elif keys == _REVOKE_STAMP_FIELDS | {"writable"} and data["writable"] is False:
        done = LocalRevokeResult(status="done", name=data["name"], writable=False)
    elif keys == _REVOKE_STAMP_FIELDS | {"network"} and data["network"] is False:
        done = LocalRevokeResult(status="done", name=data["name"], network=False)
    else:
        return None
    return done, (instance, revision)


def revoke_result_from(result: LocalJobResult) -> tuple[LocalRevokeResult, tuple[str, int] | None]:
    """小幫手對縮小名單的回報換成設定頁看的結果，和成功時的（啟動編號, 修改次數）。

    不認得的代碼與格式不對的回報都當成不確定有沒有改（``bad_result``），不會說成沒有改。
    """
    if result.status != "ok":
        code = result.code
        if code in _REVOKE_HELPER_CODES or code in _REVOKE_TOUKA_CODES:
            return LocalRevokeResult(status="error", code=code), None
        return _BAD_REVOKE_RESULT, None
    done = _revoke_done(result.data) if result.code is None else None
    if done is None:
        return _BAD_REVOKE_RESULT, None
    return done


@lru_cache(maxsize=1)
def get_local_bridge() -> LocalBridge:
    """全行程共用的通道。"""
    return LocalBridge()

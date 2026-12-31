"""小幫手的主流程（ADR-0312、ADR-0317、ADR-0320、ADR-0330）.

拿工作、分派、等人核准（或核對 Touka 照模式的決定）、確認之後才動手、回報。
開放請求跳視窗，人按核准就加進名單，不經 Touka 確認；已經開放的位置直接回。
工作區設定（ADR-0384）也跳視窗，按了同意只回「已同意」，之後由主視窗做。
Touka 設定頁縮小名單（拿掉、改成只能讀）驗章後直接做，不跳視窗。
"""

from __future__ import annotations

import logging
import secrets
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Protocol

from touka_local.connection import (
    AuthLost,
    ConnectionLost,
    HelloRefused,
    LeaseNotAccepted,
    NotTouka,
    ProtocolMismatch,
    ToukaOlder,
)
from touka_local.errors import Refused
from touka_local.floors import plan_entries, window_reason
from touka_local.folder_report import FolderReporter, tell_network
from touka_local.grants import LIST_UNREADABLE
from touka_local.lease import (
    LEASE_ACCOUNT_UNREAD,
    LEASE_EXPOSED,
    LEASE_NO_CONTACT,
    LEASE_TOUKA_OLD,
    REASON_TOUKA,
    AccountUnknown,
    LeaseBook,
    LeaseSources,
)
from touka_local.open_request import (
    OPEN_ALREADY_OPEN,
    OPEN_DECISION_SECONDS,
    REASON_CONTAINS,
    REASON_INTERNAL,
    REASON_UNREADABLE,
    REMEMBERED_NONCES,
    STATE_NOT_OPENABLE,
    STATE_OPENABLE,
    OpenPause,
    OpenRequest,
    already_open,
    checking,
    contained_by,
    verify_open_request,
)
from touka_local.operations import ApplyLimits, Plan
from touka_local.paths import related
from touka_local.protocol import (
    ACCOUNT_BLOCKED,
    ACCOUNT_UNKNOWN,
    DECIDED_BY_HELPER_WINDOW,
    OFFER_NOT_STARTED,
    PROTOCOL_VERSION,
    RUN_ACTIONS,
    ProtocolError,
    folder_report,
    network_report,
    result_payload,
)
from touka_local.revoke import (
    CHANGE_NO_NETWORK,
    CHANGE_READ_ONLY,
    CHANGE_REMOVE,
    revoke_data,
    verify_revoke,
)
from touka_local.run_jobs import RUN_STOP, RunJobs, RunSources
from touka_local.run_report import RunReporter, run_news
from touka_local.run_request import (
    MIN_ASK_SECONDS,
    RUN_ASKING,
    RUN_NOT_TOLD,
    RUN_STARTED,
    RunRequest,
)
from touka_local.run_until import RunUntil
from touka_local.runs import WITHDRAWN
from touka_local.signing import decision_signature_ok, text_fingerprint
from touka_local.touka_folder import FOLDER_UNCHECKED
from touka_local.view import preview_text
from touka_local.workspace import (
    ACCEPTED,
    NO_CHANGE,
    WORKSPACE_DECISION_SECONDS,
    WorkspaceRequest,
    look_at_place,
    verify_workspace,
    what_to_do,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from touka_local.approval import ApprovalGate, PendingApproval
    from touka_local.fsops import Clock
    from touka_local.grants import GrantBook
    from touka_local.lease import LeaseSignal
    from touka_local.operations import Operations
    from touka_local.protocol import EndLease, Job, PollResponse
    from touka_local.runs import Running, Runs

logger = logging.getLogger(__name__)

HELPER_EXECUTION_LIMIT_SECONDS: Final = 300.0
RETRY_SECONDS: Final = 3.0
# 回覆沒有工作時，兩次 poll 之間至少隔這麼久；有工作的馬上再拿（ADR-0353 PR 3c-1）
MIN_POLL_INTERVAL_SECONDS: Final = 1.0
# 超過這麼久沒有收到帳號標記就當作不知道，租約暫停（ADR-0353 PR 3c-2）：偷到登入的人先解除配對，
# 小幫手就再也收不到「改過密碼」的通知。夠 Touka 重啟或更新映像用
CONTACT_LIMIT_SECONDS: Final = 600.0
# 和 Touka 的佇列上限相同
MAX_JOB_THREADS: Final = 8
# 取消可能比工作先到；等人按的視窗最久開 9 分鐘，這段時間撤回的都要記得
REMEMBERED_CANCELS: Final = 256
# 還沒回的工作，記得是哪個配對送來的；回過就忘掉，留下來的只有撤回的那些
REMEMBERED_JOBS: Final = 1_000
# 結束小幫手時，最多等靈魂的程式停下、收乾淨這麼久
CLOSE_WAIT_SECONDS: Final = 5.0
# 預覽的一次性號碼只在記憶體、只用一次；比 Touka 等決定的時間短（ADR-0317）
PREVIEW_LIFETIME_SECONDS: Final = 540.0
MAX_PREVIEWS: Final = 8

STATE_STARTING: Final = "starting"
STATE_ONLINE: Final = "online"
STATE_OFFLINE: Final = "offline"
STATE_UNPAIRED: Final = "unpaired"
STATE_UPGRADE_NEEDED: Final = "upgrade_needed"
STATE_EXPOSED: Final = "exposed"
# 協議第 5 版：打招呼確認不了對方、Touka 太舊、配對要重新產生。都沒驗證過，只改顯示
STATE_NOT_TOUKA: Final = "not_touka"
STATE_TOUKA_OLDER: Final = "touka_older"
STATE_NEEDS_NEW_PAIRING: Final = "needs_new_pairing"
STATE_PAIRING_CHANGED: Final = "pairing_changed"

# Touka 設定頁縮小名單之後，主視窗說做了哪一種（view.py 的 _TOUKA_CHANGES）
_TOUKA_DID: Final = {
    CHANGE_REMOVE: "touka_removed",
    CHANGE_READ_ONLY: "touka_read_only",
    CHANGE_NO_NETWORK: "touka_no_network",
}
NOTICE_NOT_CONFIRMED: Final = "not_confirmed"
NOTICE_NOT_DELIVERED: Final = "result_not_delivered"
NOTICE_FINISHED: Final = "finished"
NOTICE_APPLY_FAILED: Final = "apply_failed"
NOTICE_PARTLY_DONE: Final = "partly_done"

# 配對失效、換了，或小幫手被看見：等人按的指令收掉，不告訴 Touka，只告訴人
_CUT_OFF: Final = "run_cut_off"

CLOSE_NOW: Final = "now"
CLOSE_WAIT: Final = "wait"
CLOSE_BLOCKED: Final = "blocked"

# 等人按的指令自己關掉時，這幾種是人做的（停止、收回、換租約），不算 Touka 讓視窗關掉
_CLOSED_BY_PERSON: Final = frozenset({"run_stopped", "run_no_lease", "run_other_lease"})

_ACTIONS_WITH_DECISION: Final = frozenset(
    {"propose", "request_open", "request_workspace", "revoke", "run"}
)

_FALLBACK_MESSAGE: Final = "The local helper refused this request."
_MODEL_MESSAGES: Final = {
    "bad_path": "That path is not valid. Use folder name/relative path with forward slashes.",
    "bad_request": "The request was malformed.",
    "bad_target": "That action needs a file or folder inside an open folder.",
    "not_open": "That name is not one of the folders the user opened.",
    "read_only": "The user opened that folder as read only.",
    "protected": "That folder is protected and cannot be used.",
    "git_project": "Git projects cannot be used through this tool.",
    "link": "Links and cloud placeholders cannot be used through this tool.",
    "hard_link": "That file has another name elsewhere on this computer, so it is not read.",
    "in_use": "Another program is using that right now. Try again later.",
    "not_found": "Nothing exists at that path.",
    "exists": "Something already exists there; nothing is ever overwritten.",
    "not_a_file": "That path is not a file.",
    "not_a_folder": "That path is not a folder.",
    "not_text": "That file is not plain text.",
    "too_large": "That is too large.",
    "read_too_large": (
        "That file is too large: at most 512 KB of text, or 4 MB for a PNG, JPEG or WebP picture. "
        "If it is a picture, ask the user for a smaller copy, or make one with a program "
        "if that folder can run programs."
    ),
    "too_many": "That is too many items for one request.",
    "secret_name": "That file looks like a secret, so it is not read.",
    "file_type": "Only .txt, .md and .log files can be created.",
    "file_name": (
        "That name cannot be used for something new: it starts with a dot, contains a "
        "character that looks like a path separator, a space or nothing at all, or is "
        "a file other tools read automatically."
    ),
    "odd_name_inside": (
        "Something inside that folder has a name this tool cannot handle safely, "
        "so the folder cannot be moved or deleted as a whole."
    ),
    "extension_changed": "A move cannot change the file extension.",
    "cross_drive": "Moves cannot cross drives.",
    "conflict": "Items in the list overlap each other.",
    "changed": "The files changed while this was being prepared.",
    "user_rejected": "The user rejected this list. Nothing was changed.",
    "approval_busy": "Something else is waiting for the user. Wait for that answer first.",
    "approval_cooldown": "A window was just closed. Do not send another request right away.",
    "helper_busy": "The local helper is handling too many requests.",
    "not_supported": "This version of the local helper does not do that yet.",
    "run_command_size": (
        "The command is empty or too long: at most 7,000 characters, and 16 KiB in UTF-8 together "
        "with its input."
    ),
    "run_command_lines": (
        "A command is one line, without a line break at the end either. Join steps with &&, and "
        "put longer text in the input."
    ),
    "run_command_names": (
        "The path of that folder has & ^ ( ) or % in it, so a command with % could run part of the "
        "name. Use relative paths instead of %CD% and the like, or put the text in the input."
    ),
    "run_no_subfolder": "There is no such subfolder, it is a link, or its path is too long.",
    "run_patch_folder": (
        "The files every command needs could not be put in place. Something on the computer may be "
        "holding them: try again. If it keeps happening, the user can find why in the helper log."
    ),
    "run_command_text": (
        "The command or its input has characters a person cannot see, such as control characters, "
        "zero-width or right-to-left marks, or the invisible part of some emoji. "
        "Only visible text, spaces and tabs are taken, and line breaks in the input."
    ),
    "run_no_lease": (
        "The user has not started a lease, so programs cannot run on their computer. "
        "Only the user can start one, from the local helper's tray icon."
    ),
    "run_other_lease": "The lease changed. Send the command again.",
    "run_repeated": "That command was already sent once. Ask for a new one.",
    "run_not_executable": (
        "The user did not open that folder for running programs. "
        "Only the user can, in the local helper window."
    ),
    "run_folder_paused": (
        "That folder cannot run programs right now. If its internet access was just changed, "
        "sending the command once more will do; otherwise the local helper window says why."
    ),
    "run_network_open": (
        "That folder can reach the internet now, but the command was let through on the condition "
        "that it could not. Sending the command once more will do."
    ),
    "run_touka_folder": (
        "Other accounts on the user's computer can change the Touka folder, or it could not "
        "be checked, so nothing can run. The local helper window shows how to fix it."
    ),
    "helper_closing": "The user is closing the local helper.",
    "run_not_confirmed": "Touka no longer wants this command, or could not be asked.",
    "run_paused": (
        "The lease is paused, so nothing can run right now. "
        "The reason is shown in the local helper window."
    ),
    "run_not_stopped": (
        "Something an earlier command started is still running and could not be stopped, so "
        "nothing new can start. Tell the user to look at the local helper window."
    ),
    "run_settling": (
        "What the last command in that folder started is still being cleaned up. "
        "Wait a few seconds and try again."
    ),
    "run_no_program": (
        "The .exe in this command is not in the folder, or it or a folder on the way is a link. "
        "Nothing was run."
    ),
    "run_too_many": "Four programs are already running. Wait for one to end or stop one.",
    "run_too_often": "Too many commands were started in the last hour. Try again later.",
    "run_stopped": "The user stopped everything while this command was starting.",
    "run_withdrawn": "Touka took this command back.",
    "run_crowded": (
        "Almost all the window resources Windows has are in use, or the helper cannot check them "
        "right now, so nothing new starts. Close some programs and try again."
    ),
    "run_late": "The command took too long to start, so it was not run.",
    "run_failed": (
        "Windows could not start the program, or the helper could not write it down. The user can "
        "find the details in the helper log."
    ),
    "run_log_write": "The helper could not write the command to its log, so it was not run.",
    "run_log_broken": (
        "The log of this lease cannot be read. The user has to start a new lease in the helper."
    ),
    "run_log_full": (
        "The log of this lease is full. The user has to start a new lease in the helper."
    ),
    "run_unknown": (
        "The helper has no such run under this lease: it never started, was started before the "
        "helper was restarted, or is too old and its output is gone."
    ),
    "run_not_caged": (
        "The program was not shut in the way it has to be, so it was ended before it ran."
    ),
    "run_desktop": "The separate desktop for the program could not be made, so it was not run.",
    "run_elevated": (
        "The helper is running as administrator, so it does not start programs. The user has to "
        "open it normally."
    ),
    "run_loopback": (
        "A tool on this computer lets this folder reach local services (a loopback exemption), so "
        "nothing runs in it. The user has to remove that exemption."
    ),
    "run_no_job": (
        "Programs could not be started so that they can always be stopped, so nothing was run. "
        "The user has to open the helper in the usual way."
    ),
    "run_needs_window": (
        "The user just turned off approving by Touka's mode. Send the command again: the local "
        "helper will ask them."
    ),
    "run_window_size": (
        "The user has to read this command before it runs, and it is too long to read: at most "
        "4,000 characters together with its input, and 120 lines of input. Split it up."
    ),
    "asks_paused": (
        "Several lists or commands in a row were turned down or taken back, so the local helper "
        "is not asking about new ones for a while. Talk to the user first."
    ),
    "run_rejected": "The user rejected this command. Nothing was run.",
    "run_no_answer": "The user did not answer in time. Nothing was run.",
    "bad_signature": "The local helper could not verify that this request came from Touka.",
    "needs_new_pairing": "The local helper has no key for this pairing. Pair again.",
    "open_paused": "The local helper is not taking folder requests for a while.",
    "not_opened": "The user did not open that folder.",
    "not_openable": "That place cannot be opened. The reason is shown in the helper window.",
    "exec_remove_only": "A folder that runs programs can only be taken off the list.",
    "python_only_new": "Python is only put into a folder when it is first opened.",
    "lease_not_with_this": "That folder is already open, so no lease was started with it.",
    "recently_vacated": (
        "Something was moved away from or deleted at that place in the last 7 days. "
        "To avoid quietly replacing it, ask the user to create it themselves or pick "
        "another name."
    ),
    "journal_unreadable": (
        "The local helper cannot read one of its batch records, so it will not create "
        "anything. The user has to check the helper window."
    ),
    "helper_exposed": (
        "The local helper stopped because its own files are inside a folder Touka can reach. "
        "The user has to fix this on their computer."
    ),
}


class Client(Protocol):
    """Touka 的連線。"""

    def pairing_fingerprint(self) -> str:
        """權杖加鑰匙的指紋；只換連接埠不變。"""

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        """先確認對方是 Touka，再拿下一件工作；順便回報租約（編號、剩下秒數）。"""

    def confirm(self, job_id: str) -> bool:
        """確認工作還在。"""

    def confirm_run(self, job_id: str, nonce: str) -> bool:
        """啟動程式之前確認工作還在；要有 Touka 的章。"""

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        """回報結果。"""

    def report_folders(self, payload: dict[str, Any]) -> bool:
        """回報開放名單（ADR-0330）。"""

    def report_network(self, payload: dict[str, Any]) -> int:
        """回報每個資料夾能不能上網（ADR-0383），回狀態碼。"""

    def report_runs(self, payload: dict[str, Any]) -> int:
        """回報租約與程式（ADR-0353 PR 7a），回狀態碼。"""


@dataclass
class _Running:
    job_id: str
    stop: threading.Event


@dataclass(frozen=True)
class _Preview:
    """一份預覽：一次性號碼對到的清單與顯示文字的指紋。"""

    plan: Plan
    shown: str
    expires: float
    # 預覽時就碰到的底線：卡片會說「小幫手還會跳視窗」，之後原因消失也照樣跳
    reason: str | None = None


@dataclass(frozen=True)
class _SeenAccount:
    """最近一次收到的帳號標記（帳號不能用是 None）、那時的配對指紋與時間。"""

    mark: str | None
    pairing: str
    at: float


def _refused_payload(exc: Refused) -> dict[str, Any]:
    message = _MODEL_MESSAGES.get(exc.code, _FALLBACK_MESSAGE)
    if exc.detail:
        message = f"{message} ({exc.detail})"
    return result_payload("refused", code=exc.code, message=message)


def _notice_after(payload: dict[str, Any], *, delivered: bool) -> str:
    """做完之後要告訴人的話：只有每一項都做了才能說做完。"""
    if payload["status"] != "ok":
        return NOTICE_APPLY_FAILED
    if not delivered:
        return NOTICE_NOT_DELIVERED
    report = payload["data"]
    complete = all(item["status"] == "done" for item in report["items"])
    if complete and not report.get("journal_incomplete"):
        return NOTICE_FINISHED
    return NOTICE_PARTLY_DONE


def _check_supported(job: Job) -> None:
    """決定只能出現在搬移、刪除清單、開放請求與縮小名單的章（ADR-0320、ADR-0330），以及跑程式。"""
    if job.decision is not None and job.action not in _ACTIONS_WITH_DECISION:
        raise Refused("bad_request")


def _is_plan(plan: object) -> bool:
    return isinstance(plan, Plan)


def _contains_data(plan: object) -> dict[str, Any] | None:
    """包住開放資料夾的請求收掉時，連同包住了哪些回給 Touka（ADR-0330 2b）；其他的照舊沒有。"""
    if isinstance(plan, OpenRequest) and plan.contains:
        return {"contains": list(plan.contains)}
    return None


def _is_run_request(plan: object) -> bool:
    return isinstance(plan, RunRequest)


def _is_openable(plan: object) -> bool:
    return isinstance(plan, OpenRequest) and plan.openable


def _asks_for_a_folder(plan: object) -> bool:
    """開放請求或工作區設定：停收的規則、沒核准時回的代碼都一樣。"""
    return isinstance(plan, OpenRequest | WorkspaceRequest)


def _can_be_agreed(plan: object) -> bool:
    return isinstance(plan, WorkspaceRequest) and plan.openable


def _is_old_pairings(plan: object) -> bool:
    """換了配對就收掉的視窗。"""
    return isinstance(plan, RunRequest | WorkspaceRequest)


class HelperService:
    """把連線、動作和核准關卡接起來。"""

    def __init__(
        self,
        *,
        client: Client | None,
        operations: Operations,
        gate: ApprovalGate,
        grants: GrantBook,
        clock: Clock,
        spawn: Callable[[Callable[[], None]], None],
        folder_problem: Callable[[], str | None],
        decision_key: Callable[[], bytes | None] = lambda: None,
        following: Callable[[], bool] = lambda: False,
        mode_reset: Callable[[], float | None] = lambda: None,
        until: RunUntil | None = None,
        folder_now: Callable[[], str | None] = lambda: FOLDER_UNCHECKED,
        away: Callable[[], bool] = lambda: True,
        runs: Runs | None = None,
    ) -> None:
        self._client = client
        self._lease: LeaseSignal | None = None
        self._last_had_job = False
        self._operations = operations
        self._gate = gate
        self._grants = grants
        self._clock = clock
        self._spawn = spawn
        self._folder_problem = folder_problem
        self._decision_key = decision_key
        self._following = following
        self._mode_reset = mode_reset
        # 可以跑到什麼時候（ADR-0353 PR 4c-1）：這裡寫「Touka 的消息」那一格
        self.until = until or RunUntil(mono=clock, wall=operations.wall_time)
        self._runs = runs
        self._run_jobs = RunJobs(
            RunSources(
                key=decision_key,
                following=following,
                away=away,
                until=self.until,
                lease=self._current_lease,
                grants=grants,
                folder_now=folder_now,
                closing=lambda: self._closing,
                confirm=self._confirm_run,
                withdrawn=lambda job_id: job_id in self._cancelled,
                withdraw=self._withdraw_run,
                sender=self._sender_of,
                ask=self._ask_run,
                clock=clock,
                runs=runs,
            )
        )
        # 人按了「結束小幫手」：從這一刻起不收新的程式
        self._closing = False
        self._closing_since = 0.0
        self._previews: dict[str, _Preview] = {}
        self._lock = threading.Lock()
        self._job_slots = threading.BoundedSemaphore(MAX_JOB_THREADS)
        # 停止另外算：別的工作占滿了也停得掉（ADR-0353 PR 6b）
        self._stop_slots = threading.BoundedSemaphore(MAX_JOB_THREADS)
        # 拿掉資料夾、關掉上網也是：看大資料夾的占滿了也收得回（ADR-0353 決定 6 的修訂）
        self._revoke_slots = threading.BoundedSemaphore(MAX_JOB_THREADS)
        self._running: _Running | None = None
        self._cancelled: list[str] = []
        # 開放請求（ADR-0320）與縮小名單（ADR-0330 2b）用過的一次性號碼、開放請求的停收規則，
        # 都只在 self._lock 裡讀寫
        self._open_nonces: list[str] = []
        self._open_pause = OpenPause()
        # 開放資料夾的位置只有一個（ADR-0384）：誰在做。工作編號，主視窗自己的是空字串
        self._opening_for: str | None = None
        # 最後一份人按了同意的工作區設定（工作編號、送來的配對）
        self._workspace = ("", "")
        # 順便開的租約怎麼樣了（ADR-0398）：沒有要求是 None，還不知道是空字串
        self._workspace_lease: str | None = None
        # 要人按的清單與指令合在一起算，和開放請求分開；停收只擋跳視窗，照模式的照做
        self._ask_pause = OpenPause()
        # 還沒回的工作是哪個配對送來的
        self._senders: dict[str, str] = {}
        self.state = STATE_STARTING if client is not None else STATE_UNPAIRED
        # 收到的帳號標記，或為什麼不知道（原因代碼）。一次換掉整個值，Tk 執行緒讀不到一半
        self._account: _SeenAccount | str = LEASE_NO_CONTACT
        # 開放名單的回報（ADR-0330）：每次啟動一個新的編號，Touka 靠它知道修改次數從頭算
        self._instance = secrets.token_urlsafe(16)
        self._reporter = FolderReporter(clock=clock)
        # 租約與程式的回報（ADR-0353 PR 7a）；每送一次加一，Touka 靠它丟掉晚到的舊回報
        self._run_reporter = RunReporter(clock=clock)
        self._run_revision = 0
        self.notice = ""
        self.last_report: dict[str, Any] | None = None
        # 最近一次名單的變動：開放請求核准後的結果，或 Touka 設定頁縮小名單（ADR-0330 2b）。
        # (代碼, 名稱)，主視窗顯示用；不含 Touka 送來的路徑
        self.open_outcome: tuple[str, str | None] | None = None
        # 要人按的指令後來怎麼了（代碼、資料夾名稱），主視窗拿走顯示（ADR-0353 PR 4d）
        self.run_notices: list[tuple[str, str]] = []
        # 開不了執行緒、還沒告訴 Touka 的（工作、內容），輪詢的執行緒再送
        self._unsent: list[tuple[str, dict[str, Any]]] = []

    @property
    def open_paused_until(self) -> float | None:
        """開放請求停收到什麼時候（小幫手時鐘）；沒有停收回 None。"""
        with self._lock:
            return self._open_pause.paused_until(self._clock())

    @property
    def asks_paused_until(self) -> float | None:
        """要人按的清單與指令停收到什麼時候；沒有停收回 None。"""
        with self._lock:
            return self._ask_pause.paused_until(self._clock())

    def resume_requests(self) -> None:
        """人在主視窗按「現在恢復」。"""
        with self._lock:
            self._open_pause.resume()
            self._ask_pause.resume()

    def _count_open_miss(self) -> None:
        """開放請求沒核准一次。呼叫時不能持有 gate 的鎖或自己的鎖。"""
        with self._lock:
            self._open_pause.missed(self._clock())

    @property
    def running(self) -> bool:
        """正在執行一批。"""
        with self._lock:
            return self._running is not None

    def replace_client(self, client: Client | None, *, needs_new_pairing: bool = False) -> None:
        """配對換了。舊配對時發出的預覽號碼一起作廢。

        ``needs_new_pairing``：有權杖卻沒有鑰匙（舊配對碼），確認不了對方，要重新配對。
        權杖或鑰匙真的換了、或變成沒有配對，先結束租約再換；只換連接埠、第一次配對都不算。
        """
        before = self.pairing_fingerprint()
        after = client.pairing_fingerprint() if client is not None else None
        changed = before is not None and before != after
        if changed:
            self.stop_programs()
            if self._lease is not None:
                self._lease.end_for_pairing_change()
        with self._lock:
            self._previews.clear()
            # 不把舊工作的事告訴新的 Touka。收視窗和換配對一口氣做：正要打開的不是在這裡收掉，
            # 就是看到配對已經換了（_ask_run 另外看停過沒有）
            waiting = self._gate.current if changed else None
            if waiting is not None:
                waiting = self._gate.cancel(waiting.job_id, _is_old_pairings)
            self._client = client
        self._note_cut_off(waiting)
        if changed:
            # 換完才停：換之前 poll 那邊還可能替舊的配對續上。租約那一格上面已經停了
            self.until.contact.stop()
        self._reporter.connection_lost()
        self._run_reporter.connection_lost()
        if client is not None:
            self.state = STATE_STARTING
        else:
            self.state = STATE_NEEDS_NEW_PAIRING if needs_new_pairing else STATE_UNPAIRED

    def _note_cut_off(self, closed: PendingApproval | None) -> None:
        """配對換了、失效了，或小幫手被看見，收掉了視窗：不管是哪一種，都算一次沒核准。"""
        if closed is not None and _asks_for_a_folder(closed.plan):
            self._count_open_miss()
        elif closed is not None:
            self._count_ask_miss()
            if _is_run_request(closed.plan):
                self._say_run(_CUT_OFF, closed.plan)

    def pairing_fingerprint(self) -> str | None:
        """現在配對的指紋；沒有配對是 None。租約綁著它。"""
        client = self._client
        return client.pairing_fingerprint() if client is not None else None

    def account(self) -> str | None:
        """配對的 Touka 帳號現在的標記，帳號不能用是 None；不知道丟 ``AccountUnknown``。

        別的配對收到的、或收到超過 ``CONTACT_LIMIT_SECONDS`` 的都不算數。
        """
        seen = self._account
        if isinstance(seen, str):
            raise AccountUnknown(seen)
        if (
            seen.pairing != self.pairing_fingerprint()
            or self._clock() - seen.at > CONTACT_LIMIT_SECONDS
        ):
            raise AccountUnknown(LEASE_NO_CONTACT)
        return seen.mark

    def lease_problem(self) -> str | None:
        """小幫手自己現在能不能有租約：被看見、還沒收到掛載位置、Touka 資料夾開放給別人。

        租約拿著鎖、每 0.3 秒問一次，所以資料夾那一項只讀存好的結果（ADR-0353 PR 4a）。
        """
        if self._grants.helper_is_exposed():
            return LEASE_EXPOSED
        if not self._grants.mounts_known():
            return LEASE_NO_CONTACT
        return self._folder_problem()

    def stop_programs(self) -> None:
        """當場停掉靈魂的每一個程式。結束租約、存檔都在這之後：它們可能要等磁碟。"""
        if self._runs is not None:
            self._runs.stop_all()

    def window_alive(self) -> None:
        """主視窗每一輪叫：卡住時人按不到停止，靈魂的程式過一下就停。"""
        if self._runs is not None:
            self._runs.window_alive()

    def running_programs(self) -> list[Running]:
        """給主視窗：靈魂正在跑的程式。"""
        return self._runs.running() if self._runs is not None else []

    def stop_program(self, run: str) -> None:
        """人在主視窗停一個。"""
        if self._runs is not None:
            self._runs.stop_one(run=run)

    def not_stopped(self) -> list[tuple[str, tuple[str, ...]]]:
        """給主視窗：還沒停乾淨的資料夾，與看得到的程式名稱。"""
        if self._runs is None:
            return []
        places = {cage.name: cage.path for cage in self._grants.cages()}
        return [(places.get(u.cage, u.cage), u.programs) for u in self._runs.unclean()]

    def use_lease(self, lease: LeaseSignal) -> None:
        """之後每次 poll 回報它的狀況。"""
        self._lease = lease

    def _confirm_run(self, job_id: str, nonce: str) -> bool:
        client = self._client_of(job_id)
        return client is not None and client.confirm_run(job_id, nonce)

    def _current_lease(self) -> tuple[str, str] | None:
        return self._lease.current() if self._lease is not None else None

    def _contact_changed(self, *, exposed: bool) -> None:
        """更新「Touka 的消息」那一格：標記能用、小幫手沒被看見，從收到那時起算 10 分鐘。"""
        seen = self._account
        if seen == LEASE_ACCOUNT_UNREAD and not exposed:
            self.until.contact.hold()
        elif (
            exposed
            or isinstance(seen, str)
            or seen.mark is None
            or seen.pairing != self.pairing_fingerprint()
        ):
            self.until.contact.stop()
        else:
            self.until.contact.allow_for(seen.at + CONTACT_LIMIT_SECONDS - self._clock())

    def _note_account(self, account: str | None, pairing: str) -> None:
        """記下這次回覆的帳號標記。沒有標記的回覆把舊的也忘掉，不會替舊的重新計時。"""
        if account is None:
            self._account = LEASE_TOUKA_OLD
        elif account == ACCOUNT_UNKNOWN:
            self._account = LEASE_ACCOUNT_UNREAD
        else:
            mark = None if account == ACCOUNT_BLOCKED else account
            self._account = _SeenAccount(mark, pairing, self._clock())
        # 馬上做：處理這次回覆的途中可能要等寫檔，也可能先出錯
        if account == ACCOUNT_UNKNOWN:
            self.until.contact.hold()
        elif account in (None, ACCOUNT_BLOCKED):
            self.until.contact.stop()

    # --- 輪詢 ---

    def run(self, stop: threading.Event) -> None:
        """一直拿工作，直到視窗關閉。"""
        while not stop.is_set():
            started = self._clock()
            if not self.poll_once():
                stop.wait(RETRY_SECONDS)
                continue
            if self._last_had_job:
                continue
            remaining = started + MIN_POLL_INTERVAL_SECONDS - self._clock()
            if remaining > 0:
                stop.wait(remaining)

    def poll_once(self) -> bool:
        """拿一次工作。回傳這次有沒有連上。"""
        online = self._poll()
        if not online:
            self._reporter.connection_lost()
            self._run_reporter.connection_lost()
        return online

    def _poll(self) -> bool:
        client = self._client
        if client is None:
            return False
        self._last_had_job = False
        reported = self._lease.report() if self._lease is not None else None
        pairing = client.pairing_fingerprint()
        try:
            response = client.poll(lease=reported)
            if pairing != self.pairing_fingerprint():
                # 等回覆的時候換了配對：這是上一個配對的回覆，整份不理
                return True
            self._note_account(response.account, pairing)
            if response.job is not None:
                self._remember_sender(response.job.id, pairing)
            self._handle(response, reported)
        except AuthLost:
            # 打招呼核對過之後才送權杖；但 401 本身沒有章，打招呼之後才佔到埠的程式也回得出來，
            # 最壞讓小幫手放棄手上的工作、顯示「尚未配對」（只會少做；ADR-0353 後果）
            self.state = STATE_UNPAIRED
            self.until.contact.stop()
            self._abandon_work()
            return False
        except HelloRefused as exc:
            # 沒驗證過：冒充者也說得出來，只改顯示，不關視窗、不中斷進行中的批次
            self.state = exc.state
            return False
        except NotTouka:
            self.state = STATE_NOT_TOUKA
            return False
        except ToukaOlder:
            self.state = STATE_TOUKA_OLDER
            return False
        except (ProtocolMismatch, ProtocolError):
            self.state = STATE_UPGRADE_NEEDED
            return False
        except LeaseNotAccepted:
            # 退回舊的 Touka 映像：忘掉標記，租約暫停，下一次不帶租約就連得上
            self._account = LEASE_TOUKA_OLD
            self.until.contact.stop()
            self.state = STATE_OFFLINE
            return False
        except ConnectionLost:
            self.state = STATE_OFFLINE
            return False
        except Exception:
            logger.exception("polling failed")
            self.state = STATE_OFFLINE
            return False
        self._report_folders(client)
        self._send_late()
        self._report_runs(client)
        return True

    def _end_lease_if_asked(self, end: EndLease | None, reported: tuple[str, int] | None) -> None:
        """Touka 要結束租約：編號相同才結束。

        暫停中、剛重開時不回報，照樣要結束，所以不看這次有沒有回報。``null`` 只有 3b 那一版的
        Touka 會送，沒有編號，算要結束這一次回報的那一個。
        """
        if end is None or self._lease is None:
            return
        lease_id = end.lease_id or (reported[0] if reported is not None else None)
        if lease_id is not None:
            self._lease.end_if(lease_id, REASON_TOUKA)

    def _report_folders(self, client: Client) -> None:
        """輪詢成功之後，該送的時候把開放名單送給 Touka（ADR-0330）。

        整理名單或送出時出任何錯，都只算這次送失敗，隔一陣子再試；輪詢照常，執行緒不會停。
        讀不到自己的名單時不送：那時是空的，Touka 會以為全部拿掉了。
        """
        exposed = self.state == STATE_EXPOSED
        # 在名單之前看：說「做完了」的時候，一起送的名單一定已經有結果
        workspace = self._workspace_told_to(client)
        revision = self._grants.revision
        if self._grants.load_problem == LIST_UNREADABLE:
            return
        try:
            if not self._reporter.due(revision, exposed, workspace):
                return
            revision, entries = self._grants.snapshot()
            # 能不能上網先送，Touka 手上的名單就不會比它新
            if self._reporter.network_due():
                told = network_report(
                    instance=self._instance,
                    revision=revision,
                    folders=[(g.path, g.network) for g, _usable in entries if g.executable],
                    workspace=workspace,
                )
                self._reporter.network_answered(tell_network(client.report_network, told))
            payload = folder_report(
                instance=self._instance,
                revision=revision,
                exposed=exposed,
                folders=[
                    (g.name, g.path, g.writable, usable, g.executable) for g, usable in entries
                ],
            )
            ok = client.report_folders(payload)
        except Exception:
            logger.exception("reporting the open folders failed")
            ok = False
        self._reporter.record(revision, exposed, workspace, ok=ok)

    def _workspace_told_to(self, client: Client) -> dict[str, Any] | None:
        """最後一份人按了同意的工作區設定還在不在處理；只告訴送來的那個配對。"""
        with self._lock:
            job_id, sender = self._workspace
            if not job_id or sender != client.pairing_fingerprint():
                return None
            told: dict[str, Any] = {"job": job_id, "working": self._opening_for == job_id}
            if self._workspace_lease and not told["working"]:
                told["lease"] = self._workspace_lease
            return told

    def _report_runs(self, client: Client) -> None:
        """該送的時候把租約與程式的樣子送給 Touka（ADR-0353 PR 7a）。出錯只算這次沒送到。"""
        if self._lease is None or self._runs is None:
            return
        # 送出的那個連線的配對，不是現在的：送到一半換掉時，舊的只會送給舊的
        pairing = client.pairing_fingerprint()
        if self._run_reporter.resting(pairing):
            return
        news, status = None, 0
        try:
            waiting = self._gate.current
            running, recent = self._runs.told_to(pairing)
            news = run_news(
                lease=self._lease.tell(pairing),
                blocked=self._why_nothing_new(self._runs),
                waiting=(
                    waiting.job_id
                    if waiting is not None and self._sender_of(waiting.job_id) == pairing
                    else None
                ),
                running=running,
                recent=recent,
            )
            if not self._run_reporter.due(pairing, news):
                return
            self._run_revision += 1
            status = client.report_runs(
                {
                    "protocol": PROTOCOL_VERSION,
                    "instance": self._instance,
                    "revision": self._run_revision,
                    **news,
                }
            )
        except Exception:
            logger.exception("reporting the programs failed")
        if client is self._client:  # 送到一半換掉的：舊連線的結果不能讓新的等
            self._run_reporter.answered(pairing, news, status)

    def _why_nothing_new(self, runs: Runs) -> list[str]:
        """現在不能開新程式的原因，小幫手自己知道的。``asks_paused`` 只擋要人按的。"""
        why = [self.lease_problem()]
        try:
            runs.check_new()
        except Refused as exc:
            why.append(exc.code)
        why.append("helper_closing" if self._closing else None)
        why.append("asks_paused" if self.asks_paused_until is not None else None)
        return [code for code in why if code is not None]

    def _handle(self, response: PollResponse, reported: tuple[str, int] | None = None) -> None:
        # 撤回不用等寫檔，排最前面
        for job_id in response.cancelled:
            self._cancel(job_id)
        # 先結束租約再處理工作：同一個回覆裡的工作不能用到帳號剛變了、或 Touka 剛要求結束的租約
        if self._lease is not None:
            self._lease.recheck()
        self._end_lease_if_asked(response.end_lease, reported)
        self._grants.set_mount_roots(response.host_mount_roots)
        # 掛載位置可能剛換：Touka 資料夾要重看，那一格馬上跟著變，不等主視窗
        self._folder_problem()
        exposed = self._grants.helper_is_exposed()
        self._contact_changed(exposed=exposed)
        self.state = STATE_EXPOSED if exposed else STATE_ONLINE
        if exposed:
            self._abandon_work()
        if response.job is None:
            return
        self._last_had_job = True
        if exposed:
            self._send(response.job.id, _refused_payload(Refused("helper_exposed")))
        else:
            self._start_job(response.job)

    def _start_job(self, job: Job) -> None:
        own = {RUN_STOP: self._stop_slots, "revoke": self._revoke_slots}
        slots = own.get(job.action, self._job_slots)
        if not slots.acquire(blocking=False):
            self._send(job.id, _refused_payload(Refused("helper_busy")))
            return
        try:
            self._spawn(lambda: self._run_job(job, slots))
        except RuntimeError:
            slots.release()
            raise

    def _abandon_work(self) -> None:
        """配對失效或小幫手被看見：等待中的視窗收掉、不回報，執行中的停下來。

        不管收掉的是哪一種，都算一次沒核准：Touka 才不能反覆讓視窗一閃就收（ADR-0320）。
        """
        self.stop_programs()
        with self._lock:
            closed = self._gate.abandon()
        self._note_cut_off(closed)
        self.stop_running()

    def _cancel(self, job_id: str) -> None:
        """Touka 撤回。開放請求不理會撤回，視窗留到人決定或時間到（ADR-0320）。

        清單與指令的視窗收掉，也算一次沒核准，不然送了就撤，視窗能一直閃。
        """
        self._remember_cancelled(job_id)
        # 先記下、放掉鎖才叫：還沒開始的，恢復執行之前會看到
        if self._runs is not None:
            self._runs.stop_one(job=job_id, why=WITHDRAWN)
        if self._take_back_run(job_id):
            return
        with self._lock:
            if self._gate.cancel(job_id, _is_plan) is not None:
                self._ask_pause.missed(self._clock())
                return
            if self._running is not None and self._running.job_id == job_id:
                self._running.stop.set()

    def _remember_cancelled(self, job_id: str) -> None:
        with self._lock:
            self._cancelled = [*self._cancelled, job_id][-REMEMBERED_CANCELS:]

    def _remember_sender(self, job_id: str, pairing: str) -> None:
        with self._lock:
            self._senders.pop(job_id, None)
            while len(self._senders) >= REMEMBERED_JOBS:
                del self._senders[next(iter(self._senders))]
            self._senders[job_id] = pairing

    def _client_of(self, job_id: str) -> Client | None:
        """送來這件工作的 Touka；換過配對就沒有了，舊工作的事不問、也不告訴新的。"""
        client = self._client
        sender = self._sender_of(job_id)
        return client if client is not None and sender == client.pairing_fingerprint() else None

    def _sender_of(self, job_id: str) -> str:
        """送來這件工作的配對；不知道是空字串。"""
        with self._lock:
            return self._senders.get(job_id, "")

    # --- 工作 ---

    def _run_job(self, job: Job, slots: threading.BoundedSemaphore) -> None:
        try:
            self._dispatch(job)
        finally:
            slots.release()

    def _dispatch(self, job: Job) -> None:
        payload = self._outcome(lambda: self._do(job))
        if payload is not None:
            self._deliver(job.id, payload)

    def _outcome(self, work: Callable[[], dict[str, Any] | None]) -> dict[str, Any] | None:
        """做一件事，回要告訴 Touka 的：做好了，或為什麼不行。None 的另外會回（等人按的之類）。"""
        try:
            data = work()
        except Refused as exc:
            return _refused_payload(exc)
        except OSError:
            logger.exception("file operation failed")
            return result_payload(
                "error", code="io_error", message="The file could not be accessed."
            )
        except Exception:
            logger.exception("unexpected failure")
            return result_payload("error", code="internal", message="The helper hit a problem.")
        return None if data is None else result_payload("ok", data=data)

    def _deliver(self, job_id: str, payload: dict[str, Any]) -> bool:
        """告訴 Touka。和做事分開：送不出去不能說成沒有做。"""
        try:
            return self._send(job_id, payload)
        except Exception:
            logger.exception("a result could not be sent")
            return False

    def _deliver_soon(self, job_id: str, payload: dict[str, Any]) -> None:
        """在主視窗的執行緒上用：連線可能要等半分鐘，開不了執行緒就記著，不當場送。"""
        try:
            self._spawn(lambda: self._deliver(job_id, payload))
        except RuntimeError:
            logger.exception("a result has to wait")
            self._unsent.append((job_id, payload))

    def _send_late(self) -> None:
        while self._unsent:
            self._deliver(*self._unsent.pop(0))

    def _do(self, job: Job) -> dict[str, Any] | None:
        _check_supported(job)
        waits: dict[str, Callable[[Job], None]] = {
            "propose": self._offer if job.decision is None else self._decide,
            "request_open": self._request_open,
            "request_workspace": self._request_workspace,
        }
        if job.action in waits:
            waits[job.action](job)
            return None
        if job.action in RUN_ACTIONS:
            return self._run_jobs.handle(job)
        operations = self._operations
        handlers = {
            "list": operations.list,
            "read": operations.read,
            "create_folder": operations.create_folder,
            "create_file": operations.create_file,
            "preview": lambda _args: self._preview(job),
            "revoke": lambda _args: self._revoke(job),
        }
        return handlers[job.action](job.args)

    def _use_nonce(self, job: Job) -> None:
        """開放請求、工作區設定與縮小名單的一次性號碼只能用一次。呼叫前要先驗過章。"""
        assert job.decision is not None  # 驗章時已確認
        with self._lock:
            if job.decision.nonce in self._open_nonces:
                raise Refused("bad_signature")
            self._open_nonces = [*self._open_nonces, job.decision.nonce][-REMEMBERED_NONCES:]

    def _request_open(self, job: Job) -> None:
        """開放請求（ADR-0320）：先佔住視窗、再檢查路徑；能不能開放都跳視窗，人決定前不回報。

        撤回不理會，視窗時間用小幫手自己的 120 秒，不用 Touka 給的。只看名單字串的兩種例外
        （ADR-0330 2b）：已經在開放資料夾裡的直接回、不跳視窗、不算停收；包住開放資料夾的上一層
        照樣跳視窗但不能開放，不讀磁碟。
        """
        self._check_open_pause()
        path = verify_open_request(job, self._decision_key())
        self._use_nonce(job)
        grants = self._grants.grants()
        found = already_open(path, grants)
        if found is not None:
            # 能不能用要讀磁碟，不在自己的鎖裡做
            usable = self._grants.is_usable(found)
            data = {"name": found.name, "writable": found.writable, "usable": usable}
            self._send(job.id, result_payload("ok", code=OPEN_ALREADY_OPEN, data=data))
            return
        contains, held = contained_by(path, grants), checking(path)
        with self._lock:
            if self._opening_for:
                # 正在照 Touka 送來的設定開放另一個；主視窗自己在開放的照舊不影響
                raise Refused("approval_busy")
            if contains:
                held = replace(
                    held,
                    state=STATE_NOT_OPENABLE,
                    reason=REASON_CONTAINS,
                    contains=contains,
                )
                self._gate.offer(job.id, held, OPEN_DECISION_SECONDS, requester=job.requester)
                return
            self._gate.offer(job.id, held, OPEN_DECISION_SECONDS, requester=job.requester)

        def look() -> OpenRequest:
            folder = self._grants.check_can_request(path)
            return replace(held, state=STATE_OPENABLE, folder=folder)

        self._look_then_draw(job.id, held, look)

    def _look_then_draw(self, job_id: str, held: Any, look: Callable[[], Any]) -> None:
        """位置檢查在自己的執行緒做：工作名額馬上放掉，Touka 量不出檢查花多久（ADR-0320）。"""
        try:
            self._spawn(
                lambda: self._gate.fill(job_id, _asks_for_a_folder, self._checked(held, look))
            )
        except RuntimeError:
            # 開不了新執行緒：當成不能開放，視窗照樣等人按，Touka 看到的和其他情況一樣
            logger.exception("could not start the folder check")
            failed = replace(held, state=STATE_NOT_OPENABLE, reason=REASON_INTERNAL)
            self._gate.fill(job_id, _asks_for_a_folder, failed)

    def _check_open_pause(self) -> None:
        with self._lock:
            if self._open_pause.paused_until(self._clock()) is not None:
                raise Refused("open_paused")

    def _request_workspace(self, job: Job) -> None:
        """一整份工作區設定（ADR-0384）：沒有比現在寬的馬上回；其他的佔住視窗、再檢查位置。

        不理會撤回、不用 Touka 給的時間、原因只寫在視窗，都和開放請求一樣。
        """
        self._check_open_pause()
        asked = verify_workspace(job, self._decision_key())
        self._use_nonce(job)
        grants, seen = self._grants.grants(), self._grants.seen(asked.path)
        # 能不能用要讀磁碟，不在自己的鎖裡做
        usable = seen.grant is not None and self._grants.is_usable(seen.grant)
        kind = what_to_do(asked, seen.grant, usable=usable)
        if kind == NO_CHANGE:
            self._send(job.id, result_payload("ok", code=NO_CHANGE))
            return
        near = tuple(g.name for g in grants if g != seen.grant and related(asked.path, g.path))
        request = replace(asked, kind=kind, seen=seen, near=near)
        request = replace(request, paused=request.stays and not usable)
        with self._lock:
            if self._opening_for is not None:
                raise Refused("approval_busy")
            if self._senders.get(job.id) != self.pairing_fingerprint():
                # 看名單和磁碟的時候換了配對：不替舊的問人
                raise Refused("bad_signature")
            self._gate.offer(job.id, request, WORKSPACE_DECISION_SECONDS, requester=job.requester)
        self._look_then_draw(job.id, request, lambda: look_at_place(request, self._grants))

    def _revoke(self, job: Job) -> dict[str, Any]:
        """Touka 設定頁縮小名單（ADR-0330 2b）：驗章、號碼用一次、在名單的鎖裡改。

        不跳視窗、不算停收；紀錄檔只寫名稱，不寫完整路徑。
        """
        name, path, change = verify_revoke(job, self._decision_key())
        self._use_nonce(job)
        before = self._grants.revision
        try:
            grant, revision, done = self._grants.shrink(name, path, change)
        except Refused as exc:
            if exc.code == "stopped_not_saved":
                # 已經停用了：坐在這台電腦前面的人也要知道是誰做的。可以跑程式的改成只能看就是拿掉
                online = change == CHANGE_NO_NETWORK
                code = "touka_no_network_unsaved" if online else "touka_removed_unsaved"
                self.open_outcome = (code, name)
            raise
        logger.info("Touka settings changed the open folder %s: %s", grant.name, done)
        # 本來就不能上網、也存好了的再關一次：什麼都沒做，不用說
        if done != CHANGE_NO_NETWORK or revision != before:
            self.open_outcome = (_TOUKA_DID[done], grant.name)
        return revoke_data(grant, done=done, instance=self._instance, revision=revision)

    def _checked(self, held: Any, look: Callable[[], Any]) -> Any:
        """位置檢查。任何失敗都變成「不能開放」的視窗，原因只顯示在小幫手這邊。"""
        try:
            return look()
        except Refused as exc:
            return replace(held, state=STATE_NOT_OPENABLE, reason=exc.code)
        except OSError:
            return replace(held, state=STATE_NOT_OPENABLE, reason=REASON_UNREADABLE)
        except Exception:
            logger.exception("checking a folder request failed")
            return replace(held, state=STATE_NOT_OPENABLE, reason=REASON_INTERNAL)

    def _offer(self, job: Job) -> None:
        if self.running:
            raise Refused("approval_busy")
        plan = self._operations.plan(job.args)
        with self._lock:
            # 建清單時可能有照模式的批開始跑，跳視窗那一刻再看一次
            if self._running is not None:
                raise Refused("approval_busy")
            self._open_list(job, plan)

    def _open_list(self, job: Job, plan: Plan, reason: str = "") -> None:
        """打開清單的視窗；撤回過的不開。呼叫時要持有自己的鎖。"""
        if job.id in self._cancelled:
            return
        if self._ask_pause.paused_until(self._clock()) is not None:
            raise Refused("asks_paused")
        if job.decide_within < MIN_ASK_SECONDS:
            # 時間到不算沒核准：只給幾秒的話，視窗一樣能一直閃
            raise Refused("bad_request")
        self._gate.offer(job.id, plan, job.decide_within, requester=job.requester, reason=reason)

    def _window_reason(self, plan: Plan, *, decision_ok: bool) -> str | None:
        now = self._operations.wall_time()
        history = replace(self._operations.history(now), reset_at=self._mode_reset())
        return window_reason(
            plan, history, following=self._following(), decision_ok=decision_ok, now=now
        )

    def _preview(self, job: Job) -> dict[str, Any]:
        """建清單、記一次性號碼，回給 Touka 顯示在卡片上（ADR-0317）。"""
        plan = self._operations.plan(job.args)
        text = preview_text(plan)
        nonce = secrets.token_urlsafe(16)
        reason = self._window_reason(plan, decision_ok=self._decision_key() is not None)
        now = self._clock()
        with self._lock:
            self._previews = {
                key: kept for key, kept in self._previews.items() if kept.expires > now
            }
            while len(self._previews) >= MAX_PREVIEWS:
                del self._previews[next(iter(self._previews))]
            self._previews[nonce] = _Preview(
                plan=plan,
                shown=text_fingerprint(text),
                expires=now + PREVIEW_LIFETIME_SECONDS,
                reason=reason,
            )
        return {
            "nonce": nonce,
            "digest": plan.digest,
            "text": text,
            "items": len(plan.items),
            "entries": plan_entries(plan),
            "marks": sorted({mark for item in plan.items for mark in item.unusual}),
            "window_reason": reason,
        }

    def _decision_ok(self, job: Job, preview: _Preview | None) -> bool:
        """章、號碼、清單指紋、顯示文字指紋都要對；任何一項不對就當作沒有決定。"""
        decision = job.decision
        return (
            decision is not None
            and preview is not None
            and preview.expires > self._clock()
            and decision.digest == preview.plan.digest
            and decision.shown == preview.shown
            and decision_signature_ok(self._decision_key(), job.id, decision)
        )

    def _decide(self, job: Job) -> None:
        """Touka 照模式決定的清單：核對、重掃、看底線；碰到底線就改跳視窗。

        一次只處理一份：在鎖裡先佔住執行的位置，同時送來的第二份回忙碌，總量與 7 天
        檢查才不會兩份都看到「還沒有我」。跳視窗前在同一把鎖裡放掉位置，人才按得了。
        """
        running = _Running(job.id, threading.Event())
        decision = job.decision
        with self._lock:
            if self._running is not None or self._gate.current is not None:
                raise Refused("approval_busy")
            self._running = running
            preview = self._previews.pop(decision.nonce, None) if decision else None
        try:
            decision_ok = self._decision_ok(job, preview)
            plan = self._operations.plan(job.args)
            if decision_ok and preview is not None and plan.digest != preview.plan.digest:
                raise Refused("changed")
            reason = self._window_reason(plan, decision_ok=decision_ok)
            if reason is None and preview is not None:
                reason = preview.reason
            if reason is not None:
                with self._lock:
                    self._open_list(job, plan, reason)
                    self._running = None
                return
            assert decision is not None  # decision_ok 已確認
            self._execute(running, plan, decided_by=decision.decided_by, by_mode=True)
        finally:
            with self._lock:
                if self._running is running:
                    self._running = None

    # --- 要人按的指令（ADR-0353 PR 4d）：規則在 run_jobs.py，這裡只接視窗、執行緒與連線 ---

    def _ask_run(self, request: RunRequest) -> None:
        """打開視窗。收到工作之後停過、撤回過的不開：在同一把鎖裡看，兩邊一定有一邊看得到。"""
        with self._lock:
            if self._ask_pause.paused_until(self._clock()) is not None:
                raise Refused("asks_paused")
            if self._runs is None or self._runs.stops != request.stops:
                raise Refused("run_stopped")
            if self._closing:
                raise Refused("helper_closing")
            if request.job.id in self._cancelled:
                raise Refused("run_withdrawn")
            self._gate.offer(request.job.id, request, request.job.decide_within)

    def _say_run(self, kind: str, request: RunRequest) -> None:
        self.run_notices.append((kind, request.args["folder"]))

    def _count_ask_miss(self) -> None:
        with self._lock:
            self._ask_pause.missed(self._clock())

    def _take_back_run(self, job_id: str) -> bool:
        """Touka 不要了：等人按的視窗收掉。也算一次沒核准，不然送了就撤，視窗能一直閃。"""
        closed = self._gate.cancel(job_id, _is_run_request)
        if closed is None:
            return False
        self._count_ask_miss()
        self._say_run("run_withdrawn", closed.plan)
        return True

    def _withdraw_run(self, job_id: str) -> bool:
        """``run_stop`` 用工作編號：記下，之後也不會開始；在等人按的收掉，也回覆那件工作。"""
        self._remember_cancelled(job_id)
        if not self._take_back_run(job_id):
            return False
        self._deliver(job_id, _refused_payload(Refused("run_withdrawn")))
        return True

    def _close_gone_run(self) -> None:
        """已經不能跑了（停過、租約換了、資料夾收回……）：視窗自己關掉。"""
        pending = self._gate.current
        if pending is None or not _is_run_request(pending.plan):
            return
        code = self._run_jobs.gone(pending.plan)
        if code is None or self._gate.cancel(pending.job_id, _is_run_request) is None:
            return
        if code not in _CLOSED_BY_PERSON:
            # Touka 的一句回覆就能讓它關掉：不算的話，視窗能一直閃
            self._count_ask_miss()
        self._say_run(code, pending.plan)
        self._deliver_soon(pending.job_id, _refused_payload(Refused(code)))

    def approve_run(self, job_id: str, digest: str) -> None:
        """人在指令的視窗按了核准。只有主視窗的「核准」鍵叫得到。"""
        pending = self._gate.current
        if (
            pending is not None
            and _is_run_request(pending.plan)
            and (self.state != STATE_ONLINE or not self.until.look().allowed)
            and self._run_jobs.gone(pending.plan) is None
        ):
            # 一下子讀不到、斷線：人可能已經看了好幾分鐘，視窗留著，等一下再按就好
            raise Refused("run_wait")
        request: RunRequest = self._gate.approve(job_id, digest, _is_run_request)
        with self._lock:
            self._ask_pause.resume()
        self._say_run(RUN_ASKING, request)
        try:
            self._spawn(lambda: self._start_run(request))
        except RuntimeError:
            logger.exception("could not start an approved command")
            self._say_run("helper_busy", request)
            payload = _refused_payload(Refused("helper_busy"))
            self._unsent.append((job_id, payload))

    def _start_run(self, request: RunRequest) -> None:
        """說「沒有跑」以程式有沒有開始為準：開始之後才出錯的，只說沒有告訴 Touka。"""
        payload = self._outcome(lambda: self._run_jobs.start(request))
        assert payload is not None  # start 不回 None
        started = payload["status"] == "ok"
        self._say_run(RUN_STARTED if started else payload["code"], request)
        told = self._deliver(request.job.id, payload)
        if started and not told:
            self._say_run(RUN_NOT_TOLD, request)

    def _send(self, job_id: str, payload: dict[str, Any]) -> bool:
        client = self._client_of(job_id)
        with self._lock:
            self._senders.pop(job_id, None)
        return client is not None and client.result(job_id, payload)

    # --- 人的決定 ---

    def approve(self, job_id: str, digest: str) -> None:
        """人按了核准：先問 Touka 工作還在不在，確定了才動手。"""
        running = _Running(job_id, threading.Event())
        with self._lock:
            if self._running is not None:
                raise Refused("busy")
            plan = self._gate.approve(job_id, digest, _is_plan)
            self._running = running
            self._ask_pause.resume()
        try:
            self._spawn(lambda: self._execute(running, plan))
        except RuntimeError as exc:
            with self._lock:
                self._running = None
            raise Refused("busy") from exc

    def approve_open(self, job_id: str, digest: str, *, writable: bool) -> None:
        """人在開放視窗按了核准：加進名單、回報 Touka。人看著完整路徑決定的，不經 Touka 確認。"""
        request: OpenRequest = self._gate.approve(job_id, digest, _is_openable)
        try:
            self._spawn(lambda: self._add_folder(job_id, request, writable=writable))
        except RuntimeError as exc:
            # 視窗已經收了、名單沒動；Touka 等到逾時，設定頁會請人到小幫手看名單
            logger.exception("could not start adding the folder")
            self._count_open_miss()
            raise Refused("open_failed") from exc

    def _add_folder(self, job_id: str, request: OpenRequest, *, writable: bool) -> None:
        try:
            grant = self._grants.add(request.folder or request.path, writable=writable)
        except Refused as exc:
            # 核准前資料夾被換掉之類：原因只留在小幫手這邊，Touka 只知道沒開成
            self.open_outcome = (exc.code, None)
            self._count_open_miss()
            self._send(job_id, _refused_payload(Refused("not_openable")))
            return
        except OSError:
            logger.exception("the open folders list could not be saved")
            self.open_outcome = ("io_error", None)
            self._count_open_miss()
            self._send(
                job_id,
                result_payload(
                    "error", code="io_error", message="The open folders list could not be saved."
                ),
            )
            return
        with self._lock:
            self._open_pause.resume()
        self.open_outcome = ("opened", grant.name)
        self._send(
            job_id, result_payload("ok", data={"name": grant.name, "writable": grant.writable})
        )

    def approve_workspace(self, job_id: str, digest: str) -> WorkspaceRequest:
        """人在工作區設定的視窗按了同意：只告訴 Touka「已同意」，之後由主視窗接著做。

        放掉視窗和佔住位置在同一把鎖裡：中間插不進別的開放。做完了叫 ``opening_over``。
        """
        with self._lock:
            if self._opening_for is not None:
                raise Refused("approval_busy")
            request: WorkspaceRequest = self._gate.approve(job_id, digest, _can_be_agreed)
            self._opening_for = job_id
            self._workspace = (job_id, self._senders.get(job_id, ""))
            self._workspace_lease = "" if request.with_lease else None
        self._deliver_soon(job_id, result_payload("ok", code=ACCEPTED))
        return request

    def lease_came_to(self, code: str) -> None:
        """順便開的租約怎麼樣了：只記代碼，開不開由主視窗決定。放掉位置之前叫。"""
        with self._lock:
            if self._workspace_lease is not None:
                self._workspace_lease = code

    def opening_over(self, *, opened: bool) -> None:
        """照工作區設定做完了，放進去的東西也收好了：放掉位置。沒開成的算一次沒核准。"""
        with self._lock:
            self._opening_for = None
            if not opened and self._workspace_lease is not None:
                self._workspace_lease = OFFER_NOT_STARTED
            if opened:
                self._open_pause.resume()
            else:
                self._open_pause.missed(self._clock())

    @property
    def opening_busy(self) -> bool:
        """有資料夾正在開放，或 Touka 送來的設定在等人按。"""
        pending = self._gate.current
        return self._opening_for is not None or (
            pending is not None and isinstance(pending.plan, WorkspaceRequest)
        )

    def claim_opening(self) -> bool:
        """主視窗自己要走訪、開放：佔住位置。"""
        with self._lock:
            if self.opening_busy:
                return False
            self._opening_for = ""
            return True

    def release_opening(self) -> None:
        """主視窗自己開放的做完了。"""
        with self._lock:
            self._opening_for = None

    def reject(self, job_id: str) -> None:
        """人按了拒絕；開放請求的「知道了」也是這個，兩種開放視窗回同一個代碼。"""
        closed = self._gate.reject(job_id)
        if closed is None:
            return
        if _asks_for_a_folder(closed.plan):
            self._count_open_miss()
            payload = _refused_payload(Refused("not_opened"))
            payload["data"] = _contains_data(closed.plan)
        elif _is_run_request(closed.plan):
            self._count_ask_miss()
            payload = _refused_payload(Refused("run_rejected"))
        else:
            # 不算次數：靈魂常照人的意思改了再送一份
            payload = _refused_payload(Refused("user_rejected"))
        self._deliver_soon(job_id, payload)

    def tick(self) -> None:
        """時間到了自動拒絕；已經不能跑的指令，視窗關掉。"""
        self._close_gone_run()
        expired: PendingApproval | None = self._gate.expire_due()
        if expired is None:
            return
        if _is_run_request(expired.plan):
            # 人不在不算拒絕
            self._say_run("run_no_answer", expired.plan)
            payload = _refused_payload(Refused("run_no_answer"))
        else:
            if _asks_for_a_folder(expired.plan):
                self._count_open_miss()
            payload = result_payload(
                "refused", code="no_decision", data=_contains_data(expired.plan)
            )
        self._deliver_soon(expired.job_id, payload)

    def close_blocked(self) -> bool:
        """有視窗在等人決定時不能關。只看不動，不會停掉執行中的批。"""
        return self._gate.current is not None

    def request_close(self) -> str:
        """人要關視窗。等人決定的清單不能默默丟掉，執行中的要先停。"""
        before, self._closing = self._closing, self._gate.current is None
        if not self._closing:
            return CLOSE_BLOCKED
        if not before:
            self._closing_since = self._clock()
            self.stop_programs()
        if self.running:
            self.stop_running()
            return CLOSE_WAIT
        # 停不掉的不等：小幫手一結束，Job 的把手關掉，裡面的程式也會結束；其他的下次啟動再找
        waited = self._clock() - self._closing_since
        if self._runs is not None and not self._runs.at_rest() and waited < CLOSE_WAIT_SECONDS:
            return CLOSE_WAIT
        return CLOSE_NOW

    def stop_running(self) -> None:
        """人按了停止：做完手上這項就停。"""
        with self._lock:
            if self._running is not None:
                self._running.stop.set()

    def undo(self, batch: str) -> dict[str, int]:
        """復原一批的搬移，只能從視窗按。"""
        if self.running:
            raise Refused("busy")
        return self._operations.undo(batch)

    def _execute(
        self,
        running: _Running,
        plan: Plan,
        *,
        decided_by: str = DECIDED_BY_HELPER_WINDOW,
        by_mode: bool = False,
    ) -> None:
        self.last_report = None
        try:
            client = self._client_of(running.job_id)
            if client is None or not client.confirm(running.job_id):
                self.notice = NOTICE_NOT_CONFIRMED
                return
            payload = self._apply(running, plan, by_mode=by_mode)
            if payload["status"] == "ok":
                payload["data"]["decided_by"] = decided_by
            self.last_report = payload["data"]
            delivered = self._send(running.job_id, payload)
            self.notice = _notice_after(payload, delivered=delivered)
        except Exception:
            logger.exception("the approved list did not finish")
            self.notice = NOTICE_APPLY_FAILED
        finally:
            with self._lock:
                self._running = None

    def _apply(self, running: _Running, plan: Plan, *, by_mode: bool) -> dict[str, Any]:
        limits = ApplyLimits(
            should_stop=running.stop.is_set,
            deadline=self._clock() + HELPER_EXECUTION_LIMIT_SECONDS,
        )
        try:
            return result_payload("ok", data=self._operations.apply(plan, limits, by_mode=by_mode))
        except Refused as exc:
            return _refused_payload(exc)
        except OSError:
            logger.exception("the list could not be applied")
            return result_payload(
                "error", code="io_error", message="The list could not be applied."
            )
        except Exception:
            logger.exception("the list could not be applied")
            return result_payload("error", code="internal", message="The helper hit a problem.")


def connect_lease(
    service: HelperService, file: Path, *, wall: Callable[[], float], mono: Callable[[], float]
) -> LeaseBook:
    """建租約、和 ``service`` 接起來、讀一次檔。主視窗只經這裡拿到租約，測試也接真的這一份。"""
    lease = LeaseBook(
        file,
        LeaseSources(
            pairing=service.pairing_fingerprint,
            account_of=service.account,
            problem=service.lease_problem,
        ),
        wall=wall,
        mono=mono,
        until=service.until.lease,
    )
    service.use_lease(lease)
    lease.load()
    return lease

"""本機小幫手通道的資料合約（ADR-0312）.

小幫手是另一支跑在使用者電腦上的程式，自己有一份 ``protocol.py``；測試核對兩邊相同。
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROTOCOL_VERSION: Final = 5
MAX_JOB_RESULT_BYTES: Final = 1024 * 1024
# 看圖（ADR-0399）：``read`` 帶前一個才會回圖；回圖時用後一個，值是 base64。那一件可以比較大
PICTURES_FIELD: Final = "pictures"
PICTURE_FIELD: Final = "picture"
MAX_PICTURE_RESULT_BYTES: Final = 6 * 1024 * 1024
MAX_ERROR_MESSAGE_CHARS: Final = 2000
MAX_REQUESTER_CHARS: Final = 128
# 開放請求（ADR-0320）：路徑長度和小幫手的請求上限相同（parity 測試核對）
MAX_OPEN_PATH_CHARS: Final = 1024
# 資料夾名稱最多 255 字，重名時小幫手會在後面加「 2」之類
MAX_OPEN_NAME_CHARS: Final = 300
MAX_RESULT_CODE_CHARS: Final = 64
# 開放名單的回報（ADR-0330）：只給配對的人在設定頁看，只放記憶體
MAX_REPORTED_FOLDERS: Final = 64
MAX_REPORTED_PATH_CHARS: Final = 1024
# 請求的位置包住了已開放的資料夾時，小幫手回報包住了哪些（ADR-0330 2b）
MAX_CONTAINED_NAMES: Final = 64
# 租約與程式現在怎麼樣（ADR-0353 PR 7a）：只給配對的人看，只放記憶體
MAX_REPORTED_RUNS: Final = 4
MAX_REPORTED_ENDED: Final = 10
MAX_REPORTED_COMMAND_CHARS: Final = 4_001
_MAX_REPORTED_CODES: Final = 8
# 小幫手回的名稱與路徑會顯示在設定頁：不收控制字元與改變顯示方向的字元（小幫手也是這一份）
UNSAFE_TEXT_PATTERN: Final = r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
_UNSAFE_TEXT: Final = re.compile(UNSAFE_TEXT_PATTERN)

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_HEX64_PATTERN: Final = r"^[0-9a-f]{64}$"
_NONCE_PATTERN: Final = r"^[A-Za-z0-9_-]{22}$"
_JobId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
# 小幫手說的原因：只看格式，不逐一列出，新增一個不用兩邊一起改
_Code = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")]
# 小幫手每次啟動產生一次（secrets.token_urlsafe(16)），和一次性號碼同樣格式
INSTANCE_PATTERN: Final = _NONCE_PATTERN
# 協議第 5 版：打招呼時小幫手帶的鑰匙編號（配對鑰匙單向算出的 16 個十六進位字元）
_KEY_ID_PATTERN: Final = r"^[0-9a-f]{16}$"
# 小幫手回報的租約最長 7 天（ADR-0353 PR 3c-2）
MAX_LEASE_SECONDS: Final = 7 * 24 * 60 * 60
# poll 回覆裡的帳號標記（ADR-0353 PR 3c-2）：64 個十六進位字元，或這兩個字
ACCOUNT_BLOCKED: Final = "blocked"
ACCOUNT_UNKNOWN: Final = "unknown"
_ACCOUNT_PATTERN: Final = rf"^(?:[0-9a-f]{{64}}|{ACCOUNT_BLOCKED}|{ACCOUNT_UNKNOWN})$"
# 看得懂帳號標記的第一版小幫手。協議版號不變，更舊的多收到一個欄位就會整個斷線
_ACCOUNT_HELPER_VERSION: Final = (0, 8, 3)
# 會自己再核一次指令的第一版小幫手（ADR-0353 PR 6b）：更舊的一律不給它跑程式的工作
_RUNNING_HELPER_VERSION: Final = (0, 17, 0)
# 會回報租約與程式的第一版（ADR-0353 PR 7a）
_REPORTING_HELPER_VERSION: Final = (0, 18, 0)
# 看得懂一整份工作區設定的第一版（ADR-0384）
_WORKSPACE_HELPER_VERSION: Final = (0, 19, 0)
# 會照工作區設定建資料夾的第一版（ADR-0398）
_CREATING_HELPER_VERSION: Final = (0, 20, 0)
# 讀得到圖片的第一版（ADR-0399）：只用來說為什麼看不到，更舊的會忽略那一格
_PICTURE_HELPER_VERSION: Final = (0, 20, 0)
# 檔案工具看得到可以跑程式的資料夾，只能看（ADR-0353 決定 6 的修訂）
_LOOKING_HELPER_VERSION: Final = (0, 19, 0)
# 每個資料夾能不能上網各自分開的第一版（ADR-0383）
_NETWORK_HELPER_VERSION: Final = (0, 19, 0)
HELPER_VERSION: Final = re.compile(r"([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})")
# poll 回覆原文的章放在這個標頭（小幫手 protocol.py 也是這一份，parity 測試核對）
SIGNATURE_HEADER: Final = "X-Touka-Local-Signature"
# 和小幫手的 _path_ok 一樣：它不收的，這裡先擋，不然畫面會說成章不對
_NO_CONTROL_CHARS: Final = r"^[^\x00-\x1f\x7f-\x9f]+$"

# request_open、request_workspace、revoke 只從設定頁送（ADR-0320、ADR-0384、ADR-0330），
# 模型的工具合約沒有這三個動作。
# run 開頭的是跑程式（ADR-0353 PR 6a），只送給 ``helper_runs_commands`` 的小幫手
LocalAction = Literal[
    "list",
    "read",
    "create_folder",
    "create_file",
    "propose",
    "preview",
    "request_open",
    "revoke",
    "request_workspace",
    "run",
    "run_output",
    "run_stop",
    "run_presence",
]
# 設定頁縮小名單只有這三種改法（ADR-0330 2b、ADR-0383）：拿掉、改成只能讀、關掉上網；沒有放寬的
RevokeChange = Literal["remove", "read_only", "no_network"]
# 照模式的決定只有這三種；在小幫手視窗按的由小幫手自己記（ADR-0317）
DecidedByMode = Literal["user_card", "auto_review", "yolo"]
# 跑程式（ADR-0353）：沒有網頁的卡片；``helper_prompt`` 是要人在小幫手的視窗按
DecidedByRun = Literal["auto_review", "yolo", "helper_prompt"]
# 開放請求的章（ADR-0320）：只證明是 Touka 送的，小幫手一定跳視窗
DecidedByOpenRequest = Literal["owner_request"]


def helper_reads_account(version: str) -> bool:
    """這一版小幫手看不看得懂 ``account``。比數字，不比字串；看不懂的版本當成不支援。"""
    return _at_least(version, _ACCOUNT_HELPER_VERSION)


def helper_runs_commands(version: str | None) -> bool:
    """這一版小幫手能不能跑程式；離線、看不懂的版本都當成不能。"""
    return version is not None and _at_least(version, _RUNNING_HELPER_VERSION)


def helper_reports_runs(version: str | None) -> bool:
    """這一版小幫手會不會回報租約與程式；離線、看不懂的版本都當成不會。"""
    return version is not None and _at_least(version, _REPORTING_HELPER_VERSION)


def helper_sets_workspaces(version: str | None) -> bool:
    """這一版小幫手看不看得懂一整份工作區設定；離線、看不懂的版本都當成不行。"""
    return version is not None and _at_least(version, _WORKSPACE_HELPER_VERSION)


def helper_creates_folders(version: str | None) -> bool:
    """這一版小幫手會不會照工作區設定建資料夾；離線、看不懂的版本都當成不會。"""
    return version is not None and _at_least(version, _CREATING_HELPER_VERSION)


def helper_shows_pictures(version: str) -> bool:
    """這一版小幫手讀不讀得到圖片。"""
    return _at_least(version, _PICTURE_HELPER_VERSION)


def helper_takes_workspace(version: str | None, *, new_fields: bool) -> bool:
    """這一份設定這一版收不收得下。要建資料夾、順便開租約的多一格，更舊的看到就整件拒絕。"""
    return helper_creates_folders(version) if new_fields else helper_sets_workspaces(version)


def helper_shows_program_folders(version: str | None) -> bool:
    """這一版小幫手的檔案工具看不看得到可以跑程式的資料夾；離線、看不懂的版本都當成看不到。"""
    return version is not None and _at_least(version, _LOOKING_HELPER_VERSION)


def helper_is_always_online(version: str | None) -> bool:
    """這一版還沒有「能不能上網」的設定，裡面的程式一律可以；離線、看不懂的版本不算."""
    known = version is not None and HELPER_VERSION.fullmatch(version) is not None
    return known and not _at_least(version, _NETWORK_HELPER_VERSION)


def _at_least(version: str, wanted: tuple[int, ...]) -> bool:
    found = HELPER_VERSION.fullmatch(version)
    return found is not None and tuple(map(int, found.groups())) >= wanted


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LocalHelloRequest(_Strict):
    """小幫手送權杖之前先打招呼（協議第 5 版）。格式永久不變，以後的版本也一樣。

    不帶權杖；Touka 用配對鑰匙推導出的鑰匙蓋章回去，小幫手核對過才送權杖。
    """

    protocol: int
    helper_nonce: str = Field(pattern=_NONCE_PATTERN)
    key_id: str = Field(pattern=_KEY_ID_PATTERN)


class LocalHelloResponse(_Strict):
    """Touka 的版號與章。章只證明 Touka 拿著同一把配對鑰匙，不帶任何其他資料。"""

    protocol: int
    proof: str = Field(pattern=_HEX64_PATTERN)


class LocalLeaseReport(_Strict):
    """小幫手回報的租約：編號與剩下秒數。只送秒數，Touka 用自己的時鐘算（ADR-0320）。"""

    id: str = Field(pattern=_NONCE_PATTERN)
    remaining_seconds: int = Field(ge=1, le=MAX_LEASE_SECONDS)


class LocalPollRequest(_Strict):
    """小幫手來要下一件工作時帶的資料。

    第 5 版的欄位在模型裡是選填：舊小幫手送舊格式時要拿到 409（記下版本不符），不能是 422
    （ADR-0330）。版號對了之後才在端點裡強制。
    """

    protocol: int
    helper_version: str = Field(min_length=1, max_length=32)
    helper_nonce: str | None = Field(default=None, pattern=_NONCE_PATTERN)
    lease: LocalLeaseReport | None = None


class LocalDecision(_Strict):
    """照模式做的決定和 Touka 蓋的章（ADR-0317），或開放請求的章（ADR-0320）。

    由通道填，模型的參數碰不到。
    """

    nonce: str = Field(pattern=_NONCE_PATTERN)
    digest: str = Field(pattern=_HEX64_PATTERN)
    shown: str = Field(pattern=_HEX64_PATTERN)
    decided_by: DecidedByMode | DecidedByOpenRequest
    signature: str = Field(pattern=_HEX64_PATTERN)


class LocalRunDecision(_Strict):
    """跑一個程式的決定與章（ADR-0353）：沒有另外給人看的文字，所以沒有 ``shown``。"""

    nonce: str = Field(pattern=_NONCE_PATTERN)
    digest: str = Field(pattern=_HEX64_PATTERN)
    decided_by: DecidedByRun
    signature: str = Field(pattern=_HEX64_PATTERN)


class LocalRunConfirm(_Strict):
    """小幫手啟動程式之前問的：工作的一次性號碼，與它這一次的隨機數。"""

    nonce: str = Field(pattern=_NONCE_PATTERN)
    helper_nonce: str = Field(pattern=_NONCE_PATTERN)


class LocalRunAnswer(_Strict):
    """Touka 的回答，原文另外蓋章。``start`` 是 False 就不能開始。"""

    job: str
    nonce: str
    helper_nonce: str
    start: bool

    def raw(self) -> bytes:
        """送出去的就是這些位元組，蓋章的也是。"""
        fields = {"act": "run_confirm", **self.model_dump()}
        return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("ascii")


class LocalJob(_Strict):
    """交給小幫手的一件工作。``decide_within`` 是小幫手自己要在幾秒內決定。"""

    id: str
    action: LocalAction
    args: dict[str, Any]
    requester: str = Field(max_length=MAX_REQUESTER_CHARS)
    decide_within: float
    decision: LocalDecision | LocalRunDecision | None = None


class LocalEndLease(_Strict):
    """配對的人在設定頁要小幫手結束這個租約。"""

    lease_id: str = Field(pattern=_NONCE_PATTERN)


class LocalPollResponse(_Strict):
    """下一件工作、已經不用做的工作編號、主機上已經掛進容器的路徑、要不要結束租約。

    第 5 版起回覆原文由 Touka 蓋章（標頭 ``X-Touka-Local-Signature``），小幫手核對過才照做。
    ``account`` 是配對的帳號現在的標記，小幫手拿來比和開租約時同不同（ADR-0353 PR 3c-2）；
    只送給看得懂的小幫手，送給舊的回覆裡沒有這個欄位。
    """

    job: LocalJob | None = None
    cancelled: list[str] = Field(default_factory=list)
    host_mount_roots: list[str] = Field(default_factory=list)
    end_lease: LocalEndLease | None = None
    account: str | None = Field(default=None, pattern=_ACCOUNT_PATTERN)


class LocalLeaseEnded(_Strict):
    """小幫手這次啟動之後，上一個結束的租約。"""

    id: str = Field(pattern=_NONCE_PATTERN)
    reason: _Code


class LocalLeaseStatus(_Strict):
    """設定頁看的租約狀態，只給配對的人。只供參考：真正決定能不能跑的是小幫手。

    ``ending``：要求結束了，小幫手還沒說結束；``ended``：它說結束了。``unsaved``：結束了，但紀錄還沒寫進
    去，小幫手重開可能又出現。``unknown``：小幫手離線、版本太舊不會回報，或太久沒回報。
    """

    state: Literal[
        "none", "active", "paused", "ending", "ended", "unreadable", "unsaved", "unknown"
    ]
    lease_id: str | None = None
    remaining_seconds: int | None = None
    paused: list[str] = Field(default_factory=list)
    last_end: LocalLeaseEnded | None = None
    # 小幫手現在不開新程式的原因；``asks_paused`` 只擋要人按的
    blocked: list[str] = Field(default_factory=list)


class LocalLeaseEndRequest(_Strict):
    """配對的人要小幫手結束這個租約。綁編號：舊的要求不會誤殺之後開的新租約。"""

    lease_id: str = Field(pattern=_NONCE_PATTERN)


class LocalLeaseEndResult(_Strict):
    """``ending``：之後每次 poll 都會要小幫手結束；``changed``：租約已經換了或沒了。"""

    status: Literal["ending", "changed"]


class LocalJobResult(_Strict):
    """小幫手回報的結果。``refused`` 是規則不讓做或人拒絕，``error`` 是做的時候出錯。"""

    status: Literal["ok", "refused", "error"]
    code: str | None = Field(default=None, max_length=MAX_RESULT_CODE_CHARS)
    message: str | None = Field(default=None, max_length=MAX_ERROR_MESSAGE_CHARS)
    data: dict[str, Any] | None = None

    def is_one_picture(self) -> bool:
        """剛好是一張圖：做好了，而且只有圖和大小兩格。"""
        data = self.data or {}
        return (
            self.status == "ok"
            and data.keys() == {PICTURE_FIELD, "size"}
            and isinstance(data[PICTURE_FIELD], str)
            and type(data["size"]) is int
        )


class LocalJobAck(_Strict):
    """確認收到。"""

    ok: bool = True


class LocalPairingCreated(_Strict):
    """配對碼，只回這一次，Touka 不留明文。"""

    code: str


class LocalHelperStatus(_Strict):
    """設定頁顯示的狀態。

    ``version_problem``：最近被拒絕的輪詢是哪一邊版本舊（ADR-0330）；連線中一律是 None。
    """

    paired: bool
    online: bool
    helper_version: str | None = None
    version_problem: Literal["helper_older", "touka_older"] | None = None
    # 這一版小幫手能不能跑程式、會不會回報租約與程式；離線時都是 False
    runs_programs: bool = False
    reports_runs: bool = False


def _displayable(value: str) -> str:
    """設定頁會顯示的文字：不收控制字元、改變顯示方向的字元與單獨的代理字元。"""
    if _UNSAFE_TEXT.search(value) is not None or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        msg = "contains characters that cannot be shown"
        raise ValueError(msg)
    return value


def shown_safely(value: str, limit: int) -> str:
    """去掉 ``_displayable`` 不收的字元、截到上限；小幫手的視窗也收得下。"""
    kept = _UNSAFE_TEXT.sub("", value)
    return "".join(c for c in kept if not 0xD800 <= ord(c) <= 0xDFFF)[:limit]


class LocalFolderEntry(_Strict):
    """一個開放的資料夾（ADR-0330）。完整路徑只給配對的人看，不給模型、不寫日誌。"""

    name: str = Field(min_length=1, max_length=MAX_OPEN_NAME_CHARS)
    path: str = Field(min_length=1, max_length=MAX_REPORTED_PATH_CHARS)
    writable: bool
    usable: bool
    # 可以跑程式的資料夾（本機執行）一定可寫；要打開只能送一整份設定，由人在小幫手按同意（ADR-0384）
    executable: bool = False

    @field_validator("name", "path")
    @classmethod
    def _shown_safely(cls, value: str) -> str:
        return _displayable(value)

    @model_validator(mode="after")
    def _executable_is_writable(self) -> LocalFolderEntry:
        if self.executable and not self.writable:
            msg = "an executable folder must be writable"
            raise ValueError(msg)
        return self


class LocalFolderReport(_Strict):
    """小幫手回報的開放名單（ADR-0330）。

    ``instance`` 每次啟動不同；同一次啟動裡 ``revision`` 越大越新。
    """

    protocol: int
    instance: str = Field(pattern=INSTANCE_PATTERN)
    revision: int = Field(ge=0)
    exposed: bool
    folders: list[LocalFolderEntry] = Field(max_length=MAX_REPORTED_FOLDERS)
    omitted: int = Field(ge=0)


class LocalNetworkEntry(_Strict):
    """一個可以跑程式的資料夾能不能上網；``path`` 和開放名單的那一筆相同。"""

    path: str = Field(min_length=1, max_length=MAX_REPORTED_PATH_CHARS)
    network: bool = Field(strict=True)

    @field_validator("path")
    @classmethod
    def _shown_safely(cls, value: str) -> str:
        return _displayable(value)


# 順便開的 7 天租約怎樣了（ADR-0398），小幫手說的
WorkspaceLease = Literal["started", "paused", "already", "not_started"]


class LocalWorkspaceSeen(_Strict):
    """小幫手最後一份有人按了同意的工作區設定：哪一件工作、還在不在做（ADR-0384）。"""

    job: _JobId
    working: bool = Field(strict=True)
    # 要求過租約的，做完時說它怎樣了（ADR-0398）；沒有這一格是沒要求、還在做，或小幫手也不確定
    lease: WorkspaceLease | None = None


class LocalNetworkReport(_Strict):
    """小幫手回報哪些資料夾能上網（ADR-0383）。``revision`` 和 ``LocalFolderReport`` 是同一個。"""

    protocol: int
    instance: str = Field(pattern=INSTANCE_PATTERN)
    revision: int = Field(ge=0)
    folders: list[LocalNetworkEntry] = Field(max_length=MAX_REPORTED_FOLDERS)
    # 只告訴送來的那個配對；這次啟動以來還沒有人按過同意就是 None
    workspace: LocalWorkspaceSeen | None


class LocalFolderSeen(LocalFolderEntry):
    """開放名單的一筆，加上能不能上網。``None``：小幫手沒說；審查員當成可以上網，別處都說不確定。"""

    network: bool | None = None


class LocalFolderList(_Strict):
    """設定頁看的開放名單。只有 ``ok`` 時才有 ``folders``。"""

    state: Literal["offline", "waiting", "stale", "ok"]
    exposed: bool = False
    folders: list[LocalFolderSeen] | None = None
    omitted: int = 0


class LocalLeaseSeen(_Strict):
    """回報裡的租約：開著（含暫停中）的才有編號與剩下的秒數。"""

    state: Literal["active", "paused", "none", "unreadable", "unsaved"]
    id: str | None = Field(pattern=_NONCE_PATTERN)
    remaining_seconds: int | None = Field(ge=1, le=MAX_LEASE_SECONDS)
    paused: list[_Code] = Field(max_length=_MAX_REPORTED_CODES)
    last_end: LocalLeaseEnded | None

    @model_validator(mode="after")
    def _open_ones_have_an_id(self) -> LocalLeaseSeen:
        opened = self.state in ("active", "paused")
        if (self.id is not None, self.remaining_seconds is not None) != (opened, opened):
            msg = "only an open lease has an id and seconds left"
            raise ValueError(msg)
        if bool(self.paused) != (self.state == "paused"):
            msg = "only a paused lease says why"
            raise ValueError(msg)
        return self


class _RunRow(_Strict):
    """一個程式。``command`` 不在這裡挑字元（Touka 會遮）：有一個怪字就整份不收，清單會整個不見。"""

    job: _JobId
    run: _JobId
    soul: str = Field(min_length=1, max_length=MAX_REQUESTER_CHARS)
    conversation: str = Field(min_length=1, max_length=128)
    decided_by: Literal["helper_window", "auto_review", "yolo"]
    folder: str = Field(min_length=1, max_length=MAX_OPEN_NAME_CHARS)
    subfolder: str = Field(max_length=MAX_REPORTED_PATH_CHARS)
    command: str = Field(min_length=1, max_length=MAX_REPORTED_COMMAND_CHARS)
    seconds: int = Field(ge=0)

    @field_validator("soul", "conversation", "folder", "subfolder")
    @classmethod
    def _shown_safely(cls, value: str) -> str:
        return _displayable(value)


class LocalRunSeen(_RunRow):
    """正在跑的程式。``stopping``：已經叫它停，還沒停完；``starting``：還沒開始，可能不會跑。"""

    stopping: bool
    starting: bool


class LocalRunEnded(_RunRow):
    """跑完的程式。``why`` 是小幫手說的為什麼停下來。"""

    code: int | None = Field(ge=0, le=0xFFFFFFFF)
    why: _Code
    ended_seconds_ago: int = Field(ge=0)


class LocalRunReport(_Strict):
    """小幫手回報的租約與程式（ADR-0353 PR 7a）。

    沒有蓋章，只拿來顯示與告訴靈魂什麼時候變；能不能跑只看 poll 的租約。
    """

    protocol: int
    instance: str = Field(pattern=INSTANCE_PATTERN)
    revision: int = Field(ge=0)
    lease: LocalLeaseSeen
    blocked: list[_Code] = Field(max_length=_MAX_REPORTED_CODES)
    waiting: _JobId | None
    running: list[LocalRunSeen] = Field(max_length=MAX_REPORTED_RUNS)
    recent: list[LocalRunEnded] = Field(max_length=MAX_REPORTED_ENDED)


class LocalRunView(LocalRunSeen):
    """設定頁看的一個；``session_id`` 是 Touka 還記得的那段對話，重開過就沒有。"""

    session_id: str | None = None


class LocalRunEndedView(LocalRunEnded):
    """設定頁看的、跑完的一個。"""

    session_id: str | None = None


class LocalRunList(_Strict):
    """設定頁看的程式。只有 ``ok`` 時才有清單；``waiting`` 是小幫手的視窗正在等人按的工作編號。"""

    state: Literal["offline", "waiting", "stale", "ok"]
    waiting: str | None = None
    running: list[LocalRunView] | None = None
    recent: list[LocalRunEndedView] | None = None


class LocalRunStopRequest(_Strict):
    """配對的人從設定頁停掉一個程式：工作編號，或小幫手的執行編號。"""

    id: _JobId


class LocalRunStopResult(_Strict):
    """``stopped``：小幫手停掉了；``asked``：還沒確認，在背景重送；``gone``：小幫手說它沒在跑。"""

    status: Literal["stopped", "asked", "gone"]


class LocalOpenRequest(_Strict):
    """設定頁請小幫手開放的資料夾路徑（ADR-0320）。路徑規則都由小幫手判斷，這裡只擋控制字元與長度。"""

    path: str = Field(min_length=1, max_length=MAX_OPEN_PATH_CHARS, pattern=_NO_CONTROL_CHARS)


class LocalOpenResult(_Strict):
    """開放請求的結果。``opened`` 才有名稱與權限；其他只有代碼，前端照代碼顯示。

    ``already_open``：請求的位置已經在開放的資料夾裡（名稱、權限、``usable`` 是不是暫停中）。
    ``contains``：沒有開放、因為這一層包住了已經開放的這幾個（ADR-0330 2b）。
    """

    status: Literal["opened", "already_open", "refused", "error"]
    code: str | None = Field(default=None, max_length=MAX_RESULT_CODE_CHARS)
    name: str | None = Field(default=None, max_length=MAX_OPEN_NAME_CHARS)
    writable: bool | None = None
    usable: bool | None = None
    contains: list[str] | None = Field(default=None, max_length=MAX_CONTAINED_NAMES)


class LocalWorkspaceRequest(_Strict):
    """設定頁送的一整份工作區設定（ADR-0384）。每一格都要說，少一格不能當成「否」。

    路徑規則和現在比起來是不是變寬，都由小幫手判斷。
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=MAX_OPEN_PATH_CHARS, pattern=_NO_CONTROL_CHARS)
    writable: bool
    executable: bool
    network: bool
    python: bool
    # 還沒有這個資料夾，請小幫手建（ADR-0398）。沒有要建的不帶這一格，0.19.0 才收得下
    create: Literal[True] | None = None
    # 資料夾開放好就開始 7 天租約（ADR-0398）。小幫手把它寫在同一個視窗，人按了同意才算
    start_lease: Literal[True] | None = None

    @model_validator(mode="after")
    def _makes_sense(self) -> LocalWorkspaceRequest:
        """可以跑程式的一定可以改；其他幾格都只有可以跑程式的才行。小幫手也這樣擋。"""
        extras = self.network or self.python or self.create or self.start_lease
        if (self.executable and not self.writable) or (extras and not self.executable):
            msg = "these settings do not go together"
            raise ValueError(msg)
        return self


class LocalWorkspaceResult(_Strict):
    """``accepted``：人在小幫手按了同意，小幫手接著做，**還沒做完**。

    ``no_change``：沒有比現在寬的，什麼都沒做；現在可能比要求的還寬。其他只有代碼，前端照代碼顯示。
    """

    status: Literal["accepted", "no_change", "refused", "error"]
    code: str | None = Field(default=None, max_length=MAX_RESULT_CODE_CHARS)


class LocalRevokeRequest(_Strict):
    """設定頁請小幫手把一個開放的資料夾拿掉、改成只能讀，或關掉上網（ADR-0330 2b、ADR-0383）。

    名稱與路徑照小幫手回報的那一筆送回去；小幫手兩個都對上同一筆才改。
    """

    name: str = Field(min_length=1, max_length=MAX_OPEN_NAME_CHARS)
    path: str = Field(min_length=1, max_length=MAX_REPORTED_PATH_CHARS)
    change: RevokeChange

    @field_validator("name", "path")
    @classmethod
    def _shown_safely(cls, value: str) -> str:
        return _displayable(value)


class LocalRevokeResult(_Strict):
    """縮小名單的結果。

    ``done`` 才有名稱，拿掉的帶 ``removed``、改成只能讀的帶 ``writable``、關掉上網的帶 ``network``；
    ``error`` 只有代碼，前端照代碼說有沒有改。
    ``souls_kept``：拿掉了，但「給哪些靈魂用」沒清掉（ADR-0376）；
    ``projects``：哪些專案也不再用它，``projects_kept``：專案那邊沒清掉（ADR-0378）。
    """

    status: Literal["done", "error"]
    code: str | None = Field(default=None, max_length=MAX_RESULT_CODE_CHARS)
    name: str | None = Field(default=None, max_length=MAX_OPEN_NAME_CHARS)
    removed: bool | None = None
    writable: bool | None = None
    network: bool | None = None
    souls_kept: bool = False
    projects: list[str] = Field(default_factory=list)
    projects_kept: bool = False


class LocalPairingRecord(_Strict):
    """配對檔的內容。解除配對時 ``token_hash``、``human_id`` 是空的，世代號繼續往上。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    generation: int = Field(ge=0)
    token_hash: str | None
    human_id: str | None
    # 蓋章用的鑰匙（ADR-0317）。舊配對檔沒有這一欄，照樣讀得到，只是不送決定
    decision_key: str | None = None

    @field_validator("token_hash", "decision_key")
    @classmethod
    def _sha256_hex(cls, value: str | None) -> str | None:
        if value is not None and _SHA256_HEX.fullmatch(value) is None:
            msg = "must be 64 lowercase hex characters"
            raise ValueError(msg)
        return value

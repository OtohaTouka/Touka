"""跑程式的工作（ADR-0353 PR 4c-1）：看得懂、照固定的順序核對，這一版最後一律拒絕。

順序不能換：第一個不過的就是回給 Touka 的原因。只有照模式決定的（審查員、YOLO）才往下走；
網頁上按的卡片、沒有決定、格式不對都拒絕，不會退成跳視窗。要人按的等 PR 4d 的視窗，先拒絕。
真的啟動在 PR 4c-2：能跑的那一版一定也停得掉。規則只放在這裡，``service.py`` 只負責接線。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, NoReturn

from touka_local.cage_boot import check_command
from touka_local.errors import Refused
from touka_local.paths import MAX_REQUEST_PATH_CHARS, check_segment_syntax, same_path
from touka_local.protocol import (
    ACCOUNT_MARK,
    DECIDED_BY_HELPER_PROMPT,
    MAX_REPORTED_NAME_CHARS,
    MAX_REPORTED_PATH_CHARS,
    MAX_REQUESTER_CHARS,
    NONCE,
    RUN_FIELDS,
    is_reportable_text,
)
from touka_local.signing import run_signature_ok

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.grants import GrantBook
    from touka_local.protocol import Job
    from touka_local.run_until import RunUntil, RunWindow

_RUN: Final = "run"
# 用過的一次性號碼記這麼多個；忘掉的再送來，Touka 的確認也會說不要
REMEMBERED_NUMBERS: Final = 1024
# 為什麼要人按：Touka 給的代碼，用逗號隔開；沒有就是空字串
_REASONS: Final = re.compile(r"(?:[a-z_]{1,64}(?:,[a-z_]{1,64}){0,7})?")


@dataclass(frozen=True)
class RunSources:
    """核對要看的外部狀態。都是當場問，不存。"""

    key: Callable[[], bytes | None]
    following: Callable[[], bool]
    until: RunUntil
    # 開著的租約的（編號、帳號標記）
    lease: Callable[[], tuple[str, str] | None]
    grants: GrantBook
    # Touka 資料夾的權限，當場看一次；沒問題是 None
    folder_now: Callable[[], str | None]
    closing: Callable[[], bool]
    # 向 Touka 確認（工作編號、一次性號碼）
    confirm: Callable[[str, str], bool]


class RunJobs:
    """``run``、``run_output``、``run_stop``。每件工作各在自己的執行緒叫 ``handle``。"""

    def __init__(self, sources: RunSources) -> None:
        self._from = sources
        self._lock = threading.Lock()
        # 正在核對的一次性號碼（最多和工作的執行緒一樣多），與用過的。這一版只放記憶體：
        # 重開後重送，也只會再被拒絕一次
        self._held: set[str] = set()
        self._spent: dict[str, None] = {}

    def handle(self, job: Job) -> NoReturn:
        """核對一件工作；這一版一定丟 ``Refused``。"""
        if job.action == _RUN:
            self._check(job)
        raise Refused("not_supported")

    def _check(self, job: Job) -> None:
        args = _texts(job.args)
        check_command(args["command"])
        self._check_switch()
        number = self._check_stamp(job, args)
        self._take(number)
        asked = False
        try:
            window = self._check_here(args)
            asked = True
            if not self._from.confirm(job.id, number):
                raise Refused("run_not_confirmed")
            # 等 Touka 回答可能要半分鐘：人在這段時間關掉開關、拿掉資料夾、按結束都算；
            # 停過就不跑，就算現在又好了
            self._check_switch()
            if self._check_here(args) != window:
                raise Refused("run_paused")
        finally:
            self._let_go(number, spent=asked)

    def _take(self, number: str) -> None:
        """號碼當場佔住：同一張章同時送兩次，也只有一件往下走。"""
        with self._lock:
            if number in self._held or number in self._spent:
                raise Refused("run_repeated")
            self._held.add(number)

    def _let_go(self, number: str, *, spent: bool) -> None:
        """還沒問過 Touka 就被拒的，號碼還能用；問過之後不管回什麼都算用掉。"""
        with self._lock:
            self._held.discard(number)
            if spent:
                self._spent[number] = None
            while len(self._spent) > REMEMBERED_NUMBERS:
                del self._spent[next(iter(self._spent))]

    def _check_switch(self) -> None:
        if not self._from.following():
            raise Refused("run_needs_window")

    def _check_here(self, args: dict[str, str]) -> RunWindow:
        """這台電腦上現在能不能跑：租約、資料夾、沒有在關。問 Touka 的前後各看一次。"""
        window = self._check_lease(args)
        self._check_folder(args)
        if self._from.closing():
            raise Refused("helper_closing")
        return window

    def _check_stamp(self, job: Job, args: dict[str, str]) -> str:
        """章與誰決定的都對，回一次性號碼。"""
        key = self._from.key()
        if key is None:
            raise Refused("needs_new_pairing")
        if job.decision is None or not run_signature_ok(key, job.id, args, job.decision):
            raise Refused("bad_signature")
        if job.decision.decided_by == DECIDED_BY_HELPER_PROMPT or args["reasons"]:
            raise Refused("run_needs_window")
        return job.decision.nonce

    def _check_lease(self, args: dict[str, str]) -> RunWindow:
        # 先看能不能跑、再看是哪一個租約：中間換了租約，次數一定不同
        window = self._from.until.look()
        lease = self._from.lease()
        if lease is None:
            raise Refused("run_no_lease")
        if lease != (args["lease"], args["account"]):
            raise Refused("run_other_lease")
        if not window.allowed:
            raise Refused("run_paused")
        return window

    def _check_folder(self, args: dict[str, str]) -> None:
        grants, name = self._from.grants, args["folder"].casefold()
        grant = next(
            (
                one
                for one in grants.grants()
                if one.name.casefold() == name and same_path(one.path, args["path"])
            ),
            None,
        )
        if grant is None:
            raise Refused("not_open")
        if not grant.executable:
            raise Refused("run_not_executable")
        # 位置規則、籠子能用、根目錄的權限還是它的（讀磁碟）
        if not grants.is_usable(grant):
            raise Refused("run_folder_paused")
        if self._from.folder_now() is not None:
            raise Refused("run_touka_folder")


def _texts(args: dict[str, Any]) -> dict[str, str]:
    """欄位一個不多、一個不少，全部是字串，各自的長度與格式都對。"""
    if set(args) != RUN_FIELDS or not all(isinstance(value, str) for value in args.values()):
        raise Refused("bad_request")
    if (
        not is_reportable_text(args["folder"], MAX_REPORTED_NAME_CHARS)
        or not is_reportable_text(args["path"], MAX_REPORTED_PATH_CHARS)
        or len(args["subfolder"]) > MAX_REQUEST_PATH_CHARS
        or NONCE.fullmatch(args["lease"]) is None
        or ACCOUNT_MARK.fullmatch(args["account"]) is None
        or not is_reportable_text(args["soul"], MAX_REQUESTER_CHARS)
        or not is_reportable_text(args["conversation"], MAX_REQUESTER_CHARS)
        or _REASONS.fullmatch(args["reasons"]) is None
    ):
        raise Refused("bad_request")
    # 子資料夾：``a/b``，空的是資料夾本身
    for name in args["subfolder"].split("/") if args["subfolder"] else ():
        check_segment_syntax(name)
    return args

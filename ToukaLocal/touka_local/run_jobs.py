"""跑程式的工作（ADR-0353 PR 4c-1）：看得懂、照固定的順序核對，這一版最後一律拒絕。

順序不能換：第一個不過的就是回給 Touka 的原因。一律只有照模式決定的（審查員、YOLO）才往下走；
網頁上按的卡片、沒有決定、格式不對都拒絕，不會退成跳視窗。要人按的等 PR 4d 的視窗，先拒絕。
真的啟動在 PR 4c-2：能跑的那一版一定也停得掉。規則只放在這裡，``service.py`` 只負責接線。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, NoReturn

from touka_local.cage_boot import check_command
from touka_local.errors import Refused
from touka_local.paths import MAX_REQUEST_PATH_CHARS, check_segment_syntax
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

    from touka_local.protocol import Job
    from touka_local.run_until import RunUntil

_RUN: Final = "run"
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


class RunJobs:
    """``run``、``run_output``、``run_stop``。每件工作各在自己的執行緒叫 ``handle``。"""

    def __init__(self, sources: RunSources) -> None:
        self._from = sources

    def handle(self, job: Job) -> NoReturn:
        """核對一件工作；這一版一定丟 ``Refused``。"""
        if job.action == _RUN:
            self._check(job)
        raise Refused("not_supported")

    def _check(self, job: Job) -> None:
        args = _texts(job.args)
        check_command(args["command"])
        if not self._from.following():
            raise Refused("run_needs_window")
        self._check_stamp(job, args)
        self._check_lease(args)

    def _check_stamp(self, job: Job, args: dict[str, str]) -> None:
        key = self._from.key()
        if key is None:
            raise Refused("needs_new_pairing")
        if job.decision is None or not run_signature_ok(key, job.id, args, job.decision):
            raise Refused("bad_signature")
        if job.decision.decided_by == DECIDED_BY_HELPER_PROMPT or args["reasons"]:
            raise Refused("run_needs_window")

    def _check_lease(self, args: dict[str, str]) -> None:
        # 先看能不能跑、再看是哪一個租約：中間換了租約，次數一定不同
        window = self._from.until.look()
        lease = self._from.lease()
        if lease is None:
            raise Refused("run_no_lease")
        if lease != (args["lease"], args["account"]):
            raise Refused("run_other_lease")
        if not window.allowed:
            raise Refused("run_paused")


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

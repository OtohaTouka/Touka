"""跑程式的工作（ADR-0353 PR 4c、4d）：看得懂、照固定的順序核對，對了才交給 ``runs.py`` 開始。

順序不能換：第一個不過的就是回給 Touka 的原因。照模式決定的（審查員、YOLO）一路往下走；要人按的
打開視窗就放手，人按了才從 ``start`` 接著走，後半段是同一段。沒有對的章、本來就不能跑的不跳視窗；
網頁上按的卡片、沒有決定、格式不對都拒絕，不會退成跳視窗。
核對時看到的每一個值都放進 ``Approved``，之後拿它來比：重新問一次的話，會漏掉中間停過又好了的。
規則只放在這裡，``service.py`` 只負責接線。
"""

from __future__ import annotations

import base64
import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from touka_local.approval import MAX_DECISION_SECONDS
from touka_local.cage_boot import check_command, check_names
from touka_local.errors import Refused
from touka_local.local_command import read_local_command
from touka_local.paths import MAX_REQUEST_PATH_CHARS, check_segment_syntax, join, same_path
from touka_local.protocol import (
    ACCOUNT_MARK,
    DECIDED_BY_HELPER_PROMPT,
    DECIDED_BY_HELPER_WINDOW,
    MAX_REPORTED_NAME_CHARS,
    MAX_REPORTED_PATH_CHARS,
    MAX_REQUESTER_CHARS,
    NONCE,
    OPTIONAL_RUN_FIELDS,
    RUN_FIELDS,
    RUN_OFFLINE,
    is_reportable_text,
)
from touka_local.run_request import (
    WHY_AWAY,
    WHY_SWITCH,
    WHY_UNREADABLE,
    RunRequest,
    check_askable,
    why_text,
)
from touka_local.runs import STOPPED, WITHDRAWN, Approved
from touka_local.signing import run_signature_ok

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from touka_local.grants import Grant, GrantBook
    from touka_local.protocol import Decision, Job
    from touka_local.run_until import RunUntil, RunWindow
    from touka_local.runs import Runs

_RUN: Final = "run"
_OUTPUT: Final = "run_output"
RUN_STOP: Final = "run_stop"
_PRESENCE: Final = "run_presence"
_YOLO: Final = "yolo"
_OUTPUT_FIELDS: Final = frozenset({"run", "start", "lease", "account"})
# 停一個：執行編號或工作編號。``run`` 的回覆送丟時，Touka 只有工作編號
_STOP_FIELDS: Final = frozenset({"run", "job"})
# 用過的一次性號碼記這麼多個；忘掉的再送來，Touka 的確認也會說不要
REMEMBERED_NUMBERS: Final = 1024
# 人按了核准、或照模式的 Touka 答應之後，這麼久還沒開始就不跑了
START_SECONDS: Final = 60.0
# 為什麼要人按：Touka 給的代碼，用逗號隔開；沒有就是空字串
_REASONS: Final = re.compile(r"(?:[a-z_]{1,64}(?:,[a-z_]{1,64}){0,7})?")


@dataclass(frozen=True)
class RunSources:
    """核對要看的外部狀態。都是當場問，不存。"""

    key: Callable[[], bytes | None]
    following: Callable[[], bool]
    # 人不在電腦前；查不到也算不在
    away: Callable[[], bool]
    until: RunUntil
    # 開著的租約的（編號、帳號標記）
    lease: Callable[[], tuple[str, str] | None]
    grants: GrantBook
    # Touka 資料夾的權限，當場看一次；沒問題是 None
    folder_now: Callable[[], str | None]
    closing: Callable[[], bool]
    # 向 Touka 確認（工作編號、一次性號碼）
    confirm: Callable[[str, str], bool]
    # Touka 撤回了這件工作；只讀記憶體、不拿鎖
    withdrawn: Callable[[str], bool]
    # 這件工作不要了：還沒開始的，之後也不會開始；在等人按的收掉視窗，回有沒有收掉
    withdraw: Callable[[str], bool]
    # 送來這件工作的配對；不知道是空字串
    sender: Callable[[str], str]
    # 打開視窗等人按；不能開丟 ``Refused``
    ask: Callable[[RunRequest], None]
    clock: Callable[[], float]
    runs: Runs | None


class RunJobs:
    """``RUN_ACTIONS`` 的每一種。每件工作各在自己的執行緒叫 ``handle``。"""

    def __init__(self, sources: RunSources) -> None:
        self._from = sources
        self._lock = threading.Lock()
        # 正在核對的一次性號碼（最多和工作的執行緒一樣多），與用過的。真的跑過的另外落盤
        # （``RunLog``），重開後也擋得住
        self._held: set[str] = set()
        self._spent: dict[str, None] = {}

    def handle(self, job: Job) -> dict[str, Any] | None:
        """做一件工作，回要給 Touka 的內容；不能做丟 ``Refused``。

        None 是在等人按，之後才回：只有 ``run`` 會這樣，別的動作這樣的話 Touka 會一直等。
        """
        runs = self._from.runs
        if runs is None:
            raise Refused("not_supported")
        if job.action == _RUN:
            return self._run(job, runs)
        if job.action == _OUTPUT:
            return self._output(job.args, runs)
        if job.action == _PRESENCE:
            if job.args:
                raise Refused("bad_request")
            return {"away": self._from.away()}
        texts = all(isinstance(value, str) for value in job.args.values())
        if job.action != RUN_STOP or set(job.args) != _STOP_FIELDS or not texts:
            raise Refused("bad_request")
        # 可能還在核對、還在等人按、還沒開始：先記下，再找
        closed = bool(job.args["job"]) and self._from.withdraw(job.args["job"])
        why = runs.stop_one(run=job.args["run"], job=job.args["job"], why=WITHDRAWN)
        return {"stopped": closed or why is not None, "by_person": why == STOPPED}

    def start(self, request: RunRequest) -> dict[str, Any]:
        """人按了核准：全部重看一次，問過 Touka，開始。"""
        runs = self._from.runs
        if runs is None:
            raise Refused("not_supported")
        deadline = self._from.clock() + START_SECONDS
        self._check_same(request)
        window, _grant = self._check(request.args, runs)
        run = self._start(request, window, runs, deadline=deadline)
        return {"run": run, "decided_by": DECIDED_BY_HELPER_WINDOW}

    def gone(self, request: RunRequest) -> str | None:
        """等人按的這一個已經不能跑了的原因；還可以是 None。只讀記憶體，主視窗每一輪都問。"""
        try:
            self._check_same(request)
        except Refused as exc:
            return exc.code
        return None

    def _output(self, args: dict[str, Any], runs: Runs) -> dict[str, Any]:
        start = args.get("start")
        if (
            set(args) != _OUTPUT_FIELDS
            or isinstance(start, bool)
            or not isinstance(start, int)
            or start < 0
            or not all(isinstance(args[name], str) for name in _OUTPUT_FIELDS - {"start"})
        ):
            raise Refused("bad_request")
        self._check_whose(args)
        part = runs.output(args["run"], start, args["lease"])
        return {
            "data": base64.b64encode(part.data).decode("ascii"),
            "next": start + len(part.data),
            "running": part.running,
            "code": part.code,
            "why": part.why,
            "cut": part.cut,
        }

    def _run(self, job: Job, runs: Runs) -> dict[str, Any] | None:
        deadline = self._from.clock() + min(job.decide_within, MAX_DECISION_SECONDS)
        args = _texts(job.args)
        check_command(args["command"], args["input"])
        # 這兩個最先記：之後停過、收回過，號碼就不一樣了。還沒有籠子的，下面會說原因
        stops, cage = runs.stops, self._from.grants.cage_at(args["path"]) or ""
        cage_number = self._from.until.cages.number(cage)
        decision = self._check_stamp(job, args)
        why = self._why_ask(decision, args)
        if why is not None:
            check_askable(job, args)
        self._take(decision.nonce)
        used = False
        try:
            window, grant = self._check(args, runs)
            if cage_number is None:
                raise Refused("run_folder_paused")
            place = self._place(grant, args)
            request = RunRequest(job, args, decision, why, place, window, stops, cage, cage_number)
            if why is not None:
                self._from.ask(request)
                used = True
                return None
            used = True
            return {"run": self._start(request, window, runs, deadline=deadline)}
        finally:
            self._let_go(decision.nonce, spent=used)

    def _why_ask(self, decision: Decision, args: Mapping[str, str]) -> str | None:
        """為什麼要人按；照模式可以跑的，小幫手自己也要看得懂，YOLO 還要有人在。"""
        if decision.decided_by == DECIDED_BY_HELPER_PROMPT or args["reasons"]:
            return why_text(args["reasons"])
        if not self._from.following():
            return WHY_SWITCH
        if read_local_command(args["command"], args["input"]) is None:
            return WHY_UNREADABLE
        return WHY_AWAY if decision.decided_by == _YOLO and self._from.away() else None

    def _check(self, args: Mapping[str, str], runs: Runs) -> tuple[RunWindow, Grant]:
        """現在能不能跑，與名單上的那一筆。要讀磁碟的也看；不問 Touka。"""
        window = self._check_lease(args)
        grant = self._check_folder(args)
        place = self._place(grant, args)
        check_names(args["command"], place)
        self._check_closing()
        runs.check_room(place)
        self._check_program(grant, args)
        return window, grant

    def _check_same(self, request: RunRequest) -> None:
        """視窗打開之後停過、換過、收回過沒有：現在又好了也不算。短暫讀不到的不算停過。"""
        runs, until = self._from.runs, self._from.until
        if runs is None or runs.stops != request.stops:
            raise Refused("run_stopped")
        self._check_whose(request.args)
        window = until.look()
        # 只看次數的話，要等恢復的那一刻才知道停過
        if not window.going or window.cuts != request.window.cuts:
            raise Refused("run_paused")
        if until.cages.number(request.cage) != request.cage_number:
            raise Refused("run_folder_paused")

    def _start(self, request: RunRequest, window: RunWindow, runs: Runs, *, deadline: float) -> str:
        """向 Touka 確認，再看一次，開始。``window`` 是問之前看到的。"""
        job, args = request.job, request.args
        if not self._from.confirm(job.id, request.decision.nonce):
            raise Refused("run_not_confirmed")
        deadline = min(deadline, self._from.clock() + START_SECONDS)
        # 等 Touka 回答可能要半分鐘，人在這段時間做的事都算。要讀磁碟的先看；其他只讀
        # 記憶體的，恢復執行之前在鎖裡再看一次
        grant = self._check_folder(args)
        self._check_program(grant, args)
        asked = request.why is not None
        if asked:
            self._check_same(request)
        else:
            self._check_switch()
        self._check_closing()
        if self._check_lease(args) != window:
            raise Refused("run_paused")
        approved = Approved(
            job=job.id,
            lease=args["lease"],
            number=request.decision.nonce,
            cage=request.cage,
            cage_number=request.cage_number,
            window=window,
            stops=request.stops,
            folder=grant.path,
            place=self._place(grant, args),
            command=args["command"],
            given=args["input"],
            network=grant.network,
            deadline=deadline,
            details={
                "job": job.id,
                "folder": grant.path,
                "subfolder": args["subfolder"],
                "command": args["command"],
                "input": args["input"],
                "decided_by": (DECIDED_BY_HELPER_WINDOW if asked else request.decision.decided_by),
                "reasons": args["reasons"],
                "soul": args["soul"],
                "conversation": args["conversation"],
            },
            name=grant.name,
            # 不能問現在是哪一個：等 Touka 回答的時候可能剛好換掉
            pairing=self._from.sender(job.id),
        )

        def last_look() -> None:
            # 人按的不看開關：這一個就是他按的
            if not asked:
                self._check_switch()
            self._check_closing()
            if self._from.withdrawn(job.id):
                raise Refused("run_withdrawn")

        return runs.start(approved, last_look)

    def _place(self, grant: Grant, args: Mapping[str, str]) -> str:
        """要跑的位置：名單上那一筆的寫法，不是 Touka 送來的。"""
        return join(grant.path, *filter(None, args["subfolder"].split("/")))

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

    def _check_closing(self) -> None:
        if self._from.closing():
            raise Refused("helper_closing")

    def _check_stamp(self, job: Job, args: dict[str, str]) -> Decision:
        """章與誰決定的都對。"""
        key = self._from.key()
        if key is None:
            raise Refused("needs_new_pairing")
        if job.decision is None or not run_signature_ok(key, job.id, args, job.decision):
            raise Refused("bad_signature")
        return job.decision

    def _check_lease(self, args: Mapping[str, str]) -> RunWindow:
        # 先看能不能跑、再看是哪一個租約：中間換了租約，次數一定不同
        window = self._from.until.look()
        self._check_whose(args)
        if not window.allowed:
            raise Refused("run_paused")
        return window

    def _check_program(self, grant: Grant, args: Mapping[str, str]) -> None:
        """看得懂的，那個程式真的在、一路都不是連結；看不懂的人看過，交給 cmd。

        不是保證：看完到啟動之間，同一個籠子裡的程式換得掉。
        """
        words = read_local_command(args["command"], args["input"])
        if words is not None:
            names = [*filter(None, args["subfolder"].split("/")), *words[0].split("\\")[1:]]
            if not self._from.grants.has_program(grant, names):
                raise Refused("run_no_program")

    def _check_whose(self, args: Mapping[str, Any]) -> None:
        lease = self._from.lease()
        if lease is None:
            raise Refused("run_no_lease")
        if lease != (args["lease"], args["account"]):
            raise Refused("run_other_lease")

    def _check_folder(self, args: Mapping[str, str]) -> Grant:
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
        if "offline" in args and grant.network:
            # 審查員放行時以為它不能上網（ADR-0383）
            raise Refused("run_network_open")
        # 位置規則、籠子能用、根目錄的權限還是它的（讀磁碟）
        if not grants.is_usable(grant):
            raise Refused("run_folder_paused")
        if self._from.folder_now() is not None:
            raise Refused("run_touka_folder")
        return grant


def _texts(args: dict[str, Any]) -> dict[str, str]:
    """欄位一個不多、一個不少（可有可無的除外），全部是字串，各自的長度與格式都對。"""
    if set(args) - OPTIONAL_RUN_FIELDS != RUN_FIELDS or not all(
        isinstance(value, str) for value in args.values()
    ):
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
        or args.get("offline", RUN_OFFLINE) != RUN_OFFLINE
    ):
        raise Refused("bad_request")
    # 子資料夾：``a/b``，空的是資料夾本身
    for name in args["subfolder"].split("/") if args["subfolder"] else ():
        check_segment_syntax(name)
    return args

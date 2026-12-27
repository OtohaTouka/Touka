"""靈魂的程式：開始、停止、輸出、收乾淨（ADR-0353 PR 4c-2）。

能跑的一定停得掉，而且停止不等別人：

- **按停止**只拿這裡的鎖，當場結束每一個 Job；不碰租約與名單的鎖（別人可能拿著它們在等磁碟）。
- **停止的條件**（租約、Touka 的消息、Touka 資料夾、籠子被收回、主視窗不動了、太久沒有重看）都是
  別人發布的值，這裡只讀記憶體。兩條獨立的執行緒各自看、都能結束 Job，標記了就每一圈再結束一次，
  直到 Job 空。
- **收乾淨**另有一條執行緒：關掉小幫手自己的把手，找 Job 以外的，確定一個都不剩才拿掉紀錄。

鎖的順序：啟動鎖 → 這裡的鎖。這裡的鎖裡只讀記憶體、對 Job 的短呼叫，不寫磁碟。
"""

from __future__ import annotations

import collections
import contextlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, NamedTuple, Protocol

from touka_local.cage_launch import Order
from touka_local.errors import Refused
from touka_local.protocol import MAX_REPORTED_COMMAND_CHARS, MAX_REPORTED_ENDED

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from touka_local.cage_launch import Desks, Launched, Launcher
    from touka_local.cage_sweep import Swept
    from touka_local.run_records import CageRuns, RunLog
    from touka_local.run_until import RunUntil, RunWindow

logger = logging.getLogger(__name__)

MAX_RUNNING: Final = 4
MAX_PER_HOUR: Final = 120
MAX_OUTPUT_BYTES: Final = 8 * 1024 * 1024
KEPT_OUTPUTS: Final = 50
KEPT_OUTPUT_BYTES: Final = 64 * 1024 * 1024
# 一次給 Touka 的輸出；換成文字之後還在回報的上限內
OUTPUT_PART_BYTES: Final = 384 * 1024
_HOUR: Final = 3600.0
_READ_BYTES: Final = 64 * 1024
_READS_A_ROUND: Final = 64
_FOLLOW_SECONDS: Final = 0.1
_STOP_SECONDS: Final = 1.0
# 停止的那條執行緒這麼久沒動過，就不開新的
_STOPPER_LATE_SECONDS: Final = 5.0
# 跟著程式的那條看了這麼多圈（約 30 秒），停止那條都沒動過，就自己停
_STOPPER_GONE_ROUNDS: Final = 300
_LOOK_SECONDS: Final = 30.0
# 說了還沒停乾淨之後：乾淨了要快點解除
_LOOK_UNCLEAN_SECONDS: Final = 5.0
# 重看過一次可以再跑幾下（停止那條執行緒每秒一下，電腦睡著時不算）
_LOOK_LASTS_BEATS: Final = 90
# 主視窗這麼多下沒有動過，人就按不到停止
_WINDOW_LASTS_BEATS: Final = 120
# 停下來這麼久還看得到籠子的程式（或找不成）就說還沒停乾淨
_SETTLE_SECONDS: Final = 5.0
# 看不到程式、只剩 Windows 的記號：Windows 自己會晚幾秒才收（2026-12-18 量到 3 秒以上），等久一點
_TRACE_SECONDS: Final = 30.0
_SETTLE_STEP_SECONDS: Final = 0.2
# 同一個籠子的下一個程式，最多等上一個收乾淨這麼久
_WAIT_SECONDS: Final = 10.0
# 這次登入的視窗資源 Windows 最多給 65,536 個，全部的程式共用：快用完就停，不然人按不到停止
_MAX_SCREEN_OBJECTS: Final = 45_000
# 這麼多下問不到，就當成太多
_COUNT_LASTS_BEATS: Final = 10
# 按了停止這麼久 Job 還不空：核心的 I/O 收不完
_STUCK_SECONDS: Final = 30.0
# 剛好用 259 結束的，Windows 說它還在跑；Job 空了就知道不是
_LOOKS_ACTIVE: Final = 259

ENDED: Final = "ended"
NOT_STARTED: Final = "not_started"
STOPPED: Final = "stopped"
WITHDRAWN: Final = "withdrawn"
PAUSED: Final = "paused"
FOLDER: Final = "folder"
SCREEN: Final = "screen"
CROWDED: Final = "crowded"
UNWATCHED: Final = "unwatched"
# 開始之前就變了：回給 Touka 的代碼
_REFUSALS: Final = {
    STOPPED: "run_stopped",
    WITHDRAWN: "run_withdrawn",
    PAUSED: "run_paused",
    FOLDER: "run_folder_paused",
    CROWDED: "run_crowded",
}


@dataclass(frozen=True)
class Approved:
    """核對過的一件：核對那一刻看到的每一個值，之後拿來比，不重新問。"""

    job: str
    lease: str
    number: str
    cage: str
    cage_number: int
    window: RunWindow
    stops: int
    # 名單上那一筆的路徑，不是 Touka 送來的寫法
    folder: str
    place: str
    command: str
    given: str
    # 名單上那一筆能不能上網；關或開都會換籠子的號碼，恢復執行前比號碼就夠了
    network: bool
    # 超過就不跑（小幫手的時鐘）
    deadline: float
    # 寫進紀錄的其他欄位
    details: Mapping[str, str]
    # 名單上的名稱，與送來這件工作的配對：告訴 Touka 時用，不寫進紀錄
    name: str
    pairing: str


class Output(NamedTuple):
    """一段輸出，與這個程式現在的樣子。"""

    data: bytes
    running: bool
    code: int | None
    why: str
    cut: bool


class Unclean(NamedTuple):
    """還沒停乾淨的籠子，與看得到的程式名稱。"""

    cage: str
    programs: tuple[str, ...]


class Running(NamedTuple):
    """給主視窗列出來的一個：跑了幾秒、是不是正在停、是不是還沒開始（在等上一個收乾淨）。"""

    id: str
    command: str
    place: str
    seconds: float
    stopping: bool
    starting: bool = False


class JobApi(Protocol):
    """對 Job 與開好的程式要用的系統呼叫。"""

    def close(self, handle: int) -> None:
        """關把手。"""

    def end_job(self, job: int) -> None:
        """結束裡面全部的程式。"""

    def job_count(self, job: int) -> int:
        """裡面還有幾個。"""

    def job_members(self, job: int) -> frozenset[int]:
        """裡面的程序編號。"""

    def resume_thread(self, thread: int) -> None:
        """開始跑。"""

    def exit_code(self, process: int) -> int | None:
        """結束碼。"""

    def read(self, pipe: int, limit: int) -> bytes | None:
        """現在讀得到的輸出，不等。"""

    def screen_objects(self) -> int:
        """這次登入一共用了多少視窗資源。"""


@dataclass(frozen=True)
class RunTools:
    """開始、找、記要用的，與恢復執行之前最後要看的（全部只讀記憶體）。"""

    api: JobApi
    launcher: Launcher
    desks: Desks
    # 找一輪：（哪些籠子、還活著的 Job 裡的程序）
    sweep: Callable[[Iterable[str], Callable[[], frozenset[int]]], Swept]
    records: CageRuns
    log: RunLog
    until: RunUntil
    # 名單上全部的籠子，與這個資料夾現在能不能用（讀磁碟）
    cages: Callable[[], Iterable[str]]
    usable: Callable[[str], bool]
    # 要跑的位置現在在不在（讀磁碟），回真的那個寫法
    place: Callable[[str], str]


@dataclass(eq=False)
class _Run:
    id: str
    approved: Approved
    at: float
    # 建立還沒回來：只標記，不收尾
    starting: bool = True
    # 還在等同一個籠子的上一個收乾淨，什麼都還沒開
    waiting: bool = True
    job: int = 0
    handles: list[int] = field(default_factory=list)
    launched: Launched | None = None
    # 為什麼停；自己跑完是空的
    why: str = ""
    stopped_at: float = 0.0
    running: bool = True
    ended: float = 0.0
    # 真的恢復執行過：只有這種的輸出有人會來拿
    began: bool = False
    code: int | None = None
    output: bytearray = field(default_factory=bytearray)
    cut: bool = False
    # 上次重看是第幾下
    looked: float = 0.0
    # 跟著它的那條執行緒上次看到停止那條在什麼時候動過，之後又看了幾圈
    stopper_at: float | None = None
    rounds: int = 0
    wake: threading.Event = field(default_factory=threading.Event)


def _seen(run: _Run, until: float) -> dict[str, Any]:
    """告訴 Touka 的一個，跑了多久算到 ``until``。"""
    approved, details = run.approved, run.approved.details
    return {
        "job": approved.job,
        "run": run.id,
        "soul": details["soul"],
        "conversation": details["conversation"],
        "decided_by": details["decided_by"],
        "folder": approved.name,
        "subfolder": details["subfolder"],
        "command": approved.command[:MAX_REPORTED_COMMAND_CHARS],
        "seconds": int(until - run.at),
    }


class Runs:
    """全部的程式。``work`` 開兩條常駐的執行緒，在主視窗建好的最後一步叫。"""

    def __init__(
        self,
        tools: RunTools,
        *,
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        self._tools = tools
        self._api = tools.api
        self._until = tools.until
        self._records = tools.records
        self._clock = clock
        self._spawn = spawn
        # 開始、找程式、關桌面一次一個
        self._launching = threading.Lock()
        self._lock = threading.Lock()
        self._runs: dict[str, _Run] = {}
        self._starts: collections.deque[float] = collections.deque()
        # 每個籠子跑完過幾個（定期檢查用，ADR-0353 PR 4e）
        self._ended: collections.Counter[str] = collections.Counter()
        # 跑完的程式的權杖：收乾淨的時候關
        self._tokens: list[int] = []
        self._stops = 0
        # 停止那條執行緒醒著數了幾下（一秒一下），與主視窗上次動的時候是第幾下：電腦睡著的時間不算
        self._beats = 0.0
        self._window = 0.0
        self._crowded = False
        self._counted = 0.0
        self._stopper_at: float | None = None
        # 上一圈結束不了的原因
        self._not_ended: BaseException | None = None
        self._sweep = threading.Event()
        # 剛啟動：上次沒收乾淨的，找過一輪之前都算還在
        self._unclean: Mapping[str, tuple[str, ...]] = dict.fromkeys(tools.records.unsettled, ())
        # 停下來、還沒收乾淨的籠子，各從什麼時候開始等；這一輪找不找得成
        self._since: dict[str, float] = {}
        # 其中看得到程式或找不成的，各從什麼時候開始連續是這樣：一次沒看成不算
        self._seen: dict[str, float] = {}
        self._blind = False
        self._told: set[str] = set()

    def work(self) -> None:
        """開始對帳與收乾淨。"""
        self._spawn(lambda: self._forever("stopping", self.watch_once))
        self._sweep.set()
        self._spawn(lambda: self._forever("sweeping", self.settle_once))

    def _forever(self, what: str, work: Callable[[], None]) -> None:
        while True:
            self._guarded(what, work)

    def _guarded(self, what: str, work: Callable[[], None]) -> None:
        """出什麼錯（含記憶體不夠）都繼續；一直錯的只記第一次。"""
        try:
            work()
            self._told.discard(what)
        except Exception:
            # 記憶體不夠時連紀錄都可能寫不了：這條執行緒不能因此停下來
            with contextlib.suppress(Exception):
                if what not in self._told:
                    self._told.add(what)
                    logger.exception("%s the programs failed; trying again", what)

    # --- 給別人看的 ---

    @property
    def stops(self) -> int:
        """按過幾次全部停止；核對時最先記下。"""
        return self._stops

    def window_alive(self) -> None:
        """主視窗還在動，人按得到停止。每一輪叫一次。"""
        self._window = self._beats

    def count(self) -> int:
        """現在有幾個程式（啟動中與正在停的也算）。"""
        with self._lock:
            return len(self._active())

    def running(self) -> list[Running]:
        """現在的每一個程式，先開始的在前面。"""
        with self._lock:
            return [
                Running(
                    run.id,
                    run.approved.command,
                    run.approved.place,
                    self._clock() - run.at,
                    bool(run.why),
                    not run.began,
                )
                for run in self._active()
            ]

    def told_to(self, pairing: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """告訴 Touka 的（正在跑的、最近跑完的，新的在前）。只有這個配對送來的；不含輸入內容。"""
        with self._lock:
            now = self._clock()
            mine = [run for run in self._runs.values() if run.approved.pairing == pairing]
            running = [
                {**_seen(run, now), "stopping": bool(run.why), "starting": not run.began}
                for run in mine
                if run.running
            ]
            ended = [run for run in reversed(mine) if not run.running][:MAX_REPORTED_ENDED]
            recent = [
                {
                    **_seen(run, run.ended),
                    "code": run.code,
                    "why": run.why,
                    "ended_seconds_ago": int(now - run.ended),
                }
                for run in ended
            ]
        return running, recent

    def used(self, cage: str) -> tuple[bool, int]:
        """這個籠子裡現在有沒有程式，與跑完過幾個：很短的程式也數得到。"""
        with self._lock:
            return any(run.approved.cage == cage for run in self._active()), self._ended[cage]

    def at_rest(self) -> bool:
        """沒有程式，也沒有要收的：現在結束小幫手，不會留東西給下次。"""
        return not (self.count() or self._records.unsettled or self._records.station)

    def unclean(self) -> list[Unclean]:
        """還沒停乾淨的籠子。"""
        return [Unclean(cage, programs) for cage, programs in self._unclean.items()]

    def check_room(self, place: str) -> None:
        """現在收不收新的、要跑的位置在不在；真的佔位置在 ``start``。"""
        self._tools.place(place)
        self.check_new()

    def check_new(self) -> None:
        """現在收不收新的，不看要跑的位置。"""
        if self._unclean:
            raise Refused("run_not_stopped")
        if self._crowded:
            raise Refused("run_crowded")
        with self._lock:
            self._check_room()

    def _check_room(self) -> None:
        now = self._clock()
        while self._starts and now - self._starts[0] >= _HOUR:
            self._starts.popleft()
        if len(self._active()) >= MAX_RUNNING:
            raise Refused("run_too_many")
        if len(self._starts) >= MAX_PER_HOUR:
            raise Refused("run_too_often")

    def _active(self) -> list[_Run]:
        return [run for run in self._runs.values() if run.running]

    # --- 開始 ---

    def start(self, approved: Approved, last_look: Callable[[], None]) -> str:
        """照核對過的開始，回執行編號。``last_look`` 在恢復執行前的鎖裡叫：只能讀記憶體。"""
        run = _Run(secrets.token_urlsafe(16), approved, self._clock())
        with self._lock:
            self._check_room()
            self._starts.append(run.at)
            run.looked = self._beats
            self._runs[run.id] = run
        try:
            self._tools.log.start(approved.lease, approved.number, run.id, approved.details)
            # 先有人跟著它，才開程式
            self._spawn(lambda: self._follow(run))
        except BaseException as exc:
            with self._lock:
                del self._runs[run.id]
            self._tools.log.end(run.id, code=None, why=NOT_STARTED)
            if isinstance(exc, OSError):
                raise Refused("run_log_write") from exc
            if isinstance(exc, RuntimeError):
                raise Refused("helper_busy") from exc
            raise
        try:
            self._launch_when_clean(run, last_look)
        except OSError as exc:
            logger.exception("a program in a cage could not be started")
            raise Refused("run_failed") from exc
        finally:
            with self._lock:
                if run.starting:
                    self._mark(run, run.why or NOT_STARTED)
                    run.starting = False
            run.wake.set()
        return run.id

    def _launch_when_clean(self, run: _Run, last_look: Callable[[], None]) -> None:
        """同一個籠子的上一個收乾淨才開：一個接一個跑的話，躲起來的程式永遠不會被發現。"""
        deadline = min(run.approved.deadline, self._clock() + _WAIT_SECONDS)
        while True:
            with self._launching:
                if self._unclean or not self._settling(run.approved.cage):
                    return self._launch(run, last_look)
            with self._lock:
                why = run.why or self._why_stop(run)
            if why:
                raise Refused(_REFUSALS.get(why, "run_late"))
            if self._clock() >= deadline:
                raise Refused("run_settling")
            # 在等的那一個還沒停下來時，找一輪不會說要再找，也要隔一下
            if self._settle() or self._settling(run.approved.cage):
                time.sleep(_SETTLE_STEP_SECONDS)

    def _settling(self, cage: str) -> bool:
        """上一個還沒收乾淨，而且沒有別的照常在裡面跑（有的話分不出記號是誰的）。

        該停的還沒停下來也算：它可能還握著換號碼之前的能力，例如上網（ADR-0383）。
        """
        with self._lock:
            going = {
                run.approved.cage
                for run in self._active()
                if not (run.waiting or run.why or self._why_stop(run))
            }
        return cage in self._records.unsettled and cage not in going

    def _busy(self) -> set[str]:
        with self._lock:
            return {run.approved.cage for run in self._active() if not run.waiting}

    def _launch(self, run: _Run, last_look: Callable[[], None]) -> None:
        approved = run.approved
        if self._unclean:
            raise Refused("run_not_stopped")
        self._records.add(approved.cage)
        run.waiting = False

        def take(job: int) -> None:
            with self._lock:
                run.job = job

        # 收工作之後可能過了很久：等 Touka 回答、等上一個收乾淨
        place = self._tools.place(approved.place)
        order = Order(
            approved.cage,
            approved.folder,
            place,
            approved.command,
            approved.given,
            approved.network,
        )
        launched = self._tools.launcher.create(order, take)
        started = launched.started
        with self._lock:
            run.launched = launched
            run.handles = [started.process, started.thread, started.output]
            late = self._stopper_at is None or (
                self._clock() - self._stopper_at > _STOPPER_LATE_SECONDS
            )
            if late or self._clock() >= approved.deadline:
                raise Refused("run_late")
            why = run.why or self._why_stop(run)
            if why:
                raise Refused(_REFUSALS.get(why, "run_late"))
            last_look()
            self._api.resume_thread(started.thread)
            run.starting, run.began = False, True

    # --- 停止 ---

    def stop_all(self) -> None:
        """按了停止、小幫手要結束、配對或帳號失效：當場結束每一個，不等任何人。

        出錯也不往外丟：叫的人接著還要收回租約。沒結束成的由停止那條執行緒接著做。
        """
        with self._lock:
            self._stops += 1
        self._guarded("stopping all", self._end_where_needed)
        self._until.changed.set()

    def stop_one(self, *, run: str = "", job: str = "", why: str = STOPPED) -> str | None:
        """停一個，用執行編號或 Touka 的工作編號找；已經結束或沒有這個回 None。

        回它為什麼停的：先來的算，人剛按過就還是人。
        """
        with self._lock:
            found = [
                one for one in self._active() if one.id == run or (job and one.approved.job == job)
            ]
            for one in found:
                self._mark(one, why)
            return found[0].why if found else None

    def watch_once(self) -> None:
        """停止那條執行緒的一圈：有人停下來就馬上醒，不然每秒一次。"""
        self._until.changed.wait(_STOP_SECONDS)
        self._until.changed.clear()
        now = self._clock()
        if self._stopper_at is not None:
            # 一直被叫醒也照樣往前數；睡一覺起來只算一下
            self._beats += min(now - self._stopper_at, 1.0)
        self._stopper_at = now
        self._end_where_needed()
        self._guarded("ending", self._tell_not_ended)
        # 要問 Windows，可能會慢：排在結束之後。超過的話，跟著程式的那條馬上看得到
        self._guarded("counting the windows of", self._count_screen_objects)

    def _count_screen_objects(self) -> None:
        if self._beats - self._counted > _COUNT_LASTS_BEATS:
            self._crowded = True
        self._crowded = self._api.screen_objects() > _MAX_SCREEN_OBJECTS
        self._counted = self._beats

    def _tell_not_ended(self) -> None:
        failed, self._not_ended = self._not_ended, None
        if failed is not None:
            raise failed

    def _end_where_needed(self) -> None:
        with self._lock:
            for run in self._active():
                why = run.why or self._why_stop(run)
                if why:
                    self._mark(run, why)

    def _why_stop(self, run: _Run) -> str:
        approved = run.approved
        if self._stops != approved.stops:
            return STOPPED
        now, then = self._until.look(), approved.window
        if run.starting:
            # 還沒恢復執行：很短的暫停也算，重新送一次就好
            fine = now.allowed and now.stops == then.stops
        else:
            fine = now.going and now.cuts == then.cuts
        if not fine or self._beats - self._window > _WINDOW_LASTS_BEATS:
            return PAUSED
        if self._until.cages.number(approved.cage) != approved.cage_number:
            return FOLDER
        if self._crowded:
            return CROWDED
        return UNWATCHED if self._beats - run.looked > _LOOK_LASTS_BEATS else ""

    def _mark(self, run: _Run, why: str) -> None:
        """標記要停，並結束它的 Job。還在開子程式的，一次可能不夠：每一圈都會再叫。

        一個結束不了，別的照樣要結束，收尾也照樣要看它空了沒。
        """
        if not run.why:
            run.why, run.stopped_at = why, self._clock()
        if run.job:
            try:
                self._api.end_job(run.job)
            except (OSError, MemoryError) as exc:
                # 這裡拿著鎖，不能寫紀錄檔：停止那條執行緒放掉鎖再寫
                self._not_ended = exc

    # --- 跟著一個程式 ---

    def _follow(self, run: _Run) -> None:
        while run.running:
            run.wake.wait(_FOLLOW_SECONDS)
            run.wake.clear()
            self._guarded(f"following {run.id}", lambda: self._step(run))

    def _step(self, run: _Run) -> None:
        with self._lock:
            if run.starting:
                return
            if run.stopper_at != self._stopper_at:
                run.stopper_at, run.rounds = self._stopper_at, 0
            run.rounds += 1
            why = run.why or self._why_stop(run)
            if why or run.rounds > _STOPPER_GONE_ROUNDS:
                self._mark(run, why or UNWATCHED)
            # 根程式先走、背景還在的，也算在跑
            empty = not run.job or self._api.job_count(run.job) == 0
        self._read(run)
        if empty:
            self._finish(run)

    def _read(self, run: _Run) -> None:
        """管線照樣讀完，程式才不會卡住；超過上限的只記「被截斷」。"""
        if run.launched is None:
            return
        pipe = run.launched.started.output
        for _ in range(_READS_A_ROUND):
            data = self._api.read(pipe, _READ_BYTES)
            if not data:
                return
            room = MAX_OUTPUT_BYTES - len(run.output)
            run.output += data[:room]
            run.cut = run.cut or len(data) > room

    def _finish(self, run: _Run) -> None:
        """Job 空了。"""
        if run.launched is not None:
            code = self._api.exit_code(run.launched.started.process)
            run.code = _LOOKS_ACTIVE if code is None else code
        why = run.why or ENDED
        self._tools.log.end(run.id, code=run.code, why=why)
        with self._lock:
            # 先算結束：把手關了之後，不能再有人拿來問
            run.why, run.running, run.ended = why, False, self._clock()
            self._ended[run.approved.cage] += 1
            for handle in filter(None, (*run.handles, run.job)):
                self._api.close(handle)
            if run.launched is not None:
                self._tokens.append(run.launched.token)
            # 照跑完的順序留，不是開始的順序
            del self._runs[run.id]
            if run.began:
                self._runs[run.id] = run
            self._forget_old()
        self._sweep.set()

    def _forget_old(self) -> None:
        """跑完的只留最近幾份輸出。"""
        done = [run for run in self._runs.values() if not run.running]
        size = sum(len(run.output) for run in done)
        for run in done:
            if len(done) <= KEPT_OUTPUTS and size <= KEPT_OUTPUT_BYTES:
                return
            size -= len(run.output)
            done = done[1:]
            del self._runs[run.id]

    # --- 輸出 ---

    def output(self, run: str, start: int, lease: str) -> Output:
        """從 ``start`` 起的一段；別的租約的不給。"""
        with self._lock:
            found = self._runs.get(run)
        if found is None or found.approved.lease != lease:
            raise Refused("run_unknown")
        # 先看跑完了沒再拿輸出：反過來會漏掉最後一段
        running = found.running
        data = bytes(found.output[start : start + OUTPUT_PART_BYTES])
        code, why = (None, "") if running else (found.code, found.why)
        return Output(data, running, code, why, found.cut)

    # --- 收乾淨 ---

    def settle_once(self) -> None:
        """收乾淨那條執行緒的一圈：有程式跑完就馬上醒，不然每 30 秒（還沒停乾淨時 5 秒）一次。"""
        self._sweep.wait(_LOOK_UNCLEAN_SECONDS if self._unclean else _LOOK_SECONDS)
        self._sweep.clear()
        self._look_again()
        self._records.save_again()
        began, waited = self._clock(), 0.0
        while self._settle():
            waited = self._clock() - began
            if waited >= _TRACE_SECONDS + _SETTLE_SECONDS:
                # 一直有新的停下來：先回去重看正在跑的
                break
            self._sweep.wait(_SETTLE_STEP_SECONDS if waited < _SETTLE_SECONDS else _STOP_SECONDS)
            self._sweep.clear()
        if waited >= _SETTLE_SECONDS:
            # 這一圈等了很久：正在跑的馬上再看一次，不再等 30 秒
            self._sweep.set()
        # 磁碟可能卡住：找完才寫
        self._tools.log.save_again()

    def _look_again(self) -> None:
        """正在跑的再看一次：桌面、迴環豁免、資料夾還能不能用。"""
        with self._lock:
            running = [run for run in self._active() if not run.starting]
        for run in running:
            # 一個看不成，別的照樣看
            self._guarded(f"looking at {run.id}", lambda one=run: self._look_at(one))

    def _look_at(self, run: _Run) -> None:
        """碰得到使用者的畫面就馬上停。資料夾讀不到可能只是一下子：不續，期限到了自己停。"""
        # 看的時候，別的執行緒不能把它的權杖與桌面收掉
        with self._launching:
            with self._lock:
                if run.launched is None or not run.running:
                    return
                beat = self._beats
            fine = self._tools.launcher.look_again(run.launched) is None
        usable = fine and self._tools.usable(run.approved.folder)
        with self._lock:
            if usable:
                run.looked = beat
            elif not fine and run.running:
                self._mark(run, SCREEN)

    def _settle(self) -> bool:
        """找一輪，乾淨的拿掉紀錄。回傳要不要等一下再找。"""
        with self._launching:
            busy = self._busy()
            with self._lock:
                tokens, self._tokens = self._tokens, []
                stuck = {
                    run.approved.cage
                    for run in self._active()
                    if run.why and self._clock() - run.stopped_at > _STUCK_SECONDS
                }
            for token in tokens:
                self._api.close(token)
            waiting = self._records.unsettled - busy
            # 還有別的在跑的籠子也要找：逃出去的照樣結束，只是它乾不乾淨要等停下來才看得出來
            left = self._still_there(waiting) if self._records.unsettled else {}
            now = self._clock()
            self._since = {cage: self._since.get(cage, now) for cage in left}
            seen = [cage for cage, programs in left.items() if programs or self._blind]
            self._seen = {cage: self._seen.get(cage, now) for cage in seen}
            self._unclean = dict.fromkeys(stuck, ()) | {
                cage: programs
                for cage, programs in left.items()
                if cage in self._unclean
                or now - self._since[cage] >= _TRACE_SECONDS
                or now - self._seen.get(cage, now) >= _SETTLE_SECONDS
            }
            if waiting - left.keys():
                self._records.settle(waiting - left.keys())
            self._guarded("tidying after", lambda: self._tools.desks.leave(busy))
            return bool(left.keys() - self._unclean.keys())

    def _still_there(self, waiting: frozenset[str]) -> Mapping[str, tuple[str, ...]]:
        """哪些籠子還有程式。找不成的照還在算。"""
        left: Mapping[str, tuple[str, ...]] = dict.fromkeys(waiting, ())
        self._blind = True

        def look() -> None:
            nonlocal left
            everyone = self._records.unsettled.union(self._tools.cages())
            still = self._tools.sweep(everyone, self._members).still
            left = {cage: programs for cage, programs in still.items() if cage in waiting}
            self._blind = False

        self._guarded("looking for", look)
        return left

    def _members(self) -> frozenset[int]:
        with self._lock:
            jobs = [run.job for run in self._active() if run.job]
            return frozenset().union(*(self._api.job_members(job) for job in jobs))

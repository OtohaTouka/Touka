"""靈魂的程式怎麼開始、停止、收乾淨（ADR-0353 PR 4c-2）。程式、Job、籠子都是假的。

最重要的一條：不管誰卡住、誰出錯，按了停止就停得掉。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.local_bridge import LocalRunEnded, LocalRunSeen
from touka_local import runs as runs_module
from touka_local.cage_launch import Launched, Order, Started
from touka_local.cage_sweep import Swept
from touka_local.errors import Refused
from touka_local.protocol import (
    MAX_REPORTED_COMMAND_CHARS,
    RUN_ENDED_FIELDS,
    RUN_SEEN_FIELDS,
)
from touka_local.run_records import CAGE_RUNS_FILE, RUNS_FOLDER, CageRuns, RunLog
from touka_local.run_until import HOLD_SECONDS, RunUntil
from touka_local.runs import Approved, Running, Runs, RunTools

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

ONE, TWO = "Touka.Cage." + "1" * 32, "Touka.Cage." + "2" * 32
FOLDER, LEASE = "D:\\AI\\ComfyUI", "L" * 22


@dataclass
class _Job:
    """``alive`` 是裡面的程序；``tough`` 是還要結束幾次才會空。"""

    cage: str
    alive: set[int]
    tough: int = 0
    out: bytearray = field(default_factory=bytearray)
    code: int | None = None
    running: bool = False


class FakeWindows:
    """Job、開程式、找程式三樣放在一起：互相看得到。"""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.jobs: dict[int, _Job] = {}
        self.open: dict[int, int] = {}
        self.next = 100
        # 逃到 Job 外面、還活著的籠子
        self.escaped: dict[str, tuple[str, ...]] = {}
        self.during: Callable[[], None] = lambda: None
        self.problem: str | None = None
        self.tough = 0
        self.swept: list[set[str]] = []
        self.desks: list[set[str]] = []
        self.ended: list[int] = []
        # 結束不了的 Job、看不成的權杖、找不成
        self.broken: set[int] = set()
        self.blind = False
        self.stiff = False
        self.objects = 8_000
        self.orders: list[Order] = []
        # 重看一個程式的時候
        self.looking: Callable[[int], None] = lambda _job: None

    def _handle(self, job: int) -> int:
        self.next += 1
        self.open[self.next] = job
        return self.next

    # 開程式
    def create(self, order: Order, take_job: Callable[[int], None]) -> Launched:
        self.next += 1
        job = self.next
        self.open[job] = job
        self.jobs[job] = _Job(order.cage, set())
        self.orders.append(order)
        take_job(job)
        self.jobs[job].alive.add(job * 10)
        self.jobs[job].tough = self.tough
        self.during()
        started = Started(*(self._handle(job) for _ in range(3)), job * 10)
        return Launched(started, self._handle(job), 1, "sid")

    def look_again(self, launched: Launched) -> str | None:
        assert launched.token in self.open
        self.looking(self.open[launched.token])
        if self.open[launched.token] in self.broken:
            raise OSError(5, "denied")
        return self.problem

    # Job
    def close(self, handle: int) -> None:
        del self.open[handle]

    def end_job(self, job: int) -> None:
        assert job in self.open
        self.ended.append(job)
        if job in self.broken:
            raise OSError(5, "denied")
        one = self.jobs[job]
        if one.tough:
            one.tough -= 1
        else:
            one.alive.clear()
            one.code = 1

    def job_count(self, job: int) -> int:
        return len(self.jobs[job].alive)

    def job_members(self, job: int) -> frozenset[int]:
        return frozenset(self.jobs[job].alive)

    def screen_objects(self) -> int:
        if self.objects < 0:
            raise OSError(5, "denied")
        return self.objects

    def resume_thread(self, thread: int) -> None:
        self.jobs[self.open[thread]].running = True

    def exit_code(self, process: int) -> int | None:
        return self.jobs[self.open[process]].code

    def read(self, pipe: int, limit: int) -> bytes | None:
        out = self.jobs[self.open[pipe]].out
        data = bytes(out[:limit])
        del out[:limit]
        return data

    # 找一輪
    def sweep(self, cages: Iterable[str], members: Callable[[], frozenset[int]]) -> Swept:
        members()
        self.clock.now += 0.2
        if self.blind:
            raise OSError(5, "denied")
        wanted = set(cages)
        self.swept.append(wanted)
        # 小幫手自己還拿著把手的，也算還活著
        held = {self.jobs[job].cage for job in self.open.values()}
        still = dict.fromkeys(held & wanted, ()) | {
            cage: programs for cage, programs in self.escaped.items() if cage in wanted
        }
        return Swept(still)

    def leave(self, in_use: set[str]) -> None:
        if self.stiff:
            raise OSError(5, "denied")
        self.desks.append(set(in_use))


class World:
    def __init__(self, tmp_path: Path, clock: Any) -> None:
        self.clock = clock
        self.folder = tmp_path
        self.windows = FakeWindows(clock)
        self.until = RunUntil(mono=clock, wall=clock)
        for cell in (self.until.lease, self.until.contact, self.until.folder):
            cell.allow_for(1e9)
        self.until.cages.refresh(lambda: [ONE, TWO])
        self.until.changed.clear()
        self.usable: Callable[[], bool] = lambda: True
        # 要跑的位置現在在不在
        self.gone: set[str] = set()
        self.spawned: list[Callable[[], None]] = []
        self.records = CageRuns(tmp_path / CAGE_RUNS_FILE, lambda: ())
        self.log = RunLog(tmp_path / RUNS_FOLDER, wall=clock)
        self.made = 0
        self.runs = self.another()

    def another(self) -> Runs:
        windows: Any = self.windows
        runs = Runs(
            RunTools(
                api=windows,
                launcher=windows,
                desks=windows,
                sweep=windows.sweep,
                records=self.records,
                log=self.log,
                until=self.until,
                cages=lambda: [ONE, TWO],
                usable=lambda _folder: self.usable(),
                place=self.place,
            ),
            clock=self.clock,
            spawn=self.spawned.append,
        )
        runs.watch_once()
        return runs

    def place(self, path: str) -> str:
        if path in self.gone:
            raise Refused("run_no_subfolder")
        return path.upper()

    def approved(self, cage: str = ONE, **changes: Any) -> Approved:
        self.made += 1
        number = self.until.cages.number(cage)
        assert number is not None
        made = Approved(
            job=f"job-{self.made}",
            lease=LEASE,
            number=f"n{self.made}",
            cage=cage,
            cage_number=number,
            window=self.until.look(),
            stops=self.runs.stops,
            folder=FOLDER,
            place=FOLDER,
            command="python -V",
            given="1\n",
            network=True,
            deadline=self.clock() + 60,
            details={
                "job": f"job-{self.made}",
                "subfolder": "out/one",
                "command": "python -V",
                "input": "secret words",
                "decided_by": "auto_review",
                "soul": "soul",
                "conversation": "c-1",
            },
            name="ComfyUI",
            pairing="fp-1",
        )
        return replace(made, **changes)

    def start(self, cage: str = ONE, **changes: Any) -> str:
        return self.runs.start(self.approved(cage, **changes), lambda: None)

    def job(self, run: str) -> _Job:
        """這個執行的 Job（還沒收掉之前）。"""
        return self.windows.jobs[self.runs._runs[run].job]

    def step(self) -> None:
        """跟著每個程式的執行緒各走一圈。"""
        for run in list(self.runs._runs.values()):
            if run.running:
                self.runs._step(run)

    def tick(self) -> None:
        """過了一秒，停止那條執行緒數一下。"""
        self.clock.now += 1
        self.runs.watch_once()

    def beat(self) -> None:
        """主視窗也還在動。"""
        self.tick()
        self.runs.window_alive()

    def ends(self) -> list[tuple[str, object]]:
        rows = [
            json.loads(line)
            for file in (self.folder / RUNS_FOLDER).iterdir()
            for line in file.read_text(encoding="utf-8").splitlines()
        ]
        return [(row["why"], row["code"]) for row in rows if row["is"] == "end"]


@pytest.fixture
def world(tmp_path: Path, clock: Any, monkeypatch: pytest.MonkeyPatch) -> World:
    waits = "_STOP_SECONDS _LOOK_SECONDS _LOOK_UNCLEAN_SECONDS _SETTLE_STEP_SECONDS _FOLLOW_SECONDS"
    for name in waits.split(" "):
        monkeypatch.setattr(runs_module, name, 0)
    return World(tmp_path, clock)


def _refused(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


# --- 從頭到尾 ---


def test_a_program_runs_and_everything_is_put_away(world: World) -> None:
    run = world.start()
    assert world.job(run).running
    assert world.records.unsettled == {ONE}
    assert world.runs.count() == 1
    world.job(run).out += b"hello"
    world.step()
    assert world.runs.output(run, 0, LEASE) == (b"hello", True, None, "", False)
    job = world.job(run)
    job.out += b" world"
    job.alive.clear()
    job.code = 3
    world.step()
    assert world.runs.output(run, 5, LEASE) == (b" world", False, 3, "ended", False)
    assert world.ends() == [("ended", 3)]
    assert world.runs.count() == 0
    world.runs.settle_once()
    assert world.records.unsettled == frozenset()
    assert world.windows.open == {}
    assert world.windows.desks[-1] == set()
    assert world.windows.ended == []


def test_the_window_can_list_what_is_running(world: World) -> None:
    first = world.start(command="python a.py", place="D:\\AI\\x")
    world.clock.now += 65
    world.runs.watch_once()
    second = world.start(TWO)
    world.runs.stop_one(run=second)
    assert world.runs.running() == [
        Running(first, "python a.py", "D:\\AI\\x", 65, stopping=False),
        Running(second, "python -V", FOLDER, 0, stopping=True),
    ]
    world.step()
    assert [one.id for one in world.runs.running()] == [first]


# --- 告訴 Touka 的（ADR-0353 PR 7a） ---


def _ended(world: World, code: int = 0, **changes: Any) -> str:
    run = world.start(**changes)
    world.job(run).alive.clear()
    world.job(run).code = code
    world.step()
    world.runs.settle_once()
    return run


def test_touka_is_told_what_runs_and_what_ended(world: World) -> None:
    ended = _ended(world, 3221225477)
    world.clock.now += 40
    world.runs.watch_once()
    began = world.clock.now
    run = world.start()
    world.clock.now += 2.9
    running, recent = world.runs.told_to("fp-1")
    same = {
        "soul": "soul",
        "conversation": "c-1",
        "decided_by": "auto_review",
        "folder": "ComfyUI",
        "subfolder": "out/one",
        "command": "python -V",
    }
    going = {"stopping": False, "starting": False}
    assert running == [{"job": "job-2", "run": run, **same, "seconds": 2, **going}]
    assert set(running[0]) == RUN_SEEN_FIELDS
    (old,) = recent
    assert set(old) == RUN_ENDED_FIELDS
    LocalRunSeen.model_validate(running[0])
    LocalRunEnded.model_validate(old)
    assert (old["run"], old["code"], old["why"]) == (ended, 3221225477, "ended")
    assert 40 <= old["ended_seconds_ago"] <= world.clock.now - began + 41
    assert old["seconds"] == 0, "跑了多久算到結束為止"
    world.runs.stop_one(run=run)
    assert world.runs.told_to("fp-1")[0][0]["stopping"] is True


def test_one_that_has_not_started_is_told_as_such(world: World, monkeypatch: Any) -> None:
    """在等同一個資料夾的上一個收乾淨：列得出來、停得掉，但不能說已經在跑。"""
    seen: list[tuple[bool, bool]] = []
    create = world.windows.create

    def look(*given: Any) -> Any:
        ((told,), _done) = world.runs.told_to("fp-1")
        seen.append((world.runs.running()[0].starting, told["starting"]))
        return create(*given) if given else None

    monkeypatch.setattr(world.windows, "create", look)
    world.start()
    look()
    assert seen == [(True, True), (False, False)]


def test_one_that_could_not_start_never_says_it_ran(world: World, monkeypatch: Any) -> None:
    """沒開成、還在收尾的那一下也不說「跑了幾秒」。"""

    def full(*_given: Any) -> None:
        raise OSError(28, "disk full")

    monkeypatch.setattr(world.windows, "create", full)
    with pytest.raises(Refused):
        world.start()
    ((told,), _done) = world.runs.told_to("fp-1")
    assert (world.runs.running()[0].starting, told["starting"]) == (True, True)


def test_only_the_last_ones_are_told_and_the_newest_comes_first(world: World) -> None:
    done = [_ended(world) for _ in range(12)]
    assert [one["run"] for one in world.runs.told_to("fp-1")[1]] == done[:1:-1]


def test_another_pairing_is_told_nothing(world: World) -> None:
    """換了配對的 Touka 看不到上一個人跑過什麼，正在停的也一樣；換回來的看得到。"""
    _ended(world)
    world.start()
    world.runs.stop_all()
    assert world.runs.told_to("fp-2") == ([], [])
    running, recent = world.runs.told_to("fp-1")
    assert (len(running), len(recent)) == (1, 1)


def test_a_program_of_an_unknown_pairing_is_told_to_nobody(world: World) -> None:
    world.start(pairing="")
    assert world.runs.told_to("fp-1") == ([], [])


def test_a_long_command_is_cut_only_after_what_touka_reads(world: World) -> None:
    """Touka 要看得出「後面還有」才遮得掉切到一半的金鑰，所以多送一個字。"""
    world.start(command="x" * 4500)
    ((told,), _recent) = world.runs.told_to("fp-1")
    assert told["command"] == "x" * MAX_REPORTED_COMMAND_CHARS
    assert MAX_REPORTED_COMMAND_CHARS == 4001


def test_what_never_began_is_not_told(world: World) -> None:
    world.windows.during = world.runs.stop_all
    assert _refused(world.start) == "run_stopped"
    world.step()
    assert world.runs.told_to("fp-1") == ([], [])


def test_why_nothing_new_may_start_has_a_code(world: World) -> None:
    world.runs.check_new()
    for _ in range(4):
        world.start()
    assert _refused(world.runs.check_new) == "run_too_many"


def test_the_check_is_told_what_runs_and_how_many_have_ended(world: World) -> None:
    """定期檢查問的（ADR-0353 PR 4e）：每個籠子各算各的，停掉的也算跑完。"""
    run = world.start()
    assert (world.runs.used(ONE), world.runs.used(TWO)) == ((True, 0), (False, 0))
    world.runs.stop_one(run=run)
    world.step()
    assert (world.runs.used(ONE), world.runs.used(TWO)) == ((False, 1), (False, 0))


def test_it_is_written_down_before_anything_starts(world: World) -> None:
    seen = []

    def look() -> None:
        lines = (world.folder / RUNS_FOLDER / f"{LEASE}.jsonl").read_text(encoding="utf-8")
        cages = json.loads((world.folder / CAGE_RUNS_FILE).read_text(encoding="utf-8"))["cages"]
        seen.append((json.loads(lines)["number"], cages))

    world.windows.during = look
    world.start()
    assert seen == [("n1", [ONE])]


def test_the_first_program_is_gone_but_another_is_left(world: World) -> None:
    """``start /b`` 之類留在背景的：還在跑，也停得掉。"""
    run = world.start()
    job = world.job(run)
    job.code = 0
    job.alive = {77}
    world.step()
    assert world.runs.count() == 1
    world.runs.stop_all()
    world.step()
    assert world.runs.count() == 0
    assert world.ends() == [("stopped", 1)]


def test_the_exit_code_that_looks_like_still_running(world: World) -> None:
    run = world.start()
    world.job(run).alive.clear()
    world.step()
    assert world.runs.output(run, 0, LEASE).code == 259


# --- 停止 ---


def test_stop_ends_every_program_right_then(world: World) -> None:
    first, second = world.start(), world.start(TWO)
    jobs = [world.job(first), world.job(second)]
    world.runs.stop_all()
    assert [job.alive for job in jobs] == [set(), set()]
    world.step()
    assert world.ends() == [("stopped", 1), ("stopped", 1)]


@pytest.mark.parametrize(
    ("what", "why"),
    [
        (lambda w: w.until.lease.stop(), "paused"),
        (lambda w: w.until.folder.stop(), "paused"),
        (lambda w: setattr(w.runs, "_beats", 121), "paused"),
        (lambda w: (w.until.contact.stop(), w.until.contact.allow_for(600)), "paused"),
        (lambda w: w.until.cages.withdraw([ONE]), "folder"),
        (
            lambda w: (
                w.until.cages.refresh(lambda: [TWO]),
                w.until.cages.refresh(lambda: [ONE, TWO]),
            ),
            "folder",
        ),
    ],
)
@pytest.mark.parametrize("who", ["stopper", "follower"])
def test_either_thread_alone_notices(
    world: World, what: Callable[[World], object], why: str, who: str
) -> None:
    """兩條執行緒各看各的：一條死了，另一條照樣停。很短的暫停也算。"""
    run = world.start()
    job = world.job(run)
    what(world)
    (world.runs.watch_once if who == "stopper" else world.step)()
    assert job.alive == set()
    world.step()
    assert world.ends() == [(why, 1)]


@pytest.mark.parametrize("who", ["stopper", "follower"])
def test_a_hold_does_not_stop_what_is_already_running(world: World, who: str) -> None:
    """Touka 剛重開、資料夾正在重看（PR 4d）：等它連回來；兩分鐘沒恢復才停。"""
    look = world.runs.watch_once if who == "stopper" else world.step
    run = world.start()
    job = world.job(run)
    world.until.contact.hold()
    look()
    assert job.alive
    assert _refused(world.start) == "run_paused"
    world.until.contact.allow_for(600)
    look()
    assert job.alive
    world.until.folder.hold()
    world.clock.now += HOLD_SECONDS
    look()
    assert job.alive == set()
    world.step()
    assert ("paused", 1) in world.ends()


def test_a_hold_that_is_already_over_still_stops_one_about_to_start(world: World) -> None:
    """還沒恢復執行的照舊嚴格：核對與恢復之間暫停過又好了，也不跑。"""

    def blink() -> None:
        world.until.contact.hold()
        world.until.contact.allow_for(600)

    world.windows.during = blink
    assert _refused(world.start) == "run_paused"


def test_the_first_reason_is_the_one_that_is_told(world: World) -> None:
    world.start()
    world.until.cages.withdraw([ONE])
    world.runs.watch_once()
    world.until.lease.stop()
    world.runs.stop_all()
    world.runs.stop_one(job="job-1", why="withdrawn")
    world.step()
    assert world.ends() == [("folder", 1)]


def test_one_cage_taken_back_leaves_the_other_running(world: World) -> None:
    mine, other = world.start(), world.start(TWO)
    ended, left = world.job(mine), world.job(other)
    world.until.cages.withdraw([ONE])
    world.runs.watch_once()
    assert ended.alive == set()
    assert left.alive


def test_it_is_ended_again_until_nothing_is_left(world: World) -> None:
    """一直開子程式的：一次不夠。"""
    world.windows.tough = 3
    run = world.start()
    job = world.job(run)
    world.runs.stop_all()
    assert job.alive
    for _ in range(2):
        world.runs.watch_once()
    assert job.alive
    world.step()
    assert job.alive == set()


def test_one_run_is_stopped_by_either_number(world: World) -> None:
    first, second = world.start(), world.start()
    assert world.runs.stop_one(run=first) == "stopped"
    # 還沒收完，Touka 也叫停：先來的算
    assert world.runs.stop_one(run=first, why="withdrawn") == "stopped"
    assert world.job(first).alive == set()
    assert world.job(second).alive
    assert world.runs.stop_one(job="job-2", why="withdrawn") == "withdrawn"
    assert world.job(second).alive == set()
    world.step()
    assert world.ends() == [("stopped", 1), ("withdrawn", 1)]
    for run in (first, "nothing", ""):
        assert world.runs.stop_one(run=run) is None
    assert world.runs.stop_one() is None


def test_not_being_looked_at_for_too_long_stops_it(world: World) -> None:
    """收乾淨的那條執行緒卡住（斷線的網路磁碟）：桌面沒人看，時間到就停。電腦睡著時不算。"""
    run = world.start()
    job = world.job(run)
    for _ in range(60):
        world.beat()
    world.runs.settle_once()
    for _ in range(90):
        world.beat()
    assert job.alive
    world.beat()
    world.step()
    assert world.ends() == [("unwatched", 1)]


def test_it_stops_when_nobody_counts_any_more(world: World) -> None:
    """停止那條執行緒自己卡住（寫紀錄檔時磁碟沒回應）：下數不動了，跟著的那條自己停。"""
    run = world.start()
    job = world.job(run)
    for _ in range(2):
        for _ in range(300):
            world.step()
        world.beat()
    assert job.alive
    for _ in range(301):
        world.step()
    assert job.alive == set()
    assert world.ends() == [("unwatched", 1)]


def test_being_woken_all_the_time_does_not_stop_the_count(world: World) -> None:
    """Touka 一直換掛載位置，停止那條一直被叫醒：照樣算得出太久沒重看（資安審查 LOW 1）。"""
    run = world.start()
    job = world.job(run)
    for _ in range(910):
        world.until.changed.set()
        world.clock.now += 0.1
        world.runs.watch_once()
        world.runs.window_alive()
    assert job.alive == set()
    world.step()
    assert world.ends() == [("unwatched", 1)]


def test_using_up_the_windows_of_the_session_stops_it(world: World) -> None:
    """視窗資源全部的程式共用：用完的話系統匣選單開不出來，人按不到停止（資安審查 M3）。"""
    run = world.start()
    job = world.job(run)
    for objects in (45_000, -1):
        world.windows.objects = objects
        world.tick()
        assert job.alive
    world.windows.objects = 45_001
    world.tick()
    # 問不到的時候照上一次的
    world.windows.objects = -1
    world.tick()
    assert job.alive == set()
    world.step()
    assert world.ends() == [("crowded", 1)]
    assert _refused(lambda: world.runs.check_room(FOLDER)) == "run_crowded"
    assert _refused(world.start) == "run_crowded"
    world.step()
    world.windows.objects = 8_000
    world.tick()
    world.start()


def test_not_knowing_the_windows_of_the_session_for_long_stops_it(world: World) -> None:
    """快用完的時候可能剛好問不到：一兩次不算，問不到 10 秒就當成太多。"""
    run = world.start()
    job = world.job(run)
    world.windows.objects = -1
    for _ in range(10):
        world.tick()
        assert job.alive
    world.tick()
    world.tick()
    assert job.alive == set()
    world.step()
    assert world.ends() == [("crowded", 1)]
    assert _refused(world.start) == "run_crowded"
    world.step()
    world.windows.objects = 8_000
    world.tick()
    world.start()


def test_counting_that_works_never_looks_like_too_many(world: World, monkeypatch: Any) -> None:
    """跑很久、每次都問得到：問的那一刻也不能是「太多」，跟著程式的那條看到就會停掉它。"""
    run = world.start()
    seen: list[bool] = []

    def count() -> int:
        seen.append(world.runs._crowded)
        return 8_000

    monkeypatch.setattr(world.windows, "screen_objects", count)
    for _ in range(15):
        world.tick()
    assert (len(seen), any(seen)) == (15, False)
    assert world.job(run).alive


def test_reaching_the_screen_stops_it_at_once(world: World) -> None:
    run = world.start()
    job = world.job(run)
    world.windows.problem = "default desktop"
    world.runs.settle_once()
    assert job.alive == set()
    world.step()
    assert world.ends() == [("screen", 1)]


def test_a_folder_that_cannot_be_read_for_a_moment_does_not_stop_it(world: World) -> None:
    """防毒占住一下：不停也不續。一直讀不到才停。"""
    run = world.start()
    job = world.job(run)
    for usable in (False, True, False):
        world.usable = lambda now=usable: now
        for _ in range(40):
            world.beat()
        world.runs.settle_once()
    for _ in range(50):
        world.beat()
    assert job.alive
    world.beat()
    assert job.alive == set()


def test_sleeping_for_a_few_minutes_does_not_stop_it(world: World) -> None:
    """電腦睡三分鐘：主視窗沒有機會動，不是卡住。醒著兩分鐘沒動才算（DEV-B M2）。"""
    world.runs.window_alive()
    run = world.start()
    job = world.job(run)
    world.clock.now += 180
    for _ in range(120):
        world.tick()
        world.runs.settle_once()
    assert job.alive
    world.tick()
    world.step()
    assert world.ends() == [("paused", 1)]
    assert _refused(world.start) == "run_paused"
    world.runs.window_alive()
    world.start()


# --- 別人卡住、出錯 ---


def _in_thread(work: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def _finishes(work: Callable[[], object]) -> bool:
    thread = _in_thread(work)
    thread.join(10)
    return not thread.is_alive()


def test_stop_does_not_wait_for_someone_starting_another(world: World) -> None:
    """建立程式卡住、拿著啟動鎖：在跑的照樣馬上停；卡住的那一個回來之後也不會跑。"""
    run = world.start()
    job = world.job(run)
    stuck, go_on, outcome = threading.Event(), threading.Event(), []
    world.windows.during = lambda: (stuck.set(), go_on.wait(20))
    late = world.approved(TWO)

    def second() -> None:
        outcome.append(_refused(lambda: world.runs.start(late, lambda: None)))

    thread = _in_thread(second)
    try:
        assert stuck.wait(10)
        assert _finishes(world.runs.stop_all)
        assert job.alive == set()
        # 還在建立的：只標記，把手不能先關掉
        world.step()
        (other,) = [r for r in world.runs._runs.values() if r.running]
        assert other.job in world.windows.open
    finally:
        go_on.set()
        thread.join(10)
    assert outcome == ["run_stopped"]
    assert not world.windows.jobs[other.job].running
    world.step()
    assert world.runs.count() == 0


def test_stop_does_not_wait_for_the_sweep(world: World) -> None:
    run = world.start()
    job = world.job(run)
    stuck, go_on = threading.Event(), threading.Event()
    done = world.start(TWO)
    world.job(done).alive.clear()
    world.step()
    really = world.windows.sweep

    def slow(*given: Any) -> Swept:
        stuck.set()
        assert go_on.wait(20)
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", slow)
    thread = _in_thread(world.runs.settle_once)
    try:
        assert stuck.wait(10)
        assert _finishes(world.runs.stop_all)
        assert job.alive == set()
    finally:
        go_on.set()
        thread.join(10)


def test_a_thread_that_fails_goes_on(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """記憶體不夠之類：記一次、繼續看。"""
    run = world.start()
    job = world.job(run)
    really = world.until.look
    world.until.look = lambda: (_ for _ in ()).throw(MemoryError)  # type: ignore[method-assign]
    for _ in range(3):
        world.runs._guarded("stopping", world.runs.watch_once)
    assert caplog.text.count("stopping the programs failed") == 1
    assert job.alive
    world.until.look = really  # type: ignore[method-assign]
    world.until.lease.stop()
    world.runs._guarded("stopping", world.runs.watch_once)
    assert job.alive == set()


def test_one_that_cannot_be_ended_does_not_save_the_others(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """按停止時第一個就出錯：後面的照樣停，出錯的那個也照樣等它空。"""
    first, second = world.start(), world.start(TWO)
    bad, good = world.job(first), world.job(second)
    world.windows.broken = {world.runs._runs[first].job}
    world.runs.stop_all()
    assert bad.alive
    assert good.alive == set()
    # 按停止的時候拿著鎖，不能寫紀錄檔；之後由停止那條執行緒寫一次
    assert "ending" not in caplog.text
    for _ in range(3):
        world.runs.watch_once()
    assert caplog.text.count("ending the programs failed") == 1
    world.step()
    assert world.runs.count() == 1
    bad.alive.clear()
    world.step()
    assert world.runs.count() == 0


def test_one_that_cannot_be_looked_at_is_the_only_one_to_stop(world: World) -> None:
    first, second = world.start(), world.start(TWO)
    bad, good = world.job(first), world.job(second)
    broken = {world.runs._runs[first].job}
    for _ in range(91):
        world.windows.broken = broken
        world.runs.settle_once()
        world.windows.broken = set()
        world.tick()
    assert bad.alive == set()
    assert good.alive


def test_nothing_is_closed_while_it_is_being_looked_at(world: World) -> None:
    """重看要用權杖與桌面：收乾淨的（也會在別的執行緒跑）這時候不能把它們關掉。讀磁碟的不占著。"""
    held = []
    world.windows.looking = lambda _job: held.append(world.runs._launching.locked())

    def usable() -> bool:
        held.append(world.runs._launching.locked())
        return True

    world.usable = usable
    world.start()
    world.runs.settle_once()
    assert held == [True, False]


def test_one_that_ended_meanwhile_is_not_looked_at(world: World) -> None:
    """看第一個的時候第二個跑完了：它的權杖隨時會關，不能再拿來問。"""
    world.start()
    job = world.job(world.start(TWO))
    looked: list[int] = []

    def looking(which: int) -> None:
        looked.append(which)
        job.alive.clear()
        world.step()

    world.windows.looking = looking
    world.runs.settle_once()
    assert len(looked) == 1
    assert world.runs.count() == 1


def test_the_time_spent_waiting_does_not_count_as_looking_away(world: World) -> None:
    """看一個要很久的話，下一個從真的開始看它的時候算起，不然會被誤停。"""
    world.start()
    second = world.start(TWO)
    world.windows.looking = lambda _job: world.tick()
    before = world.runs._beats
    world.runs.settle_once()
    assert world.runs._runs[second].looked > before


def test_one_that_never_started_is_not_looked_at(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """開不起來的，到它收掉之前還算一個：什麼都還沒有，沒有東西可以看。"""
    world.gone.add(FOLDER)
    with pytest.raises(Refused, match="run_no_subfolder"):
        world.start()
    assert world.runs.count() == 1
    world.runs.settle_once()
    assert not caplog.records


def test_stopping_never_fails_for_the_one_who_asks(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """記憶體不夠：叫的人接著還要收回租約，不能斷在這裡；停止那條馬上接著做（資安審查 LOW 2）。"""
    run = world.start()
    job = world.job(run)

    def full(*_given: object, **_more: object) -> None:
        raise MemoryError

    with monkeypatch.context() as patch:
        patch.setattr(world.runs, "_why_stop", full)
        patch.setattr(runs_module.logger, "exception", full)
        world.until.changed.clear()
        world.runs.stop_all()
    assert job.alive
    assert world.until.changed.is_set()
    world.runs.watch_once()
    assert job.alive == set()


def test_the_real_threads_do_all_of_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """不是一步一步推的：兩條常駐的加上跟著程式的，從開始到收乾淨。"""
    for name in ("_STOP_SECONDS", "_LOOK_SECONDS", "_SETTLE_STEP_SECONDS", "_FOLLOW_SECONDS"):
        monkeypatch.setattr(runs_module, name, 0.01)
    runs = Runs(world.runs._tools, clock=world.clock, spawn=lambda work: _in_thread(work))
    stop = threading.Event()
    monkeypatch.setattr(
        Runs,
        "_forever",
        lambda self, what, work: [self._guarded(what, work) for _ in iter(stop.is_set, True)],
    )
    world.runs = runs
    runs.work()
    pause = threading.Event()

    def wait_for(what: Callable[[], object]) -> None:
        for _ in range(1000):
            if what():
                return
            pause.wait(0.02)
        pytest.fail("等了 20 秒還沒好")

    try:
        wait_for(lambda: runs._stopper_at is not None)
        for _ in range(5):
            run = world.start()
            world.until.lease.stop()
            wait_for(lambda: not world.records.unsettled)
            world.until.lease.allow_for(1e9)
            assert runs.output(run, 0, LEASE).why == "paused"
        assert world.windows.open == {}
    finally:
        stop.set()


def test_every_step_is_taken_with_its_lock(world: World, monkeypatch: Any) -> None:
    """找程式、開程式、先記籠子一次一個人；最後一次看和恢復執行在同一次拿鎖裡。"""
    held: list[tuple[str, bool, bool]] = []

    def noted(owner: object, name: str) -> None:
        really = getattr(owner, name)

        def call(*given: Any) -> object:
            held.append((name, world.runs._launching.locked(), world.runs._lock.locked()))
            return really(*given)

        monkeypatch.setattr(owner, name, call)

    for name in ("create", "resume_thread", "end_job", "close"):
        noted(world.windows, name)
    noted(world.records, "add")
    really = world.runs._tools.sweep
    monkeypatch.setattr(world, "sweep", really, raising=False)
    noted(world, "sweep")
    object.__setattr__(world.runs._tools, "sweep", lambda *given: world.sweep(*given))  # type: ignore[attr-defined]
    world.start()
    world.runs.stop_all()
    world.step()
    world.runs.settle_once()
    # （啟動鎖、自己的鎖）：把手在自己的鎖裡關，權杖在啟動鎖裡關
    assert set(held) == {
        ("add", True, False),
        ("create", True, False),
        ("resume_thread", True, True),
        ("end_job", False, True),
        ("sweep", True, False),
        ("close", False, True),
        ("close", True, False),
    }


# --- 開始前最後一次看 ---


@pytest.mark.parametrize(
    ("what", "code"),
    [
        (lambda w: w.runs.stop_all(), "run_stopped"),
        (lambda w: w.until.contact.stop(), "run_paused"),
        (lambda w: (w.until.contact.stop(), w.until.contact.allow_for(600)), "run_paused"),
        (lambda w: w.until.cages.withdraw([ONE]), "run_folder_paused"),
        (lambda w: w.runs.stop_one(job="job-1", why="withdrawn"), "run_withdrawn"),
        # 停止那條執行緒一直在動，只有期限到了
        (lambda w: (setattr(w.clock, "now", w.clock.now + 61), w.runs.watch_once()), "run_late"),
        (lambda w: setattr(w.runs, "_stopper_at", w.clock.now - 6), "run_late"),
        (lambda w: setattr(w.runs, "_stopper_at", None), "run_late"),
    ],
)
def test_what_changes_while_it_is_being_made_counts(
    world: World, what: Callable[[World], object], code: str
) -> None:
    world.windows.during = lambda: what(world)
    assert _refused(world.start) == code
    (job,) = world.windows.jobs.values()
    assert not job.running
    world.step()
    assert job.alive == set()
    assert world.runs.count() == 0
    assert len(world.ends()) == 1
    world.runs.settle_once()
    assert world.windows.open == {}
    assert world.records.unsettled == frozenset()


def test_the_caller_has_the_last_word(world: World) -> None:
    def no() -> None:
        raise Refused("run_needs_window")

    approved = world.approved()
    assert _refused(lambda: world.runs.start(approved, no)) == "run_needs_window"
    world.step()
    assert world.ends() == [("not_started", 1)]


@pytest.mark.parametrize("where", ["log", "records", "create", "thread"])
def test_nothing_is_left_when_it_cannot_begin(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    def full(*_given: object) -> None:
        raise OSError(28, "disk full")

    def busy(_work: object) -> None:
        raise RuntimeError

    codes = {"log": "run_log_write", "records": "run_failed", "create": "run_failed"}
    if where == "log":
        monkeypatch.setattr(world.log, "start", full)
    elif where == "records":
        monkeypatch.setattr(world.records, "add", full)
    elif where == "create":
        monkeypatch.setattr(world.windows, "during", full)
    else:
        monkeypatch.setattr(world.runs, "_spawn", busy)
    assert _refused(world.start) == codes.get(where, "helper_busy")
    world.step()
    world.runs.settle_once()
    assert world.runs.count() == 0
    assert world.windows.open == {}
    assert world.records.unsettled == frozenset()


# --- 上限 ---


def test_four_at_a_time(world: World) -> None:
    started = [world.start() for _ in range(4)]
    assert _refused(world.start) == "run_too_many"
    assert _refused(lambda: world.runs.check_room(FOLDER)) == "run_too_many"
    world.job(started[0]).alive.clear()
    world.step()
    world.start()


def test_a_hundred_and_twenty_an_hour(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs_module, "MAX_PER_HOUR", 3)
    for _ in range(3):
        world.job(world.start()).alive.clear()
        world.step()
    assert _refused(world.start) == "run_too_often"
    world.clock.now += 3600
    world.runs.watch_once()
    world.start()


def test_long_output_is_cut_but_read_to_the_end(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runs_module, "MAX_OUTPUT_BYTES", 100_000)
    monkeypatch.setattr(runs_module, "OUTPUT_PART_BYTES", 60_000)
    run = world.start()
    world.job(run).out += b"x" * 250_000
    world.step()
    assert world.job(run).out == b""
    first = world.runs.output(run, 0, LEASE)
    assert (len(first.data), first.cut, first.running) == (60_000, True, True)
    assert len(world.runs.output(run, 60_000, LEASE).data) == 40_000
    assert world.runs.output(run, 100_000, LEASE).data == b""


def test_only_the_newest_outputs_are_kept(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs_module, "KEPT_OUTPUTS", 3)
    monkeypatch.setattr(runs_module, "KEPT_OUTPUT_BYTES", 100)
    made = []
    for size in (1, 1, 1, 1, 60, 60):
        made.append(world.start())
        job = world.job(made[-1])
        job.out += b"x" * size
        job.alive.clear()
        world.step()
    kept = [run for run in made if run in world.runs._runs]
    assert kept == made[-1:]
    assert _refused(lambda: world.runs.output(made[0], 0, LEASE)) == "run_unknown"


def test_a_long_run_keeps_its_output_when_it_ends(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先開一個跑很久的，中間跑完很多短的：照跑完的順序留。沒開成的不佔（DEV-B M1）。"""
    monkeypatch.setattr(runs_module, "KEPT_OUTPUTS", 2)
    long = world.start()
    short = [world.start() for _ in range(2)]
    for run in (*short, long):
        world.job(run).out += run.encode()
        world.job(run).alive.clear()
        if run == short[-1]:
            world.step()
    world.step()
    world.windows.during = lambda: world.runs.stop_one(job=f"job-{world.made}")
    for _ in range(3):
        assert _refused(world.start) == "run_stopped"
        world.step()
    for run in (short[-1], long):
        assert world.runs.output(run, 0, LEASE).data == run.encode()
    assert _refused(lambda: world.runs.output(short[0], 0, LEASE)) == "run_unknown"


def test_the_end_is_written_before_it_counts_as_ended(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小幫手等大家都停了才關掉：反過來的話，最後一筆可能來不及寫。"""
    world.job(world.start()).alive.clear()
    really, seen = world.log.end, []

    def end(*given: Any, **more: Any) -> None:
        seen.append(world.runs.count())
        really(*given, **more)

    monkeypatch.setattr(world.log, "end", end)
    world.step()
    assert seen == [1]
    assert world.runs.count() == 0


def test_the_last_words_are_not_lost(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """看它空了沒的那一刻才印完結束：先看空了沒、再讀輸出，才不會漏。"""
    run = world.start()
    job = world.job(run)

    def count(_job: int) -> int:
        job.out += b"last words"
        job.alive.clear()
        return 0

    monkeypatch.setattr(world.windows, "job_count", count)
    world.step()
    part = world.runs.output(run, 0, LEASE)
    assert (part.data, part.running) == (b"last words", False)


def test_another_lease_does_not_get_the_output(world: World) -> None:
    run = world.start()
    assert _refused(lambda: world.runs.output(run, 0, "M" * 22)) == "run_unknown"
    assert _refused(lambda: world.runs.output("nothing", 0, LEASE)) == "run_unknown"


# --- 收乾淨 ---


def _lingering(world: World, looks: int = 10**6) -> None:
    """跑完一個，看不到程式，但 Windows 的記號再找 ``looks`` 次才消失。"""
    world.job(world.start()).alive.clear()
    world.step()
    world.windows.escaped[ONE] = ()
    really = world.windows.sweep

    def look(*given: Any) -> Swept:
        if len(world.windows.swept) >= looks:
            world.windows.escaped.clear()
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)


def test_the_next_program_in_the_same_cage_waits_for_the_last_one(world: World) -> None:
    """剛跑完、還沒找：不算還沒停乾淨。下一個先找乾淨才開，不用等另一條執行緒。"""
    _lingering(world, 20)
    assert world.runs.count() == 0
    assert not world.runs.at_rest()
    world.runs.check_room(FOLDER)
    world.start()
    assert len(world.windows.swept) == 21
    assert world.windows.escaped == {}
    assert world.records.unsettled == {ONE}
    assert world.runs.unclean() == []


def test_waiting_for_the_last_one_has_an_end(world: World) -> None:
    """等 10 秒還在就不跑；別的籠子不用等。"""
    _lingering(world)
    began = world.clock.now
    assert _refused(world.start) == "run_settling"
    assert 10 <= world.clock.now - began < 11
    world.step()
    assert world.ends()[-1] == ("not_started", None)
    assert world.runs.count() == 0
    assert world.runs.unclean() == []
    looked = len(world.windows.swept)
    world.runs.watch_once()
    world.start(TWO)
    assert len(world.windows.swept) == looked


def test_it_does_not_wait_past_its_own_deadline(world: World) -> None:
    _lingering(world)
    began = world.clock.now
    assert _refused(lambda: world.start(deadline=began + 3)) == "run_settling"
    assert world.clock.now - began < 4


def test_stopping_reaches_one_that_is_still_waiting(world: World) -> None:
    _lingering(world)
    really = world.runs._tools.sweep

    def look(*given: Any) -> Swept:
        if len(world.windows.swept) == 5:
            world.runs.stop_all()
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    assert _refused(world.start) == "run_stopped"
    assert len(world.windows.swept) == 6


def test_another_one_still_running_there_is_not_waited_for(world: World) -> None:
    """別的還在裡面跑（ComfyUI）：記號本來就在，等不到它消失。"""
    world.start()
    _lingering(world)
    world.start()
    assert world.windows.swept == []


@pytest.mark.parametrize("told", [True, False])
def test_one_that_has_to_stop_is_waited_for(world: World, monkeypatch, told: bool) -> None:
    """關掉上網之後，舊的停不下來、還能上網：停乾淨之前不跑新的（ADR-0382）。

    ``told`` 是已經標記要停；還沒輪到標記的也一樣要等。
    """
    world.windows.tough = 10**6
    world.start(network=True)
    world.until.cages.withdraw([ONE])
    world.until.cages.refresh(lambda: [ONE], [ONE])
    if told:
        world.runs.watch_once()
    naps: list[float] = []
    monkeypatch.setattr(runs_module.time, "sleep", naps.append)
    began, launched = world.clock.now, len(world.windows.orders)
    assert _refused(lambda: world.start(network=False)) == "run_settling"
    # 每看一輪都要停一下：不停的話，等的這 10 秒會一直占著處理器
    assert len(naps) >= 40
    assert 10 <= world.clock.now - began < 11
    assert len(world.windows.orders) == launched


def test_pressing_stop_and_starting_at_once_looks_for_what_got_away(world: World) -> None:
    """Job 空了、還沒收尾的那一瞬間：先找乾淨才開下一個。"""
    world.runs.stop_one(run=world.start())
    world.windows.escaped[ONE] = ("left.exe（7）",)
    assert _refused(world.start) in {"run_settling", "run_not_stopped"}
    assert world.windows.swept


def test_only_the_mark_left_is_not_called_unclean_for_a_while(world: World) -> None:
    """Windows 會晚幾秒才收：看不到程式的話，30 秒內不說；一直不消失才說。"""
    _lingering(world)
    began = world.clock.now
    said: dict[float, bool] = {}
    really = world.runs._tools.sweep

    def look(*given: Any) -> Swept:
        said[world.clock.now - began] = bool(world.runs.unclean())
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    world.runs.settle_once()
    assert not any(said.values())
    assert 29 < max(said) < 32
    assert world.runs.unclean() == [(ONE, ())]
    assert _refused(lambda: world.runs.check_room(FOLDER)) == "run_not_stopped"


@pytest.mark.parametrize("how", ["seen", "blind"])
def test_a_program_still_there_or_no_answer_is_said_after_five_seconds(
    world: World, how: str
) -> None:
    """只有「只剩記號」才多等：看得到程式、找不成的，5 秒就說。"""
    world.start()
    world.windows.escaped[ONE] = ("evil.exe（7）",) if how == "seen" else ()
    world.windows.blind = how == "blind"
    world.runs.stop_all()
    world.step()
    began = world.clock.now
    world.runs.settle_once()
    assert [cage for cage, _programs in world.runs.unclean()] == [ONE]
    assert 5 <= world.clock.now - began < 6


def test_one_look_that_failed_does_not_count_as_five_seconds(world: World) -> None:
    """只剩記號等到第 10 秒，剛好一輪找不成：不能當場就說。"""
    _lingering(world)
    really, looks = world.runs._tools.sweep, []

    def look(*given: Any) -> Swept:
        looks.append(1)
        world.windows.blind = len(looks) == 50
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    began = world.clock.now
    world.runs.settle_once()
    assert 29 < world.clock.now - began < 32


def test_once_said_it_stays_until_it_is_clean(world: World) -> None:
    """說過了就一直算：程式看不到了、記號還在，不會又放行。"""
    world.start()
    world.windows.escaped[ONE] = ("evil.exe（7）",)
    world.runs.stop_all()
    world.step()
    world.runs.settle_once()
    world.windows.escaped[ONE] = ()
    world.runs._settle()
    assert world.runs.unclean() == [(ONE, ())]
    del world.windows.escaped[ONE]
    world.runs._settle()
    assert world.runs.unclean() == []


def test_what_was_said_is_looked_at_again_soon(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還沒停乾淨時 5 秒再看一次，不是 30 秒。"""
    waits: list[float] = []
    monkeypatch.setattr(world.runs._sweep, "wait", waits.append)
    monkeypatch.setattr(runs_module, "_LOOK_SECONDS", 30)
    monkeypatch.setattr(runs_module, "_LOOK_UNCLEAN_SECONDS", 5)
    world.runs.settle_once()
    world.start()
    world.windows.escaped[ONE] = ("evil.exe（7）",)
    world.runs.stop_all()
    world.step()
    monkeypatch.setattr(runs_module, "_SETTLE_SECONDS", 0)
    world.runs.settle_once()
    assert world.runs.unclean()
    began = len(waits)
    world.runs.settle_once()
    assert (waits[0], waits[began]) == (30, 5)


def test_after_a_long_wait_the_running_ones_are_looked_at_at_once(world: World) -> None:
    """等別的籠子收尾等了很久：正在跑的馬上再看，不再等 30 秒（不然離它的期限太近）。"""
    _lingering(world)
    really = world.runs._tools.sweep

    def look(*given: Any) -> Swept:
        if len(world.windows.swept) == 100:
            world.windows.escaped.clear()
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    world.runs.settle_once()
    assert world.runs.unclean() == []
    assert world.runs._sweep.is_set()
    world.runs.settle_once()
    assert not world.runs._sweep.is_set()


def test_each_cage_has_its_own_time(world: World) -> None:
    """第二個晚停下來：不能跟著第一個一起說還沒停乾淨；正在跑的也要有人回去重看。"""
    _lingering(world)
    second = world.start(TWO)
    really = world.runs._tools.sweep

    def look(*given: Any) -> Swept:
        if len(world.windows.swept) == 100:
            world.windows.escaped[TWO] = ()
            world.job(second).alive.clear()
            world.step()
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    began = world.clock.now
    world.runs.settle_once()
    assert world.runs.unclean() == [(ONE, ())]
    assert world.clock.now - began < 36
    # 馬上再來，不等下一個 30 秒
    assert world.runs._sweep.is_set()
    world.runs.settle_once()
    assert dict(world.runs.unclean()).keys() == {ONE, TWO}


def test_it_is_not_called_unclean_while_still_looking(world: World) -> None:
    """慢一點才收完是正常的：五秒內找乾淨，從頭到尾都不說、也不擋下一個。"""
    world.start()
    world.windows.escaped[ONE] = ("slow.exe（7）",)
    world.runs.stop_all()
    world.step()
    really, said = world.windows.sweep, []

    def look(*given: Any) -> Swept:
        said.append(world.runs.unclean())
        if len(said) == 3:
            world.windows.escaped.clear()
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    world.runs.settle_once()
    assert said == [[], [], []]
    assert world.records.unsettled == frozenset()


def test_what_got_away_is_looked_for_while_another_one_runs(world: World) -> None:
    """同一個資料夾一直有東西在跑（ComfyUI）：另一件逃出去的照樣找、照樣結束（資安審查 M1）。"""
    world.start()
    other = world.start()
    world.job(other).alive.clear()
    world.step()
    world.runs.settle_once()
    assert world.windows.swept == [{ONE, TWO}]
    # 乾不乾淨還看不出來：不說，紀錄也留著
    assert world.runs.unclean() == []
    assert world.records.unsettled == {ONE}


def test_a_stuck_disk_does_not_keep_it_from_looking(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """紀錄的補寫排在最後：卡在那裡時，該找的已經找過了。"""
    world.job(world.start()).alive.clear()
    world.step()
    seen: list[int] = []
    monkeypatch.setattr(world.log, "save_again", lambda: seen.append(len(world.windows.swept)))
    world.runs.settle_once()
    assert seen == [1]


def test_what_got_away_blocks_the_next_one_until_it_is_gone(world: World) -> None:
    world.start()
    world.windows.escaped[ONE] = ("evil.exe（7）",)
    world.runs.stop_all()
    world.step()
    world.runs.settle_once()
    assert world.runs.unclean() == [(ONE, ("evil.exe（7）",))]
    assert world.records.unsettled == {ONE}
    assert len(world.windows.swept) > 10
    assert _refused(lambda: world.runs.check_room(FOLDER)) == "run_not_stopped"
    assert _refused(lambda: world.start(TWO)) == "run_not_stopped"
    world.step()
    # 之後每一輪找的途中也一直算：不會有一小段又能跑
    really, said = world.windows.sweep, []

    def look(*given: Any) -> Swept:
        said.append(bool(world.runs.unclean()))
        return really(*given)

    object.__setattr__(world.runs._tools, "sweep", look)
    for _ in range(3):
        world.runs.settle_once()
    assert said == [True] * 3
    world.windows.escaped.clear()
    world.runs.settle_once()
    assert world.runs.unclean() == []
    world.runs.watch_once()
    world.start()


def test_not_being_able_to_look_counts_as_still_there(world: World) -> None:
    """列不出程式的時候，不能說是乾淨的。"""
    run = world.start()
    world.job(run).alive.clear()
    world.step()
    world.windows.blind = True
    world.runs.settle_once()
    assert world.runs.unclean() == [(ONE, ())]
    assert world.records.unsettled == {ONE}
    world.windows.blind = False
    world.runs.settle_once()
    assert world.runs.unclean() == []


def test_a_desktop_that_cannot_be_closed_does_not_hide_what_is_left(world: World) -> None:
    """桌面或 WinSta0 收不掉，同時又有程式逃出去：照樣要說還沒停乾淨（DEV-B M3）。"""
    world.start()
    world.windows.escaped[ONE] = ("evil.exe（7）",)
    world.windows.stiff = True
    world.runs.stop_all()
    world.step()
    world.runs.settle_once()
    assert world.runs.unclean() == [(ONE, ("evil.exe（7）",))]


def test_after_a_restart_it_looks_before_anything_runs(world: World) -> None:
    """上次當掉時還在跑的：找過一輪之前，不能跑、也不說是乾淨的。"""
    world.records.add(ONE)
    world.runs = world.another()
    assert world.runs.unclean() == [(ONE, ())]
    assert _refused(world.start) == "run_not_stopped"
    world.step()
    world.runs.settle_once()
    assert {ONE, TWO} in world.windows.swept
    assert world.runs.unclean() == []
    world.start()


def test_a_job_that_never_empties_is_said(world: World) -> None:
    """結束了、核心還收不完（例如顯示卡）：30 秒後算還沒停乾淨；收完了自己解除。"""
    world.windows.tough = 10**6
    run = world.start()
    job = world.job(run)
    world.runs.stop_all()
    world.runs.settle_once()
    assert world.runs.unclean() == []
    world.clock.now += 31
    # 一直再結束一次，不會重新開始算
    world.runs.watch_once()
    world.runs.settle_once()
    assert world.runs.unclean() == [(ONE, ())]
    job.alive.clear()
    world.step()
    world.runs.settle_once()
    assert world.runs.unclean() == []


def test_with_nothing_to_do_it_touches_nothing(world: World) -> None:
    """沒有跑過任何程式：不找、不寫檔。"""
    for _ in range(3):
        world.runs.settle_once()
    assert world.runs.at_rest()
    assert world.windows.swept == []
    assert not (world.folder / CAGE_RUNS_FILE).exists()


# --- 能不能上網（ADR-0382）---


def test_what_was_checked_is_what_it_gets(world: World) -> None:
    world.start(network=False)
    assert world.windows.orders[-1].network is False


def test_a_changed_setting_stops_the_one_being_started(world: World) -> None:
    """程式建好、還沒恢復執行的時候關掉上網：號碼換了，不跑。"""

    def closed() -> None:
        world.until.cages.withdraw([ONE])
        world.until.cages.refresh(lambda: [ONE, TWO], done=[ONE])

    world.windows.during = closed
    assert _refused(world.start) == "run_folder_paused"
    assert not any(job.running for job in world.windows.jobs.values())


# --- 要跑的位置 ---


def test_the_place_is_looked_at_again_right_before_it_starts(world: World) -> None:
    """收工作時看過一次；等 Touka 回答、等上一個收乾淨之後再看，用磁碟上真的那個寫法開。"""
    world.start()
    placed = Order(ONE, FOLDER, FOLDER.upper(), "python -V", "1\n", network=True)
    assert world.windows.orders == [placed]
    world.gone.add(FOLDER)
    assert _refused(lambda: world.runs.check_room(FOLDER)) == "run_no_subfolder"
    assert _refused(world.start) == "run_no_subfolder"
    assert len(world.windows.orders) == 1

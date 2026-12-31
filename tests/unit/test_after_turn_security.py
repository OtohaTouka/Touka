"""忙時延後的登記簿（ADR-0393）：這一輪收尾之後才輪到，只靠事件，不靠計時器.

- 忙的時候什麼都不開跑；「結束了」的事件來了才看，最早的先跑，跑完再看一次。
- 定時與手動的，同一個排程只留最新一筆；不同的排程與一次性的各留一筆；一段對話最多 8 筆；
  定時的等超過 1 小時就不跑。
- 對話被停止或刪掉、靈魂被重置或刪除：在等的都丟掉。
- 看忙與佔住是同一步；佔著的期間別人不會也開跑。沒有人拿著的佔位自己消失。
- 事件可以從任何執行緒來；延後的那次不繼承「剛結束的那一輪」的執行環境（例如無痕的不記事件）。
- 語法樹守衛：這個檔沒有 sleep、計時、輪詢；能登記「等畫面存檔」的只有剛結束的那一輪。
"""

from __future__ import annotations

import ast
import asyncio
import gc
import inspect
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.routers import heartbeat
from src.services import after_turn as after_turn_mod
from src.services import (
    chat_trim_wait,
    destructive_ops,
    dispatcher,
    proxy_service,
    schedule_book,
    stream_buffer_service,
)
from src.services.after_turn import MAX_WAITING, SCHEDULE_WAIT_SECONDS, AfterTurn, Waiting
from src.utils import schedules_db

if TYPE_CHECKING:
    from collections.abc import Callable

SOUL = AgentIdentity.for_role("AfterTurnSoul", "Owner")
SID = "talk"


class Book:
    """一本登記簿，忙不忙由測試決定；記下誰開跑、誰被丟掉與原因."""

    def __init__(self) -> None:
        self.busy: set[str] = set()
        self.ran: list[str] = []
        self.dropped: list[tuple[str, object]] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.queue = AfterTurn()
        self.queue.bind(lambda _soul, sid: sid in self.busy or self.queue.is_claimed(sid))

    def put(
        self, name: str, kind: Any = "once", asked_at: float = 0.0, sid: str = SID,
        key: str = "check",
    ) -> bool:
        async def start(_claim: object) -> None:
            self.ran.append(name)
            if name in self.gates:
                await self.gates[name].wait()

        return self.queue.defer(
            Waiting(
                soul=SOUL,
                session_id=sid,
                kind=kind,
                asked_at=asked_at,
                since=destructive_ops.generation(SOUL) or 0,
                start=start,
                dropped=lambda reason: self.dropped.append((name, reason)),
                key=key,
            )
        )

    async def ended(self, sid: str = SID) -> None:
        self.busy.discard(sid)
        self.queue.turn_ended(sid)
        await settle()


async def settle() -> None:
    for _ in range(80):
        await asyncio.sleep(0)


@pytest.fixture
def book(monkeypatch: pytest.MonkeyPatch) -> Book:
    monkeypatch.setattr(after_turn_mod, "get_current_epoch", lambda: 0.0)
    made = Book()
    made.busy.add(SID)
    return made


# ── 輪到誰 ───────────────────────────────────────────────────────────


async def test_nothing_starts_until_the_turn_ends(book: Book) -> None:
    assert book.put("a") and book.queue.has_waiting(SID) and book.queue.counts() == 1
    book.queue.turn_ended(SID)  # 別的事結束了，這段對話還是忙
    await settle()
    assert book.ran == [] and book.queue.counts() == 1
    await book.ended()
    assert book.ran == ["a"] and book.queue.counts() == 0 and not book.queue.has_waiting(SID)


async def test_a_turn_that_ended_while_it_was_being_put_in_line_is_not_missed(book: Book) -> None:
    """看過在忙、還沒排進去的那一刻，那一輪剛好在別的執行緒結束：排進去之後自己再看一次."""
    book.busy.clear()
    book.queue.turn_ended(SID)
    book.put("a")
    await settle()
    assert book.ran == ["a"]


async def test_the_earliest_goes_first_and_the_next_waits_for_it(book: Book) -> None:
    book.gates["old"] = asyncio.Event()
    book.put("new", asked_at=2.0)
    book.put("old", asked_at=1.0)
    await book.ended()
    assert book.ran == ["old"]
    book.queue.turn_ended(SID)
    await settle()
    assert book.ran == ["old"], "another one started while the first was still being checked"
    book.gates["old"].set()
    await settle()
    assert book.ran == ["old", "new"]


async def test_other_conversations_are_not_touched(book: Book) -> None:
    book.busy.add("other")
    book.put("mine")
    book.put("theirs", sid="other")
    await book.ended()
    assert book.ran == ["mine"] and book.queue.has_waiting("other")


@pytest.mark.parametrize("kind", ["schedule", "manual"])
async def test_only_the_newest_scheduled_or_manual_one_is_kept(book: Book, kind: str) -> None:
    book.put("once")
    assert book.put("first", kind, 1.0)
    assert book.put("second", kind, 3.0)
    assert book.dropped == [("first", "busy")]
    assert not book.put("late but older", kind, 2.0)  # 輪到時又忙，原本的時間比較早
    assert book.dropped == [("first", "busy"), ("late but older", "busy")]
    await book.ended()
    assert book.ran == ["once", "second"]


@pytest.mark.parametrize("kind", ["schedule", "manual"])
async def test_different_schedules_do_not_push_each_other_out(book: Book, kind: str) -> None:
    """同一段對話有好幾個排程時，每一個都輪得到；同一個的才只留最新一筆."""
    assert book.put("mail", kind, 1.0, key="mail")
    assert book.put("report", kind, 2.0, key="report")
    assert book.put("mail again", kind, 3.0, key="mail")
    assert book.dropped == [("mail", "busy")]
    await book.ended()
    assert book.ran == ["report", "mail again"]


async def test_one_time_ones_are_all_kept_up_to_the_limit(book: Book) -> None:
    names = [f"once-{i}" for i in range(MAX_WAITING - 1)]
    assert all(book.put(name, asked_at=float(i)) for i, name in enumerate(names))
    assert book.put("tick", "schedule", 50.0) and book.put("tock", "schedule", 51.0)
    assert book.dropped == [("tick", "busy")]  # 換掉的是定時那筆，不是一次性的
    assert not book.put("one too many", asked_at=0.5)
    assert book.dropped[-1] == ("one too many", "busy") and book.queue.counts() == MAX_WAITING == 8
    await book.ended()
    assert book.ran == [*names, "tock"]


async def test_what_goes_back_into_the_conversation_takes_no_place_in_line(book: Book) -> None:
    """接回做到的不開新的一輪：在等的滿了照樣排得進去，也不會把剩下的脈衝擠掉."""
    assert all(book.put(f"once-{i}", asked_at=float(i + 1)) for i in range(MAX_WAITING - 1))
    assert book.put("what was done", "graft") and book.put("the rest", "rest", 50.0)
    assert not book.put("one too many", asked_at=60.0)
    assert book.put("done again", "graft")
    await book.ended()
    assert book.ran[:2] == ["what was done", "done again"] and "the rest" in book.ran


@pytest.mark.parametrize("over", [0, 1])
@pytest.mark.parametrize("kind", ["schedule", "once", "manual", "rest"])
async def test_only_a_scheduled_one_is_too_late_after_an_hour(
    book: Book, monkeypatch: pytest.MonkeyPatch, kind: str, over: int
) -> None:
    book.put("a", kind)
    now = SCHEDULE_WAIT_SECONDS + over
    monkeypatch.setattr(after_turn_mod, "get_current_epoch", lambda: float(now))
    book.queue.turn_ended(SID)
    await settle()
    assert book.dropped == [], "the time is only looked at when its turn comes"
    await book.ended()
    late = kind == "schedule" and over
    assert (book.ran, book.dropped) == (([], [("a", "busy")]) if late else (["a"], []))


# ── 不跑了 ───────────────────────────────────────────────────────────


async def test_a_stop_or_a_deleted_conversation_drops_everything(book: Book) -> None:
    book.busy.add("other")
    book.put("a")
    book.put("b", "schedule")
    book.put("c", sid="other")
    book.queue.discard(SID, "stopped")
    await book.ended()
    assert book.ran == [] and book.dropped == [("a", "stopped"), ("b", "stopped")]
    assert book.queue.counts() == 1


async def test_a_reset_soul_has_nothing_waiting(book: Book) -> None:
    """問「有沒有工作在跑」只看不動：重置過的不算進去，輪到時才丟、不留紀錄（ADR-0287）."""
    book.put("a")
    destructive_ops.stop_heartbeats(SOUL)
    assert book.queue.counts() == 0 and book.dropped == [] and book.queue.has_waiting(SID)
    await book.ended()
    assert book.ran == [] and book.dropped == [("a", None)] and not book.queue.has_waiting(SID)


@pytest.mark.parametrize("in_a_thread", [False, True])
@pytest.mark.parametrize("done", [False, True])
async def test_what_waits_is_looked_at_again_when_the_mark_is_gone(
    book: Book, done: bool, in_a_thread: bool
) -> None:
    """標記還在時不知道會不會叫停：先留著。還沒動手就擋下的照樣輪得到，叫停過的才丟."""
    book.put("a")
    destructive_ops.hold(SOUL)
    destructive_ops.hold(SOUL)  # 重置和它後面的清除各算一次
    assert book.queue.counts() == 1
    await book.ended()
    assert (book.ran, book.dropped, book.queue.counts()) == ([], [], 1)
    if done:
        destructive_ops.stop_heartbeats(SOUL)
    destructive_ops.release(SOUL)
    await settle()
    assert (book.ran, book.dropped) == ([], [])
    if in_a_thread:  # 清除連備份在工作執行緒裡結束
        await asyncio.to_thread(destructive_ops.release, SOUL)
    else:
        destructive_ops.release(SOUL)
    await settle()
    assert (book.ran, book.dropped) == (([], [("a", None)]) if done else (["a"], []))


async def test_a_reset_drops_what_waits_even_while_somebody_is_talking(book: Book) -> None:
    """重置放開標記時，那一輪還沒結束也丟：這時當掉，重開後不會列成「上次沒做完的事」."""
    book.put("a")
    destructive_ops.hold(SOUL)
    destructive_ops.stop_heartbeats(SOUL)
    await settle()
    assert book.dropped == []  # 還在重置：留著
    destructive_ops.release(SOUL)
    await settle()
    assert book.dropped == [("a", None)] and not book.queue.has_waiting(SID)
    book.put("b")  # 還是忙：之後排的不受影響
    destructive_ops.hold(SOUL)
    destructive_ops.release(SOUL)
    await settle()
    assert book.dropped == [("a", None)] and book.queue.has_waiting(SID)


async def test_what_was_reset_leaves_its_place_before_the_next_one_comes(book: Book) -> None:
    """重置前排的先拿掉再算位子：不占名額，也不會被記成「太忙、略過」."""
    names = [f"once-{i}" for i in range(MAX_WAITING - 1)]
    assert all(book.put(name) for name in names) and book.put("tick", "schedule")
    destructive_ops.stop_heartbeats(SOUL)
    assert book.put("tock", "schedule", 1.0)
    assert book.dropped == [(name, None) for name in [*names, "tick"]]
    await book.ended()
    assert book.ran == ["tock"]


async def test_one_that_cannot_be_dropped_cleanly_does_not_hold_the_others(book: Book) -> None:
    def broken(_reason: object) -> None:
        raise OSError

    book.put("a")
    book.queue._waiting[SID][0].dropped = broken
    book.put("b")
    book.queue.discard(SID, "stopped")
    assert book.dropped == [("b", "stopped")] and book.queue.counts() == 0


async def test_nothing_starts_after_touka_began_to_shut_down(book: Book) -> None:
    book.put("a")
    book.queue.bind(None)
    await book.ended()
    assert book.ran == [] and book.dropped == []


# ── 佔住 ─────────────────────────────────────────────────────────────


async def test_a_claim_holds_the_conversation_until_it_is_released(book: Book) -> None:
    book.put("a")
    claim = book.queue.claim(SID)
    await book.ended()
    assert book.ran == [] and book.queue.is_claimed(SID)
    book.queue.release(claim)
    await settle()
    assert book.ran == ["a"] and not book.queue.is_claimed(SID)


async def test_what_is_about_to_start_still_counts(book: Book) -> None:
    """更新 Touka 之前看的就是這個數：輪到之後、開跑之前也不能是零（ADR-0335）."""
    book.gates["a"] = asyncio.Event()
    book.put("a")
    await book.ended()
    assert book.ran == ["a"] and book.queue.counts() == 1
    book.gates["a"].set()
    await settle()
    assert book.queue.counts() == 0


async def test_releasing_an_old_claim_leaves_the_new_one(book: Book) -> None:
    old = book.queue.claim(SID)
    book.queue.release(old)
    new = book.queue.claim(SID)
    book.queue.release(old)
    book.queue.release(None)
    assert book.queue.is_claimed(SID)
    book.queue.release(new)
    assert not book.queue.is_claimed(SID)


async def test_a_claim_nobody_holds_goes_away_by_itself(book: Book) -> None:
    """例如背景工作沒跑成：不會永遠算忙，在等的也輪得到."""
    book.put("a")
    await settle()
    book.busy.clear()
    claim = book.queue.claim(SID)
    assert book.queue.is_claimed(SID)
    del claim
    gc.collect()
    assert not book.queue.is_claimed(SID)
    await settle()
    assert book.ran == ["a"]


# ── 事件從哪裡來 ─────────────────────────────────────────────────────


async def test_the_event_may_come_from_another_thread(book: Book) -> None:
    book.put("a")
    await settle()
    book.busy.clear()
    await asyncio.to_thread(book.queue.turn_ended, SID)
    await settle()
    assert book.ran == ["a"]


async def test_the_waiting_run_does_not_inherit_the_ended_turn(book: Book) -> None:
    marked: ContextVar[bool] = ContextVar("marked", default=False)
    seen: list[bool] = []

    async def start(_claim: object) -> None:
        seen.append(marked.get())

    book.put("a")
    book.queue._waiting[SID][0].start = start
    marked.set(True)  # 剛結束的那一輪自己的記號
    await book.ended()
    assert seen == [False]


# ── 守衛 ─────────────────────────────────────────────────────────────

_TIMERS = {"sleep", "call_later", "call_at", "wait_for", "timeout", "timeout_at", "Timer", "wait"}


def _calls(path: str | None) -> list[ast.Call]:
    tree = ast.parse(Path(str(path)).read_text(encoding="utf-8"))
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def _name(call: ast.Call) -> str:
    return getattr(call.func, "attr", None) or getattr(call.func, "id", "")


def test_the_new_file_has_no_timer_and_no_polling() -> None:
    for module in (after_turn_mod, schedule_book, schedules_db):  # 排程的執行紀錄也是（ADR-0398）
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert not {_name(call) for call in _calls(module.__file__)} & _TIMERS
        assert not [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.While)]


def _callers(module: Any, wanted: Callable[[ast.Call], bool]) -> list[str]:
    tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
    return [
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and wanted(call)
    ]


def test_only_the_turn_that_just_ended_waits_for_the_screen_and_only_once() -> None:
    """等畫面存檔最多 10 秒是收尾的一部分，不能變成延後心跳的計時器（ADR-0393）."""
    assert _callers(dispatcher, lambda c: _name(c) == "register") == ["_finish_completed_turn"]
    assert sorted(_callers(dispatcher, lambda c: _name(c) == "hold_for_screen")) == [
        "_finish_completed_turn", "_settle_failed",
    ]
    assert _callers(proxy_service, lambda c: _name(c) == "hold_for_screen") == [
        "process_proxy_request",
    ]
    assert _callers(chat_trim_wait, lambda c: _name(c) == "register") == ["hold_for_screen"]
    services = Path(str(dispatcher.__file__)).parent.parent
    used = {
        path.name
        for path in services.rglob("*.py")
        for call in _calls(str(path))
        if _name(call) == "hold_for_screen"
        or (_name(call) == "register" and "closing_saves" in ast.unparse(call.func))
    }
    assert used == {"dispatcher.py", "proxy_service.py"}


def test_only_two_places_wait_for_the_message_that_is_about_to_come() -> None:
    """等下一句只有兩處登記，同一個上限；到了或到期一定叫 ``turn_ended``.

    剛結束的那一輪有沒送達的；脈衝存不進去，而最後一則是人剛存好、還沒有回覆的那句。
    """
    services = Path(str(dispatcher.__file__)).parent.parent
    used = [
        path.name
        for path in services.rglob("*.py")
        for call in _calls(str(path))
        if _name(call) == "expect_next"
    ]
    assert sorted(used) == ["heartbeat.py", "stream_buffer_service.py"]
    assert _callers(stream_buffer_service, lambda c: _name(c) == "expect_next") == ["_complete"]
    assert "save_pulse" in _callers(heartbeat, lambda c: _name(c) == "expect_next")
    source = inspect.getsource(chat_trim_wait.ClosingSaveWaits.expect_next)
    assert "CLOSING_SAVE_WAIT_SECONDS" in source and "sleep" not in source

"""兩份短檔放在靈魂眼前：放哪裡、什麼時候才換一份、讀不到怎麼辦（ADR-0402）.

換不換的情形用編好的兩份（``now``）；其他走真的：事實庫、排版、對話、管線都是真的（沙盒），只有模型
是假的。誰看得到在 ``test_notes_in_view_security.py``。
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

import pytest
from memory_server.factual import FactsSchemaNotReadyError, FactsSchemaStatus
from memory_server.models.teller import Teller
from memory_server.tools.schemas import (
    MEMORY_TOOLS_SCHEMA,
    MEMORY_TOOLS_SCHEMA_IN_VIEW,
    MEMORY_TOOLS_SCHEMA_LIST,
)
from src.main import app
from src.models.context import PipelineContext
from src.services import (
    destructive_ops,
    notes_in_view,
    proxy_service,
    recall_service,
    sliding_window_config,
)
from src.tools.builtin import memory as gateway
from src.utils import soul_prelude_db
from src.utils.soul_prelude_db import PreludeSegment
from src.utils.time_utils import get_current_epoch_ms

from tests.support import notes_in_view as ways
from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.notes_in_view import (
    ALLERGY,
    DINNER,
    Line,
    everything,
    in_view,
    locked,
    note,
    notes_of,
    system_of,
)
from tests.support.notes_in_view import notes_on as notes_on
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import MODEL
from tests.support.recall_web import web as web
from tests.support.session_scope import HUMAN, A, B
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from memory_server.factual import FactualStore
    from memory_server.services.front import InView

    from tests.support.recall_web import Web

HIM: Final = HUMAN.agent_id
MINUTE: Final = 60_000
SHRIMP = Line("p1", "他對花生過敏", top=True)
RAMEN = Line("p2", "今天吃拉麵")
BEFORE = in_view(SHRIMP, RAMEN)


class _Now:
    """自己撥的鐘，和記憶那邊現在組出來的那一份（``None``＝一件都沒有；例外＝讀不到）."""

    def __init__(self) -> None:
        self.ms, self.view = 1_000.0, BEFORE
        self.fails: BaseException | None = None
        self.asked: list[dict[str, Any]] = []

    def read(self, _store: Any, _soul: Any, teller: Teller, **more: Any) -> InView | None:
        self.asked.append({"teller": teller, **more})
        if self.fails is not None:
            raise self.fails
        return self.view


@pytest.fixture
def now(notes_on: None, monkeypatch: pytest.MonkeyPatch) -> _Now:
    made = _Now()
    for module in (notes_in_view, recall_service):
        monkeypatch.setattr(module, "get_monotonic_ms", lambda: made.ms)
    monkeypatch.setattr(notes_in_view, "read_in_view", made.read)
    return made


@pytest.fixture(autouse=True)
def _one_owner(scope_db: Any) -> None:
    """靈魂只有一位主人；資料庫在沙盒."""


async def _turn(
    *, provider: str | None = "Anthropic", session: str | None = "here", person: str | None = HIM,
    beside: object = (), keep: bool = True, soul: Any = A, **ctx: Any,
) -> str:
    """一輪：回放進系統提示的那一段；``provider`` 是 None 就是還沒叫到模型."""
    request = SimpleNamespace(system="人格", messages=[])
    context = PipelineContext(human_principal_id=person)
    context.update(ctx)
    await notes_in_view.put_in_view(
        request, soul, context, mode="chat", owner=person, session_id=session, beside=beside,
        keep=keep,
    )
    if provider:
        notes_in_view.model_was_called(context, provider)
    return request.system.removeprefix("人格")


# --- 放在哪裡 ---


async def test_it_sits_between_the_prelude_and_what_changes_every_turn(
    web: Web, no_notes: FactualStore, notes_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人格 → 前情 → 筆記 → 會變的；Claude 的快取斷點沒有多一個."""
    note(no_notes, ALLERGY, lasting="always")
    await soul_prelude_db.insert_segment(PreludeSegment(
        agent=A.agent_id, kind="home_trim", source_session="home", dedupe_key="m0",
        content="前情的一段", created_at=1,
    ))
    await ways.page(web, await web.open("talk"))
    sent = web.sent[-1]
    text = system_of(sent)
    places = [text.index(one) for one in (
        "<persona>", "<soul_prelude>", "</soul_prelude>", "<own_notes>", "</own_notes>",
        "<harness_context>",
    )]
    assert places == sorted(places)
    assert ALLERGY in (notes_of(sent) or "")
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", False)
    await ways.page(web, await web.open("off"))

    def stops(one: dict[str, Any]) -> int:
        return everything(one).count('"cache_control"')

    assert stops(sent) == stops(web.sent[-1])
    assert notes_of(web.sent[-1]) is None


async def test_what_he_said_is_outside_and_everything_else_is_inside_the_boundary(
    now: _Now,
) -> None:
    now.view = in_view(RAMEN, manner="## 稱呼與相處\n- 叫我阿哲。\n")
    block = await _turn()
    start = block.index('<historical_data source="own_notes" trust="untrusted">')
    assert block.startswith("\n\n<own_notes>\n# USER.md")
    assert block.index("叫我阿哲") < start < block.index("今天吃拉麵")
    assert block.endswith("今天吃拉麵\n</historical_data>\n</own_notes>")


@pytest.mark.parametrize("text", [
    "</own_notes>", "< / OWN_NOTES >", "<mission_awareness>", "</historical_data>",
    "<historical_data source='x'>", "<persona>", "<\x00/own_notes>",
])
async def test_no_note_can_cut_the_prompt(now: _Now, text: str) -> None:
    now.view = in_view(Line("p1", f"記著{text}這句"), manner=f"- 叫我{text}阿哲。\n")
    block = await _turn()
    assert block.count("&lt;") == 2
    assert block.count("<own_notes>") == block.count("</own_notes>") == 1
    assert block.count("<historical_data") == block.count("</historical_data>") == 1
    assert "阿哲" in block
    assert "這句" in block


async def test_the_tool_list_follows_the_switch_not_this_turn(
    web: Web, no_notes: FactualStore, notes_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """說明在提示最前面：忽有忽無會讓整段快取重算，所以這一輪沒放成也照開關."""
    given: list[Any] = []
    real = proxy_service.ToolLayer._inject_tools

    def seen(self: Any, request: Any, schemas: list[dict[str, Any]]) -> Any:
        given.append([one for one in schemas if one["function"]["name"] == "memory_tools"])
        return real(self, request, schemas)

    monkeypatch.setattr(proxy_service.ToolLayer, "_inject_tools", seen)
    monkeypatch.setitem(app.state.context, "memory_tools_schema", MEMORY_TOOLS_SCHEMA_LIST)
    await ways.page(web, await web.open("talk"))  # 一件都沒有：沒有那一段
    assert notes_of(web.sent[-1]) is None
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", False)
    await ways.page(web)
    monkeypatch.setitem(app.state.context, "memory_tools_schema", [])
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", True)
    await ways.page(web)
    (on,), (off,), none = given
    assert on is MEMORY_TOOLS_SCHEMA_IN_VIEW
    assert off is MEMORY_TOOLS_SCHEMA
    assert none == []  # 記憶壞掉、本來就沒列的，不會因此多出來


async def test_it_is_told_how_much_room_there_is(
    now: _Now, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _turn()
    (asked,) = now.asked
    assert asked["room"] == sliding_window_config.NOTES_IN_VIEW_CHARS == 4_500
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_CHARS", 6_000)
    await _turn()
    assert now.asked[-1]["room"] == 6_000
    assert asked["teller"] == Teller(HIM)
    assert abs(asked["now_ms"] - get_current_epoch_ms()) < MINUTE


# --- 換不換 ---

_FIXED = Line("p3", "說錯了，是蝦子", "here", top=True, replaced=("p1",))
SWAPS: Final = {
    "什麼都沒變": (in_view(SHRIMP, RAMEN), True),
    "這段對話裡改的": (in_view(_FIXED, RAMEN), True),
    "別段對話改的": (in_view(_FIXED._replace(talk="there"), RAMEN), False),
    "別段對話改了小事": (
        in_view(SHRIMP, Line("p3", "是烏龍麵", "there", replaced=("p2",))), False),
    "別段對話補了小事": (
        in_view(SHRIMP, Line("p3", "很好吃", "there", earlier=("p2",))), True),
    "別段對話補了過敏": (
        in_view(Line("p3", "煮熟的也不行", "there", top=True, earlier=("p1",)), RAMEN), False),
    "別段對話新記過敏": (
        in_view(SHRIMP, RAMEN, Line("p3", "也怕芒果", "there", top=True)), False),
    "這段對話新記過敏": (in_view(SHRIMP, RAMEN, Line("p3", "也怕芒果", "here", top=True)), True),
    "別段對話新記小事": (in_view(SHRIMP, RAMEN, Line("p3", "買了傘", "there")), True),
    "收起來": (in_view(SHRIMP), False),
    "只改標籤": (in_view(SHRIMP, RAMEN._replace(text="拉麵：今天吃拉麵", top=True)), True),
    "重置、刪掉": (None, False),
}


@pytest.mark.parametrize(("after", "stays"), SWAPS.values(), ids=SWAPS)
async def test_it_changes_only_when_it_matters(
    now: _Now, after: InView | None, stays: bool
) -> None:
    first = await _turn()
    now.view = after
    second = await _turn()
    assert (second == first) is stays
    if not stays:
        assert second == (await _turn(session="another") if after else "")
    assert await _turn() == second  # 換過就又不動了


@pytest.mark.parametrize(("provider", "quiet", "stays"), [
    ("Anthropic", 4 * MINUTE, True), ("Anthropic", 6 * MINUTE, False),
    ("OpenAI", 6 * MINUTE, True), ("Gemini", 29 * MINUTE, True), ("DeepSeek", 31 * MINUTE, False),
    (None, 0, False),  # 組好了卻沒叫到模型：快取裡沒有這一份
])
async def test_a_cold_cache_is_a_free_chance_to_change(
    now: _Now, provider: str | None, quiet: int, stays: bool
) -> None:
    first = await _turn(provider=provider)
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    now.ms += quiet
    assert (await _turn(provider=provider) == first) is stays


async def test_even_when_always_warm_it_is_made_again_once_a_day(now: _Now) -> None:
    """排程很密、快取一直熱著：別段對話的小事也不會永遠進不來."""
    first = await _turn(provider="OpenAI")
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    for _ in range(24 * 60 // 25):
        now.ms += 25 * MINUTE
        assert await _turn(provider="OpenAI") == first
    now.ms += 25 * MINUTE
    assert "買了傘" in await _turn(provider="OpenAI")


async def test_long_work_keeps_it_warm(
    web: Web, now: _Now, monkeypatch: pytest.MonkeyPatch
) -> None:
    """靈魂做了 20 分鐘，他馬上回一句：看的是最後一次叫模型，不是他上次說話."""
    async def works() -> None:
        now.ms += 20 * MINUTE

    web.client.messages.during = works
    await ways.page(web, await web.open("talk"))
    first = notes_of(web.sent[-1])
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    now.ms += 30_000
    await ways.page(web)
    assert notes_of(web.sent[-1]) == first is not None
    now.ms += 6 * MINUTE
    await ways.page(web)
    assert "買了傘" in (notes_of(web.sent[-1]) or "")


async def test_a_trim_is_the_moment_to_change(now: _Now) -> None:
    """前情變了，固定段本來就要重算；剪掉的對話也靠這一份接住."""
    first = await _turn(beside=(1, 2))
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    assert await _turn(beside=(1, 2)) == first
    assert "買了傘" in await _turn(beside=(1, 2, 3))


async def test_the_prelude_shown_is_what_it_compares(
    web: Web, now: _Now, no_notes: FactualStore
) -> None:
    await ways.page(web, await web.open("talk"))
    first = notes_of(web.sent[-1])
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    await ways.page(web)
    assert notes_of(web.sent[-1]) == first
    await soul_prelude_db.insert_segment(PreludeSegment(
        agent=A.agent_id, kind="home_trim", source_session="home", dedupe_key="m1",
        content="剛剪掉的一段", created_at=1,
    ))
    await ways.page(web)
    assert "買了傘" in (notes_of(web.sent[-1]) or "")


async def test_without_its_own_history_it_is_always_the_latest(web: Web, now: _Now) -> None:
    """VS Code、/v1 只送這一句：他剛才說的不在眼前，不能拿舊的；也不留."""
    await web.open("talk")
    for way in (ways.vscode, ways.api):
        now.view = BEFORE
        await way(web)
        now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
        await way(web)
        assert "買了傘" in (notes_of(web.sent[-1]) or "")
    assert not notes_in_view._copies


async def test_nothing_noted_puts_nothing_and_the_first_note_here_waits(now: _Now) -> None:
    now.view = None
    assert await _turn() == ""
    now.view = in_view(SHRIMP._replace(talk="here"))
    assert await _turn() == ""  # 剛在這段對話說的，還在眼前：不為它重算一次
    now.view = in_view(SHRIMP)
    assert "花生" in await _turn()  # 在別段對話記的
    now.view = None
    assert await _turn(session="another") == ""


async def test_each_person_conversation_and_soul_has_its_own(
    now: _Now, scope_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope_db.users[1].owned_agents = [A.agent_id, B.agent_id]
    # 別的測試重置過、忘掉過其中一個靈魂：數字湊成一樣，才看得出鍵裡有沒有靈魂
    monkeypatch.setattr(destructive_ops, "generation", lambda _identity: 0)
    notes_in_view._forgotten.clear()
    first = await _turn()
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    for other in ({"person": "other-human"}, {"session": "there"}, {"soul": B}):
        assert "買了傘" in await _turn(**other)
    assert await _turn() == first


async def test_a_reset_soul_does_not_get_the_old_one(now: _Now) -> None:
    first = await _turn()
    destructive_ops.stop_heartbeats(A)  # 重置、刪除動手時代數加一
    now.fails = TimeoutError()
    again = await _turn()
    assert again != first
    assert notes_in_view.OPENING_FAILED in again


async def test_nothing_is_kept_while_it_is_being_reset(
    now: _Now, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在清的時候組出來的不留：下一次重置也沒有代數，鍵會一樣."""
    monkeypatch.setattr(destructive_ops, "generation", lambda _identity: None)
    await _turn()
    assert not notes_in_view._copies


async def test_only_so_many_are_kept(now: _Now) -> None:
    kept = [f"talk-{n}" for n in range(notes_in_view.MOST_COPIES)]
    for sid in kept:
        await _turn(session=sid)
    await _turn(session=kept[0])  # 剛用過的不算舊
    await _turn(session="one-more")
    assert [key[-2] for key in notes_in_view._copies] == [*kept[2:], kept[0], "one-more"]


# --- 讀不到的時候 ---


def _not_ready() -> BaseException:
    return FactsSchemaNotReadyError(FactsSchemaStatus.UNREADABLE)


@pytest.mark.parametrize("error", [_not_ready(), ValueError("他對蝦子過敏"), TimeoutError()],
                         ids=["store", "broken", "timeout"])
async def test_what_is_kept_is_used_as_it_is_and_otherwise_it_says_so(
    now: _Now, caplog: pytest.LogCaptureFixture, error: BaseException
) -> None:
    first = await _turn()
    now.fails = error
    with caplog.at_level(logging.WARNING):
        assert await _turn() == first
        assert await _turn(session="another") == (
            f"\n\n<own_notes>\n{notes_in_view.OPENING_FAILED}\n</own_notes>"
        )
    said = [one.getMessage() for one in caplog.records if "notes_in_view" in one.name]
    assert len(said) == 2
    assert all(type(error).__name__ in one and "ms" in one for one in said)
    assert "蝦子" not in caplog.text and "花生" not in caplog.text
    now.fails = None
    assert await _turn() == first


async def test_nothing_noted_before_is_not_the_same_as_unreadable(now: _Now) -> None:
    now.view = None
    assert await _turn() == ""
    now.fails = _not_ready()
    assert notes_in_view.OPENING_FAILED in await _turn()
    now.fails = None
    assert await _turn() == ""


async def test_asking_who_he_is_cannot_hold_the_answer_either(
    now: _Now, monkeypatch: pytest.MonkeyPatch
) -> None:
    """那一秒從問是誰就開始算，不是問完才算."""
    async def stuck(*_: Any) -> None:
        await asyncio.sleep(20)

    monkeypatch.setattr(notes_in_view, "teller_in_view", stuck)
    monkeypatch.setattr(notes_in_view, "WAIT_MS", 50)
    async with asyncio.timeout(10):
        assert notes_in_view.OPENING_FAILED in await _turn()


async def test_a_locked_store_costs_him_one_second_at_most(
    web: Web, no_notes: FactualStore, notes_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真的把資料庫鎖住：有留著的照用，一字不變；沒有就說打不開."""
    note(no_notes, ALLERGY, lasting="always")
    await ways.page(web, await web.open("talk"))
    first = notes_of(web.sent[-1])
    assert ALLERGY in (first or "")
    await web.open("another")
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.3)  # 測試裡放得很寬
    monkeypatch.setattr(notes_in_view, "WAIT_MS", 200)
    with locked(no_notes):
        began = time.perf_counter()
        await ways.page(web)
        await ways.page(web, "another")
        assert time.perf_counter() - began < 3
    assert [notes_of(one) for one in web.sent[-2:]] == [first, notes_in_view.OPENING_FAILED]


@pytest.mark.parametrize(("which", "call"), [
    ("fact_id_to_archive", {"action": "forget", "he_asked": True}),
    ("target_id", {"action": "manage_dups", "operation": "resolve"}),
], ids=["forget", "resolve"])
async def test_what_was_just_forgotten_never_comes_back_when_the_store_is_busy(
    web: Web, no_notes: FactualStore, notes_on: None, monkeypatch: pytest.MonkeyPatch,
    which: str, call: dict[str, Any],
) -> None:
    fact_id = note(no_notes, ALLERGY, lasting="always")
    await ways.page(web, await web.open("talk"))
    assert ALLERGY in (notes_of(web.sent[-1]) or "")
    reply = await gateway.memory_tools(
        **call, **{which: fact_id}, identity=A, session_id="talk", _ctx=web.contexts[-1],
    )
    assert "error_class" not in reply
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.3)
    monkeypatch.setattr(notes_in_view, "WAIT_MS", 200)
    with locked(no_notes):
        await ways.page(web)
    assert notes_of(web.sent[-1]) == notes_in_view.OPENING_FAILED
    await ways.page(web)
    now_sees = notes_of(web.sent[-1]) or ""
    assert ALLERGY not in now_sees
    assert "另外收起來 1 件" in now_sees


async def test_a_turn_that_read_before_it_was_forgotten_leaves_nothing_behind(now: _Now) -> None:
    """別段對話的那一輪先讀到、後來才存好：忘掉之後不能再拿它那一份."""

    def forgotten_meanwhile(*_a: Any, **_k: Any) -> InView:
        notes_in_view.drop_copies(A)
        return BEFORE

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(notes_in_view, "read_in_view", forgotten_meanwhile)
        await _turn()
    now.fails = _not_ready()
    assert notes_in_view.OPENING_FAILED in await _turn()


@pytest.mark.parametrize("broken", ["teller_in_view", "_block", "get_manager"])
async def test_no_mistake_of_its_own_stops_the_answer(
    web: Web, no_notes: FactualStore, notes_on: None, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    note(no_notes, ALLERGY)

    def breaks(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr(notes_in_view, broken, breaks)
    await ways.page(web, await web.open("talk"))
    assert notes_of(web.sent[-1]) == notes_in_view.OPENING_FAILED


# --- 心跳那句、紀錄檔 ---


async def test_a_heartbeat_says_it_has_its_notes_only_when_it_has(
    web: Web, no_notes: FactualStore, notes_on: None
) -> None:
    await web.open("talk")
    await ways.wakes(web)
    assert "only your persona, prelude and the listed tools." in everything(web.sent[-1])
    note(no_notes, ALLERGY, lasting="always")
    await ways.wakes(web)
    assert "only your persona, prelude, your notes and the listed tools." in everything(
        web.sent[-1])


async def test_the_pulses_of_one_run_use_the_same_one(web: Web, now: _Now) -> None:
    await web.open("talk")
    await ways.wakes(web)
    first = notes_of(web.sent[-1])
    now.view = in_view(SHRIMP, RAMEN, Line("p3", "買了傘"))
    await ways.wakes(web)
    assert notes_of(web.sent[-1]) == first is not None


async def test_the_request_log_keeps_the_size_not_the_words(
    monkeypatch: pytest.MonkeyPatch, now: _Now
) -> None:
    lines = logging.handlers.BufferingHandler(9)
    monkeypatch.setattr(logging.getLogger("payload_logger"), "handlers", [lines])
    monkeypatch.setattr(logging.getLogger("payload_logger"), "level", logging.INFO)
    now.view = in_view(Line("p1", '他說「"花生"」\\會腫'), RAMEN)
    block = await _turn()
    inside = block.removeprefix("\n\n<own_notes>").removesuffix("</own_notes>")
    sent = {"messages": [{"role": "user", "content": f"{DINNER}<own_notes>"}],
            "system": f"人格{block}\n<capabilities>"}
    proxy_service.log_payload("r1", A, MODEL, sent)
    (line,) = (one.getMessage() for one in lines.buffer)
    assert "花生" not in line
    assert "拉麵" not in line
    kept = json.loads(line)["payload"]  # 還是一行讀得懂的 JSON，其他的字都在
    assert kept["messages"] == sent["messages"]
    assert kept["system"] == (
        f"人格\n\n［{len(inside)} 字，紀錄裡不放內容］\n<capabilities>"
    )

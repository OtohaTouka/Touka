"""設定的變動走真的管線，看模型真的收到什麼、快取用不用得到（ADR-0397 第 2 步）.

端點、管線、存檔、記變動的那一份、Claude 轉接都是真的（沙盒）；只有模型與小幫手是假的。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, Final
from unittest.mock import AsyncMock

import pytest
from src.main import app
from src.middleware.layers import environment_notice as layer_module
from src.middleware.layers import tool as tool_module
from src.models.context import PipelineContext
from src.routers import heartbeat
from src.services import recall_service
from src.utils import environment_changes_db
from src.utils.async_db import get_async_db, session_service

from tests.support.environment_web import FIXED, KEPT, SAID, history_of, internet, system_of, told
from tests.support.environment_web import conversation_db as conversation_db
from tests.support.environment_web import pc as pc
from tests.support.environment_web import recall_on as recall_on
from tests.support.environment_web import scope_db as scope_db
from tests.support.environment_web import web as web
from tests.support.local_turn import LEASE
from tests.support.recall_web import MODEL, REPLY, words
from tests.support.session_scope import A

if TYPE_CHECKING:
    from tests.support.environment import Computer
    from tests.support.recall_web import Web

OFF_1: Final = (
    '2030/03/18 01:47 internet turned off in folder "Games" (Touka does not know who or why)'
)
ON_2: Final = (
    '2030/03/18 01:48 internet turned on in folder "Games" (by the user, in the local helper)'
)
OFF_3: Final = OFF_1.replace("01:47", "01:49")


@pytest.fixture(autouse=True)
async def _one_conversation(web: Web, pc: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """一段空的對話；自動想起另外有測試，這裡關掉."""
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    await web.open("talk")


# --- 說一次，之後留在歷史裡 ---


async def test_it_hears_it_once_at_the_very_end_and_remembers_it(web: Web, pc: Computer) -> None:
    assert told(await web.ask("talk", "早")) == []
    assert FIXED in system_of(web.sent[-1])
    await internet(pc, on=False)
    last = await web.ask("talk", "抓一下新聞")
    assert last.startswith("抓一下新聞")
    assert told(last) == [OFF_1]
    assert last.index("<continuity>") < last.index("<local_folders>") < last.index(SAID)
    (notice,) = web.shown("environment_changed")
    assert notice["text"] == "已告訴靈魂：有 1 項設定改過"
    assert web.heard.index('"environment_changed"') < web.heard.index('"content"')
    saved = await web.tree("talk")
    *_, asked, reply = saved["messages"].values()
    assert (asked["content"], reply["content"]) == ("抓一下新聞", REPLY)  # 兩個人說的話裡沒有多字
    (kept,) = reply["notices"]
    assert (kept["kind"], kept["params"]) == ("environment_changed", notice["params"])
    assert "turned off" not in json.dumps(saved, ensure_ascii=False)  # 只存參數
    await internet(pc, on=True)
    assert told(await web.ask("talk", "剛才怎麼了")) == [ON_2]
    assert told(await web.ask("talk", "真的嗎")) == []
    lines = [f"{KEPT}{one}〕\n\n{REPLY}" for one in (OFF_1, ON_2)]
    assert history_of(web.sent[-1]) == ["早", REPLY, "抓一下新聞", lines[0], "剛才怎麼了", lines[1]]


async def test_what_changed_before_they_met_is_not_told(web: Web, pc: Computer) -> None:
    await internet(pc, on=False)
    assert told(await web.ask("talk", "早")) == []
    await internet(pc, on=True)
    assert told(await web.ask("talk", "還在嗎")) == [ON_2]
    await web.open("another")
    assert told(await web.ask("another", "早")) == []


async def test_each_conversation_hears_it_once(web: Web, pc: Computer) -> None:
    await web.ask("talk", "早")
    await web.ask(await web.open("another"), "早")
    await internet(pc, on=False)
    for sid in ("talk", "another"):
        assert told(await web.ask(sid, "在嗎")) == [OFF_1]
        assert told(await web.ask(sid, "在嗎")) == []


async def test_a_reply_that_said_nothing_does_not_count(web: Web, pc: Computer) -> None:
    """什麼都沒回的那一則不會留在歷史裡：下一輪要再說一次."""
    await web.ask("talk", "早")
    await internet(pc, on=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("tests.support.recall_web.REPLY", "")
        assert told(await web.ask("talk", "在嗎")) == [OFF_1]
    assert told(await web.ask("talk", "在嗎")) == [OFF_1]
    assert told(await web.ask("talk", "在嗎")) == []


async def test_asking_it_to_answer_again_tells_it_again(web: Web, pc: Computer) -> None:
    """重新產生：新的那一則前面沒有說過."""
    await web.ask("talk", "早")
    await internet(pc, on=False)
    key = await web.write("talk", "在嗎")
    assert told(await web.answer("talk", key)) == [OFF_1]
    tree = await web.tree("talk")
    await web.save("talk", tree | {"currentId": key})
    web.said += 1
    assert told(await web.answer("talk", key)) == [OFF_1]
    assert told(await web.ask("talk", "真的嗎")) == []


async def test_after_an_older_backup_it_still_hears_what_is_new(web: Web, pc: Computer) -> None:
    """還原了舊備份，號碼從頭發：記著的號碼比發出過的還大，從這段對話開始之後算起，不會一直不說."""
    await web.ask("talk", "早")
    await internet(pc, on=False)
    assert told(await web.ask("talk", "在嗎")) == [OFF_1]
    async with get_async_db() as db:
        await db.execute("DELETE FROM environment_changes")
        await db.execute("UPDATE sqlite_sequence SET seq = 0 WHERE name = 'environment_changes'")
        await db.commit()
    assert told(await web.ask("talk", "然後呢")) == []
    await internet(pc, on=True)
    assert told(await web.ask("talk", "現在呢")) == [ON_2]


# --- 資料夾那一行的「從什麼時候起」 ---


async def test_the_folder_line_says_since_when(web: Web, pc: Computer) -> None:
    line = "it is off for this folder (since 2030/03/18 01:47))"
    first = await web.ask("talk", "早")
    assert "(they may reach the internet)" in first
    await internet(pc, on=False)
    assert line in await web.ask("talk", "在嗎")
    assert line in await web.ask("talk", "在嗎")  # 說過了，這一行照樣每輪寫
    pc.clock.go(8 * 24 * 3600)
    await pc.poll(lease=LEASE)
    await pc.folders("Games", online=())
    old = await web.ask("talk", "在嗎")
    assert "it is off for this folder)" in old


# --- 快取：比對真正送出的位元組（設計第 8 節） ---


def _kept(message: dict[str, Any]) -> str:
    """一則的位元組，拿掉快取斷點的記號."""
    content = message["content"]
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
    bare = [{k: v for k, v in one.items() if k != "cache_control"} for one in parts]
    return json.dumps([message["role"], bare], ensure_ascii=False)


def _same_beginning(before: dict[str, Any], after: dict[str, Any]) -> None:
    """``before`` 斷點以前的每一個位元組，``after`` 都一樣."""
    assert json.dumps([before["system"], before["tools"]], ensure_ascii=False) == json.dumps(
        [after["system"], after["tools"]], ensure_ascii=False
    )
    *earlier, last = before["messages"]
    same = after["messages"][: len(before["messages"])]
    assert [_kept(one) for one in same[:-1]] == [_kept(one) for one in earlier]
    said, tail = last["content"]  # 斷點在他說的話後面、尾端那幾段前面
    assert "cache_control" in said
    assert "cache_control" not in tail
    assert SAID not in said["text"]
    assert _kept(same[-1]) == _kept({"role": "user", "content": said["text"]})


async def test_only_the_tail_changes_from_turn_to_turn(web: Web, pc: Computer) -> None:
    """第 1、2 輪之間、第 3 輪、之後都一樣：每一次請求的開頭就是上一次的."""
    turns = [None, False, True, None, False]
    for number, online in enumerate(turns):
        if online is not None:
            await internet(pc, on=online)
        heard = told(await web.ask("talk", f"第 {number} 句"))
        assert len(heard) == (online is not None)
    for before, after in zip(web.sent, web.sent[1:], strict=False):
        _same_beginning(before, after)
    lines = [one for one in history_of(web.sent[-1]) if one.startswith(KEPT)]
    assert lines == [f"{KEPT}{one}〕\n\n{REPLY}" for one in (OFF_1, ON_2)]


async def test_with_nothing_changed_only_one_sentence_is_new(
    web: Web, pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """沒有變動的兩輪，和這個功能不在時一字不差，除了 system 那一句."""

    async def two_turns(sid: str) -> list[dict[str, Any]]:
        await web.open(sid)
        for text in ("早", "在嗎"):
            await web.ask(sid, text)
        return web.sent[-2:]

    with_it = await two_turns("with")
    with monkeypatch.context() as patch:
        patch.setattr(tool_module, "hears_changes", lambda *_: False)
        patch.setattr(layer_module, "hears_changes", lambda *_: False)
        without = await two_turns("without")
    clock = re.compile(r"<continuity>.*?</continuity>", re.DOTALL)
    for here, there in zip(with_it, without, strict=True):
        mine, theirs = json.dumps(here["system"]), json.dumps(there["system"])
        sentence = re.search(r"\\n- When a setting that affects you changes.*?may do now\.", mine)
        assert sentence is not None
        assert mine.replace(sentence[0], "") == theirs
        assert here["tools"] == there["tools"]
        sent, usual = json.dumps(here["messages"]), json.dumps(there["messages"])
        assert clock.sub("", sent) == clock.sub("", usual)


async def test_the_kept_line_depends_on_nothing_else(
    web: Web, pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一份存檔再組一次：表清空了、時鐘走了、時區換了、資料夾收回了，字都一樣."""
    await web.ask("talk", "早")
    await internet(pc, on=False)
    await web.ask("talk", "在嗎")
    await web.ask("talk", "然後呢")
    before = history_of(web.sent[-1])
    monkeypatch.setenv("TZ", "America/New_York")
    pc.clock.go(400 * 24 * 3600)
    await pc.poll()
    await pc.folders()
    async with get_async_db() as db:
        await db.execute("DELETE FROM environment_changes")
        await db.execute("DELETE FROM environment_seen")
        await db.commit()
    await web.ask("talk", "還有呢")
    assert history_of(web.sent[-1])[: len(before)] == before


async def test_a_home_with_such_a_line_carried_into_another_conversation(
    web: Web, pc: Computer
) -> None:
    """家的內容帶進別的對話：那一行在，名稱不在；家沒有新話時開頭一樣."""
    await web.open("home")
    assert await session_service.set_home("home", A, is_home=True)
    await web.ask("home", "早")
    await internet(pc, on=False)
    await web.ask("home", "在嗎")
    first = json.dumps((await _asked(web, "talk", "早"))["messages"][:-1], ensure_ascii=False)
    assert "internet turned off in one of the user's folders" in first
    assert "Games" not in first
    await _asked(web, "talk", "在嗎")
    before, after = web.sent[-2:]
    _same_beginning(before, after)


async def _asked(web: Web, sid: str, text: str) -> dict[str, Any]:
    await web.ask(sid, text)
    return web.sent[-1]


async def _pulse(web: Web) -> dict[str, Any]:
    """心跳在這段對話裡醒來一次；回模型收到的請求."""
    await web.save("talk", await web.tree("talk"))  # 頁面收尾的那次存檔：沒有等到，心跳會先讓一讓
    web.patch.setattr(heartbeat.model_manager, "check_models_health", AsyncMock())
    ctx, before = PipelineContext(**app.state.context), len(web.sent)
    await heartbeat._process_heartbeat_loop("talk", A, MODEL, ctx, 1, 1, 0.0, "醒來看看")
    assert len(web.sent) == before + 1
    return web.sent[-1]


async def test_a_heartbeat_between_two_turns(web: Web, pc: Computer) -> None:
    """人、心跳、人：歷史逐段相同；心跳不說電腦的變動，也不把「說到哪裡」往前推."""
    await web.ask("talk", "早")
    await internet(pc, on=False)
    before = await _asked(web, "talk", "在嗎")
    await internet(pc, on=True)
    alone = await _pulse(web)
    assert SAID not in json.dumps(alone)
    assert "Games" in json.dumps(alone)  # 以前告訴過它的那一行，和人說話時一字不差
    assert FIXED not in system_of(alone)
    *_, woke = (await web.tree("talk"))["messages"].values()
    assert "notices" not in woke
    after = await _asked(web, "talk", "剛才呢")
    assert told(words(after["messages"][-1])) == [ON_2]
    _same_beginning(before, after)
    known = history_of(alone)
    assert history_of(after)[: len(known)] == known


# --- 查不到、等太久、寫不進去：照常回覆 ---


_recent = environment_changes_db.recent


async def _slow(*asked: Any) -> Any:
    """慢，但最後查得到：等它的話就會說出來."""
    await asyncio.sleep(2)
    return await _recent(*asked)


@pytest.mark.parametrize(
    ("broken", "why"),
    [
        ("no table", "(OperationalError)"),
        ("raises", "(OSError)"),
        ("slow", "in time"),
        ("cannot be told", "(ZeroDivisionError)"),
    ],
)
async def test_a_reply_comes_as_usual_when_it_cannot_be_read(
    web: Web,
    pc: Computer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken: str,
    why: str,
) -> None:
    await web.ask("talk", "早")
    await internet(pc, on=False)
    with monkeypatch.context() as patch:
        if broken == "no table":
            await _rename("environment_changes", "moved_away")
        elif broken == "slow":
            patch.setattr(layer_module, "WAIT_SECONDS", 0.05)
            patch.setattr(environment_changes_db, "recent", _slow)
        elif broken == "raises":
            patch.setattr(environment_changes_db, "recent", AsyncMock(side_effect=OSError))
        else:
            patch.setattr(layer_module, "gather", lambda *_, **__: 1 / 0)
        last = await web.ask("talk", "在嗎")
        assert told(last) == []
        assert "<local_folders>" in last
        assert web.shown("environment_changed") == []
    logged = [one for one in caplog.messages if one.startswith("Setting changes could not")]
    assert len(logged) == 1  # 看得出為什麼沒說
    assert why in logged[0]
    if broken == "no table":
        await _rename("moved_away", "environment_changes")
    assert history_of(web.sent[-1])[-1] == REPLY
    assert told(await web.ask("talk", "在嗎")) == [OFF_1]  # 下一輪再說


async def _rename(table: str, name: str) -> None:
    async with get_async_db() as db:
        await db.execute(f"ALTER TABLE {table} RENAME TO {name}")
        await db.commit()


async def test_a_table_that_cannot_be_read_costs_one_wait(
    web: Web, pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """資料夾那一層和這一層共用同一次查詢，也只等同一次."""
    asked = AsyncMock(side_effect=OSError)
    monkeypatch.setattr(environment_changes_db, "recent", asked)
    await web.ask("talk", "早")
    assert asked.await_count == 1

"""說到哪裡、什麼時候改的、VS Code 那條路、存好設定就看一眼（ADR-0397 第 2 步）."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.middleware.layers import environment_notice as layer_module
from src.middleware.layers.environment_notice import SINCE_MS, Known, Line, line_of, since
from src.models.environment import ChangeKind, EnvironmentChange
from src.models.identity import AgentIdentity
from src.services import dispatcher
from src.services.environment_record import get_environment_record
from src.services.hooks import lifecycle
from src.services.local_folder_souls import folder_key
from src.utils import environment_changes_db
from src.utils.async_db import get_async_db, session_service

from tests.support.local_turn import place_of
from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

SOUL: Final = "Touka"
AT: Final = 1_767_074_700_000  # 2025/12/30 14:05（台北）
GAMES: Final = folder_key(place_of("Games"))


# --- 說到哪裡：只看現在這條線、真的留在歷史裡的回覆 ---


def _tree(*nodes: dict[str, Any], current: str | None = None) -> dict[str, Any]:
    kept = {}
    above = None
    for one in nodes:
        kept[one["id"]] = {"parentId": above} | one
        above = one["id"]
    return {"messages": {"messages": kept, "currentId": current or above}, "project_id": "p"}


def _user(name: str, at: Any = AT) -> dict[str, Any]:
    return {"id": name, "role": "user", "content": "嗨", "timestamp": at}


def _told(name: str, upto: Any = 7, soul: Any = SOUL, content: str = "好", **more: Any
          ) -> dict[str, Any]:
    params = {"v": 1, "soul": soul, "upto_own": upto, "count": 1}
    notice = {"kind": "environment_changed", "params": params}
    return {"id": name, "role": "assistant", "content": content, "notices": [notice]} | more


STEP: Final = {"id": "c", "tool": "read", "status": "done"}
FAILED: Final = STEP | {"status": "error"}


@pytest.mark.parametrize(
    ("nodes", "upto"),
    [
        ([_user("u1"), _told("a1", 7), _user("u2"), _told("a2", 9), _user("u3")], 9),
        ([_user("u1"), _told("a1", 7), _user("u2"), _told("a2", 9, soul="別人"), _user("u3")], 7),
        ([_user("u1"), _told("a1", 7), _user("u2"), _told("a2", 9, content=""), _user("u3")], 7),
        ([_user("u1"), _told("a1", 7, content="", steps=[STEP]), _user("u2")], 7),
        ([_user("u1"), {"id": "a1", "role": "assistant", "content": "好"}, _user("u2")], None),
        ([_user("u1"), _told("a1", "7"), _user("u2")], None),
        ([_user("u1"), _told("a1", True), _user("u2")], None),
        ([_user("u1"), _told("a1", -1), _user("u2")], None),
    ],
)  # fmt: skip
def test_how_far_it_was_told(nodes: list[dict[str, Any]], upto: int | None) -> None:
    line = line_of(_tree(*nodes), SOUL)
    assert line == Line(upto, None, ("u1", AT), "p")


def test_another_branch_does_not_count() -> None:
    """編輯舊訊息、切到別的分支：只看那條線上的回覆."""
    session = _tree(_user("u1"), _told("a1", 7), _user("u2"), _told("a2", 9))
    session["messages"]["messages"]["u2b"] = _user("u2b") | {"parentId": "a1"}
    session["messages"]["currentId"] = "u2b"
    assert line_of(session, SOUL).upto == 7


@pytest.mark.parametrize(
    ("last", "failed_from"),
    [
        (_told("a2", steps=[STEP, FAILED]), AT + 5),
        (_told("a2", steps=[STEP]), None),
        (_told("a2", content="", steps=[FAILED]), AT + 5),
        ({"id": "a2", "role": "assistant", "content": "", "steps": []}, AT),  # 不算數：看更早那則
    ],
)
def test_when_the_last_reply_had_a_failed_step(last: dict[str, Any], failed_from: int) -> None:
    first = _told("a1", steps=[FAILED])
    line = line_of(_tree(_user("u1"), first, _user("u2", AT + 5), last, _user("u3")), SOUL)
    assert line.failed_from == failed_from


def test_a_failed_step_without_a_time_is_from_the_start() -> None:
    line = line_of(_tree(_user("u1", None), _told("a1", steps=[FAILED]), _user("u2")), SOUL)
    assert (line.failed_from, line.first) == (0, ("u1", None))


def test_the_first_message_starts_the_conversation_now() -> None:
    """正在說的就是第一則：瀏覽器的時鐘慢了，也不會倒出開始以前的變動."""
    assert line_of(_tree(_user("u1")), SOUL).first == ("u1", None)
    for empty in ({"messages": {}}, {"messages": None}, {}):  # 存檔少了欄位也照常說話
        assert line_of(empty, SOUL) == Line(None, None, ("", None), "")


@pytest.mark.parametrize(
    "broken",
    [
        {"notices": "x"}, {"notices": [1, None, {"kind": "environment_changed"}]},
        {"notices": [{"kind": "environment_changed", "params": [1]}]},
        {"steps": {"a": 1}}, {"steps": [1, None, {}]}, {"content": None}, {"content": ["x"]},
        {"content": 5}, {"role": None}, {"timestamp": "昨天"},
    ],
)  # fmt: skip
def test_a_broken_reply_never_stops_the_conversation(broken: dict[str, Any]) -> None:
    nodes = [_user("u1"), _told("a1") | broken, _user("u2") | {"timestamp": {}}]
    assert line_of(_tree(*nodes), SOUL).upto in (None, 7)


# --- 資料夾那一行的「從什麼時候起」 ---


def _off(**more: Any) -> EnvironmentChange:
    fields = {"seq": 5, "kind": "network", "subject": GAMES, "name": "Games", "person": "me",
              "before": "on", "value": "off", "by": "user", "since_ms": AT}  # fmt: skip
    return EnvironmentChange(**(fields | more))


@pytest.mark.parametrize(
    ("rows", "later", "says"),
    [
        ([_off()], 60_000, True),
        ([_off()], SINCE_MS, True),
        ([_off()], SINCE_MS + 1, False),  # 太久以前
        ([_off()], -1, False),  # 時鐘往回調過
        ([_off(after_ms=AT - 1)], 0, False),  # 時間不準
        ([_off(before="off", value="on")], 0, False),  # 和現在對不上
        ([_off(), _off(seq=6, before="off", value="on")], 0, False),  # 只看最新的一筆
        ([_off(before="off", value="on"), _off(seq=6)], 0, True),
        ([_off(subject="0" * 64)], 0, False),
        ([_off(kind="folder", before="run", value="read")], 0, False),
        ([], 0, False),
    ],
)
def test_since_when(
    monkeypatch: pytest.MonkeyPatch, rows: list[EnvironmentChange], later: int, says: bool
) -> None:
    monkeypatch.setattr(layer_module, "get_current_epoch_ms", lambda: AT + later)
    known = Known(rows, 9, None)
    found = since(known, ChangeKind.NETWORK, place_of("Games"), "off")
    assert found == (" (since 2025/12/30 14:05)" if says else "")
    assert since(None, ChangeKind.NETWORK, place_of("Games"), "off") == ""


# --- 讀那張表 ---


async def test_a_row_it_cannot_understand_is_skipped(empty_session_db: Any) -> None:
    """較新的版本寫的種類、不對的值：少那一筆，不是全部不說；號碼照樣算到最大."""
    insert = (
        "INSERT INTO environment_changes (kind, subject, name, person, told, before, value, by, "
        "since_ms) VALUES (?, ?, 'Games', ?, ?, 'on', 'off', 'user', 1)"
    )
    rows = [
        ("network", GAMES, "me", '{"souls": ["Touka"], "projects": []}'),
        ("weather", GAMES, "me", None), ("network", GAMES, "me", "{"),
        ("network", GAMES, "other", None),
    ]  # fmt: skip
    async with get_async_db() as db:
        await db.executemany(insert, rows)
        await db.commit()
        found, latest = await environment_changes_db.recent(db, "me")
        assert await environment_changes_db.recent(db, "nobody") == ([], 0)
        await db.execute("DELETE FROM environment_changes WHERE person = 'other'")
        assert (await environment_changes_db.recent(db, "me"))[1] == latest  # 刪掉的號碼也算發過
    assert [one.told.souls for one in found if one.told] == [["Touka"]]
    assert len(found) == 1
    assert latest == found[0].seq + 3


async def test_it_reads_at_most_a_thousand(
    empty_session_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environment_changes_db, "MOST_READ", 2)
    async with get_async_db() as db:
        for n in range(4):
            await db.execute(
                "INSERT INTO environment_changes (kind, person, before, value, by, since_ms) "
                "VALUES ('lease', 'me', 'none', 'on', 'user', ?)", (n + 1,))
        found, latest = await environment_changes_db.recent(db, "me")
    assert [one.since_ms for one in found] == [3, 4]  # 最新的，由舊到新
    assert latest == found[-1].seq


# --- VS Code 那條路 ---

NOTICE: Final = {
    "type": "turn_notice", "kind": "environment_changed", "text": "已告訴靈魂：有 1 項設定改過",
    "params": {"v": 1, "soul": SOUL, "upto_own": 7, "count": 1},
}  # fmt: skip


@pytest.mark.parametrize(
    ("words", "failed", "kept"),
    [("好", False, True), ("", False, False), ("", True, True)],
    ids=["said something", "said nothing", "failed"],
)
async def test_the_ide_gets_it_first_and_an_empty_reply_is_not_saved(
    empty_session_db: Any, monkeypatch: pytest.MonkeyPatch, words: str, failed: bool, kept: bool
) -> None:
    who, sent = AgentIdentity(agent_id="DebugAgent"), []
    tree = {"messages": {"u": {"id": "u", "role": "user", "content": "嗨", "parentId": None}},
            "currentId": "u"}  # fmt: skip
    await session_service.upsert_session("ide", "標題", tree, identity=who)

    async def answer() -> AsyncIterator[str]:
        if words:
            yield f"data: {json.dumps({'choices': [{'delta': {'content': words}}]})}\n\n"

    async def append(_sid: str, chunk: str, **_: Any) -> bool:
        sent.append(chunk)
        return True

    async def finish(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(dispatcher.stream_buffer_service, "append", append)
    monkeypatch.setattr(dispatcher.stream_buffer_service, "finish", finish)
    monkeypatch.setattr(dispatcher, "_maybe_trim_after_chat", AsyncMock())  # 測試結束了它還在查
    context = {layer_module.NOTICE_KEY: NOTICE, "model_failed": failed}
    await dispatcher._pump_stream_to_buffer(answer(), "ide", "m", who, context=context)
    assert '"environment_changed"' in sent[0]
    session = await session_service.get_session_by_id("ide")
    assert session is not None
    replies = [one for one in session["messages"]["messages"].values() if one["role"] != "user"]
    assert [one["notices"][0]["params"] for one in replies] == [NOTICE["params"]] * kept


# --- 存好設定就看一眼 ---


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    order: list[str] = []
    monkeypatch.setattr(lifecycle, "_notify", lambda *_, **__: order.append("hooks"))
    lifecycle.on_config_change(lambda: order.append("look"))
    yield order
    lifecycle.on_config_change(None)


def test_saving_a_setting_asks_for_a_look(heard: list[str]) -> None:
    lifecycle.notify_config_change("mcp")
    assert heard == ["hooks", "look"]
    lifecycle.notify_config_change("restore")  # 接受還原時就通知，那時還沒有改
    assert heard == ["hooks", "look", "hooks"]
    lifecycle.on_config_change(None)
    lifecycle.notify_config_change("mcp")
    assert heard == ["hooks", "look", "hooks", "hooks"]


def test_a_look_that_fails_never_fails_the_save(
    heard: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    lifecycle.on_config_change(lambda: 1 / 0)
    lifecycle.notify_config_change("mcp")
    assert heard == ["hooks"]
    assert "the setting is saved" in caplog.text


def test_touka_connects_the_two_while_it_runs() -> None:
    with TestClient(app):
        assert lifecycle._config_listener == get_environment_record().look_soon
    assert lifecycle._config_listener is None

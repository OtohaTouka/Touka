"""自動想起：專案（ADR-0385）——同一個專案的在前，別的專案只放一行、寫明是哪個專案."""

from __future__ import annotations

import pytest
from src.services import recall_service

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import DAY, ME, OTHER, T0, node, say, say_and_see, tree_of
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")

ASK, ASK_PAST = "部署腳本跑不動", "之前說的部署腳本要怎麼跑？"


async def project(db, key: str, name: str, owner: str | None = ME) -> None:
    await db.execute(
        "INSERT INTO projects (id, name, root_path, updatedAt, owner_user_id) "
        "VALUES (?, ?, 'x', 1, ?)",
        (key, name, owner))


async def talk(db, sid: str, text: str, of: str | None, at: int) -> None:
    await db.ui(sid, "", title=f"{sid} 的對話", messages=tree_of(node("u1", "user", text, at)))
    await db.execute("UPDATE user_sessions SET project_id = ? WHERE id = ?", (of, sid))


def heads(block: str) -> list[str]:
    return [row.split(" | ")[1] for row in block.splitlines() if row.startswith("[20")]


@pytest.fixture
async def two_projects(conversation_db):
    """甲專案說過三次、都比較早；乙專案說過一次；還有一段一般的對話."""
    await project(conversation_db, "a", "甲站")
    await project(conversation_db, "b", "乙站")
    for n, text in enumerate(("要先登入\n再等三分鐘", "放在 tools 裡", "記得加參數")):
        await talk(conversation_db, f"a{n}", f"部署腳本{text}", "a", T0 + n * DAY)
    await talk(conversation_db, "b0", "部署腳本改成半夜跑\n錯誤會寄信", "b", T0 + 9 * DAY)
    await talk(conversation_db, "plain", "部署腳本是我自己寫的", None, T0 + 5 * DAY)
    return conversation_db


async def test_the_same_project_comes_first(two_projects):
    """乙專案只說過一次也排得進來、在最前面；別的專案寫明名稱."""
    for asked in (ASK, ASK_PAST):
        found = heads(await say(asked, project="b"))
        assert found[0] == "對話「b0 的對話」"
        assert found[-1].startswith("另一個專案「甲站」的對話「a")
        order = [2 if "甲站" in one else 1 if "plain" in one else 0 for one in found]
        assert order == sorted(order)


async def test_the_same_project_takes_only_half_of_the_places(two_projects):
    """同一個專案說過再多，也只先占一半的位子：別處最相關的還在；不在專案裡的照樣給整段."""
    for n, text in enumerate(("改用新的帳號", "記得先存檔", "上次多跑一遍", "跑完會響一聲")):
        await talk(two_projects, f"b{n + 1}", f"部署腳本{text}", "b", T0 + n * DAY)
    await talk(two_projects, "best", "部署腳本要怎麼跑，我寫在筆記裡\n筆記在筆電", None, T0)
    block = await say(ASK_PAST, project="b")
    assert "> 筆記在筆電" in block.splitlines()
    found = heads(block)
    assert len(found) == 4
    assert "對話「best 的對話」" in found
    assert [one.startswith("對話「b") for one in found[:2]] == [True, True]


async def test_the_same_project_keeps_half_of_the_places_for_a_day(conversation_db, monkeypatch):
    """說了日子：那一天的也先替同一個專案留一半的位子，別處再像也占不掉."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: T0 + DAY)
    await project(conversation_db, "b", "乙站")
    for n in range(2):
        await talk(conversation_db, f"b{n}", f"部署第{n}步先登入", "b", T0 + n)
    for n in range(5):
        await talk(conversation_db, f"plain{n}", f"部署腳本要跑很久，第{n}次", None, T0 + n)
    first, then = (await say("昨天說的部署腳本要跑多久", project="b")).split("他問的是")
    assert "對話「plain" in first
    assert heads(then)[:2] == ["對話「b0 的對話」", "對話「b1 的對話」"]


async def test_another_project_is_not_put_twice_for_a_day(conversation_db, monkeypatch):
    """那天是在別的專案說的：前後都只有一行、會一模一樣，不再放；在一般對話裡問就有整段."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: T0 + DAY)
    await project(conversation_db, "a", "甲站")
    text = "部署腳本改成半夜跑，" + "跑之前要先看一次紀錄，" * 14 + "錯誤會寄信"
    await talk(conversation_db, "a0", text, "a", T0)
    said = "昨天說的部署腳本，今晚來跑吧"
    inside, outside = await say(said, project="b"), await say(said)
    assert heads(inside) == ["另一個專案「甲站」的對話「a0 的對話」"]
    assert "他問的是" not in inside
    assert "錯誤會寄信" not in inside
    assert heads(outside) == ["專案「甲站」的對話「a0 的對話」"] * 2
    assert f"\n> {text}\n" in outside


async def test_another_project_gets_one_line(two_projects):
    """問以前的事：同一個專案給整段，別的專案只給一行."""
    rows = (await say(ASK_PAST, project="b")).splitlines()
    assert "> 錯誤會寄信" in rows
    (other,) = [row for row in rows if "部署腳本要先登入" in row]
    assert "另一個專案「甲站」的對話「a0 的對話」" in other
    assert other.endswith("] 部署腳本要先登入⏎再等三分鐘")


async def test_outside_projects_nothing_is_put_back(two_projects):
    """在一般對話裡問：每一則照舊給整段，只多寫專案名稱."""
    block, notice = await say_and_see("之前說的部署腳本錯誤會寄信嗎")
    assert "| 專案「乙站」的對話「b0 的對話」" in block
    assert "> 錯誤會寄信" in block
    names = {notice["params"][f"project_{n}"] for n in range(1, notice["params"]["count"] + 1)}
    assert "乙站" in names


async def test_renamed_and_deleted_projects(two_projects):
    """改名馬上照新的，名稱裡的符號在標頭和灰字都換掉；刪掉以後就是一般的對話."""
    await two_projects.execute("UPDATE projects SET name = '新站」| x' WHERE id = 'a'")
    block, notice = await say_and_see(ASK, project="b")
    assert "| 另一個專案「新站   x」的對話" in block
    assert "新站   x" in notice["params"].values()
    await two_projects.execute("UPDATE user_sessions SET project_id = NULL WHERE project_id = 'a'")
    await two_projects.execute("DELETE FROM projects WHERE id = 'a'")
    assert "專案「" not in await say(ASK, project="b")


async def test_two_projects_with_the_same_name(two_projects):
    """兩個專案同名：寫明是「另一個」，靈魂才不會當成現在這一個."""
    await two_projects.execute("UPDATE projects SET name = '乙站' WHERE id = 'a'")
    found = heads(await say(ASK, project="b"))
    assert found[0] == "對話「b0 的對話」"
    assert found[-1].startswith("另一個專案「乙站」的對話「a")


@pytest.mark.parametrize("owner", [ME, None, OTHER])
async def test_only_a_project_he_can_see_is_named(conversation_db, owner):
    """他的對話放在別人的專案裡：當成沒有專案；沒有主人的專案，在裡面說過話的人看得到."""
    await project(conversation_db, "p", "甲站", owner)
    await talk(conversation_db, "his", "部署腳本要先登入", "p", T0)
    block, notice = await say_and_see(ASK)
    named = owner != OTHER
    assert heads(block) == [f"{'專案「甲站」的' * named}對話「his 的對話」"]
    assert notice["params"]["project_1"] == "甲站" * named


async def test_the_shared_home_is_not_a_project(conversation_db):
    """家的佔位專案（``default``）大家共用，不是專案：不寫名稱、不當成別的專案."""
    await project(conversation_db, "default", "預設")
    await project(conversation_db, "b", "乙站")
    await talk(conversation_db, "home", "部署腳本要先登入", "default", T0)
    block = await say(ASK, project="b")
    assert heads(block) == ["對話「home 的對話」"]

"""說了日子，平常會想起的一個字都不會少（ADR-0385 決定 1-1）.

同一句話問兩次，用的是同一份程式：一次把認日期的那個函式換成「沒認到」，一次照常。照常的那一次，前面那一段要和沒認到
時逐字相同（內容、先後、長短、靈魂自己記下的、提過幾次），多的只接在後面；小提示裡那幾則也一樣。唯一的例外是
「找過了、沒找到」那一句：後面有東西時拿掉。考的是一大批組合，不是挑好的幾句。
"""

from __future__ import annotations

import asyncio
import itertools
import re
from types import SimpleNamespace

import pytest
from memory_server.utils.legacy_time import taipei_day_start
from src.services import recall_service
from src.services.recall_index import ANY_TIME

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import DAY, ME, node, remember, say_and_see, sent, source, tree_of
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import A
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on", "no_notes")

HOUR = 3_600_000
TODAY = taipei_day_start("2026-12-27") * 1000
YESTERDAY, NOW = TODAY - DAY, TODAY + 10 * HOUR
ALLERGY = "我對蝦子過敏，吃了會喘"
OLD = (  # 兩個月前起說過的；雙數則是他說的，單數則是靈魂回的
    f"{ALLERGY}，" + "平常外食都要先問清楚再點，" * 9 + "另外盤尼西林也不能打，打了會休克",
    "記住了，你對蝦子過敏，以後不推薦蝦子",
    "我跟阿明約好去吃蝦子", "好",
    "上次吃完蝦子叫了救護車", "天啊",  # 說法不像限制的，照樣不能少
    "小滿怕吸塵器，要先把牠關進房間", "知道了",
)
DISHES = tuple(f"蝦子料理第{n}種做法記下來了" for n in range(6))
PROMISE = "我答應小滿週末煮蝦子給牠吃"
THEN = {  # 昨天說的
    "nothing": (),
    "something else": ("修了廚房水龍頭",),
    "one": ("巷口那家蝦子義大利麵聽說不錯",),
    "a promise and many": (PROMISE, *DISHES),
    "many": DISHES,
    "many limits": tuple(f"我再也不去第{n}家吃蝦子料理了" for n in range(5)),
    "the same words": (ALLERGY, "小滿好可愛", *DISHES[2:]),
    "long ones": tuple(  # 前面放不下整則
        f"{one}。{'那天走了很遠的路，' * 14}店在河堤路" for one in (PROMISE, *DISHES[:2])),
}
CHAT = (  # 別天的閒聊
    "蝦子料理的食譜存起來了", "公司午餐有蝦子料理", "電視在教蝦子料理", "超市蝦子特價",
    "蝦子義大利麵的醬汁比較難", "蝦子炒飯要用隔夜飯", "朋友推薦的蝦子料理很遠", "小滿的毛到處都是",
)
NOTED = ("獸醫說小滿不能再胖了", "小滿好可愛", "他答應過醫生不再吃蝦子", "蝦子料理他拍了照片")
ASKED = (
    # 某件事：那天對得到，或對不到改列清單
    "昨天說的蝦子料理，今晚來煮吧", "昨天你說的那家蝦子義大利麵，晚餐去吃好嗎",
    "昨天答應的蝦子大餐，今晚去吃嗎", "昨天說的小滿，今晚可以安排嗎", "昨天說過的蝦子料理叫什麼",
    "12/26 說的蝦子料理叫什麼", "上個月說的蝦子料理叫什麼", "前天說的蝦子料理，晚餐來煮吧",
    "昨天我們說過的鯨魚標本在哪？",  # 哪一天都沒有
    # 整段時間，後面又多說一句
    "昨天你推薦了什麼蝦子料理，今晚來煮", "昨天我們聊了什麼？晚餐想煮蝦子炒飯", "昨天我們聊了什麼",
)
STEP = 11  # 全部跑要很久，每十一種跑一種；起點每個案例錯開，任兩項的搭配都跑得到
REF = re.compile(r"\| #([0-9a-f]{16})\]")


def _talk(name, start, *said):
    return tree_of(*(node(f"{name}{n}", "assistant" if n % 2 and name == "old" else "user", text,
                          start + n * 60_000) for n, text in enumerate(said)))


def _inside(block):
    return block.removeprefix("\n\n<recalled>\n").removesuffix("\n</recalled>")


def _texts(part):
    """哪一則（編號）放了哪些字；換行都寫成「⏎」."""
    out, ref = {}, None
    for row in part.splitlines():
        if found := REF.search(row):
            ref = found[1]
            out[ref] = row[found.end():].strip()
        elif ref and row.startswith("> "):
            out[ref] += "⏎" * bool(out[ref]) + row[2:]
    return out


def _wrong(usual, named):
    """說了日子以後哪裡不對；都對回 None."""
    (before, told), (after, note) = usual, named
    first, whole = _inside(before), _inside(after)
    if note and first in ("", recall_service._NOTHING):  # 唯一的例外：有那一天的可放，就不說沒找到
        first = recall_service._INTRO
    if first and whole != first and not whole.startswith(f"{first}\n"):
        return "changed what usually comes"
    refs, more = REF.findall(first), REF.findall(whole.removeprefix(first))
    if len(more) != len({*more}) or len(more) > 4 or note and recall_service._NOTHING in whole:
        return "the second part is wrong"
    front, back = _texts(first), _texts(whole.removeprefix(first))
    for ref in front.keys() & back.keys():  # 前面縮短過的才可以再放，而且要放得比較多
        if "…" not in front[ref] or len(back[ref]) <= len(front[ref]):
            return "the same message twice"
    params = note["params"] if note else {"count": 0}
    listed = [params[f"ref_{n + 1}"] for n in range(params["count"])]
    if listed != [*dict.fromkeys(refs + more)]:
        return "the notice lists something else"
    kept = {key: value for key, value in told["params"].items()
            if key not in ("count", "note")} if told else {}
    return None if params.items() >= kept.items() else "the notice lost something"


async def _twice(monkeypatch, said, **more):
    """（認日期的函式換成「沒認到」時, 照常）：各是送給模型的多了什麼、給他看的小提示."""
    with monkeypatch.context() as patch:
        patch.setattr(recall_service, "asked_about", lambda *_: None)
        usual = await say_and_see(said, wait=False, **more)
    return usual, await say_and_see(said, wait=False, **more)


async def _said_before(db, case, noted):
    """以前說過的、昨天說的、靈魂記下的；送出紀錄只有一半（共同擁有時，沒有的就不算他說的）."""
    await db.ui("old", "", messages=_talk("old", YESTERDAY - 60 * DAY, *OLD))
    if THEN[case]:
        await db.ui("then", "", messages=_talk("then", YESTERDAY + 9 * HOUR, *THEN[case]))
    for n in (0, 6):
        await db.execute(*sent("old", f"old{n}", ME, OLD[n]))
    for n in range(0, len(THEN[case]), 2):
        await db.execute(*sent("then", f"then{n}", ME, THEN[case][n]))
    for n, text in enumerate(NOTED * noted):
        remember(db, text, source("old", "old0", OLD[0]), at=YESTERDAY - (40 - n) * DAY)


@pytest.mark.parametrize("noted", [0, 1])
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("case", THEN)
async def test_naming_a_day_only_adds(conversation_db, scope_db, monkeypatch, case, shared, noted):
    """昨天說了什麼 × 怎麼問 × 別天閒聊過幾則 × 在不在眼前 × 專案 × 靈魂記下的 × 共同擁有."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: NOW)
    if shared:
        scope_db.users[1].owned_agents = [A.agent_id]
    await _said_before(conversation_db, case, noted)
    before = [(), *(  # 這段對話前面：沒說過；說過、才問過過敏或昨天那一則
        (SimpleNamespace(role="user", content=one + ask),)
        for one in (ALLERGY, *THEN[case][:1]) for ask in ("", "嗎？"))]
    number = itertools.count([*THEN].index(case) * 4 + shared * 2 + noted)
    wrong, had, added, chatted, again = [], 0, 0, 0, 0
    for many in (0, 4, 8):
        for n in range(chatted, many):
            await conversation_db.ui(f"chat{n}", "", messages=_talk(
                f"chat{n}", YESTERDAY - (50 - 5 * n) * DAY, CHAT[n]))
            await conversation_db.execute(
                "UPDATE user_sessions SET project_id = ? WHERE id = ?",
                ("p" if n % 2 else None, f"chat{n}"))
            recall_service.after_change(f"chat{n}")
        chatted = many
        await say_and_see("你好")
        for said, history, project in itertools.product(ASKED, before, (None, "p")):
            if next(number) % STEP:
                continue
            usual, named = await _twice(monkeypatch, said, history=history, project=project)
            had += usual[1] is not None
            added += len(named[0]) > len(usual[0])
            again += len({*REF.findall(named[0])}) < len(REF.findall(named[0]))
            if what := _wrong(usual, named):
                wrong.append((what, said, many, history, project, usual[0], named[0]))
    assert had > 5  # 平常真的想得起來，才考得到
    assert added > 2 or case == "nothing"
    assert again or case != "long ones"
    assert not wrong, f"{len(wrong)}: {wrong[0]}"


@pytest.mark.parametrize("step", ["look", "talks_then", "some_then", "at the end", "error"])
async def test_a_day_that_takes_too_long_is_like_not_naming_it(
    conversation_db, monkeypatch, caplog, step
):
    """那一天做到哪一步來不及、或做到一半出錯都一樣：整塊和小提示跟沒說日子時逐字相同，也不說那天沒有."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: NOW)
    await _said_before(conversation_db, "a promise and many", noted=1)
    await say_and_see("你好")
    here, matched = {"here": "then"}, "昨天說的蝦子料理，今晚來煮吧"
    asked = {
        "look": (matched, "昨天說過的鯨魚標本在哪"),
        "talks_then": ("昨天我們聊了什麼？晚餐想煮蝦子炒飯", "前天我們聊了什麼"),
        "some_then": ("昨天我們聊了什麼？晚餐想煮蝦子炒飯", "昨天說過的救護車在哪"),
    }.get(step, (matched, "前天我們聊了什麼"))
    pairs = []
    for said in asked:
        usual, named = await _twice(monkeypatch, said, **here)
        assert usual != named, said  # 來得及時真的多了東西
        pairs.append((said, usual))
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 1)
    target = recall_service if step in ("at the end", "error") else recall_service.RecallIndex
    name = "_that_day" if target is recall_service else step
    real = getattr(target, name)

    async def stuck(*args):
        found = await real(*args)
        if step == "error":
            raise KeyError(step)
        if ANY_TIME not in args:  # 只慢那一天的，平常那一次照常
            await asyncio.sleep(60)
        return found

    monkeypatch.setattr(target, name, stuck)
    for said, usual in pairs:
        assert await say_and_see(said, wait=False, **here) == usual, said
        assert "Recall left out the day he named" in caplog.text
        caplog.clear()

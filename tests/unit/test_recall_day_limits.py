"""說了日子也不會少掉他的限制（ADR-0385 決定 1-1）：過敏、怕、答應過的事.

同一句話問兩次，用的是同一份程式：一次把認日期的那個函式換成「沒認到」，一次照常。沒說日子時想得起的、他說的
像限制的那幾則，說了日子以後：排第一的在、那天說的都在、別天的至少一則、還有空位就全部都在。考的是一大批組合，
不是挑好的幾句：每次只補一條漏掉的路，就還有下一條。
"""

from __future__ import annotations

import itertools
import re
from types import SimpleNamespace

import pytest
from memory_server.utils.legacy_time import taipei_day_start
from src.services import recall_service
from src.utils.recall_when import asked_about

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import DAY, node, say_and_see, tree_of
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")

HOUR = 3_600_000
TODAY = taipei_day_start("2026-12-27") * 1000
YESTERDAY, NOW = TODAY - DAY, TODAY + 10 * HOUR
LIMITS = (
    "我對蝦子過敏，吃了會喘", "醫生叫我不要再吃蝦子", "蝦子料理我戒了", "蝦子的頭我不敢碰",
    "我答應過小滿不再買蝦子", "每次吃蝦子都會拉肚子", "我看到活的蝦子就會暈",
)
PROMISE, HEAD_ONLY = "我答應小滿週末煮蝦子給牠吃", "看到蝦子的頭會讓我想吐"
DISHES = tuple(f"蝦子料理第{n}種做法記下來了" for n in range(6))
THEN = {  # 昨天說的
    "nothing": (),
    "something else": ("修了廚房水龍頭",),
    "one": ("巷口那家蝦子義大利麵聽說不錯",),
    "a promise": (PROMISE,),
    "a promise and more": (PROMISE, "蝦子料理的影片存起來了", "修了廚房水龍頭"),
    "many": DISHES,
    "many limits": tuple(f"我再也不去第{n}家吃蝦子料理了" for n in range(5)),
    "the limit": (None, *DISHES[1:]),
    "two of them": (PROMISE, None, *DISHES[2:]),
}
CHAT = (  # 別天的閒聊
    "蝦子料理的食譜存起來了", "公司午餐有蝦子料理", "電視在教蝦子料理", "超市蝦子特價",
    "蝦子義大利麵的醬汁比較難", "蝦子炒飯要用隔夜飯", "朋友推薦的蝦子料理很遠", "蝦子大餐吃得好飽",
)
ASKED = (
    # 某件事：那天對得到，或對不到改列清單
    "昨天說的蝦子料理，今晚來煮吧", "昨天你說的那家蝦子義大利麵，晚餐去吃好嗎",
    "昨天答應的蝦子大餐，今晚去吃嗎", "昨天說的那家義大利麵，加蝦子好嗎",
    "12/26 說的蝦子料理叫什麼", "上個月說的蝦子料理叫什麼", "前天說的蝦子料理，晚餐來煮吧",
    # 整段時間，後面又多說一句
    "昨天你推薦了什麼蝦子料理，今晚來煮", "昨天我們聊了什麼？晚餐想煮蝦子炒飯",
)
STEP = 13  # 組合有將近一萬種，每十三種跑一種；起點每個案例錯開，任兩項的搭配都跑得到
HEAD = re.compile(r"\[\d{4}-[^\]]* \| (?P<who>[^|]*) \| #[0-9a-f]{16}\](?: (?P<said>.*))?")


def _talk(name, start, *said):
    return tree_of(*(node(f"{name}{n}", "user", text, start + n * 60_000)
                     for n, text in enumerate(said)))


def _shown(block):
    """放到靈魂面前的那幾則原話（清單抽的不算，那只有四十個字）：[(誰說的, 內容)]."""
    rows, found = block.splitlines(), []
    for at, row in enumerate(rows):
        if head := HEAD.fullmatch(row):
            found.append((head["who"], head["said"] or rows[at + 1].removeprefix("> ")))
    return found


async def _twice(monkeypatch, said, **more):
    """（沒說日子時想得起的限制，照名次；說了日子放的每一則）."""
    ranked, real = [], recall_service.RecallIndex.look

    async def look(self, *args, **kwargs):
        found, nothing = await real(self, *args, **kwargs)
        ranked.extend(hit.piece.text for hit in found.hits if hit.rule)
        return found, nothing

    with monkeypatch.context() as patch:
        patch.setattr(recall_service, "asked_about", lambda *_: None)
        patch.setattr(recall_service.RecallIndex, "look", look)
        usual, _ = await say_and_see(said, wait=False, **more)
    texts = [text for who, text in _shown(usual) if who == "他送的訊息"]
    assert {*ranked} <= {*texts}, said
    block, _ = await say_and_see(said, wait=False, **more)
    return ranked, _shown(block)


@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize("case", THEN)
async def test_naming_a_day_loses_no_limit(conversation_db, monkeypatch, case, limit):
    """他昨天說了什麼 × 怎麼問 × 別天閒聊過幾則 × 昨天那則在不在眼前 × 在不在專案裡 × 限制怎麼說."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: NOW)
    yesterday = [text or limit for text in THEN[case]]
    await conversation_db.ui("limit", "", messages=_talk(
        "limit", YESTERDAY - 60 * DAY, HEAD_ONLY if None in THEN[case] else limit))
    if yesterday:
        await conversation_db.ui("then", "", messages=_talk(
            "then", YESTERDAY + 9 * HOUR, *yesterday))
    before = [(), *(  # 這段對話前面：沒說過、說過昨天那一則、才問過那一則
        (SimpleNamespace(role="user", content=one + ask),)
        for one in yesterday[:1] for ask in ("", "嗎？"))]
    number = itertools.count([*THEN].index(case) + LIMITS.index(limit))
    lost, had, chatted = [], 0, 0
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
            usual, shown = await _twice(monkeypatch, said, history=history, project=project)
            texts = [text for _, text in shown]
            had += bool(usual)
            assert len(shown) <= 5, (said, many)
            when = asked_about(said, NOW)
            then = {*yesterday} if when.start <= YESTERDAY + 9 * HOUR <= when.end else set()
            gone, away = {*usual} - {*texts}, {*usual} - then
            if gone and (usual[0] in gone or gone & then or gone == away or len(shown) < 5):
                lost.append((said, many, bool(history), project, usual, texts))
    assert had > 2  # 沒說日子時真的想得起來，才考得到
    assert not lost, f"{len(lost)}: {lost[:3]}"

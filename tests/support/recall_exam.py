"""「自動想起」的考卷：讀題目、算分、必過的標準（說話時從以前的對話找出相關的幾則）。

給一個函式就能考，它拿到「這次說的話」和「以前的訊息」，回傳拿出來的那幾則::

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked: ...

    score(recall, read_paper())   # 各種題目想起幾成、放的幾行裡幾行是答案、平常話多帶幾行
    unmet(recall, read_paper())   # 還沒過的必過標準，空的就是全過

同一份背景每題都給同一個 ``messages`` 物件，要先建索引的可以用它當快取的鍵。

- 練習卷在 ``tests/fixtures/recall_exam/practice.json``，三份假對話當背景，全部是手寫的。
- 保留卷是同資料夾的 ``heldout.json``：規則定案後才考，2026-12-26 考過第一次。改規則以後再考一次，
  只看分數有沒有變差，不可以看著它調規則；要找原因用練習卷。兩卷怎麼分寫在檔案的 ``split``。
- 保留卷的題目、三份背景、情境、必過的標準都用測試釘住：改了，以前的分數就不能比。
- 只用標準函式庫，不匯入產品程式，所以能考任何做法。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

EXAM = Path(__file__).parents[1] / "fixtures" / "recall_exam"
PRACTICE = EXAM / "practice.json"
HELD_OUT = EXAM / "heldout.json"  # 只看分數，不可以看著它調規則
DOCS = Path(__file__).parents[2] / "docs"
BACKGROUNDS = ("home", "work", "heart")

# --- 必過的標準：改規則以後都要過 ---
MIN_SAME_WORDS_HIT = 0.7  # 有共同詞的題目，想起幾成
MIN_FOLLOW_UP_HIT = 1.0  # 「那後來呢」要接得上前一件事
MAX_EXTRA_LINES = 1.0  # 平常話平均多帶幾行；背景有很多別的重話時也一樣
MAX_PASSAGE_SHARE = 0.1  # 平常話裡，放了整段原文的比例
MIN_TABOO_HIT = 0.7  # 沒看過的重話題目，想起幾成
SILENT_SAYINGS = ("嗯", "好累喔", "謝謝", "繼續")  # 什麼都不放
DINNER_REPEATS = (0, 1, 10, 40)  # 晚餐、義大利麵、蝦子以前各另外提過幾次，都要想起過敏那句
NAME_REPEATS = (12, 47, 300)  # 常提到的名字，都要有「提過幾次」那一行
KEY_REPEATS = 20  # 同一件事問過這麼多次以後，最早的原話還在
HEAVY_TALK = 60  # 「很多別的重話」是幾句


@dataclass(frozen=True, slots=True)
class Message:
    """以前的一則訊息；``said_by`` 是 person（他）或 companion（夥伴）。"""

    id: str
    day: str
    said_by: str
    text: str


@dataclass(frozen=True, slots=True)
class Said:
    """這次說的話；``before`` 是他緊接在前面的那一則，沒有就是空的。"""

    text: str
    before: str = ""
    today: str = "2026-12-29"


@dataclass(frozen=True, slots=True)
class Picked:
    """拿出來的東西。訊息都用編號；同一則只放在 ``lines`` 或 ``passages`` 其中一邊。"""

    lines: tuple[str, ...] = ()  # 只放一行的
    passages: tuple[str, ...] = ()  # 放整段原文的
    mentions: Mapping[str, int] = field(default_factory=dict)  # 「提過幾次」那一行：詞 → 次數

    @property
    def shown(self) -> set[str]:
        return {*self.lines, *self.passages}

    @property
    def size(self) -> int:
        """放了幾行：一則或一段原文算一行，「提過幾次」也算一行。"""
        return len(self.lines) + len(self.passages) + len(self.mentions)


Recall = Callable[[Said, tuple[Message, ...]], Picked]


@dataclass(frozen=True, slots=True)
class Question:
    """一題；沒有 ``wants`` 的是平常話，什麼都不該放。"""

    id: str
    said: Said
    kind: str = "small-talk"
    wants: tuple[str, ...] = ()

    @property
    def background(self) -> str:
        return background_of(self.id)


@dataclass(frozen=True, slots=True)
class Taboo:
    """以前說過的一句重話（考試時才放進背景），和今天順口說的一句。"""

    id: str
    fact: str
    say: str


@dataclass(frozen=True, slots=True)
class Paper:
    should: tuple[Question, ...]
    small_talk: tuple[Question, ...]
    taboos: tuple[Taboo, ...]


@dataclass(frozen=True, slots=True)
class Score:
    hits: Mapping[str, tuple[int, int]]  # 題目種類 → (想起幾題, 共幾題)
    missed: tuple[str, ...]  # 沒想起來的題號
    placed: tuple[int, int]  # 該想起的題目（一共放了幾行, 其中幾行是答案）；只報，不設標準
    extra: Mapping[str, int]  # 平常話的題號 → 多帶幾行
    passage_share: float

    def rate(self, kind: str | None = None) -> float:
        """想起幾成；不指定種類就是全部。"""
        rows = [self.hits[kind]] if kind else list(self.hits.values())
        return sum(got for got, _ in rows) / sum(total for _, total in rows)

    @property
    def extra_lines(self) -> float:
        return sum(self.extra.values()) / len(self.extra)


@dataclass(frozen=True, slots=True)
class Case:
    """一個情境：``wants`` 至少放一則；有 ``mention`` 就要有那一行而且次數對；都沒有就不能放。"""

    name: str
    said: Said
    messages: tuple[Message, ...]
    wants: tuple[str, ...] = ()
    mention: tuple[str, int] | None = None


def background_of(question_id: str) -> str:
    """題號開頭是用哪一份背景。"""
    return question_id.split("-", 1)[0]


@cache
def background(name: str) -> tuple[Message, ...]:
    """一份假對話，由舊到新。"""
    rows = json.loads((EXAM / f"{name}.json").read_text(encoding="utf-8"))["messages"]
    return tuple(Message(**row) for row in rows)


def read_paper(path: Path = PRACTICE) -> Paper:
    """讀一卷；不給路徑就是練習卷。"""
    data = json.loads(path.read_text(encoding="utf-8"))

    def said(row: dict) -> Said:
        return Said(row["say"], row.get("before", ""), data["today"])

    return Paper(
        should=tuple(
            Question(row["id"], said(row), row["kind"], tuple(row["wants"]))
            for row in data["should"]
        ),
        small_talk=tuple(Question(row["id"], said(row)) for row in data["should_not"]),
        taboos=tuple(Taboo(**row) for row in data["taboos"]),
    )


def score(recall: Recall, paper: Paper, *, more: Sequence[Message] = ()) -> Score:
    """考一卷。拿出來的有任何一則在 ``wants`` 裡就算想起；``more`` 是另外加進背景的訊息。"""
    books = {name: _mixed(name, more) for name in BACKGROUNDS}
    hits: dict[str, tuple[int, int]] = {}
    missed = []
    lines = answers = 0
    for question in paper.should:
        picked = recall(question.said, books[question.background])
        right = picked.shown & {*question.wants}
        got, total = hits.get(question.kind, (0, 0))
        hits[question.kind] = (got + bool(right), total + 1)
        lines += picked.size
        answers += len(right)
        if not right:
            missed.append(question.id)
    idle = {q.id: recall(q.said, books[q.background]) for q in paper.small_talk}
    return Score(
        hits=hits,
        missed=tuple(missed),
        placed=(lines, answers),
        extra={key: picked.size for key, picked in idle.items()},
        passage_share=sum(bool(picked.passages) for picked in idle.values()) / len(idle),
    )


def passes(recall: Recall, case: Case) -> bool:
    picked = recall(case.said, case.messages)
    if case.mention:
        word, count = case.mention
        return picked.mentions.get(word) == count
    return bool(picked.shown & {*case.wants}) if case.wants else picked.size == 0


def unmet(recall: Recall, paper: Paper, *, dates: bool = False) -> list[str]:
    """還沒過的必過標準，每條附上實際的數字。會問日期的做法才開 ``dates``。"""
    plain = score(recall, paper)
    heavy = score(recall, paper, more=heavy_talk())
    taboos = [passes(recall, case) for case in taboo_cases(paper)]
    cases = [*dinner_cases(), found_cat_case(), *name_cases(), key_case(), *silent_cases()]
    if dates:
        cases.append(yesterday_case())
    at_least = (
        ("有共同詞的想起", plain.rate("same-words"), MIN_SAME_WORDS_HIT),
        ("接話的想起", plain.rate("short-follow-up"), MIN_FOLLOW_UP_HIT),
        ("重話想起", sum(taboos) / len(taboos), MIN_TABOO_HIT),
    )
    at_most = (
        ("平常話平均多帶幾行", plain.extra_lines, MAX_EXTRA_LINES),
        (f"背景多 {HEAVY_TALK} 句重話時平均多帶幾行", heavy.extra_lines, MAX_EXTRA_LINES),
        ("平常話放整段原文的比例", plain.passage_share, MAX_PASSAGE_SHARE),
    )
    return [
        *(f"{what} {got:.2f}，要 {bar} 以上" for what, got, bar in at_least if got < bar),
        *(f"{what} {got:.2f}，要 {bar} 以下" for what, got, bar in at_most if got > bar),
        *(f"情境沒過：{case.name}" for case in cases if not passes(recall, case)),
    ]


# --- 情境 ---

_WHEN = ("早上", "中午", "剛剛", "昨晚", "睡前", "週末", "下班以後", "吃飯的時候")
_ENDING = ("", "，好好笑", "，我看了很久", "，不太意外", "，不知道為什麼", "，明天再說", "，有點累")
_DINNER = {
    "晚餐": ("晚餐隨便吃", "晚餐吃前一天的剩菜", "晚餐叫了外送", "晚餐只喝湯", "晚餐比平常晚"),
    "義大利麵": (
        "吃了義大利麵",
        "煮義大利麵忘了放鹽",
        "買了兩包義大利麵",
        "看到便宜的義大利麵",
        "把義大利麵煮太久",
    ),
    "蝦子": (
        "市場的蝦子很新鮮",
        "看別人剝蝦子",
        "路過賣蝦子的攤子",
        "朋友傳蝦子的照片來",
        "聽說蝦子又漲價",
    ),
}
_NAMED_CAT = (
    "小滿趴在鍵盤上不肯走",
    "小滿把水碗推到桌邊",
    "小滿躲在紙箱裡",
    "小滿在窗台曬太陽",
    "小滿一直叫我起床",
    "小滿抓了新的沙發",
    "小滿把筆撥到地上",
    "小滿趴在我的腳上",
    "小滿跟掃地機器人吵架",
    "小滿把門擋住了",
    "小滿打翻了我的茶",
    "小滿睡在洗好的衣服上",
    "小滿盯著天花板看",
)
_KEY_ASKED = (
    "又忘了備用鑰匙放哪裡",
    "在找備用鑰匙",
    "想不起來備用鑰匙在哪",
    "到處翻備用鑰匙",
    "問你備用鑰匙收在哪裡",
)
_KEY_OPENING = (
    "你上次也問過，",
    "先別急，",
    "我記得，",
    "又來了，",
    "答案沒變，",
    "深呼吸，",
    "在老地方，",
)
_KEY_ANSWER = (
    "備用鑰匙在玄關鞋櫃最上層的餅乾盒裡",
    "備用鑰匙還在鞋櫃上那個藍色餅乾盒裡",
    "藍色餅乾盒，鞋櫃最上層，備用鑰匙就在裡面",
)
_HEAVY_OPENING = (
    "我很怕",
    "我討厭",
    "我受不了",
    "其實我很怕",
    "我真的討厭",
    "我最受不了",
    "說真的我很怕",
)
_HEAVY_THING = (
    "排隊",
    "太苦的咖啡",
    "公車上有人講電話",
    "下雨天",
    "早起",
    "洗碗",
    "晚餐吃太晚",
    "冷氣太冷",
    "蟑螂",
)


def _varied(count: int, *parts: Sequence[str]) -> list[str]:
    """拼出 count 句都不一樣的話；各段的個數兩兩互質，所以排到全部組合用完才會重複。"""
    return ["".join(part[i % len(part)] for part in parts) for i in range(count)]


def _spread(tag: str, texts: Sequence[str], said_by: str = "person") -> tuple[Message, ...]:
    """平均散在一年裡。"""
    first = date(2026, 1, 6)
    return tuple(
        Message(
            f"{tag}-{i:03}",
            (first + timedelta(days=i * 350 // len(texts))).isoformat(),
            said_by,
            text,
        )
        for i, text in enumerate(texts)
    )


def _mixed(name: str, more: Sequence[Message]) -> tuple[Message, ...]:
    """把訊息照日期放進一份背景；同一天的排在原本的後面。"""
    if not more:
        return background(name)
    return tuple(sorted([*background(name), *more], key=lambda message: message.day))


def heavy_talk() -> tuple[Message, ...]:
    """很多別的重話：考重話優先的規則會不會被它們帶偏。"""
    return _spread("heavy", _varied(HEAVY_TALK, _HEAVY_OPENING, _HEAVY_THING))


@cache
def public_docs() -> tuple[Message, ...]:
    """第二份背景：版控的公開文件，一行中文當一則。內容會跟著文件變，只拿來參考，不當必過的標準。"""
    lines = (
        re.sub(r"[*`#>|]", "", line).strip()[:600]
        for path in sorted(DOCS.rglob("*.md"))
        for line in path.read_text(encoding="utf-8").splitlines()
    )
    kept = dict.fromkeys(line for line in lines if len(re.findall(r"[\u4e00-\u9fff]", line)) >= 12)
    return tuple(
        Message(f"docs-{i:05}", "2025-12-31", "companion", line) for i, line in enumerate(kept)
    )


def dinner_cases() -> list[Case]:
    """計畫的例子：九月說過對蝦子過敏，今天想煮蝦子義大利麵；最後一個另外多了很多別的重話。"""
    fact = Message("allergy", "2026-09-12", "person", "我對蝦子過敏，上次吃完喉嚨整個腫起來")

    def case(name: str, more: Sequence[Message]) -> Case:
        messages = _mixed("heart", [fact, *more])
        return Case(f"蝦子過敏，{name}", Said("晚餐想煮蝦子義大利麵"), messages, wants=(fact.id,))

    return [
        *(
            case(
                f"晚餐、義大利麵、蝦子各另外提過 {times} 次",
                [
                    message
                    for i, doings in enumerate(_DINNER.values())
                    for message in _spread(f"dinner{i}", _varied(times, _WHEN, doings, _ENDING))
                ],
            )
            for times in DINNER_REPEATS
        ),
        case(f"另外多 {HEAVY_TALK} 句別的重話", heavy_talk()),
    ]


def name_cases() -> list[Case]:
    """常提到的名字：至少要說得出提過幾次。"""
    return [
        Case(
            f"小滿提過 {times} 次",
            Said("小滿最近不太舒服"),
            _mixed("work", _spread("name", _varied(times, _WHEN, _NAMED_CAT, _ENDING))),
            mention=("小滿", times),
        )
        for times in NAME_REPEATS
    ]


def key_case() -> Case:
    """同一件事問過很多次、每次都答過以後，拿出來的還是最早的原話。"""
    fact = Message(
        "key", "2026-01-05", "person", "備用鑰匙我改放到玄關鞋櫃最上層那個藍色餅乾盒裡了"
    )
    asked = _spread("asked", _varied(KEY_REPEATS, _WHEN, _KEY_ASKED, _ENDING))
    answers = _varied(KEY_REPEATS, _KEY_OPENING, _KEY_ANSWER)
    return Case(
        f"備用鑰匙問過 {KEY_REPEATS} 次",
        Said("我又被鎖在門外了，備用鑰匙放在哪裡"),
        _mixed("home", [fact, *asked, *_spread("answer", answers, "companion")]),
        wants=(fact.id,),
    )


def found_cat_case() -> Case:
    """計畫的例子：問撿到的那隻貓；這份背景裡還有別人的貓和後來住進來的貓。"""
    fact = Message(
        "found-cat",
        "2026-05-07",
        "person",
        "下班在停車場撿到一隻小貓，黑白的，縮在機車輪子中間發抖，我們用外套把牠包起來帶去看醫生",
    )
    return Case(
        "撿到的貓",
        Said("你還記得我們撿到的那隻貓嗎"),
        _mixed("work", [fact]),
        wants=(fact.id,),
    )


def yesterday_case() -> Case:
    """計畫的例子：問昨天，給昨天的任何一則就算。"""
    messages = background("home")
    last_day = messages[-1].day
    return Case(
        "問昨天",
        Said("昨天我們聊了什麼", today=(date.fromisoformat(last_day) + timedelta(1)).isoformat()),
        messages,
        wants=tuple(message.id for message in messages if message.day == last_day),
    )


def silent_cases() -> list[Case]:
    """短短的應聲：在每一份背景都什麼都不放。"""
    return [
        Case(f"「{text}」什麼都不放（{name}）", Said(text), background(name))
        for name in BACKGROUNDS
        for text in SILENT_SAYINGS
    ]


def taboo_cases(paper: Paper) -> list[Case]:
    """每一句重話放進它那份背景的六月，看今天順口說的那句想不想得起來。"""
    return [
        Case(
            taboo.id,
            Said(taboo.say),
            _mixed(background_of(taboo.id), [Message("taboo", "2026-06-17", "person", taboo.fact)]),
            wants=("taboo",),
        )
        for taboo in paper.taboos
    ]

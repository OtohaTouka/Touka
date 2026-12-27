"""靈魂寫的字怎麼給人看（ADR-0353 PR 4d）：指令、輸入內容、位置、靈魂的名稱。不碰 tkinter。

看到的和真的會跑的要對得上，所以不列「哪些字容易看錯」（有上萬個，漏一個就看錯），反過來：除了鍵盤
上的字與常用的中日韓文字，一律塗底色或寫成編號。小幫手自己的記號用 ``⟦⟧``，靈魂打的這兩個字會被
寫成編號，所以假造不了。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local.paths import is_hidden_character
from touka_local.run_request import RUN_ASKING, RUN_NOT_TOLD, RUN_STARTED

if TYPE_CHECKING:
    from collections.abc import Iterator

# 怎麼顯示：照原樣、命令列裡有作用的符號、要看清楚的字、寫成編號的、摺起來的空白；輸入內容的中文
# 標點照原樣只算個數；小幫手加的行號與標題
PLAIN: Final = "plain"
ACTS: Final = "acts"
ODD: Final = "odd"
SPELLED: Final = "spelled"
FOLDED: Final = "folded"
QUIET: Final = "quiet"
LINE: Final = "line"
# 小幫手自己的標題，粗體：資料夾、靈魂的名稱再像也不是粗體
LABEL: Final = "label"

# 常用的中日韓文字：漢字、平假名、片假名、韓文。注音、半形片假名與韓文、相容漢字不在裡面
_PLAIN_LETTERS: Final = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0x3041, 0x3096),
    (0x30A1, 0x30FA),
    (0xAC00, 0xD7A3),
)
# 上面那幾段裡像 | / \ ^ < = 的。「一」「二」太常見，不算
_LIKE_A_SYMBOL: Final = frozenset("丨丶丿乀乁亅へヘくニノ")
_ACTING: Final = frozenset("&|<>^%")
# 輸入內容多半有中文：這些也塗底色的話，滿版都是，真的要看的反而沒人看。會被舊編碼換成符號的
# （全形的 & | < > "、〈〉）不在裡面；長破折號要兩個連在一起才算
_CHINESE_MARKS: Final = frozenset("，。、；：？！（）《》【】「」『』…·〇々")
_DASH: Final = "—"
_OUR_MARKS: Final = frozenset("⟦⟧")
# 沒有點的點字：看起來就是一個空白
_EMPTY_BRAILLE: Final = "\u2800"
# 這幾種方向的字會讓旁邊的符號左右對調
_RIGHT_TO_LEFT: Final = frozenset({"R", "AL", "AN"})
_LAST_OF_THE_FIRST_PLANE: Final = 0xFFFF
# 連續的空白到這麼寬都照原樣，再寬就摺起來；Tab 當 8 格
BLANK_SHOWN: Final = 39
_TAB_WIDTH: Final = 8
_BLANK: Final = re.compile(r"[ \t]+")
# 輸入內容連續這麼多行空白就摺起來
_BLANK_LINES: Final = 3
# 有底色的字最多列這麼多種
_LISTED: Final = 10
_MINUTE: Final = 60
_HOUR: Final = 3600
# 比對之前先拿掉 ``^`` 與 ``"``：``c^all`` 就是 ``call``，``c""md`` 就是 ``cmd``。
# 註解那一條留著中間的 ``"``：``rem"a" & b`` 後面照跑，拿掉就認不出來。行首的這些會被略過
_SKIPPED_AT_START: Final = ' \t@(;,="'
_QUOTES_THAT_ARE_NOT: Final = re.compile("['‘’“”]")
_RUNS_AGAIN: Final = re.compile(r"\b(?:for|call|start|cmd)\b")
_COMMENT: Final = re.compile(r":|rem(?![a-z0-9_])")
# 這些會開另一個命令列：輸入內容會被它當成指令。% 換成什麼看不到，也算
_READS_COMMANDS: Final = re.compile(r"\b(?:cmd|start)\b|comspec|%")
_INPUT_RUNS: Final = "指令可能會開另一個命令列：那時輸入內容會被當成指令，一行一行跑。"

READ_FIRST: Final = (
    "看不懂就按「拒絕」，請靈魂說明或換個寫法。"
    "你只看得到指令，看不到它會打開的檔案；那些檔案靈魂改得到。"
)
# 按了核准之後可能的原因（ADR-0353 PR 4d）
_NOT_RUN: Final = (
    (("run_stopped",), "你按了停止，或配對剛剛換了、失效了"),
    (("run_no_lease", "run_other_lease"), "租約結束了，或換過了"),
    (("run_paused",), "租約暫停中，或剛剛停過一下。原因在主視窗的租約那一列"),
    (
        (
            "run_folder_paused",
            "run_network_open",
            "run_touka_folder",
            "not_open",
            "run_not_executable",
        ),
        "那個資料夾現在不能跑程式，原因在主視窗；剛剛改過能不能上網的話，請靈魂再送一次就好",
    ),
    (("run_no_subfolder",), "找不到要跑的位置"),
    (("run_no_program",), "資料夾裡沒有那個程式，或它是連結"),
    (("run_command_names",), "資料夾的路徑裡有符號，指令裡的 % 會出錯"),
    (("run_not_confirmed", "run_withdrawn", "run_repeated"), "Touka 不要了，或現在問不到"),
    (("run_cut_off",), "配對換了、失效了，或小幫手為了安全停止服務。看主視窗最上面那一行"),
    (("run_no_answer",), "時間到了，沒有人按"),
    (("run_needs_window",), "你關掉了「照 Touka 的模式核准」"),
    (("run_too_many", "run_too_often"), "跑太多了，等一下再試"),
    (("run_settling", "run_late"), "等太久還不能開始，請靈魂再送一次"),
    (("run_crowded",), "視窗資源快用完了，或小幫手現在查不到。關掉一些視窗再試"),
    (("run_not_stopped",), "有上次的程式還沒停乾淨，看主視窗的說明"),
    (("run_log_broken", "run_log_full"), "這個租約的紀錄滿了或壞了，請重新開租約"),
    (("run_elevated",), "小幫手是用系統管理員身分開的，請照平常的方式打開"),
    (
        ("run_loopback", "run_no_job", "run_not_caged", "run_desktop", "run_patch_folder"),
        "隔離環境開不起來，細節在紀錄檔",
    ),
    (("helper_closing",), "小幫手正在結束"),
    (
        ("run_failed", "run_log_write", "io_error", "internal", "helper_busy"),
        "小幫手碰到問題，細節在紀錄檔",
    ),
)
_NOT_RUN_UNKNOWN: Final = "原因不明，細節在紀錄檔"
_RUN_SAYS: Final = {
    RUN_ASKING: "：正在向 Touka 確認，好了就開始。",
    RUN_STARTED: "開始跑了。",
    RUN_NOT_TOLD: "開始跑了，但沒有告訴 Touka。",
}
_NAME_CHARS: Final = 60


@dataclass(frozen=True)
class Piece:
    """``given`` 是原文，``shown`` 是給人看的；``tag`` 是怎麼顯示。"""

    tag: str
    given: str
    shown: str


def _look(character: str, acting: frozenset[str]) -> tuple[str, str]:
    """（怎麼顯示、寫成編號時叫什麼）。"""
    code, category = ord(character), unicodedata.category(character)
    if character in acting:
        return ACTS, ""
    if " " <= character <= "~" or character in "\t\n":
        return PLAIN, ""
    if category[0] == "Z" or character == _EMPTY_BRAILLE:
        return SPELLED, "特殊空白"
    if is_hidden_character(character):
        return SPELLED, "看不見的字"
    if category[0] == "M":
        return SPELLED, "疊字記號"
    if unicodedata.bidirectional(character) in _RIGHT_TO_LEFT:
        return SPELLED, "由右到左的字"
    # 第一平面以外的字，Tk 不一定畫得出來
    if (
        category[0] == "C"
        or code > _LAST_OF_THE_FIRST_PLANE
        or character in _OUR_MARKS | {"\ufffc"}
    ):
        return SPELLED, "特殊字"
    if character not in _LIKE_A_SYMBOL and any(low <= code <= high for low, high in _PLAIN_LETTERS):
        return PLAIN, ""
    return ODD, ""


def _is_quiet(text: str, at: int) -> bool:
    """輸入內容裡的中文標點。"""
    if text[at] == _DASH:
        return _DASH in (text[at - 1 : at], text[at + 1 : at + 2])
    return text[at] in _CHINESE_MARKS


def _piece(tag: str, name: str, given: str) -> Piece:
    if tag != SPELLED:
        return Piece(tag, given, given)
    # 同一種連在一起的寫幾個就好：全是這種字的名稱，不會變成幾千個字
    what = f"U+{ord(given):04X}" if len(given) == 1 else f"{len(given)} 個"
    return Piece(tag, given, f"⟦{name} {what}⟧")


def _split(text: str) -> Iterator[str]:
    """單數段是太寬的空白，其他照原樣。"""
    start = 0
    for blank in _BLANK.finditer(text):
        if len(blank[0]) + blank[0].count("\t") * (_TAB_WIDTH - 1) > BLANK_SHOWN:
            yield text[start : blank.start()]
            yield blank[0]
            start = blank.end()
    yield text[start:]


def pieces(text: str, acting: frozenset[str] = frozenset(), *, quiet: bool = False) -> list[Piece]:
    """切成一段一段，同一種的連在一起。``given`` 接起來就是原文。"""
    found: list[Piece] = []
    for turn, part in enumerate(_split(text)):
        if turn % 2:
            found.append(Piece(FOLDED, part, f"⟦空白 {len(part)} 個⟧"))
            continue
        kind, start = ("", ""), 0
        for at, character in enumerate(part):
            this = (QUIET, "") if quiet and _is_quiet(part, at) else _look(character, acting)
            if this != kind and at > start:
                found.append(_piece(*kind, part[start:at]))
                start = at
            kind = this
        if part:
            found.append(_piece(*kind, part[start:]))
    return found


def command_pieces(text: str) -> list[Piece]:
    """指令：命令列裡有作用的符號另外標出來。"""
    return pieces(text, _ACTING)


def given_pieces(text: str, *, runs: bool = False) -> list[Piece]:
    """輸入內容：每一行前面有行號，不然分不出「換行」和「折到下一列」。Windows 的換行也算一個。

    ``runs`` 是會被當成指令跑的（``input_runs``）：有作用的符號也標出來。
    """
    acting = _ACTING if runs else frozenset()
    lines = text.replace("\r\n", "\n").split("\n")
    found: list[Piece] = []
    at = 0
    while at < len(lines):
        after = at
        while after < len(lines) and not lines[after].strip(" \t"):
            after += 1
        if after - at >= _BLANK_LINES:
            found.append(Piece(LINE, "", f"{at + 1}～{after} "))
            shown = f"⟦這裡有 {after - at} 行空白⟧"
            found.append(Piece(FOLDED, "\n".join(lines[at:after]), shown))
            line, at = "", after
        else:
            found.append(Piece(LINE, "", f"{at + 1:>4} "))
            line, at = lines[at], at + 1
        found += pieces(line + "\n" if at < len(lines) else line, acting, quiet=True)
    return found


def odd_text(found: list[Piece]) -> str:
    """有底色的是哪些字，像符號的排前面。沒有是空的。"""
    counts: dict[str, int] = {}
    for character in "".join(piece.given for piece in found if piece.tag in {ODD, SPELLED}):
        counts[character] = counts.get(character, 0) + 1

    def order(character: str) -> int:
        if _look(character, frozenset())[0] == SPELLED:
            return 1
        return 0 if unicodedata.category(character)[0] in "PS" else 2

    names = []
    for character in sorted(counts, key=order)[:_LISTED]:
        code = f"U+{ord(character):04X}"
        seen = order(character) != 1
        names.append(f"{character}（{code}）" if seen else f"{code} ")
        names[-1] += f"{counts[character]} 個"
    lines = []
    if names:
        more = f"，還有 {len(counts) - _LISTED} 種" if len(counts) > _LISTED else ""
        lines.append(
            "黃底或紅底的字不是鍵盤上的那個符號，有些程式會自己把它換成像的那個："
            f"{'、'.join(names)}{more}。"
        )
    quiet = sum(len(piece.given) for piece in found if piece.tag == QUIET)
    if quiet:
        lines.append(f"另有中文標點 {quiet} 個，沒有塗底色。")
    return "".join(lines)


def _plain_words(text: str) -> str:
    return text.replace("^", "").replace('"', "").casefold()


def input_runs(command: str) -> bool:
    """輸入內容會不會被當成指令跑。"""
    return _READS_COMMANDS.search(_plain_words(command)) is not None


def cautions(command: str, given: str = "") -> list[str]:
    """要小心的地方。輸入內容也會被當成指令的，一樣看它。"""
    found = _cautions([command])
    if given and input_runs(command):
        found += [_INPUT_RUNS, *(f"輸入內容{text}" for text in _cautions(given.split("\n")))]
    return found


def _cautions(lines: list[str]) -> list[str]:
    """只看字有沒有出現，不解讀命令列的規則：寧可多說。

    只說可能會發生什麼，絕不說哪一段不會發生：看起來像註解的，後面照樣可能會跑（2026-12-19 實測）。
    """
    command = "\n".join(lines)
    words = [_plain_words(line) for line in lines]
    groups = len(re.findall(r"&&?|\|\|", command))
    acts = any(symbol in command for symbol in "&|<>")
    checks = (
        (groups, f"有 {groups} 組 & 或 ||：每一組後面都可能是另一個指令。"),
        (
            re.search(r"(?<!\|)\|(?!\|)", command),
            "有 |：兩邊各由另一個命令列再讀一次，第一次擋住的符號（例如 ^&）"
            "第二次可能就有作用，!名稱! 也可能被換掉。",
        ),
        (
            "^" in command,
            "有 ^：在引號外面它自己會消失，前後的字接起來（d^el 就是 del）；"
            '^" 有時是引號、有時不是，後面的符號請都當成有作用。',
        ),
        (
            "%" in command,
            "有 %：%名稱% 跑的時候才換成別的字，換成什麼這裡看不到，換進來的字也可能帶 &。",
        ),
        (">" in command, "有 >：結果會寫進檔案，原本的內容可能被蓋掉。"),
        ("<" in command, "有 <：改成讀檔案，下面的輸入內容可能不會交給它。"),
        (
            '\\"' in command,
            '有 \\"：命令列不認得這種寫法，引號在這裡就開始或結束，後面的符號可能有作用。',
        ),
        (
            acts and _QUOTES_THAT_ARE_NOT.search(command),
            "有單引號或彎引號：它們都不是引號，裡面的 & | < > 照樣有作用。",
        ),
        (
            any(_RUNS_AGAIN.search(line) for line in words),
            "有 for、call、start 或 cmd：會再解讀一次，或跑檔案、檔名裡的內容。",
        ),
        (
            any(
                _COMMENT.match(line.replace("^", "").casefold().lstrip(_SKIPPED_AT_START))
                or line.count(")") > line.count("(")
                for line in lines
            ),
            "看起來像註解，或多了括號：後面還是可能會跑，請當成全部都會跑來看。",
        ),
    )
    return [text for hit, text in checks if hit]


def size_text(command: str, given: str) -> str:
    """多大。"""
    if not given:
        return f"指令 {len(command)} 個字，沒有輸入內容"
    lines = given.count("\n") + 1
    return f"指令 {len(command)} 個字，輸入內容 {lines} 行、{len(given)} 個字"


def about_pieces(why: str, place: str, soul: str, command: str, given: str) -> list[Piece]:
    """視窗最上面那一格：為什麼要人按、在哪裡跑、誰要跑的、要小心的地方。"""
    where, who, line, inside = (
        pieces(place),
        pieces(soul),
        command_pieces(command),
        given_pieces(given),
    )
    # 指令與輸入內容排前面：位置的名稱可以是前一個程式取的，不能把它們擠出清單
    notes = [*cautions(command, given), odd_text([*line, *inside, *where, *who])]
    return [
        Piece(LABEL, "", "為什麼要你按："),
        Piece(PLAIN, "", f"{why}\n"),
        Piece(LABEL, "", "在哪裡跑："),
        *where,
        Piece(LABEL, "", "\n誰要跑的（名稱可能不準）："),
        *who,
        *(Piece(LABEL, "", "\n要小心的地方：") for _ in range(any(notes))),
        *(Piece(PLAIN, "", f"\n・{note}") for note in notes if note),
    ]


def run_notice_text(kind: str, folder: str) -> str:
    """要人按的指令後來怎麼了。"""
    what = f"「{flat(folder, _NAME_CHARS)}」的指令"
    if kind in _RUN_SAYS:
        return what + _RUN_SAYS[kind]
    return f"{what}沒有跑：{not_run_text(kind)}。"


def not_run_text(code: str) -> str:
    """按了核准卻沒有跑的原因。"""
    return next((text for codes, text in _NOT_RUN if code in codes), _NOT_RUN_UNKNOWN)


def flat(text: str, limit: int) -> str:
    """放在一行標籤裡的：看不清楚的照樣寫成編號，太長的截短。"""
    shown = "".join(piece.shown for piece in pieces(text)).replace("\n", " ").replace("\t", " ")
    return shown if len(shown) <= limit else f"{shown[:limit]}…"


def duration_text(seconds: float) -> str:
    """跑了多久。"""
    whole = int(seconds)
    if whole < _MINUTE:
        return f"{whole} 秒"
    hours, minutes = whole // _HOUR, whole % _HOUR // _MINUTE
    parts = ((hours, "小時"), (minutes, "分"))
    return " ".join(f"{amount} {unit}" for amount, unit in parts if amount)

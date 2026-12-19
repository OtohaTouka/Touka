"""審批卡以外的核准畫面怎麼套用 ``card_text``（ADR-0347；禁令 18：純函式、沒有 I/O）.

演化部署視窗、技能安裝視窗、舊終端通道與審批卡上的理由，都要照 ADR-0346 的規則畫字：看不見的字
畫成 ``⟨U+XXXX⟩``，畫不出執行端讀法的內容不跳出來。各工具決定自己的欄位是哪一種：

- 只顯示的值：``shown``（字串或字串清單；不截斷，這些畫面核准的就是整份）；
- 會被執行的值：``value_problems(..., executed=True)``；
- 由 CPython 讀的 Python 原始碼檔：先 ``file_text`` 照 Python 讀檔換行，再判斷、再畫；
- 會被當成鍵送回來的名稱：``usable_as_key``（不能送記號版，否則鍵對不上）。
"""

from __future__ import annotations

from typing import Any, Final

from src.utils import card_text

_BOM: Final = chr(0xFEFF)
# Python 原始碼不可能含 NUL（整個檔不會執行）；``.py`` 裡放位元組碼時 CPython 會直接執行，
# marshal 資料一定有零位元組，畫面卻是一片記號
_NUL: Final = chr(0)


def shown(value: Any, *, multiline: bool = False, name: bool = False) -> Any:
    """畫好的值：字串照 ``card_text.render`` 畫（不截斷）；字串清單逐項畫；其他型別原樣."""
    if isinstance(value, str):
        return card_text.render(value, multiline=multiline, limit=None, name=name).text
    if isinstance(value, (list, tuple)):
        return [shown(item, multiline=multiline, name=name) for item in value]
    return value


def value_problems(value: Any, *, executed: bool) -> tuple[str, ...]:
    """畫不出執行端讀法的地方；清單逐項看、前面加索引，不是字串的項不管（型別由呼叫端檢查）."""
    if isinstance(value, str):
        return card_text.problems(value, executed=executed)
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(
        f"[{index}] {problem}"
        for index, item in enumerate(value)
        if isinstance(item, str)
        for problem in card_text.problems(item, executed=executed)
    )


def file_text(source: str) -> str:
    """CPython 讀原始碼檔時看到的文字：去掉檔頭一個 BOM，CRLF 與單獨的 CR 都是換行.

    只適用於由 CPython 讀的 Python 原始碼檔。其他讀法不同（pip 讀 ``requirements.txt`` 用
    ``splitlines``；聊天卡的欄位不只一種讀法），不能拿這裡的換行規則去用。
    """
    if source.startswith(_BOM):
        source = source[1:]
    return source.replace("\r\n", "\n").replace("\r", "\n")


def file_problems(source: str) -> tuple[str, ...]:
    """Python 原始碼檔畫不出 Python 讀法的地方（會被執行的欄位規則，加上 NUL）."""
    found = value_problems(file_text(source), executed=True)
    if _NUL in source:
        found += ("NUL (U+0000)",)
    return found


def usable_as_key(text: str) -> bool:
    """畫成名稱格後和原字串相同：沒有空白、tab、換行或任何會被畫成記號的字."""
    return card_text.render(text, multiline=False, limit=None, name=True).text == text

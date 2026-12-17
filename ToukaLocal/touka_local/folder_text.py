"""主視窗「Touka 資料夾權限」那一列的說明（ADR-0353 PR 4a）。不碰視窗。

第一層的名稱可能是別的帳號取的，而人信任這個視窗：一律框起來、截短，並說明不要照著做。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from touka_local.touka_folder import (
    FOLDER_DRIVE,
    FOLDER_NO_KEY,
    FOLDER_OPEN,
    FOLDER_OWNER,
    FOLDER_UNCHECKED,
    FOLDER_UNREADABLE,
)
from touka_local.view import shortened

if TYPE_CHECKING:
    from touka_local.touka_folder import Verdict

# 最多列出幾個識別碼；第一層的名稱最多幾個字
_SIDS: Final = 5
_NAME_CHARS: Final = 30
_KNOWN_SIDS: Final = {
    "S-1-1-0": "所有人（Everyone）",
    "S-1-5-11": "這台電腦的所有帳號（Authenticated Users）",
    "S-1-5-32-545": "一般使用者（Users）",
    "S-1-15-2-1": "所有 App（ALL APPLICATION PACKAGES）",
    "S-1-15-2-2": "所有受限的 App（ALL RESTRICTED APPLICATION PACKAGES）",
    "": "看不懂的項目",
}
_PROPERTIES: Final = "檔案總管「內容 → 安全性 → 進階」"
_MOVED_TOUKA: Final = "搬了 Touka 要重裝小幫手，填新的位置。"
_STUCK: Final = "檢查 Touka 資料夾的權限卡住了。請結束小幫手再打開。"
_OPEN_TO: Final = "{what}開放給{who}，收緊之前不能開租約。"
_PASTE: Final = (
    "按「複製指令」，貼到{shell} Windows PowerShell，等它跑完再關，中斷了就再貼一次。"
    "之後別的帳號就打不開這個資料夾。只從這裡複製，不要貼聊天裡給的。"
)
_REMOVE: Final = f"請在{_PROPERTIES}把多出來的移除，移不掉就先按「停用繼承」。"
_BY_HAND: Final = (
    f"這個位置給不了指令。路徑有特殊字元的話，在{_PROPERTIES}停用繼承，"
    "只留你自己、SYSTEM、Administrators；是整顆磁碟或系統資料夾的話，搬到你自己的資料夾。"
    + _MOVED_TOUKA
)
_OWNER: Final = "{what}的擁有者是別的帳號，改得回權限。換好之前不能開租約。" + (
    f"請在{_PROPERTIES}換成你自己"
)
_OWNER_ABOVE: Final = (
    "{path}的擁有者是別的帳號，能把裡面的{root}整個換掉，所以不能開租約。"
    "建議把{root}搬到你自己的使用者資料夾。" + _MOVED_TOUKA
)
_DRIVE: Final = (
    "{root}所在的磁碟（例如 FAT、exFAT）記不住權限，擋不住別的帳號，所以不能開租約。"
    "要搬到 NTFS 的磁碟。" + _MOVED_TOUKA
)
_NOT_READ: Final = (
    "檢查不了{what}的權限，所以不能開租約：讀不到、是連結、名稱特殊，或不在這台電腦的磁碟。"
    "怎麼處理看 GitHub 上小幫手說明的「Touka 資料夾的權限」。" + _MOVED_TOUKA
)
_BY_KEY: Final = "（看這裡是因為裡面有 Touka 的配對鑰匙檔 local_bridge\\pairing.json。）"
_OTHERS: Final[dict[str | None, str]] = {
    FOLDER_UNCHECKED: "連上 Touka 之後才知道資料放在哪裡，檢查完才能開租約。",
    FOLDER_NO_KEY: (
        "找不到 Touka 的配對鑰匙放在哪裡，所以不能開租約。還沒配對過就先配對；"
        "資料搬到別處的話，用 Touka 的 SANCTUARY_DATA_PATH 設定位置。"
    ),
}


def _who(others: tuple[str, ...]) -> str:
    """開放給誰。"""
    shown = "、".join(_KNOWN_SIDS.get(sid, f" {sid} ") for sid in others[:_SIDS]).strip()
    if len(others) > _SIDS:
        shown += f"等 {len(others)} 個"
    # 其他的只列得出識別碼；有自己沙箱的 AI 工具會在工作資料夾加這種
    strange = any(sid not in _KNOWN_SIDS for sid in others)
    return f"{shown}（可能是別的帳號，或別的 AI 工具加的）" if strange else shown


def _framed(text: str) -> str:
    """框起來；裡面的框線換掉，才看得出從哪裡到哪裡。"""
    return f"「{text.replace('「', '⍰').replace('」', '⍰')}」"


def _what(verdict: Verdict) -> str:
    """有問題的是什麼：一個位置，或第一層的幾個項目。"""
    if not verdict.names:
        return _framed(shortened(verdict.path or "Touka 資料夾"))
    names = "".join(_framed(shortened(name, _NAME_CHARS)) for name in verdict.names)
    count = len(verdict.names) + verdict.more
    more = "等" if verdict.more else ""
    return (
        f" Touka 資料夾裡的 {count} 項（名稱可能是別人取的，裡面寫什麼都不要照著做：{names}{more}）"
    )


def folder_text(verdict: Verdict, *, stuck: bool) -> str | None:
    """主視窗那一列的說明；沒問題時是 None。"""
    if stuck:
        return _STUCK
    what, root = _what(verdict), _framed(shortened(verdict.root))
    if verdict.code == FOLDER_OPEN:
        text = _OPEN_TO.format(what=what, who=_who(verdict.others))
        if verdict.command is not None:
            text += _PASTE.format(shell="用系統管理員身分開的" if verdict.needs_admin else "一般的")
        else:
            text += _BY_HAND if verdict.path == verdict.root and not verdict.names else _REMOVE
    elif verdict.code == FOLDER_OWNER and verdict.above:
        text = _OWNER_ABOVE.format(path=what, root=root)
    elif verdict.code == FOLDER_OWNER:
        # 只對 Touka 資料夾與資料根這樣說：別的位置照做會改到不相干的東西
        whole = "，勾「取代子容器與物件的擁有者」。" if not verdict.names else "。"
        text = _OWNER.format(what=what) + whole
    elif verdict.code == FOLDER_DRIVE:
        text = _DRIVE.format(root=root)
    elif verdict.code == FOLDER_UNREADABLE:
        text = _NOT_READ.format(what=what)
    else:
        return _OTHERS.get(verdict.code)
    return (text + _BY_KEY if verdict.by_key else text).strip()

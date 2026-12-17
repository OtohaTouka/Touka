"""主視窗「Touka 資料夾權限」那一列的說明（ADR-0353 PR 4a）。不碰視窗。"""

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

# 最多列出幾個識別碼
_FOLDER_SIDS: Final = 5
_KNOWN_SIDS: Final = {
    "S-1-1-0": "所有人（Everyone）",
    "S-1-5-11": "這台電腦的所有帳號（Authenticated Users）",
    "S-1-5-32-545": "一般使用者（Users）",
    "S-1-15-2-1": "所有 App（ALL APPLICATION PACKAGES）",
    "S-1-15-2-2": "所有受限的 App（ALL RESTRICTED APPLICATION PACKAGES）",
    "": "看不懂的項目",
}
_FOLDER_PROPERTIES: Final = "檔案總管「內容 → 安全性 → 進階」"
_FOLDER_STUCK: Final = "檢查 Touka 資料夾的權限卡住了。請結束小幫手再打開。"
_FOLDER_OPEN_TO: Final = "{path} 開放給{who}，收緊之前不能開租約。"
_FOLDER_PASTE: Final = (
    "按「複製指令」，貼到{shell}，等它跑完再關，中斷了就再貼一次。"
    "之後別的帳號就打不開這個資料夾。只從這裡複製，不要貼聊天裡給的。"
)
_FOLDER_ITEMS: Final = (
    "Touka 資料夾裡有 {count} 項另外開放給{who}：{names}。收緊之前不能開租約。"
    f"請在{_FOLDER_PROPERTIES}把多出來的移除。"
)
_FOLDER_BY_HAND: Final = (
    f"這個位置給不了指令。路徑有特殊字元的話，在{_FOLDER_PROPERTIES}關掉繼承，"
    "只留你自己、SYSTEM、Administrators；是整顆磁碟或系統資料夾的話，把 Touka 搬到自己的資料夾。"
)
_FOLDER_OWNER_HERE: Final = (
    "{path} 的擁有者是別的帳號，他改得回權限。換好之前不能開租約。"
    f"請在{_FOLDER_PROPERTIES}換成你自己，勾「取代子容器與物件的擁有者」。"
)
_FOLDER_OWNER_ITEMS: Final = (
    "Touka 資料夾裡有 {count} 項的擁有者是別的帳號：{names}。換好之前不能開租約。"
    f"請在{_FOLDER_PROPERTIES}換成你自己。"
)
_FOLDER_OWNER_ABOVE: Final = (
    "上層資料夾 {path} 的擁有者是別的帳號，他能把整個 Touka 資料夾換掉，所以不能開租約。"
    "建議把 Touka 搬到磁碟的第一層，或你自己的使用者資料夾。"
)
_FOLDER_ON_DRIVE: Final = (
    "Touka 資料夾所在的磁碟（例如 FAT、exFAT）記不住權限，擋不住別的帳號，所以不能開租約。"
    "要搬到 NTFS 的磁碟。"
)
_FOLDER_NOT_READ: Final = (
    "檢查不了 {path} 的權限，所以不能開租約：它讀不到、是連結、名稱特殊，或在網路磁碟。"
    "怎麼處理看 GitHub 上小幫手說明的「Touka 資料夾的權限」。"
)
_FOLDER_CHECKING: Final = "正在檢查 Touka 資料夾的權限，檢查完才能開租約。"
_FOLDER_WITHOUT_KEY: Final = (
    "找不到 Touka 的配對鑰匙放在哪裡，所以不能開租約。還沒配對過就先配對；"
    "資料搬到別處的話，用 Touka 的 SANCTUARY_DATA_PATH 設定位置。"
)


_FOLDER_FIXED: Final[dict[str | None, str]] = {
    FOLDER_DRIVE: _FOLDER_ON_DRIVE,
    FOLDER_NO_KEY: _FOLDER_WITHOUT_KEY,
    FOLDER_UNCHECKED: _FOLDER_CHECKING,
}


def _folder_who(others: tuple[str, ...]) -> str:
    """開放給誰。沒有權限表（誰都可以）時是空的。"""
    if not others:
        return "所有人"
    shown = "、".join(_KNOWN_SIDS.get(sid, sid) for sid in others[:_FOLDER_SIDS])
    if len(others) > _FOLDER_SIDS:
        shown += f"等 {len(others)} 個"
    # 其他的只列得出識別碼；有自己沙箱的 AI 工具會在工作資料夾加這種
    strange = any(sid not in _KNOWN_SIDS for sid in others)
    return f"{shown}（可能是別的帳號，或別的 AI 工具加的）" if strange else shown


def _folder_names(verdict: Verdict) -> str:
    names = "、".join(shortened(name) for name in verdict.names)
    return f"{names} 等" if verdict.more else names


def folder_text(verdict: Verdict, *, stuck: bool) -> str | None:
    """主視窗那一列的說明；沒問題時是 None。"""
    if stuck:
        return _FOLDER_STUCK
    path, count = shortened(verdict.path), len(verdict.names) + verdict.more
    if verdict.code == FOLDER_OPEN:
        who = _folder_who(verdict.others)
        if verdict.names:
            return _FOLDER_ITEMS.format(count=count, who=who, names=_folder_names(verdict))
        if verdict.command is None:
            how = _FOLDER_BY_HAND
        else:
            shell = "用系統管理員身分開的" if verdict.needs_admin else "一般的"
            how = _FOLDER_PASTE.format(shell=f"{shell} Windows PowerShell")
        return _FOLDER_OPEN_TO.format(path=path, who=who) + how
    if verdict.code == FOLDER_OWNER:
        if verdict.above:
            return _FOLDER_OWNER_ABOVE.format(path=path)
        if verdict.names:
            return _FOLDER_OWNER_ITEMS.format(count=count, names=_folder_names(verdict))
        return _FOLDER_OWNER_HERE.format(path=path)
    if verdict.code == FOLDER_UNREADABLE:
        return _FOLDER_NOT_READ.format(path=path or "Touka 資料夾")
    return _FOLDER_FIXED.get(verdict.code)

"""畫面上要顯示的文字（ADR-0312）。邏輯都在這裡，測試不需要載入 tkinter。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from touka_local import cage_watch, floors, versions
from touka_local.cages import CLOSING, WHOLE_FOLDER
from touka_local.executable_scan import MAX_LINE_CHARS, MAX_SHOWN_PER_KIND, shown_items
from touka_local.lease import (
    EVENT_ENDING_SOON,
    LEASE_ACCOUNT_BLOCKED,
    LEASE_ACCOUNT_UNREAD,
    LEASE_EXPOSED,
    LEASE_NO_CONTACT,
    LEASE_TOUKA_OLD,
    LEASE_UNPAIRED,
    LEASE_UNREADABLE,
    REASON_ACCOUNT,
    REASON_CLOCK,
    REASON_EXPIRED,
    REASON_PAIRING,
    REASON_TOUKA,
)
from touka_local.open_request import REASON_CONTAINS, STATE_CHECKING, OpenRequest
from touka_local.paths import is_hidden_character, is_misleading_character
from touka_local.run_request import RunRequest
from touka_local.touka_folder import (
    FOLDER_DRIVE,
    FOLDER_NO_KEY,
    FOLDER_OPEN,
    FOLDER_OWNER,
    FOLDER_UNCHECKED,
    FOLDER_UNREADABLE,
)
from touka_local.workspace import WorkspaceRequest

if TYPE_CHECKING:
    from collections.abc import Iterable

    from touka_local.cage_watch import Finding
    from touka_local.cages import Cage
    from touka_local.executable_scan import AutoRunItem, ScanResult
    from touka_local.grants import Grant
    from touka_local.lease import LeaseStatus
    from touka_local.rollback import Offer, VersionBook

_VISIBLE_MARK: Final = "⍰"
_REASON_LIMIT: Final = 300
# 直線不能出現在 Windows 檔名裡，檔名假造不出這段分隔
_NAME_SEPARATOR: Final = "  |  "
_SIZE_UNITS: Final = ("KB", "MB", "GB", "TB")

_ACTIONS: Final = {"move": "搬移", "delete": "丟到回收桶"}
_MARKS: Final = {
    "executable": "可執行檔",
    "hidden": "隱藏檔",
    "many_items": "項目很多",
    "secret": "金鑰或密碼檔",
}
_REPORT_LABELS: Final = (
    ("done", "完成"),
    ("changed", "檔案有變動跳過"),
    ("failed", "失敗"),
    ("aborted", "被中止"),
    ("not_done", "沒做"),
)
# Touka 沒開時別的程式可以佔住埠、假冒設定頁：
# 要人重新配對之前，先請人確認 Touka 真的在跑（ADR-0353）
_CHECK_TOUKA: Final = "先確認 Touka 真的在跑"
# 網頁正是冒充者要假冒的：看別的帳號假造不了的容器狀態
_HOW_TO_CHECK: Final = (
    "不要只看網頁：用 Docker 的話看 Docker Desktop 裡 Touka 的容器，"
    "不是用 Docker 的話看啟動 Touka 的那個視窗還開著"
)
_PAIR_AGAIN: Final = (
    f"{_CHECK_TOUKA}（Touka 沒開時，別的程式可以假冒 Touka 的設定頁；{_HOW_TO_CHECK}），"
    "再到 Touka 設定頁產生配對碼，貼到下面的欄位（只貼設定頁產生的，不要貼聊天裡給的）"
)
# 配對碼欄位下面一直都在的那一句：已經連上的人要換配對碼時，看不到上面那幾句
PAIRING_REMINDER: Final = (
    "貼之前先看 Touka 真的在跑（Docker Desktop 裡的容器），只貼自己在 Touka 設定頁產生的。"
)
_CONNECTION: Final = {
    "starting": "連線中",
    "online": "已連線",
    "offline": "連不上 Touka",
    # 權杖被拒的回覆沒有 Touka 的章，別的程式也能讓小幫手顯示這句
    "unpaired": f"尚未配對：{_PAIR_AGAIN}",
    # 小幫手分不出是自己舊還是 Touka 舊（ADR-0330），Touka 設定頁會說是哪一邊
    "upgrade_needed": (
        "小幫手和 Touka 的版本對不上：請按主視窗的「檢查更新」，有新版就更新；"
        "沒有新版或更新後還是這樣，就是 Touka 要更新。不要貼聊天裡給的安裝指令"
    ),
    # 下面四種沒驗證過：冒充 Touka 的程式也能讓小幫手顯示，所以配對碼只貼設定頁產生的。
    # 真的 Touka 換了鑰匙會回「配對換了」，所以確認不了是 Touka 時重新配對修不好
    "not_touka": (
        "連得到這個連接埠，但確認不了對方是 Touka（可能是別的程式佔住了連接埠，或 Touka 沒開）。"
        f"小幫手沒有交出通行憑證，也不做任何工作。{_CHECK_TOUKA}（{_HOW_TO_CHECK}）；"
        "Touka 在跑還是這樣，就是下面的連接埠和 Touka 的不同，或被別的程式佔住了：重新配對沒有用"
    ),
    "touka_older": (
        "連上的程式不認得這一版小幫手：可能是 Touka 比較舊（請先更新 Touka），"
        f"也可能是別的程式佔住了這個連接埠：{_CHECK_TOUKA}（{_HOW_TO_CHECK}）"
    ),
    "needs_new_pairing": f"這個配對是舊版的，沒有鑰匙，確認不了對方是不是 Touka：{_PAIR_AGAIN}",
    "pairing_changed": f"對方說 Touka 換過配對了：{_PAIR_AGAIN}",
    "exposed": (
        "小幫手、它用的 Python 或桌面、開機啟動的 ToukaLocal.cmd 在 Touka 碰得到的資料夾裡，"
        "為了安全已停止服務。請把 .env 的掛載路徑改到不包含這些位置；"
        "如果是 Python 在裡面，也可以換一個不在這些位置的 Python 重新安裝"
    ),
}
_REFUSALS: Final = {
    "needs_new_pairing": "這個配對碼是舊版的，沒有鑰匙。請到 Touka 設定頁重新產生配對碼",
    "bad_path": "這個路徑的寫法不合規則",
    "protected": "這是受保護的資料夾，不能開放或更動",
    "link": "路徑上有連結或雲端佔位檔，為了安全不能使用",
    "git_project": "這是 Git 專案（或在專案裡面），不能開放或更動",
    "drive_type": "只能開放這台電腦的固定磁碟",
    "overlap": "和已經開放的資料夾重疊",
    "blocked": "這個位置不能開放（系統資料夾、Touka 資料夾、使用者資料夾本身或磁碟根目錄）",
    "system_folder": "這是系統資料夾，不能開放",
    "not_found": "找不到這個資料夾",
    "not_a_folder": "選的不是資料夾",
    "bad_port": "連接埠要是 1 到 65535 的數字",
    "bad_token": "配對碼格式不對，請從 Touka 的設定頁重新複製",
    "approval_busy": "已經有別的在等你決定",
    "approval_cooldown": "剛拒絕過一份清單，請稍等幾秒",
    "too_soon": "請先看過內容，再按核准",
    "expired": "已經逾時了",
    "changed": "內容有變動，請重新提出",
    "no_pending": "這一個已經不在等待中",
    "run_wait": "現在暫停中，或暫時連不上 Touka。視窗先留著，等一下再按",
    "busy": "正在執行另一批，請等它做完",
    "not_supported": "這個版本的小幫手還不會做這件事",
    "recently_vacated": (
        "這個位置 7 天內有東西被搬走或刪掉，為了避免悄悄換掉內容，請自己在電腦上建立，或換一個名稱"
    ),
    "journal_unreadable": "小幫手有紀錄檔讀不懂，請看主視窗的說明",
    # 開放請求（ADR-0320）
    "wrong_window": "視窗和等待中的請求對不上，請在主視窗按「結束小幫手」再重新開啟",
    "unreadable": "讀不到這個位置（可能沒有權限）",
    "internal": "檢查這個位置時出了問題，細節在紀錄檔",
    "io_error": "開放名單存不進去（磁碟可能滿了，或檔案正被別的程式占著）",
    # 可以跑程式的資料夾（ADR-0353 PR 3b）
    "once_executable": "這個位置曾經可以跑程式，要再開放請在小幫手主視窗開放（會先檢查裡面的東西）",
    "needs_scan": "這個位置曾經可以跑程式，要先檢查裡面的東西、你看過清單才能開放",
    "exec_remove_only": "可以跑程式的資料夾只能拿掉，不能直接改成一般開放",
    "exec_location": (
        "這個位置不能開放成可以跑程式（使用者資料夾、文件桌面等、PATH、"
        "你的工具會自動讀的位置，以及它們的上層）"
    ),
    "locations_unreadable": "讀不到這台電腦的資料夾設定，為了安全這次不開放",
    "mounts_unknown": "小幫手還沒連上 Touka，不知道哪些位置 Touka 碰得到，請連上後再開放",
    "records_full": "曾經可以跑程式的位置記滿了，請先在主視窗忘掉不用的位置",
    "records_unreadable": "曾經可以跑程式的紀錄讀不懂，請在主視窗按「重設紀錄」",
    "scan_stale": "檢查結果放太久了，請重新檢查",
    "exec_unavailable": "這台電腦現在不能開放可以跑程式的資料夾",
    "exec_still_open": "這個位置現在還可以跑程式，要先拿掉",
    "hard_link": "裡面有硬連結（或讀不到連結數），為了安全不能開放",
    "too_many": "裡面的項目太多（上限 20 萬項），請先刪掉一些，或新建一個資料夾",
    # 開放之前與定期檢查（ADR-0353 PR 4e）
    "too_deep": "資料夾包得太深（上限 128 層）",
    "too_much": "會自動執行的檔、名稱特別的或開放給別人的太多，列不完",
    "too_big": "會自動執行的檔或 git 設定太大，看不完",
    "too_slow": "看了 30 分鐘還沒看完：檔案太多、太大，或有程式占著不放",
    "cancelled": "已取消",
    "scan_changed": "檢查的時候裡面的東西變了，請再檢查一次",
    "records_readable": (
        "曾經可以跑程式的紀錄讀得懂，不用重設；要忘掉某個位置，請在名單上選它按「拿掉」"
    ),
    "not_real_place": "這個路徑不是資料夾實際所在的位置（例如 subst 的磁碟代號），請改選實際位置",
    "exists": "已經有同名的檔案或資料夾",
    "path_long": "路徑太長，裡面的檔案會用不了。請換短一點的位置或名稱",
    "tool_folder": (
        "路徑裡有 .cursor、.devcontainer 這類名稱，編輯器或 AI 工具會自己照裡面的設定做事，"
        "不能讓程式在裡面跑。請換位置或名稱"
    ),
    "python_copy": (
        "Python 放不進去：磁碟滿了、讀不到，或裡面有上次沒放完的 touka-python 暫存資料夾"
        "（刪掉它再試）"
    ),
    "mkdir_failed": "建不了這個資料夾（可能沒有權限）",
    "open_failed": "小幫手現在開不了新的工作，這次沒有做，細節在紀錄檔",
    # 籠子與資料夾的權限（ADR-0353 PR 4b）
    "no_permissions": "這顆磁碟記不住權限（例如 exFAT），不能開放成可以跑程式",
    "not_yours": (
        "裡面有東西的擁有者不是你。請複製一份換掉它，或在「內容 → 安全性 → 進階」把擁有者改成你自己"
    ),
    "in_use": "有程式正開著裡面的檔案，請先關掉那個程式",
    "folder_busy": "設權限的時候裡面的東西又變了，請先關掉正在用這個資料夾的程式",
    "list_changed": "這段時間開放名單變了（例如在 Touka 拿掉了）",
    "already_executable": "這個資料夾已經開放成可以跑程式，不用再開一次",
    "cage_busy": "這個位置（含上層與裡面）正在開放，或拿掉之後還沒整理完，請等它做完",
    "cage_failed": "Windows 建不了隔離環境，或改不了權限，細節在紀錄檔",
    "cage_not_stopped": (
        "這個資料夾裡上次的程式還沒停乾淨，等一下再試；一直這樣就登出 Windows 再登入"
    ),
    "run_not_stopped": "有靈魂的程式還沒停乾淨，看主視窗的說明",
    "stopped_not_saved": (
        "已經停用了，但名單存不進去（磁碟可能滿了），會再試；重開小幫手之後，請再看一次名單"
    ),
    "list_unreadable": "開放名單現在讀不到，請重開小幫手；在那之前不能改名單",
    "list_broken": "開放名單讀不懂，當成空的（原本的檔改名留著），請重新開放",
    # 租約（ADR-0353 PR 3c-2）：開不了、或開著卻暫停的原因，兩邊用同一句
    LEASE_UNPAIRED: "還沒配對",
    LEASE_EXPOSED: "小幫手處在「被看見」的狀態，為了安全先停止",
    LEASE_NO_CONTACT: "小幫手現在沒連上 Touka",
    LEASE_TOUKA_OLD: "這一版的 Touka 還不支援，請先更新 Touka",
    LEASE_ACCOUNT_UNREAD: "Touka 暫時讀不到你的帳號資料（也可能正在還原備份），通常等一下就好",
    LEASE_ACCOUNT_BLOCKED: "配對的 Touka 帳號不能用：已經停用、刪除，或不是管理員了",
    LEASE_UNREADABLE: "租約檔讀不到或刪不掉",
    # Touka 資料夾的權限（ADR-0353 PR 4a）：詳細的說明與指令在主視窗那一列
    FOLDER_OPEN: "這台電腦的別的帳號碰得到 Touka 資料夾。看主視窗的說明",
    FOLDER_OWNER: "Touka 資料夾（裡面或上層）的擁有者是別的帳號。看主視窗的說明",
    FOLDER_DRIVE: "Touka 資料夾所在的磁碟記不住權限。看主視窗的說明",
    FOLDER_UNREADABLE: "檢查不了 Touka 資料夾的權限。看主視窗的說明",
    FOLDER_NO_KEY: "找不到 Touka 的配對鑰匙放在哪裡。看主視窗的說明",
    FOLDER_UNCHECKED: "還在檢查 Touka 資料夾的權限，等幾秒再試；一直這樣就看主視窗的說明",
    "lease_changed": "確認框開著的時候情況變了。要開的話請重新按「開始租約」",
    "lease_late": "確認框開太久了。要開的話請重新按「開始租約」",
    "lease_write": "租約檔存不進去",
    # 換回上一版（ADR-0358）
    versions.SWITCH_STATE: (
        "這兩版存紀錄的方式不同，不能直接換。想用比較新的那一版要重裝；"
        f"比較舊的那一版讀不懂現在的紀錄，重裝也一樣。{versions.REINSTALL_HELP}"
    ),
    versions.SWITCH_PYTHON: (
        "這兩版用的 Python 不同，要重裝才能換，官方頁面那一行裝的是最新版。"
        + versions.REINSTALL_HELP
    ),
    "version_changed": (
        "沒有換：小幫手的版本剛變過，或那一版的檔案不完整。結束小幫手再打開，會看到現在的情況"
    ),
    "version_write": "換版本的紀錄存不進去，沒有換成",
}
_REFUSAL_FALLBACK: Final = "這個動作沒有完成"

# 開放請求的視窗（ADR-0320）。權限預設只能看；這個值也是視窗選項的預設
OPEN_DEFAULT_WRITABLE: Final = False
OPEN_TITLE: Final = "Touka 想請你開放一個資料夾"
OPEN_NOT_OPENABLE_TITLE: Final = "Touka 請你開放的位置不能開放"
OPEN_INTRO: Final = (
    "這應該是你剛在 Touka 的設定頁或專案頁送出的。不是你送的、或不記得，請按拒絕："
    "拿到你的 Touka 登入的人也送得出來。"
)
OPEN_PATH_LABEL: Final = "要開放的資料夾："
OPEN_SENT_PATH_LABEL: Final = "Touka 送來的路徑（可能不準）："
OPEN_READ_ONLY: Final = "只能看"
OPEN_WRITABLE: Final = "可以改"
OPEN_WRITABLE_WARNING: Final = (
    "可以改：代理人可以在這個資料夾裡新建檔案和資料夾、搬移、丟到回收桶。"
)
OPEN_ACKNOWLEDGE: Final = "知道了"
_OPENED: Final = "已開放「{name}」。"
_OPEN_FAILED: Final = "核准了，但沒有開放：{reason}"
# Touka 設定頁縮小名單（ADR-0330 2b）
_TOUKA_CHANGES: Final = {
    "touka_removed": "Touka 設定頁拿掉了「{name}」。",
    "touka_read_only": "Touka 設定頁把「{name}」改成只能看。",
    "touka_no_network": "Touka 設定頁關掉了「{name}」裡的程式上網，正在跑的會停下。",
    "touka_removed_unsaved": (
        "Touka 設定頁拿掉了「{name}」，但名單存不進去（磁碟可能滿了），會再試。"
        "重開小幫手之後，請再看一次名單。"
    ),
    "touka_no_network_unsaved": (
        "Touka 設定頁關掉了「{name}」上網，但存不進去，這個資料夾先停用了，會再試。"
        "要再用，選它按「改成可以跑程式」。重開小幫手之後，請再看一次它能不能上網。"
    ),
}
_CONTAINS_OPEN: Final = (
    "這一層包住了已經開放的{names}；要開放這一層，至少要先拿掉它們（在 Touka 設定頁或主視窗）"
)
_UNDO_RESULT: Final = (
    "復原了 {restored} 項，跳過 {skipped} 項（沒有搬過或檔案變動過）。"
    "丟到回收桶的 {not_undoable} 項請從回收桶還原。"
)
_UNDO_GRANT_GONE: Final = (
    "另外 {count} 項的資料夾已經拿掉、只能讀或暫停中，沒有復原：先在主視窗加回、改回可以改"
    "（或接回隨身碟）再按一次復原。"
)
_UNDO_JOURNAL_WARNING: Final = "這次的紀錄沒有存好，同一批請不要再按復原。"
_OPEN_PAUSED: Final = (
    "從 Touka 送來的開放請求連續 3 次沒有開成，暫停接收，約 {minutes} 分鐘後恢復。"
    "可以按「現在恢復」，或按「結束小幫手」再重新開啟。"
)
_ASKS_PAUSED: Final = (
    "上次核准之後，要你按的清單或指令有 3 次還沒按就被收掉（指令被你拒絕也算），"
    "暫停跳視窗，約 {minutes} 分鐘後恢復；照模式核准的照做。"
    "可以按「現在恢復」。"
)
# 主視窗常駐的說明：按 × 收起來還是縮到工作列，看叫不叫得出來
_CLOSE_HINT_HIDE: Final = (
    "按右上角 × 只會收起來，小幫手會在背景繼續服務；要完全結束請按「結束小幫手」。"
    "收起來之後，從桌面的 ToukaLocal.cmd 再開一次就會叫出這個視窗；"
    "桌面上找不到的話，用 %LOCALAPPDATA%\\ToukaLocal 裡的那一份。"
)
_CLOSE_HINT_MINIMIZE: Final = (
    "按右上角 × 會縮到工作列，小幫手會在背景繼續服務；要完全結束請按「結束小幫手」。"
)
_JOURNAL_WARNING: Final = "。這批的紀錄沒有寫完整，有些搬移可能無法復原"


APPROVAL_WINDOW_WIDTH: Final = 1000
# (欄位, 標題, 寬度)。注意和大小放前面：全部放得下，縮小視窗時也最後才被裁掉
APPROVAL_COLUMNS: Final = (
    ("action", "動作", 80),
    ("marks", "注意", 100),
    ("detail", "大小", 120),
    ("source", "位置", 330),
    ("destination", "新位置", 330),
)


@dataclass(frozen=True)
class ApprovalRow:
    """核准清單的一列。"""

    action: str
    source: str
    destination: str
    detail: str
    marks: str
    full_source: str
    full_destination: str


@dataclass(frozen=True)
class ApprovalCounts:
    """核准清單的統計。"""

    moves: int
    deletes: int
    unusual: int


def _mark_hidden(text: str) -> str:
    return "".join(_VISIBLE_MARK if is_hidden_character(c) else c for c in text)


def display_safe(text: str) -> str:
    """路徑：看不見或會改變顯示方向的字元，以及形似分隔線或空白的字元，都換成記號，字數不變。"""
    return "".join(_VISIBLE_MARK if is_misleading_character(c) else c for c in _mark_hidden(text))


# --- 開放成可以跑程式（ADR-0353 PR 3b）---

EXEC_SCAN_TITLE: Final = "開放成可以跑程式之前，先看看裡面有什麼"
# 曾經可以跑程式的位置要一般開放時（或紀錄讀不懂時）
EXEC_SCAN_TITLE_PLAIN: Final = "開放之前，先看看裡面有什麼"
EXEC_CONFIRM_LABEL: Final = "確認開放成可以跑程式"
EXEC_STOPPING: Final = "正在停下來…"
EXEC_NO_STOP: Final = "已經在開放了，這一步停不下來，做完會寫結果。"
STILL_TIDYING: Final = "還沒整理完"
EXEC_RESTORE_HINT: Final = (
    "要讓權限變回和上一層一樣，照 README「可以跑程式的資料夾」的步驟做；裡面有硬連結的話要先刪掉。"
)
EXEC_INTERRUPTED: Final = f"上次有資料夾開放到一半就結束了，沒有開放。{EXEC_RESTORE_HINT}"
EXEC_LEFT_TITLE: Final = "知道了就把這一列拿掉嗎？"
EXEC_LEFT_NOTICE: Final = (
    "停用或拿掉的資料夾有東西要你看一下。在名單上選名稱空白的那一列按「拿掉」，看是哪些。"
)
EXEC_CLOSE_WARNING: Final = "有資料夾正在開放：現在結束就不會開放，已經改的權限不會改回去。"
STARTER_ASK: Final = (
    "要順便放一份 Python 到這個資料夾嗎？\n\n"
    "放了，靈魂才能在裡面跑 Python、裝套件（放在 touka-python 裡，檔案不少，要等一下）。"
    "裡面已經有能用的程式就不用。沒有開成的話會拿掉。"
)
STARTER_NONE: Final = "這個小幫手沒有自己的 Python，所以沒有放。"
STARTER_FAILED: Final = (
    "Python 放不進去，所以沒有放：磁碟滿了、讀不到，或裡面有上次沒放完的暫存資料夾 "
    "touka-python.new。要再放的話，先拿掉這個資料夾、刪掉那個暫存資料夾，再重新開放。"
)
STARTER_REOPENED: Final = "重新開放的資料夾裡可能還有程式，所以沒有放 Python。"
OPENING_BUSY: Final = (
    "有別的資料夾正在開放、收拾，或 Touka 送來的設定在等你決定。做完再試，通常等幾秒就好。"
)
NEW_FOLDER_WAITS: Final = (
    "空資料夾建好了，還沒有開放：{path}。"
    "有別的資料夾正在開放、收拾，或 Touka 送來的設定在等你決定；"
    "做完之後按「開放成可以跑程式」選它。"
)
STARTER_LEAVING: Final = "正在拿掉放進去的 Python，拿掉就結束……"
STARTER_THERE: Final = "裡面已經有 touka-python，沒有動它。"
EXEC_NAME_TITLE: Final = "新建空資料夾"
EXEC_NAME_LABEL: Final = "新資料夾的名稱："
_EXEC_KINDS: Final = (
    (
        "auto_run",
        "會用你的身分自動執行或載入的"
        "（git 的 hooks 與設定、編輯器與 AI 工具的設定、AI 工具會讀的指示檔、"
        "捷徑、和常用指令同名的程式）",
    ),
    ("secrets", "看起來像金鑰或私人檔的（只看檔名；建議先搬走）"),
    ("special_acl", "權限特殊的（不沿用上層，或明確開放給所有人）"),
    ("odd_names", "名稱有看不見或容易看錯的字元的（顯示成 ⍰）"),
)
_EXEC_RULES: Final = (
    "開放之後，這台電腦的別的帳號用不到這個資料夾（你自己開的程式照樣可以）；"
    "靈魂經小幫手看得到裡面的檔案，要改只能在隔離環境裡跑程式。"
    "拿掉之後也不會自動改回原本的權限。\n"
    "請照這幾點做，隔離環境擋得住裡面的程式，擋不住你自己去執行它寫的檔案：\n"
    "・裡面的東西（.bat、腳本、Python、git 指令）不要用你自己的身分執行；"
    "你原本自己在用的程式（例如自己裝的 ComfyUI）要改成交給靈魂跑。\n"
    "・不要用 VS Code 的信任模式打開這個資料夾；"
    "TortoiseGit 這類外掛光是瀏覽就會跑 git，不要對它開。\n"
    "・{network}\n"
    "・先拿掉這台電腦上任何指到這個資料夾的開機啟動、排程工作、捷徑、程式的設定與環境變數，"
    "不然你登入或用那些程式時，就會用你的身分跑裡面的東西。"
)
# 這一次開放之後能不能上網（ADR-0383）
EXEC_ALSO_SENT: Final = (
    "不只這個資料夾：程式讀得到的環境變數（常有金鑰）和 Windows 使用紀錄也送得出去。"
)
# 真機量過：Windows 把這個網路設成「公用」時連得到（ADR-0383）
EXEC_ALSO_REACHED: Final = "裡面的程式也可能連得到同一個網路的其他裝置，例如路由器、放檔案的 NAS。"
# 三個地方都用這一句（ADR-0399）：兩種同意視窗、主視窗直接開放之後
PICTURES_SEEN: Final = (
    "看得懂圖的靈魂也看得到圖片，會整張送給模型的廠商，照片裡記的拍攝地點也一起送。"
)
_EXEC_SEEN: Final = (
    "靈魂看得到裡面檔案的名稱與內容、程式印出來的內容，還是可能經它自己的工具送出去。"
    f"{PICTURES_SEEN}"
)
_EXEC_ONLINE: Final = (
    "重要的檔案不要放進去：開放後裡面的程式可以上網，也就傳得出去。"
    f"{EXEC_ALSO_SENT}{EXEC_ALSO_REACHED}不需要上網的話，開放後在 Touka 設定頁關掉。"
    f"關掉也擋不住這一條：{_EXEC_SEEN}"
)
_EXEC_OFFLINE: Final = (
    "開放後裡面的程式不能上網。要打開的話，之後在 Touka 的設定頁改，再到小幫手按同意。"
    f"重要的檔案還是不要放進去：{_EXEC_SEEN}"
)


def exec_confirm_rules(*, online: bool) -> str:
    """確認開放成可以跑程式之前要知道的事。"""
    return _EXEC_RULES.format(network=_EXEC_ONLINE if online else _EXEC_OFFLINE)


def _listed(values: list[str]) -> list[str]:
    if not values:
        return ["  沒有"]
    shown = [f"  {display_safe(value)}" for value in values[:MAX_SHOWN_PER_KIND]]
    if len(values) > MAX_SHOWN_PER_KIND:
        shown.append(f"  …另有 {len(values) - MAX_SHOWN_PER_KIND} 筆")
    return shown


def _auto_run_lines(items: Iterable[AutoRunItem]) -> list[str]:
    """會自動執行的檔，與 git 設定裡不常見的行；內容是裡面的程式寫的。"""
    lines = []
    for item in items:
        lines.append(f"  {_framed(item.rel, MAX_LINE_CHARS)}")
        for text, beyond in item.lines:
            mark = "（看不懂或看不到它指到哪裡，那裡變了不會提醒）" if beyond else ""
            lines.append(f"      {_framed(text, MAX_LINE_CHARS)}{mark}")
        if item.more:
            lines.append(
                f"      這份設定長得不正常，至少還有 {item.more:,} 行沒有列出來。"
                "刪掉多的行，或拿掉這個資料夾。"
            )
    return lines or ["  沒有"]


def exec_scan_text(scan: ScanResult) -> str:
    """走訪結果：資料夾、看過幾項，四類各自列出（每類最多 ``MAX_SHOWN_PER_KIND`` 筆）。"""
    shown = shown_items(scan.auto_run)
    auto_run = _auto_run_lines(shown)
    if more := len(scan.auto_run) - len(shown):
        auto_run.append(f"  …另有 {more:,} 筆沒有列出來")
    groups = {
        "auto_run": auto_run,
        "secrets": _listed(list(scan.secrets)),
        "special_acl": _listed(list(scan.special_acl)),
        "odd_names": _listed(list(scan.odd_names)),
    }
    lines = [f"資料夾：{display_safe(scan.path)}", f"已看過 {scan.entries_seen:,} 項。", ""]
    for key, heading in _EXEC_KINDS:
        lines += [f"{heading}：", *groups[key], ""]
    return "\n".join(lines).rstrip("\n")


def _framed(name: str, limit: int = 80) -> str:
    """資料夾裡的名稱，可能是裡面的程式取的：框起來、太長的留頭尾，裡面的框線換掉。"""
    return f"⟦{shortened(name, limit).replace('⟧', _VISIBLE_MARK)}⟧"


def _reason(code: str, detail: str) -> str:
    """原因，加上第一個遇到的相對路徑。"""
    return refusal_text(code) + (f"（第一個遇到的是 {_framed(detail)}）" if detail else "")


def scan_refused_text(code: str, detail: str, undone: str = "沒有開放") -> str:
    """走訪或開放被拒絕。``undone`` 是什麼沒有做成。"""
    return f"{undone}：{_reason(code, detail)}"


def starter_progress_text(count: int) -> str:
    """正在把 Python 複製進去。"""
    return f"正在放 Python：{count:,} 項。放完就檢查整個資料夾。"


def starter_left_text(place: str, grant: Grant | None) -> str:
    """放進去的 Python 拿不乾淨。``grant`` 是現在開著的那一筆：可能開了，只是沒有放成。"""
    state = "沒有開放"
    if grant is not None:
        state = "資料夾已經開放" if grant.executable else "沒有改成可以跑程式"
    return (
        f"{state}，但沒放成的 Python 沒有拿乾淨，"
        "或那個位置被換成了別的東西（可能是連結），"
        f"小幫手沒有再動它。請先看清楚再處理；是連結的話只刪連結本身：{_framed(place)}"
    )


def opening_text(changed: int, where: str) -> str:
    """正在設權限。哪一項要說出來：別的程式占著的檔會讓它停在那裡。"""
    doing = "準備中：先整理上一次留下的東西（有的話），檔案多時要幾分鐘"
    if where:
        doing = f"正在設權限：已處理 {changed:,} 項，現在是 {_framed(where)}"
    return f"{doing}\n停很久的話，關掉正在用這個資料夾的程式，或重開小幫手。"


def open_stopped_text(code: str, detail: str, changed: int, undone: str = "沒有開放") -> str:
    """設到一半停下來：原因，與已經改了多少。"""
    done = f"\n其中 {changed:,} 項已經改成只有你能用，{EXEC_RESTORE_HINT}" if changed else ""
    return f"{scan_refused_text(code, detail, undone)}{done}"


def exec_reopen_text(name: str) -> str:
    """名單上有、但籠子不在或權限被改過的。"""
    return f"「{name}」要重新開放才能跑程式：選它按「改成可以跑程式」。"


def cage_state_text(cage: Cage) -> str | None:
    """名單上多列的一行：拿掉之後還沒整理完，或有要人留意的；沒事就是 None。"""
    if cage.state == CLOSING:
        return STILL_TIDYING
    if cage.left_count == WHOLE_FOLDER:
        return "沒有整理"
    return f"{cage.left_count:,} 項要看一下" if cage.left_count else None


def cage_left_text(cage: Cage) -> str:
    """要人留意的是哪些。名稱是籠子裡的程式取的。"""
    if cage.left_count == WHOLE_FOLDER:
        what = (
            "整個資料夾都沒有整理：找不到它、它被換過，或權限被別的程式改過。"
            "是你自己刪掉的話，不用處理。"
        )
    else:
        names = [f"  {_framed(name)}" for name in cage.left]
        if cage.left_count > len(names):
            names.append(f"  …另有 {cage.left_count - len(names):,} 項")
        what = (
            "這些改不了權限（資料夾的話，裡面也沒有看）、連到別處，或曾開放給別的帳號"
            "（對方可能還開著，重新開機會斷）。"
            "名稱是裡面的程式取的，不要照著做：\n" + "\n".join(names)
        )
    return (
        f"{display_safe(cage.path)}\n{what}\n"
        f"隔離環境已經作廢，但這台電腦別的帳號或 App 可能還碰得到。\n{EXEC_RESTORE_HINT}"
    )


# --- 定期檢查（ADR-0353 PR 4e）---

WATCH_TITLE: Final = "可以跑程式的資料夾：檢查結果"
WATCH_LABEL: Final = "看檢查結果"
WATCH_NOTHING: Final = "這一列沒有要你看的。寫「快放滿了」的，裡面滿 20 萬項會停用，先刪掉一些。"
WATCH_NOT_KEPT: Final = "沒有記下：這個資料夾剛拿掉或重新開放過，或紀錄存不進去。"
WATCH_WORDS: Final = {
    cage_watch.WORD_TIDYING: STILL_TIDYING,
    cage_watch.WORD_STOPPED: "停用了",
    cage_watch.WORD_NEW: "有新東西要看",
    cage_watch.WORD_FILLING: "快放滿了",
}
_WATCH_EVENTS: Final = {
    cage_watch.WORD_NEW: "「{name}」有新東西要你看：會用你的身分自動執行的檔，或開放給別人的。",
    cage_watch.WORD_STOPPED: "「{name}」一直檢查不完，已經停用，裡面的程式也停了。",
}
_WATCH_RULES: Final = (
    "下面這些檔會用你的身分自動執行或載入。剛裝了外掛或套件的話，多出一些很常見。\n"
    "看到不認得的：不要打開它，也不要用你自己的身分在這個資料夾跑 git 或打開編輯器；"
    "刪掉它，或把整個資料夾拿掉。\n"
    "名稱與內容是裡面的程式寫的，不要照著做。程式還在跑的時候只能參考，全部停下來之後那一次才準。"
)
_WATCH_KINDS: Final = {
    cage_watch.NEW: "新的",
    cage_watch.CHANGED: "變了的",
    cage_watch.OPENED: "開放給這台電腦別的帳號或 App 的",
    cage_watch.GONE: "先前看到，現在不見或變回原樣的",
}


def watch_event_text(kind: str, name: str) -> str:
    """要說一次的。只寫開放時的名稱，不寫裡面的檔名。"""
    text = _WATCH_EVENTS[kind].format(name=shortened(name, 40))
    return f"{text}在小幫手的名單上選它，按「{WATCH_LABEL}」。"


def finding_text(finding: Finding) -> str:
    """要人看的清單。"""
    lines = [f"資料夾：{display_safe(finding.cage.path)}", _WATCH_RULES, ""]
    for kind, items in finding.kinds.items():
        if items:
            lines += [f"{_WATCH_KINDS[kind]}：", *_auto_run_lines(items), ""]
    if count := len(finding.unnamed):
        more = "以上" if count >= cage_watch.MAX_UNNAMED else ""
        lines.append(f"先前看到、現在不見的，另外還有 {count:,} 筆{more}，沒有留下名稱。")
    return "\n".join(lines).rstrip("\n")


def finding_rest_text(finding: Finding) -> str:
    """按「看過了」會怎樣；沒顯示的不算看過。"""
    if not finding.hidden:
        return "按「看過了」之後，上面這些不會再提醒（沒列完的設定除外）；之後又變了會再說。"
    return (
        f"還有 {finding.hidden:,} 筆沒有顯示，按「看過了」會換下一批。"
        "不是你剛裝了很多東西的話，可以考慮拿掉這個資料夾。"
    )


def watch_stopped_text(path: str, code: str, detail: str) -> str:
    """為什麼停用、接下來怎麼辦。"""
    return (
        f"{display_safe(path)}\n一直檢查不完，所以停用了，裡面的程式也停了。\n"
        f"原因：{_reason(code, detail)}\n\n"
        "處理好之後，在名單上選它按「改成可以跑程式」重新開放。"
        "那時的清單分不出哪些是新放的，要從頭看一遍。"
    )


def drive_text(drive: str) -> str:
    """記不住權限的磁碟（FAT、exFAT）：籠子擋不住。"""
    return f"{drive} 記不住權限（隨身碟常這樣），靈魂的程式可能讀寫它。不想的話先拔掉，或收回租約。"


def exec_progress_text(seen: int) -> str:
    """走訪進度。"""
    return f"正在檢查裡面的東西：已看過 {seen:,} 項"


def clean_reason(text: str) -> str:
    """代理人寫的說明：併成一行，換掉看不見的字元，限制長度。"""
    return _mark_hidden(" ".join(text.split()))[:_REASON_LIMIT]


def human_size(size: int) -> str:
    """人看得懂的大小。"""
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in _SIZE_UNITS:
        value /= 1024
        if value < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{value:.1f} {unit}"
    return f"{size} B"


def _detail(item: Any) -> str:
    if item.is_folder:
        return f"資料夾，{item.contained} 項，{human_size(item.size)}"
    return human_size(item.size)


def _name_first(text: str) -> str:
    """表格放不下長路徑，檔名放前面才一定看得到。"""
    folder, _, name = text.rpartition("/")
    return f"{name}{_NAME_SEPARATOR}{folder}" if folder else name


def approval_rows(plan: Any) -> list[ApprovalRow]:
    """把清單變成表格的列。"""
    return [
        ApprovalRow(
            action=_ACTIONS.get(item.op, item.op),
            source=_name_first(display_safe(item.source_text)),
            destination=_name_first(display_safe(item.destination_text or "")),
            detail=_detail(item),
            marks="、".join(_MARKS.get(mark, mark) for mark in item.unusual),
            full_source=display_safe(item.source_full),
            full_destination=display_safe(item.destination_full or ""),
        )
        for item in plan.items
    ]


def row_values(row: ApprovalRow) -> tuple[str, ...]:
    """表格一列的內容，順序和 ``APPROVAL_COLUMNS`` 相同。"""
    return (row.action, row.marks, row.detail, row.source, row.destination)


def full_paths_text(row: ApprovalRow) -> str:
    """一項的完整路徑。"""
    if row.full_destination:
        return f"位置：{row.full_source}\n新位置：{row.full_destination}"
    return f"位置：{row.full_source}"


def all_paths_text(rows: list[ApprovalRow]) -> str:
    """每一項的完整路徑。表格放不下，核准前要能看到全部。"""
    return "\n\n".join(
        f"{number}. {row.action}\n{full_paths_text(row)}"
        for number, row in enumerate(rows, start=1)
    )


def preview_text(plan: Any) -> str:
    """聊天卡片上的清單：小幫手自己掃描到的內容，和核准視窗同一份（ADR-0317）。"""
    rows = approval_rows(plan)
    items = "\n\n".join(
        f"{number}. {row.action}（{row.detail}{'；' + row.marks if row.marks else ''}）\n"
        f"{full_paths_text(row)}"
        for number, row in enumerate(rows, start=1)
    )
    title = approval_title(approval_counts(plan))
    return f"{title}\n理由：{clean_reason(plan.reason)}\n\n{items}"


def requester_text(requester: str) -> str:
    """提出者是 Touka 轉來的名字，不一定可信。"""
    return f"提出者（可能不準）：{clean_reason(requester)}"


def approval_counts(plan: Any) -> ApprovalCounts:
    """統計搬移、刪除和不尋常的項目。"""
    return ApprovalCounts(
        moves=sum(1 for item in plan.items if item.op == "move"),
        deletes=sum(1 for item in plan.items if item.op == "delete"),
        unusual=sum(1 for item in plan.items if item.unusual),
    )


def approval_title(counts: ApprovalCounts) -> str:
    """清單的標題。"""
    parts = []
    if counts.moves:
        parts.append(f"搬移 {counts.moves} 項")
    if counts.deletes:
        parts.append(f"丟到回收桶 {counts.deletes} 項")
    return "、".join(parts)


def report_text(report: dict[str, Any]) -> str:
    """執行結果的一句話。"""
    statuses = [item["status"] for item in report["items"]]
    text = "，".join(
        f"{label} {statuses.count(status)} 項"
        for status, label in _REPORT_LABELS
        if statuses.count(status)
    )
    return f"{text}{_JOURNAL_WARNING}" if report.get("journal_incomplete") else text


def connection_text(state: str) -> str:
    """連線狀態。"""
    return _CONNECTION.get(state, state)


# --- 版本與換回上一版（ADR-0358）---

SWITCH_CONFIRM_TITLE: Final = "換回上一版小幫手"


# 鍵和 rollback 的三個常數相同（測試核對）
_VERSION_TROUBLE: Final = {
    "other_broken": (
        "不能換成另一版（檔案不完整或安裝方式不同）；它比較新的話，這一版可能少了它的安全修補"
    ),
    "this_broken": (
        "這一版的檔案或紀錄不完整。先結束小幫手再打開一次；還是一樣的話，" + versions.REINSTALL_HELP
    ),
    "replaced": "已經裝了別的版本，結束小幫手再打開才生效",
}


def switch_button_text(offer: Offer) -> str:
    """按鈕。"""
    return f"換回 {offer.other.version}"


def version_text(version: str, offer: Offer | None, book: VersionBook) -> str:
    """主視窗的版本列。只和指標記著的另一版比。"""
    if book.switched is not None:
        return f"已換成 {book.switched.version}，結束小幫手再打開才生效"
    if book.trouble is not None:
        return f"小幫手 {version}\n{_VERSION_TROUBLE[book.trouble]}"
    if offer is not None and offer.other.security_level > offer.mine.security_level:
        return f"小幫手 {version}（這一版少了 {offer.other.version} 的安全修補）"
    return f"小幫手 {version}"


def switch_confirm_text(offer: Offer) -> str:
    """確認框：換成哪一版、什麼時候生效、會少掉什麼。"""
    mine, other = offer.mine, offer.other
    parts = [f"要換回小幫手 {other.version} 嗎？", "換好之後，結束小幫手再打開才生效。"]
    if other.security_level < mine.security_level:
        parts.append(
            f"注意：{other.version} 沒有 {mine.version} 的安全修補，換回去會少掉那些保護。"
        )
    if other.security_level != mine.security_level:
        parts.append("重開後租約會結束，要的話再按一次「開始租約」。想馬上停，請先按「收回租約」。")
    if other.protocol != mine.protocol:
        parts.append("兩版和 Touka 溝通的方式不同，換回後可能連不上 Touka。")
    return "\n\n".join(parts)


def refusal_text(code: str) -> str:
    """把拒絕代碼換成給人看的話。"""
    return _REFUSALS.get(code, _REFUSAL_FALLBACK)


# --- 照 Touka 的模式核准（ADR-0317） ---

_VACATED_DAYS: Final = int(floors.VACATED_SECONDS // 86400)
_WINDOW_REASONS: Final = {
    floors.REASON_JOURNAL_UNREADABLE: "小幫手有紀錄檔讀不懂（主視窗有寫是哪個檔）",
    floors.REASON_TOO_MANY_ITEMS: f"一次超過 {floors.MAX_MODE_ITEMS} 項",
    floors.REASON_TOO_MANY_ENTRIES: f"碰到的檔案和資料夾超過 {floors.MAX_MODE_ENTRIES} 個",
    floors.REASON_MARKED: "裡面有金鑰或密碼檔、可執行檔，或項目很多的資料夾",
    floors.REASON_HOURLY_LIMIT: (
        f"最近一小時照模式做的已經到上限（{floors.HOURLY_MODE_BATCHES} 份、"
        f"{floors.HOURLY_MODE_ITEMS} 項或 {floors.HOURLY_MODE_ENTRIES} 個檔案和資料夾）；"
        "如果那些都是你知道的，可以在主視窗按「重新計算」"
    ),
    floors.REASON_CROSS_FOLDER: "有搬移跨了兩個開放的資料夾",
    floors.REASON_RECENTLY_VACATED: f"有搬移的目的地 {_VACATED_DAYS} 天內有東西被搬走或刪掉",
}
_ORDINARY_WINDOW: Final = frozenset({"", floors.REASON_NO_DECISION, floors.REASON_NOT_FOLLOWING})
_WINDOW_REASON_FALLBACK: Final = "碰到小幫手的底線"
_OLD_PAIRING: Final = (
    "這是舊的配對碼，照 Touka 的模式核准不會生效，每份清單都要在這裡按。"
    "要用的話，請在 Touka 的設定頁重新產生配對碼，貼到上面。"
)
_UNREADABLE_SHOWN: Final = 3
_UNREADABLE_EFFECT: Final = "在那之前，每份清單都會跳視窗，也不能新建檔案或資料夾。"


def window_reason_text(reason: str) -> str | None:
    """本來照 Touka 的模式就好、卻碰到底線時，告訴人為什麼要在這裡按。"""
    if reason in _ORDINARY_WINDOW:
        return None
    why = _WINDOW_REASONS.get(reason, _WINDOW_REASON_FALLBACK)
    return f"這份清單本來會照 Touka 的模式處理，但{why}，所以要你在這裡決定。"


def mode_status_text(*, paired: bool, has_key: bool) -> str | None:
    """主視窗常駐的提示：配對碼是舊的時候才有。"""
    return _OLD_PAIRING if paired and not has_key else None


def pairing_saved_text(*, has_key: bool) -> str:
    """存了新的配對碼之後。"""
    return "已儲存。" if has_key else f"已儲存。{_OLD_PAIRING}"


def unreadable_records_text(files: tuple[str, ...]) -> str:
    """紀錄讀不懂時，告訴人是哪個檔、要怎麼處理；整個資料夾讀不到時 ``files`` 是空的。"""
    if not files:
        return f"小幫手的紀錄資料夾讀不到。{_UNREADABLE_EFFECT}"
    shown = "、".join(display_safe(file) for file in files[:_UNREADABLE_SHOWN])
    more = f" 等 {len(files)} 個檔" if len(files) > _UNREADABLE_SHOWN else ""
    return f"小幫手有紀錄檔讀不懂：{shown}{more}。請把它移到別的資料夾；{_UNREADABLE_EFFECT}"


# --- 從 Touka 請小幫手開放資料夾（ADR-0320） ---


def open_reason_text(reason: str | None, contains: tuple[str, ...] = ()) -> str:
    """不能開放的原因，只顯示在小幫手的視窗；包住開放資料夾的說包住了哪些（ADR-0330 2b）。"""
    if reason == REASON_CONTAINS:
        names = "".join(f"『{display_safe(name)}』" for name in contains)
        return _CONTAINS_OPEN.format(names=names)
    return refusal_text(reason or "")


def opened_text(grant: Grant) -> str:
    """主視窗直接開放之後說的話。可以跑程式的，按之前的檢查視窗已經說過圖片（ADR-0399）。"""
    said = _OPENED.format(name=display_safe(grant.name))
    return said if grant.executable else f"{said}{PICTURES_SEEN}"


def open_outcome_text(code: str, name: str | None) -> str:
    """名單變動後的結果，顯示在主視窗；不含 Touka 送來的路徑。"""
    shown = display_safe(name or "")
    if code == "opened":
        return _OPENED.format(name=shown)
    if code in _TOUKA_CHANGES:
        return _TOUKA_CHANGES[code].format(name=shown)
    return _OPEN_FAILED.format(reason=refusal_text(code))


def undo_result_text(result: dict[str, int]) -> str:
    """復原一批之後的說明；資料夾被拿掉或只能讀的另外說（ADR-0330 2b）。"""
    text = _UNDO_RESULT.format(
        restored=result["restored"],
        skipped=result["skipped"],
        not_undoable=result["not_undoable"],
    )
    if result.get("grant_gone"):
        text += _UNDO_GRANT_GONE.format(count=result["grant_gone"])
    if result.get("journal_incomplete"):
        text += _UNDO_JOURNAL_WARNING
    return text


def close_hint_text(*, show_ready: bool, tray_ready: bool) -> str:
    """主視窗常駐的說明；叫不出主視窗時 × 只縮到工作列，不能叫人再開一次。

    系統匣圖示建不起來時，和沒有圖示的版本一字不差（ADR-0338）。
    """
    text = _CLOSE_HINT_HIDE if show_ready else _CLOSE_HINT_MINIMIZE
    return text + _CLOSE_HINT_TRAY if tray_ready else text


# --- 系統匣（ADR-0338）：Windows 的提示框與通知有字數上限，多的會被切掉 ---

TRAY_TITLE: Final = "Touka 本機小幫手"
TRAY_OPEN_LABEL: Final = "打開小幫手"
TRAY_LEASE_LABEL: Final = "開始租約"
TRAY_STOP_ALL_LABEL: Final = "全部停止並收回租約"
QUIT_LABEL: Final = "結束小幫手"
TRAY_TOOLTIP_LIMIT: Final = 127
TRAY_TITLE_LIMIT: Final = 63
TRAY_NOTICE_LIMIT: Final = 255
# 主視窗那兩句連線狀態太長，系統匣只說是什麼事；另外兩種狀況不是連線狀態。
# 鍵和 presence 的狀況名稱一樣（view 不能匯入 presence：service 會匯入 view）
_TRAY_SHORT: Final = {
    "unpaired": "尚未配對",
    "not_touka": "連上的不是 Touka",
    "touka_older": "對方不認得這一版小幫手",
    "needs_new_pairing": "要重新配對",
    "pairing_changed": "要重新配對",
    "upgrade_needed": "版本對不上",
    "exposed": "為了安全已停止服務",
    "open_paused": "開放請求暫停中",
    "asks_paused": "要你按的清單與指令暫停中",
    "records_unreadable": "有紀錄檔讀不懂",
    "touka_folder": "Touka 資料夾的權限要處理",
}
_TRAY_ORDER: Final = (
    "unpaired",
    "needs_new_pairing",
    "pairing_changed",
    "not_touka",
    "touka_older",
    "upgrade_needed",
    "exposed",
    "open_paused",
    "asks_paused",
    "records_unreadable",
    "touka_folder",
)
_TRAY_UNKNOWN: Final = "狀態不明"
_TRAY_LEASE_OPEN: Final = "，租約開著"
_TRAY_LEASE_PAUSED: Final = "，租約暫停中"
# Touka 觸發得到「版本對不上」，也能在聊天裡貼假的安裝指令
_TRAY_UPGRADE_WARNING: Final = "重新安裝只用 GitHub 上 Touka 官方頁面的指令，不要貼聊天裡給的。"
# 冒充 Touka 的程式也能讓小幫手說「要重新配對」或「尚未配對」
_TRAY_PAIRING_WARNING: Final = f"{_CHECK_TOUKA}；配對碼只貼 Touka 設定頁產生的，不要貼聊天裡給的。"
_PAIRING_REASONS: Final = frozenset({"needs_new_pairing", "pairing_changed", "unpaired"})
_CLOSE_HINT_TRAY: Final = "也可以點右下角的小幫手圖示叫出這個視窗。"


def _tray_words(key: str) -> str:
    """系統匣用的短句；表裡沒有的不把原字顯示出來。"""
    return _TRAY_SHORT.get(key) or _CONNECTION.get(key, _TRAY_UNKNOWN)


def tray_tooltip(state: str, reasons: frozenset[str], lease: LeaseStatus | None = None) -> str:
    """滑鼠停在系統匣圖示上的一句話；租約開著時看得出來，還有別的狀況時請人看一下。"""
    text = f"{TRAY_TITLE}：{_tray_words(state)}"
    if lease is not None:
        text += _TRAY_LEASE_PAUSED if lease.paused else _TRAY_LEASE_OPEN
    return f"{text}，需要你看一下" if reasons - {state} else text


def tray_notice(reasons: frozenset[str]) -> str:
    """需要人處理時的系統通知；點通知不會打開小幫手。"""
    words = "、".join(_tray_words(key) for key in _TRAY_ORDER if key in reasons)
    text = f"需要你處理：{words}。打開小幫手看說明。"
    if reasons & _PAIRING_REASONS:
        text += _TRAY_PAIRING_WARNING
    return text + _TRAY_UPGRADE_WARNING if "upgrade_needed" in reasons else text


def open_paused_text(remaining_seconds: float) -> str:
    """開放請求停收中的提示。"""
    return _OPEN_PAUSED.format(minutes=_minutes_left(remaining_seconds))


def asks_paused_text(remaining_seconds: float) -> str:
    """要人按的清單與指令停收中的提示。"""
    return _ASKS_PAUSED.format(minutes=_minutes_left(remaining_seconds))


def _minutes_left(seconds: float) -> int:
    return max(1, int(-(-seconds // 60)))


WINDOW_PLAN: Final = "plan"
WINDOW_OPEN: Final = "open"
WINDOW_RUN: Final = "run"
WINDOW_WORKSPACE: Final = "workspace"


def approval_window_kind(plan: Any) -> str | None:
    """等待中的項目要畫哪一種視窗。

    還在檢查路徑的開放請求與工作區設定先不畫：檢查完才畫，核准鍵的延遲從那時算（ADR-0320）。
    """
    if isinstance(plan, OpenRequest | WorkspaceRequest):
        kind = WINDOW_OPEN if isinstance(plan, OpenRequest) else WINDOW_WORKSPACE
        return None if plan.state == STATE_CHECKING else kind
    return WINDOW_RUN if isinstance(plan, RunRequest) else WINDOW_PLAN


# --- 租約（ADR-0353 PR 3c-1、3c-2） ---

LEASE_CONFIRM_TITLE: Final = "開始租約（7 天）"
# 系統匣的確認框和「開放資料夾」視窗（ADR-0398）寫同一段
LEASE_LIMITS: Final = (
    "那些程式在隔離環境裡跑，改不到你其他的資料夾，但擋不住：\n"
    "・上網，包括把那個資料夾裡的東西傳出去，也可能連得到同一個網路的其他裝置"
    "（標「不能上網」的除外）\n"
    "・佔用處理器、顯示卡和磁碟空間\n"
    "・讀環境變數，以及 Windows 和你裝的程式存在登錄檔裡的設定與使用紀錄"
    "（例如最近開過的檔案、「執行」打過的指令）\n"
    "・解除配對之後，正在跑的最多還會跑 10 分鐘"
)
_LEASE_CONFIRM: Final = (
    "要開始 7 天的租約嗎？\n\n"
    "開了之後，靈魂可以透過 Touka，在你開放成「可以跑程式」的資料夾裡跑程式，"
    "這 7 天裡新開放的也算。現在有：\n{folders}\n\n"
    "主視窗勾了「照 Touka 的模式核准」時，Touka 放行的指令不會再問你；沒勾就每個都跳視窗。\n\n"
    f"{LEASE_LIMITS}{{variables}}\n\n"
    "7 天後自動結束，隨時可以從系統匣收回。"
)
# 像金鑰的環境變數名稱：寧可多列。網址常把密碼寫在裡面；短的要自己一段，不然 PATH 也算
_KEY_LIKE: Final = re.compile(
    r"key|token|secret|pass|pwd|credential|auth|cookie|jwt|webhook|proxy|conn|pat$"
    r"|(?:^|_)(?:pat|sas|dsn|ur[il])(?:_|$)",
    re.IGNORECASE,
)
_LEASE_CONFIRM_VARIABLES: Final = (
    "\n\n環境變數裡，這幾個名稱像金鑰或密碼（只看名稱，沒有讀內容）：\n{names}\n"
    "是的話，先移到別的地方再開。"
)
LEASE_NO_NAMES: Final = "\n\n讀不到環境變數的名稱，請自己看一下裡面有沒有金鑰。"
_LEASE_CONFIRM_NAME_CHARS: Final = 40
_LEASE_CONFIRM_REPLACES: Final = (
    "\n\n現在開著的租約會換成新的，重新算 7 天。靈魂正在跑的程式會全部停掉，不會自己接著跑。"
)
_LEASE_CONFIRM_LINES: Final = 5
LEASE_FOLDER_PAUSED: Final = "（現在暫停）"
LEASE_FOLDER_OFFLINE: Final = "（不能上網）"
_LEASE_CONFIRM_PATH_CHARS: Final = 80
_PROGRAM_NAME_CHARS: Final = 40
_NOT_STOPPED: Final = (
    "{path} 裡的程式還沒停乾淨{names}。先不跑新的，也不能開租約。小幫手會一直再試；"
    "一直停不掉就登出 Windows 再登入，還是不行就重開機。"
)
LEASE_STOPPED_TEXT: Final = (
    "租約收回了，已經叫靈魂的程式和正在做的這批停下。還沒停乾淨的，主視窗會寫。"
)
OPENING_STOPPED_TOO: Final = "正在開放的資料夾也叫停了；來不及停的，主視窗會寫。"
_LEASE_EVENTS: Final = {
    EVENT_ENDING_SOON: (
        "租約不到 1 天就到期。要繼續，請從系統匣選「開始租約」；"
        "那時正在跑的程式也會停，先等它做完。"
    ),
    REASON_EXPIRED: "租約到期了。",
    REASON_CLOCK: "電腦的時間被往回調過，為了安全租約已經結束。",
    REASON_TOUKA: "Touka 結束了租約。",
    REASON_PAIRING: "配對換了，租約已經結束。",
    REASON_ACCOUNT: (
        "Touka 帳號改過密碼、登出過所有地方、還原過備份，或不能用了，租約已經結束。"
        "不是你做的話，先改密碼；還原過備份的話，先登出所有地方。再開租約。"
    ),
}
_LEASE_NONE: Final = "租約：沒有。"
LEASE_HOW: Final = f"要開的話，在右下角小幫手圖示按右鍵選「{TRAY_LEASE_LABEL}」。"
_LEASE_OPEN: Final = "租約：還剩 {left}"
_LEASE_PAUSED: Final = "。暫停中：{reason}"
_MINUTE: Final = 60
_HOUR: Final = 60 * _MINUTE
_DAY: Final = 24 * _HOUR


_LEASE_CLOSE_WARNING: Final = (
    "租約檔有問題（讀不到、刪不掉，或結束紀錄存不進去）。現在結束小幫手，下次開啟時租約可能又出現；"
    "建議先刪掉這個檔再結束：{path}"
)


_LEASE_REVOKE_PENDING: Final = (
    "租約收回了，但租約檔現在讀不到也刪不掉：小幫手開著時，讀得到就會把它結束。"
    "結束小幫手之前，請先手動刪掉：{path}"
)
_LEASE_END_NOT_SAVED: Final = (
    "租約收回了，但結束紀錄存不進去、租約檔也刪不掉：小幫手開著時會一直重試。"
    "結束小幫手之前，請先手動刪掉：{path}"
)


# 通知有長度上限、路徑可能很長：通知只說去看主視窗
LEASE_REVOKE_PENDING_NOTICE: Final = "租約檔刪不掉，收回還沒做完。打開小幫手看說明。"


def lease_revoke_pending_text(path: str, *, unreadable: bool) -> str:
    """收回還沒存進檔案：說實話（讀不到，或存不進去），請人在結束小幫手前手動刪。"""
    text = _LEASE_REVOKE_PENDING if unreadable else _LEASE_END_NOT_SAVED
    return text.format(path=path)


def lease_close_warning(path: str) -> str:
    """結束小幫手的確認框裡，租約檔有問題時多加的一段。"""
    return _LEASE_CLOSE_WARNING.format(path=path)


def lease_event_text(kind: str) -> str | None:
    """要通知人的租約事件；人自己按的收回不通知（主視窗另外顯示）。"""
    return _LEASE_EVENTS.get(kind)


def key_like_names(variables: list[str]) -> list[str]:
    """看起來像金鑰或密碼的環境變數名稱。"""
    return [name for name in variables if _KEY_LIKE.search(name) is not None]


def _key_like_text(variables: list[str] | None) -> str:
    if variables is None:
        return LEASE_NO_NAMES
    found = key_like_names(variables)
    if not found:
        return ""
    return _LEASE_CONFIRM_VARIABLES.format(
        names=_first_few([shortened(name, _LEASE_CONFIRM_NAME_CHARS) for name in found])
    )


def _first_few(lines: list[str]) -> str:
    shown = [f"・{line}" for line in lines[:_LEASE_CONFIRM_LINES]]
    if len(lines) > _LEASE_CONFIRM_LINES:
        shown.append(f"・另外還有 {len(lines) - _LEASE_CONFIRM_LINES} 個")
    return "\n".join(shown)


def lease_confirm_text(
    folders: list[tuple[str, bool, bool]], variables: list[str] | None, *, replacing: bool
) -> str:
    """開租約的確認框：固定的字，加上可以跑程式的資料夾、像金鑰的環境變數（太長的截短）。

    ``folders`` 是（路徑、現在能不能用、能不能上網）；``variables`` 是全部的名稱，讀不到是 None。
    """
    lines = [
        shortened(path)
        + ("" if network else LEASE_FOLDER_OFFLINE)
        + ("" if usable else LEASE_FOLDER_PAUSED)
        for path, usable, network in folders
    ]
    text = _LEASE_CONFIRM.format(
        folders=_first_few(lines) or "（目前沒有）", variables=_key_like_text(variables)
    )
    return text + _LEASE_CONFIRM_REPLACES if replacing else text


def shortened(path: str, limit: int = _LEASE_CONFIRM_PATH_CHARS) -> str:
    """路徑太長時留頭尾：確認框的按鈕不能被推出畫面。"""
    safe = display_safe(path)
    if len(safe) <= limit:
        return safe
    half = limit // 2
    return f"{safe[:half]}…{safe[-half:]}"


def _time_left(seconds: int) -> str:
    """還剩多久，往上取：「N 天 N 小時」，不到 1 天「N 小時 N 分」，不到 1 小時「N 分」。"""
    minutes = max(1, -(-seconds // _MINUTE))
    if minutes * _MINUTE >= _DAY:
        hours = -(-minutes * _MINUTE // _HOUR)
        parts = ((hours // 24, "天"), (hours % 24, "小時"))
    else:
        parts = ((minutes // 60, "小時"), (minutes % 60, "分"))
    return " ".join(f"{amount} {unit}" for amount, unit in parts if amount)


def programs_text(unclean: list[tuple[str, tuple[str, ...]]]) -> str:
    """靈魂的程式停不掉的在哪裡。沒有要說的是空的。"""
    lines = []
    for path, programs in unclean:
        # 名稱是籠子裡的程式自己取的：截短、框起來，才不會看起來像小幫手說的話
        names = "".join(f"「{shortened(name, _PROGRAM_NAME_CHARS)}」" for name in programs)
        lines.append(_NOT_STOPPED.format(path=shortened(path), names=names))
    return "\n".join(lines)


def lease_status_text(status: LeaseStatus | None, *, broken: bool = False) -> str:
    """主視窗的租約列。只用剩下的時間，不換算成當地時鐘（小幫手載入不到時間的 SSOT）。

    ``broken`` 是租約檔有問題，這時開不了，不說在哪裡開。
    """
    if status is None:
        return _LEASE_NONE if broken else _LEASE_NONE + LEASE_HOW
    text = _LEASE_OPEN.format(left=_time_left(status.remaining))
    if not status.paused:
        return text
    return text + _LEASE_PAUSED.format(reason="；".join(map(refusal_text, status.paused)))

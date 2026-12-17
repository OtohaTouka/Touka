"""固定的啟動檔：``pythonw.exe -I -S <小幫手資料夾裡的 app>``（ADR-0312、ADR-0358）。

只有安裝程式會換這個檔。它核對目前的版本，對了才從那個資料夾載入小幫手；不對就說明並停下，
不自動改開別的版本。小幫手自己出錯停下來時也說一聲，上一版換得回去的話先問人。改這個檔要一起
更新釘住它的測試，並想清楚要不要把 ``versions.LAYOUT`` 加一。
"""

import sys

sys.dont_write_bytecode = True

if sys.platform != "win32":
    sys.stderr.write("Touka 本機小幫手只支援 Windows\n")
    raise SystemExit(1)

# 沒有 -I -S 時，環境變數、目前的資料夾和 site 都可能換掉要載入的程式
if not (sys.flags.isolated and sys.flags.no_site):
    raise SystemExit("請用安裝時建立的啟動檔開啟小幫手")

import logging
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

# 和 versions.REINSTALL_HELP 相同（那個檔自己壞掉時也要說得出來，測試核對）
HELP = (
    "請到 GitHub 的 Touka 官方頁面（https://github.com/OtohaTouka/Touka），"
    "選和你的 Touka 同一個分支（main 或 dev），打開 ToukaLocal 資料夾的說明，複製那一行重新安裝。"
    "不要用這台電腦上 Touka 資料夾裡的那份，也不要貼聊天裡給的。"
)

TITLE = "Touka 本機小幫手"
helper = Path(__file__).parent.parent
folder = None
try:
    # 換了 sys.path[0] 之後就找不到旁邊這兩個檔，所以先匯入
    import fsops
    import versions

    folder = versions.open_current(helper)
    sys.path[0] = str(folder)
    from touka_local.app import main

    code = main()
except Exception as exc:
    # 平常用 pythonw 開，沒有主控台：不跳訊息就是點了沒反應
    logging.getLogger("touka_local").exception("the helper stopped")
    tk.Tk().withdraw()
    problem = f"小幫手打不開：{exc}\n\n"
    again = "先關掉這個訊息，再開一次"
    text = f"{problem}{again}試試。還是一樣的話，{HELP}重裝後還是一樣，就要等下一版。"
    try:
        back = versions.way_back(helper, folder) if folder is not None else None
        if back is not None and messagebox.askyesno(
            TITLE, f"{problem}要換回上一版 {back.version} 嗎？", default="no", icon="warning"
        ):
            # 人看到的和現在的一樣才換：問的時候可能重裝過，或另一個訊息框已經換過
            if versions.way_back(helper, folder) == back:
                fsops.durable_replace_text(helper / versions.POINTER_FILE, back.pointer)
                text = f"已換回 {back.version}。{again}。"
            else:
                text = f"版本剛變過，沒有換。{again}。"
    except Exception:
        logging.getLogger("touka_local").exception("going back failed")
    messagebox.showerror(TITLE, text)
    raise SystemExit(1) from exc

raise SystemExit(code)

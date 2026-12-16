"""固定的啟動檔：``pythonw.exe -I -S <小幫手資料夾裡的 app>``（ADR-0312、ADR-0358）。

只有安裝程式會換這個檔。它核對目前的版本，對了才從那個資料夾載入小幫手；不對就說明並停下，
不自動改開別的版本。小幫手自己出錯停下來時也說一聲。改這個檔要一起更新釘住它的測試，並想清楚
要不要把 ``versions.LAYOUT`` 加一。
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

try:
    from versions import open_current

    folder = open_current(Path(__file__).parent.parent)
    sys.path[0] = str(folder)
    from touka_local.app import main

    code = main()
except Exception as exc:
    # 平常用 pythonw 開，沒有主控台：不跳訊息就是點了沒反應
    logging.getLogger("touka_local").exception("the helper stopped")
    tk.Tk().withdraw()
    text = f"小幫手打不開：{exc}\n\n先關掉這個訊息，再開一次試試。還是一樣的話，{HELP}"
    messagebox.showerror("Touka 本機小幫手", text)
    raise SystemExit(1) from exc

raise SystemExit(code)

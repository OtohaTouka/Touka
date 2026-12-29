# 隔離裡的指令搬得動資料夾了

靈魂在隔離裡跑的指令，本來就可以在自己的資料夾和專案裡搬檔案、搬資料夾，但在很多 Linux 核心上一律失敗，顯示「Invalid cross-device link」。靠搬資料夾來安裝的程式會停在那裡，例如用 `uv` 裝 Python。這是 Linux 核心的一個錯，Touka 現在繞得過去。

能搬到哪裡沒有變：只在原本就可以寫的地方。

參考：[ADR-0272](../../architecture/adr/0272-iso-c2-agent-command-isolation-and-executor.md)

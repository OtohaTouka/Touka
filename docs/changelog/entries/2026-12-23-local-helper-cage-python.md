# 籠子裡的 Python 載入 ctypes 不再當掉（小幫手，還沒發布）

真機實測抓到的：靈魂在你電腦上跑的 Python 程式，只要用到 Windows 功能（`ctypes`），或第一次查檔案真正的位置，就可能當掉。原因是小幫手放給籠子的 Python 小補丁，和 Python 3.14.10 的 `ctypes` 互相等對方。現在補丁一開始就先把 `ctypes` 載入完。小幫手 0.17.0 還沒發布，你裝的版本不受影響。

參考：[ADR-0353](../../architecture/adr/0353-local-helper-runs-programs.md)（PR 6b「後果」）

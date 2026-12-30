# 更新 Docker 之後，一支腳本檢查 Touka 正不正常

- 維護者更新自己的 Docker 後，不用再一件一件手動看。`scripts/after_update_check.py` 先做不花錢的檢查：容器、執行中的程式是不是那一版、健康檢查、網頁、心跳、紀錄檔、小幫手。
- 都對了，才用測試帳號在自己的瀏覽器裡說一句話、重新整理、傳一張照片。只有這兩則、同一版只送一次、合計最多 US$0.3。

參考：[ADR-0344](../../architecture/adr/0344-browser-probe-toukatester-exception.md)

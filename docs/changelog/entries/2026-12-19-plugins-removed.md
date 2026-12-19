# 拿掉舊的外掛功能

- **外掛拿掉了**：以前把 `.py` 檔放進 `src/plugins/` 就會在啟動時載入，這個做法已經沒有人用，而且那些程式會直接用 Touka 的權限執行。要加工具，請改用 MCP 或技能。
- **舊設定不用改**：`.env` 裡的 `PLUGIN_DIR` 會被忽略，不影響啟動。
- **順手清掉 9 個沒有人用的函式**。

要更新 Docker 才會生效。

參考：[ADR-0362](../../architecture/adr/0362-plugins-removed.md)

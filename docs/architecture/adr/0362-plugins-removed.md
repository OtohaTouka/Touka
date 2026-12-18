# ADR-0362：拿掉外掛

- 狀態：✅ 已實作
- 日期：2026-12-19
- 決策者：維護者（2026-12-18 同意拿掉外掛，並同意改禁令 7 那一句；總覽板第 253 項）
- 相關：修訂 [ADR-0269](0269-advertised-tool-list-enforcement.md)（行為改變第 5 點）、[ADR-0281](0281-tool-list-follow-ups.md)（外掛不列）、[ADR-0298](0298-rule-text-matches-checks.md)（決定 6 的禁令 7 那一句）；棘輪見 [ADR-0278](0278-lint-ratchets-in-ci.md)
- 影響範圍：刪 `ToukaProxy/plugin_manager.py`、`ToukaProxy/src/tools/plugin_loader.py`；`services/tool_executor.py`、`services/guard_service.py`、`handlers/react_core.py`、`main.py`、`routers/debug.py`、`routers/observability.py`、`config.py`；ToukaChat 的 `soul_tools.ts`、`ModelStudio.tsx`；`AGENTS.md` 禁令 7；測試裡 `ToolExecutor` 的呼叫

## 背景

外掛是很早以前的擴充方法：把 `.py` 放進 `src/plugins/`，啟動時載入成工具。後來有了 MCP 與技能，外掛就沒有人用了，也從來不列給模型（ADR-0269、ADR-0281），只有除錯面板叫得到。

留著有代價：啟動時會執行那個資料夾裡的任何 Python 程式，用的是 Touka 自己的權限，不經過隔離，也沒有自己的角色權限。執行器、設定頁和 101 處測試呼叫都帶著一個永遠是空的參數。

## 決定

1. **整組拿掉**：載入程式、命令列工具、執行器與除錯端點的外掛分支、`/v1/tools` 與 `/v1/tools_stats` 的外掛欄位、`PLUGIN_DIR` 設定、畫面的外掛分類與說明。
2. **沒有替代的入口**。要加工具時：改內建工具、接 MCP，或裝技能。
3. **舊設定不會讓 Touka 起不來**：`.env` 還留著 `PLUGIN_DIR` 那一行會被忽略；`src/plugins/` 還有檔案也只是沒有人讀。靈魂的工具清單如果存了外掛的名字，和其他已經不存在的名字一樣，存檔時保留、標「目前不在清單」。
4. **一起刪 9 個沒有人用的函式**：沒有呼叫處，測試也從來沒有跑到。看起來沒人用、但其實是介面的一部分，或同一組裡判斷不了的，留著。

## 沒選的做法

- **留著但關掉**：程式與測試的負擔都還在，也還要有人記得為什麼關著。
- **改成走隔離**：等於重做一個技能系統。

## 已知限制

- 自己寫過外掛的人，更新後那些工具就不見了，也不會有提示。維護者的安裝沒有放外掛；公開 repo 的其他使用者看更新日誌。
- 自訂模型頁的工具清單一直讀錯欄位，一個工具都列不出來（ADR-0281 已知限制），這次只拿掉外掛分類，沒有修。

## 驗證

- 測試裡空的外掛參數用腳本拿掉，改前改後的語法樹比對過，只少了那一項；真的用到外掛、或測已刪的檔與函式的，逐一手改。
- 消失的測試 10 個，都是測外掛或已刪的檔：`test_advertised_tool_list_security.py` 2 個、`test_approval_card_fields_security.py` 1 個、`test_hook_tool_events_security.py` 1 個、`test_lint_ssot.py` 2 個、`test_native_tool_execution_grants.py` 2 個、`test_tool_execution_classification.py` 2 個；其中 5 個改寫成現在的樣子。
- `ToukaChat/e2e-real/tools-page.spec.ts`：真前端接真後端，工具頁照常列出內建與記憶工具。
- `test_tool_executor_takes_no_plugin_registry`：多傳一個註冊表會直接出錯，不會默默錯位。

## 回復

還原程式即可，沒有改任何資料；本 ADR 改標「⛔ 已撤回」，不刪檔。

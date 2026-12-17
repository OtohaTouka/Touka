# ADR-0359：子代理的完整結果與步驟看得見

- 狀態：🚧 進行中（PR 1：靈魂拿得到完整結果，2026-12-17 已實作；PR 2：記下子代理的步驟、PR 3：卡片顯示步驟與完整結果，計畫中）
- 日期：2026-12-17
- 決策者：維護者（2026-12-08，總覽板第 187 項「全部照建議」；2026-12-17「好，現在做」）
- 相關：[ADR-0324](0324-subagent-results-out-of-agent-reach.md)（暫存的位置與清理）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（結果只留結尾）、[ADR-0342](0342-reply-text-and-tools-in-order.md)（子代理卡片）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（同步派工）、[ADR-0281](0281-tool-list-follow-ups.md)（靈魂的工具清單）、[ADR-0335](0335-dev-channel.md)（開發者通道回報 #3）
- 修訂：ADR-0318（結果超過 4000 字時，另外給讀全文的編號）、ADR-0324（多一個暫存資料夾，清理與檔名抽成共用）、ADR-0319（第 12 點：「最近結束」也列等它做完與群組裡另存了全文的）、ADR-0281（第 3 點：派工工具帶上讀取工具）、ADR-0135（決策 #1：不像回報的 JSON 不當成回報塊）
- 影響範圍：PR 1：`ToukaProxy/src/services/subagent_outputs.py`（新）、`services/temp_records.py`（新）、`services/subagent_results.py`、`tools/builtin/subagent_output.py`（新）、`tools/subagent_tools.py`、`services/subagent_registry.py`、`services/continuity_service.py`、`services/subagent_report.py`、`tools/mission_tools.py`、`tools/contracts.py`、`tools/builtin/schemas.py`、`tools/builtin/__init__.py`、`models/safety.py`、`utils/soul_tool_selection.py`、`config/auth_policies.json.example`、`main.py`、`services/agent_reset/primitives.py`、`services/gdpr_export_service.py`

## 背景

子代理交回的結果只留最後 4000 字（ADR-0318：結論寫在最後）。靈魂叫子代理寫程式碼、寫在回報裡交回時，前面的程式碼就不見了，也沒有別的地方拿（開發者通道回報 #3）。另外，畫面上的子代理卡片只寫還在不在跑，看不到它在做什麼（ADR-0342 已知限制）。

## 決定

### PR 1：靈魂拿得到完整結果

1. **結果欄不變，另存全文。** 子代理寫的文字（不含回報塊）超過 4000 字時，全文另存，結果多一欄 `full_output`：`output_id`、`total_chars`、一句怎麼讀的說明。沒超過時結果一字不差。等它做完、背景、群組三條派工路都經同一個 `_settle` 與 `_with_full_output`；逾時、模型錯誤、被切斷、被停的「已做到的部分」也一樣。`await_dispatch_result` 把結果改寫成文字時也寫出編號。
   - 群組的編號不放在各個結果裡，集中在前面的 `full_outputs`（沒有就是空清單）：派滿 8 個、都寫很長時，整份仍可能超過總上限，被切掉的是中間。
   - 下一輪還找得到：工具紀錄只留結果開頭 80 字，編號不在裡面。`<continuity>` 的「最近結束」多列等它做完與群組裡另存了全文的（編號、結果種類；2 小時內、每段對話最新 8 個，不擠掉背景的 5 個）；背景的照舊用憑證重讀結果。
   - 子代理最後一段 JSON 沒有有效的 `status`，也沒有 `claims`、`artifact_refs` 時（例如交回一份 `package.json`），不當成回報塊拿掉。
   - 沒有把結果欄放大：群組一次 8 個時，整份結果會被給模型的總上限（4 萬字，ADR-0323）從中間切掉，而且那一輪之後每次呼叫模型都要帶著它。
2. **唯讀工具 `read_subagent_output(output_id, offset=0)`。** 一次最多 2 萬字；跳脫之後仍超過 3 萬字就再對半縮短，所以一次的回覆一定小於總上限，不會又被切掉。回 `next_offset`，讀完是 null。三種模式都不問人：內建分類是 `read_only`，舊的設定檔沒列也照這個。靈魂的清單勾了派工工具就一起帶上（`TOOL_COMPANIONS`）；子代理不給。
3. **只有派它的靈魂讀得到。** 檔名是「靈魂編號（casefold）＋編號」的雜湊，用呼叫者自己的身分算；別的靈魂拿同一個編號，收到的說法和「不存在」一樣。編號是 16 位元組的隨機字串。
4. **放在哪、留多久。** 一般對話在 `data/temp/subagent_outputs`，保留 7 天（維護者第 2 題選甲），啟動時、每次存與讀時清掉過期的；理由同 ADR-0324，代理人碰不到。無痕對話只放記憶體（2 小時、最多 50 筆），從不寫硬碟。最多存 20 萬字，再長就頭尾各留一半，中間寫明省略了幾個字。檔名與清理的做法抽成 `services/temp_records.py`，和耐久結果共用。
5. **存不了不影響交付。** 寫檔失敗只記一行，結果照舊只有結尾。子代理已經做完、正在存全文時 Touka 停止，背景派工交回的是做完的結果，不是「已取消」。
6. **全文不遮金鑰。** 這是子代理交給派它的靈魂的答案，結果欄本來就沒遮；遮了會改壞程式碼範例。

### PR 2、PR 3（計畫中）

記下子代理每一步叫了什麼工具、結果如何（遮過金鑰），聊天裡的子代理卡片看得到；只給看得到那個靈魂的人。

## 後果

- 每個會派子代理的靈魂，工具清單多一個工具的說明。
- 有另存全文的子代理之後的 2 小時，同一段對話每一輪的 `<continuity>` 多一段編號（每個約 100 字，最多 8 個）；讀過了也還在。
- 重置靈魂與匯出個人資料都不含這個資料夾，兩份清單寫明最多 7 天自動清（同 ADR-0324）。

### 已知限制

- 刪掉對話或靈魂之後，全文最多再留 7 天。
- 全文留 7 天，但編號只在 `<continuity>` 留 2 小時，Touka 重啟也會不見；之後靈魂要讀，得自己記下編號。無痕對話下一輪就不列。
- 靈魂讀過的段落是那一步的工具結果，和讀檔一樣原文留在對話裡，不跟著 7 天清掉。
- 無痕全文 2 小時後讀不到，記憶體要到下一次存或讀才清。
- 隔離層級是 none 時，經人核准的未隔離指令寫得到這個資料夾；不受專案限制的身分把專案登記在涵蓋 data 的位置時也是（同 ADR-0324）。
- 無痕的全文在 Touka 重啟後就沒有了，靈魂會收到「不存在」的說明。

*Last Updated: 2026-12-17*

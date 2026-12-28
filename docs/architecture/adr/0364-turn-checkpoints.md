# ADR-0364：回合存檔點（重開時做到一半的一輪留得下來）

- 狀態：✅ 已實作（第二批 A1）
- Amended by [ADR-0372](0372-turn-limits-and-spend-cap.md)：系統結束也走失敗收尾，終態是 saved、插話保留、可以「繼續」；版本對不上而基底還在時再存一次。下面「B1b 會改」的已知限制已解除。
- Amended by [ADR-0386](0386-heartbeat-waits-its-turn.md)：決定 9 的心跳標記多一欄 `done`（做到第幾個脈衝），重新觸發跑剩下的。
- 修訂（2026-12-22，[ADR-0367](0367-continue-interrupted-turn.md)，第二批 A2）：被打斷那則的專屬畫面與「繼續」、`interrupted_runs` 的 `kind: "turn"` 前端不再濾掉、`/stats` 可見性那條已知限制解除、「Touka 中途重開」的實際驗證。
- 日期：2026-12-22
- 決策者：維護者（總覽板第 290 項核准第二批計畫，A1 照附錄「回合存檔點」與修正總表第 4 點）
- 修訂：[ADR-0231](0231-session-persistence-outcomes-and-revisions.md) 決定 2、6、7（生成失敗改由後端存）；[ADR-0078](0078-resilience-and-failure-observability.md) P5c（心跳標記改成每次一個鍵、`interrupted_runs` 有兩種）；[ADR-0081](0081-resumable-stream-cursor-buffer.md) 已知限制（重啟不再整輪丟掉）
- 相關：[ADR-0249](0249-model-layer-stage-4a-4b.md)（插話存在助理節點）、[ADR-0302](0302-chat-trim-waits-for-closing-save.md)（收尾存檔與剪裁）、[ADR-0214](0214-standalone-smoke-data-and-metered-api-boundaries.md)（測試只在沙盒）；禁令 24、27、28、57
- 影響範圍：ToukaProxy 新 `utils/turn_checkpoints_db.py`、`utils/interrupted_turn.py`、`services/turn_checkpoints.py`；`utils/async_db.py`（建表、`admit_ui_stream` 建列、`SessionService` 的存取與合併、還原失效）、`utils/sent_messages_db.py`（`KNOWN_TRIGGERS`）、`services/dispatcher.py`（`_pump_ui_stream` 拆成 `_finish_completed_turn`、`_failed_persistence`）、`services/stream_buffer_service.py`（`StreamEntry.terminated`）、`utils/tool_step_collector.py`（`version`）、`services/autonomy.py`、`routers/heartbeat.py`、`routers/stats.py`、`services/continuity_service.py`、`utils/tool_records.py`、`main.py`、`models/session_persistence.py`（說明）。ToukaChat `lib/providers/SessionListProvider.tsx`、`lib/chat/toolRecords.ts`、`lib/tree_history.ts`、`hooks/useSystemMonitoring.ts`。

## 背景

網頁對話的一輪只在兩個時候寫進存檔：正常結束時後端存文字版、畫面再補存富版；模型失敗時靠開著的畫面存失敗那則。所以：

- Touka 重開（包括更新 Docker）時，`main.py` 的優雅關機會取消正在跑的那一輪，取消時什麼都不存（`dispatcher.py` 的 `except CancelledError`），已經寫出的文字和做完的工具步驟全部不見。
- 分頁關著時模型失敗，畫面不在，失敗那則也沒人存。
- 第二批的 B1 要把一輪拉長（拆 1 小時牆），不先補這個只會丟掉更多。

另外 `heartbeat_in_flight` 一個靈魂只有一格：同一個靈魂兩次心跳並行時，先結束的那次會把另一次的標記一起清掉，重開時就看不到那次沒跑完。

## 決定

### 1. 存檔點表

新表 `turn_checkpoints`，只在 `ui_sessions.db`，讀寫在 `utils/turn_checkpoints_db.py`（SQL 全部是字面量，禁令 24），對外一律經 `SessionService`：

| 欄位 | 說明 |
|---|---|
| `session_id`、`assistant_node_id` | 主鍵。開始一輪時串流編號還沒產生；取代、重新產生時同一段對話會短暫有兩列 |
| `token` | 開始那一輪時產生（`secrets.token_hex(16)`）。之後的標記開始、寫進度、刪除都要比 token |
| `user_parent_id`、`requester_id` | 這一輪接在哪則 user 底下、誰送的 |
| `owner_user_id`、`agent_id`、`scope_version` | 開始時（換綁之後）的擁有者、綁的靈魂、範圍版本；合併時要一樣 |
| `model_name`、`began`、`started_at`、`updated_at` | 名字、有沒有開始生成、時間（epoch 毫秒） |
| `content`、`node_fields` | 到目前的文字、節點欄位（JSON） |

`token` 的理由：前端重用同一個助理節點重送時（例如上次 503 後重試），新的一輪用 `INSERT OR REPLACE` 蓋掉舊列；被取代的舊 producer 晚到的刪除或寫入比不到 token，動不到新的那一輪。

### 2. 範圍

只做網頁的持久對話（`admit_ui_stream` 那條路）。無痕、VS Code 的舊路徑、SNS、心跳不寫。

### 3. 什麼時候寫

- 一輪開始時，在 `admit_ui_stream` 的同一個交易裡建一列（包在 `SAVEPOINT`；寫不進去就退回、這一輪照常開始）。還原還沒收尾（標記檔在）時不建。
- 基底與 scope 驗過、開始生成時標 `began`。沒開始的列（例如 admit 之後被 403、按了停止）執行期間留著，重開時直接丟。
- 工具邊界（`ToolStepCollector.version` 變了：文字與工具串流輸出以外的事件都算）或距離上次 30 秒以上，寫一次。內容是 `steps.node_fields(...)`，和正式存檔同一份，遮蔽與上限一樣；另帶這一代已送達的插話。寫入失敗只記 log。
- **不寫進對話樹**：版本不變，不打壞 CAS 存檔，也不算剪裁點（禁令 28、57）。

### 4. 什麼時候刪（修正總表第 4 點）

| 情況 | 怎麼刪 |
|---|---|
| 正常存檔成功 | `conditional_save_session(after_write=...)`，同一個交易 |
| 完成但沒存成（沒文字、版本對不上、不明） | 另外刪。不刪的話重開時會把正常結束的一輪誤當成被打斷 |
| 生成失敗 | 後端存失敗那則，同一個交易刪；存不進去才另外刪 |
| 按停止、被取代、對話被刪後晚到的 producer | 另外刪（比 token） |
| 刪除對話 | 觸發器 `turn_checkpoints_follow_session`，和 `DELETE FROM user_sessions` 同一句完成（涵蓋 `conditional_delete_session`、`delete_session` 與將來新加的） |
| 重置靈魂 | 重置清理的 `StorePurger("sessions", purge_sessions, ...)` 那一步：`purge_agent_sessions` 的 DELETE 觸發觸發器。`release_agent_sessions` 刪心跳、SNS 頻道時一樣；它解除綁定的對話由合併時的靈魂檢查丟掉 |
| 還原失效 | `invalidate_restored_sessions` 整張表與觸發器換成自己建的（備份帶回來的半截內容一律不信）；觸發器登記在 `sent_messages_db.KNOWN_TRIGGERS` |
| 登出所有地方、停權、刪帳號 | **不刪**。改的是 `users.json`，不和資料庫同一筆交易；重開合併時照擁有權處理（只寫回原本那段對話） |

分辨「按停止」與「關機」：`StreamBufferService._terminate`（停止、取代、刪除、清掃）先在 `StreamEntry.terminated` 記下狀態才取消 producer；關機時沒有。producer 自己收尾會把狀態改成 cancelled，所以只看 `terminated`。

### 5. 一輪被取消時

- 停止、取代、刪除（`terminated` 是 cancelled）：在背景刪列。
- 系統結束（孤兒清掃、片段上限，`terminated` 是 error）：在背景存失敗那則（終態已經以 unknown 送出）。〔[ADR-0372](0372-turn-limits-and-spend-cap.md)：改成存好才送終態。〕
- 關機或其他外部取消（沒有 `terminated`）：最多等 2 秒寫最後一次，**列留著**。

### 6. 生成失敗改由後端存（修訂 ADR-0231 決定 2、6）

基底與 scope 驗過、開始生成之後模型失敗，後端把失敗那則（文字、工具步驟、插話、`generationFailed`）用固定基底存成文字版，同一個交易刪列：

- 存成：終態 `saved`（`representation: text`），畫面照完成那條路在這個版本上補存富版（帶前端才有的失敗原因）。
- 版本對不上：刪列，回 `generation_failed`，畫面照舊用原版本存、照舊提示。
- 提交結果不明：刪列，回 `unknown`（不能說成「後端沒寫」）。
- 失敗那則一律不排剪裁、不登記收尾存檔。

### 7. 重開時合併

`main.py` 在 `recover_pending_restore()` 之後、開始服務之前呼叫 `merge_interrupted_turns()`（不丟例外）。新的先合併，逐列在對話鎖底下、一個 `BEGIN IMMEDIATE` 交易裡：

1. 沒開始的丟。
2. 對話不在、擁有者／靈魂／範圍版本和開始時不同（換綁、解除綁定、失效）的丟。不看請求者帳號還在不在。
3. 基底不成立（畫面已經存了、使用者往下說了、被取代、切到別的分支）的丟。
4. 舊家、交接已開始的丟。
5. 不另看「正在重置」：重置、刪除的登記只在記憶體，開始服務之前一定是空的（重開時重置本身也中斷了）。重置在 sessions 那一步已刪掉的對話，列由觸發器一起刪；還沒刪到的對話照常合併（見已知限制）。
6. 接成助理節點：沿用失敗標示 `generationFailed`，加 `interrupted`；重開時正在跑的步驟標 `resultUnknown`。已經核准、還沒看到開始的（`awaiting_approval`＋`approved`）可能已經開始跑，照跑到一半的處理（改成 `running`＋`resultUnknown`）；其餘等核准的步驟沒有執行，核准卡隨重開結束，標 `notRun`（畫面寫「沒有執行」，不是一張一直閃、按不了的核准卡；工具紀錄寫「沒有執行（Touka 重開時還在等核准）」，兩邊說法一致）。寫入前用 `TreeHistory` 驗過，驗不過或節點欄位讀不懂就丟列並記 warning，不寫出 strict 讀取讀不了的對話、也不每次啟動重試。
7. 寫入和刪列一起提交，啟動兩次也只合一次。對話列本身讀不了（strict 讀取的 `SessionPersistenceError`，以及 JSON、`TreeHistory` 驗證這類 `ValueError`）也丟列，記一句固定的 warning、不附例外（驗證錯誤的字串會帶對話內容片段）；只有其他讀寫錯誤（資料庫鎖住、磁碟這類暫時性的）列留著，下次啟動再試。

重開後版本號全換了（`_persistence_epoch`），舊版本本來就不能用，所以改成在交易裡核對內容。合併不寫活動事件、不剪裁、不排交接。合併後回合數照禁令 27 算（一個 user＋一個 assistant＝一回合）。

### 8. 看得到

- `/stats` 的 `interrupted_runs` 有兩種：`kind: "heartbeat"`（心跳，照舊照看得到的靈魂過濾）與 `kind: "turn"`（網頁那一輪，只給那一輪的請求者本人看，管理員也看不到別人的；只帶對話、靈魂、開始時間、結果不明的步數，不帶內容與請求者）。「上次未完成」只在記憶體，那段對話開了新的一輪就不再列。~~前端現在先濾掉 `turn`（不然現在的通知會給它心跳的「重新觸發」），A2 再顯示。~~ A2（[ADR-0367](0367-continue-interrupted-turn.md)）起前端照列，給「開啟對話」。
- `<continuity>`：那段對話的下一輪多一行「上一輪被 Touka 重開打斷：做完幾步、幾步結果不明（可能做了也可能沒做，重做前先確認）；背景指令、子代理、核准卡隨重開結束」。
- 工具紀錄：`resultUnknown` 的步驟寫「結果不明（這一輪停下時正在跑；可能做了，也可能沒做）」，`notRun` 的等核准步驟寫「沒有執行（這一輪停下時還在等核准）」（ADR-0367 把「Touka 重開時」改成通用說法）（核准卡已經有決定的照決定寫），前後端用黃金案例 `interrupted_running_step_result_unknown`、`interrupted_awaiting_step_not_run` 釘住一致。
- 畫面：`resultUnknown` 的步驟標「結果不明」（警告色、不轉圈），工具摘要多「N 個結果不明」；`notRun` 的步驟標「沒有執行」（不閃、沒有核准卡），算進「N 個沒有執行」；不然 A2 之前合併回來的那一則會有一個永遠在轉的步驟、或一張永遠在等卻按不了的核准卡。子代理卡片：`resultUnknown` 的派工不算「還在派出」（不會一直重讀子代理紀錄），`notRun` 的派工不畫卡片（沒有派出去）。

### 9. 心跳標記改鍵（修訂 ADR-0078 P5c）

`heartbeat_in_flight` 改成 `{run_key: info}`（`run_key` 是 `heartbeat_run_key`），只清自己那一鍵。舊形狀（整格就是一次）啟動掃描照樣認；再標記時先換成空的。掃描攤平成每次一筆、每筆帶 `kind: "heartbeat"`，`record_crashed_heartbeats` 與重新觸發照舊逐筆讀。

## 已知限制

- 重開兩次「上次未完成」就不見（只在記憶體）；節點上的 `interrupted` 標記還在。
- ~~系統結束時終態仍是 unknown，而且那一輪的插話會丟（串流結束時插話佇列已清空）；B1b 會改。~~ 已由 [ADR-0372](0372-turn-limits-and-spend-cap.md) 解除。
- uvicorn 收到 SIGTERM 後會等還開著的 SSE 連線結束，repo 沒設 `timeout_graceful_shutdown`；分頁開著時，lifespan 收尾可能在 Docker 10 秒強殺前跑不到。所以可靠的是工具邊界與每 30 秒的寫入，關機那次最後寫入只是盡量做：最多丟 30 秒的文字，工具步驟一定在。A1 不改部署設定。
- VS Code 舊路徑與 SNS 沒有存檔點。
- 分頁關著時後端存下的失敗那則沒有廠商的失敗原因（那是前端才有的）。
- admit 之後沒開始的列執行期間留著，到下次重開才清。
- 重置做到一半時當機，重開時那一輪仍可能被合併（重置的登記只在記憶體）。
- 按停止或被取代時在背景刪列；緊接著關機的話這個背景工作會被取消，列留著，重開時那一輪會被當成「被打斷」合併回來（標失敗）。
- 正常存檔改成和刪列同一個交易，所以 `turn_checkpoints` 表壞掉或不見時，每個完成的一輪都會回 `unknown`（以前不會）；計畫要求同一個交易，這是取捨。表由啟動時 `init_db_async` 重建。
- 等核准的步驟標「沒有執行」是照存檔點當時看到的事件：核准結果與工具開始經同一個行程內的佇列送出，關機時佇列裡還沒讀到的事件會丟；所以極少數情況下，剛核准的工具其實已經開始了（和最後 2 秒的文字一樣是盡量做）。已經看到核准的，照結果不明處理。
- ~~「上次未完成」在對話被刪、或請求者失去存取之後，仍會在 `/stats` 列出對話編號與靈魂（不帶內容），直到重開或那段對話開了新的一輪；A2 再處理。~~ 已由 [ADR-0367](0367-continue-interrupted-turn.md) 解除：對話已刪就從記憶體清掉，看不到或讀不到時不列。

## 測試

- `tests/unit/test_turn_checkpoints.py`：建列、寫入時機、遮蔽一致、關機留列、停止／取代／刪除與完成分支裡的停止刪列、完成但沒存成刪列、重用節點不被舊 producer 動到、生成失敗由後端存、系統結束、合併（標記、等核准的標沒有執行、已核准沒開始的算結果不明、插話、步數、冪等、新的先、沒開始的丟、讀不懂的丟、對話列讀不了也丟且 log 不帶內容、暫時讀不到留列、回合數、不剪裁）、新的一輪清掉通知、寫入失敗不影響這一輪。
- `tests/unit/test_turn_checkpoints_security.py`：刪對話、重置、解除綁定、還原失效（觸發器集合）、還原沒收尾時不建不合、擁有權（管理員在別人對話裡）、範圍改變、舊家、登出所有地方／停權／刪帳號都不刪列、`/stats` 不帶內容與請求者。
- 既有測試照新合約改：`test_dispatcher_resumable.py`、`test_react_core_ssot.py`、`test_interjection_persistence.py`、`test_session_scope_dispatch_security.py`、`test_interrupted_runs.py`；`test_interrupted_runs_stats.py`、`test_continuity_block.py`、`test_tool_step_collector.py`、黃金案例與 Vitest（`SessionListProvider.syncSession`、`useSystemMonitoring`、`ToolStepTracker`、`ToolGroupRow`、`SubagentCard`）。
- 實際驗證：`ToukaChat/e2e-real/interrupted-turn.spec.ts` 直接存一段合併後的對話，打開後看得到「結果不明」與「沒有執行」、整組不轉圈不閃、沒有核准卡（中途重開後端的那一例在 A2）。

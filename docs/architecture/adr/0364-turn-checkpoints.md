# ADR-0364：回合存檔點（重開時做到一半的一輪留得下來）

- 狀態：✅ 已實作（第二批 A1）
- Amended by [ADR-0372](0372-turn-limits-and-spend-cap.md)：系統結束也走失敗收尾，終態是 saved、插話保留、可以「繼續」；版本對不上而基底還在時再存一次。下面「B1b 會改」的已知限制已解除。
- Amended by [ADR-0393](0393-heartbeat-waits-its-turn.md)：決定 9 的心跳標記多一欄 `done`（做到第幾個脈衝），重新觸發跑剩下的；心跳的脈衝因為你說話而停下、或當下存不進去時，不等 60 秒：對話一空下來就接回，排在剩下的脈衝前面（沒接成照舊等 60 秒）。
- 修訂（2026-12-22，[ADR-0367](0367-continue-interrupted-turn.md)，第二批 A2）：被打斷那則的專屬畫面與「繼續」、`interrupted_runs` 的 `kind: "turn"` 前端不再濾掉、`/stats` 可見性那條已知限制解除、「Touka 中途重開」的實際驗證。
- 修訂（2026-12-28，「不要忘記任何事」）：心跳也有存檔點；按停止、做完或失敗但沒存成的，內容定稿留著，沒有人存就由後端晚點接回；沒送達的插話留在那一則。下面 2、3、4、5、6、7 節與已知限制照改，新的一節在文末「修訂（2026-12-28）：沒走完的也留下」。一起修訂 [ADR-0231](0231-session-persistence-outcomes-and-revisions.md)、[ADR-0249](0249-model-layer-stage-4a-4b.md)、[ADR-0318](0318-stop-timeout-failure-made-clear.md)、[ADR-0341](0341-git-visible-and-usable.md)、[ADR-0372](0372-turn-limits-and-spend-cap.md)、[ADR-0382](0382-full-record-of-every-reply.md)（已回指）。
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

網頁的持久對話（`admit_ui_stream` 那條路），2026-12-28 起也有心跳（每個脈衝一列，`pulse_checkpoint`）。無痕、VS Code 的舊路徑、SNS 不寫。

### 3. 什麼時候寫

- 一輪開始時，在 `admit_ui_stream` 的同一個交易裡建一列（包在 `SAVEPOINT`；寫不進去就退回、這一輪照常開始）。還原還沒收尾（標記檔在）時不建。
- 基底與 scope 驗過、開始生成時標 `began`。沒開始的列（例如 admit 之後被 403、按了停止）執行期間留著，重開時直接丟。
- 工具邊界（`ToolStepCollector.version` 變了：文字與工具串流輸出以外的事件都算）或距離上次 30 秒以上，寫一次。內容是 `steps.node_fields(...)`，和正式存檔同一份，遮蔽與上限一樣；另帶這一代的插話（2026-12-28 起，還沒送達的也帶，標 `undelivered`）。寫入失敗只記 log。
- **不寫進對話樹**：版本不變，不打壞 CAS 存檔，也不算剪裁點（禁令 28、57）。

### 4. 什麼時候刪（修正總表第 4 點）

| 情況 | 怎麼刪 |
|---|---|
| 那一則存進對話 | 寫對話的同一個交易（`follow_save`，2026-12-28）：那一則已經在對話裡就刪，不論是後端、網頁還是別的分頁存的 |
| 完成但沒有東西可存（沒文字也沒用工具） | 另外刪 |
| 完成或生成失敗，但沒存成（版本對不上、不明） | 不刪：內容定稿，晚點接回（文末）。其實已經存進去的，列在那個交易裡就刪了 |
| 按停止、被取代 | 不刪：內容定稿；網頁存了就一起刪，沒存就晚點接回 |
| 對話被刪後晚到的 producer | 列已經被觸發器刪掉；之後的寫入只改不增，寫不回來 |
| 刪除對話 | 觸發器 `turn_checkpoints_follow_session`，和 `DELETE FROM user_sessions` 同一句完成（涵蓋 `conditional_delete_session`、`delete_session` 與將來新加的） |
| 重置靈魂 | 重置清理的 `StorePurger("sessions", purge_sessions, ...)` 那一步：`purge_agent_sessions` 的 DELETE 觸發觸發器。`release_agent_sessions` 刪心跳、SNS 頻道時一樣；它解除綁定的對話由合併時的靈魂檢查丟掉 |
| 還原失效 | `invalidate_restored_sessions` 整張表與觸發器換成自己建的（備份帶回來的半截內容一律不信）；觸發器登記在 `sent_messages_db.KNOWN_TRIGGERS` |
| 登出所有地方、停權、刪帳號 | **不刪**。改的是 `users.json`，不和資料庫同一筆交易；重開合併時照擁有權處理（只寫回原本那段對話） |

分辨「按停止」與「關機」：`StreamBufferService._terminate`（停止、取代、刪除、清掃）先在 `StreamEntry.terminated` 記下狀態才取消 producer；關機時沒有。producer 自己收尾會把狀態改成 cancelled，所以只看 `terminated`。

### 5. 一輪被取消時

- 停止、取代（`terminated` 是 cancelled）：在背景把內容定稿（標 `generationStopped`，步驟的標法和重開相同），等網頁存；它沒存成就晚點接回（文末）。刪除時列已經不在，什麼都不會發生。
- 系統結束（孤兒清掃、片段上限，`terminated` 是 error）：在背景存失敗那則（終態已經以 unknown 送出）。〔[ADR-0372](0372-turn-limits-and-spend-cap.md)：改成存好才送終態。〕
- 關機或其他外部取消（沒有 `terminated`）：最多等 2 秒寫最後一次，**列留著**。

### 6. 生成失敗改由後端存（修訂 ADR-0231 決定 2、6）

基底與 scope 驗過、開始生成之後模型失敗，後端把失敗那則（文字、工具步驟、插話、`generationFailed`）用固定基底存成文字版，同一個交易刪列：

- 存成：終態 `saved`（`representation: text`），畫面照完成那條路在這個版本上補存富版（帶前端才有的失敗原因）。
- 版本對不上：回 `generation_failed`，畫面照舊用原版本存、照舊提示；內容定稿留著，畫面也沒存成就晚點接回。
- 提交結果不明：回 `unknown`（不能說成「後端沒寫」）；同樣定稿留著，其實已經存進去的話列早就刪了。
- 失敗那則一律不排剪裁、不登記收尾存檔。

### 7. 重開時合併

`main.py` 在 `recover_pending_restore()` 之後、開始服務之前呼叫 `merge_interrupted_turns()`（不丟例外）。新的先合併，逐列在對話鎖底下、一個 `BEGIN IMMEDIATE` 交易裡：

1. 沒開始的丟。
2. 對話不在、擁有者／靈魂／範圍版本和開始時不同（換綁、解除綁定、失效）的丟。不看請求者帳號還在不在。
3. 那則問題不在了、或那一則已經在對話裡的丟。使用者往下說了、換了分支的，2026-12-28 起照文末「放在哪裡」接回，不再丟。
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
- 按停止或被取代時在背景定稿；緊接著關機、定稿還沒寫完的話，重開時那一輪會被當成「被打斷」合併回來（標失敗），內容是上一次寫進度時的。
- 存對話和刪列是同一個交易，所以 `turn_checkpoints` 表壞掉或不見時存不進去：以前只有完成的一輪回 `unknown`，2026-12-28 起存對話時都要看這張表，全部存不進去。計畫要求同一個交易，這是取捨。表不見時由啟動的 `init_db_async` 重建。
- 等核准的步驟標「沒有執行」是照存檔點當時看到的事件：核准結果與工具開始經同一個行程內的佇列送出，關機時佇列裡還沒讀到的事件會丟；所以極少數情況下，剛核准的工具其實已經開始了（和最後 2 秒的文字一樣是盡量做）。已經看到核准的，照結果不明處理。
- ~~「上次未完成」在對話被刪、或請求者失去存取之後，仍會在 `/stats` 列出對話編號與靈魂（不帶內容），直到重開或那段對話開了新的一輪；A2 再處理。~~ 已由 [ADR-0367](0367-continue-interrupted-turn.md) 解除：對話已刪就從記憶體清掉，看不到或讀不到時不列。

## 測試

- `tests/unit/test_turn_checkpoints.py`（停止、取代、完成但沒存成的，2026-12-28 起改成留著晚點接回，見文末）：建列、寫入時機、遮蔽一致、關機留列、停止／取代／刪除與完成分支裡的停止刪列、完成但沒存成刪列、重用節點不被舊 producer 動到、生成失敗由後端存、系統結束、合併（標記、等核准的標沒有執行、已核准沒開始的算結果不明、插話、步數、冪等、新的先、沒開始的丟、讀不懂的丟、對話列讀不了也丟且 log 不帶內容、暫時讀不到留列、回合數、不剪裁）、新的一輪清掉通知、寫入失敗不影響這一輪。
- `tests/unit/test_turn_checkpoints_security.py`：刪對話、重置、解除綁定、還原失效（觸發器集合）、還原沒收尾時不建不合、擁有權（管理員在別人對話裡）、範圍改變、舊家、登出所有地方／停權／刪帳號都不刪列、`/stats` 不帶內容與請求者。
- 既有測試照新合約改：`test_dispatcher_resumable.py`、`test_react_core_ssot.py`、`test_interjection_persistence.py`、`test_session_scope_dispatch_security.py`、`test_interrupted_runs.py`；`test_interrupted_runs_stats.py`、`test_continuity_block.py`、`test_tool_step_collector.py`、黃金案例與 Vitest（`SessionListProvider.syncSession`、`useSystemMonitoring`、`ToolStepTracker`、`ToolGroupRow`、`SubagentCard`）。
- 實際驗證：`ToukaChat/e2e-real/interrupted-turn.spec.ts` 直接存一段合併後的對話，打開後看得到「結果不明」與「沒有執行」、整組不轉圈不閃、沒有核准卡（中途重開後端的那一例在 A2）。

## 修訂（2026-12-28）：沒走完的也留下

維護者的目標是靈魂不要忘記任何事（2026-12-26 核准的計畫）。這張表原本只顧「網頁那一輪被重開打斷」，其他沒走完的照樣不見：心跳做到一半（步驟的全文在 `turn_records`，但對話裡沒有那一則可以掛）、按停止又關掉網頁、做完卻沒存成、排了隊來不及送達的話。做法都一樣：寫進同一張表，再用同一套合併接回去。不加表、欄位、端點、設定。

### 1. 心跳也有

每個脈衝開始時建一列（`SessionService.open_pulse_checkpoint`；沒有「開始生成」那一步，建好就算開始），之後和網頁同一套：工具邊界與至少每 30 秒寫一次，脈衝存進對話時一起刪。助理那一則的編號和完整紀錄（ADR-0382）用的是同一個，接回之後全文就有地方掛。建不成照跑。

- 重開或被砍掉：重開時接回，標「Touka 重開，這一輪做到一半」，可以按「繼續」。心跳跑在請求的背景工作裡，正常關機時 uvicorn 會一直等它，所以 Docker 多半是等到時限直接砍掉：靠的是平常寫的進度，不是關機那一次。
- 讀完串流時再寫最後一次，所以寫完到存進對話之間（比對專案、收完整紀錄）被重開，寫好的字也都在。
- 模型或串流中途出錯：做到一半的留著、標失敗，這本來就這樣（ADR-0322）。dispatcher 沒接到的例外也照這樣收，是多一層保險。
- 脈衝跑的時候有人在同一段對話說話，脈衝存不進去：內容定稿，晚點接回。
- 請求者記的是靈魂，「上次未完成」的網頁那種（`kind: "turn"`）只給人類本人看，所以不會多一筆；心跳自己那筆照舊。

### 2. 結束了但沒進對話：定稿，晚點接回

按停止時網頁通常會自己存（[ADR-0231](0231-session-persistence-outcomes-and-revisions.md) 決定 6）。它沒存成（關掉了、斷線、版本對不上），以及做完或失敗但沒存成的，都走這裡：

- **定稿**：把最後的內容寫進那一列，`node_fields` 多一個記號 `settled`。接回時拿掉記號、照寫，不標被打斷。
- **等 60 秒**（`LATE_SAVE_SECONDS`）：網頁等停止的答覆最多 15 秒，剩下的留給存檔上傳（平常只送有變的，接不上才送整棵，[ADR-0387](0387-save-only-what-changed.md)）。任何人存進去了，列就在那個交易裡刪掉，這裡什麼都不做，所以不會變成兩則，存過又刪掉的也不會回來。
- **先再定稿一次**：結束當下那次可能剛好寫不進去。沒有定稿的列（只有寫進度時的半截）不接。讀不到、資料庫忙、那段對話有一輪或心跳正在跑，就再等 60 秒。
- 等的時候 Touka 重開也一樣接回，不算「上次未完成」。
- 接回之後側欄多「有新內容」（那時網頁開著才有），自動想起也知道有新的一則。
- 一分鐘內又打開網頁：重播看得到停下來的那則，但按停止的那則網頁不會自己再存一次，會寫「尚無法確認對話是否已保存」。按「重新核對保存結果」再按「僅重試保存」就存好；不按的話，後端接回之後重新整理就看得到。

### 3. 放在哪裡

重開與晚點接回用同一套（`merge_turn_checkpoint`）：

| 對話現在的樣子 | 放哪裡 | 目前位置 |
|---|---|---|
| 那則問題還是最後一則 | 接在它下面 | 移到這一則 |
| 後面已經有人說話 | 插在問題和下一則之間 | 不動 |
| 已經有別的回覆（重新產生過） | 當成另一個版本 | 不動 |
| 目前在別的分支 | 接在那則問題下面 | 不動 |
| 問題不在了、擁有者或靈魂或範圍變了、舊家、開始換家 | 丟掉 | — |

時間寫那一輪**開始**的時間，不是接回的時間：隔天才重開，問「那天做了什麼」才找得到。

### 4. 沒送達的插話

寫進那一則的 `interjections`，狀態 `undelivered`，畫面寫「這句沒來得及送達」。不會自動送給靈魂：組歷史時照舊只取已送達的。它自己去讀那一則時看得到，標題寫明「他說了、但當時沒有送到你的話」，用裡面的字也找得到（[ADR-0277](0277-chat-conversation-search.md) 的 2026-12-28、12-29 修訂）。細節在 [ADR-0249](0249-model-layer-stage-4a-4b.md) 的同日修訂。

### 做不到的

- 接回之前（60 秒；那段對話還在忙就更久）那則問題被刪、切分、剪裁搬走，或換了靈魂、模型、主人、開始換家：停下來的那則不見。沒有綁的對話後來才綁上也算換了（網頁送出第一句時就會綁，走不到）。寧可丟：接到別人的對話裡更糟。
- 接回的那一刻，網頁剛好要補存下一輪的完整版：那次補存會因為版本不同被拒，跳出存檔不同的提示。後端存好的文字與步驟都在。
- 直接斷電：最後不到 30 秒的字不見，步驟都在。最後一次寫進度之後才送達的插話會標成沒送達。
- 存檔點建不起來（還原還沒收尾、資料庫忙）：這一輪重開就沒了，和以前一樣。
- 定稿寫不進去、下一次補寫之前 Touka 又重開：少最後不到 30 秒的字，做完或停止的那則會標成「Touka 重開，做到一半」。
- 會多不會少：停下來的那則還沒存成就刪掉，它可能再出現一次；重開打斷的心跳，「繼續」和「重新觸發」都按會多做一次。
- 插回中間的那則如果在家已經看過的位置之前，家的摘要不會提到它；搜尋與自動想起找得到。
- 沒有綁靈魂的對話，一般使用者看不到「有新內容」的提示；重新整理就看得到。
- 社群與編輯器擴充的舊串流沒有存檔點，重開或被取消的那一則和以前一樣不見。

### 退回

裝回舊版對話照開。表裡還有定稿的列時，舊版啟動時一樣接回，但會標成被重開打斷，節點多一個沒有作用的 `settled`；心跳的列照樣接得回去。舊畫面不顯示沒送達的插話，存檔時原樣留著。

### 測試

`tests/unit/test_heartbeat_checkpoints.py`、`tests/unit/test_turn_checkpoints.py`、`tests/unit/test_interjection_{queue,drain,persistence,sse_contract}.py`；實際驗證 `ToukaChat/e2e-real/unfinished-turns.spec.ts`（真的重開後端；用重開代替等一分鐘，走的是同一支接回）。

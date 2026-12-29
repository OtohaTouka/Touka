# ADR-0318：停止、逾時、失敗講清楚（可視性第二批）

- 狀態：✅ 已實作（PR 1：子代理的結果，2026-11-16；PR 2：子代理跟著停止、等結果的憑證，2026-11-17；PR 3：上一輪的標記，2026-11-17；PR 4：核准的說法，2026-11-17）。一頁計畫由維護者核准（2026-11-16）。
- 日期：2026-11-16
- 被修訂：2026-12-29 有人在場派的子代理最長 60 分鐘、排隊等名額、多幾種情形會停（決定 2、5），站內憑證從交回之後起算（決定 7）（by [ADR-0391](0391-subagents-work-longer.md)）；2026-12-17 結果超過 4000 字時另存全文，多一欄讀取編號（by [ADR-0359](0359-subagent-output-and-steps-visible.md)）；2026-12-16 按停止之後，還沒開始的動作一律不開始（決定 5、11 補充，見文末「修訂（2026-12-16）」）；2026-11-18 決定 6 多列背景派出、最近結束的子代理（by [ADR-0319](0319-tool-records-carried-into-next-turn.md) 第 12 點）；2026-11-18 出錯記號也用到心跳與 SNS（節點加 `generationFailed`，不再存失敗句），並新增 SNS「沒有送到」記號，排在停止／出錯之後（by [ADR-0322](0322-who-said-it-and-which-conversation.md) 決定 7、8）；2026-11-18 系統說明改成畫面上的小提示，子代理不再特別略過日誌行，心跳與 SNS 被停時節點標 `generationStopped`（by [ADR-0322](0322-who-said-it-and-which-conversation.md) 決定 9）；2026-11-19 決定 9 入口被擋多 `no_model`、`quota`、`budget`，模型、配額、花費改在寫初始提示之前檢查（by [ADR-0323](0323-group-heartbeat-home-tool-results.md) PR 2）；2026-11-19 決定 5 綁在這一輪的多了 `await_dispatch_result`，決定 7 背景子代理正常關機時一定交回已取消（by ADR-0323 PR 3）
- 2026-12-28 修訂決定 8：網頁沒存成時，由後端補存停止那則，標記相同（[ADR-0364](0364-turn-checkpoints.md) 同日修訂）
- 2026-12-24 修訂決定 8：被停止的那則在畫面上寫「這一則停在這裡」（不說是誰停的：被新的一輪取代、Touka 關機時後端一樣回 `cancelled`）；網頁停好了時，沒做完的步驟標成「結果不明」或「沒有執行」（[ADR-0231](0231-session-persistence-outcomes-and-revisions.md) 決定 6）
- 2026-12-22 由 [ADR-0368](0368-in-turn-tool-result-clearing.md) 修訂：Claude 子代理讀到 context window 上限時是模型失敗（`SubagentModelError("context_too_long")`），不再是寫到一半（`SubagentCutOffError`）
- 決策者：維護者
- 相關：[ADR-0134](0134-in-process-subagent-dispatch.md)（in-process 子代理）、[ADR-0135](0135-structured-report-finalize-and-board-bound-stop.md)（回報塊）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（第一批：派工情境、同步派工）、[ADR-0248](0248-model-layer-stage-3b.md)（主迴圈的失敗與重試）
- 修訂：[ADR-0051](0051-dispatch-callback-channel.md)（站內憑證逾時不作廢）、[ADR-0134](0134-in-process-subagent-dispatch.md)（決定 4 的子代理時限、後果邊界①②）、[ADR-0309](0309-subagent-project-and-read-only.md)（停止後子代理還會跑）、[ADR-0312](0312-local-helper-for-host-files.md)（綁在這一輪的工具）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（決定 8 的同步派工與等候說法）、[ADR-0138](0138-parallel-fanout-and-resumable-delivery.md)（多個子代理的成功數）、[ADR-0292](0292-hooks.md)（SubagentStop 的 `last_assistant_message`；`generationFailed` 會送給模型）、[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)（決定 6：空回覆加了記號不再合併）、[ADR-0267](0267-trusted-activity-timeline-and-continuity-v1.md)（心跳的 `crashed`、`heartbeat_skipped`）
- 影響範圍：PR 1：`ToukaProxy/src/tools/subagent_tools.py`、`handlers/react_core.py`、`handlers/adapters/retry.py`、`models/context.py`、`services/hooks/lifecycle.py`；PR 2：`services/subagent_registry.py`（新）、`tools/subagent_tools.py`、`handlers/react_core.py`、`services/dispatch_callback_store.py`、`routers/dispatch_callback.py`、`tools/mission_tools.py`、`services/continuity_service.py`；PR 3：`utils/interjection_notes.py`、`services/continuity_events.py`、`utils/continuity_events_db.py`、`services/continuity_service.py`、`routers/heartbeat.py`、`main.py`，前端 `ToukaChat/src/lib/chat/turnNotes.ts`（新）、`chat/buildApiMessage.ts`、`stream_tree.ts`、`tree_history.ts`、`providers/StreamRegistryProvider.tsx`；PR 4：`services/approval_flow.py`、`services/approval_service.py`、`services/tool_executor.py`

## 背景

可視性檢查（2026-11-15～16）的第二批：AI 不知道子代理到底有沒有做完、為什麼沒做完。

1. 子代理撞到模型錯誤時，網頁派的變成「UiGenerationStopped: UI generation did not complete」，心跳和 IDE 派的被當成「完成」，結果是廠商的錯誤原文。
2. 子代理跑到 10 分鐘被中止時，已經寫好的部分整段丟掉，只剩一行「TimeoutError: 」。時限也只算模型那段，SubagentStart hook 和組裝卡住不會被中止。
3. 結果只留前 4000 字，子代理的結論寫在最後，最容易被切掉；工具的日誌行（「執行完畢」之類）也串進子代理的文字。
4. 一次派多個子代理時，只要沒當掉就算「成功」，子代理自己回報失敗也一樣。

## 決定（PR 1）

### 1. 模型錯誤一律算失敗，只寫固定的種類

- 主迴圈失敗時（`react_core.fail_round`）除了 `model_failed`，另把種類記在 `ctx.model_error_type`（`retry.py` 的固定名稱，和 StopFailure hook 同一套）。
- 子代理的 ctx 從零開始：`ui_authorized`、`model_failed`、`model_error_type` 都重設（`_mark_subagent_run`）。子代理不是網頁對話，所以網頁、心跳、IDE 派的子代理走同一條失敗路徑，不再丟 `UiGenerationStopped`。
- 子代理那一輪失敗時，主迴圈不把廠商的錯誤訊息串進子代理的文字（`subagent_run` 時不輸出）；派工端讀到失敗記號就丟 `SubagentModelError`，結果是 FAILED，寫「模型錯誤（種類）：子代理沒有做完」。
- 種類只取 `retry.KNOWN_ERROR_TYPES` 裡的值，表外的一律寫 `unknown`：交給主代理的只有固定說法，不放廠商原文（可能帶金鑰片段）。

### 2. 逾時交回已經做到的部分

- 時限（`SUBAGENT_TIMEOUT_SECONDS`）包住整個子代理：SubagentStart hook、組裝、模型都算在內（修訂 ADR-0134 決定 4 的「子 loop 硬上限 `asyncio.wait_for`」）。
- 逾時時丟 `SubagentTimeoutError`（`TimeoutError` 的子類別），帶著已經收到的文字；結果是 FAILED，寫「逾時：超過約 N 分鐘沒做完，已中止」，接著「已做到的部分（沒做完，可能不完整）」。
- 只有時限本身到了才算子代理逾時；子代理裡別的 `TimeoutError` 照原樣往外，不說成逾時。
- 子代理的串流用 `contextlib.aclosing` 收掉。
- 外層取消（主代理這一輪被收掉、Touka 關機）照樣是取消，不算逾時；SubagentStop 拿到空字串。按停止走決定 5 的 `SubagentCancelledError`。
- 失敗的結果（逾時、模型錯誤）只有 `task_id`、`status`、`result_summary`：已做到的部分去掉回報塊後放進 summary，回報塊裡的 `claims`、`artifact_refs`、`report_status` 不帶（沒做完的自評不能當真）。
- SubagentStop hook 的 `last_assistant_message`：逾時或模型失敗（PR 2 起加上被停）時是已做到的部分，其他失敗仍是空字串（修訂 ADR-0292 決定 17 的「失敗時是空字串」）。

### 3. 保留結論

- 結果太長時保留結尾 4000 字，開頭標「…（前段過長已省略）」；以前是保留開頭。逾時、模型錯誤時交回的部分也一樣。
- 子代理的文字不再夾工具日誌行（`react_core` 在 `subagent_run` 時不輸出 log 事件）。子代理沒人看畫面，模型照樣收到工具結果。

### 4. 多個子代理的計數

- 每個結果分三種：完成（跑完且回報 done）、部分完成或未確認（回報 partial、或沒附回報塊）、失敗（沒跑完，或自己回報 failed）。
- `dispatch_subagent_group` 的回覆寫「N 完成／N 部分完成或未確認／N 失敗」，欄位 `completed`（只算完成）、`partial`、`failed`（修訂 ADR-0138 決定 1 的「沒崩潰就算成功」）。同步的 `dispatch_subagent` 回覆也用同樣的說法。

## 決定（PR 2）

### 5. 按停止，子代理也會停

- 每個子代理在自己的 task 裡跑，旁邊有停止監看（`_unless_parent_stops`）：主代理那段對話被按停止（`stopped_since_start`，看停止次數有沒有比派出時多；2026-12-29 起由 `_called_off` 一起看失去存取、刪對話、重置靈魂，ADR-0391）就只取消子代理的 task，丟一般例外 `SubagentCancelledError`。主代理的工具 task 不被取消，照常收到結構化的「已取消」（`status="CANCELLED"`，附已做到的部分），心跳主代理照常以「被中斷」收尾。
- 停止沒有事件可掛，只有累計次數，所以每 `STOP_CHECK_SECONDS`（0.5 秒）看一次；沒有對話的執行（IDE）不看。
- 停止以整段對話計：之後在同一段對話按停止，或心跳在家對話跑的時候按停止，也會停掉同一段對話裡較早派出、還在背景跑的子代理（修訂 ADR-0134 後果邊界②「背景子 loop 不隨父請求中斷」）。
- 子代理沒做完（被停、逾時、模型錯誤、主代理這一輪被收掉）時，在背景呼叫 `terminal.stop_agent_commands`（不卡事件迴圈）停掉它的背景與待審指令、收掉行程（SubagentStop hook 先發，不保證指令已經停完）；它的迴圈被收掉時，還在跑的工具全部一起取消（`subagent_run` 時每個工具都綁在這一輪）。
- `dispatch_subagent`、`dispatch_subagent_group` 加進綁在這一輪的工具（修訂 ADR-0312 的 `_TOOLS_TIED_TO_THE_TURN`）：主代理這一輪被收掉時，同步派的子代理跟著停。按停止時已派出的子代理不再多跑 10 分鐘（修訂 ADR-0309 的既有限制、ADR-0316 決定 8 的代價）。
- 背景派工的 task 本身被取消（例如 Touka 關機）時也交回「已取消：Touka 停止或重啟」，等的一方不空等；這時拿不到已做到的部分。
- 等 SubagentStart hook 時被停（`SubagentStoppedError`）也是「已取消」。停止監看出錯會留紀錄（`spawn_logged`）。
- 多個子代理的計數與同步派工的說法多一種「已取消」，回覆多 `cancelled` 欄位。被停不記成錯誤，只記一行。

### 6. 下一輪看得到還在跑的子代理

- `services/subagent_registry.py`：純資料登記表（標籤、派它的靈魂、對話、開始時間），子代理開始時登記、結束時移除；不放 task、不做取消，Touka 重啟就清空。
- `<continuity>`（請求尾端，不影響快取、不新增系統區塊）多一行：這個靈魂在這段對話派出、還在跑的子代理與已跑多久，最多列 5 個；沒有在跑的就不加這一行。標籤是模型給的，比照 ADR-0267 經 `safe_ref`；無痕、沒有對話（IDE）不列。
- 2026-11-18 修訂（[ADR-0319](0319-tool-records-carried-into-next-turn.md) 第 12 點）：背景派出的子代理結束後不再什麼都沒有，旁邊多一行「最近結束」：結果種類、讀過沒有，並附上讀結果的憑證（讀過的也能重讀）；每段對話最多 5 筆、2 小時後清掉；SNS 觸發的請求不列。

### 7. 等結果的憑證

- `dispatch_subagent` 的憑證登記成站內（`in_process`）：等候逾時不作廢，再等就接著等；拿到結果才移除；超過子代理時限加 30 分鐘寬限〔2026-12-29 起：交回之後 30 分鐘；沒交回的 12 小時，ADR-0391〕（`IN_PROCESS_TOKEN_LIFETIME_SECONDS`，用單調時鐘算，系統時間跳動不影響）才在下次登記或等候時清掉（修訂 ADR-0051 的「等完就移除」）。外部派工的憑證照舊。
- HTTP 回呼（`/v1/internal/dispatch/callback`）拒絕站內憑證，回應和沒登記的一樣：模型看得到這個憑證，不能拿來從外面送假結果。這是配合憑證活得更久的加固，不是修既有弱點（以前憑證只在等候期間有效，本機行程要先拿到它），所以不記進 `SECURITY.md`。
- `await_dispatch_result` 的說法照新行為改寫（修訂 ADR-0316 PR 2 補記的等候訊息）：逾時寫「之後再等同一個憑證會接著等」；憑證不明寫「拿過結果、太久沒來拿被清掉或 Touka 重啟過，不會再有結果」。

## 決定（PR 3）

### 8. 上一輪沒做完，下一輪看得到

- 網頁對話被使用者停止或出錯的那則 AI 回覆，送給模型時 content 最前面加一行固定記號：「〔本回合被使用者停止，沒有做完〕」或「〔本回合出錯，沒有完成〕」（兩個都有時寫停止）。記號在那則回覆裡、不另加訊息，角色仍是 assistant，回合數不變（禁令 27）。是給模型看的固定文字，不走 `t()`；畫面不顯示這行記號（被停止的那則另寫「這一則停在這裡」，2026-12-24）。
- 前端：後端說這一輪 `cancelled`，或自己中止（含別處停止的 `PROMPT_STOPPED`）時，`stream_tree.markGenerationStopped` 在那則回覆記 `generationStopped: true`；網路錯誤不標（不知道後端有沒有跑完）。後端回 `cancelled` 也包括同一段對話在別處開了新的一輪（舊串流被取代）或 Touka 關機，一樣標「被使用者停止」；記號說的是「沒做完」，這樣標可以接受。`buildApiHistory` 只對助理節點、只認 `true` 加記號，在插話標註之前。
- 後端補存（2026-12-28）：網頁沒存成（關掉了、別處按的停止、版本對不上）時，後端一分鐘後把停止那則接回去，一樣記 `generationStopped: true`，沒做完的步驟標法相同（ADR-0364）。
- 後端：`interjection_notes.annotate_node` 讀同樣兩個欄位、加同樣的記號（心跳、家原文、摘要從存檔組歷史都經它）；`TURN_STOPPED_NOTE`、`TURN_FAILED_NOTE` 和前端 `turnNotes.ts` 同名常數以純文字比對測試鎖住。`generationFailed` 從此也送給模型（修訂 ADR-0292 的「只用來顯示、不送給模型」）。
- 停止或出錯、一個字都沒回的那一輪，以前被 `drop_blank_assistant_turns` 拿掉、前後兩則 user 合成一則；加了記號就不是空白，保留下來（修訂 ADR-0231 決定 6）。

### 9. 心跳當機、在入口被擋、模型錯誤的種類

- 當機：Proxy 啟動時掃到的 in-flight 標記，各記一筆 `heartbeat_finished`，結束原因 `crashed`、帶那次的開始時間（`started_ms`）。和正常結束用同一個鍵（`heartbeat_run_key`），已經記過結束的不會被改，重複掃描也不重複；那次開始得比這個靈魂的可信紀錄起點早（例如之後重置過）就不記（ADR-0287）。寫入在 `main.py` 用掃描回傳的清單做，`autonomy.py` 不碰事件。
- 入口被擋：新事件種類 `heartbeat_skipped`，原因只有固定列舉 `no_brain`（沒設大腦）、`owner_login_expired`（擁有者登入過期，常見的靜默停擺）；重置、清除或刪除中照 ADR-0287 不記（登入過期那條先看 `destructive_ops.generation`，沒設大腦那條在寫初始提示之後再看一次 `disturbed`；查身分出錯只記 log，回的錯誤不變）。同一原因連續被擋只記第一次（寫入時比對最新一筆心跳事件，單一 SQL 敘述）；中間跑過一次或換了原因就再記。這是「只在事情做成之後記」的例外：記的是「被擋」這個確定的事實（修訂 ADR-0267）。
- 模型錯誤：結束原因 `model_error` 另記 `error`，只用 `retry.KNOWN_ERROR_TYPES`，表外的記 `unknown`。脈衝共用 ctx，每個脈衝前把 `model_error_type` 和 `model_failed` 一起清掉。
- `<continuity>` 的自主執行那一行改看最新一筆（結束或被擋）：被擋寫「not started, refused since …; reason …」；當機寫開始與重啟時發現的時間；模型錯誤後面加種類。

## 決定（PR 4）

### 10. 結果寫明是誰核准的

- 經過核准才執行的工具，結果加一行固定說明：人在聊天的核准卡按的（`APPROVED_BY_PERSON_NOTE`），或 Auto 審查員放行、沒有人核准（`APPROVED_BY_REVIEWER_NOTE`）。結構化 JSON 結果改加 `approval` 鍵，和 hook 輸出同樣做法，不破壞 JSON；其他接在最後一行。工具跑了卻失敗或丟例外時也附（核准照樣發生過）；核准後在參數驗證（`validate_native_arguments`、`missing_required_error`）就被擋下的不附；核准後才被其他檢查擋下（MCP 參數超過上限、MCP 清單不允許、找不到工具）的照樣附，人確實核准過。上游結果已經有 `approval` 鍵時不覆蓋，改接在最後一行。
- 沒經過核准的不附：YOLO 或政策直接放行的不算核准路徑。解算的人是誰（`ApprovalResolution.resolver_id`）不寫進模型看到的文字。
- 小幫手 `local_files` 的 propose 成功時結果自己寫了誰核准（`propose_result_note`，ADR-0317），執行器不再附誰核准，人核准時只補審查員轉人的理由；小幫手離線、逾時或出錯時結果沒有這段，照一般附。
- 審查員把動作轉給人時，它的理由（模型寫的）經 `neutralize_hook_text`、單行、最多 300 字（`MAX_REVIEW_REASON_CHARS`）後也交給主代理：人核准時接在說明後面，被拒絕、取消或逾時時接在錯誤說明裡。以前理由只在卡片上。

### 11. 取消、拒絕、逾時分開說

- `approval_denied_error` 多「被取消」：卡片被關掉或這一輪被停止，沒有人決定（`reason=approval_cancelled`）；以前掉到「Approval was not granted.」。
- `wait_for_resolution` 找不到待審時回 `cancelled`，不再當成使用者拒絕；照樣不執行。
- 這一輪被停止時，還在等人的核准卡每 0.5 秒（`APPROVAL_STOP_CHECK_SECONDS`）看一次停止，被停就收成「已取消」（解算者記 `touka:turn-stopped`），解算事件照常送出、卡片收斂；以前卡片沒有結果，工具空等 180 秒逾時。畫面的核准卡顯示「已取消，沒有人決定」。按停止收掉的卡（看解算者是不是 `touka:turn-stopped`）不發 PermissionDenied hook（ADR-0292：使用者按停止不算被拒）；卡片被關（`/v1/tools/cancel`）照舊發 `approval_cancelled`。互審驗證指令（`CommandApprover`）不在這次範圍，照舊（2026-12-16 起也會收，見文末修訂）。

## 修訂（2026-12-16）：按停止之後，還沒開始的動作不開始

以前按停止只殺得到已經登記在這段對話的行程。剛放行、還在準備啟動的指令，互審的驗證指令，安裝技能與演化的後續階段，都會在背景跑完；`git_write` 則相反，會被從中間殺掉，可能留下 `index.lock`，之後每次 commit 都失敗。維護者 2026-12-16 同意修。

12. **工具入口**：`ToolExecutor` 在核准段放行之後（審查員、人按的核准、YOLO 都一樣）再看一次 `parent_turn.own_turn_over`：這次執行開始之後這段對話被按過停止，或有人在場的那一輪回覆串流已經不在（被新的一輪取代、逾時收掉），就不交給工具，回 `reason=stopped_by_user`，沒有 `tool_start`、不另外提示、不發 PermissionDenied。不看「派子代理的那一輪」：它結束後子代理照 ADR-0333 只有指令被收，報告還寫得完。已經停止時也不跑 PreToolUse、PermissionRequest 與通知 hook、不跳卡（例如審查員還在想的時候按的停止；互審驗證指令的卡也一樣，`await_human_approval` 開頭就看）；等人按的工具卡在這一輪被取代或收掉時也會收，不讓人按了核准以為做了（沒按停止收掉的卡不算「看著卡按停止」）。
13. **終端指令**：`_execute_core` 在 spawn 之前看一次、登記之後再看一次（`_end_if_called_off`，和重置同一處）。登記和檢查之間沒有 await，停止端點也是先設旗標、緊接著取出登記的行程，所以「先停後登記」由這裡收、「先登記後停」由端點殺，沒有空窗。前景、背景、舊核准視窗三條路都一樣。背景指令只帶判斷要用的三個欄位（`stopping.stop_marks`），只看停止、不看串流：那一輪正常結束後它照跑。
14. **`git_write`**（修訂 ADR-0341）：git 的行程登記不帶對話，按停止不再從中間殺；改成每一步之前看停止，正在跑的那一步讓它做完（上限 60 秒），再把暫存區放回原樣、分支不動。還原那一步不看停止。`new_branch` 建好 ref 之後一定切過去。最後的 `update-ref` 正在跑時按停止，commit 就成立、照實回報。重置與刪除照舊從代理人那張登記殺。
15. **互審的驗證指令**：登記帶對話編號，停止端點殺得到；等人按的卡 0.5 秒內收成「已取消」，並和工具卡一樣記成「看著卡按停止」（ADR-0357）。不管停在準備、等核准、執行中還是剛跑完，理由一律是 `STOPPED_BEFORE_FINISH`：不送審查模型、不計次數、不上鎖，回 `stopped_by_user`。
16. **自帶核准視窗的工具與演化**：`request_approval` 多選填 `stopped`，停止時收掉申請；之後才按核准的人拿到「申請已過期」（404），畫面不會說安裝成功（每 0.5 秒看一次，停止後半秒內按的核准仍回成功，但工具一樣不做）。`request_skill_install`、`request_mcp_creation` 在動手之前再看一次；`evolution_implement_and_verify` 在驗證之前、部署之前各看一次，建好環境之後、裝套件之前也看一次。
17. **ReAct 迴圈**：三處「被停止了嗎」改看 `request_stopped`（這次執行自己的起點），不只看對話旗標：心跳在跑時按停止、接著送新訊息，旗標會被清掉，以前心跳會繼續問模型。

不改、也管不到的：

- 已經開始的其他工具（寫檔、抓網頁、MCP 呼叫、演化正在跑的那一階段）照舊在背景做完；已送出的模型呼叫照舊收完；已經跑過的工具，PostToolUse hook 照跑。
- 已經跳出來的 MCP 表單，停止後再回答仍會繼續那一次呼叫。
- 安裝技能、部署能力的視窗不會自己關：收掉的是申請，按核准會說已過期，視窗要自己關。
- 沒開指令權限的子代理照決定 5，最多晚 0.5 秒停。
- `/debug/execute` 沒有停止起點：帶了某段按過停止的對話編號時會被擋，直到那段對話送出下一則（前端的除錯頁不帶對話編號）。
- 重置、刪除靈魂仍會從中間殺 git，`index.lock` 可能留下。

## 不做

- 真模型評估（`tests/tool_eval/live_episode.py` 也用 `parse_subagent_report`）不動，禁令 61。

## 後果

- 主代理看得出子代理是被限流、金鑰錯還是逾時，也拿得到逾時前做到的部分，可以決定重派、縮小範圍或改做別的。
- 自己回報失敗的子代理不再被算成功；`completed` 的意思從「沒崩潰」變成「真的做完」。
- 子代理的模型失敗不再串出廠商原文；網頁上的人類看得到的失敗說明不變（那是主代理那一輪的事）。

## 驗證

修訂（2026-12-16）：`tests/unit/test_stop_before_start_security.py`：YOLO、審查員放行、人剛按核准之後按停止都不執行；串流不在也不執行；上一輪、別段對話的停止不擋；真的走 `dispatch_request` 的那一輪工具照跑；心跳旗標被清掉照樣認得；前景、背景、舊核准視窗停在準備與啟動途中都收掉，fd 與登記清乾淨；登記之後由真的停止端點殺；背景指令在那一輪結束後照跑；互審停在每一個時點都不問審查模型、不計次數，卡收掉並記開口；核准視窗收掉後按核准是「申請已過期」；安裝、部署、演化的下一階段（含裝套件）不做；審查員想的時候按停止就不跑 hook、不跳卡；這一輪被取代時卡會收掉、不算開口。`test_git_write_security.py`：每一步執行中按停止都停在下一步之前、暫存區還原、沒有鎖檔；最後一步照實回報；還原不被停止打斷；登記不帶對話。迴圈三處見 `test_main_loop_retry.py` 的 `test_a_stop_whose_flag_was_cleared_still_ends_the_loop`。

PR 4：`tests/unit/test_approval_wording.py`：人按的、審查員放行的各寫一行，沒經過核准的不寫，解算的人不寫出來；JSON 結果加 `approval` 鍵、文字結果接最後一行；審查員轉人的理由核准與拒絕都交給模型、單行、中和、有上限；取消、拒絕、逾時說法不同；找不到待審算取消；這一輪被停止時待審的卡收成已取消、工具不執行、不發 PermissionDenied，卡片被關照舊發；工具核准後丟例外照樣附；上游已有 `approval` 鍵不覆蓋；propose 成功只補審查員理由、失敗照一般附；YOLO 不附；工具呼叫被取消不留待審卡；`ToolApprovalCard.test.tsx`：卡片顯示已取消；`test_local_files_mode_approval.py`：propose 不重複寫誰核准；`test_hook_wiring_security.py` 跟著改成看 `approval` 鍵。

PR 3：`tests/unit/test_previous_turn_marks.py`：記號和前端常數相同、停止與出錯都加、停止優先、只認 `true`、在插話標註之前、空回覆加了記號不再合併、回合數不變、家原文帶記號；`test_continuity_event_hooks.py`：模型錯誤只記白名單裡的種類、脈衝之間清掉種類、當機記一次且不改已記的結束、可信紀錄起點以前的不記、入口被擋連續同一原因只記一次；`test_continuity_block.py`：接續行寫出當機、被擋、模型錯誤的種類，原因只認列舉；`test_brain_not_set_group_heartbeat.py`：沒設大腦、擁有者登入過期都在入口記一筆；前端 `buildApiMessage.test.ts`、`stream_tree.generationFailed.test.ts`、`StreamRegistryProvider.persistence.test.tsx`：組歷史加記號、後端說取消與自己中止都標停止、網路錯誤不標。

PR 2：`tests/unit/test_subagent_stop.py`：同步、背景、一次派多個的子代理都跟著停並交回「已取消」與已做到的部分；別段對話的停止、沒有對話的執行不受影響；較早派出的背景子代理也會被之後的停止停掉；主代理這一輪被收掉時取消照樣往外傳；這一輪被收掉時又按停止仍是取消；等 SubagentStart hook 時被停也是已取消；沒做完才收行程；子代理的迴圈收掉時工具全停；心跳主代理同步派工被停照常以「被中斷」收尾；還在跑的子代理列出與中和、沒有對話不列；站內憑證逾時不作廢、過期清掉、外部憑證照舊、HTTP 回呼拒絕站內憑證；等候說法。

PR 1：`tests/unit/test_subagent_outcomes.py`：三種主代理的模型錯誤都是 FAILED 加種類、不帶廠商原文；失敗前寫的文字交回；子代理不沿用父代理的旗標；逾時交回部分文字、時限包住組裝、別的逾時不算子代理逾時、外層取消不算逾時；逾時與模型失敗時 SubagentStop 拿到已做到的部分；長結果保留結尾；子代理的文字沒有工具日誌行；自評失敗不算成功；同步派工的說法。

## 2026-12-22 修訂（[ADR-0366](0366-presence-lapse.md)）

- 等著的卡多一種收回：這一輪超過 1 小時沒操作時，解算者記 `touka:presence-lapsed`，和停止的 `touka:turn-stopped` 分開；兩者同時成立時停止優先。模型看到 `presence_lapsed`；收回的卡照常發 PermissionDenied（原因 `presence_lapsed`），不當成按停止。

## 2026-12-22 修訂（[ADR-0370](0370-card-waits-for-owner.md)）

- 長等的卡（有人在場的網頁那一輪）只有四個出口：人按了、按停止、這一輪結束或被取代、降級（滿 1 小時或按了「我先離開」）。核准那一刻已降級的照降級收回。
- 多一種不執行的結局 `card_stale`：等待期間參數、專案、政策或隔離變了，核准不算數。逾時的說法改成「沒人回答」，建議不再叫模型換個寫法。

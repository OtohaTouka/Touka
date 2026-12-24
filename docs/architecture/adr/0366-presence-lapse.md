# ADR-0366：「在場」改看你最後一次操作

- 狀態：✅ 已實作（amended by [ADR-0372](0372-turn-limits-and-spend-cap.md)：1 小時牆已拆，降級之後這一輪還在，真機可以驗收；amended by [ADR-0374](0374-away-permit-and-waiting-list.md)：降級後被擋下的動作記進「等你回來」清單；開了離開許可的那一輪，專案裡的終端指令送審後可以跑）
- 日期：2026-12-22
- 決策者：維護者（第二批計畫第 6 版，第 290 項「全部照建議」）
- 修訂：[ADR-0246](0246-model-layer-stage-2b-2c.md) U2c-2 決定 2（在場的判斷）、[ADR-0333](0333-subagent-project-commands.md)（窄開關與子代理的指令）、[ADR-0354](0354-review-breaker-per-turn-and-manual-task-list.md)（擋下計數不受影響的界線）、[ADR-0356](0356-auto-review-attended-project-turns.md)（寬鬆標準多一個條件）、[ADR-0146](0146-tool-round-budget.md)（降級後的工具輪）、[ADR-0355](0355-approval-card-stats.md)（卡的結局多 `lapsed`）、[ADR-0357](0357-sent-message-records.md)（新的解算者不算人說「不」）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（收回的卡和停止分開）、[ADR-0281](0281-tool-list-follow-ups.md)、[ADR-0312](0312-local-helper-for-host-files.md)、[ADR-0353](0353-local-helper-runs-programs.md)、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)、[ADR-0148](0148-skill-advertising-rbac-and-install-approval.md)、[ADR-0341](0341-git-visible-and-usable.md)
- 影響範圍：ToukaProxy `utils/presence.py`（`TurnPresence`、`presence_lapsed`、`attended_now`、`turn_lapsed`、`effective_auth_level`）、`services/stream_buffer_service.py`（`note_owner_action`、`presence_touched`）、`routers/proxy.py`・`ui_interjections.py`（「我還在」）・`ask_user.py`・`tools_approval.py`・`terminal.py`、`services/dispatcher.py`・`tool_executor.py`・`approval_flow.py`・`attended_review.py`・`local_execution.py`・`rhythm_service.py`・`auto_reviewer.py`・`review/evidence.py`・`review/review_loop.py`・`isolation/policy.py`・`isolation/agent_command.py`、`handlers/react_core.py`、`models/safety.py`・`session_persistence.py`・`interjection.py`、`tools/terminal.py`・`subagent_tools.py`・`mission_tools.py`・`builtin/git_write_tool.py`・`builtin/system.py`・`builtin/evolution.py`・`builtin/local_helper.py`、`utils/mcp_request_identity.py`・`local_bridge_gate.py`・`turn_notices.py`・`tool_records.py`・`review_codes.py`・`step_up_routes.py`；ToukaChat 新 `lib/chat/presence.ts`・`presenceStore.ts`、`hooks/usePresenceConfirm.ts`、`components/chat/PresenceReminder.tsx`，`lib/connections.ts`・`providers/StreamRegistryProvider.tsx`・`chat/turnNotices.ts`・`chat/toolRecords.ts`・`tree_history.ts`・`ApprovalStats.tsx`

## 背景

「有人在場」原本只看這一輪是不是從網頁開始的（`is_human_present`）：你送出訊息之後離開，這一輪照樣用有人在場的規則跑到結束。1 小時牆（`STREAM_ACTIVE_MAX_SECONDS`）把一輪最長限在 1 小時，所以以前不算大問題；第二批的 B1b 要拆牆，一輪可以做好幾個小時，有人在場的放寬（審查員的寬鬆標準、YOLO、你授權的 MCP、本機檔案）就會在你早就不在的時候繼續生效。

## 決定

1. **定義**：這一輪的請求者本人，在這段對話裡的操作才算：送訊息、插話、回答提問（空白也算）、按卡（核准、拒絕、關掉）、按「我還在」，以及舊的 `/terminal/approve`、`/terminal/reject` 有帶對話時。管理員在別人那一輪的操作、同一個人在別段對話的操作、小幫手視窗裡的核准都不算。
2. **時鐘**：聊天端點在 ctx 放一個 `TurnPresence`（`routers/proxy.py`），dispatcher 把同一個物件掛到串流緩衝（`StreamEntry.presence`）。各入口經 `stream_buffer_service.note_owner_action` 更新它；它和 `note_human_input` 分開，按「我還在」與按核准不會讓 ADR-0356 的寬鬆標準失效。複製 ctx（群聊成員、子代理、`model_copy`、`deepcopy`）時回傳自己。子代理派出時拿到父一輪的同一個時鐘（`PARENT_PRESENCE`），自己那一格清成 None。
3. **降級**：距離最後一次操作滿 `PRESENCE_LAPSE_SECONDS`（3600，程式常數，設定檔改不到），這一輪就降級；讀不到時鐘（沒有、型別不對）也算降級。只降不升，直到你下一次操作。`left`（「我先離開」）留給 C4。
4. **只在權限點換用**：不改 `is_human_present`（它也管這一輪結束了沒與擋下計數用哪一格）。權限點改用 `attended_now(ctx, now)`／`turn_lapsed(ctx, now)`，`now` 一律由呼叫端用 `get_current_epoch()` 取，核准之後組參數時重新取，不沿用送審前的值。
5. **降級後一起改用沒人在場的規則**（和心跳同一套）：
   - 審查員的標準（`human_present=False`）、ADR-0356 的寬鬆標準（`attended_context_for` 回 None）；
   - 指令層級：專用空間的專案改 `none`，政策當下與執行當下各看一次（決定 9）；靈魂自己的空間靠審查員沒人在場的規則；
   - git 寫入、本機檔案（`local_files_availability` 回 HIDDEN）、本機 RUN（在讀模式之前就拒絕；看輸出、停止照常）、小幫手視窗的核准（`_decide` 回 GONE）；
   - 你授權的 MCP、YOLO 的 dangerous MCP、MCP 表單出口、自帶審批的工具（`_interactive`）、互審的驗證指令（每條重算在場與模式）；
   - 子代理的窄開關：新派的拿不到；還在跑的，之後的終端指令被拒（`parent_presence_lapsed`，只擋 `terminal`，`get_command_result`、`stop_command` 照常）。
6. **模式封頂**：降級時 `effective_auth_level` 把 YOLO（含舊值 FullYOLO）當 Auto，不寫回 ctx，恢復後回原模式。子代理只在 `PARENT_PRESENCE` 是時鐘而且已降級時封頂；心跳、派工、SNS 和它們派出的子代理一律不封頂。用封頂值的：政策環境、預覽的決定、執行參數（終端、git 寫入、互審都從這裡拿）、MCP 請求上下文。用原值的：只分 Manual 與其他的地方、錯誤訊息、一輪開始時列工具、hook 的共用欄位（hook 只能擋或要人確認，禁令 67）。
7. **原因碼**：模型看到的是 `presence_lapsed`（`approval_flow.presence_lapsed_error`，不是「使用者拒絕」），由 `_unattended_denial` 最前面那一關給：專用空間降級後改判 HUMAN_ONLY 時有說法，Manual 的終端 CONFIRM 也不會掉到舊的 ToukaUI 通道去等管理員。碰到底線的動作降級後也說 `presence_lapsed`（結果一樣是拒絕，統計照舊記原本的原因碼）：要分開得看決定的原因是不是底線，先不做。執行當下才發現已降級的終端與 git 寫入也回 `presence_lapsed`（窄開關的子代理回 `parent_presence_lapsed`；派它的那一輪同時已結束時回 `parent_turn_ended`，結束優先），不說「危險指令」、「沒核准」或「執行器不可用」。
8. **等著的卡**：降級那一刻收回（`_resolution_unless_stopped`，0.5 秒檢查一次；停止優先），解算者 `touka:presence-lapsed`、決定 `cancelled`，給呼叫端的結果是 `lapsed`。不算你說「不」（`note_human_rejection` 排除這個解算者），統計記 `lapsed`。一開始就已降級的不登記、不推卡、不記統計。`ask_user` 不收回，回答就恢復；已跳出的 MCP 表單不收回。
9. **政策放行之後才降級**（審查員想的時候、排隊等審查、PreToolUse hook 跑的時候到點）：執行前擋兩層。
   - **執行器**（`ToolExecutor._clear_unless_stopped`）：用在場的標準送審、審查員放行的呼叫，交給工具之前已降級就不跑，回 `presence_lapsed`（`_Clearance.reviewed_attended`）。不分工具：終端、git 寫入、派子代理、刪檔、MCP 都算。這一輪同時已停止的，照停止說。用沒人在場的標準審的（心跳、降級後才送審的）不受影響。
   - **專用空間的層級**（`agent_command.command_scope`）：政策把當時的層級記進同意帳本，執行時取回來用。記的是 `executor`、執行當下卻沒人在場時降成 `none`，不沿用政策當下的；呼叫端沒說在不在場也算沒人在場。終端、git 寫入與互審的驗證指令都經這裡。執行器那一層管不到的靠它：窄開關的子代理（審查用的是沒人在場的標準）、沒經執行器的直接呼叫。靈魂自己的空間與一般專案的層級不看在場，不降。
   - 終端與 git 寫入在執行時另外照封頂後的模式重新分類，所以 YOLO 放行後才降級的也不跑。
   - 互審的驗證指令同一條：審查員放行時已降級的回「沒人能核准」（`review/evidence.py`）。互審接縫的 `still_attended`（與 `mode`）在 `run_review_round`、`command_reviewer` 是必填；底下的 `policy_command_gate`、`collect_evidence` 沒給就當沒人在場。
10. **工具輪**：降級後從那一刻起最多再跑 `HEADLESS_FALLBACK_ROUNDS`（50）輪；檢查在不限輪數的判斷之前（`rhythm_service.consume_round(..., lapse_cap=)`），原本的額度照扣。恢復就清掉，再降級重新給。用完時的提示是 `presence_rounds_exhausted`（不是「0 輪」）；降級與恢復在輪邊界各送一則小提示（`presence_lapsed`、`presence_restored`）。
11. **畫面**：網頁串流建立時與每次記一次操作，都往這一輪的緩衝推一個 `presence_touched`（帶伺服器算的 `lapse_in_seconds` 與遞增的 `touch`，不帶絕對時間）；`/stream/state`、`/streams/active` 也帶這兩個欄位。前端從收到的那一刻倒數，剩 5 分鐘時顯示預告與「我還在」，到點後改說已改用沒人在場的規則。`touch` 讓接回串流時重播的舊事件不會把倒數設回去。緩衝快滿時不推、也不結束串流。
12. **「我還在」**：`POST /ui/sessions/{id}/presence?stream_id=`，只收這一輪的請求者（別人 403、不對的那一輪 404），掛 `verify_origin`；只重新計時，不送給模型、不寫資料庫、不進插話佇列、不算人又說了話。路由等級和插話、按卡同組。

## 不受影響

`own_turn_over`、`review_should_stop`、擋下計數用哪一格（降級後照舊用同一格）、一輪開始時列的工具清單與 `<approval_context>`、`cite_owner_message`（`attended_turn_context` 不改）、`ask_user`、Manual 的自己清單記帳、MCP 的 origin、指令輸出的歸屬、已經在跑的背景指令、心跳與叫醒。

## 已知限制

- 等卡或等長工具時到點，卡在 0.5 秒內收回，來不及先按「我還在」（剩 5 分鐘的預告可以避免）。
- 卡片收回後才按、拿到 404 的那一下不算操作。
- 舊路徑（VS Code）沒有任何入口能更新時鐘，1 小時後一定降級，和現在的牆一樣。
- 不帶串流（`stream=false`）的請求現在沒有牆，之後會在 1 小時降級。這是新的收緊。
- 舊的技能安裝、建 MCP 卡只有人類管理員按得到（現況）。
- 降級前開始的長 MCP 呼叫，降級後仍可能新跳表單。
- 若日後有管理員打開本人驗證，「我還在」會和插話一樣受影響。
- （已由 ADR-0372 解除）拆牆（B1b）之前看不到效果：1 小時牆從開始時間算，最晚和降級同時到。這段期間預告與「我還在」會出現，但這一輪仍在 1 小時被收掉。真機驗收等 B1b。
- 「我先離開」（`note_owner_left`、`/presence/leave`）等 C4 一起做。附件 1 第 3 節原本把 `note_owner_left` 服務方法排在 B1a；沒有入口用它，先做會是只有測試在用的死碼（禁令 46），所以和端點一起留到 C4。`TurnPresence.left` 已經算降級。
- **有一種情況降級後反而比較寬**（2026-12-25 起在場時和一句一句分開下一樣的串接已經直接跑，[ADR-0379](0379-yolo-chains-same-as-one-by-one.md)，這裡說的只剩其他串接）：YOLO 下串接指令（`a && b`、管線等）要人按卡（`permission_service` 只在 YOLO 時把它升成 CONFIRM）；降級後照計畫走「Auto 加沒人在場」，管理員打開 `headless_terminal` 時，靈魂自己空間裡的串接指令由審查員決定，審查員可以放行。這和 Auto 的心跳一樣，是刻意照同一套，不另外保留 YOLO 的升級。預設設定（`headless_terminal` 關）下沒人在場的終端一律拒絕；專用空間的專案降級後不跑指令；動態 shell 寫法（`$()`、反引號、`eval`）在 Auto 只有人能核准，這三種都不受影響。
- 沒經審查員就直接放行的動作，在 PreToolUse hook 跑的時候才到點，那一次照跑：YOLO 的其他工具（刪檔、派子代理、dangerous MCP 等），以及用你各自授權、設定檔列為 safe（Auto）或 read_only（任何模式）的 MCP（在場檢查只在 hook 之前做）。執行前不重算政策。窗口是那一次 hook 的時間（一個 hook 最多 300 秒）；下一個動作就照降級的規則。終端與 git 寫入會重新分類，不在此列。
- 統計只記收回的卡（`lapsed`）：降級後沒跳卡就被拒的動作（一開始就降級的、審查員放行後才降級的）不進核准卡統計，所以看統計算不出降級擋了多少次；要看時再加一個沒跳卡就擋的代碼。
- 子代理派出時，父一輪有人在場卻讀不到時鐘（不該發生，有 AST 守衛）時，給它一個已降級的時鐘（`clock_for_subagent`），不給 None。
- 測試不 patch 時間，改把時鐘的最後一次操作往回撥（`tests/support/presence.py`）：一輪的時間上限（原本 1 小時，ADR-0372 起 12 小時）從串流開始時間算，把時間往前 patch 太多會把串流收掉。
- 之後另開「繼續」入口（A2）時要照放時鐘：`tests/unit/test_presence_clock_security.py` 的 AST 守衛擋漏放的（下標、屬性、關鍵字參數、字典、`setdefault`、`setattr` 幾種寫法都認得）。
## 2026-12-22 修訂（[ADR-0370](0370-card-waits-for-owner.md)）
- 決定 3 的 `left` 由 C4 做完：`stream_buffer_service.note_owner_left` 與 `POST /ui/sessions/{id}/presence/leave`，按了這一輪立刻降級、不重新計時。已知限制「我先離開等 C4」已完成。
- 降級的說法改成兩種原因都通（你先離開了，或超過 1 小時沒有操作）：模型的錯誤、小提示、卡片徽章、工具紀錄、統計與 50 輪用完那句。原因碼不變。

## 2026-12-23 修訂（[ADR-0374](0374-away-permit-and-waiting-list.md)）

- 降級之後被擋下的動作（包括沒跳卡就被拒的）記進對話的「等你回來」清單，只有對話主人看得到。判斷與給模型的字不變；核准卡統計照舊只記收回的卡。

離開許可（D4a-2，預設關）是降級後唯一的例外：主人離開前開了許可時，那一輪在許可的專案裡的終端指令照樣送審，放行才跑；工具輪照許可的輪數，不是 50。`attended_now`、`turn_lapsed`、`commands_attended` 都不改，其他要人核准的動作照樣拒絕。`TurnPresence` 多一個 `reset_breaker` 旗標，只有照許可做事時才看。有許可時，終端執行前重算也把模式再封頂一次。

## 2026-12-25 修訂（[ADR-0379](0379-yolo-chains-same-as-one-by-one.md)）

- YOLO 裡和一句一句分開下一樣的串接，在場時直接跑；滿 1 小時沒操作或按「我先離開」就不適用，照降級的規則。在不在場只在一整條開始時看一次：開始之後你才離開的，那一條會做完（單一指令本來也是這樣），停止鍵與時間上限照舊管整條。

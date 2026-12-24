# ADR-0354：審查員的熔斷跟著「這一輪」走，Manual 下內部記帳不跳卡

- 狀態：✅ 已接受（PR-1：熔斷與免卡；PR-2 送審統計與卡上的中文寫在 [ADR-0355](0355-approval-card-stats.md)）。
- 日期：2026-12-10
- 決策者：維護者。
  - 12/10 15:29 第 204 項回「204 甲」：先做第一批（熔斷有出口、Manual 下內部記帳免卡、送審統計），同意改禁令 70 第 ⑤ 點與熔斷的設計。
  - 12/10 18:40 第 206 項回甲：核准第一批計畫第 5 版（計畫審查 4 輪；第 2、3 輪不收斂，交新上下文做根因分析後改寫）。
- 相關：
  - [ADR-0246](0246-model-layer-stage-2b-2c.md)：本 ADR 取代它 P7 的「同一對話、重開才歸零」，並在 Manual 決策表加一個例外。
  - [ADR-0333](0333-subagent-project-commands.md)：本 ADR 取代它「子代理和派它的對話合算」。
  - [ADR-0343](0343-task-list-per-conversation.md)：任務清單每段對話一張。
- 影響範圍：ToukaProxy `services/auto_reviewer.py`（`BreakerCell`、`BreakerScope`、`ReviewBreaker`、`breaker_cell_for`、`CommandReviewer`）、`services/tool_executor.py`、`services/parent_turn.py`（`review_should_stop`）、`tools/subagent_tools.py`、`tools/mission_tools.py`、`services/review/evidence.py`、`routers/proxy.py`、`utils/presence.py`（`breaker_kind`、`attended_turn`）、`models/safety.py`（`MANUAL_NO_CARD_ACTIONS`）、新 `utils/task_list_bookkeeping.py`；`e2e-real/task-list.spec.ts`。

## 背景

12/08～12/10 彩排的 26 張核准卡有 21 張沒有必要（`.toukadev/progress/game-rehearsal.md` 第 29 條）。不放寬審查員判斷就能直接少掉的有兩類：

- 熔斷後全部轉人（8 張）：同一對話被擋連續 3 次或累計 20 次，之後只有重開 Touka 才解除；人在卡上按核准也不會恢復。子代理被擋也算在派它的對話上，所以子代理多被擋幾次，主對話就跟著熔斷。
- Manual 下任務清單的進度更新（7 張）：只改這段對話自己的清單，也要人按卡。

三家工具的對照（`.toukadev/tmp/auto-review-research/reports/AI 程式代理 自動核准 機制比較.md`）也都讓人的核准成為熔斷的出口。

## 決定

### A. 熔斷跟著「這一輪」走

1. **一格、一份、一張表**：
   - `BreakerCell`：連續被擋、累計被擋，和這一格的鎖。`tripped_code()` 回 `p7_breaker_total`（累計 20 次）、`p7_breaker`（連續 3 次）或 None，兩個都到時回累計（累計按核准不會解除，卡上不能寫成「核准就恢復」）；`record(blocked)`；`human_approved()` 只把連續歸零。
   - `BreakerScope`：`main`（主對話）與 `subagents`（它派的子代理合算）兩格。`copy`、`deepcopy` 回傳自己，所以 ctx 被複製時（群聊成員、子代理）共用同一份。
   - `ReviewBreaker`：只給沒人在場的執行用，全行程只有一份（模組層級的 `auto_reviewer.unattended_breakers`；`AutoReviewer` 本身不持有計數，換掉審查員物件也碰不到），鍵是 `session:{對話}`，值是 `BreakerScope`，上限 `MAX_TRACKED_UNATTENDED`（4,096），超過淘汰最舊的；在用的人手上握著物件照用，被淘汰等於那段對話下次是新的（和以前一樣）。
2. **這一次算在哪一格**（`utils/presence.breaker_kind`，純函式；`auto_reviewer.breaker_cell_for` 取格）：
   - **有人在場的聊天那一輪**（`attended_turn`：有人在場、有這一輪的回覆串流、有人類主體）：聊天端點建請求 ctx 時就放一份（`routers/proxy._apply_chat_request_context`，`TURN_BREAKER_SCOPE`），用 `main`。每個請求的 ctx 是新的一份，所以每一輪各算各的。
   - **子代理**：派出時（`subagent_tools._mark_subagent_run`）把派它那一方的 scope 寫進子代理 ctx（`PARENT_BREAKER_SCOPE`；父 ctx 還沒有就先建在父 ctx 上），子代理一律用 `subagents`。拿不到就轉人、不送審（`p7_no_parent_turn`）。先判子代理，從父 ctx 複製來的串流與人類主體欄位不會讓它算成有人在場。
   - **沒人在場的執行**（心跳、重新觸發、SNS、派工、debug、計分卡）：第一次送審時取一次、存進這次執行自己的 ctx（`RUN_BREAKER_SCOPE`）：有對話的從表裡取，所以同一段對話的多個脈衝、多次喚醒共用一份、重開才歸零；沒有對話的每次執行一份新的（不跨次累積）。子代理的臨時身分不進表。共用的 `app.state.context` 不寫入（它不會交給執行器）。
   - 聊天請求沒有串流或沒有人類主體（例如靈魂 token 的請求）算沒人在場，走表。
3. **一次一個**：`_decide` 裡沒人在場、沒設定、沒接線這些提早返回在鎖外、不計數；之後整段握著那一格的鎖，順序是：
   1. 已經按了停止，或這一輪已經結束（`parent_turn.review_should_stop`：有人在場那一格看自己的串流還在不在；窄開關的子代理看派它的那一輪）→ 回 `stopped`、不計數、不問模型。這是鎖裡當下才呼叫的函式，排隊中才按的停止也看得到。執行器收到 `stopped` 不跳卡（跳了也會馬上被停止收掉），直接回已停止（`approval_flow.turn_stopped_error`〔2026-12-16 改名，ADR-0318〕，原因碼 `stopped_by_user`，和 hook 等待中被停止相同；不算被拒、不發 PermissionDenied、不另外提示攔截）。以前 Auto 審查的路不看停止旗標，對話已按停止時審查員放行的工具照樣執行；現在和跳卡的路一致。互審驗證指令那條路一樣：`policy_command_gate` 收到 `stopped` 回 `STOPPED_BEFORE_REVIEW`、不問人，review loop 回給代理人的原因也是 `stopped_by_user`。子代理收到的建議照政策那條路（交回派它的主代理）。這一輪只是結束（串流不在、派子代理的那一輪結束）、使用者沒按停止時，也用同一個原因碼、不發 PermissionDenied；稽核記成 `REVIEW_ESCALATE`、碼 `stopped`，但其實沒有轉人，PR-2 的統計要看碼、不看判決。`_emit_held` 遇到 `stopped_by_user` 一律不發攔截提示，所以 PermissionRequest hook 等待中被停止也不再出現「待審批攔截」。
   2. 門檻到了 → 轉人（不問模型）。
   3. 參數太大 → 照舊轉人、不計數。
   4. 問模型、做專案規則檢查，整段有總時限 2×(`timeout_s`＋5) 秒；逾時與取消以外的任何例外都記成被擋（`failed:timeout`、`failed:reviewer_error`）；真正的取消不記帳。
   5. 拿到最後判決後立刻記帳（中間沒有 await）。
   - 等這一格的鎖超過 `MAX_BREAKER_WAIT_SECONDS`（300 秒）就轉人、不計數（`busy`；子代理那邊等於拒絕）。最壞情況：一次審查最多握鎖 2×(120＋5)＝250 秒（`timeout_s` 上限 120），所以排隊的最多等 300 秒就有答案。
   - 鎖裡沒有任何事會等人或再送審（審批卡在 `_decide` 外面），不會卡死。排隊時送一個 `touka_status`（`waiting_review: 工具名`）。
   - 這也補上一個本來就有的漏洞：同一則回覆裡同時送出的多個動作，以前能在門檻前一起溜過去。代價是同一則回覆裡有 N 個要審的動作時，等待大約 N 倍（只影響要送審的動作；PR-2 的統計可以量）。
4. **人核准就解除，只清連續**：
   - 統一核准卡：最終 `approved`（已經過隔離確認），而且這張卡是審查員轉人或熔斷造成的（有審查結果、不是底線），才呼叫 `human_approved()`（`tool_executor._clear_consecutive_blocks`）。底線（HUMAN_ONLY）、hook 要求的、Manual 的卡核准時不動計數；被拒、逾時、停止都不動。
   - 互審驗證的卡：`CommandReviewer` 改成 Protocol，多一個 `human_approved()`；`evidence.policy_command_gate` 在「審查員轉人＋人核准」時呼叫。
   - 只清有人在場那一輪的 `main`：心跳、靈魂 token 的請求這些走表的，核准不清它（不能用人工清掉心跳的計數）。
   - 累計熔斷（`p7_breaker_total`）按核准不會解除，免得代理人叫人按一張無害的卡就能一直重來。
5. **門檻不變**：連續 3 次、累計 20 次；只在行程記憶體、從不落地。照實寫：每一輪主對話最多被擋 20 次，它派的子代理合計另外 20 次；再多派子代理也不會再增加。
6. （2026-12-15 修訂（[ADR-0356](0356-auto-review-attended-project-turns.md)）：多一個碼 `interjected`——用新標準判了放行、但審查期間人又開口所以轉人；它和新標準審查中被停止的都不記進計數，人核准那張卡照舊把連續歸零。再加一個 `scope_changed`（[ADR-0357](0357-sent-message-records.md)）：審查期間這段對話的專案或它的資料夾換了，處理方式相同。）**原因碼**：連續 `p7_breaker`、累計 `p7_breaker_total`、子代理找不到那一輪 `p7_no_parent_turn`、排隊太久 `busy`、排隊中停止 `stopped`。給代理人看的英文維持中性；PR-2 依碼顯示不同的中文。

### B. Manual 下內部記帳不跳卡

1. 程式常數 `models/safety.MANUAL_NO_CARD_ACTIONS`＝`mission_tools` 的 `update_status`、`add_tasks`、`edit_task`、`remove_task`；設定檔加不進別的工具。
2. 執行器在 PolicyContext 的 environment 放兩個鍵：
   - `attended_turn`：和 A.2 同一個判斷。
   - `own_task_list`：只在 Manual＋有人在場＋四個動作之一時才算。參數要是自己的清單（`utils/task_list_bookkeeping.own_task_list_bookkeeping`：`target_agent_id` 沒給、空字串或自己；和 `MissionManager._resolve_target_agent_id` 一致、測試釘住；加步驟帶了 `verification_cmd`、`review_required`、`review_risk` 任一個鍵〔值是什麼都算〕或 `tasks` 型別不對就不算），而且這段對話的清單查得到（`mission_conversation.board_conversation` 不是 None；查詢出錯也不算）。對不上對話、會寫到不屬於任何對話的那張時照舊跳卡。
3. `_evaluate_rules` 的 Manual 分支前，下面全部成立才 `ALLOW`（理由 `manual_own_task_list`）：原生工具呼叫（沒有 MCP 伺服器）、在名單裡、算出來是 safe（設定檔調成 dangerous 就照設定）、`attended_turn is True`、`own_task_list is True`。黑名單、子代理、只能看的子代理在這之前就擋；底線在 `evaluate()` 裡之後才套，所以碰到底線仍是 HUMAN_ONLY。
4. 沒人在場的 Manual（例如 Manual 心跳）照舊拒絕，不放寬。建立清單、收尾、請人審查、改別人的清單照舊跳卡。看板的狀態機（禁令 29～31）、考卷鎖、審查關卡由 `MissionManager` 照舊把關。
5. 副作用和按卡核准後一樣：TaskCreated／TaskCompleted 只通知的 hook、continuity 事件、檔案放不下時清掉其他對話 30 天以上沒做完的清單。PreToolUse hook 仍能要求人核准，是管理員把卡加回來的方法。不跳卡就不會跑 PermissionRequest hook，也不會發「有卡在等你」的通知（和 hook 本來「要跳卡之前才問」的語意一致）；要擋或要卡請用 PreToolUse hook。

## 取代與修訂

- **ADR-0246 P7**（第 231 行）：「同一對話（沒有 session 用 request id）……重啟歸零」改成本 ADR 的 A；決策表 Manual 的 safe 欄多一個例外（B）。
- **ADR-0333**（第 71、100 行）：「窄開關的子代理用 `parent_session_id`，和派它的對話合併計算」改成「算在派它那一輪的子代理那一格，同一輪的子代理合算，不拖累主對話」。開了 `headless_terminal` 的非窄開關子代理也算進同一格（以前它們走不到熔斷）。
- `docs/rules/proxy.md`：Manual 那句加例外；§2 窄開關那句「擋下次數算在派它的靈魂與對話上」改成「算在派它的那一輪（同一輪的子代理合算）」。禁令 70 第 ⑤ 點文字不變。

## 風險

熔斷變鬆，代理人被擋後可以多試幾次。擋法：每一輪仍是連續 3 次、累計 20 次；按核准不清累計；子代理合算；沒人在場的維持重開才歸零；同一輪的審查一個一個問；審查員本身的判斷與底線（F1～F8）完全不變。

### 已知限制

- **「一輪」比「人打一則字」寬**：一輪＝每一則帶人類主體的串流聊天請求。成品框點擊送出的固定句（ADR-0348 B2，每分鐘最多 3 則、連續 5 則沒打字就關，只開在 Manual／Auto 的家對話）、插話在回合結束時自動送出的那一則、用人類 token 串流打聊天端點的外部客戶端或腳本，每一則都是新的一輪，各自拿到新的「主對話 20＋子代理 20」。Manual 免卡在這些請求也算有人在場。人在場、看得到卡，仍符合核准的「你送下一則訊息就重新算」；伺服器分辨不出是不是人在打字。
- **沒人在場的表項在送審前就建**：執行器在審查員的「沒人在場不送審」提早返回之前就取格，沒送審的執行也會在表裡佔一項（LRU）。表的淘汰本來就有；有人在場的對話已經不進表，整體寫入比以前少。
- **只算單一行程**：計數在行程記憶體；多個 worker 各算各的（本來就這樣）。

## 驗證

- 新測試：`tests/unit/test_review_breaker_turns.py`（哪一格、熔斷與出口、一次一個、壽命）、`tests/unit/test_review_breaker_executor.py`（執行器真路徑：核准熔斷的卡就解除、被拒與底線的卡不解除、串流不在或停止時不問模型、Manual 記帳不跳卡）、`tests/unit/test_manual_task_list_bookkeeping.py`（名單、參數、政策、執行器）。
- 「不放寬總表」`tests/unit/test_auth_mode_not_wider_security.py`：恰好多一格 `(ReadOnly→Manual, 任務清單記帳, 有人在場)`；沒人在場、不是自己的清單不放寬。
- 翻轉的既有測試：`test_subagent_project_commands_security.py`（子代理和主對話不再合算）、`test_auto_reviewer_security.py`（表改成只給沒人在場的執行、累計熔斷改用 `p7_breaker_total`）、`test_auto_review_execution_security.py`（計數的 API 與鍵都改了；互審核准後通知）。
- 實際驗證：`e2e-real/task-list.spec.ts`「Manual：建清單照舊要按卡，這段對話自己清單的進度更新不跳卡」。

## 2026-12-22 修訂（[ADR-0366](0366-presence-lapse.md)）

- 擋下計數用哪一格不變：降級後照舊用同一格。預設設定下降級後終端送審直接回 headless、不經過計數；`headless_terminal` 打開時照舊累計。
- Manual 改這段對話自己任務清單的四個記帳動作：降級後照舊免卡（條件看的是「有人在場的聊天那一輪」，不看最後一次操作）。

## 2026-12-23 修訂（[ADR-0374](0374-away-permit-and-waiting-list.md)）

「人核准就清掉連續次數」多一種：開離開許可算一次人核准，只清連續、不清累計。按「我先離開」時立旗標，照許可做事時才用掉；你回來過就作廢。照許可做事時又被連續擋下 3 次或累計到 20 次，這一輪就收尾，因為沒有人能按卡。沒開許可時，計數與結果都不變。

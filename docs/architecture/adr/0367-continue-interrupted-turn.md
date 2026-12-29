# ADR-0367：被打斷的那一輪看得到、可以「繼續」

- 狀態：✅ 已實作（第二批 A2；amended by [ADR-0372](0372-turn-limits-and-spend-cap.md)：系統結束的一輪〔12 小時、花費上限、緩衝滿、本人失去存取〕也能「繼續」，節點多 `endedBy`；心跳那則花到上限停下的也可以；amended by [ADR-0386](0386-chat-sends-only-the-new-message.md)：歷史改由伺服器從存檔組，其他仍由前端帶）
- 日期：2026-12-22
- 決策者：維護者（總覽板第 290 項核准第二批計畫，A2 照附錄「被打斷的回合看得到、可以『繼續』」；「290 全部照建議」）
- 修訂：[ADR-0364](0364-turn-checkpoints.md)（A2 項目完成；`/stats` 可見性那條已知限制解除）；[ADR-0357](0357-sent-message-records.md)（伺服器寫的繼續提示永遠沒有送出紀錄）；[ADR-0356](0356-auto-review-attended-project-turns.md)（「繼續」那一輪不適用）；[ADR-0246](0246-model-layer-stage-2b-2c.md)（原意來源多一列、模式來源補一句）
- 相關：[ADR-0353](0353-local-helper-runs-programs.md)（本機「人話」）、[ADR-0295](0295-real-e2e-verification.md)（實際驗證）、[ADR-0036](0036-unified-round-count-ssot.md)（回合數）；禁令 16、25、27、44、45、58、61、63
- 影響範圍：ToukaProxy 新 `routers/ui_continue.py`；`utils/interrupted_turn.py`（`CONTINUE_*`、`continuable`、`is_continue_prompt`、`continue_turn_intent`）、`utils/async_db.py`（`SessionSnapshot.continued`、`admit_ui_stream`、`continue_interrupted_turn`）、`models/session_persistence.py`（`ContinueTurnRequest`／`Response`）、`services/dispatcher.py`（`_mark_continue_turn`）、`services/attended_review.py`（`full_intent`）、`services/turn_checkpoints.py`（`interrupted_turns_for` 改 async、查存取）、`routers/stats.py`、`utils/step_up_routes.py`、`main.py`。ToukaChat 新 `components/chat/InterruptedTurnNotice.tsx`、`components/chat/BranchSwitcher.tsx`（從 `MessageItem` 搬出來共用）、`hooks/useContinueTurn.ts`、`lib/chat/interruptedTurn.ts`；`MessageItem`、`ChatArea`、`ChatProvider`（`handleContinue`）、`useChatStream`、`useSystemMonitoring`、`InterruptedRunsNotice`、`SystemMonitoringView`、`tree_history.ts`、`lib/types.ts`。測試設施：`tests/smoke/lib/sandbox_env.py`（`root`／`resume`）、`tests/e2e/serve_real_backend.py`、`ToukaChat/e2e-real/lib/backend.ts`（`restart`）、`lib/fake_model.ts`（`/_backend/restart`、`/_backend/restart/state`）。

## 背景

ADR-0364 讓 Touka 重開時做到一半的一輪合併回對話（`generationFailed`＋`interrupted`），但畫面只標「回覆失敗」，`/stats` 的 `kind: "turn"` 前端也先濾掉；要接著做只能自己打字叫靈魂繼續。計畫要一個「繼續」按鈕：伺服器替你送一則系統提示，不算你親口說的話，照一般標準審。

## 決定

### 1. 兩段：端點只寫提示，那一輪照一般網頁串流

1. 畫面先讀一次存檔（清單沒有版本），確認這則能繼續，呼叫 `POST /v1/ui/sessions/{id}/continue`（`{revision, interrupted_node_id}`，`extra=forbid`：帶 `auth_level`、`content` 等欄位一律 `VALIDATION_ERROR`）。
2. 伺服器在對話鎖裡、一個 `BEGIN IMMEDIATE` 交易內：
   - 驗身分：人類、而且是對話主人本人（`owner_user_id`）。擁有權先判，不給版本對不對的提示；代理身分、admin／Owner 的 X-Agent-ID 代打、靈魂 token、DebugAgent、管理員在別人的對話都 403。〔ADR-0372：`owner_user_id` 是空的時，改看綁的靈魂在不在請求者的 `owned_agents`；只有管理員身分不算。〕
   - 驗基底：版本相符、目前節點就是被打斷那則、它底下沒有任何節點（`childrenIds` 和反查 `parentId` 都看）、不是群聊（綁的是 ToukaGroup 或那則是群聊寫的），否則 409；舊家回唯讀（409）。
   - 在被打斷那則底下接一則 user 節點：`name="System"`、`origin="continue"`、內容是固定常數 `CONTINUE_PROMPT`（開頭 `【系統】`：從停下的地方接著做；結果不明的步驟先確認有沒有做過；標「沒有執行（這一輪停下時還在等核准）」的步驟沒有跑過，需要的話重新提出，會再要核准；被拒絕的不要再提；背景指令和子代理先查再重做。不寫死「重開」，之後別的原因停下也用同一段字；用整句是因為工具紀錄裡「沒有執行」還有被拒絕、已取消、核准逾時幾種）。`currentId` 指向它。`_check_session_write` 照擋已經不能驅動這個靈魂的主人（403 原樣傳出）。
   - 不記成網頁存檔（不會被當成他剛打的字）、不建存檔點、不記開口。
3. 畫面再讀一次存檔，照「重新產生沿用 user 節點」的路送一般的 `/v1/chat/completions`（`reuseUserId`＋`origin: 'continue'`，不帶 `typed`）。重讀的存檔裡，目前位置要是提示那則、底下還沒有東西才送。用**這段對話綁的靈魂**，不看模型選單、不換綁：被打斷的事由原本的靈魂做完；選單選了別的靈魂，下一則打字才換。所以有人在場、照這段對話現在的模式（ToolLayer 讀對話設定）、走 `proxy.py` 的時鐘。

為什麼不讓伺服器自己開串流：網頁請求的歷史、模型、技能、思考強度、MCP 開關由前端帶，歷史由前端 `buildApiHistory` 組（插話標註、工具紀錄、失敗記號、成品預覽）；伺服器重做一份容易和前端不一致。〔ADR-0386：歷史改由伺服器從存檔組，和前端讀同一份案例檔比對；模型、技能、思考強度、MCP 開關仍由前端帶，所以照舊由畫面送。〕提示存成 user 節點：`is_ui_turn_base`、存檔點的 `user_parent_id`、`restoreAssistantNode` 與角色交替都需要（和心跳補的「請繼續」同一種做法）。

### 2. 不算你親口說的話

- `admit_ui_stream` 在交易裡用 `is_continue_prompt` 認出這一輪那則（內容一字不差、`name`、`origin`、父節點是被打斷的回覆）：先清掉 admission 的 `typed`／`edited_from` 再寫送出紀錄，所以**一律沒有紀錄**；快照 `continued=True`、`sent=None`。
- 沒有紀錄的一輪照現行規則（ADR-0357）記 `note_spoke`：模型看到的請求本文是瀏覽器組的，伺服器不核對它和存檔一致，「存檔裡的提示是常數」不代表模型看到的也是（ADR-0386 之後，前面的歷史來自存檔，這一則的字仍是瀏覽器送的，結論不變）。代價：按過「繼續」後，之前的話不能再拿來建**新的**長期授權；已有的授權不受影響。
- 偽造分析：瀏覽器也能自己存一則長得一樣的節點（父節點的 `interrupted` 也能自己標）。認成提示的效果：原意改從存檔取（§3，只有最後一則）、不用寬鬆標準與本機人話、不寫送出紀錄、照記 `note_spoke`，沒有一項放寬。那則本來就有送出紀錄（瀏覽器把說過的話改成提示的樣子）也一樣：紀錄留著，這一輪的 `sent` 是 None。字不一樣就是一般的一輪。

### 3. 原意與審查標準

- dispatcher 在 admit 之後（producer 開始之前）把 `ctx["user_intent"]` 換成 `retrigger_intent(存檔的線性路徑)`：最後一則人話（不含提示與心跳 nudge），來源 `retrigger_last_human`；請求本文的原意被蓋掉。ctx 標 `CONTINUE_TURN_KEY`。
  - 和一般網頁那一輪的 `chat_intent` 不是單純變窄：`retrigger_intent` 把心跳的初始提示（`【目前系統時間：` 開頭，排程擁有者寫的）也當成人類指示，取提示本文；`chat_intent` 會排除它。所以在心跳提示上按重新產生、那一輪又被打斷再按「繼續」時，審查員看的是排程的提示。這是計畫指定的做法，和「重新觸發」同一套。日後靈魂能自己排程（D3）時，這句會變成靈魂寫的，做 D3 的時候要在這裡排除。
- `attended_review.full_intent` 看到這個旗標回 None（`sent=None` 本來就是 None，這裡再擋一次）：ADR-0356 的寬鬆標準與 ADR-0353 的本機人話都不用，照一般標準審。
- `own_web_turn` **不動**：它也決定本機小幫手能不能用；放在那裡的話工具照樣列出、執行時卻被當成不是本人那一輪而拒絕。照現狀，本機指令在 Auto 下拿不到人話，就只有人能核准。

### 4. 其他

- 本人驗證等級和送聊天同級（`step_up_routes._ACTION` 的 `ui_continue.continue_interrupted_turn`）。
- 端點掛 `require_authenticated`（Guard #24）；錯誤經 `ToukaException` 與 `{persistence}`，不用 `HTTPException(detail=...)`。
- `/stats` 的 `kind: "turn"`：`interrupted_turns_for` 改成 async，逐筆查 `session_binding`：對話已刪就從記憶體清掉、不列；請求者已經不能存取（`can_access_session`）或讀不到時不列（讀不到不放寬）。解除 ADR-0364 已知限制最後一條。
- 回合數照禁令 27 現行 SSOT（只看角色）：被打斷那則一輪，提示＋接著的回覆再一輪（`test_rounds_after_continue` 釘住）。這和計畫附錄 §3 第 6 條「『繼續』的提示照 §3 不算一輪」不同：三處 SSOT 只跳過非 user／assistant 的角色，提示是 user 角色，心跳補的「請繼續」（同樣是 user 角色）現在也算一輪；要照計畫，三處 SSOT 都得跳過 `name="System"` 的 user 節點，會連帶改心跳的算法，不在本 PR 範圍。主代理 2026-12-22 確認照現行（計畫附錄 §3 第 6 條同日補更正）：「繼續」的提示和心跳補的提示同一種算法，回合數規則不在 A2 改。
- 畫面：被打斷那則上方顯示「Touka 重開，這一輪做到一半」、結果不明的步驟、「繼續」（能繼續、不是群聊、不是舊家、沒在送出時才有）與「也可以直接打字」，不再另標「回覆失敗」；提示那則畫成一行小字「已按『繼續』」、不給編輯，那一輪沒開始時旁邊有「繼續」可以再按；直接打字時接在被打斷那則底下（`typedParentOf`），之後兩支之間用提示那則旁邊的分支切換來回。重開時還在等核准的步驟（`notRun`）不列進「可能做了」，也不畫核准卡。側欄「上次未完成」列互動回合，按「開啟對話」切過去。
- 實際驗證：`restart-continue.spec.ts` 在同一個沙盒重開後端（`enable_smoke_sandbox(root=, resume=)`：沙盒改由 harness 建、harness 清；重開不再洗設定）。假模型的 `/_backend/restart` 讓測試行程請 global setup 重開，馬上回答，再輪詢 `/_backend/restart/state`（重開最久約 370 秒，比 fetch 等回應標頭的 300 秒久）。

## 已知限制

- 第二步（送出）沒送成時提示會懸空；畫面在那則旁邊給「繼續」再按，直接打字接在被打斷那則底下。
- 「第二個分頁拿到 409」只對端點那一步成立。提示懸空時從旁邊的「繼續」再按，是直接沿用那則送出（`reuseUserId`）、不經端點；畫面先問別處有沒有正在跑的一輪（有就接上），沒有的話再重讀存檔確認還是懸空才送，所以查得到狀態時，舊分頁不會重做別處做完或正在做的一輪。查不到狀態、或查到在跑卻接不上時照樣往下（存檔還懸空就送）：別處那一輪還在跑會被取代，已經存好的由保存時的版本比對擋下覆寫。另一個剩下的情況是兩個分頁幾乎同時按：兩次確認都過，兩次 admit 也都會通過，後一個取代前一個串流。這和現在的「重新產生」一樣，不是新的開始一輪的路；管理員在別人的對話裡也一樣（端點 403，重新產生本來就能按）。
- UserPromptSubmit hook 看到的是提示文字。
- 只限網頁；VS Code 舊路徑與 SNS 沒有存檔點，也沒有「繼續」。
- ~~擁有者是 None 的舊對話按不了。~~ [ADR-0372](0372-turn-limits-and-spend-cap.md) 起，沒有主人的對話（心跳自己建的家與頻道、舊對話）由綁的靈魂的主人按；沒綁靈魂的照舊按不了。
- 管理員在別人的對話裡看得到按鈕但會 403（前端不知道對話主人）；他照樣可以打字。
- 名單和按鈕看的人不同：側欄「上次沒做完的事」列給**那一輪的請求者**，「繼續」只給**對話主人**。管理員在別人的對話裡開的那一輪被打斷時，名單列給管理員（按「繼續」會 403），對話主人的名單沒有，但打開那段對話看得到標示、按得了。
- 「可能做了」的清單只列工具名，同名的兩步（例如兩次 `exec_command`）看起來一樣；參數看下面那則回覆的工具步驟。
- 按過「繼續」後，之前的話不能再拿來建新的長期授權（`note_spoke`）；已有的授權不受影響。
- 實際驗證裡被打斷那一步是做完的工具（假模型扣住的是下一次呼叫），「結果不明」的列表由 Vitest 釘住。

## 測試

- `tests/unit/test_continue_turn.py`：接提示（欄位一字不差、父節點 `childrenIds`、版本、`updatedAt`）、基底不對 409、按兩次與同時兩次、不寫送出紀錄但記開口、瀏覽器自己存的提示沒有紀錄（改壞驗證的靶）、把已經有紀錄的一則改成提示也沒有狀態、字不同就是一般的一輪、提示要接在被打斷的回覆底下、群聊、原意來源、一般的一輪不換原意、不套寬鬆標準（手動塞 `SentState` 也一樣）、`own_web_turn` 不變、「繼續」那一輪自己有存檔點可以再合併、回合數、提示文字寫了兩種沒做完的步驟怎麼處理。
- `tests/unit/test_continue_turn_security.py`：路由登記、主人成功、沒登入就拒絕（樹不變）、非主人／管理員／代理身分 403、非主人帶錯版本仍 403、主人失去靈魂 403、多帶欄位 422、不升級模式、錯版本與第二次 409、群聊 409、不存在 404、提交不明 503。
- 既有：`test_old_home_gates.py`（舊家）、`test_hook_config_change_security.py`、`test_step_up_route_levels.py`、`test_system_speaker_contract.py`（`CONTINUE_ORIGIN` 雙端）、`test_turn_checkpoints*.py`（await）、`test_interrupted_runs_stats.py`（刪除、失去存取、讀不到）、`test_smoke_sandbox_governance.py`（`root`／`resume`；「在暫存外」用假的系統暫存、存在而且名字對的資料夾）；`test_step_up_route_levels.py` 多這條路由的等級。
- Vitest：`interruptedTurn.test.ts`、`useContinueTurn.test.ts`、`InterruptedTurnNotice.test.tsx`、`ChatProvider.continue.test.tsx`（含懸空時重讀已有回覆、別處正在跑都不送，用對話綁的靈魂）、`useChatStream.appendPoint.test.tsx`（懸空時打字接在被打斷那則）、`InterruptedRunsNotice.test.tsx`、`SystemMonitoringView.test.tsx`、`useSystemMonitoring.test.ts`、`stream_tree.test.ts`（接回時父節點是提示那則）。
- e2e-real：`restart-continue.spec.ts`。

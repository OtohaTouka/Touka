# ADR-NNNN：還在做的一輪沒有 1 小時牆、系統結束寫出原因、一輪的花費上限

- 狀態：✅ 已實作（第二批 B1b；接在 A2〔ADR-0367〕、A4〔ADR-0368〕、B4〔ADR-0369〕之後）
- 編號：commit 時配給，NNNN 是佔位
- 日期：2026-12-23
- 決策者：維護者（總覽板第 290 項「全部照建議」核准第二批計畫第 6 版）；細節與兩項追加（決定 8、9）由主代理定案
- 修訂：[ADR-0081](0081-resumable-stream-cursor-buffer.md)（孤兒保險改成看工作還在不在、保活行不存、位元組上限、終態在存檔後送）；[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)、[ADR-0364](0364-turn-checkpoints.md)（對話在別處被改過而基底還在時再存一次；系統結束改回 saved、插話保留）；[ADR-0248](0248-model-layer-stage-3b.md) D3（一次模型回應最長 1,800 秒）；[ADR-0254](0254-iso-c1-small-fixes-and-execution-gaps.md)（純文字截斷有提示）；[ADR-0146](0146-tool-round-budget.md)（一輪花費上限和工具輪並列，停下時不做最後總結）；[ADR-0244](0244-model-layer-stage-1b.md)（旁路呼叫同時記進這一輪）；[ADR-0319](0319-tool-records-carried-into-next-turn.md)（步驟滿了留最近的、停下的那則先寫最後 6 步）；[ADR-0322](0322-who-said-it-and-which-conversation.md)（小提示滿了時整回合的種類都進得去）；[ADR-0366](0366-presence-lapse.md)（牆已拆，降級看得到效果）；[ADR-0367](0367-continue-interrupted-turn.md)（`endedBy`；心跳停下的那則也能「繼續」，沒有主人的對話看靈魂是誰的）；[ADR-0323](0323-group-heartbeat-home-tool-results.md)（心跳遇到對話忙時略過）；[ADR-0363](0363-soul-basic-tools.md) 第 2 節（失去存取時連正在跑的那一輪也停）
- 影響範圍：ToukaProxy 新 `services/turn_spend.py`；`services/stream_buffer_service.py`、`dispatcher.py`、`turn_checkpoints.py`、`auth_service.py`、`autonomy.py`、`completion.py`、`compactor.py`、`tool_executor.py`、`continuity_events.py`、`dispatchers/group.py`、`handlers/react_core.py`、`handlers/adapters/{retry,stream_timeout,usage}.py`、`routers/{autonomy,heartbeat}.py`、`tools/subagent_tools.py`、`utils/{interrupted_turn,progress_events,tool_records,tool_step_collector,turn_notices}.py`、`models/autonomy.py`、`utils/async_db.py`（`_owned_by`）、`services/running_commands.py`（`lost_since`）、`config/errors.json.example`（`SESSION_TURN_RUNNING`）；ToukaChat 面板、設定卡、花費顯示、工具紀錄

## 背景

- 串流緩衝把滿 1 小時的一輪一律當成孤兒收掉。等人按卡、跑長測試、等子代理都會撞到；收掉時沒有原因，終態是「不確定」，做過的事不一定存得下來。
- 沒有牆之後，一個跑偏的一輪可以花掉一整天的錢，需要一個預設就開的上限。

## 決定

1. **什麼時候收。** 還在做的一輪只有滿 12 小時（`STREAM_ACTIVE_MAX_SECONDS`）才收；等卡、等指令、等子代理不算卡住。工作已經結束而狀態還是 active、也不在收尾的（真孤兒）直接收。生成一結束就標「收尾中」（`settling_since`），之後不看時間與大小，只看收尾期限 120 秒：做完的回覆不會被標成中斷。
2. **`append` 的順序固定**：先看時間與大小 → 保活行只叫醒訂閱者、不存 → 存這一格 → 到了上限才結束。分頁關著時只有每 5 秒的保活走得到這裡，所以時間要先看；碰到上限的那一格照收，它可能就是等了很久的工具結果。已經由系統結束的一輪再送來的也照收、回 False：producer 自己查狀態時到點（不取消自己），或取消被吞掉，下一格就會停。
3. **系統結束**：先推固定代碼的 `generation_failure`（`turn_time_limit`、`turn_buffer_full`；花費上限由主迴圈送 `turn_spend_cap`），取消 producer，關掉生成，送回合卡片，**存好才送終態**。節點標 `generationFailed`＋`interrupted`＋`endedBy`，步驟標法和 Touka 重開相同，所以「繼續」不用另外判斷。從推原因起這一輪就當成結束（`active_stream_id` 是 None：等著的卡、git 的下一步、子代理的指令都停），但到存好為止仍算忙；這段時間按停止不打斷存檔。前景的終端指令一起收掉（不然按「繼續」後兩個會同時改同一個資料夾），背景指令留著，git 寫入不從中間殺。
4. **對話在別處被改過時再存一次。** 版本比對整列，改標題、切回 Manual 都會讓它對不上。擁有者、靈魂、範圍都沒變，目前位置也還是那則時，接在最新的存檔上再存一次；**仍回「被拒」**：開著的分頁拿到 saved 會用整份對話蓋回去，把剛切的 Manual 又改回去。
5. **步驟留最近的。** 執行過的滿 30 步時丟最舊的已完成步驟，正在跑、等核准的不丟。工具紀錄只有 `interrupted` 的那則改寫法：先詳寫最後 6 步，再一行「較早 N 步」（含沒存下來的）；900 字放不下時從最舊的開始移到「較早」，最後一步一定詳寫，停下時正在跑的才不會被截掉；其他回覆一字不變，提示快取不受影響。
6. **一輪的帳（`TurnSpend`）。** 一輪一個物件，群聊成員與子代理共用。每一筆只記一次，只有兩個記帳點：

   | 花費 | 記帳點 |
   |---|---|
   | 主代理、子代理每一步（含重試放棄、被打斷） | `react_core._RunUsage.add` |
   | 廠商沒回報用量的非串流一步（自訂連線） | `_RunUsage.book_unreported`（估計，不寫用量檔） |
   | 審查員、互審、創建評分、一輪內整理 | `completion._record_usage` → `book_side_call`；沒回報或逾時估一個 |

   旁路拿不到 ctx，靠工具與整理自己的 task 裡綁的 ContextVar；回合結束後的剪裁、換家摘要沒有綁，不記。
7. **花費上限（`autonomy.json` 的 `turn_cap`，預設開、US$5）。** 只在**每次送出前**比對實際花費（含重試與整理）；已經付錢的那一步，工具照跑完。所以每一輪至少前進一步（例外見已知限制）。算不出來的花費（價目表寫了 NaN）當成到了；廠商回報全 0 的用量當成沒回報、另外估一個。不用 `would_exceed` 先擋：它以輸出上限全用滿估，128K 的型號第一、二步就會被擋。心跳每個脈衝一本新帳，碰到上限後剩下的脈衝不跑（再寫一則，停下的那則就不能「繼續」了），結束原因記 `budget`；群聊整輪停。心跳自己建的家與頻道沒有主人（`owner_user_id` 是空的），「繼續」改看這段對話綁的靈魂是不是請求者自己的（`owned_agents`，不看管理員身分）；有主人的對話照舊只限主人。只有人類管理員能改；請求沒帶這段時保留現值；要關掉用 `enabled: false`，金額 0 不合法。
8. **對話忙時心跳略過。** 入口在寫初始提示之前、每個脈衝開始之前各看一次 `is_busy`：忙就略過這一次、不寫進對話、不扣配額，記一筆 `heartbeat_skipped`（`busy`），剩下的脈衝照樣輪到；一個都沒跑到時結束原因是 `busy`。入口回 202 `status: "skipped"`；「重新觸發」是人按的，忙時回 409 `SESSION_TURN_RUNNING`，「上次未完成」那筆留著。心跳結束時的剪裁也不碰正在回覆的對話（禁令 28）：整次都略過的不剪，其他的在剪裁每一步之前再看一次忙不忙。寫進去會移走那一輪的基底，它做過的事就存不進去。D1 之後改成排隊。
9. **失去存取時停掉正在跑的輪。** `AuthService._atomic_users_write` 已經算出誰失去存取（ADR-0363：停用、刪除、登出所有地方、改密碼、登入卡被重用、管理員降級）並叫停他的指令；同一處再叫 `end_turns_soon`：他自己開的輪走決定 3 的收尾（代碼 `turn_signed_out`），背景的子代理跟著停。靈魂不再屬於某個人時，那個靈魂正在跑的輪全部停，和指令同一套（ADR-0363「那個靈魂的全部」；共同擁有者、管理員在那個靈魂開的也停）。還沒開始串流的請求（跑 hook、組上下文、IDE 舊路徑）在建串流之前用指令同一份叫停紀錄比對（`lost_since`，從驗登入卡之前起算），叫停過就 403、不開始。不用停止鍵那條取消：停止時由畫面存檔，被登出的分頁存不了。認的是真正的人（`human_principal_id`），管理員代打也算；別人的不動。
10. **提示。** 純文字寫到輸出上限時給一則 `output_truncated`。小提示滿 50 則時，整回合的種類都擠得進去，只有單一工具的不行。

## 已知限制

- 花費可能超出一步；70 萬 token 的對話在快取失效時，單一步可以到幾美元。並行子代理各可超出一步。旁路不在送出前看這一輪的帳（已付錢那一步的工具還會送審），都照記。
- 非串流讀逾時不計。工具自己直接打廠商、本來就沒記帳的（`research`、MCP、生圖）不算。
- 價目表上沒有的型號照保守價（US$3／15）估，本機免費模型也會到上限：在 `model_pricing.json` 填 0，或把上限關掉。
- 回合結束後還在背景跑的子代理繼續記在原本那輪，也受那輪的上限管。
- 第一步就超過上限、而那一步只派了子代理時，子代理第一次送出就被擋；再按「繼續」會再付一次而沒有進展，要先把上限調高。
- 上限在一輪開始時讀一次：中途調低或打開不影響正在跑的那一輪，要停用停止鍵。
- 12 小時是硬切，正在跑的步驟標「結果不明」。不會主動查這一輪結束了沒的長工具（例如長 MCP 呼叫）最多要等它回來或有人查詢才會收。系統結束不發 `StopFailure` hook（手上沒有 ctx），花費上限會發。
- 模式與身分在一輪開頭固定，效力從最長 1 小時變成最長 12 小時：從 YOLO 切回 Manual 不影響正在跑的那一輪，要立刻停用停止鍵。已經沒在操作的人 1 小時後照 ADR-0366 降級。
- 心跳與「繼續」：脈衝跑到一半有人送出訊息時，兩邊照舊由版本比對擋下其中一個。
- **SNS「在家模式」還沒擋。** 外部平台來訊息時直接寫進家對話、不看對話忙不忙；那一輪的基底被移走，分頁關著的話，它做過的事存不進去（存檔點也刪掉）。以前就這樣，但一輪最久從 1 小時變成 12 小時，比較容易碰到。忙時怎麼回外人是行為決定，和心跳排隊一起在 D1 處理。
- 單次排程（`once`）剛好遇到對話忙就不會再跑：入口回 202，排程端當成已經跑過。心跳紀錄看得到 `busy`；D1 改成排隊。
- 12 小時與「失去存取時停」只管有串流緩衝的（網頁、IDE）：心跳、SNS、直接呼叫 API 的串流都不在內。失去存取之前就已經結束的那一輪，它派的背景子代理會跑到自己的時限。群聊只看是誰開的：成員靈魂換了主人不停整輪，那個成員的指令照 ADR-0363 停。
- 分頁關著時存下的那則有原因、沒有金額（花費事件只送網頁）。
- IDE 舊路徑沒有存檔點，也沒有「繼續」。收尾存檔那幾秒別的分頁送出新訊息，照「被取代」處理，那一輪不存。
- 網路斷一下，那個分頁會停在「不確定」，要重新整理才接得回來；那一輪仍在跑。既有行為。

## 驗證

- `tests/unit/test_stream_buffer_service.py`、`test_turn_checkpoints.py`、`test_long_turn_presence.py`（真的 dispatcher、主迴圈與執行器：61 分鐘降級、「我還在」恢復、12 小時才結束）、`tests/proxy/upstream/test_turn_spend.py`、`tests/unit/test_turn_spend_security.py`、`test_continuity_event_hooks.py`、`test_heartbeat_run_checks.py`。
- 實際驗證 `ToukaChat/e2e-real/turn-limits.spec.ts`：從設定頁把上限調到一步就到，停下的原因、金額與步驟都在，重新整理後還在，調回後按「繼續」做完；純文字截斷有提示。12 小時與緩衝滿只用 pytest 驗。
- 前後端共用黃金案例：`toolRecords.golden.json`（`stopped`）、`turnEndedSteps.golden.json`。

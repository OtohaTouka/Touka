# ADR-0342：回覆的文字和工具照實際順序排

- 狀態：✅ 已實作（chat-readability A2：PR A 對話紀錄照順序、PR B 子代理看得見、PR C 審查員花費）
- 2026-12-22 由 [ADR-0369](0369-in-turn-compaction.md) 修訂：PR C 的花費帳旁邊多一份 `compaction_usage_total`（一輪內整理的花費），每個心跳脈衝與子代理歸零，位置和 `REVIEW_USAGE_CTX` 相同。
- 日期：2026-12-02
- 決策者：維護者（總覽板第 133 項「全部照建議」：A1 先做、A2 寫一頁計畫；第 138 項「全部照建議」：A2 計畫第 2.1 版）
- 相關：[ADR-0319](0319-tool-records-carried-into-next-turn.md)（工具步驟存在回覆節點、下一輪的工具紀錄）、[ADR-0322](0322-who-said-it-and-which-conversation.md)（決定 9 小提示；本 ADR 修訂它的顯示規則）、[ADR-0300](0300-session-activity-sidebar.md)（工作狀態；PR B 修訂 ADR-0300 決定 1，多回還在跑的子代理）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（子代理登記表）、[ADR-0155](0155-handler-drift-fix-batch.md)（Gemini 合成工具編號；PR B 修訂 C5 的編號格式）、[ADR-0122](0122-tool-event-telemetry-envelope.md)（工具事件封套只能加欄位）、[ADR-0013](0013-time-sovereignty-and-api-parity-guards.md)（時間 SSOT）
- 影響範圍：`ToukaProxy/src/utils/text_position.py`（新）、`src/utils/tool_step_collector.py`、`src/utils/tool_events.py`（`tool_result` 的 `tool`、`stamp_finished_at`）、`src/utils/turn_notices.py`（`review_denied`、`PER_TOOL_NOTICE_KINDS`）、`src/utils/tool_records.py`、`src/handlers/react_core.py`、`src/services/tool_executor.py`、`src/services/approval_flow.py`、`src/routers/heartbeat.py`、`src/services/dispatcher.py`、`src/services/sns_gateway.py`、`src/services/scorecard/runner.py`；`ToukaChat/src/lib/chat/streamText.ts`（新）、`src/lib/chat/replyTimeline.ts`（新）、`src/lib/stream_tree.ts`、`src/lib/tree_history.ts`、`src/lib/connections.ts`、`src/lib/chat/turnNotices.ts`、`src/lib/chat/toolRecords.ts`、`src/components/chat/ReplyTimeline.tsx`（新）、`ToolGroupRow.tsx`（新）、`ToolStepTracker.tsx`、`TurnNoticeList.tsx`、`MessageItem.tsx`、`ChatArea.tsx`、`src/lib/providers/StreamRegistryProvider.tsx`；PR B：`ToukaProxy/src/services/subagent_registry.py`、`src/tools/subagent_tools.py`、`src/handlers/adapters/gemini_adapter.py`、`src/services/stream_buffer_service.py`（`same_requester` 公開）、`src/models/session_activity.py`、`src/models/subagent_origin.py`（新）、`src/routers/ui_sessions.py`、`src/routers/stats.py`；`ToukaChat/src/lib/session_activity.ts`、`src/lib/providers/SessionActivityProvider.tsx`、`src/components/chat/RunningSubagentsContext.tsx`（新）、`RunningSubagentsBar.tsx`（新）、`SubagentCard.tsx`（新）、`ToolStepTracker.tsx`、`ToolGroupRow.tsx`、`MessageItem.tsx`、`ChatArea.tsx`、`src/hooks/useSystemMonitoring.ts`、`src/components/sidebar/monitoring/TokenUsage.tsx`；PR C：`ToukaProxy/src/services/auto_reviewer.py`（`ReviewUsage`、`REVIEW_USAGE_CTX`）、`src/services/tool_executor.py`、`src/tools/subagent_tools.py`、`src/routers/heartbeat.py`（每個子代理、每個脈衝從零開始）、`src/utils/progress_events.py`（`review_usage_event`）；`ToukaChat/src/hooks/useProgress.ts`、`src/components/chat/AgentActivityStrip.tsx`

## 背景

11/30 第 119 項維護者提到：工具紀錄全部排在回覆最下面，看不出哪段話之後叫了哪個工具；系統提示（灰字）又和工具紀錄重複。一則回覆常是「寫一段 → 叫工具 → 再寫一段」，但畫面上是整段文字、再一整串工具、再一整串灰字。

原因是工具步驟沒有記下自己在文字的哪裡：後端每輪先送整輪的文字、再送工具事件（`react_core`），各輪的文字直接相接，畫面只有拼好的全文和一串步驟。另外，沒有開始事件的結果（被政策擋下、叫了不存在的工具、沒帶參數就被退回）在畫面與後端存檔都被丟掉，只剩一行灰字。

## 決定（PR A：對話紀錄照順序）

1. **文字位置 `textAt`**：步驟建立時（`tool_start`、`tool_approval_request`、`mcp_interaction_request`、沒有對應步驟的 `tool_result`），這則回覆已經接進來的字數，以 UTF-16 計（和 JavaScript 字串長度一樣，表情符號這類字算 2）。之後同一步再收到事件（核准後的 `tool_start` 等）不改位置。
2. **什麼算文字只有一個規則**：前端 `lib/chat/streamText.ts` 的 `sseTextDelta`，`dispatchSseLine` 用它決定什麼接進回覆；後端 `utils/text_position.py` 的 `sse_text_delta` 是同一個規則（`reasoning_content` 是非空字串的整塊不算，不是字串的當沒有思考，Python 與 JS 的真假值才不會分歧；`choices[0].delta.content` 是非空字串才算；`content_block_delta` 的 `delta.text` 是字串才算）。Touka 自己的事件都不帶這些欄位，所以後端不抄前端的事件白名單，改用測試釘住「Touka 送的事件都不帶文字」。前後端共用黃金案例 `ToukaChat/src/lib/chat/__tests__/toolTimeline.golden.json`（vitest 用網頁的組法、pytest 用 `ToolStepCollector`，比對位置、時間、狀態、`blocked`、`errorClass`）。
3. **存檔時位置跟著存下的文字**：`ToolStepCollector.node_fields(text_shift=, text_length=)` 回傳調整過的複本（收集器自己的步驟不動）。心跳存的是去掉前後空白的文字：開頭去掉幾個字就往前移幾個（不會變負數），超過文字長度的收到結尾。IDE／API 的舊串流存檔拿掉結尾的失敗句後，落在失敗句裡的位置收到結尾。網頁文字版與 SNS 存的是原文，只照長度收。
4. **完成時間與耗時**：`react_core` 把工具事件轉發給畫面時，`tool_result` 與工具例外的 `error` 加上 `finished_at`（epoch 毫秒整數，`time_utils`，禁令 43）；只加欄位（ADR-0122），轉發時才蓋，工具執行器的事件不變。步驟存成 `finishedAt`；結果本來就有的 `duration_ms` 存成 `durationMs`。完成時間不是整數、耗時不是數字（字串、布林、負數）就不存；跟著這次的結果，事件沒帶就不留舊的（同 `errorClass`）。畫面用 `time_utils.ts` 轉台北時間，寫在每一列右邊。
5. **沒有執行的工具也是一列**：`tool_result` 一律帶 `tool`（工具名稱；`ToolCallEvent` 本來就有，只加欄位）。網頁與後端收到沒有對應步驟的結果時建一步：失敗的標 `blocked: true`，畫面寫「沒有執行：工具名稱」，展開看得到原因（`parseToolResult` 原本就會畫 message 與 suggestion）；成功的（開始事件因為參數有 NaN 這類值被整個略過）照樣列出、不標沒有執行。編號是空字串的、或已經因為上限被丟掉的步驟不建。同一個編號先被擋下、後來又開始（`tool_start` 或核准卡；群聊兩位 Gemini 成員都從 `gcall_1` 編起）時，那一步讓給後來的：工具名稱、參數、位置換成後來那一個，拿掉 `blocked`（後端從被擋下的名額移到執行過的名額），真的執行過的那一個照樣進工具紀錄。已經有步驟的「沒有執行」（核准卡被拒、逾時）照舊靠 `approval.decision` 列出，不加 `blocked`。
6. **後端存檔另設上限**：被擋下的步驟最多存 10 步（`MAX_BLOCKED_STEPS`），不占執行過的 30 步（`MAX_STORED_STEPS`），超過的照樣記進 `stepsDropped`；被擋下的那一步讓給後來真的開始的，就移到執行過的名額，那時執行過的已經滿了就丟掉；讓出的那一步留在原本的位置，所以同一段文字後面的工具裡，它會排在比它晚建立、但比它早開始的工具前面（前後端一樣）。這樣心跳先被擋 30 次、再真的執行 1 次，那 1 次照樣存下來。網頁沒有步驟上限，照舊。
7. **下一輪的工具紀錄不變**：兩端 `_listable`／`listable` 跳過 `blocked` 的步驟（以前它們不存成步驟），`toolRecords.golden.json` 不變。唯一的例外是開始事件被略過、結果卻成功的那一步（決定 5）：它真的跑了，現在會列進紀錄，以前整步不見。
8. **灰字（修訂 ADR-0322 決定 9 的顯示規則）**：
   - 新種類 `review_denied`（審查員不准，沒有執行）。以前和「要人核准但沒人在場」共用 `approval_blocked`，畫面分不出來；`approval_blocked` 現在只留給沒人在場。執行器靠錯誤 JSON 的 `reason`（`approval_flow.AUTO_REVIEW_DENIED_REASON`）分辨。
   - 只講單一工具的 7 種（`PER_TOOL_NOTICE_KINDS`：工具計時、失敗、例外、政策攔截、hook 拒絕、沒人在場、審查員不准）在 params 多帶 `call_id`，前後端同名常數一字不差。
   - 同一個 `call_id` 已經有一列的灰字併進那一列：照種類翻譯後寫在列下面（例如「沒有執行：write」下面寫「hook 拒絕：write」；列上已經寫了完成時間的，工具計時那句不重複），不再列在回覆最下面。照順序畫、群聊與舊版面都一樣（舊資料沒有編號，所以照舊）。對不上的、沒有編號的照列在下面：全是例行計時就收合，有失敗或攔截就打開（它們沒有工具列可看），使用者按過就照使用者的。
   - 整回合的警告（工具輪或花費用完、中斷、拒答、安全過濾、幻覺與誠實度警報）和灰字分開，用 status token 的醒目框一律顯示（禁令 49），新舊格式都一樣。
9. **畫面**：`MessageItem` 在回覆有任何一步帶可用的位置（整數）時，改由 `ReplyTimeline` 畫：照位置切文字（切點收在 `[0, 文字長度]`，同一個位置的步驟照開始順序），每段文字照舊用 `SafeMarkdown`；兩段文字之間的工具交給 `ToolGroupRow` 收成一行（「已調用 N 個工具：名稱」，有失敗、沒有執行、執行中、等核准、等填表就寫出數目並自動打開；使用者按過就照使用者的；收起來時還在等人的核准卡和表單照樣露在外面）。只隔著空白的兩組工具併成一組、空白不畫；沒有位置的步驟放在最後一段文字之後。工具組用第一步的編號當 key，串流中後面的字變長時，已經在畫面上的那一組不會被換掉。
10. **舊對話、群聊照原樣**：沒有位置的回覆照原本的排法（全文、工具、灰字）。群聊（這段對話的模型是 `ToukaGroup`，或這則回覆的發言者是 `ToukaGroup`，不分大小寫）照舊用「**【」切泡泡、工具放最後；單一靈魂的回覆照順序畫時，「**【重點】**」這種字就是文字，不切泡泡。
11. **備用工具編號不重複**：供應商沒給工具編號時，執行器的備用編號 `call_{毫秒}` 加上行程內遞增的序號，同一毫秒叫兩次也不撞號（灰字靠編號對到工具列）。回給模型的是原本的 `tc.id`，不受影響。
12. **任務看板的刷新**：`StreamRegistryProvider` 原本有一段「`mission_tools` 的結果 → 打開側欄、切到看板、通知刷新」，但 `tool_result` 以前不帶工具名稱，這段從沒觸發過。現在帶了，只接回「成功時通知看板刷新」，不自動打開側欄（那是沒人要求過的新行為）。PR 4（ADR-0343）拿掉這段通知與舊看板：任務清單改走 `task_list` 事件，右欄不再自動打開。

## 決定（PR B：子代理看得見）

13. **登記表多記四樣**：`RunningSubagent` 多記派它的那一步的工具編號 `call_id`（執行器注入的 `_call_id`；群組每個子代理是 `<編號>#<序號>`，序號照 `subtasks` 的順序從 1 起）、目標前 200 字（`GOAL_KEEP_CHARS`）、是不是無痕對話、送出那一輪的人（`ui_requester`，心跳等沒有人送出的是 None）。同步、背景、群組三條路都經 `_run_subagent` 登記。代號一律是文字：沒給或只有空白是 `subagent`（群組是 `sub1`、`sub2`），前後空白拿掉，模型把 `task_id` 填成數字時轉成文字（工具參數不驗型別，以前照樣能跑）；畫面上的卡片照同一個規則寫。只在記憶體，Touka 重啟就清空（ADR-0318）。
14. **工作狀態多回子代理（修訂 ADR-0300 決定 1）**：`GET /v1/ui/activity` 多一欄 `subagents`，每列是 `call_id`、`session_id`、`label`（前 80 字）、`goal_preview`（目標前 80 字，無痕對話回 null）、`started_at`（epoch 毫秒）。看得到派它的靈魂才列（和 `background` 同一個判斷）；無痕對話別人打不開，它的子代理只回給送出那一輪的人（和 `streams` 同一個判斷 `same_requester`，同一個靈魂的其他主人與管理員都看不到代號與對話編號；用代理人身分送出的無痕回合一律不回，因為以同一個靈魂身分查詢的人都對得上）；一列壞掉只略過那一列；沒有對話的（IDE）不列；不回派它的靈魂與讀結果的憑證。前端 `parseSessionActivity` 另外驗這一欄：壞了或舊後端沒給，只當成沒有子代理，工作狀態其他欄位照用。
15. **畫面**：`dispatch_subagent`／`dispatch_subagent_group` 那一步下面一張卡：代號（沒給照後端寫 `subagent`，群組寫 `sub1`、`sub2`）、目標前 80 字（取自這一步的參數）、怎麼等它（背景執行之後讀結果、等它做完、等全部做完，看結果的 `dispatch_mode`）、還在跑（用工具編號對上工作狀態）。被擋下、核准被拒、參數不對而沒派出去的那一步不畫卡片（那一列自己寫了原因）。工具組裡有子代理還在跑時，那一組算「執行中」並自動打開（不然背景派出的那一步早就回成功，卡片收在摺起來的組裡看不到）。最新一則回覆上方寫「目前 N 個子代理在跑」，點開列出代號與目標（無痕寫「無痕對話，不顯示目標」）。資料放在 `RunningSubagentsContext`，由包住訊息列表的 `RunningSubagentsScope` 從 `SessionActivityProvider.subagentsOf` 放進來：工作狀態每 8 秒更新時只有這一層重畫，`ChatArea` 不跟著重畫；內容沒變時沿用同一個陣列，讀它的元件也不重畫。
   Gemini 的工具編號以前每次執行都從 `gcall_1` 編起，舊回覆的派工卡片會被新一輪還在跑的子代理對上；改成每次執行換一組 `gcall_<8 碼>_<序號>`（修訂 ADR-0155 C5；編號只在 Touka 內部用，不送給 Google）。
16. **統計頁寫出誰派的、做什麼**：子代理開始時在它自己的統計資料夾寫 `subagent.json`（`models/subagent_origin.py` 的 `SubagentOrigin`：派它的靈魂、代號前 80 字、目標前 120 字、開始時間；無痕只寫派它的靈魂、時間與 `incognito: true`），經 `get_stats_path` 與 `write_json`，寫不進去只記一行、子代理照跑。`/v1/stats` 對看得到的子代理統計資料夾（名稱是 `__subagent_` 開頭）附上 `subagents`（`model_validate` 讀不懂的不列；靈魂的資料夾裡就算有這個檔也不看）。前端只查自己的欄位，名字剛好是 `constructor` 這類內建屬性的靈魂照舊顯示名字。統計頁寫「子代理・派它的：X・目標」，無痕寫「子代理・派它的：X・無痕」，沒有這份的子代理寫「子代理（舊紀錄）」。`/stats` 本身沒有回應模型，前端型別照同一檔其他欄位手寫，形狀跟著 `SubagentOrigin`。
17. **目標只給畫面**：下一輪的 `<continuity>` 照舊只列代號（`safe_ref`），審查員不讀登記表（禁令 64），兩件都有測試釘住。

## 決定（PR C：審查員花費）

18. **審查員帶回這次的花費**：`ReviewOutcome` 多一欄 `usage`（`ReviewUsage`：token 是四欄相加，和本回合 `token_usage` 同算法；`cost_usd`）。`complete_once` 在解析之前就記帳，所以沒給出可用判決的那次（被截斷、讀不懂）也帶回花費；逾時、例外這種沒拿到結果的是零；沒問模型就轉人的（沒設定、無人在場、P7、動作太大）是零。原本判放行後的專案規則檢查（ADR-0340 E3）是第二次呼叫，結果帶兩次的加總；規則讀不到而轉人時帶第一次的花費。
19. **每回合加總送到畫面，不加進本回合的數字**：工具執行器在審查完成處把花費加進這一輪 ctx 的累計（`REVIEW_USAGE_CTX`，定義在 `auto_reviewer.py`），送 `touka_progress{kind: "review_usage", total, cost}`（每次送累計值）。`token_usage` 事件、`token_usage.json`、稽核 CSV 都不變：審查員的花費本來就由 `complete_once` 記在被審靈魂的帳上（`REVIEWER_PURPOSE`），畫面的本回合數字要和稽核紀錄一致（`SSOT_MASTER_MAP`）。事件走工具事件的佇列，所以 Claude 原生出口（不送 `token_usage`，ADR-0244）也照送這份。新的一回合從零開始：每個請求有自己的 ctx；子代理的 ctx 從父代理複製而來，派出時歸零，不帶父代理那份，也不會加回父代理；心跳的每個脈衝共用一個 ctx，每個脈衝開始時歸零。同一輪的工具會同時送審：讀、加、存回之間沒有 await，佇列也不設上限，所以累計不會互蓋，送出的累計值一路往上。
20. **畫面**：活動列多一顆「審查員 $y」，排在「本回合 N tok · $x」後面（審查在回合中間，事件比本回合的花費先到，畫面照固定順序排）。網頁存檔照舊存 `progress`，重新整理後看得到；其他存檔路不存 progress，照舊。

## 取捨與影響

- 位置是「工具開始時已經送出的字數」，不是模型實際寫字的時間點。現在後端每輪先送完整輪的文字再送工具事件，所以等於「這一輪的字之後」；同一輪裡模型先叫工具、後寫字的情形，畫面會把字排在工具前面。
- 後端判斷文字的另外三份解析（心跳、SNS 的逐行解析，`dispatcher._extract_delta_text`）沒有改：它們把同時帶 `reasoning_content` 與 `content` 的片段也算進文字，`sse_text_delta` 不算。正常的串流不會這樣送；萬一有，位置會比存下的文字略前，存檔時照長度收、畫面照長度收，不會出錯，只是工具可能排早一點。
- 群聊的判斷看這段對話目前選的模型與回覆的發言者；同一段對話中途換過模型、而且群聊回覆沒有寫發言者時，換之前的群聊回覆若帶位置會照順序畫。
- 假模型（`e2e-real/lib/fake_model.ts`）叫工具的那一則回覆本身帶一段字（`FAKE_BEFORE_TOOL_TEXT`）：e2e 的連線是自訂連線，後端走一般 JSON、不串流，串流路徑也照同一則送。實際驗證看得到「字、工具、字」；計畫寫的是一輪叫兩個工具，假模型照舊一次叫一個，兩個工具的情形由黃金案例與元件測試涵蓋。

- 工作狀態以前只有對話編號與進度，PR B 多回子代理的代號與目標前 80 字（ADR-0300 的例外）：只給看得到派它的靈魂的人，無痕對話不回目標。目標是模型寫給子代理的指示，可能含檔名或內容片段，所以只回前 80 字。
- `subagent.json` 寫在硬碟上，和子代理的用量同一個資料夾；子代理身分每次都是新的，資料夾本來就一直多，這份跟著多。統計頁只給看得到用量的人（管理員）。`/v1/stats` 對每個子代理資料夾多讀一個小檔（和用量檔一樣在事件迴圈上讀）。
- 「還在跑」靠工作狀態的查詢（每 8 秒），子代理結束後最多晚 8 秒才拿掉；IDE 不查，不顯示。
- 審查員的花費畫面上看得到兩處：活動列的「審查員 $y」是這一回合主代理的工具送審的加總；統計頁的用量照舊含審查員那份（記在被審的靈魂身上，用途是審查員）。兩邊算法相同，只是範圍不同。

## 已知限制

- 子代理自己叫的工具和寫的字仍然看不到（後端沒有送到畫面）。〔[ADR-0359](0359-subagent-output-and-steps-visible.md) 起卡片上看得到〕
- Touka 重啟後登記表清空，卡片不再寫「還在跑」（子代理本身也被停了）。
- 這版以前派的子代理沒有 `subagent.json`，統計頁寫「舊紀錄」；不回填。
- 刪掉對話或靈魂時 `subagent.json` 不跟著刪（和子代理的用量一樣，計畫寫明），目標前 120 字留在硬碟上；同名接手後，統計頁會在新靈魂名下看到舊靈魂派的子代理。只有管理員看得到。
- 後端存下的工具步驟參數最多 500 字、結果最多 2000 字（收集器的上限）：重新整理後，`subtasks` 很長的群組卡片可能列不出子代理，結果被截掉的單一派工看不出是背景還是等它做完（卡片其餘照常）。
- 群組超過同時上限而排隊等著的子代理還沒登記，輪到才開始寫「還在跑」。
- `call_id` 沒有長度上限、同時在跑的子代理列數也沒有上限（都來自本機的派工，正常很短、很少）。
- 「還在跑」靠工具編號在同一段對話裡不重複。Anthropic、OpenAI 的編號每次都不同，Gemini 這次改成每次執行換一組；若自訂的 OpenAI 相容連線每次都回同一個編號（例如 `call_0`），同一段對話的舊派工卡片會在新的子代理跑的時候也寫「還在跑」、那一組自己打開。
- 網頁對話一路把 `ui_requester` 帶到派工工具、管理員以外的人看不到別人的無痕子代理，由單元測試分段涵蓋（派工時手動放進情境），沒有從 `/v1/chat/completions` 一路打到底的測試；`ChatArea` 不再跟著工作狀態重畫也沒有計次測試（只測 `RunningSubagentsScope` 拿到對話編號）。

- 工具編號撞號（Gemini 的 `gcall_N` 在群聊每位成員各自從 1 開始，同一則回覆裡會撞號，既有問題；PR B 起新的回覆每次執行換一組編號，只剩存下的舊回覆）：兩個都真的跑了，會併成一列（名稱是先到的，參數與完成時間是後到的，以前就這樣；先到那個的完成時間不會顯示）；後到那個的計時灰字因為工具名稱不同，照樣寫在那一列下面，名字看得到。先被擋下、後來真的跑的，那一列讓給後來的，被擋下的原因寫在它下面，工具組摘要少算一個「沒有執行」。
- 網頁沒有步驟上限；被擋下的步驟很多時（模型一直叫不存在的工具），畫面那一組會很長，但收成一行。
- 舊對話沒有位置，照舊版面；不回填。
- 開始事件因為參數有 NaN、Infinity 被整個略過，工具卻真的跑了而且失敗時，那一步會被當成被擋下，寫「沒有執行」（成功的不會，見決定 5）。很少見，展開看得到真正的錯誤。
- 更新後端時還開著、沒重新整理的舊網頁：舊程式有一段「`mission_tools` 的結果 → 打開側欄、切到看板」以前從沒觸發過，`tool_result` 開始帶工具名稱後，舊網頁在重新整理之前會在 `mission_tools` 有結果時打開側欄（新網頁只刷新看板，見決定 12）。重新整理就好。PR 4（ADR-0343）拿掉，右欄不再自動打開。
- 計分卡（`services/scorecard/runner.py`）原本把 `tool_result` 帶的名稱也算成「有呼叫」：結果開始帶名稱後，被擋下的工具會被當成叫過、達成預期而假通過。改成只算 `tool_start`／`tool_call`。
- 每段文字各自畫成 Markdown：模型在上一輪開了程式碼區塊或清單、叫完工具的下一輪才收尾時，畫面會從工具那裡斷開（給 AI 的歷史與匯出照舊是全文，不受影響）。
- 只有主代理工具在執行器裡的送審會送到畫面。互審的驗證指令（`mission_tools` 的 `command_reviewer`）與子代理的指令送審照樣記帳，但不出現在活動列（子代理的事件本來就不送到畫面）。
- 只審了、沒有模型呼叫的轉人（例如沒設定審查員）不送事件，活動列不會出現「審查員 $0.0000」。
- 群聊每位成員拿到的是 ctx 的複製（`model_copy`），各算各的；活動列的「審查員 $y」只是最後送出的那位成員那份，不是整則群聊回覆的加總（核准的計畫就列為不算進去的）。統計頁照常含全部。
- 審查途中出了例外（例如按停止時正在做第二次的專案規則檢查、或寫稽核紀錄失敗），這次的花費照樣記帳，但不會送到畫面。
- 更新後端時還開著、沒重新整理的舊網頁不認得這種事件，會畫成轉圈的圖示加上「review_usage」字樣，重新整理後才正常。

## 驗證（PR C）

- `tests/unit/test_reviewer_cost.py`：有回答的審查帶回 token 與花費（四欄相加）；被截斷與讀不懂的也算；沒拿到結果與沒問模型的是零；專案規則檢查加上自己那次（沒違反、違反、失敗三種），規則讀不到保留第一次；同一回合兩次送審（第二次失敗、跳卡被拒）送累計值；新的一輪從零開始；沒送審不送事件；同一輪兩個工具同時送審，累計值一路往上、最後是兩次的加總；執行器不會再呼叫記帳與稽核（`accumulate_token_usage`、`log_usage_audit`）；子代理與心跳的每個脈衝從零開始；Claude 原生出口不送 `token_usage`、照送 `review_usage`。
- `ToukaChat/src/components/chat/__tests__/AgentActivityStrip.test.tsx`：「審查員 $y」排在本回合花費後面、本回合的數字不變；只有審查員那份時照樣顯示。
- 實際驗證（2026-12-03 補，第 150 項）：`e2e-real/reviewer-cost.spec.ts` 在 Auto 派子代理，測試後端的審查員是假模型、一律放行（ADR-0295 決定 13）；活動列「本回合」後面有不是零的「審查員 $」、不跳批准，重新整理後還在。

## 驗證（PR B）

- `tests/unit/test_subagent_visibility.py`：背景、等它做完與群組登記工具編號、目標、無痕與送出的人；代號填成數字照樣派出、只有空白的當成沒給（單一與群組）；`subagent.json` 的內容（一般、無痕）、建不出來或寫不進去子代理照跑、寫檔時被取消登記照樣移除；目標不進 `<continuity>`、審查員不讀登記表。
- `tests/proxy/test_ui_activity_security.py`：子代理只列看得到的靈魂、欄位白名單與長度、無痕不回目標、無痕只回給送出的人（其他主人、管理員、診斷員、代理人都看不到；用代理人身分送出的一律不回）、一列壞掉其他照回、沒有對話的不列。
- `tests/proxy/test_subagent_stats.py`：`/v1/stats` 的 `subagents`（一般、無痕、沒有、讀不懂、無痕卻帶目標的不列、靈魂資料夾裡的不看），沒有用量權限的人拿不到。
- `tests/unit/test_adapter_contract.py`：Gemini 兩次執行的工具編號不重複。
- `ToukaChat/src/lib/__tests__/session_activity.test.ts`（子代理壞了只丟掉子代理、舊後端）、`SessionActivityProvider.test.tsx`（依對話分開、內容沒變沿用、查不到就清掉）、`SubagentCard.test.tsx`（兩個沒取代號的背景子代理只有還在跑的那張寫還在跑、目標前 80 字、等它做完、群組序號、數字與只有空白的代號、沒派出去的不畫、參數壞掉）、`ToolGroupRow.test.tsx`（子代理還在跑的組算執行中、自己打開）、`RunningSubagentsBar.test.tsx`（含 `RunningSubagentsScope` 只放這段對話的）、`MessageItem.test.tsx`、`ChatArea.test.tsx`（只有最新一則回覆）、`TokenUsage.test.tsx`（一般、無痕、舊紀錄、內建屬性名字）。
- 實際驗證（2026-12-03 補，第 150 項）：`e2e-real/subagent-cards.spec.ts` 把子代理自己的第一次模型呼叫扣住，看卡片的代號、還在跑、目標與背景執行，以及上方「目前 1 個子代理在跑」；放行後那一組自己收起、按開不再寫還在跑，Token Usage 寫是誰派的、做什麼；等它做完的那種另用一個沒有 `mission_tools` 的靈魂。

## 驗證（PR A）

- `tests/unit/test_tool_timeline.py`：黃金案例（後端）、文字算法與 UTF-16 長度、Touka 事件不帶文字、被擋下的步驟上限與不進工具紀錄、丟掉的步驟不回來、成功的孤兒結果、存檔位置（收集器、心跳開頭空白與結尾空白、網頁文字版、舊串流拿掉失敗句）、`tool_result` 帶名稱、只有結果與例外蓋完成時間、轉發時蓋的時間（假時鐘）、灰字帶編號、政策擋下帶編號與名稱、單一工具種類和前端一致、備用編號不重複。
- `tests/unit/test_tool_approval_exits.py`：審查員不准改用 `review_denied`；沒有卡可按的出口，灰字的 `call_id` 對到結果、結果帶工具名稱。
- `ToukaChat/src/lib/chat/__tests__/toolTimeline.test.ts`：黃金案例（網頁）、文字算法、`buildReplyTimeline` 的切法（同位置的順序、空白合併、超出與負數收進文字、非整數位置、空的）。
- `ToolGroupRow.test.tsx`、`ReplyTimeline.test.tsx`、`TurnNoticeList.test.tsx`、`ToolStepTracker.test.tsx`（沒有執行、完成時間與耗時）、`MessageItem.test.tsx`（穿插、舊版面、群聊兩種判斷、【重點】、灰字不重複）、`toolRecords.test.ts`、`turnNotices.test.ts`、`StreamRegistryProvider.missionRefresh.test.tsx`（ADR-0343 PR 4 拿掉，換成 `StreamRegistryProvider.taskList.test.tsx`）。
- 實際驗證（`npm run test:e2e:real`，真前端、真後端、假模型）：`session-save.spec.ts` 新增「同一輪先寫字再叫工具」，順序是字、工具、字，重新整理後一樣，存下的第一步 `textAt` 等於前面那段字的長度。

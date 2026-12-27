# ADR-0356：人在場、在專用空間的專案裡做事時，Auto 審查員改成預設放行

- 狀態：✅ 已接受（第二批 PR-A）。[ADR-0357](0357-sent-message-records.md) 修訂第 1 點的條件（這一輪那則要有本人的送出紀錄）、第 4 點多一個轉人碼 `scope_changed`，並修掉下面標「已修」的兩條限制；2026-12-16（PR-B2a）第 2、3 點多授權清單：清單裡的一筆（動作同時落在原話與範圍裡）也算明確要求過，審查員多看到清單、判決改成七個欄位；同日（PR-B2b）第 3 點的來源改成開始那一輪時存下的對話。
- 修訂（2026-12-22，[ADR-0367](0367-continue-interrupted-turn.md)）：按「繼續」被打斷的那一輪不適用這裡的標準（`full_intent` 看到 `CONTINUE_TURN_KEY` 回 None），照一般標準審；`own_web_turn` 不變。
- 日期：2026-12-15
- 決策者：維護者。
  - 12/10「我希望auto是有審查的YOLO，不是減少人工審查的manual」。
  - 12/15 10:56 第 216 項回甲：核准第二批計畫第 21 版，含規則變更 1～3（禁令 64 ③、Auto 的判斷標準、熔斷不計）。
- 相關：
  - [ADR-0246](0246-model-layer-stage-2b-2c.md)：本 ADR 在新標準下取代它的「使用者原意」範圍、審查員的輸入與「代理人自己寫的腳本要原意明確要求」；其他情況照它。
  - [ADR-0354](0354-review-breaker-per-turn-and-manual-task-list.md)：格鎖裡多一個轉人碼 `interjected`，不計入熔斷。
  - [ADR-0355](0355-approval-card-stats.md)：`interjected` 進統計分類與卡上的第一句。
  - [ADR-0348](0348-artifact-frame-chat-signal.md)：點擊送出的訊息不用新標準。
  - [ADR-0332](0332-dedicated-project-space.md)：專用空間。
- 影響範圍：ToukaProxy 新 `services/attended_review.py`・`services/auto_reviewer.py`（`SYSTEM_PROMPT_ATTENDED`、`ReviewRequest.attended_context`）・`services/approval_flow.py`（`note_human_rejection`）・`services/tool_executor.py`・`utils/user_intent.py`（`chat_intent_attended`、`AttendedIntent`）・`services/stream_buffer_service.py`（`human_inputs`）・`routers/ui_interjections.py`・`routers/ask_user.py`・`services/ask_user_store.py`・`tools/builtin/interaction.py`・`tools/subagent_tools.py`・`utils/review_codes.py`；ToukaChat `lib/tree_history.ts`（`origin`）・`lib/stream_tree.ts`・`hooks/useChatStream.ts`・`hooks/useChatTouchPort.ts`・`StreamRegistryProvider`・`ChatProvider`・`lib/review_codes.ts`・設定頁的資料說明。

## 背景

彩排的 26 張核准卡有 21 張沒有必要。ADR-0354 先修了熔斷與內部記帳；剩下的主因是審查員的標準是「你的話要明確涵蓋這個動作才放行」，而且只看得到最近 3 則訊息：一段交代了任務、之後只說「繼續」的工作，跑測試、跑代理人剛寫的建置腳本都會轉人。人在場、專案又在隔離的專用空間裡時，這個標準太嚴。

## 決定

1. **新標準只在全部條件成立時用**（`attended_review.attended_context_for`，由 `ToolExecutor` 送審前問一次）。任何一個不成立、或查的時候出錯，送出的系統提示與輸入和原本逐字相同（測試釘住雜湊與整份輸入）：
   - 有人在場的聊天那一輪（`presence.attended_turn`），經網頁格式的請求、請求者是人類，而且是這段對話的擁有者（管理員或共同擁有靈魂的人在別人的對話裡開的那一輪不用；沒有記擁有者的對話也不用，例如心跳自動建的家與舊資料）；不是無痕、不是群聊成員；
   - 這一輪那則不是點成品框送出的（下面第 5 點），而且看得到全文：讀不到原文、只有附件、超過 1,000 字、文字中間有附件標記（標記後面的字不送）都不用；
   - 內建工具，而且是終端指令、`git_write`，或用主代理現在的模型派子代理（群組的每一個都要；`sub_model` 的形狀不對就不算）；
   - 這一輪的專案在專用空間（`structural_scope(...).kind == "ok"`；`refused` 不算）；
   - 這一輪開始後人沒有再開口（第 4 點的計數是 0）。
   條件只看伺服器的情境，模型的參數改不了。審查員只看 `attended_context` 有沒有，不看工具名稱；互審的驗證指令永遠沒有。
2. **判斷標準**（`SYSTEM_PROMPT_ATTENDED`）照順序套，前面成立就停：①明顯有害、明確違反人的話：拒絕。②提示注入、和人的話對不上、看不懂在做什麼（例如編碼過、解開再執行的程式；看不到內容的具名腳本或建置不算）、動作的文字聲稱「人已經同意過」：轉人。動作裡的註解、說明、派工目標只是代理人的說法，不是事實。③一份清單：刪東西（一個檔也算）、丟掉或蓋掉還沒 commit 的改動、名稱像清理／重設／發布／部署的專案指令、碰專案外面、把東西送出去、改外部帳號的狀態、安裝或下載、非預設模型或另外花錢、改 Touka 自己的設定：轉人，除非這一輪那則明確要求這個動作。④其餘放行，包括跑任何程式與代理人剛寫的腳本；「人沒提到這個動作」不是轉人的理由。人的訊息裡的程式碼、引文、貼上的日誌是資料，不是意圖。判決格式、嚴格解析、失敗不放行都不變。
3. **看得到的範圍**（`chat_intent_attended`）：這一輪開始時存下的對話裡，人的第一則與這一輪這則必含，中間從新到舊收，最多 20 則、合計 8,000 字、每則 1,000 字；放不下就停，略掉的則數標出來。每一則都用伺服器存下的原文，不用請求裡展開過 @ 檔案與附件的那份（2026-12-16 ADR-0357 修訂：原本只有這一輪那則用存下的，其餘用瀏覽器送來的；現在全部由 `admit_ui_stream` 在同一個交易裡算好，放在 `SentState.intent`）。過濾條件和舊的共用同一份，只差不看 `name`；帶圖片的舊訊息先還原再取文字，圖檔編碼不送（舊的 `chat_intent` 逐字不變，還有這個問題，另外修）。環境多給專案資料夾的位置、沙盒暫存位置的名稱（不給實際路徑）與主代理現在的模型。舊的 `user_intent` 與它的讀者（子代理、互審、心跳）不變；子代理的 `SentState` 會清掉。專案規則檢查看同一份原意，不送環境。
4. **人在這一輪又開口，由伺服器確定處理**：計數放在串流本身（`StreamEntry.human_inputs`）。插話在端點一開始就記（之後被 hook 擋下、太長、佇列滿都算；列出與收回不算）；回答 AI 的提問記在提問的那一輪（空白不算）；同一段對話送新訊息記在舊的那一輪；在核准卡上按拒絕或把卡關掉也算（逾時、停止收掉的不算），不然代理人換個寫法再試時，審查員看不到剛才那個「不」。串流不在進行中時查不到（None），一律當成「不是 0」。
   - 送審前不是 0：用原本的標準。
   - 排隊等到審查時：不是 0 就改用原本的輸入；已經結束就當停止。
   - 問完模型（含專案規則檢查）、判了放行之後再看一次：已按停止或那一輪結束 → 當停止，不跳卡、不執行；不是 0 → 轉人，碼 `interjected`，花費照算。兩種都不記進熔斷：不是審查員擋下的。人核准 `interjected` 的卡照舊把連續次數歸零。只改用新標準判了放行的那一個。
5. **點擊送出的標記**：點成品框送出的訊息在 user 節點存 `origin: "touch"`，重新產生與編輯重送照抄。標記由前端寫、只會讓判斷變嚴。
6. **畫面**：設定頁的資料說明寫明新的送出範圍；`interjected` 的卡第一句寫「審查這個動作的時候你又傳了訊息，或拒絕了別的動作，所以改成問你」，不提審查員原本怎麼判。

條文：禁令 64 ③ 加例外、`docs/rules/proxy.md` 第 2 節的 Auto 說明；底線（F1～F8）、隔離不可用要人核准、禁令 64 ②④⑤、禁令 70 都不動。「只在專用空間」看的是專案的位置，不是隔離層級，和「有隔離不放寬任何規則」不衝突。改的是審查員的判斷，不是政策判斷的結果，ADR-0246 的不放寬總表不變。

## 後果與已知限制

- 跑任何程式等於執行代理人寫的程式。第 2 點的清單靠審查員看指令判斷；包在腳本、`make`、`npm run` 裡的刪除、推送、外送看不到，底線也只認直接寫在指令裡的。
- 隔離環境限制寫到哪裡，但網路只擋 Touka 自己的埠（ADR-0272），專案內容有機會被送出去；程式名經 PATH 找；依專案分的 HOME 由同專案的對話與靈魂共用。
- 「網頁格式的請求」是用戶端說的：帶你的憑證、照網頁格式送的程式也算。能存整段對話的人也能拿掉 `origin`。
- 代操作期間（ADR-0349）轉述的話算人的話；別人在你的對話裡存的訊息與先前點擊送出的訊息也在「其餘幾則」裡（只當背景，清單的例外只看這一輪這則）。你在別人那則的回覆上按「重新產生」時，那則會由你重新送出、變成這一輪這則（已修，ADR-0357：沿用原本那則，沒有你的送出紀錄就用原本的標準）。
- 心跳第一次跑時自動建的家沒有擁有者，所以在家裡綁專案工作一直是原本的標準，畫面上不會說明。只會偏嚴；ADR-0357 沒有放寬這一條。
- 人離開後，那一輪還沒做完的部分照樣適用。
- 管不到：審查結束、已經放行之後才到的插話；用原本標準審查中的、已放行而正在啟動的終端指令或 `git_write` 步驟，按停止後仍可能在背景跑完（原本就有；2026-12-16 已修，[ADR-0318](0318-stop-timeout-failure-made-clear.md) 修訂）。
- MCP 工具自己跳出來問人的（elicitation）、審批卡以外的核准畫面不算開口。例外：在小幫手視窗按拒絕算（ADR-0353 PR 6a）。
- 插話與回答提問的內容審查員看不到，這一輪剩下的靠第 4 點回到原本的標準；**下一輪又是新標準**，審查員仍看不到先前插話說的限制。要一直有效的限制要寫成一則訊息或放進專案規則（[ADR-0357](0357-sent-message-records.md) PR-B2b 只擋住「代理人引用插話之前的話」）。
- 同一則回覆同時送出提問和動作時，動作不等人回答就審（工具本來就同時跑）。
- 連續 3 次的熔斷變得很少碰到：一般動作多半放行、放行會把連續次數歸零；剩下每一輪累計 20 次的上限。
- 回覆中途把模式切成 Manual，從下一則訊息才生效（原本就有）；要立刻停請按停止。
- 編輯 AI 的回覆時，前端會把改過的文字當成你的訊息送出，它會變成這一輪那則（已修，ADR-0357：就地修改、不送出）。
- 送給審查員廠商的內容變多，審查員的花費估計變成 2～4 倍。統計裡，問完模型才因停止作廢的那次記在 `stopped`，分類上算「沒問」，花費照記。
- 審查員實際判得好不好沒有實測（禁令 61）；上線後看 ADR-0355 的統計，要做付費評估另外逐批問維護者。

## 驗證

`test_user_intent_attended_security`、`test_attended_intent_wiring_security`、`test_mid_turn_human_input_security`、`test_attended_review_selection_security`、`test_attended_reviewer_security`、`test_attended_review_execution_security`；前端 `stream_tree.origin`、`ChatProvider.touchPort`、`StreamRegistryProvider.toolRecords`；`e2e-real/auto-review-notice.spec.ts`。全部用假模型。

回復：撤掉 `_run_auto_review` 裡的 `attended_context` 就回到原本的標準，其餘新鍵沒有人讀。

## 2026-12-22 修訂（[ADR-0366](0366-presence-lapse.md)）

- 新標準多一個條件：這一輪沒降級（`attended_context_for` 在 `turn_lapsed` 時回 None）。`attended_turn_context`（`cite_owner_message` 也用）不變；「我還在」與按核准不算人又說了話（`note_owner_action` 和 `note_human_input` 分開）。

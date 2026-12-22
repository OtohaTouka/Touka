# ADR-0369：一輪內摘要整理，Claude 規格表改成 1M、家對話另設上限

- 狀態：🚧 實作中（第二批第 ② 條線的 B4；接在 A4〔ADR-0368〕之後）
- 編號：commit 時配給，0369 是佔位；0364～0366 已由 A1、A5、A4 取用
- 日期：2026-12-22
- 決策者：維護者（總覽板第 290 項「全部照建議」核准第二批計畫第 6 版：問題 2 甲＝禁令 28 補一句、問題 4 甲＝摘要用同一個模型與連線）；規格表與家對話上限依 ADR-0368「Context window 規格表」継初的決定
- 修訂：[ADR-0368](0368-in-turn-tool-result-clearing.md)（規格表已改；綁定歷史的型號清掉結果時，之後的思考區塊一起拿掉）；[ADR-0092](0092-context-window-token-sliding-window.md)（家對話的分母改用 `get_home_window`）；[ADR-0292](0292-hooks.md)（PreCompact／PostCompact 多一個觸發點、多 `pre_tokens`）；[ADR-0244](0244-model-layer-stage-1b.md)（`complete_once` 多一個用途 `compactor`，思考強度 minimal）；[ADR-0285](0285-prompt-boundaries-for-model-written-text.md)（新來源 `in_turn_summary`）；[ADR-0363](0363-soul-basic-tools.md) PR 3a（被換掉的圖從帳上拿掉；綁定歷史的型號換掉圖也算改了那一步）；[ADR-0342](0342-reply-text-and-tools-in-order.md) PR C（多一份花費帳，歸零的位置相同）；[ADR-0247](0247-model-layer-stage-3a.md)（規則表多 `binds_thinking`）
- 相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（審查員的輸入不變）、[ADR-0331](0331-complexity-ratchet.md)（`run_react_loop` 複雜度不增加）
- 影響範圍：ToukaProxy 新 `services/compactor.py`；`handlers/adapters/base.py`（`HistoryItem`、`HistoryCut`、`cut_history`、`replace_history`、`ResultSlots` 記步與 `bound`／`watch`／`edited`）、四家 adapter、`handlers/react_core.py`、`services/context_room.py`、`services/models/context_window_registry.py`、`services/models/model_rules.py`、`services/sliding_window_service.py`、`services/hooks/lifecycle.py`、`services/tool_images.py`、`services/prompt_blocks.py`（從 `adapters/openai_to_claude.py` 搬來請求尾端的兩個函式）、`routers/heartbeat.py`、`tools/subagent_tools.py`、`utils/turn_notices.py`、`utils/progress_events.py`；ToukaChat `lib/chat/turnNotices.ts`、`TurnNoticeList.tsx`、`useProgress.ts`、`AgentActivityStrip.tsx`、翻譯

## 背景

- A4 只會把較早的工具結果換成一句話。結果都很短（拒絕、錯誤、小檔）或歷史本身很長時清不掉，這一輪照樣會超過模型能讀的範圍。
- Claude 官方模型表（<https://platform.claude.com/docs/en/about-claude/models/overview>，2026-12-22 查證）：Opus 4.6 起、Sonnet 4.6 起、5.x 全系列（含 Fable、Mythos 5.x）是 1M；Opus／Sonnet／Haiku 4.5 以前是 200K。規格表還寫 200K，A4 對這些型號清得太早。
- 同一份表也是家對話滑動視窗（禁令 28）的分母，直接改成 1M 會讓家對話送出的內容最多變成 5 倍。
- Claude 5.5 三型號與 Fable／Mythos 5.1、5.2 的思考區塊簽章綁著它之前的整段對話：保留最近幾步、把前面換掉之後，保留下來的思考區塊可能通不過廠商的歷史檢查而 400（Fable 5.2、Mythos 5.2 對所有帳號都擋，Mythos 5.1 在 Claude API、Vertex、Foundry 預設也擋；其他型號在設 `prefix_mismatch_behavior: "error"` 時擋，沒設時也可能擋；claude-api skill `shared/error-codes.md`）。官方建議拿掉保留部分的思考區塊，文字與工具呼叫留著。
- 同一個檢查也擋 A4 的原地清理與 3a 換掉舊圖。官方原文（claude-api skill 的 `shared/model-migration.md`「Breaking change 3: thinking blocks are preserved only in the conversation that produced them」，與 `shared/preserved-thinking-migration/causes.md` 的對照表 `tool_results_rewritten`、`media_stripped` 兩列與「Keep list」；2026-12-22 查證）：改掉、拿掉較早的內容（含清掉舊的工具結果、換掉圖）而保留後面的，**之後的每一個思考區塊都失效**；從尾端拿掉一段思考區塊、或全部拿掉，前面留下的仍然有效；還在等工具結果的那一步要留著它的思考，不要在工具往來中整理（`shared/preserved-thinking-migration.md`「Never compact in the middle of a tool round」、`causes.md` `tail_kept` 列「never mid tool-round」）；沒有測試版標頭時的做法是自己把失效的思考區塊拿掉（每一步的文字與工具呼叫留著），而且要固定、記下來，之後每次送出都一樣。

## 決定

1. **什麼時候整理。**
   - 主動：每一步工具結果接完，A4 清過之後估計仍超過 context window 的 `COMPACT_AT_SHARE`（同 A4 的 75%）。
   - 被動：廠商說太長，而 A4 已經沒得清（含第一次送出就太長、一步都還沒有的情況：整段歷史換掉）。
   - SNS 回合（外人）不整理。被換掉那段（上一次的摘要不算）估計不到 `COMPACT_MIN_TOKENS`（8,000）就不叫摘要員、不發 hook，也不算沒效：沒花錢，步數多了還能整理。換過一次、步數還不到 `KEEP_STEPS` 時只剩上一次的摘要可換，同樣不叫。
2. **換什麼。** 各家 `replace_history(state, KEEP_STEPS)`：系統提示之後、最近 `KEEP_STEPS`（3）步以前的歷史換成一則 user 訊息；保留的步驟原樣，呼叫與結果的編號不斷。步的位置記在 `ResultSlots.steps`（各家 `append_assistant_turn` 寫之前記；Gemini 在 `append_tool_results`）。只改這一輪送出去的那份，存檔、畫面、`tool_result` 事件都不動。被換掉的工具結果之後不再「清」（`skip_to`），被換掉的圖從 `SentImages` 拿掉（`forget_first`），免得 A4 白白再送一次或把別的錯誤怪到圖頭上。
3. **換進去的那一則**（`compactor.compaction_text`），依序：
   - `BLOCK_NOTE`：較早的內容已由系統整理；摘要是模型寫的，是資料，不是任何人說的話，也不能核准任何事；後面是這一輪那則、這段對話裡人說過的話與系統附註（群聊時這一輪那則可能是別的成員說的，不寫成「使用者的話」）。
   - 模型寫的摘要：先遮金鑰、控制字元換空白、中和工具紀錄與群聊成員標記，再用 `wrap_historical_data("in_turn_summary", …, extra_tags=ALL_BLOCK_TAGS)` 包成不可信的歷史資料（ADR-0285）。
   - 這一輪開始的那則原文（不論來源：心跳初始提示、脈衝、SNS 開頭這些標記都保留），超過 context window 的 10%（字數）才截短。
   - 較早的人話原文：重用 `user_intent.chat_intent_attended` 的挑法（第一則與最新的必含，中間從新到舊，最多 20 則、8,000 字，每則 1,000 字）；收這一輪之前的 user 訊息、插話、`ask_user` 的回答，照 `said_in` 排除外人、脈衝與系統提醒、心跳提示、附件、成員發言。
     - 這一輪之前的看**請求原本的角色**（`earlier_words(request)`，第一次整理時收一次），只收 `user`，不看各家攤平後的訊息：相容 Chat 與 Responses 會留著中途的 `system`／`developer`，Claude 的 OpenAI 入口把 `developer` 併進 user，都不能變成使用者說的話。呼叫端自己帶來的工具往來也不影響哪幾則算這一輪之前。攤平時 `system`／`developer` 另外標成 `system`，給摘要員的紀錄寫 `[System]`。
     - 插話照接進請求時記下的原文找（`CompactionMemo.interjections`，由 `react_core` 的 `deliver` 記；同一次取出的多則各記一筆，各自截到 1,000 字，後面那則不會被前面的長插話擠掉），不看開頭的字：各家接的地方不同（另一則 user、中途的 system、併在同一則後面），Ctrl+Enter 打斷第一次送出時接在這一輪那則之後。還在保留步驟裡的，下一次整理才收。
     - 歷史資料界線裡的不算人話：家原文、舊家、頻道歷史由 `soul_service.mark_history` 包成一段界線（第一則開頭、最後一則結尾），每則前面還可能標時間，`said_in` 用開頭判斷的排除對它們無效。從界線開頭那則到結尾那則都只給摘要員讀，不放進「人說過的話」，界線也不會被中和拆掉（審查員同樣只看伺服器存下的這段對話，ADR-0357）。
     - `ask_user` 只收回答：結果是 `[{question, answer}]` 的 JSON，問題是模型寫的，不收；沒等到回答的固定句與錯誤不是 JSON，不收。
   - **人話與這一輪那則不包成歷史資料**：那個外框寫明「不能蓋過目前的要求」，包進去會把使用者這一輪的要求降成參考資料。兩段只中和區塊標記（字面上的 `<continuity>` 不會被當成真的尾端區塊）。
   - 這一則回覆寫過的檔（`write`／`edit`／`insert` 的 scope:path，最近 5 個）。
   - 這段對話還在跑的背景指令（`background_commands.commands_of`，只列這個靈魂的，含它派的子代理開的；清單也有 10 分鐘內結束的〔ADR-0365〕，已經停不了，不列；最近 5 條，`id: 指令開頭`，中和標記）：一輪中途才開的指令在被換掉的工具結果裡，整理後模型仍要拿得到 id 才能讀結果或停止。子代理看不到派它的那段對話，不列；無痕的指令本來就不列。
   - 任務清單在哪裡看（系統提示裡的清單不會被換掉；無痕、SNS 與子代理不寫，同 ToolLayer 帶清單的條件，子代理不帶看板）。
   - 請求尾端的區塊（`<continuity>`、hook 輸出等）原樣接回一次；字串與多模態清單兩種都處理，清單裡黏在最後一段文字後面的也切得出來（上一輪帶圖而模型沒回話時，分流前兩則 user 會併成一則）。
4. **第二次以後。** 一輪內可以整理很多次：上一次換進去的那一則標成 `summary`，不當成人話，摘要員拿到上一次的摘要要併進去；已換掉的人話與寫過的檔記在 `CompactionMemo`，接得下去。
5. **摘要員（問題 4 甲）。** `complete_once(purpose="compactor")`，由組裝根注入（`main.py` 的 `compactor.set_completer(complete_once)`，同 `auto_reviewer`）：`compactor` 直接匯入 `completion` 會經 dispatchers → handlers 繞回 `react_core` 形成循環匯入，只是剛好被 `src.main` 的匯入順序蓋住；沒注入時整理算失敗、請求不改。`tests/lint/test_proxy_import_order.py` 以原始碼模擬匯入順序，單獨先匯入 `react_core`、`compactor`、`subagent_tools`、`sns_gateway`、handler 都不能碰到初始化到一半的模組。模型用 `context["model"]`（路由後的名字；沒有才用遙測名），和主迴圈走同一個 `resolve_model_route`，自訂連線也一樣，不跨廠商；經成本閘與 `would_exceed`。輸入最多 context window 的一半、絕對上限 150K token（1M 型號控制花費與 120 秒逾時），從最新的往前收；輸出 4,000。失敗（例外、不成功、空白）請求不改。花費一律加進 ctx 的 `compaction_usage_total`（`CompactionUsage`），每個心跳脈衝與子代理歸零（同 `REVIEW_USAGE_CTX`），給 B1b 的每輪上限用。
6. **什麼時候停（計畫：整理兩次都降不下來就停下）。** `ContextRoom.ineffective`：摘要失敗、整理後廠商回報仍超過 75%、整理後廠商仍說太長，各算一次沒效；廠商回報降下來就歸零。「回報」是這一輪成功的一次（廠商回報的用量；沒回報時用 A4 估計的整份請求，`react_core._estimated_size`）。這一輪還沒有成功過時（第一次送出就太長，或估不出大小），整理後的估計仍超過 75% 就先算一次沒效，之後成功的那次到了以它為準（不重複算）。連續 `MAX_INEFFECTIVE_COMPACTIONS`（2）次之後這一輪不再整理。
   - 整理過至少一次、已到上限、估計仍超過 75%（`ContextRoom.stuck`）：下一步不送出（`_Room.send`），當成一次沒送出的 `STUCK_ROUND`（內容太長），先送「整理過仍放不下」（`context_compaction_stuck`），再照原本的 `context_too_long` 結束；沒送出，不清、不整理、不記用量。
   - 廠商說太長、這一輪整理過也到了上限：同樣先送提示再結束。
   - 只有摘要失敗或沒東西可整理（一次都沒換進去）時不停：照 A4 送到廠商說太長為止，免得最近一步本身就很大、請求其實還放得下時白白停掉。整理過之後沒有新的東西可換（可換的不到 `COMPACT_MIN_TOKENS`，例如最近 3 步本身就超過 75%）也一樣不算沒效、不停。
   - 主迴圈不多分支：送出改經 `space.send()`，停下走原本的錯誤分支（`run_react_loop` 複雜度不增加）。
7. **按停止。** 等摘要時每收到一次心跳就看一次；按了就收掉摘要（取消）、請求不改，交給迴圈開頭的停止處理。被動路徑那次失敗的用量照記一次。
8. **用量只記一次。** 被動路徑送出失敗那次的估計用量，只在確定要換進去之前才記；整理失敗時由原本的 `fail_round` 記。
9. **Hook（ADR-0292 修訂）。** PreCompact 的內容多 `pre_tokens`（整理前估計的 token 數），滑動視窗與一輪內整理都帶。一輪內的數字（和分隔線的前後數字同一個來源）是上一次成功那輪的用量加上之後新接的估計；還沒有任何一輪的大小時（第一次送出就太長，或自訂連線不回報用量），用開始那份請求的估計當底（`opening_tokens`：系統提示、工具、訊息，圖照張數；`ContextRoom.seed`），不會是 0 或負數。一輪內整理只在真的要叫摘要員時發 PreCompact、換進去了才發 PostCompact（摘要已遮金鑰、限長）；兩個觸發點不重複。無痕與子代理不發，所以「無痕不會觸發這兩個事件」仍成立；SNS 不整理也不發。ctx 仍只傳 `session_id` 與 `identity`，內容沒有 `permission_mode`。仍然只通知（禁令 67）。
10. **畫面。** 進度事件 `compaction`（`running`／`done`／`failed`），活動列顯示「正在整理較早的對話…」；整回合小提示 `context_compacted`（`before_k`、`after_k`＝前後估計的千 token）畫成分隔線，存在節點裡，重新整理後還在；`context_compaction_stuck` 是警告。
11. **思考區塊綁定歷史（修訂 ADR-0368、ADR-0363 PR 3a）。** 規則表 `binds_thinking`：Claude 5.5 三型號與 Fable／Mythos 5.1、5.2 為真。Claude adapter 在整備請求時決定一次：為真時 `ResultSlots.bound` 指向這一輪的訊息，其他型號與其他三家是 None，什麼都不動（較舊的思考模式可能要求 assistant 以思考區塊開頭）。
    - 換掉較早的歷史後：拿掉保留步驟 assistant 訊息裡的 `thinking`／`redacted_thinking`。
    - A4 清掉較早的工具結果：`ResultSlots.clear` 記下這次第一個被換掉的結果，拿掉那一步的模型訊息**之後**每一則 assistant 訊息裡的思考區塊（`edited`）。那一步自己的思考在被改的結果之前，和更早的一起留著，是從頭開始連續的一段。之後再清時，從那次第一個被換掉的結果算起，所以第一次清理之後才產生的思考，只要在被改的結果之後，也一樣拿掉。
    - 換掉圖（3a 張數或大小超過上限、廠商不收、A4 內容太長時全部換掉）：Claude 放圖時用 `ResultSlots.watch` 包住換圖的函式，換掉時同樣從那個結果所在的步算起。
    - **和官方建議不同、記錄過的決定：** 官方建議不在工具往來中拿掉思考（最新那一步的工具結果接在請求尾端、還在等模型接著做時，那一步要留著思考）。一輪內的清理、換圖與整理本質上就在工具往來中：送給模型的請求尾端一定是最新那一步的工具結果，所以被改的位置在最新那一步之前時，最新那一步的思考也會拿掉。它在被改之後本來就失效了，留著會 400；官方的另外兩種做法（全部拿掉後重送、`drop_block`）也一樣會拿掉它。代價是最新那一步的推理模型讀不到，提示快取從被改的位置起失效。**還沒用真的廠商驗證**（拿掉工具往來中那一步的思考會不會被擋）；要驗證是會計量的實測，照禁令 61 先問。
    - 拿掉的是這一輪的請求本身，之後每一次送出都一樣，不是每次送出前臨時拿。
    - 沒採用：伺服器端的 context editing（`clear_tool_uses_20250919`）與 `prefix_mismatch_behavior: "drop_block"` 都要測試版標頭，`drop_block` 還要 adaptive thinking，只有 Claude 有，會改掉 A4 四家同一套的清法。
12. **規格表（CTO 決定，修訂 ADR-0368）。** 還是一張表：每列多一欄家對話上限（`Window(tokens, home)`）。Opus 4.6／4.7／4.8、Sonnet 4.6、Opus／Sonnet／Haiku 5.x、Fable 5.x、Mythos 5.x 改成 1M，家對話 200K（`CLAUDE_HOME_WINDOW`）。沒查證的照舊落到 `claude` 的 200K：Mythos Preview、6.x、OpenRouter 的點號寫法（`claude-opus-4.8`）。`[1m]` 標記與 JSON 覆蓋是使用者明確設的，家對話也照它。滑動視窗改用 `get_home_window`；ContextMeter、管理員的 context 快照與一輪內清理用真的 1M。
13. **禁令 28（問題 2 甲）。** 規則全文那句的括號補上「把較早的內容換成摘要」：一輪中只整理送給模型的副本不算剪裁。

## 已知限制

- 換進請求的較早人話每則截到 1,000 字（這一輪那則除外）；完整原文仍在存檔，`cite_owner_message` 找得到。
- 只有摘要失敗（一次都沒換進去），或整理過之後沒有新的東西可換時不停，照 A4 送到廠商說太長為止；1M 型號這段期間每一步的輸入最多接近 1M。
- SNS 回合不整理。
- `developer` 訊息：Claude 的 OpenAI 入口併進 user、Gemini 轉成 model（原有的轉換，這次不改），所以這兩家給摘要員的紀錄裡，那段字標成 `[User]`／`[Assistant]`。放進請求的「人說過的話」不會收；摘要本來就是不可信的資料。只有自己送 `developer` 的 API 用戶端碰得到。
- 還沒有任何一輪大小時的估計寧可高估，前後數字只是約略值。
- 5.6 以後與認不出的 Claude 型號不拿思考區塊（照規則表的保守慣例）；這些型號如果也綁定歷史，一輪內的清理、換圖與整理仍可能 400，要等規則表列上它們。
- A4 的原地清理與 3a 換掉舊圖在綁定歷史的型號上會讓之後的思考失效，已改成一起拿掉（決定 11）。這和官方「不在工具往來中拿掉」的建議不同（最新那一步的思考也會拿掉），還沒用真的廠商驗證。代價：每清一次或換一次圖，被改的那一步之後的推理模型就讀不到了，要重新想，花的輸出可能多一點；提示快取本來就從被改的位置失效，沒有變多。
- 只處理這一輪 Touka 自己接上的步驟。客戶端從原生入口帶進來的較早歷史不會被 A4 清，也不會被拿掉思考；沒記到步的結果（現在的呼叫端碰不到）改了就把整份請求的思考全部拿掉（官方允許全部拿掉）。
- OpenAI 相容、Responses、Gemini 照舊不動：沒有這種綁定的規定，Responses 的 reasoning 與 Gemini 的 thought signature 原樣留著。
- 家對話的 ContextMeter 分母是 1M，剪裁時大約只顯示 18%，不會變警示色。
- 一般對話與家對話的一輪內都要到約 750K 才開始清（Claude 1M 型號），B1b 合併前每一步的花費最多約 5 倍；要連家對話的一輪內也封頂，是在 ctx 帶家對話標記、`ContextRoom` 改用 `get_home_window` 的後續工作。
- 接回的背景指令只有 id 與指令開頭（遮過金鑰、截短），沒有輸出；子代理整理時不列（它看不到派它的那段對話）。
- 摘要員的用量在監控頁的快取命中率顯示原本的用途名 `compactor`（沒加翻譯）。

## 驗證

- 先寫、先看到失敗的測試：`tests/unit/test_in_turn_compaction.py`（收集階段就因缺少 `compactor` 而失敗）、`tests/unit/test_adapter_contract.py` 的 `replace_history` 六題、`tests/unit/test_model_rules.py` 的 `binds_thinking`。
- 和程式同一步或之後寫的（有沒有效由改壞驗證證明）：`tests/unit/test_context_window_registry.py` 的 1M 列與家對話上限、`tests/unit/test_sliding_window_service.py` 的家對話分母、Vitest、上游契約測試。
- 匯入順序：`tests/lint/test_proxy_import_order.py`（改回直接匯入 `completion` 時變紅）。
- 上游契約：`tests/proxy/upstream/test_in_turn_compaction_wire.py`（四家整理後的形狀、Claude 5.5 拿掉思考區塊而 4.8 保留、只有清理時 5.5 只留第一步的思考而 4.8 全留、沒到門檻不叫摘要員）。
- 清理與換圖的思考區塊：`tests/unit/test_adapter_contract.py`（四家：只有綁定歷史的 Claude 拿掉被改那一步之後的思考，其他家不動；兩次清理從第一個被改的結果算起；換掉圖也算改；4.8 全部留著）。
- 外部審查（2026-12-23）指出的五點，都先寫失敗的測試再修：誰說的話（四家，`test_in_turn_compaction_wire.py` 的 system／developer、呼叫端自己的工具往來、插話接在哪裡）；第一次送出就太長與不回報用量時的 `pre_tokens` 與分隔線數字、只剩上一次摘要時不重做、沒得換不用掉次數、黏在文字後面的尾端區塊（`test_in_turn_compaction.py`）。複審補的兩點也先寫失敗的測試：Gemini 歷史裡的圖（`inline_data`）算進被換掉的份量、同一次取出的插話各算一句（`test_in_turn_compaction_wire.py`）。
- 改壞驗證（先跑綠基準）：見 PR 說明。
- 實際驗證：`ToukaChat/e2e-real/context-compact.spec.ts`。

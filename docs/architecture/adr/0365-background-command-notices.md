# ADR-0365：背景指令做完會通知

- 狀態：✅ 已實作（第二批 A5；已知限制與回復說明 amended by [ADR-0368](0368-in-turn-tool-result-clearing.md)：清掉舊工具結果時通知留著；決定 7 的子代理總時限 amended by [ADR-0386](0386-subagents-work-longer.md)：有人在場派的 60 分鐘，一次等 60 秒不變）
- 日期：2026-12-22
- 決策者：維護者（總覽板第 290 項核准第二批計畫）
- 修訂：[ADR-0120](0120-async-command-approval.md) 決策 2（`get_command_result` 最多等 60 秒、結果存放區全系統 100 筆）；[ADR-0363](0363-soul-basic-tools.md) 決定 25、26（清單只列還沒結束的、`commands` 的意思）
- 相關：[ADR-0363](0363-soul-basic-tools.md) 決定 28、29（最後一行遮金鑰、結束的當成停好了，不變）；[ADR-0333](0333-subagent-project-commands.md)（子代理的指令在派它的那一輪結束時收掉，不變）；[ADR-0292](0292-hooks.md)（`<hook_output>` 同樣是接在工具結果後面的資料區塊）；禁令 65（插話）
- 影響範圍：ToukaProxy 新 `services/command_notices.py`；`tools/terminal.py`、`services/tool_executor.py`（最後的 `return`）、`services/continuity_service.py`、`services/background_commands.py`、`services/process_registry.py`（`stopped_by_session`）、`models/session_activity.py`、`services/prompt_blocks.py`（`command_notices`）、`services/context_snapshot_service.py`、`routers/ui_sessions.py`（說明文字）。ToukaChat `components/chat/BackgroundCommandsDock.tsx`、翻譯。

## 背景

背景指令（`execute_command(background=true)`）跑完之後，靈魂只有自己去叫 `get_command_result` 才知道。這個工具一次最多等 60 秒，等一個長測試要反覆叫很多次；沒叫的話，指令失敗了靈魂也不知道。畫面上的背景清單只列還在跑的，跑完就消失，使用者看不到成功還是失敗。

結果存放區是全系統 100 筆：一個靈魂跑很多短指令，會把別的靈魂的結果擠掉，而且被擠掉的和打錯的編號回一樣的「找不到」。

## 決定

1. **通知記在記憶體**（`services/command_notices.py`），重開就清空，不寫資料庫、不存進對話。鍵是（開指令的靈魂 `agent_id.casefold()`, 開指令的對話）：同一個靈魂在別段對話拿不到，別的靈魂在同一段對話也拿不到。SNS 觸發的那一輪、無痕對話、沒有對話的不記（無痕的對話編號是請求自己帶的，可能撞到別人的，同 `shown_in`；結果靠 `get_command_result` 自己查）。每段對話最多留 10 筆，多的丟最舊的並記數量；最多記 1024 個（靈魂, 對話）。
2. **送到哪**：
   - 接在下一個**真的回給模型**的工具結果後面（`execute_to_queue` 最後的 `return`，`for_model=True` 才有那一份）；JSON 結果改加 `command_notices` 鍵，成敗照樣判得出來。畫面事件、存檔的工具紀錄、除錯頁、工具丟例外的那次、早退的拒絕都不帶，也不取走。
   - 或下一輪 `<continuity>` 的一行（和子代理兩行並列）。無痕、SNS 的不列也不取。
   - 取走就算看過，只說一次。取走與回傳之間沒有 await，同時跑的工具不會拿到兩次。
   - **不走插話**（禁令 65）：插話是人說的話，這是程式產生的事實。
3. **內容是資料**：`<command_notices>` 是區塊標籤（`ALL_BLOCK_TAGS`、`REQUEST_TAIL_TAGS`），開頭說明是 Touka 記下的、不是使用者說的話。只帶執行編號、結果、結束碼、多久前結束、最後一行，不帶指令本身。最後一行用 `command_preview.last_line`（遮金鑰），再拿掉看不見的字元、中和區塊標籤、用 JSON 加引號（換行跳脫掉），偽造不了區塊結尾或 `[EXIT_CODE: N]`。
4. **哪些結束要通知**：成功、失敗（含逾時）、沒跑成（例如隔離不可用）、被拒、使用者停的（從清單按停止，或整段對話的停止端點真的殺掉了它的行程：`process_registry.pop_session` 取出時還在跑的才算）。只是對話的停止次數變多不算（例如刪靈魂時被心跳擋下回 409、行程已經自己結束才按停止），自己失敗的照樣是失敗。靈魂自己用 `stop_command` 停的、叫停（換專案、登出等）、重置或刪除、派它的那一輪結束的不通知。靈魂在開它的那段對話自己用 `get_command_result` 讀到結果的也不通知（已記的拿掉）；從別段對話讀的不算。
5. **結束結果只有一個來源**：背景工作收掉時（存檔已結束）記 `outcome`、`exit_code`、`finished_at`、`last_line`；通知、清單、畫面的成功或失敗都看 `outcome`。之後放掉輸出緩衝（最多約 5 MB）。
6. **結果存放區**：每個靈魂已經結束的最多 100 筆（子代理算在派它的靈魂頭上，身分每次都是新的也繞不過），另有全系統 1000 筆的安全上限，以及全系統合計 64 Mi 字的結果預算（一筆結果最多約 5 MB，只數筆數的話全滿會吃掉幾 GB；結果在結束時才定案，所以登記與結束時各看一次）；都只淘汰已經結束的、從最舊的開始。被淘汰的編號留一筆墓碑（最多 1000 個）：開它的那個代理人來查時回 `reason="command_result_evicted"`，別人查照舊是逐字相同的「找不到」，不說它在不在。
7. **等待**：`get_command_result` 最多等 600 秒，子代理一次最多 60 秒（子代理整段最多 `SUBAGENT_TIMEOUT_SECONDS` 600 秒〔2026-12-29 起有人在場派的 3,600 秒，ADR-0386〕，等待中通常也沒有提早回的理由，要在總時限之前交回控制權，報告才寫得出來）；指令一結束、這一輪按了停止或串流不在了（`own_turn_over`）、派子代理的那一輪結束（`subagent_turn_over`）、這一輪有還沒交給模型的插話（含 Ctrl+Enter）就回。這個工具不隨串流取消，插話也要等工具結果回來才交得出去，所以等待迴圈自己看。
8. **清單**：還沒結束的照舊；另外列 10 分鐘內結束、結果是成功或失敗的（沒跑成、被拒都算失敗），帶結束碼與結束時間。使用者停的、叫停的不列。跑完了、結果還在記（存檔中）的那一下照舊列成還在跑，清單不會消失又出現。結束的沒有停止鈕，按了也不動（ADR-0363 決定 29：結束的當成停好了）。`activity.commands` 的意思改成「有還沒結束、或 10 分鐘內結束的背景指令的對話」。

## 沒選的做法

- **走插話送通知**：插話是人說的話，會被當成使用者的要求；禁令 65 也只讓擁有者或管理員插話。
- **存進對話或事件表**：要處理保留、刪除與跨裝置，這次只要下一步知道就好。
- **按對話（不分靈魂）記**：同一段對話可能有別的靈魂（群聊），不能讓它看到。

## 已知限制

- 通知說可以用 `get_command_result` 讀全文，但那筆之後可能被淘汰；這時查到的是 `command_result_evicted`，通知照樣有結束碼與最後一行。
- 重開就沒有；`get_command_result` 仍只按 agent 隔離（計畫沒要求改）。
- 通知在下一個**真的執行的**工具才帶；工具結果回給模型後這一輪被停止，或 continuity 列出後這一輪失敗，那筆就不再提（結果照樣讀得到）。
- 原本清掉舊工具結果時（第二批 A4）接在裡面的通知會一起清掉，已由 [ADR-0368](0368-in-turn-tool-result-clearing.md) 決定 7 改成留著：`execute_to_queue` 的 `notices` 收下接上的那一段（`take_and_attach`），清掉時換成那句話＋同一段通知。接的位置與內容不變。
- 本機執行（`local_terminal`，ADR-0353）不在這次範圍。
- 系統提示只多一句「Touka tells you in this conversation when they end」（SNS 觸發的那一輪、無痕、沒有對話的請求不通知，而且只說一次）：`<harness_context>` 有 800 token 上限，600 秒的細節寫在 `get_command_result` 的說明裡。那份說明的「下一個工具結果後面或下一輪告訴你」同樣不適用於無痕與 SNS 觸發的，說明裡已註明要自己用 `get_command_result` 查。

## 驗證

- `tests/unit/test_command_notices.py`：登記表、結果怎麼算、區塊是資料。
- `tests/unit/test_command_notices_security.py`：只告訴開指令的那段對話、只接在給模型的那一份、不走插話、誰停的（只算停止真的殺掉的）、子代理照舊收掉、SNS、無痕與預覽不取。
- `tests/unit/test_command_result_wait.py`：等待提早回（含有人插話）、600 秒上限、子代理 60 秒、每個靈魂的上限、全系統上限與字數預算、被淘汰和找不到分得出來。
- `tests/proxy/test_ui_background_commands_security.py`、`tests/unit/test_continuity_block.py`、`tests/unit/test_continuity_not_persisted.py`（不進審查員看的原意、不存進對話）。
- Vitest `BackgroundCommandsDock.test.tsx`；e2e-real `background-commands.spec.ts`（跑完的留在清單、下一輪的模型輸入有它、沒有金鑰與指令）。

## 回復

拿掉 `tool_executor` 最後那一行的 `take_and_attach` 與 continuity 那一行，通知就不再送出；清單與存放區可以獨立退回（`listed_commands` 只列還沒結束的、`_remember_result` 改回全系統）。

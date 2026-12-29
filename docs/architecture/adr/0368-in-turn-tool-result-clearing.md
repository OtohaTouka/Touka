# ADR-0368：一輪內清掉較早的工具結果，內容太長時自救

- 狀態：✅ 已實作（第二批第 ② 條線的第一個 PR，A4；B1b 拆 1 小時牆的前提；規格表改到 B4 一起做，見下方「Context window 規格表」）
- [ADR-0369](0369-in-turn-compaction.md) 修訂（2026-12-22）：下方「Context window 規格表」已在 B4 改了（Claude 1M 型號用真的上限，家對話另設 200K 上限，仍是同一張表）；清完還太滿時接著做一輪內摘要整理；思考區塊綁定歷史的 Claude 型號，清掉結果或換掉圖時，之後的思考區塊一起拿掉（見「已知限制」最後一條）。
- [ADR-0387](0387-skill-files-and-scripts.md) 修訂（2026-12-29）：不清的工具多一個 `activate_skill`（技能說明後面每一步都要照著做）
- 編號：0364 已由 A1（回合存檔點）、0365 由 A5（背景指令提示）取用；本 PR 要在兩者之後合併，否則 Guard #28 報跳號
- 日期：2026-12-22
- 決策者：維護者（總覽板第 290 項「全部照建議」核准第二批計畫第 6 版；一頁計畫第 2 題甲：一輪之內只整理送給模型的那一份，存檔不動，禁令 28 補一句）
- 修訂：[ADR-0092](0092-context-window-token-sliding-window.md)／禁令 28 的範圍（一輪中只整理送給模型的副本不算剪裁）；[ADR-0244](0244-model-layer-stage-1b.md)（`StopReason` 多 `context_too_long`）；[ADR-0248](0248-model-layer-stage-3b.md)（retry 多一種分類、清掉後只再送一次）；[ADR-0254](0254-iso-c1-small-fixes-and-execution-gaps.md)（讀到 context window 上限不再當成寫到輸出上限）；[ADR-0318](0318-stop-timeout-failure-made-clear.md)（Claude 子代理讀到上限改報模型失敗）；[ADR-0363](0363-soul-basic-tools.md) PR 3a（內容太長時圖也換掉，不算拒絕）；[ADR-0365](0365-background-command-notices.md)（已知限制：清掉時通知留著；`execute_to_queue` 多 `notices`、`take_and_attach`）
- 相關：[ADR-0292](0292-hooks.md)（StopFailure 對外名稱照舊）、[ADR-0322](0322-who-said-it-and-which-conversation.md)（新的小提示種類）、[ADR-0331](0331-complexity-ratchet.md)（從 `run_react_loop` 抽出函式，基準 70 → 69）
- 影響範圍：ToukaProxy 新 `services/context_room.py`；`handlers/adapters/base.py`（`ResultSlots`、`text_setter`、`clear_old_tool_results`、`StopReason`、`ToolResult.notices`）、`services/command_notices.py`（`take_and_attach`）、`services/tool_executor.py`（`execute_to_queue` 的 `notices`）、四家 adapter、`handlers/adapters/retry.py`、`handlers/react_core.py`、`services/tool_images.py`、`services/project_rules_context.py`、`services/completion.py`、`utils/turn_notices.py`、`utils/review_codes.py`；ToukaChat `lib/chat/turnNotices.ts`、`components/chat/GenerationFailedNotice.tsx`、翻譯

## 背景

- 同一則回覆裡，每呼叫一次模型就把前面全部重送；工具結果只增不減（`react_core.py` 的 `append_assistant_turn`、`append_tool_results`）。工具用得多的一輪會中途超過模型能讀的範圍。
- 廠商回「太長」（400）歸成 `invalid_request`，不重試，這一輪直接結束。
- Claude 回 200、`stop_reason=model_context_window_exceeded` 被當成寫到輸出上限（`max_tokens`），模型會被叫去「分段重寫」，其實問題是輸入太長。

## 決定

1. **只改這一輪送出去的那份。** 四家 adapter 的請求（`kwargs["messages"]`、`payload["messages"]`、`payload["contents"]`、`kwargs["input"]`）只活在 `run_react_loop` 裡；存檔走 `tool_result` 事件與 `tool_step_collector`，不動。審查員的輸入來自 `ReviewRequest`（工具名、參數、`user_intent`、資料庫裡的在場資料），不讀 adapter 的請求，也不變。跨輪行為不變。
2. **怎麼清。** 每個工具結果接進請求時登記一個「換成一句話」的函式（`ResultSlots`，比照圖的 `SentImage`）。清的時候由舊到新換成 `CLEARED_RESULT_NOTE`（英文，和 `OLD_IMAGE_NOTE` 一致；意思是「較早的工具結果已清掉；那次呼叫已經做過，不要只為了看結果重做；需要時重讀檔案或重跑唯讀查詢」）。不寫「再呼叫一次」：清掉的可能是指令、派工、git 寫入或送訊息，重跑會重複副作用與花費；權限閘照常把關，但 Auto 與 YOLO 本來就放行的範圍內仍會重做。清過的不再清，所以一定會停。
   - 最近一步的結果一律留著。
   - 不清：比 `MIN_CLEARED_CHARS`（1,000 字）短的（省不到空間；拒絕、錯誤、核准說明多半很短，留著免得模型重試已被拒的動作），與 `ask_user` 的回答（人的回答，清掉模型會再問一次）。
   - 只清這一輪自己接的結果：拒絕佔位、插話、客戶端帶進來的較早工具結果都不登記。
   - 要留的個數（`keep_last`）比登記的多時全部留著：`ResultSlots.clear` 與 `ContextRoom.cleared` 都把結尾夾在 0 以上，兩邊同步（不然負數切片會清掉最舊的、帳卻沒扣）。現在的呼叫端碰不到，是給 `clear_old_tool_results` 這個公開方法與 B4 的保險。
3. **什麼時候清（主動）。** 每接完一步工具結果，估計下一次送出的量＝上一次廠商回報的總輸入＋輸出，加上之後新接的估計（文字照 `estimate_tokens`、圖 `IMAGE_TOKENS`）。廠商這一次沒回報用量時，改用入帳時估計的整份請求（`record_partial_usage` 回的 `PartialUsage.total_input`）與輸出：這樣主動清理也看得到系統提示與歷史，這一次也算成功的一輪，`resent` 照樣重設（`react_core._estimated_size`）。超過 context window 的 `CLEAR_AT_SHARE`（75%）就從最舊的開始清，一次清到 `CLEAR_TO_SHARE`（50%）以下或沒得清為止。一次清一大段：每改一次前面的訊息，提示快取就從那裡失效（比照 `tool_images` 的 `KEEP_*`）。問使用者沒等到回答而結束的那一輪不清。
4. **太長時自救（被動）。** 觸發：廠商回 `context_too_long`（400 本文或 200 之後的錯誤事件），或 Claude 回 200 且 `model_context_window_exceeded`。做法：最近一步以外、可以清的全部清掉；請求裡有圖也全部換成 `OLD_IMAGE_NOTE`（空間問題，不算拒絕，之後的工具照樣收圖）；**只再送一次**（`ContextRoom.resent`），下一次成功的一輪（廠商回報用量，沒回報時用估計值）之後才能再來一次。再送還是太長、或根本沒得清，就以 `context_too_long` 失敗。Claude 讀到上限那一輪的半截回覆不顯示、工具不執行、插話留到再送成功才算送達、不扣工具輪，用量照記一次。
5. **錯誤分類。** `retry.py` 新增 `context_too_long`，只從本文的代碼或原文認出來，狀態碼表不變（400／413／415／422 仍是 `invalid_request`，圖片前例照舊；413 是位元組超過上限，照圖片前例）。`on_status` 多一個只能用關鍵字給的 `code`，不改成傳 `body`（OpenAI 系傳了 body，429 沒有 retry-after 時會改讀 Google 式 RetryInfo，改變等待秒數）。`context_too_long` 加進 `KNOWN_ERROR_TYPES`。
6. **StopFailure hook 對外名稱不變。** `context_too_long` 對 hook 仍是 `invalid_request`（`retry.stop_failure_type`），使用者對 `invalid_request` 設的 hook 照樣收到。Claude 200 讀到上限、沒得清而失敗是新增的一次 StopFailure（以前算正常結束），名稱也是 `invalid_request`。`context["model_error_type"]` 與畫面的 `generation_failure` 用新的 `context_too_long`。
7. **清理之後**，這一輪已帶過的子資料夾專案規則重設（`forget_shown_rules`：清空「已帶過」，每輪 32KB 的合計額度也重新算），用到時再帶：規則接在被清掉的結果後面。全部重設比較保守，不漏帶，代價是可能重複：每次重設之後，同一份規則最多再帶一次；帶規則的那個結果如果很短（合起來不到 `MIN_CLEARED_CHARS`）或在最近一步，不會被清，原來那份還在，所以清很多次時請求裡可能留著好幾份相同的規則（見已知限制）。重設後要等下一次碰到那個資料夾的工具結果才會再帶，可能在寫入之後；這和每一輪開始時的語意相同。根目錄那份在系統提示裡，不受影響；子代理用自己的 `fresh()`。
   - 和 A5（背景指令提示，[ADR-0365](0365-background-command-notices.md)；本 PR 排在它之後合併）一起時：背景指令結束的通知接在下一個工具結果後面，取走就算看過，同一輪不會再給、下一輪的 `<continuity>` 也不再列。所以那個結果被清掉時**通知留著**：換成那句話，後面接著原本那一段通知（`context_room.cleared_text`），執行編號、結果、結束碼、最後一行與「用 `get_command_result` 看全文」都還在。不留的話，模型只在清掉前看過一次；開指令那一步的結果（帶執行編號）也可能已經清掉，模型就不知道哪條指令結束、失敗了沒有。
   - 留的那一段由 `tool_executor` 交出來（`execute_to_queue` 的 `notices` 收下 `take_and_attach` 接上的那一段，`react_core` 放進 `ToolResult.notices`），**不從結果文字裡找**：工具輸出可以自己寫一段假的 `<command_notices>`，那種照樣整段清掉。通知是 Touka 產生的資料（最後一行已遮金鑰、中和區塊標籤），最多 10 筆，留著不多佔空間。
   - 結果本身的長短才算：`result_clearable` 扣掉通知的長度，結果本身不到 `MIN_CLEARED_CHARS` 的，接了很長的通知也不清（通知反正留著，省不到）；`ContextRoom` 的估計也不把通知算成清得掉。JSON 結果的通知原本是 `command_notices` 鍵，清掉後是接在那句話後面的同一段文字；JSON 結果的長短是約略算的：通知是重新組 JSON 接上的，鍵名、換行與引號的跳脫會多出幾十字，所以本身約 950～999 字的 JSON 結果仍可能被當成可以清（清了照樣省得到空間，沒有害處）。只改送給模型的那份（禁令 28），存檔與畫面不帶通知，照舊；小提示照樣一輪一則。
8. **小提示。** `turn_notice` 新種類 `context_trimmed`（參數 `count`＝這一輪到目前為止清掉的總數；用 `count` 是因為 i18next 只看這個名字選單複數），整回合的提示。一輪只留一則：每清一次照樣送一個事件，但帶的是總數，存檔（`turn_notices.add_notice`）與畫面（`turnNotices.addNotice`）用後一則蓋掉同種類的前一則、位置不變，清單滿了也照樣更新（兩邊的 `REPLACED_NOTICE_KINDS` 一字不差，測試比對）；所以每一步都清時網頁不會出現幾十行，也不吃掉每個節點 50 則的上限（VS Code 擴充照舊逐則顯示）。蓋掉而不是相加，重送或重播同一個事件也不會算兩次。前端翻譯「已清掉較早的 {{count}} 個工具結果，騰出空間讓這一輪繼續做。」；英文分 `context_trimmed_one`／`context_trimmed_other`。
9. **其他呼叫點。** `complete_once` 的 `_FAILURES` 加 `context_too_long`（不然會 KeyError）；審查員統計 `FAILURE_CODES` 加 `context_too_long → failed_other`（和原本的 `max_tokens` 同一類）。子代理讀到上限改走 `SubagentModelError("context_too_long")`，不再是 `SubagentCutOffError`。

## 廠商原文（查證狀態）

誤判的後果只是多清一次再送，不會放寬任何權限。

| 廠商 | 認法 | 查證 |
|---|---|---|
| Anthropic | 400 `invalid_request_error`「prompt is too long」；200 `stop_reason: "model_context_window_exceeded"` | 2026-12-22，<https://platform.claude.com/docs/en/build-with-claude/context-windows> |
| Anthropic 舊型號 | 「exceed context limit」 | 沒查證 |
| OpenAI Chat 與相容（DeepSeek 等） | 代碼 `context_length_exceeded`；「maximum context length is」 | 沒查證（官方錯誤碼頁 <https://developers.openai.com/api/docs/guides/error-codes> 2026-12-22 沒有寫） |
| OpenAI Responses | 代碼 `context_length_exceeded`；「exceeds the context window」 | 沒查證 |
| xAI | 「maximum prompt length is」 | 沒查證 |
| Gemini | 400 `INVALID_ARGUMENT`「input … exceeds the maximum number of tokens」（「token count」會被遮憑證的規則遮掉，不比對那幾個字） | 沒查證 |

## Context window 規格表（沒有改）

計畫要在 `context_window_registry.py` 加上目前的型號。2026-12-22 查官方模型表（<https://platform.claude.com/docs/en/about-claude/models/overview>）：Claude Opus 4.6 起、Sonnet 4.6 起、5.x 全系列都是 1M，Opus 4.5／Sonnet 4.5／Haiku 4.5 以前是 200K。這張表也是家對話滑動視窗（禁令 28）與 ContextMeter 的分母：改成 1M 會讓家對話送出的內容最多變成 5 倍，花費跟著變，超出 A4 的範圍。所以這個 PR **不改規格表**，一輪內清理對這些型號用 200K 當分母，會比較早清（偏保守）。其他廠商的型號也沒查證，照 `_default` 128K；`gpt-5`、`gpt-6-*` 對不到表（`gpt-4` 是比對子字串），也是 128K，到 96K 就清。影響是偏保守：比較早清、提示快取比較早失效、多花一點錢，不會讓請求變大。

**對目前主力型號的實際影響（B4 合併前）**：Claude Opus 4.6 起、Sonnet 4.6 起與 5.x 實際有 1M，但規格表比對子字串，`claude-opus-4-6` 對到 `claude-opus-4`、5.x 只對到 `claude`，兩者都是 200K。所以一輪內清理在估計約 **150K**（200K 的 75%）就開始清、清到約 100K；照實際的 1M 要到約 750K 才清、清到約 500K。A4 之前這些型號在 150K～1M 之間一律不清。估計的是整份請求（系統提示＋全部歷史＋這一輪新接的），不只是一輪內累計；家對話的滑動視窗預設關閉，所以請求本身已超過 150K 的長對話，從第 2 步起每一步都會把上一步可以清的結果清掉，模型等於只看得到最近一步的長結果，要用時得重讀。多付的是提示快取失效（每清一次，快取從被改的位置之後失效、要重新寫入）；請求不會因此變大，存檔與畫面不變。這個情況會持續到 B4 改表為止。

**決定（継初，2026-12-22）**：改表移到 B4，和家對話的上限一起做（B4 本來就處理送出前超過上限的一輪內整理）。這是同一批計畫內的先後調整，不是刪掉：B4 改表時要同時給家對話滑動視窗另設上限，免得家對話送出的內容變大；不另開一張只給一輪內清理用的表，那會變成兩個 SSOT。計畫（第二批附錄開頭的核准後註記）已把改表記成獨立的一項：B4 如果被砍，這一項仍要單獨做成小 PR，不跟著砍。

**ADR-0369 已改（2026-12-22）**：Claude 4.6 以後與 5.x 改成真的 1M；同一張表每列多一欄家對話上限（Claude 1M 型號 200K），滑動視窗改用 `get_home_window`，一輪內清理用真的 1M（見 [ADR-0369](0369-in-turn-compaction.md) 決定 12）。

## 已知限制

- 最近一步單獨就太大時仍會失敗。
- 沒有回報用量的廠商只能靠估計：主動清理用估計的整份請求（`estimate_tokens` 寧高估，所以會比有回報的廠商早一點清），被動自救照樣只在下一次成功之後才能再來一次。
- Claude 讀到上限、沒得清時，原本會顯示的半截文字改成失敗訊息。
- 子資料夾規則：每次重設之後最多再帶一次；帶規則的結果很短（合起來不到 1,000 字）或在最近一步時不會被清，清很多次時請求裡可能留著好幾份相同的規則，每輪 32KB 的合計額度也跟著重新算。只多佔空間，不是安全問題（規則本來就要給）。精確的做法是只重設規則接在被清掉結果上的那些資料夾，要在登記結果時記下它帶了哪些資料夾，跨 `tool_executor` 與四家 adapter，留到 B4 一起看。
- 和 A5 一起時，清掉的結果後面的背景指令通知留著，同一輪之後的每一次送出都帶著同一段（見決定 7）；清很多次也不會變多，因為清過的不再清。
- 群聊時每位成員各算各的，存檔與畫面只留最後一位成員的數字。
- `resent` 在現在的做法下也是多一道保險：一次自救已把最近一步以外的全部清掉、圖全部換掉，再送一次之前不會出現新的可清內容。
- 思考區塊綁定歷史的型號（Claude 5.5 三型號、Fable／Mythos 5.1、5.2）：原地清掉較早的結果、換掉圖，會讓之後的思考區塊通不過廠商的歷史檢查而 400（Fable 5.2、Mythos 5.2 對所有帳號都擋，Mythos 5.1 在 Claude API、Vertex、Foundry 預設也擋；其他型號在設 `prefix_mismatch_behavior: "error"` 時擋，沒設時也可能擋）。**已由 [ADR-0369](0369-in-turn-compaction.md) 決定 11 處理**：照官方（claude-api skill `shared/model-migration.md`「Breaking change 3: thinking blocks are preserved only in the conversation that produced them」；2026-12-22 查證）的做法，清理與換圖時拿掉被改的那一步之後每一則 assistant 訊息裡的 `thinking`／`redacted_thinking`，那一步與之前的留著；拿掉的是這一輪的請求本身，之後每次送出都一樣。其他型號與其他三家不動。代價是那幾步的推理模型讀不到了。清理一定發生在工具往來中，最新那一步的思考也會拿掉，和官方「不在工具往來中拿掉」的建議不同，是記錄過的決定，還沒用真的廠商驗證（見 ADR-0369 決定 11）。

## 驗證

- 先寫會失敗的測試：`tests/unit/test_tool_result_clearing.py`、`tests/proxy/upstream/test_tool_result_clearing_wire.py`、`tests/unit/test_project_rules_context_security.py` 新增三題；對原本的程式跑時都在收集階段因為缺少功能而失敗。第 2 輪審查的修正也先寫會失敗的測試：四家 `keep_last` 比登記的多、每一步都清時小提示帶總數且只存一則（後端 `add_notice`、前端 `addNotice`）、英文單複數、沒回報用量時用估計的整份請求與之後還能再自救。
- 沒到門檻時四家每一輪送出的內容和不清理時一字不差（wire golden）；characterization goldens 一行都沒改。
- 改壞驗證（先跑綠基準）：拿掉「留最近一步」、拿掉 `resent`、`model_context_window_exceeded` 改回 `max_tokens`、不呼叫 `forget_shown_rules`、兩個門檻寫成 0、被動自救不換圖、`stop_failure_type` 直接回原值、拿掉 `ask_user` 例外，各自讓對應的測試變紅。第 2 輪：`ResultSlots.clear` 拿掉夾 0、`add_notice`／`addNotice` 不蓋掉前一則、小提示帶這一次的個數而不是總數、沒回報用量時不給估計、英文少了單數鍵、前端 `REPLACED_NOTICE_KINDS` 和後端不一致，各自讓對應的測試變紅；`ContextRoom.cleared` 拿掉夾 0 不會變紅，因為負數結尾在那裡本來就是空範圍、`max` 也不會往回走，夾 0 是為了和 `ResultSlots` 寫法一致。
- A5 合進來之後（背景指令通知留著）：先寫會失敗的測試——四家 adapter 合約（文字、帶圖）、`ResultSlots` 文字與 JSON 結果、假的 `<command_notices>` 不留、短結果不因通知變成可清、估計不把通知算成清得掉、`tool_executor` 交出接上的那一段、整輪（OpenAI 相容、假上游）清掉後下一次送出還帶著通知。對原本的程式跑時，通知留著的那幾題因為缺少欄位與參數失敗；另把整輪那題的假執行器改成不靠新參數，確認原本的程式確實把通知一起清掉（斷言失敗）。改壞驗證：`ResultSlots.clear` 不留通知（11 題紅）、`react_core` 不把通知放進 `ToolResult`、`take_and_attach` 不交出、長短照算通知、估計把通知算成清得掉，各自讓對應的測試變紅。
- 實際驗證：`ToukaChat/e2e-real/context-trim.spec.ts`。

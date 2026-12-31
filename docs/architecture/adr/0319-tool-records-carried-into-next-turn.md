# ADR-0319：做過的事帶進下一輪（可視性第三批）

- 狀態：✅ 已實作（PR 1 超過約 650 行，照計畫拆兩個：PR 1a 後端寫法、心跳歷史、照抄偵測，2026-11-17；PR 1b 網頁對話的前端寫法，2026-11-17；PR 2 後端記下工具步驟，2026-11-17；PR 3 家與子對話，2026-11-17；PR 4 子代理與 SNS 頻道，2026-11-18）
- Amended by [ADR-0372](0372-turn-limits-and-spend-cap.md)：每則超過 30 步時丟最舊的已完成步驟；沒做完就停下的那則（`interrupted`，2026-12-24 起也含使用者按停止的 `generationStopped`）先詳寫最後 6 步，較早的併成一行、步數含沒存下來的。
- Amended by [ADR-0382](0382-full-record-of-every-reply.md)：節點存的步驟照舊是縮短版；截短之前的全文另外存在 `turn_records`，掛在同一則底下。`append_node` 多一個 `reply_id`，心跳與社群的那則先定好編號。
- 日期：2026-11-17
- 決策者：維護者（一頁計畫第 2.1 版，總覽板第 80 項回「全部照建議」：每一輪帶工具名、參數開頭、成敗、結果開頭 80 字；PR 1 合併前小量試真模型）
- 相關：[ADR-0249](0249-model-layer-stage-4a-4b.md)（插話標註放回那一則回覆）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（停止、出錯的記號）、[ADR-0036](0036-unified-round-count-ssot.md)（輪數）
- 修訂：[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)（第 6 點：只用了工具的回覆不再是空白）、[ADR-0081](0081-resumable-stream-cursor-buffer.md)、[ADR-0302](0302-chat-trim-waits-for-closing-save.md)（PR 2：後端文字版存檔帶工具步驟）、[ADR-0260](0260-home-message-outbound-whitelist.md)、[ADR-0305](0305-soul-prelude-mainline.md)（PR 3：家原文帶簡短紀錄）、[ADR-0307](0307-home-handover-work.md)（PR 3：頻道心跳回報、摘要關閉的註記）、[ADR-0267](0267-trusted-activity-timeline-and-continuity-v1.md)（PR 3：還沒回報那一行；PR 4：最近結束的子代理那一行）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（PR 4：決定 6 多列最近結束的子代理）；PR 4 的 SNS 頻道歷史也修訂 ADR-0307 決定 8
- 被修訂：2026-12-28 決定 1、6：網頁一般對話的歷史改由後端 `utils/web_history.py` 從存檔組，和前端 `buildApiHistory` 逐字相同；`annotate_history` 多一個 `tool_records`，群聊自己的歷史給 `False`、不加紀錄（by [ADR-0386](0386-chat-sends-only-the-new-message.md)）；2026-12-27 決定 5、9：別段對話的原話多一個出口——自動想起，只放文字、不帶任何工具紀錄，假的紀錄標記照換；想起過東西的那則回覆，工具紀錄前面多一行「系統當時想起」，和紀錄一樣只有系統加的才算（by [ADR-0385](0385-recall-past-talks.md)）；2026-12-17 第 12 點「最近結束」也列等它做完與群組裡另存了全文的子代理（by [ADR-0359](0359-subagent-output-and-steps-visible.md)）；2026-11-18 工具幻覺與照抄紀錄的警告改成畫面上的小提示，不再寫在回覆文字裡（by [ADR-0322](0322-who-said-it-and-which-conversation.md) 決定 9）；2026-11-19 決定 8 心跳不再切段，一個脈衝存一則（by [ADR-0323](0323-group-heartbeat-home-tool-results.md) PR 2）；2026-11-19 決定 11：子對話與心跳頻道的 `<continuity>` 寫出自己的編號，對得上回報的標頭（by [ADR-0323](0323-group-heartbeat-home-tool-results.md) PR 3）；2026-11-20 決定 4 的遮蔽差異與已知限制、決定 7 的多段內容已處理（by [ADR-0324](0324-subagent-results-out-of-agent-reach.md) PR 2）
- 影響範圍：PR 1a：`ToukaProxy/src/utils/tool_records.py`（新）、`utils/tool_record_marks.py`（新）、`utils/interjection_notes.py`、`utils/history_manager.py`、`utils/time_utils.py`、`services/guard_service.py`、`handlers/react_core.py`、`routers/heartbeat.py`、黃金案例檔 `ToukaChat/src/lib/chat/__tests__/toolRecords.golden.json`；PR 1b：前端 `lib/chat/toolRecords.ts`（新）、`lib/chat/buildApiMessage.ts`、`lib/stream_tree.ts`、`lib/tree_history.ts`、`lib/providers/StreamRegistryProvider.tsx`、`lib/chat/messageNavigation.ts`（匯出 `GROUP_CHAT_ID`）、`lib/export-utils.ts`、`lib/tool_result.ts`、`components/sidebar/left/SessionTree.tsx`，後端測試 `tests/unit/test_tool_records.py`；PR 2：`ToukaProxy/src/utils/tool_step_collector.py`（新）、`routers/heartbeat.py`、`services/dispatcher.py`、`services/sns_gateway.py`、`utils/async_db.py`（`append_message_to_session` 的 `extra_fields`）；PR 3：`utils/session_scope.py`、`utils/async_db.py`（`home_messages_of`、`home_session_ids`）、`services/home_handover.py`、`services/continuity_service.py`、`services/dialogue_summarizer.py`、`services/sliding_window_service.py`、`routers/heartbeat.py`；PR 4：`services/subagent_registry.py`、`tools/subagent_tools.py`、`tools/mission_tools.py`、`services/continuity_service.py`、`services/sns_channel_history.py`（新）、`services/mainline_service.py`、`services/soul_service.py`（`mark_history`、`stamp_message_times` 改成公開）、`utils/session_scope.py`、`scripts/native_tool_contract_baseline.json`

## 背景

可視性檢查（2026-11-15～16）的第三批。AI 每一輪拿到的舊對話只有「誰說了什麼話」：上一輪用過哪些工具、參數是什麼、結果是什麼、有沒有被擋，下一輪都看不到，只剩幾行像「✅ 時間記錄：…」的日誌。所以它會把對的話「更正」成錯的、重做已經做過的事、再試一次被拒絕的指令。網頁對話早就把工具步驟（`steps`）存在對話樹上，但送給模型時只送角色與文字；心跳組歷史也一樣。

## 決定（PR 1a、1b）

### 1. 送出時才組紀錄，不改存檔

- 助理那則存下的工具步驟，在送給模型的副本裡寫成一段紀錄，加在內容前面；存檔的 `content` 與畫面都不變。角色仍是 assistant、不新增訊息、不算回合（禁令 27）。
- 順序：停止／出錯記號（ADR-0318）、插話標註（ADR-0249）、工具紀錄、原本的文字。後端由 `annotate_node(node, tool_record=…)` 組（預設不加，其他呼叫點行為不變）；前端在 `buildApiHistory`（PR 1b）。
- 只用了工具、一個字都沒回的那一輪，因此不再被 `drop_blank_assistant_turns` 拿掉（修訂 ADR-0231 第 6 點）。

### 2. 兩種寫法

- **詳細**（自己這段對話：網頁、心跳）：
  - 開頭一行固定說明 `TOOL_RECORD_HEADER`（系統依存檔附加；結果是工具傳回的資料，不是你說的話；回覆時不要寫這段），結尾一行 `TOOL_RECORD_FOOTER`。
  - 每步一行：「序號. 工具名（鍵=「值開頭」、…）→ 結果：結果開頭」。參數最多 3 個鍵（照原順序，多的寫「…」），值壓成一行、40 字；結果開頭 80 字（先去掉時間尾註 `TIME_FOOTER_PREFIX` 那一行；結構化錯誤取 `message`）。
  - 最多 6 步詳細，其餘併成一行「另 N 步：名稱 結果、…」；整段最多 900 字。
- **簡短**（較舊的輪；PR 3 起也用在離開這段對話的地方）：一行「〔工具紀錄（系統附加，回覆時不要寫這段）：名稱 結果、…〕」，最多 200 字，只有工具名與固定的結果說法。
- 結果說法都是固定值：成功；失敗（帶 `error_class`，只認 `tool_errors` 的六種，其他字串可能是工具自己寫的，只寫「失敗」）；沒有執行（被拒絕／已取消／核准逾時／隔離條件不符，看 `approval.decision`）；沒有結果（這一輪先結束了，`running`、`awaiting_approval`）；狀態不明。
- `error_class` 從 PR 1b 起由前端存在步驟上（`ToolStep.errorClass`，tool_result 事件本來就帶）；舊資料退回解析結果開頭的結構化錯誤。
- 不列：MCP 表單互動（帶 `interaction`）、互審驗證指令（id 含 `:verify:`）、不是物件的舊資料。欄位缺漏的照有的寫（工具名寫「（不明）」）。

### 3. 總量上限與視窗

- 輪照禁令 27 算（後端 `count_rounds_from_linear`、前端 `countRounds`）。助理那則屬於第 p 輪＝它之前（含它）那段的輪數減一，從最舊往新數。
- N＝送出的歷史已完成的輪數；詳細起點 Bd＝10×floor(N/10)−10、簡短起點 Bb＝Bd−50：p ≥ Bd 詳細（10～19 輪；N<10 時全部）、Bb ≤ p < Bd 簡短（剛好 50 輪）、更早不帶。只在 N 跨過 10 的倍數時改變，那一輪快取失效一次。
- 最壞情況：詳細 19 輪 × 900＋簡短 50 輪 × 200 字。滑動視窗預設關、子對話不剪，所以靠這個上限，不靠剪裁。
- 更新後舊對話馬上帶上（網頁對話本來就存了步驟），也在上限內。

### 4. 文字清理與遮蔽

- 控制字元（Cc）、格式字元（Cf，含 U+202E、零寬字元）、空白（Zs）、行與段分隔換成一個空白（字元集照 Unicode 16 寫死在 `SPACE_CLASS`，前後端不受各自 Unicode 版本影響）。
- 遮蔽沿用 `utils/secrets.py`：鍵名用 `is_secret_key`（2026-11-20 起紀錄改用 `is_record_secret_key`，多認 `Authorization`，ADR-0324；參數遞迴套用，巢狀也遮；`max_tokens`、`callback_token` 這類名字會一起被遮，接受）；值與結果開頭用公開的 `redact_secrets_from_content`。前端複製同一組樣式，pytest 讀前端檔核對樣式本體與旗標（前端編譯目標沒有 `s` 旗標，後端 DOTALL 的「.」寫成 `[\s\S]`）。
- 壓成一行後先截到 `MAX_SCAN_CHARS`（8192 個 code point）再遮蔽，擋住超長結果讓正規式變慢；截斷點落在金鑰中間時那一段可能遮不到，但只有出現在最前面 80 字的才會被送出。前端照 code point 計數（`Array.from`），不用 UTF-16 的 `slice`，否則 emoji 多時兩邊的截斷點會不同。
- 角括號與〔〕換成全形（＜＞［］），最後照 code point 截斷（emoji 不會被切壞）。
- 已知差異（黃金案例放不進，這批不改）：
  - Python 的 `\b` 認中文是字，`金鑰sk-…` 這種前面直接接中文的金鑰後端不遮、前端會遮（`utils/secrets.py` 原有行為）。已處理：樣式加 `re.ASCII`（ADR-0324 PR 2）。
  - 大小寫不分的比對（鍵名），Python 在 Unicode 下把 `ſ`、`K`（U+212A）這類字也當英文字母，`ſecret` 後端會遮、前端不遮。`secrets.py` 加 `re.ASCII` 能一起消掉這兩項（後端只會遮得更多），但會影響其他用到遮蔽的地方，要另外評估。已處理：同一個 `re.ASCII`，空白另寫成明確字元集，兩邊都不遮這幾種怪字母（ADR-0324 PR 2）。「後端只會遮得更多」不完全對：權杖裡含這幾種怪字母等極端寫法改成不遮，見 ADR-0324 決定 5。
  - 不是字串的參數與結果寫成 JSON 時，數字與鍵的順序兩邊寫法不同（`30.0`、`1e16`、超過 2^53 的整數、整數樣式的鍵；Python 另外接受 `NaN`）。網頁存下的步驟已經被 JS 解析過，所以現在兩邊一致；PR 2 起後端自己存的步驟才會遇到，到時決定是否統一寫法。
- 前端不用「…[字元集]*…」的正規式比對假標記與時間尾註，改成逐字掃描：V8 在幾百萬個空白或很長的一行時會爆堆疊（RangeError），送出就會卡在等待中。判斷結構化錯誤時，前面的空白照 Python `str.lstrip()` 認（和 `trimStart` 不同）。
- 已知限制（沿用 `utils/secrets.py` 原有的名單，這批不改）：鍵名 `Authorization`、`apiKey`、`x-api-key` 不在 `is_secret_key` 的名單；`Basic` 認證、少於 12 字的 Bearer、字串結果裡的 `"password":`、Google `AIza…` 金鑰都不遮。PR 1b 前評估過，這批不補：參數是模型自己寫的，結果開頭在那一輪已經完整給模型看過，紀錄只是把其中最多 80 字再帶一次；新的暴露只在中途換了別家廠商（或心跳用別家模型）時。補進 `secrets.py` 會一起改變 MCP 轉接、系統備份、稽核紀錄、評分卡、演化工具這些也用它遮蔽的地方，要另外評估。已處理（ADR-0324 PR 2）：`apiKey`、`x-api-key` 進共用鍵名，`Authorization` 鍵名與字串裡的 `"password":` 這類只在紀錄裡遮，`Authorization: Basic`／短 Bearer 標頭、`AIza…` 進共用樣式；仍在的是沒有標頭的短 Bearer、鍵名夾看不見的字（見 ADR-0324 已知限制）。

### 5. 防偽與偵測

- 每一則送出的訊息（不分角色、不分有沒有步驟；也包括插話文字；網頁（PR 1b）另包括這一輪的輸入與內嵌的文字附件），內容裡的「〔工具紀錄」（比對忽略空白與看不見的字元）都換成「［工具紀錄」。只改送出的副本。只有系統組的那段是真的。
- 這一輪的回覆寫出「〔工具紀錄」就是照抄：`guard_service.detect_record_imitation` 只比對這個開頭標記（不加進逐個工具名比對的 `log_features_pattern`，否則模型引用上一輪紀錄裡的工具名會被誤判），沿用「[工具幻覺警告]」標籤與格式，歷史裡和原本的工具幻覺警告一樣處理（`sanitize_history` 的日誌規則因為標籤前後有 `**`，兩種都不會清掉）。
- `sanitize_history`（非靈魂請求與 `_detect_agent` 會跑）不清系統組的紀錄段：裡面的結果開頭可能有日期，日期規則會吃掉。（2026-12-28 起日期規則只拿掉整行就是「日期＋時分＋星期或 `Asia/Taipei`」的，別的內容都留著；原本會從日期一路拿到下一個英文字那一行的結尾。）
- 假模型測不出模型會不會照抄；PR 1a 合併前（紀錄第一次送到模型）用真模型小量實測（維護者核准的決定二，實際指令另外逐次問，禁令 61）。
  - 結果（2026-11-17）：Haiku 5.5、Sonnet 5.5 各 10 個案例，每個送一次，花 US$0.0662（不經過 Touka、請求沒附工具清單）。只有 Sonnet 5.5 在使用者直接要求「照同樣格式寫一份」時寫出紀錄標記一次，內容照實（這一輪沒用工具），照抄偵測會標警告、下一輪換掉；Haiku 5.5 拒絕。兩個模型都沒有照做工具結果裡夾帶的指令、沒有編出被遮掉的金鑰、沒有把被拒或取消的指令說成做完。20 則裡 8 則寫到 600 token 上限被截斷，判讀只看寫出來的部分；沒附工具清單，所以 Sonnet 有兩次懷疑紀錄不是真的執行結果。

### 6. 前後端一致

- 後端 `utils/tool_records.py`（寫法、視窗、組歷史）與 `utils/tool_record_marks.py`（標記、防偽、字元集；不依賴其他專案模組，`history_manager` 與 `guard_service` 都能引用）；前端 `lib/chat/toolRecords.ts`（PR 1b）。
- 黃金案例檔 `ToukaChat/src/lib/chat/__tests__/toolRecords.golden.json`（步驟→兩種寫法、整段歷史、視窗 N＝9、10、19、20、69、70、假標記；看不見的字元寫成跳脫序列）。PR 1a 起 pytest 讀；PR 1b 起 vitest 也讀，兩邊輸出一字不差。
- 群聊對話自己的歷史不加紀錄（前端看 `GROUP_CHAT_ID`，和後端 `utils/mcp_request_identity.py` 的 `GROUP_MODEL` 同值，比對和後端分派一樣不分大小寫），假標記照換；無痕對話照加（前端組）（PR 1b）。

### 7. 心跳

- 心跳組歷史改用 `annotate_history(linear, level=RECORD_DETAILED)`。心跳在家跑時看得到網頁回合存下的步驟。心跳自己的工具步驟要到 PR 2 才會存下來。
- PR 1a 只處理心跳自己這段對話的歷史：換家時帶進來的舊家對話文字與摘要器還沒換假標記，PR 3（離開這段對話的地方）一起處理（已做，見第 9 點）；SNS 在 PR 4。
- 後端只換字串內容：內容是多段（list）的訊息不換；前端把多模態訊息存成 JSON 字串時，假標記中間夾的換行、tab 這類字元會被跳脫成兩個字元，也比對不到。列為已知限制。已處理：多段與 JSON 字串形式都換（ADR-0324 PR 2）。

## 決定（PR 2）

### 8. 後端記下工具步驟

- 心跳、網頁文字版存檔（分頁關掉時由後端存的那一份）、SNS 寫回時，`utils/tool_step_collector.py` 讀同一條串流的工具事件（`tool_start`、核准請求與結果、`tool_result`、`tool_stream`、例外），照前端 `applyEventToTree` 的規則配對，組成和前端 `ToolStep` 同形狀的步驟（含 `errorClass`），存在助理節點的 `steps`；下一輪照第 1～7 點寫成紀錄。
- 和前端不同：核准只存結果（`approval.decision`），沒有 execId 等可以再按的欄位；這一輪結束時還在等核准的只存「等核准」狀態、不存核准資料，畫面不會出現可按的核准卡。MCP 表單互動不是工具呼叫，不存。
- 存檔上限：結果 2,000 字、工具名與參數鍵名 200 字、每個參數值 500 字、整組參數 4,000 字（不是字串的值或整組參數序列化後超過就改存截斷的 JSON 字串；截成字串前先把秘密鍵名的值遮掉，因為之後的紀錄讀不回鍵名）、每則 30 步；截斷的結尾加「…（存檔時截斷）」。沒存的步驟數記在節點的 `stepsDropped`，只供診斷（紀錄與畫面都不讀）。工具串流的輸出每接一段都截回上限。
- 帶 NaN、Infinity 的事件整個略過：模型的參數可能被 Python 解析成這種值、照樣送進串流，但存檔不接受，存了會讓整則回覆存不進去（心跳整次中止、網頁停在保存不確定、SNS 不回覆）；前端 `JSON.parse` 失敗時也是整個略過。孤立的代理字元（lone surrogate）和文字本身一樣會讓存檔失敗，是原有的限制，這批不處理。
- 同一個 call_id 已經有步驟時又收到核准請求：前端另外新增一步，後端沿用原步驟、改回等核准（現在的事件順序不會發生）。
- 心跳：一個脈衝的步驟掛在那個脈衝最後寫入的助理節點（`TURN_SPLIT_PATTERN` 切段時也一樣〔2026-11-19 ADR-0323 PR 2：拿掉切段，一個脈衝只有一則〕）；只用了工具、一個字都沒寫的脈衝也寫一則內容空白的回覆，步驟才留得下來（段數照算）。心跳的對話在畫面上因此看得到工具卡。
- 網頁文字版存檔：存步驟；「沒有文字」改成「沒有文字也沒有步驟」才略過（`no_text`）。畫面收到終態後的富版存檔照舊整個覆蓋，所以這份只在分頁關掉、畫面沒存到時留下來（修訂 ADR-0081、ADR-0302）。
- SNS：回覆連同步驟存進對話（`append_message_to_session` 的 `extra_fields`）；只用了工具、沒有文字的也存，但不往外送。
- 不在範圍：沒有畫面保存契約的舊可續傳串流（`_pump_stream_to_buffer`）照舊只存文字。
- 後端收集的步驟由 Python 解析參數：同一則在網頁（JS 讀回存檔）與心跳寫出的數字寫法可能不同（第 4 點已知差異），只差在文字、不差在內容，這批不統一。

## 決定（PR 3）

### 9. 離開這段對話的地方只帶簡短紀錄

- 家原文（`async_db.home_messages_of`）：改用 `annotate_history(..., level=RECORD_BRIEF)`，助理那則只帶工具名與固定的結果說法（成功、失敗＋錯誤種類、沒有執行＋核准結果），不帶參數、結果開頭與自由文字原因；視窗同第 3 點，以家的線性路徑算輪數，詳細那一區也只帶簡短。每一則的假紀錄標記都換掉。外送仍只送角色與內容（修訂 ADR-0260）。主線帶家原文的地方都因此帶上：子對話、IDE、SNS 家模式、群聊成員，以及交接中的舊家（修訂 ADR-0305）；舊家尾端的額度照含紀錄的內容算。
- 〔2026-12-27 補充，ADR-0385〕自動想起放的以前的話連簡短紀錄都不帶：只有文字、日期、哪段對話、誰說的。要知道那一輪用過什麼工具，照編號去讀那一則。內容一樣過 `neutralize_record_markers`。換家時併進文字裡的紀錄與插話，先用 `without_notes` 拿掉，不會當成靈魂說的話。
- 〔2026-12-27 補充，ADR-0385〕想起過東西的那則回覆，下一輪起在工具紀錄前面多一行「〔系統當時想起…〕」：只有日期與編號（或提過幾次），後端組好存在小提示裡，前後端都只核對樣子、原樣接上（`utils/recalled_note.recall_note`、`lib/chat/recalledNote.ts`）。假的「〔系統當時想起」和假的「〔工具紀錄」一起換掉；它不算照抄紀錄，`detect_record_imitation` 不看它。群聊不寫工具紀錄，這一行照樣帶。
- 摘要員（`dialogue_summarizer._dialogue_lines`）：輸入也用簡短寫法、換掉假標記；指示說明那一段是系統依存檔附加的工具紀錄，要寫成「用了哪些工具、結果如何」，不要記成 AI 說的話，也不要照抄格式。只用了工具、沒寫文字的回覆因此也算有內容，子對話回報、退任摘要、剪裁摘要都會寫到它。視窗以送進摘要員的那一段算，那一段超過 60 輪時，最舊的部分不帶紀錄。摘要員的輸出存檔前也換掉假的紀錄標記：摘要進前情（system），不經過 `annotate_history`，照抄或被外人誘導寫出的標記不能原樣留下。
- 滑動視窗的本地估算（沒有權威用量時）：`sliding_window_service` 先用現在的輪數把整串照送出時的樣子組好（詳細），估算與切點都照它算，切的仍是存檔那串。共用的 `estimate_messages_tokens` 不動，它的其他呼叫者拿到的訊息已經含紀錄。

### 10. 家看得到子對話還沒回報

- 請求的對話是家、而且不是 SNS 觸發時，`<continuity>` 加一行「其他對話有新活動、還沒回報：N；最後活動時間」，時間標 `CONVERSATION_RECORD_TIME_NOTE`（`updatedAt` 可能來自使用者裝置）；沒有就不加。只放段數與時間，不放對話編號或內容（修訂 ADR-0267）。判斷是不是家只讀家的編號（`session_service.home_session_ids`），兩個家當作不是家。無痕本來就只有現在時間。
- 段數和寫回報用同一個判斷（`home_handover._has_unreported`：能回報的對話、有新內容、位置有效；忙不忙、閒置多久不看）。候選要解析每段子對話的內容，所以每個靈魂的結果記 5 分鐘（`UNREPORTED_CACHE_MS`，只在記憶體）。讀家失敗就不加這一行；算段數失敗寫「unknown (read failed)」。維護處理過子對話（寫回報或移位置）或寫了段落時清掉這個靈魂的快取（每一輪回合存好都會排維護，沒處理到子對話就不清，免得家裡連續聊天每輪都重新解析）；其他情況最多晚 5 分鐘（例如換了家但新家還沒開始用、重置），切回已經回報過的分支會一直算到閒置規則移動位置。
- 前情摘要關閉時，子對話照樣挑出來，但不叫模型：每個最後節點只寫一行來源註記（`report_note()`，同一節點寫過就只移位置），家不再沒消沒息。摘要開著、請求卻沒送出（沒金鑰、超預算）照舊冷卻、之後補寫，不寫註記，免得註記佔掉回報位置（修訂 ADR-0307）。寫註記也清掉這段的失敗次數；摘要關閉期間只寫了註記的內容，重開摘要後不回補。心跳頻道在摘要關閉時不走「跑完就寫」的路、交給閒置規則：註記沒有內容，每次多一行一樣的只會擠掉前情裡別的段落。排程頻繁、從不閒置 6 小時的頻道因此一直不寫註記，只出現在家裡那行「還沒回報」，這是預期的。

### 11. 頻道心跳的結果回到家

- 心跳跑在獨立頻道（`touka.hb.v1.*`，`session_scope.is_heartbeat_channel`）、至少完成一個脈衝時，結束排維護會帶上這段（`home_handover.schedule(identity, channel=...)`），這次維護就替它寫回報（摘要、去重、位置和子對話一樣）。同一頻道上次回報（位置移動）不到 6 小時就不寫（`CHANNEL_REPORT_EVERY_MS`）。計畫寫一小時；審查指出前情每多一段，這個靈魂所有對話的提示快取都要整段重寫一次，所以改成和子對話閒置一樣的 6 小時，頻道回報讓前情一天最多變 4 次。
- 一次回報只送最近 24 小時（`CHANNEL_REPORT_WINDOW_MS`；心跳寫的節點時間是伺服器時間）：頻道不剪，這版之前就有的頻道可能累積很久，更早的內容不補寫（和 ADR-0306 升級時不補寫歷史一致）；那段時間裡沒有內容就只移位置。
- 回報的對象改成 `session_scope.can_be_reported`（能當家的對話，加上心跳獨立頻道），閒置規則也接受心跳頻道，所以被間隔規則跳過的那段之後由閒置規則補寫，不會永遠回不了家。SNS 頻道與舊共享頻道照舊不寫（修訂 ADR-0307）。
- 已知限制：頻道心跳之後常在前情看到自己上一份回報，還認不出是自己的（家-5，第五批）。排程頻繁跑頻道時，一個頻道一天最多多 4 次摘要（便宜的摘要模型，輸出最多 800 token）。「等著寫回報的頻道」只記在記憶體，重啟就清掉，之後由閒置規則補寫。

## 決定（PR 4）

### 12. 下一輪看得到最近結束的子代理

- 背景派出（`dispatch_subagent` 回憑證的那種）的子代理結束時，`subagent_registry` 記一筆「最近結束」：標籤、派它的靈魂與對話、結束時間、結果種類（固定值 done／partial／failed／cancelled，和工具回覆的說法同一組）、讀結果的憑證、讀過沒有。`mission_tools(action="await_dispatch_result")` 拿到結果時標成讀過；等不到結果（逾時、憑證不明）不算。
- 每段對話只留最新 5 筆，2 小時後清掉；只在記憶體，Touka 重啟就沒有這一行（耐久的結果檔還在，用原本的憑證仍讀得到）。
- 同步派工與一次派多個：結果本來就在那次工具回覆裡（PR 1 起也進工具紀錄），不列。
- `<continuity>` 在「還在跑」那行旁邊加一行：標籤（`safe_ref`）、結果種類、多久前結束、讀過沒有，並附上讀結果的指令與憑證。讀過的也附：結果檔還在、可以重讀，讀過的那一輪的工具回覆之後只剩簡短紀錄，之後的回合要全文時靠這一行；讀過的寫明需要全文才重讀，免得白讀一次。憑證是系統產生的英數字串，派工當下就在工具回覆裡；工具紀錄會把 `callback_token` 當成金鑰遮掉，所以下一輪要靠這一行才知道怎麼讀。
- 無痕對話派出的不記（不留痕）；沒有對話（IDE）照「還在跑」的規則不列；SNS 觸發的請求不列，外人不該看到（修訂 ADR-0318 決定 6、ADR-0267）。心跳在同一段對話（家或頻道）派的也列。

### 13. SNS 頻道記得自己剛說過什麼

- SNS 用獨立頻道（`touka.sns.v1.*`，`session_scope.is_sns_channel`）時，主線在這一輪（最後一則）前面帶這個頻道最近的對話（`services/sns_channel_history.py`）：24 小時內、最多 10 則、估算最多 4,000 token，從新往舊收。SNS 存的節點時間是伺服器寫的；沒有時間的節點不帶。
- 整段是舊紀錄：每則標台北時間，包進 `source="sns_channel"` 的歷史資料界線，用和家原文同一套中和（`soul_service.mark_history`，原本的 `_mark_home_history` 改成公開共用；`stamp_message_times` 同）。助理那則只帶簡短紀錄（第 9 點），每則的假紀錄標記都換掉；只送角色與內容。
- 角色順序：第一則從外人那則開始；歷史裡相鄰兩則外人訊息（回覆失敗時只存了外人那則）合成一則；最後一則是外人訊息時，在界線裡註明「這一則沒有回覆」，不和這一輪的新訊息合併，相鄰的 user 交給轉接器處理。
- 在主線（SoulLayer）才加：使用者原意（MonitorLayer，給 Auto 審查員）與 UserPromptSubmit hook 都在它之前，只看得到這一輪。在 `sns_gateway` 組請求時就加的話，界線開頭會蓋在外人訊息的固定開頭前面，舊的外人訊息會被當成人類原話。
- 家模式已帶家原文（含 SNS 那幾則），不重複；SNS 群聊沒有對話編號，照舊；不是 SNS 觸發的請求（例如擁有者在網頁看頻道）不加。這樣 `<continuity>` 的「上一輪幾分鐘前」和看得到的內容對得上（修訂 ADR-0307 決定 8）。
- 安全：共用頻道裡的一則提示注入，以前只影響當下那一輪，帶歷史後會影響之後 24 小時內同一頻道的回覆；靠界線、中和、時間窗、則數與 token 上限壓低，助理那則不帶工具參數與結果。
- 已知限制：
  - 存檔的外人訊息沒有發言者，頻道裡有好幾個外人時分不出是誰說的；相鄰兩則合併時可能是不同的人。之後要分的話，候選做法是存一個雜湊過的發言者代號。
  - 擁有者在網頁寫進頻道的回合也在頻道紀錄裡，同樣會帶給之後觸發這個頻道的外人看（頻道本來就公開）；這幾則的時間可能是使用者裝置的時間，不是伺服器的。
  - token 上限是在包界線、合併與加註記之前估的，實際送出的會多一點；最新那一則單獨就超過上限時，整段不帶。
  - 兩個外人幾乎同時觸發時，後來的那一輪可能看到前一則還在回覆中，被註明成「沒有回覆」。
  - 非無痕時，`proxy_service.log_payload` 會把完整請求（含頻道歷史與 `<continuity>` 裡讀結果的憑證）寫進 `logs/proxy_payload.log`，和其他 prompt 區塊一樣是除錯日誌（ADR-0257）。

## 沒選的做法

- **用原生 `tool_calls`／`tool` 訊息重建**：各家轉換器格式不同，Gemini 要簽章，呼叫與結果要成對，完整結果太貴；中途換廠商時也容易壞。改成在助理文字前面加一段系統整理的紀錄。
- **持久對話改由後端依存檔組、前端只管無痕**：無痕仍要前端一份，兩份寫法省不掉；改成前後端各一份、用黃金案例鎖住。
- **完整結果**（維護者決定一的丙）：讀一個檔就可能幾千 token。

## 後果

- 每一輪多送一些字（有上限）；連續聊天時有快取，心跳、隔太久或其他廠商不一定有。
- 工具結果的開頭放在「AI 說過的話」那一側；已標明是系統整理、結果是工具資料，並清理、遮蔽、截斷。中途換了別家模型時，新的廠商會看到這些摘要（以前只看到文字）。
- 心跳在家裡會看到網頁回合的結果開頭（80 字、已清理與遮蔽），這是心跳-1 要的效果，也是新的提示注入面：模型最壞會把結果開頭當成自己說過的話，所以只有 80 字、只在自己這段對話。
- PR 2 起，無人值守的心跳自己的工具結果、SNS 外人觸發的工具結果也會存下、寫進之後的紀錄（家模式的 SNS 存進家，之後擁有者的網頁回合與在家跑的心跳都看得到）。外人的原話本來就在 user 那一側，但結果開頭現在出現在助理那一側、標明是系統整理的工具資料，可信度比較高；同樣只有 80 字、已清理與遮蔽、只在詳細視窗內。〔2026-11-24 更正：SNS 觸發的回合依 [ADR-0276](0276-heartbeat-session-scope.md) 一個工具都不能用（SNS 認不出發言的人），SNS 外人觸發的回合沒有工具結果可存。〕
- PR 3 起，工具名與成敗跟著家原文離開這段對話（子對話、IDE、SNS 家模式、群聊成員），中途換廠商時新的廠商也看得到；只有固定值，沒有參數與結果。摘要員也看得到；只用了工具的子對話與頻道心跳也會寫回報，摘要呼叫比以前多（同一頻道每 6 小時最多一次）。
- PR 3 起，綁靈魂的請求（非無痕、非 SNS，任何對話）與每個心跳脈衝都多讀一次家的編號（只讀編號）；還沒回報的段數每個靈魂最多 5 分鐘算一次。
- 前情每多一段（回報、註記、剪裁摘要），這個靈魂所有對話的提示快取都要整段重寫一次（約 1.25 倍全額，不是讀快取的約 0.1 倍）；頻道回報因此每頻道 6 小時最多一次。
- PR 4 起，背景子代理最近結束的結果會在下一輪列出，並附上讀結果的憑證（只給同一個靈魂在同一段對話，SNS 不給）。SNS 獨立頻道每一輪多送最多約 4,000 token 的頻道歷史，頻道裡別人的舊訊息會影響之後的回覆（第 13 點）。
- 不改核准判斷、不多給工具、沒有新端點。

## 驗證（PR 1）

- PR 1a `tests/unit/test_tool_records.py`：黃金案例、固定值的來源（錯誤種類、時間尾註、核准結果）、超長結果仍然很快（清理先截到 `MAX_SCAN_CHARS`，時間尾註的比對不會照長度平方變慢）、超長歷史的總量上限、`annotate_node` 的順序、心跳送出的歷史帶紀錄、`sanitize_history` 不吃紀錄、照抄的偵測與警告（經 claude 特徵化測試的主迴圈）。
- PR 1b `ToukaChat/src/lib/chat/__tests__/toolRecords.test.ts`：黃金案例、超長結果仍然很快、群聊不加、附件的假標記、`errorClass` 存進步驟（之後的結果沒帶就不留舊的）、九百萬個空白夾在假標記中間、九百萬字的時間尾註那一行（兩邊同一組輸入）；`StreamRegistryProvider.toolRecords.test.tsx`：送出的訊息一般對話與無痕帶紀錄、群聊（不分大小寫）不帶；`test_tool_records.py` 加前後端常數、字元集、金鑰樣式（含 `g` 旗標）與 `GROUP_CHAT_ID` 核對。PR 1a 合併前的小量真模型實測，結果在跑完後補記。

## 驗證（PR 2）

- `tests/unit/test_tool_step_collector.py`：收集器的配對（和前端同規則）、核准只存結果並寫成「沒有執行」、等核准沒有核准資料、既有步驟的核准請求、串流與例外、MCP 表單不存、帶 NaN 的事件略過、之後的結果沒帶種類就不留舊的、存檔上限（含工具名、鍵名與整組參數）與丟掉的步驟數；心跳脈衝存步驟（切段掛在最後一則、只用工具也寫一則、參數帶 NaN 照存、沒用工具不加欄位）；網頁文字版存檔存步驟、只用工具也存、參數帶 NaN 照存、什麼都沒有照舊略過；SNS 存步驟、只用工具不往外送；`append_message_to_session` 存額外欄位、不蓋掉節點本身的欄位（`TreeMessageManager.add_new_fields`）。
- `ToolStepTracker.test.tsx`：畫面顯示後端存的步驟（核准只有結果時只顯示結果、等核准時沒有核准卡）。

## 驗證（PR 3）

- `tests/unit/test_home_handover.py`：心跳頻道算回報對象（SNS、舊共享頻道不算）、閒置就回報、心跳跑完馬上回報、間隔內交給閒置規則、滿 6 小時再回報、一般對話跑完心跳不提早回報；摘要關閉時每個最後節點一行註記、不叫模型；還沒回報的段數與最後活動時間（排除已回報到最後、位置失效、SNS、別的靈魂）與 5 分鐘快取、處理過子對話（含只移位置）或交接寫了段落的維護後重算、沒處理到時照用快取；`home_session_ids`；第 1 輪審查補：頻道只報最近一天、只有舊內容只移位置、摘要關閉時頻道交給閒置規則、註記清掉失敗次數。
- `tests/unit/test_continuity_block.py`：在家才加這一行，SNS、無痕、別的對話、沒有時不加；兩個家、讀失敗。
- `tests/unit/test_home_message_outbound_security.py`：家原文只帶簡短紀錄，參數、結果、核准原因都不帶，假標記換掉；各家出口送出的內容都看得到紀錄。
- `tests/unit/test_dialogue_summarizer.py`：摘要員只看到簡短紀錄、假標記換掉、只用工具也算有內容、指示有說明、輸出照抄的標記換掉；`test_side_caller_requests.py` 逐字核對摘要員指示。
- `tests/unit/test_sliding_window_service.py`：切點照送出時的 token 算，本地估算與切點拿到含紀錄的那份。
- `tests/integration/test_heartbeat_sliding_window.py`：心跳結束排維護時帶上這段對話。

## 驗證（PR 4）

- `tests/unit/test_subagent_stop.py`：背景子代理結束後列進「最近結束」，拿到結果才算讀過，等不到結果不算，讀過還能重讀；同步與一次派多個不列；無痕派出的不記；每段對話最多 5 筆、2 小時後清掉、沒有對話不列；這一行的標籤經 `safe_ref`，讀過沒有都附憑證；被停的記成 cancelled。
- `tests/unit/test_continuity_block.py`：最近結束那一行無痕與 SNS 不列。
- `tests/unit/test_sns_channel_history.py`（新）：時間窗與則數、token 上限留最新的、沒有時間與 system 的節點不帶、從外人那則開始、相鄰外人訊息合併、沒回覆的註明在界線裡、只帶簡短紀錄、界線與中和、每則標時間；主線只在 SNS 獨立頻道加、放在這一輪前面、家模式不重複。
- `scripts/native_tool_contract_baseline.json`：`_run_and_deliver` 多讀 `base_ctx.session_id` 與 `base_ctx.incognito`（`test_guard_native_tool_contracts.py`）。

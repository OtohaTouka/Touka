# ADR-0264：記憶系統第二批段 T4：對話時間戳、摘要時間範圍、剪下的對話直接歸檔進舊對話庫

- 狀態：✅ 已接受（維護者 2026-10-15 核准記憶系統第二批計畫，含「舊對話日期改成訊息的實際時間」；舊對話歸檔的修正經審查併入本段）〔ADR-0267 修訂決策 3：記憶體那條上一輪改標 `(server memory)`，仍絕不加對話紀錄的註記〕〔ADR-0286 修訂決策 5、6 與已知限制第 4 條：同 id 內容不同的另存成版本，歸檔回確認在庫的筆數，內容不是字串改成存文字〕〔ADR-0305 修訂：剪裁摘要（含時間範圍行）寫進靈魂前情，不再替換 `context_summary`〕〔2026-12-26 修訂決策 5：剪下與切出去的存整則，不再只存文字，見文末〕〔2026-12-26 第二次修訂決策 5、6：剪裁時沒走的分支也留著或歸檔、以前只存文字的補成整則、確認數對不上就不剪，見文末〕
- 日期：2026-10-15
- 決策者：維護者
- 影響範圍：ToukaChat（`lib/stream_tree.ts`、`lib/tree_history.ts`、`lib/time_utils.ts`、`lib/export-utils.ts`、`lib/providers/StreamRegistryProvider.tsx`）；ToukaProxy（`services/sliding_window_service.py`、`services/dispatcher.py`、`services/dialogue_summarizer.py`、`services/continuity_service.py`、`middleware/layers/context.py`、`adapters/content_normalize.py`、`utils/time_utils.py`、`routers/ui_sessions.py` 匯出端點、`routers/stats.py` 舊對話統計）；ToukaMemory（`services/legacy_store.py`、`services/legacy_sync.py`）
- 相關：ADR-0035／ADR-0092（滑動視窗、替換式摘要）、ADR-0154（前景代打成靈魂）、ADR-0231（讀回核對）、ADR-0253（舊對話同步照實回報）、ADR-0256（記憶來源）、ADR-0257（continuity、歷史資料界線）、ADR-0258（舊對話時間一律毫秒），決策都不變；解決 ADR-0256 已知限制「剪掉還沒同步的訊息，查回原文已不在」與 ADR-0257 已知限制「IDE 資訊區塊帶圖會壞」

## 背景

1. **前端節點不帶時間**：`buildUserTurnTree`／`appendAssistantNode` 建的節點沒有時間；完成時前端整棵寫回（`_apply_session_changes` 整欄取代），dispatcher 為這輪助理節點蓋的後端時間也被換掉。舊對話的日期因此是「匯出或同步當下」，摘要沒有時間範圍。
2. **continuity 讀的是對話樹節點的 `timestamp`**：記憶體沒有上一輪紀錄時，往回找對話樹上帶時間的節點。對話樹是前端整棵寫回的，伺服器分不出哪個時間是後端寫的、哪個是使用者裝置的時鐘。
3. **系統自己的舊對話寫入在正式環境一律失敗**：`resource_manager.is_protected_path` 把 `<資料根>/legacy/` 整個當受保護（`write_file_text`、`write_json`、`move_file` 等寫入口都先檢查），而 `get_vault_path("legacy")` 正好回 `<資料根>/legacy/<id>`。依 git 歷史推定：
   - 前端「切分存入舊對話」`POST /v1/ui/sessions/legacy/export`：2026-05-04 改走 `resource_manager.write_json`（同一個 commit 加了保護）起，一定回 SYSTEM_ERROR，前端不剪。
   - 設定頁手動同步：2026-05-05 把 `shutil.move` 改成 `resource_manager.move_file` 起，搬到 `backup/` 被擋；資料庫其實已寫入，但每個檔都算錯、端點回 SYNC_FAILED、JSON 留在原地。ADR-0253 遺留的「同步搬完卻回失敗」很可能就是這個原因。
   - 滑動視窗剪裁的 ACID-A（寫 `legacy/<id>/<id>_sw_<ts>.json`）：2026-05-21 加入時就失敗，每次回 False；正式環境的長對話從沒剪成、前情摘要從沒寫過。
   - 單元測試都用 `tmp_path` 或把 resource_manager 換成假的，所以沒抓到。
4. **聊天側剪裁的身分是人類**：ToukaChat 走的 UI 路徑把 `ctx["ui_requester"]`（pipeline 換身分之前存的人類請求者）傳給 `_maybe_trim_after_chat`；若剪成，歸檔與摘要記帳都會落在人類名下，靈魂找不到。實際上因第 3 點從沒剪成，沒有落錯的資料。
5. **IDE 資訊區塊**：`ContextLayer._append_context` 直接接在字串後面，ToukaChat 的多模態 JSON 字串會被串壞、圖片失效。

## 決策

1. **前端自己蓋時間（毫秒，經前端時間 SSOT）**：使用者訊息在送出時蓋（同一次送出只取一次，保存重試時重算的樹相同）；助理回覆在 `persistDone` 蓋完成時間（`stampNodeTime`）。節點已有時間（含後端寫的、重整後接回的）一律不動。伺服器不補，因為會和 ADR-0231 的讀回核對衝突。`MessageNode` 加 `timestamp?`。
2. **舊對話日期是訊息實際時間**：`formatToOpenWebUI` 讀節點 `timestamp`（秒或毫秒都認，`toEpochMs` 和後端 `legacy_time` 同一條 1e11 規則），沒有才照舊用 `createdAt` 或匯出當下。
3. **continuity 照實標示來源**：從對話樹算出的「距上一輪」加註 `(time from the conversation record; may come from the user's device clock)`（常數 `time_utils.CONVERSATION_RECORD_TIME_NOTE`）；記憶體那條是伺服器時鐘，不加〔ADR-0267 修訂：每行標來源，記憶體那條改標 `(server memory)`〕。樹上的秒值（匯入的 Open WebUI 檔）經 `to_epoch_ms` 換成毫秒。不寫任何可信事件（事件表是之後的段落）。
4. **摘要**：送摘要員的每行前面帶台北時間（`legacy_time.format_taipei`，沒有就 `unknown time`）；系統提示加「有可靠時間戳時，把明天／昨天／下週這類相對時間換成絕對日期，不確定保留原話」；回傳的摘要第一行是系統寫的時間範圍（最早～最晚、幾則沒有時間、何時摘要，附同一句來源說明），存在 `context_summary` 文字裡，不改資料表與合約。替換式維持（ADR-0092 不改）。
5. **系統歸檔直接寫舊對話資料庫**：新入口 `LegacySyncService.archive_payload`，滑動視窗剪裁、匯出端點、手動同步三條路共用；底下 `LegacyStore.archive` 一個交易寫完 sessions（標題等中繼資料照 upsert）、訊息（只新增：`ON CONFLICT(id) DO NOTHING`，已歸檔的訊息不被同 id 的新內容蓋掉；其他限制照樣失敗並整筆 rollback）與已處理紀錄。系統不在 `legacy/` 寫檔或搬檔。
6. **剪裁的原子性照舊**：先歸檔成功才剪（ACID-A → 摘要 → ACID-B）；歸檔失敗、或一則都沒寫進去，就不剪、不摘要、不動 session。
7. **同步不搬檔**：舊對話庫新表 `processed_files(filename, content_sha256, processed_at)`，以（檔名, 內容 SHA-256）記已處理，重跑跳過；歸檔失敗不留紀錄、下次重做。沒有 id 的訊息改用決定性 id（session、位置、內容的雜湊），同一份內容重跑不多一份。同步回應多 `skipped`。
8. **「剪下的對話自動同步進舊對話庫」改由歸檔本身達成**：已核准的做法原本是剪裁成功後再 spawn 一次同步；現在剪下就直接寫進資料庫，不另跑同步。
9. **設定頁統計語意改變**：`archived_files` 改成「已處理紀錄數」（原本數 `backup/` 的檔）；`pending_files` 是目錄裡（檔名, 雜湊）還沒處理的 JSON 數。前端欄位與顯示不變。
10. **匯出端點**：回應改成 `{"status": "success", "archived": n}`，不再回實體路徑（加嚴）；`filename` 只當資料庫裡的標籤，不當路徑；沒有可歸檔的訊息回錯誤（否則前端會把那段當作存好而剪掉）。
11. **聊天側剪裁的身分用家對話所屬的靈魂**：`_maybe_trim_after_chat(session_id)` 不再收請求者身分，從 session 的 `home_for_agent` 解析靈魂（判定與設家相同：正式靈魂、ID 不需正規化；身分建法與心跳相同 `identity_service.get_identity`）；解析不到不剪、記 warning，絕不退回人類。
12. **IDE 資訊區塊比照 continuity**：多模態 JSON 字串先還原成 list 再加一段文字（共用 `content_normalize.append_text_part`）。
13. **不變的**：`resource_manager` 的保護一行不改，代理人的檔案工具照樣碰不到 `legacy/`；新寫入口只有上面三個呼叫點，兩個 tools 目錄不得引用（靜態測試釘住）。禁令 28、57 的觸發點、非阻塞、per-session 鎖、只限家對話、排除無痕都不動。Guard #45 基準不動（`legacy_vault`、`recall`、`manager` 都沒改）。

## 後果

- 不做既有資料的搬移。
- 「切分存入舊對話」開始真的會歸檔並剪掉前段；長對話開始真的會被滑動視窗剪裁與摘要（`sliding_window.json.example` 預設 `enabled=false`、`summary_budget_pct=0`，要使用者開才會剪、才會摘要）。
- 剪下的內容只在舊對話資料庫：模型經 `memory_tools(action="random")` 隨機回想讀得到，記憶來源核對查得到「原文仍在」；檔案動詞 `scope="legacy"` 讀的是 legacy 目錄的 JSON，看不到剪下的內容（以前在正式環境也從沒寫成過）。
- 給模型看的「距上一輪」若來自對話樹會多一句來源說明；摘要多一行時間範圍，送摘要員的每行多約 10 個 token。
- 舊對話庫多一張表，只加不改；舊庫第一次寫入時才建，只讀時不建檔、不建表。

## 已知限制

- 這輪助理節點的後端完成時間會被前端完成時間取代（前端整棵寫回；兩者都是完成時間，差網路延遲）。要保留得讓串流終態事件帶後端時間（改合約），這次不做。
- 改用決定性 id 後，舊版用隨機 id 匯入過、且目錄裡還留著的檔，第一次重跑時沒有 id 的訊息會多一份（不處理）。
- `backup/` 目錄不再使用；裡面若有舊檔，不再計入統計。
- 剪下的節點內容若不是字串，歸檔會失敗，那個 session 就一直不剪（安全的失敗方向；目前沒有會產生這種節點的路徑）。〔ADR-0286 已解決：內容改成存文字〕
- 同步最後讀統計失敗時，整次仍回 SYNC_FAILED（檔已寫入並記為已處理）。

## 驗證

- 前端：`stream_tree.timestamp.test.ts`（送出時間、預設用前端時鐘、不碰既有時間、`stampNodeTime` 對照表、`toEpochMs` 對照表）、`export-utils.timestamp.test.ts`（毫秒、秒、`createdAt`、沒有時間）、`StreamRegistryProvider.persistence.test.tsx`（送出與完成時間、心跳節點時間不變）；共用契約 fixture `tests/fixtures/reliability_session_stream.json` 的 user／assistant 節點加 `timestamp: 1000`。
- 後端：`test_legacy_archive.py`（交易原子性、只新增不覆寫、`upsert_messages` 行為不變、只讀不建表、同步不搬檔與冪等對照表、決定性 id、失敗可重跑、匯出端點與設定頁同步／統計端點在沙盒真實 ResourceManager 上跑、保護沒放寬、工具碰不到新入口）；`test_sliding_window_chat_trigger.py`（家對話用靈魂剪、解析不到不剪並警告的對照表、沙盒真實 ResourceManager 跑「剪裁 → 歸檔 → 手動同步 → 重跑」只落在靈魂名下）；`test_sliding_window_service.py`（先歸檔後剪的對照表）；`test_continuity_block.py`、`test_dialogue_summarizer.py`、`test_content_normalize.py`、`test_prompt_block_delimiters.py` 加新案例；其餘照新行為更新。
- 紅燈：匯出端點在修正前回 500（保護擋下）；原本標 `xfail(strict=True)` 的真實 ResourceManager 端到端測試在修正後轉綠並拿掉標記。
- 數字（merge dev `05be2582` 後）：pytest 全量 9688 passed／7 skipped／6 failed（6 個是既有的 `test_local_compose_bindings`，跳過與基準相同）；ToukaChat Vitest 276 檔 1695 passed；`guard_adr_integrity.py` 0001..0264 連續。

## 修訂（2026-12-26）：存進舊對話庫的是整則

維護者 2026-12-26 核准「剪掉的部分，往上滑還看得到」。這是第一步：先把內容存完整。看的那一半（誰看得到、挑哪幾則、畫面）在 [ADR-0302](0302-chat-trim-waits-for-closing-save.md) 的 2026-12-26 修訂。

原本剪裁只存編號、角色、文字與時間，切分多存「上一則是誰」；圖片、附件、工具步驟、思考、插話與各種標示在剪下時就沒了（ADR-0286 的已知限制）。換家交接（ADR-0307）本來就留著其他欄位。

1. **三條路都存整則**：只去掉 `childrenIds`，沒有文字的存空字串，並加記號 `archived_whole: true`。剪裁與換家共用 `history_manager.archived_node`；前端切分（`useSessionActions.handleSplitExport`）送同樣的形狀，不再先轉成 Open WebUI 格式（「匯出對話」照舊）。
2. **不改資料庫結構**：`parentId` 進本來就有的 `parent_id` 欄，其他欄位進本來就有的 `metadata`。舊資料不轉換、不補。欄位名和資料表的欄位一樣（例如 `title`、`agent_id`、`metadata`）也留在 `metadata` 裡，不會動到那些欄位。
3. **文字一字不改**：剪裁不把插話併進內容（插話在 `metadata`）。讀整則舊訊息的編號由內容算出來（ADR-0277），內容變了，剪裁之前拿到的編號就失效。換家照舊併。
4. **靈魂與模型讀到的不變**：查對話、讀全文、記憶來源核對與統計不讀 `metadata`。隨機回想會載入整列（含 `metadata`），但只印角色、日期與文字的前 200 字。圖片、步驟、思考的字不會因此跑進去；測試比對回想印出來的每一行。
5. **只新增、不覆寫照舊**：同一則內容相同就算確認在庫，不多存；內容不同才另存成版本（ADR-0286）。同一段剪幾次都只有一份。
6. **順序照舊**：先歸檔、確認存好才剪。值不能轉成 JSON 時存成文字（同 `content` 的做法），不會因此整筆失敗、永遠剪不了。
7. log 的 `archived N msgs` 多記這批有多少位元組，只有數字、沒有內容。
8. 個人資料匯出的「不含」清單多列舊對話庫（ADR-0110）；本來就沒有匯出，只是沒寫。

已知限制：

- 〔已解決，見下一節；只剩「已經存過的欄位後來值變了」不更新〕庫裡已經有同一則的，不會補成整則，也不會更新（只新增、不覆寫）。編號、所屬對話、角色與文字都相同就算同一則，不看其他欄位。會碰到的有：更新前存過文字、更新後才剪成的；把「匯出對話」的檔放進舊對話資料夾同步過、之後那段才剪的（這種不限更新那一刻）；第一次存進去之後，文字沒變、步驟等其他欄位才變的。文字都不會少。
- 存檔裡本來沒有時間的訊息（例如決策 1 之前送出的，那時前端還不蓋時間），進庫後的時間是剪下的那一刻（寫入時的既有規則），一樣有整則的記號，之後分不出來。現在的畫面不顯示每則的時間；要顯示或照日期分段的話，得先在存的時候記下「原本沒有時間」。
- 舊對話庫列的先後不等於對話的先後：插在兩則中間的回覆（ADR-0372）在存檔裡排最後，換家照存檔的順序存整棵樹。要還原先後得照 `parent_id` 走，不能只看寫入的順序；每次剪裁的第一則、和這次修訂之前剪的，`parent_id` 是空的，這時退回寫入的先後。
- 〔已解決，見下一節〕剪裁照舊只留走過的那條，沒走的分支不留。
- 舊對話庫會變大，主要是圖片。先不設上限，看 log 的數字再說。記憶診斷裡的舊對話庫大小也會跟著變大。
- 工具步驟照存檔原樣存：存檔裡遮過的還是遮過的，存檔裡沒遮的也一樣留下。以前剪掉就沒了，現在會留在舊對話庫；刪掉對話、重置靈魂照舊不刪舊對話庫。
- 舊匯入檔的節點同時有 `timestamp` 與 `createdAt` 時只留 `timestamp`（寫入時的既有規則；產品自己不寫 `createdAt`）。
- 插話的字存下來了，但查對話找不到（內容沒變，見第 3 點）。

驗證：`test_sliding_window_service.py`（存進去再拿出來一欄不少、剪兩次、庫裡已有文字相同的同一則時不動它、改過內容、撞名欄位、大圖、不能轉 JSON 的值、log）、`test_home_handover.py`（換家的記號）、`test_legacy_archive.py`（切分端點）、`test_conversations_read_message.py`（存文字和存整則，靈魂讀到的逐字相同）、`test_gdpr_export.py`、`useSessionActions.persistence.test.tsx`；實際驗證 `hooks-lifecycle.spec.ts`「剪裁（聊天）：剪掉的整則存進舊對話庫」。

## 修訂（2026-12-26）：沒走的分支也留著

維護者 2026-12-26 核准「靈魂不忘記任何事」，這是第一步。原本剪裁只留走過的那條：重新產生、改過再送留下的其他版本，不管在剪掉的範圍還是留下的範圍都直接消失，沒有歸檔，也沒有任何提示。

1. **樹切成三份，合起來一定是整棵**（`utils/tree_cut.py` 的 `cut_tree`）：剪掉的主線、剪掉的分支、留下的樹。主線是 `currentId` 照 `parentId` 往上走的那條；每一則看它掛在主線第幾則底下，掛在留下的那段就留著。分支是「其餘全部」，不是另外找出來的，所以第二個起點、上一則已經不在的、互相指來指去的也都會歸檔。只看 `parentId`：心跳接上的那則，它的上一則不一定在 `childrenIds` 記著它。
2. **留下的樹還是能切換版本**：第一則的 `parentId` 變成空的，其他每一則不變；`childrenIds` 照原本的先後，上一則漏記的補在最後面；`currentId` 不變。
3. **剪掉的分支放在另一個對話編號**：原編號＋`~branches`，標題前面加「（沒走的版本）」（查對話只顯示標題的前 80 個字，放後面會被截掉）。主線照舊在原編號底下；往上滑看（[ADR-0302](0302-chat-trim-waits-for-closing-save.md) 的 2026-12-26 修訂）只讀原編號，不會混進沒走的版本。編號的對應只在 `conversation_search.base_session_id`：讀全文的編號（`message_ref`）把它當成原對話算，搬走前後一樣；記憶來源核對也認得。
4. **確認數對不上就不剪**：該歸檔幾則用「整棵樹減掉留下的」算，不看送去的那批。切的時候漏了、存的時候少了，都當成歸檔失敗，對話不動。
5. **以前只存了文字的補成整則**：編號、對話、角色、文字四樣都相同才算同一則，只換 `metadata` 那一欄（文字、上一則、時間與列的先後都不動）。存著的還不是整則：新的蓋上去，只有舊的才有的欄位留著。存著的已經是整則：只補它沒有的欄位，存過的值不動（例如上次歸檔了、對話卻沒存回，那一則之後才多了工具步驟）。存著的 `metadata` 讀不懂時當成空的，不讓整段剪不了。版本列也一樣。使用者自己放進資料夾的檔不拿來補。
6. **多一個記號 `archived_cut`**：`trim` 是剪裁搬走的，`split` 是切分搬走的；換家存的是複本，沒有這個記號。先歸檔才存回對話，所以它的意思是「要搬走時存的」：那次沒存回的話，那一則還在對話裡，或之後被使用者自己刪掉，記號也還在。節點自己帶來的 `archived_whole`、`archived_cut` 一律去掉，使用者的檔帶來的也是，只有系統寫的才算（切分端點例外，見已知限制）。
7. **已經在原對話底下的分支不另存一份**（例如換家先存過整棵樹；只認用原編號存著的那一列）。反過來不合併：先當分支搬走、之後變成主線的，原對話底下會再存一份，不然主線會缺一則；兩列的讀全文編號相同。這一份先寫，排在同一批其他新的前面：往上滑看有時要靠寫入的先後認主線，沒走的分支排到最後就會認錯。
8. **隨機回想不抽沒走的版本**：不主動拿使用者沒選的版本出來說。靈魂自己查對話時找得到，標題看得出來是哪一種。
9. **時間大到資料庫存不下的，存成它存得下的最大值**（`legacy_time.to_epoch_ms`），不讓一則奇怪的時間使整段一直剪不了；給模型看時照舊是未知時間。
10. 不改資料庫結構、不轉換舊資料。舊對話庫不記主人的帳號：要查主人，用 `base_session_id` 去查那段對話。

已知限制：

- 留下的第一則的其他版本會搬進 `~branches`：它們掛在被剪掉的那則底下。
- 更新前剪掉的分支、圖片與步驟補不回來，以前剪掉的也沒有 `archived_cut`。
- 舊對話庫存好了、對話卻沒存回（例如剛好又送出一則），之後切到另一個版本再剪一次，同一則可能在主線與 `~branches` 各有一份。不會少，查對話可能查到兩次。
- 原對話底下存的是版本列（編號帶 `~v`：同編號先被別的文字或別段對話占走）時，同樣內容的分支照樣在 `~branches` 另存一份，查對話會查到兩次。
- 已經是整則的那一列，存過的欄位後來值變了也不更新，只補沒有的。
- 只要有一則存不進舊對話庫（例如文字裡有半個表情符號），整段就不剪，內容都還在對話裡。以前只有走過的那條會碰到，現在沒走的分支也會。
- 切分端點存的是網頁送來的內容，照原樣收下它帶的記號：能寫這個靈魂的人可以自己帶記號，也能替文字相同的同一則補欄位，改不到文字。下一步切分改由後端做就沒有了。
- 沒走的分支全部都已經在原對話底下時，`sessions` 會多一列沒有訊息的 `~branches`；統計的對話數會跟著多一。
- 留下的分支讓對話存檔大一點：照片多、又常改寫重送的家，會比以前早碰到請求大小上限（413，預設 10 MB），存不進去。把切分移到後端的下一個 PR 會處理，兩個最好同一次更新。
- 前端的切分還是只留走過的那條（下一步改由後端做）。
- 退回更早的版本時，下一次剪裁會丟掉留下的分支。

驗證：`test_tree_cut.py`（手工的樹、固定種子的隨機樹：三份合起來不多不少）、`test_sliding_window_service.py`（剪完一則不少、心跳接上後再剪、少一則不剪）、`test_legacy_archive.py`（補成整則、不重複存、失敗整筆退回）、`test_conversations_read_message.py`、`test_memory_sources.py`（搬走前後讀得到同一則）、`trim_graft.test.ts`；實際驗證 `hooks-lifecycle.spec.ts`「剪裁（聊天）：沒走的版本也留著」。

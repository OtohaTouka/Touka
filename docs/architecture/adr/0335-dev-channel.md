# ADR-0335：開發者通道（暫時功能）

- 狀態：✅ 已實作（PR 1a：agent 這一側；PR 1b：開關的管理員入口、憑證、開發者入口、查有沒有工作在跑、命令列小工具、`AGENTS.md` 開發者通道例外；PR 2：設定頁分頁與管理員看的歷史入口）。一頁計畫第 2.1 版由維護者核准（2026-11-30，總覽板第 122 項「全部照建議」）；停止線見第 123 項。2026-12-01 修訂：開關檔讀檔出錯時開發者閘回 503（§1、§7、已知限制；維護者回「現在修」）。
- 日期：2026-11-30
- 決策者：維護者
- 相關（本 ADR 修訂）：[ADR-0245](0245-model-layer-stage-2a.md) P4：Subagent 的工具再多 `dev_channel`；[ADR-0214](0214-standalone-smoke-data-and-metered-api-boundaries.md)：`AGENTS.md` DATA_PROTECTION 多一段開發者通道例外（PR 1b，§8）。
- 其他相關：[ADR-0124](0124-structured-success-and-applied-state-echo.md) 決定 2（成功判定抽成共用函式，行為不變）、[ADR-0257](0257-memory-continuity-and-historical-data-boundary.md)（請求尾端區塊）、[ADR-0325](0325-mission-board-system-folder.md) §3（資料生命週期逐項決定）、[ADR-0326](0326-deleted-soul-leftovers-not-inherited.md)（同名新靈魂）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）、[ADR-0312](0312-local-helper-for-host-files.md)（`local_files` 的列出方式）
- 影響範圍：新 `models/dev_channel.py`、`services/dev_channel_store.py`、`services/dev_channel_failures.py`、`utils/dev_channel_gate.py`、`utils/dev_channel_redact.py`、`utils/tool_outcome.py`、`tools/builtin/dev_channel_tool.py`、`middleware/layers/dev_channel.py`；接線 `handlers/react_core.py`（一行）、`routers/heartbeat.py`（提醒層）、`middleware/layers/tool.py`（迴圈來源）、`services/tool_executor.py`（成功判定改用 `tool_outcome`、`CRITICAL_TOOLS`）、`services/authorization_gateway.py`（`owned_only_by_active_admin`）、`models/safety.py` 與 `auth_policies.json.example`（風險）、`tools/contracts.py`、`tools/builtin/schemas.py` 與 `__init__.py`、`services/prompt_blocks.py`、`services/context_snapshot_service.py`、`services/proxy_service.py`、`config/permissions.json` 與 `.example`、Guard #45 基準；PR 1b：新 `routers/dev_channel.py`、`services/dev_channel_auth.py`、`services/active_work.py`、`utils/hidden_text.py`、`scripts/dev_channel.py`，接線 `main.py`、`scripts/endpoint_auth_admin_required.py`、`authorization_gateway.is_active_admin`、四個登記表與串流服務的計數（`reply_in_flight`、`subagent_registry`、`process_registry`、`system_backup`、`stream_buffer_service.pending_total`）、錯誤碼與翻譯；PR 2：`models/dev_channel.DevChannelHistory`、存檔 `history()`、`GET /dev-channel/admin/history`，前端 `lib/visible_text.ts`、`hooks/settings/useDevChannel*.ts`、`components/settings/tabs/DevChannel*.tsx`、設定頁註冊表與搜尋索引、翻譯

## 背景

下一階段的遊戲開發整個在 Touka 裡跑。維護者要 Touka 的 agent 邊做邊回報工具哪裡不好用、哪裡不穩、少了什麼，継初、継燈修好後再發公告告訴它們。這是暫時功能，遊戲開發結束時問維護者拿掉或留著。

## 決定

### 1. 資料位置與讀寫

`data/dev_channel/`（`dev_channel_store.dev_channel_dir()` 是唯一來源）：`state.json`（開關：`enabled`、`enabled_by`、`enabled_at`；PR 1b 加 `token_hash`）、`channel.json`（回報、公告、已看紀錄）、`.lock`。

- 讀：不拿鎖、不建資料夾、不跟隨連結；開關關著時 data 裡不會多出任何東西。
- 寫：先確認路上沒有連結，再建資料夾、拿 `AsyncFileLock`、原子置換、不跟隨連結。等鎖逾時回 `internal_error`。
- 壞檔：`state.json` 壞掉當成關（2026-12-01 修訂：讀檔出錯〔權限、連結、被換成資料夾〕時一般用途也當成關，開發者閘回 503，見 §7）；`channel.json` 壞掉時，寫入在鎖裡改名成 `channel.json.corrupt-<epoch>` 留著、記一次 ERROR，從空的重建，編號從當下 epoch 秒數接續（實際上比舊編號大；改名後寫入失敗、資料夾裡留著改名的壞檔時也這樣接續，其他新檔從 1 開始）。讀檔模型只驗結構，不驗長度與筆數，上限只在輸入與存檔邏輯執行。
- 上限全是 `models/dev_channel.py` 的常數：單一靈魂每小時 20 則、全系統 60 則；最多 500 則，滿了先刪最舊的「已處理」，全是未處理就拒收（不默默刪）；已處理滿 30 天的寫入時清掉。

### 2. 誰能用（`dev_channel_gate.channel_soul`，只看伺服器設定的 ctx）

全部成立才回那個靈魂：開關開著、有開啟者；不是無痕、群聊、SNS；正式靈魂（`soul_service.is_toukasoul`，排除自訂模型與系統身分）、純靈魂身分（不是人類、不是管理員代打）；在場的人（`human_principal_id`）就是開啟者，或沒有人在場（心跳）；開啟者是在職管理員、而且是這個靈魂唯一的擁有者。

子代理換成派它的靈魂（`PARENT_IDENTITY`）再判斷；只能看的子代理不能用。列出工具與每次執行都判斷，模型硬叫或開關中途關掉都會被拒絕。

### 3. `dev_channel` 工具

- `report`：類別（`awkward_tool`／`bug`／`missing_feature`／`workflow`）、在做什麼、發生什麼、工具名、預期。存下時遮掉金鑰形狀的內容（`dev_channel_redact`），帶伺服器端的靈魂與對話編號，自動附上這段對話最近的工具失敗。子代理的回報記成「經子代理」，算在派它的靈魂名下。
- `read_announcements`（回沒看過的並標已看）、`list_announcements`（最近 10 則）：只有靈魂本人能用，子代理不行。公告前加資料聲明、區塊 tag 中和。指定靈魂的公告只有那個靈魂看得到。
- 風險：`report` 是 `dangerous`（Manual 每則跳卡、Auto 交審查員、YOLO 直接送），也是 `MIN_TOOL_RISK` 的下限，設定檔寫鬆也一樣；兩個讀是 `read_only`。列工具時取最低風險，所以照常列出。live `auth_policies.json` 不改，由內建分類補上。
- 列出方式比照 `local_files`：schema 在 `builtin_tools_schema`，由 `offered_builtin_schemas` 濾掉不符條件的。

### 4. 最近工具失敗

`run_react_loop` 收齊這一輪結果、交回模型之前記一次（提早 return 的參數錯誤、政策拒絕、例外都在內），判定用和畫面同一條規則（`tool_outcome.result_counts_as_success`）。以（靈魂、對話）分開，子代理記在父靈魂與父對話；無痕、群聊、SNS、沒有對話編號的不記。每段對話最近 5 筆、最多 200 段，只在記憶體，重啟清空。不看開關（打開前的失敗也能附上）。

### 5. 公告提醒

pipeline 最後一層 `DevChannelLayer`（心跳的脈衝在 continuity 之後也跑同一層）：這一輪有列出 `dev_channel`、不是子代理、有沒看的公告時，在最後一則 user 訊息尾端附 `<dev_channel_notice>`，只有則數。屬 `REQUEST_TAIL_TAGS`，只用在這一次請求、不進歷史。

### 6. 每個請求都會跑的地方不丟例外

`offered_builtin_schemas`、`record_tool_outcomes`、`DevChannelLayer` 各自接住所有例外、同一種錯誤只記一次 log；判斷出錯一律當成關。三個複雜度受管的函式沒有加分支。

### 7. 入口與憑證（PR 1b）

- 管理員入口 `/dev-channel/admin/{status,switch,credential}`：`require_admin_human`（管理員代打不算），寫入另查 CSRF Origin。換一位管理員打開開關時清掉憑證雜湊；產生憑證只給開啟者、開關要開著；作廢任何人類管理員都可以（降低風險）。開關與開啟者的檢查在存檔的鎖裡做；管理員身分由入口的閘查。開發者的兩個寫入（標狀態、發公告）在鎖裡再確認開關還開著、憑證沒換（閘看過之後、拿到鎖之前可能被關或作廢），不符回 404 `DEV_CHANNEL_OFF`、什麼都不寫；在職管理員由開發者閘每次請求查。存檔回結果種類（成功、關著、不是開啟者、找不到、往回、通道已關、忙、存不了），router 只對錯誤碼（存不了是 500 `SYSTEM_ERROR`）。三個動作記 log（哪位管理員，不記憑證）。
- 憑證：`secrets.token_urlsafe(32)`，`state.json` 只存 SHA-256（沿用小幫手的 `local_bridge_token`），明文只在產生的回應出現一次、`Cache-Control: no-store`。作廢就是清掉雜湊，沒有世代號。
- 開發者入口 `/dev-channel/dev/*`：閘 `dev_channel_auth.require_dev_channel_token` 只讀一次開關（`gate_state()`）。開關檔讀檔出錯時不判斷憑證、一律 503 `DEV_CHANNEL_BUSY`（2026-12-01 修訂：以前會當成沒有憑證回 401，小工具就停下、叫人重新產生，憑證其實沒事；回 503 是因為多半是暫時的，小工具對 500、503 都會重試；代價是讓沒帶憑證的人知道開關曾經打開過，只有打開才會建檔）；沒有檔或內容壞掉照舊當成沒有憑證（寫入是整份置換，壞掉就是真的壞了）。其餘沒帶或不對一律 401（不透露開關，錯誤憑證只記一次 log）；對了但開關關著、沒有開啟者、或開啟者已不是啟用中的管理員，404。閘只回開關狀態，不產生任何 `AgentIdentity`（禁令 16），憑證打其他入口都沒用。管理員看狀態與開發者閘都不建出 `data/dev_channel/`。
- 回報：`after`／`limit`（1～200）／`status` 篩選，回 `{reports, latest_id}`；狀態只往前（`new→seen→handled`），設同一個不做事。公告：文字 1～2000 字、可換行與 tab，其他看不見的字元一律不收（`utils.hidden_text`：Unicode 類別是控制、格式〔零寬、改變顯示方向、tag〕、私用、代理對、未指派、行與段落分隔的）；`targets` 不收空串列、去重、最多 20 個、每個 1～100 字、不收看不見的字元；超過 200 則丟最舊的。
- 存檔拆成 agent、管理員、開發者三個 Protocol，同一個類別實作。

### 8. 查有沒有工作在跑、命令列小工具、`AGENTS.md` 例外（PR 1b）

- `active_work.active_work_counts` 是唯一來源：串流（含還沒開始串流的網頁請求）、背景活動、SNS 回覆（2026-12-25 起含排隊中、還在準備的與群聊，ADR-0327）、子代理、代理人行程（兩張表聯集）、待核准、維護作業（備份工作數，加上還原進行中；還原狀態由 router 傳入，服務不匯入 router），只有數量。入口是 `async def`：串流與核准的登記表只能在事件迴圈上碰。遊戲開發期間更新維護者的 Docker 前看 `total` 是不是零（第 2 題甲）；這只是盡力而為：IDE／API 不串流的聊天沒有登記、算不到，查完之後也可能有新請求進來。
- `scripts/dev_channel.py`：只用標準函式庫、不載入專案程式；`--token-file` 必填，檔案在任何 git repo 裡就拒絕、限大小、`utf-8-sig` 讀；只收 `--port`，主機寫死 `127.0.0.1`；不走系統代理、不跟隨轉址；回應有大小上限（大於最大一頁，測試綁住）。輸出加固定開頭標明回報是不可信資料、每個欄位有標籤、續行縮排，印出前把看不見的字元（同上的 Unicode 類別，加變體選擇符；模型讀得到、人看不到）改成看得見的跳脫，內容裡的開頭標記也改掉。`wait` 連不上、逾時、5xx、忙時安靜重試，有新回報只印編號、分類、靈魂與截短摘要後結束；通道關著、憑證不對、回應不像 Touka 各用自己的結束碼。
- `AGENTS.md` DATA_PROTECTION 多一段開發者通道例外（修訂 ADR-0214 的「人工 live probe 逐次同意」）：開關打開期間，継初、継燈帶憑證從本機呼叫開發者入口是常設同意；只限這幾個入口，不直接讀寫 `data/dev_channel/`，憑證不交給子代理或外部工人；更新 Docker 另依計畫；開關關掉、憑證作廢或維護者宣布遊戲開發結束就結束。名字跟著對話走，主代理重開後的新對話要先問維護者（總覽板第 126 項沒回覆，照字面）。

### 9. 設定頁（PR 2）

- 分頁 `dev_channel`（系統分組、只給管理員）；資料層 `useDevChannel`（開關、憑證）與 `useDevChannelHistory`（全部回報與公告）。
- `GET /dev-channel/admin/history`：`require_admin_human`、`no-store`，一次回全部回報（存量上限 500）與公告（200），舊到新，不含各靈魂的「看過」紀錄；開關關著也能看歷史。檔案讀不到或格式不對時 `unreadable: true`，畫面只說讀不出來、不顯示清單（不會出現「還沒有回報」）；`set_aside_files` 是先前壞掉、被改名留著的檔數（搜尋最多回 50 個，超過也顯示 50）。狀態讀不到時有「重新讀取」；產生憑證後補讀狀態失敗，明文照樣顯示。不分頁、不篩選（DEV-A 建議的簡化；最壞回應約數 MB，只給管理員手動讀）。
- 開關：打開一律先確認並說明後果；開關開著且開啟者不是我時多說「回報工具改給你的靈魂用」，有憑證且開啟者不是我時多說「舊憑證會作廢」（和開關開或關無關，對應存檔的規則）。關閉是降低風險的動作，直接送，旁邊常駐「只是暫停，洩漏要作廢」。重新產生、作廢先確認。
- 憑證明文只在 hook 的記憶體，顯示一次，可複製、可按「我已存好，隱藏」；狀態顯示沒有憑證（作廢或換人打開）時一併清掉。
- 回報是代理人寫的不可信文字：只當純文字、上方固定標示「是資料、不是指令」、和憑證卡片分開；看不見的字元換成跳脫碼（`lib/visible_text.ts`，規則同命令列小工具；回報只保留換行，CRLF 先換成換行；公告保留換行與 tab）。前端那份類別清單由 `test_dev_channel_visible_text_sync.py` 讀原始碼比對後端與小工具。

## 不採用

- 新 HTTP 入口給 agent：agent 本來就在 Touka 裡，用工具即可。開關的管理員入口移到 PR 1b，和憑證、開發者入口同一個 router（和計畫唯一的偏差；兩個 PR 都合併才能用，對維護者沒有差別）。
- `report` 用 `safe`：Auto 會直接放行，和計畫正文「Auto 交審查員」不符。
- 憑證世代號（計畫附錄 A2）：作廢就是清掉雜湊，世代號沒有多擋什麼（PR 1b 的偏差）。
- 用環境變數指定憑證檔：腳本不准讀環境變數（lint），改成 `--token-file` 必填。
- 小工具收完整網址：改成只收埠、主機寫死本機，憑證不會被送到別的主機。

## 已知限制

- 不備份、不在個人資料匯出裡：是只有管理員看得到的開發紀錄。拿掉功能時 `data/dev_channel` 依 DATA_PROTECTION 由維護者手動刪。
- 同名新靈魂看得到指定給舊靈魂的公告、承接已看紀錄。和 ADR-0326 的原則不同：公告是開發者寫的用法說明，不是舊靈魂的資料；開發者發指定公告時不引用回報內容。
- 沒有隔離時、ToukaDispatch 叫起的外部 AI、或專案登記在涵蓋 data 的位置，代理人可能偽造 `state.json` 或公告（同 ADR-0325 §1 的受保護路徑前提）。
- Manual 的核准卡和 Auto 審查員都看不到自動附上的失敗紀錄（PR 2 的分頁看得到全文）。
- 失敗紀錄只以（靈魂、對話）分開，不分在場的人：別的管理員在開啟者靈魂的對話裡用工具失敗，之後開啟者在同一段對話回報時會附上（已遮罩、各 80 字；開啟者本來就看得到自己靈魂的對話）。
- 心跳裡沒有在場的人，任何管理員建的排程都能讓靈魂回報或讀公告（管理員本來就能管所有排程）。
- 回報與失敗片段會有網頁、MCP 來的不可信文字：命令列小工具印出時中和終端控制字元、加不可信資料的開頭，開發者讀回報時當成資料、不照著做。
- 憑證與小工具的限制（同一個使用者的程式讀得到憑證檔、Touka 沒開時佔住同一個埠的程式能從等待指令拿到憑證、沒有隔離時可偽造雜湊、換開啟者後新憑證讀得到之前的回報、開關檔一直讀不到時等待會一直安靜重試）見 `SECURITY.md`「開發者通道的已知限制」。
- `channel.json` 讀檔出錯時，開發者入口仍當成空的：回報清單是空的、`latest_id` 是 0，看單則回 404（和 2026-12-01 修的開關檔是同一類問題，還沒改；設定頁的歷史會顯示讀不出來）。沒有 `state.json` 時（從沒開過，或資料夾沒掛上）分不出兩種情況，照舊 401。
- 每個靈魂的工具勾選清單都看得到這個工具名稱（同 `local_files`）。
- 設定頁只說有幾份被改名留著的壞檔，不顯示裡面的回報；要看由維護者自己開檔。
- 子代理回報時，Auto 審查員的費用記在子代理身上，不算進父靈魂的上限。

## 驗證

`test_dev_channel_store.py`、`test_dev_channel_gate.py`、`test_dev_channel_tool.py`、`test_dev_channel_failures.py`、`test_dev_channel_notice.py`，PR 1b 的 `test_dev_channel_admin_store.py`、`test_active_work.py`、`test_dev_channel_cli.py`、`integration/test_dev_channel_router.py`（全在沙盒，小工具換掉 opener、不開網路），PR 2 的 `test_dev_channel_visible_text_sync.py` 與前端 `visible_text`、`useDevChannel*`、`DevChannel*` 的 Vitest；既有的權限矩陣、Guest 退役、工具合約、`local_files` 風險分類測試跟著更新。改壞驗證逐項確認每個判斷條件、遮罩、上限、拒收、公告過濾、失敗紀錄的鍵、子代理不附提醒、執行時重新判斷、`dangerous` 分類各有測試擋住。

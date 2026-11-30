# ADR-0335：開發者通道（暫時功能，agent 這一側）

- 狀態：✅ 已實作（PR 1a：agent 這一側）。一頁計畫第 2.1 版由維護者核准（2026-11-30，總覽板第 122 項「全部照建議」）；停止線見第 123 項。PR 1b（開關的管理員入口、憑證、開發者入口、`AGENTS.md` 窄例外）、PR 2（設定頁）另做。
- 日期：2026-11-30
- 決策者：維護者
- 相關（本 ADR 修訂）：[ADR-0245](0245-model-layer-stage-2a.md) P4：Subagent 的工具再多 `dev_channel`。
- 其他相關：[ADR-0124](0124-structured-success-and-applied-state-echo.md) 決定 2（成功判定抽成共用函式，行為不變）、[ADR-0257](0257-memory-continuity-and-historical-data-boundary.md)（請求尾端區塊）、[ADR-0325](0325-mission-board-system-folder.md) §3（資料生命週期逐項決定）、[ADR-0326](0326-deleted-soul-leftovers-not-inherited.md)（同名新靈魂）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）、[ADR-0312](0312-local-helper-for-host-files.md)（`local_files` 的列出方式）
- 影響範圍：新 `models/dev_channel.py`、`services/dev_channel_store.py`、`services/dev_channel_failures.py`、`utils/dev_channel_gate.py`、`utils/dev_channel_redact.py`、`utils/tool_outcome.py`、`tools/builtin/dev_channel_tool.py`、`middleware/layers/dev_channel.py`；接線 `handlers/react_core.py`（一行）、`routers/heartbeat.py`（提醒層）、`middleware/layers/tool.py`（迴圈來源）、`services/tool_executor.py`（成功判定改用 `tool_outcome`、`CRITICAL_TOOLS`）、`services/authorization_gateway.py`（`owned_only_by_active_admin`）、`models/safety.py` 與 `auth_policies.json.example`（風險）、`tools/contracts.py`、`tools/builtin/schemas.py` 與 `__init__.py`、`services/prompt_blocks.py`、`services/context_snapshot_service.py`、`services/proxy_service.py`、`config/permissions.json` 與 `.example`、Guard #45 基準

## 背景

下一階段的遊戲開發整個在 Touka 裡跑。維護者要 Touka 的 agent 邊做邊回報工具哪裡不好用、哪裡不穩、少了什麼，継初、継燈修好後再發公告告訴它們。這是暫時功能，遊戲開發結束時問維護者拿掉或留著。

## 決定

### 1. 資料位置與讀寫

`data/dev_channel/`（`dev_channel_store.dev_channel_dir()` 是唯一來源，PR 1b 的憑證也放這裡）：`state.json`（開關：`enabled`、`enabled_by`、`enabled_at`）、`channel.json`（回報、公告、已看紀錄）、`.lock`。

- 讀：不拿鎖、不建資料夾、不跟隨連結；開關關著時 data 裡不會多出任何東西。
- 寫：先確認路上沒有連結，再建資料夾、拿 `AsyncFileLock`、原子置換、不跟隨連結。等鎖逾時回 `internal_error`。
- 壞檔：`state.json` 壞掉當成關；`channel.json` 壞掉時，寫入在鎖裡改名成 `channel.json.corrupt-<epoch>` 留著、記一次 ERROR，從空的重建，編號從當下 epoch 秒數接續（實際上比舊編號大；改名後寫入失敗、資料夾裡留著改名的壞檔時也這樣接續，其他新檔從 1 開始）。讀檔模型只驗結構，不驗長度與筆數，上限只在輸入與存檔邏輯執行。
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

## 不採用

- 新 HTTP 入口給 agent：agent 本來就在 Touka 裡，用工具即可。開關的管理員入口移到 PR 1b，和憑證、開發者入口同一個 router（和計畫唯一的偏差；兩個 PR 都合併才能用，對維護者沒有差別）。
- `report` 用 `safe`：Auto 會直接放行，和計畫正文「Auto 交審查員」不符。

## 已知限制

- 不備份、不在個人資料匯出裡：是只有管理員看得到的開發紀錄。拿掉功能時 `data/dev_channel` 依 DATA_PROTECTION 由維護者手動刪。
- 同名新靈魂看得到指定給舊靈魂的公告、承接已看紀錄。和 ADR-0326 的原則不同：公告是開發者寫的用法說明，不是舊靈魂的資料；開發者發指定公告時不引用回報內容。
- 沒有隔離時、ToukaDispatch 叫起的外部 AI、或專案登記在涵蓋 data 的位置，代理人可能偽造 `state.json` 或公告（同 ADR-0325 §1 的受保護路徑前提）。
- Manual 的核准卡和 Auto 審查員都看不到自動附上的失敗紀錄（PR 2 的分頁看得到全文）。
- 失敗紀錄只以（靈魂、對話）分開，不分在場的人：別的管理員在開啟者靈魂的對話裡用工具失敗，之後開啟者在同一段對話回報時會附上（已遮罩、各 80 字；開啟者本來就看得到自己靈魂的對話）。
- 心跳裡沒有在場的人，任何管理員建的排程都能讓靈魂回報或讀公告（管理員本來就能管所有排程）。
- 回報與失敗片段會有網頁、MCP 來的不可信文字：PR 1b 的命令列小工具印出時要中和終端控制字元，開發者讀回報時當成資料。
- 每個靈魂的工具勾選清單都看得到這個工具名稱（同 `local_files`）。
- 子代理回報時，Auto 審查員的費用記在子代理身上，不算進父靈魂的上限。

## 驗證

`test_dev_channel_store.py`、`test_dev_channel_gate.py`、`test_dev_channel_tool.py`、`test_dev_channel_failures.py`、`test_dev_channel_notice.py`（全在沙盒）；既有的權限矩陣、Guest 退役、工具合約、`local_files` 風險分類測試跟著更新。改壞驗證逐項確認每個判斷條件、遮罩、上限、拒收、公告過濾、失敗紀錄的鍵、子代理不附提醒、執行時重新判斷、`dangerous` 分類各有測試擋住。

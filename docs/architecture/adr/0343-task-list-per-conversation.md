# ADR-0343：任務清單每段對話一張

- 狀態：🚧 實作中（PR 1 每段對話一張；PR 2～4 在本檔補「實作紀錄」）
- 日期：2026-12-01
- 決策者：維護者（總覽板第 133 項第 2 題甲「任務清單沿用任務看板改造」；task-list 一頁計畫第 4.2 版 12/01 17:21 回「全部照建議」：第 1 題甲「這次只有靈魂能改清單」、第 2 題甲「排程叫醒照每段對話一張」）
- 相關：[ADR-0045](0045-mission-board-fsm-and-artifacts-decoupling.md)（禁令 30 的 FSM，不改）、[ADR-0051](0051-dispatch-callback-channel.md)（派工回呼憑證放在 `metadata`）、[ADR-0134](0134-in-process-subagent-dispatch.md)（子代理沒有任務工具）、[ADR-0137](0137-adversarial-review-subsystem.md)（互審的落盤不變式與考卷鎖）、[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)（持久模式的條件提交與 UI 串流准入改綁）、[ADR-0266](0266-claude-tool-schema-root-combinators.md)（PR 2 改工具合約時照守）、[ADR-0274](0274-memory-conversation-search.md)（無痕讀寫不到舊對話；無痕不提供任務清單同一個方向）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（區塊與模式）、[ADR-0325](0325-mission-board-system-folder.md)（看板位置與整檔操作）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）
- 修訂 ADR-0325（檔案內容改第 2 版、改名逐張改編號、匯出改全部清單；位置與鎖不變，已回指）
- 影響範圍：ToukaMemory `models/mission.py`（`MissionBook`）、`services/mission_manager.py`（第 2 版存檔、`conversation` 參數、讀不懂不寫、上限、刪除／搬移單張、列出）；ToukaProxy 新 `services/mission_conversation.py`（`board_conversation`）、新 `tools/builtin/offered_schemas.py`（工具清單的過濾規則）、`tools/mission_tools.py`、`middleware/layers/tool.py`、`middleware/layers/context.py`（拆掉看板分支）、`services/continuity_service.py`、`services/review/review_loop.py`、`services/mission_boards.py`（刪對話、換家、啟動綁家與清孤兒）、`routers/ui_sessions.py`、`routers/proxy.py`（`ui_persistent_turn`）、`utils/async_db.py`（`session_binding`、`has_any_session`）、`services/gdpr_export_service.py`、`main.py`

## 背景

每個靈魂只有一張看板。在 A 對話叫它做事、又在 B 對話叫它做別的，B 會把 A 的整張蓋掉；網頁上看到的也只有最後那張。無痕對話裡靈魂一樣能寫看板，等於無痕留下紀錄，還可能蓋掉正事的看板。看板檔讀不懂時當成沒有看板，下一次寫入就整張覆蓋。

## 決定（PR 1）

### 1. 存檔：同一個代理人一個檔，第 2 版

- 位置與鎖照 ADR-0325：`data/missions/<sha256(逐字編號)>.json`、同一把鎖；刪除、重置、備份這些整檔操作沿用。
- 內容：`{"format": 2, "boards": {"<對話編號>": {…MissionState…}, "": {…不屬於任何對話的那張…}}}`（`MissionBook`）。其他張保留原始 dict、讀檔時不驗；只有正在讀寫的那一張用 `MissionState` 驗。某一張不合規則（例如之後收緊驗證）只影響那一張。
- 讀：有 `format` 就照第 2 版讀；沒有就當第 1 版，整份放在 `""`（用到時才驗）。下一次寫入存成第 2 版。舊呼叫端不傳對話，讀到的和以前相同。
- 寫：一律第 2 版；落盤不變式（`_check_board_rules`）只驗正在寫的那一張，其他張原樣寫回。刪到最後一張連檔一起刪。

### 2. 讀不懂不寫

- 整個檔讀不懂（JSON 壞、外層不是第 1 或第 2 版的形狀）或讀不到（連結以外的 OSError）、或正在讀寫的那一張驗不過：丟 `MissionBookUnreadableError`。它獨立、不繼承 `MissionPersistenceError`（那是「寫了沒有不確定」，這裡確定沒寫）；訊息固定、不含內容與路徑。
- 寫入路徑（建立、更新、互審結論、驗收、存檔、刪除與搬移單張）一律往外丟、不寫；`initialize` 換新之前也先讀這一張，壞的那一張不會被蓋掉。
- 只讀路徑當成沒有清單、記 log：每輪注入（ToolLayer 原本就接住）、現在時間區塊（照舊寫「read failed」）、舊讀取入口 `GET /v1/ui/mission`（和連結一樣回 404）、匯出（記一筆略過）。
- `mission_tools` 這次不加新的 except：落進既有的通用錯誤處理，回出固定訊息、沒有 `outcome=unknown`。PR 2 拆函式時改成結構化的工具錯誤。（DEV-B 修正加了查不到對話的拒絕，複雜度棘輪不能升，`get_board` 的排版拆成模組層的 `_render_board`，44 降到 43。）
- 改名（`move_board`）不擋：讀得懂的每一張把 `agent_id` 改成新編號，讀不懂的那一張原樣、整個檔讀不懂的原樣搬（ADR-0325 原本的做法）。
- `has_board`：檔裡有任何一張、或讀不懂，才算有（重置的剩餘計數、撞名檢查不會把壞檔當成沒有）。

### 3. 用哪段對話：`board_conversation` 一處決定

對話編號是用戶端帶來的（網頁新對話是 `session-<毫秒>`，猜得到），所以 Proxy 自己核對，不沿用 SoulLayer 的 `session_bound`（排程叫醒不經 SoulLayer，自訂模型的對話也不設）：

- 沒有對話、編號不合格（1～128 字、全是可印字元）→ `""`。
- 用只讀綁定欄位的嚴格查詢 `session_service.session_binding`（不解析對話樹）查這段對話；查詢出錯（`SessionPersistenceError`）不當成不存在、也不當成可以用，改丟 `ConversationLookupError`（不記進快取，下次重查）。**DEV-B 修正**：原本落到 `""`，寫入會改到 `""` 那張（`initialize` 整張換掉）還回成功，違反失敗就拒絕。現在：
  - `mission_tools` 除了等子代理結果（不碰清單）以外的動作，一律回結構化的工具錯誤、不讀不寫任何一張；
  - 只讀的路徑當成沒有清單：每輪注入不帶（ToolLayer 原本的 except 接住），現在時間區塊和讀不到一樣寫「read failed」。
- 對話存在、綁的代理人（經 `identify_agent` 正規化）是看板擁有者、呼叫者能驅動它（`can_drive_soul`，和 SoulLayer 同一個判斷）→ 用這段對話；否則 `""`。所有路徑同一個檢查，排程叫醒不另開例外（家模式、獨立頻道、從畫面重跑都已先存好對話；心跳的身分就是靈魂本身）。
- **唯一的放寬**：換靈魂後的第一輪。網頁在既有對話把靈魂從 A 換成 B 時，對話要等 dispatcher 准入（`admit_ui_stream`）才改綁到 B，排在 ToolLayer 之後。這時 `ui_authorized`、`ui_persistent_turn`、`is_toukasoul` 都成立、不是子代理、而且看板擁有者就是這一輪執行的靈魂，就把對話當成綁在它身上（對話存在、呼叫者能驅動照樣要成立）。安全的理由：持久模式的請求進 pipeline 前已核對呼叫者能用這段對話、版本對得上（`_authorize_ui_persistence`，`ui_persistent_turn` 只在那裡、所有檢查通過後設定）；dispatcher 只有在改綁成功之後才開始跑模型與工具，改綁失敗回 409／503、這一輪不會開始，所以不會寫到別人的對話。子代理派工時重設 `ui_authorized`，這裡另外再擋 `subagent_run`。
- 結果記在 ctx，鍵是（看板擁有者、對話編號、請求編號）：同一次請求只查一次；子代理的 ctx 由父代理衍生、排程的 ctx 跨脈衝沿用，換了擁有者或請求都重查。
- 呼叫點都傳這段對話：`mission_tools` 每個動作、ToolLayer 每輪注入、現在時間區塊（真的要讀清單時才查，無痕與 SNS 回合不查）、互審（`mission_tools` 算好「目標＋對話」一次，`run_review_round` 讀看板與寫結論用同一組；以前讀寫都沒帶 target，和工具找步驟用的不一致，順便修掉）。
- **外部派工**：看板擁有者是 DispatchAgent 時（督導帶 `target_agent_id`，或 ToukaDispatch 用 DispatchAgent 自己的身分），`MissionManager` 一律用 `""`、照舊整張覆蓋，`mission_tools` 不加分支。

### 4. 跟著對話走

- 刪對話成功後刪那段的清單；失敗只記 log，不影響刪對話。
- 設家成功、而且是設成家、舊家存在且不是同一段時，舊家那張搬到新家（舊家變唯讀，留在那裡沒人能接著做）。搬的條件：來源存在而且沒做完；目的地沒有清單、或那張已做完（沒有待辦／進行中／卡住，或已驗收）。0 步的清單算待辦。失敗只記 log，不影響設家。
- 啟動時（`prepare_conversation_boards`，排在 `init_db_async` 與 `recover_pending_restore` 之後，錯誤在函式裡接住）：
  - 綁家（只做一次，記號 `data/missions/.conversations`）：`.migrated` 寫好之後才做；每個靈魂 `""` 那張沒做完、而且有家，就照上面的條件搬到家對話。靈魂名單列不完整或查家出錯（`SessionPersistenceError`）不寫記號、下次再試；家的紀錄自相矛盾（`SESSION_SCOPE_MISMATCH`）當成沒有家、照樣寫記號。搬移本身出錯（例如那一張讀不懂）不重試、清單留在 `""`、照樣寫記號（不然一張永遠讀不懂的檔每次重開都重試）。全部做完才寫記號，不然之後 API 建的 `""` 清單會在重開時被搬走。
  - 清孤兒（每次）：代理人名單和 `is_unclaimed` 同一套來源（靈魂、`custom/` 第一層、系統編號、登記表、人類帳號）；檔名是雜湊、只能從名單算回去，名單外的檔不碰。對話確定不存在的才刪，`""` 不刪；查詢出錯的那一張不刪。資料庫一段對話都沒有、或一個代理人的孤兒超過一半或多於 10 張時那次不刪（可能是資料庫換了、用了舊備份或還原中；刪了就回不來，寧可留著。**DEV-B 修正**：原本兩個都成立才不刪，換了資料庫而孤兒不到 10 張、或舊備份少了超過 10 段但不到一半時會刪）。刪對話那一刻還在跑的那一輪又寫回來的，通常由這裡清掉；但孤兒超過那個代理人清單的一半時不清（例如它唯一的一張清單剛好是孤兒），那張會一直留著（見已知限制）。

### 5. 上限（`mission_manager.py` 的命名常數，寫那一張時套用、讀不截）

- 目標 500 字；測試紀錄留開頭 1,000 字與最後 3,000 字、中間標明省略（互審只看開頭 400 字判斷「N passed」，開頭要留著）；產出檔案 50 個；卡住原因 500 字。只截這次傳進來的值，不回頭改其他步驟（特別是做完的）。截斷是接受 `None` 的輔助函式，`update_task` 無條件呼叫、不加分支。
- 每個代理人最多 200 張、整個檔最多 2 MiB：超過時先清最舊的已做完清單（`""` 與正在寫的那張不清），還是超過就拒絕（`MissionBookFullError`），什麼都沒寫。訊息請靈魂告訴使用者（刪掉不要的對話），不叫靈魂去別的對話收（DEV-B 修正）。
- 步驟數 50、步驟描述 500 字的常數也在這裡定義；檢查在 PR 2 加進建立與加步驟。

### 6. 無痕不提供任務清單

- 內建工具清單改由 `tools/builtin/offered_schemas.py` 的一串過濾規則決定（OCP，加規則不改 ToolLayer）：開發者通道一條（行為不變，從 `dev_channel_tool.py` 搬來）、無痕任務清單一條（ctx 或請求任一個是無痕，和 ToolLayer 的無痕判斷相同）。
- 無痕時 `dispatch_subagent` 因此改成等子代理做完才回（既有的退路：沒有 `mission_tools` 就不能用憑證等結果）。

### 7. 拆掉與其他

- 拆掉 `ContextLayer` 的看板分支：生產路徑 ContextLayer 先跑、看板是 ToolLayer 才放進 ctx，只有 smoke 測試先跑 ToolLayer 才走到（而且會注入兩次）。
- 匯出改成 `agents/<編號>/mission_boards.json`（全部清單，原始內容），manifest 的 `included` 改 `agent_mission_boards`。

## 外部派工：程式不動、行為會變

ToukaDispatch 用的是同一套看板規則：測試紀錄截斷、產出檔案上限照樣套用；PR 2 之後還有每張 50 步、每步 500 字、做完的步驟不能再帶內容。外部派工目前沒接通，影響小；寫進外部派工的交班檔（PR 2）。

## 沒選的做法

- 每段對話一個檔：清孤兒、改名、重置、備份都要掃整個資料夾；同一把鎖也鎖不住同一個代理人的所有檔。
- 沿用 SoulLayer 的 `session_bound`：排程叫醒不經 SoulLayer，自訂模型的對話也不設；而且它只決定要不要注入前情，不該兼管寫入。
- 查詢出錯當成對話不存在：`async_db` 明定不明狀態不得降級成不存在；清孤兒會因此刪掉真的清單。
- 查詢出錯落到 `""`（一頁計畫附錄 G 原本的做法）：寫入改到不屬於任何對話的那張、工具還回成功。DEV-B 改成寫入一律拒絕、只讀當成沒有清單（§3）。
- 讀不懂當成空的再寫：一寫就蓋掉所有對話的清單。

## 已知限制

- 排程叫醒（預設獨立模式）用排程頻道自己那張，看不到網頁對話裡的清單；要接著做某段對話的事，把那段設成家、排程改用家模式（維護者第 2 題甲）。排程叫醒改到的清單不即時推到畫面（PR 3 也不做）。
- 升級時沒做完的舊看板放家對話；做完的、或靈魂沒有家的，留在不屬於任何對話的那張（匯出看得到）。舊看板當初是在哪段對話建的不回頭查。
- 同一個代理人的清單都在同一個檔，對話多了檔會變大；用 200 張、2 MiB、刪對話一起刪、重開清孤兒控制。
- 退回舊版看不到清單：舊版讀不懂第 2 版、會當成沒有看板；在舊版裡建清單會把整個檔蓋掉。退回前先備份 `data/missions`。
- PR 1～3 合併後到 PR 4 之前，舊右欄讀的是不屬於任何對話的那張，看起來是空的（照舊會自動跳出來）；維護者的 Docker 等 PR 4 合併後才更新。
- 清單檔到了 2 MiB 而且全是沒做完的清單時，不只建不了新清單，連既有那張的更新也會被拒（下一條的情況就會發生）。
- 其他對話放著沒做完的清單會占整個檔的額度：每步的測試紀錄最多約 4,000 字，10 步都帶滿的開發清單約 40 KB，約 50 張這樣沒做完的清單就到 2 MiB（中文紀錄每字 3 bytes，張數更少）；或 200 張沒做完的清單。這時任何一段對話都建不了新清單。PR 2～4 處理。
- 清孤兒的保險在孤兒超過一半時整批不清：一個代理人只有一兩張清單、其中一張的對話已經刪了（例如刪對話時剛好在跑的那一輪又寫回來），那張孤兒會一直留著，直到這個代理人的清單多到孤兒不到一半。它占額度、匯出看得到，不會出現在任何對話裡。
- 綁家的記號一直寫不上（名單一直列不完整、查家一直出錯）時，每次重開都再綁一次；這段期間之後建的 `""` 清單（沒做完、有家）也會被搬到家對話。
- 幾乎同時換家兩次（舊家 → B → C）時，清單可能卡在 B：設家與搬清單不在同一把鎖裡，B → C 那次搬的時候清單還沒從舊家搬到 B。
- 每次啟動清孤兒要讀名單裡每個代理人的檔、每張有對話的清單查一次資料庫，在啟動流程裡依序做；代理人與清單多時會拖慢啟動。
- 非持久模式的路徑上「呼叫者能驅動」在網頁與心跳等於恆真，沒有比對對話的 `owner_user_id`（對話綁的靈魂對、但不一定是這位人類的對話）。PR 3 做讀取入口時處理。
- 除錯端點 `POST /debug/execute` 能以靈魂身分寫任意對話的清單：這是既有的 Owner／admin 除錯能力，和「這次只有靈魂能改清單」有落差。

## 驗證（PR 1）

- 新測試：`tests/unit/test_mission_conversation_boards.py`（兩段對話互不影響、第 1 版讀寫、壞檔與壞的那一張不被覆蓋、固定訊息、上限與截斷、200 張與 2 MiB、對話編號格式、刪除與搬移單張、改名逐張改、`has_board`、舊看板搬家放 `""`、外部派工一律 `""`、鎖照樣串行）、`tests/unit/test_mission_conversation_wiring.py`（`board_conversation` 的每個條件、查詢出錯、排程三種、自訂模型、換靈魂後第一輪與每個條件、快取；工具每個動作、每輪注入、現在時間區塊、互審都用這段對話；無痕不列工具；匯出與舊入口；刪對話與設家；啟動綁家與清孤兒的保險）。
- 改寫：`test_mission_board_out_of_agent_reach_security.py`、`test_mission_board_lifecycle.py`、`test_samename_takeover_security.py`（讀第 2 版的那一張）、`test_mission_persistence_failures.py`（讀不懂、讀不到改丟固定訊息的例外）、`test_mission_concurrency.py`、`test_tool_schema_hygiene.py`、`test_mission_board_boundary_security.py`（替身多收對話參數）、`test_ext_review_fixes.py`（無痕不列任務工具）、`test_prompt_block_delimiters.py` 與 `tests/smoke/smoke_mission_awareness.py`（只走 ToolLayer、只注入一次）。
- DEV-B 第 1 輪修正的測試：查詢出錯時工具每個動作都回錯誤、兩張都原樣，等子代理結果不查，只讀路徑不中斷（`test_mission_conversation_wiring.py`）；現在時間區塊只在讀清單時查；互審用真的 `MissionManager` 在 `c1` 寫結論、`record_review` 帶對話（`test_mission_conversation_boards.py`）；清孤兒換了資料庫、用了舊備份、兩個保險的邊界；清單滿了的訊息；`test_memory_sources.py` 的 `ui_persistent_turn`。
- 守衛：`scripts/native_tool_contract_baseline.json` 的 `consumers` 補上新函式與改了參數的方法、新檔 `offered_schemas.py`；`initialize_mission` 的 `conversation` 是系統給的參數，列進它的 `trusted`。棘輪：PR 1 本體改到的函式複雜度都沒變；DEV-B 第 1 輪加了查不到對話的拒絕，把 `mission_tools` 裡 `get_board` 的排版拆成模組層的 `_render_board`，44 降到 43、基準重拍。

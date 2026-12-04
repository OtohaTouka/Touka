# ADR-0343：任務清單每段對話一張

- 狀態：✅ 已實作（PR 1 每段對話一張；PR 2 加、改、拿掉與規則；PR 3 即時推到畫面與讀取入口；PR 4 網頁畫面與拿掉舊入口；2026-12-03 試用後修正，§24、§25；第二次試用後，§26；第三次試用後，§27；第四次試用後，§28 取代 §26 的背景提醒）
- 日期：2026-12-01
- 決策者：維護者（總覽板第 133 項第 2 題甲「任務清單沿用任務看板改造」；task-list 一頁計畫第 4.2 版 12/01 17:21 回「全部照建議」：第 1 題甲「這次只有靈魂能改清單」、第 2 題甲「排程叫醒照每段對話一張」）
- 相關：[ADR-0045](0045-mission-board-fsm-and-artifacts-decoupling.md)（禁令 30 的 FSM，不改）、[ADR-0051](0051-dispatch-callback-channel.md)（派工回呼憑證放在 `metadata`）、[ADR-0134](0134-in-process-subagent-dispatch.md)（子代理沒有任務工具）、[ADR-0137](0137-adversarial-review-subsystem.md)（互審的落盤不變式與考卷鎖）、[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)（持久模式的條件提交與 UI 串流准入改綁）、[ADR-0266](0266-claude-tool-schema-root-combinators.md)（PR 2 改工具合約時照守）、[ADR-0274](0274-memory-conversation-search.md)（無痕讀寫不到舊對話；無痕不提供任務清單同一個方向）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（區塊與模式）、[ADR-0325](0325-mission-board-system-folder.md)（看板位置與整檔操作）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）
- 修訂 ADR-0325（檔案內容改第 2 版、改名逐張改編號、匯出改全部清單；位置與鎖不變，已回指）；修訂 [ADR-0267](0267-trusted-activity-timeline-and-continuity-v1.md) §6（最近完成每筆標明是不是這段對話，§24；別張清單做完的步驟不帶編號，§27；一般對話只列這段對話的，§28；已回指）；修訂 [ADR-0280](0280-memory-eval-fixed-stub-and-continuity-suite.md) 決策 3（「最近做完」情境改問多久以前，§27；兩個時間軸情境預放的完成改記在情境自己的對話、多一筆另一段對話的干擾項，§28；已回指）
- 影響範圍：ToukaMemory `models/mission.py`（`MissionBook`）、`services/mission_manager.py`（第 2 版存檔、`conversation` 參數、讀不懂不寫、上限、刪除／搬移單張、列出）；ToukaProxy 新 `services/mission_conversation.py`（`board_conversation`）、新 `tools/builtin/offered_schemas.py`（工具清單的過濾規則）、`tools/mission_tools.py`、`middleware/layers/tool.py`、`middleware/layers/context.py`（拆掉看板分支）、`services/continuity_service.py`、`services/review/review_loop.py`、`services/mission_boards.py`（刪對話、換家、啟動綁家與清孤兒）、`routers/ui_sessions.py`、`routers/proxy.py`（`ui_persistent_turn`）、`utils/async_db.py`（`session_binding`、`has_any_session`）、`services/gdpr_export_service.py`、`main.py`。PR 2：ToukaMemory `services/mission_manager.py`（加改拿掉、規則純函式、上限、`TaskListRuleError`）、拆掉 `tools/mission_tools.py`（與 `tools/__init__.py` 的登記、`tools/schemas.py` 的 Memory 版 schema）；ToukaProxy `tools/mission_tools.py`（一個動作一個函式）、`tools/contracts.py`（三個新動作）、`middleware/layers/tool.py`（讀不到的那一行）、`services/mission_conversation.py`（`BOARD_NOT_READ_NOTE`）、`services/hooks/lifecycle.py`、`services/prompt_blocks.py`、`config/auth_policies.json`（與 `.example`）；ToukaDispatch `server.py`。PR 3：ToukaProxy 新 `models/task_list.py`（畫面資料模型）、新 `utils/task_list_events.py`（轉換與事件）、`models/session_persistence.py`（`TRANSPORT_MODELS`）、`tools/mission_tools.py`（收尾送事件、`get_board` 每欄一行）、`services/mission_status.py`（`board_text`，自 `middleware/layers/context.py` 搬來）、`services/mission_conversation.py`（發請求的人能用這段對話）、`utils/async_db.py`（`session_binding` 多讀擁有者）、`routers/ui_sessions.py`（讀取入口）。試用後修正（2026-12-03）：ToukaProxy `utils/continuity_events_db.py`（最近完成多讀「是不是這段對話」）、`services/continuity_service.py`（`RECENT_LABEL`、每筆標對話）、`middleware/layers/context.py`（`MISSION_PLAIN_WORDS_HINT`）。第二次試用後（2026-12-03 晚上）：ToukaProxy `services/mission_status.py`（`PLAIN_PROGRESS_WORDS`）、`tools/mission_tools.py`（工具說明）、`middleware/layers/context.py`、`services/continuity_service.py`（`RECENT_ELSEWHERE_NOTE`）。第三次試用後（2026-12-04）：ToukaProxy `services/continuity_service.py`（`OTHER_LIST_TASK_DONE`）；記憶評估 `tests/memory_eval/scenarios.py`（`continuity_recent_done` 改問多久以前）；實際驗證 `ToukaChat/e2e-real/task-list.spec.ts`。第四次試用後（2026-12-04）：ToukaProxy `utils/continuity_events_db.py`（`_RECENT_HERE`、`read_snapshot` 的 `recent_here_only`）、`services/continuity_service.py`（`RECENT_LABEL_HERE`、拿掉 `RECENT_ELSEWHERE_NOTE`、紀錄起點的判斷）；記憶評估 `tests/memory_eval/scenarios.py`、`seeding.py`、`runner.py`（預放的完成記在情境自己的對話、多一筆干擾項）；實際驗證 `ToukaChat/e2e-real/task-list.spec.ts`、`lib/constants.ts`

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

## 決定（PR 2：加、改、拿掉與規則）

### 8. 工具一個動作一個函式

- `mission_tools` 的每個動作拆成自己的函式（`_initialize`、`_update_status`、`_get_board`、`_add_tasks`、`_edit_task`、`_remove_task`、`_finalize`、`_request_review`、`_await_dispatch_result`），都回 `ActionOutcome(text, board)`：寫入類動作成功時帶寫好的那張清單，只讀類帶 `None`。`request_review` 只改審查欄位、精簡版畫面用不到，也帶 `None`；同一個狀態再標一次（例如已做完的步驟再標完成）是沒事，帶 `None`。
- 分派保留字面比對、留在 `mission_tools` 本體（守衛 #45 只看它，動作集合等於合約的鍵）；比對之後無條件呼叫 `_finish_action`（這次只回文字；PR 3 在這裡送清單事件，判斷都放在它裡面，`mission_tools` 不再加分支）。錯誤包裝集中在 `_error_result` 一處。複雜度 `mission_tools` 43 → 12、`MissionManager.update_task` 21 → 5，基準重拍。
- 讀不懂的清單檔改成結構化的工具錯誤（`reason: task_list_unreadable`，建議告訴使用者、不要重試、不要另建清單）。規則擋下（`TaskListRuleError`）是模型可以修正的事，記 INFO、不記 ERROR 堆疊，回結構化的 `validation_error`（禁令 59，和 `_request_review` 擋做完的步驟一致；建議照訊息改這次的呼叫）；三個新動作缺參數也一樣（`_missing`）。舊動作缺參數的 `"Error: ..."` 文字不動。

### 9. 加、改、拿掉沒開始過的步驟

- `add_tasks`（`tasks`，`after_task_id` 選填，插在它後面，否則接在最後）、`edit_task`（`task_id` 加上 `description`、`dependency_task_ids` 至少一個）、`remove_task`（`task_id`）。`MissionManager` 有同名方法，共用一個「鎖內讀 → 改 → 重算總體狀態 → 寫回」的流程，改的時候出錯什麼都不寫。
- 共同規則：這段對話要有清單、還沒做完（總體不是 DONE）、沒有驗收結論。改、拿掉只限沒開始過的步驟；帶 `verification_cmd` 或 `review_required` 的步驟不能改、不能拿掉（考卷不能自己改，ADR-0137）。
- 「沒開始過」（審查修正）：`Task.started_at` 在步驟第一次離開 TODO、或 TODO 時帶了產出或測試紀錄時由 `update_task` 記下（第 3 批：只帶內容不改狀態也算，不然拿掉或換新會讓產出紀錄消失；建立時帶的內容不走這裡），改回 TODO 也留著；否則把進行中、卡住或（有權限時）失敗的步驟改回 TODO，就能改寫、拿掉或整張換新，產出紀錄跟著消失。舊資料沒有這個欄位（None），照現在的狀態看；從別的狀態改回 TODO 時補記。
- 開始過、後來不做的步驟的收尾路（既有動作，不加新規則）：標 `FAILED`（進行中可以直接標；卡住的先回 DOING 再標；開始過、現在是 TODO 的也先開始再標，狀態圖不准 TODO 直接轉 FAILED）；沒開始過的可以拿掉；剩下的都做完或失敗時，`can_replace` 准許整張換新。一般身分不能把 FAILED 改回 TODO（禁令 31），所以失敗的步驟留在清單上、總體是 FAILED，清單不會卡著：換新或之後不再寫它都可以。
- 這條收尾路的後果（継初 12/02 決定維持計畫核准的規則「改、拿掉只限沒開始過的步驟」，不放寬）：放棄一個開始過的步驟只能標 FAILED，清單之後總體是 FAILED、再也不能驗收；只卡住過（TODO → BLOCKED → TODO）的步驟也算開始過。開始過、現在是 TODO 的步驟仍可照常開始、做完；拒絕改寫或拿掉時的訊息會這樣說，並照那一步現在的狀態教怎麼標 FAILED（TODO 先開始、BLOCKED 先回 DOING；第 4 批，原本只寫「標 FAILED」，照做會被狀態圖擋），提醒清單之後會算失敗。
- 換新之後，舊清單步驟的測試紀錄與產出路徑不留（不是存成歷史），只剩活動紀錄裡的狀態事件；產出檔本身還在。
- 加的步驟規則和建立一樣（帶驗證指令就上鎖）；`task_id` 必填，不能和現有的、也不能和拿掉過的撞。改相依、加步驟都重跑相依存在與找環（純函式 `check_dependency_graph`，建立也用它；改成不遞迴的寫法，順便擋重複編號）。
- 拿掉：有別的步驟依賴它就拒絕、訊息列出是哪幾步；只剩一步時不能拿掉（要換整張就照換新規則）。記在 `metadata["removed_tasks"]`（`{id, description, removed_at}`，留最新 50 筆，完整版畫面顯示、不放進給靈魂的區塊），編號另外留在 `metadata["removed_task_ids"]`，不能再給新步驟用；它的互審暫存 `review_fixes:<id>` 一起刪。
- hook：加步驟每新增一步發一次 TaskCreated（`notify_tasks_created` 多一個 `task_ids`）；改、拿掉不發（沒有對應的事件種類），也不記活動紀錄。
- 權限設定（`auth_policies.json` 與 `.example`）新三個動作都是 `safe`，拿掉 Memory 版工具的 `get`、`init`、`update`。舊設定檔沒列時新動作是 `dangerous`，只會更嚴（GHCR 安裝要手動加，寫在部署交班與 README_QUICKSTART）。

### 10. 什麼時候可以整張換新

- `initialize` 只在這張清單可以換的時候換（純函式 `can_replace`）：原本沒有、已驗收、全部沒開始過而且沒有帶驗證指令或要審查的步驟、或沒有待辦／進行中／卡住的步驟（剩下的都做完或失敗）。其他情況丟 `TaskListRuleError`，訊息叫靈魂改用加、改、拿掉，或先把剩下的步驟標好狀態。
- 「不屬於任何對話」那張也照這個規則；只有看板擁有者是 DispatchAgent 時照舊整張覆蓋（`MissionManager` 決定，督導帶 target 或 DispatchAgent 自己呼叫都一樣）。
- 同一回合裡每輪注入時查不到對話、工具時查得到的情況（PR 1 審查留下的事）：靠這條規則，模型呼叫 `initialize` 也換不掉做到一半的清單；每輪注入另外寫一行「這一輪讀不到任務清單，可能還在，不要另建」（`BOARD_NOT_READ_NOTE`，包在同一個 `mission_awareness` 標籤裡）。

### 11. 已做完的步驟（禁令 30 補擋）

- `update_task`：同一個狀態再標一次、沒帶任何內容時當成沒事，不寫（第 3 批從「只有 DONE」放寬到每個狀態：失敗再標一次失敗原本會再寫一次、外部派工再送一次摘要空白的回呼，蓋掉第一次的失敗原因）。已經卡住的步驟再標一次 BLOCKED、不帶原因也是沒事，不寫、原本的原因保留（第 4 批更正：之前寫成「一定帶原因、不受影響」不對）；從別的狀態轉 BLOCKED 照舊必填原因。已做完的步驟帶產出、測試紀錄或原因就拒絕。
- 空字串、空清單當成沒帶內容（第 4 批，`_task_changes` 只收 `None`、`""`、`[]` 以外的值）：模型常把選填欄位填成空值，以前會把失敗原因蓋成空字串（外部派工再送一次空摘要回呼）、清空產出、在 DOING → DONE 時先清掉證據再標做完，TODO 只帶空的測試紀錄也會被記成開始過。後果：已做完的步驟再標完成、只帶空值，從「拒絕」變成「沒事」（帶非空內容照舊拒絕，禁令 30 不變）；更新不能用來清空欄位（文件沒寫過能這樣做）；轉 BLOCKED 帶 `blocker_detail=""` 照舊被擋（`check_transition` 看的就是有沒有非空的原因）。有沒有真的寫在鎖裡決定，記在實例欄位 `last_update_written`（比照 `idle_lists_cleared`；每次呼叫都用新的 `MissionManager`）。工具照舊回成功，但沒寫就不發 TaskCompleted、不記活動紀錄；外部派工沒寫就不送回呼（不會把第一次的結果摘要蓋成空字串）。審查修正：原本工具在鎖外先讀那一步原本的狀態，並行兩次標完成會發兩次 TaskCompleted、記兩筆活動。
- `record_review` 對 DONE 的步驟拒絕；`_request_review` 拿到步驟後先擋 DONE，才蒐證、跑驗證指令、呼叫審查模型（不先花錢才失敗；不加在 `run_review_round` 裡）。正常流程互審在標完成之前跑，不受影響。
- 狀態檢查拆成純函式 `check_transition`（狀態圖、FAILED 重設權限、BLOCKED 必填原因、相依做完）。狀態圖、權限、互審閘本身不改。
- 總體狀態一處重算（純函式 `recompute_status`，更新、加、拿掉共用）：0 步是 TODO；全部做完而且審過是 DONE；有進行中是 DOING；有失敗是 FAILED；其他是 TODO（修掉「失敗的步驟重設回待辦後總體不回 TODO」）。

### 12. 上限（PR 2 補上的）

- 超過就拒絕（截了會變成錯的值）：每張 50 步、步驟描述 500 字、步驟編號 64 字、驗證指令 2,000 字、每個產出檔案路徑 512 字（建立、加步驟、改寫、更新產出都檢查）。描述與步數也寫進公開合約的 `max_length`（讀同一個常數）。
- 新步驟的編號（審查修正）：1～64 字、可印字元、不含空白（`str.isprintable()` 擋控制字元與零寬字元）。清單畫面一行一步、編號原樣顯示，換行能偽造一行「✅ 做完」。純函式 `check_task_id`，`_new_task`（建立、加步驟）與公開合約的 `MissionTaskInput.task_id` 共用。`get_board` 的完整畫面照原文印步驟描述與測試紀錄，描述裡的換行仍能看起來像多一行；每輪注入的 `<mission_awareness>` 每一步已壓成一行（`_board_text`），不受影響；完整畫面 PR 3 也改成每欄一行（§19）。
- 開發規範 `boundary_rules` 最多 20 筆、每筆 500 字；相依步驟 `dependency_task_ids` 最多 50 個（每張步數）、重複的只留一個（保留順序）。純函式 `check_boundary_rules`、`unique_dependencies`，建立、加、改與公開合約共用同一組常數。
- 截斷：驗收結論 2,000 字（和目標一樣是文字）。
- 「已拿掉的步驟」紀錄 50 筆、拿掉過的編號 500 個（更舊的編號可以再用，見已知限制）。
- 既有超過的內容照舊讀得到；只檢查這次傳進來的值。
- 規則擋下丟 `TaskListRuleError`（繼承 `ValueError`，外部派工與舊呼叫端的 `except ValueError` 照樣接得住；不是 `ValueError` 本身，所以不用 `# noqa: RAISE_STRING_BAN`，原本 7 處豁免一起拿掉）。

### 13. 拆掉與其他

- 拆掉 Memory 那份同名 `mission_tools`（被 Proxy 的蓋掉、從來叫不到）、它在 `memory_tool_registry` 的登記、沒人用的 Memory 版 `MISSION_TOOLS_SCHEMA`；規則分流 `docs/rules/modules.json` 拿掉它的路徑。
- 外部派工的完整性檢查（外部 session 只能寫被指派的那張）抽成 `_bound_mission_error`：讀不懂的看板檔回固定錯誤文字 `BOARD_UNREADABLE`，不再漏出例外（PR 1 審查留下的事；`dispatch_update_task` 複雜度 19 → 17）。審查修正把終態回呼抽成 `_send_terminal_callback`、沒寫入就不送，複雜度 17 → 14，離開棘輪基準。
- `ToukaMemory/README.md` 的任務看板段改成指向 Proxy 的工具；`tests/smoke/smoke_memory_tools.py` 拿掉叫舊 Memory 工具的第 4 段（任務清單由 `smoke_mission_awareness.py` 走 Proxy）。
- `tests/conftest.py` 第 1b 步每個測試前清掉共用沙盒的 `missions`：做到一半的清單不能整張換新，上一個測試留下的清單會擋住下一個測試在 `""` 上建立。
- 給靈魂的說明：工具說明寫明每段對話一張、用加改拿掉調整、做到一半不能換新。`<harness_context>` 的「Missions and stopping」只把「記在任務板上」改成「每段對話各記各的」（tracked per conversation）：那個區塊有 800 token 上限（ADR-0139），已經在上限邊緣，照 ADR-0257 的先例不調高上限、不加句子。

### 14. 放不下時清哪幾張（PR 1 審查留下的事；継初 12/02 核准）

- 其他對話放著沒做完的清單會占整個檔的額度：約 50 張帶滿測試紀錄的開發清單就到 2 MiB，之後任何一段對話都寫不進去。
- 存檔改成緊湊格式（不縮排）。沒有測試紀錄的清單約省 40%（200 張短清單約 2.2 MB → 1.2 MB）。仍是第 2 版 JSON，下次寫那個代理人的檔時才改；舊版讀得懂。
- `_fit_book` 整個檔只序列化一次：每張的大小算一次、用加總判斷（緊湊格式下加總就是整個檔的大小，沒有誤差），清的時候扣掉那一張；以前每清一張就整檔重新序列化。放得下時不排清的順序（排順序要驗每一張）。
- 清的順序（`_spare_boards`）：驗不過的那一張不清（不認得的狀態、缺欄位不能當成做完或很久沒動；審查修正）；先清已做完的（最舊的先）；還不夠，再清超過 30 天（`STALE_OPEN_BOARD_DAYS`）沒更新、沒做完的（最舊的先，看那張的 `updated_at`）。`""` 與這次寫的那張永遠不清；只在這次寫入放不下時清，不主動清；還是放不下照舊丟 `MissionBookFullError`、什麼都沒寫。
- 為什麼 30 天：專案常會暫停好幾週，而且只有放不下時才清，緊湊格式又讓空間變大，用 30 天比較不會讓人意外（継初 12/02，原提 14 天）。
- 看得見（ADR-0078 失效不沉默）：清掉沒做完的清單時記 WARNING（代理人與張數，不記內容）；`MissionManager` 實例記下這次清了幾張（`idle_lists_cleared`），工具的收尾輔助函式在結果後面加一句：清掉了其他對話幾張超過 30 天沒更新、沒做完的清單，回不來，請告訴使用者，對話還在、清單可以重建（`IDLE_LISTS_CLEARED_NOTE`；結構化的結果加成 `note` 欄位，照樣解析得了）。只清已做完的清單不加。
- 被清掉的清單回不來；那段對話還在，靈魂下次在那段對話看不到清單，可以重建。
- 沒選：每張清單的大小上限（設小一般開發清單就超過、設大幾張就滿，而且超過時連標完成都寫不進去，靈魂會卡住）；縮短其他張已做完步驟的測試紀錄（改到做完的步驟，違反禁令 30）。

## 決定（PR 3：即時推到畫面與讀取入口）

### 15. 畫面資料：精簡版與完整版

- `models/task_list.py`：`TaskListSummary`（串流事件用：目標、總體狀態、更新時間、每步的編號、描述、狀態、卡住或失敗的原因、拿掉了幾步）與 `TaskListView`（讀取入口用：再加驗收結論、每步的相依、要不要審查、審查狀態、驗證指令、測試紀錄、卡住原因全文、`artifact_ref` 與 `artifact_refs` 兩欄分開〔禁令 32〕、已拿掉的步驟）。子模型分開命名（`TaskListSummaryStep`、`TaskListViewStep`、`TaskListRemovedStep`），不和既有 schema 撞名。
- 只有白名單欄位：不帶 `metadata` 的其他內容（外部派工的回呼憑證不再送到網頁）、`evidence_digest`、`reviewer_id`、`critic_verdict`。
- 這個檔是純合約，只匯入 pydantic：`TaskListEvent` 登記在 `session_persistence.TRANSPORT_MODELS`，而匯入 `memory_server` 會載入設定。上限照抄存檔的上限，測試逐一釘住相同；舊清單超過現在上限的內容在畫面上截短，不讓回應驗證失敗變成 500。測試紀錄和存檔同一套截短（留開頭 1,000 字與最後 3,000 字，結尾的「N passed」留著），其他欄位截掉超過的部分。步數不截（新清單最多 50 步，整個檔最多 2 MiB）。
- 事件型別字串只寫在這個檔的常數 `TASK_LIST_EVENT_TYPE = "task_list"`，事件模型的 `Literal` 與組事件的函式都引用它。
- 從清單轉成畫面資料、組事件只在 `utils/task_list_events.py`（`task_list_summary`、`task_list_view`、`task_list_event`）；不放 `utils/progress_events.py`（継燈 A2 的後續 PR 可能改那個檔）。

### 16. 串流事件 `task_list`

- `{"type": "task_list", "session_id": …, "board": TaskListSummary | null}`，事件模型 `TaskListEvent`。
- 在 PR 2 留好的收尾 `_finish_action` 裡送：它無條件呼叫 `_push_task_list`，判斷都在那裡，`mission_tools` 本體不變。工具執行器注入的事件通道（`_emit_event`）記在 `MissionCall.emit`。
- 條件：動作真的寫好了一張清單（`ActionOutcome.board`）；這一輪有人在場（`is_human_present`：串流請求 `resumable_stream`，而且不是子代理、外部派工、排程叫醒）；`board_conversation` 核對過的這段對話；清單擁有者不是 DispatchAgent（督導帶 `target_agent_id` 時不送，不然最新訊息下面會出現 DispatchAgent 那張）。
- 誰收得到：`routers/proxy.py` 對所有 `/messages`、`/chat/completions` 都設 `resumable_stream`，所以除了網頁，IDE 與直接打聊天端點的串流也會收到（不認得就略過）；沒有 `resumable_stream` 的內部呼叫不送。
- 帶驗收結論的 `finalize` 有寫入，會送。只讀的動作、沒有真的寫入的動作（同一個狀態再標一次、互審）不送：精簡版本來就沒有審查狀態，畫面打開完整版時要重讀讀取入口（PR 4）。
- 送失敗只記 WARNING，不影響工具結果與清單。
- 事件不存進回覆：不加回覆節點的欄位、不碰 `ToolStepCollector`。清單的正本只有 `MissionManager` 的檔；排程叫醒改到的清單也從讀取入口讀得到。重新整理後串流從頭重播，事件會再送一次，畫面以最後一則為準。
- VS Code 擴充的串流白名單沒有 `task_list`，會略過（這次不改擴充）；網頁的白名單在 PR 4 加。

### 17. 讀取入口 `GET /v1/ui/sessions/{session_id}/task-list`

- 回 `TaskListResponse {board: TaskListView | null}`。要登入（`_require_authenticated`）；對話不存在回 `null`；對話存在但 `_can_access_session` 不過回 403（和 `get_session` 同一套，IDOR）；資料庫讀不到回 `SESSION_SAVE_FAILED`。
- 清單擁有者是對話存檔綁的代理人（`identify_agent` 正規化，`ToukaSoul<名字>` 也行），用那個身分讀；入口不收任何客戶端標頭，`X-Touka-Soul-ID`、`X-Agent-ID` 沒有作用（禁令 16）。
- 下列情況回 `board: null`：群聊對話、綁外部派工的對話（DispatchAgent 一律用 `""`，不出現在對話裡）、存檔綁的標籤沒人認得（`identify_agent` 回 `None`；系統代理人 DebugAgent 不一定在註冊表，照樣讀它自己的）、對話編號不能當清單的鍵（例如超過 128 字）、清單檔或那一張讀不懂、路上有連結（ADR-0293）、`MissionManager` 的對話編號驗證錯誤。後四種記 log。沒人認得的標籤不進 `MissionManager`：不然每個標籤都會在清單鎖的快取永久多一筆。
- 清單鎖等 30 秒逾時、建鎖資料夾失敗與其他系統錯誤回固定的 500，回應不帶例外內容（禁令 23）。
- `session_binding` 多讀一個欄位 `owner_user_id`（仍不解析對話樹）。

### 18. 發請求的人要能用這段對話

- PR 1 的已知限制：網頁與排程叫醒的呼叫者已換成靈魂身分，「能驅動」恆真，沒有核對這是不是這位人類能用的對話。
- `board_conversation` 加一個條件 `_requester_may_use`：
  - 網頁請求（`ui_requester`）：照讀取入口與 `get_session` 的 `can_access_session(請求者, 綁的代理人, owner_user_id)`。admin、對話擁有者、擁有綁定靈魂的人類（ADR-0107 的聯集）都可以，所以和網頁讀得到的範圍一致；持久模式本來就在 `_authorize_ui_persistence` 核對過同一件事。
  - 沒有網頁請求者、但有人類 principal（`human_principal_id`；IDE、直接打 API）：要是那段對話的擁有者（拿不到這位人類的完整身分，往嚴格的方向）。
  - 排程叫醒、內部呼叫沒有人類 principal：對話由伺服器選（家、排程頻道，或從畫面重跑時已核對），照舊。
  - 對話沒有擁有者（舊資料）時：人類 principal 那條路照舊只看綁定；網頁那條路仍照 `can_access_session`（admin、擁有綁定靈魂的人類照樣可以）。
- 對不上照舊落到 `""`（不屬於任何對話那張），不寫進別人的對話。

### 19. `get_board` 每個欄位一行

- 完整畫面每個欄位（目標、編號、描述、相依、產出、驗證指令、測試紀錄、卡住原因）都經 `board_text` 壓成一行、中和區塊標籤；測試紀錄與卡住原因改接在同一行（` — *Test Log:* …`），換行不能再假裝成另一步，外部派工工人寫的測試紀錄也一樣中和（PR 2 交下來的兩件事）。
- `board_text` 從 `middleware/layers/context.py` 的 `_board_text` 搬到 `services/mission_status.py`，每輪注入與 `get_board` 共用一個說法。

## 決定（PR 4：網頁畫面）

### 20. 畫面資料放 store，不進對話樹

- `ToukaChat/src/lib/chat/taskListStore.ts`（zustand，以對話編號為 key）：串流事件的精簡版、讀取入口的完整版、事件數 `version`、完整版是在第幾則事件時送出讀取的 `viewVersion`、展開狀態、做完的記號、讀取中與讀不到。放 `lib/chat/`：計畫寫的 `lib/stores/` 不存在，`lib/chat/*Store.ts` 是現有慣例。
- 事件：較新的 `updated_at` 贏（同時間照收：同一秒內兩次寫入，後到的贏）。
- 讀取結果（DEV-B 第 1 輪）：送出讀取後沒有新事件（`version` 沒變）時，一律以讀回的為準、不比時間：事件在寫入之後才送，送出前看過的事件，伺服器處理請求時都已寫好；時鐘倒退被丟掉的事件也由串流結束那次重讀修回來。讀取期間有新事件時，只收比事件新的（時間相同留事件那版，不清做完的記號），讀到 `board: null` 也不清。
- 右欄要不要再讀看 `needsFullRead`：有清單，但還沒讀過完整版，或讀完之後又收到事件（`viewVersion` 和 `version` 不同）；不比時間。
- 做完的記號只跟著同一張：讀回的和原本的都是做完、而且 `updated_at` 相同才沿用；換成別張、在串流外做完的，不算在你眼前做完。
- 換帳號或換後端時整份清空（`SessionListProvider.ensureScope`，和失敗細節同一處）；`loadTaskList` 另外在回應後、解析後與出錯時各核對一次 `requestScope`，舊身分的結果不寫、不記錯。
- 串流事件的型別字串 `TASK_LIST_EVENT` 放在不含 store 的 `lib/chat/taskListEvent.ts`（照 `turnNotices`、`interjections`）：傳輸層 `connections.ts` 不匯入 store。
- 不進對話樹、不存進回覆（§16）：重新整理後串流從頭重播，事件再送一次，以最後一則為準。

### 21. 什麼時候讀讀取入口

- `useTaskListSync` 掛在 `ChatArea`：換對話、串流結束（`isSending` 由 true 變 false）、對話重新讀取時重讀。
- 「對話重新讀取」用既有的接點：這段對話的 `revision`（`SessionListProvider` 的對話列表；`SessionActivityProvider` 判斷內容舊了也用它）。重新連線、從另一個分頁回來重讀對話時 `revision` 會變，清單跟著重讀；沒有新增事件（継初 12/02）。
- 右欄只在打開時讀（`RightSidebar` 傳 `isOpen`）：打開或換對話時讀一次，開著時又有新事件（`needsFullRead`）再讀；收起時不讀。按重試或重新讀取也讀。對話編號由 `page.tsx` 經 `RightSidebar` 用 prop 傳，右欄不用 `useChat()`（每個串流片段、每次打字都會讓整個右欄重畫）。
- 每段對話同時只跑一個讀取（`loadTaskList`）：讀的期間又要讀（例如連續好幾則事件），就記著、跑完再讀一次，不累積成很多次；結果照送出的順序寫，完整版不會倒退。

### 22. 停靠列與右欄

- 停靠列 `components/chat/TaskListDock.tsx` 取代 `PlanTracker`，放在最新訊息下面，只讀 store。沒做完預設展開、做完的預設收合；清單一律有高度上限、在裡面捲動（步數少但描述有大量換行時也不把對話推走）；0 步不畫空清單。做完的清單只在「在眼前做完的那一則你的訊息」還是最後一則時顯示：串流收到做完的事件時記下助理節點的 parent（你的訊息），之後你送下一則就不顯示；重新整理後沒有記號，不顯示。
- Virtuoso 的 Footer 是固定的元件 `components/chat/ChatFooter.tsx`，對話編號與最後一則你的訊息經 context 給（`ChatFooterContext`）：Footer 每次換成新的函式，Virtuoso 就把它重新掛上。展開狀態仍放 store。
- 右欄 `components/task-list/TaskListPanel.tsx` 取代 `MissionBoard`（分頁 `mission` 的名字改成「任務清單」；分頁鍵只是內部鍵、使用者看不到，這次不改）：完整版的每個欄位，0 步不畫進度條；步驟卡 `TaskListStepCard` 包 `React.memo`。不再看 `X-Touka-Soul-ID`、不再標「外部 AI」。
- 清單是模型寫的，一律當純文字；產出路徑只是文字（存檔只擋 `..` 與絕對路徑，`javascript:`、`%2e%2e`、U+202E 這類字串照樣存得進去）。
- 右欄不會因為清單自動打開；「看完整版」才打開。畫面字全部走翻譯（`task_list.*`）。審查狀態只有 `REVIEW_STATES` 那 6 個走翻譯，其他照原字串顯示、不經過 `t()`（原文可能長得像翻譯語法，例如 `$t(...)`）；步驟狀態不認得的用後備圖示、照原文標示，不讓整列丟錯。
- 禁令 32 的範圍（`docs/rules/modules.json`）列存或畫 `artifact_ref`、`artifact_refs` 的檔：`components/task-list/*`（步驟卡畫兩欄）、`lib/chat/taskListStore.ts`（存完整版）。停靠列只畫精簡版（沒有這兩欄）、`useTaskList.ts` 只把讀回的原樣交給 store，不加；`useArtifacts.ts` 已經沒有任務型別，拿掉。

### 23. 拿掉舊入口與舊畫面

- `GET /v1/ui/mission`（與 `/ui/mission`）拿掉，回 404。它看 `X-Touka-Soul-ID` 選看板、讀不屬於任何對話的那張；新入口只看對話綁的代理人（§17）。督導身分在舊入口看得到 DispatchAgent 那張，新入口看不到（外部派工一律不出現在對話裡）。舊入口讓特權身分（含 Owner 角色的代理人）讀任何靈魂的看板；新入口照 `can_access_session`（和 ADR-0245 一致），Owner 角色的代理人不再能讀別的靈魂的對話清單，人類管理員照樣可以。
- 舊入口的測試改指新入口或刪掉（每條刪掉的都有新入口的對應測試，見驗證）；`endpoint_auth_allowlist.py` 原本就沒有它。
- 拿掉 `PlanTracker`、`MissionBoard`、`lib/mission_utils.ts`、`useArtifacts` 的 `missionData`、`touka_mission_updated` 視窗事件與它們的翻譯（ADR-0342 決定 12、已知限制與驗證已註明）。進度提示「自主回合」改叫「工具輪」，用量分類 `mission_awareness` 改叫「任務清單」。

## 決定（試用後修正，2026-12-03）

維護者的試用（總覽板第 149 項，継燈代走）發現兩件事：另開一段對話請靈魂列兩步時，靈魂說「t1 在 15:50 就完成了」，那是前一段對話的清單；靈魂跟使用者說進度時用了「看板」「DONE／TODO」「t1」。

### 24. `<continuity>` 的「最近完成」每筆標明是哪張清單的

- 原因：清單改成每段對話一張（§3），`<mission_awareness>` 與看板那一行都照對話讀，但「最近完成」（ADR-0267 §6）列的是這個靈魂所有對話的 `task_done`／`mission_completed`／`mission_finalized`，沒標是哪張。每張清單的編號都從 t1 起，模型分不出是哪一張。
- 做法：照舊列這個靈魂所有對話的（7 天、最多 3 筆），每筆後面標一個：
  - `(current task list)`：事件的清單編號（`task_done` 的 metadata `mission_id`、另兩種的主題）就是這一輪讀到的這段對話的清單（做完了也算；換家搬過來的清單，在舊家做完的步驟也算）。
  - `(this conversation, another task list)`：這段對話做完、但不是目前這張（同一段對話整張做完後換了新的、或改外部派工看板）。
  - `(another conversation)`：其他對話做完的（含不屬於任何對話的那張）。
  - 這一輪讀看板失敗時（看板那行寫 `unknown (read failed)`）不說是不是目前這張，只標 `(this conversation)` 或 `(another conversation)`。
- 標籤改成 `Recently completed (any conversation, …)`，和 `Last message from a human (any conversation)` 對照。`_RECENT` 多讀一欄 `session_id IS ?`，用這一輪的對話編號（和記事件時同一個來源，`ctx` 的 `session_id`；空字串和寫入時一樣當成沒有對話）。目前清單的編號由 `_mission_line` 讀看板時一併回傳，不多讀一次。沒有對話的請求不標。
- 標記最多讓區塊多約 120 字。`test_full_block_stays_small` 用最長的標記、一般長度的任務編號，量到 1,596，上限改 1,650；任務編號很長時（最多 32 字）可能再多約 90 字，程式不截斷。
- 沒選只列這段對話的（第一版 `41a1ea66`，DEV-B 第 1 輪退回）：獨立模式的排程叫醒在自己的頻道做完的事，回到家就完全看不到，ADR-0267 要的「靈魂知道自己最近做了什麼」少了一塊；記憶評估的 `continuity_recent_done` 情境（完成記在較早的另一段對話）會穩定答不出來；新對話「最近完成」幾乎都是空的，可信紀錄起點那行每輪都會多出來。只標對話（第二版 `56ea52a6`）也不夠：同一段對話換了新清單後，舊清單的 t1 會標成這段對話（DEV-B 第 2 輪）。（§28 改成一般對話只列這段對話的，這三個理由怎麼處理見 §28。）

### 25. 清單區塊提醒跟使用者用一般說法

- `render_mission_block` 在標題下加一行 `MISSION_PLAIN_WORDS_HINT`：清單是給模型看的內部狀態，跟使用者說進度時用一般說法（例如「第一步做完了」），不說 t1、DONE、看板這類編號與狀態字。
- 只是提示，不擋：模型仍可能照用；工具結果與 `get_board` 的寫法不變。

### 26. 第二次試用後：建清單那一輪也提醒、別段對話的只當背景

§24、§25 上線後維護者請継初代試第 149 項（12/03 22:20，ToukaTester、Auto，3 則訊息）：第二段對話兩次都正確說出那個完成是另一段對話的、這張還是 0／2。另外看到兩件事：建清單的那一輪滿口 t1、DONE、TODO、看板；之後每一輪都主動提起另一段對話的完成。

- 一般說法的那句抽成 `mission_status.PLAIN_PROGRESS_WORDS`（同時補上試用時也出現的 TODO），清單區塊（§25，`MISSION_PLAIN_WORDS_HINT` 改成引用它）與 `mission_tools` 的工具說明共用。原因：`<mission_awareness>` 在一輪開始時組好，建清單的那一輪還沒有清單、看不到提醒；工具說明每輪都在。
- 最近完成裡有一筆標 `(another conversation)` 的（含讀不到清單時），緊接著加一行 `RECENT_ELSEWHERE_NOTE`：那些只當背景，使用者問起才提。照模型看到的標記判斷：別段對話做完、但標成目前這張的（換家搬過來，或兩段對話都用不屬於任何對話的那張）不算（DEV-B 第 1 輪）。沒有那種時不加，區塊和之前一樣。
- 家對話不加：家裡要看得到全部（ADR-0319 家-2）。心跳不加：沒有人在場，這一輪的工作（例如整理進度回報）可能正需要那些（DEV-B 第 1 輪）。SNS 觸發的回合本來就不放最近完成。
- 最長的情況變成兩筆最長的標記加一筆別段對話的、多這一行，量到 1,662，`test_full_block_stays_small` 上限改 1,700。

### 27. 第三次試用後：別張清單做完的步驟不帶編號

§26 上線後，維護者核准用測試帳號代試（總覽板第 153 項，12/04 07:12～07:15，ToukaTester、claude-sonnet-5-5、Auto，3 則訊息）。第 1、3 則通過。第 2 則是第二段對話建清單的那一輪：這段還沒有清單，最近完成寫著 `task t1 done … (another conversation)`，下一行是 §26 的背景提醒。靈魂建了自己的 t1、t2 後，仍主動跟使用者說「系統備註裡有一筆『t1 完成』，那是另一段對話的，不是這張清單的 t1」。內容沒錯，但使用者沒問，還用了 t1、系統備註這類內部字。推測是同名的 t1 讓靈魂想先解釋。維護者 12/04 07:27 對第 155 項回「甲，修」。

- `task_done` 標 `(another conversation)` 或 `(this conversation, another task list)` 時，寫成 `OTHER_LIST_TASK_DONE`（`a task done <時間> (<標記>)`），不放任務編號。照標記判斷，和 §26 一樣看模型看到的標記：
  - 照舊帶編號的：`(current task list)`；讀不到清單時標 `(this conversation)` 的（可能就是目前這張）；沒有對話的請求（不標）。
  - `mission … completed/finalized` 照舊：清單編號是系統產生的 uuid 前 8 字，不會和 t1 撞名。
- 家對話與心跳也一樣，不另外例外：
  - 別張清單的編號拿來沒用：`mission_tools` 每個動作都只改這段對話的清單。
  - 家裡沒有 §26 的背景提醒，撞名更容易被提起。
  - 任務編號是模型取的，`safe_ref` 會放行最多 32 字的英數符號；不跨對話帶過去，也少一條通道。
  - 家裡照舊看得到每一筆完成（ADR-0319 家-2 仍成立），只是別張的不帶編號。§26「心跳可能正需要那些」說的是看得到那幾筆，也仍成立；這裡只拿掉編號。
- §24「沒選只列這段對話的」那一條以記憶評估的 `continuity_recent_done` 為理由，說明不只列這段對話的完成。這個理由仍成立：別段對話的完成照樣列出、照樣有時間。只是那個情境原本要模型說出另一段對話的任務編號，現在看不到，所以改問「最近做完的一個任務步驟，大概是幾小時或幾天前做完的」，判定 16～24 小時（預放 20 小時前；人類訊息 5 天、自主執行 2 天，分得開）。ADR-0280 已加修訂註記：改前、改後的實測結果不能直接比較。（§28 改了：一般對話不再列別段對話的完成，預放的完成改記在情境自己的對話，見 §28。）
- 沒選的做法：
  - 寫上清單名稱（第 155 項原文的說法）：清單名稱是模型或使用者寫的文字，`_completed_item` 刻意不放任何描述文字，抄進另一段對話的系統備註等於讓一段對話的內容滲進另一段。
  - 加清單前綴（`1a2b3c4d/t1`）：還是看得到 t1。
  - 只在撞名時拿掉：出事的正是建清單那一輪，那時還沒有清單，判斷不了。
  - 家與心跳保留編號（計畫第 1 版，DEV-A 退回）：理由見上。
- 最長的情況變短（別張的那幾筆少了編號），量到 1,659，`test_full_block_stays_small` 上限不動。

### 28. 第四次試用後：一般對話只列這段對話的完成（取代 §26 的背景提醒）

§27 上線後，維護者核准再代試同樣 3 則（總覽板第 158 項，12/04 15:24～15:26，同樣的帳號、靈魂與模型）。第 1、3 則通過。第 2 則：編號不見了，但靈魂建清單那一輪仍主動說「系統備註裡有一筆『15:24 完成一項任務』的紀錄，那是另一段對話的，跟這份清單無關」。§26 的背景提醒與 §27 拿掉編號都沒擋住：只要那一筆在，建清單那一輪靈魂就想先解釋。維護者 12/04 15:37 對第 159 項回「甲，修」。

- 範圍：一般對話的「最近完成」只列這段對話記下的完成（`task_done`／`mission_completed`／`mission_finalized`，事件的 `session_id` 等於這段對話）。標籤改成 `Recently completed (this conversation, …)`（`RECENT_LABEL_HERE`）；其餘照舊 `any conversation`（`RECENT_LABEL`）。
  - 一般對話：有對話編號、不是家、不是心跳、不是 SNS。讀不到家（出錯或兩個家，`_at_home` 回 None）也算，和 §26 的判斷一樣。人類在心跳頻道裡說話的回合也算（heartbeat 是 False、頻道不是家），只看得到該頻道記下的完成。
  - 照舊列每段對話的：家（ADR-0319 家-2）、心跳（家模式與獨立頻道都看 `heartbeat_run`；沒有人在場，這一輪的工作可能正需要那些）、沒有對話編號的請求（含空字串，和寫入時一樣）。
  - 照舊不放最近完成：SNS、無痕。本來就不受影響：子代理（不注入 `<continuity>`）、自訂模型（不是靈魂）、群聊（只有精簡版）。
  - `build_continuity_block` 只算一次 `here_only`，傳給讀取、標籤與紀錄起點三處。
- 讀取：`continuity_events_db` 加固定字面的 `_RECENT_HERE`（多一個 `session_id = ?`，佔位數固定，禁令 24），`read_snapshot` 加 `recent_here_only`，有對話編號時才用它。在資料庫先濾再取最多 3 筆：別段對話較新的完成很多時，這段對話較舊的不會被擠掉。
- 拿掉 §26 的背景提醒那一行（`RECENT_ELSEWHERE_NOTE`、`_recent_background_line`）：一般對話已經看不到別段對話的，家和心跳本來就不加，這行到不了（禁令 46）。§26 的工具說明提醒（`PLAIN_PROGRESS_WORDS`）照舊。
- 可信紀錄起點那一行：一般對話的最近完成是空的，不再算成「沒有紀錄」（新對話空著很正常，不然每段新對話都多一行）。人類訊息、自主執行沒紀錄時照舊加；家、心跳、沒有對話編號、SNS 的判斷不變。
- §27 照舊：家和心跳裡別張清單的步驟仍不帶編號；一般對話裡「這段對話的另一張」也仍不帶。
- §24「沒選只列這段對話的」三個理由各怎麼處理：
  - 獨立模式的排程叫醒在自己的頻道做完的事，回到家看不到：家照舊列每段對話的，仍看得到。
  - 記憶評估的 `continuity_recent_done` 會答不出來：兩個時間軸情境預放的完成改記在情境自己的對話（另一張清單），人類訊息與自主執行照舊記在較早的另一段對話；`continuity_last_visit` 那筆從 1 小時前改成 5 天前（比人類訊息早），不然這段對話 1 小時前的完成像「你 1 小時前來過」，會把「上次來訪」的答案拉走（DEV-B）；`continuity_recent_done` 另外多一筆另一段對話、2 小時前的完成當干擾項，過濾正常時模型看不到，看得到就會答 2 小時、判定 16～24 小時失敗。ADR-0280 已加修訂註記。
  - 可信紀錄起點那行每輪都會多出來：見上，一般對話不把空的最近完成算進去。
- 沒選的做法：
  - 再改說法或加強提醒：§26、§27 兩次都沒擋住。
  - 在 Python 裡濾：要放大查詢上限，「先濾再取」反而容易錯。
  - 一般對話整行拿掉：會丟掉「同一段對話換過清單」的資訊，評估也要改走家。
- 最長的一般情況改成三筆都在這段對話的另一張清單（沒有背景提醒那一行），量到 1,594（原本 1,659），`test_full_block_stays_small` 上限 1,700 不動：家另外有沒回報的對話、群聊與 SNS 那幾行，留著餘裕。

## 外部派工：程式不動、行為會變

ToukaDispatch 用的是同一套看板規則：測試紀錄截斷、產出檔案上限照樣套用；PR 2 之後還有每張 50 步、步驟描述 500 字、步驟編號 64 字（可印字元、不含空白）、驗證指令 2,000 字、產出檔案路徑 512 字、開發規範與相依步驟的上限、做完的步驟不能再帶內容、再標一次完成沒寫入就不送回呼。外部派工的看板（DispatchAgent）照舊每次整張覆蓋、不套換新規則。外部派工目前沒接通，影響小；已寫進外部派工的交班檔（PR 2）。

## 沒選的做法

- 每段對話一個檔：清孤兒、改名、重置、備份都要掃整個資料夾；同一把鎖也鎖不住同一個代理人的所有檔。
- 沿用 SoulLayer 的 `session_bound`：排程叫醒不經 SoulLayer，自訂模型的對話也不設；而且它只決定要不要注入前情，不該兼管寫入。
- 查詢出錯當成對話不存在：`async_db` 明定不明狀態不得降級成不存在；清孤兒會因此刪掉真的清單。
- 查詢出錯落到 `""`（一頁計畫附錄 G 原本的做法）：寫入改到不屬於任何對話的那張、工具還回成功。DEV-B 改成寫入一律拒絕、只讀當成沒有清單（§3）。
- 讀不懂當成空的再寫：一寫就蓋掉所有對話的清單。

## 已知限制

- 排程叫醒（預設獨立模式）用排程頻道自己那張，看不到網頁對話裡的清單；要接著做某段對話的事，把那段設成家、排程改用家模式（維護者第 2 題甲）。排程叫醒改到的清單不即時推到畫面（§16），要等畫面重讀讀取入口。
- 升級時沒做完的舊看板放家對話；做完的、或靈魂沒有家的，留在不屬於任何對話的那張（匯出看得到）。舊看板當初是在哪段對話建的不回頭查。
- 同一個代理人的清單都在同一個檔，對話多了檔會變大；用 200 張、2 MiB、刪對話一起刪、重開清孤兒控制。
- 退回舊版看不到清單：舊版讀不懂第 2 版、會當成沒有看板；在舊版裡建清單會把整個檔蓋掉。退回前先備份 `data/missions`。
- 停靠列只在網頁顯示：VS Code 擴充的串流白名單沒有 `task_list`，會略過（§16）；擴充自己的「任務計畫」訊息（`plan_created`）只在它自己的 webview。
- 做完的清單只在「眼前做完」的那一輪顯示；重新整理、換分頁回來或從別的裝置打開時，停靠列不顯示做完的清單（右欄照樣看得到）。
- 排程叫醒改到的清單不即時推到畫面；網頁要等換對話、這段對話的 `revision` 變了、串流結束或右欄打開才重讀。
- 同一秒內兩次寫入的事件以後到的為準（`updated_at` 相同時照收）；網路上先後顛倒的話，畫面可能停在前一版，直到下一個事件或重讀。
- 清單檔到了 2 MiB（或 200 張）而且全是 30 天內更新過的沒做完清單時，不只建不了新清單，連既有那張的更新也會被拒（訊息請靈魂告訴使用者）。PR 2 之前任何沒做完的清單都占著額度；PR 2 起放不下時會清掉超過 30 天沒更新的（§14），只剩很多段對話同時在進行、而且清單都很大的情況。
- 為了騰出空間清掉的沒做完清單回不來（§14）；工具結果與 log 都寫明張數，但不列是哪幾段對話。同一次工具呼叫裡先寫成功、清掉了清單，後面又出錯時（例如外部派工的回呼憑證存不進去），工具結果是那個錯誤，清掉幾張只在 log 看得到。
- 步驟編號只擋不可印字元與空白：全形字長得像半形字（例如全形的 ｔ１）這類 Unicode 相似字照收，畫面上可能和另一步看起來一樣。
- 舊清單裡不合規則的編號照樣能操作，新步驟才檢查（継初 12/02 確認）：編號規則只套用在新步驟（建立、加步驟）；參照既有步驟的欄位（更新、互審、改寫、拿掉、`after_task_id`、相依步驟）不套用，因為 PR 2 之前建的清單可能有不合規則的編號（例如含空白），套用了那幾步就再也改不了狀態、清單會卡著做不完。參照的編號要對上既有步驟才有作用，偽造不了新的一行。
- 每輪注入的 `<mission_awareness>` 還沒提示加、改、拿掉的用法（工具說明有寫；留到之後）。
- 放棄一個開始過的步驟只能標 FAILED，清單之後總體是 FAILED、不能驗收；只卡住過（TODO → BLOCKED → TODO）或 TODO 時帶過內容的步驟也算開始過（§9，継初 12/02 維持不放寬）。
- 照收尾路換新之後，舊清單步驟的測試紀錄與產出路徑不留，只剩活動紀錄裡的狀態事件；產出檔本身還在（§9）。
- 拿掉過的步驟編號最多記 500 個；更舊的編號可以再給新步驟用（那時它的拿掉紀錄也早已不在完整版裡）。
- 規則只檢查這次傳進來的值：既有超過上限的內容（例如舊清單超過 50 步、描述超過 500 字）照舊讀得到，也照舊能更新狀態。
- 清孤兒的保險在孤兒超過一半時整批不清：一個代理人只有一兩張清單、其中一張的對話已經刪了（例如刪對話時剛好在跑的那一輪又寫回來），那張孤兒會一直留著，直到這個代理人的清單多到孤兒不到一半。它占額度、匯出看得到，不會出現在任何對話裡。
- 綁家的記號一直寫不上（名單一直列不完整、查家一直出錯）時，每次重開都再綁一次；這段期間之後建的 `""` 清單（沒做完、有家）也會被搬到家對話。（PR 2 沒做：只重試失敗的那幾個靈魂。）
- 幾乎同時換家兩次（舊家 → B → C）時，清單可能卡在 B：設家與搬清單不在同一把鎖裡，B → C 那次搬的時候清單還沒從舊家搬到 B。
- 每次啟動清孤兒要讀名單裡每個代理人的檔、每張有對話的清單查一次資料庫，在啟動流程裡依序做；代理人與清單多時會拖慢啟動。（PR 2 沒做：改成一條資料庫連線查完全部或放到背景跑，行數留給審查留下的必做項。）
- 共同擁有同一個靈魂的兩位人類，在網頁上讀得到、也寫得到對方和這個靈魂的對話的清單：和 `get_session` 的 `can_access_session`（ADR-0107 的聯集）一致，PR 3 沒有收緊（§18）。IDE 與直接打 API 的路徑比較嚴：要是對話擁有者本人。
- 精簡版事件沒有審查狀態、測試紀錄與產出；互審與「同一個狀態再標一次」不送事件，畫面要看到審查結果得重讀讀取入口（PR 4 在打開完整版時重讀）。
- `finalize` 不帶結論時的驗收清單（`_render_checklist`）照原文印目標、描述、驗證指令與產出路徑，沒有套 `board_text`：和 PR 3 之前的 `get_board` 同一類，留到後續。
- 除錯端點 `POST /debug/execute` 能以靈魂身分寫任意對話的清單：這是既有的 Owner／admin 除錯能力，和「這次只有靈魂能改清單」有落差。
- 伺服器時鐘往回調時，做完的事件比畫面上的精簡版舊、被當成舊事件丟掉，那一輪停靠列不顯示「在你眼前做完」；串流結束那次重讀會把清單修回來，右欄看得到做完的清單（PR 4 DEV-B 第 2 輪；保留做完記號的修法沒做）。
- 讀不到時記錯的 `logSSOTError` 本身若丟例外，那一格停在讀取中、期間要求的再讀被丟掉，直到下一次要讀（理論情況：logger 本身不丟）。
- 讀取的佇列以對話編號為準、不分帳號：舊帳號的讀取掛住時，換帳號後同一個對話編號的讀取要等它逾時（`TASK_LIST_READ_TIMEOUT_MS`，20 秒）才送；舊帳號那次的結果照樣不寫（要讓佇列認帳號超過 3 行，沒做）。
- 讀取的逾時含讀回應內容；`fetchTouka` 送出前若要先續期憑證，續期本身沒有逾時（所有請求共用的路徑），掛住時讀取也跟著等。
- 「最近完成」的標記只是提示（§24）：模型仍可能把別張清單做完的事當成這張的。§27 起別張的步驟不帶編號，至少不會因為同叫 t1 而混淆。
- §27 起，問「別段對話做完哪一步」時，靈魂只知道時間，以及是「另一段對話」或「這段對話的另一張」，不知道編號、也不知道是哪一段。§28 起這只在家與心跳成立：一般對話完全看不到別段對話的完成，問「你在別的對話做完了什麼」答不出來，要到家對話問（維護者選甲時已說明）。
- §27 照標記判斷：讀不到清單時，換家搬來的清單或共用的那張在另一段對話做完的步驟，標成另一段對話，也不帶編號（其實是目前這張；讀得到清單時標目前這張、照舊帶）。
- 換清單的那一輪：一輪開始時目前這張還是做完的舊清單（`_mission_line` 回傳它），所以舊清單的 t1 在那一輪仍標 `(current task list)`、帶編號；下一輪才改成別張。
- 記事件用的是這一輪原本的對話編號，清單用的是核對過的 `board_conversation`：核對不過（例如 IDE 的請求者不是對話擁有者）時，改的是不屬於任何對話的那張，事件記在這段對話；同一個請求者之後再讀，讀到的也是那張，標 `current task list`；換成核對得過的人在這段對話讀時，標成 `this conversation, another task list`（少見，不會串到別人）。
- 最多 3 筆、新到舊：家與心跳裡，別段對話最近做完很多事時，這段對話做完的步驟可能被擠出去；這段對話目前清單的狀態仍在 `<mission_awareness>`。一般對話 §28 起先濾再取，不會被擠掉。
- §28 起一般對話只列事件記在這段對話的完成：
  - 對話核對不過時清單落到不屬於任何對話的那張，別段對話在那張做完的步驟（以前標目前這張）看不到完成時間。清單還沒做完時清單區塊仍列出每一步的狀態；整張在別段對話做完時清單區塊與看板那行都不出現，`mission_completed`／`finalized` 也一併濾掉，完全看不到。
  - 幾乎同時換家兩次、清單卡在已經不是家的那段時（見上），舊家做完的步驟在那裡看不到。
  - 讀不到家（出錯或兩個家）時，真正的家也照一般對話過濾。
  - 對話早於可信紀錄起點時（靈魂重置後繼續用舊對話、升級前就有的對話），最近完成寫 `none recorded`，卻不再提示「之前沒記不代表沒發生」。
- 一般說法的提醒（§25）在清單區塊裡只在清單還沒全部做完時出現；§26 起工具說明每輪都有同一句，但做完之後的那幾輪，模型從 `<continuity>` 和 `get_board` 讀到的仍是 t1、DONE 這類字，只靠工具說明那一句。
- §26 的背景提醒（12/03～12/04）也只是提示，兩次代試都沒擋住，§28 拿掉、改成一般對話不列別段對話的。家對話照設計仍列每段對話的完成，靈魂在家仍可能主動提起別段對話的完成（試用時的第二個問題在家不處理；家從來沒有 §26 那一行，不算退步）。

## 驗證（PR 1）

- 新測試：`tests/unit/test_mission_conversation_boards.py`（兩段對話互不影響、第 1 版讀寫、壞檔與壞的那一張不被覆蓋、固定訊息、上限與截斷、200 張與 2 MiB、對話編號格式、刪除與搬移單張、改名逐張改、`has_board`、舊看板搬家放 `""`、外部派工一律 `""`、鎖照樣串行）、`tests/unit/test_mission_conversation_wiring.py`（`board_conversation` 的每個條件、查詢出錯、排程三種、自訂模型、換靈魂後第一輪與每個條件、快取；工具每個動作、每輪注入、現在時間區塊、互審都用這段對話；無痕不列工具；匯出與舊入口；刪對話與設家；啟動綁家與清孤兒的保險）。
- 改寫：`test_mission_board_out_of_agent_reach_security.py`、`test_mission_board_lifecycle.py`、`test_samename_takeover_security.py`（讀第 2 版的那一張）、`test_mission_persistence_failures.py`（讀不懂、讀不到改丟固定訊息的例外）、`test_mission_concurrency.py`、`test_tool_schema_hygiene.py`、`test_mission_board_boundary_security.py`（替身多收對話參數）、`test_ext_review_fixes.py`（無痕不列任務工具）、`test_prompt_block_delimiters.py` 與 `tests/smoke/smoke_mission_awareness.py`（只走 ToolLayer、只注入一次）。
- DEV-B 第 1 輪修正的測試：查詢出錯時工具每個動作都回錯誤、兩張都原樣，等子代理結果不查，只讀路徑不中斷（`test_mission_conversation_wiring.py`）；現在時間區塊只在讀清單時查；互審用真的 `MissionManager` 在 `c1` 寫結論、`record_review` 帶對話（`test_mission_conversation_boards.py`）；清孤兒換了資料庫、用了舊備份、兩個保險的邊界；清單滿了的訊息；`test_memory_sources.py` 的 `ui_persistent_turn`。
- 守衛：`scripts/native_tool_contract_baseline.json` 的 `consumers` 補上新函式與改了參數的方法、新檔 `offered_schemas.py`；`initialize_mission` 的 `conversation` 是系統給的參數，列進它的 `trusted`。棘輪：PR 1 本體改到的函式複雜度都沒變；DEV-B 第 1 輪加了查不到對話的拒絕，把 `mission_tools` 裡 `get_board` 的排版拆成模組層的 `_render_board`，44 降到 43、基準重拍。

## 驗證（PR 2）

- 新測試：
  - `tests/unit/test_mission_task_edits.py`（`MissionManager` 與純函式）：加步驟的位置、帶驗證指令就上鎖、撞編號與拿掉過的編號、相依與步數上限；做完或沒有清單時三個動作都拒絕；改、拿掉只限 TODO、考卷不能改不能拿；拿掉的紀錄、互審暫存一起刪、被依賴不能拿、最後一步不能拿、紀錄留最新 50 筆；換新規則（`can_replace` 每個條件、做到一半不能換、DispatchAgent 一律覆蓋）；`recompute_status`（0 步、審過才算 DONE、失敗重設回 TODO）；做完的步驟（再標完成沒事、帶內容拒絕、互審拒絕）；狀態圖照舊、相依沒做完不能開始；`check_dependency_graph`；每個上限都是具名常數、超過就拒絕或截斷、既有超過的內容照舊讀得到；`TaskListRuleError` 是 `ValueError`、記 INFO；寫入只序列化一次。
  - `tests/unit/test_mission_tools_actions.py`（工具與接線）：每個公開動作都有自己的函式與字面比對、分派後無條件收尾（未知動作也是）；寫入類帶清單、只讀類不帶；三個新動作經工具可用、缺參數不寫、做到一半經工具也換不掉；讀不懂回結構化錯誤、不叫重試；查不到對話與沒有身分照舊拒絕；加步驟每步一次 TaskCreated、再標完成不發；做完的步驟帶產出被拒、互審在跑驗證指令與審查模型之前就擋；每輪注入讀不到時那一行、讀得到時沒有；同一回合先查不到、後查得到，`initialize` 換不掉做到一半的清單；公開合約、工具說明與 harness 那一句、權限設定、Memory 版工具與規則分流都拆乾淨。
  - `tests/unit/test_mission_book_room.py`（§14）：30 天、緊湊格式、舊的縮排檔讀得懂且下次寫成緊湊、加總就是檔案大小、只序列化一次、清的順序、`""`／這次寫的／30 天內的不清、放得下不清、清了記數與 WARNING、滿了不記數、工具結果那一句、只清做完的不加、結構化結果加 `note` 照樣解析。
  - `tests/unit/test_dispatch_board_integrity.py` 加一條：看板檔讀不懂時 `dispatch_update_task` 回固定錯誤文字。
- 改寫：`test_mission_persistence_failures.py`、`test_status_transition.py`、`test_dependency_security.py`（每條用自己的 data 根，不然前一條留下做到一半的清單會被換新規則擋住；第一個另外把 patch 位置改到 Proxy 的 `mission_tools`）、`test_mission_board_status.py`、`test_mission_conversation_boards.py`（兩條上限測試的時間改成現在，不然會被當成 30 天沒更新清掉）、`test_native_tool_parameter_flow.py`（互審的步驟改成進行中）、`test_tool_schema_hygiene.py`、`test_guard_native_tool_contracts.py`、`tests/lint/test_doc_routing_guard.py`、離線評估 `tests/tool_eval/`（新案例 `mission-add-step`）。
- 改壞驗證：每條新防線改壞一次，兩批共 59 條，先跑沒改壞的基準，改壞後都有對應的測試變紅（59／59）；改回後產品檔雜湊相同。「0 步的清單重算」只有 `test_recompute_status` 抓得到（工具路徑不會產生要重算的 0 步清單）；「不看天數就清沒做完的清單」由清順序以外的 4 條測試抓到。
- 守衛與棘輪：Guard #45 基準重拍（新函式、三個新合約、Memory 拆掉的登記）；複雜度 `mission_tools` 43 → 12、`MissionManager.update_task` 21 → 5、`dispatch_update_task` 19 → 17、`ToolLayer.process` 51 → 49，基準重拍；NOQA 登記表拿掉 7 處 `RAISE_STRING_BAN`。
- 全套（Windows、Node 24.22.3）：`pytest tests/` 25,514 passed、6 failed（`test_local_compose_bindings.py`，Windows 已知）；`guard_all.py` 43／44，只有 Guard #23（外部 npm 公告 cross-spawn、engine.io）。
- 審查修正（第 2 輪）：新測試加在 `test_mission_task_edits.py`（鎖裡說有沒有寫、並行兩次標完成只寫一次、`started_at`、開始過的步驟改回 TODO 也不能改寫拿掉換新、舊資料照狀態看、標 FAILED 的收尾路、編號規則、兩個欄位上限、驗收與互審的拒絕是 `TaskListRuleError`）、`test_mission_tools_actions.py`（並行兩次標完成只發一次 TaskCompleted：barrier 包 `get_current_mission`；規則擋下與新動作缺參數是結構化 `validation_error`；合約的編號與兩個欄位）、`test_mission_book_room.py`（驗不過的那張不清；共用沙盒不留清單，兩條做一樣的事，pytest-randomly 打亂順序也抓得到）、`test_dispatch_callback_trigger.py`（沒寫入不送回呼）。改壞 22 條都有對應的測試變紅；conftest 那條第一次批次跑是綠的，因為 pytest-randomly 把「看下一條有沒有清單」排在「寫清單」前面，改成兩條成對、順序無關之後才每次都紅。Guard #45 消費者基準重拍（新純函式與 `_missing`）；`dispatch_update_task` 複雜度 17 → 14，離開棘輪基準；NOQA 登記表 `RAISE_STRING_BAN` 23 → 17。
- 審查修正（第 3 批）：`test_the_same_status_without_content_changes_nothing`（DONE、FAILED、DOING、TODO 再標一次都不寫）、`test_failing_twice_sends_one_callback_with_the_first_reason`（真的 `MissionManager`，連標兩次失敗只送一次回呼、摘要是第一次的原因）、`test_content_on_a_todo_step_counts_as_started`、`test_a_step_started_before_is_told_it_can_still_be_done`；工具層並行測試的會合點改到 `board_conversation`、斷言兩個呼叫都到。改壞 4 條都紅（含把鎖外先讀放回去）。
- 審查修正（第 4 批）：`test_empty_values_are_no_content`（空的測試紀錄、產出清單、產出路徑：不算開始過、DOING → DONE 保留原本的證據、做完再標只帶空值是沒事、失敗再標失敗不蓋掉原因）、`test_an_empty_blocker_detail_is_still_refused`、`test_the_give_up_hint_works_as_written`（照拒絕訊息教的路標 FAILED 會成功）、`test_failing_again_with_an_empty_log_writes_and_sends_nothing`（外部派工：檔案不變、不送回呼）。改壞第 1 項（過濾改回只排除 `None`）會紅。

## 驗證（PR 3）

- 新測試：
  - `tests/unit/test_task_list_view.py`：兩種畫面資料的欄位白名單、`metadata`／`evidence_digest`／`reviewer_id`／`critic_verdict` 不出現、`artifact_ref` 與 `artifact_refs` 分開、完整版的審查與拿掉的步驟、舊內容超過上限截短（含形狀不對的拿掉紀錄；測試紀錄留開頭與結尾）、畫面上限和存檔上限相同、畫面合約只匯入 pydantic；事件就是精簡版、型別常數一個來源、登記在 `TRANSPORT_MODELS`、合併 openapi 時同名不同形會擋、名字不和其他傳輸模型撞、`openapi.json` 與 `api.ts` 有這些型別；五個寫入動作各送一次、帶驗收結論的 `finalize` 送一次、只讀與沒寫入的不送、互審不送、非網頁串流／子代理／排程叫醒／外部派工／沒有 ctx 都不送、`PipelineContext` 也送、沒有對話不送、DispatchAgent 那張不送、送失敗工具結果照舊、沒有事件通道不送；`get_board` 每步一行、區塊標籤中和；網頁請求者四種（擁有者、admin、共同擁有靈魂、陌生人）、人類 principal 三種、對話沒有擁有者。
  - `tests/unit/test_task_list_endpoint_security.py`：擁有者讀到這段的完整版（不是另一段的、沒有憑證）、陌生人與只擁有別的靈魂的人 403、admin 讀得到、代理只讀自己的對話、對話不存在與沒有清單回 `null`、`ToukaSoul<名字>` 正規化、群聊與外部派工的對話回 `null`（綁定的擁有者底下真的有那段的清單）、沒人認得的標籤回 `null` 而且不建鎖、DebugAgent 不在註冊表照樣讀、超過 128 字的編號回 `null`、入口不收標頭、帶別的靈魂的標頭照樣讀綁定的那張、沒登入被擋、清單檔讀不懂回 `null` 而且不覆蓋、路上有連結回 `null`、資料庫讀不到回固定錯誤、鎖逾時與建鎖失敗回固定 500 不帶細節、路由有回應模型。
  - `tests/unit/test_mission_board_links_security.py` 加一條：`data/missions` 換成連結時，讀取入口回 200、`board` 是 `null`、另一端的內容沒出現在回應、另一端沒變（PR 4 拿掉舊入口時，舊入口那條一起刪）。
- 守衛：`scripts/native_tool_contract_baseline.json` 的 `consumers` 加 `_shows_on_screen`、`_push_task_list`，`_prepare_call` 的 `reads` 補 `["kwargs", "_emit_event"]`。`mission_tools` 本體沒改，複雜度不變。

## 驗證（PR 4）

- 新測試（ToukaChat Vitest）：`src/lib/chat/__tests__/taskListStore.test.ts`（每段對話各一格、較新的贏、同時間照收、完整版變成精簡版、讀取期間收到較新的事件時讀回的不蓋精簡版、讀取期間有事件時 `null` 不清、做完記號的規則、展開狀態留著、讀取中與讀不到、清空、串流白名單收得到 `task_list`）、`SessionListProvider.scope.test.tsx` 加一條（換帳號時清單清空）、`src/hooks/__tests__/useTaskList.test.tsx`（路徑編碼、帶 `requestScope`、`null`、500 與斷線留舊的並記錄、換身分丟掉結果；換對話、串流結束、`revision` 變了才讀）、`src/lib/providers/__tests__/StreamRegistryProvider.taskList.test.tsx`（取代 `missionRefresh`：事件寫 store、對話樹不變、對話不符丟掉、做完記下你的訊息、`mission_tools` 結果照舊進樹、不通知舊看板、不打開右欄）、`src/components/chat/__tests__/TaskListDock.test.tsx`（一行摘要與 `aria-live`、預設展開、收合重新掛上仍收合、狀態字與原因、清單有高度上限、在裡面捲動、做完的只在下一則訊息前、重新整理後不顯示、別段對話不出現、看完整版、純文字、視窗訊息變不出清單〔取代 `PlanTracker` 的 postMessage 來源檢查〕、按鈕可用鍵盤）、`src/components/task-list/__tests__/TaskListPanel.test.tsx`（打開時讀一次、完整欄位、測試紀錄預設收起、產出路徑不是連結、已拿掉的步驟、0 步沒有 NaN、沒有清單、讀取中、讀不到重試、較新的事件再讀）、`src/components/__tests__/RightSidebar.test.tsx`（分頁名走翻譯、兩種語言、打開是新面板）；`ChatArea.test.tsx` 加停靠列的位置與參數、讀取時機的參數。
- 後端：`test_task_list_endpoint_security.py` 加舊入口兩條路徑都沒有路由、回 404。舊入口的測試改指新入口：`test_artifact_security.py`（督導標頭碰不到外部派工的看板）、`test_identity_sovereignty.py`（E27：用綁定代理人的一般身分讀）、`test_grandfather_batch3_auth.py`、`tests/integration/test_router_smoke.py`、`tests/smoke/smoke_router.py`；刪掉的舊入口測試（`test_artifact_security.py` 6 條、`test_mission_board_links_security.py`、`test_mission_conversation_wiring.py` 各 1 條）在新入口都有對應測試（對照表在交件紀錄）。改壞清單 `tests/zone_mutations.json` 的 `z6_mission_board_read_follows` 原本點名舊入口那條，改指 `test_the_task_list_endpoint_treats_a_linked_board_as_none`；那條的假看板補上第 2 版、有這段對話的那張（只有不屬於任何對話的那張時，讀看板跟隨連結也照樣回 `null`，擋不到），用 `tests/zone_mutations.py --only` 跑過、變紅。
- DEV-B 第 1 輪修正的測試：`taskListStore.test.ts`（時鐘倒退時送出後沒有新事件就以讀回的為準、讀取期間收到時間相同的事件留事件那版與做完記號、做完記號只跟同一張、`needsFullRead`、傳輸層不匯入 store）；`useTaskList.test.tsx`（解析回應期間與出錯時換了帳號都不寫、不記錯，同時只跑一個讀取〔50 則事件併成 2 次〕、照順序寫不倒退、讀到 `null` 時再讀一次）；`TaskListPanel.test.tsx`（改用 props、收起時不讀、打開時只讀一次、不認得的審查狀態照原文不經過翻譯）；`TaskListDock.test.tsx`（8 步以內也有高度上限、0 步不畫清單、不認得的步驟狀態用後備圖示）；`ChatArea.test.tsx`（Footer 是固定的元件）。改壞 16 條都有對應的測試變紅。
- DEV-B 第 2 輪修正的測試：`useTaskList.test.tsx`（讀取掛住：逾時後標讀不到、佇列解開、之後的讀取真的送出，`AbortSignal.timeout` 在測試裡換成可控制的 signal；沒登入不標讀取中）；`TaskListPanel.test.tsx`（有舊的完整版時讀不到，照樣畫舊的、標頭下面提示並可重試；「審查：」後面沒有字面空白，間距用 `ml-1`）。改壞驗證見交件紀錄。
- 實際驗證 `ToukaChat/e2e-real/task-list.spec.ts`（真前端、真後端、假模型）。

## 驗證（試用後修正）

- `tests/unit/test_continuity_block.py::test_recent_completions_say_which_conversation`：兩段對話與沒有對話各有完成事件，從這段、另一段、新的對話讀，各筆標得對；沒有對話的請求不標；標籤寫 any conversation。
- `tests/unit/test_continuity_block.py::test_recent_completions_mark_the_current_list`：目前這張、同一段對話的另一張、換家前在舊家做完的（同一張）、整張做完的 mission 事件，各自標得對。
- `test_recent_completions_only_say_the_conversation_when_the_board_is_unread`：讀看板失敗時只標對話。`test_mission_board_boundary_security.py` 的假清單補上 `mission_id`。讀清單編號也移進 try（替身沒有這個欄位時，第 3 輪讓兩條安全測試變紅）：讀清單編號出錯只當成讀不到，由 `test_mission_line_treats_a_bad_board_as_unread` 守著；後面讀狀態與步驟的欄位仍在 try 外，正式的 `MissionState` 經 Pydantic 驗證、欄位都是必填。
- `test_full_block_stays_small`：三筆都是最長的標記 `this conversation, another task list`（任務編號是一般長度），量到 1,596，上限改 1,650。
- `tests/unit/test_continuity_events_db.py`：快照讀到所有對話的完成並帶「是不是這段對話」；對話編號是空字串時不標。
- `tests/unit/test_mission_awareness_pipeline_order.py::test_render_mission_block_asks_for_plain_words_with_the_user`：提醒只出現一次、在步驟之前。
- 記憶評估的離線測試（`continuity_recent_done` 的前提）與 ADR-0267 原本的測試不用改，照過；`_mission_line` 改回傳（文字, 清單編號），三個測試檔的呼叫跟著改。
- 改壞驗證與全套 pytest 結果見交件紀錄。

## 驗證（第二次試用後，§26）

§28 拿掉背景提醒後，下面提到的 `test_other_conversations_completions_are_only_background` 改寫成 `test_ordinary_conversations_leave_out_other_conversations_completions`、`test_a_shared_list_done_elsewhere_is_the_current_list_not_background` 改寫成 `test_a_shared_list_done_elsewhere_is_only_seen_at_home`，實際驗證的情境也改了，見「驗證（第四次試用後，§28）」。

- `test_mission_tools_actions.py::test_the_tool_and_the_harness_explain_the_new_actions`：工具說明有 `PLAIN_PROGRESS_WORDS`；`test_mission_awareness_pipeline_order.py`：清單區塊的提醒也是同一句。
- `test_continuity_block.py::test_other_conversations_completions_are_only_background`：只有這段對話做完的不加；多一筆別段對話的就在最近完成下一行加一次；沒有對話的請求、心跳、SNS 觸發的回合、家對話不加。讀不到清單時也加（`test_recent_completions_only_say_the_conversation_when_the_board_is_unread`）；舊家做完、標成目前這張的不加（`test_recent_completions_mark_the_current_list`）；兩段對話共用不屬於任何對話的那張、在另一段做完的也不加（`test_a_shared_list_done_elsewhere_is_the_current_list_not_background`，DEV-B 第 2 輪）。
- `test_full_block_stays_small`：兩筆 `this conversation, another task list` 加一筆別段對話的，量到 1,662，上限 1,700。
- 實際驗證 `task-list.spec.ts` 的「第二段對話問進度」：甲做完 R1、乙建清單後在乙問進度，送給假模型的文字裡 R1 標 `(another conversation)`、有只當背景那一行與一般說法的提醒、沒有 `(current task list)`；回甲再問，R1 標 `(current task list)`、沒有只當背景那一行。建清單那一輪（還沒有工具結果、不是審查員的那次呼叫）帶的工具說明有一般說法那句（假模型多記一欄 `toolText`）。CI 每個 PR 都跑、不花額度。

## 驗證（第三次試用後，§27）

- `test_continuity_block.py::test_other_lists_steps_carry_no_task_id`：這段還沒有清單（建清單那一輪）時，別段對話與這段對話另一張的 t1 都寫成 `a task done`，區塊裡沒有 `task t1`；心跳、家對話也一樣；沒有對話的請求照舊帶編號；mission 那筆照舊。
- `test_two_lists_that_both_finished_t1_show_one_task_id`：兩張清單的 t1 都做完，區塊裡 `task t1` 只出現一次，標 `(current task list)`（維護者要的撞名情況）。
- 既有測試跟著改：標對話、標目前這張、讀不到清單（`(this conversation)` 照舊帶編號、`(another conversation)` 不帶）三個測試的期望字串。`test_sns_mission_privacy_security.py` 的事件補 `mission_id`、改在最近完成那一行斷言（原本看整個區塊，看板那行也有編號，會照過）。
- 記憶評估離線測試 `test_continuity_suite_shows_only_this_scenarios_timeline`：預放在另一段對話的完成寫成 `a task done`，兩段各恰好一筆，區塊裡沒有 `repair-0921`、`catalog-0815`；`test_scenarios.py` 的寬鬆規則集合等於整個時間軸套件。實測（會計量）這次沒跑。（§28 改了預放位置，見「驗證（第四次試用後，§28）」。）
- `test_full_block_stays_small`：量到 1,659（原本 1,662），上限 1,700 不動。
- 實際驗證 `task-list.spec.ts` 的「第二段對話問進度」：乙建清單那一輪與問進度那一輪，送給假模型的文字都有 `a task done … (another conversation)`、沒有 `task R1`；回甲照舊 `task R1 done … (current task list)`。（§28 改了這個情境的斷言，見「驗證（第四次試用後，§28）」。）
- 改壞驗證 7 項都有測試變紅：全部帶編號（單元 6 個、離線評估 1 個、實際驗證在建清單那一輪）；目前這張也拿掉（4 個，含撞名與 SNS）；這段對話的另一張保留編號（3 個）；讀不到清單時 `(this conversation)` 也拿掉（1 個）；沒有對話的請求也拿掉（5 個）；家保留編號（1 個）；心跳保留編號（1 個）。

## 驗證（第四次試用後，§28）

- `test_continuity_events_db.py::test_snapshot_can_read_only_this_conversations_completions`：`recent_here_only` 只回這段對話的三類完成，別段對話三筆較新的不會擠掉這段的（上限在過濾之後算）；沒有對話（None、空字串）照舊每段對話的最新 3 筆、不標。
- `test_continuity_block.py::test_ordinary_conversations_leave_out_other_conversations_completions`：一般對話只列這段對話的、標籤 this conversation、沒有 `(another conversation)`；讀不到家（出錯、兩個家）也一樣；心跳、沒有對話的請求、沙盒裡真的設成家的對話照舊列每段對話的；SNS 沒有最近完成。
- 改寫的既有測試（覆蓋移到家或心跳，不刪）：標對話（一般對話、家各一次）、標目前這張（換家搬來，改在家）、共用那張（一般對話看不到、家看得到，`test_a_shared_list_done_elsewhere_is_only_seen_at_home`）、讀不到清單（一般對話只列這段的、家照舊）、別張不帶編號（一般對話只剩這段另一張、心跳與家照舊）、兩張都有 t1（改在家）、讀不到活動紀錄（一般對話用 this conversation 的標籤）、`test_full_block_stays_small`（三筆都在這段對話的另一張，量到 1,594，上限 1,700 不動）。`test_sns_mission_privacy_security.py` 改用跟標籤無關的開頭找那一行。
- 可信紀錄起點：`test_records_start_ignores_an_empty_this_conversation_list`（一般對話空的不算、人類訊息沒紀錄照舊加、心跳與沒有對話的照舊算空的、SNS 照舊讀每段對話的）、`test_records_start_at_home_still_counts_an_empty_list`（真的家照舊算空的）。
- 記憶評估：`test_timeline_seed_rows_follow_the_product_event_shape` 兩個情境都檢查完成記在情境自己的對話、其餘在較早的另一段；`test_scenarios.py::test_recent_done_has_a_newer_completion_from_another_conversation`；`test_continuity_suite_seeds_every_timeline_line_and_asks_once` 多查每個情境至少一筆完成記在自己的對話（新情境也要照做）；「上次來訪」那筆改成 5 天前，離線測試斷言 `a task done 5d 0h ago`；離線 `test_continuity_suite_shows_only_this_scenarios_timeline` 斷言 2 小時前那筆干擾項不出現、沒有 `(another conversation)`，原本的 `none recorded` 不出現與每段恰好一筆 `a task done` 保留。實測（會計量）這次沒跑。
- 實際驗證 `task-list.spec.ts` 的「第二段對話問進度」：先確定找得到那次模型呼叫；乙建清單那一輪與問進度那一輪，給模型的文字裡整行是 `Recently completed (this conversation, …): none recorded (activity record)`，沒有 `a task done`、`(another conversation)`、`task R1`；回甲照舊 `task R1 done … (current task list)`。
- 改壞驗證 11 項都有測試變紅（先跑沒改壞的基準）：不過濾、先取 3 筆再濾、家也過濾、心跳也過濾、讀不到家時不過濾、標籤不換、紀錄起點照舊把空的算進去、評估預放仍記在另一段對話、空字串的對話編號也過濾、家心跳沒有對話也用新的紀錄起點規則、SNS 也改用過濾查詢。實際驗證層另外放回「不過濾」跑一次，建清單那一輪就變紅。

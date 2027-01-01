# ToukaProxy 標準化介面文件 (Standardized Interface)

> **TL;DR** — JWT 雙軌 Token（Access 1h + Refresh 30d；`auth_service.py` `now_sec + 3600` 為 SSOT）；所有端點需 `Depends(get_verified_identity)` 或在 `endpoint_auth_allowlist.py`；三種模式 Manual/Auto/YOLO＋程式常數底線＋Auto 審查員（ADR-0246）；`/heartbeat/awaken` token 驗證唯一入口 `verify_heartbeat_token()` Depends；MCP workload OAuth（ADR-0207）只開 HEARTBEAT、要求單一 Proxy process＋local filesystem lock，enterprise 維持 fail-closed；MCP client／server 為 modern-only `2026-07-28`（ADR-0221），discovery 錯誤 fail-loud 不重連 legacy；`/v1/creation/*` 創建端點限管理員（ADR-0377）。

## 按「繼續」被打斷的那一輪（2026-12-22，ADR-0367）

- `POST /v1/ui/sessions/{session_id}/continue`（根路徑同樣有），本文 `{revision, interrupted_node_id}`（多帶欄位一律 422 `VALIDATION_ERROR`，不收文字或模式）。掛 `require_authenticated`，本人驗證和送聊天同級。
- 只限對話主人本人（人類、`owner_user_id` 是自己；沒有主人的對話，例如心跳自己建的家，看綁的靈魂是不是他自己的，ADR-0372）：代理身分、admin／Owner 的 X-Agent-ID 代打、靈魂 token、DebugAgent、管理員在別人的對話一律 403；擁有權先判，不透露版本對不對。對話不存在 404；已經不能驅動綁的靈魂 403。
- 對話鎖裡、同一個交易：版本相符、目前節點就是被打斷那則（`interrupted`）、它底下沒有任何節點、不是群聊，否則 409 `{persistence: failed}`；舊家 409（`SESSION_OLD_HOME_READ_ONLY`）；提交不明 503 `{persistence: unknown}`。
- 成功 200 `{session_id, user_parent_id, persistence: saved}`：在那則底下接一則 user 節點（`name: "System"`、`origin: "continue"`、固定文字 `CONTINUE_PROMPT`），`currentId` 指向它。之後畫面照一般網頁串流送 `/v1/chat/completions`（沿用這則），那一輪有人在場、照對話設定的模式；`admit_ui_stream` 認出這則，不寫送出紀錄、記開口，審查員原意取存檔裡最後一則人話，不套 ADR-0356 的標準。

## 寫到輸出上限（2026-12-10，ADR-0254 修訂）

- 沒給 `max_tokens` 時 Claude 照官方的模型上限：4.6 以後與官方表上的 5.x、Fable、Mythos 是 128,000，4.5 是 64,000，其他照舊（16,000 或 8,192）。子代理也照這個值，但仍然只給 Claude；OpenAI、Gemini 照舊不送上限。
- 主迴圈：一輪停在輸出上限又有工具呼叫時，最後一個呼叫不執行，模型收到 `{"error_class": "validation_error", …, "reason": "output_truncated"}`，畫面收到那個呼叫的 `tool_result`（`status: "error"`、`error_class: "validation_error"`，沒有開始事件）。
- 參數讀不懂、執行器自己出錯（2026-12-23，ADR-0254 修訂）：參數不是 JSON 物件的呼叫不執行、不跳卡、不找審查員，回 `validation_error`、`reason: "arguments_unreadable"`（空的、`null` 當成沒有參數）；四家放回歷史的參數都是物件；終端類工具的 `command` 不是字串回 `validation_error`、`param: "command"`，`agent_control` 等沒有公開合約的內建工具的 `action` 不是字串回 `param: "action"`；沒有工具名稱回 `validation_error`、`reason: "tool_name_missing"`；政策、審查員或 hook 自己出錯回 `internal_error`、`reason: "call_failed"`，固定文字、不帶例外內容。每一種都有一筆 `tool_result`（`status: "error"`；廠商沒給呼叫編號時 `id` 是補的），這一輪照樣走完，同一輪別的工具的結果留著。例外：Claude 官方套件自己讀不下去的參數，那則回覆以錯誤結束，工具一樣不執行。
- 子代理最後一輪停在輸出上限，或一個字都沒寫，`status` 是 `FAILED`（以前是 `DONE`）：`result_summary` 寫「輸出被截斷：…」加已做到的部分，或寫沒有文字的原因；同步派工寫「已結束：失敗」。

## 本人驗證套到每個端點（2026-12-10，ADR-0352 PR 2a）

- `/auth/step-up/*` 掛上（`CORE_ROUTERS`，`/v1` 對等、進 OpenAPI）。PR 2c 合併前登記一律回 `AUTH_STEP_UP_UNAVAILABLE`（`STEP_UP_ENROLLMENT_OPEN = False`）；系統還沒認領、自己是暫時密碼也不能打開。
- 全 app 的驗證閘 `step_up_gate`（`FastAPI(dependencies=...)`）依 `utils/step_up_routes.py` 的等級：打開了的人類，`view`（GET 預設）24 小時、`action` 1 小時內要驗證過，`fresh` 每次帶票；不夠時 403 `AUTH_STEP_UP_REQUIRED`，`detail.step_up = {level: "view"|"action"|"fresh", digest?}`（只有 `fresh` 帶 `digest`）。沒卡、壞卡、不是 Bearer 的請求閘道放行，由端點照原本回 401。還原中 `view` 以上回 409 `AUTH_STEP_UP_UNAVAILABLE`。
- 有**管理員**打開之後，沒打開的管理員只能做 `view`、`none`，沒打開的一般使用者不能做 `fresh`（看 Bearer 的使用者，不看 `X-Agent-ID`）：403 `AUTH_STEP_UP_ENROLL_FIRST`（1126）。改自己的密碼、匯出或清除自己的資料、改個人資料與頭像，以及 `/auth/step-up/*`（打開本人驗證）不擋。代理卡打 `fresh` 也是有管理員打開時才拒絕。帳號之間的規則（`POST /admin/users` 等原本的七處）也改看管理員、改回 1126（原本 `AUTH_PERMISSION_DENIED`）。
- 摘要多綁 `X-Touka-Soul-ID`、`X-Touka-Session-ID`、`X-ToukaChat-Session-ID`。
- 端點裡升級成 `fresh`（表裡是 `action`）：`POST /ui/sessions/{id}` 把模式往上切（Manual < Auto < YOLO）、`POST /system/settings/import` 不是 `dry_run`、`POST /ui/projects/save` 新建、改 `root_path`、改回 Touka 裡或多出電腦上的資料夾（ADR-0378）、`POST /ui/projects/new-folder`（能不能建先說，再要票；ADR-0395）、`POST /mcp/{name}/restart` 帶 `isolation_ack`。
- 新端點 `POST /ui/sessions/{id}/manual`（不用驗證）：把對話切回 Manual，回 `SessionSaveResponse`（`persistence.revision` 是新版本；本來就是 Manual 不寫、回目前版本）；對話不存在 404 `SESSION_NOT_FOUND`，沒權限 403。
- `GET /auth/step-up/status` 多 `temp_password_pending`（主機重設帶了暫時密碼、還沒改）。`/totp/begin`、`/webauthn/register/begin`、`/recovery`、`/recovery/webauthn` 也算進每處的限速（超過 429 `AUTH_STEP_UP_LOCKED`）。
- WebSocket 帶 Origin 而且不是 Touka 自己的網頁就以 1008 關閉；`/ws/events` 已拿掉（2026-12-19，ADR-0361 修訂），現在沒有 WebSocket 端點。
- 有人打開本人驗證時，首裝流程（沒帶 Authorization 的本機請求）不發卡；帶首裝卡的請求一律 401。
- 新錯誤碼 1126 `AUTH_STEP_UP_ENROLL_FIRST`（403）；1122～1126 有前端翻譯（`error.auth.step_up_*`）。

## 本人驗證（2026-12-09，ADR-0352 PR 1a、1b）

- 新路由 `routers/step_up.py`（前綴 `/auth/step-up`）：PR 1a、1b 只有測試掛；**PR 2a 掛進 `CORE_ROUTERS`**，有 `/v1` 對等與 OpenAPI（見上一節）。端點：`GET /status` 回 `StepUpStatus` `{enrolled, totp, recovery_codes_left, verified_at_age_sec, retry_after_sec}`；`POST /totp/begin` body `{current_password?}` 回 `TotpEnrollmentStart` `{secret_base32, otpauth_uri, pending_token, expires_in}`；`POST /totp/confirm` body `{pending_token, code}` 回 `{enrolled, verified_at, recovery_codes?}`；`POST /verify` body `{method: "totp", code, digest?}` 回 `{verified_at, ticket?}`；`POST /recovery` body `{current_password, code}` 回 `TotpEnrollmentStart`；`POST /recovery-codes` 回 `{recovery_codes}`；`DELETE /totp` 回 `StepUpStatus`。
- 都要 Bearer 的 access token（`get_current_user_session`），而且要帶 `sid`；沒有 `sid` 的舊卡 401（前端續期換新卡）。會改東西的先查來源（`verify_origin`）。回傳秘密、登記憑證、恢復碼或票的回應帶 `Cache-Control: no-store`。請求 body 多的欄位 422。
- 當下驗證（`authorization_gateway.require_fresh_verification`）：打開了本人驗證的人類，請求要帶標頭 `X-Touka-Step-Up: <票>`；沒有或不對回 403 `AUTH_STEP_UP_REQUIRED`（1122），`detail.step_up = {level: "fresh", digest}`。前端拿 `digest` 打 `POST /verify` 換票（120 秒、只能用一次、綁這處與這個請求的方法、路徑、查詢字串、`X-Agent-ID`、內容），再帶票原樣重送。沒打開的帳號照舊通過；有人打開時代理卡拒絕；表單或 multipart 請求拒絕（`VALIDATION_ERROR`）；還原進行中回 409 `AUTH_STEP_UP_UNAVAILABLE`。1a 只套在本人驗證自己的端點（換手機、重發恢復碼、關閉），其他端點 PR 2 套。
- 錯誤碼：`AUTH_STEP_UP_FAILED`（1123，403：碼、登記憑證、密碼加恢復碼不對）、`AUTH_STEP_UP_LOCKED`（1124，429，`detail.retry_after` 秒）、`AUTH_STEP_UP_UNAVAILABLE`（1125，409：沒登記、還原中、認證金鑰下次重啟可能會變所以不能登記、解不開秘密）。開始登記時密碼錯是 `AUTH_REAUTH_FAILED`（1111）。
- 帳號之間：有任何人打開了本人驗證時，`POST /admin/users`、`PATCH`／`DELETE /admin/users/{id}`、`POST /system/restore/run`、`POST /system/backups/{filename}/download`、`POST /admin/setup/apply`（任何欄位）、`POST /admin/setup/embedding/switch`、`POST /config/env`，執行的人類（Bearer 的使用者，admin 用 `X-Agent-ID` 代打時仍是 admin 自己）自己也要打開，否則 403 `AUTH_PERMISSION_DENIED`。沒有人打開時照舊。
- 寫 `.env` 的鍵與值（`utils/env_line.py`）：`POST /config/env` 只收 12 個鍵（2026-12-25，見「換廠商網址要同時給新金鑰」）；`POST /admin/setup/apply` 的欄位與 `/config/env` 的值不能有任何斷行字元（`str.splitlines` 會切的）或 NUL、不能以引號或「`# `」（註解）開頭、不能有 `$` 或空白後面的 `#`、前後不能有全形空白之類的特殊空白、要寫得成 UTF-8；`embedding_model` 與 `POST /admin/setup/embedding/switch` 的 `model` 只收模型名稱（`名稱` 或 `擁有者/名稱`，字母、數字、`.`、`_`、`-`）。不合格回 422（值裡有孤立代理字元時框架的 422 回應寫不出來，會變成 500），什麼都不寫。
- users.json：`RefreshSession` 多 `verified_at`、`step_up_failures`、`step_up_locked_at`、`step_up_lock_sec`、`recovery_attempts`、`recovery_window_start`、`fresh_ticket`；`User` 多 `step_up`。`UserOut` 不變（不帶出）。還原腳本解出 users.json 時清掉每處的 `verified_at`、`fresh_ticket` 與每個帳號的 `pending_totp`。
- **PR 1b（通行密鑰、恢復、重新確認、關閉）**，同樣還沒掛：`POST /webauthn/register/begin` body `{current_password?}`（沒登記要密碼，已登記要當下驗證的票，最多 10 把）回 `WebAuthnRegistrationStart` `{options, pending_token, expires_in}`（`options` 是 `navigator.credentials.create()` 的 JSON）；`POST /webauthn/register/confirm` body `{pending_token, credential, name}` 回 `{enrolled, verified_at, recovery_codes?}`；`POST /webauthn/options` 回 `{options, expires_in}`（`navigator.credentials.get()`）；`POST /verify` 的 body 變成 `{method: "totp", code, digest?}` 或 `{method: "webauthn", credential, digest?}`，對應欄位剛好一個，否則 422；`POST /recovery/webauthn` body `{current_password, code}` 回 `WebAuthnRegistrationStart`；`POST /recovery/webauthn/retry` body `{pending_token}` 重拿選項；`POST /reconfirm/begin` body `{current_password, method, credential_id?}`（要票）回 `{reconfirm_token, expires_in, options?}`；`POST /reconfirm/confirm` body `{reconfirm_token, code}` 或 `{reconfirm_token, method: "webauthn", credential}` 回 `StepUpStatus`；`DELETE /webauthn/{credential_id}`、`DELETE /auth/step-up`（關閉）都要票、回 `StepUpStatus`。`DELETE /totp` 改成只移除 TOTP（之後沒有能用的方式才等於關閉）。
- 1b 的行為：通行密鑰只能從 `http://localhost:網頁埠`（加上明列的 localhost 來源）用，`StepUpStatus.webauthn_origins` 列出來；核對失敗回 403 `AUTH_STEP_UP_FAILED`、不計入暫停；options、verify、`/webauthn/register/confirm`、`/recovery/webauthn/retry`、`/reconfirm/confirm` 合計每處 300 秒 20 次，超過 429 `AUTH_STEP_UP_LOCKED`。403 回應附的 `digest` 是行程內金鑰的 HMAC（含使用者與那一處），Proxy 重開後舊的對不上（回 403，重新驗證）；Proxy 要單一行程。恢復進行中、待確認的方式驗證回 409 `AUTH_STEP_UP_UNAVAILABLE`（不計次）。票作廢後方式組合若已改變（別處移除、恢復等），要票的端點回 403 `AUTH_STEP_UP_REQUIRED`（不附摘要），重新驗證再做。`StepUpStatus` 多 `methods`（`{type, id?, name?, created_at, last_used_at?, backed_up?, needs_reconfirm}`）、`usable`、`recovery_in_progress_until`、`recovery_codes_issued_at`、`webauthn_origins`。
- 1b 的 users.json：`StepUpState` 多 `webauthn`、`pending_webauthn`、`methods_epoch`、`recovery_codes_issued_at`、`last_reset_request_id`；`TotpCredential.needs_reconfirm`；`PendingTotp.epoch`；`FreshTicket.epoch`；`RefreshSession` 多 `webauthn_challenge`、`pending_reconfirm`。還原腳本另清後兩者與 `pending_webauthn`，並和還原前的 users.json 比對帶回來的方式：還原前才有的方式帶過來並待確認，寫任何東西之前先算好、算不出來就整個不還原，寫出後印每個帳號的報告（ADR-0352 第 17 點；還原新增 `--treat-snapshot-unreadable`）。管理員重設的請求檔在 users.json 旁的 `step_up_reset_requests/`，Proxy 啟動時套用（沒有 HTTP 入口）。

## 其他核准畫面也照實畫看不見的字（2026-12-05，ADR-0347）

- `tool_approval_request` 的 `review_reason`、`hook_reason` 是畫好的字（看不見的字、右到左的字變 `⟨U+XXXX⟩`，換行照留；`utils/approval_window.shown`）。欄位有無與空字串的意思不變。
- `skill_creation_approval_request`：`source_code` 照 CPython 讀檔換行（CRLF 與單獨的 CR 都是 LF、檔頭 BOM 拿掉）再畫，`name`、`description`、`command` 是畫好的字。`dependencies` 是整份套件清單（畫好的字、空行也在；沒有要裝的是空字串，ADR-0275 的 2026-12-25 修訂）。`server.py` 或清單畫不出 Python、pip 的讀法（ADR-0346 的 P1～P5，另加 NUL）時不送這個事件，`request_mcp_creation` 回 `permission_denied`、`reason: "approval_card_unshowable"`。
- `skill_install_approval_request`：`name`、`description`、`permissions`、`skill_id`、`command` 是畫好的字；`command` 與 `args` 每項另把空白、tab 畫成記號（前端用空白接成一行）；`env_requirements` 是原值（前端回傳 `env_vars` 的鍵）。市場項目的指令或參數畫不出來、型別不對（`command` 不是字串、`args`／`env_requirements` 不是字串清單）或環境變數名稱需要記號時不送這個事件，`request_skill_install` 回 `permission_denied`、`reason: "approval_card_unshowable"`（說明請使用者修正 `skill_market.json`）。
- 舊終端通道的 `bash_approval_request`：`command` 是畫好的字；畫不出 shell 讀法的指令不送事件，`execute_command` 回 `permission_denied`、`reason: "approval_card_unshowable"`（見 `IDE_INTERFACE.md`）。
- 前端照字串原樣顯示；EvolutionModal 與卡上理由那格不得加 `dir=auto` 或 `unicode-bidi: plaintext`。

## 靈魂看 git 的工具 `git`（2026-12-04，ADR-0341 git-integration PR 4b）

- 新原生工具 `git`（`tools/builtin/git_tool.py`，讀取經 `services/git_read`，不跑 git）：`action` 是 `status`、`diff`（`path?` repo 內相對路徑、`staged?`、`max_lines?` 1～2,000）、`log`（`limit?` 1～50，預設 20）、`branches`。`diff` 的 `staged` 是暫存區對 HEAD，不然是工作區對暫存區；沒給 `path` 時列出有改動的檔（不含新檔；只從 status 的前 500 個檔裡挑，被截斷時說可能還有），給了是那個檔的 hunk（沒追蹤或被忽略的檔以 added 顯示全文）。專案只來自 ctx／session（不收參數），過共用專案根閘門（`structural=True`）。
- 核准：四個動作都是 `read_only`（`BUILTIN_TOOL_RISK`、範例政策），三種模式都直接放行；子代理（含只能看的）也能用（`permissions.json` 的 Subagent 名單加 `git`；Owner 是 `*`、Debugger 繼承）。
- 輸出是純文字：檔名、分支、worktree 裡看不見的字元、一般空白以外的空白、異體字選擇符與點字空白寫成 `\u{XXXX}`（`utils/hidden_text.escape_hidden(name=True)`；結尾是 `}`，後面的字才算新的字），反斜線寫成兩個；作者、commit 訊息與 diff 的行另外留下 tab、全形空白、表情符號的選擇符；diff 每個內容行都是 CRLF 時行尾的 CR 不顯示、整份說一次，只有部分是就每個都寫出來；`\ No newline at end of file` 原樣。組到 60 KB 就停；在執行緒裡分段把疑似金鑰換成 `<redacted>`（`utils/secrets.mask_found_secrets`，超過時多看截斷點後 8 KB；多看那段被切到時，整段遮完後尾端那串像金鑰的字最多拿掉 8 KB；私鑰從開頭標記遮到最後並換成 `<redacted to the end: a private key starts here>`），再截到 60 KB（結尾 `[output cut at 60 KB]`）。commit 時間換算不了顯示 `?`。`.env` 類、私鑰與帳密檔、Touka 密碼檔只說隱藏。
- 錯誤一律 `build_tool_error`：`reason` 是 `bad_action`、`no_project`（這段對話沒有專案，或登記不在）、`project_on_computer`（專案在主人的電腦上，不用重試；ADR-0378）、`project_place_unread`（當下查不到專案在哪裡，可以稍後再試）、`project_of_another_user`（專案是別人的，不用重試）、`project_owner_unread`（當下讀不到主人，可以再試一次；ADR-0377）、專案資料夾不能用的原因（閘門拒絕：`outside_workspace`、`linked_root`、`protected_location`、`scan_limit`、專用空間的 `project_*`；和專案檔案工具同一份說法 `project_root_gate.root_refusal`，不帶路徑）、`busy`（`internal_error`：讀 git 的名額滿了，或同一個靈魂〔含它派出的子代理〕已經有一個讀取在跑；建議重試一次）、`path`（`validation_error`）、`secret_scan`（疑似金鑰太多或掃不完，整份不給）；讀不了照 `state`：`no_git` 是 `resource_not_found`、`timeout` 是 `timeout_exceeded`，其他是 `permission_denied`。
- 端點、OpenAPI、錯誤碼都不變。

## 靈魂的形象來源端點（2026-12-08，ADR-0351 PR 3）

- 新路由 `routers/avatar.py`（`/v1` 對等）：`PUT /v1/ui/avatar-source` body `{agent_id, project_id}` 回 `AvatarSourceView` `{agent_id, project_id, updated_at}`；`DELETE /v1/ui/avatar-source?agent=` 回 `{agent_id, removed}`；`GET /v1/ui/avatar?agent=&since=` 回 `AvatarManifest` `{agent_id, project_id, version, changed, content, images: [{name, size, hash}], skipped: [{name, reason}]}`（`since` 等於 `version` 時 `changed: false`、不給內容）；`GET /v1/ui/avatar/image?agent=&name=&hash=` 回圖片二進位（`image/png`、`image/jpeg`、`image/webp`；`nosniff`、`no-store`）。
- 權限：人類、擁有這個靈魂（或人類管理員）；靈魂用正式寫法；一個靈魂、一位人類一列，別人設的看不到。設定時專案要是自己的、在專用空間、過共用專案根閘門（`structural=True`）、沒被別的專案綁著，不合格 403／422／409；寫入時在同一個交易裡再確認專案主人（不合格 403）。讀的時候同樣重查（專案根只讀一次，兩次讀到的不同當 `root_refused`），不合格 409 `AVATAR_SOURCE_UNAVAILABLE` 帶 `reason`。沒設或已失效 404 `AVATAR_SOURCE_NOT_SET`。
- 內容：專案根 `touka-avatar/` 第一層，不跟隨連結；入口 `index.jsx`（≤ 256 KB、UTF-8）；圖片 png／jpg／webp（副檔名與檔頭同一種，單張 ≤ `project_images.MAX_PROJECT_IMAGE_BYTES` 4 MB），最多 60 張、合計 24 MB，其餘略過並列 `skipped`（硬連結與名稱不是 UTF-8 的不佔張數，怪名稱跳脫後列出）。圖片端點只給目前清單裡的名稱（404 `AVATAR_IMAGE_NOT_FOUND`），`hash` 不符 409 `AVATAR_IMAGE_CHANGED`：畫面要**不帶 `since`** 重抓清單（Windows 上原地改寫再改回時間，版本不變但新清單的編號會更新）。
- 同時數：清單每人同時一個、圖片每人同時 4 個（重查專案也算在內），滿了 429 `AVATAR_SOURCE_BUSY`。
- 個資匯出多一份 `avatar_sources.json`（這位人類設過的全部列），`counts.avatar_sources`、`included` 也有；`home_handover.json` 不放形象來源。`review_grants.json`（ADR-0357）是審查員從這位人類說過的話記下的授權，含已撤銷的（只剩出處）；讀不到時 `skipped` 寫 `review_grants_unavailable`。`setting_changes.json`（ADR-0397）是這位人類電腦的設定什麼時候變了（種類、名稱、時間、靈魂），不含資料夾的指紋與要告訴哪些靈魂；讀不到時寫 `setting_changes_unavailable`，`counts.setting_changes`、`included` 也有。`schedules.json`（ADR-0400）是 `{"orders": [...], "runs": [...]}`：他排的排程（靈魂、時間、模式、指定的對話、開著還是停了）與什麼時候跑過，不含指紋；提示的內容在 Heartbeat，不在裡面；讀不到時寫 `schedules_unavailable`，`counts.schedules`、`included` 也有。`projects.json` 的專案有 `on_computer`，選了電腦上資料夾的還有 `computer_folders`（ADR-0378，只有名稱）；讀不到在不在電腦上、或資料夾名稱時 `skipped` 寫 `project_folders_unavailable`，整份專案讀不到時寫 `projects_unavailable`；整份對話讀不到時寫 `conversations_unavailable`，也不放 `conversations.json`。「清除我的資料」（`POST /v1/auth/clear-my-data`）也刪這位人類設的全部列；2026-12-31 起一起刪他電腦的設定變動與上次的樣子（ADR-0397），`cleared` 多 `setting_changes`。刪靈魂前的檢查不數形象來源。

## 專案的 git 畫面端點（2026-12-04，ADR-0341 git-integration PR 2）

- 新路由 `routers/project_git.py`（只讀，`/v1` 對等）：`GET /v1/ui/projects/{id}/git/head` 回 `GitHeadView` `{state, reason, branch, detached, head, worktrees, push_to_main}`；`GET /v1/ui/projects/{id}/git` 回 `GitStatusView`（再加 `recent_commits`〔≤5〕、`counts`、`files`〔≤500，`staged`／`worktree` 照 porcelain v2 的 XY〕、`truncated`、`approximate`、`untracked_listed`）；`GET /v1/ui/projects/{id}/git/diff?path=&base=HEAD|<40 hex>&expect=<40 hex>` 回 `GitDiffView` `{path, status, binary, too_large, hidden, additions, deletions, lines, truncated, changed_since, hash}`。
- 權限：看得到專案的人（同 `/files`），再過共用專案根閘門（`structural=True`）；不過 403 `AUTH_PERMISSION_DENIED`。讀 git 的名額滿了，或同一個人已經有一個讀取在跑（多開分頁；請求斷線時等讀完才放），429 `PROJECT_GIT_BUSY`（1233）；`/git/head` 與 `/git` 讀不了時照 `state` 回 200（`no_git`、`unsupported`、`outside`、`too_large`、`timeout`，`reason` 更細，例如 `git_zone`、`git_other_projects`）；diff 讀不了 409 `PROJECT_GIT_UNSUPPORTED`（1234，帶 `state`、`reason`）；`path`、`base`、`expect` 不合格 422 `VALIDATION_ERROR`（`reason` 是哪一個）。
- `push_to_main`：不帶參數的 `git push` 可能推到 main 或 master（寧可多報）：任何 `remote.*.push` 的目的地是 main／master（簡寫、同名推同名也算）、有萬用字元或是 `:`；`push.default=matching`；`remote.*.mirror`（值看不懂也算）；config 有 include；目前的分支不是 main／master 而它的 `branch.<b>.merge` 是（不看 `push.default`，它可能寫在全域設定；目前就在 main 上時這一條不算）。全域設定與 repo 裡的 hook 看不到（ADR-0341 已知限制）。commit 的 `subject` 最多 1,000 字、`author` 最多 200 字，超過的切掉並接「…」。全部經 `services/git_read`，不跑 git；`.env` 類、私鑰、Touka 密碼檔名的 diff 只回 `hidden`。

## 靈魂的 git 寫入工具 `git_write`（2026-12-02，ADR-0341 git-integration PR 4a）

- 新原生工具 `git_write`（`tools/builtin/git_write_tool.py`，流程在 `services/git_write.py`）：`action="commit"`（`branch` 必須是目前的分支、`message` 1～4,000 字、`paths` 1～200 個 repo 內相對路徑，刪掉的檔也列；路徑與訊息不能有雙向控制字元；路徑要是印得出來的字〔`isprintable()`，落單的 surrogate、零寬字元、NBSP 回 `bad_path`〕，訊息也不能有格式字元〔Cf〕與落單的 surrogate；路徑裡有疑似金鑰回 `blocked_file`）與 `action="new_branch"`（`branch`，從目前的 commit 建立並切過去，不動工作區與暫存區）。分支名不能是 `HEAD`、`ORIG_HEAD` 這類 `*_HEAD` 或像縮寫的 commit 編號（4～40 個十六進位字，含 `git describe` 的 `…-g<編號>`）、不能以 `refs/`、`heads/`、`remotes/`、`tags/` 開頭、任何一段不能是 main／master（不分大小寫），也不能和已有的遠端追蹤分支、tag 或 `refs/<名稱>`（如 `refs/stash`、`refs/notes/commits`）同名（不分大小寫）、第一段不能是已經有 ref 的遠端；新分支（以及 HEAD 還沒有 commit 時的 commit）也不能和已有的分支只差大小寫（以上都回 `bad_branch_name`；完全同名回 `branch_exists`）；commit 時目前的分支也照這些查。合約在 `tools/contracts.py` 的 `GitCommitInput`、`GitNewBranchInput`。
- 核准：`commit`、`new_branch` 都是 `dangerous`，`MIN_TOOL_RISK` 也是（寬鬆的政策檔降不下來）：Manual 跳卡（卡上的 `paths`、`message` 和 `command` 一樣保留到 8 KB，`approval_flow.APPROVAL_FULL_PREVIEW_ARGS`；仍有參數被截斷，或有卡片畫不出 git 讀法的字〔ADR-0346〕時，人按的核准不算，回 `reason=card_truncated`）、Auto 送審查員（現有的 `ReviewRequest`）、YOLO 直接跑；要隔離，沒有執行器時只有人能核准、沒人在場拒絕。專案不在專用空間時任何模式都 DENY（`reason=not_in_project_space`）；子代理一律 DENY（`safety.SUBAGENT_DENIED_TOOLS`，窄開關打不開）。
- 成功回 `build_tool_success`（commit 帶 `commit`、`branch`；new_branch 帶 `branch`）。commit 的作者與 committer 都是靈魂（repo 或 HOME 設了 `author.*`、`committer.*` 也一樣）。被拒一律 `build_tool_error`，`reason` 是 `bad_action`、`bad_message`、`protected_branch`、`branch_mismatch`、`bad_branch_name`、`branch_exists`、`detached_head`、`symbolic_branch`、`staged_outside_paths`、`nothing_to_commit`、`secret_found`、`secret_scan_incomplete`、`scan_timeout`、`blocked_file`、`bad_path`、`path_not_found`、`not_a_file`、`git_folder`、`attributes_filter`、`index_state`、`repo_unsupported`、`repo_invalid`、`link`、`too_large`、`no_repo`、`no_project`、`project_of_another_user`、`project_owner_unread`、`project_on_computer`、`project_place_unread`（這四個通常在核准前就擋下，工具執行時再說一次；ADR-0377、0378）、`not_in_project_space`、`subagent`、`agent_busy`、`not_approved`、`card_truncated`、`changed_during_check`、`index_changed`、`git_failed`、`git_timeout`、`git_output`、`stopped_by_user`（按停止後停在下一步之前，ADR-0318）之一；執行器不能用時是 `upstream_error`（`reason=isolation_unavailable`）。`too_large` 的訊息分得出是要 commit 的檔案合計超過 32 MiB，還是 repo 本身的資料太大。金鑰只回「檔名:行號 (種類)」；commit 訊息也掃，命中回「(commit message):行號 (種類)」。審批卡上 `paths` 排第一、`message` 排最後（所有工具都這樣排；驗證才拿掉的多帶參數仍可能把 `branch`、`message` 推到要捲動的地方，見 ADR-0341 已知限制）。commit 在更新暫存區之後被拒時，這些路徑的暫存區項目會還原；還原失敗時錯誤另帶 `index_restored: false`（原本的 `reason` 不變）。
- 端點、OpenAPI、錯誤碼都不變（1233～1236 沒用到）。

## 任務清單舊入口拿掉（2026-12-02，ADR-0343 PR 4）

- 舊入口 `GET /v1/ui/mission`（與 `/ui/mission`）拿掉，回 404；`openapi.json` 與 `api.ts` 少這兩條路徑。網頁改讀 `GET /v1/ui/sessions/{session_id}/task-list`。
- 行為差異：舊入口看 `X-Touka-Soul-ID` 選要看誰的看板（有 `can_supervise_dispatch` 的身分看得到 DispatchAgent 那張、特權身分看得到任何靈魂的、讀的是不屬於任何對話的那張）；新入口只看對話綁的代理人、不收標頭（禁令 16），外部派工的看板不出現在對話裡，督導身分也一樣。
- 串流事件 `task_list`、讀取入口的 schema 不變；沒有新錯誤碼。

## 任務清單即時推到畫面與讀取入口（2026-12-02，ADR-0343 PR 3）

- 新入口 `GET /v1/ui/sessions/{session_id}/task-list`（也有 `/ui/...`）回 `TaskListResponse {board: TaskListView | null}`：這段對話的任務清單完整版。要登入；對話存在但 `_can_access_session` 不過回 403 `AUTH_PERMISSION_DENIED`（和 `GET /v1/ui/sessions/{id}` 同一套）；資料庫讀不到回 `SESSION_SAVE_FAILED`。清單擁有者是對話存檔綁的代理人（正規化），不看 `X-Touka-Soul-ID` 等任何標頭。對話不存在、沒有清單、群聊、綁外部派工的對話、存檔綁的代理人標籤沒人認得、編號超過 128 字、清單檔讀不懂、路上有連結，都回 `board: null`；清單鎖逾時與其他系統錯誤回固定的 500，不帶細節。
- 新串流事件 `{"type": "task_list", "session_id": …, "board": TaskListSummary | null}`（`TaskListEvent`，登記在 `TRANSPORT_MODELS`、在 `openapi.json` 與 `api.ts`）：`mission_tools` 真的寫好一張清單後，在這一輪的串流送一次精簡版。只在串流請求（`resumable_stream`）、有人在場（不是子代理、外部派工、排程叫醒）、核對過的這段對話、清單擁有者不是 DispatchAgent 時送：網頁、IDE 與直接打聊天端點的串流都會收到（不認得就略過），沒有 `resumable_stream` 的內部呼叫不送。帶驗收結論的 `finalize` 會送；只讀的動作、互審、同一個狀態再標一次不送。事件不存進回覆，重新整理後重播會再送一次，以最後一則為準。精簡版沒有審查狀態、測試紀錄與產出，要看就讀上面的入口。VS Code 擴充的白名單沒有它，會略過；網頁在 PR 4 接上。
- 兩種畫面資料都不帶 `metadata`（外部派工的回呼憑證）、`evidence_digest`、`reviewer_id`；`artifact_ref` 與 `artifact_refs` 分開（禁令 32）。舊清單超過上限的內容在畫面上截短（測試紀錄和存檔同一套，留開頭與結尾）。
- 任務清單用哪段對話（`board_conversation`）多一個條件：發請求的人要能用這段對話。網頁請求照 `can_access_session`；IDE、直接打 API（有人類 principal、沒有網頁請求者）要是對話擁有者本人；對不上落到不屬於任何對話的那張。
- `get_board` 的工具結果每個欄位壓成一行、中和區塊標籤；測試紀錄與卡住原因接在同一行（` — *Test Log:* …`）。
- 舊入口 `GET /v1/ui/mission` 這個 PR 不動，PR 4 換畫面時拿掉（已拿掉，見上一節）。沒有新錯誤碼。

## 底線 F8 與不再寫交班檔（2026-12-01，ADR-0341 git-integration PR 5）

- 底線多一類 F8（`HUMAN_ONLY_CATEGORIES`，`FLOOR_LABELS["F8"]="git push or history changes"`），只看終端指令（`terminal_execute`）：推送一類的 git 子指令（`push`、`send-pack`、`http-push`、`send-email`、`imap-send`、`svn`、`p4`、`subtree`）、`git-xxx`、`gh`／`glab`／`hub`／`tea`、別名與外部指令、認不得的 git 全域選項、帶值的 `-c`／`--config-env`／`--exec-path=`、指令裡設 `GIT_` 開頭的環境變數，以及「看」與「整理暫存區」以外的子指令（子指令分大小寫；`merge-base`、`remote` 的看、`config` 的讀取、`reflog`、`worktree list` 也算看；`grep -O`、`--ext-diff`、`--textconv` 算 F8）。另外 `xargs`／`parallel` 帶出的 git、從標準輸入讀指令的 shell（`| sh`）、大括號展開、萬用字元的 git 指令名也算；heredoc 的內文只有交給 shell、`source`，或沒加引號又有 `$(…)`、反引號時才當指令；註解（`#`）略過；`config --comment`（含縮寫 `--co`、`--c`）、`config --` 算 F8（`switch`、`checkout`、`branch`、`tag` 只准列舉的完整選項，`stash` 只准不帶參數或 `list`、`show`）。名單在 `utils/git_command.py`。
- 三種模式都是 `HUMAN_ONLY`：有人在場跳卡（`human_only: true`），沒人在場回 `permission_denied`（`reason=human_only`），審查員與 YOLO 都推翻不了；黑名單的 DENY 照舊優先。F1–F7 同時命中時 `metadata["hard_floor"]` 是原本的類別。`/debug/execute` 在 YOLO 下也拒絕。
- 換靈魂存對話（`POST /v1/ui/sessions/{session_id}`）不再在專案根寫 `.touka_handover.md`；已經有的不刪。回應不變。
- 端點、請求／回應 schema、OpenAPI、錯誤碼都不變。

## 子代理在專用空間的專案裡跑指令（2026-11-26，ADR-0333）

- `dispatch_subagent`、`dispatch_subagent_group` 派出的子代理，下面全部成立才列出、才能執行 `execute_command`、`get_command_result`、`stop_command`：派它的那一輪是有人在場的聊天、有 `session_id` 與它自己的回覆串流（沒有串流的請求不算）、不是無痕、派出時的模式是 Auto 或 YOLO、綁定的專案在專用空間而且結構檢查通過、不是 `read_only`。派出時算一次，模型改不到；派出後改模式不影響。派它的那一輪要沒超過 1 小時沒操作（ADR-0366）；派出後那一輪才降級的，之後的 `execute_command` 被拒（`subagent_commands:parent_presence_lapsed`），`get_command_result`、`stop_command` 照常，對方操作後恢復。
- 能跑指令時 `dispatch_subagent` 一律等子代理做完才回（列了 `mission_tools` 也一樣），回覆是 `dispatch_mode="in-process-sync"` 帶 `result`，`message` 說明為什麼等。2026-12-06 起（ADR-0341 修訂）綁專案、可寫的子代理就算不能跑指令也一律等（`message` 說是因為它能改專案的檔），它改的檔才在派它的那一回合的卡片上；只能看的（`read_only=true` 或對話沒綁專案）照舊回 `callback_token`，背景那條一律只能看，靈魂沒要只能看時 `message` 多一句說明。
- 只在派它的那一輪還在回覆時能跑（比那一輪自己的串流編號，新的一輪不算；關掉分頁不算結束）；那一輪結束後還在跑的指令被收掉、之後的指令不開，子代理照樣能寫完報告。子代理結束時一律收掉它的指令。派出後專案查不到或不在專用空間時一律拒絕，不改在別處跑。
- 指令在執行器裡跑（kind `project`，和靈魂一樣只有這個專案與它的暫存區）。Auto 一律送審查員（全域 `headless_terminal` 關著也送），審查員費用與擋下次數記在派它的靈魂與對話上；YOLO 直接跑。底線、黑名單、Auto 的動態 shell、YOLO 的串接指令照舊被拒（子代理沒人能按卡，也不走舊的 ToukaUI 審批通道）。
- 拒絕是結構化錯誤，`reason` 是 `subagent_commands:not_allowed`、`subagent_commands:parent_turn_ended` 或 `subagent_commands:needs_executor`（專用空間的專案被拒時照舊是它自己的原因，建議也換成交回主代理）；終端紀錄被收掉時的原因是 `parent_turn_ended`。建議一律是「不要重試，寫進報告交給派你的主代理」。派它的那一輪超過 1 小時沒操作時是 `subagent_commands:parent_presence_lapsed`，審查員放行之後才到點的是 `parent_presence_lapsed`；那一輪同時已結束的照結束說（`parent_turn_ended`；ADR-0366）。
- `Subagent` 角色多三個指令工具（`permissions.json` 與 `.example` 一起改）；端點、請求／回應 schema 與 OpenAPI 不變；沒有新錯誤碼。

## 在專用空間建新資料夾並登記（2026-12-30，ADR-0395）

- `POST /v1/ui/projects/new-folder`（也有 `/ui/...`）收 `{name, folder, description?}`（不收別的欄位），在專用空間第一層建 `folder` 並登記成呼叫者的專案，回 `{project_id, root_path}`；編號由伺服器給，`root_path` 是登記的寫法。只收人類本人（一般帳號也可以）；管理員代打、靈魂、診斷身分 403。
- 順序：身分 → 能不能建 → 當下驗證（打開了本人驗證的帳號；403 `AUTH_STEP_UP_REQUIRED`）→ 拿登記鎖（別人正在清 HOME 時要等，最長 60 秒）再看一次 → 建 → 清 HOME → 寫入。清 HOME 或寫入失敗會收回那個空資料夾。
- 錯誤：
  - 422 `VALIDATION_ERROR` `reason=new_folder_name`：只收英文字母、數字、`-`、`_`，第一個字是字母或數字，最多 64 字，保留名稱不收（`isolation_policy.is_skill_segment`）；沒帶 `name` 或 `folder` 是一般的 422。
  - 409 `PROJECT_FOLDER_EXISTS`（1316）：專用空間裡已經有同名的（只差大小寫、連結、檔案都算），沒有動到它。409 `PROJECT_FOLDER_TAKEN`：資料夾已經不在，但登記裡還有專案綁著這個名稱（原本的專案改到電腦上時帶 `reason=left_for_computer`）；上一位主人是別人不擋這條路（資料夾是剛建的）；資料夾還在時先回 `PROJECT_FOLDER_EXISTS`。
  - 409 `PROJECT_FOLDER_NOT_CREATED`（1317），`reason`：`switched_off`、`no_space`、`space_not_writable`、`space_full`、`make_failed`。
  - 503 `PROJECT_HOME_NOT_CLEARED`：執行器不可用或清不掉同名舊專案的 HOME，和登記時的原因一樣。
- `GET /v1/ui/settings/workspace` 多 `new_folder: {available, reason}`：不建東西就看得出來的三種原因（`switched_off`、`no_space`、`space_not_writable`），和按下去會回的是同一段判斷。舊後端沒有這一欄，新前端當成不能建、照舊填路徑。這個端點補上回應模型 `WorkspaceView`。
- 開關是 `relaxations.new_project_folder`（見「放寬類的開關」）。

## 工作區設定多一欄專用空間的位置（2026-12-17）

- `GET /v1/ui/settings/workspace` 多 `project_space`：登記專用空間的專案時要寫的位置（工作區根加 `touka-projects`，正斜線）；沒有專用空間、照工作區根的寫法對不到專用空間，或那個寫法的路上有連結（登記一定被拒）時是 null。其他欄位不變，舊前端不用改。

## 從網頁下載專用空間的專案（2026-11-25，ADR-0332 PR B）

- `GET /v1/ui/projects/{id}/download`（也有 `/ui/...`）回 `application/zip`（`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`），送完就刪暫存檔、不支援續傳。只有專案的主人（人類本人）能下載；沒有主人的舊專案只給人類管理員；其他人（含非主人的管理員、管理員代打、靈魂、診斷身分）403。
- 錯誤：沒有根目錄 404 `SESSION_NOT_FOUND`；不在專用空間 422 `VALIDATION_ERROR` `reason=not_dedicated_space`；結構層被拒 422 照它的原因（同登記）；資料夾不在 422 `PROJECT_FOLDER_MISSING`；根目錄檢查不過 422 照它的原因（`outside_workspace`／`protected_location`／`scan_limit`，同登記）；登記裡還有別的專案綁著同一個資料夾 409 `PROJECT_FOLDER_TAKEN`；git 的問題 422 `reason` 是 `no_git`／`git_is_link`／`git_not_folder`／`no_index`（含 git 還沒追蹤任何檔案）／`index_unsupported`／`index_invalid`，途中變成連結是 `project_linked`、遇到代理人資料夾是 `protected_location`；超過上限 413 `REQUEST_TOO_LARGE` `reason` 是 `index_too_large`／`too_many_files`／`too_large`／`walk_too_large`；同時只做一個，忙時 429 `PROJECT_DOWNLOAD_BUSY`（1228）。
- zip 只放 `.git/index` 上的檔案（現在磁碟上的內容），在 `<專案資料夾>/` 底下；略過的（`.git`、解壓後會讓資料夾變成 repository 的〔名為 `HEAD` 的檔案、`.hg` 等版本控制的資料夾與 checkout 檔〕、Windows 不能用的名稱、雙向控制字元、捷徑類檔案、`.env`、不是 UTF-8、太長或太深、大小寫重複、連結、子模組、硬連結、不是一般檔案、不見了、讀不到）寫進 zip 根的 `TOUKA_DOWNLOAD_REPORT.txt`（每個原因只列前 1,000 個），沒有略過就沒有報告。zip 裡的檔案權限只留 `rwxr-xr-x` 以內。上限與規則見 ADR-0332 決定 9。

## 專用空間的專案在執行器裡跑（2026-11-25，ADR-0332）

- 專用空間是 compose 的 named volume `touka-projects`，proxy 與執行器都掛在 `/app/workspace/touka-projects`；位置只從部署設定 `TOUKA_PROJECTS_DIR` 來（`profiles.configured_projects_root`），和工作區設定脫鉤。執行器由 `--project-root` 帶入、另外驗；READY 多一個 `project_root`（沒給或驗不過是 null，這時 kind `project` 一律拒絕，其他 kind 照常）。
- 第一層的每個資料夾是一個專案。綁這種專案的對話，終端與互審的驗證指令只在執行器裡跑（kind `project`）：工作目錄是專案根，讀寫只有這個專案與它自己的 HOME／TMP（`state/project/<名稱>`，依專案分），看不到個人空間與其他專案。有人在場時是 `executor`；沒人在場是 `none`（`project_unattended`），照舊交給沒人在場的拒絕。「有人在場」看這一輪請求者最後一次操作：滿 1 小時沒操作就是 `none`，模型看到 `presence_lapsed`（ADR-0366）；例外是主人離開前開了離開許可，那個專案的終端指令照樣是 `executor`，但每一條都要審查員照許可放行（ADR-0374）；執行當下再看一次，政策放行之後才降級的（審查員想的時候到點）也不跑，不沿用政策當下的層級。
- 檢查沒過（錨點本身、第二層以下、不安全的名稱、路上有連結、這個部署沒有專用空間卻用了這個名稱、執行器不可用、READY 的 `project_root` 是 null 或不同、掃描沒過）一律拒絕：任何模式都是 DENY、不跳卡、不降級；給模型的訊息分暫時（可以稍後再試）與永久。互審的驗證指令回 `NO_ISOLATED_ENVIRONMENT`。新原因碼（畫面文字，不在 `errors.json`）：`project_space_root`、`project_not_top_level`、`project_name_unsafe`、`project_linked`、`project_space_unavailable`、`executor_no_project_root`、`executor_project_root_mismatch`、`project_unattended`。判定本身出錯（`isolation_check_failed`，暫時的）也直接拒絕。執行器的讀寫根不能用 `touka-projects` 這個名稱（設定問題 `roots`，那個位置只經 `--project-root` 驗過才服務）。
- `POST /v1/ui/projects/save` 在專用空間多幾條規則，順序是權限（拿到登記鎖之後再查一次）→ 根目錄檢查 → 結構 → 工作區寫法 → 資料夾存在 → 重複 → 上一位主人 → 清 HOME → 寫入：
  - 被拒的形狀、寫法不對：422 `VALIDATION_ERROR`，`detail.reason` 是上面五個結構原因之一或 `project_path_form`；
  - 資料夾還不存在：422 `PROJECT_FOLDER_MISSING`；
  - 同一個資料夾已是別的專案（比解析出的資料夾名稱、不分大小寫，所有身分都一樣），或別的專案改到使用者電腦上之前就在那裡（ADR-0378；`reason=left_for_computer`，清單上看不出來，那個專案改到別處或刪掉才放開）：409 `PROJECT_FOLDER_TAKEN`；只差大小寫的是另一個資料夾，改指過去照樣先清；
  - 上一個用這個資料夾的專案是別人的（刪掉了、改用別的資料夾、清空自己的資料、帳號刪掉；2026-12-30）：409 `PROJECT_FOLDER_TAKEN`，`reason=left_by_someone_else`，不說是誰。上一位主人自己照舊可以；人類管理員可以登記，或編輯別人的專案把資料夾改成它（之後就算那個人的）。沒有記錄的照舊（更新前就刪掉專案或改用別的資料夾的、在容器裡改過名稱的）；專用空間以外不看；
  - 第一次綁定（新列或改指到另一個資料夾）先清那個資料夾的 HOME，清不掉：503 `PROJECT_HOME_NOT_CLEARED`，不寫入。`detail.reason` 是清除的原因：多半是暫時的；`protected_location`、`scan_limit`（掃描不過）與 `executor_no_project_root`、`executor_project_root_mismatch`（執行器設定不對）要人處理，專案頁說原因。READY 的專案根不對時不送 START。
  `DELETE /v1/ui/projects/{id}`、刪使用者與自己清資料之後盡力清 HOME，失敗只記 log；拿到登記鎖時已經有別的專案登記了同一個資料夾就不清。專用空間以外的專案完全照舊。
- 列檔：沒有 proxy 的 `core_list`（專案工具）與 `GET /v1/ui/projects/{id}/files` 都不跟隨連結、代理人資料夾剪掉；檔案清單頁連指向根裡的連結也不列，根在專用空間被拒的形狀（錨點本身、第二層以下、路上有連結）回 403，根是專用空間掛在別處的那一份時清單是空的。回應形狀不變（2026-12-30 起專用空間那一個節點多 `other_projects`，見下一條）。
- 登記在專用空間上層（例如整個工作區）或專用空間本身的專案（2026-12-30）：碰不到裡面任何一個專案。檔案工具直接指定時回 `error_class=permission_denied`，`suggestion` 請靈魂找使用者把那個資料夾登記成自己的專案；`list` 把那個資料夾列成一行並寫明裡面是其他專案，`find`、`grep` 略過並在結果後面說。`GET /v1/ui/projects/{id}/files` 那個節點是 `type=directory`、`children=[]`、`other_projects=true`（其他節點沒有這一欄）；`/file-text`、`/image` 照不能看的檔案回；`/git/diff` 回 409 `PROJECT_GIT_UNSUPPORTED`，`reason=git_other_projects`，`git` 工具的 diff（含看暫存區的 `staged`）同一個原因；`/git` 的狀態不列裡面的檔（暫存區與 HEAD 記得的也不列，`counts` 不算）並標 `approximate`；規則檔不載入，`/reviewer-rules/import` 照讀不到回。登記在上層的，指令每條都只有人能核准：有執行器的部署原因是 `project_not_in_executor`，用本機 Landlock 的是 `contains_project_space`；登記工作區根本身的，用本機 Landlock 時原因是 `protected_location`，核准後兩種部署都是 `fallback: direct`。專用空間本身的指令照舊一律拒絕。登記的規則不變。
- 資料夾在使用者電腦上的專案（2026-12-24，ADR-0378）：`GET /v1/ui/projects/{id}/files`、`/file-text`、`/image`、`/download`、`/git*`、`/reviewer-rules/import` 與設形象來源都回 409 `PROJECT_ON_COMPUTER`（先查權限，看不到專案的人照舊 403）。`POST /v1/ui/projects/save` 把資料夾存成空的回 422 `VALIDATION_ERROR` `reason=folder_required`；已經在電腦上的，`root_path` 留空就只改名稱和說明。靈魂的工具（終端、git、`scope=project` 的檔案動詞、看板互審）回的 `reason` 是 `project_on_computer`；查不到在哪裡時是 `project_place_unread`，可以稍後再試。
- 改專案的資料夾在哪裡（2026-12-24，ADR-0378 W1b-2）：
  - `GET /v1/ui/projects/{id}/place`：只有專案主人。看不到這個專案的人、專案不存在：403，沒有 `reason`；看得到但不是主人的（管理員、共用靈魂的人）：403，`reason` 是 `not_your_project` 或 `project_has_no_owner`；讀不到是 500 `SYSTEM_ERROR` `reason=place_unknown`，稍後再試。回 `{where: "touka"|"computer", chosen, folders: [{key, name}], main, touka_root, seen}`；`where` 是 `computer` 而 `chosen=false` 是要重新選（在 Touka 裡一律是 `false`），`touka_root` 是在 Touka 裡的位置（現在在電腦上時是原本的位置；存 Touka 裡的位置要從這裡填，和 `seen` 是同一次讀到的，專案清單可能是舊的；被降級的主人不一定能改回那裡，工作區外是 422 `outside_workspace`），`seen` 是比對碼。現在在 Touka 裡、而且專案主人是管理員時多一欄 `leaving: {no_download, avatar_of}`，給畫面在改到電腦上之前先說：`no_download` 是 `{code, reason}` 時，和 `GET /projects/{id}/download` 會回的一樣（查的時候出錯是 `SYSTEM_ERROR`，代表查不出來）；`null` 是沒有看到不能下載的原因，但檔案數、大小、走訪的上限要打包時才知道，按下載還是可能回 413。`avatar_of` 是他把這個專案設成形象來源、而且資料夾現在用得了的靈魂。
  - `POST /v1/ui/projects/save` 多一個選填的 `place: {seen, to: "touka"|"computer", folders, main}`。`to` 是 `computer` 時 `root_path` 要空、`touka` 時要有而且不帶 `folders`，不然 422。`folders` 是指紋，不收名稱和路徑，最多 8 個。專案主人存檔一律帶它（`seen` 來自上面那個端點，新專案是 `null`），不然在 Touka 裡換資料夾時擋不住舊分頁；別的管理員、沒有主人的專案不帶，帶了是 403，只能改名稱、說明與 Touka 裡的資料夾。
  - 不帶 `place` 時和以前一樣，但不能把選過電腦上資料夾的專案改回 Touka 裡：409 `PROJECT_PLACE_CHANGED`（1315）。`seen` 對不起來、等待時被別人改過或刪掉也是它，請重新整理。
  - 多出電腦上的資料夾：專案主人不是管理員回 403 `AUTH_ADMIN_REQUIRED`，沒配對回 `LOCAL_HELPER_NOT_PAIRED` 那幾個錯誤，從 Touka 指過去或新專案卻一個都沒選是 422 `reason=folder_required`，小幫手沒開著那個資料夾回 `LOCAL_HELPER_FOLDER_NOT_LISTED`（小幫手離線或還沒回報時 `reason=folders_unknown`，等一下再試就好）。
  - `GET /v1/ui/projects/list`、`/{id}/overview` 的專案多 `on_computer`（清單讀不到有哪些在電腦上時，有資料夾的專案沒有這一欄，不要當成在 Touka 裡）；在電腦上的另外有 `owned_by`（`you`／`someone_else`／`nobody`，由伺服器比帳號，管理員看別人的也是 `someone_else`）；`computer_folders`（`{key, name}`，`key` 和開放名單的 `id` 同一個指紋）只有主人自己看得到：空的是還沒選過，沒有這一欄是現在讀不到。
  - 存專案與刪專案的回應多 `still_stopping`（電腦上還沒確認停下來的程式數）與 `unseen`（看不到小幫手在跑什麼，可能還沒停）；沒有少掉電腦上的資料夾時是 `0`、`false`。
  - `POST /v1/ui/sessions/{id}` 把對話搬進電腦上的專案：不是專案主人 403 `AUTH_PERMISSION_DENIED` `reason=not_your_project`（沒有主人的專案是 `project_has_no_owner`），不是自己的對話 `not_your_conversation`，沒有記主人的對話（很早以前開的，或 Touka 自己開的）`conversation_has_no_owner`；讀不到專案在哪裡是 500 `SYSTEM_ERROR` `reason=place_unknown`。
  - 靈魂能用哪些電腦資料夾：專案的對話是專案選的加上自己被挑到的，其他對話只有自己被挑到的。當下查不到時工具回 `reason=folder_unclear`，可以稍後再試，不算使用者拒絕。列工具與附 `<local_folders>` 共用一次查詢，查不到時先等一下（最多約 1.4 秒）；還是查不到就照舊列出，呼叫時再查（2026-12-27）。

## 刪掉的靈魂的封存與個人空間不給同名的新靈魂（2026-11-21，ADR-0328）

- `POST /v1/souls`、`POST /v1/souls/{soul_id}`（用編輯建立新資料夾）：名字不屬於任何代理人時，最後一步把殘留的 `legacy/<名字>` 搬到 `data/retired/legacy/<毫秒時間>-<名字>`、刪掉殘留的 `personal_drive/<名字>`（根是連結只刪連結）。封存是連結、搬不走或刪不掉回 500 `SOUL_VAULT_ERROR`，什麼都不建（前面清掉的排程、機器人、身分設定、統計、對話是舊的，不復原）。
- 刪除靈魂、自訂模型的建立／改名／刪除不變。沒有新端點、新錯誤碼。

## 刪掉的代理人的舊對話不給同名的新代理人（2026-11-21，ADR-0326 PR 3a）

- `GET /v1/ui/sessions` 讀不到資料庫時回 500 `SESSION_SAVE_FAILED`，不回空清單（2026-12-30）：空清單會讓側欄的對話整批不見，回錯誤時畫面留著原本的。
- 對話多一個欄位 `former_agent_id`（`GET /v1/ui/sessions`、`GET /v1/ui/sessions/{id}`、快照的 `SessionDocument`）：解除綁定時綁的是誰；只能看，存檔帶了也不收。
- `DELETE /v1/souls/{soul_id}`：取消註冊之後、鎖內解除還綁著它的舊對話（自己的心跳、SNS 頻道刪掉）。名字還有人用（刪除沒做完）或任何錯誤，`skipped` 多一個 `"sessions"`，刪除照樣成功。正常流程下刪除前的重置已經刪光它的對話。
- `POST /v1/souls`、`POST /v1/souls/{soul_id}`（用編輯建立新資料夾）：名字不屬於任何代理人時，統計之後解除綁定；失敗回 500 `SESSION_SAVE_FAILED`，什麼都不建。
- `POST /v1/ui/custom_models/{id}`（新建）、`POST /v1/ui/custom_models/{id}/rename`（新名字）：名字（人類帳號不算）不屬於任何代理人時解除綁定；失敗回 500 `SESSION_SAVE_FAILED`，不建立、不改名。`DELETE /v1/ui/custom_models/{id}`：刪掉之後解除綁定，失敗只記警告，回應不變。
- 解除綁定的對話：`agent_id`、`is_home`、`home_for_agent` 清空，只剩 `owner_user_id` 那位人類與管理員看得到；繼續聊時照既有規則改綁到送出時選的模型（要看得到這段對話、目標是靈魂時要能驅動它）。
- 沒有新端點、新錯誤碼。

## 刪掉的靈魂的 SNS 機器人不給同名的新靈魂（2026-11-21，ADR-0326 PR 2）

- `DELETE /v1/souls/{soul_id}`：放開鎖之後，綁著這個名字（兩種寫法、舊格式）的機器人在 `bots.json` 設 `enabled: false`（token 不動），正在跑的停掉，其他機器人不停、不重啟。設定讀不出來或寫不進去照常成功，`skipped` 多一個 `"bots"`；排程沒清成（名字還有人用、連不上、逾時）也多一個 `"schedules"`（PR 1 時只記警告）。回應最多約 25 秒。
- `POST /v1/souls` 與 `POST /v1/souls/{soul_id}`（用編輯建立新資料夾）：名字不屬於任何代理人時，排程之後同樣停用；`bots.json` 讀不出來或寫不進去回 500 `SYSTEM_ERROR`，什麼都不建。
- SNS：被停用（或整批重載換掉）的機器人轉來的訊息，閘道一律回 `SESSION_SCOPE_MISMATCH`（外人看到「內部錯誤」）；排隊中的輪到時再查一次，同樣拒絕（2026-12-25）。
- `GET`／`POST /v1/bots`：讀不出 `bots.json` 時照 §1.6 的規則拒絕，不當成沒有機器人；讀改寫和停用共用一把程序內鎖。存檔的整批重載每個舊機器人最多等 10 秒，舊機器人一開始就不再轉訊息。
- 沒有新端點、新錯誤碼；OpenAPI 只有 `DELETE /v1/souls/{soul_id}` 的說明文字改變。

## SNS 外人只叫得到機器人擁有者的靈魂；拿掉 Telegram `/switch`（2026-11-21，ADR-0327）

- Telegram 只剩 `/start`；打 `/switch` 沒有反應，訊息一律用機器人綁的靈魂。
- SNS 的「@名字」群聊：成員要是機器人綁的靈魂，或機器人唯一的人類擁有者也擁有的靈魂（`utils/sns_reach.sns_may_reach`，和不加 @ 轉給別的靈魂同一條規則）。有一位不行整輪不派發，串流內回「群聊只限這個機器人的擁有者的靈魂。」（讀不到使用者清單也是這句）。名字要在群聊白名單裡才進群聊（2026-12-25，見下）。
- `PipelineContext.sns_soul`：SNS 閘道寫入機器人綁的靈魂（正式化過的編號）。群聊沒有呼叫者身分時照它檢查；有身分時不讀。沒有身分也沒有 `sns_soul` 的群聊不派發，回「群聊需要身分，這一輪不派發。」
- HTTP 端點、有身分的群聊（網頁、IDE、心跳）不變；沒有新端點、新錯誤碼，OpenAPI 不變。

### 社群機器人的修訂（2026-12-25，ADR-0327，大審查第 6 批）

沒有新端點、新錯誤碼、新設定，OpenAPI 不變。

- 由誰回答（`sns_gateway._route`）：點到群聊白名單裡的名字才進群聊（`utils/sns_address.group_mentions_only`；信箱、`<@編號>`、`@everyone`、不在白名單的名字都不算；一則訊息同一個靈魂只算第一次，其他的 `@` 換成全形）。沒有點名才找名字（先拿掉信箱與網址），叫到的不是靈魂、是別人的靈魂或查不出來時，由機器人綁的靈魂回答。只有機器人停用、綁的查不到或不是靈魂才回 `SESSION_SCOPE_MISMATCH`。
- 機器人不回別的機器人（Discord 含 webhook；Telegram 帶 `sender_chat` 的照樣回），也不回 Telegram 自動轉進討論群的頻道貼文（`is_automatic_forward`）。
- 一次一則（`services/reply_in_flight.in_turn`）：先排同一個人，再排同一段對話，照抵達順序。Telegram 套件改成同時交出多則（`concurrent_updates`，最多 256 則），先後和 Discord 一樣由這裡排。同一個人排超過 `TURN_WAIT_SECONDS`（300 秒）的不接，閘道丟現有的 `SESSION_TURN_RUNNING`；對話那一隊，Discord 超過 300 秒就不等了、照做，Telegram 一直等（`patient`）。輪到時由誰回答和剛才不同就丟 `SESSION_SCOPE_MISMATCH`。兩種外人都只看到「內部錯誤，請稍後再試」。
- 同時最多回四則（`sns_gateway.MAX_REPLIES_AT_ONCE`）：輪到自己之後才拿名額，照「平台＋機器人綁的靈魂」算（重新載入設定後，舊機器人還沒回完的照算），單人和群聊都算；滿了一直等，不因為滿了就丟掉（同一個人在同一段對話後面的幾則，仍照上一條最多等 300 秒）。閘道認不出誰有 Touka 帳號，所有發言者都算。
- 送出（`BaseSNSAdapter.send_parts`、`utils/sns_split.split_message`）：太長的切成最多 10 段照順序送（Discord 2,000、Telegram 4,096，用 UTF-16 算）；再長就停在那裡、最後一段寫明。全部送到而且沒有省略，`send_message` 才回 `True`。送到一半機器人停用時，回覆（`is_reply`）照樣送完，靈魂主動發的停在那裡。新的平台只要寫 `_send_text` 與 `max_chars`。
- `send_message` 工具（與舊名 `sns_control`）只用說話的靈魂自己的機器人。失敗的 `error_class`：沒有靈魂身分 `permission_denied`；平台不認得、內容或頻道空白、Discord 頻道不是數字 `validation_error`；自己沒有機器人在跑 `resource_not_found`（請使用者到設定頁加一台或打開）；沒送完 `upstream_error`，另帶 `sent_parts`、`total_parts`（不要整則重送）。成功的文字照舊以「✅ Successfully」開頭，後面寫分成幾段、有沒有省略。
- 啟動：`bots.json` 寫壞的那一筆略過並記警告，其他照常；金鑰整把相同的第二台不啟動並記警告（綁同一個靈魂的不記）。連不上隔 5、10、20 秒再試，最多隔 300 秒；金鑰錯或 Discord 沒開權限的不再試，要改好設定再存檔。
- 查有沒有工作在跑（`active_work`）的 `sns_replies`：排隊中、還在準備的與群聊也算。`waiting` 是等這一輪收尾才開跑、和輪到了正在重查的心跳（ADR-0393），也算進 `total`。

## 刪掉的靈魂留下的東西不給同名的新靈魂（2026-11-20，ADR-0326 PR 1）

- `DELETE /v1/souls/{soul_id}`：
  - 鎖內刪看板之後刪統計（`data/stats/<id>`）；刪不掉（含意料外的例外）照常成功，`skipped` 多一個 `"stats"`。
  - 取消註冊的 `identity_override` 那步刪兩種寫法（`<id>`、`ToukaSoul<id>`）的覆寫，鎖內從磁碟重讀；讀不出來或寫不進去就列進 `failed_steps`，回 500 `SOUL_UNREGISTER_INCOMPLETE`（以前寫不進去也回成功）。
  - 放開鎖之後、回應之前刪這個名字兩種寫法的心跳排程（名字又屬於某個代理人時不刪），最多 15 秒；連不上、逾時或其他錯誤只記警告，回應不變（PR 2 起這些情況 `skipped` 多一個 `"schedules"`）。
- `POST /v1/souls` 與 `POST /v1/souls/{soul_id}`（用編輯建立新資料夾）：所有拒絕檢查之後、名字不屬於任何代理人時，先清這個名字的心跳排程、身分覆寫、統計，再清看板（ADR-0325）。心跳位址設定了卻連不上、結果不明或寫錯時，回排程橋的錯誤（例如 502 `HEARTBEAT_UPSTREAM_FAILED`），什麼都不建；身分覆寫或統計清不掉回 500 `SYSTEM_ERROR`。沒設心跳位址時不檢查排程。
- `POST /v1/souls/{soul_id}` 建立新資料夾或轉換既有資料夾：和人類帳號同名回 422 `VALIDATION_ERROR`、和有 `config.json` 的自訂模型同名回 409 `MODEL_ALREADY_EXISTS`（和 `POST /v1/souls` 一樣）。建立新資料夾時名字還在某人的擁有清單或模型清單裡，算修復既有靈魂，排程、身分覆寫、統計、看板都不清。
- `POST /v1/identity`：畫面上看不到的舊覆寫在寫入鎖內從磁碟讀（不讀快取），剛被刪除靈魂清掉的不會寫回；格式不對的舊覆寫略過。回應不變。
- 參數、成功回應形狀不變；OpenAPI 只有說明文字改變：`POST /v1/identity` 多一行、`DELETE /v1/souls/{soul_id}` 的清除範圍。

## 子代理的結果講清楚（2026-11-16，ADR-0318 PR 1）

- 子代理撞到模型錯誤一律 `status="FAILED"`，`result_summary` 寫「模型錯誤（種類）：子代理沒有做完」，種類是 `retry.KNOWN_ERROR_TYPES` 裡的固定名稱（表外的寫 `unknown`），不放廠商原文；網頁、心跳、IDE 派的都一樣（以前網頁派的寫 `UiGenerationStopped`，心跳與 IDE 派的算 DONE）。
- 逾時（整個子代理，含 SubagentStart hook 與組裝）是 FAILED，寫「逾時：…已中止」並附「已做到的部分」；模型錯誤之前寫下的文字也一樣附上。
- `result_summary` 太長時保留結尾 4000 字、開頭標「…（前段過長已省略）」；子代理的文字不夾工具日誌行。
- 太長時結果多一欄 `full_output`（2026-12-17，ADR-0359）：`output_id`、`total_chars`、`note`；沒超過就沒有這一欄。`await_dispatch_result` 的文字結果多一行 `Full output: …`。群組的集中在 `results` 前面的 `full_outputs`（`result` 第幾個、`task_id`、`output_id`、`total_chars`、`note`；沒有就是空清單），各個結果裡沒有。等它做完與群組的，接下來 2 小時在 `<continuity>` 的「最近結束」也列編號（無痕、IDE、SNS 不列）。靈魂用唯讀工具 `read_subagent_output(output_id, offset=0)` 讀：回 `preview`（這一段文字）、`offset`、`next_offset`（讀完是 null）、`total_chars`；不存在、過期或是別的靈魂的，都是 `resource_not_found`；`offset` 超過結尾是 `validation_error`。三種模式都不問人；勾了派工工具就一起帶上，子代理沒有。一般對話留 7 天，無痕只在記憶體。
- `dispatch_subagent_group`：`completed` 只算跑完且回報 done，新增 `partial`（回報 partial 或沒附回報塊），`failed` 含自己回報 failed；訊息寫三種數量。同步 `dispatch_subagent` 的訊息寫「已結束：完成／部分完成或未確認／失敗」。
- SubagentStop hook 的 `last_assistant_message`：逾時、模型失敗或被停（PR 2）時是已做到的部分，其他失敗仍是空字串。
- 端點、請求／回應 schema 與 OpenAPI 不變；沒有新錯誤碼。
- PR 2（2026-11-17）：主代理那段對話被按停止，子代理（同步、背景、一次派多個）跟著停，結果 `status="CANCELLED"`、附已做到的部分；group 回覆多 `cancelled`。停止以整段對話計（較早派出、還在背景跑的也會停）。
- PR 2：`dispatch_subagent` 的憑證等候逾時不作廢，再等就接著等，拿到結果才移除；沒人來拿的，交回之後 30 分鐘清掉，還沒交回的 12 小時（ADR-0391）；`POST /v1/internal/dispatch/callback` 拒絕這種站內憑證（401 `AUTH_INVALID_TOKEN`，和沒登記的一樣）。外部派工的憑證照舊。
- PR 2：`<continuity>` 在有子代理還在跑時多一行「這段對話派出、還在跑的子代理」（標籤經 `safe_ref`，最多 5 個）；沒有就不加。
- PR 4（2026-11-17）：經過核准才執行的工具，結果多一行「誰核准」（人在核准卡按的，或 Auto 審查員放行）；JSON 結果改加 `approval` 鍵。審查員轉人的理由（單行、中和、最多 300 字）也交給模型。核准被拒時多 `reason=approval_cancelled`（卡片被關或這一輪被停止）；找不到待審算取消、不算拒絕；這一輪被停止時待審的卡收成已取消，`tool_approval_resolved` 的 `decision` 是 `cancelled`。
- 修訂（2026-12-16）：按停止（`POST /v1/ui/sessions/{id}/stop`）之後，還沒開始的工具一律不開始，不管是誰放行的；工具結果是 `permission_denied`、`reason=stopped_by_user`，沒有 `tool_start`。正在啟動的 `execute_command`（含 `background`、舊核准視窗）不啟動或立刻收掉；`git_write` 停在下一步之前並還原暫存區；`request_review` 的驗證指令會被殺、卡會收掉，不送審、不計次數。安裝技能、部署能力的申請會收掉，之後按核准回 404 `TERMINAL_APPROVAL_NOT_FOUND`（最多晚 0.5 秒，這之間按的核准回成功但工具不做）。已經停止時不跑 PreToolUse、PermissionRequest hook、不跳卡；等人按的卡在這一輪被取代或收掉時也會收成已取消。已經開始的其他工具照舊做完。端點與 schema 不變。

## 系統說明保留、模式與核准說明（2026-11-16，ADR-0316）

- 套用靈魂設定不再蓋掉系統自己加的說明：流程入口記下用戶端原本的每一則 system（`ctx["client_system"]`），`apply_soul_to_request(request, identity, client_system=...)` 只對用戶端原本的內容照舊依字母判斷，其餘原樣接在 `<persona>` 後面。靈魂層、群聊、心跳三個呼叫點都傳；沒傳時照舊。專案名稱與路徑進 `<project_context>` 前跳脫系統標籤字元。
- 新區塊 `<approval_context>`：這一輪有列工具就由 ToolLayer 注入，寫模式、有沒有人在場、需要核准的動作會怎樣（模式照 `normalize_auth_mode`；YOLO 另寫串接指令不會自動跑；開關開著、有人在場的網頁那一輪，Auto 多寫執行器裡簡單的只看不改指令直接跑，ADR-0371，YOLO 改寫哪些串接在執行器裡直接跑、其他怎麼拆，ADR-0379；隔離層級是 `landlock` 時 YOLO 照舊寫不會自動跑；綁了一般專案、有設執行器時每一條指令都要人按，兩種都不寫）。2026-12-31 起另接這一輪的限制（`services/turn_limits.py`）：沒人在場的 Auto 哪些工具一定被拒、人離開後會怎樣、審查員什麼時候不再審、哪些指令一定要人按、花費上限。同一段對話裡不變，歸 `STABLE_SYSTEM_TAGS`（歸會變組會讓 Claude 多切一個快取斷點）。`<validation_protocol>` 不再寫模式，只留自我驗證的規矩；`<harness_context>` 的 "Tools and approval" 指向新區塊，`send_message` 寫成 Discord／Telegram 通知。
- 新區塊 `<execution_environment>`（ADR-0388，2026-12-29）：`execute_command` 在執行器裡有哪些程式、套件怎麼裝、3 天的預設；2026-12-31 起多寫不能等人打字、沒有 pytest、使用者的瀏覽器連不到這裡的網頁、哪些埠不能用；寫明在使用者電腦上跑程式的工具沒有這些。內容固定，歸 `STABLE_SYSTEM_TAGS`。ToolLayer 在三個條件都成立時注入：伺服器這一輪列出 `execute_command`（用戶端自帶的同名工具不算）、隔離層級是 `executor`、專案不在使用者的電腦上；子代理、無痕同一套條件，心跳多一個：綁了專案、有設執行器時不注入（看 `files_place`，沒人在場不能在專案裡跑指令，ADR-0393；2026-12-31 起一般專案也算）。
- 新區塊 `<skill_files>`（ADR-0389，2026-12-29）：這段對話開著、這個靈魂能用的技能，各自的資料夾位置與附檔清單（每個最多 50 個，檔名用允許名單，連結不列不跟）。歸 `STABLE_SYSTEM_TAGS`，由 ToolLayer 放在 `<execution_environment>` 後面。一個附檔都沒有就不出現。說法照這一輪指令讀不讀得到（`files_place`）：執行器、和 Touka 同一台、打不開（只說有幾個檔，不給位置）；專案在專用空間，而執行器用不了、沒掛那個空間、位置不對，或心跳綁了專案（沒有人在場，ADR-0393）時，指令一律拒絕，也算打不開。給過位置的資料夾，這一輪讀裡面的檔算只看不改（下面 `relaxations.readonly_commands`，ADR-0394，2026-12-30）；執行器那一段另外教靈魂：Auto、YOLO 而且指令能隔離執行時，要跑腳本就先把附檔複製到專案（沒有綁專案的對話是靈魂自己的空間）的 `skill-copies/<id>/` 一次（那一次由人按），之後從那裡跑。
- 新區塊 `<own_notes>`（ADR-0402，2027-01-01，開關預設關）：靈魂記下的事整理成的兩份短檔，由 `inject_mainline` 放在 `<soul_prelude>` 後面，歸 `STABLE_SYSTEM_TAGS`。主人親口說的「稱呼與相處」在歷史資料的界線外面，其他在 `source="own_notes"` 的界線裡，兩邊的區塊標籤都先中和。分不出是誰、在別人的對話裡、群聊、SNS 時內容是固定的一句「這裡看不到你的筆記，被問到就這樣說。」；讀不到而手上沒有上一份時是另一句。詳見「滑動視窗」的「眼前的筆記」。
- 沒人在場被擋時（需要核准但沒有通道、只有人能核准、Auto 轉人、心跳危險指令沒有 ToukaUI），結構化錯誤的 `suggestion` 改成依情境：子代理寫進回報交給主代理，其他沒人在場寫進回覆或看板，有人在場（YOLO 串接指令）請使用者決定；ADR-0379 的條件都符合、只是寫法不收的，改說怎麼拆（`prompt_blocks.YOLO_CHAIN_RULE`，和 `<approval_context>` 同一段）。`error_class`、`reason` 與拒絕本身不變。這一輪超過 1 小時沒操作時（ADR-0366），需要核准的動作一律回 `reason: presence_lapsed`（`approval_flow.presence_lapsed_error`，不是「使用者拒絕」），終端也不落到舊通道；用在場標準送審、審查員放行、執行前已降級的動作也是（不分工具：終端、`git_write`、派子代理、刪檔、MCP 都算）。
- 端點、請求／回應 schema 與 OpenAPI 不變；沒有新錯誤碼。
- PR 2：`dispatch_subagent` 在這一輪沒列 `mission_tools` 時等子代理做完才回，回覆帶 `result`（和 group 的每項同形）與 `dispatch_mode="in-process-sync"`、沒有 `callback_token`；有列或沒有工具清單時照舊回憑證（2026-12-06 起綁專案、可寫的子代理一律等它做完，見上方子代理指令那段，ADR-0341 修訂）。`await_dispatch_result` 的逾時與憑證不明訊息改寫（寫明停止條件）；看板每格多 `[狀態]`，`<mission_awareness>` 卡住或失敗的附原因。

- `<project_context>`（2026-12-31）：檔案工具這一輪用不了這個資料夾時（連結、受保護的位置、工作區外），不再寫「可以讀寫」和路徑，改寫原因與該怎麼辦（和工具拒絕時同一組話，`project_root_gate.root_refusal`；還沒查完不算）；在 `touka-projects` 裡但位置或名字不對時，寫指令和 git 會被拒絕、檔案工具照常。一般專案、有設執行器時多寫指令不從這裡開始、每一條都要人按；心跳改寫沒有人在場、不能跑指令。
- `local_files` 在人離開後（ADR-0366）被拒絕時，`reason` 從 `local_files_unavailable` 改成 `presence_lapsed`，說明是人離開了，不是小幫手沒開。

## 請求帶的專案要核對（2026-11-16，ADR-0304 補記）

- `/messages`、`/chat/completions`（含 `/v1`）的 `project_id`：呼叫者看得到（專案主人、管理員或除錯身分；沒主人的舊專案看對話歸屬）才帶專案說明；看不到、不存在或核對出錯，這次不帶，對話照常、不回錯誤。`X-Agent-ID` 代打時照靈魂身分判斷（非管理員代打會拿掉自己的專案，管理員代打照舊）。
- 專案自己的 `AGENTS.md`（ADR-0363 PR 4）：開口的人就是專案主人、不是群聊時（心跳：對話主人就是專案主人、而且還擁有這個靈魂時，重新觸發還要是他按的，ADR-0393），專案根那份放進 `<project_context>` 裡的 `<project_rules>`；`read`、`edit`、`write`、`insert`（`scope=project`）讀寫到子資料夾時，那裡的 `<project_rules>` 接在工具結果後面（結構化結果是 `project_rules` 鍵），每則回覆每個資料夾一次。
- 佔位編號 `default`（心跳建家綁的）不是專案：聊天請求不帶、檔案工具不用；`POST /v1/ui/projects/save`、`DELETE /v1/ui/projects/default` 回 403（`AUTH_PERMISSION_DENIED`，含管理員）。
- 回應 schema 與 OpenAPI 不變；沒有新錯誤碼。

## 本機小幫手（2026-11-10，ADR-0312）

- 人類管理員用（admin 代打不算）：`POST /v1/local-bridge/pairing` 產生或換新配對碼，明文只回一次；`DELETE /v1/local-bridge/pairing` 解除；`GET /v1/local-bridge/status` 看狀態。寫入另查 CSRF Origin。
- 小幫手用（標頭 `X-Touka-Local-Token`，只代表這條通道，不轉成身分）：`POST /v1/local-bridge/poll` 最多等 5 秒，回下一件工作、已取消的編號、主機掛載根；`POST /v1/local-bridge/jobs/{id}/confirm` 人按核准後問 Touka 還要不要做，不是 200 就不動手；`POST /v1/local-bridge/jobs/{id}/result` 回報結果。
- 工具 `local_files`：`action` 是 `list`、`read`、`create_folder`、`create_file`、`propose`。只列給配對本人和靈魂的前景對話；無痕對話、靈魂有別的擁有者時不提供，靈魂有自己的工具清單時要勾了才有，而且至少要有一個它看得到的資料夾挑了這個靈魂（ADR-0376）：一般的資料夾，和小幫手 0.19.0 以上時可以跑程式的資料夾（只能 `list`、`read`，要改回 `folder_view_only`；ADR-0353 2026-12-26 修訂）。`read` 讀到 PNG、JPEG、WebP（≤ 4 MB）時，看得到圖的模型直接看到圖，文字結果只有一行（小幫手 0.20.0 起，[ADR-0399](adr/0399-souls-see-pictures-on-the-pc.md)）；看不到圖的、小幫手太舊的，檔名像圖片時錯誤訊息會說是哪一種。小幫手沒開、沒挑到、靈魂有別的擁有者時工具不列，經 `<tool_availability>` 告訴配對本人原因。
- 錯誤碼：`LOCAL_HELPER_INVALID_TOKEN`（401）、`LOCAL_HELPER_PROTOCOL_MISMATCH`（409）、`LOCAL_HELPER_JOB_GONE`（410）、`LOCAL_HELPER_RESULT_TOO_LARGE`（413）、`LOCAL_HELPER_NOT_PAIRED`（409）、`LOCAL_HELPER_NOT_PAIRED_HUMAN`（403）。結果超過 1 MiB 回 413；只有還在等、送出去時帶 `pictures: true` 的 `read`，而且回來剛好是一張圖（`data` 只有 `picture`、`size`）的那一件，放寬到 6 MiB（ADR-0399）。
- 請小幫手開放資料夾（2026-11-17，ADR-0320）：`POST /v1/local-bridge/open-requests`，body `{"path": "..."}`（1～1024 字、不能有控制字元，否則 422）。只給產生配對碼的人類管理員本人（別的管理員 403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`、還沒配對 409 `LOCAL_HELPER_NOT_PAIRED`），一定要帶信任的 Origin（沒帶或不信任 403 `AUTH_PERMISSION_DENIED`）。小幫手一定跳視窗，回應最多等 150 秒：`{status: "opened"|"refused"|"error", code, name, writable}`；`opened` 才有名稱與權限，其他看 `code`（`not_opened`、`no_decision`、`not_openable`、`open_paused`、`bad_signature`、`needs_new_pairing`、`approval_busy`、`approval_cooldown`、`helper_offline`、`result_unknown`、`bad_result` 等；舊版小幫手回 `bad_request`）。關掉頁面不會撤回請求。
- `settings.SANCTUARY_DATA_PATH`、`MEMORY_SYSTEM_SRC_DIR`、`HEARTBEAT_CONFIG_DIR`：compose 的掛載來源，只用來告訴小幫手哪裡不能開放。
- 設定的變動（2026-12-31，[ADR-0397](adr/0397-tell-souls-what-changed.md) 第一個 PR）：小幫手的輪詢與三種回報、在 Touka 縮小資料夾、給與收回靈魂、換或解除配對之後，`services/environment_record.py` 拿現在的樣子和上次看到的比，不同就在 `ui_sessions.db` 的 `environment_changes` 記一筆。沒有新的入口，請求與回應的欄位都不變；小幫手的回報不等它，在 Touka 按的，縮小資料夾之前與做完之後各最多多等 1 秒，記不下來照樣成功。變動留 180 天、每個人最多 5,000 筆；上次的樣子留到刪帳號。存的是資料夾路徑的指紋、名稱與固定的幾種值，不存路徑；下面說「只放記憶體」的名單與回報本身照舊。怎麼說給靈魂聽見下面「設定改過了告訴靈魂」；能不能做什麼的判斷不讀它。
- 協議第 2 版（2026-11-16，ADR-0317）：配對碼是「權杖.鑰匙」，鑰匙只在產生配對時回一次，不出現在 `/status` 與任何回應。工作多兩種動作：`preview`（只掃不動手，回清單文字、指紋與一次性號碼，等 120 秒）、`request_open`（ADR-0320 起是設定頁的開放請求，見上一點；模型的工具合約沒有這個動作）。`propose` 照 Touka 的模式核准過時帶 `decision`（號碼、指紋、顯示文字的指紋、誰決定的、章），由通道填，不在參數裡。`local_files` 的 `propose` 風險是 `dangerous`，有程式寫死的下限；審批卡事件多 `preview: {text, complete, helper_window, ack?}`，核准請求的 `payload.preview_ack` 對得上，而且是配對的人按的，才算「看過整份清單」。結果的 `data.decided_by` 是 `user_card`、`auto_review`、`yolo` 或 `helper_window`。
- 協議第 3 版與開放名單（2026-11-24，ADR-0330）：輪詢的欄位不變，只改版本號；版本不同時回 409，Touka 先記下小幫手送的版本號，`GET /v1/local-bridge/status` 多一個 `version_problem`（`helper_older`、`touka_older` 或 `null`；連線中一律 `null`），設定頁據此說要更新哪一邊。小幫手用權杖 `POST /v1/local-bridge/folder-report` 回報開放名單 `{protocol, instance, revision, exposed, folders: [{name, path, writable, usable}], omitted}`（最多 64 筆、路徑 1024 字、不收控制字元與改變顯示方向的字元，否則 422；協議不對 409；回 `{"ok": true}`，同一個 `instance` 裡較舊的 `revision` 不存）。只放記憶體，換配對清掉。`GET /v1/local-bridge/folders` 只給產生配對碼的人類管理員本人（別人 403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`、沒配對 409 `LOCAL_HELPER_NOT_PAIRED`），回 `{state: "offline"|"waiting"|"stale"|"ok", exposed, folders, omitted}`，只有 `ok` 有清單（超過 75 秒沒有新回報算 `stale`），帶 `Cache-Control: no-store`；完整路徑不給模型、不寫日誌。
- 協議第 4 版：縮小開放名單、已開放的直接回（2026-11-25，ADR-0330 2b）：`POST /v1/local-bridge/folders/revoke`，body `{"name", "path", "change"}`（`change` 只能是 `remove`、`read_only` 或 `no_network`〔ADR-0383〕；名稱、路徑的上限與不收的字元同開放名單回報，否則 422）。只給產生配對碼的人類管理員本人（別人 403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`、沒配對 409 `LOCAL_HELPER_NOT_PAIRED`），一定要帶信任的 Origin。Touka 用配對鑰匙蓋章（`act` 是 `revoke`，和開放請求、清單的章不能互用），小幫手不跳視窗，最多等 30 秒：`{status: "done"|"error", code, name, removed, writable, network}`。`done` 帶名稱與 `removed: true`（拿掉）、`writable: false`（只能讀）或 `network: false`（關掉上網），Touka 同步改記憶體裡的清單與修改次數，縮小之前送出的舊回報晚到會被丟掉；手上的回報已經比這次縮小新時照它不動。`error` 的 `code`：小幫手回的 `not_found`、`helper_exposed`、`bad_signature`、`needs_new_pairing`、`io_error`，與 Touka 的 `helper_offline`、`helper_busy`、`timed_out`、`pairing_changed`（這些都沒有改；後兩個只在還沒交出去時出現）；`result_unknown`（交出去之後逾時、離線或換配對）與 `bad_result`（其他代碼、格式不對、成功卻帶代碼）表示不確定有沒有改。開放請求多兩種回答：路徑已經在某個開放資料夾裡時，小幫手不跳視窗，`status` 是 `already_open`，帶 `name`、`writable`、`usable`；路徑包住已開放的資料夾時照舊跳「不能開放」的視窗，回 `not_opened`／`no_decision` 時多一個 `contains`（最多 64 個名稱）。
- 每個資料夾給哪些靈魂用（2026-12-24，ADR-0376；小幫手與協議不變）：兩個端點都只給配對的人本人、要帶信任的 Origin，body `{id, souls}`（`id` 是 `GET /v1/local-bridge/folders` 給的資料夾編號），回 `{still_stopping, unseen}`。
  - `POST /v1/local-bridge/folders/souls` 讓這些靈魂也能用，要本人驗證。資料夾要在小幫手新鮮的回報裡（否則 409 `LOCAL_HELPER_FOLDER_NOT_LISTED`），靈魂要存在、沒有別的擁有者（否則 409 `LOCAL_HELPER_SOUL_NOT_ALLOWED`）；等著存的時候換成別人配對或解除了，回 409 `LOCAL_HELPER_PAIRING_CHANGED`；存不了 503 `LOCAL_HELPER_SOULS_NOT_SAVED`，沒有改。
  - `POST /v1/local-bridge/folders/souls/remove` 拿掉，不用本人驗證，小幫手沒連上也可以。`still_stopping` 是還沒確認停下來的程式數；`unseen` 是看不到小幫手在跑什麼，可能還沒停。
  - `GET /v1/local-bridge/folders` 每個資料夾多 `id`、`souls`；另有 `remembered`（沒列出來、但還記得給誰）、`choices`（可以挑的靈魂）、`souls_unreadable`。`folders/revoke` 拿掉時一起清掉，清不掉回 `souls_kept: true`。
  - 哪些專案在用（ADR-0378）：`folders` 與 `remembered` 的每一個多 `projects: [{id, name}]`（只有自己的專案）；讀不到時 `projects_unread: true`，不要說成沒有專案在用。`folders/revoke` 拿掉時專案也不再用它，`projects` 是從哪些專案拿掉的名稱，沒拿成是 `projects_kept: true`。
  - `DELETE /v1/souls/{soul_id}` 也從每個資料夾拿掉它，沒清成照常成功，`skipped` 多一個 `"local_folders"`；建立同名的新靈魂時清不掉就不建，回 503 `LOCAL_HELPER_SOULS_NOT_SAVED`。
  - 靈魂端：沒挑到時工具不列，配對的人自己的那一輪說原因；呼叫時的原因是 `folder_not_chosen`、`folder_taken`（中間被拿掉）、`folder_paused`、`folders_unknown`（還沒有新鮮的回報，可以再試）。
- 協議第 5 版：先確認是 Touka、poll 回覆蓋章、租約（2026-12-09，ADR-0353 PR 3a）：
  - **打招呼** `POST /v1/local-bridge/hello`：不帶權杖、不需要登入，body `{protocol, helper_nonce, key_id}`（`helper_nonce` 22 字 base64url；`key_id` 是 `HMAC-SHA256(配對鑰匙, "touka-local/key-id")` 的前 16 個十六進位字元）。回 `{protocol, proof}`：`protocol` 一律是 Touka 自己的版號（不看請求的），`proof` 用通道鑰匙 `HMAC-SHA256(配對鑰匙, "touka-local/v5/channel")` 蓋在 `{act: "hello", hn, protocol}` 上。不改任何狀態，也不記版本不符；下面三種 409 和「小幫手比 Touka 新」只寫進伺服器日誌（每種 10 分鐘最多一行），設定頁不受影響；格式不對與 Host 不對不記。Host 不是 `127.0.0.1`、`localhost`、`[::1]`（埠不限）400 `LOCAL_HELPER_BAD_REQUEST`；沒配對 409 `LOCAL_HELPER_NOT_PAIRED`；配對沒有鑰匙 409 `LOCAL_HELPER_NEEDS_NEW_PAIRING`；`key_id` 對不上 409 `LOCAL_HELPER_PAIRING_CHANGED`。409 的內容是 `{"detail": {"code": 名稱, "id": 編號, ...}}`，小幫手看名稱。不限流。**這個入口的格式永久不變**，以後改版時設定頁才說得出哪一邊舊。
  - **poll**：body 多兩個選填欄位 `helper_nonce`、`lease`（`{id, remaining_seconds}`，1～604800 秒，也就是 7 天；ADR-0353 PR 3c-2 以前是 86400），回覆多 `end_lease`（`null` 或 `{lease_id}`；PR 3c-2 以前還有 `lease_id` 是 `null`、不論哪個租約都結束的寫法）。先檢查版號（不同 409、記下版本不符；只帶 `{protocol, helper_version}` 的舊格式一定收得下），再要求 `helper_nonce`（沒帶 400 `LOCAL_HELPER_BAD_REQUEST`）與配對鑰匙（沒有 409 `LOCAL_HELPER_NEEDS_NEW_PAIRING`，絕不回沒蓋章的 200）。回覆原文在最後一步序列化，章放在標頭 `X-Touka-Local-Signature`：通道鑰匙蓋在 `{act: "poll", body: sha256(原文), hn}` 上。
  - **租約**：小幫手在 poll 回報的租約只放記憶體、只供參考（有權杖的人能假造），用 Touka 的時鐘算到期；小幫手 20 秒沒 poll 就當沒有，換配對清掉。`GET /v1/local-bridge/lease` 只給產生配對碼的人類管理員本人（別人 403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`、沒配對 409），帶 `Cache-Control: no-store`；回什麼見下面 PR 7a 那一點。`POST /v1/local-bridge/lease/end`，body `{lease_id}`：同樣只給本人、一定要帶信任的 Origin，不要求本人驗證；編號是目前有效（PR 7a 起，暫停中的也算）的租約時回 `{status: "ending"}`，之後每次 poll 都帶 `end_lease`，直到小幫手回報別的編號、換配對，或那個租約到期（沒回報不代表放掉了，暫停中、剛重開的小幫手也不回報；`ending` 是「要求記下了」，不是「已經結束」）；不是時回 `{status: "changed"}`、不記。
  - **帳號標記**（ADR-0353 PR 3c-2，取代「本人驗證不 OK 就結束」）：回覆多一個 `account`，是配對的人現在的帳號標記（`User.account_mark()`，64 個十六進位字元）、`blocked`（找不到人、停權、不是管理員）或 `unknown`（讀不到、正在還原、使用者檔不見了；讀不到之後隔 30 秒再讀）。小幫手開租約時記住，之後不同或 `blocked` 就自己結束，`unknown` 或超過 10 分鐘沒收到就暫停。在回覆前一刻才讀。**只送給 0.8.3 以上的小幫手**（`models/local_bridge.py` 的 `helper_reads_account`）：協議版號不變，更舊的小幫手收到的欄位恰好是 `job`、`cancelled`、`host_mount_roots`、`end_lease` 四個，多或少都會讓它斷線。`account` 不是標記、或小幫手太舊時，它回報的租約不算有效（`GET /lease` 不會回 `active`）。`services/local_lease_signal.py` 的 `read_paired_account` 只准 poll 用，閘門不能用（ADR-0352）。
  - 開放名單每筆多 `executable`（可以跑程式；一定可寫，否則 422），預設 `false`；設定頁「改成只能讀」時一併改成 `false`。小幫手 0.8.1 起（PR 3b）可能回報 `true`；收回時 Touka 照小幫手回報的 `removed` 更新清單（可以跑程式的資料夾請求 `read_only` 或 `remove` 都整筆拿掉）。
  - 能不能上網（2026-12-26，ADR-0383；要 0.19.0 以上的小幫手）：
    - `POST /v1/local-bridge/network-report`（標頭 `X-Touka-Local-Token`）：`{protocol, instance, revision, folders: [{path, network}]}`，`instance`、`revision` 和開放名單回報是同一個，最多 64 個，只放記憶體。協議不同 409，格式不對 422，較舊的照樣回成功、不存。舊的 Touka 沒有這個入口（404），小幫手不當成錯誤。
    - `GET /v1/local-bridge/folders` 每個資料夾多 `network`：`true`、`false`，或 `null`（小幫手沒說、對不上這份名單）；不要把 `null` 說成可以或不能。
    - `folders/revoke` 帶 `no_network`：成功回 `network: false`，名單不變；已經不能跑程式回 `run_not_executable`。這個入口只能關掉；要打開，送一整份工作區設定（見下面）。
    - `stopped_not_saved`：已經停用（或關掉）、程式會停下，但小幫手存不進去，會再試。拿掉與改成只能讀可以跑程式的資料夾也會回這個，這時 `removed` 是 `null`，選過的靈魂與專案沒有清掉。
    - 審查員照「不能上網」放行、開始前卻不確定了：不跑，工具回 `reason=network_unclear`，再送一次會重審。`run` 的內容這時多一格 `offline: "yes"`（只在審查員以為不能上網時才有）；小幫手看到現在可以上網，回 `run_network_open`，Touka 也換成 `network_unclear`（ADR-0384）。
    - 靈魂知道的（2026-12-29）：`<local_folders>` 裡每個可以跑程式的資料夾都寫可以、關著或不確定；`local_terminal` 的 `run`、`result` 第一句也寫那一次能不能上網（`internet on`、`internet off`），不確定的不寫。0.19.0 以前的小幫手沒有這個設定，一律當可以。2026-12-31 起（ADR-0397），7 天內改的、時間是準的，能不能上網與暫停後面多 `(since 2026/12/30 14:05)`（台北時間）。
    - 回報多一個必填的 `workspace`：`null`，或 `{job, working}`（這次啟動以來最後一份有人同意的工作區設定，還在不在做；只告訴送來的那個配對）。要求順便開租約的，做完之後多一格 `lease`（ADR-0398）：`started`、`paused`、`already`、`not_started`；還在做、沒有要求、小幫手自己也不確定時不帶。舊版 Touka 回 422 時，小幫手拿掉這一格再送一次。Touka 靠它和名單判斷做完了沒（ADR-0384）。
  - 新增、放寬一個工作區（2026-12-26，ADR-0384；要 0.19.0 以上的小幫手；畫面見 `CHAT_INTERFACE.md`「新增與放寬工作區」）：`POST /v1/local-bridge/workspaces`，body `{path, writable, executable, network, python, adding, souls, project, create, start_lease}`，前七格都要有；可以跑程式的一定要可以改，`network`、`python` 只能和 `executable` 一起，`souls`、`project` 只能在 `adding`（新增）時給，否則 422。`create`（ADR-0398）：請小幫手在同意之後建這個資料夾，只能是 `true` 或不給，要和 `adding`、`executable` 一起，否則 422；小幫手要 0.20.0 以上，太舊就回 `helper_too_old`。`start_lease`（ADR-0398）：請小幫手在同一個視窗順便問要不要開 7 天租約，只能是 `true` 或不給，要和 `executable` 一起，否則 422；版本要求同 `create`；已經可以跑程式的資料夾回 `workspace_changed`。只給產生配對碼的人類管理員本人（403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`、409 `LOCAL_HELPER_NOT_PAIRED`）、要帶信任的 Origin、要當下驗證（只對打開了本人驗證的帳號，現在還不能打開）。靈魂挑不到 409 `LOCAL_HELPER_SOUL_NOT_ALLOWED`，記得的靈魂讀不到或拿不掉 503 `LOCAL_HELPER_SOULS_NOT_SAVED`，都沒有送；等的時候換了配對 409 `LOCAL_HELPER_PAIRING_CHANGED`，也沒有送，但以前記得、這次沒勾的可能已經拿掉。**送出就回，不等人按**：`{ticket, state, code, id, name, adding, souls_saved, lease}`；之後看 `GET /v1/local-bridge/folders` 的 `workspace`（同一種格式，或 `null`），結束後留 30 分鐘。`state`：
    - `asking`：等人在小幫手按。`checking`：人按了同意，還沒做完。`done`：做好了；`souls_saved` 是這次勾的靈魂存了沒，`false` 是沒有存（請在那一列重選，不會自動再試；選好之後 `workspace` 變回 `null`），`null` 是沒有勾或還在存。小幫手說不用改（`no_change`）、在等名單對上時也是 `checking`，那時沒有人按過，不要寫成「已同意」。
    - `not_done`：沒有做。送出前就知道的（沒有交給小幫手，`GET /folders` 看不到這一件）：`helper_offline`、`helper_too_old`、`helper_exposed`、`needs_new_pairing`、`list_not_ready`（還沒收到新的名單，等幾秒）、`workspace_listed`（名單上已經有，請改那一列）、`workspace_not_listed`、`workspace_changed`（比現在窄，或不知道能不能上網：請重看再改）、`workspace_busy`（上一件還沒結束，或不知道結果而小幫手的視窗可能還開著）。前四個在登記之後也可能出現（小幫手還沒來拿就離線等），那時 `GET /folders` 看得到。小幫手回的：`not_opened`（按了拒絕，或那個位置不能開放；原因只寫在小幫手的視窗）、`no_decision`（沒人按）、`no_change`（已經開放了，而且和要求的不一樣）、`exec_remove_only`、`python_only_new`、`lease_not_with_this`（要求了租約，但它本來就可以跑程式；沒有跳視窗）、`open_paused`、`approval_busy`、`approval_cooldown`、`bad_signature`、`bad_request`、`helper_busy`、`timed_out`、`pairing_changed`、`io_error`、`internal`。`code` 是 `null`：按了同意，但名單上沒有照著改，原因看小幫手的視窗。
    - `lease`（ADR-0398）：沒有要求租約的是 `null`；`waiting` 還沒有結果；`started`、`paused`（開始了但馬上暫停）、`already`（本來就有，沒有動它）、`not_started` 是小幫手說的，或確定什麼都沒做；`unsure` 是小幫手沒說租約怎樣，不要說成有或沒有；資料夾自己也不確定時，小幫手說過的照樣給。資料夾做好了，租約可能沒開始。
    - `unsure`：不知道，不要說成沒有做；`code` 是 `result_unknown`、`bad_result`、沒看過的代碼，或 `null`（同意之後、或等名單對上時，超過 75 秒沒有新消息，或看得出小幫手重開過）。之後小幫手的回報對得上，還會變成 `done` 或 `not_done`；這兩種定了就不再變。
    - `GET /v1/local-bridge/folders` 另多 `sets_workspaces`：連著的小幫手收不收得下，沒連上是 `null`（不是太舊）。同樣的還有 `creates_folders`：會不會建資料夾、順便開租約（0.20.0 起，ADR-0398）。
  - 錯誤碼多 `LOCAL_HELPER_NEEDS_NEW_PAIRING`（409）、`LOCAL_HELPER_BAD_REQUEST`（400）、`LOCAL_HELPER_PAIRING_CHANGED`（409）。
- 在使用者電腦上跑程式（2026-12-20，ADR-0353 PR 6a；協議版號不變，只給 0.17.0 以上的小幫手）：
  - 工具 `local_terminal`：`run`（`folder`、`command`、`input`、`subfolder`）、`result`（`run`、`start`、`wait_seconds`）、`stop`（`run`）。只列給配對的人自己從網頁開始、自己的對話，而且有租約、有挑了這個靈魂的可以跑程式的資料夾（ADR-0376）；少後兩樣，或靈魂有別的擁有者（先說這個）時，經 `<tool_availability>` 告訴本人；已經列出、這一輪中途才多了別的擁有者時，呼叫會收到 `shared_soul`。不建網頁的審批卡，人的核准只在小幫手的視窗。
  - 工作多四種動作：`run`（帶 `decision`：一次性號碼、指紋、誰決定的、章；`decided_by` 是 `auto_review`、`yolo` 或 `helper_prompt`，網頁按的不能用）、`run_output`、`run_stop`（不佔名額、排在最前面）、`run_presence`。
  - 確認 `POST /v1/local-bridge/jobs/{id}/confirm`：先看那件工作是哪一種。搬移、刪除照舊，不看本體的內容（不送，或任何 JSON 物件），回 `{"ok": true}`；`run` 要 `{nonce, helper_nonce}`（少一個或格式不對 400 `LOCAL_HELPER_BAD_REQUEST`），回 `{act, job, nonce, helper_nonce, start}`，原文的章在 `X-Touka-Local-Signature`。`start` 是 `true` 只會有一次，之後一律 `false`。
- 租約與程式給設定頁看（2026-12-23，ADR-0353 PR 7a；協議版號不變，0.18.0 以上的小幫手才會回報）：
  - **回報** `POST /v1/local-bridge/run-report`（標頭 `X-Touka-Local-Token`）：`{protocol, instance, revision, lease: {state, id, remaining_seconds, paused, last_end}, blocked, waiting, running, recent}`。`running` 最多 4 筆、`recent` 最多 10 筆，指令最多 4,001 字；多的欄位、對不起來的租約（例如 `active` 沒有編號）、控制字元（指令除外）回 422。檢查與新舊的比法和 `folder-report` 相同：協議不對 409、較舊的 `revision` 不存、換配對清掉、超過 75 秒算過時（過時的不拿來比新舊）。**只放記憶體、不寫日誌、只拿來顯示與告訴靈魂什麼時候變**（ADR-0397）：不影響能不能跑、程式的期限與停止有沒有重送。指令收下時就換成遮過金鑰的樣子，原文不留。
  - `GET /v1/local-bridge/lease`：`{state, lease_id, remaining_seconds, paused, last_end: {id, reason}|null, blocked}`。`state` 是 `active`、`paused`、`ending`（要求結束了，小幫手還沒說結束）、`ended`（要求結束的那一個，小幫手說結束了）、`none`、`unreadable`（租約檔讀不到）、`unsaved`（結束了，紀錄還沒寫進去）、`unknown`（小幫手離線、不會回報、太久沒回報）。`paused`、`blocked`、`reason` 是代碼。
  - `GET /v1/local-bridge/runs`：只給配對的人本人（別人 403、沒配對 409），`Cache-Control: no-store`。`{state: "offline"|"waiting"|"stale"|"ok", waiting, running, recent}`，只有 `ok` 有清單。`waiting` 是小幫手的視窗正在等人按的工作編號，也可能是搬移清單或開放資料夾，不一定是程式。每筆有 `job`、`run`、`soul`（靈魂的編號，名稱由頁面自己找）、`conversation`（小幫手視窗上的那個標題）、`session_id`（Touka 還記得是哪段對話才有）、`decided_by`、`folder`、`subfolder`、`command`、`seconds`；`running` 多 `stopping`、`starting`（還沒真的開始），`recent` 多 `code`、`why`、`ended_seconds_ago`。
  - `POST /v1/local-bridge/runs/stop`，body `{id}`（`job` 或 `run`）：只給配對的人本人、一定要帶信任的 Origin，不要求本人驗證（只能停）。有沒有在跑只看小幫手的回答，不看回報。最多等 8 秒，回 `{status: "stopped"|"asked"|"gone"}`；`gone` 是小幫手說它沒在跑（早就結束了，或沒有這一個）；`asked` 是還沒確認，Touka 在背景重送，直到確認、租約到期或換配對（Touka 不認得的，從最後一次按起最多 60 秒）。按下的當下就算一次「不」，和在小幫手按停止一樣；Touka 重開過、不記得是哪段對話的只停，不算。
  - 換配對的那一下（新的已經寫進檔案、舊的回報還沒清掉），上面只給配對的人的入口都回 409 `LOCAL_HELPER_PAIRING_CHANGED`，再讀一次就好。
  - `GET /v1/local-bridge/status` 多 `runs_programs`（這一版小幫手能不能跑程式）、`reports_runs`（會不會回報）。
  - 串流事件 `{type: "tool_waiting", id, waiting}`：那個步驟正在（或不再）等人到小幫手的視窗按。只給畫面看，不存檔；步驟的狀態照舊是執行中。
  - 小幫手低於 0.17.0 時，`local_terminal` 不列出，經 `<tool_availability>` 告訴本人要更新；已經在跑的那一輪呼叫會收到 `old_helper`。

## 開發者通道的入口（暫時功能，2026-11-30，ADR-0335 PR 1b）

- 人類管理員用（admin 代打不算，寫入另查 CSRF Origin）：`GET /v1/dev-channel/admin/status` 回 `{enabled, enabled_by, enabled_at, has_credential}`（不含雜湊，沒有檔時不建檔）；`POST /v1/dev-channel/admin/switch` body `{"enabled": bool}`，換一位管理員打開時舊憑證作廢；`POST /v1/dev-channel/admin/credential` 只給開啟者、開關要開著（關著 409 `DEV_CHANNEL_SWITCH_OFF`、別人 403 `DEV_CHANNEL_NOT_ENABLER`），回 `{"token"}`，明文只這一次、帶 `Cache-Control: no-store`；`DELETE /v1/dev-channel/admin/credential` 作廢（任何人類管理員都可以）；`GET /v1/dev-channel/admin/history`（PR 2，設定頁用）回 `{reports, announcements, unreadable, set_aside_files}`，全部、舊到新、`no-store`，不含「看過」紀錄，沒有檔時不建檔，讀不到或格式不對時 `unreadable: true`。
- 開發者用（標頭 `X-Touka-Dev-Token`，只代表這條通道，不轉成身分）：開關檔讀檔出錯時不判斷憑證，一律 503 `DEV_CHANNEL_BUSY`（憑證可能沒事，稍後再試）；其餘沒帶或不對一律 401 `DEV_CHANNEL_INVALID_TOKEN`（不透露開關）；憑證對但開關關著、或開啟者已不是啟用中的管理員，404 `DEV_CHANNEL_OFF`。`GET /v1/dev-channel/dev/reports?after=&limit=&status=`（`limit` 1～200、預設 50）回 `{reports, latest_id}`，舊到新；`GET .../reports/{id}`（沒有 404 `DEV_CHANNEL_REPORT_NOT_FOUND`）；`POST .../reports/{id}/status` body `{"status": "seen"|"handled"}`，只往前（往回 409 `DEV_CHANNEL_STATUS_BACKWARDS`）；`POST .../announcements` body `{"text", "targets"?}`（文字 1～2000 字、可換行與 tab，不收其他看不見的字元〔控制、零寬、改變顯示方向、Unicode tag 等〕；`targets` 不收空串列、去重、最多 20 個、每個 1～100 字、不收看不見的字元；否則 422），回 `{"announcement_id"}`，超過 200 則丟最舊的；標狀態與發公告在存檔的鎖裡再確認開關與憑證，閘看過之後才被關或作廢時回 404 `DEV_CHANNEL_OFF`、不寫入。`GET .../activity` 回八類正在跑的工作數量與 `total`（串流〔含還沒開始串流的網頁請求〕、背景活動〔心跳從開跑就算〕、SNS 回覆、子代理、代理人行程、待核准、維護作業、`waiting`〔等這一輪收尾才開跑的心跳，ADR-0393〕），只有數量。
- 等鎖逾時或開關檔讀不到 503 `DEV_CHANNEL_BUSY`，存不了 500 `SYSTEM_ERROR`。命令列小工具 `scripts/dev_channel.py`（只用標準函式庫、只連 `127.0.0.1`、不走代理、不跟隨轉址）。

## 成品預覽結果（2026-12-01，ADR-0339）

- 請求欄位 `artifact_checks`（`/messages`、`/chat/completions`，含 `/v1`）：`{items: [{kind, title, status, problems}], more}`，`kind` 是 `web`／`react`／`mermaid`，`status` 是 `ok`／`error`／`unchecked`／`navigated`。合約裡是寬鬆的 `Any`、`exclude=True`，也列在 `_TOUKA_FIELDS`，不送給廠商；不合格的那一筆丟掉、整則不會 422。
- 只在網頁那條路（`ui_authorized`）而且不是群聊時，`ContextLayer` 在最後一則 user 尾端附 `<artifact_checks>`（`REQUEST_TAIL_TAGS`，不進歷史；審查員看的使用者原意與 hook 都沒有它）。驗證、上限與組字在 `utils/artifact_checks.py`；文字用工具紀錄同一套清理（`utils/tool_records.py` 的 `clean_record_text`）再截斷。任何已登入的呼叫端帶 `ui_persistence` 都能送這個欄位（不是提權）。

## 開發者通道（暫時功能，2026-11-30，ADR-0335 PR 1a）

- 沒有新 HTTP 入口（入口見上一節 PR 1b）。開關在 `data/dev_channel/state.json`，預設關。
- 工具 `dev_channel`：`action` 是 `report`（`category`、`doing`、`what_happened`，選填 `tool_name`、`expected`；成功回 `{"ok": true, "report_id": N}`）、`read_announcements`、`list_announcements`。只列給開關打開、開啟的管理員是唯一擁有者的正式靈魂（在場的人要是開啟者或沒有人在場），以及它派的子代理（只能 `report`）；無痕、群聊、SNS、管理員代打、自訂模型、系統身分都不列，硬叫回 `permission_denied`。長度、次數、存量超過回 `validation_error`，等鎖逾時回 `internal_error`。
- 風險：`report` 是 `dangerous`，兩個讀是 `read_only`。
- 有沒看的公告時，最後一則 user 訊息尾端附 `<dev_channel_notice>`（只有則數；屬 `REQUEST_TAIL_TAGS`，不進歷史）。
- 回應 schema、OpenAPI 與錯誤碼都不變。

## 子代理的專案與只能看（2026-11-10，ADR-0309）

- `dispatch_subagent`、`dispatch_subagent_group` 派出的子代理看得到對話綁定的專案（`scope=project`）；專案只來自綁定，派出時算一次。
- 新參數 `read_only`（群組是每個子任務各一個）：true 時非 `read_only` 類的工具一律拒絕，三種模式都一樣。
- 2026-12-03 再修訂（第 147 項甲）：子代理寫檔只能寫專案：寫入動詞的 `scope` 只列 `project`，硬寫 `personal`／`legacy`（含舊 `vault_tools`）回 `permission_denied`、`reason="subagent"`；讀照舊。兩個派工工具的說明與子代理的提示都寫明。
- 2026-12-02 修訂（第 144 項甲）：對話沒綁專案（專案路徑解析不到，含佔位值、沒有對話）時，不論 `read_only` 給什麼都當成 true；兩個工具的說明與子代理的提示都寫明。

## 提問沒等到回答（2026-11-09，ADR-0308）

- 工具 `ask_user` 逾時或全部空白時，這一輪結束、不再呼叫模型；串流裡多一段固定文字（問題、選項、已答內容、用過的工具），之後照一般回合收尾。

## 身分與防呆（2026-11-07，ADR-0304）

- 首裝卡（LDH 在 `X-New-Auth-Token` 發的卡）帶記號 `src: "ldh"`。系統認領後（有任何完成真密碼設定的使用者），帶記號的卡一律 401 `AUTH_INVALID_TOKEN`；認領前，卡的身分和發卡時一樣（不帶類型旗標）。`X-Agent-ID` 是使用者 id 時 LDH 不發卡。
- 使用者只收 `type: "access"` 的 token：中央 Bearer 閘（`verify_token`）與 `get_current_user`（`/auth/*` 等）對沒有 type、`sub` 是使用者的 token 回 401。反過來，有 `type: "access"` 但帳號已經不在的卡也回 401，不當成代理人的卡（ADR-0380）；使用者檔不見或是空的時候，所有人的登入卡都是 401。
- 檔案工具的 `project_id` 只來自 ctx 或 session 綁定的專案（`isolation/policy.session_project_id`），模型在參數裡填的值不採用；沒有綁定時工具拿到 None。對話是兩個人共用的時候，專案只有專案主人（與管理員、Debugger）開口的那一輪用得到；其他人的那一輪，用到專案的工具會拒絕並說原因（`project_of_another_user`；讀不到主人是 `project_owner_unread`），不改在個人空間執行（ADR-0377）。專案的資料夾在使用者電腦上時也拒絕（`project_on_computer`；查不到在哪裡是 `project_place_unread`，ADR-0378）；先問是誰的，別人的專案不說在哪裡。
- 還原進行中（`restore_in_progress()`）回 409 `SYSTEM_RESTORE_IN_PROGRESS`（1414）：`DELETE /v1/souls/{id}`（身分檢查之後，驗密碼的前後各看一次，ADR-0380）、`DELETE /v1/ui/custom_models/{id}`、`POST /v1/ui/custom_models/{id}/rename`，以及對自訂模型的 `DELETE /v1/models/{id}`。
- `GET /v1/heartbeat/test` 要管理員（2026-11-09；沒登入回 401 或 403，非管理員回 403）。
- `POST /v1/mcp/hub/sync` 失敗改回標準錯誤 500 `SYSTEM_ERROR`（原本是 `{"error": <例外原文>}`）；`GET /v1/heartbeat/test` 連不到時 `message` 是固定文字；`GET /` 的 `degraded_reason` 只剩類別（`Memory System module not found.`／`dependency error.`／`crash.`），細節在伺服器 log。

## Hook 設定與事件（2026-10-28，ADR-0292）

- 管理端點（根路徑與 `/v1` 對等），`/hooks`、`/hooks/runs` 三個都只給人類 admin（`Depends(require_admin_human)`；admin 代打、一般使用者、靈魂回 403 `AUTH_ADMIN_REQUIRED`，未登入回 401）：
  - `GET /v1/hooks` → `HooksConfigResponse`：`config`（目前生效的設定；`hooks.json` 壞掉時是上一份好的）、`health`（`status` 為 `ok`／`missing`／`error`，`revision` 是目前檔案內容的 SHA-256、沒有檔案時 `null`，`detail` 是錯誤類型）、`wired_events`、`matcher_events`。
  - `PUT /v1/hooks`：body `HooksSaveRequest` `{config, revision}`，`revision` 必填（沒有檔案時送 `null`），多的欄位 422。先查 CSRF Origin（不可信回 403）；revision 和目前檔案不同回 409 `HOOK_CONFIG_CONFLICT`（`detail.revision` 帶目前的值）；command hook 的程式或參數指到代理人寫得到的地方、或無法確認時回 422 `HOOK_PATH_REJECTED`（`detail.problems[]`：`event`、`where`、`reason`、`value`），都不寫檔；讀不到目前的檔案或寫不進去時回 500 `CONFIG_SAVE_FAILED`，執行中的仍是上一版。成功回 `{revision}`；`author`、`updated_at` 由伺服器填。
    - `reason` 的值：`not_absolute`、`missing`、`not_file`、`parent_segment`、`unc_path`、`file_url`（參數是 `file:` 網址）、`agent_writable`、`outside_hooks_dir`（參數的路徑不在 `config/hooks/`）、`linked_path`（`config/hooks/` 本身或經過的一層是連結）、`hard_link`、`link_loop`、`unverifiable`。
  - `GET /v1/hooks/runs` → `{runs: HookRunOut[]}`：最近 50 筆執行紀錄，新的在前，只在記憶體；無痕的只有時間、事件、結果與耗時。`detail` 是擋下或要求確認的理由、失敗原因（例外只有類型）與不採用的欄位，不含 stdout。
- `GET /v1/hooks/active` → `{active: boolean}`（`require_authenticated`，任何已登入身分）：有沒有啟用中的 hook 會收到對話內容；ConfigChange、HeartbeatStart、HeartbeatStop 不算。只回布林值，不透露設定。聊天畫面在無痕對話用它提示（ADR-0292 決定 17）。
- 聊天端點：UserPromptSubmit hook 擋下時回 403 `HOOK_PROMPT_BLOCKED`，`detail.reason` 是 hook 給的理由；`detail.reason` 最多 4,000 字；這時後端沒有寫任何東西（請求在送模型前就被拒）。hook 執行期間這個對話被停止（`POST /v1/ui/sessions/{id}/stop`）時，hook 跑完後不送模型，回 409 `PROMPT_STOPPED`（hook 擋下時仍回 403）。停止端點不帶 `stream_id` 時，若呼叫者本人在這個對話有還沒開始串流的請求、而且沒有進行中的串流，就把這個人還在等的請求標成已停止、回 200（不讀這一輪的對話內容，無痕也停得下來；同一對話之後的請求清不掉）。對話已存在時要有權限（沒有就回 403），這時也設這個對話的停止旗標、結束這個對話的子程序；查不到對話時只停自己的請求。這個停止之後同一個對話的下一則請求清掉旗標也一樣停（看這次執行開始之後被停止過幾次）。組上下文期間才停的，換綁對話之前與開始串流前回同樣的 409、不換綁、不建立串流。這個 409 不算模型失敗，不改用備援模型。有進行中的串流時照舊回 404 `STREAM_NOT_FOUND`，要帶 `stream_id` 才停得到。hook 服務自己出錯時照常回覆（當成沒有 hook 結果）。
- 插話（ADR-0249 的 `POST …/interjections`）：進佇列前跑 UserPromptSubmit，擋下回 403 `HOOK_PROMPT_BLOCKED`（`detail.reason`），不進佇列；hook 執行期間串流換代或結束時回 404 `STREAM_NOT_FOUND`。
- SNS：外人訊息等 hook 跑過、pipeline 開始回覆後才寫進對話（回覆是串流，寫好之前不讀）；被 UserPromptSubmit 擋下的不寫、不回覆外人，也不往外丟錯（只記 log），其他錯誤照舊寫。寫入失敗回 `SESSION_SAVE_FAILED`，不讀回覆、不呼叫模型。
- 系統說明是小提示（ADR-0322 PR 2b）：工具計時與失敗、工具例外（原文先消毒）、政策攔截、hook 拒絕、沒人在場無法核准、工具輪額度與成本上限、不經網頁時的中斷、拒答、安全過濾、工具幻覺、照抄紀錄、記憶幻覺、誠實度警報都送 `turn_notice` SSE 事件（`utils/turn_notices.py`；`kind` 固定列舉、`params`、給擴充顯示的 `text`），不再接進回覆文字；原本的 `log` 事件不再產生。網頁文字版存檔、心跳、SNS，以及 VS Code 擴充與 API 帶 `session_id` 時的舊串流存檔，把它存在助理節點的 `notices`（每個節點最多 50 則，滿了只有 `review_grant_*` 還進得去，`turn_notices.add_notice`；被停時另標 `generationStopped`）；SNS 只外送模型寫的文字；非串流請求的回覆不會是小提示。組歷史（`annotate_node`、`sanitize_history`）拿掉舊對話裡的日誌行。AI 問問題沒等到回答的那段說明照舊在回覆文字裡（ADR-0308）。「在場」降級（ADR-0366）多三種整回合的小提示：`presence_lapsed`（超過 1 小時沒操作，改用沒人在場的規則）、`presence_restored`（你又操作了）、`presence_rounds_exhausted`（降級後的輪數用完：50 輪，或離開許可的輪數；`params.rounds`）。一輪內清掉較早的工具結果時多一種整回合的小提示 `context_trimmed`（參數 `count`＝這一輪到目前為止清掉的總數；`add_notice` 用後一則蓋掉同種類的前一則，一輪只存一則；ADR-0368）。一輪內把較早的內容換成摘要時多 `context_compacted`（參數 `before_k`、`after_k`，前後估計的千 token）與 `context_compaction_stuck`（整理過仍太長、這一輪要失敗了），都是整回合的小提示（ADR-0369）。心跳做到一半有人要回覆、先接他的時多 `person_first`（沒有參數），整回合的小提示，不算停止（ADR-0393）。
- 回合卡片（ADR-0341 PR 3）：對話有專案時，網頁串流在回合正常結束或出錯後、終態之前送一個 `turn_files` 事件（`project`、`state`〔`ok`／`busy`／`failed`／`too_large`／`timeout`／`unsupported`／`no_git`／`outside`〕、`base`、`head`、`commits`、`config_changed`、`files`〔`path`、`change`、`additions`、`deletions`、`hash`〕、`truncated`、`approximate`、`unlisted`）；`project` 太長時是 `null`，太長的路徑不列、數進 `unlisted`。按停止與還沒開始生成就出錯不送；回合開始和結束時都沒有 git、git 資料在專案外、格式不支援或專案太大，或什麼都沒改時不送（只有一頭是這些狀態照送，說這一回合沒有比對；開始時讀不了的回合結束時再拍一次快照）。後端存檔與心跳存進助理節點的 `changedFiles`（`utils/turn_files.stored_turn_files` 驗過形狀）；不送給模型。
- 工具事件的位置與時間（ADR-0342）：`tool_result` 一律帶 `tool`（工具名稱，只加欄位）；`react_core` 轉發給畫面時，`tool_result` 與工具例外的 `error` 加 `finished_at`（epoch 毫秒整數，`tool_events.stamp_finished_at`）。單一工具的小提示（`turn_notices.PER_TOOL_NOTICE_KINDS`，7 種）的 `params` 帶 `call_id`；新種類 `review_denied`（Auto 審查員不准，錯誤 JSON 的 `reason` 是 `approval_flow.AUTO_REVIEW_DENIED_REASON`），`approval_blocked` 只留給沒人在場。供應商沒給工具編號時的備用編號 `call_{毫秒}_{序號}` 不重複。`ToolStepCollector` 記 `textAt`（`utils/text_position.sse_text_delta` 判斷文字、UTF-16 計）、`finishedAt`、`durationMs`，把沒有對應步驟的結果建成一步（失敗的標 `blocked`，另設上限 `MAX_BLOCKED_STEPS` 10，不占 30 步）；存檔時心跳照去掉的開頭空白往前移、各路徑照存下的文字長度收（`node_fields(text_shift=, text_length=)`）。工具紀錄跳過 `blocked`。
- SNS 回覆先送再存（ADR-0322 PR 2a）：收完回覆、送出前先確認對話還在、還歸這個靈魂（串流期間改歸別的靈魂就照舊 `SESSION_SCOPE_MISMATCH`、被刪掉就 `SESSION_SAVE_FAILED`，都不送）；只有空白的回覆不送、也不算沒送到；外送模型寫的文字，模型失敗時再接固定失敗文字；存下的只有模型寫的文字，失敗加 `generationFailed`，沒有完整送到（adapter 回 `False` 或丟例外；分成幾則時有一則沒到、或太長被省略也算，2026-12-25）加 `deliveryFailed` 與 `deliveryPlatform`。送出之後存檔失敗只記 log（`SESSION_SAVE_FAILED` 或歸屬改變的代碼），不往 adapter 丟。SNS 群聊不存對話，照舊只外送。
- 模型回合失敗：文字在 `RoundError` 建立時遮罩並限 300 字；SNS 來的對話（單人與群聊）對外與存檔只留固定文字（`sns_source`，由閘道標記）。
- 事件內容：PreToolUse／PostToolUse 的 `tool_input` 是模型送來的參數（不含執行器之後補上的欄位）；模型叫舊工具名稱時另帶 `tool_aliases`（對應的新名稱），matcher 兩者都比對；MCP 工具另比對 `server__tool` 與 `mcp__server__tool`（模型用裸名稱叫也一樣）。
- 專案根（ADR-0292 決定 12）：一般使用者（非 admin、非 Debugger）的專案根不能在 Touka 保護的位置或它們的上層；本機安裝時安裝根底下 Touka 自己的第一層資料夾也不行。
  - `POST /v1/ui/projects/save`（存專案）不合規則回 422 `VALIDATION_ERROR`，`detail.reason` 是 `outside_workspace`、`protected_location` 或 `scan_limit`（檢查沒做完：資料夾太多、讀不到或還在查，訊息另外說明）。
  - `GET /v1/ui/projects/{project_id}/files`（專案檔案樹）遇到這種專案根回 403 `AUTH_PERMISSION_DENIED`，不分原因（檢查沒做完時也一樣）。
  - 專案檔案工具（列檔與讀寫）遇到這種專案根回結構化的 `permission_denied`（`reason` 同上），不執行；只有管理員擁有的靈魂不受限，有一般使用者共同擁有的照一般身分檢查。
  - 代理人（含 Debugger 與只有管理員擁有的靈魂）的專案根路上有連結（解析前後不同，含 `..`、Windows 結尾的空白或句點、8.3 短檔名）時，專案檔案工具回 `permission_denied`、`reason: "linked_root"`；人類照舊。
- 代理人的檔案動詞（各 scope）不跟隨連結：路上有 symlink 或 junction 時讀寫刪回錯誤「the path goes through a symbolic link or junction; links are not followed.」；list 把連結列成「名稱 (link, not followed)」，find、grep 不進入也不列出連結。
- 檔案動詞的結構化錯誤（ADR-0363）：`edit` 的文字不是剛好一處、`write` 覆寫讀過之後被別人改過的檔、`undo` 時檔案又變過、不是 UTF-8 或二進位檔、搜尋的參數超出範圍或規則式不能用，都回 `validation_error`（`suggestion` 說怎麼做）；沒有可以復原的改動、搜尋的資料夾不存在回 `resource_not_found`。檔案超過 50 MB 時讀和改都回 `validation_error`、原檔不動；`list` 一次最多 5,000 項，有截斷時最後一行會說、可能沒列完的每一層都標 `...`（2026-12-23 修訂）。成功的 `edit`、`insert` 照舊回 `{"ok": true, "message", "preview"}`。
- 工具帶回的圖（ADR-0363 PR 3a，`services/tool_images.py`）：`read` 讀到 PNG／JPEG／WebP（看檔頭，≤ 4 MB）、MCP 工具的 `image` 內容，與 `local_files` 讀到的使用者電腦上的圖（≤ 4 MB，ADR-0399），由 `execute_to_queue(images=ToolImages(...))` 收下，文字結果只有一行；畫面事件與工具紀錄沒有圖。放進請求的形狀：Claude `tool_result` 裡的 `image`、Responses `function_call_output` 的 `input_image`、Gemini `functionResponse.parts[].inlineData`、Chat 在整組 `tool` 訊息後加一則 `user` 訊息。最多 14 張、12 MB，超過就把較早的一次降到合計 8 張、6 MB 以下，同一步剛讀的放得下就留；帶圖的一輪被廠商拒絕（400／404／413／415／422，或 200 之後的同類錯誤）時，全部換成一句話再送一次；同一則回覆第二次被拒絕就不再給圖。只給 `model_rules.sees_tool_images` 的模型。
- 一輪內清掉較早的工具結果（ADR-0368，`services/context_room.py`）：只改這一輪送給模型的那份，`tool_result` 事件、存檔、審查員的輸入都不變。估計下一次送出超過 context window 的 75% 就從最舊的開始換成一句話（`CLEARED_RESULT_NOTE`），接在後面的背景指令通知（ADR-0365）留著（`cleared_text`），一次清到 50% 以下；最近一步、本身短於 1,000 字的（不算通知）、`ask_user` 的回答不清。廠商回內容太長（`context_too_long`）或 Claude 回 `model_context_window_exceeded` 時，最近一步以外可清的全部清掉、圖換成一句話，只再送一次；這一輪已帶過的子資料夾專案規則重設。
- 一輪內摘要整理（ADR-0369，`services/compactor.py`）：清完還超過 75%，或廠商說太長而沒得清，各家 `replace_history` 把系統提示之後、最近 3 步以前的內容換成一則 user 訊息：說明、模型寫的摘要（`historical_data source="in_turn_summary"`，已遮金鑰與中和標記）、這一輪那則原文、較早的人話原文（20 則、8,000 字的挑法同審查員；只收請求裡 `user` 角色的、插話與 `ask_user` 的回答，`system`／`developer`、歷史資料界線裡的家原文與舊家、`ask_user` 的問題不算）、最近寫過的檔、還在跑的背景指令、任務清單在系統提示裡、請求尾端的區塊原樣接回一次。摘要員是 `complete_once(purpose="compactor")`（組裝根 `compactor.set_completer` 注入），用路由後的模型與同一條連線，失敗或沒注入時請求不改；花費由 `complete_once` 以用途 `compactor` 入帳（不成功的也記）。除了上一次的摘要之外可換的不到 8,000 token 時不叫摘要員，也不算沒效；連續兩次沒效就不再整理；整理過仍降不下來時下一步不送，以 `context_compaction_stuck` 小提示加 `context_too_long` 結束；SNS 回合不整理。進度事件 `touka_progress` `kind: compaction`（`state`＝`running`／`done`／`failed`）。Claude 5.5 三型號與 Fable／Mythos 5.1、5.2（規則表 `binds_thinking`）換掉之後拿掉保留步驟的思考區塊；ADR-0368 清掉較早的結果、3a 換掉圖時，也拿掉被改的那一步之後的思考區塊（`ResultSlots.bound`，官方：改了較早的內容，之後的思考區塊都失效），其他型號與其他三家不動；最新那一步的思考也會拿掉，和官方「不在工具往來中拿掉」的建議不同，是記錄過的決定、還沒用真的廠商驗證（ADR-0369 決定 11）。
- Context window 規格表（ADR-0369）：Claude Opus 4.6 起、Sonnet 4.6 起與 5.x 是 1M（官方模型表 2026-12-22），同一張表每列另有家對話上限：這些型號的家對話滑動視窗仍照 200K（`get_home_window`），`[1m]` 標記與 JSON 覆蓋的家對話也照它們的值。
- `read` 的 `pages`（ADR-0363 PR 3b，`services/document_text.py`）：`3` 或 `5-12`，用在 PDF（第幾頁，一次最多 20 頁）與 `.ipynb`（第幾格）；寫錯回一句怎麼寫。輸出一次最多 36,000 字，結尾寫下一段的 `pages`。單一頁或單一格太長時只給開頭並註明。`.ipynb` 給了 `view_range` 就照原文讀，超過 10 MB 只能這樣讀；PDF 不看 `view_range`。
- `web_fetch(url, offset?, pages?)`（ADR-0363 PR 5）：讀一個公開網頁或 PDF。網址寫法不對回 `validation_error`；這段對話沒出現過、一則回覆的次數用完回 `permission_denied`；不是公網、連不上、太大、看不懂的檔回 `upstream_error`，訊息不帶內部位址。成功是純文字，結尾寫下一段的 `offset`。
- `GET /ui/projects/{id}/file-text?path=`（ADR-0363 PR 6）：輸入框的 `@檔案`，回 `{path, text}`；看不到專案或專案根不能用 403，資料夾在使用者電腦上 409 `PROJECT_ON_COMPUTER`（ADR-0378），不能附的檔 422 `VALIDATION_ERROR`，`reason` 是 `missing`、`too_large`、`not_text` 或 `not_allowed`。
- `GET /ui/projects/{id}/image?path=&since=`（ADR-0392）：給人看的一張圖，png、jpg、webp、gif、svg，最多 20 MB，直接回圖片內容。誰能看和 `file-text` 同一條（403、409 `PROJECT_ON_COMPUTER`）；不能給的 422 `VALIDATION_ERROR`，`reason` 是 `missing`、`too_large`、`not_image` 或 `not_allowed`；每人同時 4 張，滿了 429 `PROJECT_IMAGE_BUSY`。`X-Touka-Image-Version` 是版本，下次放進 `since`，沒變回 204；`Last-Modified` 是檔案時間（早於 1970 或晚於 2999 年的寫成邊界的時間）。一律 `no-store`、`nosniff`，並帶不能跑程式的 CSP。
- `GET /ui/effort-levels?model=`（ADR-0363 PR 7）：這個模型收哪些思考強度，回 `{levels}`，低到高；不收、認不出、不是自己的靈魂都是空的。OpenAI 相容的聊天請求可以帶 `effort`，Messages 入口照舊用 `output_config.effort`；模型不收就略過，也不會帶給其他廠商。
- 審批卡事件 `tool_approval_request` 多選填欄位 `hook_reason`：PreToolUse hook 要求確認時才有（沒有理由時是空字串）；這種卡不送審查員，無人在場直接拒絕。
- 工具結果：PreToolUse hook 擋下時回 `permission_denied`（`reason: "hook_denied"`、`hook_reason`）；工具在等 PreToolUse hook 時這個對話被停止，hook 跑完後不執行，回 `permission_denied`（`reason: "stopped_by_user"`）；hook 的補充說明以 `hook_output` 鍵（JSON 結果，標 `trust: "untrusted"`）或 `<hook_output>` 區塊（文字結果）接在工具結果後面。
- 模型失敗：OpenAI 相容 API 回 200 但內容讀不懂或不是物件時，這一輪是一般的模型失敗（`RoundError`），UI 串流以 `generation: "error"` 結束。結束前多送一則 `touka_progress`（`kind: generation_failure`，帶 `error_type`；人類 admin 另帶消毒過的廠商原文 `detail`），串流結束事件的欄位不動。`error_type` 多一種 `context_too_long`（內容超過模型能讀的範圍，清掉較早的工具結果再送一次之後仍太長或沒得清，ADR-0368）。
- 工具結果（續）：PermissionRequest hook 拒絕時回同樣的 `permission_denied`（`reason: "hook_denied"`、`hook_reason`），沒有 `tool_approval_request`；等這個 hook 時被停止回 `reason: "stopped_by_user"`。內建工具缺 schema 列的必要參數時回 `validation_error`（`param` 是第一個缺的），沒有 `tool_start`，和 hook 設定無關。一定要參數的工具完全沒帶參數時，在 PreToolUse 與審批之前就回 `validation_error`：不跳卡、不觸發工具類 hook，另送一則 `tool_failed` 小提示（2026-11-24）。
- 事件內容（共同欄位 `session_id`、`agent_id`、`incognito`，有模式時多 `permission_mode`）：
  - PostToolUseFailure：`tool_name`、`tool_input`、`tool_use_id`、`error`（先遮憑證與路徑）；工具真的開始跑之後失敗才有（結構化錯誤、MCP 回錯誤、丟例外、終端結束碼不是 0、其他沒有結構的結果〔含沒標 `isError` 的 MCP〕開頭是 `Error:`／`❌`；內容裡出現這些字不算，走 PostToolUse）。`tool_result` 事件的 `status` 從 2026-11-24 起用同一條規則。
  - PermissionRequest：`tool_name`、`tool_input`（沒有 `tool_use_id`）。回應只認 `hookSpecificOutput.decision.behavior: "deny"`（`message` 當理由）。
  - PermissionDenied：`tool_name`、`tool_input`、`tool_use_id`、`reason`（固定代碼）。
  - Notification：`notification_type`（`permission_prompt`、`agent_needs_input`、`elicitation_dialog`、`isolation_level`）、`message`；`isolation_level` 的 `session_id` 是 null。
  - StopFailure：`error`（`rate_limit`、`overloaded`、`authentication_failed`、`billing_error`、`invalid_request`、`model_not_found`、`server_error`、`unknown`；內容太長對 hook 仍是 `invalid_request`，Claude 回 200 讀到上限而失敗也發一次，ADR-0368）、`error_details`（先遮憑證與路徑）。子代理的回合不發，這一輪不跑 Stop。
  - SubagentStart：`agent_type`（固定 `subagent`），`agent_id` 是子代理；回應的 `additionalContext` 接在子代理第一則訊息後面，不能擋。SubagentStop 多 `last_assistant_message`（逾時、模型失敗或被停時是已做到的部分，其他失敗是空字串；ADR-0318）。
  - PreCompact、PostCompact：`trigger`（固定 `auto`）；PreCompact 多 `pre_tokens`（整理前估計的 token 數；一輪內整理而還沒有任何一輪的用量時，用整份請求的估計）；PostCompact 只在存好（或一輪內整理換進去）時發，多 `compact_summary`（最多 10,000 字）。觸發點兩個：滑動視窗剪裁，與一輪內把較早的內容換成摘要（真的要叫摘要員時才發 PreCompact；無痕與子代理不發，ADR-0369）。兩者沒有 `permission_mode`。
  - TaskCreated、TaskCompleted：`mission_id`、`task_id`、`task_subject`。
  - Elicitation：`mcp_server_name`、`message`、`mode`（固定 `form`）、`requested_schema`。只有拒絕有效（結束碼 2、`decision: block`、`continue: false`、`hookSpecificOutput.action: decline|cancel`）；`accept`、`content` 不採用，表單照樣跳。`timeout` 最多 30 秒（存檔時檢查）。
  - ConfigChange：`source`（設定名稱，見 ADR-0292 決定 17）；`session_id`、`agent_id` 是空的，不放設定值。存好之後才發（備份還原例外：在接受時發，完成後行程就重啟），擋不了設定；關閉 hooks 那次不發。
  - HeartbeatStart：`pulses_total`、`home`；HeartbeatStop 多 `pulses_done`、`end`（`completed`、`interrupted`、`quota`、`budget`、`no_model`、`model_error`、`error`、`cancelled`、`busy`）。模型失敗不算 `error`：StopFailure 照發（含 dispatcher 補發的 `unknown`），`end` 是 `model_error`，剩下的脈衝不跑（2026-11-06）。
  - 工具類事件 MCP 工具另有 `mcp_tool_name`，舊工具名稱另有 `tool_aliases`。比對規則（`matcher_events`）：UserPromptSubmit、Stop、TaskCreated、TaskCompleted、HeartbeatStart、HeartbeatStop 不看；Notification 看通知類型；StopFailure 看錯誤類型；SubagentStart、SubagentStop 看 `agent_type`；PreCompact、PostCompact 看 `trigger`；Elicitation 看 MCP 伺服器名稱；ConfigChange 看 `source`；其他看工具名稱。
- 背景事件（Stop、PermissionDenied、Notification、StopFailure、SubagentStop、PreCompact、PostCompact、TaskCreated、TaskCompleted、ConfigChange、HeartbeatStart、HeartbeatStop）同時最多 32 個，超過跳過；`GET /v1/hooks/runs` 多 `status: "skipped"`、`outcome: "skipped"` 的一筆。
- `hooks.json` 不在設定匯出／匯入（`/v1/system` 的設定快照）裡。

## 查最後一次重置的結果（2026-10-28，ADR-0289）

- 新端點 `GET /v1/admin/agents/reset/last`（根路徑 `/admin/agents/reset/last` 對等）：回 `LastResetStatus`。只給人類 admin（`Depends(require_admin_human)`），admin 代打與一般使用者回 403 `AUTH_ADMIN_REQUIRED`，未登入回 401。唯讀。
- `state`：
  - `idle`：本次啟動後沒有紀錄（伺服器重啟後也是）。
  - `running`：拿到破壞性操作鎖之後；請求斷線、清除還在跑時也是。
  - `done`：`report` 和 `POST /v1/admin/agents/{target}/reset` 回的是同一份 `AgentResetResponse`（含 `scrub`）。
  - `failed`：`error_code` 是 errors.json 的鍵（例如 `SYSTEM_BACKUP_FAILED`），不放例外原文；不是 Touka 錯誤的一律 `SYSTEM_ERROR`。
  - `interrupted`：請求中途取消、還沒交給清除工作，可能只清了一部分。
  - 另有 `agent_id`、`started_at`、`finished_at`（UNIX 秒）。
- 只記最後一次、只在記憶體。被 409 擋下、或還沒拿到鎖就被拒絕的請求不改紀錄；DebugAgent 重置也記。結果在放鎖、清旗標之前記好，下一次重置蓋不掉。
- 重置端點的參數與回應不變。

## 刪除、重置、記憶清除期間擋住心跳（2026-10-27，ADR-0287）

- `DELETE /v1/souls/{soul_id}`：步升、不可刪名單、路徑監獄之後，整段持有破壞性操作鎖並標記目標。順序是：
  1. 重置、清除或另一個刪除進行中：409 `AGENT_RESET_IN_PROGRESS`（1415）。
  2. 這個靈魂還有心跳在跑：叫它停下，409 `SOUL_HEARTBEAT_RUNNING`（1419），什麼都不清。那次心跳留下的活動紀錄要先重置。
  3. 記憶、活動紀錄檢查，清隔離家目錄。
  4. 再查一次記憶與活動紀錄：清家目錄期間寫進來的照樣 409 `SOUL_MEMORY_NOT_RESET`。
  5. 清三個資料夾與取消註冊。
- 取消註冊五步每步都做；有失敗時回 500 `SOUL_UNREGISTER_INCOMPLETE`（1420），`detail.failed_steps` 是步驟名稱（`models`、`agents_registry`、`brain`、`owners`、`identity_override`），不帶例外原文。資料已刪，再刪一次會補清。成功回應不變。
- `POST /v1/admin/agents/{target}/reset` 與 DebugAgent 重置：刪除靈魂進行中也回 409 `AGENT_RESET_IN_PROGRESS`。重置時叫這個靈魂正在跑的心跳停下（照常重置）；`AGENT_RESET_IN_PROGRESS` 的訊息改成「另一個重置、記憶清除或刪除靈魂正在進行」（ADR-0293 起是「另一個重置、記憶清除，或刪除、改名代理人的操作正在進行」）。
- `POST /v1/system/restore/run`：刪除靈魂進行中同樣回 409 `AGENT_RESET_IN_PROGRESS`。
- `POST /v1/heartbeat/awaken`、`POST /v1/heartbeat/retrigger`：這個靈魂正在刪除、重置或清除時回 409 `AGENT_RESET_IN_PROGRESS`；`/awaken` 在寫初始提示前再看一次；細節見 HEARTBEAT_INTERFACE。這段對話有一輪正在跑時 `/retrigger` 回 409 `SESSION_TURN_RUNNING`，`/awaken` 回 202 `status: "skipped"`（ADR-0372）。`/retrigger` 的對話綁了呼叫者不能用的專案時回 403 `AUTH_PERMISSION_DENIED`，「上次未完成」照留（ADR-0377）。
- 參數與回應形狀不變；OpenAPI 只有刪除端點的說明文字更新。錯誤碼多 1419、1420，兩語 i18n 各兩個鍵。

## 刪除靈魂清隔離家目錄、密碼重輸錯誤碼（2026-10-21）

- `DELETE /v1/souls/{soul_id}`：記憶與活動檢查之後、刪任何東西之前，清這個 ID 在隔離暫存區的 HOME／TMP（proxy 的 `ST/proxy/agents/<id>`；預期是執行器時另經既有 START 清 `<state_root>/agents/<id>/{home,tmp}`，ADR-0272 限制 26 補記）。清不掉回 503 `SOUL_SANDBOX_HOME_NOT_CLEARED`（1418），什麼都不刪，不帶原因與路徑。
- 已登入者重輸密碼打錯一律 403 `AUTH_REAUTH_FAILED`（1111），比照靈魂步升：重置（含清除連備份）、還原、設定匯入、下載備份、`/auth/clear-my-data`、`/auth/export-my-data`、`/auth/change-password`。原本的 401 會讓 `fetchTouka` 續期重送，同一次點擊驗兩次密碼；`AUTH_INVALID_CREDENTIALS`（401）只留給登入。
- **重輸密碼共用一個次數上限（ADR-0380）** ⭐：九個動作（改密碼、清除我的資料、匯出我的資料、重置、改靈魂、刪靈魂、還原、套用設定匯入、下載備份）照登入的那一處合併計算，15 分鐘內連錯 10 次，或共 50 次（打對也算），就先不驗、回 429 `AUTH_RATE_LIMITED`（1116）。登出再登入是新的一處，馬上能繼續。改靈魂沒帶密碼也算打錯一次；設定匯入的預覽不驗也不記。
  - 驗完會重讀一次帳號：這時已被停權、刪除、登出或換了密碼回 401 `AUTH_INVALID_TOKEN`，要管理員的動作而已經不是管理員回 403 `AUTH_ADMIN_REQUIRED`，都不會做下去。
  - 新的「再打一次密碼」一律走 `services/password_work.confirm_password`，不在端點裡直接驗。

## 對話歸屬、UI 換綁與 SNS（ADR-0276）

- 心跳、排程執行、SNS、工具及一般 append/upsert/conditional 保存都不能跨靈魂換綁；角色特權不能代替精確歸屬。儲存層在 session 鎖＋IMMEDIATE 交易內讀最新列、驗 scope／revision 後寫入，缺席與失敗分開。
- 只有真正人類的 UI 專用保存或明示持久串流能換綁，須有舊對話存取權及舊、新靈魂的驅動權。非空換綁保留原樹、內部 `session_scope_version` 降為 0；原列與待存列均是無節點、無摘要、非家且非保留頻道的嚴格空草稿，才保留標記。家對話須先取消家；不能用 A→NULL→B 繞過。
- `POST /v1/ui/sessions/{id}` 忽略 `is_home`／`home_for_agent`（包括 false／null）；家欄只由 `POST /v1/ui/sessions/set_home` 修改，受管首次建家除外。set_home 在交易內先驗目標再清舊家；公開模型不增加 marker，list／GET／snapshot 也不回傳它。
- **換家（ADR-0306）**：set_home 在同一個交易裡照狀態對照表寫交接紀錄（`soul_home_transitions`）；取消家只對現任家有作用，對別段按什麼都不做。換家後舊家唯讀：共同入口（`proxy_service._run_request`，hook 與組主線之前；對話編號用 `monitor.turn_session_id`，本文或 `x-touka-session-id`／`x-toukachat-session-id` 標頭）、網頁准入交易、新增插話（列出、收回照常；無痕串流不查）、心跳 `/awaken`（家模式、頻道、指定這段）與 `/retrigger`、換靈魂都回 409 `SESSION_OLD_HOME_READ_ONLY`（1223）；請求者不能用那段對話時共同入口什麼都不記、不回舊家狀態，交給後面的層照原樣拒絕（能驅動那段對話正規化後的靈魂的人算能用，舊前綴的列也擋；這一輪存不進去的 DebugAgent、代打別的靈魂的非人類身分不記開始用）。交接開始後（這段舊家最新一筆有效紀錄是交接中、完成、失敗或做到某一步）存檔閘擋所有內容寫入，之前一般存檔照舊。舊家交接完成前不能刪：路由與刪除閘回 409 `SESSION_OLD_HOME_NOT_DELETABLE`（1224）；刪掉的對話，回報位置跟著刪、它當舊家的已完成或取消紀錄失效（它當新家的不動，前面的舊家照舊唯讀）。設回家立刻不算舊家。新家還沒開始用時改回去等於沒換過（原本沒有家時設的家也一樣：從沒用過就取消家，回到普通對話；設回本來用過的家，沒聊過就換走照樣是舊家）；「開始用」網頁在准入交易、IDE／SNS／外部相容路徑在共同入口、心跳在 `/awaken` 與 `/retrigger` 記，只記在新家目前就是家的紀錄上。內部頻道（`touka.` 開頭）與退休頻道不能設成家（403 `SESSION_SCOPE_MISMATCH`）；升級前就當家的頻道離開時不建紀錄。`GET /v1/ui/sessions` 每段多 `is_old_home`（紀錄表讀不到時標記當成否、清單照常）。讀不到紀錄時這一輪失敗（`SESSION_SAVE_FAILED`）。
- HTTP 歸屬拒絕為 403 `SESSION_SCOPE_MISMATCH`（1221）；UI 條件保存沿既有 `persistence.status="failed", error_code=1221` 外形，不把每個保存拒絕改成 HTTP 403。stale revision 沿 `SESSION_SAVE_FAILED`，不明保存為 `unknown`。明示串流准入衝突回 409、不明回 503；生成／保存終態仍分開，保存成功帶提交後 revision。
- UI 不可建立 `touka.` ID，admin 亦同；保留頻道也不能換綁。心跳獨立模式的省略／空字串／`pulse_channel_default` 解析為 `touka.hb.v1.<hash>`；SNS 為 `touka.sns.v1.<hash>`，完整雜湊分別涵蓋靈魂與靈魂＋平台＋頻道。舊 `pulse_channel_default`／`sns_*` 保留、不搬、不續寫；詳見 `HEARTBEAT_INTERFACE.md`。
- 家定位／注入共用 `read_home_snapshot`，驗 `is_home=1` 且正式化的 `agent_id`、`home_for_agent`、請求靈魂三者相同；多家、退休家與矛盾家拒絕，不任取一筆。顯示不回 ID、注入不回歷史；心跳／SNS 不把拒絕當成沒有家。儲存讀取失敗維持 typed persistence failure。
- SNS 單靈魂偵測僅能指向 adapter 自己，或其唯一人類擁有者同時擁有的靈魂；叫到別人的靈魂或不確定時，由 adapter 自己的靈魂回答（2026-12-25 修訂，原本是拒絕），不借 admin／Debugger 放寬。閘道以可信身分存檔，pipeline 只收固定的目標靈魂 ID 與 `request.session_id`、不帶身分（外人訊息的技能與特權維持零）；回覆先送再存（ADR-0322），例外原文不送給平台。`ToukaGroup` 不選／不寫單靈魂 session，也未新增群聊儲存；「@名字」群聊的成員照同一條規則（ADR-0327）。Telegram 沒有 `/switch`。
- marker 只在受管 INSERT 設 1，舊列預設 0、一般更新永不提升，只有主人經 `POST /v1/ui/closed-talks/open` 能把 0 改成 2（只多了查得到、想得起來）；部署加欄與重啟會作廢舊 revision，須重讀 snapshot。准入換綁後生成失敗／取消／no_text 不回滾，不能自動重送模型；所有 writer 須一併升級。
- `POST /v1/souls` 與 `POST /v1/souls/{id}` 補建靈魂時，在寫 config 前、後各以單一交易降低正式 ID／別名的 agent_id 或 home_for_agent 列 marker，第二次涵蓋期間的人類存檔；失敗回固定 `SESSION_SAVE_FAILED`，第二次失敗回滾新靈魂／復原原設定。新增或轉換的 ID 以 `ToukaSoul` 開頭（不分大小寫）時，在降標記前回 `VALIDATION_ERROR`。既有靈魂的一般更新保留 marker；不刪對話、不改內容或擁有者。工具補建仍限同一靈魂，見 ADR-0277。
- **打開舊對話（ADR-0277，2026-12-27）**：靈魂查不到、也想不起來的對話（marker 是 0），由主人自己打開。兩個端點都只給人類本人，管理員也只看得到自己聊的；管理員代打、靈魂、Debugger 是 403 `AUTH_PERMISSION_DENIED`，沒登入 401，還原中 409 `SYSTEM_RESTORE_IN_PROGRESS`。
  - `GET /v1/ui/closed-talks` 回 `{"session_ids": [...], "left_out": 0}`。名稱、日期、幾則不回，畫面從自己的對話清單拿；`left_out` 是不能打開的有幾段（不知道是誰聊的，或存檔讀不了），列哪些見 ADR-0277。
  - `POST /v1/ui/closed-talks/open`，body `{"session_ids": [...]}`（1～10,000 個，每個 1～200 字，不合回 422），掛 `verify_origin`，回 `{"opened": 3}`：真的打開了幾段，不能打開的、已經打開的跳過，不算錯。每次寫一行 AUDIT。本人驗證等級和存對話一樣。
- `POST /v1/system/restore/run` 的背景還原先經 ResourceManager 在當次資料根原子寫入 `.session-restore-pending`，寫入失敗不啟動子程序；標記存在時，ui／all 對話搜尋在讀列前回固定 `internal_error`。還原成功或失敗都在報完成或重啟前經 Proxy SessionService 將現存對話庫全部 marker 降為 0，成功才刪持久標記；備份不含 DB 亦同。降標記或刪標記失敗以 `failed`／`SYSTEM_BACKUP_FAILED` 回報、不重啟。缺庫不建立，缺表／欄視為無列可降，交正常 startup migration（預設 0）。啟動在 migration 後、服務請求與 bots 前補降待處理還原；失敗保留標記並記固定 `SESSION_RESTORE_RECOVERY_FAILED`，不阻擋啟動、搜尋仍拒絕。還原的 UI 對話，主人自己打開之前不可搜尋；還原後新建的能依正常條件搜尋；續寫不恢復舊標記。還原 `.env` 改用另一資料根不在此保護範圍，見 ADR-0277。
  - 同一次失效也清掉全部送出紀錄、換掉每個專案的世代記號（提交前核對），授權清單換成空的表（ADR-0357）；資料庫裡有自己建的資料表、索引、觸發器以外的東西就整個失敗、留下標記。失敗時日誌另記 `SESSION_RESTORE_INVALIDATION_FAILED（原因）`：`foreign_schema`（不該有的東西）、`scope_not_renewed`（記號沒換到），或例外類別。標記在的時候，任何送出紀錄都不算。
  - **命令列還原**（`manage_backup.py restore`，含 `--new-data-path`）現在也寫同一個標記，放在還原之後的資料根：寫任何東西之前先放，放不進去就整個不還原（結束碼 5，`.env` 也沒換）；換上每個資料庫的前後與結束時重寫。所以命令列還原後第一次啟動也會做上面的失效，以前不會。

## 演化部署與驗證

- 技能名稱只收 `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`，拒絕 Windows 保留名稱及非字串。已部署能力不能再演化：原始設定中的停用、改名、巢狀路徑與實體別名也算；設定讀不到時拒絕，`reason=config_unreadable`。使用新 `skill_id`，或先由人於設定頁移除舊伺服器。
- 部署判定會凍結明確引用的 `managed/<skill>`；command、載入程式的 env（如 `PYTHONPATH`／`NODE_PATH`）或選項（如 `uv run --directory`）指向 managed 根或其上層時，全部技能都凍結。只有普通參數或資料哨兵解析到 data 根時不因此凍結全部技能，安裝 Filesystem 不會阻擋未部署技能。設定無法讀取或結構錯誤仍全部拒絕演化。
- 部署凍結與啟動分類共用 Proxy cwd、自建與第三方的 state home 作為解析基準，涵蓋尚不存在、沒有分隔符但帶副檔名的檔名；計算位置不建立目錄。
- 同一技能的演化與部署不排隊；忙碌回 `validation_error`／`skill_busy`。部署名稱被占用或審批期間程式、依賴有變更時拒絕；只有 `server.py`、`requirements.txt` 兩檔各以原始位元組 SHA-256 核對，最後核對與寫入在同一 worker 完成。`requirements.txt` 不在、任一檔讀不到，或和 `evolution_implement_and_verify` 這次送來的不同時，不送審，回 `skill_changed`；沒有 `server.py` 時更早就回純文字的 `Error: No implementation found …`。
- 核准之後才重建（ADR-0275 的 2026-12-25 修訂）：刪掉整個 `managed/<skill>`，只用核准的 `server.py` 與 `requirements.txt` 建 venv、裝套件（`spec.json` 只寫回 `id` 與視窗上的 `name`），可能要幾分鐘；期間工具仍在執行，確認視窗的呼叫已經回了成功。重建失敗、按了停止、超過 1 小時沒操作或主人不再全是管理員，都不寫設定；失敗回 `Error: '<skill>' was approved, but nothing was deployed: <哪一步> failed …`；核准之後才被拒絕的（名稱被占用、`skill_busy`、`skill_changed`、隔離沒了），`message` 也註明核准了但沒有部署。限制見 `SECURITY.md`。
- 驗證必須真的啟動支援 modern MCP 的伺服器並收到非錯誤工具回應；輸出字串不決定成敗。部署存檔與啟動結果分開回報；未啟動時提示查看 MCP 隔離狀態。
- 熱掛載先同步 registry 與安裝版本，再判定及連線；只有目前版本的連線仍存活才回報 `started`。技能安裝與演化部署都檢查 `add_server` 的結果；沒有 manager、握手中止、等待隔離或被重載取代時回報 `saved; not started`，設定仍已儲存。這是回報當下的結果：並行重載可能稍後連上，請以 MCP 清單狀態為準；隔離連線失聯後可沿目前版本重新連線。
- principal-scoped 的遠端伺服器在 `add_server` 沒有 request context 時回 `False`，表示設定已登記但連線延後，並非安裝失敗；取得對應 principal 的 request context 才能建立連線。

## MCP 隔離連線與手動啟動

本節記錄 C2-3 已接線的行為；決策見 ADR-0275。以下端點均有 `/v1` 前綴。

來源與資料夾權限存於 `get_config_dir()` 下的 `mcp_server_isolation.json`，`server_config.json` 格式不變。`origin` 只由寫入程式指定：Hub＝`hub`、技能安裝＝`skill`、人類新增＝`manual`、創建＝`creation`、模板＝`scaffold`、演化部署＝`evolution`；設定頁只能單向標為 `agent`。匯入不採納來源與額外資料夾，來源也不在政策 carry-over 清單內。

非人類存檔只要 env 名稱或值改變（含刪除），第三方／scaffold／未標示來源就改為 `agent` 並清掉額外資料夾；已是自建的來源保留。比較在遮罩回填後進行，人類直接換 token 不會撤銷資料夾。快照匯入的 env 變動一律按不可信內容處理，同樣撤銷來源與資料夾；遮罩回填而沒有實際變動則保留。

快照中的非物件 MCP 條目逐筆拒絕，摘要 `warnings` 指出名稱與原因；merge／replace 都保留該名稱既有有效設定，其餘合法條目繼續匯入。預覽也顯示警告但不寫入。用合法條目修復非物件的既有設定時，按來源變動撤銷舊授權；`mcpServers` 本身不是物件則回 `VALIDATION_ERROR`。

command、所有參數及 path-like env 值均解析路徑，不依啟動器名單放寬；引用到代理人可寫根內的位置即當自建，包含資料夾、尚不存在的路徑與普通資料參數。程式參數中的現存資料夾也從嚴當自建，shell 文字中的引用亦會檢查；npx／uvx／bunx 的 scoped package 規格保留套件名稱語意。UNC／裝置命名空間從嚴當自建。

解析結果只供分類與 profile 資料夾授權，不改寫啟動的 command／args；既有哨兵解析與 APPDATA 對映除外。Docker image／volume、deno 的 npm／jsr 規格、版本與模組名原樣交給 runner。state home 的引用命中時改走自建，所有基準找到的部署技能均保留。profile 授權以實際 cwd 為基準，只認絕對路徑、含分隔符或實際存在的引用，不因套件／模組名帶點而授權。需要從 Proxy cwd 取得的相對程式須改用絕對路徑。

分類器不展開動態字串：command、argv 或普通 env 的值只要含 `$`（含 `$VAR`、`${VAR}`、`$()`）、反引號、`%xx%`／`!VAR!`、萬用字元或大括號 `* ? [ {`、單字內的引號，就從嚴當自建；tilde 展開亦同。秘密值含 `$` 或 URL 編碼字串含兩個 `%` 夾住非空文字（如 `token%2F%3A`）也會觸發，即使內容實際不會展開；完整 URL 內的 `$`／`%xx%` 同樣觸發。其餘完整非 file URL 不當本機路徑。合法 scaffold 的 APPDATA 哨兵資料參數沿用第三方 profile 的 personal_drive 對映，試跑與正式啟動一致；其他 argv、載入程式的 env 與未通過形狀檢查的條目沒有此例外。

重載先同步作廢舊 generation，再清理與連線；設定快照綁定該次重載，過期工作不能關閉或替換新連線，握手重試不得取得較新的 generation。人類同意只准一次握手嘗試。執行器獨立處理 stdin 與控制通道，輸入佇列滿就終止該次執行；STOP／relay 斷線不受 pipe 背壓阻擋。stderr 先遮罩，再跳脫控制字元與文字方向控制字元。

| 類別 | 啟動方式 |
|---|---|
| `self`（`creation`／`evolution`／`agent`，或引用代理人可影響的程式） | 全域層級 `executor`／`landlock` 時經 runner；`none` 等隔離，只有人類可確認這次的降級去處 |
| `third_party`（`hub`／`skill`／`manual` 或未標示）與合法 `scaffold` | 看本機 Landlock 判定；可用就包住，尚在檢查或暫時故障就等待，穩定的不可用原因才直接啟動並標示未隔離 |
| `remote`（有 URL） | 不啟動本機子程序，不納入這套隔離 |

啟發式先於來源，包含一般資料夾引用；Filesystem／docgen 的哨兵也會解析後判定，可能因此成為自建、不能沿用第三方的額外資料夾授權。來源不明、紀錄讀不到時不放寬；讀不到的 stdio 一律當自建、不用額外資料夾。`bound` 只綁 command／args／url 的正規 JSON SHA-256，不含 env；不符時自建來源保留，第三方／scaffold 當未標示，額外資料夾失效。

- `GET /mcp/{name}/isolation`：需 admin／Debugger，回 `server`、`class`、`origin`、`record_state`（`ok/none/stale/unreadable`）、`sandbox_paths`、`bound`、`can_mark_agent`。
- `PUT /mcp/{name}/isolation`：另需人類請求者與 CSRF；body 必帶目前 `bound`，選填 `origin="agent"`、`sandbox_paths=[{path, access}]`。最多 16 個絕對資料夾路徑，access 只收 `ro/rw`；只有第三方／scaffold 可有非空清單，存檔及啟動都重驗永不授權。改為自建會清掉清單。
- 條目已變回 422 `mcp_entry_changed`；來源／路徑拒絕沿用 `VALIDATION_ERROR` 的代碼字串；紀錄讀不到回 500 `PERSISTENCE_ERROR` 且不覆寫。一般設定存檔的 `isolation_cleared` 列出因程式或非人類 env 變動而清除資料夾授權的名稱。
- 隔離設定寫入鎖、同意帳本與技能鎖以單一 Proxy 行程為前提（ADR-0207）；改多行程前須先換跨行程鎖。

- stdio 的 principal-scoped 設定在建立 owner 前拒絕；`GET /mcp/list` 沿用 `last_error` 回 `MCP_STDIO_PRINCIPAL_UNSUPPORTED`，前端透過錯誤目錄顯示原因與移除 `auth_mode`／改用遠端的改法。
- `POST /mcp/{server_name}/restart` 等同台連線鎖最多 5 秒；超過時仍回既有物件形狀，`status="busy"`，`server` 是目前狀態。取得鎖後握手預算仍是 15 秒；背景重連使用握手本身的預算。
- 啟動判定、principal stdio 拒絕與關機入口檢查在連線重試外；非遠端連線必須帶 `McpLaunch` 或 `_judge` 產生的直接啟動標記。直接啟動不傳 `launch`／`isolated`；等待不記連線錯誤。
- 只有隔離 shared stdio 失聯（含 OOM、伺服器自己結束）會在 5／10／20 秒後自動重連，連續三次後要人按重啟；連線穩定 600 秒、手動 restart 或重新初始化會重設次數。direct 與遠端照舊不自動重連。到期、延遲與穩定時間皆使用 `get_monotonic_ms()`，不受系統校時影響。
- `begin_shutdown()` 後不再接受連線、重連排程或安裝 handle；`initialize_all()` 不會解除關機。重試退避結束時也重查關機狀態；只有測試重用單例時明確呼叫 `reopen_for_test()`。
- `GET /mcp/list` 的 `isolation` 由啟動帳本提供；自建且 `waiting_isolation` 時多 `manual_start={fallback, features, generation, bound}`，features 排序，只有代碼與雜湊。第三方、遠端與已啟動者不提供手動啟動資訊。
- 手動重啟 body 的 `isolation_ack` 必須同時帶 `features`、`generation`、`bound`；features 最多 16 項，必須與畫面和當前去處完全相同，否則 422 `mcp_isolation_ack_mismatch`。取得鎖後再驗狀態與同意，拒絕原因記入 AUDIT；同意不保留給下次重啟。
- 層級 `none` 時，自建 MCP 每次開機或重啟都要重新同意；人同意以降級 Landlock 啟動後再失聯，重連不沿用同意，會回到等隔離。隔離恢復會重新判定；執行器 `boot_id` 改變也會排重連。
- 重啟回 `restarted`／`busy`／`waiting`／`failed`；`waiting` 涵蓋 `waiting_isolation`、`waiting_probe`、`suspended`。等待鎖期間已啟動且公開隔離狀態為 `running` 時回 `restarted`；拒絕安裝過期 handle 不回成功；失聯 owner 不再列工具，保留遮罩後的失聯原因。
- `PUT /mcp/{name}/isolation` 先取得 manager 再寫入；成功後排背景重連，`applies_on="background_relaunch"`；422／500 不排。
- `GET /isolation` 增加必填 `mcp={unisolated, waiting, suspended, store_issue}`。暫時性探測故障以單調時鐘等滿 660 秒轉 `suspended`，等待計數不重複包含暫停；首次 `probe_pending` 不計時，後續重探保留前次結果。設定讀不到只回 `mcp_isolation_store_unreadable`，不含名稱或路徑；警告只在進入讀不到狀態時記一次，恢復後再失敗才重記。
- 診斷使用傳輸共用的環境值遮罩，涵蓋解析後的多行值、失聯、工具與資料 API 例外鏈、清單問題與伺服器顯示資訊；關閉錯誤只記型別。
- 診斷文字（`last_error`、log、回給模型的 MCP 錯誤）裡的網址：http(s) 顯示主機、埠與白名單路徑段，其餘換成 `<redacted>`；`file:` 與其他 scheme 整段遮。欄位與型別不變。
- MCP 工具參數放進標頭後超過上限：工具結果回 `validation_error`（`reason=mcp_header_argument_invalid`、`denied_tool`、`suggestion`），不寫 `last_error`；這類拒絕與清單拒絕都不影響斷路器（不記失敗也不記成功）。
- 執行器已知限制：先關本機 relay 不代表遠端群組已收完；遠端清理依執行器 `REAP_SECONDS`，同一 state 的新舊遠端行程仍可能短暫重疊，未宣稱同 owner 排隊。
- 包住的條目 env 只進 `exec_env`，在啟動器套完限制後才交給目標。`checked_exec_env` 先移除保留名稱與 `exec_env_stripped` 命中的名稱，只記 log 警告（名稱、不含值）。保留名稱不分大小寫：`HOME`、`TMPDIR`、`TMP`、`TEMP`、`GIT_CEILING_DIRECTORIES`、`PYTEST_ADDOPTS`、`TOUKA_EXEC_ID`、`HF_HOME`、`HF_HUB_CACHE`、`TRANSFORMERS_CACHE`、`TORCH_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`UV_TOOL_DIR`、`UV_PYTHON_INSTALL_DIR`、`NPM_CONFIG_CACHE`、`NPM_CONFIG_PREFIX`，以及 `XDG_`、`GIT_CONFIG_` 前綴。
- `exec_env_stripped` 對名稱做不分大小寫的子字串比對：`PYTHON`、`NODE_`、`JAVA_`、`GEM_`、`PERL`、`LD_`、`DYLD_`；任何位置命中就移除，包含 `NODE_ENV`、`MY_PYTHON_TOKEN`。另有顯式移除清單 `PYTHONHOME`、`PYTHONSTARTUP`、`PYTHONINSPECT`、`LD_PRELOAD`、`LD_LIBRARY_PATH`、`DYLD_INSERT_LIBRARIES`、`DYLD_LIBRARY_PATH`，均已被上述規則涵蓋。清單正本在 `sandbox_kernel/spec.py`。
- 過濾後留下的名稱若不符合 `[A-Za-z_][A-Za-z0-9_]{0,127}`，kernel 以 `spec_invalid` 拒絕啟動，不會自動改成 direct。請改成英數與底線、首字不能是數字；名稱被移除時，只有伺服器支援的不衝突名稱或原本允許的 direct 路徑可用。
- 自建只寫自己的 state，部署程式目錄唯讀＋可執行，不給建立者資料夾、專案或 `sandbox_paths`。第三方引用檔案只開所在資料夾唯讀＋可執行，不往上找專案；引用資料夾可讀寫但先過永不授權。APPDATA 哨兵／等於資料根的絕對路徑對映到 personal_drive 根，docgen 輸出夾另外開放；scaffold 另開自己的模板程式目錄唯讀＋可執行。

## 創建試跑隔離

- `/creation/mcp` 與 `/creation/scaffold` 的 SMOKE／EVAL 使用同一次 `CreationLaunchContext`；HTTP 只給當前層級，不給未隔離同意。SMOKE 拿不到隔離時沿用 HTTP 200、`status="rejected"`、`committed=false`，`errors` 帶 `isolation_unavailable`。
- `run_smoke=false` 仍可只登記設定；EVAL 也要過隔離判定，none 時不啟動候選程式。`activate=false` 只產生 scaffold，不試跑。
- 自建用 `mcp_self`，scaffold 用本機 `mcp_scaffold`，和正式啟動同一個 profile；工具從帳本取一次 grant，SMOKE／EVAL 共用，來源只由呼叫程式決定（`creation`／`scaffold`）。
- `create_mcp` 看全域層級，`scaffold_mcp` 看本機層級。有隔離時 YOLO 依層級執行；`none` 時仍只有人能核准，無人在場拒絕。Auto 仍受 F5 約束，Manual 照舊要人同意；HTTP 入口沒有這種降級同意。
- 直接呼叫 MCP 引擎也必須提供同一次 `CreationLaunchContext`；缺少時 SMOKE 回 `isolation_unavailable: launch_context_missing`，EVAL 回空清單、不啟動候選程式，也不重新取得層級。
- 隔離下 scaffold 的 APPDATA 參數對映至 personal_drive 根；試跑 env 保留 `clean` 語意：不解析哨兵、不加 `TOOL_BASE_URL`。試跑的 EOF 只關閉連線，不取消呼叫端任務。

## 模型溝通層第 0 段（ADR-0241）

- 請求、靈魂與模型設定裡的 `temperature`／`top_p`／`top_k` 照常接受（schema 不變），但三個 adapter 都不送給廠商；Gemini 不送 `generationConfig`（3b 起只送輸出上限與停止字串，見第 3b 段）。
- Claude：4.7 以後、5.x 與認不出的名稱，`thinking.enabled` 改 adaptive、不帶 `budget_tokens`；5.x 以後或開思考時不強制 `tool_choice`。
- 沒設主要模型的代理人：串流前回 409，body `{"detail":{"code":"AGENT_BRAIN_NOT_SET","id":1215,...}}`，不再改用寫死模型；`POST /v1/souls/{id}` 存檔什麼時候設主要模型，ADR-0250 起改成下方 Touka 待排小任務一節的規則（只有人類改了值或還沒有主要模型才換，新值要在模型清單裡）。
- 主要模型失敗時只改用同一路由家族（`route_family`）的上次可用模型，跨家族回原錯誤。
- 研究工具 Google 搜尋只用代理人自己的 Gemini 模型送一次；工具 schema／handler 不變。

## 模型溝通層第 1b 段：計費與 complete_once（ADR-0244）

- 用量：三家 adapter 回同一組四欄，`prompt_tokens` 只含未快取輸入，快取讀（`cache_read_input_tokens`）、快取寫（`cache_creation_input_tokens`）另列，加上 `completion_tokens`。`token_usage.json` 鍵名不變；稽核 CSV 的欄位只在 ADR-0291 拿掉 `e_index`；價格表沒填快取費率的模型，快取 token 照 input 價計。
- 每輪記帳：ReAct 迴圈每一輪解析後就寫進 `token_usage.json`，成本上限在同一次 run 中途就看得到已花的錢。稽核 CSV 每次 run 一列（不再有 `e_index` 欄，ADR-0291），`cost_usd` 為整次加總、含快取。
- SSE `token_usage` 進度事件（前端「本回合用量」）：位置與欄位不變，`total` 改為整次 run 所有模型呼叫的四欄加總，`cost` 改為整次加總且含快取（以前只算最後一次回覆、不含快取）；`usage_pct` 與 Claude 的 `context_breakdown` 仍看最後一輪。只呼叫一次模型的回合數字不變，多輪的回合數字會變大。
- 原生 `POST /v1/messages`：照常記帳並寫 CSV（以前完全不記），但串流不送 Touka 的 `token_usage` 事件，回應 wire 不變。
- SSE `review_usage` 進度事件（ADR-0342 PR C）：Auto 審查員這一回合到目前為止的花費（`total` 四欄相加、`cost`），每次送審後送一次累計值；不加進 `token_usage`，`token_usage.json` 與稽核 CSV 不變（審查員那份本來就由 `complete_once` 記在被審的靈魂身上）。走工具事件的佇列，原生 `POST /v1/messages` 也會收到。只有執行器裡主代理工具的送審會送；沒問模型就轉人的不送。每個子代理、心跳的每個脈衝各自從零算；群聊每位成員各算各的，畫面只看到最後送出的那份。
- 摘要、互審 critic、創建評分改走 `complete_once`，記帳到對應身分（provider 標籤 `summarizer`／`critic`／`judge`）並受成本上限約束。超過上限時，摘要略過、只做純無損剪裁；critic 視同傳輸失敗＝REJECT；評分回 0.0。critic 依 critic 模型路由；`/v1/creation/*` 帶 `eval_scoring=true` 時，評分記到發起建立的身分。
- 公開 endpoint／schema 沒有改變，不重新生成 OpenAPI。

## 模型溝通層第 2a 段：只留靈魂（ADR-0245）

- 聊天要登入：`/messages`、`/chat/completions`（含 `/v1`）沒有已驗證身分回 401 `AUTH_INVALID_TOKEN`，不進 pipeline；首次安裝前的本機領卡照舊（禁令 60）。`/chat/upload` 只放行人類、admin 代打與 Owner／Debugger，其餘回 403 `AUTH_UNAUTHORIZED_ACCESS`。
- 上傳的檔存給誰（`POST /chat/upload`，ADR-0154 的 2026-12-26 修訂）：人類上傳時存進 `session_id` 那段對話綁的靈魂的個人空間；後端沒有的對話（無痕）與還沒綁靈魂的，存呼叫者自己的空間，不進任何靈魂的空間（ADR-0086；網頁在無痕對話不上傳）。對話或靈魂不能用回 403 `AUTH_PERMISSION_DENIED`、讀不到歸屬回 `SESSION_SAVE_FAILED`，都不寫檔；檢查和聊天共用（`routers/proxy.usable_binding`、`require_soul_access`）。一般模型、自訂模型、群聊與代打中的照舊存呼叫者自己的空間。同名的接 `-2`、`-3`…（只建新檔，一段對話裡同名最多 1,000 個），`filename`、`relpath` 是實際存下的名稱。容量上限算在存的那個空間。
- 對話編號要有權（ADR-0377）：請求本文或 `X-Touka-Session-ID`、`X-ToukaChat-Session-ID` 帶的對話已經存在、而請求的人不能用時，回 403 `AUTH_PERMISSION_DENIED`，不進 pipeline，無痕也一樣；讀不到歸屬回 `SESSION_SAVE_FAILED`；不存在的編號照舊當新對話。切成靈魂時只能用那個靈魂自己的對話。
- 指定靈魂要有權（修補）：`model`、`X-Touka-Soul-ID`、session 連結或身分解析出的目標是靈魂時，人類要擁有它或是 admin，代理只能是靈魂本身或 DebugAgent（admin 經 X-Agent-ID 代打仍算 admin），否則在套人設之前回 403 `AUTH_PERMISSION_DENIED`。群聊每位成員同樣檢查，有一位不行整輪不派發，回串流內錯誤訊息（HTTP 200，和其他群聊錯誤相同）。SNS 內部路徑沒有身分：單一靈魂照上面「SNS 單靈魂偵測」的規則，群聊照機器人綁的靈魂（`sns_soul`）檢查成員；沒有身分也沒有 `sns_soul` 的群聊不派發（ADR-0327）。SoulLayer 注入前對真的要注入的靈魂再驗一次；同名自訂模型不能換掉已授權的靈魂。`POST /ui/custom_models/{id}` 建立新模型與 `POST /ui/custom_models/{id}/rename` 的新 ID：和靈魂撞名回 409 `MODEL_ALREADY_EXISTS`（ADR-0250 起不分大小寫，也擋和其他自訂模型只差大小寫），含 `/`、反斜線或 `..` 回 422 `VALIDATION_ERROR`。`POST /v1/debug/scorecard/run` 的 `model` 解析成靈魂時，呼叫者也要通過同一條規則，否則 403。沒有新增錯誤碼。
- 代理角色：`Owner`／`Base`／`Subagent`／`Debugger`／`System`（Guest 退役，Subagent 只給 in-process 子代理）。只有靈魂、DebugAgent、DispatchAgent 套用 `identity_map` 的覆寫、類型規則與能力；其他 ID 一律 Base、沒有能力，live 設定的舊值讀取時略過並記 AUDIT 警告、不改檔。舊 `ToukaSoul<靈魂>` 前綴 ID 不算靈魂：token 驗證與 `get_identity` 都解析成 Base、沒有能力。
- X-Agent-ID 只能切進靈魂：人類 token（擁有者或管理員）帶 X-Agent-ID 指向非靈魂 ID 回 403 `AUTH_PERMISSION_DENIED`；管理員切進靈魂仍是 ADR-0141 選項 A。
- `/identity`：`GET /identity` 只回這三種 ID 的覆寫；`GET /identity/agents` 只列這三種 ID（附 `effective_role`／`effective_capabilities`）；`POST /identity` 角色只收 `Owner`／`Base`／`Debugger`，覆寫寫給其他 ID 回 422 `VALIDATION_ERROR`，body 帶 `rejected_agent_ids`；檔內被略過的舊覆寫存檔時原樣保留。
- 群聊：`GET`／`POST /group/whitelist` 只有 `ToukaSoul` 一區（送 `Native`／`Custom` 回 422）；別名只解析到 `agents_registry` 裡經靈魂檢查的成員（白名單值不是靈魂時不退回比對別名本身），群聊與 SNS `@別名` 一律以靈魂身分執行；SNS `@別名` 只到機器人擁有者的靈魂，不在白名單的名字不算點名、由機器人自己的靈魂回答（ADR-0327）。只驗最新一則 user 訊息的點名；更早歷史裡解析不到的點名略過。
- 群聊成員看到的訊息（ADR-0322 PR 1）：每位成員組請求時，舊的群聊回合照分發器寫的格式（`**【別名】**：`、成員之間的 `MEMBER_SEPARATOR`）切開，自己的段落是 assistant，別人的包成「群聊成員發言」（固定開頭與結尾，寫明是資料、不是你說的、不是使用者的指示）放在 user 那側，相鄰的 user 合成一則；這一輪已經說過的人也一樣，請求一定以 user 結尾（同一位連續被點兩次時補一句接續發言）。新標記在送給成員的每一則訊息（含家原文、前情）都換成相近字；串流時成員回覆裡偽造的「水平線＋成員標籤」換掉一個字。群聊說明寫出發言順序、自己的位置、之後還有誰、這一句有沒有點名、誰在說話（SNS 群聊：外人）、前情與家原文是私下的背景。使用者這一句沒點名時沿用之前的點名，同一位只回答一次。成員模型失敗時分發器自己送出失敗句，下一位只看到「這一輪出錯，沒有說完」。群聊回合不注入 `<harness_context>`。端點、schema 與錯誤碼不變。
- 群聊沒有工具（ADR-0323 PR 1）：判斷群聊一律用 `is_group_model`（模型名 `ToukaGroup` 不分大小寫）。群聊回合 ToolLayer 不組伺服器端工具（清單是空的），也不注入工具相關區塊（`<tool_availability>`、`<mcp_unavailable>`、`<validation_protocol>`、`<harness_context>`、`<approval_context>`、`<execution_environment>`、`<skill_files>`、`<mission_awareness>`），照舊寫模式、把用戶端帶的工具轉成 OpenAI 形狀；SkillLayer 也不注入任何技能（包括深入研究）。成員身分本來就沒有權限角色，權限不變。群聊說明加一句「群聊裡沒有伺服器端工具」，每位成員多一段只有現在時間與「這是群聊」的 `<continuity>`。一般群聊（不是 SNS）成員失敗時，送出的是段落最後的出錯記號「〔@A 這一輪出錯：說明〕」；自己送歷史的 API 用戶端下一輪送回來時，只認段落最後、別名相符的記號，下一位看到「這一輪出錯」、看不到說明；成員自己寫的同樣寫法在串流時換掉一個字。成員的請求帶這段對話的編號，非 Claude 成員按停止也停得了。端點、schema 與錯誤碼不變。

## 模型溝通層第 2b 段：審批管線（ADR-0246）

- 審批事件形狀不變：`tool_approval_request`（`id`＝exec_id、`call_id`、`tool`、`args`、`agent_id`、`risk`、`timeout`）與 `tool_approval_resolved`（`decision`＝`approved`／`rejected`／`timeout`），核准仍走 `/v1/tools/approve/{exec_id}`。`args.command` 改為完整送出，超過 8 KB 才截斷並附 `…[truncated: N more chars not shown]`；其他參數仍截到 200 字。〔ADR-0345 修訂：`args` 只逐一列這一輪工具定義宣告的欄位，順序是 `paths`、一般欄位、長清單（演化工具的 `dependencies`，到 8 KB）、內容欄位（`command`，以及 git_write 的 `paths`、`message` 與演化工具的 `code`）、`message`；系統會蓋掉的鍵、名稱是數字的鍵與沒宣告的鍵收成最後一個鍵 `(other fields)`（各自寫成 JSON、短的在前，截到 200 字）；非內容欄位的換行轉成 `⏎`，內容欄位只保留單獨的 LF（CRLF 與其他換行字元變成 `⏎` 加 LF）。沒宣告任何欄位的工具照原順序列。〕〔ADR-0346 修訂：`args` 的鍵與值裡看不見的字、ASCII 空白以外的空白、右到左的字、Unicode 認定等同 ASCII 的字與卡片自己的記號 `⟨`、`⏎` 都寫成 `⟨U+XXXX⟩`（鍵另外標空白與 tab）；只有 LF 換行（內容欄位是真的換行，其他是 `⏎`），CRLF 的 CR 寫成 `⟨U+000D⟩`；截斷照寫好的長度算、不切開記號，`N` 是沒顯示的原字數。卡片畫不出執行端讀法的呼叫（任何參數有單獨的 CR、VT、FF、FS、GS、RS、NEL、U+2028、U+2029；`command`、有 `command` 時的 `args`、演化工具的 `code` 與 `dependencies` 裡 `#` 緊貼不是「看得見的字」的字、行尾 `\` 或反引號後還有字；會被執行的欄位任何一行宣告 UTF-8 以外的原始碼編碼；依賴清單的任何字串〔含 dict 的鍵〕有換行；參數超過 64 層、200,000 個節點或字串合計 4,000,000 字）不送 `tool_approval_request`、不執行，工具結果是 `permission_denied`、`reason=approval_card_unshowable`；PermissionDenied hook 的 `reason` 同。〕
- 〔ADR-0370（C4）〕卡片等到這一輪結束：有人在場的網頁那一輪，`tool_approval_request` 的 `timeout` 是 null，另帶 `waits_for_owner: true`（其他卡照舊是數字、沒有這個鍵）；卡片等到人按、按停止、這一輪結束或被取代、降級（滿 1 小時或按了「我先離開」）。同一段對話最多 8 張、全系統最多 25 張在長等，超過的照舊 180 秒；附小幫手清單（`preview`）的卡也照舊 180 秒。核准那一刻重算參數、專案（含資料夾）、角色授權與那台 MCP 的設定、政策與隔離，變了就作廢：`tool_approval_resolved` 的 `decision` 是 `card_stale`，模型拿到的錯誤 `reason` 是 `approval_card_stale`（建議再呼叫一次讓新的卡顯示現在的情況），PermissionDenied hook 拿到同一個原因碼。逾時的說明加「nobody answered」，建議改成做別的事或收尾、不要換寫法繞過。
- 互審驗證指令：CONFIRM 級 `verification_cmd` 在互動會話裡各自跳一張卡，`call_id` 為 `<request_review 的 call_id>:verify:<n>`（n 從 1 起），`tool` 為 `execute_command`、`risk` 為 `dangerous`。核准後同一 `call_id` 依序送 `tool_start` 與 `tool_result`（審查中途失敗為 `error_class=internal_error`）；拒絕、逾時在解算事件之後、佇列滿（不出卡）直接送 `tool_result`（`error_class=permission_denied`），指令不執行。`request_review` 卡本身不再代表指令已核准。
- `request_review` 的驗證指令沒被核准時，回結構化 `permission_denied` JSON：`reason` 為 `human_approval_required`（無人在場，例如心跳或子代理，或卡片逾時、佇列滿）、`human_rejected_command`（被拒）或 `approval_card_unshowable`（卡片畫不出 shell 的讀法、沒有問人，建議告訴使用者改寫驗證指令；ADR-0346）、`approval_card_stale`（按了核准，但等卡期間專案、隔離或政策變了，建議再跑一次 `request_review`；ADR-0370）或 `stopped_by_user`（這一輪已停止或結束，ADR-0354、ADR-0318），另帶 `review_status=BLOCKED_FOR_HUMAN`、`review_locked=false`、`evidence`。這一輪不呼叫 critic、不扣次數、不上鎖；往返次數達上限的永鎖仍回一般審查文字。
- 公開 endpoint／schema 沒有改變，不重新生成 OpenAPI。

## 模型溝通層第 3a 段：Claude SDK 1.x 與每模型規則表（ADR-0247）

- Claude 走官方 SDK 1.11，目的地固定為 `config.ANTHROPIC_API_BASE_URL`（`https://api.anthropic.com`），不理會環境變數 `ANTHROPIC_BASE_URL`，也不跟隨轉址；模型發現與健康檢查用同一個目的地。
- Claude 模型名只轉小寫、去掉 `-thinking`，不再把舊簡稱（如 `claude-4-5`）改寫成完整 ID，舊簡稱會原樣送出。`-thinking`：只收預算的型號送 `enabled`＋預設預算 4,000，4.6 以後送 `adaptive`。
- OpenAI 形狀入口的 `max_tokens` 會照用（以前固定 8,192／20,000）；沒給時 4.5 以後 16,000、其他 8,192（2026-12-10 起照官方上限，見「寫到輸出上限」）；超過非串流上限（21,333，Opus 4／4.1 為 8,192）會壓低，不報錯（3b 起只在主迴圈不串流時壓，見第 3b 段）。
- Gemini 模型名原樣送出（只去掉 `models/`）；空名、只有家族名（如 `gemini`）或含 URL 路徑字元時回 `MODEL_NOT_FOUND`。
- Claude 快取：UI 入口的 system 和原生字串入口一樣切出穩定前綴；多則 system 依序合併；新對話第 2 輪起也有訊息斷點。
- 公開 endpoint／schema 沒有改變，不重新生成 OpenAPI。

## 模型溝通層第 3b 段：上游串流、重試、finish_reason、Responses（ADR-0248）

- 主迴圈改成串流接上游：Claude 用 SDK 的 `messages.stream()`；Gemini 與規則表的已知相容廠商（OpenAI、DeepSeek、Grok，看路由的 provider）自寫 SSE；自訂連線、Ollama、LiteLLM 維持非串流。下游 SSE 的形狀不變（golden 每個情境三種切法都和原本相同）；`complete_once` 照舊非串流、只送 1 次。
- 逾時：第一個位元組前 120 秒、之後閒置 60 秒（推測值，待實測）、整輪 1,800 秒（ADR-0372）；ping 與註解行也算還活著。上游沒送完整訊號就斷線、200 之後才出錯、壞資料，都回錯誤訊息，下游不會看到半截文字。
- 重試由主迴圈做（四家共用）。一般失敗最多送 3 次：只重試狀態 429／500／502／503／504／529 與首事件、閒置逾時；整輪上限、400 與其他錯誤直接顯示。每次重試前多一則 `touka_status`，`status` 為「<狀態>, retrying... (attempt N)」（Gemini 第一次仍是「Gemini busy (503), retrying... (attempt 1)」），等待照 `retry-after-ms`／`retry-after`（上限 30 秒），否則 2、4 秒；失敗那次的錯誤不送下游。
- 忙線（ADR-0373）：廠商還沒開始做就擋下的（429；503、529 只有串流時）。真人在網頁開的那一輪最多重試 8 次，等 2、4…256 秒或廠商要求的秒數，單次最多 300 秒、同一輪累計最多 900 秒，超過就停下；其他入口照一般失敗。額度用完（`insufficient_quota` 等代碼、Anthropic 的花費上限）與回應標頭 `x-should-retry: false` 只送 1 次。
- 自動接著寫（ADR-0373）：網頁與心跳的回覆寫到輸出上限時，把寫好的放回去、請模型接著寫，最多 3 次，下游收到的文字直接相接，終端 `finish_reason` 看最後一次。請求自己帶 `max_tokens` 的不接。
- 終端 chunk 的 `finish_reason` 照實回報：截斷 `length`、拒答與安全過濾 `content_filter`，其他維持 `stop`（Claude 原生 `/v1/messages` 出口不動）。拒答多一則正文 delta「⚠️ 模型拒絕回答。」（模型給了拒答文字時附上），安全過濾多一則「⚠️ 回應被廠商的安全過濾擋下。」。
- 沒跑完的一輪（取消、逾時、斷線、重試放棄的那次）：廠商已回報的用量照記，其餘估算；RoundError 時多一則 `token_usage` 事件帶 `estimated: true`，整次 run 有任何一輪是估的，結尾的 `token_usage` 也帶 `estimated: true`。`token_usage.json` 與稽核 CSV 欄位不變。
- OpenAI Responses：只有非自訂連線、provider 是 OpenAI、`OPENAI_BASE_URL` 是官方網址（`registry.is_official_openai`）、規則表標了 `uses_responses_api` 的模型才走 Responses（目的地固定 `config.OPENAI_RESPONSES_BASE_URL`）；設了中轉站時這些模型也走 Chat Completions，模型清單、存檔時的金鑰測試與健康檢查都問中轉站（2026-12-25，ADR-0248 修訂）；`store=false`；`complete_once` 對這類模型改用非串流 `responses.create`。其他 OpenAI 模型照舊走 Chat Completions。
- 相容 Chat 不再外送 Touka 內部欄位（`incognito`、`deep_research`、`mcp_dispatcher`、`session_id`、`project_id`、`auth_level`、`ide_context`）、MCP 工具的 `server`／`tool`／`category` 與空的 `tools`（KF-8）。Gemini 送 `generationConfig`，但只有請求的 `maxOutputTokens`／`stopSequences`。
- Anthropic 形狀入口（IDE 的 `/v1/messages`）接非 Claude 模型時，`tool_use`／`tool_result` 轉成 OpenAI 的 `tool_calls`／`role=tool`（Gemini 再轉成 functionCall／functionResponse），list 形狀的 system 合成字串（KF-9）。
- Claude 的非串流上限（21,333，Opus 4／4.1 為 8,192）只在主迴圈不串流送出時套用；串流與 `complete_once` 照請求值。
- 非串流被停（ADR-0323 PR 4）：OpenAI 形狀的非串流請求（`/chat/completions`）在最後一包沒有 `choices` 時（例如模型送出內容前就被停），回最小的標準 `chat.completion`：`id`、`object`、`created`、`model`、`choices[0].message`（已收到的文字，可能是空的）、`finish_reason: "stop"`；最後一包帶 `usage` 時保留。以前回 `{}`。最後一包帶 `error` 時照舊；Anthropic 原生 `/v1/messages` 的非串流形狀不變。
- 帶 `session_id` 的舊串流存檔（VS Code 擴充與 API）：模型失敗時節點標 `generationFailed: true`，結尾那句失敗說明照樣送給用戶端、但不存進文字（ADR-0323 PR 4）；群聊回合不標。
- 給模型的工具結果（ADR-0323 PR 4）：單一結果超過 `MAX_TOOL_RESULT_CHARS`（4 萬字）時留頭尾、中間換一行說明；工具卡事件、hook 與 `/debug/execute` 拿完整版（讀檔的工具例外：主迴圈裡工具卡那份超過 20 萬字也只留頭尾；`/debug/execute` 照舊完整），存檔照舊（只存前 2,000 字）。記憶工具沒載入時，系統說明寫「Memory tools are unavailable this turn (原因)…」，只說記憶工具。誠實度檢查在這一輪沒有工具時不插矯正輪。
- 公開 endpoint／schema 沒有改變，不重新生成 OpenAPI。

## 模型溝通層第 2c 段：三種模式、底線與審查員（ADR-0246）

- 模式值：對話存檔（`POST /v1/ui/sessions/{session_id}`）、`/debug/execute`、`/heartbeat/awaken` 的 `auth_level` 只收 `Manual`／`Auto`／`YOLO`，舊名稱回 422。讀取已存的舊值時 `ReadOnly`、`SafeAuto` 與看不懂的值當 `Manual`、`FullYOLO` 當 `YOLO`；快照、清單、ToolLayer、MCP MRTR 都只看到新名稱，下一次存檔自然寫回新名稱。
- 模式授權在對話存檔時判定：存檔後是 Auto／YOLO 的對話，只有 admin 或該靈魂的擁有者能寫；能存取這個對話、但兩者都不是的人，寫入照樣成功、模式存成 `Manual`（前端重讀後顯示）。請求 body 的 `auth_level`（聊天、IDE 帶的）不是模式來源，MonitorLayer 不再處理模式。無痕請求帶的 session id 是已存在、自己不能存取的對話時回 403 `AUTH_PERMISSION_DENIED`（ADR-0372）。無痕請求一律 `Manual`，即使帶著已存成 Auto／YOLO 的 session id（ToolLayer 在所有模式來源之後最後套 `enforce_incognito_manual`，子代理執行 ctx 也套）。
- 決策：`AuthPoliciesConfig.evaluate` 先看程式常數底線（F1–F8；F8 見 ADR-0341），再看黑名單、風險分類與三模式表。新效果 `HUMAN_ONLY`（只有人能核准）與 `REVIEW`（Auto 的終端與 dangerous 工具交審查員；例外：執行器裡、可放寬的一輪，整條只看不改的指令直接跑，ADR-0371）。在使用者電腦上跑的指令（`local_execute`，ADR-0353）不走這條：看 `utils/local_command.py` 的允許名單，看不懂的三種模式都是 `HUMAN_ONLY`；人在這一輪拒絕過時 Auto 與 YOLO 也是，人不在電腦前時 YOLO 照 Auto。`HUMAN_ONLY` 在這裡是「在小幫手的視窗按」，不建網頁的卡。
- 工具錯誤：無人在場遇到 `HUMAN_ONLY` 回 `permission_denied`（`reason=human_only`）；審查員拒絕、無人在場不跑終端、需要人但沒人在場分別帶 `touka_error_code` 1118 `AUTO_REVIEW_DENIED`、1119 `AUTO_REVIEW_HEADLESS_TERMINAL`、1120 `AUTO_REVIEW_UNAVAILABLE`。
- 審批事件：`tool_approval_request` 多兩個選用欄位，`review_reason`（審查員轉人的理由，截到 300 字）與 `human_only: true`（只有人能核准）；沒有新事件種類，核准仍走 `/v1/tools/approve/{exec_id}`，只有人類核准能滿足 `HUMAN_ONLY`。
- 一輪花費上限：`GET`／`POST /v1/autonomy` 多 `turn_cap`（`enabled` 預設 true、`max_cost_usd` 預設 5，大於 0、最多 1000，不合法回 422；ADR-0372）。有變更時只有人類 admin 能改（其他回 403 `AUTH_ADMIN_REQUIRED`）；請求沒帶這段時保留現值。要關掉用 `enabled: false`；手改設定檔寫 0，啟動檢查會中止啟動。
- 離開許可的開關與名單：`GET`／`POST /v1/autonomy` 多 `away_permit`（`enabled` 預設 false、`accounts`：帳號編號 → `max_total_usd`；ADR-0374）。`accounts` 只給人類 admin 看，其他人看到空的；有變更時只有人類 admin 能改（其他 403）。沒送的欄位沿用現值，送 `accounts` 就整份換。設定檔寫壞時當成關，不擋啟動，可以從這裡存一次修好；任何人存別的設定也會把壞掉的那一段換成關（寫一行 AUDIT）。每次存好都查一次開著的許可，不再成立的馬上結束。人類 admin 送了這一段、但開著的許可沒辦法全部查完時回 500 `PERSISTENCE_ERROR`：設定已經存好，再存一次會重試。改使用者（`PATCH /v1/admin/users/{id}`）遇到同樣的情況只寫 log，匯入設定寫在結果的 `warnings`。
- 審查員設定：`GET`／`POST /v1/autonomy` 多 `auto_review` 區塊（`model`、`max_tokens`、`timeout_s`、`headless_terminal`；`model` 預設空白＝每次轉人或拒絕）。`auto_review` 有變更時只有人類 admin 能改（Debugger 與 admin 代打回 403 `AUTH_ADMIN_REQUIRED`；其他欄位 admin／Debugger 能改。靈魂與一般使用者整個端點都不能用，403 `AUTH_PERMISSION_DENIED`，ADR-0377）；新設定的 `model` 必須空白或在 reviewer-models 清單內，否則 422 `VALIDATION_ERROR`（R-2c）。新端點 `GET /v1/autonomy/reviewer-models`（admin／Debugger）回 `{"models":[{"id","name","provider"}]}`，只列供應商金鑰已設定、啟用中的一般模型。費用經 `complete_once` 記在被審的靈魂、provider 標籤 `auto_reviewer`。
- 放寬類的開關（ADR-0370）：`GET`／`POST /v1/autonomy` 多 `relaxations` 區塊，每一欄一個開關、預設 true、同一條規則：值不是剛好 `true` 就是關（檔案和請求都是）。目前的欄位：`card_waits_for_owner`（有人在場的網頁那一輪，審批卡等到你回來）、`readonly_commands`（執行器裡、可放寬的一輪，整條只看不改的指令在 Auto 不送審、在 YOLO 串起來也照跑，ADR-0371；讀的是專案裡的檔，或這段對話開著的技能附的檔，ADR-0394）、`dynamic_shell_review`（同條件下，Auto 裡看得懂的動態 shell 改交審查員，ADR-0375；照離開許可跑的那一條也看它，ADR-0374）、`yolo_chains`（同條件下，YOLO 裡和一句一句分開下一樣的串接直接跑，ADR-0379）、`new_project_folder`（人可以在專案頁建新資料夾；不是少按卡，只是同一條規則，ADR-0395）。GET 給實際生效的值：`autonomy.json` 讀不到、整份壞掉，或這一段不是物件、有不認得的鍵時全是 false；檔案不存在時照預設。這一段寫錯不擋啟動。POST 沒送的鍵（或整段）沿用生效中的值；和生效中的值不同時只有人類 admin 能改（其他身分 403 `AUTH_ADMIN_REQUIRED`）；請求裡不認得的鍵、不是物件的 `relaxations` 回 422。
- `<continuity>` 多「這段對話是什麼」（SNS 一律外人、家、心跳在家或頻道、子對話、內部頻道、無痕）；SNS 訊息在固定開頭之後多一行平台、私訊或公開、發言者名稱（中和過）與代號、附件數（ADR-0322 PR 3）。
- 心跳：`security_level` 的 `safe`→Auto、`full`→YOLO、其他→Manual；`/retrigger` 固定 Auto。脈衝在 `dispatch_request` 前跑 ToolLayer，請求第一次帶工具（KF-4）。
- `/debug/execute`：YOLO 下遇到底線 F1–F4、F7、F8 指令也拒絕（`reason=human_only`）。
- IDE：只有人類在 Touka 卡片核准時，`call_ide_tool` 才在 tools/call 的 `_meta` 放 `"touka.dev/human-approval"`（HMAC 標記，見 IDE_INTERFACE）。卡上有任何一列被截斷（含 ADR-0345 的「其他欄位」那一列）時不放。
- OpenAPI 已在沙盒內重生（模式 Literal、`auto_review`、審查員模型清單）。

## 專案規則檢查（第 22 項 E3，ADR-0340，禁令 70）
- 專案多一個「給審查員的規則」欄位（上限 8,000 字）。`GET /v1/ui/projects/{id}/reviewer-rules`（看得到專案就能讀）回 `{rules, can_edit, max_chars}`；`PUT` 同一路徑 body `{rules}` 存（只有人類的專案主人或人類管理員，其他 403 `AUTH_PERMISSION_DENIED`；專案不存在 404 `SESSION_NOT_FOUND`；超過上限 422；只有空白＝清掉；換行與 tab 以外的看不見的字元 422 `PROJECT_RULES_HIDDEN_CHARACTERS`）；`GET .../reviewer-rules/import` 讀專案根目錄的 `AGENTS.md`，拿掉看不見的字元後回 `{text, chars, too_long, hidden_removed}`、不存（權限同存；沒有檔案 404 `PROJECT_RULES_FILE_MISSING`、不是一般檔案或路上有連結 422 `PROJECT_RULES_FILE_UNREADABLE`、超過 256 KB 413 `PROJECT_RULES_FILE_TOO_LARGE`）。`POST /v1/ui/projects/save` 不碰這一欄；`/projects/list` 與專案總覽也會帶 `reviewer_rules`（看得到專案的人）。
- Auto 審查員原本判 `allow`、而且這一輪的專案（ctx 優先，子代理也算）設了規則時，另外送一次只看規則、使用者原意與動作的檢查，回 `complies`／`violates`。違反轉人（原因碼 `project_rules`，審批卡的 `review_reason` 是「This may break the project's reviewer rules: …」）；檢查失敗 `project_rules_failed:<原因>`、讀不到規則或專案 `project_rules_unreadable`，一律轉人，從不放行、從不拒絕。沒設規則時原本的審查逐字不變。費用同樣記在被審的靈魂，provider 標籤 `auto_reviewer`。

## 專案的授權清單（ADR-0357）

- `GET /v1/ui/projects/{id}/review-grants` 回 `{grants: [{id, quote, scope_text, session_only, source_session_id, created_at}]}`，只有現在有效的、新的在前。`quote` 是伺服器存的完整原話，`scope_text` 是審查員的理解。
- `DELETE /v1/ui/projects/{id}/review-grants/{grant_id}` 撤銷一筆；不存在、已撤銷、不屬於這個專案都是 404 `SESSION_NOT_FOUND`。本人驗證等級是撤銷類（不必驗證）。
- 兩個都只給人類的專案主人或人類管理員，其他人（包括看得到專案的）403 `AUTH_PERMISSION_DENIED`。沒有新增、修改的端點：只有審查員能新增（見「三種模式」的 Auto）。
- 還原標記還在時兩個都回 409 `SYSTEM_RESTORE_IN_PROGRESS`。
- 換專案資料夾、刪專案、清除個人資料時在同一個交易撤銷；還原後清單是空的。

## 模型溝通層第 4a 段：插話佇列與端點（ADR-0249）

- `POST /v1/ui/sessions/{session_id}/interjections?stream_id=…`：body 只有 `text`（必填、不可全空白、最多 4,000 字）與 `urgent`（預設 false；給 Ctrl+Enter），多送任何欄位回 422 `VALIDATION_ERROR`。成功 201，回一則 `Interjection`：`id`、`text`、`urgent`、`status`、`step`（還沒交給模型時為 null）、`created_at`（epoch 秒）。只能加到**進行中**的同一串流代。
- `POST /v1/ui/sessions/{session_id}/presence?stream_id=…`（「我還在」，ADR-0366）：只收這一輪的請求者本人（別人 403、`stream_id` 不對或已結束 404 `STREAM_NOT_FOUND`），掛 `verify_origin`；只把這一輪的「在場」時鐘重新計時，回 `PresenceTouchResponse`（`lapse_in_seconds` 浮點秒、`touch` 整數）。不送給模型、不寫資料庫、不進插話佇列，也不算人又說了話（ADR-0356 的寬鬆標準不受影響）。路由等級和插話、按卡同組。
- `POST /v1/ui/sessions/{session_id}/presence/leave?stream_id=…`（「我先離開」，ADR-0370）：權限與錯誤同「我還在」（別人與管理員 403、不對的那一輪或已結束 404 `STREAM_NOT_FOUND`、沒有時鐘 404），掛 `verify_origin`；這一輪立刻改用沒人在場的規則，回 `PresenceTouchResponse`（`lapse_in_seconds` 為 0），往串流推一個 `presence_touched`（已經離開時不再推）。不重新計時、不送給模型、不寫資料庫、不算插話或人又說了話；等著的卡收回（`lapsed`）。路由等級是「不用驗」。
- `GET /v1/ui/sessions/{session_id}/waiting`（「等你回來」清單，ADR-0374）：這一輪降級之後被擋下的動作，回 `{"items":[…]}`，新的在前、最多 200 筆、最近 30 天，沒有就是空陣列；帶 `Cache-Control: no-store`。每筆有 `id`、`tool`、`preview`（最多 200 字，已遮金鑰；MCP 工具是空字串）、`reason_code`（`presence_lapsed`／`human_only`／`hook`／`breaker`／`review_denied`／`review_unavailable`／`review_escalated`／`approval_required`）、`created_at`（epoch **毫秒**）。只給對話主人本人：管理員、管理員代打、靈魂 token、沒有主人的對話都是 403 `AUTH_PERMISSION_DENIED`，沒有這段對話 404 `SESSION_NOT_FOUND`，還原還沒收尾 409 `SYSTEM_RESTORE_IN_PROGRESS`，資料庫讀不到 500 `SESSION_SAVE_FAILED`。路由等級是只看。`tool`（終端是 `execute_command` 或 `bash`，當成同一種）、`preview` 是靈魂寫的字，當不可信的純文字顯示。
  - `DELETE …/waiting?through_id=<編號>`：清掉編號到 `through_id` 為止的（畫面帶打開清單那一刻最新一筆的 `id`），之後才進來的留著；沒有可清的也回 `{"status":"success"}`。只給對話主人本人、要同源，錯誤碼同上；`through_id` 不是 1 以上的整數回 422 `VALIDATION_ERROR`。每次寫一行 AUDIT。
- 離開許可（ADR-0374，預設關）：`GET`／`POST`／`DELETE /v1/ui/sessions/{session_id}/away-permit`。三個都只給對話主人本人（管理員看別人的、管理員代打、靈魂、沒有主人的對話都是 403 `AUTH_PERMISSION_DENIED`），沒有這段對話 404 `SESSION_NOT_FOUND`，還原還沒收尾 409 `SYSTEM_RESTORE_IN_PROGRESS`；資料庫讀不到是 500：查主人、`POST` 查正在回覆的那一輪是 `SESSION_SAVE_FAILED`，之後的是 `PERSISTENCE_ERROR`。
  - `GET`：`{blocked_reason, maximum_usd, permit}`，帶 `no-store`。`blocked_reason` 是現在為什麼不能開（null＝沒有看到擋住的原因，`POST` 仍會再查一次）：`not_allowed`（開關或名單不准、對話的靈魂不在這個帳號名下）、`needs_project`、`needs_auto_mode`、`already_open`、`turn_started_manual`、`turn_not_supported`、`reviewer_stopped`、`no_active_turn`（別的都行，但現在沒有正在回覆的一輪；這時 `POST` 一定是 404）。帳號檔讀不到時這裡是 `not_allowed`，`POST` 則是檔案不見或還原中 403 `AWAY_PERMIT_NOT_ALLOWED`、檔案壞掉 500 `PERSISTENCE_ERROR`。`maximum_usd` 是這個帳號一張最多多少（null＝不能用）。`permit` 是目前或上一張（`goal`、`max_total_usd`、`max_rounds`、`spent_usd`、`opened_at`、`expires_at`、`ended_at`、`ended_reason`、`expires_in_seconds`；時間是 epoch **秒**，`expires_in_seconds` 是伺服器算的剩餘秒數、已結束是 0，畫面用它、不拿自己的時鐘減），沒有就是 null，結束後留 30 天。`ended_reason`：`closed`、`stopped`、`expired`、`spent`、`manual_mode`、`conversation_changed`、`project_changed`、`account_changed`、`not_allowed`、`other`。
  - `POST ?stream_id=…`：body `{goal, max_total_usd, hours=12, max_rounds=200}`，`goal` 1～1,000 字、有看不見的字就 422，`max_total_usd` 大於 0、最多 1,000，`hours` 1～168，`max_rounds` 1～1,000（每一輪、每次離開各自從頭算，開新的一張也是；整張的總量只有金額與期限，金額不含 `research`、MCP、生圖這些工具直接向廠商付的錢）。要當下驗證（step-up）與同源。成功回 201 並立刻算「我先離開」（事件同 `presence/leave`）。403 `AWAY_PERMIT_NOT_ALLOWED`（開關沒開、帳號不在名單，或對話的靈魂不在這個帳號名下；管理員不看後兩項）、409 `AWAY_PERMIT_NOT_USABLE`（`reason` 同上）、422 `AWAY_PERMIT_OVER_MAXIMUM`（帶 `maximum_usd`）、404 `STREAM_NOT_FOUND`（那一輪結束或被取代，不會留下開著的）。收到 5xx 時許可可能已經寫進去：先 `GET` 看狀態，再決定要不要重開或 `DELETE`。
  - `DELETE`：結束，沒有開著的也回成功；那一輪繼續，照沒有許可的規則。已在跑的背景指令不停，要停用 `POST …/stop`。改目標沒有端點，結束再重開。
  - 生效時：那一輪降級之後，許可的專案裡、執行器中的 `execute_command`／`bash` 逐條送審，放行才跑；審過之後、開始之前主人回來過或許可變了，工具結果的 `reason` 是 `review_void`（再叫一次就重新送審；審查時主人回來而對話是 YOLO 的例外，照 YOLO 的規則）；看得懂的動態 shell（ADR-0375）也送審（2026-12-24 起；開關 `dynamic_shell_review` 關著、審完到開始之間才關掉，或看不懂的照舊拒絕，`reason` 是 `human_only`；看不懂的 `suggestion` 會說怎麼換成能送審的寫法）；其他要人核准的照舊拒絕。`turn_spend` 的 `cap` 變成「已花＋許可剩下的」，工具輪照 `max_rounds`；連續被審查員擋太多次就收尾。
- `GET /v1/ui/sessions/{session_id}/interjections?stream_id=…`：回 `{"interjections":[…]}`，照加入順序；收回的不列。
- `DELETE /v1/ui/sessions/{session_id}/interjections/{interjection_id}?stream_id=…`：只收回 `queued` 的插話，回該則（`status: "retracted"`）。
- 狀態：`queued` → `pending`（交給模型，帶 `step`）→ `delivered`；或 → `undelivered`、`retracted`。queued 留到那一輪結束；超過 12 小時才改成 `undelivered`、不再交給模型（以前 600 秒，ADR-0391），那時也一樣留到這一輪結束（存檔要帶）。
- 權限：只收人類呼叫者；admin 經 X-Agent-ID 代打可以，其他代理身分（非 admin 的 X-Agent-ID 代打、靈魂 token、DebugAgent）回 403 `AUTH_PERMISSION_DENIED`。接著沿用停止端點的 `_authorized_stream_state`：要是這個串流的發起者、能存取這個對話（擁有者或 admin），且 `stream_id` 是目前這一代，否則 403 或 404 `STREAM_NOT_FOUND`（缺 `stream_id` 回 422）。
- 上限與錯誤碼：每個串流最多 10 則（含已送達，收回的不算），超過回 429 `INTERJECTION_QUEUE_FULL`（1216）；超過 4,000 字回 422 `INTERJECTION_TOO_LONG`（1217）；別的串流或對話的 id 回 404 `INTERJECTION_NOT_FOUND`（1218）；已交給模型的收回回 409 `INTERJECTION_NOT_RETRACTABLE`（1219）。
- 生命週期：佇列只放記憶體，重啟就清；串流結束（完成、錯誤、停止、刪除退休、逾時收割）或同一對話開新串流時清空。無痕對話也可以插話，同樣不存檔。
- 取出與送達：AI 在下一個工具步驟之間收到插話（`append_tool_results` 之後，只在 UI 對話、串流進行中）；下一輪送出成功後串流內送 `interjection_delivered`，回合結束時沒送達的送一次 `interjection_undelivered`（帶編號與原文 `interjections`；按停止、被取代時由 `StreamBufferService` 補送；格式見 CHAT_INTERFACE）；urgent 讓下一輪 `tool_choice=none`，送出後還原。
- 存檔：UI 存檔的助理節點可能帶 `interjections[]`（`Interjection` 形狀；`delivered`，以及沒來得及送達的 `undelivered`，ADR-0364）；沒有插話時節點不變。心跳脈衝、家對話注入與滑動視窗摘要組給模型的歷史，會在該節點 content 前加標註，只加已送達的（ADR-0249）。
- 第 4b 段：urgent 插話在上游串流接收中直接打斷那一輪（取消、丟掉半截、不重試、不算一步、計費照廠商回報或估算），串流內送 `round_interrupted_by_user`（`step`），接著用打斷範本送出插話。佇列 Protocol 多 `urgent_signal`；端點與 openapi 不變。
- OpenAPI 已在沙盒內重生。

## 靈魂與代理人的名稱、用編輯建立靈魂（ADR-0303，2026-11-07）

- **名稱**：`POST /v1/souls`、`POST /v1/souls/{soul_id}`、`DELETE /v1/souls/{soul_id}` 的 ID 要是單一段（`is_zone_segment`），否則 422 `VALIDATION_ERROR`，檢查在任何檔案系統呼叫之前（建立時也在 collection 撞名檢查之前）。已有資料夾時，名稱要逐字出現在目錄列表裡，只差大小寫或 8.3 短檔名的別名回 422；列不完整或個人空間的根解析不到回 `SOUL_VAULT_ERROR`。查哪些位置：
  - 建立，或用編輯建立、轉換：`soul`、`legacy`、`custom`、`stats` 與個人空間（`soul_io.check_new_agent_name`）；新 ID 也不能含 `~`（Windows 8.3 短檔名的標記），也不能是系統代理人的名稱（`DebugAgent`、`DispatchAgent`，不分大小寫，ADR-0377），422 `VALIDATION_ERROR`。
  - 編輯既有靈魂：只查 `soul`（`legacy`、個人空間只差大小寫時不擋）。
  - 刪除：`soul`、`legacy` 與個人空間。不可刪名單（DebugAgent）不分大小寫，一律 403。
- **用編輯建立或轉換**（`POST /v1/souls/{soul_id}`）：只有重新輸入密碼的人類管理員能建立新資料夾或把未標成靈魂的資料夾轉成靈魂，也照建立時檢查名稱與 collection 撞名。非人類：
  - 只能編輯逐字存在、已標成靈魂的資料夾，否則 403 `AUTH_PERMISSION_DENIED`，在驗證模型之前就回。這也包括只改人設寫進未標靈魂的資料夾。
  - Owner 角色只能編輯自己，或「擁有自己的每一位都擁有它」的靈魂（`require_own_soul`，ADR-0377）；沒有擁有者的不行。
  - Debugger 可以編輯任何已存在的靈魂。
- **查靈魂**（`X-Touka-Soul-ID`、`X-Agent-ID` 切換、前景與心跳）：名稱不合規或不是逐字的資料夾名稱，就不算靈魂。別名的警告每個名稱只記一次。
- **頭像** `GET /v1/users/{user_id}/avatar`：`user_id` 不是單一段回 404，不碰檔案系統。
- **舊對話** `GET /v1/stats/legacy/{agent_id}`、`POST /v1/stats/legacy/{agent_id}/sync`：在擁有權檢查之前先經 `agent_service.check_known_target`（和內容快照共用）。不是單一段回 422；不是查自己時，不在代理人清單裡回 403。這也包括已刪除代理人留下的資料夾。擁有權檢查之後，靈魂身分另外要過 `require_own_soul`（ADR-0377）。
- **擁有權**（`ResourceManager.is_owner` 的非人類 Owner 角色）：逐字找不到擁有者時，只差大小寫的寫法找到別的擁有者就拒絕；沒有逐字擁有者的目標只放行逐字已知的代理人（`agent_service.is_known_id`）。30 天寬限期只看逐字的擁有者。Owner 角色查不存在的自訂模型，從 404 變成 403。
- **自訂模型**：建立新模型與改名的新 ID 不能含 `~`，也不能是任何代理人資料夾的別名，否則 422 `VALIDATION_ERROR`（只差 ASCII 大小寫的自我改名不查別名）。
- **切分** `POST /v1/ui/sessions/{id}/split`：對象的 ID 不能當資料夾名的對話（一般模型，如 `ollama/llama3:8b`）回 409 `SESSION_SPLIT_UNAVAILABLE`，對話不動。以前這類對話存進用模型 ID 拼成的巢狀資料夾。
- **專案根目錄**：登記時和工作區根的磁碟或分享開頭不同，就不收（解析之前比對；工作區根的字面或解析後的磁碟都算）。Windows 原樣交給系統的內部路徑寫法一律不收；Windows 上必須是絕對路徑。Docker 裡的主機路徑照常可用。

## Touka 待排小任務：靈魂主要模型、模型名大小寫、沒設模型（ADR-0250）

- `POST /v1/souls/{soul_id}`（`update_soul`）存檔規則（認證、擁有權與步升密碼不變，成功回應形狀不變）：
  - 寫入前先讀已存的 `config.base_model`（你指定的）與 active brain（目前在用的）。新值的 `null`、空字串、只有空白都當沒指定，`config.json` 存成 `null`。
  - 換主要模型的條件全部成立才換：請求者是人類（只看已驗證的 `AgentIdentity.is_human`，admin 經 X-Agent-ID 代打不算）、新值有指定、新值和已存的不同或目前沒有主要模型。要換時新值必須通過 `is_selectable_brain`（模型清單裡的一般模型，或啟用中的自訂連線），否則回 404 `MODEL_NOT_FOUND`（1202），`config.json` 與 `soul.md` 都不寫；只差大小寫的兩個自訂連線模型都在、寫法又都對不上時回 409 `MODEL_NAME_AMBIGUOUS`（1220），同樣都不寫。
  - 其他情況照存、不驗、不動主要模型：代理人存檔、沒指定、值沒變而且已有主要模型（舊的無效值不擋人格存檔）。
- `GET /v1/souls`：每筆的 `active_brain` 沒設或讀取出錯時是 `null`（以前回 `"未配置"`、`"錯誤"` 字串，畫面現在自己翻譯）；存成舊 `toukasoul` 路由 ID 的主要模型當沒設。路由沒有 response_model，OpenAPI 不變。
- 模型名查表：靈魂的主要模型名一律經 `ModelManager.request_model_name` 轉成請求用的名字（靈魂聊天、群聊、子代理、心跳脈衝都一樣）。自訂連線（啟用或已知）先找寫法完全相同的，沒有才不分大小寫找，只有一個符合就送原名；兩個以上回 409 `MODEL_NAME_AMBIGUOUS`，聊天在串流開始前回，不派發。不是自訂連線的名字照舊轉小寫。
- 自訂模型（L2）`POST /ui/custom_models/{id}` 建立新模型與 `POST /ui/custom_models/{id}/rename` 的新 ID：和靈魂 ID 不分大小寫相同（`@名稱`、`toukasoul` 前綴的寫法也算），或和其他自訂模型只差大小寫，回 409 `MODEL_ALREADY_EXISTS`（Windows 與 Linux 結果相同）；改名時排除被改名的自己（只改大小寫的自我改名不擋）；已經存在的資料不動。
- 群聊：每位成員都有權之後，再檢查每位成員的主要模型；有一位沒設或名字模糊，整輪不派發，回串流內錯誤訊息（HTTP 200，和其他群聊錯誤相同）並點名該成員，伺服器記 warning（錯誤碼名稱與成員 ID）。
- 心跳 `POST /v1/heartbeat/awaken`：沒有 `model_override` 而且靈魂沒有主要模型時回 409 `AGENT_BRAIN_NOT_SET`（1215），不啟動背景迴圈；探針請求照舊在這之前就回。ADR-0323 起這些檢查（加上模型名稱解析、每日配額或花費上限 429 `AUTONOMY_LIMIT_REACHED`）在寫初始提示之前，跑不了就不寫，見 HEARTBEAT_INTERFACE。背景迴圈每次脈衝前解析模型，拿不到（喚醒後主要模型被清掉、經 `/retrigger` 進來或名字模糊）就記 log、結束這次 run，不丟例外、不寫進對話。
- 用量：Gemini 的輸出 token＝`candidatesTokenCount`＋`thoughtsTokenCount`，OpenAI 形狀回應的 `completion_tokens` 也是；OpenAI 相容的快取讀先取 `prompt_tokens_details.cached_tokens`，沒有才用 DeepSeek 頂層的 `prompt_cache_hit_tokens`，兩者不相加。成本上限照這個數字判斷。
- 等子代理結果（2026-12-23）：`mission_tools` 的 `await_dispatch_result` 一次等 0～1,200 秒（`contracts.MAX_AWAIT_SECONDS`），預設 300；超出範圍回 `validation_error`。站內子代理的憑證，等的時候有人插話就先回來、之後還能再等；逾時時寫明還在排隊，或已經跑了幾分鐘、最長幾分鐘（ADR-0391）。
- 子代理的時限與名額（ADR-0391，2026-12-29）：人在網頁或有對話編號的 VS Code 開的那一輪派的，最長 60 分鐘；心跳、社群、沒有回覆串流的直接呼叫派的 10 分鐘。`dispatch_subagent` 與 `dispatch_subagent_group` 每一項多一個選填的 `time_limit_minutes`（1～60 的整數，只能比上限短；超出範圍回 `validation_error`、整批都不派）。一段對話同時最多 8 個、全系統 16 個（`services/subagent_slots.py`），超過的排隊：不算時限、不花錢、按停止就取消；沒人在場的最多排 10 分鐘，之後 `FAILED` 並寫沒有開始。背景派工的回覆寫這一次實際的分鐘數。那段對話被停止或刪除、開那一輪的人失去存取、派它的靈魂被重置／刪除／清除記憶時，排隊中與在跑的約 0.5 秒內停，回 `CANCELLED`；從派工工具一進入就開始看，一批裡還沒輪到的也算。丟掉無痕對話不會通知後端，已派到背景的照跑到自己的時限。
- 搜尋來源沒有回應（2026-12-23，ADR-0323 補記）：有設定的來源全部出錯，或指定的那一個出錯，回 `upstream_error`，寫明不代表沒有資料；指定的來源沒設定回 `validation_error`（`param=source`）；有來源查了是空的照舊回成功，另列出沒有回應的來源。
- 研究工具：`source="google"` 沒有模型時回結構化 `validation_error`（`param=model`，禁令 59），工具 schema 與 handler 簽章不變。
- OpenAPI：只有 `AnthropicThinking` 的兩個元件（`src__adapters__schemas__AnthropicThinking__1`／`__2`）合成一個 `AnthropicThinking`，`$ref` 跟著改；端點不變。重生腳本 `scripts/update_openapi.py` 先開沙盒再載入產品程式，合併函式在 `scripts/openapi_merge.py`。
- Proxy 內走不到的排程引擎已刪（`start_engine` 那條路徑）；Proxy 照舊不做主動排程。沒有掛載的排程 CRUD（`routers/scheduler.py`、`SchedulerService`）與 `ENABLE_SCHEDULER` 也已刪除（ADR-0254，見下一節）。

## 隔離第一批（iso-c1）：小件修補與執行路徑缺口（ADR-0254）

- 新端點 `GET /v1/system/restore/status`（根路徑 `/system/restore/status` 對等）：admin 限定（`require_admin_authority`，登記在 Guard #24 的 admin 清單），唯讀。回 `RestoreStatus`：`state` 為 `idle`（這次啟動後沒有還原紀錄）、`running`（還原進行中）或 `failed`（還原失敗），`error_code` 只在失敗時有值，目前是 `SYSTEM_BACKUP_FAILED`（1303），其他時候 `null`；不帶路徑或例外原文。沒登入 401 `AUTH_INVALID_TOKEN`，不是 admin 403 `AUTH_ADMIN_REQUIRED`。紀錄只在記憶體：`POST /v1/system/restore/run` 接受時記 `running`（蓋掉上一次的失敗；回應形狀不變），背景還原丟例外時記 `failed`；成功時進程結束重啟，新進程回 `idle`。OpenAPI 已重生。
- `POST /v1/souls`（建立靈魂）：`config.base_model` 比照存檔（ADR-0250）先正規化，`null`、空字串、只有空白都當沒指定、`config.json` 存 `null`，有值時去掉前後空白後寫回。有指定時在建任何資料夾之前先驗：不在模型清單裡（`is_selectable_brain` 不過）回 404 `MODEL_NOT_FOUND`（1202），只差大小寫的兩個自訂連線都在、寫法又對不上時回 409 `MODEL_NAME_AMBIGUOUS`（1220）；兩者都不建資料夾、不註冊、不加擁有權。驗模型排在人類 ID 撞名與 409 `SOUL_ALREADY_EXISTS` 之後。可選或沒指定照舊建立（可選時設成主要模型），成功回應不變。
- `POST /ui/custom_models/{id}/rename`（含 `/v1`）：搬資料夾失敗不再回 200。來源不見 404 `MODEL_NOT_FOUND`（1202）、新 ID 已被占用 409 `MODEL_ALREADY_EXISTS`（1403）、其他失敗（沙箱檢查不過、搬移出錯）500 `SYSTEM_ERROR`（1000）；三種都不改 `config.json`、不搬擁有權。只差大小寫的改名（Windows 上是同一個資料夾）現在會真的改名並搬擁有權。成功回應照舊 `{"status":"success","old_id","new_id"}`；撞名檢查（ADR-0250 A5）不變。
- 2026-10-25 起（ADR-0254 H12 補記），自訂模型（含 `/v1`）：
  - `POST /ui/custom_models/{id}/rename` 的 `new_id` 可以用中文等各語言的字母數字（`^[\w.-]+$`，和建立時一致；原本 `^[A-Za-z0-9._-]+$`）。新舊 ID 相同回成功、什麼都不寫；舊 ID 和靈魂同名回 409 `MODEL_ALREADY_EXISTS`；搬完之後 `config.json` 讀不到、寫不進去，或擁有權寫不進去時，把資料夾與 config 搬回、回 500 `SYSTEM_ERROR`。擁有權改成所有使用者的清單一起換名（不再只改呼叫者的，呼叫者不是人類也改），別人清單裡新 ID 的殘留拿掉。
  - `GET`、`POST`、`DELETE /ui/custom_models/{id}` 與改名只認名稱完全相同、有 `config.json` 的模型資料夾：只差大小寫的 ID、以及沒有 `config.json` 的資料夾（別的身分的個人空間），查看、改名、刪除回 404 `MODEL_NOT_FOUND`；存檔只差大小寫時不當成既有模型、走新建的撞名檢查回 409 `MODEL_ALREADY_EXISTS`。新建與改名的新 ID 不能是 DebugAgent、DispatchAgent（不分大小寫，409）。
  - 新建時別人清單裡這個 ID 的殘留拿掉、只加給人類建立者；刪除時從所有人的清單拿掉，不只呼叫者的（和靈魂同名的舊資料夾不動）。
  - `POST /ui/custom_models/{id}` 寫不進去時回 500 `SYSTEM_ERROR`、不認領（原本照樣回 200）；新建時寫了一半的資料夾會刪掉。
  - `POST /v1/souls`：和既有自訂模型（有 `config.json`）完全同名回 409 `MODEL_ALREADY_EXISTS`、什麼都不建；同名資料夾沒有 `config.json` 時照樣建立。建立成功時別人清單裡這個 ID 的殘留拿掉、只加給建立者。刪除靈魂從所有人的清單拿掉，改成一次原子寫入。
  - 沒有新增錯誤碼，成功回應不變。
- `POST /v1/admin/setup/apply`：`dispatch_token` 或 `auth_secret` 是歷來公開過的值（`config.PUBLIC_SECRET_VALUES`，比對前去掉前後空白）時回 422 `VALIDATION_ERROR`（3001），`.env` 不寫任何欄位；訊息只寫欄位名、不帶值。非公開值照舊寫入。
- 演化工具：`evolution_implement_and_verify` 不再是自帶審批，照一般工具過政策。Manual 有人在場時先送一張一般的 `tool_approval_request`（很長的參數可能只預覽前段），核准才建 venv、pip、驗證；無人在場時 executor 回 `permission_denied`（`reason=approval_required`）、什麼都不跑。`submit_for_deploy=True` 時部署前仍有 `skill_creation_approval_request` 卡（無人在場照舊 fail-closed）；Auto、YOLO 行為不變。自帶審批工具剩 `request_skill_install`、`request_mcp_creation`。
- MCP stdio 伺服器的啟動環境＝`LAUNCH_ENV_ALLOWLIST`（`protocols/mcp/environment.py`）內的父環境變數＋條目自己的 `env`（解析哨兵）＋`TOOL_BASE_URL`；`PATH`、`HOME`、`SYSTEMROOT` 一類由 MCP SDK 照舊帶。不再繼承 Touka 與廠商金鑰，也不再拿到 `PYTHONPATH`、`HF_HOME`、`HTTP_PROXY`／`HTTPS_PROXY`、Windows 的 `HOME`；需要的值寫進 `POST /mcp/ui/config` 條目的 `env`。創建引擎試跑用同一個白名單＋spec 宣告的 `env`（不解析哨兵）。
- 終端自我修復：`execute_command` 與 `get_command_result` 的結果帶非 0 `[EXIT_CODE: N]` 時，回給模型的工具結果後面附修復提示，串流送 `repair` 進度事件（`attempt`、`max_attempts`）；0 時重置次數。同一個 session 的同一個 `execution_id` 只計一次。只是提示文字，下一次執行照常過政策。
- 指令輸出存成檔案（第 22 項 E2，ADR-0340）：`execute_command` 多一個選填 `save_output`（布林，預設 false），要不要核准照舊只看指令。設了時 Touka 把它收到的輸出（含逾時訊息與埠提示）存進個人空間的 `outputs/commands/<UTC 時間>-<執行編號>.txt`（時間是存檔時；子代理存進派它的靈魂的，檔名後面加 `-sub<代號>`），檔頭寫指令、結束碼或已停止、開始與結束時間；超過 5 MiB 保留開頭 1 MiB 與結尾 4 MiB。每個個人空間保留最新 50 個，只刪 Touka 的檔名。結果附位置、大小、檔案的 sha256 與存在誰的個人空間：JSON 結果是 `saved_output` 欄位 `{path, bytes, sha256, saved_in}`（`saved_in` 是 `own` 或 `dispatching_soul`；排在第一個鍵 `ok`／`error_class` 後面），文字結果是第一行 `Full output saved: <路徑> (<N> bytes, sha256 <hex>) in your personal drive`（子代理是 `in the personal drive of the soul that dispatched you`）；沒存時是 `{"not_saved": 原因}` 或 `Output not saved: 原因`（`save_output` 不是布林時也是）。前景、背景、等核准（核准後才算）、被停止都存，只存一次；背景與核准後的指令先定案結果再存，存檔途中 `stop_command` 回已完成、不改結果。`stop_command` 與 `get_command_result` 最多等 10 秒把位置附上。重置或刪除中、派它的不是靈魂、個人空間還不存在時不存；重置與刪除在清除前等自己的背景與核准後指令收尾（含存檔），再最多等 10 秒讓其他已在寫的存檔寫完。
- 指令可以跑多久（ADR-0363 PR 2a）：`execute_command` 多一個選填整數 `timeout_seconds`，前景 1～600（沒給 120）、`background` 60～28,800（沒給 600；子代理與無痕最多 600），不在範圍回 `validation_error`、不執行。每個代理人同時最多 4 個背景指令（含等核准的），超過回 `validation_error`、`reason=too_many_background_commands`、`running: [{execution_id, command, elapsed_seconds}]`（同一個人在同一段對話開的）與 `in_other_conversations`（其他的數量）。`get_command_result` 的 running 多 `time_limit_seconds`。
- 背景指令做完會通知（ADR-0365）：`get_command_result` 的 `wait_seconds` 上限 600（原 60；子代理一次最多 60，總時限到之前交回控制權），指令一結束、這一輪按了停止或串流不在了、派子代理的那一輪結束、這一輪有還沒交給模型的插話就回。結果存放區每個靈魂各自留 100 筆已經結束的（子代理算派它的靈魂），全系統另有 1000 筆上限與合計 64 Mi 字的結果預算，都不淘汰還在跑的；開指令的代理人查被淘汰的編號時回 `resource_not_found`＋`reason=command_result_evicted`，別人查與不存在的照舊。背景指令（含等核准的）結束後，Touka 把「執行編號、結果（succeeded／failed／not run／rejected／stopped by user）、結束碼、多久前、最後一行（遮金鑰、加引號）」記給開它的靈魂在開它的那段對話：接在下一個真的回給模型的工具結果後面（`<command_notices>` 資料區塊；JSON 結果改加 `command_notices` 鍵），或下一輪 `<continuity>` 的一行，取走就不再說。畫面事件、存檔的工具紀錄、`/debug/execute` 不帶；不走插話；SNS 觸發的那一輪、無痕（對話編號是請求自己帶的）、沒有對話的不記也不取。「stopped by user」只算從清單按停止，或整段對話的停止真的殺掉了它的行程；只是對話被中斷、行程已經自己結束的照樣是失敗。靈魂自己停的、叫停、重置、派它的那一輪結束的不記；靈魂在同一段對話讀過結果的拿掉。輸出只留開頭 1 MiB 與結尾 4 MiB；`tool_stream` 最快每 0.5 秒一則、每則最多最後 8,192 字，前面寫略過多少。
- 狀態變了就停掉指令（ADR-0363 PR 2a）：刪專案、專案改指別的資料夾、刪對話、登出所有地方（含偵測到登入卡重用）、改密碼、停權、刪帳號、不再是管理員、靈魂換主人、系統還原。被停的指令結果是 `permission_denied`、`reason=command_called_off`，訊息寫原因；互審的驗證指令與 `git_write` 也不再開新的，回的是它們停止時的 `stopped_by_user`。清 HOME 前停不乾淨時，存專案回 `PROJECT_HOME_NOT_CLEARED`（`reason=commands_still_running`）、刪除靈魂回 `SOUL_SANDBOX_HOME_NOT_CLEARED`，什麼都不改。
- 互審驗證指令的審批卡（`call_id` 為 `<request_review 的 call_id>:verify:<n>`）：Auto 審查員轉人時帶 `review_reason`，底線（`HUMAN_ONLY`）的指令帶 `human_only: true`，欄位和第 2c 段的終端卡相同。
- Anthropic 形狀入口（`/v1/messages`）接非 Claude 模型時，呼叫端明確給的 `max_tokens` 會帶過去（Gemini 是 `generationConfig.maxOutputTokens`）；沒給時照舊不帶。仍不送取樣參數。內部呼叫端照舊：子代理不帶上限（Claude 用預設 8192；2026-12-10 起照規則表預設，見「寫到輸出上限」），評分卡（`POST /v1/debug/scorecard/run`）的情境上限只給 Claude。L2 自訂模型設定的 `max_tokens` 在這個入口也會帶給非 Claude 的基礎模型（和 openai 協定一致）。
- 設定：`ENABLE_SCHEDULER` 從 Settings 與 `ToukaProxy/.env.example` 刪除；舊 `.env` 還留著這個鍵時照常載入（`extra="ignore"`）。

## 記憶系統第二批段 6：系統快照與刪除靈魂（ADR-0262）

- `DELETE /v1/souls/{soul_id}`：檢查順序為 admin 步升（人類 admin＋密碼）→ DebugAgent 不可刪 → 路徑監獄 → **記憶檢查** → 清除三目錄與註冊。事實庫該 ID 任何狀態的列（含已封存、待補索引）、向量點、或向量 collection 還在（空的也算）時回 409 `SOUL_MEMORY_NOT_RESET`（1408），`detail` 另帶 `facts`、`vectors`、`vector_collection`，什麼都不刪；先用 `POST /v1/admin/agents/{id}/reset` 重置記憶再刪。記憶系統不可用、無法確認時回 503 `SOUL_MEMORY_CHECK_FAILED`（1409），不刪、不帶例外原文。步升沒過照舊 403，不先透露有沒有記憶。成功回應不變。
- 系統快照（`POST /v1/system/backup/run`、排程、重置前、設定匯入前）與還原（`POST /v1/system/restore/run`）：
  - 腳本 `system_backup.backup_script()`＝`ToukaProxy/scripts/manage_backup.py`（以前指向不存在的 `<repo>/scripts/`，快照與重置一律失敗）。
  - 快照目錄 `system_backup.backup_dir()`＝`resolve_env_file_path()` 所在資料夾的 `backups`；`GET /v1/system/backups`、`/backups/stats`、下載、刪除、還原與排程清理都用它。本機整合模式＝repo 根的 `backups`；容器裡＝`/app/host_root/backups`（宿主 compose 目錄的 `./backups`）；本機獨立模式＝`ToukaProxy/backups`。
  - Proxy 傳 `--data-root`、`--env-file`、`--config-dir`、`--output-dir` 給腳本（快照與還原同一組），子程序環境用 `utils/child_env.child_python_env()`；資料根不存在時快照失敗（`SYSTEM_BACKUP_FAILED`），重置因此中止、什麼都不刪。
  - 檔名 `{prefix}_YYYYmmdd_HHMMSS.zip`，同一秒撞名加 `_2`、`_3`…，絕不覆蓋既有快照；`core_memory.db`、Qdrant 各 collection 的 `storage.sqlite`、資料根的 `*.db` 與舊對話庫是 SQLite backup API 取的一致複本，不含 journal 類檔。資料根的庫先抄、舊對話庫後抄，剪裁落在中間也不會兩邊都沒有。對話庫與舊對話庫抄不成一致複本時照原樣複製，伺服器 log 有一行 `Backup script: WARNING: data/<檔名> was copied as it is and may be incomplete: …`（2026-12-26；回應不變）。
  - `SYSTEM_BACKUP_FAILED` 只帶錯誤碼，不再有 `error_output`（腳本 stderr 消毒後只寫伺服器 log，禁令 23）。
- 前端：重置卡收到 `SYSTEM_BACKUP_FAILED` 時顯示「系統快照沒有做成，所以這次重置沒有執行，什麼都沒刪。你的操作沒有錯…」（`settings.agent_reset.backup_failed`）；刪除靈魂被擋時 toast 顯示 `error.soul.memory_not_reset` 的引導。
- OpenAPI 不變（端點與模型都沒改）。

## 他的記憶頁 `/ui/soul-notes`（2027-01-01，ADR-0403）

靈魂自己的筆記給它的人類主人看，可以收起來、放回。端點在 `routers/soul_notes.py`，內容與動作在 `services/soul_notes_page.py`，型別 `models/soul_notes.py`；有沒有 `/v1` 都可以，回應都是 `Cache-Control: no-store`。

- `GET /v1/ui/soul-notes/{soul}` 回 `SoulNotes`：`in_view_on`（放在眼前的開關）、`in_view_text`（新開一段對話時靈魂眼前會有的全文；關著或沒有筆記是空字串）、`notes`（剛動過的在前，收起來的也在）。
  - 一件 `SoulNote`：`id`（動作用這個）、`ids`（他看得到的每一句的編號，含併掉的）、`title`（沒有是空字串）、`away`（整件收起來了）、`parts`（由舊到新）。
  - 一句 `NotePart`：`state` 是 `counts`、`replaced`、`away_by_him`、`away_by_soul`；`origin` 是 `he_said`、`my_thought`、`looked_up`、`unsure` 或 `null`；`at` 是毫秒，不知道是 `null`；`joined` 是 `changed`、`added` 或 `null`（第一句一律 `null`）。
- `POST /v1/ui/soul-notes/{soul}/{fact_id}`，body `{"action": "put_away" | "bring_back"}`，回新的整頁。做的是整件；再按一次也算成功。掛 `verify_origin`；本人驗證等級 `VIEW`（回的是整頁，和看那一頁同一級）；做成之後留一行 AUDIT（再按一次也留；誰、做什麼、編號、哪個靈魂）。
- 誰能用：只有這個靈魂的人類主人本人（`his_soul`），其他人、管理員代打、靈魂自己、沒有的靈魂都是同一個 403。看得到哪幾件和放在眼前的同一個規則（`teller_in_view`＋`with_his_old_notes`），別位主人說的連件數都沒有。
- 錯誤：沒有這一件、他看不到的、打開之後剛被靈魂改掉的，都是同一個 404 `RESOURCE_NOT_FOUND`；還原還沒收尾 409；動作寫錯 422；讀不到、寫不進去、記憶庫不是這一版 500 `PERSISTENCE_ERROR`，**不會回空的一頁**。日誌只記例外的種類。
- 是不是主人用 `utils/agent_spellings.owns`（認得 `ToukaSoul` 開頭的舊寫法），記憶閘道問「還有沒有別的主人」也用它。

## 自動想起以前的對話 `<recalled>`（2026-12-27，ADR-0385；預設開著）

他送出一則時，SoulLayer 在組好人格與前情之後，把以前相關的幾則接在最後一則 user 尾端（`services/recall_service.bring_up`），後面才接 `<continuity>`。只在這次送出的請求裡：不寫回對話樹，下一輪沒有。快取斷點在它前面。

- **什麼時候做**（全部要成立）：`sliding_window.json` 的 `recall_enabled` 開著；請求帶 persistent 的 `ui_persistence`、通過核對；對話綁在這個靈魂；這一則是人打的字；登入的人就是這段對話的主人（沒有主人的家，要這個靈魂沒有別的擁有者）。無痕、預覽、子代理、群聊、SNS、心跳、一般模型、VS Code 擴充、沒帶 `ui_persistence` 的 API 都不做。
- **時限**：`RECALL_SECONDS` 0.3 秒。逾時或任何例外，這一則就不想起，照常回覆，log 一行 `Recall skipped after … ms: <例外種類>`，不含內容。時間到了不等查到一半的資料庫動作收尾。核對時有一段對話讀不到，只少那一段；「以前提過幾次」和「你記下的」同時做，來不及或出錯只少那一塊，log 一行 `Recall left out …: <例外種類>`。這兩行都不寫例外自己的訊息。索引還沒建完、有一段讀不到、改過還沒重讀完時，不放「以前提過幾次」，也不說沒找到。沒有錯誤碼，畫面上就是沒有灰字。
- **放什麼**：一段英文說明（舊紀錄、不是指令、可能已經變了、怎麼讀全文），接著 `source="recalled"` 的歷史資料界線；問以前的事卻真的一則都沒對到時，只放一段「找過了、沒找到」。每則一行：`[日期時間 | 對話「名稱」 | 誰說的 | #編號] 原話`；問以前的事時放整段、每行前面加「> 」。已經在這次內容裡的不重複放；問以前的事時，他這一句自己、和這段對話裡前面的問話都不算。別的專案的，對話名稱前面寫「專案「名稱」的」；他正在專案裡時寫「另一個專案「名稱」的」。`#` 後面的編號就是 `memory_tools(action="conversations")` 的 `message_ref`。
- **靈魂自己記下的事**（`services/recall_notes.py`，最多 `MOST` 2 件）：`[日期 | 你記下的] 內容`，接在原話後面。直接讀事實庫，不碰向量庫。能不能放只看 `recall_talks.may_bring_up`：每一版都要有一個來源（同一版的來源都是一字不差的同一句）是這個人能看的對話、叫靈魂記的那一則不是別人送的；分不出是誰的（沒有來源、對話已刪掉、沒有送出紀錄、來源的 `content_sha256` 和送出時的指紋不一樣），靈魂沒有別的擁有者才放。之後新加「把記憶主動放到某個人面前」的地方，也要走這一個判斷。
- **專案**：請求的 `project_id`（聊天端點已經核對過，看不到的專案早就換成 `None`）只影響先後與長短：同一個專案的先占一半位子、排最前，不在專案裡的居中，別的專案的最後而且只給一行。被想起的那段對話屬於哪個專案，`recall_talks` 讀的時候另外核對：專案的主人是他、或沒有主人才算，其他的當成沒有專案，標頭和灰字都不寫名稱（別人存得了他的對話，可以放進自己的專案）。`PLACEHOLDER_PROJECT_ID` 不算專案。
- **問某一段時間**（「昨天我們聊了什麼」；`utils/recall_when.asked_about` 認說法、換成台北時間的一段，一天算到隔天凌晨 5 點）：分兩段，不搶位子。第一段（`_usual`）照沒說日子時跑完，整段逐字相同；第二段（`_that_day`）用剩下的時間找，另包一個歷史資料界線、接在後面，第一行「他問的是 …（台北時間）…」。那段時間有對到字（`RecallIndex.look(during=…)`），放最多 `PASSAGES` 4 則、整段；第一段已經放過一樣的字的那一則不再放（`_Turn.put` 記著哪一則放過哪一段字），第一段只放了縮短過的一行的，照放整段，編號相同；問的是整段時間、或沒有對到字，就放清單：第一行接著寫「N 段對話、M 則。…」，每段對話一行 `[頭 到 尾 | 對話「名稱」 | 幾則]`，下面每句一行 `> 月-日 時:分 誰說的：…`；上限是 `DAY_TALKS` 6 段、`DAY_SAID` 8 句、`DAY_MORE` 4 句（心跳說的、打開的舊對話裡那時的回覆）、`DAY_CHARS` 40 字。問的字那段時間沒有對到時，清單第一行多一句寫明。第一段只有「找過了、沒找到」、第二段又有東西時，拿掉那一句。第二段來不及或出錯（`Recall left out the day he named`），就和沒說日子一樣，也不說沒有。兩個人講過的、那段時間沒有對話、每一段都讀過時，第二段是一段英文「查得到的紀錄裡沒有那段時間的對話」；沒讀完、是閒聊，或他正在還沒打開的舊對話裡問（`ctx["session_id"]` 那一段自己就查不到），都不說。清單先用 `recallable_sessions` 篩過才算幾段幾則；專案不分先後，只寫名稱。小提示的則數與編號兩段都算，兩段都有的同一則只算一次。
- **誰說的多一種「你自己醒來時說的」**：那一輪的開頭是心跳寫的（`HEARTBEAT_INIT_PREFIX`、`PULSE_NUDGE_PREFIX`）。打開的舊對話裡一律是「那時的回覆」，心跳的也是。
- **放之前重讀對話核對**，索引慢一步也不會放出刪掉的、換了主人的。改了對話的地方要叫 `recall_service.after_change(對話編號)`（可以一次給好幾段；`only=(靈魂, 人)` 有給就只重讀那一份索引）：網頁存檔、刪對話、剪裁、切分、心跳結束都已經接上；新加的寫入口也要。清空靈魂資料的操作用 `destructive_ops` 的代數，不用另外叫；作廢的索引在下一次有人存或刪對話時關掉。
- **開機與關機**：`build_at_start` 在背景建最近說過話的 8 份；`close_all` 關掉每一份的連線，少了它程式結束不了。
- **小提示 `recalled`**：真的接上了，`bring_up` 在 `ctx["recalled_notice"]` 放一個 `turn_notice` 事件，`dispatcher._pump_ui_stream` 在第一個字之前送出，也記進這一輪要存的欄位（停止、出錯、重開接回的都有）。參數見 [CHAT_INTERFACE](CHAT_INTERFACE.md)；只說「找過了、沒找到」時沒有。送不出去只記 log，這一輪照常。一則回覆只有這則小提示時照舊不存（`ToolStepCollector.did_something`）。
- **歷史裡的那一行**：小提示的 `note` 是後端組好的「〔系統當時想起…〕」（`utils/recalled_note.py`；只有翻了哪幾天、日期與編號、「你記下的」哪一天、提過幾次），`annotate_node` 核對是後端寫得出來的樣子，才接在工具紀錄前面；`without_notes` 會拿掉；別的文字裡的假標記由 `neutralize_record_markers` 換掉。
- 設定端點 `GET /v1/system/sliding_window` 多回兩個值：`recall_enabled` 一律是現在真正的狀態（沒選過照預設，設定檔壞掉是 `false`）；`recall_unavailable` 是「這台現在建不了索引」，讀的當下試建一個空的，不記著上一次（`recall_index.usable`）。`POST` 回的 `config` 一樣帶這兩個。存檔時沒帶 `recall_enabled` 或帶 `null`，都留著原本選的，帶了就照帶的存；設定檔壞掉時存成 `false`。`recall_unavailable` 帶了也不收。

## 靈魂記了什麼：回覆下面的灰字（2027-01-01，ADR-0403）

- **小提示 `own_notes`**（端點見「他的記憶頁 `/ui/soul-notes`」）：`memory_tools` 用 `memory_server.services.event_recorder.notes_done()` 收這一次真的寫成的，一件送一則 `turn_notice`（`utils/turn_notices.own_notes_notice`；參數見 [CHAT_INTERFACE](CHAT_INTERFACE.md)）。存成了、後面才失敗的也送。沒有畫面在收就不送；做不出來、送不出去只記日誌，工具結果不變。不送給模型，不在 `REPLACED_NOTICE_KINDS`。

## 設定改過了告訴靈魂 `<environment_changes>`（2026-12-31，ADR-0397 第二個 PR）

他和靈魂一對一說話時，把這段對話還沒說過的設定變動附在他那一則的最尾端（`middleware/layers/environment_notice.py` 的 `EnvironmentChangesLayer`，管線最後一層）。沒有變動就什麼都不加。目前只有使用者電腦那一邊的（資料夾、上網、給了誰、租約、小幫手、配對）。沒有新的端點，請求欄位不變。

- **哪些對話**（`hears_changes`）：網頁與 VS Code、有存檔、對話是登入的這個人自己的（或沒有記主人的），而且靈魂有勾用得到這台電腦的工具。無痕、群聊、社群頻道、子代理、預覽、自訂模型、心跳都不附，`<harness_context>` 裡也沒有那句說明。
- **樣子**：一句英文開頭（這是系統說的、台北時間、名稱是資料），下面一項一行，最多 5 項：`- 2026/12/30 14:05 internet turned off in folder "Games" (by the user, in Touka)`。句子只在 `utils/environment_note.py` 的 `_WORDS`，舊版不能改。
- **標籤**在 `REQUEST_TAIL_TAGS`：Claude 的快取斷點打在它之前。
- **小提示 `environment_changed`**：真的附上了，才在 `ctx["environment_notice"]` 放一個 `turn_notice` 事件，和 `recalled` 一起在第一個字之前送、存進那則回覆（VS Code 也是）。參數見 [CHAT_INTERFACE](CHAT_INTERFACE.md)；裡面沒有句子，只有參數與句子的版本。只有它的回覆不存，也不算說過。
- **歷史裡的那一行**：下一輪起，`annotate_node` 照參數在那則回覆前面加「〔系統當時告知（系統附加，回覆時不要寫這段）：…〕」，在「系統當時想起」後面、工具紀錄前面。`named_for` 是說給它聽的那個靈魂時才帶資料夾名稱，只有網頁的歷史與心跳會給；其他地方一律「one of the user's folders」。
- **說到哪裡**：不另外記，看現在這條線上的回覆存著的小提示（`line_of`，由 `SoulLayer` 讀對話時順便算）。
- **時限**：一輪查一次，最多等 1 秒（`WAIT_SECONDS`）。逾時或出錯就不附，log 一行（出錯是 `Setting changes could not be read (<例外種類>)`，等太久是 `… could not be read in time`），不含內容；照常回覆，下一輪再說。沒有錯誤碼。
- **存好設定就看一眼**：`services/hooks/lifecycle.py` 的 `notify_config_change` 通知 hook 之後，叫 `on_config_change` 接上的那一個（`main.py` 接 `environment_record.look_soon`）；`restore` 不叫。
- **清空我的資料**：`POST /v1/auth/clear-my-data` 最後兩步：先刪他的排程執行紀錄（最近一小時的、和當掉時留下沒有結束時間的除外；排程本身留著，回應多 `cleared.schedule_runs`、`retained.schedules`，ADR-0400），再刪掉這個人的變動與上次的樣子，回應多 `cleared.setting_changes`；刪不掉時回 500，專案設定、個人資料、頭像已經清好，再按一次就會清。說給靈魂聽過的留在對話裡。

## Claude 工具定義：根層組合子（ADR-0266）

- 送給 Claude 的每個工具 `input_schema`：根層不帶 `oneOf`／`anyOf`／`allOf`（各分支的 `properties` 併進根層，同名以根層為準；分支之間同名欄位的定義依出現順序收集、相同的只留一份，多種合成 `anyOf`（ADR-0285 甲-2）；`required` 只留根層原有的；其他根層鍵如 `$defs` 照留；根層 `type` 一律 `object`），內層照留。OpenAI 形狀與 Anthropic 形狀（含 `/v1/messages` 帶來的工具、外部 MCP 工具）都一樣；沒有 `input_schema` 的伺服器工具原樣送出。Gemini、OpenAI 相容、Responses 送出的工具定義不變；執行前的參數檢查不變。端點與 OpenAPI 不變。

## 記憶系統第二批段 4：可信活動時間軸與時間感（ADR-0267）

- **事件表**：`ui_sessions.db` 的 `continuity_events`（`init_db_async` 建，索引 `(agent_id, kind, occurred_at)`），讀寫只在 `utils/continuity_events_db.py`。只存 id、計數與固定列舉值；`trust` 寫死 `'system'`、寫入介面沒有這個參數；時間是 epoch 毫秒。事件種類與 event_id 規則見 ADR-0267（之後加的 `heartbeat_skipped` 見 ADR-0318，`group_turn`、`sns_turn` 見 ADR-0323）。沒有任何端點或工具能寫這張表。
- **記錄器**：`services/continuity_events.ContinuityEventRecorder`，`main.py` 啟動時綁定主事件迴圈並登記給 Memory、關機時最先解除。呼叫同步、不阻塞；在主迴圈裡依呼叫順序用鎖逐筆寫，其他執行緒（含短命迴圈）排回主迴圈；寫失敗只記 warning、不重試，關機時排隊中的寫入可能丟。只記正式靈魂；無痕、子代理、派工不記。
- **掛點**（都在事情做成之後）：SoulLayer 的 user_turn（人類送來、已保存、屬於這個靈魂、不是心跳）；心跳迴圈 in-flight 標記寫入後的開始與 `finally` 的結束（脈衝數、輪數、結束原因）；`mission_tools` 的 initialize、update_status（同一任務同一狀態不另記；看板全部完成另記）、finalize；記憶閘道用 `events_scope` 擋住無痕的記憶事件。跨看板（改 DispatchAgent 看板）記在動手的靈魂名下，metadata 帶 `board_owner`。
- **`<continuity>` v1**：前景對話（SoulLayer）與心跳（`_execute_single_pulse`，工具層之後、心跳模式）都附在送出的最後一則 user 尾端，不寫回對話樹。ADR-0323 起靈魂的心跳多一行沒帶聊天技能與專案（這個脈衝有帶專案時照實改寫，ADR-0393）；不是靈魂的心跳拿精簡版（現在時間、沒人在場、脈衝與叫醒那幾行），不讀活動紀錄、看板與家。每行標來源：現在時間（伺服器時鐘）、這段對話上一輪（記憶體 → user_turn → 對話樹，對話樹時間標成可能來自使用者裝置；心跳不顯示這行）、這段對話較早幾輪的時間（user_turn，最近 5 輪、舊到新、隔 1 小時以上標出間隔，長間隔掉出清單時補上最近一次；沒有紀錄或讀不到就不加，心跳與 SNS 觸發的請求不加；2026-11-24）、上次人類訊息、上次自主執行（只算有結束紀錄的）、最近完成（7 天、最多 3 筆，每筆標是目前清單、這段對話的另一張或另一段對話，讀不到看板時只標對話；2026-12-03，ADR-0343 §24。一般對話〔有對話、不是家（含讀不到家）、不是心跳、不是 SNS〕只列這段對話記下的、標籤寫 this conversation，家、心跳、沒有對話的請求列所有對話的；2026-12-04 §28，取代 §26 的背景提醒那一行）、任務看板（SNS 觸發的請求不放這兩行；無痕與 SNS 觸發的回合 ToolLayer 也不注入 `<mission_awareness>`；2026-11-24，ADR-0276、0086 修訂），以及只在有「沒有紀錄」時出現的可信紀錄起點（一般對話的最近完成空著不算，§28）。讀不到事件表時照實寫 unavailable，不丟例外。心跳的 nudge 前綴格式不變，時間和區塊同一個值。
- `<continuity>`（ADR-0323 PR 3）：掛點多兩處——一般群聊成員說完（`group_turn`，主題是對話編號的雜湊、不存原字串）、SNS 回覆送到之後（`sns_turn`，SNS 群聊照分發器記下的名單、每位一輪一筆）。家裡（不是 SNS 觸發）多一行最近 24 小時在群聊、SNS 各說過幾次與最後一次（事件 `group_turn`、`sns_turn`，只記在哪、不記內容；都沒有不加）；子對話與心跳頻道多一行自己的編號，對得上前情裡「Report from conversation …」。子代理：不帶主代理的 `<mission_awareness>`；背景子代理正常關機時交回「已取消」；被拒答、被安全過濾擋下或提到沒呼叫的工具時，結果寫明（沒有文字時當結果，有文字時放 `system_notes`，`await_dispatch_result` 列成 `System note:`）；Manual（無痕一律 Manual）下派的可寫子代理跑完時，同一個附註多一句寫不了檔、跑不了指令的提醒（2026-12-08，開發者通道回報 #3）；`await_dispatch_result` 人按停止時一起收掉，被取消的不標讀過。端點與 schema 不變。
- `<continuity>`（ADR-0316 補註，2026-12-31）：有人說話的那一輪，這段對話的心跳還在跑或在等時多一行「可能會在這則回覆之後自己接著做、不要的話要先按停止」（無痕、SNS、群聊與心跳自己的一輪沒有）；心跳的脈衝那一行多說這個脈衝最多幾個工具輪。
- `<continuity>`（ADR-0365，2026-12-22）：背景指令結束、還沒讓靈魂看過時，多一行「這段對話開的、結束了的背景指令」（只有執行編號、結果、結束碼、多久前與最後一行，不帶指令；列出就算看過；無痕與 SNS 不列）。
- `<continuity>`（ADR-0319 PR 4，2026-11-18）：背景派出（回憑證）的子代理結束後，下一輪多一行「最近結束的子代理」：標籤（`safe_ref`）、結果種類（done／partial／failed／cancelled）、多久前結束、讀過沒有，並附上 `mission_tools(action="await_dispatch_result", callback_token=...)` 與憑證（讀過的也附，結果檔還在、可以重讀），`await_dispatch_result` 拿到結果後標成讀過。每段對話最多 5 筆、2 小時後清掉、只在記憶體；同步與一次派多個的，只列結果放不下、另存了全文的（`output_id`，另外最多 8 筆，ADR-0359）；無痕派出的不記；沒有對話（IDE）、SNS 觸發的請求不列。
- `POST /v1/admin/agents/{id}/reset` 與 DebugAgent 重置：`stores` 多一列 `timeline`（屬「記憶」類別），清除時同一個交易寫這個靈魂的可信紀錄起點。
- `DELETE /v1/souls/{soul_id}`：記憶檢查之後再查活動事件；還有事件時 409 `SOUL_MEMORY_NOT_RESET`，`detail` 帶 `activity_events`，什麼都不刪；讀不到時 503 `SOUL_MEMORY_CHECK_FAILED`。順序：步升 → DebugAgent 不可刪 → 路徑監獄 → 記憶檢查 → 活動紀錄檢查 → 清除。
- `POST /v1/auth/export-my-data`：每個自有 agent 多 `agents/<id>/activity_timeline.json`；manifest `counts.activity_events`、`included` 加 `agent_activity_timeline`；讀不到時列在 `skipped`（`activity_timeline_unavailable`）。
- OpenAPI、錯誤碼、i18n 都不變。

## 只執行這一輪列給模型的工具（ADR-0269）

- 範圍：所有經 `run_react_loop` 的模型迴圈（前景 UI／IDE、`/v1/messages`、`/v1/chat/completions`、SNS、群聊、心跳 awaken／retrigger、子代理與子代理群組、`POST /v1/debug/scorecard/run`）。模型叫的工具必須在這一輪實際列給它的清單上（ToolLayer 去重後注入的伺服器端工具；請求自帶的同名 tools 蓋掉的伺服器端工具不算）。
- 核對排在原生角色權限（`native_tool_rbac`）之後、MCP 軸 B／PaC／審查員／審批卡之前，三種結果都不叫審查員、不送 `tool_approval_request`、不執行，YOLO 也一樣；串流送一則 `tool_result`（`status` 為錯誤、帶 `error_class`），工具結果是結構化錯誤 JSON（禁令 59）：

  | 情況 | `error_class` | `reason` |
  |---|---|---|
  | 完全找不到（不是 builtin／memory，解析出的 MCP 伺服器不在 registry、清單上也沒有任何一對用這台） | `resource_not_found` | （無） |
  | 這一輪的清單不可用（缺失或型別不對；接線問題，伺服器記 error log） | `internal_error` | `advertised_tools_unavailable` |
  | 這一輪沒列出 | `permission_denied` | `not_advertised` |
  | 列出了，但這是使用者各自授權（`oauth_user`）的 MCP，而這次不是人在場、和靈魂的前景對話（心跳、SNS、群聊成員、子代理、派工等；ADR-0281 T1 的第二層防線，排在審查員與審批卡之前、不寫同意紀錄） | `permission_denied` | `user_scoped_mcp_unavailable` |

  `internal_error`／`permission_denied` 兩種另帶 `denied_tool`（模型叫的名稱）與 `suggestion`。
- 舊名工具（`bash`、`vault_tools`、`project_tools`、`update_my_soul`、`sns_control` 與四個演化舊名）：它的後繼正式工具**全部**在這一輪清單上才放行，不看參數裡的 action（對應表 `tools/builtin/__init__.py` 的 `LEGACY_ADVERTISED_SUCCESSORS`）。舊名各自的角色權限照舊。
- MCP：核對（伺服器, 裸工具名）這一對。`connect_mcp_server` 掛上的伺服器，下一輪對話才列出（背景執行是下一次脈衝），同一輪叫回 `not_advertised`。伺服器當下沒連上時同樣回 `not_advertised`，不會現場連線。
- 使用者各自授權的 MCP（ADR-0281 T1）：只在人在場、和靈魂的前景對話時，ToolLayer 為 `oauth_user` 的伺服器帶身分列出（先做只讀的授權查詢，沒授權不連；第一次連線最多等 5 秒，逾時這一輪不列；連線還在跑或失敗後 60 秒內這一輪直接略過）；其他情況、`oauth_client_credentials` 與 enterprise 一律不列。還沒連線的共享 MCP 不列成工具，名字寫在每輪會變動的 `<mcp_unavailable>` 區塊。
- 靈魂與自訂模型的工具清單（`enabled_tools`，ADR-0281 T2）：比對只用 `utils/soul_tool_selection.py`。內建與記憶工具比名稱；MCP 只認恰好一個斜線的 `伺服器/工具`，比（伺服器, 工具）這一對；舊長名 `伺服器__工具` 照舊比廣告名；舊短名、只寫伺服器名、含萬用字元、兩個以上斜線都不生效（舊短名只在靈魂自己的執行檢查，每個靈魂記一次警告）。`/v1/tools_stats` 的 MCP 條目附加 `server`、`tool` 欄位給畫面存檔用。
- 子代理：用自己組裝出的清單，不沿用父代理；`dispatch_subagent` 與 `dispatch_subagent_group` 從請求與清單都拿掉。
- 成對的工具一起開：勾了 `research` 就有 `web_fetch`（ADR-0363 PR 5）。`execute_command` 的非同步流程會叫模型之後呼叫 `get_command_result` 取結果（`tools/terminal.py`）。工具清單勾了 `execute_command` 而且它真的列出時，`get_command_result`、`stop_command` 與 `cite_owner_message`（ADR-0357，還要符合它自己的列出條件）一起列出（ADR-0281 T2 的 `TOOL_COMPANIONS`）；它們照樣先經過政策與角色權限，舊名 `bash` 不帶。兩個派工工具同樣帶上 `read_subagent_output`（ADR-0359）。`/v1/tools_stats` 的 `tool_companions` 給畫面標示。
- `/v1/debug/execute`：人按的執行，不核對清單（行為不變）。
- 模型迴圈建立的執行器若沒開核對，`run_react_loop` 在送出上游之前以 `ToukaException(SYSTEM_ERROR)`（1000）中止，不執行任何工具。
- 端點、請求／回應 schema 與 OpenAPI 不變；沒有新錯誤碼。

## 記憶系統第二批段 7：清除連備份（ADR-0270）

- `POST /v1/admin/agents/{target}/reset`（根路徑對等）：
  - 請求 `AgentResetRequest`：`confirm`、`confirm_agent_id`、`current_password`，新增 `scrub_backups: StrictBool = false`、`scrub_acknowledged: StrictBool = false`；`extra="forbid"`（多送或打錯欄位 422）。**預設不勾選時，重置仍保留備份裡的記憶**。2026-12-30 再加 `clear_old_conversations: StrictBool = false`（ADR-0390 決定 7）：true 時把這個靈魂的舊對話庫資料夾（`legacy/<靈魂>/`，連 `ToukaSoul` 前綴的那個，含放進去匯入的檔）整個刪掉，排在備份之後、其他資料之前；沒帶就照舊留著（網頁沒勾時不帶，舊的後端才收）。
  - 檢查順序：Origin → 字面確認 → 兩個勾有任何一個時 `require_admin_human`（代打 403，不驗密碼）→ 勾了清除備份時的第二段確認（422 `MEMORY_SCRUB_NOT_ACKNOWLEDGED`，1410）→ 還原進行中（409 `SYSTEM_RESTORE_IN_PROGRESS`，1414，勾不勾都擋）→ 密碼（403 `AUTH_REAUTH_FAILED`；次數滿了 429 `AUTH_RATE_LIMITED`）→ 再看一次還原進行中（驗密碼時別的請求照跑，ADR-0380）→ 重置。重置或清除進行中 409 `AGENT_RESET_IN_PROGRESS`（1415，取代原本寫死中文的 422）。勾選時協調器再確認一次人類 admin；預檢在工作執行緒讀事實庫：記憶系統不能用 503 `MEMORY_SCRUB_UNAVAILABLE`（1412），撞名 409 `MEMORY_SCRUB_COLLECTION_SHARED`（1411，`detail.collides_with`）；這些都在備份與重置之前，什麼都不刪。
  - 回應 `AgentResetResponse`：`agent_id`、`backup`（`BackupResult`：`status`、`message`、`filename`）、`clean`、`stores`、`retained`、`scrub`（`MemoryScrubReport | null`）。清除有跑時 `retained` 不再列升級備份。勾了 `clear_old_conversations` 時，`stores` 第一列是 `legacy`（`purged`＝刪掉的資料夾裡有幾個原本有東西；建立靈魂時就有的空資料夾照刪，不算），`retained` 就不列它；沒勾時相反。刪不掉（`purge_failed`）、清完還有（`remaining` > 0）、沒辦法確認（`verify_failed`）都是 200 加 `clean=false`，其他資料照樣重置；同時勾了清除備份的話，那次不清（`scrub.reason = reset_not_clean`）。再送一次就接著清。
  - `MemoryScrubReport`：`requested`、`ran`、`complete`、`reason`、`categories`（`leftovers`、`live`、`upgrade_backups`、`snapshots`，各 `done`／`failed`／`not_started`）、`items`（`kind`、`name`（只有檔名）、`status`、`reason`、`facts_removed`、`collection_removed`、`members_dropped`、`count`）、`own_snapshot`、`memory_remaining`（`null` 表示重查失敗）、`leftovers_removed`。`complete` 與 `reason` 的規則見 ADR-0270 決策 8（重置清掉的記憶大於 0 時，重置前做的那份快照要真的清掉東西，否則 `own_snapshot_unverified`）。29 個原因代碼。
  - 清除開始後任何意外都回 200 加 `complete=false` 的報告；每一種結局都寫一行稽核（`AUDIT: memory-scrub rejected …` 或 `AUDIT: memory-scrub result …`，不帶內容與路徑、檔名 repr）。
- `POST /v1/system/restore/run`：清除進行中 409 `MEMORY_SCRUB_IN_PROGRESS`（1413）；重置進行中 409 `AGENT_RESET_IN_PROGRESS`；只接受清單上的檔名。
- `POST /v1/debug/reset`（DebugAgent）：還原進行中 409 `SYSTEM_RESTORE_IN_PROGRESS`。DebugAgent 重置不能勾清除，也不能勾清舊對話庫（請求模型沒有那三個欄位）。
- 快照清單規則（`system_backup.list_snapshot_files`／`is_listed_snapshot`）：頂層、`lstat` 判為一般檔（連結、junction 等 reparse point 不算）、不是點開頭、名稱不含 `:`、副檔名不分大小寫是 `.zip`。`GET /v1/system/backups`、`/backups/stats`、`POST /v1/system/backups/{filename}/download`、`DELETE /v1/system/backups/{filename}`、還原、排程修剪、清除都照這個規則；名稱不在清單上 404 `SYSTEM_BACKUP_NOT_FOUND`。**快照目錄（`backups`）本身是連結或 junction 時清單是空的**（不跟進去；清除記失敗）。刪除經備份執行鎖（清除或備份進行中要等），稽核在工作裡寫、檔名 repr。
- `POST /v1/system/backup/run`：回應 `{"status","message","filename","schedules_included"}`（最後一個是有沒有帶到心跳的排程，ADR-0150 補記；沒帶到備份照樣成功），拿掉 `output`（腳本輸出含絕對路徑）；`filename` 是這次新增的快照檔名（前後清單比對，不明時 `null`）；前後列目錄失敗也回 `SYSTEM_BACKUP_FAILED`。每一種備份成功都記一行稽核（`AUDIT: backup done: <檔名 repr>`，不寫路徑）。設定匯入前快照的 `pre_import_backup` 同形狀。
- 建立靈魂（`POST /v1/souls`）與自訂模型（`POST /v1/ui/custom_models/{model_id}` 新建、`POST /v1/ui/custom_models/{model_id}/rename`）：新 ID 和既有 ID 共用向量 collection（`a-b`／`a_b`、只差大小寫）時 409 `AGENT_ID_COLLECTION_COLLISION`（1416，`detail.collides_with`）；讀不到事實庫或 registry 時 503 `AGENT_ID_CHECK_FAILED`（1417）。**改名時舊 ID 的記憶照算撞名**（只從名稱來源排除舊 ID）。檢查在工作執行緒裡跑；建立靈魂時排在撞名人類 ID 之後、`SOUL_ALREADY_EXISTS` 之前。
- `DELETE /v1/souls/{soul_id}` 的記憶檢查（ADR-0262）：撞名時只數不屬於別人任何事實的點、不看共用 collection 在不在。
- 前端重置卡：閘道逾時（502／504／524）、沒有 Touka 錯誤碼的錯誤回應、斷線都顯示「結果不明」（伺服器可能照樣跑完），但沒有錯誤碼的 422 算拒絕（請求格式沒過，例如後端不認得新的欄位，什麼都還沒做）；伺服器自己的錯誤碼照寫拒絕原因。nginx 範例只有重置端點的讀取逾時是 30 分鐘，其他 REST（含其他 admin）仍是預設 60 秒。
- 錯誤碼 1410～1417 新增；openapi、`api.ts`、`error_codes.ts` 已重產。

## Claude 5.5 依用途少想、送前最壞花費（ADR-0271）

- 請求標頭 `X-Touka-Purpose`（`/messages`、`/chat/completions`，含 `/v1`）：只認 `inline-completion`（ASCII、不分大小寫、去頭尾空格與 Tab），效果只是讓 Claude 5.5 少想（同 `complete_once` 的 `inline_completion` 用途）；其他值一律忽略、不報錯。不影響路由、工具、權限、模式、身分、花費上限；沒登入只帶標頭照樣 401 `AUTH_INVALID_TOKEN`。子代理與群聊會繼承這一輪的少想。
- `complete_once` 用途→思考強度：`judge`、`summarizer`、`inline_completion` 少想；`auto_reviewer`、`critic` 照模型預設、送出內容不變。少想＝Haiku 5.5 送 `thinking: {"type":"disabled"}`、Sonnet 5.5 送 `between_tools`（effort ≤ high 時），三型號都送 `output_config.effort: "low"`；思考真的關掉時輸出上限照請求值（不拉到 8,192），Opus 5.5 仍 8,192。4.x、5.0、5.6 以後、Fable、Mythos 不變。有 `response_schema` 時 `output_config` 同時帶 effort 與 format。
- 原生 `POST /v1/messages`：新欄位 `output_config`（只轉送 `effort`，字串 ≤16 字，只給 5.5 三型號；其他鍵與不收的等級丟掉並記 warning，不 422）；`thinking.disabled` 給 Opus 5.5 不送、給 Sonnet 5.5 改 `between_tools`（xhigh／max 不送）、給 Haiku 5.5 照送（xhigh／max 不送）；5.x、Fable、Mythos 的 `max_tokens` 照實際值補到 8,192（含沒標 fields_set 的計分卡情境），`enabled`＋budget 補到 budget＋1,024，思考真的關掉時照請求值。原生 `stop_sequences` 仍不轉送。
- OpenAI 格式送 Claude：`stop` 以 `stop_sequences` 送出（丟掉空字串與純空白、保序去重、空就不送）。以前 Claude 路徑把它丟掉。
- `complete_once` 送前另估最壞花費（輸出上限用滿＋估計輸入，實送欄位的上限），花費上限有開且已花＋最壞 > 上限時回 `over_budget`（沒送、不記帳）；剛好等於照送。
- 價目：Haiku 5.5 每個請求依含快取讀寫的提示長度分兩檔（≤10 萬 $0.10／$0.50，超過 $0.50／$2.50）；Sonnet 5.5 快取命中 $0.10。`token_usage` 事件的 `cost` 與稽核 CSV 的整次 run 金額改為每輪分檔相加。`model_pricing.json` 覆寫仍是單一費率（覆寫 Haiku 5.5 就不分檔）。
- `AutoReviewConfig.timeout_s` 預設 60（範圍 >0、≤120 不變；逾時仍是轉人／拒絕）。openapi 新增 `AnthropicOutputConfig` 與 `AnthropicRequest.output_config`，`timeout_s` default 改 60；`api.ts` 已重產；沒有新錯誤碼。

## 隔離第二批（iso-c2）第一段：代理人指令的隔離（ADR-0272）

- 範圍：終端（`execute_command`／`bash`）、互審驗證指令、演化的建置與驗證，spawn 前才經 `services/isolation` 的 runner 改寫成 `python -I -S <kernel>/launcher.py --spec-fd N -- argv`（人核准「未隔離」時照原樣）。ADR-0272 的原範圍不含 MCP；C2-3 已接上 MCP 伺服器與創建試跑，見本文前面的專節。IDE 終端與 Dispatch `auto_invoke` 仍不在範圍。這一段沒有新端點；執行器與 `GET /isolation` 見下一節「第二段」。
- 政策：`PolicyContext.environment` 多 `isolation`（政策當下的層級）與 `human_present`，由 executor 依身分、ctx 放入，模型參數改不動。要隔離的動作在層級 `none`（缺值、看不懂也算）時，Auto、YOLO 都是 `HUMAN_ONLY`；YOLO 下 dangerous 的 MCP 工具在無人在場時也是 `HUMAN_ONLY`。F5 多 `write_mcp_implementation`、`verify_mcp_locally`。審查員的 `<environment>` 多 `isolation`（只供參考）：只有經 runner 的內建工具給政策層級，其餘（含所有 MCP 工具）一律 `none`，決策表的層級不變。隔離判定只看內建工具，MCP 工具和隔離動作同名也取全域層級、不記同意帳本。
- 審批事件 `tool_approval_request` 多選用欄位 `isolation`，只有政策時記過層級的呼叫（終端、驗證指令、要隔離的工具）才帶，其他卡不變；目前沒有未接 runner 的工具。只有未接 runner 的工具才依工具固定 `level: none`、`fallback: direct`、`features: []`（核准的 `isolation_ack` 只收 `direct`；帳本作廢或過期時核准不執行）；創建卡依帳本層級，scaffold 的 features 來自本機判定：
  - `level`：`none`／`landlock`／`executor`；
  - `fallback`：只在 `level` 是 `none` 時有，`landlock`（核准後在 Touka 容器內以 Landlock 執行）或 `direct`（未隔離）。`landlock` 要本機 Landlock 可用（ABI≥3）、暫存區可用、kernel 雜湊一致、需要的路徑都能授權；`kernel_outdated` 或讀不到 kernel（`isolation_check_failed`）時一律 `direct`，因為 `/opt` 的舊啟動器會以 `spec_invalid` 拒絕新的 spec 鍵；
  - `features`：排序過的名稱清單（`fs`、`tcp`、`ioctl`、`signal`、`abstract_unix`）；`none` 時是降級去處的，`direct` 是空清單；網路設定不安全（`net_tcp_fastopen`、`net_mptcp`）時不含 `tcp`，但啟動器仍照 spec 套用封鎖埠的 TCP 規則；
  - `reason`、`reason_detail`：政策當下的原因碼；`reason_detail` 只在原因和目前狀態相同時帶（例如 `not_writable`）。
- 核准 `level: none` 的卡：`POST /v1/tools/approve/{exec_id}` 的 body 必須是 `{"payload": {"isolation_ack": "<卡上的 fallback>"}}`。缺少或不符回 422 `VALIDATION_ERROR`（3001，`Interaction payload does not match its schema.`），卡片仍待決、不記同意。`landlock` 卡與沒有 `isolation` 的卡不需要；拒絕照舊。繞過端點、ack 又不符時，工具不執行，模型拿到 `permission_denied`、`reason: approval_isolation_unacknowledged`。
- 同意綁定被核准的參數（正規化後的 sha256）、只能用一次、10 分鐘過期。拿不到 runner 時不執行，回 `upstream_error`、`reason: isolation_unavailable`、`isolation_reason: <原因碼>`（暫存區沒設或寫不進去時，同意是 `direct` 照常直接執行）；驗證指令回 `requires an isolated execution environment, but none is available`。
- 原因碼：

| 代碼 | 意思 | 出現在 |
|---|---|---|
| `native_platform` | 不是在 Linux 上執行 | 卡片、工具錯誤 |
| `probe_pending` | 剛啟動，自測還沒有結果 | 同上 |
| `executor_unreachable` | 預期是執行器（設了 `TOUKA_EXECUTOR_DIR`）卻連不上；其他執行器原因見下一節 | 同上 |
| `kernel_not_installed` | 映像裡沒有啟動器（舊映像） | 同上 |
| `kernel_outdated` | 映像裡的啟動器和原始碼不同（改了沒重建）；核准後一律未隔離（`fallback: direct`） | 同上 |
| `landlock_unavailable` | 核心沒有開 Landlock | 同上 |
| `landlock_abi_too_old` | ABI 小於 3 | 同上 |
| `landlock_abi_insufficient` | ABI 3，擋不住 TCP | 同上 |
| `fs_9p` | data 所在的檔案系統上自測失敗（每 10 分鐘重測） | 同上 |
| `selftest_failed` | 其他自測失敗 | 同上 |
| `net_tcp_fastopen`、`net_mptcp` | 自測讀到 TCP Fast Open 開著（讀不到也算）、MPTCP 開著：Landlock 的 TCP 規則擋不住這些連線（ABI≥4 才讀）。比照 ABI 3：自測照樣跑完檔案、bind 與一般 TCP 的檢查，這件事另外回報在自測結果的 `net`；本機 Landlock 仍可用但 features 不含 `tcp`，層級 `none`，核准後是 `fallback: landlock`（隔離降級）。不走 9p 的回復路徑：本機 Landlock 照每 10 分鐘在暫存區重做自測，設定改好就回到 `landlock` | 同上 |
| `sandbox_state_unconfigured` | 暫存區沒設（`reason_detail: unset`）或寫不進去（`not_writable`）；組 profile 時才發現的也是這個原因 | 同上 |
| `protected_location` | 專案根在受保護位置，或本身是 Touka 目錄 | 卡片 |
| `scan_limit` | 專案太大或 2 秒內掃不完（背景掃完後下一條指令會用結果）；結果快取 10 分鐘，之後只有專案根第一層新增或換掉資料夾時補掃那些，所以多半只在第一次綁定或 TTL 到期時出現 | 卡片 |
| `contains_project_space` | 沒有執行器、用本機 Landlock 時，專案的資料夾包住專用空間（ADR-0332）：每條只有人能核准，核准後是 `fallback: landlock`，那一條碰得到裡面的專案。工作區根本身是 `protected_location` | 卡片 |
| `runner_not_wired` | 要隔離但不在 `ISOLATION_WIRED_ACTIONS` 的工具 | 卡片 |
| `isolation_check_failed` | 判定本身出錯，或健康檢查讀不到 kernel（讀得到後自動恢復），當 `none` | 卡片、工具錯誤 |
| `executor_runner_unavailable`、`spec_too_large`、`legacy_approval_channel` | 預期層級沒有對應的 runner／要開放的路徑太多／舊 ToukaUI 審批通道標不出隔離 | 工具錯誤 |
| `kernel_changed` | 原生 Linux：檢查之後啟動器被改過（這次回 `kernel_outdated` 並請求重探） | 重探 |

- 啟動器失敗時 exit 125、stderr 一行 `TOUKA_SANDBOX_ERROR:<code>`（第二段起只給人看，代碼另寫進 `--status-fd`，runner 只認那條），代碼只認 `spec.FAILURE_CODES`（`process_setup` 也涵蓋 spawn 端在 PDEATHSIG 生效前就結束、spec 的 `parent_pid` 對不上，指令不執行）。看到標記只請求重探、不直接改層級，不分代碼 60 秒內最多一次。
- 核心版本（Landlock ABI）：

| 核心 | ABI | 代理人指令 |
|---|---|---|
| 6.12 以上 | 6～7 | `landlock`：檔案、TCP 埠、信號與抽象 unix socket 都隔開 |
| 6.7～6.11 | 4～5 | `landlock`：檔案與 TCP 埠；信號沒隔開 |
| 6.2～6.6 | 3 | `none`（`landlock_abi_insufficient`）；核准後只隔離檔案 |
| 更舊或沒開 Landlock | 0～2 | `none`；核准後未隔離 |

ABI≥4 但 Fast Open 或 MPTCP 沒關時，上表前兩列改成 `none`（`net_tcp_fastopen`／`net_mptcp`），核准後是隔離降級（檔案照樣隔離、一般 TCP 仍擋封鎖埠，但擋不住這兩種連線）。

- 設定：`TOUKA_SANDBOX_STATE_DIR`（compose 設成 named volume `touka-sandbox-state` 的掛載點）、`TOUKA_SANDBOX_KERNEL_DIR`（映像 `ENV`）、`TOUKA_EXECUTOR_DIR`（有值時預期是執行器層，見下一節）；`PROXY_PORT`、`HEARTBEAT_PORT`、`CHAT_PORT` 是字串，用來算封鎖埠（解析在 `utils/ports.py`）；`CHAT_PORT` 另外決定後端信任的網頁埠（ADR-0337）。

## 隔離第二批（iso-c2）第二段：執行器容器與隔離狀態（ADR-0272）

- 範圍：預期是執行器（`TOUKA_EXECUTOR_DIR`，compose 設成 `/app/ipc/executor`）時，終端、互審驗證指令、演化改經本機 relay 交給 `touka-executor` 容器執行；呼叫方式、背景、停止、逾時不變（執行器端的上限是本機逾時＋30 秒：代理人與專案的指令最多 28,830 秒，其他與沒給秒數的 900 秒，ADR-0363）。控制通道是 ipc volume 裡的 unix socket（frame 格式的 SSOT 是 `sandbox_kernel/framing.py`），不是 HTTP 端點，也不在 OpenAPI 裡。
- 層級 `executor` 要 READY 的版本、kernel 雜湊、伺服器程式雜湊、封鎖埠雜湊、roots、自測、ABI≥3 全部相符；ABI≥4 時網路設定也要安全、封鎖埠不能擋不全。ABI 3 的執行器仍判 `executor`、features 只有 `fs`。不在執行器範圍（綁了專用空間以外的專案、代理人資料夾是 `custom/<id>/drive`）時那次判 `none`；專用空間的專案見 ADR-0332。
- 審批事件的 `isolation`：多一律帶的 `expected`（部署預期的層級），有值才帶 `net`（降級去處那一層的網路設定問題）、`block_ports_issue`（`block_ports_incomplete`／`block_ports_overflow`）、`local_issue`（讓降級只能 `direct` 的本機原因）；`fallback` 多 `executor`（核准後在執行器裡執行，features 不含 `tcp`），`isolation_ack` 照卡片送 `executor`。核准後的 runner 種類不能低於卡片、features 要包含卡片的。
- 新原因碼（卡片、`GET /isolation`、工具錯誤；畫面文字，不在 `errors.json`）：

| 代碼 | 意思 |
|---|---|
| `executor_auth_failed` | 連得上但權杖讀不到或不對（執行器剛重啟，或控制通道的權限被改） |
| `executor_version_mismatch` | 協定、伺服器程式或封鎖埠雜湊和 proxy 不同（只重建了一邊） |
| `executor_roots_mismatch` | 執行器掛的資料夾和預期不同（compose 不一致） |
| `executor_selftest_failed` | 執行器的自測沒有通過 |
| `executor_restarted`、`executor_rejected` | relay 經狀態 fd 回報：執行器在這條指令前重啟過、START 被拒（monitor 照這個原因判 `none` 到下一次健康檢查） |
| `agent_dir_not_in_executor`、`project_not_in_executor` | 這次不在執行器範圍：代理人資料夾不在執行器裡、對話綁了專用空間以外的專案 |
| `block_ports_incomplete` | `connections.json` 還沒讀成功或讀不到（任何一條連線的 `url` 是空字串也算：可能代表用預設端點，不知道要擋哪個埠；連線頁存檔從 2026-06-18 起拒收空網址，設定快照匯入不檢查）；修好後約半分鐘自動恢復 |
| `block_ports_overflow` | 封鎖埠超過 1,024 個；只擋核心的埠，要重新啟動才恢復 |
| `interpreter_untrusted` | 可信直譯器不合格（容器裡擁有者鏈不是 root 或可被別人寫）；降級只能 `direct` |

  另外：`kernel_outdated` 也表示 READY 的 kernel 和原始碼不同；`landlock_abi_too_old` 也表示執行器的 ABI 小於 3；`probe_pending` 也表示第一次健康檢查還沒完成。
- `GET /isolation`（也有 `/v1/isolation`，`require_authenticated`；沒登入 401）：走 `ensure_ready`，回 `IsolationStatusResponse`：`level`、`expected`、`reason`、`detail`、`features`、`local`（`status`、`abi`、`reason`、`net`）、`local_issue`、`executor`（只有 `abi`、`net`，沒有可用執行器時是 null）、`block_ports_issue`、`repairs`（自癒計數：`attempted`、`repaired`、`refused_outside`、`refused_protected`、`refused_not_owner`、`nothing_changed`、`throttled`、`retried`、`retry_failed`、`permission_relock`、`denied_burst`、`window_resets_at`；不是 Linux 時是 null）。不帶路徑、roots、權杖、digest、`boot_id`、金鑰與代理人 ID。
- `GET /health`、`GET /system_health`（含 `/v1`）多 `system_notices`：`[{"code", "level"}]`，目前的代碼是 `autonomy_config_unreadable`、`auth_policies_unreadable`、`registration_unreadable`（都是 `warning`），文字由前端翻譯。`registration_unreadable` 是註冊開關的檔讀不懂、先當作關（ADR-0381），`status` 不變。`autonomy.json` 讀不到時 `status` 也是 `degraded`（沒有另外的欄位），`GET /v1/autonomy` 回的是暫代的最嚴值，這時 `POST /v1/autonomy` 照收到的整份寫檔並清掉 `autonomy_config_unreadable`（原檔被蓋掉；前端沒有擋存檔）；啟動時讀不到 `auth_policies.json`（`OSError`）時政策維持未載入、所有工具都拒絕，`permission_config_degraded_reason` 是 `auth_policies_unreadable`。
- 設定檔存在卻讀不出來時，讀取與存檔照 §1.6 的規則拒絕、不改檔（ADR-0361）；設定資料夾列不出來時啟動健檢中止。
- 封鎖埠多了從 Settings 的上游 URL、`connections.json` 全部條目、路由快照與 MCP registry 推得的非公網主機埠（80、443、53 除外；非公網只看字串、不查 DNS：IP 不是公網位址，或主機名是 `localhost`、單段名稱、`*.localhost`、`*.internal`、`*.local`、`*.home.arpa`，像 `nas.lan` 這類區網網域名不算），行程存活期間只增不減；`ModelManager.route_endpoints()`（唯讀）與 `reload_connections()`（設定快照匯入、啟動補檔、系統還原後呼叫）讓新連線立刻進名單。匯入含連線的設定快照後自訂模型路由先關閉，要重新掃描或重啟才恢復（同連線頁存檔）。系統還原失敗時（`routers/system.py` 的 except 分支，服務不重啟）也呼叫 `reload_connections()`，`connections.json` 沒變也一樣關閉自訂模型路由，要重新掃描或重啟。
- 終端：隔離內（層級不是 `none`）的指令失敗、輸出有 Permission denied／EACCES 又出現封鎖埠時，給模型的輸出多一行 `[isolation] Port <埠> is blocked inside the sandbox …; use a different port.`。
- 設定：`TOUKA_EXECUTOR_DIR`；執行器的資源上限 `TOUKA_EXECUTOR_MEM_LIMIT`、`TOUKA_EXECUTOR_PIDS_LIMIT`、`TOUKA_EXECUTOR_CPUS` 只給 compose 用（`.env.example` 有註解，預設 2g／512／2）。

## 初始管理員密碼交付（ADR-0232）

`ensure_admin_user` 保持 `_users_file_lock → _atomic_users_write` 與 SHA256→bcrypt；初始密碼檔受管寫入 OSError 傳固定 `ToukaException(PERSISTENCE_ERROR)`，在新增 admin／users commit 前停止，不回原 cause／路徑／密碼。既有 users bytes 或缺席狀態保持；既有 admin 不被重設。交付成功後 users 另一步失敗仍沿既有錯誤，沒有跨檔交易保證。

此來源修正不等於既有真實 admin 登入已恢復；沒有改角色、EmailStr、登入 rate limit／cookie／JWT 契約，也沒有 raw bcrypt fallback、匿名復原端點或自動帳戶修改。公開 endpoint/schema 未變，不重新生成 OpenAPI。


## 任務保存結果（可靠性 R2 B1，來源階段）

原生 `mission_tools` 收到 Memory `MissionPersistenceError` 時，以既有 `build_tool_error` 回傳
`error_class=internal_error`、`error_code=1302`（出貨 `PERSISTENCE_ERROR`）與 `outcome=unknown`；不回原 exception 內容，也不假稱任務初始化／更新／收案成功。
unknown 表示無法證明提交結果，建議先讀取看板再決定保存；不是可以自動重送的「確定未寫」。角色、目標 agent、review 與任務鎖邊界不變。
Dispatch 使用同一 Memory 保存入口，失敗先於 mission token 輪替與外部啟動；本批只驗 sandbox/mock，不啟動外部工具。本契約來源驗證狀態當時記在 HANDOVER，現在只留在開源前的私人歷史；發布／live 未執行。

## 對話保存／終態模型（可靠性 R2，來源候選）

`src/models/session_persistence.py` 是純Pydantic SSOT；saved含representation／revision，skipped分incognito／no_text（沒有文字也沒有工具步驟；只用了工具的一輪後端照存，含 `steps`，ADR-0319 PR 2）／generation_failed（基底與scope驗過後模型失敗，後端想存失敗那則但版本已經對不上、沒寫；生成中工具改過對話時就是這種。版本對得上時後端照存、終態 saved＋text，畫面在那個版本補存富版；提交結果不明回 unknown，ADR-0364），failed／unknown只回固定error_code。
網頁持久對話的一輪、心跳的每個脈衝另有存檔點（`turn_checkpoints`，ADR-0364）：開始時建一列（網頁在 `admit_ui_stream` 同一個交易，心跳經 `open_pulse_checkpoint`），工具邊界與至少每 30 秒寫一次。那一則存進對話時，不論誰存的，在同一個交易刪（`follow_save`）；沒有東西可存的另外刪；刪對話由觸發器一起刪，還原失效時整張表換新。按停止、被取代、做完或失敗但沒存成時不刪：內容定稿（`node_fields` 的 `settled`，不進節點），過 `LATE_SAVE_SECONDS`（60 秒）還沒有人存、那段對話也沒有在跑，就由後端接回（標 `generationStopped`、`generationFailed` 或什麼都不標，照它怎麼結束的），`GET /v1/ui/activity` 的 `finished` 多一筆；那時 Touka 重開也一樣接回。心跳的脈衝不等 60 秒：那段對話一空下來就接（`keep(next_for=…)`，ADR-0393），沒接成才照 60 秒。不寫進對話樹（版本不變、不算剪裁點）。Touka 重開時（`main.py`，開始服務之前）還沒定稿的合併成 `generationFailed`＋`interrupted` 的助理節點，重開時正在跑的步驟（含已核准還沒開始的）標 `resultUnknown`、還在等核准的標 `notRun`；對話列本身讀不了（strict 讀取失敗、JSON 或驗證錯誤）丟列並記固定 warning，暫時性讀寫錯誤才留列；接回的位置：那則問題還是最後一則就接在下面，後面已經有人說話就插在中間，已經有別的回覆就當成另一個版本，後兩種目前位置不動；`timestamp` 是那一輪開始的時間。那則問題不在了、擁有者、靈魂或範圍版本變了、舊家不合併；重置在 sessions 那一步刪掉的對話，列由觸發器一起刪（重開時沒有進行中的重置，所以不另看）。登出所有地方、停權、刪帳號不刪列。
同一生成helper登錄模型並拒絕重名差異；snapshot exists為必要boolean，present／absent內容互斥。
正常GET保持原形並含revision／derived round_count；`?snapshot=true`回strict typed存在或缺席，讀錯不發token。
POST必帶revision；existing DELETE需If-Match，strict absent仍200。SQLite同transaction read／compare／write，
revision涵蓋完整14欄readset、owner、absence、process epoch與generation；省略保留、合法null清除，auth_level:null不變。
**`POST /v1/ui/sessions/{id}` 可以只送有變的（ADR-0387）**：`messages`（整棵樹）與 `message_patch` 剛好帶一個，兩個都帶或都沒帶是 422。
`message_patch` 是 `{put, links, removed, currentId}`：`put` 是新的、改過的整則（鍵要等於那則的 `id`）；`links` 是內容沒變、只有 `parentId`／`childrenIds` 變的；`removed` 是刪掉的編號；`currentId` 必填。
先比 revision，不符照舊 200＋`failed`、什麼都不寫；符合才接到剛讀到的存檔上（`utils/message_patch.py` `apply_patch`），之後和收到整棵樹走同一條路（寫入的交易照舊再比一次 revision）。沒提到的那幾則一個字都不動。
接不上回 422 `VALIDATION_ERROR`、什麼都不寫：還沒有這段對話、接法指到沒有的那則、`currentId` 不在樹裡、那則的格式不對，或接完多出「指到不在的那一則」（存檔裡原本就斷掉的不算）。客戶端這時用同一個 revision 改送整棵。
原owner／agent／project／安全級授權保持；unknown不能當作未提交。

只有已授權明示 `ui_persistence` 使用 `_pump_ui_stream`／`_persist_ui_assistant_turn`。pipeline前同一snapshot
綁owner＋client revision，dispatcher admission再驗user節點；原requester不隨soul執行身分切換。
persistent 的 `ui_persistence` 有兩個選用欄位，說明這一輪那則怎麼來的（ADR-0357）：`typed: true`＝剛從輸入框送出；
`edited_from: "<節點編號>"`＝改了哪一則之後重送。admission 在同一個交易裡核對（這則是請求者剛剛那次存檔新增的；被改的
那則有他的紀錄而且文字沒變），成立才寫送出紀錄。兩個都沒帶、都帶、或核對不過都不算錯誤：這一輪照常開始，只是不當成
請求者說的話，Auto 審查用平常的標準。`GET /v1/ui/projects/list` 與專案概覽不回專案世代的欄位（`scope_token`、`scope_root`）。
UI envelope不送上游provider。無UI契約的已認證OpenAI／Anthropic及內部舊路徑不取得新保證。
`stored_history: true`（ADR-0386）＝`messages` 只有他這一則，歷史由伺服器從 `revision` 那份存檔組（`utils/web_history.py`，
`_authorize_ui_persistence` 比過版本之後、管線開始之前換掉 `request.messages`；Anthropic 端點的系統訊息放進 `system`）。帶了這一欄，
`messages` 必須剛好一則、`role` 是 `user`、內容是字串，不然 422；這一則不是存檔裡目前分支最後一則他說的話時，和版本不符回同一個 409。
照片合計超過 15 MB（base64 後）或 20 張時，較早的換成一句話，最新的一張一定附。沒帶這一欄就和以前一樣；舊版伺服器不認得，整個請求 422。
沒帶 `stored_history` 的 persistent 客戶端必須送這個對話完整的線性路徑：SoulLayer 據此在家對話本身不再插家對話（請求帶 persistent
`ui_persistence` 且路由核准 `ui_authorized`，兩者都要）；子對話、SNS、IDE 與沒帶 `ui_persistence` 的請求照舊插入（2026-10-29）。
fatal RoundError／rhythm中止分別為error／cancelled：失敗的由後端存、停止的由網頁存，沒存成的由後端晚點接回（ADR-0364）；只有確認保存才排非阻塞trim，
trim以strict原基底CAS，不能覆蓋UI新樹。詳 [ADR-0231](adr/0231-session-persistence-outcomes-and-revisions.md)。

## 真人 Heartbeat 排程橋接（ADR-0230，來源候選）

`GET/POST /v1/heartbeat/schedules` 與 `DELETE /v1/heartbeat/schedules/{schedule_id}` 使用
`get_current_user` 的 fresh human 身分；拒絕 service JWT、停權使用者，X-Agent-ID 不代替權限。
一般 user 只可見／管理 owned agents，admin 全域；既有 ID 更新同時驗舊與新 agent，刪除隱藏／不存在 ID 均 NOT_FOUND。

GET 回裸 list，輸出型別預設以正確呈現 sparse 舊排程；ETag 保持 HB schedules-only revision。
POST 為 upsert，mutation 必須 If-Match；bridge 先取得當前 revision／所有權，HB 在同一 transaction lock 內再驗，
競態回409且無副作用。沒有重新啟用 Proxy scheduler。

誰排的（ADR-0400）：GET 回 `ScheduleView`，比 Heartbeat 那一筆多 `made_by`（`you`／`other`／`unknown`，不給名字與編號；要確認的是 null）、
`needs_confirm`（開著、但主程式不認得或內容在別處改過，不會跑；時間已過的單次不算）、`stopped_reason`（`conversation_gone`、`changed_outside`）；ETag 仍是 Heartbeat 的版本。
POST 存檔的人就是排的人，只有停用不換人；瀏覽器送來的 `made_by`、`needs_confirm`、`stopped_reason`、`person_id`、`origin`、`content_by`、`commands`、`commands_by` 一律丟掉；
沒帶 `id` 時由主程式產生；提示以 `touka-schedule:` 開頭回 422 `HEARTBEAT_SCHEDULE_INVALID`。先改自己的表再送 Heartbeat，只有它明確說沒存（`committed: false` 或 `persisted: "OLD"`）才改回來；
存、刪、確認一次做一個。

`POST /v1/heartbeat/schedules/confirm`，body `{"ids": [...]}`（至少一個，多的欄位 422）加 If-Match，回 `{"status": "confirmed"}`：把這幾個記到呼叫的人名下。排程頁給管理員的清單只列他自己擁有的靈魂；端點照舊准他送管得到的任何一個。
每次當下驗證（`step_up_routes` 的 FRESH）。整批一起成功或都不做：沒帶 If-Match 428；編號不存在或管不到 404 `HEARTBEAT_SCHEDULE_NOT_FOUND`（不說是哪一個）；
清單變過、或有一個已經不用確認 409 `HEARTBEAT_REVISION_CONFLICT`。正在還原時，這幾個端點都回 409 `SYSTEM_RESTORE_IN_PROGRESS`。

固定 `HEARTBEAT_EXTERNAL_URL` origin（路徑只收空的、`/`、`/trigger`，取主機與埠；compose 預設帶 `/trigger`，2026-11-20）、拒絕 userinfo/query/fragment、無 redirect、單送且整體10秒。
空 shared secret 不送 HTTP；服務401/403轉上游失敗，mutation timeout回結果未知。
只有新 schedules APIRoute 對 RequestValidationError 做安全轉碼，不回 input/content/ctx；其他路由契約不擴改。
HB模型由純SSOT生成投影；出貨error example補齊舊選定registry的缺項，保留既有覆寫且不寫回。
詳 [ADR-0230](adr/0230-heartbeat-transaction-and-credential-contracts.md)；source 通過不等於已部署。

## 工具批准分類（ADR-0229，來源候選）

終端及自帶批准例外綁定可信 builtin 註冊 callable，模型的 `command` 不會把普通工具變成終端。
RoleGrants／MCP grant→PaC→HITL→公開參數驗證→可信 context→同一已解析 handler；批准等待中的 registry 變動不替換本次 handler。
真終端 `execute_command`／`bash` 保留既有批准通道及黑白名單；self-approval 工具保留自身人類介面（ADR-0254 起剩 `request_skill_install`、`request_mcp_creation` 兩個，`evolution_implement_and_verify` 改為一般分類）。
冒用例外工具名但 handler 不符回 `execution_classification_mismatch`。來源修復尚未發布／部署，詳[ADR-0229](adr/0229-trusted-tool-execution-classification.md)。

## 原生工具公開輸入與執行授權（ADR-0228）

typed native入口（`PUBLIC_TOOL_CONTRACTS` 列的工具）共用Pydantic public-input模型生成schema及驗證；Memory定義留Memory，其餘在 `src/tools/contracts.py`。
不廣告的舊名 `write_mcp_implementation` 照後繼工具 `evolution_implement_and_verify` 的共同欄位（`EvolutionImplementInput`，列在 `LEGACY_TOOL_CONTRACTS`）在同一處驗證：依賴必須是字串清單，不合回 `validation_error`、不執行；不產生 schema、不算 typed（ADR-0228 修訂）。
ToolExecutor先依verified identity的RoleGrants核對實際native名稱（builtin優先，再Memory），無grant在PaC/HITL前拒絕；schema廣告或YOLO不能擴大角色權限。
模型指定identity/session/project/runtime值先移除，再採可信Context；runtime SSOT仍為EXECUTION_CONTEXT_KWARG_NAMES。
只selected public入口拒絕未知/錯型別/非法日期，build_tool_error不回傳Pydantic原input或秘密。外部MCP與內部GDPR橋接保持原路徑。
evolution timeout_override/max_storage_mb僅收緊驗證sandbox上限且只clamp一次；create_skill author僅metadata；ide_open_diff session自動注入。
edit_soul沿既有0-based/min50/protected delete，五個動作共用檔名與內容檢查（ADR-0361 決定 10）；dispatch_subagent_group每批最多8，同時最多4。
研究工具三欄位與handler/schema不變；R2通用native角色grant執法適用其原角色權限。詳見[ADR-0228](adr/0228-native-tool-public-input-contracts.md)。

本文件定義了 ToukaProxy 對外暴露的端點、資料結構以及單一事實來源 (SSOT)。本文件旨在作為系統整合參考，不包含內部實作細節。

---

## 🛡️ 認證與身分識別 (Authentication & Identity)

全系統實施 **JWT (JSON Web Token)** 強制認證。

### 1. 雙軌認證機制 (Dual-Track Auth)
- **人類使用者 (Human Auth)**：
    - **登入端點**: `/auth/login` (核發 Access & Refresh Token)。
    - **先查來源 (ADR-0337)** ⭐：login、refresh、logout、logout/all（含 `/v1`）一開始就 `verify_origin`：帶了 Origin 而不是 Touka 網頁就 403，在次數限制與讀 cookie 之前；沒帶 Origin 的非瀏覽器呼叫照舊。
    - **憑證儲存**: Access Token 存於前端記憶體；Refresh Token 存於 `HttpOnly` Cookie。
    - **Cookie Secure 旗標 (H1/P15 fix)** ⭐：`SECURE_COOKIES` 預設值為 `True`（生產安全優先）；開發環境透過 `.env` 明確覆蓋 `SECURE_COOKIES=false`。
    - **登入次數 (H2，ADR-0380 修訂)** ⭐：`/auth/login` 算兩格，任何一格滿了就回 HTTP 429 `AUTH_RATE_LIMITED`，不驗密碼：同一個來源對同一個信箱 10 次／15 分（登入成功只清這一格）、同一個來源全部加起來 50 次／15 分（成功也算、不清）。先記次數再驗密碼。
    - **註冊與續期次數 (P6，ADR-0380 修訂)** ⭐：`/auth/register` 照來源 10 次／15 分；管理員關掉自己註冊時，格式正確的請求一律 403 `AUTH_REGISTRATION_CLOSED`（1127），不記次數、不算密碼，不說信箱有沒有人用；信箱格式不對、少了欄位照舊 422（ADR-0381）。`/auth/refresh` 照登入的那一處 100 次／15 分，和來源無關；沒帶續期卡或卡是壞的回 401、不計次。
    - **來源怎麼認 (ADR-0380)**：連線的位址；IPv6 照前 64 位元算同一個。`CLOUD_MODE` 開著、連進來的是私網或本機，而且 `X-Real-IP` 和 `X-Forwarded-For` 最後一個相同時，才照標頭的位址。家用 Docker 的所有人是同一個來源。
    - **換發機制**: `/auth/refresh` 支援靜默刷新，前提是 `users.json` 中的 Refresh Token 尚未過期。沒有帶續期 cookie 回 401 `AUTH_INVALID_TOKEN`（2026-12-16 起；以前回 500 `SYSTEM_ERROR`）。
    - **Token Rotation (H6 fix)** ⭐：每次 `/auth/refresh` 同時簽發新 access token + **新 refresh token**，舊 token 立即失效（限制竊取後的曝險窗口）。例外：同一處上一次換卡後 30 秒內，回的是這處目前那張（同一個 jti）（ADR-0334）。
    - **jti Replay Detection (P13 fix)** ⭐：Refresh token 包含唯一 `jti` claim（UUID）與裝置的 `sid`；`users.json` 的 `refresh_sessions` 每個裝置各存一個合法 jti（最多 10 處，超過時最久沒用的那處要重新登入）；重用舊 token 觸發 `AUTH_REFRESH_TOKEN_REUSE`（HTTP 401）並撤銷全部裝置的 session。寬限內（30 秒，同一處多分頁）改發這處目前的卡。同一個瀏覽器重新登入（`/auth/login` 帶著原本的 refresh cookie）換掉它原本那筆。找不到 `sid`（被擠掉、已撤銷）只回 `AUTH_INVALID_TOKEN`。升級前沒有 `sid` 的卡第一次續期時轉換。回應格式不變：`refresh_token_exp` 是所有裝置裡最晚的（ADR-0334）。判定重用時另設水位，攻擊者手上的 access token 立刻失效（ADR-0334 修訂）。
    - **自助改密碼 (DA25)** ⭐：`POST /v1/auth/change-password`（`get_current_user`，僅能改自己）——驗當前密碼（打錯 403，次數滿了 429，和其他重輸密碼的動作共用，ADR-0380）→設新密碼（`min_length=8`）→清 `is_temp_password`→撤銷 refresh token→刪 bootstrap 一次性密碼檔。補上臨時/一般密碼使用者原本缺失的自助改密通道。
    - **帳號停權強制 (DA23)** ⭐：`User.is_active`（`status=="active"`，SSOT property）在四閘門強制——`authenticate_user`（登入→403）、`verify_token`（中央 Bearer 閘→token 失效）、`get_current_user`（拒絕）、`refresh_access_token`（不換發、不誤觸 replay 撤銷）。停權即時生效；停權與解除停權都撤銷這個帳號全部登入並設水位，解除後要重新登入，之前的卡與 access token 不會復活（ADR-0334 修訂）。
- **代理人身分 (Agent Identity)**：
    - **身分物件**: 認證後生成 `AgentIdentity`，包含 `owner_user_id` 與技能清單。
    - **路由攔截**: 針對受保護路由，系統強制檢查請求者是否為該 Agent 的合法擁有者。
    - **沒登入不能聊天（C3 fix；ADR-0245 收緊）** ⭐：`/messages`、`/chat/completions`（含 `/v1`）掛授權閘道 `require_authenticated`，沒有已驗證身分一律 401 `AUTH_INVALID_TOKEN`，不再降級成 Guest；**禁止**讀取 `X-Agent-ID` Header 作為 fallback（防止 header 注入身份冒充）。
- **優雅降級 (Local Dynamic Handshake)** ⭐: 僅限**完全未附 Authorization** 的 `is_private`／`is_loopback` 來源請求，系統自動在回應標頭 `X-New-Auth-Token` 發放新 Token。**帶失效 token（過期/簽章不符）一律 401**（不分本地/外部、不降級、不發卡），客戶端應走 `/auth/refresh` 續期；前端已登入時亦不採納 `X-New-Auth-Token`（ADR-0131／禁令 60，杜絕 DebugAgent 降級卡挾持）。發出的卡帶首裝卡記號，系統認領後驗卡一律 401（ADR-0304）。
- **Query Token 降級驗證 (H3 fix)** ⭐: 針對無法手動注入 `Authorization` Header 的客戶端（例如瀏覽器原生 `EventSource` 的 SSE 串流連線），後端認證核心中介 `get_optional_identity` 支援從 URL Query 參數 `token` 中提取 JWT Token 並執行合法性與效期驗證。
- **會話終止 (Logout)**:
    - **端點**: `POST /v1/auth/logout`（只登出這一處）、`POST /v1/auth/logout/all`（登出所有地方；ADR-0336）。兩個都先查來源，只收 Touka 自己的網頁或沒帶 Origin 的呼叫（ADR-0337）
    - **行為**: 伺服器會發送 `Set-Cookie` 標頭撤銷 `refresh_token`。`/auth/logout` 只拿掉這張卡那一處的 session（升級前還沒轉換的舊卡就清舊欄位），不設水位；那一處的 access token 帶 `sid`，跟著立刻失效。`/auth/logout/all` 撤銷這個帳號全部登入並設水位。兩個都憑 refresh cookie、只認帳號裡現存那一處的卡（過得了水位、`sid` 還在，或對得上的升級前舊卡）；作廢的舊卡什麼都不做。回應 `LogoutResult`：`{"message": "Logged out", "revoked": true|false}`，處理完成時不論有沒有撤銷都清 cookie；讀寫 `users.json` 失敗時回錯誤、cookie 不清（ADR-0334 修訂）。access token 帶 `sid` 時，`sid` 已不在 `refresh_sessions` 就當作失效（401）；沒有 `sid` 的照舊只看水位（ADR-0336）。
    - **SSOT**: Cookie 必須設為 `path="/"`, 前端請求必須帶入 `credentials: 'include'`。

### 1.5 終端機審核 API 安全 (Terminal Approval Security) ⭐
- **端點**: `POST /terminal/approve/{exec_id}` / `POST /terminal/reject/{exec_id}`；`GET /terminal/stream`、`GET /terminal/history`
- **C8 fix（2026-11-24 收緊，外部審查第 12 項）**：四個端點都掛 `Depends(require_admin_human)`，只收人類管理員本人；admin 代打、靈魂權杖、Debugger、首次安裝前的本機開發卡一律 403 `AUTH_ADMIN_REQUIRED`。身分在查 `exec_id` 之前驗，沒權限的人對不存在的編號也是 403。
- **M1 fix（2026-11-24 收緊）**：核准與拒絕改用 `require_trusted_origin()` — 一定要帶 `Origin`，而且是 Touka 自己的網頁，否則 403。信任的來源 2026-11-30 起是 ADR-0337 的名單（`utils/ui_origin.py`：本機或私網、開在 `CHAT_PORT`（沒設就是 3001），加上明確設定的 `UI_DEFAULT_URL` 與 `ALLOWED_ORIGINS`；不再信任 3000 埠），和 CORS 共用。
- **M2/N5 fix**：`pending_approvals` 佇列上限 `MAX_PENDING_APPROVALS = 50`；所有佇列修改在 `_approval_lock`（asyncio.Lock）內執行。
- **在場（ADR-0366）**：`request_approval` 帶 `session_id` 時記在 `approval_sessions`；這一輪的請求者在 lock 內按核准或拒絕算一次操作（別人按的不算），收回與讀到結果時清掉。YOLO 串接指令等核准時這一輪降級，申請收回、紀錄是 `presence_lapsed`，之後別的管理員按核准也不跑。

### 1.6 MCP 配置端點安全 (M4/N3 fix) ⭐
- **端點**: `GET/POST /mcp/ui/config`
- **行為**：磁碟上的每一台都**必須**經過 `MCPServerItem.model_validate()` 驗證才回傳。
- **`MCPServerItem.command`** 加 `@field_validator` 拒絕 shell metachar (`; | & ` $ < > ( ) \n \r`)；過不了的那台不回內容，只列在 `invalid_servers`（`name`、`where`、`kind`），其他台照常回。
- **看不懂的條目（ADR-0361）**：POST 一律照原樣保留，`remove_invalid` 點名的才刪，`mcpServers` 裡同名的算修好；磁碟上要帶過去的欄位（工具限制、隔離、授權）自己寫錯時回 409，`where` 說是哪一個，不存檔。舊客戶端不送 `remove_invalid` 也會保留。
- **設定檔讀不出來（ADR-0361；連線、機器人、群聊白名單、MCP 設定頁與 Hub 的安裝、創建、同步共用）**：內容讀不懂回 409 `CONFIG_UNREADABLE`（1313），`detail.file` 是檔名、`detail.where` 是位置；暫時讀不到回 `PERSISTENCE_ERROR`。都不改檔，也不帶檔案內容。
- **靈魂的設定檔讀不出來（ADR-0361 決定 11）**：`GET /v1/souls` 那一筆 `config` 是 `{}`，`config_problem` 是 `broken`（內容壞了，或巢狀超過 64 層）、`missing`（登記過的靈魂，設定檔不見了）或 `locked`（暫時打不開），正常是 `null`；`POST /v1/souls/{soul_id}` 內容壞掉或不見時照送來的重建（壞檔留在 `.bak`、舊對話不失效），暫時打不開回 `PERSISTENCE_ERROR`、不寫。`GET /ui/custom_models`（清單與單筆）也有 `config_problem`（`broken`、`locked`、`null`），存檔規則相同。
- **MCP 2026 合約（ADR-0198～0200／0221）**：現行 modern-only 的 runtime `ProtocolServerConfig` 與 wire `MCPServerItem` 只接受 `protocol_mode="2026-07-28"`；保留 `auth_mode`、`auth_profile_id`、`capability_policy`，移除 `sse_compat_enabled`。必須真送 `server/discover`，完整驗證 version／capabilities 後才 adopt；包含 `-32601 Method Not Found` 在內的 discovery 或 validation error 全部 fail-loud，不重連 legacy。
- **舊 UI 防覆寫**：POST 只寫 client 明示欄位；舊版 UI 省略上述遷移欄位時，必須從磁碟既有條目 carry over，不得以 schema 預設把 OAuth／protocol policy 洗回預設值。帶 headers 的舊 remote runtime 條目保守推導 `auth_mode=static_headers`。
- **`POST /mcp/hub/install` (N3 fix)**：必須帶有效 JWT；只接受管理員（含代打），其他 403 `AUTH_ADMIN_REQUIRED`（ADR-0377）。
- **更新 MCP 與舊金鑰（ADR-0361 決定 14）**：`GET /mcp/hub` 每筆帶 `keeps_credentials`（精選、官方為真；條目自己寫的不算）。`/mcp/hub/install` 同名重裝時，只有它為真、而且連線位置沒換（只升版本算沒換）才沿用舊 `env`（順序：配方預設、舊值、這次填的、提示字）；工具限制與 `enabled` 一律沿用。
- **`GET /mcp/ui/config` 的金鑰（ADR-0361 決定 14 修訂，2026-12-24）**：`env` 的名稱或內容像金鑰、或被標頭的 `${變數}` 用到的，都是遮罩；`headers` 只有純 `${變數}`（前面可以有 `Bearer ` 這類一個字）看得到，寫死的值是遮罩。`command`、`args`、`url` 照原文。
- **`POST /mcp/ui/config` 補回遮罩**：遠端網址換了去處、本機與遠端互換、寫死的 `Host` 標頭不同、改名，或找不到原值（含值裡夾著圓點）時，整份拒絕：409 `SECRET_REENTRY_REQUIRED`（1314），`detail.names` 用逗號列出所有要重填的名稱；設定檔與隔離紀錄都不寫。不是人類（也不是管理員代打）存的，程式、參數、環境變數或標頭和 GET 給的有任何不同也算。判斷在 `utils/stored_credentials.py`。

### 1.6a MCP runtime request boundary（ADR-0198）⭐
- `ProtocolManager.call_tool_on_server` 必須接收由已驗證 pipeline identity 建立的 `McpRequestContext`；其中保留身分代打前的 `human_principal_id`，供 user OAuth／enterprise handle 隔離。
- principal-scoped handle key 為 installation＋principal＋protocol mode＋config generation；啟動時不連 private handle，identity-less catalog 不列 private installation。
- MCP SDK 結果先轉 canonical descriptor/outcome/error；`isError=true` 是合法工具錯誤，不當成功也不升成 HTTP 500。文字化僅在 `ToolExecutor` 最末端進行。
- `tools/call` 完成結果不快取；相同參數的兩次副作用呼叫必須各執行一次。
- health／restart／cleanup 分 installation 與 principal handle；單一 principal 的錯誤不得污染其他 principal 或 installation 全域健康。

### 1.6b MCP Python SDK v2 runtime（ADR-0199）⭐

- client 使用 public `Client(target, mode=..., cache=None)`；stdio 與 remote 共用同一
  lifecycle adapter，Creation 另以 clean launch environment 啟動候選產物。
- remote Streamable HTTP 必須使用 Touka 的 `httpx2.AsyncClient` factory：顯式
  SSLContext、四類 timeout、`follow_redirects=false`、`trust_env=false` 與 header
  allowlist redaction。
- health 顯示 negotiated `protocol_version`、`server_capabilities`、`server_info`；
  `server_info` 僅作診斷顯示，嚴禁參與授權。
- Dispatch 只提供 `/mcp`（ADR-0221 modern-only；舊 `/sse` 相容窗已退役）。

### 1.6c MCP 2026 P3 conformance boundary（ADR-0200）⭐

- modern 每 request 必須帶 protocolVersion/clientCapabilities metadata；Streamable
  HTTP 每訊息獨立 POST，接受 JSON 與 request-scoped SSE，無 modern GET、
  `Mcp-Session-Id` 或 `Last-Event-ID`。
- missing metadata、header mismatch、missing capability、unsupported version 分別保留
  `-32602/-32020/-32021/-32022`，不得被 legacy fallback 掩蓋；serverInfo 仍僅顯示。
- canonical complete result 保留 object/array/string/number/boolean/null，另保存欄位
  presence 以區分缺席與顯式 null。
- modern 協定行為由 sandbox 整合測試以實際 Proxy client 對 Node IDE 驗證 exact `2026-07-28` discover、完整工具集合、工具呼叫、Bearer／local request guard 與多 client 取消隔離（`tests/integration/test_mcp_modern_companion.py`）；不能以裸 socket 或 exit0 代替協定健康。

### 1.6d ToukaDispatch modern transport 與 request auth（ADR-0201）⭐

- 只提供 stateless Streamable HTTP `/mcp`；舊 `GET /sse` 與 `POST /sse/messages/` 回 404。modern request-scoped SSE 保留。維護者已確認沒有舊版使用需求，不再安排 sunset traffic 調查。
- MCP connection/session/clientInfo 不具授權力。Handshake 後每次 tool call 都
  顯式帶 application `session_token`，並重驗 expiry、server-owned transport、
  audience、method 與 external mission generation。
- credential store 不保存 bearer 明文或 caller 自述資料；只存 token digest 與
  執法分面。mission token 於首次成功外部 handshake 時原子消耗，新 mission rotation
  原子撤銷舊 generation credential 與 external session。
- `DISPATCH_URL` 是完整 modern endpoint（預設 `http://localhost:8083/mcp`），不得自行附加路徑或 fallback。
- supervisor readiness 真送 modern discover／tools-list；`/health` 只暴露匿名
  transport 計數、internal/external handshake 計數與最近 protocol/transport 使用。

### 1.6e MCP Tools／Resources／Prompts data plane（ADR-0203）⭐

- `GET /mcp/{server}/tools` 回完整 tool descriptor 與安裝政策狀態；不合法 schema
  只隔離該 tool。provider function schema 只能在 `ProtocolManager.get_all_tools`
  最後投影。
- `GET /mcp/{server}/resources`、`GET /mcp/{server}/resource-templates`、
  `POST /mcp/{server}/resources/read`、`GET /mcp/{server}/prompts`、
  `POST /mcp/{server}/prompts/get` 皆有 Pydantic response model 與 `/v1` 對等路徑。
- 所有 list 走完 cursor；頁數、項目、單筆與 aggregate payload 皆有限額，cursor
  loop fail-loud。capability 缺席或 `-32601` 回 `supported=false`，不發假廣告。
- resource URI 僅作不可信識別字：拒絕 `file:`、相對 URI、Windows path、控制字元與
  反斜線，永遠不交給本機 filesystem；本機資料仍只經 `ResourceManager`。
- Resources／Prompts data plane 須同時通過管理角色閘與
  `PermissionService.is_mcp_server_allowed()`；read/get POST 另經 `verify_origin()`。
  外部文字執行 DLP／prompt-injection 標記（在執行緒裡做，時間和長度成正比；工具結果
  不經過；2026-12-27），
  prompt result 固定 `trust="untrusted"`。
- tool schema 無 `$schema` 時補 Draft 2020-12；input root 必須是 object、output
  root 不限。只允許可解析的 internal `$ref`／`$dynamicRef`，外部 ref 不抓；深度、
  subschema、encoded bytes 與 validation time 皆有限額。

### 1.6f MCP ephemeral MRTR／HITL（ADR-0205）⭐

- modern `tools/call`、`resources/read`、`prompts/get` 若回 `input_required`，由同一
  coroutine 的低階 session driver 續行。上游 opaque continuation state 只留在
  driver stack frame，不進 DB、API response、SSE、log 或 telemetry。
- 每輪上游 retry 前重新驗證 active human／owner、installation enabled＋generation、
  server/tool grant、per-installation tool policy、session owner、較嚴格 auth level
  與 PaC；等待期間任一權限被撤銷即以 403／結構化 permission error 終止。
- 只有有聊天 interaction sink 的 foreground request 可詢問人類；headless、
  heartbeat、dispatch 或缺精確 context 一律 decline。Auto／YOLO 不推導同意。
- SSE `mcp_interaction_request` 只含 local `mcpint_*` ID、message、扁平 primitive
  Draft 2020-12 form schema 與 timeout；`mcp_interaction_resolved` 只含終態。
- 人類以 `POST /v1/tools/approve/{id}`（可帶 `{payload}`）、
  `POST /v1/tools/reject/{id}` 或 `POST /v1/tools/cancel/{id}` 解算；三端點皆需
  human ownership/admin 與 Origin 驗證。process restart／stream cancellation
  不恢復、不 replay。

### 1.6g MCP 互動式 OAuth authorization-code（ADR-0206）⭐

- P8-A 只支援前景 verified human 的 `oauth_user` authorization-code＋PKCE S256；
  client credentials、enterprise、heartbeat／dispatch delegation 與 DPoP 維持 unsupported。
- `POST /mcp/servers/{server}/oauth/start`、`GET .../oauth/status`、
  `DELETE .../oauth` 皆有 `/v1` 對等路徑；start／disconnect 另驗 Origin，並以
  human＋execution soul＋installation/generation＋profile/generation 建 stable slot。
- 再按一次 `start` 會取消還沒完成的那一次、回新的網址；先開的那個分頁完成時回 422。`reused` 保留在合約裡，
  正常情況都是 `false`。中斷連線用和換憑證相同的用戶端認證方式通知授權伺服器；對方回錯誤、或 5 秒內沒有
  回答時回 502，本機的授權照樣作廢（ADR-0206 的 2026-12-26 修訂，下兩條同）。
- 換金鑰（`POST /admin/mcp/oauth/keys/rotation`）要求金鑰寫在 `.env`、代號和資料庫記的相同、內容和正在用的相同，
  而且沒有還留著的舊金鑰，否則什麼都不寫就回 409：不在 `.env`、或外部金鑰是 `MCP_OAUTH_KEY_ROTATION_UNAVAILABLE`，其他
  （含 `.env` 的金鑰看不懂）是 `MCP_OAUTH_KEY_ROTATION_CONFLICT`。
- 設定檔的版本號不對，或刪除不存在的設定檔：409 `MCP_OAUTH_STALE_AUTHORIZATION`，不凍結任何授權。
- callback 固定為 `/mcp/oauth/callback`（及 `/v1` parity），只接受全域 policy 綁定的
  method／response mode。預設 `form_post`；query 模式須明示 canary。parser 對 body、欄位
  與單欄 bytes 早期限流，state 在 token exchange 前 CAS 單次消耗。
- callback HTML `no-store`／`no-referrer`／nonce CSP，先以 `history.replaceState` 清除當前
  Touka callback entry，再只向 exact UI origin 傳 `{type, operationId, status}`；API、log、
  popup message 與 browser storage 永不回傳 token、code、verifier、client secret 或 raw state。
- non-secret profile CRUD 與 managed key rotation 位於 `/admin/mcp/oauth/*`，只接受 verified
  human admin；mutation route 另驗 Origin。profile 私網例外須 exact installation＋exact HTTPS
  origin＋CIDR 三者同時匹配。
- credential SSOT 是 `${TOUKA_CONFIG_DIR}/mcp_oauth.sqlite3`（AES-256-GCM＋HMAC lookup＋CAS/
  lease/fence）；key ring 在 `.env`。一般備份排除 DB/WAL/SHM 與 key/rotation secret；restore
  若撞到現有 OAuth store/key 回 `MCP_OAUTH_RESTORE_CONFLICT`，不自動覆寫或刪除。
- `TOUKA_MCP_OAUTH_USER_ENABLED=false` 是預設 kill switch。關閉時拒絕新 start/callback commit/
  refresh/bearer egress，但保留加密 store/key，且 `none`／`static_headers` 舊路徑不做 OAuth I/O。

### 1.6h MCP workload OAuth／owner delegation（ADR-0207）⭐

- `auth_mode=oauth_client_credentials` 只接受 `ExecutionKind.HEARTBEAT`。direct authority 只支援
  `client_secret_basic`／`client_secret_post`；foreground、dispatch、enterprise、
  `private_key_jwt`、DPoP 與 JWT bearer 固定 fail-closed。
- 每次 `tools/call` 先建立短命單次 authorization ticket；HTTP auth 從實際 outbound JSON-RPC body
  驗 method/raw tool/arguments digest。initialize/discover/catalog/transport GET 使用獨立 bootstrap
  authority；workload handle key 使用同一組 security dimensions，禁止跨 authority 或 tool 重用。
- owner delegation 綁 exact P8-A active grant，但不複製 token。owner API 只送 installation/
  generation、exact tool、scope 與 expiry；profile/grant ID/version 由 Proxy 推導。P8-A source
  disconnect 必須先撤銷並 drain 所有衍生 delegation。
- 列出與收回委託只看是不是登入的人自己委託的，不看他現在還是不是這個靈魂的擁有者；別人的看不到（空清單）、
  收不回（403）。新增仍要求唯一擁有者。同一個編號的委託屬於別人而且仍有效（沒到期，而且他仍是那個靈魂唯一的
  在職擁有者）時回 422。委託的版本可以跳號（ADR-0207 的 2026-12-26 修訂，下一條同）。
- 設定檔的版本號不對回 422，不留下待修復的項目。`recovery/retry` 在收回或改設定的工作還沒停時回 200 加目前的
  清單（「還在等」沒有記成時回 409 `MCP_OAUTH_STALE_AUTHORIZATION`），停了以後再叫一次才清空。換金鑰的條件與 409 和
  使用者授權相同；`.env` 的金鑰和正在用的不同時，`recovery/retry` 也可能回同一個 409。
- 只有單一 Proxy process 可啟用：`TOUKA_MCP_OAUTH_WORKLOAD_FILESYSTEM_KIND=local` 且 lifespan
  取得 `mcp_oauth_p8b_runtime.lock`。remote/unknown filesystem、第二個 process 或多 worker 拒絕啟動。
- egress 次序固定為 durable audit intent → boot-local permit → permit 後 exact authority recheck → begin send →
  task exit/cancel acknowledge。permit TTL 不代表已開始 send 完成；撤權 drain 逾時保留 recovery fence。
  token exchange 與 delegated refresh 的 permit 綁的是已凍結之實際 OAuth `POST` endpoint／grant／
  resource／scope／client-auth shape 與 authority generation 的 secret-free digest，不得重用 MCP tool args digest。
  delegated refresh 的 permit 與 send 共用同一 frozen prepared request：Basic auth 只進 header，
  Post auth 才進 form；未知或 secret shape 不一致的 method 在 permit/network 前拒絕。
  已消耗 tool ticket replay index 有固定容量並按 ticket expiry prune；容量滿時在 audit/network 前拒絕。
- admin API：`/admin/mcp/oauth/workload/profiles*`、`.../credential`、`.../metadata/refresh`、
  `/admin/mcp/oauth/workload/recovery`、`.../recovery/retry`、
  `.../recovery/transitions/{operation_id}/reconcile`、`/admin/mcp/oauth/workload/keys/rotation`。
  metadata refresh 只回 minimal status；統一 recovery 投影涵蓋 transition/pending revocation/rotation。owner API：
  `/mcp/agents/{agent_id}/oauth/delegations*`，response 不含 P8-A source slot、grant ID/version 或 owner
  internal binding；皆有 `/v1` parity，mutation 驗 Origin。transition reconcile 必須由 admin 明示
  `confirm_present`／`confirm_absent`，再由 server 對 exact durable operation 與實際 JSON/SQLite state 驗證。
- secret/runtime SSOT 為 `${TOUKA_CONFIG_DIR}/mcp_oauth_workload.sqlite3` 與獨立
  `TOUKA_MCP_OAUTH_WORKLOAD_KEY*`；non-secret policy 為 workload profile/delegation JSON。
  備份排除 DB/WAL/SHM 與 key/rotation env；restore collision 與 P8-A 共用 fail-closed error。
- audit outbox sink 的暫時性一般例外保留 pending row，lifespan maintenance 以固定間隔重試；
  log 只帶 exception type，不帶可能含 credential 的 exception message，task cancellation 仍向外傳播。
- 每個 P8-B authority mutation 先在 SQLite claim exact `operation_id`＋kind；profile、credential、
  metadata、delegation、source disconnect、rotation 與 recovery/retry 共用單一 coordinator。
  fence completion 必須同時符合 process-local token 與 durable owner CAS；cancel/crash 不清 blocker。
- source disconnect 的 revocation row 保存由 exact delegation mirror 在 tombstone transaction 重算驗證的
  canonical source-slot digest 與 mutation operation ID。
  restart 後從 durable row 重建 fence、drain 並 finalize；`_pending_source_disconnects` 僅為 cache，
  不得單獨授權 P8-A grant disconnect。無法證明 owner 的 legacy row 固定 `recovery_required`。

### 1.7 連線管理端點安全 (N1/N2 fix) ⭐
- **端點**: `GET/POST /ui/connections`、`GET /ui/connections/status`
- **N1/N2 fix**：全端點加入 `_require_connections_role()` dependency；只接受 `admin`（含代打）、`Debugger`（ADR-0377）。
- **N9 fix**：`/status` 端點回傳消毒後的錯誤狀態（`"ok"` 或 `"connection_error"`），不回傳含 API key 的原始 exception string。
- **金鑰只跟著原本的去處（ADR-0361 決定 14 修訂，2026-12-24）**：`POST /ui/connections` 收到遮罩而網址換了去處時，整份拒絕：409 `SECRET_REENTRY_REQUIRED`（1314），`detail.names` 列出所有要重填的連線。只差協定或主機的大小寫、結尾斜線、預設埠、網址裡的帳密，算同一個去處。Proxy 那一筆（供應商或 `id` 是 `proxy`，而且這次沒有改供應商）例外：每台裝置送來的是自己連 Touka 的網址，沒重填金鑰時（遮罩或空的都算）存著的網址與金鑰都不動、不拒絕。成功回 `ConnectionsSaved`（`status`、`keys_missing`）；`keys_missing` 是照樣存了但沒有金鑰的連線：找不到原值，或原本有金鑰、存完沒有了（網址有沒有換都算；分不出有意清除或開著的舊頁面清掉的，都列一次）。
- **控制面／上游隔離（ADR-0208）**：`provider=proxy` 只代表 ToukaChat → ToukaProxy 控制面，
  不參與 Proxy 的模型探索。其他受管理 connection 才可建立模型上游路由。
- **路由原子性（ADR-0208）**：自訂 endpoint＋key 只存在不可變 `CustomModelRoute` 記憶體
  快照；兩者整組採用，空 key 不得回退正式 provider key，且不進 Models API／`models.json`。
- **公開 chat 限制（ADR-0208）**：`OpenAIChatRequest`／`AnthropicRequest.base_url` 僅允許
  `null` 或省略；非空值於 Pydantic 邊界回 422。`baseUrl`、`base-url`、大小寫等語意別名
  也一律回 422，不得被 Pydantic 當未知 extra 靜默忽略。JWT／refresh／LDH 行為不變。

### 1.7a 設定匯出／匯入與下載備份（ADR-0112、ADR-0108 的 2026-12-24 修訂）⭐
- **`POST /system/settings/export`**（管理員、CSRF）：MCP 的環境變數（開關除外）、寫死的標頭，程式、參數與網址裡認得出來的金鑰，以及連線的金鑰都遮掉；Touka 不認得的欄位不帶（MCP 與連線都是），MCP 的環境變數、標頭、參數型別寫錯時也不帶。認不出來的短字串可能還在。`schema_version` 是 2，舊版 Touka 會拒收。明文與加密都記稽核，記的是登入的本人。
- **`POST /system/settings/import`**（管理員、CSRF、套用時重打密碼）：會讓本機存好的金鑰換去處的那一筆整筆維持本機，列在 `warnings`，別筆照常；預覽（`dry_run`）與兩種模式都一樣。只要有開關以外的環境變數、寫死的標頭或認得出來的金鑰，就算存著金鑰。環境變數在檔案裡沒有值，維持本機現在的；不像金鑰的那幾個，名稱也列在 `warnings`。本機沒有那一筆、檔案裡的網址或參數又被遮住時不匯入，也列在 `warnings`。目標沒有值可補的環境變數與標頭列在 `skipped_secrets`（標頭寫成 `mcp:名稱:headers.標頭`）。
- **`POST /system/backups/{filename}/download`**（管理員、CSRF）：請求多了必填的 `current_password`（登入密碼，驗登入的本人，代打時也是）；錯了回 403 `AUTH_REAUTH_FAILED`，次數滿了回 429 `AUTH_RATE_LIMITED`（ADR-0380，套用設定匯入也是），都在看檔名與加密之前。`passphrase` 至少 12 字。

### 1.8 Project Overview IDOR 防護 (N10 fix) ⭐
- **端點**: `GET /ui/projects/{project_id}/overview`
- **N10 fix**：加入 `Depends(get_verified_identity)` + 專案歸屬檢查（主人、admin、Debugger），防止匿名枚舉其他使用者的專案稽核日誌。

### 1.9 全域安全中間件 (P11/P19 fix) ⭐
- **SecurityHeadersMiddleware**（`ToukaProxy/src/middleware/security_headers.py`）：每個回應自動加入：
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: strict-origin-when-cross-origin`
- **RequestSizeLimitMiddleware**（`ToukaProxy/src/middleware/request_size_limit.py`）：讀取 `Content-Length`，超過 `MAX_REQUEST_BODY_BYTES`（預設 10MB，由 `config.py` 定義）回 HTTP 413 `REQUEST_TOO_LARGE`。它在 CORS 的裡層（2026-12-26，ADR-0264 修訂），放行的網頁讀得到這個 413；之前沒有 CORS 標頭，瀏覽器只會說連線失敗。加新的中間件時不要把它換到外層。
- **CORS 來源正則放行（2026-07-02，E#17 security，ADR-0118）** ⭐（已由下一條 ADR-0337 收窄）：`main.py` 的 CORS 當時以 `allow_origin_regex` 放行 `localhost` / `127.0.0.1` / `[::1]` / 私網 LAN（`10/8`、`172.16-31`、`192.168/16`）任意埠 ＋ `vscode-webview://.*`，同時保留 `allow_origins` 給 `ALLOWED_ORIGINS` 中的公開網域。修正：先前經 `127.0.0.1:PORT` 或 LAN IP（手機／第二裝置）開啟 UI 時所有 API 呼叫被 CORS 阻擋的問題。
- **只信任 Touka 自己的網頁（2026-11-30，ADR-0337）** ⭐：上一條的「任意埠」讓同一台電腦其他埠的網頁能帶 cookie 續期、讀到登入卡，已收窄。CORS 改用 `middleware/ui_origin_cors.py` 的 `UiOriginCORSMiddleware`，判斷全交給 `utils/ui_origin.py` 的 `is_ui_origin`（和 `csrf_guard` 同一份名單）：本機（`localhost`、`127.0.0.1`、`[::1]`）或私網 IP，而且埠是 `CHAT_PORT`（沒設就是 3001）；加上明確設定的 `UI_DEFAULT_URL` 與 `ALLOWED_ORIGINS` 列的網址。其他一律不放行，包括 3000 埠、`vscode-webview://`、`null`。寫壞的 `CHAT_PORT`、`ALLOWED_ORIGINS` 條目啟動時記一次怎麼修。`login`、`refresh`、`logout`、`logout/all`（含 `/v1`）一開始就 `verify_origin`：其他埠來的 403，不換卡、不用掉續期次數、不登出；沒帶 Origin 的非瀏覽器呼叫照舊。把網頁開在 3001 以外要設 `CHAT_PORT`；網頁與後端同網址的反向代理要把網址寫進 `ALLOWED_ORIGINS`。

### 1.10 觀測端點認證 (P22 fix) ⭐
- `/logs`、`/logs/recent`、`/logs/proxy`、`/memory`、`/memory/list`、`/memory/health`、`/tools`、`/tools_stats`、`/system_logs` 均需帶有效 `Depends(get_verified_identity)`。
- 僅 `/health`、`/system_health` 列為公開（allowlist）。`/monitor/summary` 2026-12-24 移除，外部監控用 `/health`。

### 1.10b 韌性可觀察性 (Resilience Observability) — ADR-0078 ⭐
- **`GET /v1/stats` 折入 `interrupted_runs`**：ToukaProxy 啟動時 `autonomy_service.scan_and_clear_interrupted()` 掃描各 agent `autonomy_log.json` 殘留的 `heartbeat_in_flight` 標記（上次當機/被關時未跑完的背景脈衝），供前端系統面板「上次有 N 件沒做完的事」通知（標題不分心跳或網頁那一輪，見 1.10b 的 `kind`；沿用 `daily_quota`/`background_activity` 的 fold 技巧，免改 openapi/api.ts）。
- **`interrupted_runs` 有兩種（ADR-0364）**：`kind: "heartbeat"`（心跳，每次一筆；`heartbeat_in_flight` 改成每次一個鍵，並行的兩次互不清掉）與 `kind: "turn"`（網頁那一輪被 Touka 重開打斷、重開時合併回對話：`session_id`、`agent`、`started_at` 秒、`steps_unknown`；只給那一輪的請求者本人看，管理員也看不到別人的，不帶內容與請求者；只在記憶體，那段對話開了新的一輪就不列）。前端照樣顯示，對 `turn` 給「開啟對話」（不是重新觸發）；查的時候對話已刪就從記憶體清掉、不列，請求者已經不能存取或讀不到時不列（ADR-0367）。
- **`GET /v1/stats` 依身分過濾（2026-10-28）**：`background_activity`、`interrupted_runs` 只列 `authorization_gateway.can_access_session` 放行的靈魂：admin（含代打）與 Debugger 看全部，人類看自己擁有的，代理只看自己，沒有 `agent` 的紀錄只給 admin 與 Debugger。`usage_history`／`total_usage` 只給 admin（`is_admin_authority`），其他人是 `[]`／`0`；`dispatch_supervisor.pid` 對 admin 以外是 `null`。鍵與型別不變。一般人類每遇到一個不同的靈魂會讀一次使用者資料（`users.json`）判斷擁有權；檔案存在但讀壞時這次 `/stats` 整個回 `PERSISTENCE_ERROR`（拒絕而不放寬）；檔案不存在時當成不擁有任何靈魂。`token_usage` 也用同一個判斷過濾（2026-10-29），看不到的靈魂不讀檔、不出現在鍵裡：Owner 代理只看自己，人類 admin 與 Debugger 看全部；其他身分（一般使用者、admin 代打、其他代理角色）仍是 `{}`（`list_all_agent_stats` 本來就不給）。
- **`GET /v1/stats` 折入 `failed_handovers`（ADR-0307）**：換家交接累計失敗三次的紀錄（`agent`、`old_session`、`new_session`、`failures`、`updated_at`），依身分過濾同上；讀不到時是空清單。舊家在這段期間照舊唯讀，失敗的紀錄每次啟動後第一次觸發或滿 24 小時自動再試。
- **`GET /v1/stats/approvals`（ADR-0355）**：核准卡統計，只給人類管理員（`require_admin_human`；代打、靈魂與一般使用者 403），根路徑同。`days` 1～30（預設 7）。回 `ApprovalStatsResponse`：卡數、各分類 `[{code, count}]`（結局、為什麼跳卡、哪一種卡、審查員轉人的碼）、最常跳卡的工具（最多 20 個）、審查次數與問了模型的次數、審查的碼與判決、授權清單的變動（`grants_by_code`：`grant_created`、`grant_revoked`、`grant_exists`、`grant_rejected`，ADR-0357）、只有人能核准的原因（`by_human_only_detail`：F1～F8、`unisolated`、`eval`、`substitution`、`variable`、`write_redirect`、`other`，ADR-0355 決定 9）、沒有跳卡就被擋的次數（`blocks_by_code`：`yolo_chained`〔2026-12-25 起只剩照舊被擋的串接，和之前不能直接比，ADR-0379〕、`no_approval_channel`、`legacy_unisolated`，決定 10；有人在場的對話與沒人在場的心跳、子代理、派工混在一起）、台北日期分天、略過的列數、`oldest_epoch`（最舊那個檔第一列有效資料）與不算在內的審批面。不帶對話、使用者或任何自由文字。資料在 `stats/approval_cards.csv`（滿 2 MiB 換成 `.1`，只留一代），讀取只讀每個檔尾端 2 MiB；讀不到或 10 秒讀不完回 503 `APPROVAL_STATS_UNAVAILABLE`。卡片事件 `tool_approval_request` 另帶選用的 `review_code`（審查員分類碼，只給前端）。`execute_command` 走舊終端通道而沒有人能核准時，訊息改成「這一輪沒有核准卡」（YOLO 串接另外說明），`reason` 照舊 `ui_unavailable`／`isolation_unavailable`。（ADR-0371）另多 `auto_allows_by_code`（`readonly_command`：Auto 下只看不改、沒問審查員就放行的終端指令；不算卡，無痕不記）。
- **`GET /v1/stats` 折入 `subagents`（ADR-0342）**：子代理身分 → 派出時寫在它統計資料夾的 `subagent.json`（`parent_agent_id`、`label`、`goal`、`started_at` 毫秒、`incognito`；無痕的 `label`、`goal` 是 null），範圍和 `token_usage` 相同，只看 `__subagent_` 開頭的資料夾；沒有這份或讀不懂的不列（畫面寫「舊紀錄」）。
- **`POST /v1/heartbeat/retrigger`**：人類擁有者一鍵重跑中斷會話（強制 `Auto`、只給 admin 或人類擁有者、會話須屬於該靈魂、`can_awaken` 能力守衛、`pulse` 夾 1..5），詳見 [HEARTBEAT_INTERFACE.md](HEARTBEAT_INTERFACE.md)。
- **系統降級可見化**：記憶系統未載入（degraded）由 `GET /v1/memory` 的 `system_degraded`/`degraded_reason` 暴露；前端 `SystemStatusContext` 解析後於側欄常駐 `DegradedBanner`（`role="alert"`）。
- **記憶提示（ADR-0253；結構提示 ADR-0256）**：`GET /v1/memory` 另回 `memory_notices`（list），每一項是 `{"code", "level", 選填欄位…}`，只放代碼；`level` 是 `info` 或 `warning`。代碼與等級的正本是 `routers/observability.py` 的 `MEMORY_NOTICE_*` 常數：舊記憶檔提示由 lifespan 的 `collect_memory_notices()` 算一次；記憶庫結構提示（5 個 `warning` 代碼）由 `memory_schema_notices()` 每次請求即時算，狀態讀自 `FactualStore.existing_shared()`。這是只給畫面看的提示，不是降級：不改 `system_degraded`、不進 prompt。既有三個欄位不變；端點沒有 `response_model`，openapi 不變，前端型別（`MemoryNotice`）自己宣告。前端：`MemoryNoticeBar` 放在右側欄降級橫幅下方（`info` 是 `role="status"`、`warning` 是 `role="alert"` 且和降級橫幅同色），有 `warning` 時左側身分列另加警告標記（`lib/memoryNotices.ts` 的 `hasMemoryWarning`）。
- **權限設定熱重載健康度（permission convergence P5）**：`GET /health` 與 `GET /system_health`（含 `/v1` 對等路徑）使用 `HealthResponse`／`SystemHealthResponse`，回傳 `permission_config_degraded` 與 `permission_config_degraded_reason`；另有 `registration_open`（現在能不能自己註冊，不用登入就看得到；ADR-0381）。熱重載解析失敗時服務保留 last-known-good、記錄 `AUDIT` warning，HTTP 仍為 200 但 `status="degraded"`、reason 固定為 `permissions_config_reload_failed`；下一次成功重載自動恢復 healthy。既有非空、非 `{}` 的壞設定在啟動期直接拒絕啟動；檔案不存在、空白或 `{}` 才是合法 bootstrap fallback。啟動時讀不到 `auth_policies.json` 與 `autonomy.json` 的情況見「隔離第二批（iso-c2）第二段」。

### 1.10c 可恢復串流 — ADR-0081／ADR-0231

明示 UI 契約以本節及前述 R2 規則為準，舊非 UI wire 另維持相容。
- **生成與連線解耦**：明示 `ui_persistence` 的 UI 對話（`/v1/chat/completions`、`/v1/messages`）設 `ctx["resumable_stream"]=True` → dispatcher 以 producer task（`spawn_logged`）抽乾 handler 串流寫入 `StreamBufferService`（per-session in-memory 緩衝，seq=chunk index），HTTP 回應改為緩衝訂閱者。**client 斷線只取消訂閱者，生成續跑**；完成時新 UI producer 先 conditional 保存 text，再發 generation／persistence 終態。既有 resumable_stream 旗標本身不足以啟用新契約；未明示 UI 的外部 request 保持原 wire。
- **`GET /v1/ui/sessions/{id}/stream?starting_after=N`**：SSE 重播＋跟流（游標續傳）；`_require_authenticated` ＋ `_can_access_session`（DA3 同款 IDOR 述詞，持久 session 不存在 fail-closed 拒絕，無痕以已驗 requester memory owner 判定且DB0）；無緩衝回 `STREAM_NOT_FOUND`(1212)。
- **`GET /v1/ui/sessions/{id}/stream/state`**：回同 stream 的 started／terminal及status，供已完成TTL接回；persistent須fresh DB owner／存在，無痕只驗memory owner。stop帶stream fence，受控delete只退休捕捉的舊entry。有「在場」時鐘的串流另帶 `lapse_in_seconds`（還有幾秒降級，浮點）與 `presence_touch`（時鐘記過幾次；ADR-0366）。
- **`GET /v1/ui/streams/active`**：呼叫者可存取的進行中串流清單（逐條 ownership 過濾），前端重整後據此接回。每條也帶 `lapse_in_seconds`、`presence_touch`。網頁串流建立時（緊接在開始那一格之後）與每次記一次操作時，緩衝多一格 `{"type":"presence_touched","lapse_in_seconds":…,"touch":n}`（ADR-0366；舊路徑不送）；緩衝快滿時不送，也不結束串流。
- **`GET /v1/ui/activity?since=<毫秒>`（ADR-0300）**：側欄的工作狀態，只看記憶體、不碰對話資料庫。`streams` 只回呼叫者自己開的串流（管理員也一樣；無痕、舊路徑沒有 `started` 的不回）；`background`（`session_id`、`kind`、`current`、`total`）與 `finished`（`since` 之後結束的心跳、後端補存的回覆〔ADR-0364〕，`session_id`、`finished_at`）依靈魂可見範圍過濾，和 `/v1/stats` 共用 `utils/activity_visibility.py`；`cursor` 是下一個 `since`，別人的心跳結束時回應逐字不變。沒帶 `since` 時回目前時間、`finished` 為空。不帶標題、內容與靈魂名。例外是 `subagents`（ADR-0342）：看得到派它的靈魂、在某段對話裡還在跑的子代理，每列 `call_id`（派工那一步的工具編號，群組是 `<編號>#<序號>`）、`session_id`、`label`（前 80 字）、`goal_preview`（目標前 80 字，無痕對話是 null）、`started_at`（毫秒）、`waiting`（在排隊、還沒開始，這時 `started_at` 是開始排的時間；ADR-0391）；無痕對話的子代理只回給送出那一輪的人（同 `streams` 的判斷，其他主人與管理員都不回）；不回派它的靈魂與讀結果的憑證，沒有對話的（IDE）不列。`commands`（ADR-0363；ADR-0365 起含 10 分鐘內結束的）是有還沒結束、或 10 分鐘內結束的背景指令的對話編號，依靈魂可見範圍過濾，無痕對話的不列；內容看下一條。
- **`GET /v1/ui/sessions/{id}/commands`、`POST …/commands/{execution_id}/stop`（ADR-0363 PR 2b）**：這段對話還沒結束、或 10 分鐘內結束的背景指令（`execution_id`、`command`、`status`＝`running`／`approval_pending`／`succeeded`／`failed`、`started_at` 毫秒、`last_line`、`exit_code`、`finished_at` 毫秒；ADR-0365），先開的在前，指令與輸出先遮金鑰再截到 200 字。結束的只列成功或失敗（沒跑成、被拒算失敗，`exit_code` 是 null），使用者停的與叫停的不列；`exit_code`、`finished_at` 只有結束的才有，還沒結束的是 null（跑完了、還在存檔而列成 `running` 的那一下也是 null）。要看得到這段對話，也只給看得到的靈魂的；查不到對話（無痕、還沒存過）回 403。停止一律回 204、沒有內容（不用本人驗證），已經結束（清單上列的也一樣）或不是這段對話的編號不動也不報錯；從這裡停的，靈魂之後會被告知是使用者停的。哪些對話有，看 `activity` 的 `commands`（只有編號）。
- **`GET /v1/ui/sessions/{session_id}/subagent-run?call_id=…`、`…/subagent-run/output?call_id=…`（ADR-0359）**：子代理做了什麼，只讀。`call_id` 是派工那一步的工具編號（群組是 `<編號>#<序號>`，1～256 字，不對回 422）。前一個回 `state`（`running`／`finished`／`none`）、`label`、`outcome`（`done`／`partial`／`failed`／`cancelled`）、`started_at`、`finished_at`（毫秒）、`steps`（和回覆節點的步驟同形狀）、`steps_dropped`、`notices`、`output_chars`；後一個回 `state`、`text`、`total_chars`、`cut`（太長，中間沒有保存）。金鑰遮過；結果切短過的，截斷說明兩邊緊接著、像半把金鑰的一串字也拿掉。看得到派它的靈魂才回；無痕的只給送出那一輪的人；看不到、過期（7 天；無痕 2 小時）、沒有對話的（IDE）都是 `state: "none"`，其他欄位空著。回應帶 `Cache-Control: no-store`。
- **`POST /v1/ui/sessions/{id}/stop` 擴充**：原 rhythm interrupt ＋ process kill 之外，加 `stream_buffer_service.cancel`（producer 連坐取消＋訂閱者喚醒）。
- **保留策略**：完成後緩衝保留 `STREAM_BUFFER_TTL_SECONDS=600`；`STREAM_BUFFER_MAX_CHUNKS=50000`、`STREAM_BUFFER_MAX_BYTES=64 MiB` 記憶體保險；`STREAM_ACTIVE_MAX_SECONDS=43200`：還在做的一輪最久 12 小時（工作已經結束而沒收尾的直接收）；`: heartbeat` 保活行不存。server 重啟＝進行中生成與緩衝俱滅（in-memory，誠實限制）。

- **系統結束一輪（ADR-0372）**：滿 12 小時、緩衝滿、花費到上限、開這一輪的人失去存取（停用、刪除、登出所有地方、改密碼、登入卡被重用、管理員降級）或靈魂換了主人時，先送 `touka_progress{kind:"generation_failure", error_type}`，`error_type` 是 `turn_time_limit`／`turn_buffer_full`／`turn_spend_cap`／`turn_signed_out`，做過的事存好才送終態（`generation: "error"`、`persistence.status: "saved"`）。存下的節點有 `generationFailed`、`interrupted`、`endedBy`（同一個代碼），可以按「繼續」；Touka 重開打斷的沒有 `endedBy`。這段收尾期間 `/stop` 不打斷存檔。對話在別處改過標題或模式，或這一輪的問題後面多了外部平台的訊息（回覆插在問題和那則之間，目前位置不動）時照樣存進去，終態仍是被拒（正常結束 `failed`，失敗 `skipped`／`generation_failed`），前端重讀存檔換上。
- **一輪的花費（ADR-0372）**：`touka_progress{kind:"turn_spend", cost, cap, estimated}`，只在網頁串流送：每個工具輪之前、正常結束、失敗或停下的原因之前；`cost` 是這一輪到目前的全部花費（主代理、子代理、審查員、整理），`cap` 沒開是 null，`estimated` 是有型號的單價用估的。
- **小提示 `output_truncated`（ADR-0372）**：純文字寫到輸出上限，沒有參數；網頁與心跳是接完還沒寫完、或不能接時才有。
- **小提示 `reviewer_stopped`（ADR-0374）**：照離開許可做事時審查員擋下太多次，這一輪先收尾；沒有參數，收尾前送一次。
- **小提示 `auto_continued`（ADR-0373）**：寫到輸出上限，自動接著寫；參數 `n`、`max`，一則回覆只留最新的一則。
- **小提示 `record_not_kept`（ADR-0382）**：這一輪的完整紀錄可能沒有存齊（沒寫成、少了一欄、收尾時還沒寫完，或對話在這一輪中途才建立、少了之前的）；沒有參數，在這一輪結束前送，一輪最多一則。
- **完整紀錄（ADR-0382）**：每一步工具、每一段想的、每個子代理交回的話，在縮短之前遮掉金鑰、壓縮，存進 `ui_sessions.db` 的 `turn_records`，掛在助理節點的編號底下（`node_id`；子代理的另外帶 `run_id`＝派它那一步的工具編號）。網頁送出時附的 `@檔案` 內容也存（`kind="file"`），掛在使用者那一則（`ui_persistence.user_parent_id`）底下；上傳的檔已經在節點的 `attachment`，不重複存。網頁、舊串流、心跳、社群私訊都有；無痕、沒有對話編號的請求、社群群聊沒有；對話在這一輪中途才建立的（舊串流），從建立之後開始存。心跳、社群與舊串流的助理節點編號改成在開始前就定好（`append_node` 的 `reply_id`）。刪對話、重置靈魂時一起刪。網頁存檔少掉的那幾則各加一列移除標記（`kind="removed"`，沒有內容，`removed_at_ms` 是刪掉的時間；放回來清掉，剪裁、換家與切分不標），滿 30 天在啟動時從資料庫刪掉：現在的對話或任何一個靈魂的舊對話庫裡還有的不刪，讀不到就等下次。資料下載（GDPR）寫明不含。**讀的入口只有一個**：靈魂用 `memory_tools(action="conversations")` 讀以前的一則時，由 `services/conversation_beside.py` 一起帶；給 `query` 時也用 `turn_records_db.newest_records` 由新到舊找裡面的字，一批一個查詢、看完就放開，最多 5 秒；重新回答時又附過一次的 `@檔案` 只找最後那一份（[ADR-0277](adr/0277-chat-conversation-search.md) 的 2026-12-28、12-29 修訂，照 ADR-0382 決定 16）；沒有端點，畫面上還沒有地方可以看。
- **等廠商（ADR-0373）**：`touka_progress{kind:"provider_wait"}`，只在真人的網頁串流送，每次等待兩則：`{state:"waiting", seconds, until_ms, attempt, max}` 與 `{state:"done"}`。接回串流時事件從頭重播，用 `/stream/state`、`/streams/active` 狀態裡的 `server_now_ms`（伺服器現在的時間，毫秒）換算還有幾秒。
- **廠商等不到、額度用完（ADR-0373）**：網頁與心跳的那一輪以 `error_type` 為 `turn_provider_busy`／`turn_provider_quota` 停下，節點與「繼續」和花費上限相同；`StopFailure` hook 仍收到 `rate_limit`／`overloaded`／`billing_error`。

### 1.10d 會話明確人類歸屬 (Session Owner Attribution) — ADR-0132 ⭐
- **`user_sessions.owner_user_id`**：human 建立 session 時由 `save_session` server-side 記錄（client 不可指定、`SessionModel` 無此欄位）；**僅 INSERT 寫入、UPDATE 永不改**（ADR-0107 projects 同構）。
- **授權聯集通道（additive）**：`_can_access_session` 三段——admin/Debugger 全域 → **owner 本人（human）放行** → 既有 agent-derived `is_owner`；NULL owner＝legacy 行為逐位不變。normal 角色自此可見/可管自己的裸模型對話，多用戶互相隔離。
- **指派防護收斂**：`save_session` 的「不得掛到別人 agent 名下」檢查僅對**真 agent**（`_is_registered_agent`，名冊不可用 fail-closed）執行；裸模型 id 為顯示標籤、一律放行。
- **出口消毒**：list/get 回應一律 `pop("owner_user_id")`（internal authz field）；openapi 合約零變。
- **identity 語意修正**：`upsert_session(identity=…)` 固定為「session 所屬 agent」——`_persist_assistant_turn` 的 human 呼叫者改傳 `identity=None`＋`owner_user_id`，根治 human UUID 污染 `agent_id` 的既有 bug。
- **legacy backfill**：`scripts/backfill_session_owner.py`（dry-run 預設、`--apply` 落盤、只填 NULL、冪等；僅 Owner 手動）。

### 1.11 Debug 工具執行安全 (P14 fix, DA20 修正) ⭐
- **端點**: `POST /debug/execute`
- Debugger 角色執行工具前，系統以 Gate-1 SSOT API `permission_service.get_allowed_tools(identity)` 取得不可變 `NameGrant`，再由 `is_tool_allowed(tool_name, grant)` 校驗；不獲授權回 403。空 grant＝不加端點專屬限制，`open_ended` 正確表達原本的 `"*"`。admin 免此端點專屬檢查；靈魂不能用這個端點（ADR-0377）。
- **DA20 修正**：原實作對回傳 `list[str]` 的 `get_capabilities_by_id(...)` 誤呼 `.get("allowed_tools")` → `AttributeError`／一執行即 500；改用上述既有 SSOT API（功能 bug 修復，非可利用）。

### 1.11a 權限表示法收斂（P2）⭐
- `PermissionService.resolve_grants(role_key)` 是工具、技能與 MCP 權限的唯一解析器；Gate 1 與 Gate 2 共用同一個 `Grant.allows()`，不得各自解讀 `"*"`。
- 角色繼承只累加 allow；`denied_tools`／`denied_mcp_tools` 僅作用於角色自身。跨角色禁令必須寫在 `PermissionsConfig.global_denied_tools`／`global_denied_mcp_tools`，且對 Owner 亦生效。
- `POST /permissions` 的 `PermissionsConfig` 新增上述兩個可選陣列，預設皆為 `[]`；既有 `RoleConfig` 陣列 wire 形狀不變。deny 陣列內的裸 `"*"` 表示 deny-all。

### 1.12 跨用戶 IDOR 防護：Debug 快照 / Souls 覆寫 (DA17) ⭐
- **端點**: `GET /debug/context-snapshot`、`POST /debug/context-snapshot/export`、`POST /souls/{soul_id}`（`update_soul`）
- **問題**：原僅檢 `role in {Owner,Debugger,admin}`，再以呼叫者提供的 `agent_id`/`soul_id` 建 `AgentIdentity(role='Owner')` 取/匯出/**覆寫**，完全跳過擁有權 → 非 admin 的 Owner（真人 assume 自己的 Owner agent 即可達）能讀/匯出/覆寫他人 soul/context。
- **修復**：三處加 `resource_manager.is_owner(target, caller)`（admin/Debugger 旁路、自身放行）；跨擁有者一律 403。
- **靈魂身分看別的靈魂（2026-12-24，ADR-0377）**：三處另外要過 `require_own_soul`：只能是自己，或擁有自己的每一位都擁有的靈魂；不行一律 403。`GET /debug/context-snapshot` 的 `include_last_payload`（上一次真正送出的內容）只有 admin 與 Debugger 能帶，其他人 403。
- **快照的代理人名稱（2026-11-06）**：兩個快照端點先確認名稱，再檢查擁有權。`agent_id` 不是單一安全段（`is_zone_segment`）→ 422；不是查自己、不是系統代理人，也不和代理人清單（`agent_service.get_all_agents`）的名稱逐字相同 → 403（和跨擁有者同一個答案）。只差大小寫、帶舊前綴的寫法不算認得。

### 1.12 連線管理並發安全 (P9 fix) ⭐
- **端點**: `POST /ui/connections`
- `save_connections()` 以 `_connections_lock = threading.Lock()` 序列化並發寫入，防止多線程競爭導致設定損毀。

### 2. 服務間通訊 (Heartbeat to Proxy)
- **Service JWT**: Heartbeat 調度器呼叫 `/v1/heartbeat/awaken` 時，必須在 `X-Heartbeat-Token` 標頭帶入「服務級 JWT」。
- **自主權檢驗**: 喚醒時 Proxy 會連動檢查擁有者的 Refresh Token 狀態，確保使用者活性。

### 3. 資源監獄與隔離 (Resource Prison) ⭐
所有檔案存取必須通過 `ResourceManager`（整合模式）或透過記憶系統工具（Proxy + ToukaMemory）。
- **路徑解析**: 嚴禁在 API 處理器中拼接絕對路徑。必須使用 `ResourceManager.get_vault_path(identity)` 或 `get_project_path(project_id)`。
- **Symlink 防護 (P16 fix)** ⭐：`ToukaProxy/src/utils/path_security.py` 提供 `validate_no_symlink_escape(path, allowed_root)`；透過 `Path.resolve()` 解析所有 symlink 後再執行 `is_relative_to()` 邊界檢查，防止 symlink-based vault 逃逸。
- **物理隔離**: 系統強制將 Agent 鎖定在 `AppDataDir` 下的子目錄中，實現物理級別的資料隱私。
- **記憶系統集成 (ToukaMemory Integration)** ⭐：
  - **整合模式**：Proxy 直接掛載 ToukaMemory 模組，透過 `memory_tool_registry` 分發工具。所有 I/O 操作透過 `ResourceManager` 執行。
  - **邏輯下沉**：工具實作邏輯已完全下沉至 ToukaMemory。Proxy 扮演「薄橋接器」，負責身份錨定與權限透傳，不重複實作業務邏輯。
  - **依賴反轉接縫（ADR-0116：整合模式單一部署）**：`get_resource_proxy()` 只回傳 Proxy 注入的真實 `ResourceManager`；取不到即 fail-loud。ToukaMemory 獨立 MCP 模式與 `_FallbackResourceProxy` 已退役，不得靜默降級至無身分隔離或路徑保護的 I/O。
  - **記憶來源（記憶系統第一批段 4，ADR-0256）**：記憶閘道（`tools/builtin/memory.py`）持有 `services/memory_source_resolver.MemorySourceResolver` 單例，不在 `main.py` 注入。存記憶時只用執行器注入的 `session_id`／`request_id` 與 `PipelineContext.source_message_id` 組來源；`source_message_id` 只有兩處寫：`routers/proxy._authorize_ui_persistence`（明示 UI 持久模式、revision 驗過後的 `user_parent_id`，無痕不寫）與 `routers/heartbeat._execute_single_pulse`（每次脈衝的觸發 user 節點）。`query` 帶 `include_sources` 時才把查回器交給記憶系統。外面帶進來的 `source_context`／`source_resolver`／`teller` 一律剝掉。細節見 [MEMORY_INTERFACE](MEMORY_INTERFACE.md)「記憶來源」。
  - **一步取代與查舊版本（記憶系統第二批段 L，ADR-0263）**：`manage_dups` 的 `operation="supersede"` 存的新記憶，閘道同樣組 `source_context`（和 `save` 同一條）。`memory_server.factual.SupersedeTargetError` 轉成 `resource_not_found`，照它的 `reason`（`not_found`、`replaced`、`put_away`，ADR-0401）給固定的訊息，不回顯 id；其他例外照舊是 `internal_error`。〔ADR-0286 乙-2：`memory_server.vector.SemanticSearchUnavailableError`（語意查詢沒做成；目前只有重複掃描會帶到閘道）轉成 `upstream_error`；forget 遇到資料庫錯誤（`FactWriteError`）走 `internal_error`，不再回「not found」〕細節見 [MEMORY_INTERFACE](MEMORY_INTERFACE.md)「記憶會演變與安全標記」。
  - **靈魂自己的筆記（ADR-0401）**：閘道的 `_trusted` 決定每個動作帶哪些可信參數。`save`、`query`、`update`、`forget`、`random`、`manage_dups` 都先問替哪一位主人（`teller`）；有新的字要存的（帶 `content`：`save`、`update` 的 `changed`／`added`、`supersede`）先過 `services/memory_teller.before_save`，其餘（找、忘、放回、隨機、掃描）只過 `who_asks`，就是下面的第 2、3 步。`forget` 的 `he_asked` 要 `human_principal_id` 有值才算數，沒有人在場時改成 False。照順序：
    1. 標題與本文接起來、每個標籤、每個情緒各看一次 `utils/secrets.looks_private`（`memory_teller.refuse_secret`）；中了回 `validation_error`（`reason=looks_like_secret`）。沒有帶本文的動作（`update` 的 `tidy`）也先看（ADR-0402）。
    2. `MemorySourceResolver.capture` 讀一次對話，回 `Captured`（來源、對話的主人、對話樹）；`source_context` 照舊只有讀得到才有。
    3. 是哪一位主人：在場的人（`human_principal_id`，或叫醒這一輪的人 `RUNS_FOR_KEY`）；沒有就看對話的主人；都沒有而靈魂只有一位主人就是那一位。在場的人和對話的主人不同回 `permission_denied`（`reason=someone_elses_conversation`）；沒有人在場又對不到啟用中的主人回 `permission_denied`（`reason=unknown_person`）。靈魂沒有任何主人（診斷、測試）照存。讀不到帳號資料走 `internal_error`。這兩種連找都不行：不說「沒有筆記」。靈魂還有別的主人時，另外算出沒記是誰說的裡面哪幾段是他的（`unlabelled`）：讀全部的列、用 `memory_server.services.notes.threads` 組成一條一條，再問自動想起的 `recall_talks.may_bring_up`，一條的每一段都要過；還原備份進行中時丟例外，走 `internal_error`。只有一位主人的不算這一步。
    4. `origin="he_said"` 用 `utils/his_words` 核對他最近 6 則親手打的字與這一輪補充的話（連結、`@檔案` 與英文常見的詞不算）；對不上改成 `unsure`，回覆多一句。沒有存下的對話時看 `said_just_now`。
  - 無痕時記憶工具的每個動作都回 `permission_denied`（`reason=incognito`）。這幾種沒存成都是結構化錯誤，不算存過。

---

## 🛠️ 啟動引導與自癒 (Initialization & Bootstrap)

### 啟動序列
當 `ToukaProxy` 啟動時，會觸發 `ensure_system_bootstrap()`：
1. **環境自癒**：真正在用的 `.env`（`resolve_env_file_path()`）不存在時，從 `.env.example` 複製到根目錄。
2. **配置自癒**：自動從 `config/*.json.example` 復原缺失的配置檔案。
3. **法律稽核**：確保環境變數與進程操作僅限於白名單檔案中 (TID251)。

---

## 🤖 模型與代理 API

### 1. 代理清單與發現
- **端點**: `GET /agents` 或 `GET /v1/models`
- **輸出**: 支援的模型清單（包含 L0, L1, L2）
- **登入卡決定看得到什麼**（ADR-0034 2026-12-26 修訂；`GET /models`、`/models/search`、`/models/{model_id}`，含 `/v1`）:
    - 沒帶 `Authorization`：200，只有官方供應商的一般模型（`ModelManager.is_official_model`；連線與中轉站帶來的在 `models.json` 記著 `unofficial`，不算）；問其他名字，回應和不存在的名字一樣，不糾正舊前綴。不發首裝卡。
    - 帶了但無效（過期、已登出、簽章不對、不是 Bearer、空的）：401 `AUTH_INVALID_TOKEN`，不會少回一點。
    - 有效的卡：完整清單（不看擁有權，也不看 `X-Agent-ID`）。
- **ID 歸一化 (ID Unification)** ⭐: 系統全面移除 `ToukaSoul` 前綴。API 回傳之 `id` 欄位強制為簡潔正式 ID（如 `Alice`）。針對帶有前綴的舊 ID 請求，路由層會自動糾偏映射。
- **動態發現與合併**: `ModelManager` 掃描物理目錄（`soul/`, `custom/`）後，自動合併 `models.json` 中的顯示名稱與持久化設定。
- **健康檢查與保護**: 
    - `check_models_health()` 自動驗證所有連線。
    - **靈魂硬保護 (Soul Guard)**: 物理靈魂目錄（L1）受豁免保護，清理機制（Pruning）嚴禁移除存在物理實體的靈魂代理人。

### 1a. 模型下架提醒（ADR-0310）
- **端點**: `GET /v1/models/lifecycle-alerts`（需要登入，非 admin 也是 200）
- **輸出**: `alerts`（每筆 `model`、`status`、`retires_at`、`souls`、`reviewer`、`summarizer`）與 `checking`（背景正在查廠商清單，等一下再問會有新結果）。
- **`status`**: `retiring`（30 天內，含第 30 天）、`overdue`（排定的日期已過）、`date_unknown`（已標停用、沒有日期）、`retired`（官方標示已下架）、`not_found`（`complete_once` 實際呼叫時廠商回找不到模型）。
- **範圍**: 只算靈魂（`brain_settings` 裡的人類、自訂模型不算），比照 `/stats`（`can_access_session`）；`reviewer`、`summarizer` 只回給人類 admin，其他人連那幾筆都沒有。自訂連線的模型不提醒。
- **觸發**: 呼叫這個端點會順便看要不要查 Anthropic、OpenAI 的清單（背景、不等結果；成功一天一次，失敗每家隔一小時；`OPENAI_BASE_URL` 不是官方網址就不查 OpenAI，和 Responses 用同一個判斷）。`MODEL_LIFECYCLE_CHECK_ENABLED=false` 就不對外查。

### 1b. 快取命中率與價目表（ADR-0311）
- **`GET /v1/stats` 多兩欄**: `cache_hit_rates`（靈魂 → 用途 → 近 7 天的比例；這段時間沒有輸入是 `null`；範圍和 `token_usage` 相同）、`pricing`（`verified_at`、`has_override`、`estimated_models`；讀不到時整欄是 `null`，其他欄位照舊）。
- **命中率**: 快取讀 ÷（未快取輸入＋快取讀＋快取寫）。`token_usage` 每個用途多一個 `daily`（UTC 日序號 → 四欄），保留 14 天。
- **用途**: `token_usage.json` 的鍵，可能是廠商標籤、旁路用途或自訂連線名稱。
- **`estimated_models`**: 在用但沒有具體價格的模型，範圍和模型下架提醒相同。
- **價格來源**: `pricing.resolve` 回 `override`、`builtin`、`family`（用該家已知最高價）或 `fallback`；稽核 CSV 的 `rate_source` 同值。
- **OpenAI 的快取寫入**: Responses 的 `input_tokens_details.cache_write_tokens`、Chat Completions 的 `prompt_tokens_details.cache_write_tokens` 算快取寫，從未快取輸入拆出來（GPT-5.6 起另有價錢）；沒帶就是 0。

### 2. 自定義模型 (Level 2) 管理
- **建立/更新**: `POST /v1/ui/custom_models/{model_id}` (必須使用 `/v1` 前綴)。帶 `create_only: true` 時只新建：已有同一個 ID 回 409 `MODEL_ALREADY_EXISTS`、不動它；不帶就照舊更新
- **身份識別**: 依據認證 Token 判定操作主權。路由層會自動將 URL 中的 `model_id` 字串轉化為經認證的 `AgentIdentity` 物件傳遞至 Service 層。
- **刪除與改名（ADR-0293）**: `DELETE /v1/ui/custom_models/{model_id}`、`POST /v1/ui/custom_models/{model_id}/rename` 與設定頁的 `DELETE /v1/models/{model_id}`（遇到自訂模型時）走同一條路：個人空間是連結回 409 `AGENT_DRIVE_LINKED`、什麼都不改；先停掉這個模型的全部指令再刪或改名（和靈魂同名的舊資料夾不停，但期間靈魂的新指令與心跳一樣被擋）。別的代理人正在重置、清除或刪除時回 409 `AGENT_RESET_IN_PROGRESS`。`DELETE /v1/models/{model_id}` 刪自訂模型時也查擁有權，不是擁有者回 403。新的 ID 不能當成一段資料夾名稱（例如 Windows 上結尾是點或空白）時 422。

---

## 🧩 技能與權限 API

### 1. 工具執行安全與三種模式 (HITL & Auth Modes) ⭐
所有具備執行能力的工具調用都會觸發二次攔截與 ABAC 策略判定：
1. **策略決策與參數透傳**：執行器構造 `PolicyContext`（包含 `AgentIdentity` 與這次執行的 `auth_level`：對話讀 session row，子代理沿用父代理，心跳用排程設定的模式；不採請求參數）。
2. **三種模式（ADR-0246）**：唯讀類工具三種模式都 `ALLOW`；黑名單恆 `DENY`（例外：在使用者電腦上跑的指令，輸入內容命中時改成 `HUMAN_ONLY`，ADR-0353）；底線 F1–F4、F7、F8 三種模式都是 `HUMAN_ONLY`。
    - **Manual**: 其餘工具與指令都要使用者確認（`CONFIRM`）；例外：有人在場的聊天那一輪、改這段對話自己任務清單的 `update_status`、`add_tasks`（沒帶考卷）、`edit_task`、`remove_task` 直接放行（`reason=manual_own_task_list`，ADR-0354）。
    - **Auto**: safe 類 `ALLOW`；終端與 dangerous 工具 `REVIEW`（交審查員；例外：執行器裡、可放寬的一輪，整條只看不改的指令 `ALLOW`，ADR-0371）；F5、F6 與動態 shell 寫法 `HUMAN_ONLY`（執行器裡、可放寬的一輪，看得懂的動態 shell 是 `REVIEW`，ADR-0375；照離開許可跑的那一條也是，但只看不改的指令那時仍是 `REVIEW`，ADR-0374）。輪到審查時這一輪已按停止或已結束：不問審查員、不跳卡，工具結果 `reason=stopped_by_user`（ADR-0354）。
      - 審查標準有兩種（ADR-0356；在使用者電腦上跑的指令另有一套，見 ADR-0353 PR 5）：平常是「使用者的話涵蓋這個動作才放行」；有人在場、在自己的對話裡從網頁開始的那一輪在專用空間的專案裡跑指令、`git_write` 或以主代理的模型派子代理時，改成預設放行、有風險才轉人，審查員看得到人的訊息最多 20 則（合計 8,000 字；取自開始這一輪時伺服器存下的對話，不看請求的 `messages`）與專案位置。條件見 `services/attended_review.py`，缺一個就照平常的；其中一條是這一輪那則要有請求者自己的送出紀錄，而且說那句話之後這段對話的專案與它的資料夾都沒換、沒有還原還沒收尾（ADR-0357）。
      - 授權清單（ADR-0357 PR-B2a）：新標準下請求者是專案主人時，審查員另外看得到這個專案的授權清單，動作同時落在一筆的原話與範圍裡就算明確要求過；審查員也能記下一筆（最後放行才記）或取消一筆。記下與取消不改判決，寫不進去也照判決走。這段對話記下過的授權有收回的，之後用平常標準審時系統提示最後多一段說明（`WITHDRAWN_NOTE`；子代理看派它的對話）。每次變動送 `turn_notice`（`review_grant_created`、`review_grant_revoked`，`params` 是 `project_id`、`grant_id`、`scope`、`quote` 前 300 字、`quote_cut`）。
      - 內建工具 `cite_owner_message(quote)`（ADR-0357 PR-B2b，唯讀類、不送審）：代理人抄使用者較早那則訊息的一段（8～200 字），伺服器在這一輪那則往上的線上找剛好一則本人親口說的、還能當依據的話，放進這一輪；那之後的話有一則看不到、沒有送出紀錄或被動過（拿掉、改字、對調、在別的分支、夾了別人的話），或他說過不在對話裡的話（編輯器擴充、直接呼叫端點、插話、回答提問、拒絕核准卡或看著工具的核准卡按停止，漏記的情況見 ADR）就不算；之後送審的動作審查員看得到完整原文（`<cited_owner_messages>`）。一輪最多 3 則、試 10 次。失敗的 `reason`：`unavailable`、`not_found`、`ambiguous`、`full`、`too_many_attempts`。只在 Auto、有人在場、對話掛著專案時列出，是 `execute_command` 的配套；子代理一律拒絕。
      - 人在那一輪又開口（插話、回答 `ask_user`、同一段對話送新訊息、拒絕或關掉核准卡）就回到平常的標準；審查期間才開口的，放行改成跳卡，`review_code=interjected`。審查期間專案或它的資料夾換了也一樣，`review_code=scope_changed`。
      - 已存檔的 user 節點帶 `origin: "touch"`（點成品框送出的）時，那一輪用平常的標準；其他值或沒有這個欄位都當打字送出。
    - **YOLO**: 黑名單與底線以外 `ALLOW`。終端再判一次時，串接指令升級成 `CONFIRM`（網頁聊天沒有那個通道，等於被擋）；例外：執行器裡、可放寬的一輪，整條只看不改的（ADR-0371），以及和一句一句分開下一樣的（ADR-0379）。
3. **模式授權 (Auth Mode Authority)**：只有 `admin` 或該靈魂的擁有者能把對話存成 Auto／YOLO，在對話存檔時判定，其他人存成 `Manual`。
4. **傳遞保證**：`ToolExecutor` 確保 `auth_level` 能完整滲透至底層工具（如 `bash`）以進行內核安全校驗。

### 2. 資源管理 (ResourceManager)
- **專案路徑**: `get_project_path(project_id, identity=None)` provide 安全的實體根目錄解析 (SSOT)。
- **主權路徑**: `get_vault_path(vault_type, identity)` 為 `vault_tools` 提供物理隔離的路徑解析。

### 3. 自主任務分派與特權代理 (AI Agent Dispatch & Cross-Identity Delegation) ⭐
為了支撐已存 Agent 與外部 AI 工具協同工作的「分派中心」提案，系統提供了跨身分看板存取的特權機制：
- **`DispatchAgent` 中介角色**：系統註冊了虛擬中介 `DispatchAgent`（Role: `Base`），用以作為內部/外部任務看板的數據中樞。
- **能力特權驗證 (`can_supervise_dispatch`)**：
  - 當 AgentIdentity 具有 `"can_supervise_dispatch"` 能力（於 `identity_map.json` 中靜態配置）時，呼叫 `mission_tools` (或調用 `MissionManager`) 存取目標 `target_agent_id="DispatchAgent"`，後端會將當前的身分上下文合法代理為 `DispatchAgent` 的 AgentIdentity。
  - 這允許 Supervisor 角色（如 `DebugAgent`、`Alice`）安全地繞過「物理路徑監獄」限制，初始化並讀寫 `DispatchAgent` 的看板（`<data>/missions/<雜湊>.json`，ADR-0325；以前在 `personal/DispatchAgent/missions/current_mission.json`）。
  - 未經該授權能力的身分嘗試讀寫 `DispatchAgent` 看板將直接被拒絕。
- **任務看板狀態轉換 FSM 規則**：子任務狀態更新強制遵循有限狀態機 (FSM) 轉換矩陣（如必須經過 `DOING` 才能到 `DONE`；`DONE` 狀態為終端狀態無法再次修改）。
- **FAILED 特權重置限制**：一旦子任務狀態進入 `FAILED`，只有具有 `can_supervise_dispatch` 特權標籤或角色為 `Owner`/`Debugger`/`admin` 的 Touka Agent 才可將其重置為 `TODO`，外部 AI coding agent 無法自行重置。
- **產出物欄位解耦**：產物屬性徹底解耦為單一產物 `artifact_ref: str | None` 與多產物列表 `artifact_refs: list[str]`，互不覆蓋踩踏，且均經過路徑穿越與絕對路徑安全驗證。
- **外部 AI 存取路徑（ToukaDispatch）**：外部 AI 工具須連 Port 8083 的 modern `/mcp`，以 `dispatch_handshake` 換取 transport-bound session token 後操作看板；舊 client 可明示連 `/sse` 相容窗。`ToukaMemory/server.py` 不再提供任務派發工具，原 standalone server 自動自癒授權機制已於 ADR-0046 C1 修復中永久移除。
- **Mission Token 隔離與自動召喚（ADR-0064 + ADR-0067 + ADR-0201）**：`dispatch_initialize_mission` 回傳一次性 `mission_token`（與 `mission_id`／generation 綁定，首次成功 handshake 即消耗），全域 `DISPATCH_TOKEN` 主金鑰永不離開 Touka 邊界。傳入選填參數 `auto_invoke=<executor>` 時，ToukaDispatch 依 `config/dispatch_hooks.json` 白名單以 `subprocess`（`shell=False`、env-only 傳 `mission_token`、whitelist 淨化子環境，`DISPATCH_URL` 指向完整 `/mcp`）fire-and-forget 召喚外部 AI（如 `claude -p`）。外部 session 不得呼叫 `dispatch_initialize_mission`；session 每次 tool call 另重驗 transport/method/generation。

### 4. 技能系統 (Skill System — Anthropic 標準) ⭐
Touka 的 Skill 系統已完全遷移至 [Anthropic Agent Skills 開放標準](https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills)（ADR-0066），對外完全相容、可雙向分發：
- **目錄式 SSOT**：每個 skill 為 `config/skills/<skill-id>/` 目錄，含標準 `SKILL.md`（YAML frontmatter：`name`+`description` 必填，`allowed-tools`/`version`/`argument-hint`/`model` 選填；Touka 擴充欄位 `display-name`/`category`/`author`/`is_system` 收於 `metadata:` 子欄位，通過標準 `quick_validate`）+ 選填 `.mcp.json`/`scripts/`/`references/`/`assets/`。
- **MCP 自動掛載**：`mcp_servers` 由同目錄 `.mcp.json` 的 top-level keys 推導（只取 keys，與 `${DISPATCH_URL}` 插值解耦）。同一份 `.mcp.json` 同時服務 Touka 內部自動掛載與外部 AI 安裝 plugin 時的客戶端 MCP 註冊，零客製橋接。
- **Progressive Disclosure（三層載入）**：① metadata（frontmatter）常駐 context；② body（SKILL.md 本文）於 skill 觸發時載入；③ resources（`scripts/`/`references/`/`assets/`）由 `<skill_files>` 告訴靈魂位置與清單，靈魂用 `execute_command` 按需讀取（ADR-0389；只看不改的讀法不用核准，ADR-0394；跑裡面的腳本要不要核准沒有改，照舊由底線與各模式的規則判斷）；伺服器自己讀單一檔用 `SkillService.get_skill_resource()`（含目錄逃逸防護）。
- **Pull 模式 auto-trigger**：`SkillLayer` 常駐注入 `system-skill-dispatcher`（動態列出非系統 skill 的 name+description）；Agent 自主呼叫 `activate_skill(skill_id)` 寫入 `session.active_skills`，當輪的工具結果就帶完整說明、附檔位置與清單（最多 3 萬 9 千字，截斷會寫明；同一輪只給一次；ADR-0389），下一輪起以 `header ∪ active_skills` 注入。系統技能照舊下一輪才生效；技能要用的 MCP 伺服器這一輪沒有列出工具時，回覆會寫明那些工具下一輪才列得出來。同一段對話的開啟排隊存檔，遇到版本不合會重讀、重查綁定再存，最多 5 次；其他失敗回 `SESSION_SAVE_FAILED`，不給說明。
- **技能名稱（2026-11-06）**：所有接技能名稱的操作（讀、寫、刪、打包、安裝、`activate_skill`）只經 `SkillService._skill_dir`：名稱要過 `is_skill_segment`，已有同名資料夾時要和目錄列表的實際名稱完全相同（擋只差大小寫的別名），目錄列不完整時拒絕。讀取回「不存在」（`GET` 與匯出 404、資源清單空、`activate_skill` 回找不到）；新增或更新、刪除、安裝回 `VALIDATION_ERROR`（422）；`SkillModel.id` 也驗證（OpenAPI 不變）。名稱不合規的資料夾不列出。
- **系統技能（2026-11-06）**：內建名稱（兩個調度員、`deep-research-coordinator`，不分大小寫，資料夾不在也算）、載入的清單或磁碟上的 `SKILL.md` 任一標成系統技能就算；`POST /v1/skills`、兩種安裝覆蓋它、`DELETE` 都回 `AUTH_PERMISSION_DENIED`（403）。安裝包自稱系統技能回 422；`POST /v1/creation/skill` 帶 `is_system: true` 只有管理員可以，其他人 403。調度員同步不經這些端點。
- **端點**：`GET /v1/skills/list`、`GET /v1/skills/{skill_id}`、`POST /v1/skills`（建立/更新）、`DELETE /v1/skills/{skill_id}`（`is_system` 受保護不可刪）、`GET /v1/skills/{skill_id}/export`（打包為 `.skill` ZIP 下載）、`POST /v1/skills/install`（管理員由 URL 安裝）。安裝只收 https，受 `ALLOWED_SKILL_DOMAINS` SSRF 白名單 + `follow_redirects=False` + zip-bomb 防護（entry/解壓/下載上限）+ `.bak` 原子覆寫保護。
- **技能目錄（ADR-0074，2026-12-29 修訂）**：`GET /v1/skills/catalog`（管理員、DebugAgent）回範本加上這台才有的條目，同 id 以範本為準；範本讀不懂時回 409（`CONFIG_UNREADABLE`，帶 `file`、`where`），暫時讀不到回 500，不退到這台的。`POST /v1/skills/catalog/install`（管理員）的失敗：授權不在名單是 `VALIDATION_ERROR` 帶 `reason=license`；連不上、對方回錯誤是 `NETWORK_CONNECTION_ERROR`，哪個網址、什麼狀態碼在 log；條目格式、sha256 不對，檔案路徑往上走、跑出技能資料夾或沒有檔名，`SKILL.md` 不見或沒有名稱，是 `VALIDATION_ERROR`，哪裡不對在 log。失敗時舊版照用。

---

## 🏭 創建引擎 API (Creation Engine — ADR-0069) ⭐

Touka 原生創建引擎將 **MCP 與 Skill 收斂為同一條創建流水線**：SPEC → VALIDATE → 🆕SMOKE（沙箱試跑）→ COMMIT（原子寫入＋上線）→ 🆕EVAL（後置、非阻斷評測）。對外開放（Phase D）後，管理員可經 HTTP、靈魂可經對話從零創建產物，全程走既有安全閘門。

- **端點（皆管理員限定，ADR-0377）**：
  - `POST /v1/creation/skill`：由 `SkillCreateRequest` 創建 skill（委派 `SkillService.update_skill`，`config/skills/` SSOT）。
  - `POST /v1/creation/mcp`：由 `McpCreateRequest` 註冊 MCP server（委派 `MCPHubService.register_server`，`server_config.json` SSOT）。
  - `POST /v1/creation/scaffold`：由 `ScaffoldCreateRequest`（高階 `name`+`description`+`tools[]`）**決定性生成** SDK v2 `MCPServer` stub（零 LLM、零付費，handoff `sdk_major=2`）至 `config/mcp_servers/<name>/server.py`，可選 `activate=true` 直接餵入 create 流水線。
- **角色把關（SSOT）**：`_require_creation_role`（`require_admin_authority`）。無 token → 401 `AUTH_INVALID_TOKEN`；角色不符 → 403 `AUTH_ADMIN_REQUIRED`。
- **錯誤語意（不報 500）**：VALIDATE / SMOKE 失敗回 **200 + `errors[]`**（`committed=false`，產物未上線）；只有「無身分（401）」「錯角色（403）」與「多餘欄位（`extra="forbid"` → 422）」由 dependency / pydantic 擋下。非預期例外才 `SYSTEM_ERROR`。
- **不覆寫不變量**：CREATE 嚴禁覆寫既有 id（id 衝突於 VALIDATE 擋下）——以引擎層硬約束保護既有 skill / MCP 條目與 `data/soul|custom|personal_drive|legacy|vault`。
- **共用薄門面（DRY/SSOT）**：HTTP 路由（`routers/creation.py`）與 agent 對話工具（`tools/builtin/creation.py`：`create_skill`/`create_mcp`/`scaffold_mcp`）**共用同一編排層** `services/creation/api.py`（不依賴 fastapi、無角色邏輯）。對話工具只給主人全是管理員的靈魂，`request_mcp_creation`、`request_skill_install` 與帶 `submit_for_deploy=true` 的 `evolution_implement_and_verify` 也是（`SYSTEM_TOOLS`、`writes_system_settings`，ADR-0377 決定 14）：不跳卡、不送審，直接回 `permission_denied`，`reason` 是 `admins_only`，靈魂沒有主人時是 `soul_without_owner`；讀不到主人回 `internal_error`、`reason=owners_unread`。
- **SMOKE / 注入防護**：MCP 經 `LaunchEnvironmentPolicy.clean` 使用白名單底（`LAUNCH_ENV_ALLOWLIST`，和正式安裝的 MCP 同一份，ADR-0254）＋spec 明示 env 真啟動握手（`initialize` + `tools/list ≥ 1`）+ 逾時 + 保證拆除；skill 做 SKILL.md round-trip 乾跑（不執行碼）。scaffold 生成以識別字校驗（`isidentifier()` + 非關鍵字）、自由文字 `repr()` 轉義、型別白名單、`ast.parse()` 兜底、名稱單段 slug（擋路徑穿越）。
- **EVAL / ModelJudge（預設關、零成本）**：commit 後生成每產物的唯讀評測基線 `config/evals/<kind>/<id>.eval.md`（衍生回歸物）。LLM-as-judge（`ModelJudge`）採**雙閘**：`TOUKA_EVAL_JUDGE_ENABLED` 環境旗標 ＋ 呼叫時 `eval_scoring=True`，兩者缺一即不計分、零付費；fail-safe 0.0 不阻斷 commit。
- **主權守衛**：**Creation Sovereignty Guard #29**（`scripts/guard_creation_sovereignty.py`）強制①每個創建端點都有 `_require_creation_role`、②creation 套件外不得繞引擎直呼 `update_skill`/`register_server`、③門面 `api.py` 不依賴 fastapi。
- **已知步驟**：變動創建端點的請求/回應模型後須重跑 `python scripts/update_openapi.py`（否則 Schema 同步守衛 #17 失敗）。

---

## 💓 心跳喚醒 API (Heartbeat Awakening) ⭐

### 1. 代理人喚醒 (Awaken)
- **端點**: `POST /v1/heartbeat/awaken`
- **預算判定 (Autonomy SSOT)**: 
    - **優先級鏈**: 請求指定 (`pulse_slots`) > 全域配置 (`autonomy.json`) > 系統保底 (5 Slots)。
    - **循環攔截**: 預算耗盡時由 `RhythmService` 強制終止 `ReAct` 循環，並注入 Nudge 提示。
    - **授權管理 (Capability SSOT)**: 喚醒權限不再使用白名單端點，統一由 `identity_map.json` 中的 `heartbeat_awakening` 能力標籤決定。
    - **配額限制**: `AutonomyService` 會監控每日總消耗，防止過度喚醒。
- **串流支持 (Streaming Parity)**: `AnthropicRequest` 現已完整支持 `stream` 參數，確保 ReAct 循環中的 Chunk 能夠實時推送並被測試套件觀測。

---

## 🏥 系統自癒與監控 (Resilience)

### 1. 配置自癒 (Self-Healing)
- **行為**: 啟動時自動檢查必需的 `.json` 與 `.env`。若缺失則從範本復原。這保證了系統在意外損毀時能自動恢復基礎運行。

---

## 🧪 除錯與診斷 (Debugging & Diagnostics) ⭐

### 1. 真實工具執行 (Real Action)
- **端點**: `POST /v1/debug/execute`
- **說明**: 允許 Debugger 實體執行指定工具。系統強制將身分鎖定為 `DebugAgent` 進行物理隔離執行與審計。

---

## 📜 介面合約主導開發 (Contract-Driven Development) ⭐
全系統遵循 **Contract as Code** 原則：
1. **後端驅動**：Pydantic 模型定義為 SSOT。
2. **合約驗證**：透過 `test_api_schema_sync.py` 確保模型與物理 `openapi.json` 強一致。
3. **合約工具**：提供 `scripts/update_openapi.py` 自動更新物理合約。
4. **前端守衛**：透過 `guard_frontend.ts` 強制校驗前端所有 API 呼叫是否符合 `openapi.json` 定義（包含 `/v1` 前綴與路徑格式）；前端手寫和 schema 同名的型別也由它擋（基準凍結，ADR-0298）。
5. **前端同步**：前端呼叫 `npm run sync-api` 消費合約產出型別。

---

## 📅 時間主權 (Time SSOT) ⭐
全系統時間獲取必須透過 `src.utils.time_utils`。
- **內部基準**: 所有的時間戳記均以 **UNIX Epoch** 存儲與運算。
- **呈現轉換**: 僅在輸出時轉換為 **Asia/Taipei**。
- **強制執行**: 由 `lint_ssot.py` 靜態掃描攔截所有原生 `datetime.now()` 或 `time.time()` 調用。

---

## 🏗️ 配置與環境主權 (Env SSOT) ⭐
全系統配置遵循 Pydantic `BaseSettings` 規範。
- **中心化管理**: 所有配置必須映射至 `src.config`。嚴禁直接調用 `os.environ`。
- **強制執行**: 由 `lint_ssot.py` 靜態攔截業務邏輯中的環境變數訪問。
- **前端守衛**: 透過 `guard_env.ts` 攔截 `process.env` 與 `import.meta.env`，確保前端配置同樣遵循 SSOT 原則。
- **自癒能力**: 支援 `.env` 自動發現與缺失配置自動復原。
- **環境感知互斥載入 (ADR-0052)** ⭐：系統支援整合與解耦分開運行。當以大一統整合模式執行時，系統強制載入並統一讀取根目錄 `.env`；當分開獨立運行某個子專案時，強制載入並讀取子專案目錄下的 `.env`，不得混載或相互覆蓋。
- **`.env` 寫入路徑 SSOT 與 `TOUKA_ENV_FILE` 覆寫（2026-07-02，ADR-0118，延伸 ADR-0052／禁令 38）** ⭐：`routers/config.py` 的 `POST /v1/config/env` 讀寫 `.env` 一律經 `src.config.resolve_env_file_path()`（SSOT），移除裸相對 `".env"`。`resolve_env_file_path()` 新增最高優先權環境覆寫 `TOUKA_ENV_FILE`（高於整合／獨立模式自動偵測）；`docker-compose.yml` 設 `TOUKA_ENV_FILE=/app/host_root/.env`（**ADR-0151**：`./:/app/host_root` 恆掛 compose 目錄＝compose `env_file` 讀取的同一 .env，與 `WORKSPACE_ROOT` **解耦**；舊制 `/app/workspace/.env` 綁 `WORKSPACE_ROOT`，指向 repo 以外即寫幽靈 .env）→ 精靈與自動生成的金鑰**跨容器重建持久化**；只重開、沒重建時由 `config._use_env_file()` 讀回（空值、金鑰與嵌入模型，ADR-0151 修訂），容器建立時已經有的其他設定要重建容器才換。`POST /admin/setup/apply` 一次換掉整份檔，寫不進去回 500 `SYSTEM_ERROR`、檔案不變。寫入後 `apply_runtime_env()` 同步 `os.environ` ＋ settings ＋ 模組層 `src.config` 常數（免重啟即時生效）。
- **設定介面換嵌入模型要先過確認規則（2026-11-15，ADR-0315）**：`POST /v1/config/env` 與 `POST /v1/admin/setup/apply` 只在這次寫入真的改了設定檔裡的嵌入模型時（用 dotenv 解析寫入前後的內容：`export`、空白、值裡夾換行都算；鍵名寫法不同的每一行各算一個模型，任何一個變了都算改到，寫完後不同寫法各寫各的模型時一律拒絕；沒有這行或值是空的當內建預設），在記憶工作者上用和精靈同一條規則評估；要確認時回 **409 `EMBEDDING_MODEL_SWITCH_NEEDS_CONFIRMATION`（1311）**，整筆不寫、`.env` 完全不變，請改用精靈（會先問）或手動改設定檔後重新啟動。評估在拿 `ENV_FILE_LOCK` 之前做；鎖內重讀設定檔，出現沒評估過的換法也拒絕。只存金鑰等不動模型的寫入不看記憶、照舊寫入。
- **寫 `.env` 共用一把鎖（2026-10-28，ADR-0288）**：`POST /v1/config/env`、首裝精靈、密鑰持久化與切換嵌入模型（在記憶工作者上）寫 `.env` 時，讀改寫整段持 `src.config.ENV_FILE_LOCK`，同時寫不會互相蓋掉；只管 Proxy 這個行程。回應不變。
- **`POST /v1/config/env` 寫入失敗錯誤消毒（2026-07-02，E#21 security）** ⭐：`update_env` 的 500 回應不再夾帶原始例外字串（移除 `error_output=str(e)`）；統一回乾淨的 `SYSTEM_ERROR`，詳情僅寫入 `logger.exception`。雖為 admin-only 端點，仍避免洩漏檔案系統路徑。2026-12-25 起所有端點都不再有 `error_output`，丟出的錯誤（`ToukaException`、`raise_error`、`HTTPException`）不帶例外原文，原文只進伺服器紀錄（`tests/unit/test_error_detail_no_exception_text_security.py` 掃整個 `src`）。放在正常回應裡的失敗說明不在此列：計分板每一題的說明、嵌入模型的下載狀態、建立 MCP 或技能時的檢查結果仍可能有原文。
- **換廠商網址要同時給新金鑰（2026-12-25，ADR-0151 修訂）** ⭐：`POST /v1/config/env`：
  - 只收 12 個鍵：`ANTHROPIC_API_KEY`、`GEMINI_API_KEY`、`GROK_API_KEY`、`XAI_API_KEY`、`OPENAI_API_KEY`、`DEEPSEEK_API_KEY`、`LITELLM_API_KEY`、`OPENAI_BASE_URL`、`DEEPSEEK_BASE_URL`、`LITELLM_BASE_URL`、`TAVILY_API_KEY`、`EMBEDDING_MODEL`。別的鍵回 422，什麼都不寫；其他設定直接改設定檔。
  - 換了 OpenAI、LiteLLM 或 DeepSeek 的網址，又沒有同時給那一家的新金鑰：整筆拒絕，409 `SECRET_REENTRY_REQUIRED`（1314），`detail.names` 用逗號列出所有要重填的金鑰，`.env` 不變。只差大小寫、結尾斜線、預設埠不算換。原本就沒有金鑰的那一家可以直接換。填的網址重開後不會生效時（見下一點）也回同一個錯誤，不看有沒有金鑰。
  - 給了新金鑰仍會被拒的兩種情況：同一把金鑰或同一個網址在 `.env` 裡寫了兩行（後面那行才算數，或大小寫不同），要打開檔案刪掉舊的那行；沒設 `TOUKA_ENV_FILE`，而啟動時系統環境變數裡就有這個金鑰或網址的名稱（空的也算），或先讀到的另一個 `.env`（例如專案根目錄那一個）裡有它的值，要直接改那一處。
  - `key_probe` 的值：`valid`、`invalid:<代碼>`、`cleared`，新增 `pending_restart`（已存檔；設定檔裡這一家的網址和執行中的不同，新金鑰等重建容器才用，沒有拿去試；LiteLLM 也會有）與 `unverified`（OpenAI 設了中轉站，查不到模型清單，沒辦法確認金鑰）。清空金鑰一律立刻生效。

## 📦 部署主權 (Deployment Sovereignty) ⭐
全系統 Docker 鏡像遵循「等價性守衛」原則。

---

## 🔐 安全匯入禁令 (Import Security Mandates) ⭐

### 1. 密碼安全禁令 (BCRYPT_IMPORT_SSOT)
- **規則**：嚴禁在 `auth_service.py` 以外的任何檔案直接 `import bcrypt` 或 `from passlib import`。
- **風險**：bcrypt 原生 72-byte 截斷限制若被繞過，長密碼將靜默通過驗證。
- **執法**：`lint_ssot.py` 的 `BcryptImportRule`（ADR-0028）。
- **合規**：所有密碼雜湊透過 `AuthService.hash_password()` 執行 `SHA256 → Bcrypt` 預雜湊鏈。

### 2. 資料庫存取禁令 (SQLITE3_IMPORT_BAN)
- **規則**：嚴禁在授權白名單以外直接 `import sqlite3`。
- **風險**：繞過 `async_db.py` 的非同步佇列與物理鎖定，導致並發競態。
- **執法**：`lint_ssot.py` 的 `Sqlite3ImportRule`（ADR-0030）。
- **授權白名單**：`async_db.py`（ToukaProxy SSOT）、`factual.py`、`legacy_store.py`（ToukaMemory SSOT）。

### 3. NOQA 豁免同步驗證 (NOQA_REGISTRY_SYNC)
- **規則**：所有架構型 `# noqa` 豁免必須登記於 `NOQA_REGISTRY.md` 統計表，數量必須與代碼庫實際計數一致。
- **執法**：`scripts/guard_noqa_registry.py` 自動掃描並比對，整合於 `guard_all.py` 第 19 關 (Guard #19)（ADR-0029）。

### 4. 前端 Console 禁令 (CONSOLE_BAN)
- **規則**：前端生產代碼嚴禁直接呼叫 `console.log/warn/error()`，必須透過 `logSSOTError()` 封裝層。
- **執法**：`guard_console.ts`（CONSOLE_BAN），整合於 `guard_all.py` 第 15 關 (Guard #15)（ADR-0031）。
- **唯一授權**：`src/lib/error_handler.ts`（靠行內 `// noqa: CONSOLE_BAN`）。

### 5. 模組邊界守衛 (Module Boundary Guard)
- **規則**：ToukaMemory 嚴禁直接 import ToukaProxy 內部模組（`src.services`、`src.utils` 等）。
- **執法**：`scripts/guard_module_boundaries.py`（`import-linter`），整合於 `guard_all.py` 第 21 關 (Guard #21)（ADR-0032）。
- **設定**：`.importlinter`（專案根目錄），`ignore_imports` 白名單涵蓋合法的 try-import 整合點。

---

## 📜 Legacy 統計端點與身分主權修復 (Legacy Stats — Identity SSOT) ⭐

- **端點**: `GET /v1/stats/legacy/{agent_id}` / `POST /v1/stats/legacy/{agent_id}/sync`
- **修復（2026-05-20）**：兩個端點原本忽略 URL `{agent_id}` 路徑參數，僅使用 JWT identity。修復後：
  1. URL `agent_id` 明確捕捉為 `str` 路徑參數
  2. 呼叫 `resource_manager.is_owner(AgentIdentity.from_str(agent_id), identity)` 進行授權驗證；靈魂身分另外要過 `require_own_soul`（擁有它的每一位都擁有目標，ADR-0377）
  3. 所有服務呼叫使用 URL `agent_id`（而非 JWT 身分）
- **失敗照實回報（ADR-0253）**：兩個端點以前出錯也回 200（`{"status": "error", …}`），現在：
  - `GET` 讀統計失敗回 500 `SYSTEM_ERROR`；舊對話庫還不存在時回 0，不建目錄或資料庫。
  - `POST …/sync` 發生例外回 500 `SYNC_FAILED`；有任一檔寫入失敗也回 500 `SYNC_FAILED`，附 `synced`、`errors`。全部成功才回 `{"status": "success", "result": …}`，`result` 含 `synced`／`skipped`／`errors`／`total_in_db`。
  - 不新增錯誤碼；兩個端點沒有 `response_model`，openapi 的回應 schema 不變。
  - 前端 `useLegacySync` 只在 HTTP 成功且 `status == "success"` 時顯示「同步成功」，失敗顯示錯誤並重抓統計；統計失敗也顯示錯誤。
  - 已知限制：檔案都已寫入、但最後讀統計失敗時，整次仍回 `SYNC_FAILED`。
- **同步不搬檔（ADR-0264）**：`legacy/` 受保護，以前搬到 `backup/` 一律被擋（每次都回 `SYNC_FAILED`）。現在檔案留在原地，以（檔名, 內容 SHA-256）記為已處理，重跑跳過；`GET` 的 `archived_files` 改成已處理紀錄數、`pending_files` 是還沒處理的 JSON 數。
- **刪對話時靈魂那裡的第二份（ADR-0390）**：
  - `GET /v1/ui/sessions/{session_id}/soul-copy`：刪之前先問，只讀。回 `SoulCopyView`：`kind`（`none` 沒有、`home` 當過家而且帶著摘要、`split` 舊對話庫有一部分、`unknown` 查不出來、`left_behind` 對話已經在別處刪掉但他的靈魂那份還在）、`messages`（舊對話庫裡大約幾則，另存的版本不重複算）、`may_delete`（他能不能一起刪：對話和靈魂都是他的）、`merged`（摘要有一部分和別段的併在一起、拿不掉）、`others_wrote`（有別人說的話）、`import_file`（當初匯入的檔還在）。讀不到一律是 200 的 `unknown`，不回 `none`。對話不在、他的靈魂也沒有留著，回 `none`。沒權限、現任的家，錯誤和刪除一樣。
  - `DELETE /v1/ui/sessions/{session_id}?with_soul_copy=true`：先刪靈魂那份，再刪對話，從它來的前情（含來源全部是它的合併段）在同一個交易失效並清空。沒帶就和以前一樣只刪對話。`if-match` 照舊。正在剪裁、切分或換家回 409 `SESSION_TURN_RUNNING`；對話或靈魂不是他的回 403 `AUTH_PERMISSION_DENIED`；舊對話庫讀不到或刪不掉回保存失敗；這幾種對話都還在，可以再刪一次。對話已經不在而靈魂那份還在（或查不出來）回 404 `SESSION_NOT_FOUND`，都不剩才回成功。`if-match` 一開始就對不上也回保存失敗，兩邊都還沒動；靈魂那份刪完之後才對不上、或最後一步沒存成，也是保存失敗，對話還在。最後一步沒存成時內容沒變、版本會變，所以畫面比內容；帶哪個版本由畫面決定（CHAT_INTERFACE）。有沒有帶都一樣：刪成功之後，這段對話不再列在 `interrupted_runs`。
  - 綁一般模型時切分走的那份（只看它現在用的那個模型），刪對話成功後一起刪，不用帶參數；刪不掉只記 log。
- **切分 `POST /v1/ui/sessions/{id}/split`（ADR-0264，2026-12-26 修訂）**：較早的搬進舊對話庫，留下最近幾輪；取代 `POST /v1/ui/sessions/legacy/export`（已移除，舊分頁按切分會說失敗，對話不動）。只限登入的人，代理身分與管理員代打 403。
  - 請求 `{"pending_bytes": n}`：網頁上還沒存進來的有多大，沒有就是 0；多帶欄位回 422。不收版本，也不收靈魂。
  - 回應 `{"status", "moved_rounds", "kept_rounds", "to_soul"}`。`split`：切好了；`not_needed`：不需要切；`too_large`：最近一輪自己就放不下。後兩種什麼都沒搬。`to_soul`＝搬進的是靈魂的舊對話庫（一般模型不會自己查，畫面說法不同）。`moved_rounds` 可以是 0：只搬走沒走的版本。切的是家時，搬走的用下面的 `earlier-messages` 還讀得到（ADR-0302）。
  - 錯誤：403 `AUTH_PERMISSION_DENIED`（別人的對話）／`SESSION_SCOPE_MISMATCH`（家的主人和綁的對象對不起來）、404 `SESSION_NOT_FOUND`、409 `SESSION_OLD_HOME_READ_ONLY`／`SESSION_SPLIT_UNAVAILABLE`（沒綁對象、那個對象不是自己能用的、名字不能當資料夾）／`AGENT_RESET_IN_PROGRESS`／`SESSION_TURN_RUNNING`（有回覆、心跳或剪裁在跑，或收尾保存還在等）、500 `SYSTEM_ERROR`（歸檔沒成）、500 `SESSION_SAVE_FAILED`（版本剛變，或結果不明）。除了結果不明，都保證對話沒動。
- **歸檔照實（ADR-0286，2026-10-27）**：滑動視窗剪裁與切分的判斷，改成確認在庫的筆數：之前就存著同樣內容的訊息也算；同 id 但內容不同的另存成這則訊息的版本、也算在內，不再靜默丟掉新內容。`GET /v1/stats/legacy/{agent_id}` 遇到不是 UTF-8 的 JSON 檔算待處理，不再回 500。節點內容不是字串時改成存文字，不再讓歸檔失敗。錯誤碼不變；回應只有 `POST …/sync` 的 `result` 多一個 `conflicts`（另存成版本的筆數）。

---

## 🪟 滑動視窗對話紀錄 (Sliding Window History) ⭐

- **說明**：心跳全部 pulse 完成後，自動維護家對話長度在設定範圍內（ADR-0035）。
- **觸發**：PostHeartbeat hook（`_process_heartbeat_loop` 的 `finally` 區塊）；結束為 error 時不剪裁，歸檔／摘要前另驗精確靈魂歸屬（ADR-0276）
- **適用**：僅限家對話（`session_mode="home"`）；子對話完全排除
- **設定端點**：
  - `GET /v1/system/sliding_window`：讀取設定（已認證）
  - `POST /v1/system/sliding_window`：更新設定（admin only）
- **SSOT**：data 底下的 `config/sliding_window.json`（預設 `enabled: false`）；讀、存、備份、設定匯出都用這一份（ADR-0112 補記 2026-12-31），`ToukaProxy/config/` 裡同名的執行時沒有人用（只有啟動時檢查格式）
- **ACID 保證**：先把剪下的整則歸檔進舊對話庫（`archive_payload`，一個交易；圖片、步驟、思考都留，log 只記則數與位元組數）→ 確認成功 → 再更新 Session；任一失敗、或一則都沒歸檔到，安全跳過，下次重試（ADR-0264；以前先寫 legacy JSON，被保護擋下，正式環境從沒剪成）
- **聊天側先等畫面的收尾保存（ADR-0302）**：網頁版文字版存好後、送出終態前登記一個等待者；`POST /v1/ui/sessions/{id}` 存好時叫醒它（上限 10 秒，逾時照剪）。ADR-0393 起綁著靈魂的對話都等（剪裁照舊只剪家）；由畫面自己存的那一輪（失敗、沒有文字、被 UserPromptSubmit hook 擋下），有心跳在等時也登記一次。心跳在跑、有回覆在跑或在等、存檔最後一則已不是這一輪時不剪（讀到後、寫摘要前、存回前各查一次）。同一段對話只留一個在等，新的取代舊的。另外多一格「等下一句」（`closing_saves.expect_next`，ADR-0393 決定 23）：網頁的一輪正常結束而有沒送達的插話時，`StreamBufferService._complete` 登記；心跳的脈衝存不進去、而存檔最後一則是人剛存好還沒有回覆的那一則（只有附件的、按重新產生的都算）時，`routers/heartbeat.py` 的 `save_pulse` 也登記；同一段對話有新的聊天請求進來就放行（`next_came`；無痕的不算、畫面存檔不算），最多 10 秒。和剪裁那一格分開，不影響剪裁；`is_waiting` 兩格都看，所以切分、換家、心跳在這期間都當這段對話在忙。
- **剪掉的往上滑還看得到（ADR-0302，2026-12-26 修訂）** `GET /v1/ui/sessions/{session_id}/earlier-messages?before=<訊息編號>&limit=30`：從舊對話庫挑出剪裁與切分搬走的那條主線（沒走的分支在 `~branches`，不列），回 `{"messages": [{"node": {…}, "whole": true}], "more": false}`，由舊到新，帶 `Cache-Control: no-store`。只給畫面看，不寫回對話、不送給模型。
  - `before` 是畫面最上面那則的編號，從它的前一則開始拿；省略、還在對話裡、或認不得的，從剪掉的最新一則開始（可能和畫面上的重複，畫面照編號略過）。`limit` 1～30，超出回 422 `VALIDATION_ERROR`。一頁合計約 2 MB 就停、至少一則，所以可能不到 `limit` 則；還有沒有只看 `more`，下一頁的 `before` 帶這一頁第一則的編號。
  - `node` 是對話節點的樣子（`id`、`role`、`content`、`timestamp`，和當時存下的 `steps`、`thinking`、`attachment`、`interjections` 等欄位），**沒有 `parentId`、`childrenIds`**：照清單的先後接；也沒有存檔自己用的記號（`archived_whole`、`archived_cut`、`version_of`）。換家存的內容已經併過插話與「沒做完」記號，這裡拿掉，畫面照欄位顯示一次。`whole` 是 false 的是以前存的，可能只留下文字。
  - 權限和打開這段對話同一條（`can_access_session`），而且要是真人（`require_human_requester`；靈魂、Debugger 403）；本人驗證等級是「看」。不存在（含不存檔的無痕對話）404 `SESSION_NOT_FOUND`。讀不到對話、前情或舊對話庫（忙、壞了）500 `SESSION_SAVE_FAILED`，還原還沒收尾 409 `SYSTEM_RESTORE_IN_PROGRESS`：都可以再試，不會回空的一頁；空的一頁（`more: false`）只代表沒有了，沒綁靈魂、沒剪過的對話也是。
  - 心跳與社群頻道、排程指定的對話，刪掉或重置後會用同一個編號重建：只列重建之後搬走的（ADR-0385 決定 10）。重建那一刻讀不到舊對話庫的，靈魂下一次自己醒來用到那段對話（或那個社群頻道又有訊息）之前搬走的都不列，人在網頁上用不會補。之後換給別的靈魂的，照那個靈魂的舊對話庫全部列。更新之前就重建過的照舊。網頁只有家和以前的家會呼叫這個端點。
- **靈魂拿出來看的是哪一張（ADR-0277，2026-12-29 照片修訂）** `GET /v1/ui/sessions/{session_id}/photos/{message_ref}`：這段對話的靈魂用 `memory_tools` 的 `photo=true` 看過的照片，直接回圖片本身（`image/png`、`image/jpeg`、`image/webp`），帶 `Cache-Control: no-store` 與 `X-Content-Type-Options: nosniff`。只給畫面看：靈魂那邊走收圖盒，不經這個端點。
  - `message_ref` 是靈魂查到的那個編號（照片所在的那一則，可以在別段對話或它的舊對話庫裡）。
  - 權限：真人（`require_human_requester`），打得開 `session_id` 這段對話，也打得開照片所在的那一段；本人驗證等級是「看」。這段打不開 403。照片拿不到的（沒有這一則、不是照片、那段對話已經不在、那段他打不開、靈魂不在了、資料庫一時讀不到）一律 404 `SESSION_NOT_FOUND`，不說原因；還原還沒收尾 409 `SYSTEM_RESTORE_IN_PROGRESS`。
  - 照片不寫進步驟紀錄：畫面照步驟的參數（`photo`、`message_ref`）認出來，點開才拿，每次重新拿。
  - 每一批的交界照前情記的「剪到哪一則」接（ADR-0305；只認對話編號，不看靈魂、範圍版本與有沒有被合併）。已知的例外都要沒走的那條也存在這段對話底下（例如換過家，整棵樹一起存）：使用者又切回較早的那條，而那一批沒有這一筆（ADR-0305 之前剪的、以前由網頁切的）或只存了文字（2026-12-26 之前剪的）時，走過的那條可能少掉幾則、換成另一條的，只存了文字的先後也可能不對；重新產生後又切回原來的回覆、改寫過整段第一則、或沒走的那條剛好從剪到的那一則分出去時，可能多列沒走的幾則，不會少。
- **身分**：剪裁、歸檔、摘要記帳都用家對話所屬的靈魂。心跳本來就是靈魂；聊天側（dispatcher 存檔後）從 session 的 `home_for_agent` 解析，解析不到不剪並記 warning，不用 UI 請求者（ADR-0264）
- **摘要**：第一行是時間範圍；送摘要員的每行帶台北時間（ADR-0264）。剪掉的對話太長時分段摘要，每次請求不超過 8 萬 token，任一段失敗就不寫摘要
- **前情（ADR-0305）**：剪掉的部分寫成靈魂前情（`soul_prelude_segments`）的一段，和剪過的樹同一交易；`summary_budget_pct > 0` 時是摘要，否則是一行來源註記。`context_summary` 不再改（畫面不顯示這欄，存檔時原樣送回）。摘要長度不超過 `prelude_max_tokens` 的一半；送摘要員的每則壓成一行。靈魂正在重置或刪除時不剪。前情超過 `prelude_max_tokens` 且 `prelude_summary_enabled` 開著時，剪完之後在背景、對話鎖外合併最舊的幾段（輸出上限跟著前情上限走；失敗冷卻 6 小時）
- **設定欄位（ADR-0305）**：`summary_model`（預設 `claude-haiku-5-5`）、`prelude_summary_enabled`（預設 true）、`prelude_max_tokens`（500～20,000，預設 4,000）
- **設定欄位（ADR-0402）**：`notes_in_view_enabled`（沒選過是 `null`，照預設關）、`notes_in_view_chars`（2,000～10,000，沒選過照 4,500）。`GET` 回現在真正在用的值；`POST` 沒帶或帶 `null` 時留著原本選的，和 `recall_enabled` 同一套（`sliding_window_config.choices`）；設定檔壞掉時當成關，這時存檔也記成關
- **主線（ADR-0305）**：`mainline_service.inject_mainline` 是唯一組法，SoulLayer、群聊、心跳都呼叫：前情一律帶（無痕不帶），以 `<soul_prelude>` 區塊、歷史資料界線包好；家原文只在 IDE／SNS 家模式、子對話（帶對話編號、不是家，內容前標時間）、群聊帶；每輪只讀一次家；讀家碰到儲存錯誤時這一輪照舊失敗、不讀第二次（心跳照帶前情、不帶家原文）。上下文預覽（`PipelineContext.preview`）不搬舊摘要、不寫資料。對話自己的舊摘要（`<conversation_summary>`，家與子對話一樣）由 `inject_mainline(own_summary=True)` 插，只有這一輪前情原文照登同一段時不插（`summaries_shown_for`）；截短過、被折掉、被合併時照插。換家後、交接完成前（ADR-0306），還沒交接完的舊家原文依紀錄順序排在家原文前面，各自包 `source="old_home_pending_handover"` 的歷史資料界線、每則標時間，總量有上限（`soul_service.OLD_HOME_TOKEN_BUDGET`：新的舊家優先、每段只帶尾端，每段從使用者那則開始，省略時第一則前面寫一行「前面還有幾則」，帶不進去的幾段合成一行說明併進第一段（全部帶不進去時單獨一則）；某段那一列讀不出來時記 warning 跳過）；帶家原文的地方都帶，網頁版家本身與心跳在家時也帶，心跳在子對話與無痕不帶
- **眼前的筆記（ADR-0402）**：`inject_mainline(notes_ctx=…, notes_owner=…)` 有給才放，做法在 `services/notes_in_view.put_in_view`。SoulLayer、群聊、心跳都給；上下文預覽與快照不給，所以快照的用量沒有算這一段。關著、無痕、子代理什麼都不加也不讀記憶庫；群聊、有 `sns_source`、社群頻道自己的那段對話（`is_sns_channel`，不管誰在裡面說話）、一般對話沒有登入的人只放那一句，不問是誰；其他經 `memory_teller.teller_in_view`（和記憶工具同一道門）。
  - 每一輪都讀、都組，再比留著的那一份：快取還熱（`react_core` 每次叫完模型經 `model_was_called` 往後推，Anthropic 5 分鐘、別家 30 分鐘）、前情是同幾段、印著的每一段都還算數（或是這段對話自己改掉的）、沒有別段對話新記的要緊事、那一份還沒滿一天（`ONE_DAY_MS`），五個都成立就送舊的、一字不變，不然換新的。請求自己帶歷史的（VS Code、`/v1`）每次用新的。
  - 從問是誰到組好共 1 秒，出錯或逾時照樣回答：有留著的就用，沒有就放「這一輪打不開」那句。`forget`、`manage_dups` 之後 `drop_copies`（沒做成也丟，只是多重算一次）；重置過的靈魂代數不同，拿不到以前的。
  - 開著時 `ToolLayer` 把記憶工具的說明換成 `MEMORY_TOOLS_SCHEMA_IN_VIEW`（多 `title`、`lasting`、`tidy`），看開關、不看這一輪有沒有放成。真的放了筆記，心跳那句「only your persona, prelude and the listed tools」才多 `your notes`。
  - `proxy_payload.log` 寫出前經 `without_notes`，那一段只留有幾個字。
- **SNS 獨立頻道歷史（ADR-0319 PR 4）**：SNS 用獨立頻道（`touka.sns.v1.*`）時，主線在這一輪前面帶這個頻道最近 24 小時、最多 10 則、估算最多 4,000 token 的對話（`services/sns_channel_history.py`），每則標時間、包進 `source="sns_channel"` 的歷史資料界線（`soul_service.mark_history`，同家原文的中和），助理那則只帶簡短工具紀錄；第一則從外人那則開始、相鄰外人訊息合併、最後一則沒有回覆時在界線裡註明。在 SoulLayer 加，使用者原意與 UserPromptSubmit hook 只看到這一輪；家模式、SNS 群聊與不是 SNS 觸發的請求不加。端點與 schema 不變。

---
## 👑 使用者管理與 RBAC (User Management) ⭐

系統現已支援多使用者權限隔離與管理員管理功能。

### 1. 使用者管理 (Admin Only)
- **端點路徑**: `/v1/admin/users`
- **角色限制**: 僅限 `role="admin"` 的使用者存取。
- **回傳模型 (DA22)** ⭐：四個端點全部 `response_model=UserOut`（消毒投影）——**不**回傳 `hashed_password`、`refresh_token_jti`/`previous_refresh_jti`/`refresh_jti_rotated_at`、`refresh_sessions`/`legacy_converted_at`（ADR-0334；`refresh_token_exp` 是所有裝置裡最晚的）。完整 `User` schema 已退出 API 契約；前端 `lib/types.User` 指向 `UserOut`、`api.ts` 重生。
- **功能**:
    - `GET /`: 列出系統所有使用者及其指派的代理人。
    - `POST /`: 建立新使用者並設定初始代理人擁有權。
    - `PATCH /{user_id}`: 更新使用者權限、狀態或代理人清單。
    - `DELETE /{user_id}`: 移除使用者。
- **自己註冊的開關（ADR-0381）**：`PUT /v1/admin/registration`，本文與回應都是 `{"open": true|false}`（`RegistrationSetting`，只收真假值、不收其他欄位，否則 422），馬上生效。只有人類管理員能改（`require_admin_human`），本人驗證是 `fresh`，也受帳號之間的規則管；存不進去回 500 `CONFIG_SAVE_FAILED`。現在的值在 `GET /health` 的 `registration_open`，沒有另外的 GET。

### 2. 個人檔案與身分同步
- **端點路徑**: `/v1/auth/me`
- **存取**: 任何已登入使用者。
- **功能**: 獲取目前登入者的完整 Profile（包含顯示名稱、頭像、Bio 與角色）。前端 `AuthContext` 依賴此端點進行身分感知與 UI 渲染決策。
- **改自己的資料**：`PATCH /v1/auth/me` 只收 `display_name`（100 字）、`avatar_url`（2,048 字）、`bio`（2,000 字），超過回 422（ADR-0381）。沒送的欄位不變；管理員的 `PATCH /v1/admin/users/{user_id}` 不限長度。

### 3. 首次執行設定 (First-Run Setup) ⭐

- **端點路徑**: `/v1/admin/setup`
- **角色限制**: 僅限 `role="admin"` 的使用者存取。
- **功能**:
    - `GET /status`: 回傳系統設定狀態摘要（`SetupStatus`）。欄位：`dispatch_token_is_default`、`auth_secret_persisted`、`api_keys_configured`、`is_admin_temp_password`、`data_path_is_default`、`workspace_root_is_default`（新增，見下 2026-07-02）、`embedding_model`。
    - `POST /apply`: 將提供的設定值寫入 `.env`：先算出整份新內容，再一次換檔（`merge_env_text`＋`replace_env_text`），全部存好或全部不變；寫不進去回 `SYSTEM_ERROR`。支援欄位：`dispatch_token`、`auth_secret`、`data_path`、`workspace_root`（新增，見下 2026-07-02）、`embedding_model`。`dispatch_token`／`auth_secret` 是歷來公開過的值時回 422、整份不寫（ADR-0254）。`embedding_model` 會換掉設定檔裡的模型而需要確認時回 409、整份不寫（ADR-0315）。
- **實作**: `ToukaProxy/src/routers/setup.py` + `ToukaProxy/src/services/setup_service.py`。
- **is_temp_password 欄位**: `UserRecord.is_temp_password`（`users.json` SSOT）首次啟動設為 `True`，`admin_update_user` 變更密碼後自動清除。

#### 3.1 精靈介面擴充（2026-07-02，ADR-0118）⭐

首次執行精靈（ToukaChat SetupWizard）在既有欄位外補齊工作區根目錄與 Embedding 模型生命週期管理，並修補設定寫入的持久化與跨域存取。相關介面變更如下：

- **`POST /v1/admin/setup/apply` 新增 `workspace_root`**（bug②，延伸 ADR-0053）：精靈 Step5 現同時配置 `SANCTUARY_DATA_PATH`（資料目錄）與 `WORKSPACE_ROOT`（工作區根目錄）兩個 **HOST 路徑**，寫入根 `.env` 供 `docker compose` bind-mount。`setup_service.apply()` 具 Docker 感知驗證：容器內（`_is_running_in_docker()` 偵測 `/.dockerenv`）跳過對主機路徑的 `is_dir` 檢查（該路徑在容器內不可見），原生模式維持 `is_dir`。驗證失敗由 router 捕捉 `ValueError` → `ToukaException(VALIDATION_ERROR)` 回 **HTTP 422**。
- **`SetupStatus` 新增 `workspace_root_is_default`**：對應 `WORKSPACE_ROOT` 是否仍為預設值，供精靈判定是否需要引導設定。
- **Embedding 模型三動作端點（bug①，延伸 ADR-0070）**：Embedding 生命週期由 `ToukaProxy/src/services/embedding_service.py` 統籌，DOWNLOAD／SWITCH／RE-EMBED 三動作嚴格分離。新增三個端點（皆 admin 限定）：
    - `POST /v1/admin/setup/embedding/download`：以背景任務下載模型檔至 HF cache（**加法式**、僅補檔、絕不 `force_download`、不刪除任何既有模型；命中快取即略過）。安全動作，不觸碰任何向量／事實。
    - `GET /v1/admin/setup/embedding/download-status`：輪詢下載進度（逐檔 byte 進度）。
    - `POST /v1/admin/setup/embedding/switch`：請求體 `{model, force}`。寫入 `EMBEDDING_MODEL` 並重置 `MemoryManager` 單例（免重啟）。`evaluate_switch` **預設要求使用者確認**（須帶 `force=true`，否則回可辨識的需確認狀態）；只有目標就是目前生效的模型，或在記憶工作者上即時評估是「沒有記憶／有記憶但沒有語意索引／有記憶的索引全部相符」才直接切換（ADR-0315）。需確認的回應多帶 `index_model`（知道才有）、`index_dim`、`index_outcome`（`no_memories`／`no_index`／`match`／`mismatch`／`unknown`／`unreadable`），精靈用來寫警告。RE-EMBED 屬離線維運（`reembed_memory.py`），永不自動觸發、絕不觸碰 `core_memory.db`（事實為無損 SSOT，向量為衍生索引）。
- **精靈 fail-loud（C，延伸 ADR-0053）**：`Step1SystemHealth` / `Step3ApiKeys` 現自行發起 apply-fetch、檢查 `res.ok`、顯示錯誤並僅在成功時前進。注意 `fetchTouka` 對 4xx/5xx **不拋例外**，呼叫端必須自行檢查 `res.ok`。

### 4. 身分隔離與代理優化 (Identity Isolation & Assumption) ⭐
- **隔離邏輯**: 在 `IdentityRouter` 攔截點，系統會驗證目標 `AgentIdentity` 是否屬於該使用者的 `owned_agents` 清單。
- **管理員代理優化 (Identity Assumption)**：管理員 (`admin`) 在切換身分（Assume/Proxy）時，系統會動態追蹤原始人類身分。若原始身分為管理員，即使在代理模式下存取 `/v1/admin/*` 端點，系統依然保留其管理特權。這解決了管理員在對話模式下無法管理使用者的問題。
- **安全**: 防止未經授權的使用者存取他人的靈魂資料、記憶或檔案庫。

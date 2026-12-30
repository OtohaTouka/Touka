# ADR-0352：本人驗證（step-up）

- 狀態：🚧 實作中（PR 1a 後端核心、1b 通行密鑰與還原比對與管理員重設、2a 套到每個端點；PR 2c 隔離外的執行、2b 前端）
- 修訂（2026-12-24，[ADR-0378](0378-project-folder-on-the-users-computer.md) 決定 9）：存專案什麼時候要當下驗證，改看是哪一種改動；讀不到那一列就拒絕，不當作新建。
- 修訂（2026-12-25，[ADR-0380](0380-sign-in-limits-and-password-work.md)）：被刪帳號留下的登入卡改成無效，不再當代理卡（第 24 點、「已知限制」兩條）；登記與恢復的端點在結果已經定了時不算密碼，回答不變。功能開放之前，密碼的計算要先搬進 `services/password_work.run_password_retry`（見「已知限制」）。
- 修訂（2026-12-30，[ADR-0397](0397-make-a-project-folder-from-the-page.md) 決定 4）：端點裡升級的多一個，在專案頁建新資料夾；能不能建先說，再要票。
- 日期：2026-12-09
- 決策者：維護者（總覽板第 191 項回「191 1到7照建議 8丙③④，③④要拿掉…」，第 1 題用 08:09 改過的版本「兩種都做，但是多一個兩個都關掉的選項，讓使用者自己決定要不要開這個功能」，2026-12-09 08:39）
- 相關：[ADR-0334](0334-refresh-session-per-device.md)（每處一張續期卡）、[ADR-0336](0336-logout-here-or-everywhere.md)（只登出這一處、登出所有地方）、[ADR-0337](0337-trust-only-touka-web-pages.md)（`verify_origin`）、[ADR-0239](0239-authorization-gateway-and-execution-broker.md)（授權閘道）、[ADR-0312](0312-local-helper-for-host-files.md)（本機小幫手）
- 影響範圍：ToukaProxy 新 `utils/totp.py`、`utils/step_up_policy.py`、`models/step_up.py`、`services/step_up_service.py`、`routers/step_up.py`（PR 2a 掛上）；`models/user.py`（`RefreshSession`、`User.step_up`）、`core/security.py`（`is_persistent`）、`config.py`（`env_file_exists`）、`utils/env_line.py`、`services/setup_service.py`、`services/embedding_service.py`（`apply_switch`）、`services/auth_service.py`（`access_token_principal`、`hash_recovery_code`）、`services/authorization_gateway.py`（`require_fresh_verification`、`acting_user_id`）、`services/user_service.py`、`routers/auth.py`（`get_current_user_session`）、`routers/admin.py`、`routers/system.py`、`routers/setup.py`、`routers/config.py`、`scripts/manage_backup.py`（還原時清除與比對）、`errors.json.example`、`ToukaProxy/pyproject.toml`（明列 `cryptography`；1b 加 `webauthn~=3.0.1`）；1b 新 `utils/webauthn_ceremony.py`、`services/step_up_core.py`、`services/step_up_webauthn_service.py`、`services/step_up_reconfirm_service.py`、`services/step_up_reset_service.py`、`scripts/step_up_reset.py`，改 `main.py`（lifespan 套用重設請求）；2a 新 `utils/step_up_routes.py`，改 `main.py`（驗證閘、掛路由）、`services/identity_service.py`（`classify_bearer`）、`services/identity_router.py`（首裝流程）、`routers/ui_sessions.py`、`routers/mcp.py`、`utils/auth_mode.py`、`utils/async_db.py`、`services/step_up_reset_service.py`

## 背景

Owner 要讓靈魂在自己的電腦上跑指令（host-exec 計畫，第 191 項）。光憑登入狀態不夠：偷到登入狀態（cookie、access token）的人能做的，和本人一樣多。所以敏感的動作要「本人剛剛驗證過」。Touka 是給所有人用的，Windows、Mac、Linux 都要能驗證；Linux 沒有內建的通行密鑰驗證器。

## 決定（PR 1a）

1. **兩種方式，也可以都關**：驗證碼 App（TOTP，RFC 6238，SHA-1、30 秒、6 位數）與通行密鑰（WebAuthn，PR 1b）。每個帳號可以登記一種或兩種，也可以都不登記（關閉，預設）。關閉的帳號照現在的方式用；之後的本機執行要求帳號打開。（[ADR-0353](0353-local-helper-runs-programs.md) PR 3c-2 修訂：維護者 2026-12-16 選「平常免驗證」，本機執行不再要求打開。）
2. **驗證時間存在每處的登入狀態**：`RefreshSession.verified_at`。續期只換 `jti`、不換 session，所以驗證時間保留（不然看畫面也會變成每小時驗證）。重用偵測、登出所有地方、改密碼、停權、被擠掉都會移除 session，驗證時間跟著消失，活不過設定它的那一串續期卡。新登入（包含密碼登入）一律是沒驗證。
3. **當下驗證**（`require_fresh_verification`）：打開了本人驗證的人類，請求要帶 `X-Touka-Step-Up` 單次票。票綁這處（`sid`）與請求摘要：JSON 陣列 `[使用者 id, sid, 方法, 路徑, 查詢字串, X-Agent-ID, 內容的 SHA-256]` 的 HMAC-SHA256，金鑰每個行程啟動時隨機產生、只在記憶體，所以 Proxy 必須是單一行程（同 ADR-0207，compose 禁止 `--workers`）；使用者與那一處算在內，別的帳號送同樣的請求拿到的摘要不同，不能拿 403 的摘要和檔案裡留著的比對（1b 第 2 輪審查；第 1 輪審查：摘要會隨票存進 users.json 與備份，帶密碼的請求若用沒有金鑰的雜湊，拿到檔案的人能離線猜密碼；Proxy 重開後舊摘要對不上，重新驗證就好）。沒有票時回 403 `AUTH_STEP_UP_REQUIRED`，附 `step_up: {level: "fresh", digest}`，摘要由伺服器算好，前端拿去 `/auth/step-up/verify` 換票（120 秒、只能用一次、只存雜湊），再帶票重送。票在端點跑之前就作廢。
   - 找人看 Bearer 的 `sub`：admin 用 `X-Agent-ID` 代打時看的仍是 admin 自己那處。
   - 沒有人類（代理卡）：有任何人打開了就拒絕，沒有人打開就通過（首裝精靈照常）。
   - 打開了的帳號拿沒有 `sid` 的舊卡：回 401，前端續期就會換到帶 `sid` 的卡。
   - 表單或 multipart 的請求拒絕（FastAPI 已先讀走內容，算不出摘要）。
   - 讀 users.json 出錯一律往外丟（拒絕）；沒有「讀不到就當作沒登記」的判斷。
   - 摘要只綁 `X-Agent-ID` 這一個標頭。聊天管線還會讀 `X-Touka-Soul-ID`、`X-Touka-Session-ID`、`X-ToukaChat-Session-ID`；PR 2 套到讀這些標頭的端點前，要把它們加進摘要，或用守衛確認那些端點不讀。
   - 「多久內驗證過」（看畫面 24 小時、動作 1 小時）的 `require_verified_within` 在 PR 2 套到端點時一起加。
4. **TOTP 的登記與換手機**：
   - 從關閉打開：要密碼；認證金鑰下次重啟不一定一樣時拒絕（見第 8 點）。
   - 已打開時換手機：要當下驗證。
   - 開始登記回傳秘密、`otpauth://` 網址與一次性登記憑證（只在這個回應裡），伺服器存封存的秘密與憑證的雜湊；一個帳號只有一個登記中的，新的蓋掉舊的，600 秒有效。確認要同一處、登記憑證與 App 上的碼；憑證不對不算任何失敗（持有憑證的人本來就知道秘密），碼錯也不計次。確認時在同一次寫入裡重新核對用途還成立（打開時帳號仍是關閉；換手機、恢復時帳號仍有 TOTP）。
   - 打開或用恢復碼換掉時發 10 組恢復碼（只給一次），清掉其他處的驗證時間、這處設成現在；換手機也清其他處（可能是手機被偷），不重發恢復碼。從關閉打開的確認成功時，帳號層的失敗計數與暫停也歸零（那時的計數只會來自開始登記時打錯密碼，這處已經用密碼加 App 上的碼證明過）。
   - 同一組碼不能用兩次：記最後用過的時間步，新的要更大（確認登記用的那組也算）。
5. **恢復碼**：10 組、每組 20 字元（100 bits，類 Crockford 字母表，正規化大小寫、破折號、空白與易混淆字母）；只存綁使用者的 SHA-256（高熵亂數不需要慢雜湊，bcrypt 核對 10 組要好幾秒）。恢復要密碼加一組恢復碼，兩邊都核對完才一起判定，任一錯回同一個 `AUTH_STEP_UP_FAILED`。**恢復和重新登記合成一步**：成功就直接回新的秘密與登記憑證，不留單獨的「恢復許可」（同一處的竊賊拿不到秘密，也就搶不到重新登記）。恢復碼只拿來重新登記，確認成功才算驗證過。重發恢復碼要當下驗證。
6. **失敗與暫停**：
   - 這處：第 5 次失敗起暫停 30 秒，之後每次加倍，最多 900 秒；驗證成功歸零。
   - 帳號層：24 小時窗內累計，第 20 次起暫停 60 秒，加倍，最多 3600 秒；**驗證成功不歸零**（不然偷到一處的人每次等你驗證成功就又多 20 次猜測），窗過了或恢復成功才歸零。偷到一處的人一天最多猜約 50 次（成功機率約萬分之 1.5）。
   - 暫停只管驗證；暫停中的請求不核對、不計次。開始登記（從關閉打開）的密碼錯算這處的失敗，這處暫停中也不能開始。
   - 恢復不受暫停影響，只受這處的嘗試上限（15 分鐘 10 次，存在 session，重啟不清），成功後兩層一起歸零。
   - 期限都存發出時間：`0 ≤ 現在 − 發出 ≤ 期限` 才有效（未來的發出時間無效）；暫停在時鐘往回跳時最多拉長到兩倍；計算窗開始時間在未來就重開一窗。
7. **關閉**：移除最後一個方式要當下驗證，同一次寫入清掉方式、登記中的秘密、恢復碼、每處的驗證時間與票、帳號層暫停，記 `disabled_at`（原本要讓小幫手據此收回租約；ADR-0353 PR 3c-2 起不看，關閉本人驗證不影響租約）。
8. **秘密封存**：TOTP 秘密要能讀回來核對，不能雜湊。用 HKDF-SHA256 從認證金鑰（`TOUKA_AUTH_SECRET`）派生金鑰，AES-GCM，每次隨機 96-bit nonce，AAD 是使用者 id，字串帶版本前綴（`v1:`）。解不開一律當失敗（fail closed）。`AuthSecretManager.is_persistent()`：這個行程自己產生的金鑰不算；`.env` 有這個鍵時值要和現在用的相同；有 `.env` 但沒有這個鍵時（環境變數注入）算，分不出是部署設定還是暫時設在 shell 裡；`.env` 不存在或讀不到不算（讀不存在的檔不會出錯、只讀到空的，`config.env_file_exists` 另外確認）。
9. **帳號之間**（`check_global_change`）：有任何人登記了，影響別人或所有人的管理動作，執行的人類（Bearer 的使用者；admin 用 `X-Agent-ID` 代打時仍是 admin 自己）自己也要登記；找不到執行者一律拒絕。沒有人登記時照舊。
   - 管理員對使用者的寫入：`POST /admin/users`、`PATCH`／`DELETE /admin/users/{id}`，在同一次原子寫入裡判斷。只擋「改登記了的人」不夠：沒登記的管理員能建一個新管理員，或替沒登記的人升權、改密碼，再替那個帳號登記，就成了登記了的管理員。
   - 還原（`POST /system/restore/run`）、下載備份（`POST /system/backups/{f}/download`：備份裡有認證金鑰與 users.json，拿到就能偽造登入卡、解開別人的 TOTP）。
   - 寫 `.env`：`/admin/setup/apply` 的每個欄位、`POST /admin/setup/embedding/switch`（換嵌入模型）、`POST /config/env`（那裡存認證金鑰；寫新值或寫空字串都會讓重啟後換金鑰）。寫 `.env` 的地方用 `git grep -n "set_key\|merge_env_text"` 盤點，其餘只有自己產生的十六進位金鑰（`persist_generated_secret(s)`）、還原，與啟動時 `.env` 不存在才從 `.env.example` 複製（`core/bootstrap.py`）。
   - 寫進 `.env` 的鍵與值（`utils/env_line.py`，三個入口都在請求模型擋、回 422，寫入的函式再擋一次）：`.env` 有兩個讀者，Proxy 的 python-dotenv 與 Docker compose 的 compose-go，讀法不同。不然能在 `dispatch_token` 這類欄位夾帶一行 `TOUKA_AUTH_SECRET=`，繞過上面的判斷。
     - 鍵只收一般的變數名稱。
     - 值不能有 `str.splitlines` 會切的任何字元或 NUL（Unicode 的行分隔在之後重寫 `.env` 時會變成真的換行），也不能以引號開頭（不加引號寫入時，compose-go 讀完那段引號就接著讀下一條設定）；也要寫得成 UTF-8（孤立的代理字元會讓設定頁寫到一半出錯、留下空的 `.env`）。2026-12-24 起也不能有 `$`（compose 會展開 `$名稱`，python-dotenv 只展開 `${名稱}`）或空白後面的 `#`（當成註解，後半段會被切掉），也不能以 `# ` 開頭（整段是註解）；已存的值不動。
     - 嵌入模型只收模型名稱（`名稱` 或 `擁有者/名稱`，字母、數字、`.`、`_`、`-`）：換模型用 `set_key` 預設的單引號寫，兩邊對引號裡反斜線的讀法不同。
   - 之後「會影響本機執行的設定」也用 `check_global_change`。原本只擋目標的 `may_manage_user`／`check_may_manage` 已移除。
10. **還原**：還原整份蓋回 users.json，已登出或被撤銷的那處會連同驗證時間一起回來。
    - 還原腳本解出 users.json 時，先在記憶體裡清掉每處的 `verified_at`、`fresh_ticket` 與每個帳號的 `pending_totp`，再原子寫入；磁碟上不會出現沒清過的版本（經 Touka 還原、Owner 在主機上自己還原、中途被中斷都一樣）。名稱大小寫不同、結尾多了句點或空白的也一樣清（大小寫不分、會去掉結尾句點與空白的檔案系統上，寫的就是 users.json）。讀不懂就原樣寫入，欄位型別不對的那一筆略過，都不中斷還原（那時 `.env` 已經蓋回去了；Proxy 讀到壞檔會拒絕）。已有的 users.json 保留原本的權限。腳本不載入 Proxy，欄位名稱由測試核對和 models 一致。
    - 經 Touka 還原時，子程序跑的期間本人驗證一律不能用（記憶體旗標；失敗時清掉，成功會重啟）：當下驗證、驗證與恢復都回 409 `AUTH_STEP_UP_UNAVAILABLE`。
    - 帶回來的驗證方式與恢復碼怎麼處理見第 17 點（PR 1b）。
11. **端點**（`/auth/step-up/*`，PR 1a 只有測試掛，PR 2 才加進 `CORE_ROUTERS`）：`GET /status`、`POST /totp/begin`、`POST /totp/confirm`、`POST /verify`、`POST /recovery`、`POST /recovery-codes`、`DELETE /totp`。都要 Bearer 的 access token 而且帶 `sid`；會改東西的先查來源（掛在路由裝飾器的 `dependencies`，排在當下驗證之前：來源不對的請求不會把票作廢）；回傳秘密、憑證、恢復碼或票的回應 `Cache-Control: no-store`；登記、確認、恢復、重發、關閉、驗證失敗都記 `AUDIT` 日誌（不記秘密與碼）。狀態回傳還要等幾秒（`retry_after_sec`），不回計畫寫的絕對時間 `locked_until`（前端不用和伺服器對時鐘）。
12. **錯誤碼**：`AUTH_STEP_UP_REQUIRED`（403）、`AUTH_STEP_UP_FAILED`（403，不用 401，免得前端當成登入過期去續期）、`AUTH_STEP_UP_LOCKED`（429，附 `retry_after`）、`AUTH_STEP_UP_UNAVAILABLE`（409：沒登記、還原中、金鑰不能用來登記或解不開秘密）。

## 決定（PR 1b）

13. **名詞**：**已登記**＝有 TOTP 或至少一把通行密鑰，不論要不要重新確認；帳號之間的規則與當下驗證的閘道看這個（只剩待確認的方式仍算已登記，不會因為還原而放行）。**能用的**＝不用重新確認，而且帳號不在**恢復進行中**（有 `recovery` 用途、還沒過期的登記）。只有能用的方式能驗證、發票。
14. **通行密鑰**（`utils/webauthn_ceremony.py` 是唯一匯入 py_webauthn 3.0.1 的模組，測試釘住）：
    - RP ID 寫死 `localhost`、不從請求推導；接受的來源是網頁埠的 `http://localhost:埠`，加上明列來源裡主機是 localhost 的（80／443 省略），私網 IP 與 `127.0.0.1` 不收。`clientDataJSON.crossOrigin` 為真一律拒絕（套件不看）；`credential_id` 最多 1023 bytes、RSA 公鑰至少 2048 bits（套件不檢查）。一律要求使用者驗證（UV），`none` attestation，`residentKey: discouraged`（一律帶 `allowCredentials`）。套件或解析丟出的任何例外都轉成「失敗」，一次性的 challenge 與登記照樣清得掉。
    - 登記：`POST /webauthn/register/begin`（沒登記要密碼，已登記要當下驗證、最多 10 把）→ `POST /webauthn/register/confirm`。登記 180 秒、綁那一處與當時的方式版本；憑證、期限、那一處不對不算失敗；核對過憑證就清掉登記（不論成敗）。同一個 `credential_id` 已登記在任何帳號就拒絕。從關閉打開時發恢復碼。
    - 驗證：`POST /webauthn/options` 把 challenge 存在這處（一處一個）→ `POST /verify` 帶 `{method: "webauthn", credential}`，只在這個帳號自己能用的那幾把裡找，challenge 不論成敗都清掉；計數倒退失敗（兩邊都是 0 的驗證器照樣通過）。**核對失敗不算兩層失敗、也不受暫停影響**（簽章猜不到，暫停只防猜碼；有人故意打錯 TOTP 把你鎖住時，有通行密鑰還能驗證），改成每處 300 秒 20 次的記憶體限速（options、verify、登記的確認、恢復的重試、重新確認的第二步合計，超過回 429；後三個每次都整份讀寫 users.json）。
    - TOTP 加到只有通行密鑰的帳號是 `add` 用途，要當下驗證、不重發恢復碼。
15. **方式組合改變時的失效**（`methods_epoch`，`services/step_up_core.py`）：確認登記、開始恢復、移除一種或一把、關閉、重新確認成功、套用管理員重設、還原，都在同一次寫入裡把版本加一、清掉兩種登記，以及其他處（開始恢復、關閉、重設、還原時連這處）的驗證時間、票、驗證用的 challenge 與重新確認的登記。登記記下當時的版本，確認 `enable`／`add`／`replace` 時要相同；票（`FreshTicket.epoch`）記發票時的版本，開始登記、移除、關閉、重發恢復碼、重新確認的第一步都要求票的版本等於現在的（票作廢和端點的寫入是兩次寫入，中間可能插入方式改變）。移除後沒有能用的方式就等於關閉（連待確認的一起清掉）。
16. **恢復一律重新開始**：`POST /recovery`（TOTP）或 `POST /recovery/webauthn`（通行密鑰），規則同第 5 點；確認成功時移除所有舊方式（含待確認的），只留新登記的那一個。
    - **恢復進行中**（TOTP 600 秒、通行密鑰 600 秒，challenge 仍是 180 秒）：舊方式一律不能用（409、不計次），不能開始其他登記，拿不到票所以也不能移除或關閉；只有另一次恢復、管理員重設、還原能取代它。拿著舊裝置的人因此蓋不掉、清不掉你的恢復。放棄的恢復要等期限過了，舊方式才恢復能用。
    - **恢復確認不綁那一處**：同一個帳號的任何一處加上恢復回應裡的登記憑證即可（有密碼的人能登入 10 次把那一處擠掉；憑證只在恢復的回應裡出現）。通行密鑰的恢復儀式失敗時保留登記到期限、只清掉用過的 challenge，用 `POST /recovery/webauthn/retry` 重拿選項，不必再用一組恢復碼。恢復的 `excludeCredentials` 給空的、唯一性檢查不算本帳號要被移除的，同一個驗證器可以重新登記。
17. **還原帶回來的方式**（`scripts/manage_backup.py`；還原開始、寫任何東西之前讀一次目的地的 users.json 當快照，所有 users.json 成員都和這同一份比，全部算好才開始寫）：
   - 每次還原另外產生一個隨機的 `restore_id`，寫進每個帳號（ADR-0353 PR 3c-2）：開著的本機租約會因此結束。不併入撤銷水位，不會把人登出；備份讀不懂、原樣回傳時不寫。
    - **快照**：最外層照 Proxy 讀 users.json 的方式判斷（由測試核對一致）。沒有檔、最外層是物件但沒有 `users`、`users` 是空的（`[]`、`{}`、`""`）：零個帳號（重灌）。檔在卻讀不到（例如被防毒佔用）：總共讀 3 次，還是不行就整個不還原（不再「讀不到算沒有」）。解析不了（含太深的巢狀、太長的整數）、最外層不是物件、`users` 是其他非清單：整份看不懂（Proxy 也會整份拒收）。清單裡不是物件或沒有字串 id 的項目只略過那一筆（Proxy 會整份拒收，但還原不讓一筆壞資料拖累其他帳號），而且有這種項目時不算重灌；同一個 id 出現兩次取第一筆（和 Proxy 一樣）。其他個別欄位看不懂只影響那個帳號。寫出後的 users.json 有這種項目，報告照實說 Proxy 會拒收。
    - 同一個帳號、還原前已登記：TOTP 封存字串完全相同就留著（待確認取任一為真、最後用過的時間步取大）；通行密鑰 `credential_id` 與公鑰都相同就留著（計數取大），公鑰不同用還原前的公鑰與計數（格式合格才用，不合格留備份那把）並待確認；只有備份有的待確認；**只有還原前有的帶過來並待確認**（`credential_id` 已在備份任一帳號或這次已帶過的不帶、最多 10 把，照 `TotpCredential`／`WebAuthnCredential` 的格式逐筆重建、不合格的不帶）；恢復碼只留兩邊都有的。失敗次數與視窗取還原前那組；暫停只看還原這一刻仍在暫停中的（照 `lock_active`，開始時間在未來或秒數不是正數的不算），取結束較晚的一組（開始時間在未來的改從還原這一刻算、結束時間不變，Proxy 時鐘慢幾秒也仍在暫停中），都不在暫停中就清掉；`enabled_at` 備份沒有時用還原前的、`disabled_at` 用還原前的（從還原前抄的值都先檢查格式，公鑰不合格就留備份那把並待確認）；合併後一個方式都不剩就照 `turn_off` 記下關閉（`disabled_at` 是還原時間）。
    - 還原前確定沒登記（沒有 `step_up`、是 null、或兩種都空）：移除帶回來的方式與恢復碼，`disabled_at` 用還原前的。還原前的 `step_up` 看不懂：格式合格的方式照上一點帶過來，全部待確認、恢復碼清空（不當成沒登記）。整份快照看不懂，或還原加了 `--treat-snapshot-unreadable`：每個帳號都這樣處理。
    - 備份沒有 `step_up`（或是 null）的帳號補成空的再比。備份裡沒有任何帳號還在（重灌後還原）：全部待確認、保留備份的恢復碼（用恢復碼就能重新開始）；只有個別帳號在備份後被刪：待確認、恢復碼清空。備份的 `step_up` 看不懂：看得懂的部分待確認、恢復碼清空、其他形狀原樣讓 Proxy 讀取時拒絕。方式版本取兩邊較大的加一；恢復碼清空時發出時間也清掉；已套用過的重設請求（`last_reset_request_id`）是這台安裝的歷史，用還原前的值（不然刪不掉的請求檔會在還原後再套用一次）；中斷後重跑不會變寬鬆。
    - **先算好再寫**：解析成功之後任何一步出錯（含程式自己的錯），在寫任何東西（含 `.env`）之前中止：只印固定的 `# ` 開頭英文與出路（查過原因後加 `--treat-snapshot-unreadable` 再還原，之後用 `step_up_reset --list --all` 看過每個帳號），結束碼不是 0；不寫退而求其次的版本，也不把解析成功、沒清過的備份原樣寫回。備份的 users.json 解析不了照舊原樣寫回，讓 Proxy 讀取時拒絕。找不到備份檔也以非 0 結束（網頁還原不再當成成功）。
    - **還原報告**：users.json 寫出之後一定印，後面的成員出錯也印（再印一行固定文字、以非 0 結束、不印 traceback）。和快照比，每個帳號一列（指紋、id、角色、email、狀態、沒帶過來的方式數、恢復碼前後數量），管理員在前；狀態分 `reconfirm_self`、`use_recovery`、`needs_reset`、`lost`、`appeared`。只有 `needs_reset` 附兩行重設指令（Docker、主機各一行，只放指紋、不帶 `--yes`）；整份快照看不懂時不附、改印警告。指令以外每一行以 `# ` 開頭，欄位只留英數與 `@._+-`（路徑另留 `/`、`:`），其他逐字元轉成 `\xNN`；還原既有的印出（略過的檔名、改資料路徑、還原完成、找不到備份檔、停止與啟動容器）也一樣。整塊貼進 bash、zsh、PowerShell、cmd 都不會被執行；這只管 stdout。同一個 id 出現不只一次的帳號不附指令，改請用 `--list --all` 查。寫出後的 users.json 讀不到時只印「報告無法產生，用 `step_up_reset --list` 看」。中止訊息另說明：備份檔本身損壞時那個選項也沒用，要換一份備份。經網頁還原時用 `docker compose logs --no-log-prefix proxy` 看。
    - **可能就是 users.json 的其他名稱**：`config/proxy/` 成員名稱含 `~` 或 `:`（Windows 短檔名 `USERS~1.JSO`、替代資料流）、去掉 `.example` 後是 users.json（users.json 不在時 bootstrap 會把它抄成 users.json），或在磁碟上和 users.json 是同一個檔（硬連結等，用 `samefile` 比）的，略過、列進略過的檔名，不寫沒清過的內容。users.json 本身與大小寫、結尾句點或空白的別名照舊寫算好的內容。
    - 理由（12/15 修訂，取代原本「不合併還原前有、備份沒有的方式」）：還原較舊的備份（目前所有備份都比本人驗證早）會讓還原前的方式整個消失，等於悄悄關掉本人驗證。帶過來但待確認：入侵者加的方式帶過來也用不了（重新確認要能用的方式、密碼與那個方式本身的證明），帳號仍算已登記、閘道不放寬。恢復碼仍取交集（Owner 12/15 選甲）：手上有入侵者重發的恢復碼也走不了恢復。
18. **重新確認**待確認的方式，兩步（不然為了換票做的驗證會蓋掉重新確認的 challenge，兩把都是通行密鑰時走不通）：`POST /reconfirm/begin` 要票（只有能用的方式發得出）、密碼（錯了算這處的失敗）與指定的待確認方式，存一次性憑證在這處（通行密鑰另發只給那一把的 challenge）；`POST /reconfirm/confirm` 只要那個方式本身的證明，伺服器核對回應的 `rawId` 就是綁定的那把，核對過憑證就清掉（每猜一次 TOTP 都要重新拿票與密碼）。沒有能用的方式時要用恢復碼或管理員重設。
19. **關閉與移除**：`DELETE /totp`、`DELETE /webauthn/{credential_id}`、`DELETE ""`（關閉）都要當下驗證。做移除的這處保留驗證時間；被偷的若是這處的登入狀態本身，竊賊在這處還有最多 1 小時，解法是「登出所有地方」（PR 2 在移除畫面提示）。
20. **管理員重設**（帳號被鎖、裝置全丟、恢復碼也沒了）：users.json 的鎖只在 Proxy 行程裡，所以主機上的指令 `python -m scripts.step_up_reset --user <email> [--yes] [--keep-sessions] [--temp-password]`（Docker 用 `docker compose exec proxy` 加同一個指令）；`--user-sha=<指紋>` 照帳號指紋（`sha256(id)` 的前 16 個十六進位字元，還原報告與清單都印）選帳號，剛好一個符合才接受；`--list [--all]` 只讀，列出已登記（加 `--all` 連沒登記的）帳號的指紋、角色、能用與待確認方式的數量、恢復碼數量，每一行以 `# ` 開頭、欄位轉碼。指令只讀 users.json、寫一份重設請求到 users.json 旁的 `step_up_reset_requests/`（備份不收），Proxy 下次啟動時在 lifespan 裡套用並刪掉請求檔。請求帶隨機 `request_id` 與使用者 id（不靠檔名、不靠方式版本），套用時記進 `last_reset_request_id`，同一份只套用一次；超過 24 小時丟掉；讀檔經模型驗證、不跟隨連結；任何錯誤（不只檔案錯誤，連結迴圈、代理人區的連結也一樣）只記警告、不中斷啟動，lifespan 的呼叫處另外再包一層。套用＝關閉加上清掉每處的失敗與恢復嘗試次數，**預設登出所有地方**（`--keep-sessions` 才保留：被鎖可能是有人拿著你的登入狀態故意打錯）；`--temp-password` 另外產生一組只印在終端機的暫時密碼，請求檔只放雜湊，套用時換密碼、記下改密碼的時間（之前發的登入卡失效），一律登出所有地方（不能和 `--keep-sessions` 一起用）；**不設 `is_temp_password`**：那個旗標同時決定系統有沒有人認領（ADR-0144），單人安裝設了就會重新打開免登入的本機發卡（禁令 60），所以改密碼靠指令印出的提醒（1b 審查）。不動角色、不給 HTTP 入口。代理人不得對實際安裝跑這個指令（DATA_PROTECTION）。
21. **狀態**加 `methods`（每個方式的類型、id、名字、建立與最後使用時間、是否同步備份、是否待確認；不回公鑰、challenge 與計數）、`usable`、`recovery_in_progress_until`、`recovery_codes_issued_at`、`webauthn_origins`（前端用自己的 `location.origin` 比對，不在裡面就提示改用 `http://localhost:埠` 開）。

## 決定（PR 2a：套到每個端點，後端）

Owner 12/10 回「201 甲」（PR 2 拆 2a 後端、2b 前端）、「203 甲」（修訂決定 1，見第 27 點）、「205 甲」（另開 PR 2c：隔離外的執行要當下驗證；順序 2a → 2c → 2b）。

22. **驗證閘**：`authorization_gateway.step_up_gate` 掛在 `FastAPI(dependencies=...)`，排在每個路由（含 WebSocket）的依賴前面，一定要在 `include_router` 之前設（守衛 `tests/unit/test_step_up_route_levels.py` 檢查每個 API 路由的第一個依賴是它）。閘道只有一個參數 `conn: HTTPConnection`，Bearer 用 `get_authorization_scheme_param` 解析、不分大小寫（和 `HTTPBearer` 一致）。
23. **路由驗證等級表**（`utils/step_up_routes.py`，唯一來源）：鍵是端點函式的 `__module__` 加 `__qualname__`；等級 `PUBLIC`（不收人類的登入卡）、`NONE`（沒驗證也能做）、`VIEW`（24 小時內驗證過，GET 的預設）、`ACTION`（1 小時）、`FRESH`（每次當下驗證）、`SELF`（`/auth/step-up/*` 自己處理）。會改東西的方法一定要列，守衛擋沒列的；執行時碰到沒列的當 `ACTION` 並記警告。`FRESH` 的路由不能收表單（算不出摘要），`PUBLIC` 的路由不能掛人類的登入依賴。時間窗常數 `VIEW_WINDOW_SEC`、`ACTION_WINDOW_SEC` 在 `step_up_policy`。
24. **誰要檢查**：認卡抽成 `identity_service.classify_bearer(payload, users)`，`verify_token` 與閘道共用（人類、代理卡、首裝卡、無效四種，照 `verify_token` 原本的順序）；閘道用 `decode_bearer` 解卡，選項和 `verify_token`、`get_current_user` 一致（都驗 `iat`；三處目前各自呼叫 `jwt.decode`）。`access_token_principal` 原本關掉 `verify_iat`，一起對齊，`iat` 在未來的卡也拒絕。「系統已認領」的判斷抽成 `auth_service.users_claimed`，`any_claimed_user` 與 `classify_bearer` 共用。
   - 沒卡、不是 Bearer、無效：閘道放行，讓端點照原本的認證回 401（過期的卡先拿到 401 去續期；匿名請求看不出有人登記）。
   - 代理卡（2026-12-25 起不含被刪帳號留下的 access 卡，那種卡一律 401，ADR-0380）：`VIEW`、`ACTION` 通過；`FRESH` 在有**管理員**打開時拒絕（和第 27 點同一個觸發條件；公開註冊的一般帳號打開，不能讓所有代理卡，例如 IDE，打不了 `FRESH`）。還原進行中一律回 409 仍看「任何人打開」（刻意比較嚴：只在還原那幾分鐘）。首裝卡：有人打開時一律拒絕（系統還沒認領時沒有人能打開，實際上不會遇到）。
   - 人類：閘道只讀一次 users.json，讀不到就往外丟（拒絕）。打開了的人照等級檢查；沒打開的照第 27 點。帶來的當下驗證票先用這份比對，對得上才進鎖裡作廢（重驗一次），對不上不寫檔：亂填的票不能讓每個請求都重寫 users.json（第 2 輪資安 LOW-1）。本人驗證的寫入（`step_up_core.write`）一律「沒改動就不寫」（`AuthService._atomic_users_write(skip_unchanged=True)`），被拒的請求（沒打開、找不到那一處）都不寫檔；`/reconfirm/begin` 在比對密碼之前算進同一處的限速（第 3 輪資安 LOW-1）。
   - `/auth/step-up/*` 自己的當下驗證（`require_fresh_verification`）不套第 27 點（`self_only`），前提是那個 router 每個入口都只動 Bearer 那位使用者自己的帳號；不得在那裡加會動到別人帳號的入口。
25. **24 小時在閘道擋，續期不擋**：續期照常換卡、不登出；`VIEW` 以上超過 24 小時回 403 `AUTH_STEP_UP_REQUIRED`（`step_up.level` 是 `view`），前端開驗證視窗（PR 2b）。新登入一律是「沒驗證」，打開了的帳號每次新登入後第一個畫面就要驗證。
26. **摘要多綁三個標頭**：`X-Touka-Soul-ID`、`X-Touka-Session-ID`、`X-ToukaChat-Session-ID`（`DIGEST_CONTEXT_HEADERS`）。從請求取欄位只有一份（`authorization_gateway.fresh_request_from`）。
27. **有管理員打開之後，沒打開的帳號受限**（修訂決定 1，Owner 第 203 項甲）：觸發條件是有啟用中、角色 admin、打開了本人驗證的帳號（只有一般使用者登記時不觸發：任何人都能經公開註冊建一般帳號）。這時沒打開的管理員只能做 `VIEW`、`NONE`（看畫面與保護動作）；沒打開的一般使用者不能做 `FRESH`。執行者看 Bearer 那位使用者，不看 `X-Agent-ID` 換出的身分（一般使用者代打自己的靈魂時身分是 Owner，打得到全域設定）。「只影響自己」的路由（`SELF_ONLY_ROUTES`：改自己的密碼、匯出與清除自己的資料、改個人資料與頭像）不擋，懷疑被盜的人要能先換密碼。`/auth/step-up/*`（等級 `SELF`）也不擋，包括端點自己掛的 `require_fresh_verification`：不然第一位管理員打開後，其他帳號永遠打不開（DEV-B 兩位都找到的 HIGH）。拒絕用 1126 `AUTH_STEP_UP_ENROLL_FIRST`。帳號之間的規則（`check_global_change`，使用者管理、還原、下載備份、換嵌入模型、寫 `.env` 原本的呼叫處）也改看管理員、改用 1126；閘道是第一道，原本的那道留著。
28. **要看內容才知道的五個端點**（`UPGRADES_IN_ENDPOINT`；表裡 `ACTION`，端點裡用 `authorization_gateway.require_fresh_now` 升級：先查來源、再套第 27 點、最後才作廢票）：
   - 存檔把對話的模式往上切（Manual < Auto < YOLO；對話還不存在時當作 Manual）。
   - 設定快照真的套用（`dry_run` 只預覽，照 `ACTION`）。
   - 新建專案、換資料夾（含改到使用者電腦上、改回來）、多加一個電腦上的資料夾（ADR-0378；在 `binding_lock` 裡對照當下那一列，讀不到就拒絕）。拿掉一個、換主要的不用。
   - 帶 `isolation_ack`（同意降低隔離，可能是不隔離直接跑）重啟 MCP。
   - 在專案頁建一個新資料夾並登記（ADR-0397）：每次都要，但名稱不行、已經有了、執行器沒開這些先說，不花票。
   新入口 `POST /ui/sessions/{id}/manual`（`NONE`）：把對話切回 Manual，沒驗證也能做；和存檔同一條路（同一把鎖、交易內重驗權限），不收前端的版本，本來就是 Manual 不寫，回新版本讓前端接著整份存檔。
29. **其他後端項目**：
   - 首裝流程在有人打開本人驗證時不發卡（讀不到使用者清單也不發）。
   - 不能從關閉打開的情況：系統還沒認領、執行者自己是暫時密碼，以及 **PR 2c 合併前一律不行**（`STEP_UP_ENROLLMENT_OPEN = False`，2c 打開）。2a 合併到 2c 合併之間不更新 Owner 的 Docker。
   - 還原中，打開了的人 `VIEW` 以上回 409；`GET /system/restore/status` 是 `NONE`，前端看得到進度。
   - TOTP 的 `/totp/confirm`、`/verify` 和通行密鑰共用每處的記憶體限速（`STEP_UP_ATTEMPTS_PER_WINDOW`，300 秒 20 次）；每次要跑 bcrypt、整份寫 users.json 的 `/totp/begin`、`/webauthn/register/begin`、`/recovery`、`/recovery/webauthn` 也計次，放在 bcrypt 之前。
   - 主機重設帶暫時密碼時記 `temp_password_set_at`，本人或管理員改密碼時清掉；狀態多回 `temp_password_pending`（前端提示「請改密碼」，PR 2b）。
   - `/ws/events` 只查來源：帶 Origin 而且不是 Touka 自己的網頁就以 1008 關閉。
   - 上位計畫以外多出來的 `NONE`：六個撤銷類（開發者憑證、小幫手配對、小幫手資料夾、MCP OAuth、workload 憑證、OAuth 委派）、收回小幫手租約、`GET /auth/me`、`GET /system/restore/status`。撤銷只會縮小權限，被偷的登入狀態拿來用只能拒絕服務；兩個 GET 是前端開機與還原時必要的讀取。

**2a 本身不達成「沒打開的人不能以 Touka 權限跑程式」**：那要等 PR 2c 在執行點擋（隔離外的指令、MCP、外掛、受保護位置的專案根）。2a 拿掉的「Auto 對話換範圍要當下驗證」也以 2c 的受保護專案根執行點為前提。

## 為什麼這樣選

- **驗證時間放在 `RefreshSession`、不另開檔**：關閉時要在同一次寫入裡清掉所有處的驗證時間與恢復碼，同一個檔、同一把鎖才做得到（禁令 21）；session 被移除時驗證時間自動消失，不用另外同步。
- **PR 1a 不掛路由**（PR 2a 掛上，見第 27、29 點）：`/auth/register` 是公開的，掛了以後任何人都能自己註冊、直接打 API 登記，沒登記的管理員就不能停權或刪除那個帳號、也不能還原；1a 沒有前端，Owner 沒辦法登記來解除。
- **摘要由伺服器算給前端**：前端不用自己雜湊內容，不會算錯；票同時綁那處與那個請求，跨處、跨端點、換內容、換 `X-Agent-ID` 代打的靈魂都重放不了（其他標頭見第 3 點）。
- **帳號之間看「有沒有人登記」、不看目標**：判斷目標的版本擋不住「先做出一個自己登記的管理員」（第 9 點）；Touka 是本機部署，管理員通常只有 Owner 一人，有人登記以後其他管理員先登記不算負擔。PR 2a 改成看「有沒有管理員登記」（第 27 點）：公開註冊的一般帳號登記不能讓所有沒登記的管理員被擋。
- **不用 Google 驗證**：Google 證明不了「剛剛是你本人」（不支援要求重新驗證，自己建的 app 拿不到上次驗證時間）。
- **每道一致性檢查都問「能不能被故意觸發來讓正當操作失敗」**（1b）：方式版本只用在「開始登記到確認」與「票到端點寫入」這兩段，管理員重設改用 `request_id`（不然拿著能用方式的人在你寫請求到重開之間改一次方式組合，重設就套不上）；恢復不綁那一處（有密碼的人能擠掉那一處）；通行密鑰不受暫停、只受每處的記憶體限速（別處的請求不會讓你這處被限速）。
- **通行密鑰不驗 attestation**：要求 `none`，排除不了軟體驗證器謊報使用者驗證；但只有帳號本人（密碼或票）能登記，換來的是任何驗證器都能用。

## 已知限制

- **認證金鑰外洩時擋不住**：拿到金鑰的人能偽造帶某處 `sid` 的卡、沿用那處的驗證時間，也能解開 TOTP 秘密。備份同時收 `.env`（只濾掉 OAuth 的鑰匙）與 users.json，本機 `backups/` 的 zip 沒加密，所以拿到備份就等於拿到這些（經 Touka 下載備份已列入帳號之間的規則）。封存只擋「只外洩 users.json」。保護 `.env` 靠 host-exec 計畫的第 0 步與籠子。
- **能跑程式的管理員擋不住（PR 2a 只擋設定的路）**：PR 2a 讓沒打開的管理員改不了 hook、MCP 設定、技能、設定快照、`debug/execute` 這些入口（第 27 點）；已打開的人、以及隔離外的執行本身（沒隔離的指令、MCP、外掛、受保護位置的專案根）要等 PR 2c 在執行點擋。還沒有任何管理員登記時，這些漏洞照舊存在（決定 1：每個人自己決定要不要開）。
- **`.env` 的其他讀法差異**：值裡的 `$`（compose 的變數代換）、空白加 `#`（compose 當成註解截掉）還收；寫得進去的人已經過了帳號之間的規則，沒有人登記時管理員本來就能直接寫任何鍵，所以不是越權。
- **公開註冊加上「有人登記」**：PR 2a 已解決，觸發條件改看管理員（第 27 點）。
- **有管理員登記之後，其他帳號要先登記才能做事**（第 203 項甲）：多管理員的安裝每位都要登記；沒打開的一般使用者照常聊天、按一般的卡，敏感設定要先打開。沒有管理員登記時，沒登記的管理員照舊能改登記了的一般使用者（管理員本來就能管一般使用者）。偷到沒登記的管理員登入狀態的人，在還沒有管理員登記時能建一個新管理員再登記，之後其他沒登記的管理員就被擋住（他已有管理員權限，只多了拒絕服務）。
- **拿到代理卡的人不受 1 小時限制**：HTTP 上除了首裝卡沒有發代理卡的入口；ToukaIDE 用設定裡的憑證，沒有驗證視窗。代理卡碰不到 `FRESH`。
- **拿人類 token 跑的串流腳本和真人分不出來**：照人類的規則處理。
- **長連線只在連上時檢查**：已連上的 SSE（對話串流、終端串流）過了 24 小時還能繼續看。
- **同一處的竊賊能用掉這處的限速次數**，讓本人在這處暫時驗證不了（換一處或登出所有地方）。
- **第一位管理員打開前就有的東西照常有效**：開發者通道憑證、小幫手配對、command hook、MCP 設定、管理員指定在受保護位置的專案根；PR 2a 只擋新的動作（受保護位置的專案根之後由 PR 2c 管）。
- **會寫東西的 GET 靠盤點**：守衛擋得住「會改東西的方法沒列」，擋不住「GET 但會寫」；目前盤點到的兩個（匯出上下文快照、心跳連線測試）列 `ACTION`。
- **重新觸發中斷的對話會用 Auto 跑**：`POST /heartbeat/retrigger` 是 `ACTION`，會以 Auto 跑自己的對話 1～5 次，不經存檔的升級檢查。2a 只擋「存檔把模式往上切」，隔離外的執行由 PR 2c 在執行點擋；說明與 2b 都不要假設存檔是唯一進 Auto 的路。
- **users.json 不存在時讀成空清單**：閘道會把這段期間的人類卡當成無效、回 401（2026-12-25 起，ADR-0380；以前當代理卡），代理卡的 `FRESH` 當沒人打開。還原與寫入都用原子取代，沒找到能讓檔案短暫消失的路，所以不另外處理。
- **一處同時一張票**：兩個當下驗證的請求同時在等，第二次驗證會蓋掉第一張票；票也可能在後面的檢查（內容格式、端點自己的角色）失敗前就被作廢。只影響使用體驗，PR 2b 的前端一次只開一個視窗、排隊重新驗證。
- **還原只認名稱**：Windows 的 8.3 短檔名（例如 `USERS~1.JSO`）寫的也是 users.json，特製的備份能用它蓋回沒清過的內容。還原只收 `backups/` 清單上的檔案、要登記了的管理員才能做，這裡不另外擋。
- **換認證金鑰**：所有 TOTP 解不開，要用恢復碼重新登記（所以換金鑰列入帳號之間的規則）。
- **帳號層暫停可被拿來鎖人**：偷到一處的人可以讓帳號層一直暫停（每次最長 1 小時）。解法：「登出所有地方」踢掉他（不會清掉帳號層的計數），等暫停結束；或用恢復碼。同一處的竊賊也能用掉這處的恢復嘗試次數；在同一個瀏覽器重新登入會換掉原本那處。
- **時鐘往回跳**：最後用過的時間步會讓 TOTP 一段時間對不上，要等時鐘追上或用恢復碼。
- **連續兩個當下驗證**：同一組碼不能重用，第二個要等下一組碼（最多 30 秒）；通行密鑰沒有這個問題。
- **代理卡**：「type=access、但使用者已被刪」的卡以前最多 1 小時會被當成代理身分；2026-12-25 起一律無效（`classify_bearer`，ADR-0380）。
- **密碼還在處理所有人對話的那條線上算**：`/totp/begin`、`/webauthn/register/begin`、`/recovery` 這幾個端點驗一次密碼約 0.2 秒，這段時間別人的對話會停住。功能還沒開放時不會算（ADR-0380），開放之前要改走 `run_password_retry`。
- **通行密鑰只能從 `localhost` 開**：用 IP 或其他網址開 Touka 時只能用 TOTP（從手機遠端用另寫計畫）。小幫手自己的通行密鑰不做了（[ADR-0353](0353-local-helper-runs-programs.md) PR 3c-2）。
- **還原的後果**：備份之後才登記的手機或通行密鑰變成待確認（12/15 起不再消失），舊的也待確認；恢復碼只留兩邊都有的。還原本人驗證上線前的備份後，已登記的帳號都沒有能用的方式、也沒有恢復碼，要在主機上跑管理員重設，包括執行還原的管理員（網頁幾乎都會擋到重設為止，也不能再從網頁還原）；重設後帳號沒登記，管理員也這樣時「有管理員打開本人驗證」的全系統規則會放寬。帶過來的方式可能是入侵的人加的（名字是他取的），報告提示不認得的要移除。備份之後被刪的帳號會隨還原回來（帶著備份的密碼與登入狀態，`.env` 也蓋回備份的金鑰，舊的續期卡可能又能用），報告列成 `appeared`、不附指令。選錯備份時網頁不能再還原，要先在主機上重設或還原。備份之後換過認證金鑰時，帶過來的 TOTP 解不開，只能移除或重設。用 `--treat-snapshot-unreadable` 還原後，還原前的方式不帶過來，用沒有本人驗證資料的備份時每個帳號（含管理員）都變成沒登記，要用 `step_up_reset --list --all` 逐一看過、需要的用 `--temp-password` 重設。目前留著的退回映像都比本人驗證早。ToukaMemory 的警告在腳本沒設定記錄方式時經 stderr 原樣印出，不轉碼。
- **拿著你裝置的人在你移除它之前能重發恢復碼**（重發只要當下驗證，業界常見做法）；PR 2 在移除畫面提示「重發恢復碼、登出所有地方」。
- **放棄的恢復讓舊方式最多停 10 分鐘**：有密碼＋恢復碼的人做得到，但他本來就能直接完成恢復換掉你的方式。
- **經 Touka 還原與 Proxy 同時寫 users.json**：還原子程序沒有和 Proxy 共用跨行程的鎖，可能互相蓋掉（1a 之前就有），另外處理。
- **退回舊映像**：比 1a 更早的映像讀到新欄位會忽略，下次寫入就丟掉，等於本人驗證被關掉、恢復碼作廢，要重新登記。退回 1a 的映像不認得 `needs_reconfirm`，**待確認的 TOTP 會直接變成能用的**，也看不到通行密鑰（只有通行密鑰的帳號在 1a 會被當成沒登記）；從 1b 退回前先重新確認或移除待確認的方式。還原帶過來、可能是別人加的待確認 TOTP，退回 1b 以前的映像時也會變成能用的：退回前先用 `step_up_reset --list` 看，重設有待確認方式的帳號。

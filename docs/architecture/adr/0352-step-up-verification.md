# ADR-0352：本人驗證（step-up）

- 狀態：🚧 實作中（PR 1a 後端核心；1b 通行密鑰、PR 2 前端與套用）
- 日期：2026-12-09
- 決策者：維護者（總覽板第 191 項回「191 1到7照建議 8丙③④，③④要拿掉…」，第 1 題用 08:09 改過的版本「兩種都做，但是多一個兩個都關掉的選項，讓使用者自己決定要不要開這個功能」，2026-12-09 08:39）
- 相關：[ADR-0334](0334-refresh-session-per-device.md)（每處一張續期卡）、[ADR-0336](0336-logout-here-or-everywhere.md)（只登出這一處、登出所有地方）、[ADR-0337](0337-trust-only-touka-web-pages.md)（`verify_origin`）、[ADR-0239](0239-authorization-gateway-and-execution-broker.md)（授權閘道）、[ADR-0312](0312-local-helper-for-host-files.md)（本機小幫手，之後的本機執行要用本人驗證）
- 影響範圍：ToukaProxy 新 `utils/totp.py`、`utils/step_up_policy.py`、`models/step_up.py`、`services/step_up_service.py`、`routers/step_up.py`（PR 2 才掛）；`models/user.py`（`RefreshSession`、`User.step_up`）、`core/security.py`（`is_persistent`）、`config.py`（`env_file_exists`）、`utils/env_line.py`、`services/setup_service.py`、`services/embedding_service.py`（`apply_switch`）、`services/auth_service.py`（`access_token_principal`、`hash_recovery_code`）、`services/authorization_gateway.py`（`require_fresh_verification`、`acting_user_id`）、`services/user_service.py`、`routers/auth.py`（`get_current_user_session`）、`routers/admin.py`、`routers/system.py`、`routers/setup.py`、`routers/config.py`、`scripts/manage_backup.py`（還原時清除）、`errors.json.example`、`ToukaProxy/pyproject.toml`（明列 `cryptography`）

## 背景

Owner 要讓靈魂在自己的電腦上跑指令（host-exec 計畫，第 191 項）。光憑登入狀態不夠：偷到登入狀態（cookie、access token）的人能做的，和本人一樣多。所以敏感的動作要「本人剛剛驗證過」。Touka 是給所有人用的，Windows、Mac、Linux 都要能驗證；Linux 沒有內建的通行密鑰驗證器。

## 決定（PR 1a）

1. **兩種方式，也可以都關**：驗證碼 App（TOTP，RFC 6238，SHA-1、30 秒、6 位數）與通行密鑰（WebAuthn，PR 1b）。每個帳號可以登記一種或兩種，也可以都不登記（關閉，預設）。關閉的帳號照現在的方式用；之後的本機執行要求帳號打開。
2. **驗證時間存在每處的登入狀態**：`RefreshSession.verified_at`。續期只換 `jti`、不換 session，所以驗證時間保留（不然看畫面也會變成每小時驗證）。重用偵測、登出所有地方、改密碼、停權、被擠掉都會移除 session，驗證時間跟著消失，活不過設定它的那一串續期卡。新登入（包含密碼登入）一律是沒驗證。
3. **當下驗證**（`require_fresh_verification`）：打開了本人驗證的人類，請求要帶 `X-Touka-Step-Up` 單次票。票綁這處（`sid`）與請求摘要：SHA-256（JSON 陣列 `[方法, 路徑, 查詢字串, X-Agent-ID, 內容的 SHA-256]`）。沒有票時回 403 `AUTH_STEP_UP_REQUIRED`，附 `step_up: {level: "fresh", digest}`，摘要由伺服器算好，前端拿去 `/auth/step-up/verify` 換票（120 秒、只能用一次、只存雜湊），再帶票重送。票在端點跑之前就作廢。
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
7. **關閉**：移除最後一個方式要當下驗證，同一次寫入清掉方式、登記中的秘密、恢復碼、每處的驗證時間與票、帳號層暫停，記 `disabled_at`（之後小幫手據此收回租約，PR 3）。
8. **秘密封存**：TOTP 秘密要能讀回來核對，不能雜湊。用 HKDF-SHA256 從認證金鑰（`TOUKA_AUTH_SECRET`）派生金鑰，AES-GCM，每次隨機 96-bit nonce，AAD 是使用者 id，字串帶版本前綴（`v1:`）。解不開一律當失敗（fail closed）。`AuthSecretManager.is_persistent()`：這個行程自己產生的金鑰不算；`.env` 有這個鍵時值要和現在用的相同；有 `.env` 但沒有這個鍵時（環境變數注入）算，分不出是部署設定還是暫時設在 shell 裡；`.env` 不存在或讀不到不算（讀不存在的檔不會出錯、只讀到空的，`config.env_file_exists` 另外確認）。
9. **帳號之間**（`check_global_change`）：有任何人登記了，影響別人或所有人的管理動作，執行的人類（Bearer 的使用者；admin 用 `X-Agent-ID` 代打時仍是 admin 自己）自己也要登記；找不到執行者一律拒絕。沒有人登記時照舊。
   - 管理員對使用者的寫入：`POST /admin/users`、`PATCH`／`DELETE /admin/users/{id}`，在同一次原子寫入裡判斷。只擋「改登記了的人」不夠：沒登記的管理員能建一個新管理員，或替沒登記的人升權、改密碼，再替那個帳號登記，就成了登記了的管理員。
   - 還原（`POST /system/restore/run`）、下載備份（`POST /system/backups/{f}/download`：備份裡有認證金鑰與 users.json，拿到就能偽造登入卡、解開別人的 TOTP）。
   - 寫 `.env`：`/admin/setup/apply` 的每個欄位、`POST /admin/setup/embedding/switch`（換嵌入模型）、`POST /config/env`（那裡存認證金鑰；寫新值或寫空字串都會讓重啟後換金鑰）。寫 `.env` 的地方用 `git grep -n "set_key\|_merge_env_text"` 盤點，其餘只有自己產生的十六進位金鑰（`persist_generated_secret(s)`）、還原，與啟動時 `.env` 不存在才從 `.env.example` 複製（`core/bootstrap.py`）。
   - 寫進 `.env` 的鍵與值（`utils/env_line.py`，三個入口都在請求模型擋、回 422，寫入的函式再擋一次）：`.env` 有兩個讀者，Proxy 的 python-dotenv 與 Docker compose 的 compose-go，讀法不同。不然能在 `dispatch_token` 這類欄位夾帶一行 `TOUKA_AUTH_SECRET=`，繞過上面的判斷。
     - 鍵只收一般的變數名稱。
     - 值不能有 `str.splitlines` 會切的任何字元或 NUL（Unicode 的行分隔在之後重寫 `.env` 時會變成真的換行），也不能以引號開頭（不加引號寫入時，compose-go 讀完那段引號就接著讀下一條設定）；也要寫得成 UTF-8（孤立的代理字元會讓設定頁寫到一半出錯、留下空的 `.env`）。
     - 嵌入模型只收模型名稱（`名稱` 或 `擁有者/名稱`，字母、數字、`.`、`_`、`-`）：換模型用 `set_key` 預設的單引號寫，兩邊對引號裡反斜線的讀法不同。
   - 之後「會影響本機執行的設定」也用 `check_global_change`。原本只擋目標的 `may_manage_user`／`check_may_manage` 已移除。
10. **還原**：還原整份蓋回 users.json，已登出或被撤銷的那處會連同驗證時間一起回來。
    - 還原腳本解出 users.json 時，先在記憶體裡清掉每處的 `verified_at`、`fresh_ticket` 與每個帳號的 `pending_totp`，再原子寫入；磁碟上不會出現沒清過的版本（經 Touka 還原、Owner 在主機上自己還原、中途被中斷都一樣）。名稱大小寫不同、結尾多了句點或空白的也一樣清（大小寫不分、會去掉結尾句點與空白的檔案系統上，寫的就是 users.json）。讀不懂就原樣寫入，欄位型別不對的那一筆略過，都不中斷還原（那時 `.env` 已經蓋回去了；Proxy 讀到壞檔會拒絕）。已有的 users.json 保留原本的權限。腳本不載入 Proxy，欄位名稱由測試核對和 models 一致。
    - 經 Touka 還原時，子程序跑的期間本人驗證一律不能用（記憶體旗標；失敗時清掉，成功會重啟）：當下驗證、驗證與恢復都回 409 `AUTH_STEP_UP_UNAVAILABLE`。
    - 恢復碼與驗證方式被帶回來（例如你已經移除的手機）的重新確認在 PR 1b。
11. **端點**（`/auth/step-up/*`，PR 1a 只有測試掛，PR 2 才加進 `CORE_ROUTERS`）：`GET /status`、`POST /totp/begin`、`POST /totp/confirm`、`POST /verify`、`POST /recovery`、`POST /recovery-codes`、`DELETE /totp`。都要 Bearer 的 access token 而且帶 `sid`；會改東西的先查來源（掛在路由裝飾器的 `dependencies`，排在當下驗證之前：來源不對的請求不會把票作廢）；回傳秘密、憑證、恢復碼或票的回應 `Cache-Control: no-store`；登記、確認、恢復、重發、關閉、驗證失敗都記 `AUDIT` 日誌（不記秘密與碼）。狀態回傳還要等幾秒（`retry_after_sec`），不回計畫寫的絕對時間 `locked_until`（前端不用和伺服器對時鐘）。
12. **錯誤碼**：`AUTH_STEP_UP_REQUIRED`（403）、`AUTH_STEP_UP_FAILED`（403，不用 401，免得前端當成登入過期去續期）、`AUTH_STEP_UP_LOCKED`（429，附 `retry_after`）、`AUTH_STEP_UP_UNAVAILABLE`（409：沒登記、還原中、金鑰不能用來登記或解不開秘密）。

## 為什麼這樣選

- **驗證時間放在 `RefreshSession`、不另開檔**：關閉時要在同一次寫入裡清掉所有處的驗證時間與恢復碼，同一個檔、同一把鎖才做得到（禁令 21）；session 被移除時驗證時間自動消失，不用另外同步。
- **PR 1a 不掛路由**：`/auth/register` 是公開的，掛了以後任何人都能自己註冊、直接打 API 登記，沒登記的管理員就不能停權或刪除那個帳號、也不能還原；1a 沒有前端，Owner 沒辦法登記來解除。
- **摘要由伺服器算給前端**：前端不用自己雜湊內容，不會算錯；票同時綁那處與那個請求，跨處、跨端點、換內容、換 `X-Agent-ID` 代打的靈魂都重放不了（其他標頭見第 3 點）。
- **帳號之間看「有沒有人登記」、不看目標**：判斷目標的版本擋不住「先做出一個自己登記的管理員」（第 9 點）；Touka 是本機部署，管理員通常只有 Owner 一人，有人登記以後其他管理員先登記不算負擔。
- **不用 Google 驗證**：Google 證明不了「剛剛是你本人」（不支援要求重新驗證，自己建的 app 拿不到上次驗證時間）。

## 已知限制

- **認證金鑰外洩時擋不住**：拿到金鑰的人能偽造帶某處 `sid` 的卡、沿用那處的驗證時間，也能解開 TOTP 秘密。備份同時收 `.env`（只濾掉 OAuth 的鑰匙）與 users.json，本機 `backups/` 的 zip 沒加密，所以拿到備份就等於拿到這些（經 Touka 下載備份已列入帳號之間的規則）。封存只擋「只外洩 users.json」。保護 `.env` 靠 host-exec 計畫的第 0 步與籠子。
- **能跑程式的管理員擋不住**：帳號之間的規則擋的是 Touka 介面直接給的路（改帳號、還原、下載備份、寫 `.env`）。管理員還能以 Touka 的權限跑程式、讀到 `.env`：建立或匯入 MCP 伺服器（原生 Windows 上第三方 MCP 直接啟動、有 Touka 的檔案權限）、設定快照匯入 `mcp_servers`／`auth_policies`、終端與靈魂的執行。這些在 PR 2／3／6 處理（見交班），盤點時看的是「能取得或改變認證金鑰、`.env`、users.json，或以 Touka 權限執行程式」的入口。
- **`.env` 的其他讀法差異**：值裡的 `$`（compose 的變數代換）、空白加 `#`（compose 當成註解截掉）還收；寫得進去的人已經過了帳號之間的規則，沒有人登記時管理員本來就能直接寫任何鍵，所以不是越權。
- **公開註冊加上「有人登記」（PR 2 要決定）**：PR 2 掛上路由後，任何人經公開的 `/auth/register` 建一般帳號並登記，所有沒登記的管理員就不能管理帳號、還原、下載備份、寫 `.env`，直到自己登記；那時認證金鑰如果不能用來登記（`is_persistent()` 是 False），能修的 setup 與 `/config/env` 也被擋，只能到主機上處理。PR 2 要決定是否只讓「登記了的管理員」觸發這條規則，或先限制誰能登記。
- **還原只認名稱**：Windows 的 8.3 短檔名（例如 `USERS~1.JSO`）寫的也是 users.json，特製的備份能用它蓋回沒清過的內容。還原只收 `backups/` 清單上的檔案、要登記了的管理員才能做，這裡不另外擋。
- **換認證金鑰**：所有 TOTP 解不開，要用恢復碼重新登記（所以換金鑰列入帳號之間的規則）。
- **帳號層暫停可被拿來鎖人**：偷到一處的人可以讓帳號層一直暫停（每次最長 1 小時）。解法：「登出所有地方」踢掉他（不會清掉帳號層的計數），等暫停結束；或用恢復碼。同一處的竊賊也能用掉這處的恢復嘗試次數；在同一個瀏覽器重新登入會換掉原本那處。
- **時鐘往回跳**：最後用過的時間步會讓 TOTP 一段時間對不上，要等時鐘追上或用恢復碼。
- **連續兩個當下驗證**：同一組碼不能重用，第二個要等下一組碼（最多 30 秒）；通行密鑰（1b）沒有這個問題。
- **代理卡**：既有行為裡「type=access、但使用者已被刪」的卡最多 1 小時會被當成代理身分（`identity_service.verify_token`），本人驗證照代理卡的規則處理；這個既有問題不在這裡修。
- **退回舊映像**：舊程式讀到新欄位會忽略，下次寫入就丟掉，等於本人驗證被關掉、恢復碼作廢，要重新登記。

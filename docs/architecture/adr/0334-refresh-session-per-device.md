# ADR-0334：每個裝置一張續期卡

- 狀態：✅ 已實作
- 日期：2026-11-30
- 決策者：維護者（總覽板第 121 項「全部照建議」：login-refresh 一頁計畫 PR 2，DEV-B 加一次對抗式複審；修訂：總覽板第 125 項「全部照建議」，session-revoke PR A）
- 相關：[ADR-0295](0295-real-e2e-verification.md)（實際驗證決定 4 的理由已改，見那份的補記）、[ADR-0297](0297-proxy-switch-credentials.md)（換後端要登出：這處的卡還有效時撤銷全部，修訂 4）、[ADR-0144](0144-auth-seam-hardening.md)（改密碼撤銷既有卡）、[ADR-0336](0336-logout-here-or-everywhere.md)（登出分成只登出這裡與登出所有地方；修訂決定 1、2、4 與修訂 1、4）、`SECURITY.md` P13（jti 重用偵測）、P30（多分頁寬限）、P3（水位閘）、DA23（停權）
- 修訂（2026-12-25，[ADR-0380](0380-sign-in-limits-and-password-work.md)）：續期的次數照登入的那一處算，15 分鐘 100 次，不再和同一個網路的人共用；同一處換過卡次數接著算，沒帶卡或卡是壞的回 401、不計次。沒有改到就不重寫 `users.json`。
- 影響範圍：`ToukaProxy/src/models/user.py`（`RefreshSession`、`User.refresh_sessions`、`User.legacy_converted_at`、`latest_refresh_exp`、`UserOut` 驗證器）、`services/auth_service.py`（登入、續期、`revoke_all_sessions`、`logout_with_refresh_token`）、`services/user_service.py`（改密碼、管理員改密碼與停權、刪帳號）、`routers/auth.py`（登出）、`routers/heartbeat.py`（守衛 B）、`tests/unit/test_refresh_sessions.py`、`tests/unit/test_session_revoke_security.py`、`ToukaChat/e2e-real/refresh-sessions.spec.ts`、`tests/lint/complexity_baseline.json`

## 背景

每個帳號只在 `users.json` 記一張合法續期卡的 jti（P13）。在 B 處登入或續期會換掉這個 jti，A 處手上那張就過期；A 重新整理時拿過期的卡去換，被當成卡被偷（重用），整個帳號的卡一起作廢、兩邊都登出。同一個帳號在兩個瀏覽器（之後還有手機）登入就會互踢。P30 的寬限也有一個舊問題：寬限內每個請求都換一張新卡、寫回同一個欄位，回應先後順序可能讓最後寫進 cookie 的卡不是伺服器記的那張，下次續期被判成重用。

## 決定

1. **每處一筆 `RefreshSession`**（`sid`、`jti`、`previous_jti`、`rotated_at`、`exp`、`created_at`、`last_used_at`、`legacy_jti`）。登入建一筆（`sid` 是 uuid4），refresh token 帶 `sid`；access token 不變、不帶 `sid`（ADR-0336 起 access token 也帶 `sid`）。
2. **上限 10 處**（`MAX_REFRESH_SESSIONS`）：登入時先清掉過期的，超過時在既有的裡面移除 `last_used_at` 最舊的；新的一定留下（時鐘往回跳也一樣）。被擠掉的那處手上的 access token 照舊最多活 1 小時（ADR-0336 起立刻失效）。
2a. **同一個瀏覽器重新登入換掉原本那筆**：`/auth/login` 把請求帶著的 refresh cookie 交給 `authenticate_user`，簽章對、是同一個使用者而且有 `sid` 時，那筆 session 在同一次寫入裡換成新的（一個瀏覽器一張卡；被複製走的那張只回無效）。cookie 讀不出來或是別的使用者的，照常多加一處。
3. **續期判斷順序照舊**：簽章與 type → 停權（DA23）→ 水位閘（P3）→ 重用判定。
   - 有 `sid`：`sid` 不是字串、找不到這筆（被擠掉、過期被清、已撤銷）→ `AUTH_INVALID_TOKEN`，不算重用。找到時只看這一筆：jti 對上就輪替，但上一次輪替後 30 秒內不再輪替、改發同一張（這處的請求都拿同一張卡，上一張的寬限保留整整 30 秒，晚到的請求或回應不會因為中間又換了一次卡被判成重用）；是上一張而且在 30 秒寬限內 → 改發這處**目前的**卡（沿用 jti 與 exp，不更新 `rotated_at`，寬限不會被拉長，修 P30 的先後順序問題）；其他 → 重用。
   - 沒有 `sid`（升級前的舊卡）：先找 `legacy_jti` 等於這張 jti 的那筆，從它的 `created_at` 算 30 秒內走寬限（發那筆目前的卡），超過算重用；找不到而帳號已轉換過（`legacy_converted_at` 有值）→ 重用；還沒轉換過 → 舊規則（舊欄位的 jti 對上就轉換成新的一筆、記 `legacy_jti`、設 `legacy_converted_at`、清掉舊欄位；不符算重用）。
4. **撤銷全部的情形照舊**：重用、登出與換後端（ADR-0336 起是「登出所有地方」與換後端；「登出」只登出這一處）、自己改密碼、管理員改密碼、刪帳號，都清空所有 session 與舊欄位。停權照舊只在停權期間擋下續期，不清 session；解除停權後所有裝置（含偷到的卡）恢復。（2026-11-30 修訂：停權與解除停權也撤銷全部，登出要驗卡，見下方「修訂」。）
5. **最晚到期時間只有一個算法**：`models/user.py` 的 `latest_refresh_exp(sessions, legacy_exp)`。心跳守衛 B 用 `User.latest_refresh_exp()`；`UserOut.refresh_token_exp`（`/auth/me`、`/admin/users`）由 `UserOut` 的 before 驗證器算（FastAPI 讀 `User` 的屬性驗成 `UserOut`，不會呼叫 `User` 的方法）。session 不進 API 回應、日誌與個資匯出（`_sanitize_user` 是白名單）。

## 代價與限制

- **別處登入不再讓偷到的卡失效**：以前只要在別處登入，被偷的卡就過期。現在卡被偷、而原本那處一直沒再用時，偷到的卡可以一直續用，直到按「登出所有地方」（ADR-0336 起「登出」只登出那一處）、改密碼（自己改或管理員重設），或被停權（修訂後停權與解除停權都撤銷全部）。原本那處拿舊卡續期（超過 30 秒寬限）會被認出來、全部作廢（照舊）；在原本那處重新登入會換掉那處的卡，偷到的副本跟著失效；清掉瀏覽器資料後再登入、或那處手上還是沒轉換的升級前舊卡時則不會。這是業界常見的取捨。
- 偵測可能晚一輪：攻擊者換卡後 30 秒內原本那處回來，兩邊拿到同一張卡（寬限），要等之後一邊換卡、另一邊超過 30 秒才回來時才認得出。
- 判定重用時設水位（修訂），攻擊者手上的 access token 立刻失效。只剩同一秒的邊界：攻擊者的續期和重用判定或登出落在同一秒、而且排在前面時，拿到的 access 的 iat 等於水位（同秒放行），最多還能用 1 小時（ADR-0336 起 access token 帶 sid，判定重用時 session 已清空，這張也立刻失效；只剩升級前沒有 sid 的）。
- 升級前就被另一處擠掉的舊卡，每一處在升級後第一次續期時都會被判成重用、全部登出一次（舊卡在它自己 30 天效期內都可能觸發，要在那一處重新登入才會停）。要減少：升級後先在任一處按一次登出（ADR-0336 起是「登出所有地方」；第一個打開的那處仍可能先觸發一次，重新登入後再按），再到每處重新登入；登出設了水位，之後舊卡只會被水位閘擋成無效。（修訂後：判定重用時就設水位，所以只有第一處會觸發一次全部登出，之後其他處的舊卡只回無效；拿升級前被擠掉的舊卡按登出不算現存的一處，不會設水位。）
- 升級那一刻剛好有 30 秒內的並行續期：舊欄位的寬限不會帶過來，晚到的那個請求只回無效，已轉換之後才到的會被判成重用。
- （原本：登出照舊登出所有地方，「只登出這一處」另外排。）ADR-0336 起「登出」只登出這一處，另有「登出所有地方」。
- **退回舊映像**：舊版一啟動（`ensure_admin_user` 整份寫回）就丟掉 `refresh_sessions` 與 `legacy_converted_at`。升級後登入或轉換過的使用者都要重新登入；其中升級前的舊卡還沒轉換的，那人的新卡在舊版會被判成重用、連舊卡一起作廢。舊欄位已清掉的擁有者，心跳會擋到重新登入為止。再升級回來時，退回前發的新卡全部失效，要再登入一次。

## 之後另排（對抗式複審找到、和改前行為相同）

- 原本列的三項（停權時撤銷全部、判定重用時設水位、登出驗卡）已在 2026-11-30 session-revoke PR A 做完，見「修訂」。「只登出這一處」已在 session-revoke PR B 做完（ADR-0336）。
- session-revoke PR A 的審查找到、改前就有的（候選）：SNS 機器人收到外人訊息時不查擁有者停權（`sns_gateway.on_event`）；已經在跑的多脈衝之間不再查擁有者；心跳守衛 B 只看第一位擁有者，共同擁有時改成「任一位有效擁有者」要另外決定；兩位管理員同時編輯同一個人時，舊表單整份送出會把剛改的停權狀態改回去（前端只送改過的欄位，或後端加原狀態前置條件）。

## 修訂（2026-11-30，session-revoke PR A）

1. **重用、停權、登出的撤銷全部只有一個入口**：`auth_service.py` 的 `revoke_all_sessions(user, now_sec)` 清空 session 與舊欄位，並設 `tokens_revoked_at`（只往後移，時鐘往回跳也不放寬）。改密碼（自己改、管理員重設）與刪帳號照舊各自清 session，改密碼設 `password_changed_at`。`AuthService.revoke_user_tokens` 刪除。（ADR-0336 起「登出」只拿掉這一處的那一筆、不設水位；「登出所有地方」走 `revoke_all_sessions`。）
2. **停權與解除停權都撤銷全部**：`admin_update_user` 裡 `is_active` 改變時呼叫 `revoke_all_sessions`。解除停權後，之前被偷的卡與 1 小時內的 access token 都不會復活；升級前就停權、session 還留著的帳號在解除時一樣清掉。只改其他欄位（含存檔時 `status` 沒變）不撤銷。登入在鎖內再查一次 `is_active` 與水位：登入和停權同時發生時不留 session；水位在這次登入的時間之後（時鐘曾經快過頭，或撤銷落在取時間與取鎖之間）也作廢，不發一出生就失效的卡、不留永遠用不了的 session（都回 `AUTH_INVALID_CREDENTIALS`，和密碼快照不符相同；水位超前另記一筆 warning）。心跳守衛 B 另查 `owner.is_active`，停權中的擁有者不再被叫醒（原因記成 `owner_login_expired`，日誌分開寫停權與過期）。代價：解除停權後那個人要重新登入，他的靈魂要等他重新登入才恢復自動心跳。範圍：守衛 B 只擋新的喚醒，已經在跑的多脈衝會跑完；守衛只看 `users.json` 裡第一位擁有者（共同擁有時不一定是被停權的那位）；SNS 機器人收到外人訊息時不查擁有者停權（改前就是這樣，見「之後另排」）。
3. **判定重用時設水位**：攻擊者的 access token 立刻失效；殘留的升級前舊卡（簽發於水位前）之後只回無效，不再每拿一次就全部撤銷。
4. **登出要驗卡**：`AuthService.logout_with_refresh_token` 只在卡是帳號裡現存的一處時撤銷全部——過得了水位，而且有 `sid` 的要是字串、還在 `refresh_sessions`；沒有 `sid` 的要對得上轉換過那筆的 `legacy_jti`，或還沒轉換、沒過期的舊欄位（改密碼只清 `refresh_token_exp`，那張舊卡不算）。作廢的舊卡（那一處重新登入、被擠掉或已登出、簽發於水位前、讀不出來或已到期）什麼都不做。停權不擋登出。端點處理完成時不論有沒有撤銷都清 cookie，回 `LogoutResult`（`message`、`revoked`）；讀寫 `users.json` 失敗時回錯誤、cookie 不清（改前也一樣）。接受的限制：同一處被換掉的舊副本（`sid` 還在）仍能觸發登出，和拿去續期被判重用的結果相同；這處的 session 已被 10 處上限擠掉時，在這處按登出或換後端只回 `revoked: false`，其他處照樣登入著（改前會撤銷全部；PR A 的前端不看 `revoked`，PR B 處理）。（ADR-0336：兩種登出共用這套驗卡規則（`_live_place`）；被擠掉的那處 access token 帶 `sid`、立刻失效，那處會回登入頁；按「登出所有地方」得到 `revoked: false` 時畫面提示沒能登出其他地方。）
4a. **時鐘曾經快過頭的代價**：水位只往後移，所以伺服器時鐘快過頭時寫下的水位（有人登出、被判重用或被停權），校時後會讓這個帳號登入不了，直到真實時間追上；改密碼也沒用（水位取兩者較大值）。改前登出會把水位覆寫成現在，等於意外的自癒，現在沒有。使用者看到的是登入畫面顯示帳號或密碼錯誤，重試會計入登入次數限制（2026-12-25 起是同一個來源對這個信箱 10 次、同一個來源全部加起來 50 次，ADR-0380；本機 Docker 的所有人算同一個來源），所以容易誤以為密碼錯；真正原因看日誌的 warning（水位在這次登入的時間之後）。復原：等時間追上，或由 Owner 手動把 `users.json` 裡那個人的 `tokens_revoked_at`，以及同樣超前的 `password_changed_at`，改成現在或更早。不放寬 `max`：放寬會讓舊卡在時鐘往回跳時復活。
5. 驗證：`tests/unit/test_session_revoke_security.py`（停權與解除停權、升級前就停權的帳號、只改其他欄位、登入與停權同時發生、重用設水位與殘留舊卡、同秒重新登入、水位不往回、登出的各種有效與作廢卡、端點回應與 cookie、`LogoutResult` 合約、心跳擋停權的擁有者）。審查後補：水位超前時登入作廢、帳號轉換後拿另一張沒有 sid 的舊卡登出不算、心跳日誌寫停權。既有測試改用 `logout_with_refresh_token`：`test_auth_logout`、`test_auth_seam_hardening_p3`、`test_refresh_sessions`；`test_user_service_concurrency` 檢查舊快照的那條改用改名字（停權現在會刻意撤銷）；`test_suspension_enforcement_security` 續期那條改成直接改檔停權，單獨驗續期時的停權檢查。

## 驗證

- `tests/unit/test_refresh_sessions.py`：兩處各自續期、寬限內拿到同一張卡且不拉長寬限、回應先後順序不影響、重用撤銷全部（含舊欄位）、登出／改密碼／管理員改密碼／刪帳號、舊卡轉換與寬限與重用、攻擊者先轉換、轉換前舊規則的重用連 session 一起清、第 11 處擠掉最久沒用的且只回無效、登入清掉過期的、`sid` 不是字串或不存在、停權先於重用、最晚到期時間、心跳、`/auth/me` 與 `/admin/users` 的 `refresh_token_exp`、回應與匯出不帶 session。
- 對抗式複審後補：30 秒內不再換卡（晚到的新舊卡都不算重用）、同一秒第 11 處與時鐘往回跳時新的留下、同一個瀏覽器重新登入換掉原本那筆（服務與端點）、別的使用者的 cookie 不動、讀不出來的 cookie 照常加一處、舊寬限內的上一張舊卡只回無效、沒有新欄位的舊 `users.json` 讀進來能轉換並寫回、只有舊欄位的使用者 `/auth/me`。
- 既有測試改成看 `latest_refresh_exp()`：`test_auth_service`、`test_refresh_token_grace_period`、`test_password_change_safety`、`test_sec_batch_gamma`、`test_auth_logout`；`test_h1_h2_h6_security` 的假使用者補上 session 欄位的預設值；`test_auth_seam_hardening_p3` 兩條登出與登入作廢的斷言改看 session（原本變成永遠成立）。
- 實際驗證 `e2e-real/refresh-sessions.spec.ts`：兩個瀏覽器環境登入同一帳號，各自重新整理、輪流續期都還在登入狀態。
- 複雜度：`AuthService.refresh_access_token` 拆成幾個小函式後降到 15 以下，從基準移除。

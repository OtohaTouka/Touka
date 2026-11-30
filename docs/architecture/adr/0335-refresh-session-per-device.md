# ADR-0335：每個裝置一張續期卡

- 狀態：✅ 已實作
- 日期：2026-11-30
- 決策者：維護者（總覽板第 121 項「全部照建議」：login-refresh 一頁計畫 PR 2，DEV-B 加一次對抗式複審）
- 相關：[ADR-0297](0297-proxy-switch-credentials.md)（換後端要登出，照舊撤銷全部）、[ADR-0144](0144-auth-seam-hardening.md)（改密碼撤銷既有卡）、`SECURITY.md` P13（jti 重用偵測）、P30（多分頁寬限）、P3（水位閘）、DA23（停權）
- 影響範圍：`ToukaProxy/src/models/user.py`（`RefreshSession`、`User.refresh_sessions`、`User.legacy_converted_at`、`latest_refresh_exp`、`UserOut` 驗證器）、`services/auth_service.py`（登入、續期、`revoke_user_tokens`）、`services/user_service.py`（改密碼、管理員改密碼、刪帳號）、`routers/heartbeat.py`（守衛 B）、`tests/unit/test_refresh_sessions.py`、`ToukaChat/e2e-real/refresh-sessions.spec.ts`、`tests/lint/complexity_baseline.json`

## 背景

每個帳號只在 `users.json` 記一張合法續期卡的 jti（P13）。在 B 處登入或續期會換掉這個 jti，A 處手上那張就過期；A 重新整理時拿過期的卡去換，被當成卡被偷（重用），整個帳號的卡一起作廢、兩邊都登出。同一個帳號在兩個瀏覽器（之後還有手機）登入就會互踢。P30 的寬限也有一個舊問題：寬限內每個請求都換一張新卡、寫回同一個欄位，回應先後順序可能讓最後寫進 cookie 的卡不是伺服器記的那張，下次續期被判成重用。

## 決定

1. **每處一筆 `RefreshSession`**（`sid`、`jti`、`previous_jti`、`rotated_at`、`exp`、`created_at`、`last_used_at`、`legacy_jti`）。登入建一筆（`sid` 是 uuid4），refresh token 帶 `sid`；access token 不變、不帶 `sid`。
2. **上限 10 處**（`MAX_REFRESH_SESSIONS`）：登入時先清掉過期的，超過時移除 `last_used_at` 最舊的。被擠掉的那處手上的 access token 照舊最多活 1 小時。
3. **續期判斷順序照舊**：簽章與 type → 停權（DA23）→ 水位閘（P3）→ 重用判定。
   - 有 `sid`：`sid` 不是字串、找不到這筆（被擠掉、過期被清、已撤銷）→ `AUTH_INVALID_TOKEN`，不算重用。找到時只看這一筆：jti 對上就輪替；是上一張而且在 30 秒寬限內 → 改發這處**目前的**卡（沿用 jti 與 exp，不更新 `rotated_at`，寬限不會被拉長，修 P30 的先後順序問題）；其他 → 重用。
   - 沒有 `sid`（升級前的舊卡）：先找 `legacy_jti` 等於這張 jti 的那筆，從它的 `created_at` 算 30 秒內走寬限（發那筆目前的卡），超過算重用；找不到而帳號已轉換過（`legacy_converted_at` 有值）→ 重用；還沒轉換過 → 舊規則（舊欄位的 jti 對上就轉換成新的一筆、記 `legacy_jti`、設 `legacy_converted_at`、清掉舊欄位；不符算重用）。
4. **撤銷全部的情形照舊**：重用、登出與換後端（`revoke_user_tokens`）、自己改密碼、管理員改密碼、刪帳號，都清空所有 session 與舊欄位。停權照舊在續期時擋下。
5. **最晚到期時間只有一個算法**：`models/user.py` 的 `latest_refresh_exp(sessions, legacy_exp)`。心跳守衛 B 用 `User.latest_refresh_exp()`；`UserOut.refresh_token_exp`（`/auth/me`、`/admin/users`）由 `UserOut` 的 before 驗證器算（FastAPI 讀 `User` 的屬性驗成 `UserOut`，不會呼叫 `User` 的方法）。session 不進 API 回應、日誌與個資匯出（`_sanitize_user` 是白名單）。

## 代價與限制

- **別處登入不再讓偷到的卡失效**：以前只要在別處登入，被偷的卡就過期。現在卡被偷、而原本那處一直沒再用時，偷到的卡可以一直續用，直到按登出（登出所有地方）、改密碼或管理員停權。原本那處只要再用一次，就會被認出來、全部作廢（照舊）。這是業界常見的取捨。
- 升級前就被另一處擠掉的舊卡，升級後第一次續期仍會被判成重用、全部登出一次；重新登入後不再互踢。
- 升級那一刻剛好有 30 秒內的並行續期：舊欄位的寬限不會帶過來，晚到的那個請求只回無效，已轉換之後才到的會被判成重用。一秒內連換兩次卡又有延遲請求帶最舊那張，仍會被判成重用（既有限制）。
- 登出照舊登出所有地方；「只登出這一處」另外排。
- **退回舊映像**：舊版讀 `users.json` 時不認得 `refresh_sessions`，下次寫入就丟掉。轉換過的使用者要重新登入；擁有者重新登入前，心跳守衛 B 會擋下排程。

## 驗證

- `tests/unit/test_refresh_sessions.py`：兩處各自續期、寬限內拿到同一張卡且不拉長寬限、回應先後順序不影響、重用撤銷全部（含舊欄位）、登出／改密碼／管理員改密碼／刪帳號、舊卡轉換與寬限與重用、攻擊者先轉換、轉換前舊規則的重用連 session 一起清、第 11 處擠掉最久沒用的且只回無效、登入清掉過期的、`sid` 不是字串或不存在、停權先於重用、最晚到期時間、心跳、`/auth/me` 與 `/admin/users` 的 `refresh_token_exp`、回應與匯出不帶 session。
- 既有測試改成看 `latest_refresh_exp()`：`test_auth_service`、`test_refresh_token_grace_period`、`test_password_change_safety`、`test_sec_batch_gamma`、`test_auth_logout`；`test_h1_h2_h6_security` 的假使用者補上 session 欄位的預設值。
- 實際驗證 `e2e-real/refresh-sessions.spec.ts`：兩個瀏覽器環境登入同一帳號，各自重新整理、輪流續期都還在登入狀態。
- 複雜度：`AuthService.refresh_access_token` 拆成幾個小函式後降到 15 以下，從基準移除。

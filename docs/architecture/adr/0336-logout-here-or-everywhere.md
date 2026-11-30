# ADR-0336：登出分成「只登出這裡」與「登出所有地方」

- 狀態：✅ 已實作
- 日期：2026-11-30
- 決策者：維護者（總覽板第 125 項「全部照建議」：session-revoke 一頁計畫第 2.1 版 PR B；甲：「登出」只登出這個瀏覽器，選單加「登出所有地方」，兩個都要按兩下；換後端照舊登出舊後端的所有地方）
- 相關：[ADR-0334](0334-refresh-session-per-device.md)（每個裝置一張續期卡；本 ADR 修訂它的決定 1、2、4 與修訂 1、4，已回指）、[ADR-0297](0297-proxy-switch-credentials.md)（換後端要登出，決定 4 已回指）、`SECURITY.md` P13
- 影響範圍：`ToukaProxy/src/services/auth_service.py`（`_live_place`、`_log_out_place`、`_clear_legacy_fields`、`_token_pair` 的 access `sid`、`access_token_is_stale`、`logout_with_refresh_token(everywhere=...)`）、`routers/auth.py`（`/auth/logout`、`/auth/logout/all`）、`scripts/endpoint_auth_allowlist.py`（註解）、`ToukaChat/src/lib/connections.ts`（`logoutTouka` 的 `scope`、`logoutEverywhereTouka`）、`contexts/AuthContext.tsx`（`logoutEverywhere`、換網址）、`hooks/settings/useConnectionSettings.ts`（換網址）、`components/sidebar/left/NavigationArea.tsx`（選單第二個登出）、兩語翻譯、`openapi.json`、`src/types/api.ts`

## 背景

ADR-0334 讓每個瀏覽器、每台裝置各有一張續期卡，但「登出」照舊登出這個帳號所有地方：在手機按登出，電腦也跟著要重新登入。另外 access token 不帶 `sid`，只認水位；只登出一處又不設水位的話，那一處手上的 access token 還能用到 1 小時。被 10 處上限擠掉的那處也一樣（ADR-0334 決定 2 接受的限制）。

## 決定

1. **兩個端點**：`POST /auth/logout` 只登出這一處——拿掉這張卡對應的那一筆 session（升級前還沒轉換的舊卡就清舊欄位），不設水位；`POST /auth/logout/all` 登出所有地方——`revoke_all_sessions` 清空所有 session 並設水位（照舊）。兩個都憑 refresh cookie、都只認帳號裡現存那一處的卡（`_live_place`，規則照 ADR-0334 修訂 4），作廢的卡什麼都不做；都回 `LogoutResult`（`revoked` 說有沒有真的登出），處理完成時都清 cookie。兩個都 `/v1` 對等，在公開白名單（`/auth/logout` 前綴涵蓋 `/auth/logout/all`）。
2. **access token 帶 `sid`**：登入與續期發的 access token 多一個 `sid`，和那一處的續期卡相同。`access_token_is_stale` 先看 `sid`：有 `sid`，但不是字串或已不在 `refresh_sessions` 裡，就當作失效（401）。所以只登出這一處時，那一處的 access token 立刻失效；被 10 處上限擠掉的那處也是。沒有 `sid` 的 access token（升級前發的，最多 1 小時；或不是登入卡的權杖）照舊只看水位。`sid` 在登入與續期回應的 access token 裡、前端看得到，但它本身不能拿來做任何事：登出要靠簽過章的續期卡（HttpOnly cookie）。其他權杖不要用 `sid` 這個欄位名，否則會被當成失效的登入卡。
3. **前端的兩種登出**：側欄底部選單有「登出」與「登出所有地方」，各自要按兩下（第一下顯示確認、不關選單、3 秒後恢復；按另一種就改等那一種）。
   - 「登出」照舊：一律清本機的卡、回登入頁，後端失敗只記錄。
   - 「登出所有地方」（`logoutEverywhereTouka`，最多等 10 秒）：後端回 `revoked: true` 才算成功，清卡、回登入頁、不跳提示；回 `revoked: false`（這個瀏覽器的登入本來就已失效）也清卡、回登入頁，但提示「沒辦法替你登出其他地方，請重新登入後再按一次，或改密碼」；後端錯誤、回應看不懂、連不上算失敗，送出後逾時或被中止算不確定，這兩種都留在原畫面、卡不清，提示其他地方可能還登入著、可以再按或改密碼。送出中重新登入或換了後端時，不動之後的新狀態。送出中再按兩下不重送。
4. **換後端照舊登出舊後端的所有地方**（ADR-0297 決定 4）：設定頁的切換流程與 `AuthContext` 的換網址都改打 `/auth/logout/all`。舊版後端沒有這個端點（404）時改打 `/auth/logout`，舊版的登出就是登出所有地方。換後端時不看結果，照舊不讓登出卡住切換。
5. **心跳**：心跳守衛 B 看擁有者所有裝置裡最晚的到期時間（ADR-0334 決定 5），所以只登出一處時，擁有者在別處還登入著，他的靈魂照常被叫醒；登出最後一處或登出所有地方之後才停，和改前一樣。

## 代價與限制

- **「登出」不再讓偷到的卡失效**：擔心卡被偷時要按「登出所有地方」或改密碼（`SECURITY.md` P13、`docs/rules/proxy.md` 都寫明）。
- 「登出所有地方」逾時或被中止時，後端可能已經處理完；畫面留著，再按一次時這處的卡已失效，會得到「這個瀏覽器的登入已經失效」的提示並回登入頁。
- 和 `/auth/logout` 一樣不驗 Origin：refresh cookie 是 SameSite=Lax，別的網站送不出這個 cookie；同一台電腦其他埠的網頁（同站）可以讓人被登出所有地方，只是被迫登出，拿不到東西。
- 新前端接舊後端（設定頁指到還沒更新的遠端後端）時：「登出」打到舊版的 `/auth/logout`，會登出所有地方；「登出所有地方」得到 404，算失敗、提示沒有成功。
- 升級前發的 access token 不帶 `sid`，升級後最多 1 小時內只登出一處時，那一處的這張還能用到到期（只限升級當下已登入的那一小時）。
- 退回 PR A 的映像：access token 多出的 `sid` 會被忽略，資料格式沒變，不用重新登入；「只登出這一處」退回成登出所有地方。

## 驗證

- `tests/unit/test_session_revoke_security.py` 的 PR B 一節：access token 帶那一處的 `sid`；只登出這一處只移除那一筆、那一處的 access token 立刻失效、別處還能續期；作廢的卡什麼都不做；升級前還沒轉換與已轉換的舊卡；`sid` 不是字串或不存在的 access token 失效、沒有 `sid` 的只看水位；端點：只登出這裡之後另一個瀏覽器的 `/v1/auth/me` 還是 200、登出所有地方之後是 401；作廢的卡打 `/auth/logout/all` 不撤銷；兩個端點 `/v1` 對等與 `LogoutResult` 合約。既有測試改用 `everywhere=True`（`test_auth_logout`、`test_auth_seam_hardening_p3`、`test_refresh_sessions`），`test_refresh_sessions` 改驗 access 的 `sid`，`test_hook_config_change_security` 的非設定端點名單加 `auth.logout_all`。
- 前端：`connections.logout-scope.security.test.ts`（兩種範圍、404 改打舊登出、其他錯誤不改打、四種結果與卡留不留、10 秒上限、送出中重新登入或換後端）、`AuthContext.logout-everywhere.test.tsx`（成功與失效回登入頁、失敗與不確定留在原畫面、送出中重新登入不動新的卡）、`NavigationArea.test.tsx`（兩種登出各按兩下、互換確認對象、3 秒重算、各結果的提示、送出中不重送）、`AuthContext.proxy-switch.security.test.tsx`（換網址改打 `/auth/logout/all`）。改動前的程式讓這些新測試失敗，改完全部通過。
- 實際驗證 `e2e-real/refresh-sessions.spec.ts`：選單的「登出」只登出這個瀏覽器、另一個瀏覽器重新整理還在登入狀態；用專用帳號按「登出所有地方」，另一個瀏覽器重新整理回登入頁。`sidebar-menu.spec.ts` 的選單項目多一個「登出所有地方」。

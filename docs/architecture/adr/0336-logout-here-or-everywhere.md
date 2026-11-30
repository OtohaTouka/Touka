# ADR-0336：登出分成「只登出這裡」與「登出所有地方」

- 狀態：✅ 已實作
- 日期：2026-11-30
- 決策者：維護者（總覽板第 125 項「全部照建議」：session-revoke 一頁計畫第 2.1 版 PR B；甲：「登出」只登出這個瀏覽器，選單加「登出所有地方」，兩個都要按兩下；換後端照舊登出舊後端的所有地方）
- 相關：[ADR-0334](0334-refresh-session-per-device.md)（每個裝置一張續期卡；本 ADR 修訂它的決定 1、2、4 與修訂 1、4，已回指）、[ADR-0297](0297-proxy-switch-credentials.md)（換後端要登出，決定 4 已回指；決定 8：提示元件隨登出卸載，結果放登入頁）、[ADR-0160](0160-auth-seam-hardening-p3.md)（§2 登出撤銷完整，已回指）、`SECURITY.md` P13
- 影響範圍：`ToukaProxy/src/services/auth_service.py`（`_live_place`、`_log_out_place`、`_clear_legacy_fields`、`_token_pair` 的 access `sid`、`access_token_is_stale`、`logout_with_refresh_token(everywhere=...)`）、`routers/auth.py`（`/auth/logout`、`/auth/logout/all`）、`scripts/endpoint_auth_allowlist.py`（註解）、`services/identity_service.py`（拒絕失效登入卡的日誌）、`ToukaChat/src/lib/connections.ts`（`logoutTouka` 的 `scope`、`logoutEverywhereTouka`）、`lib/types.ts`（`LogoutResult` 別名）、`contexts/AuthContext.tsx`（`logoutEverywhere`、`logoutNotice`、換網址）、`app/login/page.tsx`（登入頁顯示結果）、`hooks/settings/useConnectionSettings.ts`（換網址）、`components/sidebar/left/NavigationArea.tsx`（選單第二個登出）、兩語翻譯、`openapi.json`、`src/types/api.ts`

## 背景

ADR-0334 讓每個瀏覽器、每台裝置各有一張續期卡，但「登出」照舊登出這個帳號所有地方：在手機按登出，電腦也跟著要重新登入。另外 access token 不帶 `sid`，只認水位；只登出一處又不設水位的話，那一處手上的 access token 還能用到 1 小時。被 10 處上限擠掉的那處也一樣（ADR-0334 決定 2 接受的限制）。

## 決定

1. **兩個端點**：`POST /auth/logout` 只登出這一處——拿掉這張卡對應的那一筆 session（升級前還沒轉換的舊卡就清舊欄位），不設水位；`POST /auth/logout/all` 登出所有地方——`revoke_all_sessions` 清空所有 session 並設水位（照舊）。兩個都憑 refresh cookie、都只認帳號裡現存那一處的卡（`_live_place`，規則照 ADR-0334 修訂 4），作廢的卡什麼都不做；都回 `LogoutResult`（`revoked` 說有沒有真的登出），處理完成時都清 cookie。兩個都 `/v1` 對等，在公開白名單（`/auth/logout` 前綴涵蓋 `/auth/logout/all`）。
2. **access token 帶 `sid`**：登入與續期發的 access token 多一個 `sid`，和那一處的續期卡相同。`access_token_is_stale` 先看 `sid`：有 `sid`，但不是字串或已不在 `refresh_sessions` 裡，就當作失效（401）。所以只登出這一處時，那一處的 access token 立刻失效；被 10 處上限擠掉的那處也是。沒有 `sid` 的 access token（升級前發的，最多 1 小時；或不是登入卡的權杖）照舊只看水位。`sid` 在登入與續期回應的 access token 裡、前端看得到，但它本身不能拿來做任何事：登出要靠簽過章的續期卡（HttpOnly cookie）。其他權杖不要用 `sid` 這個欄位名，否則會被當成失效的登入卡。
3. **前端的兩種登出**：側欄底部選單有「登出」（確認字樣「確認登出這個瀏覽器？」）與「登出所有地方」，各自要按兩下（第一下顯示確認、不關選單、3 秒後恢復；按另一種就改等那一種）。
   - 「登出」照舊：一律清本機的卡、回登入頁，後端失敗只記錄。
   - 「登出所有地方」（`logoutEverywhereTouka`，最多等 10 秒，回結果與這次有沒有清卡）：後端回 `revoked: true` 才算成功；回 `revoked: false` 表示這個瀏覽器的登入在按下之前就已失效，後端認不出是誰。這兩種清卡、回登入頁。回登入頁時 `AuthGuard` 會卸載整棵樹（含 Toaster），提示會消失（ADR-0297 決定 8），所以結果放在 `AuthContext.logoutNotice`，由登入頁顯示：成功時「已登出所有地方。」；失效時說「沒辦法確認其他地方有沒有登出，請重新登入後再按一次，或改密碼」。登入成功、按「登出」、登入逾期或換後端時清掉（登入失敗時留著，說明正是叫人重新登入再按一次）。
   - 後端錯誤、回應看不懂、連不上算失敗；送出後逾時或被中止（含收到狀態碼後讀內容時才逾時）算不確定。這兩種留在原畫面、卡不清，用提示說其他地方可能還登入著、可以再按或改密碼。
   - 送出中兩種登出都不動，那一項顯示「正在登出所有地方…」。只有這次真的清了卡才跟進（回登入頁、留結果）；送出中別的動作先動了卡（重新登入、按「登出」、換後端、登入逾期）就不跟進，也不中止那之後開始的操作（例如剛開始的登入）。
4. **換後端照舊登出舊後端的所有地方**（ADR-0297 決定 4）：設定頁的切換流程與 `AuthContext` 的換網址都改打 `/auth/logout/all`。舊版後端沒有這個端點（404）時改打 `/auth/logout`，舊版的登出就是登出所有地方。換後端時不看結果，照舊不讓登出卡住切換。
5. **心跳**：心跳守衛 B 看擁有者所有裝置裡最晚的到期時間（ADR-0334 決定 5），所以只登出一處時，擁有者在別處還登入著，他的靈魂照常被叫醒；登出最後一處或登出所有地方之後才停，和改前一樣。

## 代價與限制

- **在別處按「登出」不會讓偷到的卡失效**：「登出」只拿掉按的那一處；卡正是從那一處被偷時，偷到的副本會跟著失效，但通常不知道是哪一處被偷，所以擔心時要按「登出所有地方」或改密碼（`SECURITY.md` 的 session-revoke PR B 一節、`docs/rules/proxy.md` P13 都寫明）。
- 失效那種結果的說法刻意保守：同一個瀏覽器兩個分頁同時按「登出所有地方」，或另一個分頁換後端時也打了一次，後端其實已經登出所有地方，晚到的那一次仍會看到「沒辦法確認」。重新登入後再按一次就能確認。
- 「登出所有地方」逾時或被中止時，後端可能已經處理完；畫面留著，再按一次時這處的卡已失效，會回登入頁並看到「沒辦法確認其他地方」的說明。
- 和 `/auth/logout` 一樣不驗 Origin：refresh cookie 是 SameSite=Lax，別的網站送不出這個 cookie；同一台電腦其他埠的網頁（同站）可以讓人被登出所有地方，從登出端點拿不到東西。另外有一個改動前就有、不在這次範圍的問題：跑 Touka 後端那台主機上其他埠的網頁（用本機名稱或區網 IP 開都算同站）本來就能帶 cookie 打 `/auth/refresh` 並讀到登入卡——後端對本機與私有網段任意埠、以及 `vscode-webview://` 放行帶憑證的跨來源請求（`main.py` 的 `_LOCAL_ORIGIN_REGEX`）。「登出所有地方」擋不住常駐在那台主機的網頁；已記入 `SECURITY.md` Known Open，另案處理。（2026-11-30 已由 [ADR-0337](0337-trust-only-touka-web-pages.md) 修正：只信任 Touka 自己的網頁，四個 cookie 入口——含 `/auth/logout/all`——都先查來源；修不到的部分見該 ADR。）
- 「登出所有地方」只撤銷登入；本機小幫手的配對、MCP 的 OAuth 連線、開發者通道的憑證（ADR-0335，只看開關與開啟者是否還是管理員）都不撤銷（一頁計畫「不做」），成功時也不提。
- 送出途中剛好登入逾期（這處的卡在按下前已失效，而背景請求的 401 比登出回應早處理完，約差兩次往返）時，卡是逾期處理清的、不是這次清的，所以不留結果：登入頁沒有「已登出所有地方」也沒有失效說明。機率很低；看不到「已登出所有地方。」時，重新登入後再按一次。
- 結果存在記憶體裡，只有登入成功、按「登出」、登入逾期、換後端時清；登入頁去註冊頁再回來，說明還在（外觀，不影響正確性）。
- 兩個登出端點都沒有速率限制，每次都在全域鎖下重寫 `users.json`（改動前就是這樣）：有人大量送登出請求時，「登出所有地方」可能等到 10 秒上限、變成「不確定」，畫面會說可以再按或改密碼。
- 新前端接舊後端（設定頁指到還沒更新的遠端後端）時：「登出」打到舊版的 `/auth/logout`，會登出所有地方；「登出所有地方」得到 404，算失敗、提示沒有成功。
- 反過來，更新 Docker 之後還開著、沒重新整理的舊版分頁，在設定頁換後端時打的是 `/auth/logout`，在新後端上只登出那一處；重新整理後就恢復成登出所有地方。
- 升級前的舊卡轉換過、那一處又按了「登出」之後，舊卡的副本拿去續期會被判成重用、撤銷全部（「登出」不設水位，擋不下它）；只能逼人全部重新登入，拿不到東西，也只在升級後舊卡 30 天效期內可能發生。
- 升級前發的 access token 不帶 `sid`，升級後最多 1 小時內只登出一處時，那一處的這張還能用到到期（只限升級當下已登入的那一小時）。
- 退回 PR A 的映像：access token 多出的 `sid` 會被忽略，資料格式沒變，不用重新登入；「只登出這一處」退回成登出所有地方。

## 驗證

- `tests/unit/test_session_revoke_security.py` 的 PR B 一節：access token 帶那一處的 `sid`；只登出這一處只移除那一筆、那一處的 access token 立刻失效、別處還能續期；作廢的卡什麼都不做；升級前還沒轉換與已轉換的舊卡；`sid` 不是字串或不存在的 access token 失效、沒有 `sid` 的只看水位；端點：只登出這裡之後另一個瀏覽器的 `/v1/auth/me` 還是 200、登出所有地方之後是 401；作廢的卡打 `/auth/logout/all` 不撤銷；兩個端點 `/v1` 對等與 `LogoutResult` 合約。既有測試改用 `everywhere=True`（`test_auth_logout`、`test_auth_seam_hardening_p3`、`test_refresh_sessions`），`test_refresh_sessions` 改驗 access 的 `sid`，`test_hook_config_change_security` 的非設定端點名單加 `auth.logout_all`。
- 後端另有：第 11 處登入擠掉的那處 access token 立刻失效；兩個登出端點的 `/v1` 對等。
- 前端：`connections.logout-scope.security.test.ts`（兩種範圍、404 改打舊登出、其他錯誤不改打、四種結果與卡留不留、讀內容時逾時算不確定、10 秒上限、算認證端點、送出中重新登入或換後端時不清卡）、`AuthContext.logout-everywhere.test.tsx`（這次清了卡才回登入頁並留結果、失敗與不確定留在原畫面、送出中按了登出又開始登入時不中止那次登入、下一次登入與一般登出清掉結果）、`tests/auth/LoginLogoutNotice.test.tsx`（登入頁顯示兩種結果）、`NavigationArea.test.tsx`（兩種登出各按兩下、互換確認對象、3 秒重算、失敗與不確定的提示、成功與失效不跳提示、送出中兩種登出都不動並顯示處理中）、`AuthContext.proxy-switch.security.test.tsx`（換網址改打 `/auth/logout/all`）。改動前的程式讓這些新測試失敗，改完全部通過。
- 實際驗證：`e2e-real/refresh-sessions.spec.ts`
  - 選單的「登出」只登出這個瀏覽器，另一個瀏覽器重新整理還在登入狀態。
  - 用專用帳號按「登出所有地方」：登入頁顯示「已登出所有地方。」，另一個瀏覽器重新整理回登入頁。
  - 這處已失效時按「登出所有地方」：登入頁顯示沒辦法確認的說明。
- 前端另補：登入失敗時結果留著、換後端時清掉結果、送出中同一個帳號續期換卡照樣清卡。
  - 那一處重新登入後留下的舊卡打兩個登出端點都沒有效果（改用專用帳號）。
- 實際驗證：`connection-switch.spec.ts` 換後端之後，另一個瀏覽器也回登入頁。
- 實際驗證：`sidebar-menu.spec.ts` 的選單項目多一個「登出所有地方」。

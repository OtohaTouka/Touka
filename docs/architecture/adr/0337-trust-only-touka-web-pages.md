# ADR-0337：後端只信任 Touka 自己的網頁

- 狀態：✅ 已實作（2026-12-08 修訂：頁面裡的框不能換到任何網址，`frame-src 'none'`；2026-12-19 修訂：網頁伺服器拿掉 `-s`；都見文末「修訂」）
- 日期：2026-11-30
- 決策者：維護者（總覽板第 127 項「全部照建議」：ui-origin 一頁計畫第 3.1 版；最後審查加 2 位對抗式複審、合併後直接更新 Docker）
- 相關：[ADR-0118](0118-setup-wizard-reliability-and-embedding-lifecycle.md)（E#17 放行本機與私網任意埠，本 ADR 收窄，已回指）、[ADR-0336](0336-logout-here-or-everywhere.md)（「代價與限制」記下的問題，已回指）、[ADR-0320](0320-ask-the-local-helper-to-open-a-folder.md)（`require_trusted_origin`，名單來源改成這裡，已回指）、[ADR-0297](0297-proxy-switch-credentials.md)（換後端）、`SECURITY.md`
- 修訂（2026-12-25，[ADR-0380](0380-sign-in-limits-and-password-work.md)）：決定 4 說的「續期次數和你共用 127.0.0.1」不再成立，次數改照登入的那一處算；先查來源的順序不變，沒帶續期卡的請求回 401、不計次。
- 影響範圍：`ToukaProxy/src/utils/ui_origin.py`（新，名單）、`utils/ports.py`（新，埠的解析）、`middleware/ui_origin_cors.py`（新，CORS）、`main.py`（換掉舊的 CORS 名單與正規式、啟動記錄）、`utils/csrf_guard.py`（改用同一份名單）、`routers/auth.py`（login、refresh、logout、logout/all 先查來源）、`services/isolation/profiles.py`（改用 `utils/ports.py`）、`docker-compose.yml`、`docker-compose.ghcr.yml`（後端拿到 `CHAT_PORT`）、`ToukaChat/src/lib/framed.ts`、`components/security/FrameGuard.tsx`、`app/layout.tsx`、兩語翻譯、`ToukaChat/public/serve.json`、`ToukaChat/Dockerfile.prod` 與 `app/not-found.tsx`（2026-12-19 修訂）、`tests/e2e/serve_real_backend.py`（`CHAT_PORT`）、`.env.example`

## 背景

E#17（ADR-0118）為了讓 `127.0.0.1` 與區網 IP 開的網頁能用，後端對本機與私網的**任意埠**放行帶憑證的跨來源請求（`allow_credentials=True`），`/auth/refresh` 也不查來源。續期 cookie 是 `SameSite=Lax`，而同一台主機只差埠號算同站，所以跑在那台電腦其他埠的網頁（自己開的開發伺服器、下載來的網頁專案、代理人在本機模式起的預覽頁）能帶 cookie 打 `/auth/refresh`、讀到登入卡，續期卡也跟著換新、不會被認成偷卡；「登出所有地方」也擋不住常駐的這種網頁。session-revoke PR B 的審查找到，記在 ADR-0336「代價與限制」與 `SECURITY.md`。

另外有兩份不一致的名單：CORS 用的很寬（任意埠），設定頁的來源檢查（`csrf_guard._TRUSTED_ORIGINS`）很窄，不含區網 IP、`[::1]`、`CHAT_PORT` 與 `ALLOWED_ORIGINS`，所以用區網 IP 或自訂埠開網頁、或雲端部署只設 `ALLOWED_ORIGINS` 時，設定頁的寫入會被拒絕。

## 決定

1. **只有一份名單**（`utils/ui_origin.py`），CORS 與 `verify_origin`／`require_trusted_origin` 共用。信任的是：
   - 本機名字（`localhost`、`127.0.0.1`、`[::1]`）或私網 IPv4（10/8、172.16/12、192.168/16，範圍和舊正規式相同），而且埠是 Touka 網頁的埠：`CHAT_PORT`，沒設就是 3001。設了 `CHAT_PORT` 就不再信任 3001（別的開發伺服器在 3000 被占時常自動跳到 3001）。
   - 明確設定的 `UI_DEFAULT_URL`（看 `settings.model_fields_set`，環境變數或 `.env` 設的都算；預設值與空字串不算），以及 `ALLOWED_ORIGINS` 列的網址。兩者正規化成 `scheme://host[:port]`（scheme、host 小寫，去掉 80／443 預設埠）；`UI_DEFAULT_URL` 帶路徑時只取來源部分，`ALLOWED_ORIGINS` 只容許結尾的 `/`。
   - 其他一律不信任（預設拒絕），包括 `null`、`vscode-webview://`、公開網域與其他埠。`*`、主機名稱含 `*` 的萬用字元、`null`、不是 http(s)、帶帳密、路徑或查詢的設定條目丟掉，啟動時（`setup_logging()` 之後）記一次是哪個設定、怎麼修，不記設定值；也記一次信任的網頁埠（網頁開錯埠時預檢在 CORS 就被擋，後端不會再有記錄）。
2. **不再預設信任 3000 埠與 `vscode-webview://`**：Touka 網頁在開發（`next dev -p 3001`）、Docker 與文件裡一律是 3001；`next start`（預設 3000）因為 `output: "export"` 不能用。ToukaIDE 只從擴充本身（Node）帶 Bearer 打後端，網頁畫面的 CSP 是 `connect-src 'none'`，用不到 webview 這條。
3. **CORS**：`UiOriginCORSMiddleware` 繼承 Starlette `CORSMiddleware`，覆寫 `is_allowed_origin`（預檢與一般回應都走它），父類一律收到 `allow_origins=()`、`allow_origin_regex=None`。這樣 Starlette 的「`*` 全開」永遠不會打開；Starlette 以後改版不再呼叫這個方法時會變成全擋，不會全開。`expose_headers`（首裝領卡的 `X-New-Auth-Token`）不變；Starlette 不分來源都會加這行，但沒有 `access-control-allow-origin` 時瀏覽器整個回應都讀不到。
4. **四個讀寫續期 cookie 的入口先查來源**：login、refresh、logout、logout/all（含 `/v1`）一開始就 `verify_origin`，refresh 在續期次數限制與讀 cookie 之前。其他埠的網頁就算用 no-cors、表單或 sendBeacon 送出（瀏覽器送 POST 一定帶 Origin），後端也先 403：不換續期卡、不用掉次數（和你共用 127.0.0.1）、不讓你被誤判成偷卡、不把你登出。沒帶 Origin 的非瀏覽器呼叫（curl、IDE、開發者通道小工具）照舊放行。ADR-0336 當時不給 logout/all 加檢查，是因為舊名單太窄；名單統一後一起加。
5. **Touka 網頁拒絕被框起來**：不然其他埠的網頁可以把已登入的 Touka 框起來，騙你點「登出所有地方」或核准審批（同站的框會帶 cookie，請求的 Origin 又是 Touka 自己，名單擋不到）。
   - 正式映像與 Owner 的 Docker 用 `serve -s out`〔2026-12-19 修訂：拿掉 `-s`，見文末「修訂」〕送網頁：`public/serve.json`（匯出時複製到 `out/`）讓每個回應帶 `X-Frame-Options: DENY` 與 `Content-Security-Policy: frame-ancestors 'none'`〔2026-12-08 修訂：CSP 加 `frame-src 'none'`，見文末「修訂」〕。`serve` 啟動時用 Ajv 檢查這份設定，格式不對就結束行程、網頁容器會一直重啟，所以由 `tests/unit/serveConfig.test.ts` 用 serve 自己的 Ajv 與 schema 把關。
   - 網頁最外層（`AuthProvider` 外面）的 `FrameGuard` 給 `npm run dev` 等不經過 serve 的情況：只要被框（`window.top !== window.self`，不分來源，和 `frame-ancestors 'none'` 一致）就只顯示一行「請直接用瀏覽器開這個網址」，`AuthProvider` 那一層從來不掛上、不續期、不打 API。判斷在模組載入時同步做：被框時 React 第一次畫面就只畫提示，主控台會出現一次 React 418（和預先產生的 HTML 不同），這是預期的。**不能**為了消掉這個錯誤把判斷移到 `useEffect` 或 `useSyncExternalStore`：那樣第一輪會照預先產生的 HTML 掛上 `AuthProvider`，被框的那份就會去續期換卡。正常開啟時匯出的 HTML 與主題腳本不變。
   - Touka 自己的框（成品預覽、流程圖）都用 `srcdoc`，不載入網頁本身，不受影響。
6. **埠的解析只在 `utils/ports.py`**：`parse_port`（沿用 `int(str(value).strip())`，`bool` 不算，範圍 1～`sandbox_kernel.spec.MAX_PORT`）與 `url_port`（只取網址明寫的埠，**不**補 scheme 的預設埠：隔離層拿它擋 Touka 自己的埠，補了會擋到 80／443）。隔離層 `profiles.py` 的兩個私有函式改用它們，擋的埠不變；隔離層其他地方各自的埠檢查不動。
7. **compose 把 `CHAT_PORT` 傳給後端**（`CHAT_PORT=${CHAT_PORT:-3001}`），和 `touka-chat` 發布的埠同一個值；實際驗證的後端另設 `CHAT_PORT=4903`（`localhost` 與 `127.0.0.1` 兩種名字都要能用）。〔2026-12-04 補記：實際驗證的埠可以整組換，`CHAT_PORT` 是 base+2，預設 4903；見 ADR-0295 決定 16。〕

## 修不到的

- **只擋網頁裡的腳本，擋不了那個埠上的伺服器程式**：cookie 不分埠，你用瀏覽器開同一台電腦其他埠的網頁時，瀏覽器會把續期 cookie 送給那個埠的伺服器程式，它也能用自己回應的 `Set-Cookie` 覆寫這張（HttpOnly 只擋網頁腳本）。所以在這台電腦上跑的開發伺服器、代理人寫的預覽伺服器，只要你用瀏覽器開過，就拿得到卡；要把它們當成和你的電腦一樣可信。
- **信任靠埠號**：Touka 網頁沒在跑時，別的程式占用網頁埠（例如開發伺服器在 3000 被占時跳到 3001），它的網頁就被當成 Touka。
- **其他埠網頁裡的腳本仍能讓你被登出，但拿不到卡**：網頁腳本能替同一台主機寫 cookie；HttpOnly 讓腳本讀不到、也蓋不掉同名同路徑的這張，但擋不住「塞滿 cookie，讓瀏覽器把舊的擠掉」。擠掉以後，對方如果在同一個 Touka 也有帳號，還能寫一張自己帳號的續期卡，讓你在不知情下用對方的帳號。這是瀏覽器規則，後端改不了。
- **首次安裝前的領卡**：LDH（`services/identity_router.py`）只看來源 IP、不看 Origin；區網其他電腦開在 3001 的網頁（名單照樣信任區網 IP 的網頁埠），或用 DNS 重新綁定的網頁（算同源、不經 CORS），還能拿到首裝的卡；其他埠或任何網站也能一直打領卡，用掉每個 IP 每分鐘 30 張的次數，讓首裝精靈暫時拿不到卡。只在裝好以前，改動前就有。
- **Heartbeat** 的 CORS 仍是 `allow_origins=["*"]`：它不用 cookie 登入，排程要另外的金鑰，任何網站只讀得到 `/status`（有沒有在跑、幾個排程、時間）。列為之後的候選。
- 惡意程式直接跑在你的電腦上（它本來就能在本機做任何事），不在範圍。

## 代價

- 把 Touka 網頁開在 3001 以外又沒設 `CHAT_PORT` 的人，網頁連不上後端；設好就恢復。啟動記錄會寫出信任的網頁埠，文件寫了怎麼修；但瀏覽器在預檢就被擋，後端不會逐次記錄。前端遇到 403 只顯示一般的權限錯誤。
- 在後端的 API 說明頁（`/docs`）直接按 Try it out 打 login、refresh、logout 會 403（同源的 POST 也帶 Origin，後端的埠不在名單裡）；要用 curl 等不帶 Origin 的工具。
- 用反向代理把網頁和後端放在同一個網址、又沒寫進 `ALLOWED_ORIGINS` 的人，登入會被拒（瀏覽器同源的 POST 也帶 Origin）；寫進去就恢復。文件裡的部署方式（網頁與後端不同網址、已設 `ALLOWED_ORIGINS`）不受影響。
- 從一台電腦的 Touka 網頁換到另一台電腦的後端（ADR-0297），兩邊網頁埠又不一樣時，要在那台後端設 `ALLOWED_ORIGINS`。
- Touka 網頁不能放進別的網頁的框裡開，包括 VS Code 內建的簡易瀏覽器；要直接用瀏覽器開網址。

## 驗證

- `tests/unit/test_ui_origin_security.py`：名單（預設、`CHAT_PORT`、明列網址正規化、壞設定與萬用字元丟掉、`*` 不會全開、`UI_DEFAULT_URL` 只在明確設定時算、沒有任何設定時模組層的名單就是預設、啟動記錄寫出網頁埠）、埠的解析、真 app 的 CORS（網頁埠放行、其他埠與 webview 不放行）、設定頁的來源檢查、四個 cookie 入口（根路徑與 `/v1`：其他埠 403 且 session 不動、次數不用掉；網頁埠與沒帶 Origin 照常）。
- 既有測試：`test_cors_origins.py`（webview 改成不放行、加其他埠）、`test_cloud_mode.py`（`ALLOWED_ORIGINS` 進名單）、`test_dev_channel_router.py`、`test_local_bridge_router.py`（信任來源改 3001）、`test_isolation_profiles_security.py`（擋的埠不變）。
- 前端：`src/components/security/__tests__/FrameGuard.test.tsx`（被框時底下不畫、不掛上，所以不續期；有沒有打後端由實際驗證比對續期卡證明）、`src/lib/__tests__/framed.test.ts`、`tests/unit/serveConfig.test.ts`（serve 的格式檢查與兩個標頭）。
- 實際驗證 `e2e-real/other-port.spec.ts`：同一台電腦另一個埠（主機名稱和後端相同）的網頁讀不到卡；用 no-cors 送續期、登出、登出所有地方之後續期卡沒變；把 Touka 框起來只看到提示、卡仍沒變；最後重新整理 Touka 仍是登入狀態。〔2026-12-08 修訂：正式標頭下框直接被瀏覽器擋下，加 `?serve-headers=off` 模擬開發模式時才看到提示，見文末修訂。〕

## 修訂

### 2026-12-08：頁面裡的框不能換到任何網址（`frame-src`；[ADR-0351](0351-avatar-source-from-a-project.md) PR 4 的資安審查）

- 背景：成品與形象的框不能用 fetch、XHR 這類連線（框裡的 CSP 是 `connect-src 'none'`），但框可以自己換頁（`location.href`、meta refresh），把框裡拿得到的東西（家對話形象的圖、你在框裡的操作、對話狀態與表情、預覽的 nonce）編進網址帶到外部（ADR-0339、0348、0351「修不到的」）。家對話的形象程式可能是 ToukaGame 或外部 repo 寫的，一打開就自動顯示，這條路的影響變大。
- 決定：`public/serve.json` 的 CSP 改成 `frame-ancestors 'none'; frame-src 'none'`。頁面裡的框不能載入或換到任何網址；Touka 自己的框（成品預覽、流程圖）都是 `srcdoc`，不受影響。被擋下的換頁照 ADR-0339 移除框、說明原因。
- 實際驗證的網頁伺服器（`e2e-real/lib/static_web.ts`）照 `serve.json` 加同樣的標頭，全部實際驗證都在正式的標頭下跑，等於一起驗了成品、流程圖、形象照常顯示；`serve.json` 有它照搬不了的設定時直接報錯。`other-port.spec.ts` 因此改成兩段：正式標頭下框住 Touka 被瀏覽器直接擋下；網址帶 `serve-headers=off`（只有實際驗證的伺服器認得，模擬不經過 serve 的開發模式）時照舊驗 `FrameGuard` 的提示。
- 驗證：`tests/unit/serveConfig.test.ts`（格式與標頭）；`e2e-real/avatar-source.spec.ts` 第 6 段（形象框自己換到本機的假外部網站：沒有這條時先確認會被連到一次，加上之後一次都沒有、框被移除）。
- 修不到的：
  - 只在經過 `serve` 的正式網頁有效；`npm run dev` 等不經過 serve 的情況沒有這條（`frame-ancestors` 在那邊有 `FrameGuard`，換頁沒有對應的頁面端防線）。ToukaIDE 的 webview 本來就是 `default-src 'none'`。
  - 只在 Chromium 實際驗證；Firefox、Safari 沒驗。
  - **只擋換頁**。WebRTC 仍帶得出去：Chromium 151 實測，框裡的程式建 `RTCPeerConnection`、把資料放在 TURN 伺服器的帳號名稱裡，就能送到外部的 UDP 伺服器（開多個連線能分段送）；`frame-src` 擋不住，CSP 的 `webrtc` 指令 Chromium 沒有照做，在框裡刪掉 `RTCPeerConnection` 會被框自己開的 srcdoc 子框繞過。所以框收到的東西（形象的圖、你在框裡的操作、對話狀態與表情）仍可能被框裡的程式送出去。DNS 預取沒試過。這條路所有預覽框本來就有，不是這次造成的；目前沒有可靠的程式做法，真正的解法是不把敏感資料交給框，或等瀏覽器支援（資安審查，2026-12-08）。
  - 以後要讓框顯示外部網址（例如嵌入影片）時，要改這一條並重新評估。

### 2026-12-19：網頁伺服器不再把所有網址都給首頁（拿掉 `serve` 的 `-s`）

- 背景：`-s` 讓每個網址都拿到首頁的檔案。還沒登入的人在 `/login` 按重新整理，看到的是空的聊天頁，一直停在「正在確認連線」；`/register` 也一樣。實際驗證沒抓到，因為它的網頁伺服器（`e2e-real/lib/static_web.ts`）本來就照網址送頁面。
- 決定：`Dockerfile.prod` 改成 `serve out`，每個網址送自己的 `.html`。`public/serve.json` 加 `directoryListing: false`（沒有 `-s` 時 `serve` 預設會列出資料夾裡的檔名）。不認得的網址送 404 的網頁，由 `src/app/not-found.tsx` 帶回首頁，還沒登入的到登入頁。標頭不變，404 的網頁也帶。
- 驗證：`tests/unit/serveConfig.test.ts` 用 `serve` 自己的程式、照 `Dockerfile.prod` 的啟動參數送頁面；`tests/unit/test_p8b_supply_chain_gate.py` 釘住啟動指令；`-s` 加回去由這兩個擋。`e2e-real/login-page.spec.ts` 驗畫面（置中、打錯網址），它的網頁伺服器不讀 `Dockerfile.prod`。
- 一起改變的：`/connections` 與 `/design-system` 以前直接打網址只拿得到首頁，現在登入後打得開；站內沒有連過去的連結，沒登入一樣到登入頁。
- 修不到的：程式檔用相對路徑載入（`assetPrefix: "./"`），網址有兩層以上（`/a/b`）或結尾多一條斜線（`/login/`）時載不到，會停在載入畫面；帶 `-s` 時也一樣。

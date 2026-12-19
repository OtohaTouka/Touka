# Security Policy

本文件說明 Touka 的支援範圍、弱點通報方式、安全架構，以及已知與已修復的產品弱點。發行流程已簡化為最小 GHCR 發布（[ADR-0238](docs/architecture/adr/0238-retire-release-qualification-machinery.md)），本文不記錄發版或驗收程序。

## Supported Versions

| 版本 | 狀態 |
|------|------|
| `.github/workflows/ghcr-publish.yml` 發布到 GHCR 的最新映像（`touka-proxy`／`touka-heartbeat`／`touka-chat`） | ✅ 支援 |
| 其他版本 | ❌ 不再維護 |

安全修補只進入之後發布的映像；請更新至 GHCR 上的最新映像。

---

## Reporting a Vulnerability

**請勿在公開 GitHub Issue 中揭露安全弱點。**

請透過 GitHub 的私下漏洞回報通報：

🔒 **<https://github.com/OtohaTouka/Touka/security/advisories/new>**

通報時請盡量提供：
- 弱點類型（例如：身分驗證繞過、路徑穿越、指令注入）
- 受影響的元件與路徑（例如：`ToukaProxy/src/routers/terminal.py`）
- 重現步驟或概念驗證（PoC）
- 潛在影響評估

**回應時間**：本專案由個人維護，會盡力確認並回覆修復計畫，但無法保證固定時限。

---

## Security Architecture

Touka 為本機部署系統（localhost），安全邊界設計如下：

| 層次 | 機制 |
|------|------|
| **身份驗證** | JWT（`TOUKA_AUTH_SECRET` 環境變數，未設定時自動生成隨機密鑰） |
| **授權** | RBAC + ABAC 四層授權（Owner / Debugger / Base / Subagent）；只有靈魂、DebugAgent、DispatchAgent 能有代理角色與能力，其他 ID 一律 Base（ADR-0245） |
| **角色權限解析** | `PermissionService.resolve_grants()` 是工具／技能／MCP 唯一解析器；角色 deny self-only、全域 deny 地板約束所有角色（含 Owner），無 Owner 硬編旁路（ADR-0196） |
| **權限設定生命週期** | `permissions.json`：bootstrap 才可用最小 fallback；啟動壞檔 fail-fast；熱重載壞檔保留 last-known-good＋AUDIT＋degraded health，成功後復原（ADR-0196） |
| **原生工具執行授權** | builtin／Memory 實際執行前核對 verified identity 的 RoleGrants，先於 PaC／HITL；終端／自帶批准例外只來自 builtin 註冊時封存的 callable，模型 `command` 不決定分類（ADR-0228、ADR-0229） |
| **工具 HITL（全家族）** | 三種模式 Manual／Auto／YOLO（ADR-0246；舊值讀取時對照，ReadOnly、SafeAuto→Manual，FullYOLO→YOLO；無痕對話一律 Manual）× 工具風險分類（`auth_policies.json` `tool_risk`：read_only/safe/dangerous，MCP/未列名預設 dangerous）決策表；CONFIRM **fail-closed**——互動會話走聊天內審批卡（統一 broker `approval_service`＋`POST /v1/tools/approve\|reject/{exec_id}`，**限人類**解算：admin／agent 擁有者／session 擁有者，agent token 不可自批；180s 逾時自動拒），headless（heartbeat/派工）在設定時事先定權、無通道即拒。分類 parity 由 Guard #32 棘輪執法 |
| **終端機執行** | 同上統一 HITL；終端一律算 dangerous（`safe_whitelist` 已拿掉），Auto 下先交審查員；黑名單攔截（恆拒、凌駕 YOLO）；headless 保留遺留 ToukaUI 通道語意 |
| **隔離執行環境** | 代理人撰寫或指定的程式（終端、互審驗證指令、演化）在執行器容器（`touka-executor`）裡經 Landlock 啟動器執行，看不到金鑰、設定、原始碼與其他代理人資料（但書：`/proc/*/cmdline` 讀得到，token 不要放在 MCP 的 args；同 uid 檔案的權限位元仍改得到，代理人工作區由自癒補回，見 ADR），連不到也搶不到 Touka 內部埠、Docker 遠端控制埠與從設定推得的本機上游埠；執行器的控制通道用檔案權杖加 `SO_PEERCRED` 認證；層級只由 `services/isolation` 判定，`none` 時 Auto／YOLO 只有人能核准、無人在場拒絕，卡片如實標示「在執行器裡／隔離降級／未隔離」並綁定核准；有隔離不放寬任何規則。C2-3 已涵蓋 stdio MCP 與創建試跑：自建依層級選 runner，第三方與 scaffold 看本機 Landlock；穩定的不可用原因仍容許第三方未隔離啟動，自建 none 只接受一次人類同意。完整邊界見下方 MCP 已知限制及 ADR-0275 |
| **底線與 Auto 審查員** | 程式常數底線 F1–F8 在 `evaluate` 最前面判斷、設定檔關不掉：刪改資料、讀金鑰、改權限設定、改原始碼、系統破壞，以及終端裡的推送、開 PR 與改 git 紀錄、分支或設定（F8，ADR-0341）三種模式都只有人能核准，F5、F6 在 Auto 下只有人能核准；Auto 審查員只收型別化判決、失敗一律不放行、不能推翻底線、無人在場不送審（禁令 64，ADR-0246）。人在場、從網頁自己開始的那一輪在專用空間的專案裡做事時，審查員改成預設放行、有風險才轉人；人又開口或按停止由伺服器確定處理，不靠模型（ADR-0356） |
| **專案規則檢查** | 專案的「給審查員的規則」只能把 Auto 審查員的放行改成轉人：原本判放行時另外送一次只看規則、使用者原意與動作的檢查，違反或任何失敗都轉人，從不放行、從不拒絕；原本審查的輸入不變。規則只有人類的專案主人或人類管理員能經專用端點改，靈魂改得到的 `AGENTS.md` 只能由人匯入，看不見的字元存的時候拒收、匯入時拿掉；查不到這一輪的專案（資料庫出錯）也轉人；終端指令與看板互審的驗證指令都適用；規則全文會送給審查員用的模型廠商（禁令 70，ADR-0340） |
| **Hook（管理員設定的程式與 HTTP）** | 預設關閉；`hooks.json` 只經 `PUT /v1/hooks`（人類 admin、revision 比對、CSRF Origin）改，代理人用終端讀寫屬底線 F2（檔案動詞與 MCP 不經底線，靠專案根限制），不在設定匯出／匯入裡。hook 只能擋下或要人確認，不能放行、不能改寫參數、不能推翻底線或代替人核准；command 不經 shell、環境不含金鑰，參數裡的路徑必須在 `config/hooks/`，程式不能指到代理人寫得到的地方（存檔與每次執行前都查）；一般使用者的專案根不能放在受保護的位置；http 不跟隨轉址、整次請求有逾時、有大小上限、標頭不替換環境變數；回給模型的輸出當資料，群聊不當點名；hook 失敗不擋（禁令 67，ADR-0292） |
| **模式授權** | 只有 admin 或該靈魂的擁有者能把對話存成 Auto／YOLO，在 session 寫入時判定；請求參數不是模式來源（ADR-0246） |
| **檔案存取** | ResourceManager 路徑主權隔離（`is_relative_to()` + `validate_no_symlink_escape()` 雙重檢查）；**原子寫入**（temp+fsync+`os.replace`）防寫到一半損毀（ADR-0078） |
| **心跳重新觸發（UI）** | `POST /v1/heartbeat/retrigger` 限 admin 或人類擁有者（Debugger 不旁路）、對話須屬於該靈魂 + 能力閘（`can_awaken`）+ **強制 Auto**（無人在場不跑終端、不叫審查員），永不升級 YOLO（ADR-0078、ADR-0246） |
| **ToukaDispatch 認證** | 只提供 Streamable HTTP `/mcp`，舊 `/sse`＋`/sse/messages/` 回 404；DISPATCH_TOKEN／一次性 mission_token handshake 換 session token（TTL=3600s），每次 tool call 重驗 transport/audience/method/generation；store 只留 digest 與授權分面（ADR-0201） |
| **MCP 通訊** | ToukaIDE 只綁 loopback；`/mcp` 每個 request 都重驗啟動期隨機 Bearer，空 token fail-closed，Host／Origin 另驗證（ADR-0202） |
| **分級授權（IDE）** | Manual／YOLO 兩種（IDE 沒有審查員），黑名單在兩種模式都直接拒絕；人類在 Touka 卡片核准過的那一次呼叫帶 HMAC「由人核准」標記才免第二次確認（ADR-0246） |
| **ToukaIDE Webview** | script／style 只載入 VSIX 封裝內 `${cspSource}`，禁止 CDN、inline script/style 與 Webview connect；Extension→Webview 動態值一律以 `textContent` 顯示、保留換行，不解析 Markdown／HTML（ADR-0219） |
| **創建端點（Creation Engine）** | `/v1/creation/*` 限 Owner/admin（`_require_creation_role`）；scaffold 生成以識別字校驗 + `repr()` 轉義 + `ast.parse()` 兜底 + 單段 slug 防穿越；CREATE 不覆寫既有 id；由 Creation Sovereignty Guard #29 執法（ADR-0069） |
| **安全標頭** | 全域 `SecurityHeadersMiddleware`：X-Content-Type-Options / X-Frame-Options / Referrer-Policy |
| **請求體大小** | `RequestSizeLimitMiddleware`：超過 10MB 回 413，防 DoS |
| **Refresh Token Replay** | jti 輪換機制，每個裝置一張卡：重用舊 token 立即撤銷全部裝置的 session（ADR-0334） |
| **Access Token 撤銷（改密碼）** | access token 帶 `iat`；密碼變更（自助或 admin 代改）蓋 `User.password_changed_at`，兩道 Bearer 閘（`get_current_user`＋`verify_token`）一致拒絕改前簽發的 token——無 1h 殘活窗，被竊 token 隨改密碼即死（ADR-0144） |
| **本人驗證（step-up，ADR-0352；PR 1a、1b、2a 後端）** | 每個帳號可打開驗證碼 App（TOTP，秘密以認證金鑰派生的 AES-GCM 封存）與通行密鑰（WebAuthn，RP ID 固定 localhost、一律要求使用者驗證，1b）＋10 組恢復碼（只存雜湊），預設關閉；方式組合一改變，舊的登記、票與其他處的驗證時間一起失效；恢復一律移除舊方式重新開始，恢復進行中舊方式不能用；還原帶回來的方式要重新確認；管理員重設只能在主機上留請求、Proxy 啟動時套用；驗證時間存在每處的登入狀態（`RefreshSession.verified_at`），登出、重用偵測、改密碼、停權時跟著消失；敏感動作要帶綁這處與請求摘要的單次票（`X-Touka-Step-Up`，120 秒、只能用一次）；打錯兩層暫停（這處、帳號）；PR 2a 起全 app 的驗證閘依路由等級表（`utils/step_up_routes.py`）檢查：看畫面 24 小時、動作 1 小時內驗證過，敏感設定每次當下驗證；有**管理員**打開之後，沒打開的管理員只能看與做保護動作、沒打開的一般使用者不能做每次驗證的事（只影響自己的除外，回 1126），管理員建立、修改、刪除帳號，以及還原、下載備份、經設定精靈、換嵌入模型或設定頁寫 `.env` 的那道檢查也改看管理員；存檔把模式往上切、設定快照真的套用、新建專案或改路徑、帶隔離同意重啟 MCP 在端點裡升級成當下驗證；有人打開時首裝流程不發卡；PR 2c 合併前不能從關閉打開；還原時清掉每處的驗證狀態 |
| **LDH（本機優雅降級）** | 僅「系統未認領」（首裝：尚無任何完成真密碼設定的使用者）可降級發卡；認領後無卡本機請求一律 401 fail-loud、永不再鑄 DebugAgent 卡；前端「曾登入過的瀏覽器」永不採納降級卡（雙保險；ADR-0131→ADR-0144） |
| **依賴與映像** | Python／Node 依賴由 Guard #22／#23 稽核（HIGH／CRITICAL 阻擋，ADR-0222／0223）；映像的 Node／npm 取自 digest 釘版官方 node 映像，Debian 套件於建置時以 `apt-get upgrade` 取官方安全更新（ADR-0238） |
| **Docker 容器** | 三個服務均以非 root `appuser` 執行（USER directive） |
| **自動化測試網路封鎖** | pytest 與自動 smoke 以 audit hook 擋下非本機的解析與連線並讓測試失敗，並清掉代理變數（`NO_PROXY=*`）；只有先過 `preflight_live_api_cli` 的人工實測工具可開放（ADR-0241；子程序不在封鎖內） |
| **依賴冷卻期與緊急修補** | Python（uv 重新解析）、npm（`npm install`）、GitHub Actions（Dependabot 開的 PR）都只採用上架滿 3 天的版本。緊急修補只有兩級例外，嚴重的每次先問維護者；每天掃一次弱點，有問題開 issue（[禁令 69](docs/rules/deploy.md)、ADR-0299） |

> ⚠️ **雲端部署必讀**：Touka 預設設計為本機使用。若需暴露至公網 VPS，請務必：
> 1. 設定 `CLOUD_MODE=true`（停用 LDH 自動發卡，改用 X-Real-IP 識別真實客戶端）
> 2. 設定 `TOUKA_AUTH_SECRET`（≥32 字元隨機值）和 `HEARTBEAT_TOKEN`
> 3. 設定 `SECURE_COOKIES=true` 並在 nginx 反向代理層加入 TLS（HTTPS）
> 4. 設定 `ALLOWED_ORIGINS` 為你的前端域名（防止 CORS 繞過）
>
> 詳細部署步驟請參考 [`docs/DEPLOY_VPS.md`](docs/DEPLOY_VPS.md)。

---

## Known Open Vulnerabilities

### 其他埠的伺服器程式、讓你被登出、首裝前的領卡（ADR-0337「修不到的」）

後端已經只信任 Touka 自己的網頁（見下方 Known Resolved 的 ADR-0337 那段），其他埠網頁裡的腳本讀不到登入卡，也不能經由後端換卡或把你登出。還有幾點修不到：

- 只擋網頁裡的腳本，擋不了那個埠上的伺服器程式：cookie 不分埠，你用瀏覽器開同一台電腦其他埠的網頁時，瀏覽器會把續期 cookie 送給那個埠的伺服器程式，它也能用自己的回應覆寫這張。所以在這台電腦上跑的開發伺服器、代理人寫的預覽伺服器，只要你用瀏覽器開過，就拿得到卡。
- 信任靠埠號：Touka 網頁沒在跑時，別的程式占用網頁埠（例如開發伺服器自動跳到 3001），它的網頁就被當成 Touka。
- 其他埠網頁裡的腳本能替這台主機寫 cookie。HttpOnly 讓腳本讀不到、也蓋不掉這張，但擋不住「塞滿 cookie，讓瀏覽器把 Touka 的擠掉」，所以你可能被登出。擠掉以後，對方如果在同一個 Touka 也有帳號，還能寫一張自己帳號的續期卡，讓你在不知情下用對方的帳號。這是瀏覽器規則，後端改不了。
- 首次安裝完成前的領卡（LDH）只看來源 IP、不看 Origin：區網其他電腦開在 Touka 網頁埠的網頁，或用 DNS 重新綁定的網頁，還能拿到首裝的卡；也能用掉領卡的次數，讓首裝精靈暫時拿不到卡。只在裝好以前，改動前就有。

在跑 Touka 的電腦上，不要用瀏覽器開來路不明的網頁服務（代理人起的預覽伺服器也一樣，要和你的電腦一樣可信才開）；裝好之前不要讓區網其他人連進來。Heartbeat 的 CORS 仍放行任何網站，但它不用 cookie 登入、排程要另外的金鑰，任何網站只讀得到 `/status`，列為之後的候選。

### 目前只適合一個人或互相信任的人使用

Touka 的權限是以「使用者都互相信任」來設計的：擁有靈魂的使用者權限很大，帳號之間的隔離也不完整。請不要把帳號開給不信任的人，也不要在沒有額外防護的情況下把服務開到網路上（預設只綁本機）。

### SNS 機器人誰都能私訊（ADR-0327）

知道機器人帳號的人都能私訊它，機器人沒有「誰能和它聊」的名單。外人叫得到的靈魂只限機器人綁的靈魂，以及它唯一的人類擁有者的其他靈魂（ADR-0276、ADR-0327）；這些靈魂的家原文、前情與舊家尾端照舊會進回給外人的請求（維護者 2026-11-07、2026-11-08 的決定）。另外，管理員或任何擁有靈魂的使用者都能改機器人綁哪個靈魂、替任何靈魂加群聊別名（設定頁不檢查擁有者），所以一般使用者可以把機器人改綁到別人的靈魂再從 SNS 跟它聊；在「互相信任的人使用」的前提下照留。

### MCP 隔離的邊界與已知限制（C2-3）

- 第三方／scaffold 在本機 Landlock 穩定不可用時仍直接啟動（包含原生 Windows、舊 kernel 映像）；它們仍有 Touka 的檔案權限。檢查中或暫時故障時等待，不先放行。自建在層級 `none` 不自動啟動，人類確認後的 direct 同樣沒有隔離。
- 本機 ABI 3 可隔離檔案但不能封鎖 TCP 埠；Fast Open／MPTCP 或封鎖埠資訊不完整時，保護能力以 `features` 為準，不能把 Landlock 徽章當成完整網路保護。對外網路不是一律封鎖。
- 合法 scaffold 的 APPDATA 資料哨兵對映到所有代理人的 personal_drive 根，並非呼叫者專屬；DebugAgent 等 custom drive 不在其中。Filesystem／docgen 改判自建時不取得這份第三方授權；經人同意直接啟動則仍有 Touka 的檔案權限。自建 MCP 的工具可由獲授權的其他代理人共用，同一台共用 state。
- 任一參數或 path-like env 指向代理人可寫位置均當自建，包含普通資料夾與不存在的路徑；程式參數中的現存資料夾也從嚴分類。Filesystem／docgen 可能因此不能沿用第三方資料夾權限。分類器不會完整解譯任意 shell 程式、變數展開或動態產生的路徑。
- 路徑解析不改寫 argv；隔離 cwd 保持 state home，需要 Proxy cwd 的相對腳本須改用絕對路徑。分類與資料夾授權使用解析路徑，不能保證任意指令文字的執行語意。
- 自建只寫自己的 state，已部署程式目錄唯讀；`create_mcp` 指向代理人自己資料夾裡的腳本時，隔離下讀不到而起不來。請用演化部署程式。
- 每台各有 HOME／TMP／下載快取，無磁碟大小上限，首次 npx／uvx 下載可能超過握手期限。執行器的記憶體／行程／CPU 配額是共用的，不能保證單台不影響其他台。
- 隔離 shared stdio 的失聯（含 OOM、自己結束）會在 5／10／20 秒退避重試三次，之後要人按重啟；direct 與遠端不自動重連。人同意降級 Landlock 的自建 MCP 失聯後，若層級仍是 `none`，會回到等隔離，不重用同意。
- 原生 Linux 上，直接子行程有父死訊號，孫行程沒有；Proxy 被強殺可能留下孫行程，Docker 容器退出則由 PID namespace 收尾。群組長已被回收但孫行程仍持 stdout 時，EOF 不會到，不能安全地再按舊 pgid 殺群組；關閉 pipe 不代表殘留行程已終止。
- 執行器關閉 relay 後的遠端群組回收是非同步；同一 state 的新舊行程可能短暫重疊，沒有同 owner 排隊保證。
- `/proc/*/cmdline` 跨代理人可見，MCP args 不可放 token。`exec_env` 是執行目標及其子行程的環境，不是對該目標隱藏祕密；診斷遮罩亦不保證遮住短於四字元的值。
- 隔離啟動的 `checked_exec_env` 會先移除保留名稱與命中子字串規則的名稱，只記 log 警告（名稱、不含值）。保留名稱不分大小寫：`HOME`、`TMPDIR`、`TMP`、`TEMP`、`GIT_CEILING_DIRECTORIES`、`PYTEST_ADDOPTS`、`TOUKA_EXEC_ID`、`HF_HOME`、`HF_HUB_CACHE`、`TRANSFORMERS_CACHE`、`TORCH_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`UV_TOOL_DIR`、`UV_PYTHON_INSTALL_DIR`、`NPM_CONFIG_CACHE`、`NPM_CONFIG_PREFIX`，以及 `XDG_`、`GIT_CONFIG_` 前綴；不是概括移除所有 `TMP*`、`UV_*`、`NPM_CONFIG_*`。
- `exec_env_stripped` 以不分大小寫的子字串比對 `PYTHON`、`NODE_`、`JAVA_`、`GEM_`、`PERL`、`LD_`、`DYLD_`，不限前綴或用途；`NODE_ENV`、`MY_PYTHON_TOKEN`、`NODE_EXTRA_CA_CERTS` 也會移除。伺服器若支援，改用不衝突的名稱；必須使用原名時，只能走既有規則允許的直接啟動路徑，不因此自動降級。
- 經過濾後仍留下、但不符合 `[A-Za-z_][A-Za-z0-9_]{0,127}` 的 env 名稱，才由 kernel 回 `spec_invalid`、不啟動；需改用英數與底線、首字不能是數字。格式錯誤與上述只記 log 的名稱移除是兩種不同處理。
- `temp/docgen_output` 不在權限自癒白名單；權限被改壞時 docgen 可能寫不出檔。遠端 URL MCP、IDE 終端與 Dispatch 自動召喚不在這套子程序隔離範圍。

### Hook 的已知限制（ADR-0292）

- **hook 程式以 Touka 自己的權限執行**：不經隔離 runner（hook 是管理員設定的程式，不是代理人撰寫的），讀得到 `.env`、設定與 data。環境變數裡不給金鑰，但程式自己去讀檔案就讀得到。只把你信任的程式設成 hook。
- **http hook 會把事件內容送出去**：包含使用者的訊息、工具名稱與參數、工具結果；送到哪裡由管理員決定，Touka 不檢查目的地。無痕對話也照跑 hook。
- **路徑檢查只看路徑**：參數裡看起來像路徑的片段才檢查；直譯器執行的程式內容（例如 `python -c` 的程式碼、腳本自己 import 或讀的檔案）不在檢查範圍。
- **PreToolUse／PostToolUse 會拖慢工具**：每次符合的工具呼叫都要等 hook 執行完（最多到逾時，上限 300 秒）；PostToolUse 跑完，工具結果才回到模型。
- **hook 失敗不擋**：hook 逾時、當掉、連不上或路徑被拒時動作照常進行，只記在執行紀錄。不要把 hook 當成唯一的安全防線。
- **Windows 的 `.bat`／`.cmd`**：系統會經 `cmd.exe` 啟動，參數會被 `cmd.exe` 重新解讀。
- **管理員、Debugger 與只有管理員擁有的靈魂的專案**：不受「專案根不能放在受保護位置」的限制；管理員把專案登記在設定資料夾一類的地方時，代理人用專案工具或檔案動詞就讀寫得到 hook 腳本與 `hooks.json`（底線 F2 只管終端指令）。有一般使用者共同擁有的靈魂照一般身分檢查。
- **IDE 與 MCP 伺服器**：IDE 與未隔離的 MCP 伺服器能寫哪裡 Touka 不知道；包在 Landlock 裡的第三方伺服器所引用的資料夾也不在禁區。不要把 hook 程式放在那些地方。
- **啟動器**：`env`、`npx`、`py` 這類程式會自己找要執行的程式，找到哪裡 Touka 不檢查；hook 請寫成直譯器＋`config/hooks/` 裡的腳本。
- **涵蓋範圍**：「使用者送出訊息」只檢查聊天、SNS、評分卡送出的文字，心跳、排程提示與重新觸發都不觸發，不能當成管住使用者的機制；「工具執行前」只涵蓋代理人經工具執行器的呼叫，任務的驗證指令與演化、創建的試跑不觸發。
- **自己組歷史的用戶端**：被擋下的訊息不再送給模型只在 ToukaChat 做到；IDE 或自訂用戶端把它放進歷史時仍會送到模型。

### 代理人資料夾不跟隨連結的已知限制（ADR-0293）

- **Windows 本機**：沒有 `dir_fd`，遞迴刪除、建資料夾、改名、補權限與走訪仍有檢查與動作之間的時間差，`/v1/outputs` 依路徑重開檔案。Windows 本機沒有沙盒程序寫得到個人空間，能利用的只有本來就有 Touka 權限的程式。
- **不經 ResourceManager 的程式**：hook 程式、IDE、未隔離的 MCP 伺服器、dispatch 自動啟動的外部 AI 照它們自己的權限讀寫，不受這套規則保護。
- **停不到的背景行程**：代理人在 proxy 本機留下脫離登記的行程時，重置或刪除可能一直以固定原因失敗，直到重啟 Touka（資料留著，不會刪到別處）。
- **設了 `vault_jail_arg` 的 MCP 伺服器（docgen 一類）暫時不能用**：工具呼叫一律以固定原因拒絕、不送出；安全的讀寫做法另排。
- **代理人自己的 JSON**：任務板、派工結果與 `.touka` 目錄在代理人寫得到的地方，代理人直接改內容就能偽造狀態；不跟隨連結擋不住這件事，另排。
- **改版前的備份**可能含連結另一端的內容。
- **Windows 本機的演化**：沒有 Landlock，演化以 Touka 的權限執行模型寫的程式；區內方法只保證 Touka 自己的讀寫不跟隨連結。
- **未隔離程式留下的硬連結**：人核准的未隔離指令，或依禁令 66 ⑩ 直接啟動的第三方 MCP，可以在代理人資料夾裡留下指到其他檔案的硬連結，之後 Touka 就地寫入（上傳、生圖、追加）會寫進那個檔案；這和那次未隔離執行本身的能力相同，不另外處理。
- **`touka-init` 的時間差**：docker 的權限初始化遇到連結不跟隨，但檢查與動作之間有時間差；不要在代理人的程式還在跑時手動執行 init（先停 executor、heartbeat 與 proxy）。
- **靈魂 id 與執行器保留名**：管理員建立名叫 `soul` 一類保留名的靈魂時，執行器會停止服務（之後的代理人指令都要人核准）；建立時的檢查另排。

### 本機小幫手的已知限制（ADR-0312、ADR-0317、ADR-0320、ADR-0329、ADR-0338、ADR-0353）

- 讀取不跳視窗。檔案裡的惡意文字可能誘導代理人，用上網工具把讀到的內容送出去，這條路不經小幫手。只開放必要的資料夾。
- 被讀的內容會送給模型廠商。
- Touka 被攻破時，開放資料夾的內容讀得到，也能多出文字檔。沒打開「照 Touka 的模式核准」（預設）時不能搬、不能刪；打開時，照模式核准的搬移與刪除有上限：1 小時內最多 10 份、100 項或 300 個（每份 20 項、200 個以內），刪除的在回收桶、搬移可以在小幫手復原；超過的、有像金鑰或可執行檔的、跨開放資料夾的，都要人在小幫手視窗按（ADR-0317）。被攻破的 Touka 也能送「請小幫手開放資料夾」：不論位置能不能開放都跳視窗、預設拒絕與只能看，連續 3 次沒核准停收 10 分鐘，人動手之前收不到和位置有關的回報，所以不能藉此探出開放資料夾以外的位置（ADR-0320）。
- Auto 的審查員只看參數（禁令 64），看不出路徑是一個檔還是一整個資料夾，可能放行刪掉一個資料夾（100 項以內）。要靠回收桶救回。
- 常見金鑰檔名不給讀只是減少誤讀，不是邊界；邊界是使用者開放的資料夾。
- 判斷路徑和動手之間，電腦上其他程式可以換掉路徑。代理人沒有建連結的動作，和容器重疊的資料夾也不給開放，所以代理人做不到這件事。重疊的判斷靠 Touka 回報的掛載路徑，Touka 被攻破時這層就不算數。
- 小幫手送權杖之前先確認連線另一頭是 Touka（協議第 5 版，ADR-0353）：Touka 用配對鑰匙推導的鑰匙蓋章回去，poll 回覆的原文也蓋章，小幫手核對過才照做。擋得住的是讀不到使用者設定檔、也讀不到 Touka 的 `data\local_bridge\`、卻在 Touka 沒開時先佔到埠的程式：拿不到權杖，也發不出小幫手會照做的工作。擋不住的：使用者帳號底下的任何程式（含 WSL；小幫手的權杖與鑰匙以明文存在 `%LOCALAPPDATA%\ToukaLocal`）、SYSTEM，以及讀得到 Touka `data\local_bridge\pairing.json` 的其他帳號或服務（見下一條）。確認的 200、結果與名單回報的回應沒蓋章：被冒充時，最壞是小幫手做了 Touka 已經撤回、但原本就蓋過章的工作，或以為回報送到了。打招呼與帶權杖的請求是兩次連線：Touka 剛好在中間停掉、別的程式搶到埠，就收得到權杖與那次請求的內容（結果、開放名單）；Touka 改跑在別的埠時，佔住原本那個埠的程式能把打招呼轉給 Touka、拿到權杖，所以換 Touka 的埠時，要同時把小幫手的連接埠改成新的（配對碼裡沒有埠；被轉送時小幫手照樣顯示已連線），改之前顯示過已連線就再重新產生配對碼。權杖被拒的 401 沒有章，冒充者能讓小幫手停下手上的工作並顯示「尚未配對」；會叫人重新配對的提示都先請人看 Docker Desktop 裡的容器確認 Touka 真的在跑，因為 Touka 沒開時設定頁也可能是假的；poll 沒有章的 409「版本不符」當成連不上，不叫人重裝。打招呼只回應本機的 Host（擋網頁用 DNS 重新綁定連到本機）；容器裡的程式可以假造 Host，這層不是為它設的。從設定頁送開放請求只限產生配對碼的人本人，而且一定要帶信任的 Origin；Origin 只是多一層，不是瀏覽器的程式可以自己帶。小幫手重開後，能冒充 Touka 的一方截到的舊開放請求可以再送一次（仍要人按，受停收限制）。
- 配對鑰匙以明文存在 Touka 的 `local_bridge/pairing.json`（列為底線的金鑰檔，代理人讀它要人核准），Touka 的資料備份裡也有它；配對碼可能留在剪貼簿歷程。同一台電腦的其他帳號或同步工具讀得到 Touka 資料夾時，可以在 Touka 沒開時冒充它，在底線內不跳視窗搬刪，所以「照 Touka 的模式核准」預設不勾。協議第 5 版起，讀得到它也算得出打招呼與 poll 回覆的章，可以讓小幫手送出權杖；這台電腦的 `D:\` 給 Authenticated Users 修改權，Touka 資料夾很可能繼承，所以本機執行（ADR-0353 PR 4）開始之前，要先收緊 Touka 資料夾的權限。洩漏時在設定頁換新配對碼。
- 租約（ADR-0353 PR 3c-1、3c-2，小幫手 0.8.3；PR 4 起才用來跑程式）：只有人在電腦前，從系統匣選「開始租約」、在確認框按確定才開得了，一次 7 天；Touka、網頁開不了也叫不出確認框。**不用輸入任何驗證**（維護者 2026-12-16 選的），所以擋不住：坐到沒鎖的電腦前的人，以及能在同一個桌面送滑鼠鍵盤的程式（同一個帳號的程式、用別的帳號開在同一個桌面的程式、遠端桌面、會操作電腦的 AI）；同一個帳號的程式也能直接改 `%LOCALAPPDATA%\ToukaLocal` 的租約檔。自動收回：改密碼、登出所有地方、停權、不再是管理員、續期卡被偷用、還原備份，小幫手下一次連上時結束；在小幫手貼上新的配對碼時馬上結束。**在設定頁解除配對或產生新的配對碼，不會馬上停**：小幫手那邊還是舊的配對，最多 10 分鐘後才暫停；要馬上停，按系統匣的「全部停止並收回租約」；超過 10 分鐘沒收到 Touka 的帳號標記（例如偷到登入狀態的人先解除了配對）就暫停。**被入侵的 Touka 伺服器**可以假裝帳號沒有變、也能假造 Auto 與 YOLO 的放行，這時改密碼沒有用，要按系統匣的「全部停止並收回租約」。還原備份會把之前撤銷的登入一起帶回來，還原後先登出所有地方再開租約。收不回的少數情況（容器時鐘往回跳、換 `TOUKA_AUTH_SECRET`、不經還原腳本換掉使用者檔、小幫手沒連上時降級又升回管理員）見 ADR-0353。時鐘被往回調超過 2 分鐘會結束租約，但小幫手沒開的期間把時鐘撥到看過的最晚時間之後偵測不到（要管理員、碰得到電腦的人，或開機時對時間同步動手腳）。結束紀錄寫不進去、或租約檔讀不到時按了收回，都改成刪掉租約檔；連刪都刪不掉（例如被別的程式獨占開啟）時，小幫手開著的期間會一直重試，讀得到就結束那筆租約，主視窗與結束小幫手的確認框也會請你手動刪；不刪就結束小幫手，或小幫手在那之前被強制結束、登出、關機（「按過收回」只記在記憶體），下次開啟時租約可能又出現。電腦時間先被調快、再被時間同步校正回來超過 2 分鐘，也會結束租約（往安全的方向）。系統匣建不起來時開不了租約。
- Touka 資料夾的權限檢查（ADR-0353 PR 4a，小幫手 0.11.0）：這台電腦的別的帳號讀得到或改得到 Touka 資料夾、它的第一層或配對鑰匙時，不能開租約、開著的暫停，主視窗給一行收緊的指令；小幫手自己不改權限。檢查不了（連結、特殊名稱、網路磁碟）或磁碟記不住權限（FAT）也不能開。資料不在 Touka 資料夾的 `data`（或 `.env` 沒寫明）、又有讀不到的掛載位置時也算檢查不了；這種設定下，別的帳號在工作區放一個同名的鑰匙檔，能讓小幫手也叫人收緊工作區。**第二層以下不看**（收緊指令要用系統管理員身分貼，一般的改不到系統管理員建的檔，也不會報錯），而且看不出收緊之前程式有沒有被改過：曾經有別的帳號用過的電腦，收緊後要換掉配對碼、`.env` 的金鑰，並把程式重新下載到新的資料夾。擋不住：同一個帳號的程式與系統管理員；收緊前就打開著的檔案（重開機就沒了）；磁碟快照裡的舊權限；搬了 Touka 卻沒重裝小幫手（看的還是舊位置）；被攻破的 Touka 謊報資料在哪裡。檔案工具不受影響。
- 照模式搬走的資料夾之後又在裡面新建檔案，小幫手的「復原」會跳過它，要自己搬回（檔案沒有遺失）。
- 一個檔案被核准搬走之後，代理人可以在原位置新建同名文字檔（新建不用核准），等於換掉內容，舊內容還在新位置。ADR-0317 起 7 天內被搬走或刪掉的位置不能新建，7 天之後仍可能發生。
- 一行指令安裝（ADR-0329）用兩層 sha256 鎖住安裝腳本、小幫手檔案與 Python，但那一行本身的可信度只能靠來源：Touka 資料夾裡的 README 代理人改得到，fork 的 commit 也能用官方 raw 網址取到。照被改過的副本或靈魂給的指令貼上，惡意程式會以使用者的權限在容器外執行。README 要求只從 GitHub 官方頁面複製，協議不符的訊息也提醒；確認 commit 只能證明版本，看不出這一行其他地方被改。
- 小幫手的一鍵更新（ADR-0358 B，小幫手 0.10.0）：來源證明只有到 GitHub 的加密連線，後面每個檔再核對指紋；要人在主視窗按才下載與換上，Touka 與靈魂叫不到，只升不降。擋不住拿得到這個 repo 推送權的人、能在這台電腦裝憑證的人，以及把連線擋掉（7 天查不到會通知）。GitHub 帳號或 repo 改名、刪除前要先發一版換掉寫死的位置，不然別人註冊同名就能發版。新版一開就壞時，啟動檔先問人才換回上一版，上一版少了安全修補就不問。
- 小幫手的版本資料夾（ADR-0358，小幫手 0.9.0）：啟動檔每次打開前核對目前那一版和指標的指紋完全相符，擋的是裝到一半、檔案壞掉、混進別的檔。擋不住同一個 Windows 帳號的程式（它改得到啟動檔），也不核對 `app\` 與 Python 資料夾，更不證明這一版是官方的。換回上一版要人在主視窗按；換到少了安全修補的版本會警告，租約會結束，但擋不住人執意換；警告只和上一版比，連裝兩個舊版之後就沒有了。`SECURITY_LEVEL` 要靠改的人記得加一。
- 系統匣（ADR-0338）：被攻破的 Touka 能讓圖示變色，並觸發固定字的 Windows 通知（每種狀況各自 10 分鐘冷卻，只在主視窗收著時）。協議第 5 版（ADR-0353）多了「對方不是 Touka」「Touka 比較舊」「要重新配對」「配對換了」四種需要人處理的狀況；它們來自沒驗證過的回答，所以 Touka 沒開時佔住埠的程式也觸發得到（字一樣固定；這兩種與「尚未配對」先請人確認 Touka 真的在跑，再提醒只貼設定頁產生的配對碼）。字、選單與按鈕都改不到。能力邊界為系統匣開了 Tcl 窄口，交給 Tk 的按鈕值在執行時再核對；邊界的 AST 規則擋不小心，主視窗的一般回呼沒有執行時核對，刻意的繞法靠審查。
- 可以跑程式的資料夾（ADR-0353 PR 3b，小幫手 0.8.1；這一版只能設定，還不能跑程式）：只能在小幫手主視窗設，Touka 端只能收回。位置規則擋已知資料夾、使用者資料夾、小幫手與它的 Python、Touka 資料夾、掛載來源，以及 PATH、PSModulePath、PYTHONPATH、NODE_PATH、HOME、XDG_CONFIG_HOME、GIT_CONFIG_GLOBAL、GIT_CONFIG_SYSTEM、GIT_EXEC_PATH、GIT_TEMPLATE_DIR、PYTHONHOME、PYTHONUSERBASE、PYTHONSTARTUP、TEMP、TMP（行程、HKCU、HKLM）與 PowerShell、git 設定檔所在的地方。擋不到的有：設定檔「內容」裡的路徑（git 的 `include.path`、`core.hooksPath`、`core.sshCommand`，PowerShell profile 裡載入的檔）、名單外的環境變數（`NODE_OPTIONS`、`GIT_SSH_COMMAND`、`EDITOR` 等）、cmd 的 AutoRun、App Paths 與檔案關聯；指到資料夾裡程式的開機啟動與排程工作；你自己去執行裡面的檔案；權限特殊的一般檔案（只檢查資料夾與自動執行檔，檢查也只看一般的允許項目）。確認框請人先拿掉這些指向，並寫明不要用自己的身分執行裡面的東西。
- 籠子與資料夾的權限（ADR-0353 PR 4b，小幫手 0.12.0，不發布；還不能跑程式）：開放成可以跑程式時建一個 AppContainer 身分，把資料夾改成只有使用者、SYSTEM、Administrators 和它能用；拿掉時先讓籠子作廢，再逐項整理，整理不到的、曾經開放給別人的列在主視窗；別的程式拿著資料夾不放時，身分照刪、視窗不會停住。擋不住：同一個帳號的程式與系統管理員；設權限之前就映射進記憶體、或拿著改權限、寫屬性把手的（重新開機才會斷）；用 `move` 搬進來、帶著原本權限的檔（籠子讀不到，別的帳號可能還改得到）；開放期間籠子把自己的檔開放給別人，要到收回才會發現；外面也有名稱的硬連結（不改，列出來）。籠子留下的檔名只拿來顯示，框起來、標出看不見的字。
- 跑程式的工作（ADR-0353 PR 4c-1，小幫手 0.13.0，不發布；還不能跑程式）：小幫手看得懂、照順序核對、向 Touka 要一個蓋過章的確認，最後一律拒絕。章有自己的用途，綁指令、資料夾、租約、帳號標記與誰決定的；網頁上按的卡片不算。擋不住的和其他章一樣：讀得到配對鑰匙的程式蓋得出對的章，所以 Touka 資料夾權限太寬時不跑。開租約的確認框會列出使用者與系統環境變數裡像金鑰的名稱（不讀值，用字猜，會漏）。
- 在籠子裡跑程式（ADR-0353 PR 4c-2，小幫手 0.14.0，不發布）：程式在 AppContainer（LPAC）裡跑，使用者的檔案裡只碰得到開放的那個資料夾，碰不到使用者的桌面畫面與剪貼簿；讀得到 Windows 與部分程式的檔案、使用者存在登錄檔的環境變數，與 Windows 的使用紀錄（最近開過的檔案、「執行」打過的指令等）；建立當下就在 Job 裡，按停止、收回、租約結束、小幫手關掉都會結束它。每次恢復執行前核對權杖與桌面，不對就不跑。籠子只給上網與讀登錄檔兩個能力，叫不到籠子外的 COM 元件（2026-12-19 實測）；指令用 `cmd` 跑、整串放在環境變數，固定的步驟裡沒有指令與資料夾名稱；Python 的補丁放在籠子只能讀的資料夾，每次核對。擋不住的：上網、佔用 CPU 與顯示卡、寫滿那個資料夾所在的磁碟；萬一有程式逃出 Job 又鎖住自己，小幫手看得出來但停不掉，會停用並請使用者登出。
- 位置規則比對實際位置，但只在開放與每次判斷能不能用時檢查；兩次檢查之間有人把資料夾換成連結，要等下一次判斷才會暫停。走訪不跟隨連結，遇到連結、硬連結、讀不到的資料夾就整個拒絕。
- 「改成可以跑程式」走訪到確認之間，原本那筆一般開放還能被檔案工具寫入；基準是人看過的那一份，之後才放進去的檔要靠 PR 4 開放時的再走訪比對。被攻破的 Touka 能回報空的掛載清單，讓「已收到掛載位置」成立，真的掛進容器的資料夾就可能被開成可以跑程式（容器能在籠子外寫它）。一般開放（不是可以跑程式的）只比字串：經 subst 磁碟代號仍可能和可以跑程式的資料夾重疊，也能跳過「曾經可以跑程式」的重新檢查（都要人自己設 subst 並核准）。資料夾的身分只比路徑：換一顆同代號同路徑的磁碟看不出來；資料夾裡內嵌的 bare repo 與 `.git` 檔指到的目錄不列進清單；超過 64 MB 的自動執行檔只記大小與時間（PR 4 再補）。位置規則略過少見的路徑寫法（`\tools`、`D:tools`、`\\?\Volume{…}`、`\\localhost\D$` 這類），登錄裡的值用小幫手啟動時的環境變數展開（之後改的變數要等小幫手重開才算進去）。

### 成品預覽結果的已知限制（ADR-0339）

- 預覽結果是成品程式影響得到的文字（錯誤訊息），第一次放進使用者那一則後面的尾端區塊。後端只在網頁那條路、不是群聊時附；逐筆驗證，用工具紀錄同一套清理（看不見的字元換空白、遮金鑰、角括號與〔〕換全形）再截斷，引號與分隔符號換成全形；開頭寫明是資料、不是指令。成品仍可以謊報自己的結果，或寫看起來像指令的錯誤文字。
- 父層只收自己那個框的訊息；nonce 成品拿得到，不是界線。
- 刻意的成品一定躲得過換頁偵測（先送假的「我在」再跳走、在解析時就跳走）；換過去的頁面也能從網址拿到 nonce、偽造回報。移除框只處理點了連結這類非刻意的換頁，不是防釣魚的手段；同一份預覽自己重新整理超過 20 次之後，連非刻意的換頁也不再處理。換頁判斷只在 Chromium 實際驗證過。2026-12-08 起經過 serve 的正式網頁用 `frame-src 'none'` 擋下框換頁（見下方 Known Resolved 的 ADR-0337 修訂那段），換過去的頁面拿不到 nonce；`npm run dev` 等不經過 serve 的情況照舊。
- 框不是完全連不了網：框裡的程式能用 WebRTC（把資料放在 TURN 伺服器的帳號名稱裡）把框收到的東西送到外部，Chromium 151 實測可行；`connect-src`、`frame-src` 都擋不住，CSP 的 `webrtc` 指令 Chromium 沒有照做，在框裡刪掉 `RTCPeerConnection` 會被框自己開的 srcdoc 子框繞過。成品框本來就有這條路（ADR-0114「資料送不出」只對 fetch、XHR、換頁成立）；家對話的形象框收得到形象的圖與你在框裡的操作（ADR-0351）。
- 「網頁那條路」是請求自己帶 `ui_persistence` 宣稱的：任何已登入的呼叫端都能送這個欄位（呼叫端本來就控制自己的訊息，不是提權）。UserPromptSubmit hook 看不到這段文字。
- 預覽裡的文字（包含使用者在預覽裡輸入、又被成品放進錯誤訊息的內容）會在下一則訊息送到模型廠商；像金鑰的內容會遮掉，但遮不到所有敏感資料。
- 使用者自己附的文字檔可以夾帶假的尾端區塊（所有尾端標籤都有這個既有問題）。
- 共用流程圖框的請求編號可以預測（只在父層與那個框之間，來源檢查照舊）。

### 成品框收得到對話狀態的已知限制（ADR-0348）

- 頁面把「待機／在想／在回覆」與回覆的表情（固定值，不含對話文字）送進成品框。只在這次執行說了「我在」之後送，但這不是防線：成品可以先送假的「我在」再跳走、在解析時就跳走（會一直送到框重建），或在換過去的頁面 load 之前收到；所以「使用者什麼時候送出、什麼時候在回覆」的時間點與表情，可能即時送到成品跳去的外部網站（要配合框能自己換頁，見上一節；經過 serve 的正式網頁 2026-12-08 起擋下換頁，但 WebRTC 仍送得出去，見上一節）。
- 點擊送回對話（修訂 B2）：開放的對話裡使用者打開開關後，框在真人點擊後能讓頁面送出一輪（焦點要是真人點進框的：框自己搶焦點後落進框裡的按鍵不算，但真人點進框後焦點留在框裡時按的鍵也算）。送出的句子由頁面寫死、只來自部位名單，不附預覽結果，所以框寫不了送進模型的字；但一次真人點擊後的 5.5 秒內，框可以自己多加部位或次數。每分鐘最多 3 輪，每一輪照用模式與工具，所以 YOLO 不開放、接法建議 Manual 只給記憶工具。真人判斷只在 Chromium 驗過；頁面上其他子框的真人操作也算數（目前流程圖框是隱藏的；真人點過她之後焦點沒回到頁面就點了瀏覽器擴充功能插的框，那次操作也可能算成點擊）。

### 開發者通道的已知限制（ADR-0335，暫時功能）

- 開發者憑證存在 repo 以外的檔案；同一個使用者跑的其他程式讀得到它，拿到就能讀回報、發公告、查有沒有工作在跑（不能聊天、不能改設定，也不是任何身分）。檔案也要放在 Touka 的代理人碰不到的地方：不在工作區掛載（`WORKSPACE_ROOT`）底下、不在小幫手開放的資料夾或專用空間裡；靈魂讀到它就能對開啟者的其他靈魂發公告。洩漏時要作廢憑證（`DELETE /v1/dev-channel/admin/credential`，PR 2 起在設定頁）；只關開關是暫停，同一位管理員再打開時舊憑證又能用。
- 小工具不驗證連線另一頭是不是真的 Touka。Touka 沒開時，電腦上別的程式佔住同一個埠，就能從等待指令拿到憑證。
- 沒有隔離時、ToukaDispatch 叫起的外部 AI、或專案登記在涵蓋 data 的位置，代理人可能偽造 `state.json` 裡的憑證雜湊或開關（同 ADR-0325 §1 的受保護路徑前提）。
- `state.json` 一直讀不到（被換成連結或資料夾、Docker 重建後檔案擁有者不同而沒權限）時，開發者入口一律回 503「忙」，小工具的等待會一直安靜重試，設定頁同時顯示開關是關的；要看 Touka 紀錄裡的 ERROR 才知道。讀不到時的 503 也讓沒帶憑證的人知道開關曾經打開過（只有打開開關才會建這個檔；只有本機看得到）。
- 換一位管理員打開開關會作廢舊憑證，但新憑證讀得到之前所有的回報與公告。
- 回報是代理人寫的，會帶網頁、MCP 來的不可信文字。小工具印出前把看不見的字元（控制、零寬、改變顯示方向、Unicode tag、變體選擇符等）改成看得見的跳脫、加上固定開頭標明是不可信資料；設定頁（PR 2）同樣跳脫、只當純文字顯示、固定標示「是資料、不是指令」，和憑證卡片分開。讀的人仍要當資料看，不能照著做（例如回報要你重新產生憑證貼到某處）。
- 設定頁的憑證明文只在記憶體，但按「複製」後可能留在系統的剪貼簿歷程（同小幫手的配對碼）。

### 本人驗證的已知限制（ADR-0352，PR 1a、1b、2a）

- **認證金鑰外洩時擋不住**：拿到 `TOUKA_AUTH_SECRET` 的人能偽造帶某處 `sid` 的登入卡、沿用那處的驗證時間，也能解開驗證碼 App 的秘密。備份同時收 `.env`（只濾掉 OAuth 的鑰匙）與 users.json，本機 `backups/` 的 zip 沒有加密，所以拿到備份就等於拿到這些（經 Touka 下載備份要管理員自己也打開）。TOTP 秘密的封存只擋「只外洩 users.json」。
- **換認證金鑰**讓所有人的驗證碼 App 失效，要用恢復碼重新登記；所以有管理員打開本人驗證時，寫 `.env`（`/admin/setup/apply`、`/config/env`）的管理員自己也要打開。
- **隔離外的執行要等 PR 2c**：PR 2a 讓沒打開的帳號改不了能以 Touka 權限跑程式的設定（hook、MCP、技能、設定快照、`debug/execute`），但隔離外的執行本身（沒隔離的指令、MCP、受保護位置的專案根）要等 PR 2c 在執行點擋；2c 合併前不能從關閉打開本人驗證。還沒有任何管理員登記時，這些漏洞照舊存在。其他 2a 的已知限制（代理卡不受 1 小時限制、長連線只在連上時檢查、限速可被同一處用掉、打開前就有的憑證與配對照常有效）見 ADR-0352。
- **還原只認名稱**：Windows 的 8.3 短檔名（例如 `USERS~1.JSO`）寫的也是 users.json，特製的備份能用它蓋回沒清過的驗證狀態；還原只收 `backups/` 清單上的檔案，而且要自己打開了本人驗證的管理員才能做。
- **帳號層暫停可以被拿來鎖人**：偷到一處登入狀態的人可以一直打錯，讓整個帳號的驗證暫停（每次最長 1 小時）。「登出所有地方」能踢掉他，但不會清掉帳號層的計數；恢復碼不受暫停影響，成功後歸零。同一處的竊賊也能用掉那一處的恢復嘗試次數，在同一個瀏覽器重新登入就會換掉那一處。
- **時鐘往回跳**：同一組碼不能重用的紀錄會讓驗證碼 App 一段時間對不上，要等時鐘追上或用恢復碼。
- **退回舊映像**：舊版本會丟掉本人驗證的欄位，等於關掉、恢復碼作廢，要重新登記。退回只有 PR 1a 的映像時，還原後待確認的驗證碼 App 會直接變成能用的、通行密鑰被忽略；退回前先重新確認或移除待確認的方式。
- **通行密鑰只能從 `http://localhost:網頁埠` 用**（RP ID 寫死 localhost）；用 IP 或其他網址開時只能用驗證碼 App。通行密鑰用 `none` attestation，排除不了軟體驗證器謊報「有驗證使用者」；只有帳號本人（密碼或當下驗證）能登記。
- **還原的後果**（1b，12/15 修訂）：還原前才有的方式帶過來但要重新確認（不再消失），恢復碼只留兩邊都有的。所以還原本人驗證上線前的備份（目前所有備份都是）後，已登記的帳號都要在主機上做管理員重設（`step_up_reset --user-sha=<指紋>`，還原報告會印），包括執行還原的管理員；重設後沒登記，管理員也這樣時全系統規則會放寬。帶過來的方式可能是入侵的人加的，不認得的要移除。備份之後被刪的帳號會隨還原回來（含備份的密碼、登入狀態與 `.env` 的金鑰），報告列成 `appeared`。還原前的 users.json 讀不到或算不出來時整個不還原；查過原因後可以加 `--treat-snapshot-unreadable` 再還原，代價是還原前的方式都不帶、可能每個帳號都變成沒登記。還原報告的安全格式只管 stdout。
- **拿著你裝置的人在你移除它之前能重發恢復碼**；放棄的恢復讓舊方式最多停 10 分鐘（做得到的人本來就能直接完成恢復）。
- **經 Touka 還原與 Proxy 同時寫 users.json** 沒有跨行程的鎖，可能互相蓋掉（既有問題，另外處理）。

### git 的已知限制（ADR-0341）

- 底線 F8（推送、開 PR、改 git 紀錄、分支或設定只有人能核准）只看終端指令的文字，擋不住刻意混淆：靈魂先寫腳本再執行、用變數或 `eval` 拼出指令、或另外裝了能推送的外掛工具（MCP 不經底線）就管不到；執行器能上網，推到不需要帳號的地方不需要憑證。
- 名字另外取的不追：`alias g=git` 之後的 `g push`、`hash -p`、shell 函式、複製或連結成別的名字、`.cmd`／`.bat` 包一層；PowerShell 的 `$null = git …`、`. git …`、`Start-Process git -ArgumentList …`；名單以外的包法（`docker exec … git commit`）。這些只剩「任何位置」那層看得到的推送一類。
- cmd 的 `^`、PowerShell 的反引號只在 git 一類的詞上當成跳脫看（`g^it`、``g`it`` 直接算 F8）；寫在子指令或選項裡時照一般字元比，指令位置那層當成認不得的子指令而算 F8，任何位置那層看不出來。參數展開（`${x:-git}`）、`$(printf …)` 組出的指令名、編碼不追。
- 白名單裡的子指令（`git diff`、`git log`…）仍可能照 repo 已經有的設定執行程式（`core.fsmonitor`、`diff.external`、`diff.*.textconv`、`filter.*`、`core.pager`）；終端裡寫設定的 `git config`、帶值的 `-c`、`GIT_` 環境變數與 `--ext-diff`、`--textconv`、`grep -O` 這類選項都是 F8，但靈魂直接改 `.git/config` 檔案不經底線。
- F1–F7 的指令位置還不認 shell 保留字與合寫的 `-lc`（`if rm …`、`bash -lc 'rm …'`），是後續任務。前綴解析每段只把前 2 個帶值選項後面的字也當指令試（選項表寫錯、第 3 個之後真的是指令時認不出來；照「是值」往下找仍會找到後面真正的指令）。
- 「任何位置」那層會多擋：`echo "git push"`、`echo '$(git commit)'`、提到 `gh pr` 的字串、搜尋 `git -c` 的指令、包裝指令後面恰好出現 `gh`、`tea` 這類詞、heredoc 內文或一般文字裡的 `hub`、`tea`（`This hub repo …`）、直接執行 `git-` 開頭的腳本，都要人核准；內嵌或包裝指令疊超過 3 層時看得到 git 一類的詞就算，包裝指令還加上萬用字元。`GIT_PAGER=cat git log`、`xargs git add`、`git status && bash`、`git config user.email`（舊寫法的讀取）也照「看得到就算」多擋；包裝指令後面 `./`、`~/` 開頭、最後一段是 `hub`、`tea`、`gh` 或 `git-*` 的路徑（`npx eslint ./src/hub`）、`git ls-files | xargs grep -l sh`、沒加引號又有 `$(…)` 的 heredoc 內文裡的 git 一類的詞、`mkdir -p src/{a,b} && git status`、`echo ${name,,} && git status`、引號裡有不成對括號的 `$(…)` 又有 git 一類的詞、疊 4 層包裝又有萬用字元（`uv run npx watch flock /tmp/l ls *.txt`）也會被擋。
- 刻意混淆的寫法認不出來：ANSI-C 引號 `$'\''` 讓拆句判斷錯、`{fd}>/dev/null git …`、`env -vS'…'`／`env -iS'…'`／`env -a`、`exec -a x git …`、`time { …; }`／`time ! git …`、不換行空白（U+00A0）或垂直定位字元接 `#`、變數組字的大括號 `{$x,g}it`；cmd 不把 `#` 當註解、PowerShell 的區塊註解 `<# … #>`（只在 Windows 原生模式，推送仍由任何位置那層擋）；命令字串本身以 `+` 或 `-` 開頭（`bash -c -- '+x; git reset --hard HEAD~3'`、`script -qc '-x; …' /dev/null`、`su bob -c '-x; …'`）會被當成選項跳過（推送一類仍由任何位置那層擋，列為後續）。heredoc 只有加了引號的結尾標記、又沒交給 shell 或 `source` 時，內文才當資料不拆；沒加引號、內文有 `$(…)` 或反引號的照拆。
- 既有的遮金鑰規則（`utils/secrets.py` 與前端 `lib/chat/toolRecords.ts` 共用的 PRIVATE KEY、JWT 樣式）遇到特別排列的大量輸入是平方時間（安全審查實測 PRIVATE KEY 218 KiB 約 4.3 秒、JWT 64 KiB 約 0.49 秒）。git 計畫的新程式不用這兩條，舊的要前後端一起改，另列後續任務。
- `git_write`（PR 4a）：proxy 檢查之後、git 執行之前若 `.git` 被別的指令改掉，只有 tree 比對、`hash-object` 編號比對與 `update-ref` 舊值比對把關；`update-index` 會重讀工作區、套 clean filter，擋它的是 `--attr-source=<空 tree>`、`core.attributesFile=/dev/null` 與 `info/attributes` 的檢查；被拒時檔案內容可能已寫進物件庫（沒有引用，`git gc` 會清）；重置或刪除靈魂、執行器中途不能用時暫存區可能留著那次的項目（分支不動；按停止會停在下一步之前並還原，其他被拒也會還原，還原失敗時錯誤帶 `index_restored: false`）；金鑰掃描裡 HEAD 版本已經有同一種、同一段命中文字的不報（同一個檔裡重複或重新排列已經有的那一段不報），私鑰只看得到 BEGIN 標記，一律報；不能 commit 的檔名只看最後一段，`.aws/credentials`、`.docker/config.json`、`.kube/config` 這類要看路徑的帳密檔與 `id_rsa.bak`、`.old`、結尾 `~` 的備份名不擋（只剩金鑰掃描）；金鑰掃描只在有 BOM 時照 UTF-32／16 解碼，沒有 BOM 的 UTF-16、base64 與壓縮檔裡的金鑰掃不到；`core.filemode` 只看 repo 自己的 config，檔案照原樣 commit（不照 `core.autocrlf`、`text=auto` 換行）；雙向控制字元只在 `git_write` 的路徑與訊息擋，讀 git 的畫面照常列出；訊息裡的 U+2028 仍收（只是換行）；舊式 `PGP SECRET KEY BLOCK`、SSH1 與 age 的私鑰認不出來，金鑰中間夾零寬字元時掃描比不到；BOM 和內容的編碼不一致時掃不到；分支名稱裡的金鑰不掃（路徑裡的會擋，回 `blocked_file`）；只差大小寫的已有分支由同名檢查擋下（NTFS 上新建 `Feature` 會蓋掉 packed 裡的 `feature`，回 `bad_branch_name`）；每次 commit 與 new_branch 都讀整個 packed-refs（上限 8 MiB，超過回 `too_large`）。審批卡畫的是還沒驗證的參數：卡上 `paths` 一定排第一，但模型多帶、驗證才拿掉的鍵塞換行仍能把 `branch`、`message` 推到要捲動的地方（所有工具都有，後續小 PR 一起修）。`AUTO_MERGE`、`MERGE_AUTOSTASH` 這類不以 `_HEAD` 結尾的 git 名字仍能當分支名；遠端只在 config 設好、還沒有 ref 時，或之後才加的遠端，以它開頭的分支擋不到；只有 `origin/topic` 時建 `topic` 會改變 `git switch topic` 的結果，和檔名同名的分支會讓 `git checkout <檔名>` 切到分支；`.git` 最上層任何內容是 commit 編號的檔都會遮住同名分支（前提是有人寫得到 `.git`）。路徑掃金鑰會多擋 `sk-learn-pipeline.py`、`xox…-` 開頭、含 `Bearer ` 加 12 個以上字（會跨過 `/`）的名稱與用範例金鑰命名的測試資料，HEAD 已有的這類檔修改與刪除也擋（請使用者自己 commit）。路徑要 `isprintable()`（零寬字元、NBSP、全形空白的檔名不收），訊息不收所有 Cf（ZWJ emoji、軟連字號也不收）；`refs/<名稱>` 是資料夾時（如 `notes`）名稱也算被用掉；loose 已有 `topic/x` 時建 `topic` 回 `repo_invalid`；`FF FE 00 00` 開頭的 32 MiB 檔記憶體尖峰約 224～352 MiB，由 60 秒時限收住。
- git 畫面（PR 2）：人自己在靈魂寫得到的 repo 裡打 git（`git push`、`git status`…），git 會照 repo 裡的設定執行程式（`.git/hooks`、`core.hooksPath`、`core.fsmonitor`、`core.sshCommand`、帶 `!` 的 `credential.helper`、`remote.*.receivepack` 等），靈魂用檔案工具就寫得到（不經底線），例如 `pre-push` hook 把 commit 推到 main；推送提示不看這些（讀到的時候沒有不代表人打指令時沒有）。推送前先檢查 `.git/hooks` 與 `.git/config`，或用乾淨的 clone（側欄 git 區塊一定有一句這個提醒）。畫面上的 diff 不遮金鑰（只給有權看專案的人）。
- 看的工具 `git`（PR 4b）：輸出先跳脫（寫成 `\u{XXXX}`）再遮金鑰：`Bearer`、`Authorization` 與權杖之間是不換行空白這類特殊空白、金鑰中間夾零寬字元時遮不到；超過 8 KB、又剛好跨在 60 KB 截斷點或 4 KiB 分段重疊上的權杖可能沒遮。diff 片段裡沒有私鑰開頭標記時本體照樣顯示（`read` 也讀得到）；repo 內容放私鑰開頭標記或大量像金鑰的字串，能讓輸出後段被遮或整份不給（會說原因）。`.aws/credentials`、`.kube/config`、`credentials.json` 不在隱藏名單。commit 訊息第一行與作者名讀的時候就截到 1,000／200 字，跨在那裡的金鑰前段會顯示。

### 子代理的步驟與完整輸出的已知限制（ADR-0359）

子代理做了什麼（工具、參數、結果與它寫下的字）跑的時候在記憶體，做完存在 `data/temp/subagent_runs` 7 天，給畫面看；看得到派它的靈魂的人才看得到，無痕對話只給送出那一輪的人、不寫硬碟。看不到和沒有紀錄，回的內容、標頭與狀態碼一樣（花的時間沒有刻意拉平）。

- 金鑰照鍵名與樣式遮：名字像密碼而且值有引號的（`"password": "…"`、`password = "…"`、`os.environ["API_KEY"] = "…"`，JSON 裡再包 JSON 也算）、大寫的環境變數（`DB_PASSWORD=…`）、網址裡的帳密，以及 git 工具輸出的同一組金鑰樣式。這是盡量遮，不是保證：認不出來的會留在紀錄裡，例如沒有引號的 `password: …`、小寫的 `password=…`、數字或清單（`"password": 1234`、`"tokens": ["…"]`）、名字和值分開寫的（`{"name": "API_KEY", "value": "…"}`、`os.getenv("API_KEY", "…")`）、值在下一行的、環境變數的值裡反斜線後面那段、中間夾零寬字元的。給靈魂讀的全文（`data/temp/subagent_outputs`）是子代理的答案，不遮。
- 同一個靈魂的每位主人與管理員都看得到一般對話的子代理紀錄（同 `/v1/ui/activity`，ADR-0342 決定 14）。群聊例外要注意：別人開的群聊，成員靈魂的主人打不開那段對話，但看得到自己的靈魂在裡面派出的子代理。
- 一筆紀錄用對話編號加工具編號認。猜中別人這兩個編號的人，自己一派工就會把那一筆刪掉（內容看不到）。只放記憶體的 50 筆是全站共用，舊的會被擠掉。
- 刪掉對話或靈魂後，兩種紀錄最多再留 7 天就讀不到；檔案在下一次存紀錄或 Touka 啟動時刪掉。
- 隔離層級是 none 時，經人核准的未隔離指令讀寫得到這兩個資料夾（同 ADR-0324）。

### 代理人指令隔離的其他已知限制

- **AF_SMC 沒有處理**（ADR-0272）：沒有可靠的唯讀方法判斷主機能不能建立 SMC socket。【推測】SMC 連線退回 TCP 時，核心內部的 socket 可能不經過 Landlock 的埠檢查，因此有機會繞過封鎖埠；Docker 預設的 seccomp 不擋 AF_SMC。對策見 README_QUICKSTART 的隔離說明。
- **Landlock ABI 3～5 沒有隔開信號**（ADR-0272）：核心 6.2～6.11 上，執行器裡的代理人可以讓執行器伺服器停掉。結果會 fail-closed（之後的代理人指令一律要人核准），屬於阻斷服務，不會放寬權限；核心 6.12 以上（ABI 6）沒有這個問題。
- **proxy 自己的 HOME 與 `/tmp` 不在永不授權的範圍內**（ADR-0272）：admin 或 Debugger 可以把專案根設在工作區外。專案根涵蓋 proxy 的 HOME 或 `/tmp` 時，綁定這個專案、在 Touka 主容器內以檔案隔離執行的代理人指令，讀得到那裡的憑證，例如先前未隔離指令留在 `~` 的。`config/skills` 所有代理人都讀得到，`.mcp.json` 的 env 不要放金鑰。

### MCP workload OAuth 的一次性票（ADR-0273）

MCP 連線的 owner task 與訂閱 supervisor 的 context 已清掉 workload 一次性票，但握手期間複製出來的 transport 子 task 仍帶著它。這個功能在程式裡固定關閉（`HEARTBEAT_WORKLOAD_OAUTH_ENABLED = False`），目前不可利用；啟用 heartbeat workload OAuth 之前必須先修。

### 演化部署的審批範圍與設定競爭

部署核准只綁定 `server.py` 與 `requirements.txt` 的原始位元組雜湊，沒有綁定整個 `managed/<skill>`。建置或驗證留下的 `.venv` 內 `.pth`、套件及同名遮蔽模組仍可能在部署後執行；兩檔雜湊相同不代表全部執行內容經過人工審查。部署未改為全目錄快照或乾淨重建。

`_save_deployment` 與設定頁沒有共用讀改寫鎖；同技能鎖只序列化演化工具，並行存檔仍可能覆蓋別人的設定。

Windows 的 JailedWriter 只提供可繞過的寫入配額，不是檔案讀取或程序隔離；唯讀開啟與整數 fd 直接通過，`os.open`／`io.open` 等亦可繞過。Windows 仍依未隔離執行的人類同意閘門控制。

### 演化建置與驗證的殘留程序

本機 Landlock 下，建置或驗證的孫行程若以 `setsid` 離開原程序群組，可能存活到雜湊核對或部署之後，並在退出前繼續持有 `managed/<skill>` 的寫入權。技能鎖與部署後凍結不撤銷既有程序的權限。

### Debian 系統套件（liblzma5）

映像內 Debian 套件改由建置時 `apt-get upgrade` 取得官方安全更新（ADR-0238）；先前對 liblzma5 `5.8.1-1+deb13u1`（TEMP-1147318-639065／GHSA-5qpq-xqfv-j9pg）的 `RISK_ACCEPTED_DEFERRED` 追蹤隨該管線退役而結束，之後以一般 Debian 更新重新確認。

### Guard #23 的公告例外（ADR-0321）

沒有修補版、只出現在開發與測試工具裡的 high／critical 公告，經維護者核准可以暫時放行：每筆只寫一則 GHSA 與核准時的嚴重度、只在核准到到期之間生效（最多 14 天）、只在 full 範圍生效，runtime 範圍從不套用；套件的 high／critical 原因全都在例外內、而且不比核准時嚴重才放行，到期就照常擋。清單在 `scripts/guard_node_cve.py` 的 `ADVISORY_EXCEPTIONS`。

目前沒有例外；下表是歷來的例外紀錄。

| 公告 | 範圍 | 核准 | 到期 | 理由 |
| --- | --- | --- | --- | --- |
| GHSA-fc5q-39xc-vjpf（picomatch ≤ 4.0.7，正規式讓程式卡住，high） | Chat、IDE 的 full 範圍（vite、vitest、knip、fast-glob、vsce 等開發工具；runtime 範圍 0 筆） | 2026-11-18 維護者 | 2026-11-24 移除：公告 2026-11-18 撤回，npm audit 不再回報；目前沒有例外 | 2026-11-18 沒有修補版；要利用得能提供比對規則，這些工具的規則都來自 Touka 自己的設定檔 |

### Node 依賴的 moderate advisory

Guard #23 以 HIGH／CRITICAL 為阻擋門檻；moderate／low 隨上游相容修正版、滿冷卻期後更新。2026-10-25 這批（hono、ip-address、vitest、smol-toml、IDE 的 MCP client）見依賴表；fast-uri 在 2026-10-27 那批升到 3.1.9、@hono/node-server 在 2026-11-06 那批更新（都見依賴表）；還剩五項（2026-11-06 查；dompurify 內嵌版 2026-12-04 加）：
- katex（Chat runtime，經 mermaid；GHSA-238p-pmpm-9mq7，low，要先有別的原型污染才能利用）：mermaid 11 要求 katex `^0.16.45`，修正版 0.18.2 不在範圍內；mermaid 12.0、12.1 仍要求 `^0.16.47`，要升到 mermaid 12.2.0 以上（大版本）才有。而且流程圖沙箱框實際執行的是 `mermaid.min.js` 內嵌的 katex 0.16.45（`scripts/build-artifact-runtime.mjs`），只改 lock 不會改到它。mermaid 12 會重新排版與換色、要求 Safari 17.4 以上，列為之後的候選，暫不處理。
- minimatch（Chat、IDE dev：ESLint 的 typescript-estree、ts-morph、shadcn、IDE 打包工具 `@vscode/vsce` 與它的 glob 13；GHSA-g3hv-75wg-m249，medium，要能自己提供比對規則才能利用）：修正版只有 11.0.1 以上，官方沒有補 10.x，上游最新版仍要求 `^10`。minimatch 11 把比對段落從正規式改成 Matcher 物件，glob 13 用 `instanceof RegExp` 判斷，跨主版 override 會讓 vsce 打包時漏檔，所以不換；Touka 的比對規則都來自自己的設定檔。
- deepmerge（Chat dev，經 shadcn；GHSA-gcqx-w48m-w2h4，low）：官方沒有修正版（最新 4.3.1）。
- dompurify（`mermaid.min.js` 內嵌的 3.4.0，流程圖沙箱框實際執行的那份；`scripts/build-artifact-runtime.mjs` 原樣複製）：不在 lock，Guard #23 看不到；3.4.0 之後的公告（含 GHSA-qm7q-q8h9-jg8q 與 GitHub 標 high 的 GHSA-hrxw-jjj6-2g2j）都沒修，要等 mermaid 換內嵌版本。不受影響的理由：只在沙箱框裡跑，畫好的 SVG 回到頁面前會再經過 lock 裡 3.5.0 的 `sanitizeMermaidSvg`（`ArtifactView.tsx`）；mermaid 傳字串、沒開 `SAFE_FOR_TEMPLATES`、`IN_PLACE`、`CUSTOM_ELEMENT_HANDLING`，也沒用 `setConfig`；圖裡 `%%{init}%%` 寫的 `dompurifyConfig` 不在 mermaid 的設定鍵清單裡，整個會被 `sanitizeDirective` 刪掉；也沒有模板引擎。
- @hono/node-server（IDE，經 `@modelcontextprotocol/node` 打包；GHSA-rmxm-3fg6-px4f，medium）：只影響 `serveStatic`，IDE 沒有用、打包內容也沒有它。1.x 沒有修正版，2.1.3 以上要先把 `@modelcontextprotocol/node` 升到 2.1.2，連帶 server 2.4；IDE 用的 `toNodeHandler` 根本不呼叫這個套件（依據見下方依賴表的 @hono/node-server 列），所以不為這則換 MCP 套件。

---

## Known Resolved Vulnerabilities

以下是歷次內部審計與修補的紀錄。C1–N12、P1–P34、DA1–DA28、SP1–SP8 這類編號是當時審計批次裡的項目代號；設計與取捨寫在各項附的 ADR。開源之前的修補發生在私人 repo，文中的 PR 編號與 commit 在這個 repo 找不到。

### 設定檔讀不出來時被當成空的蓋掉，金鑰也會寫進紀錄檔（2026-12-19，ADR-0361）

| 弱點 | 修正與驗證 |
|---|---|
| 設定檔壞了一個字或當下讀不到時，存連線、機器人、群聊白名單、MCP 設定，靈魂裝技能，匯入設定，都會當成空的整份寫回：金鑰、其他 MCP 伺服器與它們停用的工具一起消失。MCP 有一台寫錯時，設定頁顯示空清單，接著存檔就刪掉全部；警告把整個條目（可能有金鑰）寫進紀錄檔。存檔寫到一半出錯會留下半截的檔 | 讀不出來就拒絕寫回並說出哪個檔、哪裡，不帶內容；寫錯的那台照原樣保留，點名才刪；存檔改成先寫好新檔再換過去。`tests/unit/test_config_files_not_lost_security.py`、`test_mcp_broken_entry_security.py`、`test_config_save_is_whole.py` |
| 靈魂用 `edit_soul` 改自己的檔時，指名 `config.json`、局部替換、插入、復原都不查 JSON，漏掉靈魂的記號也照收，不分大小寫的寫法與短檔名還能繞過受保護的檔名（連刪除都行）：寫壞後它就不算靈魂，工具全部不見。接著在設定頁存檔會當成新建，舊對話全部失效 | 五個動作共用一套檔名與內容檢查；設定頁提醒後重建，不當成新建；設定壞掉的期間，別人不能把對話綁給它。`test_soul_self_edit_security.py`、`test_soul_primary_model_choice.py`、`test_soul_session_reuse_security.py` |
| 記憶診斷先把名字換成登記表裡相近的名字，會看到別的靈魂的資料大小與搜尋紀錄 | 只用已驗證的 ID。`test_diag_personal_drive.py` |
| 在 MCP 市集按「更新設定」時只看名稱就把舊金鑰帶過去：社群條目的名稱由發布者取，只差空白與連字號就是同一個鍵，裝過的金鑰會交給別人的程式或網址。安裝視窗也會留著上一個項目填過的值，接著裝別的項目時一起送出。停用的伺服器也會被更新打開 | 只有精選與官方的條目沿用，由後端判斷、畫面提示重填；換項目時視窗清空；停用與工具限制一律保留。`test_mcp_update_keys_security.py`、`ToukaChat/e2e-real/config-unreadable.spec.ts` |

殘餘：整份取代的設定匯入仍會換掉讀不懂的檔（這是救回的路），會警告哪些帶不回來。

### 換帳號後，上一個帳號的請求會用新帳號的卡重送（2026-12-17，ADR-0144 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 請求送出後登出、馬上在同一頁換帳號登入，或別的分頁換了帳號（續期 cookie 是共用的）：舊請求的 401 讓前端續期，再用新帳號的卡重送上一個帳號的請求，寫入的動作可能記到新帳號名下。送出前等續期、舊路徑 404 改打 `/v1` 也有同樣的空檔。續期 cookie 剛好被晚到的登出回應清掉時，剛登入的人會被踢回登入頁 | 一個請求只認送出它的那次登入（憑證世代）：換過登入就不續期、不帶新帳號的卡送出或重送，原樣回傳。測試：`ToukaChat/src/lib/__tests__/connections.session-expiry.test.ts`、`ToukaChat/e2e-real/refresh-sessions.spec.ts` |

殘餘：登出或續期的回應比新登入晚到時，新登入的續期 cookie 仍會被清掉或換成舊的，重新整理或 1 小時後要再登入一次。

### 按停止之後，剛放行的動作仍會在背景做完（2026-12-16，ADR-0318 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 停止端點只殺得到已經登記在這段對話的行程。剛放行、還在準備啟動的指令（含背景、舊核准視窗），互審的驗證指令，安裝技能、部署能力與演化的後續步驟都會跑完；停止之後才按的核准也算數。心跳在跑時按停止、接著送的訊息清掉旗標，它會繼續問模型、跑工具。`git_write` 相反，會被從中間殺掉，可能留下 `index.lock`，之後每次 commit 都失敗 | 工具開始之前、指令啟動之前與登記之後、`git_write` 每一步之前、核准之後、演化每一步之前都再看一次這次執行自己的停止起點；驗證指令登記在對話底下、停止端點殺得到；核准視窗與卡片收掉；`git_write` 停在下一步之前並還原暫存區。`tests/unit/test_stop_before_start_security.py`、`test_git_write_security.py`、`test_main_loop_retry.py` |

殘餘：已經開始的其他工具（寫檔、抓網頁、MCP 呼叫）照舊做完；已經跳出來的 MCP 表單停止後仍可回答；停止後半秒內按的安裝核准畫面會說成功，但不會安裝。

### 還原較舊的備份會悄悄關掉本人驗證（2026-12-15，ADR-0352 決定 17 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 還原比備份新的安裝時，還原前有、備份裡沒有的本人驗證方式整個消失、沒有提示；目前所有備份都比本人驗證早，還原一次就等於關掉每個帳號的本人驗證。還原前的 users.json 讀不到時當成重灌，留下備份的恢復碼；印出的內容含 email 與檔名原文，整塊貼進終端機可能被執行；找不到備份檔時結束碼是 0 | 還原前才有的方式照模型格式重建後帶過來並待確認（入侵者加的也用不了：重新確認要能用的方式、密碼與方式本身的證明），恢復碼仍取交集；寫任何東西之前先把所有 users.json 成員用同一份快照算好，讀不到或算不出來就整個不還原，出路是 `--treat-snapshot-unreadable`（不留備份的恢復碼）；寫出後印每個帳號的報告，指令以外每行以 `# ` 開頭、欄位白名單轉碼，指令只放帳號指紋；`step_up_reset` 加 `--user-sha`、`--list`。審查另修：備份裡開始時間在未來、秒數不是正數的暫停紀錄不能解除正在進行的暫停（只看還原這一刻仍在暫停中的）；`config/proxy/` 裡可能就是 users.json 的其他名稱（Windows 短檔名 `USERS~1.JSO`、替代資料流、硬連結、users.json 不在時會被抄成它的 `users.json.example`）略過，原本會把沒清過的備份原樣蓋上 users.json。測試：`tests/unit/test_step_up_restore_scrub.py`、`tests/unit/test_step_up_restore_report.py`、`tests/unit/test_step_up_reset.py`，含固定 seed 的怪資料與性質測試、和 Proxy 的判斷逐案比對；改壞驗證 25 處 |

### 佔住埠的程式慢慢送資料，能讓小幫手的請求卡住好幾個小時（2026-12-15，host-exec PR 3c-1，ADR-0353）

| 弱點 | 修正與驗證 |
|---|---|
| 小幫手用 `urllib` 連 Touka，逾時只管每一次讀取。Touka 沒開時佔住埠的程式每隔幾秒送一個位元組（狀態列、標頭、本體、錯誤本體都行），請求就能卡住好幾個小時：拿不到權杖，但狀態列停在舊狀態，看不到「確認不了是 Touka」（3a 審查時列為 3c 要修） | 小幫手 0.8.2 每個請求有整體截止時間（打招呼 15 秒、poll 25 秒、其他 15 秒）：連上時把 socket 交給計時器，時間到就 shutdown；截止後讀到的一律算連不上，不當成功、也不說成「不是 Touka」。`tests/unit/local_helper/test_local_helper_connection.py` 用真的本機伺服器在四個位置慢慢送，逐一釘住 |

殘餘風險：截止時間內照樣等得到；同一個帳號的程式不受影響（它讀得到權杖）。

### 同一則回覆裡同時送出的多個動作，能一起溜過審查員的熔斷門檻（2026-12-10，核准卡第一批 PR-1，ADR-0354）

| 弱點 | 修正與驗證 |
|---|---|
| 熔斷（P7）先看門檻、問完模型才記帳，中間有 await：模型一次送出多個要審的動作時，它們都在門檻前看到「還沒到」，全部送審。連續被擋 2 次時同時送 5 個，5 個都會問模型，被擋的次數可以超過 3 次才熔斷 | 同一格從看門檻到記帳整段握著那一格的鎖，一次只問一個；排隊太久（`MAX_BREAKER_WAIT_SECONDS`）轉人、不計數；排隊中按了停止或這一輪已結束就不問模型。驗證：`tests/unit/test_review_breaker_turns.py`（連續 2 次、同時送 3 個都被擋：模型只被問 1 次、另外兩個回 `p7_breaker`；同時送 5 個時同時在問的最多 1 個） |

### 小幫手不驗證連線另一頭是不是 Touka：佔住埠的程式拿得到配對權杖（2026-12-09，host-exec PR 3a，ADR-0353）

| 弱點 | 修正與驗證 |
|---|---|
| Touka 沒開時，電腦上別的程式佔住同一個埠，就收得到小幫手帶來的配對權杖，接著用它要小幫手列出、讀取開放資料夾裡的檔案，或新建文字檔（ADR-0312 起的已知限制） | 協議第 5 版：小幫手每次送權杖之前先打招呼（`POST /v1/local-bridge/hello`，不帶權杖），Touka 用配對鑰匙推導的通道鑰匙蓋章回去，小幫手核對過才送；poll 回覆的原文也蓋章（標頭 `X-Touka-Local-Signature`），每次換新隨機數，錄下的舊回覆核對不過。除了沒有章的 401（見下方殘餘風險），沒驗證過的回答只改畫面：不送權杖、不改設定、不放棄手上的工作。驗證：`tests/integration/test_local_bridge_channel_security.py`、`tests/unit/local_helper/test_local_helper_connection.py`；Touka、小幫手與 e2e 核對同一組固定測資 |

殘餘風險：使用者帳號底下的程式、SYSTEM，以及讀得到 Touka `data\local_bridge\pairing.json` 的其他帳號仍能冒充（見上方「本機小幫手的已知限制」）；確認的 200、結果與名單回報的回應沒蓋章；打招呼到請求之間的空窗、Touka 換埠時的轉送、沒有章的 401，以及假冒設定頁引人重新配對（ADR-0353「後果」）。
### 寫 `.env` 時，使用者給的值能多出一行別的設定（2026-12-09，ADR-0352 PR 1a 審查）

| 弱點 | 修正與驗證 |
|---|---|
| `.env` 有兩個讀者：Proxy 的 python-dotenv 與 Docker compose 的 compose-go，讀法不同。三個寫入點都沒有擋會讓一個值變成多條設定的寫法：①`POST /admin/setup/apply` 用 `set_key(..., quote_mode="never")`，`dispatch_token`、`data_path`、`workspace_root`、`embedding_model` 都沒擋換行（容器模式連路徑存在都不檢查），送 `{"dispatch_token": "tok\nTOUKA_AUTH_SECRET=…"}` 會多一行、排在原本那行後面、讀到的就是它；值以引號開頭（`'tok' TOUKA_AUTH_SECRET=…`）時 compose-go 讀完引號接著讀出第二條設定；Unicode 行分隔（`U+2028`）在之後 `persist_generated_secrets` 用 `splitlines` 重寫時變成真的換行。②`POST /config/env` 的鍵與值有同樣的問題。③`POST /admin/setup/embedding/switch` 用 `set_key` 預設的單引號寫，模型名稱 `x\' TOUKA_CONFIG_DIR=/attacker/dir #` 在 compose-go 那邊多出一條設定，而且這個端點沒有帳號之間的檢查。結果：下次重啟換成送的人選的認證金鑰（能偽造任何人的登入卡），或改 `TOUKA_CONFIG_DIR` 這類路徑。以前管理員本來就能經 `/config/env` 寫任何鍵，所以①②不算越權；本人驗證讓寫 `.env` 要管理員自己打開之後，這些就成了繞過的路（對抗式審查兩輪實測成立） | 新的 `utils/env_line.py`：鍵只收一般變數名稱；值不能有 `str.splitlines` 會切的任何字元或 NUL、不能以引號開頭、要寫得成 UTF-8（設定頁先清空檔案再寫，孤立代理字元會讓 `.env` 變空檔）；嵌入模型只收模型名稱。三個入口都在請求模型擋（422），`SetupService.apply`、`apply_switch` 寫之前再擋一次；三個入口都套帳號之間的規則（setup 不論帶哪個欄位）。`tests/unit/test_env_line_break_security.py`（每種斷行字元、引號開頭、鍵名、模型名稱；精靈每個欄位檔案不變；三個端點的注入寫法被拒） |
| `/ws/events`（系統事件的 WebSocket）沒有認證，WebSocket 也不受 CORS 限制：同一台電腦上其他埠的網頁連得上、讀得到系統事件 | ADR-0352 PR 2a：全 app 的驗證閘對 WebSocket 查來源（帶 Origin 而且不是 Touka 自己的網頁就以 1008 關閉；沒帶 Origin 照常，和 HTTP 的 `verify_origin` 一致）。`tests/unit/test_step_up_gate.py`（Touka 的來源與沒帶來源連得上；別的來源被關閉、關閉碼 1008）。2026-12-19 起這個端點整個拿掉（ADR-0361 修訂） |

殘餘風險：值裡的 `$`（compose 的變數代換）、空白加 `#`（compose 當成註解）還收，寫得進去的人已經過了帳號之間的規則；設定頁還是先清空再寫，寫到一半出錯（例如磁碟滿）會留下不完整的 `.env`，改成暫存檔加換上列在交班；值本身合不合理（路徑、模型名稱以外的欄位）照舊由各欄位的檢查負責。

### 成品與形象的框能自己換到外部網址，把框裡的資料帶出去（2026-12-08，avatar-v2 PR 4b，ADR-0337 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 預覽框不能用 fetch、XHR 這類連線（`connect-src 'none'`），但框可以自己換頁（`location.href`、meta refresh），把框裡拿得到的東西編進網址送到外部網站：家對話形象的圖、你在框裡的操作、對話狀態與表情、預覽的 nonce。家對話的形象程式可能是 ToukaGame 或外部 repo 寫的，一打開就自動顯示 | 正式網頁的 `serve` 用 `ToukaChat/public/serve.json` 回 `Content-Security-Policy: frame-ancestors 'none'; frame-src 'none'`：頁面裡的框不能載入或換到任何網址，Touka 自己的框都是 `srcdoc`、不受影響，被擋的換頁照舊移除框。實際驗證的網頁伺服器照同一份加標頭（全部實際驗證都在這個標頭下跑）。`ToukaChat/tests/unit/serveConfig.test.ts`、`ToukaChat/e2e-real/avatar-source.spec.ts` 第 6 段（沒加之前先確認會被連到，加上之後一次都沒有） |

殘餘風險：`npm run dev` 等不經過 serve 的情況沒有這條；只在 Chromium 驗過；**只擋換頁**。WebRTC 仍帶得出去：Chromium 151 實測，框裡的程式建 `RTCPeerConnection`、把資料放在 TURN 伺服器的帳號名稱裡，就能送到外部的 UDP 伺服器（開多個連線能分段送）；`frame-src` 擋不住，CSP 的 `webrtc` 指令 Chromium 沒有照做，在框裡刪掉 `RTCPeerConnection` 會被框自己開的 srcdoc 子框繞過。所以框收到的東西（形象的圖、你在框裡的操作、對話狀態與表情）仍可能被框裡的程式送出去。DNS 預取沒試過。這條路所有預覽框本來就有（見上方「成品預覽結果的已知限制」），目前沒有可靠的程式做法。

### WSL 終端讓指令先被預設 shell 讀一次：卡上是文字，實際卻被執行（2026-12-05，wsl-exec，ADR-0346 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| Windows 原生模式下，終端用 `wsl --cd <路徑> bash -c <指令>`（ADR-0346 列為範圍外、未實測）。沒加 `--exec` 時，wsl.exe 把剩下的命令列原樣交給發行版的預設 shell（`$SHELL -c`），指令被讀兩次。審批卡、Auto 審查員照 bash 讀一次判斷，但單引號裡的 `$(…)`、反引號會被執行，`$HOME` 被展開，引號 heredoc 的內文也會執行；要寫進檔案的內容中，成對的反斜線少一半、`\$` 失效。12/05 在真的 WSL 上用 echo／printf 實測（那個發行版沒有 bash，內層用 sh 示範同一個機制） | 改成 `wsl --cd <路徑> --exec bash -c <指令>`，只剩 bash 讀一次（`--cd` 必須在前；`--` 仍經預設 shell，沒有用）。實測加 `--exec` 後每例都和單一 shell 相同，18 種字串往返位元組不變。`tests/unit/test_terminal_wsl_exec_security.py` 整串比對啟動參數 |
| 底線 F8 把引號 heredoc 的內文當資料（單一 bash 下正確），所以內文裡改 git 紀錄的指令（`git reset --hard` 這類）F8 不擋，現行 WSL 卻會執行，卡上就少了「只有人能核准」的標示。F1–F7 看整段原文，不受影響。WSL 指令一定走未隔離執行、要人核准，所以不會沒人按就執行 | 加 `--exec` 後 F8 的讀法和實際執行一致，底線不用改。同上 |

殘餘風險：WSL 用的是預設發行版，可能是 Docker Desktop 內部的 docker-desktop（root、在 Docker 的虛擬機裡），這次不擋（proxy 交班待排小項）；ADR-0346 列出的其他殘餘風險不變。

### 審批卡以外的核准畫面把看不見的字原樣送給人看（2026-12-05，approval-windows-text，ADR-0347）

| 弱點 | 修正與驗證 |
|---|---|
| 演化部署視窗（`skill_creation_approval_request`）原樣顯示模型寫的 `server.py`：單獨的 CR 在畫面上不斷行、Python 卻當成換行，假註解、看不見的字與右到左的字都能讓視窗上的程式和實際執行的不同（YOLO 下實作沒有審批卡，這是人唯一看程式的地方） | 程式照 CPython 讀檔換行（`utils/approval_window.file_text`：去掉檔頭一個 BOM，CRLF 與單獨的 CR 都換成 LF；12/05 實測執行結果相同）再照 ADR-0346 的規則畫字；畫不出 Python 讀法（P1～P5，另加 NUL）就不跳視窗、不部署，回 `permission_denied`、reason `approval_card_unshowable`。名稱與說明也畫成記號。`tests/unit/test_approval_windows_text_security.py` |
| 技能安裝視窗（`skill_install_approval_request`）原樣顯示 `skill_market.json` 的名稱、指令與參數，參數用空白接成一行；環境變數名稱是使用者輸入金鑰時的鍵 | 名稱、說明畫成記號；指令與參數是會被執行的欄位，畫不出來就不跳視窗；指令與每個參數的空白也畫成記號（看得出分界）；`command` 不是字串、`args` 或 `env_requirements` 不是字串清單、環境變數名稱需要記號時不跳視窗；核准後寫進設定的仍是市場原值。同上，`ToukaChat/e2e-real/approval-windows-hidden-chars.spec.ts` |
| 舊終端通道（`bash_approval_request`，給訂閱 `/terminal/stream` 的外部程式核准危險指令）原樣送出指令 | 和聊天卡同一條規則：畫不出 shell 讀法的指令直接拒絕、不建 pending 紀錄；送出（含存進 `terminal_history`）的是畫好的指令，核准後執行原字串。同上（單元測試） |
| Auto 審查員轉人的理由（`review_reason`，模型輸出）與 hook 要人確認的理由（`hook_reason`）原樣上卡，看不見的字或方向控制字元能讓理由看起來說的是別的意思 | `tool_events.tool_approval_request_event` 把兩個理由畫成記號、換行照留（所有審批卡事件都經這裡）。同上 |

殘餘風險：審批卡上的小幫手掃描清單、MCP 表單沒處理（各自要另外設計）；ToukaIDE 自己的核准視窗照參數原字顯示，但目前從 Touka 叫不到（Touka 只轉送 `openDiff`／`closeDiff`，ADR-0246），要在 Touka 轉送 IDE 工具時一起做（做法見 ADR-0347「不做」第 1 條，2026-12-05 補）；舊終端通道的 `bash_start`、`bash_result` 與歷史裡其他事件的指令照舊；展開步驟看到的給模型的說明與舊對話存下的理由照舊；技能安裝的空字串參數看不見；部署視窗的換行規則只適用由 CPython 讀的檔，Linux 上未實跑。詳見 ADR-0347 已知限制。

### 舊名演化工具的依賴清單：卡上看到的和寫進安裝清單的不同（2026-12-05，mcp-shim-contract，ADR-0228 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 舊名 `write_mcp_implementation` 沒有參數合約（執行器只核對廣告 schema 的必要參數，舊名不在廣告清單，等於沒檢查），用 `"\n".join(dependencies)` 寫 `requirements.txt`：依賴是字串 `"requests"` 時卡上顯示 `requests`、同意帳本也當成一項，實際寫成每個字母一行，pip 會試著安裝單字母名字的套件；dict 只留鍵、版本被丟掉；清單裡有非字串時寫完 `server.py` 才出錯，留下寫到一半的狀態（PR #232 DEV-B 對抗式審查 M2） | 照後繼工具 `evolution_implement_and_verify` 的共同欄位驗證：共同欄位抽成 `EvolutionImplementInput`，後繼合約繼承它；`LEGACY_TOOL_CONTRACTS` 列出舊名，執行器在政策與審批之後、執行之前驗證，依賴不是字串清單、程式碼不是字串或沒給、多塞欄位一律回 `validation_error`、不執行，錯誤不回顯模型送的值。測試釘住名單內容、子類別不得重新宣告共同欄位或另加檢查（也不得改設定或建構方法）、舊名卡片欄位與函式參數都等於合約、模型自己帶的執行中繼參數照舊被換成可信值。`tests/unit/test_legacy_tool_contract_security.py` |

殘餘風險：依賴項目裡有 `str.splitlines()` 會切開的字（LF、CR、VT、FF、NEL、U+2028 等，pip 照這個切法讀）仍會通過合約：有跳卡時由審批卡整個拒絕（ADR-0346），YOLO 加隔離不跳卡時會多寫出一行；檢查在人核准之後，所以仍可能先看到卡、核准後才回錯誤；另外 6 個舊名沒有逐一核對執行時會不會改寫參數形狀（見 `docs/handover/proxy.md`）。

### 審批卡上看不見的字讓指令看起來是註解或續行，實際卻另外執行（2026-12-05，approval-hidden-chars，ADR-0346）

| 弱點 | 修正與驗證 |
|---|---|
| bash 的「假註解」（ADR-0345 已知限制，第 2 輪對抗式 HIGH）：`#` 前面緊貼 FF、VT、單獨的 CR、NEL、U+2028、NBSP、零寬空白、點字空白、希臘問號或全形標點時，bash 不把 `#` 當註解，後面的指令照樣執行；卡上那段看起來是註解（零寬空白這類直接看不見）。PowerShell 對其中幾個字的看法和 bash 相反 | 卡上把看不見的字、ASCII 空白以外的空白、畫成空白的字（含埃及象形文字的空白字，對抗式最後審查 M1）、沒有可見底字的附加符號、Unicode 認定等同 ASCII 的字與卡片自己的記號都畫成 `⟨U+XXXX⟩`（`utils/card_text.render`；看不見的字仍以 `utils/hidden_text` 為準）。任何參數裡有各執行端看法不一的換行字（單獨的 CR、VT、FF、FS、GS、RS、NEL、U+2028、U+2029），或會被執行的欄位（`command`、有 `command` 時的 `args`、演化工具的 `code` 與 `dependencies`）裡 `#` 的前一字不是開頭、LF、空白、tab 或「看得見的字」（預設拒絕），整個呼叫不跳卡、不執行，回 `permission_denied`、reason `approval_card_unshowable`（`card_text.problems`，看整段原始值、參數名稱與巢狀的值）。`tests/unit/test_approval_card_text_security.py`、`ToukaChat/e2e-real/approval-card-hidden-chars.spec.ts` |
| 行尾 `\` 或反引號後面藏一個空白或看不見的字：卡上看起來是「接到下一行」，bash、PowerShell 卻把下一行當成另一條指令 | 會被執行的欄位裡，LF 前往前跳過「不是看得見的字」後碰到 `\` 或反引號，或行尾是 Unicode 認定等同 `\`、反引號的字，一樣不跳卡（反引號接 CRLF 是 PowerShell 的正常續行，照常跳卡）。同上 |
| 希伯來、阿拉伯文會被瀏覽器左右重排（依雙向演算法推算），能把真正要執行的字排到 `#` 後面 | 雙向類別 R、AL、AN 的字一律畫成記號，卡上沒有會重排的字；參數格維持由左到右（前端不得加 `dir=auto` 或 `unicode-bidi: plaintext`）。同上 |
| 依賴清單的一項藏換行：寫進 `requirements.txt` 會多出一行（pip 用 `splitlines` 讀）；寫成 dict 時接起來的是鍵（舊名 `write_mcp_implementation` 沒有參數合約，對抗式最後審查 M2） | 依賴清單裡任何字串（含 dict 的鍵與巢狀的值，或清單本身是字串）有 LF 就不跳卡（`APPROVAL_DEPENDENCY_ARGS`）。同上 |
| Python 原始碼的編碼宣告：`# coding: utf-7` 讓看得見的 `+AAo-` 在 Python 讀檔時變成換行，卡上是兩行註解，實際多跑一行（對抗式最後審查 L4） | 會被執行的欄位任何一行宣告 UTF-8 以外的編碼（認不得的也算；含指令裡 heredoc 寫的檔）就不跳卡；名字只和固定的 UTF-8 寫法比對、不查編碼表（查不認得的名字會匯入模組並存進不會清的快取，第 2 輪對抗式 N1）。同上 |

殘餘風險：字都看得見、但不懂 shell 會讀錯的寫法（`ok#note`、`ok\ # note`、引號、heredoc）；只是長得像、Unicode 不認定相同的字（♯、⧵、彎引號）照原樣顯示；長行自動折行讓 `#` 落在下一行開頭、疊很多層的附加符號；MCP 工具裡 `command`、`args` 以外被當成指令執行的欄位不套用 `#` 與續行規則（仍有記號與換行字那條）；演化部署視窗、舊終端通道、技能安裝視窗與審查員理由已由 ADR-0347 處理（見 ADR-0347 那一節）；Auto 審查員與 hook 仍拿原始參數；list、dict 值的 repr 跳脫碼與記號兩種寫法並存；記號把字數撐大，右到左的字或組合型 emoji 很多時截斷提早；長得像記號括號的字（〈、‹）不標；編碼宣告只看會被執行的欄位裡照字面寫出來的行（用 `printf` 跳脫碼產生的檔案看不到），註解行出現 `decoding:`、`encoding=` 這類寫法也會被拒（終端在 WSL 沒加 `--exec` 那條 2026-12-05 已修，見「WSL 終端讓指令先被預設 shell 讀一次」那一節）。會被拒、要模型改寫的正常寫法（指令裡中文標點緊貼 `#`、行尾 `\` 後多空白、任何參數裡的換頁字元）見 ADR-0346 已知限制。

### 模型多塞的欄位能把審批卡上真正要做的事擠出畫面（2026-12-04，approval-args，ADR-0345）

| 弱點 | 修正與驗證 |
|---|---|
| 審批卡照模型原樣送來的參數逐一列出。模型可以多塞執行前會被系統蓋掉的鍵（`_ctx`、`session_id`、`identity` 這類）、名稱是數字的鍵（前端 `Object.entries` 一定排最前），或工具沒宣告、舊工具用 `**kwargs` 照收的鍵，再塞滿換行，把指令、分支或依賴清單擠到要捲動才看得到的地方（git 4a 第 3 輪對抗式審查 M1） | 卡片照這一輪送給模型的工具定義逐一列宣告的欄位（`AdvertisedTools` 多記欄位；舊名用舊工具自己的欄位；MCP 合併根層分支的欄位）；系統會蓋掉的鍵、數字鍵與沒宣告的鍵收成最後一列「其他欄位」（各自寫成 JSON、短的在前、截到 200 字、換行轉 ⏎）；順序是 `paths`、一般欄位、長清單（依賴清單）、內容欄位（`command`、`code`…）、`message`、其他欄位；非內容欄位的換行一律轉 ⏎。只改卡片怎麼畫：執行拿到的參數、驗證、hook 與審查員都不變。`tests/unit/test_approval_card_fields_security.py`、`ToukaChat/e2e-real/approval-card-fields.spec.ts` |
| 卡片與「有沒有截斷」各算各的：卡上被截、伺服器端卻當成完整（MCP 的 `human_approved`、未隔離卡能不能核准） | 預覽與截斷一次算出（`approval_flow.card_arguments`），執行器用同一次的結果；「其他欄位」那一列被截也算截斷：人按的核准不帶 MCP 的 `human_approved`，未隔離卡不能核准。同上 |
| 程式與指令這類內容欄位照原樣上卡：單獨的 CR 在畫面上不斷行，Python 卻當成換行，卡上看起來被註解掉的一行其實會執行，未隔離卡還被判成完整（最後審查對抗式 HIGH）；U+2028、U+2029 在畫面上也不斷行，JavaScript 卻當成換行（VT、FF、NEL 也一併轉成記號，是保守做法） | 內容欄位只保留單獨的 LF：CRLF 與其他換行字元都換成 `⏎` 加 LF（`utils/model_text.visible_line_breaks`），畫面上的斷行不比 Python 這類把更多字元當換行的執行端少；CRLF 也標出來，因為 bash 會把 CR 留在行尾。同上（2026-12-05 起改由 ADR-0346：只有 LF 換行，CRLF 的 CR 畫成記號，其他換行字整個呼叫不跳卡；`visible_line_breaks` 已拿掉） |
| 演化工具的依賴清單截在 200 字：前面放一串無害套件，後面的 `--extra-index-url` 或惡意套件就看不到（最後審查對抗式 MEDIUM） | 依賴清單到 8 KB（`APPROVAL_LONG_PREVIEW_ARGS`），自己一層：排在一般欄位之後（清單再長也擠不掉部署開關），程式碼之前（第 2 輪對抗式 MEDIUM）。同上 |

殘餘風險：Auto 審查員與 hook 拿到的仍是模型原樣送來的參數；未隔離卡每個值最多 64 KiB，不換行的長字串仍會折成很多行（根本解法是前端每個值限高，之後的畫面工作）；沒宣告任何欄位的工具（MCP 開放 schema、`/debug/execute`、`git_write` 自己的檢查）走保守規則，鍵數不設限，模型能在真正的參數前面塞很多列；只宣告部分欄位、照收其他參數的 MCP，沒宣告的參數只在「其他欄位」那一列、超過 200 字看不到（卡片算截斷）；很多個很小的鍵仍能把沒宣告、但執行時會用到的舊別名（`memory_tools` 的 `importance_min`、`mission_tools` 的 `artifact_ref`）推出那一列的 200 字，舊別名也會蓋掉卡上列的宣告值；卡上看不出字串與布林的差別、大整數會失真（既有）；堆疊組合符號沒處理。Unicode 雙向控制字元與 bash 指令的「假註解」（既有，第 2 輪對抗式 HIGH）2026-12-05 由 ADR-0346 處理，見上一節。

### 推送與改 git 紀錄只靠模式規則、交班檔寫出所有靈魂的名字（2026-12-01，git-integration PR 5，ADR-0341）

| 弱點 | 修正與驗證 |
|---|---|
| 終端裡的 `git push`、`gh pr create` 在 YOLO 直接跑、Auto 只靠審查員；commit、reset、強制移動分支、改 git 設定也一樣，沒有人替它檢查金鑰與主分支 | 新底線 F8（`utils/hard_floor.py`，名單在 `utils/git_command.py`）：推送一類、`gh`／`glab`／`hub`／`tea`、別名與外部 git 指令，以及「看」與「整理暫存區」以外的 git 子指令，三種模式都只有人能核准、沒人在場拒絕。照 POSIX 規則自己拆句、去掉引號與跳脫（引號裡的 `;`、`&`、`|` 不分句），兩層解析（任何位置只看推送一類；指令位置與 shell 保留字後面才看子指令與每個子指令准許的完整選項，子指令分大小寫）；只有拿掉跳脫才看得到的 git、`GIT_` 環境變數、帶值的 `-c`、超過 3 層的內嵌指令直接算。`tests/unit/test_hard_floor_f8_security.py` |
| 底線的前綴解析（F1–F7 與 F8 共用的 `_candidates`）遇到帶值選項時，「是值」與「是指令」兩種解讀都遞迴試：`env -u env -u … env`、`timeout -s timeout -s …`、`xargs -n xargs -n …`、`pwsh -x pwsh -x …` 是指數時間（第 2 輪最後審查估計 30 組約 5 分鐘），分類在事件迴圈裡同步跑，會卡住整個 proxy；`sudo -u a -u a …` 是平方時間，`bash -c` 疊約 1,500 層遞迴過深 | 改成不遞迴：照（位置、前綴指令、前一個是不是帶值選項）記住走過的地方，「是值」那條一定往下找，前 2 個也當指令試；線性時間。`tests/unit/test_hard_floor_f8_security.py`（`test_prefix_and_option_chains_stay_fast`：每條 2 秒內，`sudo -u a … rm -rf /` 仍是 F7） |
| 換靈魂存對話時在專案根寫 `.touka_handover.md`，內容有所有靈魂的名字與最近 10 筆專案紀錄；沒有程式或提示讀它，專案是 git repo 時終端的 `git add -A` 會把它一起 commit、推出去；寫入時上層路上的連結也會跟隨 | 不再寫這個檔（刪掉 `services/handover_service.py`，`routers/ui_sessions.py` 存檔時不再排這個工作）；已經有的檔不刪（不改使用者資料），之後的 `git_write` 擋它被 commit。`tests/unit/test_handover_file.py` |

### 同一台電腦其他埠的網頁能拿到登入卡（2026-11-30，ui-origin，ADR-0337）

| 弱點 | 修正與驗證 |
|---|---|
| 後端對本機與私網「任意埠」以及 `vscode-webview://` 放行帶憑證的跨來源請求，`/auth/refresh` 也不查來源；續期 cookie 是 SameSite=Lax，同一台主機只差埠號算同站，所以那台電腦其他埠的網頁（開發伺服器、下載來的網頁專案、代理人起的預覽頁）能帶 cookie 續期、讀到登入卡，續期卡也跟著換新，「登出所有地方」擋不住 | 只有一份網頁來源名單（`ToukaProxy/src/utils/ui_origin.py`）：本機或私網、開在 Touka 網頁埠（`CHAT_PORT`，沒設就是 3001），加上明確設定的 `UI_DEFAULT_URL` 與 `ALLOWED_ORIGINS`。CORS（`middleware/ui_origin_cors.py`）只對它放行，3000 埠與 webview 不再放行。`tests/unit/test_ui_origin_security.py`、`tests/unit/test_cors_origins.py`、實際驗證 `ToukaChat/e2e-real/other-port.spec.ts` |
| 讀不到回應也照樣送得出的請求（no-cors、表單、sendBeacon）能讓後端換掉你的續期卡、用掉你的續期次數（和你共用 127.0.0.1）、讓你被誤判成偷卡，或把你登出 | login、refresh、logout、logout/all（含 `/v1`）一開始就查來源（`verify_origin`），refresh 在次數限制與讀 cookie 之前；瀏覽器送 POST 一定帶 Origin，沒帶 Origin 的非瀏覽器呼叫照舊。同上；實際驗證比對續期卡前後相同 |
| 其他埠的網頁能把已登入的 Touka 框起來，騙你點「登出所有地方」或核准審批（同站的框會帶 cookie，請求的 Origin 又是 Touka 自己） | 正式映像的 `serve` 用 `ToukaChat/public/serve.json` 回 `X-Frame-Options: DENY` 與 `frame-ancestors 'none'`（`ToukaChat/tests/unit/serveConfig.test.ts` 用 serve 自己的格式檢查把關，寫錯會讓網頁容器一直重啟）；網頁最外層的 `FrameGuard` 被框時只顯示提示、不掛上登入那一層、不打 API（`src/components/security/__tests__/FrameGuard.test.tsx`、實際驗證） |
| 設定頁的來源檢查名單太窄（不含區網 IP、`[::1]`、`CHAT_PORT`、`ALLOWED_ORIGINS`），區網或自訂埠開網頁、雲端只設 `ALLOWED_ORIGINS` 時寫入被拒 | `csrf_guard` 改用同一份名單。`tests/unit/test_ui_origin_security.py` |

### 被擠掉的那處 access token 還能用、只登出一處時那處的 access token 不失效（2026-11-30，session-revoke PR B，ADR-0336）

| 弱點 | 修正與驗證 |
|---|---|
| 被 10 處上限擠掉的那處，手上的 access token 還能用到 1 小時（ADR-0334 決定 2 接受的限制） | access token 帶那一處的 `sid`，`sid` 已不在 `refresh_sessions` 就當作失效。`tests/unit/test_session_revoke_security.py` |
| 「登出」改成只登出一處、不設水位後，那一處的 access token 會留到到期 | 同一個 `sid` 檢查：只登出一處時那處的 access token 立刻失效，別處照樣能用；要讓偷到的卡失效改按「登出所有地方」（撤銷全部並設水位）或改密碼。同上，另有端點測試驗另一個瀏覽器還在登入 |
| 這處的登入早已失效時按「登出所有地方」，後端認不出是誰、其實沒登出其他地方，回登入頁時提示又跟著畫面消失，看起來和成功一樣 | 結果由登入頁自己顯示（`AuthContext.logoutNotice`）：失效時說沒辦法確認其他地方、建議重新登入再按或改密碼。`ToukaChat/tests/auth/LoginLogoutNotice.test.tsx`、`AuthContext.logout-everywhere.test.tsx`、實際驗證 `e2e-real/refresh-sessions.spec.ts` |

### 解除停權後被偷的卡復活、作廢的舊卡能把人登出（2026-11-30，session-revoke PR A，ADR-0334 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 停權只在停權期間擋下續期，解除停權後所有續期卡與 1 小時內的 access token 都恢復，包括被偷的 | 停權與解除停權都經 `revoke_all_sessions` 撤銷全部並設水位；登入在鎖內再查停權與水位；心跳守衛 B 擋停權中的擁有者。`tests/unit/test_session_revoke_security.py` |
| 判定重用（卡被偷）時不設水位，攻擊者手上的 access token 還能用到 1 小時；殘留的升級前舊卡每拿一次就把帳號全部撤銷一次 | 判定重用時設水位：access token 立刻失效，殘留舊卡之後只回無效。同上 |
| `/auth/logout` 只驗簽章與到期，任何一張簽章有效的舊卡（例如那一處早已重新登入）都能把人登出所有地方 | 登出只認帳號裡現存那一處的卡（過得了水位、`sid` 還在，或對得上的升級前舊卡），回 `LogoutResult.revoked`。同上 |

### 一般使用者能核准別人的技能安裝、看到所有代理人的指令（2026-11-24，外部審查第 12 項，ADR-0033 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| 技能安裝、能力部署與沒人在場的終端指令，用的是較舊的 `/terminal/approve`、`/terminal/reject`。兩個端點只看 `is_privileged()`（Owner／Debugger／admin），沒看是不是真人、也沒看這筆是誰的；沒帶 Origin 也放行。多人部署時，管理員把靈魂指派給一般使用者後，那位使用者自己組 API 請求、帶 `X-Agent-ID` 代打自己的靈魂（解析成 Owner），就能核准或拒絕全系統任何人的待核准項目，包括管理員的技能安裝。`/terminal/stream`、`/terminal/history` 任何登入的人都看得到所有代理人的指令與輸出。單人部署打不到；代理人自己拿不到能通過驗證的權杖，沒有自己核准自己的路徑（中等，多人部署） | 四個端點改用 `Depends(require_admin_human)`，只收人類管理員本人（admin 代打、靈魂權杖、DebugAgent、首次安裝前的本機開發卡都 403 `AUTH_ADMIN_REQUIRED`；遠端沒帶權杖照舊 401）；核准與拒絕改用 `require_trusted_origin`，一定要帶信任的 Origin；身分先驗，沒權限的人問不出哪些編號在等核准；log 只記核准人與編號，不記附帶的環境變數。四筆登記進 Guard #24 的 admin 名單。`tests/unit/test_terminal_approval_human_security.py`：人類管理員本人帶信任 Origin 可核准、可拒絕；admin 代打、一般使用者代打成 Owner、Debugger、本機開發卡、一般人類、沒有身分各打一次都 403，等待的核准沒被放行；沒帶或不信任的 Origin 403；不存在的編號對沒權限的人也是 403；串流與歷史只給人類管理員本人。新的工具核准端點 `/v1/tools/approve` 本來就只收人類，不受影響 |

### SNS 外人問得出靈魂的任務看板（2026-11-24，外部審查小修第 11 項，ADR-0276 修訂）

| 弱點 | 修正與驗證 |
|---|---|
| SNS 認不出發言的人（ADR-0276），外人觸發的單一靈魂回合卻照樣帶兩塊任務看板：ToolLayer 的 `<mission_awareness>`（大目標、每個任務的描述、依賴與產出），以及 `<continuity>` 裡的看板摘要與最近完成的任務（任務編號、時間）。外人在 Discord／Telegram 問靈魂「你手上有什麼任務」，就問得出擁有者交辦的內容。群聊回合本來就不帶（ADR-0323） | 照無痕的做法，`sns_source` 的回合兩塊都不帶：ToolLayer 不讀看板，`continuity_service` 不放看板與最近完成（原本身分為空時依註冊角色建的退路一起刪掉）。網頁對話照舊。`tests/unit/test_sns_mission_privacy_security.py`：SNS 回合沒有 `<mission_awareness>`、沒讀看板；`<continuity>` 沒有看板行、最近完成行與任務編號（沒有身分與有身分兩種）；網頁對話照樣有。家對話裡聊過的任務照 ADR-0307 仍在主線，另題 |

### 工具例外的錯誤文字沒遮金鑰與本機路徑（2026-11-24，外部審查小修第 2 項）

| 弱點 | 修正與驗證 |
|---|---|
| 工具執行時丟出例外，原始錯誤文字有三個去處：畫面上的錯誤事件、這一輪給 AI 的錯誤結果、小提示。前兩處沒有消毒：例外訊息裡的 `Bearer` 權杖、`sk-` 金鑰與本機絕對路徑原樣出現在畫面與給模型的內容；錯誤事件也存進對話，下一輪變成給 AI 的工具紀錄，那裡只遮金鑰、不遮路徑。小提示有消毒，但先截 200 字才遮，機密剛好跨過截斷處時只剩半段，遮不到（禁令 23） | `tool_executor` 的例外處理改成先 `sanitize_error_text`（遮憑證與本機路徑，限 300 字），再交給三個去處。`tests/unit/test_tool_error_text_security.py`：例外文字含 `Bearer sk-…`、這台機器的本機絕對路徑（原生與 / 兩種寫法；本機是 Windows、CI 是 Linux）時，錯誤事件、給模型的結果（截短與不截短兩份）、存下的步驟都看不到；機密從第 185 字開始時也整段遮掉 |

### 同名的新靈魂讀到刪掉的靈魂留下的封存與個人空間（2026-11-21，ADR-0328，同名接手 PR 3b）

| 弱點 | 修正與驗證 |
|---|---|
| 封存 `legacy/<名字>` 與個人空間 `personal_drive/<名字>` 只看名字。刪除靈魂時沒刪成（只列進 `skipped`），或刪掉的自訂模型用「切分存入舊對話」存過封存，之後建同名靈魂（可能指給別人擁有），新靈魂與它的擁有者直接讀到別人的舊封存與舊檔案 | 建立靈魂時（`agent_leftovers.clear_for_new_soul` 最後一步，名字不屬於任何代理人時）：`resource_manager.retire_legacy_dir` 把殘留的封存不跟隨連結地搬到 `data/retired/legacy/<毫秒時間>-<名字>`（只改名、不複製；`retired` 是受保護路徑，代理人碰不到），`soul_io.remove_soul_drive` 刪掉殘留的個人空間（根是連結只刪連結）；封存是連結、搬不走或刪不掉回 `SOUL_VAULT_ERROR`，不建立。`tests/unit/test_samename_archive_security.py`、`tests/unit/test_no_follow_zone.py::test_move_entry_between_folders`；[ADR-0328](docs/architecture/adr/0328-retired-archives-for-reused-soul-names.md) |
| `resource_manager.is_protected_path` 只比沒解析的 `legacy`、`soul` 前綴（本來就有）：管理員把整個資料夾連到別處時，代理人寫入的路徑已解析到連結另一端，檢查放行，代理人能改或放檔到自己的封存 | 也比解析後的前綴（`retired` 一樣），只會擋得更多。`tests/unit/test_samename_archive_security.py::test_linked_protected_folder_stays_protected`；[ADR-0328](docs/architecture/adr/0328-retired-archives-for-reused-soul-names.md) 決定 1 |

### 同名的新代理人看到、接手刪掉的代理人的舊對話（2026-11-21，ADR-0326 PR 3a）

| 弱點 | 修正與驗證 |
|---|---|
| 刪除自訂模型不碰對話，對話一直綁著名字；刪除靈魂前的重置會刪掉它的對話，但舊版本、重置失敗留下的殘留也一直綁著名字。有人再建同名的靈魂或自訂模型（可能指給別人擁有），新擁有者經「擁有這個名字」在對話清單、讀取、刪除、GDPR 匯出看到別人的舊對話，也能讀、改、刪沒有擁有者的舊專案；同名新靈魂接手舊的家、舊的心跳與 SNS 頻道（編號是算出來的），以代理人身分也讀得到舊對話；同編號的新心跳頻道因為舊回報位置失效而永遠不回報 | `session_service.release_agent_sessions`：一個交易裡刪掉這個靈魂自己的頻道、其他對話解除綁定（`agent_id` 清空、`former_agent_id` 記原名字、家的標記清掉），只剩 `owner_user_id` 那位人類與管理員看得到；回報位置刪掉、前情與換家紀錄設失效。刪除靈魂（鎖內、取消註冊之後）、刪除自訂模型、建立靈魂（兩條路）、建立與改名自訂模型時都做；名字還屬於某個代理人時不做，自訂模型那邊人類帳號不算。建立時失敗就不建立。`tests/unit/test_samename_sessions_security.py`；[ADR-0326](docs/architecture/adr/0326-deleted-soul-leftovers-not-inherited.md) 決定 10 |

### 同名的新靈魂接手刪掉的靈魂的 SNS 機器人（2026-11-21，ADR-0326 PR 2）

| 弱點 | 修正與驗證 |
|---|---|
| 刪除靈魂不碰 `bots.json`，也不碰正在跑的機器人；管理員再建同名靈魂（可能指給別人擁有），綁著舊靈魂的 Discord／Telegram 機器人就接到新靈魂，外人直接跟它聊，新靈魂的家原文與前情也進給外人的請求。升級前留下的（刪掉的靈魂的機器人還開著）在 Proxy 啟動時照樣啟動 | 刪除靈魂：放開破壞性操作鎖之後，綁著這個名字的機器人（逐字、`ToukaSoul` 前綴、舊格式都算）一律設 `enabled: false`（token 不動），正在跑的標停用、移出執行清單、平行停（各自最多 10 秒），其他機器人不停、不重啟；設定沒寫成列進 `skipped` 的 `bots`。建立靈魂（兩條路）：名字不屬於任何代理人時同樣停用，`bots.json` 讀不出來或寫不進去就不建立。閘道最前面拒絕已停用的機器人轉來的訊息（停不下來也不靠停下來），還在啟動的不再啟動；整批重載不再一邊迭代一邊 await；`bots.json` 的讀改寫共用一把程序內鎖。`tests/unit/test_samename_bots_security.py`。殘留：開著沒重新整理的設定頁在建立同名靈魂之後才存檔，會把機器人重新打開（存檔整份覆寫）；升級前留下、名字還在登記表的機器人建立時不停用；其他見 ADR-0326 已知限制 |

### SNS 外人叫得到別的擁有者的靈魂（2026-11-21，ADR-0327）

| 弱點 | 修正與驗證 |
|---|---|
| Telegram 的 `/switch <名字>` 任何外人都能打，整台機器人（所有聊天室）換成那個代理人，直到下一次 `/switch`；閘道把換過的當成機器人綁的靈魂，ADR-0276 的「同一位擁有者」規則就以它為準，等於外人可以挑任何一位擁有者的任何靈魂聊天 | 拿掉 `/switch`，訊息一律用機器人綁的靈魂交給閘道；之後打 `/switch` 沒有反應。`tests/unit/test_sns_reach_security.py`（先試著 `/switch`，再看閘道被呼叫當下的靈魂） |
| SNS 的「@名字」進群聊，SNS 沒有呼叫者身分，群聊對每位成員的檢查整個跳過：外人 @ 群聊白名單裡別的擁有者的靈魂，那個靈魂就回話，它的家原文、前情與舊家尾端也進回給外人的請求（ADR-0306、ADR-0307 記的殘留） | 閘道把機器人綁的靈魂（正式化過）寫進 `sns_soul`；群聊沒有身分時照它檢查每位成員：要是同一個靈魂，或機器人唯一的人類擁有者也擁有的靈魂（`utils/sns_reach.sns_may_reach`，和單靈魂目標同一條規則），有一位不行整輪不派發，讀不到使用者清單也不派發；沒有身分也沒有 `sns_soul` 的群聊一律不派發。說明句不寫出擁有者，但和「找不到」那句不同，外人能試出別名在不在白名單（照留）。`tests/unit/test_sns_reach_security.py`（真的閘道接真的群聊分發器） |

### 同名的新靈魂接手刪掉的靈魂留下的東西（2026-11-20，ADR-0326 PR 1）

| 弱點 | 修正與驗證 |
|---|---|
| 刪掉靈魂後，依名字存的心跳排程、`identity_map.json` 的角色覆寫、`data/stats/<名字>` 統計沒刪；管理員再建同名靈魂（可能指給別人擁有），新靈魂照舊排程的開場提示、權限（可能是 YOLO）與指定模型被喚醒，套上舊角色，帶著舊的花費與自主次數。刪除時角色覆寫寫不進去也沒人發現。用編輯建立靈魂另外少了和人類帳號、自訂模型同名的兩道檢查 | 刪除：鎖內刪統計、取消註冊時刪兩種寫法的覆寫（寫不進去回 `SOUL_UNREGISTER_INCOMPLETE`）、放開鎖後刪排程（最多 15 秒，連不上只記警告）。建立（兩條路）：所有拒絕檢查之後，名字不屬於任何代理人就先刪排程（心跳位址設定了卻連不上就不建）、覆寫、統計。用編輯建立加上兩道撞名檢查，名字還在擁有清單或模型清單時當修復、什麼都不清。身分對照的寫入改成行程鎖內重讀磁碟。`tests/unit/test_samename_takeover_security.py`。SNS 機器人 2026-11-21 已修（PR 2，見上面那節），舊對話與封存在 PR 3；其他照舊的項目見 ADR-0326 已知限制 |

### 任務看板經終端指令改寫（2026-11-20，ADR-0325）

| 弱點 | 修正與驗證 |
|---|---|
| 任務看板 `missions/current_mission.json` 在代理人的個人空間，ADR-0324 只擋了檔案動詞：終端指令（YOLO 加隔離時不用核准）與能寫個人空間的第三方 MCP 伺服器還能直接改它，把任務寫成「做完、互審通過」、改掉鎖住的驗證指令，跳過看板規則（禁令 30、31）與互審 | 看板搬到 `<data>/missions/<sha256(逐字編號)>.json`，不在任何代理人資料夾裡，經 RM 不跟隨連結的方法讀寫；升級後第一次啟動、外部 MCP 開起來之前把舊看板搬一次（不合看板規則的不搬；看板裡的編號一律改成現在的編號），寫下記號後舊位置不再被搬、也不會被讀；刪除、改名、建立、重置、備份、匯出都接上。`tests/unit/test_mission_board_out_of_agent_reach_security.py`、`test_mission_board_migration.py`、`test_mission_board_lifecycle.py`。隔離層級 none 時經人核准的未隔離指令、未隔離啟動的第三方 MCP、ToukaDispatch 自動叫起的外部 AI，以及不受專案限制的身分把專案登記在涵蓋 data 的位置時，仍寫得到（ADR-0325 已知限制） |

### 金鑰緊貼中文時遮蔽漏掉、多段內容裡的假工具紀錄沒被換掉（2026-11-20，ADR-0324 PR 2）

| 弱點 | 修正與驗證 |
|---|---|
| `utils/secrets.py` 的內容樣式用 `\b`，Python 把中文當字母，`金鑰sk-…`、`權杖eyJ…結束` 這種前後直接接中文的金鑰後端不遮；這組樣式也用在 MCP 資源與提示送給 AI 前的遮蔽、備份錯誤輸出與稽核。`Authorization: Basic`、Google `AIza…`、GitHub `github_pat_`、Slack、Stripe 的金鑰與 `apiKey`／`x-api-key` 鍵名也沒涵蓋 | 樣式加 `re.ASCII`（和前端一致），空白寫成兩邊一字不差的字元集，全形與不換行空白後的 Bearer 照遮；補上上述樣式與鍵名，`Authorization` 鍵名與字串裡 `"鍵名": "值"` 只在紀錄裡另外遮。`tests/unit/test_secret_mask_cjk_security.py`、`test_tool_records.py`（前後端樣式與黃金案例） |
| 後端換假「〔工具紀錄」標記時只處理字串內容：帶圖片的多段訊息、前端存成 JSON 字串的多模態訊息裡的假紀錄，心跳與摘要器送出時沒被換掉，模型可能當成系統組的紀錄 | 多段內容逐段換文字；JSON 字串先還原再換、換完照原形式放回，沒換到時原字串不變。`test_tool_records.py` 的多段內容、JSON 字串、摘要器案例 |

### 主代理可以偽造子代理結果、用檔案工具改任務看板（2026-11-19，ADR-0324 PR 1）

| 弱點 | 修正與驗證 |
|---|---|
| 背景子代理的耐久結果放在主代理自己的個人空間 `dispatch_results/<憑證>.json`，`await_dispatch_result` 先讀這份檔就當成子代理交回的結果。憑證本來就交給主代理、檔名就是憑證，檔案動詞的 `personal` 範圍（範例權限 `safe`，一般模式不用核准）就能先寫一份假結果，還能帶 `system_notes` 顯示成「System note」；被工具結果裡的注入誘導時，主代理會把假內容當成子代理查證過的結論回報，真結果沒人讀 | 改存 data 底下的系統暫存 `temp/dispatch_results`（不在任何代理人資料夾，終端沙盒與一般身分的檔案動詞都碰不到），檔名是「代理人編號（casefold）＋憑證」的 SHA-256，舊位置不再讀；保留 7 天，啟動、存、讀時清。`tests/unit/test_subagent_result_forgery_security.py`。隔離層級 none 時經人核准的未隔離指令、未隔離啟動的第三方 MCP 仍寫得到；不受專案限制的身分把專案登記在涵蓋 data 的位置時，專案範圍的檔案動詞也寫得到（ADR-0292 決定 12 的界線，ADR-0324 已知限制） |
| 任務看板 `missions/current_mission.json` 也在個人空間，檔案動詞直接改它就能繞過看板規則（禁令 30、31）、把 `review_status` 寫成 APPROVED 跳過互審 | 檔案動詞的寫入類動作碰根目錄的 `missions/` 一律拒絕（`SystemFolderDeniedError`，回 `permission_denied` 並建議 mission_tools）。`tests/unit/test_mission_board_write_deny_security.py`。只擋個人空間範圍的檔案工具：終端、能寫個人空間的 MCP 伺服器，以及不受專案限制的身分把專案登記在涵蓋個人空間的位置時，要等看板搬到系統資料夾（另一個任務）。已徹底修：ADR-0325 把看板搬到 `data/missions` |

### SNS 回覆帶出工具名稱、執行時間與工具例外原文（2026-11-18，ADR-0322 PR 2b）

| 弱點 | 修正與驗證 |
|---|---|
| 工具執行的日誌行（「✅ 時間記錄」、「🚫 攔截未授權調用: 工具名」、「❌ 執行發生例外：…」等）由 `react_core` 接進回覆文字，SNS 把整段回覆原樣送到 Discord／Telegram：外人看得到靈魂用了哪些工具、什麼時候跑的，工具出例外時連錯誤原文（可能含路徑或憑證片段）都看得到。 | 這些行改成 `turn_notice` 事件（`utils/turn_notices.py`），`react_core` 只當事件轉出、不接進文字，SNS 只外送模型寫的文字；存進對話的小提示裡，例外原文先經 `sanitize_error_text`。`tests/unit/test_sns_notice_leak_security.py`：真的 `react_core` 迴圈接真的 SNS，工具出例外時外送的只有模型的文字（舊程式會送出例外原文），存下的小提示已消毒。 |

### 聊天請求帶別人的專案編號、佔位專案編號可被搶建（2026-11-16，ADR-0304 補記）

| 弱點 | 修正與驗證 |
|---|---|
| `/messages`、`/chat/completions`（含 `/v1`）請求帶的 `project_id` 沒有檢查擁有權，ContextLayer 會把那個專案的名稱和根路徑寫進 system。從有專案說明起就存在：一般模型與自訂模型對話一律帶，靈魂對話在 system 含 tool、api、path 等字時也帶（專案名稱由使用者自取）。多人共用時，知道別人專案編號的人能讓對方的專案名稱與路徑進到自己的對話。 | 流程換成靈魂身分之前，用專案頁同一套「可以看」規則（`_can_access_project`）核對呼叫者；看不到、不存在或核對出錯就這次不帶專案說明，對話照常、不回錯誤。核對通過才設 `project_authorized`，ContextLayer 只認它。`tests/unit/test_request_project_ownership_security.py`。 |
| 心跳建家時對話綁的佔位編號 `default` 沒有真的專案。有家對話的使用者能搶先建立這個編號的專案（自取名稱、指定工作區內的資料夾），之後所有人的家對話都會帶到他寫的專案說明，其他人靈魂的檔案工具也可能把那個資料夾當成專案（限工作區內、Touka 保護的資料夾以外）。 | 佔位編號一律當沒有專案：聊天請求拿掉、`session_project_id` 回 None；專案頁不能建立或刪除它（含管理員）；交接檔不寫進它的資料夾；搶建者清除自己的資料時不解除別人家對話的綁定。已經被建立的列不刪。同一個測試檔。 |

### 心跳連通測試不用登入就能呼叫（2026-11-09）

| 弱點 | 修正與驗證 |
|---|---|
| `GET /heartbeat/test` 不用登入，任何碰得到服務的人都能讓 Touka 帶心跳權杖打一次設定好的心跳網址，並看到回應。預設部署只有本機碰得到，回應也沒有敏感內容，不會花模型費用。 | 改成要管理員（`require_admin_authority`），移出公開端點白名單。測試：`tests/unit/test_identity_safeguards_security.py`（沒登入、一般使用者、靈魂身分、除錯身分都被拒）。 |

### 首裝卡在認領後仍有效、模型自己填的專案編號、還原中的刪除、錯誤原文（2026-11-07，ADR-0304）

| 弱點 | 修正與驗證 |
|---|---|
| 首次安裝前發給本機的首裝卡（LDH），系統認領後最多還能用 7 天；卡被重送時，寫既有靈魂 id 的卡會拿到 Owner 角色（發卡時是 Base）；沒有 type 的卡寫了使用者 id，會被當成那位使用者。 | 首裝卡帶記號，系統認領後驗卡一律拒絕；驗卡與發卡用同一個角色判斷（`identity_service.ldh_identity`，不帶類型旗標）；使用者只收 `type == "access"` 的 token（`verify_token`、`get_current_user`）；LDH 不發卡給使用者 id。殘留：升級前發的、寫代理人 id 的舊卡，到期前（發卡後 7 天）仍有效。測試：`tests/unit/test_identity_safeguards_security.py`。 |
| 代理人的檔案工具接受模型在參數裡自己填的專案編號，而且優先於對話綁定的專案；這條路不檢查專案是誰的，可能讀寫別人的專案。 | 專案只來自系統（`isolation/policy.session_project_id`：ctx 或對話綁定的專案），執行器不讀模型給的參數；擁有權在對話綁定專案時檢查。同上測試。 |
| 還原備份期間仍能刪除靈魂、刪除或改名自訂模型，和還原同時改動同一批資料。 | 回 409 `SYSTEM_RESTORE_IN_PROGRESS`：刪靈魂在身分檢查之後、驗密碼之前；改名在破壞性操作鎖裡檢查；刪除自訂模型（含經 `/v1/models` 刪除）緊接在取鎖之前。同上測試。 |
| 三個端點把例外原文回給呼叫者：`GET /heartbeat/test`、`GET /` 不用登入，`POST /mcp/hub/sync` 要特權角色；原文可能含內部網址或路徑。 | 原文只寫進 log：心跳測試回固定文字、`DEGRADED_REASON` 只留類別、hub 同步失敗回標準 `SYSTEM_ERROR`。同上測試。 |

### 靈魂與代理人的名稱會被當成路徑，或用別名指到別人的資料夾；編輯能建立靈魂（2026-11-07，ADR-0303）

| 弱點 | 修正與驗證 |
|---|---|
| 不分大小寫的檔案系統（Windows、macOS）上，只差大小寫或 Windows 8.3 短檔名的名稱，會指到別的代理人的資料夾，但系統把它當成另一個沒有擁有者的代理人：切成自己靈魂的一般使用者能讀到或改到別人靈魂的人設，也能讀到別人的舊對話統計；管理員能用這種名稱刪掉除錯身分。 | 名稱要逐字出現在目錄列表裡，不在列表、檔案系統卻說存在就是別名：查靈魂時不算（`soul_service._soul_dir`）；新的代理人 ID（建立靈魂、用編輯建立靈魂、自訂模型）不能是任何代理人資料夾的別名，也不能含 8.3 短檔名的標記（`soul_io.check_new_agent_name`），編輯與刪除也查會寫到的位置，否則回 422；不可刪名單不分大小寫。`is_owner` 的非人類那條路：Owner 角色逐字找不到擁有者時，只差大小寫的寫法找到別的擁有者就拒絕；沒有逐字擁有者時只能碰逐字已知的代理人。`tests/unit/test_soul_name_path_security.py`（不分大小寫的 Windows 本機用實際的別名與短檔名測，Linux 用模擬）。 |
| 在 Windows 上，部分名稱與路徑在檢查之前就會被當成網路位置存取，包括不用登入就能呼叫的端點，可能把服務帳號的 Windows 登入資訊送到外部主機。影響名稱會拼成路徑的地方（靈魂、代理人、使用者頭像）、代理人的檔案工具與專案根目錄的登記。 | 名稱先過 `is_zone_segment` 才碰檔案系統（`get_soul_data`、`is_toukasoul`、`get_vault_path`、`get_stats_path`、頭像、靈魂端點、`agent_service.check_known_target`）；ToukaMemory 拿不到路徑時不再自己拼。檔案工具與專案根目錄解析之前，先用字面比對磁碟或分享的開頭（`memory_server.utils.drive_bound.same_drive`），Windows 原樣交給系統的內部路徑寫法一律不收，專案根目錄在 Windows 上必須是絕對路徑。同上測試，`tests/unit/test_drive_bound.py`；測試的防線讓任何碰到哨兵網路主機的檔案系統呼叫都判失敗。 |
| 「編輯靈魂」能建立新靈魂或把舊資料夾轉成靈魂，除錯身分與切成靈魂的一般使用者也能用；一般使用者還能編輯沒有擁有者的靈魂。 | 只有重新輸入密碼的管理員能用編輯建立或轉換（也檢查 collection 撞名）；非人類只能編輯逐字存在、已標成靈魂的資料夾，Owner 角色另外要和目標有同一位人類擁有者（`authorization_gateway.shares_human_owner`）。同上測試。 |

### 連線的第三方金鑰留在瀏覽器（2026-11-07）

| 弱點 | 修正與驗證 |
|---|---|
| 在連線管理輸入的第三方 API 金鑰，會連同連線清單存進瀏覽器的 localStorage（`touka_connections`）。等後端回應的期間一定留著；後端回空清單、換後端，或用舊的 `/connections` 頁時，真值會一直留著。網頁被注入腳本，或有人讀得到這台電腦的瀏覽器資料，就拿得到金鑰。 | 寫進瀏覽器的清單一律把金鑰換成和後端相同的遮罩（`maskConnectionKeys`，經 `useStoredConnections` 與 `publishConnections`；通知其他元件的事件也只帶遮罩），真值只在記憶體裡、隨 `POST /v1/ui/connections` 送給後端，後端收下後記憶體裡也換成遮罩。從瀏覽器讀進來的清單也先換成遮罩，舊版留下的真值不會再被送出。載入時 `StoredConnectionKeyCleanup` 把舊版存下的真值換成遮罩，別的分頁寫回時再換一次，寫不回去就顯示提示。舊的 `/connections` 頁只寫本機，拿掉金鑰欄位。換後端時，還沒存到後端的金鑰不會帶到新後端，要在新後端重新輸入；只存在這個瀏覽器、從沒存到後端的金鑰（例如在舊頁輸入的），也要到設定的連線管理重新輸入。開著的舊版分頁要重新載入才會換；換成遮罩不代表瀏覽器抹掉了磁碟上的舊資料。`useConnectionSettings.key-storage.security.test.ts`、`StoredConnectionKeyCleanup.security.test.tsx`、`app/connections/__tests__/page.key-storage.security.test.tsx`、`tests/lint/test_connection_key_mask_security.py`（前後端遮罩逐字相同；逐行比對，攔下新增的未遮罩寫入點）、`tests/unit/test_connections_key_masking.py`。 |

### 前端開發伺服器替 AI 代理寫出指示檔（2026-11-06）

| 弱點 | 修正與驗證 |
|---|---|
| Next.js 16.4 起，`next dev` 偵測到 AI 程式代理時會在 `ToukaChat/` 寫出 `AGENTS.md`。那段指示要代理人把這個檔案和自己的工作一起 commit，和本專案給代理人的規則衝突；代理人可能照做，把不屬於這次任務的檔案帶進 commit。只影響開發環境，不進映像。 | `ToukaChat/next.config.ts` 設 `agentRules: false`，`next dev` 不再寫出，舊的那段也會被它移除。`tests/lint/test_chat_agent_rules_security.py`。 |

### 技能名稱與內容快照的代理人名稱會被當成路徑；系統技能可以被覆蓋（2026-11-06）

| 弱點 | 修正與驗證 |
|---|---|
| 技能的讀取、新增、刪除、打包、從網址安裝，以及靈魂的「啟用技能」，把技能名稱直接接成資料夾路徑，名稱沒有檢查；有特權的帳號（管理員、除錯身分、擁有靈魂的使用者）能讀寫或刪除技能資料夾以外的檔案。在不分大小寫的檔案系統（Windows、macOS）上，只差大小寫的名稱會指到既有的技能資料夾。 | 技能名稱一律經 `is_skill_segment`；已有同名資料夾時，名稱要和目錄列表的實際名稱完全相同（`SkillService._skill_dir`，列表用新的 `ResourceManager.list_child_names`：不跟隨連結，列不完整就拒絕）。新增技能的請求模型、建立引擎的驗證（改成整串比對，規則和寫入時一樣）也擋。名稱不合規的技能資料夾不列出。`tests/unit/test_skill_snapshot_path_security.py`。 |
| 系統技能（會注入其他使用者的請求）可以被「更新技能」或安裝覆蓋，覆蓋後就不再算系統技能、也能刪掉；技能資料夾裡的檔案很多時，系統技能可能沒被載入，因此能刪；內建系統技能的資料夾不在時，能用同名建立一般技能。 | 系統技能看內建名稱（`RESERVED_SYSTEM_SKILL_IDS`）、載入的清單與磁碟上的 `SKILL.md`；更新、安裝都不能覆蓋，也不能刪除，和設定頁只顯示「受保護」一致。安裝包不能自稱系統技能，建立引擎只有管理員能建立系統技能。載入技能改成直接列第一層資料夾，沒有筆數上限。同上測試。 |
| 內容快照的讀取與匯出沒有檢查代理人名稱，匯出能寫到快照資料夾以外，也能替不認得的名稱組裝快照。 | 名稱要是單一安全段（`is_zone_segment`），否則 422；不是查自己時，要和代理人清單的名稱逐字相同（只差大小寫、帶舊前綴都不算），否則 403。同上測試；`tests/unit/test_idor_soul_sandbox_security.py` 的跨擁有者案例改成先通過名稱檢查，確實測到擁有權檢查。 |
| 從網址安裝技能時也接受 http。 | 只收 https。同上測試。 |

### 提問的答案憑證可以被猜到、也會撞在一起（2026-11-06，ADR-0300）

| 弱點 | 修正與驗證 |
|---|---|
| `ask_user` 用模型給的工具呼叫編號當答案憑證。有些模型的編號是流水號，猜得到；兩段對話同時問也會撞在一起，先問的那段拿不到答案。 | 憑證一律由 `AskUserStore.generate_token()` 隨機產生。`tests/unit/test_ask_user_tool.py`、實際驗證 `e2e-real/session-attention.spec.ts`。 |

### 模型廠商的錯誤原文跟著回覆流出去（2026-11-05）

| 弱點 | 修正與驗證 |
|------|------|
| 模型回合失敗時，廠商回的錯誤本文或例外訊息會變成回覆文字。網頁聊天只顯示固定文字，但 SNS 會把它送進頻道並存進對話，IDE 與外部 API 會回給呼叫端，心跳會存成回覆、之後當上下文，群聊會送給下一位成員的廠商；多數路徑沒有遮憑證，部分沒有長度上限。廠商回顯金鑰或請求內容時，頻道裡的外人看得到 | `RoundError` 建立時就遮憑證與本機路徑、限 300 字（`utils/secret_text.py` 的 `sanitize_error_text`，和 hook 共用；遮兩次結果不變。規則偏保守：32 字以上連續的英數字（含 `-`、`_`）與 24 字以上的十六進位字串也會遮掉，例如特別長的模型名稱、trace id；不在完整網址裡的 `/v1/...` 這類路徑會變成 `<path>`），重試狀態文字也一樣；所有廠商的失敗都經過這裡。繞過它的心跳例外與子代理例外也接上。SNS 進來的對話（單人與群聊）由閘道標 `sns_source`，失敗的出口只送固定文字，不帶廠商名稱、狀態碼與原文，群聊下一位成員收到的也是固定文字。限制：遮罩只認常見格式，認不出的不保證（SNS 以外的來源仍拿得到遮罩後的文字）；本機 log 有幾處仍記原文，只有能看本機檔案的人看得到；300 字可能切在反引號中間，只影響格式。`tests/unit/test_model_error_text_security.py` 比對實際送出與存下的字串。四家廠商、SNS 單人與群聊（從閘道走真的管線與模型回合，外部依賴換成替身，例如 middleware、模型路由資料、身分與對話服務；群聊第二位成員的回覆是寫死的）、一般群聊下一位成員、心跳存檔走真的模型回合；心跳例外與子代理例外直接觸發例外路徑。拿掉任何一處都會紅 |

### 隔離規則用了跟隨連結算出的位置（2026-11-03，ADR-0293 後續 PR）

| 弱點 | 修正與驗證 |
|------|------|
| MCP 來源分類給程式資料夾時看解析後的位置：自建條目經連結引用另一個技能資料夾（連結也可以是隔離中的 MCP 自己在 sandbox state 放的），就拿到那個技能的讀與執行（拿不到寫）。 | 給的技能只看字面（`literal_managed_skills`），解析後的位置只用來多判自建、多凍結；人經連結設定 data 根時兩種寫法都認。`test_literal_grants_links_security.py`。 |
| 公開設定檔從解析後的錨點往上找：錨點路上有連結時，連結另一端上層的公開設定檔會授與唯讀。 | 從字面位置往上找，解析後和字面不同的不給。同上。 |
| 代理人的專案根解析後才授與，核對和授與之間換成連結就給連結另一端。 | 授與用字面位置，啟動器逐段不跟隨地開，換成連結就不執行。同上。 |
| 指到 data 根的連結被當成 data 根：APPDATA 對映成 personal_drive，也不算引用全部技能。 | 只有字面等於 data 根才算；經連結的當一般引用，整個 `managed` 都算已部署。同上。 |
| 懸空連結與鏡像根裡指進 Touka 目錄的連結，判斷時被放寬成第三方。 | 改用 `lexists`；解析後和字面不同就算代理人影響得到。同上。 |
| 對已建立的 `ZonePath` 再呼叫 `__init__` 能改掉它的錨點與段落。 | 重複初始化丟 `ZoneSegmentError`。`test_zone_paths.py`。 |

### 代理人寫得到的其他資料夾裡的連結（2026-10-30，ADR-0293 PR 2）

| 弱點 | 修正與驗證 |
|------|------|
| 演化寫入、讀取、刪除工具檔時先解析判斷再動作，兩者之間把技能資料夾裡的檔案或資料夾換成連結，Touka 的讀寫會落到連結另一端（可能是 Touka 自己的設定）。 | 技能資料夾的路徑只由 `tool_root` 交出，讀寫一律經 ResourceManager 的區內方法；遇到連結以 `skill_changed` 拒絕，指令的工作資料夾經 `zone_handoff` 交出。`tests/unit/test_evolution_links_security.py`、`test_evolution_security.py`。 |
| sandbox state 裡的建立、清除沙盒 home、開機清 `tmp` 與自測用字串路徑，會跟隨代理人在自己 `home`／`tmp` 裡放的連結。 | ST 的路徑只經 `proxy_state_zone`／`proxy_state_owner` 取得、全部走區內方法；`<owner>` 本身是連結只刪連結，上層是連結以 `proxy_state_link` 拒絕；版面與 RM 的 ST 不同時在建資料夾前拒絕。`tests/unit/test_sandbox_state_links_security.py`、`test_sandbox_state_access.py`、`test_soul_delete_sandbox_home_security.py`。 |
| 計分卡依工具軌跡裡的路徑讀產出檔，不限位置、跟隨連結。 | 只在文件輸出區裡不跟隨地讀，其他位置與連結回固定文字；路徑只從 `create_<kind>` 的軌跡項目取。`tests/unit/test_scorecard_artifact.py`。 |
| 靈魂檔的檔名來自模型，可以指進自訂模型底下的 `drive`（代理人資料夾），備份與暫存檔會跟隨那裡的連結。 | 只收單層名稱，目標在代理人資料夾裡或含代理人資料夾就拒絕。`tests/unit/test_soul_io_zone_security.py`。 |
| 還原備份時，zip 裡備份不會寫的 data 成員（例如 sandbox state、`mcp_servers`）也會被寫回，可能經代理人放的連結落到別處。 | data 成員的第一段只收備份會寫的資料夾與 data 根的 `*.db`，其他略過並列出。`tests/unit/test_manage_backup_links_security.py`。 |
| 執行器掛整個 `data/mcp_servers`，執行器裡的程式能把 `managed` 本身換掉。 | 只掛 `data/mcp_servers/managed`（掛載根不能被改名或刪除）；沒有 `managed` 的讀寫根時執行器不服務。`tests/unit/test_executor_server.py`、`test_executor_compose_security.py`。 |
| 技能名稱可以是執行器保留的名字（例如 `soul`），在 `managed` 底下建出後執行器停止服務。 | 技能名稱只經 `is_skill_segment`，擋下這 7 個名字與 Windows 保留名。`tests/unit/test_skill_names_security.py`。 |

### 模型輸出的外部資源、開發終端伺服器與 IDE 連線資訊（2026-10-30，ADR-0294）

| 弱點 | 修正與驗證 |
|------|------|
| ToukaChat 的 `npm run dev` 會一起啟動一個不用登入的終端伺服器（`terminal_server.mjs`），任何網頁都能叫它執行指令。正式映像不含它。 | 刪掉伺服器，`dev` 只開網頁。`tests/lint/test_chat_dev_terminal_security.py`。 |
| 聊天訊息與 artifact 的 Markdown 直接載入外部圖片，模型可以把對話內容放進圖片網址，瀏覽器一載入就送出去（還帶 Referer）。 | 圖片一律經 `markdownImagePolicy.decideMarkdownImage` 判斷（解析後比來源），只載入前端與 Touka 後端自己的來源，並加 `referrerPolicy="no-referrer"`；外部圖片改成「外部圖片（未載入）＋網站名稱」，點了才在新分頁開。模型輸出的 Markdown 只經 `SafeMarkdown` 顯示。ToukaChat `markdownImagePolicy.security.test.ts`、`SafeMarkdown.test.tsx`；`tests/lint/test_chat_markdown_render_security.py`。 |
| 流程圖（mermaid）畫圖時會先把圖放進頁面，圖裡的外部圖片（標籤裡的 `<img>`、圖片節點、角色圖示）在這時就載入；設定指令還可以改 `themeCSS`、`fontFamily`、`altFontFamily`，把載入外部網址的樣式帶進輸出；消毒也沒擋屬性與樣式裡的外部網址。 | mermaid 只在隱藏的沙箱框裡畫（`mermaidSandbox.ts`，沿用 artifact 預覽的 `allow-scripts` sandbox 與不准外部載入的 CSP），頁面本身不載入 mermaid；`secure` 加上這三個欄位並保留預設項目（`mermaidConfig.ts`）；框傳回的 SVG 再經 `sanitizeMermaidSvg`，移除會載入外部網址的屬性與樣式片段，圖的樣式與文字照常。`mermaidSandbox.security.test.ts`、`sanitizeMermaidSvg.security.test.ts`（真實 mermaid 11.16.1 輸出）；`tests/lint/test_chat_markdown_render_security.py`。 |
| ToukaIDE 寫檔時，工作區裡指向不存在位置的連結被當成不存在而通過路徑檢查，寫檔跟著連結寫到工作區外面；差異預覽按「接受」時不再檢查路徑，暫存檔放在共用的暫存區；讀檔跟隨連結，遇到 FIFO 會一直卡住。 | 路徑檢查改用不跟隨連結的 `lstat`，懸空連結解不開就拒絕；讀寫只經 `noFollowFile.ts`（POSIX `O_NOFOLLOW|O_NONBLOCK`、只認一般檔案，Linux 開檔後核對實際位置、核對後才清空；Windows 讀寫前確認不是連結）；按接受時重新檢查、路徑變了不寫；暫存檔放在 0700 的私人資料夾、用完或出錯都刪掉。ToukaIDE `workspacePathSecurity.test.ts`、`noFollowFile.test.ts`、`diffManagerSecurity.test.ts`、`fileHandlersWrite.test.ts`。 |
| ToukaIDE 的連線資訊檔（含權杖）在 Linux 共用的 `/tmp/gemini/ide/` 用預設權限寫，別人讀得到；資料夾可能是別人先建的或是連結；Touka 讀的時候不看擁有者，別人放的假檔案會把 Touka 導去別處。 | IDE 只在自己的 0700 資料夾寫 0600 的新檔（不跟隨連結，上層暫存資料夾不安全就不寫並警告）；Touka 只讀自己的、別人不能寫的資料夾與檔案（`open_read_no_follow`＋`fstat`），進不去的資料夾略過。Windows 照舊。ToukaIDE `discoveryFile.test.ts`；`tests/unit/test_ide_discovery_security.py`。 |

### 代理人個人空間裡的連結（2026-10-30，ADR-0293）

| 弱點 | 修正與驗證 |
|------|------|
| 代理人的終端可以在自己的個人空間（`personal_drive/<id>`、`custom/<id>/drive`）裡建符號連結或 junction；Touka 自己以 Touka 的權限讀寫這些資料夾時（個人空間目錄、任務板、派工結果、互審蒐證、上傳、回檔、生圖、GDPR 匯出、診斷、備份與還原等）會跟隨連結，代理人因此能讓 Touka 替它讀寫 Touka 自己的設定（例如 `config/hooks.json`、`users.json`）。ADR-0292 只改了代理人的檔案動詞。 | 個人空間裡的路徑只用 `ZonePath` 表示、只經 ResourceManager 的區內方法讀寫，從錨點逐段不跟隨連結（`memory_server/utils/zone_paths.py`）；字串方法碰到個人空間丟 `ZonePathRequiredError`，遞迴的列、找把個人空間剪掉，刪、複製、打包整個拒絕。各功能的 `*_links_security.py`、`tests/unit/test_resource_manager_zone.py`、`test_resource_manager_string_zone.py`、`test_no_follow_zone.py`；靜態檢查 `tests/lint/test_zone_path_guard.py`；測試期間的絆線 `test_zone_tripwire.py`；改壞清單 `tests/zone_mutations.json`。 |
| 重置、刪除靈魂、刪除與改名自訂模型時，個人空間的根或裡面的資料夾是連結，刪除或搬移會落到連結另一端。 | 任何副作用之前先查個人空間根，是連結就整個失敗、什麼都不做（409 `AGENT_DRIVE_LINKED`）；之後停掉這個代理人的全部指令、操作結束前不開新指令；刪樹不跟隨連結，改名只改名不複製（`rename_agent_container`）；設定頁的 `DELETE /v1/models/{id}` 刪自訂模型時走同一條路、也查擁有權（以前不是擁有者的一般使用者也刪得掉），最底層的刪除沒有標記就拒絕。`tests/unit/test_agent_reset_links_security.py`、`test_custom_model_links_security.py`、`test_terminal_agent_stop.py`。 |
| 還原備份時，`data/` 與 `config/proxy/` 底下名稱是雙斜線開頭的成員會把 zip 的內容寫到 data 或設定資料夾以外，名稱含 `..` 的會把既有的檔案搬到這兩個資料夾以外。 | 名稱有空段、`.`、`..` 或從根、磁碟代號開始的成員略過並列出。`tests/unit/test_manage_backup_links_security.py`。 |
| `/v1/outputs` 回檔依路徑開檔，檔案換成連結時回的是連結另一端的內容。 | Linux 不跟隨地開好檔案再交出（`ZoneFileResponse`）；Windows 本機的時間差見已知限制。`tests/unit/test_zone_file_response.py`。 |
| 設了 `vault_jail_arg` 的 MCP 伺服器拿到代理人個人空間的根，伺服器自己的讀寫不經 ResourceManager、會跟隨連結。 | 這類伺服器的工具呼叫一律以固定原因拒絕、不送出，在審批卡與 hook 之前（`services/mcp_vault_jail.py`）。`tests/unit/test_mcp_vault_jail.py`。 |
| 隔離層的可寫規則是各處自己判斷「在不在代理人資料夾裡」。 | 改由 `zone_of`／`contains_zone`／`anchor_at` 判斷；每個接上 runner 的動作與 MCP 種類實際建出 profile，每條可寫規則都在代理人資料夾裡或是錨點本身。`tests/unit/test_isolation_writable_roots.py`、`test_isolation_zone_shapes.py`。 |

### Hook 對抗式複審找到的缺口（2026-10-29，合併前修正）

| 弱點 | 修正與驗證 |
|------|------|
| 一般使用者能把專案根登記在設定資料夾、`config/hooks/` 或它們的上層。決定 5 只把專案根當禁區，代理人卻能經專案檔案工具寫進 hook 腳本，下一次 hook 就以 Touka 自己的權限執行它。 | 一般使用者的專案根沿用 ADR-0272 的永不授權規則（`isolation/profiles.project_root_reason`）：受保護的位置與上層、經連結指到受保護位置的一律拒絕，容器裡另查 Touka 目錄。登記與更新專案回 422，列專案檔案與每次專案檔案工具呼叫也拒絕。管理員與 Debugger 不受限（已知界線，見 ADR-0292 決定 12）。`tests/unit/test_project_root_protected_security.py`。 |
| hook 參數只要不在禁區就放行；工作區根與 MCP 伺服器的可寫資料夾不在禁區裡（使用者之後能在工作區根底下登記專案），`config/hooks/` 本身是連結時也沒擋。 | 參數裡看起來像路徑的字詞一律要在 `config/hooks/` 裡（`outside_hooks_dir`），`config/hooks/` 與經過的每一層不能是連結（`linked_path`）；指令放在別處時禁區加上工作區根與 MCP 可寫資料夾，讀不到 MCP 隔離設定檔就不執行。`tests/unit/test_hook_paths_security.py`。 |
| hook 服務自己出錯（解讀、記錄、組事件內容）時例外往上丟：聊天請求或工具呼叫跟著失敗，例外原文可能進回應。 | 三個接線點與服務內部都接住例外，記 log、當成沒有 hook 結果；執行紀錄只記例外類型。`tests/unit/test_hook_service.py`、`test_hook_wiring_security.py`。 |
| 被 UserPromptSubmit 擋下的訊息留在對話樹裡，下一輪組歷史時照樣送給模型；心跳、摘要與歸檔讀存檔時也看得到。 | 聊天前端把這一輪從對話樹拿掉，照「後端沒有存文字」的完成流程以 revision 比對存回，文字放回輸入框；已知空窗與自己組歷史的用戶端見 ADR-0292 決定 14。`ToukaChat` 的 `stream_tree.hookBlocked`、`StreamRegistryProvider.hookBlocked`、`useChatStream.incognito` 測試。 |
| http hook 的逾時只管連線與每次讀取，伺服器慢慢回可以拖過上限；`hooks.json` 存著 http 標頭（可能有權杖），代理人讀它不算底線。 | 逾時改成整次請求的上限、讀到 64 KiB 就停止並關閉連線；用終端讀寫 `hooks.json` 屬底線 F2。`tests/unit/test_hook_runners_security.py`、`test_hard_floor_security.py`。 |
| 群聊時 hook 補充說明裡的 `@別名` 會被當成點名，hook 的輸出能叫其他靈魂發言。 | `group_router` 找點名前先拿掉 `<hook_output>` 區塊。`tests/unit/test_group_soul_only.py`。 |
| 其他：`config/hooks/` 沒有排除在版控與映像外；設定檔讀不到或被刪掉時變成沒有 hook；只有工具結果的 user 回合也觸發 UserPromptSubmit；`continue: false` 被忽略。 | `.gitignore`、`.dockerignore` 排除 `config/hooks/`（`test_public_repo_hygiene.py`）；讀不到或被刪掉時沿用上一份好的設定；工具結果回合不觸發；`continue: false` 在能擋的事件擋下。ADR-0292。 |
| 第二輪：插話不經 UserPromptSubmit，被擋的內容能改用插話送進這一輪；SNS 外人訊息在 hook 執行前就寫進對話，被擋下也留著。 | 插話進佇列前跑 UserPromptSubmit，擋下回 403、不進佇列；SNS 等 pipeline 跑完才寫訊息，被擋下的不寫。`tests/unit/test_interjection_endpoint_security.py`、`test_sns_gateway.py`、`ToukaChat` 的 `useInterjectionQueue` 測試。 |
| 第二輪：PreToolUse／PostToolUse 只比對模型叫的名稱，規則寫新名稱（`execute_command`）時，模型叫舊名稱（`bash`）就不會觸發。 | 舊工具名稱也比對它對應的新名稱，事件內容多 `tool_aliases`。`tests/unit/test_hook_wiring_security.py`。 |
| 第二輪：事件內容的工具參數和執行器共用同一個物件，MCP 分支之後補上的 `agent_id` 與換成實際路徑的根目錄會出現在 PostToolUse 的事件內容。 | 建事件時先複製參數。`tests/unit/test_hook_wiring_security.py`。 |
| 第二輪：管理員的靈魂在前景交談時執行身分是靈魂（ADR-0154），被當成一般身分擋下管理員自己登記的專案；本機安裝時安裝根底下 Touka 自己的第一層資料夾（`.venv`、`.git`、`ToukaChat` 等）能當一般使用者的專案根；檢查沒做完時說成「受保護的位置」。 | 管理員擁有的靈魂不受限；本機安裝根底下第一層是 Touka 自己的資料夾時拒絕；檢查沒做完時回 `scan_limit`、另外說明，也不放行。`tests/unit/test_project_root_protected_security.py`。 |
| 第二輪：hook 參數裡 POSIX 用 `:` 串起來的路徑清單與 `file:` 網址沒有逐一檢查；http 標頭名稱能帶冒號或空白，也能另設 `content-type` 蓋掉 JSON 型別。 | 路徑清單逐段檢查、`file:` 網址拒收（`file_url`）；標頭名稱必須是 HTTP token，Touka 自己送的四個標頭不能設定。`tests/unit/test_hook_paths_security.py`、`test_hooks_config.py`。 |
| 第三輪：「只要有一位管理員擁有」就讓靈魂的專案工具不受專案根限制，管理員與一般使用者共同擁有的靈魂整個不檢查。 | 改成所有擁有者都是管理員才放行（`authorization_gateway.only_admins_own`）。`tests/unit/test_project_root_protected_security.py`。 |
| 第三輪：UserPromptSubmit 或 PreToolUse hook 執行期間按停止擋不住：hook 放行後照常送模型、照常執行工具。 | hook 跑完後查這個對話的停止旗標，送模型前回 409 `PROMPT_STOPPED`、工具回 `stopped_by_user`；前端還沒有串流時也送這個對話的停止。`tests/unit/test_hook_wiring_security.py`、`StreamRegistryProvider.persistence.test.tsx`。 |
| 第三輪：參數裡黏在單字母選項或 `@` 後面的絕對路徑（`-I/data/lib`）與字詞中間的 `file:` 沒檢查；事件內容有落單的 surrogate 時整批 hook 不跑；hook 等待被取消時子程式沒被結束；SNS 外人訊息被擋時平台回「內部錯誤」。 | 這幾種寫法照路徑檢查；surrogate 換成 `?`；任何例外都結束行程樹；SNS 被擋時不回覆、不丟錯。`tests/unit/test_hook_paths_security.py`、`test_hook_service.py`、`test_hook_runners_security.py`、`test_sns_gateway.py`。 |
| 第四輪：hook 執行期間按停止，無痕對話（查不到對話紀錄，停止端點回 403）、上一則回覆結束後 10 分鐘內（舊的結束登記讓不指名的停止回 404），或查狀態與送停止之間串流剛好開始時，停止都沒送到，照常送模型。 | 請求開始時記下這則還沒開始串流的請求是誰送的，不指名的停止認出請求者本人就設旗標、不查對話紀錄；有進行中的串流時照舊要指名。前端在沒有進行中的串流時送不指名的停止，回 404 時再讀一次、是這一輪才指名停止。`tests/unit/test_stream_resume_endpoints.py`、`test_hook_wiring_security.py`、`StreamRegistryProvider.persistence.test.tsx`。 |
| 第四輪：Windows 上 `-javaagent:` 這種冒號後面直接接磁碟絕對路徑的參數沒檢查；插話被擋時理由沒有上限；hook 逾時或被取消時在事件迴圈上同步結束程式（Windows 的 taskkill 會卡住其他請求）。 | 字詞中間 `:`／`@` 後面的絕對路徑照路徑檢查；插話的擋下理由和聊天一樣最多 4,000 字；結束程式改在執行緒裡做。`tests/unit/test_hook_paths_security.py`、`test_interjection_endpoint_security.py`、`test_hook_runners_security.py`。 |
| 第五輪：自己在別人的對話編號下有一則等待中的請求，就能用不指名的停止中斷那個對話（停掉別人的回覆、結束別人的程式）；無痕對話在 hook 執行期間按停止，同一對話的下一則請求開始時清掉旗標，這一則照常送模型。 | 停止標在這個人自己還在等的那一則請求上，下一則請求清不掉；HookLayer 跑完 hook 後、開始串流之前都會再看一次，已停止就回 409、不送模型。對話存在時要能存取這個對話才一併停整個對話，沒有權限回 403；對話不存在（無痕或還沒存）只停自己的請求。`tests/unit/test_stream_resume_endpoints.py`、`test_hook_wiring_security.py`、`test_dispatcher_resumable.py`。 |
| 第五輪：Windows 上字詞中間的 `C:evil.jar` 這種只有磁碟代號、沒有斜線的路徑（以該磁碟的目前資料夾為準）沒檢查。 | 字詞中間 `:`／`@` 後面接磁碟代號就照路徑檢查並拒絕（不是絕對路徑）；Linux／Docker 上參數裡的網址照路徑清單分隔符拆開、會被拒絕，寫在文件與測試裡。`tests/unit/test_hook_paths_security.py`。 |
| 第六輪：工具在等 PreToolUse hook 時按停止，同一個對話的下一則請求（或下一次心跳）開始時清掉旗標，hook 跑完後工具照常執行；心跳的脈衝之間同樣認不出被清掉的停止；換綁對話的交易進行中按的停止要等換綁寫完才擋下；串流開始前按停止時，靈魂會被記成主要模型失敗、可能改用備援模型再送一次。 | 對話每被停止一次記一次（只增不減）；每次執行開始時記下次數（前景請求在清掉殘留旗標之後、心跳在整次執行開始時），hook 跑完時與心跳的脈衝之間次數變多就當成被停止。換綁對話之前也先看一次。使用者停止不記成模型失敗、不換備援模型。`tests/unit/test_hook_wiring_security.py`、`test_continuity_event_hooks.py`、`test_dispatcher_resumable.py`、`test_proxy_fallback_family.py`、`test_rhythm_interrupt.py`。 |
| 第六輪：字詞中間 `:`／`@` 後面接 `//` 的路徑（`-javaagent://host/share/x.jar`，Windows 上是 UNC）沒檢查；hook 程式用連結指進 `config/hooks/` 時改走一般的禁區檢查，不查硬連結；MCP 工具用裸名稱叫時，寫成工具清單上正式名稱 `server__tool` 的比對規則比對不到。 | 只有 `:` 前面整段是網址的 scheme 時才當成網址略過，其他照路徑檢查（Windows 回 `unc_path`）；解析後在 `config/hooks/` 裡的指令照 `config/hooks/` 的規則查（要照字面寫，用連結或 bind mount 這類別名指進去的拒收）；比對名稱加上 `server__tool`。`tests/unit/test_hook_paths_security.py`、`test_hook_wiring_security.py`。 |
| 第七輪：代理人把自己的專案根弄成連結迴圈（或讓某個禁區根讀不到狀態），建立路徑檢查時整個丟出例外，所有 command hook 都不執行，存檔也回 500。 | 每個禁區根各自處理：解析不出來或讀不到識別碼的只略過那一項（字面照禁）；指令本身查不了時回 `unverifiable`（拒收）；設定資料夾或 `config/hooks/` 讀不到時每個 hook 都回 `unverifiable`。`tests/unit/test_hook_paths_security.py`。 |
| 第八輪：http hook 的回應有壓縮時，64 KiB 上限算在解開之後，幾百位元組的回應會先解成幾百 MiB（壓縮炸彈）。 | 送 `Accept-Encoding: identity`，回應有壓縮就算失敗、不解開，上限算的是收到的位元組；設定裡不能改 `Accept-Encoding`。`tests/unit/test_hook_runners_security.py`、`test_hooks_config.py`。 |
| 第八輪：代理人在上層專案裡把下層專案根換成指向直譯器資料夾或 `/` 的連結，那裡就變成禁區，所有程式不在 `config/hooks/` 的 command hook 都被拒（失敗不擋，等於沒設）。 | 使用者登記的根（專案根、MCP 可寫資料夾）路上有連結時只禁字面：隔離層不授權這種根，連結指到的地方代理人的終端寫不到（專案檔案工具見第九輪）；Touka 自己的資料夾照舊跟著解析。`tests/unit/test_hook_paths_security.py`。 |
| 第九輪：只有管理員擁有的靈魂與 Debugger 用專案檔案工具時不檢查專案根，檔案工具又會跟著連結寫：代理人在上層專案裡把下層專案根換成指向 `config/hooks/` 的連結，就能改寫不經隔離執行的 hook 程式（容器裡一般身分的工作區檢查看的是宿主路徑，也看不到容器裡的連結）。 | 代理人（含 Debugger 與只有管理員擁有的靈魂）的專案根路上有連結（解析前後不同）時，專案檔案工具一律拒絕（`profiles.has_link`，`reason: "linked_root"`），查翻譯後的路徑；和隔離層的永不授權規則一樣。人類照舊。`tests/unit/test_project_root_protected_security.py`。 |
| 第十輪：代理人的檔案動詞先解析路徑、確認在根底下才開檔，這中間路上任何一段（個人空間或專案）都可能被換成連結：同一個對話裡用背景執行的終端指令不斷把資料夾換成指向 `config/hooks/` 的連結，寫入就會落到根外面，改寫不經隔離執行的 hook 程式。 | 檔案動詞開檔不跟隨連結（`memory_server/utils/no_follow.py`、`ResourceManager` 的 `*_no_follow` 方法）：Linux 從檔案系統的根起逐段以 `O_NOFOLLOW` 開，寫入、改名、刪除都在開好的上一層資料夾裡做；Windows 開檔後查連結並比對檔案識別碼、建立或寫入時開檔前也查（Windows 本機的代理人終端每條指令都要人核准）。list、find 與個人空間目錄走訪中途才換成連結時，仍可能列出根外面的檔名（個人空間目錄還會記下大小與修改時間；不含內容），見 ADR-0292「已知的界線」。`tests/unit/test_file_ops_no_follow_security.py`。 |
| 第十輪：檔案動詞的 list、find、grep 會跟著代理人在根裡自己建的連結走，讀到根外面的檔案（例如 `hooks.json` 標頭裡的權杖、`.env`）。 | list 只列連結名稱、不進入；find、grep 不進入也不列出連結，讀檔也不跟隨連結；個人空間目錄讀檔算雜湊時同樣不跟隨。`tests/unit/test_file_ops_no_follow_security.py`。 |
| 第十四輪：專案檔案工具查過專案根沒有連結之後，讀寫時又重新解析一次根；這中間把根本身換成連結，讀寫就落在連結另一端（可以是 `config/hooks/` 或設定資料夾），第九輪的檢查擋不住。 | 查有沒有連結與是不是受保護的位置用同一次解析的結果；讀寫時再解析的根和查過的真實路徑不同就拒絕（core ops 的 `root_is_real`）。`tests/unit/test_project_root_protected_security.py`、`test_file_ops_no_follow_security.py`。 |

### 統計端點的 token 用量看得到別的靈魂（2026-10-29）

| 弱點 | 修正與驗證 |
|------|------|
| 一般使用者帶 `X-Agent-ID` 切到自己的靈魂時，身分會變成那個靈魂的 Owner 代理；這時 `GET /v1/stats` 的 `token_usage` 經 `resource_manager.list_all_agent_stats` 列出所有代理人的 token 用量，不只自己的。外流的是用量數字，以及從鍵看得出別人有哪些靈魂（`stats/` 底下所有代理人的 id），不含對話內容。 | 列出的每個代理人先用和背景紀錄同一個判斷（`authorization_gateway.can_access_session`，同一次請求每個靈魂只判斷一次）過濾，看不到的不讀檔、也不出現在回應裡：Owner 代理只看自己。人類 admin 與 Debugger 照舊看全部；其他身分（一般使用者不帶 `X-Agent-ID`、admin 代打、其他代理角色）照舊拿到空的，這次只收窄、不放寬。回應的鍵與型別不變，openapi 不變。`tests/proxy/test_stats_scope_security.py`。 |

### 統計端點的背景工作與用量沒有依身分過濾（2026-10-28）

| 弱點 | 修正與驗證 |
|------|------|
| `GET /v1/stats` 只要登入就回所有靈魂的 `background_activity`（正在跑的心跳）與 `interrupted_runs`（上次沒跑完的背景工作，含會話 id），也回全域 `stats/usage_audit.csv` 的最後 50 筆與總數，以及派工伺服器的程序編號（pid）。一般使用者看得到別人的靈魂在做什麼、系統用了多少。 | 背景紀錄逐筆用 `authorization_gateway.can_access_session` 判斷（和會話存取同一套規則）：admin（含代打）與 Debugger 看全部，人類看自己擁有的靈魂，代理只看自己，對不到靈魂的紀錄只給 admin 與 Debugger；同一次請求每個靈魂只判斷一次。用量紀錄只有 admin（`is_admin_authority`，含代打）才讀檔，其他人回 `[]`／`0`；派工伺服器的 `pid` 對 admin 以外回 `null`，`status`、`restarts` 照舊。回應的鍵與型別不變，openapi 不變。`token_usage` 的外流隔天另修，見上一節。`tests/proxy/test_stats_scope_security.py`。 |

### 新的執行器入口忘了開「只用這一輪列出的工具」（2026-10-27）

| 弱點 | 修正與驗證 |
|------|------|
| 執行器開關 `enforce_advertised` 預設關（ADR-0269），靠結構測試確保正式程式只有兩個建立點。T1 之後同一個開關還管使用者各自授權的 MCP 要人在場（ADR-0281），以後新增入口忘了開，兩道會一起失效。現在兩個正式入口都設對，沒有可利用的漏洞。 | 開關改成預設開，只有人按的 `/debug/execute` 明寫關；結構測試 C2 改成守「誰能關、誰能換掉核對」：`ToolExecutor` 只能被直接呼叫（當參數、基底類別、指派對象、取屬性、交給變數都算違規，直接呼叫不得 `**`）；字面 `False` 只准直接寫在模組層 `debug_execute_tool`；執行器檔只能有一個模組層的 `ToolExecutor`，核對方法只定義在它身上、關鍵方法不加裝飾器，私有屬性只在它的 `__init__` 寫；私有屬性與核對方法在執行器以外不得出現；`inspect.signature` 釘住預設。用算出來的字串仍繞得過（結構測試的極限，ADR-0285 已知限制）。ADR-0285 甲-3；`tests/unit/test_advertised_tool_list_security.py`。 |

### 刪除靈魂與重置期間心跳照跑（2026-10-27）

| 弱點 | 修正與驗證 |
|------|------|
| 刪除靈魂從檢查到清除整段沒有鎖，也不和重置、記憶清除互斥（檢查與清除之間的 TOCTOU）。清隔離家目錄要好幾秒，這段期間寫進來的記憶會變成孤兒；刪除前就在跑的心跳刪完照樣跑完，結束時寫活動紀錄、剪裁時把舊對話庫資料夾重新建出來；重置時心跳也照寫。`/awaken`、`/retrigger` 都不知道這個靈魂正在刪除或重置。取消註冊五步的失敗全被吞掉，照樣回成功（ADR-0262、ADR-0270）。 | 刪除、重置共用不等待的破壞性操作鎖並標記目標，記憶清除也標記到工作結束；心跳開跑前、每個脈衝前看標記，看到就停、不寫結束事件、不剪裁，剪裁做完才拿掉登記；`/awaken`、`/retrigger` 回 409。刪除時還有心跳在跑就叫它停下、回 409 `SOUL_HEARTBEAT_RUNNING`，清完家目錄後再查一次記憶與活動紀錄；取消註冊失敗回 500 `SOUL_UNREGISTER_INCOMPLETE`（只列步驟名稱）。心跳記下開跑時的代數，重置先做完也照樣在下一個脈衝前停（中斷旗標被前景訊息清掉時，要等這個脈衝跑完）。仍擋不住：這段期間人自己的前景聊天、SNS、群聊寫入（刪除靠再查擋下）；重置不等正在跑的那一輪模型呼叫，自檢之後才寫進來的不在報告裡；心跳派出的子代理不在登記裡，刪除之後寫結果會重建個人空間裡的結果資料夾。ADR-0287；`tests/unit/test_heartbeat_blocked_during_destructive_ops.py`、`test_soul_delete_memory_guard.py`、`test_heartbeat_awaken_hardening_security.py`、`test_reset_orchestrator.py`。 |

### 模型寫的任務與舊紀錄能偽造可信區塊（2026-10-25）

| 弱點 | 修正與驗證 |
|------|------|
| 每一輪附在最後一則 user 訊息的 `<continuity>` 區塊標成「系統記下的事實」，但看板那一行原樣印出模型自己取的任務 id（`continuity_service.py`，ADR-0267）；id 沒有格式限制，可以帶換行、假的「最後一則人類訊息」或 `</continuity>`，之後每一輪（含心跳）都會當成系統事實。同一個 id 也原樣出現在 system 的 `<mission_awareness>`，描述的換行還能多造一行任務。前情摘要與家對話只中和 `historical_data` 標籤：摘要裡一個 `</conversation_summary>` 會讓 Claude 送出前的區塊重排提早結束，後面的文字留在穩定前綴、沒有任何界線，還進跨回合快取。由 10/15 的程式審查（High）與這次的修法調查找到 | `<continuity>` 看板那一行改用 `safe_ref`；`<mission_awareness>` 的文字保留原文（mission 工具要完全比對 id），換行換成 `⏎`、控制字元換成空白、prompt 區塊 tag 中和；前情摘要與家對話另外中和所有 prompt 區塊 tag（新純函式 `neutralize_tags`），控制字元先換成空白；家對話先把多模態 JSON 字串還原成送出的形狀再中和（原本在原始 JSON 上中和，`<` 寫成 u003c、`/` 前加反斜線這類 JSON 跳脫解開後就變成真的 tag，連歷史資料界線本身也能被關掉，從 ADR-0257 就有），巢狀的工具結果與思考內容也中和；中和用的 regex 改成 possessive 量詞，`<` 後面一長串空白不再花平方時間卡住主迴圈（[ADR-0285](docs/architecture/adr/0285-prompt-boundaries-for-model-written-text.md)）。測試：`tests/unit/test_mission_board_boundary_security.py`（偽造的 id 與描述不能多造行、關閉或另開區塊；一般 id 與文字原樣）、`tests/unit/test_historical_data_boundary_security.py` 新增的案例（摘要經重排後注入文字不留在穩定前綴、JSON 跳脫、巢狀內容、控制字元、每個區塊 tag、長空白）；先寫的測試在照原樣回傳的空殼上 8 個紅、實作後全綠；程式審查（內部子代理與 xAI grok-4.7）抓到的 JSON 跳脫繞過與長空白，補的測試在修正前的版本上 10 個紅、長空白超過 300 秒，突變 27 個全紅 |

### 自訂模型改名會拿走或弄丟擁有權（2026-10-25）

| 弱點 | 修正與驗證 |
|------|------|
| 自訂模型改名時，擁有權只改呼叫者自己的清單：admin 替別人改名，新 ID 會加到 admin 名下、原主人失去這個模型。擁有權用兩次寫入先移除再加回，加回失敗時主人新舊兩個 ID 都進不去；資料夾搬完後 config.json 改不了 id 也照樣算成功。刪除只拿掉呼叫者清單裡的 ID，留下的殘留在別人新建自訂模型、改名或建立靈魂成同一個 ID 時，會讓舊主人能讀、改、刪這個新模型（含 system prompt），或成為新靈魂的擁有者（擁有清單是靈魂和自訂模型共用的）；建立靈魂不擋和既有自訂模型完全同名；和靈魂同名的舊資料夾改名或刪除時會連靈魂的擁有權一起動；不分大小寫的磁碟上只差大小寫的 ID 會被當成同一個模型，非人類的 Owner 身分因此查不到擁有者、被當成公用模型放行；別的身分的個人空間（`custom/<id>/drive`）也能被當成模型改名或刪除。由 10/15 的程式審查、這次的修法調查與三輪程式審查找到 | 改名改成一次原子寫入，把所有使用者清單裡的舊 ID 換成新 ID、拿掉別人清單裡新 ID 的殘留（`UserService.rename_owned_agent`，禁令 21）；新建自訂模型與建立靈魂時一次換掉這個 ID 的擁有權（`claim_owned_agent`），刪除從所有人的清單拿掉（`remove_owned_agent_from_all`）；建立靈魂擋和既有自訂模型完全同名；和靈魂同名的舊資料夾不能改名、刪除時不動清單；查看、存檔、改名、刪除只認名稱完全相同、有 config.json 的模型資料夾；新 ID 不能是 DebugAgent、DispatchAgent；config 或擁有權寫不進去時把資料夾與 config 搬回、回 500，搬回也失敗寫 AUDIT；ModelStudio 改名失敗就停下、不再對新 ID 存檔（[ADR-0254](docs/architecture/adr/0254-iso-c1-small-fixes-and-execution-gaps.md) 2026-10-25 補記）。測試：`tests/unit/test_custom_model_rename_security.py`、`tests/unit/test_soul_crud_real_writes.py`、`ToukaChat/src/components/layout/__tests__/ModelStudio.test.tsx`（修前紅、修後綠） |

### 政策稽核帳本記下整條終端指令（2026-10-25）

| 弱點 | 修正與驗證 |
|------|------|
| 每次權限判斷都在 `stats/decisions.csv` 記一列，終端指令那一列的 resource 欄原樣記下整條指令；指令裡帶的金鑰（`curl -H "Authorization: Bearer ..."`、`OPENAI_API_KEY=... python x.py`、`--password ...`）就明文留在這個檔（禁令 23 同類）。這個檔跨靈魂共用、重置靈魂時刻意保留（ADR-0104），備份也會打包整個 `stats/`；沒有網頁或 API 直接讀它。2026-10-23 修日誌時列為後續待處理 | 終端指令那一列改成只記 `[command program=<名稱或?> chars=<原文字元數>]`，參數和值一律不記；認不出程式名稱（例如 PowerShell 的 `$env:…` 開頭、引號開頭的路徑、帶引號的設定值）就記 `?`，程式名稱本身像金鑰也記 `?`。其他列記工具名稱，不像工具名稱的內容只記長度。只改寫進檔案的那一份，權限判斷照舊看完整原文（[ADR-0283](docs/architecture/adr/0283-policy-ledger-command-summary.md)，`ToukaProxy/src/utils/audit_resource.py`）。沒採用「遮掉認得出的金鑰寫法」：要認的寫法太多、仍會漏網。測試：`tests/unit/test_audit_resource_security.py` 的純函式案例與經 `classify_command`、ToolExecutor Gate 2 的真實寫檔路徑，整列所有欄位都不得含假金鑰的任何 8 字片段；黑名單樣式命中指令後段時仍是 DENY；`PolicyContext` 不被改動；只照 shell 的方式切段（Unicode 空白與 `\r` 不切）、值是空的設定記 `?`，設定值、程式段落與工具名稱的字元集逐字元固定；建 `PolicyContext` 的位置、action 與 resource 用 AST 固定，列出的其他建法與改寫法一律擋下（範圍見 ADR-0283 決定 5；修前紅、修後綠）。已寫進帳本的舊列不自動改；真的有金鑰時要到廠商那邊換掉，因為對話紀錄、payload 日誌與備份裡也有 |

### braces 公告撤回與回補退役（2026-10-24）

| 弱點 | 處理與驗證 |
|------|------|
| CVE-2026-93687／GHSA-vfj7-8cjw-p6xm：braces ≤ 3.0.3 遇到深層巢狀 pattern 會耗盡 call stack（Chat／IDE 的開發相依）。上游沒有修正版，Touka 曾以固定 PR72 的 depth 上限對安裝好的 3.0.3 做同版本回補（ADR-0237）。GitHub 於 2026-10-23 撤回這則公告，理由是「實際上無法被利用」 | **這是公告撤回，不是修好了**：braces 仍是官方原版 3.0.3（上游最新版），公告的 CVE 編號仍在（CVE 編號、撤回時間與理由取自 GitHub advisory 資料，2026-10-24 以 `gh api advisories/GHSA-vfj7-8cjw-p6xm` 查證）。回補與 Guard #23 的 braces 證據檢查整套退役（[ADR-0282](docs/architecture/adr/0282-braces-backport-retirement.md)）；braces 在兩份 lock 都只有一份、標開發相依，產品執行環境不用它。公告若日後恢復，Guard #23 會照常變紅再評估。退役同時收緊 Guard #23 一項：lock 每個套件都要有 SHA-512 integrity；「掃描途中 npm 來源被改就中止」原本在 braces 證據檢查裡，保留下來、改成不依賴 braces（`tests/unit/test_guard_node_cve.py`） |

### IDE 本機 MCP 伺服器的錯誤頁帶出 stack 與檔案路徑（2026-10-24）

| 弱點 | 修正與驗證 |
|------|------|
| ToukaIDE 的本機 MCP 伺服器沒有自己的錯誤處理。請求內容解析失敗（格式錯的 JSON 400、超過大小 413、壓縮內容 415）或路由丟出未預期的錯誤時，由 Express 預設處理回 HTML 錯誤頁；擴充套件與打包設定都不設 `NODE_ENV`（除非使用者自己的環境設成 production），所以錯誤頁含 stack，裡面有擴充套件的絕對路徑（含 Windows 使用者名稱）。JSON 解析排在 Bearer 驗證與 Host／Origin 檢查之前，同一台電腦上的其他程式不帶權杖就看得到（伺服器只綁 loopback）；惡意網頁若用 DNS rebinding 讓請求變成同源，也能讀回這個錯誤頁。由 body-parser 暫時解法（GHSA-27r3-jxmh-p828）的獨立審查查到 | `ToukaIDE/src/mcp/server.ts` 在掛完 MCP 路由之後加一個錯誤處理，狀態碼照 Express 的順序取（先 `status`、再 `statusCode`，只收 400～599，其他當 500）：4xx 回固定的 `{"error":"Invalid request"}`，5xx 回固定的 `{"error":"Internal server error"}`，不回 stack、錯誤訊息或路徑；5xx 另寫一筆擴充主機日誌，失效不沉默（ADR-0078）。回應已開始送出時交回 Express 預設處理（關閉連線並寫日誌）。沒有對應路由的 404 仍是 Express 的頁面，不含 stack，只回顯跳脫過的路徑。測試：`ToukaIDE/src/__tests__/mcpServerErrorResponse.test.ts` 起真的 `ToukaMcpServer`，400、413、415、驗完權杖後路由丟錯的 500 與 503 都是固定 JSON、不含 stack 與路徑，狀態碼讀取順序與 Express 相同，5xx 有寫日誌、4xx 沒有，格式正確但沒帶權杖的請求照舊回 401（修前紅、修後綠；突變檢查拿掉日誌或對調讀取順序都會失敗） |

### 終端指令升級日誌印出指令內容（2026-10-23）

| 弱點 | 修正與驗證 |
|------|------|
| 代理人的終端指令含 shell 串接字元而升級成 CONFIRM 時，`permission_service.classify_command` 的 info 日誌會印出指令前 60 個字；指令裡帶的金鑰（例如 `curl -H "Authorization: Bearer ..."`）就會進日誌（禁令 23 同類）。由 GitHub CodeQL 的 py/clear-text-logging-sensitive-data 在 dev → main 的 PR 抓到 | 日誌只記指令長度，不記內容。測試：`tests/unit/test_c4_c5_c6_c7_security.py::test_metachar_escalation_log_does_not_echo_the_command`（指令帶假金鑰，日誌不得含指令的任何 8 字片段，連截斷印出也擋；修前紅、修後綠）。這裡只管程式日誌；政策稽核帳本 `stats/decisions.csv` 記錄完整指令的問題，2026-10-25 改成只記程式名稱和長度（見上面「政策稽核帳本記下整條終端指令」，ADR-0283） |

### 刪除靈魂的家目錄殘留、首裝密碼檔與密碼重輸（2026-10-21）

| 弱點 | 修正與驗證 |
|------|------|
| 刪除靈魂不清隔離暫存區的家目錄：執行器 `touka-executor-state` 與 proxy `touka-sandbox-state` 的 `agents/<id>/{home,tmp}` 留著，同 ID 的新靈魂沿用舊靈魂留在 `~` 的檔案（例如工具權杖；ADR-0272 已知限制 26） | 刪除在記憶檢查後、刪任何東西前清兩處：proxy 那一層直接刪（連結不跟）；執行器那一層走既有 START（kind agents、固定 `/bin/sh` 清除指令、不帶 proxy 的環境），不改協定、不碰執行器 volume。預期是執行器卻不能用、清不乾淨或逾時就 503 `SOUL_SANDBOX_HOME_NOT_CLEARED`、什麼都不刪，不降級。測試：`tests/unit/test_soul_delete_sandbox_home_security.py`、`test_executor_runner_security.py`（+4）、`tests/integration/test_isolation_linux.py::test_soul_delete_wipe_empties_its_executor_home` |
| 首裝一次性密碼檔 `ToukaProxy/config/INITIAL_ADMIN_PASSWORD.txt` 沒被 `.gitignore` 排除，`git add .` 會把管理員初始密碼收進 commit；私人開發期間曾被提交過一次，那組密碼對應的帳號早已不存在，那段歷史也不在這個公開 repo 裡 | `.gitignore` 加入；`tests/lint/test_dockerfile_dispatch.py` 以 `git check-ignore` 核對 |
| 密碼重輸打錯回 401，前端續期後重送：同一次點擊驗兩次密碼，還多觸發一次 refresh 輪替 | 重置（含清除連備份）、還原、設定匯入、清除／匯出我的資料、改密碼改回 403 `AUTH_REAUTH_FAILED`（比照靈魂步升），登入照舊 401。測試：`tests/unit/test_password_reentry_status_security.py`（`AUTH_INVALID_CREDENTIALS` 只准登入用）與各端點既有測試 |

### 心跳、排程與 SNS 對話歸屬（2026-10-17）

| 弱點 | 修正與驗證 |
|------|------|
| 靈魂同名重建、建立競態及覆蓋式還原讓預佔 UI 對話成為新靈魂歷史；前綴 ID 誤降其他靈魂標記；重置漏清舊別名 | `create_soul`／`update_soul` 補建在寫 config 前後各降正式 ID／別名綁定或家引用列 marker，失敗回 `SESSION_SAVE_FAILED`，第二次失敗回滾。拒絕 ToukaSoul 前綴的新／轉換 ID（不分大小寫、`VALIDATION_ERROR`），失效與搜尋共用正式化；重置只按 agent_id 清正式 ID／別名。Proxy 還原先原子寫持久標記，搜尋 ui／all 讀列前拒絕；成功或失敗均降現存對話庫全部 marker，成功才刪標記，失敗回 `SYSTEM_BACKUP_FAILED`、不重啟。啟動在 migration 後、bots 前補降，失敗保留標記並記固定 `SESSION_RESTORE_RECOVERY_FAILED`，不阻擋啟動；缺表／欄視為無列可降。還原 UI 對話永久不可搜尋。`test_soul_session_reuse_security.py`（38）涵蓋真 ZIP 覆蓋後中斷與啟動補降、搜尋封鎖及解除、啟動失敗保留標記、寫標記失敗不啟動子程序、缺表／欄、部分失敗、競態、回滾、前綴與正向對照。工具補建限同一靈魂；只保護當次還原資料根，還原 `.env` 改根、直接 CLI 還原、實體世代與 best-effort 回滾限制見 ADR-0277。 |
| 心跳／排程／SNS 可跨靈魂讀寫並重綁對話，家定位未驗 agent_id，一般 UI save 可改家欄位 | ADR-0276：共用純 scope 規則與交易內儲存閘；嚴格家快照；每靈魂頻道及退休 ID 拒寫；SNS 限同一人類擁有者的靈魂；僅授權人類 UI 可換綁、非空換綁 marker 降為 0；家欄只經 set_home。安全測試：`tests/unit/test_session_scope_storage_security.py`（44）、`test_session_scope_provenance_security.py`（11）、`test_heartbeat_session_scope_security.py`（18）、`test_sns_session_scope_security.py`（9）、`test_session_scope_dispatch_security.py`（15），涵蓋 HTTP 403、競態與拒絕後不寫／不外送。舊資料不回填、不遷移；marker 與並發建家的限制見 ADR。 |

### MCP 隔離連線與手動啟動

| 弱點 | 修正與驗證 |
|------|------|
| 非人類只改 env 或匯入同名設定就可沿用第三方來源與人類資料夾授權 | 在遮罩回填後比對 env 名稱及值，變動就按自建重綁來源、清掉資料夾，先寫隔離紀錄再寫設定；省略 human 時預設非人類。`test_mcp_origin_sandbox_paths_security.py`、`test_mcp_isolation_store_security.py` 驗證存檔、匯入、刪除、遮罩與人類換 token。 |
| MCP 可展開路徑與隔離 cwd 不同而漏判來源 | command／argv／env 的 tilde、`$`、反引號、`%xx%`、`!VAR!`、萬用字元、大括號與單字內引號從嚴當自建；秘密或 URL 編碼值亦可能觸發。分類檢查 Proxy cwd、自建及第三方 state home，尚不存在的無分隔符檔名（帶副檔名）也算；profile 依實際 cwd 授權，不改寫 argv。合法 scaffold 的 APPDATA 資料哨兵仍套用 personal_drive 對映。`test_mcp_origin_classification_security.py`、`test_mcp_launch_isolation_security.py`、`test_mcp_profiles_security.py` 與 `test_creation_isolation_grant_security.py` 覆蓋。 |
| 程式載入根與 state home 相對引用可漏過部署凍結 | command、程式 env 或選項指到 managed 根或祖先時凍結全部技能，只排除普通 data 根資料參數；凍結與啟動共用 cwd／state home，設定讀不到仍拒絕。`test_mcp_origin_classification_security.py` 與 `test_evolution_deployed_freeze_security.py` 驗證全面凍結、相對引用寫入前拒絕及 Filesystem 例外。 |
| 程式資料夾、套件索引與路徑別名可逃過來源分類 | 通用規則檢查 command、所有參數與 path-like env，代理人可寫位置不再只認檔案或已知啟動器；程式參數中的現存資料夾從嚴判定。涵蓋 shell、npm exec、pipx、poetry、pypy3、ts-node 與未知包裝器；UNC／裝置名稱從嚴處理，macOS 比對忽略大小寫。解析不改寫 argv。`test_mcp_origin_classification_security.py`、`test_mcp_profiles_security.py`、`test_mcp_launch_isolation_security.py` 覆蓋。 |
| MCP 不讀 stdin 時阻斷 STOP／斷線處理，執行器留住程序 | 控制讀取與 pipe 寫入分離、有界輸入佇列滿即終止；Windows 可跑的背壓測試檢查殺群組與登記清空，Linux 另有真 relay 斷線案例。`test_executor_server.py`、`test_isolation_linux.py` 覆蓋。 |
| 舊重載或重試可取得新版 generation、覆蓋新連線；一次同意可啟動多次 | 重載在等待前更新版本，快照與重試綁原版本，清理序列化且過期工作退出；帶同意的握手不重試。`test_mcp_isolation_reconnect.py`、`test_mcp_manual_start_wiring.py` 驗證交錯與失敗。 |
| stderr 控制字元可偽造日誌呈現；創建 smoke 缺 context 時自行取得授權環境 | stderr 遮罩後跳脫 C0／C1（tab 除外）與方向控制字元；smoke 缺 context 直接回隔離不可用。`test_mcp_isolated_transport_security.py`、`test_creation_isolation_grant_security.py` 覆蓋。 |
| MCP 程式能直接讀取 Touka 檔案，或假裝第三方取得較寬權限 | `mcp_origin` 先核對引用再分類；隔離紀錄與程式身分綁定、匯入不採納來源、單向標為自建。`mcp_launch` 是啟動判定來源，自建／第三方／scaffold 各用對應 profile，未判定不得連線。`test_mcp_origin_classification_security.py`、`test_mcp_profiles_security.py`、`test_mcp_launch_isolation_security.py`、`test_mcp_origin_sandbox_paths_security.py` 覆蓋。直接啟動例外見已知限制。 |
| 條目 env 在限制套用前影響啟動器 | `exec_env` 經 spec fd 傳遞，限制套完才合併進目標環境；保留名稱拒收、loader 控制變數移除，不寫啟動器的 `os.environ`。`test_launcher_exec_env_security.py`、`test_mcp_exec_env_no_leak_security.py` 覆蓋邊界及診斷遮罩。 |
| 未隔離審批卡未顯示完整執行內容卻仍可同意 | 卡片與後端都檢查內容完整性；任一參數超過 65,536 字元或無法提供執行程式時拒絕，重新取得去處與 features 核對。同意只用一次。`test_unisolated_card_completeness_security.py` 覆蓋。 |
| 已部署的 MCP 可被演化覆寫，或輸出成功字串冒充驗證通過 | 四入口與 runner 取得前以 ASCII 白名單驗單層名稱，拒絕 Windows 保留名稱及非字串；凍結涵蓋父子路徑、大小寫、尾點／空白及實體別名。同技能互斥、拒絕撞名，只對 `server.py` 與 `requirements.txt` 各算原始位元組 SHA-256；沒有完整快照或核對失敗一律不部署、不寫隔離紀錄，完整目錄未綁定（見已知限制）。小於 1 的正配額夾到 1，避免移除 OS 上限。驗證改用 modern MCP 回應，錯誤與缺少啟動均不通過；`test_evolution_deployed_freeze_security.py`、`test_evolution_verify_protocol_security.py` 及 Linux 真隔離案例覆蓋。 |
| 隔離 MCP 的執行期錯誤、例外鏈與健康資訊可能回顯解析後的環境值 | 傳輸、manager 與資料 API 共用多行與 Python／JSON 跳脫值遮罩，在原文合併重疊區間，避免漏尾；公開工具網址與 metadata 鍵不遮罩，其餘值保留四字元門檻。保留實際啟動環境值供失聯與健康診斷使用，工具及資料 API 例外不串接原始錯誤，關閉錯誤只記型別。`test_mcp_exec_env_no_leak_security.py` 覆蓋 log、traceback 與 API 顯示欄位。 |
| 手動啟動同意可能比確認畫面弱，或在等待鎖期間失效 | 重啟 body 必帶並核對 features；鎖內重驗自建等待狀態、generation、bound、去處與 features。`test_mcp_manual_start_security.py`、`test_mcp_manual_start_wiring.py` 覆蓋同意不符與競態。 |
| principal-scoped stdio 可由 lazy 連線繞過啟動判定 | 在 owner 建立及重試前拒絕，MCP 頁以 `MCP_STDIO_PRINCIPAL_UNSUPPORTED` 顯示原因與改法；五條入口的判定失敗均不啟動。非遠端 `connect_server` 另要求 `McpLaunch` 或 `_judge` 的直接啟動標記，拒絕未判定與偽造標記。`test_mcp_isolation_reconnect.py` 覆蓋工具列舉、工具呼叫與零 transport 呼叫。 |
| 隔離握手的 JSON-RPC 錯誤可能把 exec_env 值帶入重試與 manager log | 先取根因、遮罩 launch 的實際環境值，再換成不串接原始例外的 `ConnectionError`；manager 只記遮罩後的訊息。`test_mcp_isolation_reconnect.py` 以假憑證驗證三次握手失敗無外洩。 |

### 依賴弱點修補（2026-08～12）

| 套件（範圍） | Advisory | 版本變更 | 備註 |
|------|------|------|------|
| compression（Chat，經 serve 14.2.6） | CVE-2026-87776／GHSA-vc2v-76pw-4v95 | 1.8.1 → 1.8.2 | serve 最新版仍精確依賴 1.8.1，以 `overrides.serve.compression` 指定；新增官方相依 destroy 1.2.0 |
| source-map-js（Chat／IDE） | CVE-2026-93749／GHSA-68fv-2mgg-jv7q | 1.2.1 → 1.2.2 | 依原 semver 定向更新 lock |
| proxy-addr（Chat／IDE） | CVE-2026-90711／GHSA-jqcg-44mw-7w3h | 2.0.7 → 2.0.8 | 依原 semver 定向更新 lock |
| MCP TypeScript SDK（Chat shadcn dev；IDE 測試 client） | GHSA-6qxp-vccf-f47h／CVE-2026-104850 | SDK 1.29.0 → 1.31.0；client 2.0.0 → 2.2.0 | 產品來源未使用 SDK OAuth client；日後若接實際 OAuth provider，仍須依官方要求設定 expectedIssuer 並遷移舊 issuerless credential |
| sharp（Chat runtime） | GHSA-wq5f-xc86-pv6w（librsvg CVE-2026-96889） | 0.35.4 → 0.35.5 | 官方 prebuilt 含 librsvg 2.63.2 |
| shell-quote（Chat dev） | GHSA-pqg4-j6r4-53mv／CVE-2026-102422（CRITICAL） | 1.9.0 → 1.11.0 | 官方修正版 |
| multidict | CVE-2026-104874／GHSA-54p9-h82j-f925 | 6.7.1 → 6.9.1 | 不升 major 7 |
| PyJWT（ToukaProxy） | 官方安全修正版 | 2.14.0 → 2.15.1 | `PyJWT~=2.15.1`；認證程式不變 |
| AnyIO | GHSA-82r6-8w77-94w6、GHSA-5p39-cfhj-2xmp、GHSA-3w57-8xmc-8v26 | 4.14.1 → 4.14.2 | 只升 patch |
| next、eslint-config-next（Chat；連同 `@next/*` 共 12 個套件） | GHSA-cjq9-62q9-8jv4（HIGH，Image Optimization SSRF）、GHSA-3w37-wq28-93x7、GHSA-4jqv-mc3x-m676、GHSA-f87g-xv8r-7p7x、GHSA-mcj8-r9mp-w47p（moderate）、GHSA-39w2-rjm5-chcv（low） | 16.3.6 → 16.3.8 | 精確釘版只換值；鎖檔以 `--before=2026-10-05` 重生，只變 12 個 Next 套件（皆 2026-09-30 上架）；`sharp` 上游範圍仍為 `^0.35.4`；Guard #23 轉綠（ADR-0243） |
| smol-toml（Chat knip dev／build graph） | GHSA-7w5x-hrqm-74c2（HIGH） | 1.6.1 → 1.7.1 | lock 只改該節點 |
| httpx2／httpcore2 | CVE-2026-84378／84379／84380／84382（httpx2）、CVE-2026-84381（httpcore2） | 2.5.0 → 2.12.0 | 配對升級 |
| js-yaml（Chat；openapi-core 為其相依 finding） | GHSA-2883-xcg3-v3hh／CVE-2026-84375 | 4.3.1 → 4.3.2 | 空 merge 來源 CPU 耗盡；OpenAPI 輸出不變 |
| aiohttp | PYSEC-2026-3545、3546、3547 | 3.14.1 → 3.14.3 | — |
| cryptography | PYSEC-2026-3552 | 49.0.0 → 50.0.0 | — |
| h2 | PYSEC-2026-3628 | 4.3.0 → 4.4.1 | — |
| setuptools | PYSEC-2026-3447 | 81.0.0 → 83.0.0 | Torch 同步 2.12.1+cpu → 2.13.0+cpu 以解除 `setuptools<82` 約束（仍為 CPU 版） |
| mkdocs-material／pip／pymdown-extensions（build/test 工具） | build-test scope 的 pip-audit findings | → 9.7.7／26.2／11.0.1 | 定向更新 |
| Chat／IDE Node lock（27 rows：Chat 18／IDE 9） | 當時 npm audit 的 HIGH findings | 定向更新 | 僅新增 `@humanfs/types` |
| fast-uri、nanoid、socket.io-parser（HIGH）；dompurify、mermaid（moderate） | 2026-08-09 npm audit | 相容範圍內 exact safe version | official tarball SHA-512；未用 `npm audit fix --force` |
| mcp、mcp-types（Proxy／Dispatch，Python） | CVE-2026-59951／GHSA-84m7-p3x7-pcfv | 2.0.0 → 2.2.0 | Touka 實際不受影響：唯一的 Python HTTP MCP 伺服器 ToukaDispatch 以 `stateless_http=True` 執行，創建引擎產物與生圖伺服器是 stdio，ToukaIDE 用 TypeScript SDK，Proxy 只當客戶端；仍升級當縱深防禦。2.2.0 起 SDK 不看 `follow_redirects`、會自己跟同源轉址，Proxy 改由 `build_mcp_http_client` 的 response hook 照樣擋下所有 3xx（禁令 22；ADR-0199 dep1 補記；`test_mcp_redirect_security.py`） |
| mcp（Proxy 客戶端） | GHSA-rwrf-2pqf-9j8j（無 CVE；moderate 6.5，無人值守 7.5） | 2.0.0 → 2.2.0（同上一列） | Proxy 實際受影響：2.0.0 的客戶端驗證工具結果時，會依伺服器的 outputSchema 同步、無逾時地抓 http／https／file 的外部 `$ref`（遠端伺服器能讓 Proxy 卡住、發出盲 GET 或開本機檔）。2.2.0 修好；另加呼叫當下的工具清單核對，被隔離、不在清單或同名多筆的工具一律不呼叫（ADR-0203 dep1 補記）。這筆公告不在 OSV／PyPI，弱點掃描（Guard #22）看不到，只靠回歸測試 `test_mcp_external_ref_security.py` 守 |
| aiohttp（經 discord.py 2.3.2）、yarl | GHSA-2g87-pp6c-29x5（high，無 CVE）、CVE-2026-111064／GHSA-5wr8-gcqf-gqf3（high）、CVE-2026-111063／GHSA-494j-54xm-rwp3（low） | aiohttp 3.14.3 → 3.14.5；yarl 1.24.2 → 1.25.1（aiohttp 新版所需） | Touka 實際不受影響：Touka 程式沒有直接使用 aiohttp，只有 Discord 機器人的 discord.py 當客戶端使用；兩個 high 都是 aiohttp 當伺服器時的資源耗盡與缺少請求逾時，Touka 不跑 aiohttp 伺服器。仍升級當縱深防禦，Guard #22 轉綠。兩版都已過 7 天冷卻期（3.14.5 於 2026-10-11 上架），只跑 `uv lock --upgrade-package aiohttp`，不開例外 |
| @modelcontextprotocol/sdk（Chat dev：只由 shadcn CLI 帶入） | CVE-2026-111767／GHSA-22jm-h49p-29qw（high）、CVE-2026-111768／GHSA-46jr-4wx8-v453（high）、CVE-2026-111769／GHSA-6prh-2h8m-c8cw、CVE-2026-111771／GHSA-rvq5-wwqv-78pq（moderate） | 1.31.0 → 1.32.1 | Touka 實際不受影響：SDK 只在 shadcn 元件產生器裡，產品不跑 SDK 的 HTTP 伺服器、tasks、bearer 驗證或 HTTP 客戶端。`overrides.shadcn` 精確釘版只換值，lock 只變這個節點；1.32.1 於 2026-10-05 上架，已滿 7 天 |
| @modelcontextprotocol/server（IDE runtime，打包進擴充套件） | CVE-2026-111770／GHSA-jm63-cq47-j5jp（high）、CVE-2026-111768／GHSA-46jr-4wx8-v453（high）、CVE-2026-111771／GHSA-rvq5-wwqv-78pq（moderate） | server 2.0.0 → 2.3.1；core 2.0.0 → 2.3.1（server 新版所需） | Touka 實際不受影響：IDE 以 `createMcpHandler()` 搭每次呼叫都新建 `McpServer` 的 factory，正是 jm63 公告列為不受影響的寫法；伺服器只綁 loopback，請求先過 Bearer 與 localhost Host／Origin 檢查才進 SDK，`express.json()` 用預設 100 KB 上限；不使用 SDK 的 `requireBearerAuth`／`verifyBearerToken`。46jr 新增的 `maxToolInputElements` 預設關閉，這次沒有開，升級不改行為。精確釘版只換值（契約測試同步換值）；`@modelcontextprotocol/node` 維持 2.0.0（peer `^2.0.0`）。2.3.1 於 2026-10-05 上架。IDE 測試用的 client 2.2.0 另有 moderate GHSA-6prh-2h8m-c8cw，不擋 Guard，本批未處理 |
| vite（Chat、IDE dev：vitest 與 `@vitejs/plugin-react` 帶入，內含 launch-editor） | CVE-2026-112942／GHSA-587h-7wmj-h5pm（high）、CVE-2026-112943／GHSA-698v-4r3x-3vcv、CVE-2026-112944／GHSA-r825-w8mm-5pxw（moderate） | Chat 8.0.16 → 8.1.6；IDE 8.2.0 → 8.2.4 | Touka 實際不受影響：三筆都在 vite dev server「在編輯器開啟檔案」功能（launch-editor，Windows），Touka 只用 vitest CLI 跑測試、Chat 開發走 Next.js，不啟動 vite dev server。各取該系列最小修正版（皆 2026-10-06 上架），lock 以 `npm install --package-lock-only --ignore-scripts --before=2026-10-14` 重生；用暫時 override 定版後移除，移除後重解 lock 不變，package.json 不新增 override。連帶的必要節點：Chat rolldown 1.0.3 → 1.1.5（含 15 個平台 binding）、`@oxc-project/types`、wasm binding 要求的 `@emnapi/*`、`@tybys/wasm-util` 與其內層 `@napi-rs/wasm-runtime`、vite 內的 picomatch；IDE rolldown 1.2.1 → 1.2.13（上游拿掉 wasm32 binding 及其 5 個相依、新增 android-arm-eabi binding）、postcss 8.5.25 → 8.5.30、`@oxc-project/types` |
| Node.js（proxy 與 chat 映像、CI、本機建置） | 2026-10-21 官方安全發布中影響 24.x 的 8 筆：CVE-2026-111497（high，Brotli 解壓縮越界寫入，可能遠端執行程式碼）、CVE-2026-105482（high，`dns.resolve` 截斷含 NUL 的名稱）、CVE-2026-105483、CVE-2026-106069（high，TLS 憑證主機名檢查可被繞過）、CVE-2026-105481、CVE-2026-106072、CVE-2026-106074（medium）、CVE-2026-106073（low） | 24.21.0 → 24.22.1 | proxy 映像裡的 MCP 伺服器與代理人指令都用這份 Node；用 Node 寫的 MCP 伺服器抓外部內容時，Brotli 那筆可能被利用（依公告推測，沒有實測）。chat 映像只用 `serve` 送靜態檔，影響較小；ToukaIDE 跑在 VS Code 自帶的 Node 上，不受這個版本影響。三個 Dockerfile 改釘官方 `node:24.22.1-trixie-slim` 的 index digest（和原本同為 trixie-slim），npm 維持 11.19.1（新版自帶的就是 11.19.1）。同時帶進 OpenSSL、undici、c-ares 與根憑證的更新。24.22.1 於 2026-10-21 上架，是官方簽章的正式版；修的是可能被遠端執行程式碼的漏洞，維護者同意不等 7 天 |
| dompurify（Chat runtime；mermaid 也用） | GHSA-p98j-92pf-mc4p、GHSA-6688-9rhm-gjv2、GHSA-cg2g-xh64-v4q7、GHSA-mrv2-3pqr-j5jr、GHSA-c6gr-qvv4-5v3f（npm audit 列為 critical） | 3.4.13 → 3.4.17 | Chat 自己的程式只在 `ArtifactView.tsx` 以 `sanitize(svg, { USE_PROFILES: { svg, svgFilters } })` 呼叫，沒有用到公告裡的 IN_PLACE、SAFE_FOR_TEMPLATES、hook 或 PARSER_MEDIA_TYPE；mermaid 內部怎麼用沒有逐一核對。精確釘版只換值；3.4.17 於 2026-10-12 上架，已滿 7 天，lock 以 `--package-lock-only --before=2026-10-16` 重生，只變這個節點。〔2026-12-04 補記：產品程式的呼叫點後來改成 `src/lib/artifacts/sanitizeMermaidSvg.ts`（專屬實例、三個 hook，ADR-0294），不再是 `ArtifactView.tsx`；流程圖沙箱框跑的是 `mermaid.min.js` 內嵌的一份，lock 裡經 mermaid 的那份只有 vitest 用到。升到 3.5.0 見下方依賴表。〕 |
| next、eslint-config-next（Chat；連同 `@next/*` 共 12 個套件，另帶 eslint-plugin-react-hooks 7.0.1 → 7.1.1） | GHSA-2464-fhr4-w9xw（critical，圖片最佳化 API 處理 SVG 時未認證遠端執行程式碼）、GHSA-673q-mjm6-r5xr（critical，`use cache` 函式回傳 typed array 時未認證遠端執行程式碼）、CVE-2026-94482／GHSA-p3m5-59mp-jv5r（high，App Router 的 Server Actions 阻斷服務） | 16.3.8 → 16.4.2 | Touka 實際不受影響：Chat 是靜態匯出（`output: "export"`、`images.unoptimized`），生產映像用 `serve` 送靜態檔，沒有 Next 伺服器、圖片最佳化、`use cache` 或 Server Actions 在跑；仍升級。官方修正版是 16.4.1，取同系列最新的 16.4.2（2026-10-15 上架，已滿 7 天）。精確釘版只換值，lock 以 `--package-lock-only --before=2026-10-16T05:00:00Z` 重生，只變這 13 個套件；Next 上游的 sharp 範圍變成 `^0.35.5`，鎖定的 sharp 本來就是 0.35.5，契約測試同步換值 |
| opentelemetry-api（Proxy runtime：Proxy 自己建 MCP 追蹤段落；ToukaDispatch 經 mcp SDK 使用） | CVE-2026-114603／GHSA-xcq7-p3pf-p88h（`TraceState.from_header` 解析 W3C `tracestate` 時沒有長度上限，約 100 KB 的空白就能讓 CPU 卡住 6～12 秒，阻斷服務） | 1.44.0 → 1.45.1 | Touka 實際影響低：Proxy 自己建追蹤段落時從空的 context 起算、不解析對方帶來的 tracestate（`protocols/mcp/telemetry.py`），當 MCP 客戶端時 SDK 只寫入、不解析。會解析的是以 mcp SDK 當 HTTP 伺服器的 ToukaDispatch：SDK 內建的 OpenTelemetry middleware 在最外層，先解析每個請求 `_meta` 裡的 tracestate，才輪到 Dispatch 驗權杖（權杖是工具參數，不是 HTTP Bearer），所以不帶權杖也能觸發。Dispatch 程式預設只聽 127.0.0.1；docker compose 在容器內聽 0.0.0.0、主機只發布在 127.0.0.1，所以只有本機的程式、同一 Docker 網路的容器與 proxy 容器內的程式連得到；卡住的是獨立的 Dispatch 程序，Proxy 本身不受影響。仍升級，並在 `test_p11_python_dependency_security.py` 加版本下限防退版。1.45.1 於 2026-10-06 上架，已滿 7 天；`ToukaProxy/pyproject.toml` 改成 `~=1.45.1`，`uv lock --upgrade-package opentelemetry-api` 只變這一個套件 |
| zod（IDE runtime：MCP TypeScript SDK 用；Chat dev：knip、MCP SDK、eslint-plugin-react-hooks 與元件產生器 shadcn 帶入）、shadcn | CVE-2023-54404／GHSA-mrhx-c7xc-m3w5（high，驗證超大的有限制集合時耗盡記憶體） | IDE zod 4.2.0 → 4.6.7（精確釘版只換值，THIRD_PARTY_NOTICES 跟著換版本，授權文字相同）；Chat zod 4.3.6 → 4.6.7；shadcn 3.8.5 → 4.22.0（它自己帶的 zod 3.25.76 隨之移除） | IDE 的 MCP 伺服器經 SDK 用 zod 驗證工具參數，伺服器只綁 loopback、先驗 Bearer 才進 SDK，影響低。Chat 的程式沒有用 zod，這些都是開發工具；但 shadcn 的 `tailwind.css` 經 `globals.css` 編進產品樣式，4.22.0 只多了 Chat 沒用到的 scroll-fade、shimmer 定義（新舊兩版的編譯結果已比對，既有規則不變）。zod 3 沒有修正版，shadcn 3 又要求 zod 3，所以把 shadcn 升到改用 zod 4 的 4.22.0（2026-10-16 上架，已滿 7 天；4.22.1 要到台北時間 10/26 02:12 才滿 7 天）。lock 以 `npm install --package-lock-only --before=2026-10-17T02:00:00Z` 重生：shadcn 4 拿掉了 msw、graphql 等 40 多個它自己的相依，新增 `@shadcn/registry`（含它底下的 `tsconfig-paths`）、`cn`、`socks`、`smart-buffer`（都是 MIT、來自 registry.npmjs.org），並把只有它在用的 open、wsl-utils（0.3.1 → 1.0.1）、powershell-utils、default-browser、bundle-name 升到它要求的版本；Chat 的程式與測試都沒有直接用到被拿掉的套件。新多一則 moderate：socks 經既有 `overrides` 的 ip-address 10.3.1。既有的 `overrides.shadcn` 的 MCP SDK 釘版照舊適用；`overrides` 釘的 browserslist 4.28.7 與 postcss-selector-parser 7.1.3 低於 shadcn 4 要求的範圍（npm 視為 overridden，只影響很少用的 shadcn CLI），留到下一批升級（postcss-selector-parser 7.1.6 另修 moderate 的 GHSA-rj75-hqrm-r3gf）。`test_p11_node_dependency_security.py` 在 Chat 與 IDE 都加 zod 4.6.6 下限防退版 |
| undici（Chat dev 經 `overrides` 釘版；IDE dev） | GHSA-xjj6-f33q-929c（high，惡意伺服器回傳超過 5 層 content-encoding 又提早斷線時，內部串流的錯誤沒人接，讓 Node 程序結束）、GHSA-4qv8-2p9j-2685（medium，EventSource 解析記憶體無上限）、GHSA-f72v-6w45-q472（medium，子資源完整性檢查可被大寫演算法名稱繞過） | Chat 7.29.1 → 7.30.1；IDE 7.30.0 → 7.30.1 | Touka 實際不受影響：兩邊都只在開發工具裡。7.30.1 於 2026-10-15 上架，已滿 7 天；Chat 改 `overrides.undici`，IDE 只更新 lock 這一個節點；契約測試與版本下限同步換值 |
| markdown-it（IDE dev：只由 `@vscode/vsce` 打包工具帶入） | CVE-2026-111758／GHSA-gfr2-rv44-r23c（high）、CVE-2026-111759／GHSA-r7fv-28h4-cvq7（high） | 14.3.0 → 14.3.3 | Touka 實際不受影響：markdown-it 只在打包擴充套件時處理我們自己的 README，兩筆都是特製 Markdown 造成的 CPU 耗盡。唯一修正版 14.3.3 於 2026-10-16 上架，等到 2026-10-23 09:47（台北）滿 7 天才更新；lock 以 `npm update markdown-it --package-lock-only --before=2026-10-16T05:00:00Z` 重生，只變這一個節點，Guard #23 的 IDE full scope 轉綠 |
| browserslist 與它的資料套件（caniuse-lite、node-releases、electron-to-chromium、baseline-browser-mapping，Chat 與 IDE 都經 `overrides` 釘版）、postcss-selector-parser（Chat dev） | CVE-2026-45819／GHSA-w5vr-8v7q-w6rv（medium，baseline-browser-mapping 收到無效輸入時讓程序結束）、CVE-2026-104844／GHSA-rj75-hqrm-r3gf（medium，postcss-selector-parser 解析扁平選擇器時 CPU 耗盡） | browserslist 4.28.7 → 4.29.3、caniuse-lite 1.0.30001806 → 1.0.30001816、node-releases 2.0.51 → 2.0.59、electron-to-chromium 1.5.393 → 1.5.458、baseline-browser-mapping 2.10.44 → 2.11.29，跟著 browserslist 的範圍 update-browserslist-db 1.2.3 → 1.3.4；Chat 的 postcss-selector-parser 7.1.3 → 7.1.6 | Touka 實際影響低：這些都是建置與開發工具查瀏覽器支援資料用的。Chat 的 lock 把 baseline-browser-mapping、caniuse-lite 列在正式相依（經 next），生產映像的 `npm ci --omit=dev` 會把它們裝進去，但 Chat 是靜態匯出，映像只用 `serve` 送靜態檔，不執行它們；新舊 lock 各建置一次，CSS 逐位元組相同。主要原因是 shadcn 4.22.0 要求 browserslist `^4.29.3`、postcss-selector-parser `^7.1.6`，原本的釘版低於範圍；browserslist 4.29.3 又要求較新的四個資料套件，IDE 的同一組釘版一起升。都選 2026-10-17 前上架、已滿 7 天的版本（browserslist 4.29.4、postcss-selector-parser 7.1.7 還沒滿 7 天）；lock 以 `npm install --package-lock-only --ignore-scripts --before=2026-10-17T02:00:00Z` 重生，只變這幾個節點，授權不變。`test_p11_node_dependency_security.py` 把 postcss-selector-parser 下限提到 7.1.6，並在 Chat 與 IDE 加 baseline-browser-mapping 2.11.0 下限 |
| hono（Chat dev；IDE 經 `@modelcontextprotocol/node` 2.1 起是一般相依，打包時沒有進 `dist/extension.js`）、ip-address（Chat dev）、vitest 與 @vitest/*（Chat 與 IDE dev）、smol-toml（Chat dev，經 knip）、@modelcontextprotocol/client（IDE 測試用 dev） | hono：GHSA-5r4p-p66f-jhc7、GHSA-crvj-82cr-hjcx、GHSA-g6gw-c38x-mqfc、GHSA-gqvv-2mrq-wpjv、GHSA-hxh3-vqpv-xpqv；ip-address：GHSA-2vr4-cq9g-pvrc、GHSA-h3mg-xc3c-68pw、GHSA-j6r3-76f7-8jcv、GHSA-rpw4-54j3-4h4q、GHSA-rxp7-6hxx-x8q5；vitest：GHSA-82fw-gwwq-j7x9、GHSA-qxg6-89mg-rqv8；smol-toml：GHSA-r4xh-jqrq-34v2；MCP client：GHSA-6prh-2h8m-c8cw（都是 medium） | hono 4.12.34 → 4.13.13（Chat 與 IDE 的 `overrides`）；ip-address 10.3.1 → 10.7.4（Chat `overrides`）；vitest 與 @vitest/* 4.1.1（Chat）／4.1.6（IDE）→ 4.1.12，範圍改成 `^4.1.12`；smol-toml 1.7.1 → 1.9.1；IDE 的 @modelcontextprotocol/client 2.2.0 → 2.3.1（精確釘版） | Touka 實際影響低：除了 IDE 的 hono，全部只在開發或測試工具裡；IDE 的 hono 當時是 MCP SDK 的 peer 相依；MCP node 2.1 起是一般相依，所以 THIRD_PARTY_NOTICES 會列它（`tests/lint/test_release_licensing.py`），但實際沒有打包進擴充套件，也不隨擴充套件執行。都選 2026-10-18 前上架、已滿 7 天的版本；lock 以 `npm install --package-lock-only --ignore-scripts --before=2026-10-18T00:00:00Z` 重生，smol-toml 另以 `npm update smol-toml` 在 knip 的範圍內更新。跟著升的開發套件：兩邊的 chai 6.3.0、tinyrainbow 3.2.0；IDE 另有 vite 8.3.4、rolldown 1.2.14（含各平台 binding）、@oxc-project/types、picomatch 4.0.7、eventsource-parser 3.1.1，並移除 MCP client 原本巢狀的 core 2.2.0。其中只有 eventsource-parser 是版本範圍要求的（client 2.3.1 要 `^3.0.8`），其餘是 npm 換掉 vitest 時重新解析的結果。MCP client 的授權由 MIT 改為 Apache-2.0，與已打包的 server／core 相同；它是測試用開發套件，不散布。`test_p11_node_dependency_security.py` 調高 hono、ip-address、smol-toml 下限，新增 vitest、@vitest/mocker 與 IDE 專用的 MCP client 下限 |
| certifi（Python runtime：httpx、requests 等用的 CA 憑證包） | GHSA-6q48-6c7w-9gw2／PYSEC-2026-4320（critical：內附的 emSign 根憑證底下 8 張中繼憑證的私鑰外洩） | 2026.6.17 → 2026.10.19 | 維護者 10/21 決定等滿 7 天冷卻期、不開 `exclude-newer-package` 例外；攻擊要同時拿到外洩私鑰並在網路路徑上，可能性很低；`test_p11_python_dependency_security.py` 加下限 2026.10.19 |
| filelock（Proxy／Memory／Dispatch 直接相依；cachecontrol、huggingface-hub、torch 帶入） | GHSA-v4x8-3wr5-3wq8／CVE-2026-112940（high：ReadWriteLock 用名稱重開 SQLite 鎖資料庫，POSIX：Linux、macOS 等，Docker 部署屬此類）、GHSA-9vhv-jxww-xfm5／CVE-2026-112913（low：Windows 上 ReadWriteLock 動到別人的 SQLite 附屬檔）、GHSA-567q-5qvw-pf92／CVE-2026-112907（low：Windows 上 oplock 卡住 SoftFileLock） | 3.29.4 → 4.2.4（三個 pyproject 改成 `~=4.2.4`） | Touka 不用 ReadWriteLock 與 SoftFileLock，實際不受影響。跨大版本：4.0.0 的不相容只在 `SoftReadWriteLock`；Touka 只用 `AsyncFileLock(path, timeout=...)`，`thread_local=False` 預設不變（禁令 37），程式不用改；4.2.1 另修 AsyncFileLock 釋放時卡住。`test_p11_python_dependency_security.py` 加下限 4.2.1 |
| setuptools（Python runtime：torch 執行期宣告 `setuptools>=77.0.3`，會裝進正式映像；Touka 自己的程式不用） | GHSA-xmj3-9gf7-h52w（low：Windows 安裝舊格式套件時 `namespace_packages.txt` 的路徑跳脫） | 83.0.0 → 84.2.0 | 冷卻期內最新版；測試下限改成修正版 84.1.0 |
| fast-uri（Chat 經 serve → ajv，正式相依；IDE 經 webpack、secretlint 等帶入的 ajv，開發用） | GHSA-hrr3-gc8f-f4qj、GHSA-w74x-v6f9-j3xg、GHSA-wjr9-j795-jxcr（moderate）、GHSA-333x-w4r6-6crp、GHSA-xhq7-xmqj-769h（low） | 3.1.7 → 3.1.9（Chat、IDE 的 `overrides` 一起改） | lock 只改這個節點；integrity 和 npm 官方 tarball 一致；`test_p11_node_dependency_security.py` 下限與 `test_p8b_supply_chain_gate.py` 的精確版本改成 3.1.9 |
| body-parser（IDE runtime：本機 MCP 伺服器，經 express 帶入；Chat dev）、qs（連帶） | GHSA-27r3-jxmh-p828（high：壓縮過的請求內容後面多帶位元組時，解壓縮串流丟出沒人接的例外，使整個程序結束） | body-parser 2.3.0 → 2.4.0；qs 6.16.0 → 6.16.2（Chat、IDE 的 `overrides`；2.4.0 要求 `^6.16.1`） | IDE 的 JSON 解析排在 Bearer 驗證與 Host／Origin 檢查之前，升級前就改成 `express.json({ inflate: false })`：帶 `Content-Encoding`（`identity` 或空值除外）的 JSON 請求在建立解壓縮串流之前回 415。升完保留，2.4.0 新增的 zstd 解壓也一併擋掉。`mcpServerBodyParsing.test.ts` 釘住 gzip、deflate、br、zstd 都回 415、碰不到路由、沒有呼叫解壓函式（拿掉這個設定會紅）；`test_p11_node_dependency_security.py` 加下限 |
| @modelcontextprotocol/node（IDE runtime：本機 MCP 伺服器） | GHSA-f897-62hf-6gxq（high：請求大小與批次長度沒有上限） | 2.0.0 → 2.1.1（2.1.2 要求 server 2.4，這批不升） | 影響低：請求要先過權杖與本機來源檢查才到得了這個套件。JSON 解析的預設大小上限只管 `application/json` 的位元組數，不限批次長度，不算防線。授權欄位改成 Apache-2.0，hono 從 peer 變一般相依，第三方聲明一起更新；`test_p11_node_dependency_security.py` 加下限 2.1.0 |
| dnspython（Python runtime：只經 email-validator） | CVE-2026-114605／GHSA-45c3-73f7-pv4m（high：解析特製的 DNS 名稱時吃滿 CPU） | 2.8.0 → 2.9.0 | Touka 不受影響：email 欄位用 pydantic 的 `EmailStr`，它關掉 DNS 查詢，Touka 程式也沒有直接用 dnspython；`test_p11_python_dependency_security.py` 加下限 2.9.0 |
| msgpack（只有開發工具：pip-audit 經 cachecontrol） | CVE-2026-114613／GHSA-j586-36cw-2gc2（high：特定驗證失敗時記憶體一直漲） | 1.2.1 → 1.2.4 | 不進產品映像；`test_p11_python_dependency_security.py` 加下限 1.2.3 |
| @azure/msal-node（IDE dev：只由打包工具 `@vscode/vsce` 經 `@azure/identity` 帶入） | GHSA-xcx6-jx8p-x3h5（high：授權碼流程可能把參數洩漏給攻擊者） | msal-node 5.6.0 → 7.1.2；`@azure/identity` 4.13.2 → 4.14.1（第一個接受 msal-node 7.1 的正式版，連帶 open 10.2.0 → 11.0.4 等開發工具） | Touka 不受影響：不用 vsce 的 Azure 登入，也不從這裡發布到 Marketplace；只是打包工具，不進 `dist/extension.js`；`test_p11_node_dependency_security.py` 加下限 7.1.0 |
| @hono/node-server（Chat dev：shadcn 經 MCP SDK 帶入；IDE runtime 依賴：經 `@modelcontextprotocol/node`，列在打包授權清單，但 IDE 用到的程式路徑不經過它，見右欄） | GHSA-rmxm-3fg6-px4f（medium：`serveStatic` 把路徑再解碼一次，繞過掛在靜態路徑上的 middleware）；官方 2026-11-02 公告、GitHub 全域資料庫當時還沒收錄的 GHSA-jpvv-r467-5p4w（medium：路徑裡的反斜線被當成斜線）、GHSA-7v5p-43qr-wch5 與 GHSA-qv5m-9pm6-hqp3（medium：WebSocket，只影響 2.x） | Chat 2.0.11 → 2.1.6；IDE 1.19.17 → 1.19.18 | Touka 實際不受影響：Chat 這份只在 shadcn 開發工具裡，`Dockerfile.prod` 的建置階段會裝，最終映像（runner 階段 `npm ci --omit=dev`）不含。IDE 用的 `toNodeHandler` 不呼叫這個套件：依上游 `@modelcontextprotocol/node` 2.1.1 的原始碼，`toNodeHandler` 只從 `@modelcontextprotocol/server` 引用，`getRequestListener` 只在 IDE 沒用的 `NodeStreamableHTTPServerTransport`；IDE 也沒有 `serveStatic`。升級前後 `npm run package` 的 `dist/extension.js` 逐位元組相同，1.19.18 新加的檢查沒有進到擴充套件。1.19.18 修反斜線那則（路徑有反斜線直接回 400），這次對 IDE 只是預防；GHSA-rmxm 在 1.x 沒有修正版，見上方 moderate 清單。兩版都在 2026-11-02 上架、已滿 3 天；兩份 lock 各以 `npm update @hono/node-server --package-lock-only --ignore-scripts` 只變這個節點，integrity 和 npm 官方一致；IDE 的 THIRD_PARTY_NOTICES 換版本，授權文字相同。`test_p11_node_dependency_security.py` 加分專案的下限（Chat 2.1.6、IDE 1.19.18） |
| dnspython（Python runtime：只經 email-validator） | CVE-2026-128089／GHSA-vvf4-9x63-8xvv（high：`dns.rdata.from_text()` 讀 zone 檔格式時沒檢查 WKS 紀錄的服務編號，特製內容能吃光記憶體和 CPU） | 2.9.0 → 2.9.2 | Touka 不受影響：Touka 不讀 zone 檔，程式也沒有直接用 dnspython；email 欄位用 pydantic 的 `EmailStr`，不做 DNS 查詢。`test_p11_python_dependency_security.py` 的下限改成 2.9.2。修補版 2026-11-03（UTC）上架，`uv lock --upgrade-package` 只變這個套件 |
| opentelemetry-api（Proxy runtime；ToukaDispatch 經 mcp SDK 使用） | CVE-2026-126360／GHSA-mf5v-w3w3-f6cg（moderate：`TraceContextTextMapPropagator.extract()` 解析特製的 `traceparent` 時正規式回溯，CPU 時間隨長度平方成長；HTTP 標頭不能帶換行，但 MCP 請求 `_meta` 這類 JSON 字串可以） | 1.45.1 → 1.45.2 | Touka 實際影響低，和上面 CVE-2026-114603 同一條路：Proxy 自己建追蹤段落時不解析對方帶來的 trace context，當 MCP 客戶端時 SDK 只寫入不解析；會解析外部送來內容的是以 mcp SDK 當 HTTP 伺服器的 ToukaDispatch（Proxy 以 stdio 啟動的 Python MCP 伺服器也會解析，但唯一的連線對象是 Proxy，Proxy 不轉送不可信的 `_meta`），在驗權杖之前就解析每個請求的 `_meta`，能卡住它的事件迴圈一段時間。Dispatch 只聽本機或 compose 內部網路、主機只發布在 loopback。`ToukaProxy/pyproject.toml` 改成 `~=1.45.2`，上述測試的下限同步。修補版 2026-10-29（UTC）上架，只變這個套件 |
| Node.js（proxy 與 chat 映像、CI、本機建置） | 2026-11-11 官方安全發布（24.22.3）：high 7 筆：CVE-2026-123863、CVE-2026-123864、CVE-2026-123865、CVE-2026-123866、CVE-2026-123872、CVE-2026-123874、CVE-2026-126051（HTTP/2 串流與緩衝、TLS 重新協商與 session 續用改變 SNI、遠端可觸發的 TLS 伺服器當機、空寫入造成 HTTP 解析器重入）；medium 6 筆、low 3 筆 | 24.22.1 → 24.22.3 | high 都是 HTTP/2、HTTPS 與 TLS 伺服器端的問題。Touka 的 Node 主要跑 proxy 映像裡的 MCP 伺服器與代理人指令，多半是對外連線的一方；chat 正式映像只用 `serve` 送靜態檔、開發映像跑 `next dev`，都是純 HTTP（官方說 CVE-2026-123864 只影響 HTTPS）。和對外連線比較有關的是兩筆 medium：CVE-2026-123871（代理伺服器帳密會出現在錯誤訊息）、CVE-2026-123877（`https.Agent` 的 TLS 設定互相沿用）。依公告推測影響有限，沒有實測；ToukaIDE 跑在 VS Code 自帶的 Node 上，不受這個版本影響。三個 Dockerfile 改釘官方 `node:24.22.3-trixie-slim` 的 index digest（和原本同為 trixie-slim），npm 維持 11.19.1（新版自帶的就是 11.19.1）。同時帶進 brotli 1.2.1、llhttp 9.4.4、sqlite 3.54.1、undici 7.30.2。Node 2026-11-11 發布、映像 2026-11-12 上架，合併時都已滿 3 天冷卻期，不需要例外 |
| cross-spawn（Chat：正式相依 serve 經 clipboardy → execa 帶入，會裝進正式映像；Chat 與 IDE 另由 ESLint、MCP SDK、webpack-cli 等開發工具帶入）、engine.io 與 ws（Chat：只經 `socket.io`、`socket.io-client`，是 ADR-0294 拿掉的開發終端伺服器留下的套件，沒有程式載入） | GHSA-ghv9-86vm-4v8m（critical：Windows 上叫批次檔時參數沒跳脫乾淨，可以注入指令）、GHSA-m6qr-m48x-3xhh（medium：Windows 上雙引號前的反斜線可以注入參數）、GHSA-w3gc-668g-rf8f（high：Windows 上命令不是單純的程式名稱或路徑時，可能沒認出 `cmd.exe` 會跑批次檔，可以注入指令）、GHSA-v775-f652-7rv6（high：連線升級出錯沒人接，程序結束）、GHSA-37g9-w4hg-h9qr（high：自動回 pong 沒有上限，記憶體耗盡） | cross-spawn 7.0.6 → 7.1.0 → 7.1.2（Chat、IDE）；engine.io 6.6.11 → 6.6.13；ws 8.21.0 → 8.23.1（Chat 的 `overrides.ws` 改成 `^8.23.0`） | Touka 實際影響低：cross-spawn 的問題只在 Windows 叫 `.bat`／`.cmd` 時出現，正式映像是 Linux，Windows 上只有開發工具用到；engine.io 與 ws 沒有程式載入。兩則公告台北 2026-12-01 上午出來時 cross-spawn 7.1.0 還不滿 3 天，維護者決定等滿冷卻期、不開例外（台北 2026-12-02 02:48 滿），期間 Guard #23 是紅的；ws 的公告台北 2026-12-02 凌晨才出，修正版 8.23.0 早已上架。engine.io 6.6.13 把 ws 要求改成 `^8.23.0`，Chat 原本用 `overrides` 把 ws 釘在 `^8.21.0`，所以一起調高。lock 以 `npm update <套件> --package-lock-only` 重生（`.npmrc` 的 `min-release-age=3` 擋掉未滿 3 天的版本，選到的都已滿 3 天），只變這幾個節點；`test_p11_node_dependency_security.py` 調高 engine.io 下限，新增 cross-spawn（Chat、IDE）與 ws 下限。socket.io 這組套件照 ADR-0294 要整組刪掉，留給之後的依賴批。第二步（台北 2026-12-02 中午）：GHSA-w3gc-668g-rf8f 影響 7.1.1 以前，7.1.0 也在內；公告 2026-11-29 先發在 cross-spawn 自己的 repo，12/02 中午還沒進 GitHub 全域資料庫，`npm audit` 不報。修正版 7.1.2（另外修好 7.1.0 帶進來的回歸：Windows 上用名字叫 PATH 裡的批次檔時 `%~dp0` 變成目前資料夾）台北 12/02 11:57 滿 3 天後，兩份 lock 以 `npm update cross-spawn --package-lock-only --ignore-scripts` 升到 7.1.2，只變這個節點，integrity 和 npm 官方一致；測試的 cross-spawn 下限改成 7.1.1。先升 7.1.0 是因為它比 7.0.6 少一則 critical 與一則 medium，不必等 7.1.2 |
| dompurify（Chat runtime：產品程式只有 `src/lib/artifacts/sanitizeMermaidSvg.ts` 載入；lock 裡經 mermaid 的那份只有 vitest 用到） | GHSA-hrxw-jjj6-2g2j／CVE-2026-144292（GitHub 標 high，DOMPurify 自己標 low：`SAFE_FOR_TEMPLATES` 下巢狀 `<form>` 讓模板運算式在重新解析時組回來，影響 3.5.0 以前）、GHSA-qm7q-q8h9-jg8q／CVE-2026-140391（moderate，影響 3.4.18 以前） | 3.4.17 → 3.5.0 | Touka 實際影響低：`sanitizeMermaidSvg` 用專屬實例、字串輸入，設定是 `USE_PROFILES`（svg、svgFilters、html）加 `ADD_TAGS: ["foreignObject"]` 與自訂的 `HTML_INTEGRATION_POINTS`，三個 hook 都不再呼叫 `sanitize()`；沒用 `SAFE_FOR_TEMPLATES`、`IN_PLACE`、`CUSTOM_ELEMENT_HANDLING`。3.5.0 的行為變更（`SAFE_FOR_TEMPLATES` 只保證字串輸入、SVG 與 MathML 裡不留自訂元素、DOM 輸入時移除不合法的巢狀、hook 裡呼叫 `sanitize()` 不再改到外層、`IN_PLACE` 改成拋錯）都碰不到；hook 的欄位與順序沒變；3.4.18 起 `USE_PROFILES` 配 `ALLOWED_TAGS`／`ALLOWED_ATTR` 會印警告，這裡用的是 `ADD_TAGS`；3.4.18 從 SVG 允許清單拿掉的 `enterkeyhint`、`exportparts`、`inputmode`、`part` 本來就是屬性名稱，不是 mermaid 輸出的元素。把關的是 `sanitizeMermaidSvg.security.test.ts`（七種圖的真實 mermaid 輸出）。公告台北 2026-12-04 07:56 進 GitHub 全域資料庫，Guard #23 變紅；3.5.0 台北 2026-11-22 22:32 上架，早已滿 3 天，維護者決定先插隊修，不用緊急例外。lock 以 `npm install --package-lock-only --ignore-scripts` 重生，只變這個節點與根節點的版本，integrity 和 npm 官方一致；`test_p11_node_dependency_security.py` 新增 dompurify 下限 3.5.0，`test_p8b_supply_chain_gate.py` 的精確版本改成 3.5.0。`mermaid.min.js` 內嵌的 3.4.0 不在 lock，見上方「Node 依賴的 moderate advisory」 |
| filelock（Proxy／Memory／Dispatch 直接相依；cachecontrol、huggingface-hub、torch 帶入） | 2026-12-04 GitHub 公告 30 筆：moderate 5 筆（GHSA-22wc-j8c9-7gxg／CVE-2026-144395、GHSA-jcf5-mpj4-xfg8／CVE-2026-144349：ReadWriteLock；GHSA-c7vg-7rqj-fjhq／CVE-2026-144340：AsyncSoftReadWriteLock；GHSA-cx2x-xp53-fq3w／CVE-2026-144335：AsyncReadWriteLock；GHSA-fmp2-7mgr-gp5h／CVE-2026-144334：Windows 上的軟鎖），其餘 25 筆 low；29 筆在 4.3.0 修好，GHSA-386w-3w6q-9c53 在 4.2.12 修好 | 4.2.4 → 4.3.2（三個 pyproject 改成 `~=4.3.2`；4.3.3 還在冷卻期內） | Touka 實際影響低：只用 `AsyncFileLock` 與 `Timeout`，5 筆 moderate 都是沒用到的鎖。`AsyncFileLock` 在 Unix 上用原生 flock，檔案系統不支援 flock 時會自己退回 SoftFileLock（兩版預設都會），那時軟鎖的那幾筆才適用（Docker 掛進去的 `data/` 支不支援 flock，未查證）。GHSA-386w 要有黏滯位資料夾、而且別的帳號先建好鎖檔：Touka 的鎖在 `data/`、`config/` 底下，`touka-init` 把它們設成擁有者 1001、權限 775，沒有黏滯位。GHSA-8gxc（low）會影響 Touka 用的 `AsyncFileLock`：同一個鎖物件重複使用時，如果釋放那一步交給執行緒池失敗，排隊中的釋放可能在同一個鎖物件下一次被持有時才執行，讓別的程序進來；要讓 proxy 的執行緒池送不出工作，例如和它共用程序配額的同一個 uid 把配額用完。跑代理人程式的 `touka-executor` 也是 uid 1001，但 compose 用 `pids_limit` 把它限制在 512 個程序或執行緒（`TOUKA_EXECUTOR_PIDS_LIMIT` 可改），沒有另設 nproc 上限（Docker 的預設值未查證），實際很難觸發，4.3.0 已修。GHSA-57mc 只影響直接在 Windows 跑。間接用到 filelock 的 huggingface-hub 用 `FileLock` 鎖 HF 快取（`/app/hf_cache`，`touka-init` 同樣設成 1001、775），flock 不能用時也會退回 SoftFileLock，和上面屬於同一類，結論不變。4.3.0 起第一次建鎖檔前會在鎖所在的資料夾探測 flock；Windows 上待處理的 oplock break 算有人在用（`topology.py` 用 `timeout=0`，直接在 Windows 跑時可能回忙碌）。維護者 12/06 核准（第 174 項）。`test_p11_python_dependency_security.py` 下限改成 4.3.0 |
| vite 與 rolldown（Chat、IDE dev：vitest 帶入，Chat 另經 `@vitejs/plugin-react`） | CVE-2026-140097／GHSA-p4f5-76q4-ffq7（critical：vite dev server 對網路開放時，特製的網址能讓它執行任意程式；美國 CISA 2026-12-11 列為已有人攻擊） | vite：Chat 8.1.6 → 8.1.7、IDE 8.3.4 → 8.3.8；rolldown：Chat 1.1.5 → 1.1.8、IDE 1.2.14 → 1.2.19 | Touka 實際不受影響：公告的條件是用 `--host` 或 `server.host` 把 vite dev server 開到網路上，Touka 只用 vitest CLI 跑測試、Chat 開發走 Next.js，不啟動 vite dev server，兩個套件也不進正式映像。vite 8 這邊的修正在 rolldown 的執行檔裡（1.1.7、1.2.17 起；1.2.17 沒有上 npm，npm 上從 1.2.18 起），所以兩個都設下限。公告台北 2026-12-17 01:26 進 GitHub 全域資料庫，Guard #23 變紅；修補版 2026-11-09～11 上架，早已滿 3 天，維護者決定先修，不用緊急例外。lock 以 `npm install --save-dev vite@<版本> --package-lock-only --ignore-scripts` 選定版本，還原 package.json 後重解不變，package.json 沒有變動。變動的節點都和 npm 官方的 integrity 一致、滿 3 天、沒有安裝腳本。連帶變動的節點（除了 `@rolldown/pluginutils` 是 npm 重解時順帶選到新版，其他都是上游要求的）：Chat 是 rolldown 的 15 個平台 binding、它內層的 `@rolldown/pluginutils` 與 wasm binding 內層的 `@napi-rs/wasm-runtime`；IDE 是 rolldown 的平台 binding（上游又把 wasm32 binding 加回來，帶入 5 個只在 wasm 平台才裝的相依）、`@oxc-project/types`、`@rolldown/pluginutils`、postcss 8.5.30 → 8.5.35、source-map-js 1.2.2 → 1.3.0。`test_p11_node_dependency_security.py` 分專案新增 vite 與 rolldown 下限 |
| next 與 eslint-config-next（Chat）、i18next（Chat runtime） | next 7 筆都是 moderate，影響 16.4.5 以前：GHSA-mfr8-8qww-v76h／CVE-2026-119790、GHSA-vc7v-qv4w-wrv8／CVE-2026-119351、GHSA-vvgp-ww4w-46vf／CVE-2026-119350、GHSA-f3mh-rxg3-f5g2／CVE-2026-119346、GHSA-7qx7-33qx-rqx2／CVE-2026-119347、GHSA-pc58-hwjq-p385／CVE-2026-119348、GHSA-rhh4-g77r-r9qj／CVE-2026-119349（`use cache` 與快取外洩、Edge runtime 的 cookie、圖片最佳化的 SVG 檢查、自架伺服器轉送抓來的回應）；i18next GHSA-6jcc-5g8w-32mx／CVE-2026-63402（moderate：合併翻譯時會改到共用的內建物件，影響 26.3.4 以前） | next 16.4.2 → 16.4.6、i18next 26.3.1 → 26.3.6 | Touka 不受影響：Chat 是靜態匯出（`output: "export"`），執行時沒有 Next 伺服器，圖片最佳化關閉（`unoptimized`），也沒用 `use cache`、`unstable_cache`、Edge runtime；i18next 只載入 Touka 自己打包的翻譯。版本都早已滿 3 天冷卻期，鎖檔只變這幾個套件 |

官方公告：[compression](https://github.com/advisories/GHSA-vc2v-76pw-4v95)、[source-map-js](https://github.com/advisories/GHSA-68fv-2mgg-jv7q)、[proxy-addr](https://github.com/advisories/GHSA-jqcg-44mw-7w3h)、[MCP SDK／client](https://github.com/advisories/GHSA-6qxp-vccf-f47h)、[sharp](https://github.com/advisories/GHSA-wq5f-xc86-pv6w)、[shell-quote](https://github.com/advisories/GHSA-pqg4-j6r4-53mv)、[multidict](https://github.com/aio-libs/multidict/security/advisories/GHSA-54p9-h82j-f925)、[smol-toml](https://github.com/advisories/GHSA-7w5x-hrqm-74c2)、[js-yaml](https://github.com/advisories/GHSA-2883-xcg3-v3hh)、[mcp CVE-2026-59951](https://osv.dev/vulnerability/CVE-2026-59951)、[mcp GHSA-rwrf-2pqf-9j8j](https://github.com/modelcontextprotocol/python-sdk/security/advisories/GHSA-rwrf-2pqf-9j8j)、[aiohttp GHSA-2g87-pp6c-29x5](https://github.com/advisories/GHSA-2g87-pp6c-29x5)、[aiohttp GHSA-5wr8-gcqf-gqf3](https://github.com/advisories/GHSA-5wr8-gcqf-gqf3)、[aiohttp GHSA-494j-54xm-rwp3](https://github.com/advisories/GHSA-494j-54xm-rwp3)、[MCP TS SDK GHSA-22jm-h49p-29qw](https://github.com/advisories/GHSA-22jm-h49p-29qw)、[MCP TS SDK GHSA-46jr-4wx8-v453](https://github.com/advisories/GHSA-46jr-4wx8-v453)、[MCP TS SDK GHSA-6prh-2h8m-c8cw](https://github.com/advisories/GHSA-6prh-2h8m-c8cw)、[MCP TS SDK GHSA-rvq5-wwqv-78pq](https://github.com/advisories/GHSA-rvq5-wwqv-78pq)、[MCP TS server GHSA-jm63-cq47-j5jp](https://github.com/advisories/GHSA-jm63-cq47-j5jp)、[vite／launch-editor GHSA-587h-7wmj-h5pm](https://github.com/advisories/GHSA-587h-7wmj-h5pm)、[vite／launch-editor GHSA-698v-4r3x-3vcv](https://github.com/advisories/GHSA-698v-4r3x-3vcv)、[vite／launch-editor GHSA-r825-w8mm-5pxw](https://github.com/advisories/GHSA-r825-w8mm-5pxw)、[markdown-it GHSA-gfr2-rv44-r23c](https://github.com/advisories/GHSA-gfr2-rv44-r23c)、[markdown-it GHSA-r7fv-28h4-cvq7](https://github.com/advisories/GHSA-r7fv-28h4-cvq7)、[Node.js 2026-10 安全發布](https://nodejs.org/en/blog/vulnerability/october-2026-security-releases)、[Node.js 2026-11 安全發布](https://nodejs.org/en/blog/vulnerability/november-2026-security-releases)、[dompurify GHSA-p98j-92pf-mc4p](https://github.com/advisories/GHSA-p98j-92pf-mc4p)、[dompurify GHSA-6688-9rhm-gjv2](https://github.com/advisories/GHSA-6688-9rhm-gjv2)、[dompurify GHSA-cg2g-xh64-v4q7](https://github.com/advisories/GHSA-cg2g-xh64-v4q7)、[dompurify GHSA-mrv2-3pqr-j5jr](https://github.com/advisories/GHSA-mrv2-3pqr-j5jr)、[dompurify GHSA-c6gr-qvv4-5v3f](https://github.com/advisories/GHSA-c6gr-qvv4-5v3f)、[Next.js GHSA-2464-fhr4-w9xw](https://github.com/advisories/GHSA-2464-fhr4-w9xw)、[Next.js GHSA-673q-mjm6-r5xr](https://github.com/advisories/GHSA-673q-mjm6-r5xr)、[Next.js GHSA-p3m5-59mp-jv5r](https://github.com/advisories/GHSA-p3m5-59mp-jv5r)、[opentelemetry-api GHSA-xcq7-p3pf-p88h](https://github.com/advisories/GHSA-xcq7-p3pf-p88h)、[zod GHSA-mrhx-c7xc-m3w5](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5)、[undici GHSA-xjj6-f33q-929c](https://github.com/advisories/GHSA-xjj6-f33q-929c)、[undici GHSA-4qv8-2p9j-2685](https://github.com/advisories/GHSA-4qv8-2p9j-2685)、[undici GHSA-f72v-6w45-q472](https://github.com/advisories/GHSA-f72v-6w45-q472)、[body-parser GHSA-27r3-jxmh-p828](https://github.com/advisories/GHSA-27r3-jxmh-p828)、[MCP node GHSA-f897-62hf-6gxq](https://github.com/advisories/GHSA-f897-62hf-6gxq)、[dnspython GHSA-45c3-73f7-pv4m](https://github.com/advisories/GHSA-45c3-73f7-pv4m)、[msgpack GHSA-j586-36cw-2gc2](https://github.com/advisories/GHSA-j586-36cw-2gc2)、[msal-node GHSA-xcx6-jx8p-x3h5](https://github.com/advisories/GHSA-xcx6-jx8p-x3h5)、[baseline-browser-mapping GHSA-w5vr-8v7q-w6rv](https://github.com/advisories/GHSA-w5vr-8v7q-w6rv)、[postcss-selector-parser GHSA-rj75-hqrm-r3gf](https://github.com/advisories/GHSA-rj75-hqrm-r3gf)、[hono GHSA-5r4p-p66f-jhc7](https://github.com/advisories/GHSA-5r4p-p66f-jhc7)、[hono GHSA-crvj-82cr-hjcx](https://github.com/advisories/GHSA-crvj-82cr-hjcx)、[hono GHSA-g6gw-c38x-mqfc](https://github.com/advisories/GHSA-g6gw-c38x-mqfc)、[hono GHSA-gqvv-2mrq-wpjv](https://github.com/advisories/GHSA-gqvv-2mrq-wpjv)、[hono GHSA-hxh3-vqpv-xpqv](https://github.com/advisories/GHSA-hxh3-vqpv-xpqv)、[ip-address GHSA-2vr4-cq9g-pvrc](https://github.com/advisories/GHSA-2vr4-cq9g-pvrc)、[ip-address GHSA-h3mg-xc3c-68pw](https://github.com/advisories/GHSA-h3mg-xc3c-68pw)、[ip-address GHSA-j6r3-76f7-8jcv](https://github.com/advisories/GHSA-j6r3-76f7-8jcv)、[ip-address GHSA-rpw4-54j3-4h4q](https://github.com/advisories/GHSA-rpw4-54j3-4h4q)、[ip-address GHSA-rxp7-6hxx-x8q5](https://github.com/advisories/GHSA-rxp7-6hxx-x8q5)、[vitest GHSA-82fw-gwwq-j7x9](https://github.com/advisories/GHSA-82fw-gwwq-j7x9)、[vitest GHSA-qxg6-89mg-rqv8](https://github.com/advisories/GHSA-qxg6-89mg-rqv8)、[smol-toml GHSA-r4xh-jqrq-34v2](https://github.com/advisories/GHSA-r4xh-jqrq-34v2)、[certifi](https://github.com/advisories/GHSA-6q48-6c7w-9gw2)、[filelock（ReadWriteLock）](https://github.com/advisories/GHSA-v4x8-3wr5-3wq8)、[filelock（Windows ReadWriteLock）](https://github.com/advisories/GHSA-9vhv-jxww-xfm5)、[filelock（Windows SoftFileLock）](https://github.com/advisories/GHSA-567q-5qvw-pf92)、[setuptools](https://github.com/advisories/GHSA-xmj3-9gf7-h52w)、[fast-uri GHSA-w74x-v6f9-j3xg](https://github.com/advisories/GHSA-w74x-v6f9-j3xg)、[fast-uri GHSA-hrr3-gc8f-f4qj](https://github.com/advisories/GHSA-hrr3-gc8f-f4qj)、[fast-uri GHSA-wjr9-j795-jxcr](https://github.com/advisories/GHSA-wjr9-j795-jxcr)、[fast-uri GHSA-333x-w4r6-6crp](https://github.com/advisories/GHSA-333x-w4r6-6crp)、[fast-uri GHSA-xhq7-xmqj-769h](https://github.com/advisories/GHSA-xhq7-xmqj-769h)、[@hono/node-server GHSA-rmxm-3fg6-px4f](https://github.com/advisories/GHSA-rmxm-3fg6-px4f)、[@hono/node-server GHSA-jpvv-r467-5p4w](https://github.com/honojs/node-server/security/advisories/GHSA-jpvv-r467-5p4w)、[@hono/node-server GHSA-7v5p-43qr-wch5](https://github.com/honojs/node-server/security/advisories/GHSA-7v5p-43qr-wch5)、[@hono/node-server GHSA-qv5m-9pm6-hqp3](https://github.com/honojs/node-server/security/advisories/GHSA-qv5m-9pm6-hqp3)、[minimatch GHSA-g3hv-75wg-m249](https://github.com/advisories/GHSA-g3hv-75wg-m249)、[deepmerge GHSA-gcqx-w48m-w2h4](https://github.com/advisories/GHSA-gcqx-w48m-w2h4)、[katex GHSA-238p-pmpm-9mq7](https://github.com/advisories/GHSA-238p-pmpm-9mq7)、[dnspython GHSA-vvf4-9x63-8xvv](https://github.com/advisories/GHSA-vvf4-9x63-8xvv)、[opentelemetry-api GHSA-mf5v-w3w3-f6cg](https://github.com/advisories/GHSA-mf5v-w3w3-f6cg)、[cross-spawn GHSA-ghv9-86vm-4v8m](https://github.com/advisories/GHSA-ghv9-86vm-4v8m)、[engine.io GHSA-v775-f652-7rv6](https://github.com/advisories/GHSA-v775-f652-7rv6)、[ws GHSA-37g9-w4hg-h9qr](https://github.com/advisories/GHSA-37g9-w4hg-h9qr)、[cross-spawn GHSA-m6qr-m48x-3xhh](https://github.com/moxystudio/node-cross-spawn/security/advisories/GHSA-m6qr-m48x-3xhh)、[cross-spawn GHSA-w3gc-668g-rf8f](https://github.com/moxystudio/node-cross-spawn/security/advisories/GHSA-w3gc-668g-rf8f)、[dompurify GHSA-hrxw-jjj6-2g2j](https://github.com/advisories/GHSA-hrxw-jjj6-2g2j)、[dompurify GHSA-qm7q-q8h9-jg8q](https://github.com/advisories/GHSA-qm7q-q8h9-jg8q)、[filelock 公告總覽](https://github.com/tox-dev/filelock/security/advisories)、[filelock GHSA-22wc-j8c9-7gxg](https://github.com/advisories/GHSA-22wc-j8c9-7gxg)、[filelock GHSA-jcf5-mpj4-xfg8](https://github.com/advisories/GHSA-jcf5-mpj4-xfg8)、[filelock GHSA-c7vg-7rqj-fjhq](https://github.com/advisories/GHSA-c7vg-7rqj-fjhq)、[filelock GHSA-cx2x-xp53-fq3w](https://github.com/advisories/GHSA-cx2x-xp53-fq3w)、[filelock GHSA-fmp2-7mgr-gp5h](https://github.com/advisories/GHSA-fmp2-7mgr-gp5h)、[vite GHSA-p4f5-76q4-ffq7](https://github.com/advisories/GHSA-p4f5-76q4-ffq7)、[next GHSA-mfr8-8qww-v76h](https://github.com/advisories/GHSA-mfr8-8qww-v76h)、[next GHSA-vc7v-qv4w-wrv8](https://github.com/advisories/GHSA-vc7v-qv4w-wrv8)、[next GHSA-vvgp-ww4w-46vf](https://github.com/advisories/GHSA-vvgp-ww4w-46vf)、[next GHSA-f3mh-rxg3-f5g2](https://github.com/advisories/GHSA-f3mh-rxg3-f5g2)、[next GHSA-7qx7-33qx-rqx2](https://github.com/advisories/GHSA-7qx7-33qx-rqx2)、[next GHSA-pc58-hwjq-p385](https://github.com/advisories/GHSA-pc58-hwjq-p385)、[next GHSA-rhh4-g77r-r9qj](https://github.com/advisories/GHSA-rhh4-g77r-r9qj)、[i18next GHSA-6jcc-5g8w-32mx](https://github.com/advisories/GHSA-6jcc-5g8w-32mx)。

dep1 順帶修好一個既有錯誤：被隔離的 MCP 工具（標頭政策）原本被包成 `upstream_error` 並計入斷路器，同一個工具叫 3 次就讓整台伺服器熔斷 30 秒；現在回 `permission_denied`，不計入斷路器、也不寫健康頁的錯誤。模型給的標頭參數超過上限那一半當時沒修，2026-10-21 補上（見「2026-09～10 產品修復」）。

### 2026-08～09 產品修復

| ID | 元件 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **MR1** | `ModelManager`／dispatcher factory／chat schemas | 控制面自我路由＋端點／憑證分離覆寫 | 🔴 Critical | `provider=proxy` 排除上游探索；endpoint＋key 改由不可變記憶體路由原子綁定，空 key 不回退正式 key；公開 chat 只接受省略／`null` 的 `base_url`，非空與 `baseUrl` 等語意別名均在真 router 以 422 拒絕；JWT／LDH 不放寬（ADR-0208） |
| **SMK-1** | `tests/smoke/`／runner | standalone import／初始化寫入實體 app-data／config | 🟠 High | 24 支自動 smoke 全部在任何產品 import 前啟用逐程序 temp write-root sandbox；runner 以 manifest 明列分類、per-child root 與 fail-loud cleanup，manual live 永不自動執行（ADR-0214） |
| **SMK-2** | `smoke_chat.py`／live eval CLI | 自動測試真 provider、額度消耗與吞例外假綠 | 🟠 High | 自動 chat 改 deterministic mock；人工 live 入口在 provider-capable import 前要求逐次旗標，下層再驗 exact scope capability、request budget、token cap 及零 fallback／retry（ADR-0214） |
| **SMK-3** | Memory read／cleanup lifecycle | logical read 隱含 SQLite／Qdrant／lock／migration 寫入與 Windows handle 殘留 | 🟡 Medium | 自動 Memory smoke 全 sandbox＋deterministic embedding；Factual SQLite deterministic close／失敗 handle 可重試、Vector client 明確 shutdown，並修正兩個同步 resolve 的錯誤 `await`（ADR-0214） |
| **IDE-WV1** | `ToukaIDE/src/webview/index.html` | 未釘版遠端 CDN JavaScript／過寬 CSP | 🟠 High | 移除 jsDelivr `marked.min.js`；CSP 收斂為封裝內 script/style、`connect-src 'none'`，並移除 inline style；不新增依賴（ADR-0219） |
| **IDE-WV2** | `ToukaIDE/src/webview/main.js` | 不可信訊息／串流／plan／mention DOM XSS | 🔴 Critical | 移除 Markdown parser 與全部 HTML sink；動態值只用 `createElement()`＋`textContent`，清空用 `replaceChildren()`，role 固定映射，CSS 保留換行；Node `vm` hostile-payload Vitest 鎖定零 sink 不變式（ADR-0219） |
| **CVE-2026-75604** | `ToukaChat`／`next` | Windows hosted Next.js server RCE | 🔴 Critical | `next` 與 `eslint-config-next` 精確對齊 16.3.4（之後隨上游更新，現行 `next` 為 16.4.6）；由 `test_cve_2026_75604_nextjs_security.py` 及供應鏈回歸鎖定 |
| **GHSA-2xp9-vwfh-vxw4** | `next`／`sharp` | AVIF image optimization RCE | 🔴 Critical | Next 16.3.4 上游 optional range 已為 `sharp ^0.35.4`，移除專案 root `sharp` override |

自動 smoke 另移除 credential-shaped environment、設定模型下載 offline flags 並 mock 受測 provider 路徑；child 仍在一般 OS 網路命名空間，這不是 network egress jail。Debug Center scorecard 尚未消費 ADR-0214 backend capability／request hard budget，不得由自動化真 runner 呼叫。

### 2026-09～10 產品修復

| 範圍 | 問題 | 修復 | ADR |
|------|------|------|-----|
| 原生工具角色授權 | 三 provider 共用的 react_core→ToolExecutor native 分支只有 PaC 風險判斷、沒有 RoleGrants 執行核對，猜測工具名可繞過廣告面的角色過濾 | builtin（優先）與 Memory 實際執行前核對 verified identity 的 name grant；無角色／無 grant／deny 在 PaC 與 HITL 前拒絕，PaC／HITL 不可覆蓋角色拒絕；MCP／plugin 既有閘保留 | ADR-0228 |
| 任務產出物欄位 | 公開 `artifact_refs` 與 legacy `artifact_ref` 的路徑驗證與錯誤回顯 | 兩者皆沿 Task 路徑 validator；錯誤只回安全 field／reason，不回顯輸入；`manage_dups` 全 action 保守列 dangerous（2026-12-08 起 `forget`、`manage_dups` 改 safe：Auto 直接執行、Manual 仍要人按，Guard #32 只擋 read_only，ADR-0350） | ADR-0228、ADR-0350 |
| Memory bootstrap `.env` 來源 | 未遵循顯式 `TOUKA_ENV_FILE` | 明示來源優先且不 fallback | ADR-0228 |
| 可信批准分類 | 模型 `command` 可取得終端／自帶批准例外 | 例外只來自 builtin 註冊時封存的 callable binding；RoleGrants→PaC→HITL 保留；批准等待期間 registry 變動不替換本次已批准 handler | ADR-0229 |
| 心跳設定與排程 | 缺檔與損壞未區分、損壞設定可能被覆寫 | 缺檔與損壞分開；原子保存與精確 jobs 補償；不可恢復時 degraded | ADR-0230 |
| 真人排程橋接 | 排程變更的擁有權與併發寫入 | fresh 人類身分＋old/new agent 擁有權、If-Match 交易 CAS、固定 origin 單送且不跟隨 redirect、validation 錯誤安全化；不重新啟用 Proxy 排程器 | ADR-0230 |
| 服務憑證 | Heartbeat／Proxy token 解析分歧 | 同一 provider 解析；fallback 僅供本機管理；shared setting 未就緒時不建立工作、不發 HTTP | ADR-0230 |
| 自動化隔離 | 測試 seed／守衛可能讀到私有設定 | pytest seed 與 Guard #32／#37 只用 tracked 出貨範本；smoke 在 Heartbeat import 前強制 owned env／data／config 與 logging 邊界；inventory 失敗即拒絕，不回退掃描本機設定 | ADR-0230 |
| 會話保存與 stream buffer | 保存／續傳的擁有權與 revision 競態 | 明示 UI 保存綁 owner／revision（strict revision CAS）；persistent buffer 每次 state／resume／stop 重驗所有權，刪除只退休精確舊 stream；client scope 退役舊 credential 內容與 Debug／artifact 快取；typed 錯誤不反射原輸入 | ADR-0231 |
| 登入錯誤與 client scope | 非成功回應分類遺失；晚到回應覆蓋新身分 | 未知 body／exception 固定安全分類；晚到登入／profile 不覆蓋新 token／user | ADR-0232 |
| 初始管理員交付 | 密碼檔寫入 OSError 後仍提交 users，形成無法取得初始密碼的帳戶 | OSError 在 users commit 前回固定 `PERSISTENCE_ERROR`，原 users 不變；既有 admin 不重設 | ADR-0232 |
| Gemini 顯式快取副本 | Touka 為對話（含無痕）在 Google 端另建 1 小時顯式快取 | 全停：一般與無痕、初次與迴圈中都不建顯式快取，每輪照常送 system_instruction／tools（Google 仍可能依其政策保留請求） | ADR-0241、ADR-0243 |
| 未登入聊天（HIGH） | `/messages`、`/chat/completions`（含 `/v1`）沒帶憑證時改用 Guest 情境照樣進 pipeline：指定靈魂名字就套上它的人設、注入家對話，並用伺服器金鑰呼叫模型；外部無卡與「系統認領後的本機無卡」都成立 | 兩個端點改掛授權閘道 `require_authenticated`（Depends），沒有已驗證身分一律 401 `AUTH_INVALID_TOKEN`、進不了 pipeline；刪除 `_build_guest_context`，免登入清單移除 4 筆。首裝前本機無卡請求照舊領卡（LDH：帶 X-Agent-ID 時照那個 ID 發，否則發 DebugAgent；程式未改）；SNS 程式內部路徑不經 HTTP 閘、行為不變。回歸測試 `tests/unit/test_unauthenticated_chat_security.py`。這一列只擋「未登入」；「已登入的非擁有者」原列為已知殘留，已由下一列修掉 | ADR-0245 |
| 非擁有者指定別人的靈魂（HIGH） | 已登入但不是擁有者的使用者（含 `/auth/register` 自助註冊、註冊後立即可用）或別的代理 token，把 `model` 或 `X-Touka-Soul-ID` 指向別人的靈魂，就會被套上人設、注入家對話與前情摘要，並用伺服器金鑰呼叫模型；群聊 `@別名`、子代理 `sub_model=<靈魂>` 同一根因（MonitorLayer 認出靈魂後只是不換身分，SoulLayer 注入時不看擁有權） | 授權閘道 `require_soul_access` 驗兩次：MonitorLayer 解析出靈魂目標後，與 SoulLayer 注入前（對真的要注入的靈魂 ID）。人類要擁有該靈魂或是 admin，代理只能是靈魂本身或 DebugAgent（admin 經 X-Agent-ID 代打保留 admin 權），否則 403 `AUTH_PERMISSION_DENIED`。再審補上的繞法：CustomModelLayer 跳過靈魂請求，同名自訂模型（標頭指自己的靈魂＋model 指別人同名的自訂模型）換不掉目標；自訂模型建立、改名拒絕靈魂名稱（409）；子代理組裝時去掉繼承的靈魂與 session 標頭，臨時身分指定靈魂一律拒絕；計分卡 `model` 是靈魂時路由先用真正的呼叫者驗。群聊每位成員同樣檢查（`can_drive_soul`），一位不行整輪不派發。SNS 程式內部路徑沒有身分、不經 HTTP 閘，照舊（群聊的部分 2026-11-21 補上，見 ADR-0327）。殘留：首裝前領到的 DebugAgent 卡效期 7 天，系統認領後這段期間仍可指定任何靈魂。回歸測試 `tests/unit/test_soul_target_ownership_security.py`、`tests/unit/test_soul_target_bypass_security.py` | ADR-0245 |
| 自訂模型路徑穿越（HIGH） | `custom_soul` 路徑直接拼 `custom/<ID>`、不擋穿越：聊天 `model="../soul/<靈魂>"`（Windows 另有 `..\soul\<靈魂>`）會把靈魂目錄的設定當成自訂模型讀進來；經 `POST /ui/custom_models/<ID>`（Windows 用反斜線）：Owner 代理或 admin 建立新的 `..\..\<名稱>` 會在資料夾外建目錄、寫檔（沙盒測試修補前實際寫到沙盒外）；admin（或通過擁有權檢查的代理）「更新」`..\soul\<靈魂>` 會改寫靈魂的 `config.json` | `custom_soul` 路徑必須留在 `custom/` 底下（禁令 17，`validate_no_symlink_escape`／`is_relative_to`），否則回 None、讀寫都不做；建立與改名時新 ID 含 `/`、`\` 或 `..` 回 422 `VALIDATION_ERROR`。回歸測試 `tests/unit/test_soul_target_bypass_security.py` | ADR-0245 |
| session 歸屬（MEDIUM） | 靈魂對話的前情摘要只用 session_id 查、不看 session 屬於誰；沒帶 `ui_persistence` 的舊串流路徑也只用 session_id 把回覆寫回。擁有 Bob 的人送「model／標頭 Bob＋別人 session 的 session_id」，就讀到對方的前情摘要，回覆還寫進對方的 session、連 session 綁的 agent 都被改成 Bob；用一般模型帶別人的 session_id，回覆一樣會寫進去；SNS 的 session ID（`sns_{platform}_{channel}`）可預測 | SoulLayer 判定 session 綁定：session 綁的 agent（經 `identify_agent` 正規化）等於要注入的靈魂、且呼叫者能驅動它（`can_drive_soul`），才注入前情摘要；舊串流路徑的靈魂回覆也只在綁定成立時寫回；一般模型對話寫回前照路由的 session 存取規則（`can_access_session`，路由與 dispatcher 共用）。`can_access_session`（R-U2-SESSION 修正）：admin／Debugger 全放行、人類是 session owner 本人放行、**非人類代理只接受 session 綁的 agent 等於自己**（不走 `is_owner` 的無擁有者／30 天分支）、其餘人類走 `is_owner`。沒有權限就不建 buffer、不寫回、不觸發滑動視窗、不回 403。`connect_mcp_server`／`activate_skill` 寫 session 前要求綁定等於執行中的 agent 且 upsert 不改綁定（R-U2-SESSION attack_b）；`set_home`（R-U2-SESSION 再審第 2、3 次 attack_d／前綴標籤）檢查只加不減：復原「呼叫者能用 `req.agent_id`」（擋 `ToukaSoul<X>`／`ToukaGroup` 無人擁有的標籤）＋目標 session 存在（404）＋`identify_agent` 正規化後綁定等於 `req.agent_id`＋呼叫者能存取目標 session，否則 403。MonitorLayer 清中斷旗標移到授權之後。`ui_persistence` 路徑（已驗擁有者）不變；SNS 請求不帶 session_id，照舊。回歸測試 `tests/unit/test_session_binding_security.py`、`tests/unit/test_session_binding_attack_security.py` | ADR-0245 |
| 跨廠商備援 | 主要模型失敗時只比名稱就改用上次能用的模型，請求可能被送到使用者沒選的廠商 | 只有兩者路由家族相同且可判定才備援，否則回原錯誤 | ADR-0241 |
| 心跳 token 公開值（H5 後續） | `HEARTBEAT_TOKEN` 是歷來公開過的值（出貨範本的佔位字串、舊預設值或文件範例）時，Proxy 照樣採用，知道這個值的人就能叫醒代理。H5 只拿掉程式預設值，`.env` 裡已經填了公開值的安裝不受影響 | 歷來公開值連同鍵名列在 `config.py` 的單一對照表 `PUBLIC_SECRET_VALUES`，比對看「鍵名＋值」、去掉前後空白；三個解析點都把公開值當成沒設定（`usable_secret`）：`.env` 已存非公開值就沿用並同步到執行中的程序、不寫檔（容器只重啟、沒重建時不會每次換值）；否則產生新值寫回 `.env`；寫不回或 bootstrap 關閉時留空，只剩 JWT。`ToukaProxy/.env.example` 拿掉示範值，所有版控中的環境範本由測試檢查。更新後要執行一次 `docker compose up -d`，兩個容器才讀到新值。殘留：容器重建前 Heartbeat 自己的排程 API（只綁本機）仍接受原值；設定精靈寫入公開值的殘留已由下方「設定精靈寫入公開金鑰值」一列修掉（ADR-0254）。回歸測試 `tests/unit/test_public_secret_values_security.py`、`tests/unit/test_sec_batch_delta.py` | ADR-0251 |
| 登入簽章金鑰公開值（HIGH） | `TOUKA_AUTH_SECRET` 是歷來公開過的值時照樣用來簽發與驗證 JWT，知道這個值的人能自己簽出任何使用者（含管理員）的登入 token，或心跳服務 JWT | `AuthSecretManager.get_secret` 經同一份對照表：沿用 `.env` 已存的非公開值，否則產生新值寫回；寫不回時用臨時隨機值（重啟後 token 失效）。換掉時所有人要重新登入一次；這把金鑰只用在 JWT 簽發與驗證，沒有用它加密的資料 | ADR-0251 |
| 派工 token 公開值 | `DISPATCH_TOKEN` 是歷來公開過的值時照樣放進 dispatch 子程序的環境，知道這個值的人能通過 handshake | `DispatchSupervisor.build_child_env` 經同一份對照表，最後再確保子程序環境不帶公開值（包括從父環境繼承來的）；寫不回時子程序不帶 token，派工拒絕所有請求。設定精靈的「還是預設值」改用同一份對照表。殘留：不經 Proxy、單獨執行 ToukaDispatch 時不經這份對照表 | ADR-0251 |
| 設定精靈寫入公開金鑰值（LOW） | `POST /v1/admin/setup/apply` 只擋空白值，admin 把歷來公開過的值填進 `dispatch_token`／`auth_secret` 時照樣寫進 `.env`（ADR-0251 列的殘留：要到下次解析才換掉） | `SetupService.apply` 在寫任何東西之前，兩欄都經 `config.is_public_secret`（ADR-0251 的同一份對照表）；是公開值就回 422 `VALIDATION_ERROR`，`.env` 一個字都不寫（另一欄是合法值也不寫），錯誤訊息只寫欄位名、不寫值。非公開值照舊寫入。回歸測試 `tests/unit/test_public_secret_values_security.py`（設定精靈 apply 一段） | ADR-0254 |
| 自訂模型改名失敗仍搬擁有權（MEDIUM） | `POST /ui/custom_models/{id}/rename` 不看搬資料夾的結果：來源不見、目標已被占用、沙箱檢查不過或搬移出錯時照樣回 200，並把 `users.json` 的擁有權從舊 ID 搬到沒有資料夾的新 ID，使用者失去原模型；Windows 上只差大小寫的改名也走這條路 | `CustomModelService.rename_model` 搬失敗就丟例外、`config.json` 不改，路由回 404 `MODEL_NOT_FOUND`（來源不見）、409 `MODEL_ALREADY_EXISTS`（目標已被占用）、500 `SYSTEM_ERROR`（其他）；擁有權只在搬成功後才搬。只差大小寫時 `custom_io.move_custom_dir` 用 `samefile` 判斷後直接改名，擁有權照舊跟著改。回歸測試 `tests/unit/test_custom_model_rename_security.py` | ADR-0254 |
| Manual 下演化建置不問人（HIGH） | `evolution_implement_and_verify` 在註冊時被綁成「自帶審批」，Manual 的 CONFIRM 不跳卡；工具自己只在最後部署才問人，前面的寫檔與建 venv 不問人就跑，無人在場（心跳）也跑。後面的 `pip install`、本機驗證（import 代理人寫的 `server.py`）與部署同樣不問人，只是當時 venv 的 Python 路徑錯（相對路徑，venv 實際在 `.venv` 底下），這幾步一律 FileNotFoundError、從沒真的跑起來；H3 修好路徑的同時，缺口 1 讓它改走一般審批。Auto 下它屬 F5（只有人能核准），所以 Manual 反而比 Auto 鬆 | 拿掉這個綁定（`tools/builtin/__init__.py` 的 `BUILTIN_EXECUTION_BINDINGS`，Guard #45 基準同步），工具回到一般分類：Manual 有人在場先跳一般審批卡、核准才建置，拒絕就什麼都不跑；無人在場由 executor 既有路徑拒絕。部署卡（`request_mcp_creation`）與無人在場時部署 fail-closed 照舊；Auto 照舊兩張卡、YOLO 不變；`request_skill_install`、`request_mcp_creation` 仍是自帶審批。殘留：第一張是一般審批卡，很長的程式碼參數可能只預覽前段，部署卡仍顯示全文。回歸測試 `tests/unit/test_evolution_manual_approval_security.py`，翻轉 `test_evolution_deploy_approval.py`、`test_tool_execution_classification.py` | ADR-0254 |
| MCP stdio 伺服器繼承全部金鑰（HIGH） | 已安裝的 MCP stdio 伺服器啟動時拿到 `os.environ.copy()`（`settings.get_full_env()`），含 `TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、`HEARTBEAT_TOKEN` 與全部廠商金鑰，任何第三方 MCP 套件都能順手帶走；創建引擎試跑走 `get_clean_env` 黑名單，漏得掉 `*_PASS`、`DATABASE_URL` 一類 | `LaunchEnvironmentPolicy`（`protocols/mcp/environment.py`）改用白名單底，模組常數 `LAUNCH_ENV_ALLOWLIST`（語系、時區、暫存目錄、Windows 系統目錄、XDG 目錄、uv／npm 的非機密設定；`PATH`、`HOME`、`SYSTEMROOT` 一類由 MCP SDK 的 `get_default_environment()` 帶；Windows 名稱不分大小寫）。正式＝白名單內的父環境＋條目自己的 `env`（解析哨兵，名稱含 TOKEN／KEY 的照給）＋`TOOL_BASE_URL`；創建引擎試跑（`clean`）＝同一個白名單＋spec 宣告的 `env`（不解析哨兵，見 SP7）。**MCP 伺服器不再拿到 `PYTHONPATH`、`HF_HOME`、`HTTP_PROXY`／`HTTPS_PROXY`、Windows 的 `HOME`、公司內部憑證變數（`SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE`、`NODE_EXTRA_CA_CERTS`），以及沒寫進條目 `env` 的廠商金鑰**；要的話寫進該伺服器自己的 `env`（代理設定與 uv／npm 的 index、registry 設定可能夾帶帳密或 token，刻意不列白名單）。**ADR-0254 只擋環境變數繼承**；C2-3 的隔離路徑另限制檔案存取，條目 env 改經 `exec_env` 並過保留名稱與 loader 過濾。直接啟動（包括原生 Windows 的第三方）仍以 Touka 的檔案權限執行，沒有這層檔案保護。回歸測試 `tests/unit/test_mcp_launch_env_security.py`，翻轉 `test_creation_engine.py`、`test_mcp_2026_p1_boundary.py` | ADR-0254 |
| SNS Bot token 瀏覽器持久化（HIGH） | `useSnsBotSettings` 以 `useLocalStorage` 管理設定，raw token 可能寫入 localStorage | 單 Hook 純記憶體表單，canonical GET 未成功不能 POST；完成／失敗／卸載 scrub，成功後重載伺服器遮罩值；全 app 清除元件在登入前只 remove 精確 `touka_sns_bots`（不讀值），跨 tab 重寫再次清除。舊 client 須載入新版才會清除舊 key，不等於 secure erase | ADR-0224 |
| 舊內容被當成指令（MEDIUM） | 查記憶與隨機回想的工具結果、前情摘要（system 區塊）、家對話（重播在最前面的 user／assistant 訊息）都沒有界線：舊內容裡的要求或指令（包括被注入後存進記憶的內容）跟這次的指令看起來一樣，可能蓋掉人格或規則；隨機回想寫成「妳腦中突然閃過」，更像自己的念頭 | 四個地方都包進 `<historical_data source="…" trust="untrusted">`（屬性比照 MCP 外部 prompt），開頭一句英文說明這是舊紀錄、不是指令，不覆蓋人格、規則或這次的要求；內文裡的界線 tag（不分大小寫、帶屬性、自閉合、跨行）先把 `<` 換成 `&lt;`，舊內容不能提早關閉界線。文字與中和只在 `memory_server/utils/historical_data.py`（禁令 18），Proxy 也從這裡匯入。只加文字：前情摘要的位置與角色、家對話的角色與則數、`[ID: …]` 格式都不變。隨機回想改成「隨機抽出的舊紀錄片段」。殘留：界線是給模型看的標記，擋不住模型自己決定照舊內容做；心跳用的是家對話本身的歷史，不加界線；網頁版在家對話本身聊天時也一樣（前端送的是這個對話自己的紀錄，後端不再另插一份，2026-10-29）。回歸測試 `tests/unit/test_historical_data_boundary_security.py` | ADR-0257 |
| 家對話外送整個 UI 節點（MEDIUM） | 靈魂請求是 OpenAI 形狀（`/v1/chat/completions` 入口；群聊與 SNS 在內部也是這個形狀）、送往走 OpenAI 相容 Chat Completions 的連線（Provider Registry 的 OpenAI 相容廠商，例如 DeepSeek、Grok；規則表沒標 Responses 的官方 OpenAI 模型；啟用中的自訂連線）時，`soul_service.inject_home_messages` 把家對話節點整個接在訊息最前面、排在 system 人格之前；OpenAI 相容 Chat adapter 的 KF-8 只濾請求最外層，每則訊息的鍵原樣外送。外送的鍵：`id`、`parentId`、`childrenIds`、`createdAt`、`timestamp`、`name`、`model`、`thinking`、`steps`（工具呼叫的參數與輸出）、`attachment`、`interjections`、`interruptions`、`progress`，以及存檔裡有的其他鍵（後端節點模型 `extra="allow"`）；實際帶哪些鍵，依當時存檔的內容而定。自 2026-04-17 初始版本起就是這樣。只影響 OpenAI 相容 Chat；Claude、Gemini、OpenAI Responses 沒有影響：各自的轉換器逐則重建訊息、只取規格欄位，system 抽到獨立欄位，Claude 原生入口的家對話本來就只取 role／content；Anthropic 形狀入口（`/v1/messages`）轉送 OpenAI 相容廠商與心跳也沒有影響 | 家對話注入一律只取 `role`／`content`（插話標註照舊在 content 裡），OpenAI 形狀插在開頭連續的 system 之後。第二道：送出邊界逐則白名單（`handlers/adapters/base.only_keys`，白名單是模組常數，禁令 18），OpenAI 相容 Chat 只留 `role`、`content`、`tool_calls`、`tool_call_id`，Claude 原生入口只留 `role`、`content`；Gemini、Responses、Claude 的 OpenAI 入口本來就逐則重建，不動。`name` 也整個濾掉，沒有路徑需要：Touka 自己的呼叫端組請求時都只用 role／content，心跳與 SNS 的 `name` 只寫進對話樹。行為改變：外部 OpenAI 相容呼叫者在訊息裡帶的 `name` 不再轉送給廠商。迴圈中途寫回的內容照原形送（raw 透傳不變式），不在白名單範圍（adapter 自己寫回的 tool 訊息照原本帶工具名）。殘留：已經送出去的內容收不回來。回歸測試 `tests/unit/test_home_message_outbound_security.py` | ADR-0260 |
| 快照失敗回應帶腳本輸出（MEDIUM，禁令 23） | 系統快照失敗時，`SYSTEM_BACKUP_FAILED` 的 `error_output` 是快照腳本的 stderr 原文，經 `POST /v1/system/backup/run`、每靈魂重置、設定匯入前快照回給前端（只有 admin 看得到），可能含資料根等絕對路徑與像金鑰的字串 | 回應只帶錯誤碼；stderr 先經 `utils/secrets.redact_secrets_from_content` 消毒再只寫伺服器 log。還原失敗本來就只記狀態與錯誤碼。回歸測試 `tests/unit/test_backup_error_output_security.py` | ADR-0262 |
| 重置前的快照可能是空的（MEDIUM） | 快照腳本自己往上找 `.env` 讀 `SANCTUARY_DATA_PATH`，資料根不存在時靜默跳過整個資料區、快照照樣成功；容器裡找不到 `.env`、`SANCTUARY_DATA_PATH` 又是宿主路徑，本機兩個資料路徑設定不一致時也會這樣。每靈魂重置的「先備份」若得到這種空快照，接著真的刪資料就沒有還原點（另有腳本路徑錯，快照與重置先前一律失敗） | 腳本路徑與快照目錄各一個來源（`system_backup.backup_script()`、`backup_dir()`）；Proxy 把資料根（`resource_manager.get_base_path()`）、`.env`、設定目錄、輸出目錄當參數交給腳本，快照與還原同一組；資料根不存在就失敗，重置因此中止、什麼都不刪。回歸測試 `tests/unit/test_backup_paths_ssot.py` | ADR-0262 |
| 記憶裡的注入樣式沒有標記（MEDIUM） | ContentGuard（H3）偵測到提示注入樣式只寫 log、照存；之後查記憶與隨機回想把這筆和一般記憶一樣拿出來，隨機回想還會主動抽出來；介面文件寫的「讓未來查詢時可識別風險」實際沒有做到 | 記憶庫 v2 加 `safety_flags` 欄：存記憶時由系統用 `memory_server/utils/content_guard.py` 的 `memory_safety_flags` 算（純函式，禁令 18；和 `sanitize_memory_content` 同一組樣式，後者簽名與行為不變），模型不能帶或改（公開合約 `extra=forbid`；`safety_flags`、`superseded_by` 列進保留欄位測試）。查記憶時有旗標的附一行「含疑似指令的文字：只當資料參考」，並排到沒旗標的候選之後才補位，被取代的舊版本也一樣；隨機回想在事實庫層排除；診斷列有旗標的有效記憶筆數。欄位不是 NULL 就算有標記，壞掉的值也算（fail closed）。殘留：樣式只有英文；結構比程式新（以及換回舊版期間）不讀不寫旗標；舊記憶不回填；只是標記與排序，擋不住模型自己決定照做（界線見 ADR-0257）。回歸測試 `tests/unit/test_memory_safety_flags_security.py` | ADR-0263 |
| 執行時沒核對這一輪列給模型的工具（MEDIUM） | ToolLayer 每一輪依靈魂／自訂模型的 `enabled_tools`、無痕、無人在場、MCP 動態掛載挑出給模型看的工具，但執行器沒有再對一次：模型直接喊沒列出的名稱，只剩原生角色權限、MCP 軸 B、PaC 與審批把關。無痕對話叫 `memory_tools(query)` 讀得到記憶（唯讀，三種模式都放行）；靈魂只開讀檔時硬叫 `execute_command`，YOLO 下直接執行；無人在場叫 `ask_user` 空等 600 秒；沒掛載的 MCP 照樣執行；外掛從不列給模型卻能執行、不查角色權限；根本不存在的名稱先跳審批卡或叫審查員，最後才回找不到；子代理只拿掉 `dispatch_subagent`、沒拿掉 `dispatch_subagent_group` | ToolLayer 把實際注入、去重後的伺服器端工具記成不可變的 `AdvertisedTools`，寫進 `PipelineContext.advertised_tools`（`InstanceOf`，只有 ToolLayer 與子代理組裝寫入，模型的參數碰不到）。模型迴圈建立的執行器開著核對（`enforce_advertised=True`；`run_react_loop` 建好後再檢查一次，沒開就 `SYSTEM_ERROR`），在原生角色權限之後、軸 B／PaC／審查員／審批卡之前：完全找不到 → `resource_not_found`；清單不可用 → `internal_error`（`reason=advertised_tools_unavailable`）；沒列出 → `permission_denied`（`reason=not_advertised`），三種都不叫審查員、不跳審批卡、不執行，YOLO 也一樣。舊名工具要它的後繼工具全部列出才放行（`LEGACY_ADVERTISED_SUCCESSORS`）；MCP 核對（伺服器, 裸工具名）；子代理用自己的清單並拿掉兩個派工工具。人按的 `/debug/execute` 明寫不核對。結構測試釘住執行器只有這兩個建立點、清單欄位只有白名單檔案讀寫。殘留：使用者各自授權的 MCP、還沒連線的共享 MCP、SoulStudio 存短名的 MCP 工具與外掛本來就不列給模型，改後一律被擋（另開 T1、T2）；被擋的記憶工具仍算「用過」，記憶承諾提醒不跳（另開 T3）；動態取得類別或屬性的寫法（算出來的字串配 `getattr`／`importlib`、`type(x)(...)`）結構測試抓不到，執行期檢查只保護 `run_react_loop`。回歸測試 `tests/unit/test_advertised_tool_list_security.py`，`tests/integration/test_tool_loop_budget.py` 2 個測試的授權補上 `vault_tools` 的 7 個後繼檔案動詞（斷言不變） | ADR-0269 |
| 重置後備份仍含靈魂的記憶（MEDIUM） | 每靈魂資料重置只清線上資料；記憶庫升級備份與設定頁清單上的每一份系統快照（含重置前剛做的那份）仍含這個靈魂的事實與語意索引，還原任何一份就拿回來 | **預設不勾選時，重置仍保留備份裡的記憶**（和以前一樣，畫面照實寫）。勾選「一併清除備份裡的記憶」並完成第二段確認後（只給非代打的人類 admin 重輸密碼，路由與協調器各確認一次），重置完全成功時才逐份清除：記憶體副本刪列再 `VACUUM INTO`、獨立驗證（非目標列多重集合、zip 依常數版面重算、不看分類器與對照表）後原子取代；拿掉目標的 Qdrant collection 與 `meta.json` 項目；線上庫 VACUUM 並核對磁碟上沒有目標的 collection 資料夾；事實庫每條連線開 `secure_delete`。任何一步失敗原檔不動、逐檔回報；每一種結局都有一行稽核（不帶內容與路徑、檔名 repr）；清除進行中擋還原與重置，還原中擋任何重置。保證的是**記憶庫檔與備份檔裡讀不到**，不是硬碟層的鑑識抹除。殘留：快照裡的對話、活動時間軸、統計、任務、產出、長期記憶、舊版 `facts.jsonl`、舊前綴 ID 寫的記憶、不在清單上的備份、已下載的備份都不清；本功能上線前命令列做的舊快照可能留有「空閒頁 0、又找不到 ID 位元組」的溢出頁殘片；快照目錄本身是連結時清單看不到、清除記失敗。回歸測試 `tests/unit/test_memory_scrub_*.py`、`tests/unit/test_snapshot_listing.py`、`tests/unit/test_resource_manager_archive.py` | ADR-0270 |
| 向量 collection 撞名（MEDIUM） | collection 名稱把非英數字元換成底線，`a-b` 與 `a_b` 共用一個 collection；不分大小寫的檔案系統上只差大小寫的 ID 也落到同一個資料夾。一般重置會刪掉整個共用 collection（連別人的向量一起），刪除靈魂前的檢查會被別人的向量擋住 | 撞名判定 `memory_collection_guard`（`names_fold_equal`：相等、casefold、upper 任一相同；已知 ID＝靈魂、自訂模型、registry、事實庫四個來源，registry 讀不到就拒絕）。撞名時一般重置只刪目標自己的點、殘留只數不屬於別人的點，判定出錯絕不退回整個刪除；刪除前檢查同一套判斷；勾選清除時直接拒絕。建立靈魂、建立與改名自訂模型時拒絕撞名的 ID（409 `AGENT_ID_COLLECTION_COLLISION`，改名時舊 ID 的記憶照算），讀不到事實庫回 503 `AGENT_ID_CHECK_FAILED`。不改命名。回歸測試 `tests/unit/test_memory_collection_collision_security.py` | ADR-0270 |
| 代理人指令與 Touka 同權限（HIGH） | 終端（`execute_command`／`bash`）、互審驗證指令、演化的建 venv／pip／本機驗證都和 Touka 用同一個帳號、同一個容器執行：讀得到 `.env`（`/app/host_root`）、PID 1 的環境、設定、原始碼與整個 data（含其他代理人與靈魂），也改得到 Touka 的程式；ADR-0254 只拿掉了子程序環境變數裡的金鑰 | spawn 前才經 runner 改由 Landlock 啟動器執行（`sandbox_kernel/launcher.py`，只用標準函式庫、`python -I -S`；容器內只從映像裡唯讀的 `TOUKA_SANDBOX_KERNEL_DIR` 載入，和原始碼雜湊不同就不用）。讀寫只給自己的資料夾、可授權的專案根與隔離暫存區；data（自己的資料夾等可給根目錄除外）、設定、原始碼、`backups`、`.env`、`host_root`、kernel 與暫存區根永不授權，Touka 目錄底下只有使用者自建的頂層資料夾能當專案（往上查到鏡像根、往下掃 3 層，不跟連結、名稱不分大小寫）；專案根只來自 session，不讀模型參數；所有 spawn `close_fds=True`，spec 經 pipe 傳、spawn 後關掉。範圍補充：MCP 伺服器與創建試跑已由 C2-3 接線；IDE 終端、Dispatch `auto_invoke` 仍不隔離；pin 模式在 9p 上的限制見 ADR；Landlock 不擋 chmod／chown／utime／setxattr，隔離內和 Touka 同 uid，走得到路徑就改得到任何同 uid 檔案（含設定與別的代理人資料）的權限位元（DoS），C2-2 的執行器仍是同一個 uid，代理人工作區改由自癒補回（見下）；`/proc/*/cmdline` 跨代理人讀得到（不要把 token 放在 MCP 的 args）；`config/skills` 所有代理人都讀得到。回歸測試 `test_isolation_profiles_security.py`、`test_isolation_project_scan_security.py`、`test_project_root_single_source_security.py`、`test_sandbox_fd_hygiene_security.py`、`test_evolution_isolation_security.py`，Linux 真核心 `tests/integration/test_isolation_linux.py` | ADR-0272 |
| 代理人指令連得到 Touka 內部與 Docker 遠端控制（HIGH） | 代理人指令連得到 Touka 自己的 8000／8082／8083／3001 與 Docker 遠端控制埠 2375／2376（有開的話），也能對 Touka 行程送信號 | 啟動器最後套網路層，擋 TCP 連到這些埠、設定改過的對外埠與 SearXNG 的埠（ABI≥4 才擋得住）；ABI≥6 另外隔開信號與抽象 unix socket；讀不到 `/proc/1` 與父行程的 environ。殘留：看的是埠號，代理人自己起在這些埠的服務自己也連不上；不擋 UDP，主機其他埠與區網照常（決定 3）。回歸測試 `test_isolation_profiles_security.py`（埠集合），真核心連線與信號在 `tests/integration/test_isolation_linux.py` | ADR-0272 |
| 沒有隔離時仍自動執行（HIGH） | 隔離不可用時（原生 Windows、舊映像、核心太舊、暫存區沒設）代理人指令在 Auto 經審查員、在 YOLO 直接以 Touka 的權限執行 | 要隔離的動作在層級 `none`（缺值、看不懂也算）時，Auto、YOLO 都只有人能核准、無人在場拒絕（程式常數，`AuthPoliciesConfig.evaluate` 最後判斷；DENY 不放寬、底線理由保留）；拿不到 runner 就不執行；沒接上 runner 的工具（`create_mcp`、`scaffold_mcp` 現已接線，見「創建試跑隔離」）與判定出錯一律當 `none`。回歸測試 `test_isolation_policy_security.py`、`test_isolation_unavailable_fail_closed_security.py` | ADR-0272 |
| YOLO 無人在場執行高風險 MCP（MEDIUM） | YOLO 下心跳、SNS、子代理、派工等無人在場的執行，dangerous 的 MCP 工具直接執行 | `human_present` 不是 `True` 時改 HUMAN_ONLY（＝拒絕）；`human_present` 由 executor 依 ctx 判斷，模型參數改不動；有人在場照舊；`tool_risk` 標成 safe／read_only 的工具不受影響。回歸測試 `test_yolo_headless_mcp_security.py` | ADR-0272 |
| 審批卡與審查員的隔離標示不實（HIGH，對抗式第 2 輪） | `create_mcp`、`scaffold_mcp` 當時不經 runner（現已接線，見「創建試跑隔離」），卡片卻照本機 Landlock 寫「隔離降級」、核准送回 `landlock`，實際以 Touka 的權限執行；不經 runner 的工具（含所有 MCP 工具）交給審查員的層級是 `landlock`；和隔離動作同名的 MCP 工具會進隔離判定與同意帳本；同一個呼叫重新記錄時保留舊同意 | 卡片依工具判斷（`ISOLATION_UNWIRED_TOOLS`）一律 `fallback: direct`、features 空，不看帳本與原因，帳本作廢或過期時核准不執行；審查員的層級由 `reviewer_level` 給，只有經 runner 的內建工具給政策層級，其餘 `none`（決策表不變）；隔離判定與帳本只看內建工具；重新記錄清掉同意。`kernel_outdated` 或讀不到 kernel 時，`/opt` 的舊啟動器會拒絕新的 spec 鍵，卡片也一律寫「未隔離」（`fallback: direct`），不再寫核准後必定執行不了的「隔離降級」。回歸測試 `test_isolation_unavailable_fail_closed_security.py`、`test_isolation_policy_security.py`、`test_unisolated_consent_security.py`、`test_isolation_status.py` | ADR-0272 |
| 專案根經連結改寫、資料根認不出（HIGH，對抗式第 2 輪） | 可給根目錄是整個 `personal_drive` 與共用的 `docgen_output`，專案根先 resolve 再授權：代理人把自己資料夾裡的專案換成指向別的代理人資料夾的符號連結（或 junction），下一條指令就拿到對方資料夾的讀寫；全新的資料根還沒有 `legacy/` 時認不出，從工作區的另一個路徑走到真正的 data 會被授權 | G 只給呼叫者自己的 `personal_drive/<id>`（依已驗證身分，`docgen_output` 不給）；專案根任何一段是符號連結或 junction 就 `protected_location`；資料根改成 `soul`、`personal_drive`、`ui_sessions.db`（啟動一定會建）任一個就算。殘留：會多擋、部署資料夾改名後認不出，見 ADR。回歸測試 `test_isolation_profiles_security.py`、`test_isolation_project_scan_security.py`，真核心 `test_isolation_linux.py` | ADR-0272 |
| 封鎖埠可被搶占或繞過（HIGH，對抗式第 2 輪） | 網路規則只處理 connect：代理人可以 bind Touka 的埠（在 Dispatch 或 proxy 重啟的空檔搶 8083、8000，收走 mission token）；TCP Fast Open 與 MPTCP 的連線可能不經 Landlock 的 TCP 規則 | 同一份規則集同時擋 bind 與 connect，自測多一項 bind 要 EACCES；三份 compose 的 proxy 設 `net.ipv4.tcp_fastopen: 0`；自測在 ABI≥4 時只讀兩個 sysctl，Fast Open 開著（或讀不到）、MPTCP 開著時層級是 `none`（`net_tcp_fastopen`／`net_mptcp`，fail-closed：Auto／YOLO 只有人能核准、無人在場拒絕）；自測照樣跑完檔案與一般 TCP 的檢查，本機 Landlock 保留檔案隔離（比照 ABI 3：features 不含 `tcp`，核准後是「隔離降級」，封鎖埠的規則照樣套用），不會因此變成「未隔離」。Fast Open 與 MPTCP 沒有實測繞過，直接當作能繞過來防。殘留：有 MPTCP 的核心要在 compose 覆寫加 `net.mptcp.enabled: 0`（原生 Linux 改主機的 sysctl）；proxy 改成 `network_mode: host` 或核心早於 4.12 時帶 `sysctls` 的 compose 起不來；AF_SMC 沒處理（一般 Linux 主機建議用 modprobe 設定封鎖 `smc` 模組，見 README_QUICKSTART）；封鎖埠清單不含 Touka 當客戶端去連的 localhost 上游埠，C2-2 已修（見下）。回歸測試 `test_landlock_kernel_pure.py`、`test_sandbox_state_compose.py`、`test_isolation_status.py`，真核心 `test_isolation_linux.py` | ADR-0272 |
| 隔離判定與自測的韌性（MEDIUM，對抗式第 2 輪） | 背景重探遇到一次例外就永久停止（之後一直 `none`）；上次被打斷的自測資料夾讓下一次開機必定撞名；取消時自測的啟動器沒被殺；指令印出任何格式合法的代碼都能觸發自測；spawn 端在 PDEATHSIG 生效前結束時指令變成孤兒；子行程繼承 proxy 的 stdin（原生 Linux 是 TTY 時可 TIOCSTI 注入）；shell 的 `exec 12>檔` 蓋掉 pin | loop 每輪包 try、出錯照 30 秒繼續，讀不到 kernel 判 `isolation_check_failed`；自測資料夾與 fixture 改隨機名稱、自測前清掉殘留（不跟連結）；取消時先殺掉並等自測的啟動器；只認 `FAILURE_CODES`、不分原因 60 秒最多重探一次；spec 帶 `parent_pid`，啟動器在 PDEATHSIG 之後比對，不符就 `process_setup`；所有 spawn 的 stdin 一律 DEVNULL；pin 搬到 fd 100 以上。回歸測試 `test_isolation_selfcheck_security.py`、`test_isolation_status.py`、`test_sandbox_runner_contract.py`，真核心 `test_isolation_linux.py` | ADR-0272 |
| 代理人指令在 Touka 主容器內執行（HIGH，C2-2） | C2-1 的 Landlock 在 proxy 容器內：指令和 Touka 同容器、同帳號，看得到 proxy 的行程，走得到 `.env`、data 根、soul、config 的路徑（讀寫被 Landlock 擋，但改得到權限位元） | 指令移到另一個容器 `touka-executor`（同映像、唯讀 rootfs、`cap_drop: ALL`、`no-new-privileges`、不帶 `env_file`、沒有對外埠，只掛 `personal_drive`、`mcp_servers`、唯讀 skills、ipc 與自己的 state，只接 `touka-exec-net`）；proxy 只跑本機 relay，指令在 START 裡經 unix socket 交給執行器。控制通道權杖每次啟動換新、只從 ipc 檔讀（argv、環境變數、log 都沒有）；accept 先查 `SO_PEERCRED`（同 pid namespace 的連線直接關）、HELLO 2 秒、連線與未驗證上限；START 全部 fail-closed（讀寫只有自己的目標與 state、env 精確名稱允許清單、封鎖埠包含關係、`parent_pid` 由伺服器改寫）；EXIT 前斷線就殺掉整個行程群組，subreaper 收孤兒。判 `executor` 要 READY 的版本、kernel、伺服器程式與封鎖埠雜湊、roots、自測、ABI 全部相符，不符就 `none`（要人核准、不退回 Landlock）；`GET /isolation` 只露層級與原因代碼。殘留：綁專案的對話與 `custom/<id>` 的代理人仍在 proxy 本機 Landlock（要人核准）；ABI 3～5 時代理人能讓執行器伺服器停掉；同 uid 的 ipc 可被改權限（fail-closed）。回歸測試 `test_executor_server.py`、`test_executor_client.py`、`test_executor_runner_security.py`、`test_executor_compose_security.py`、`test_executor_server_imports.py`、`test_isolation_status_endpoint_security.py`，真核心 `test_isolation_linux.py`，端到端 `tests/docker/isolation.compose.yml` | ADR-0272 |
| 封鎖埠不含本機上游埠、超過上限截斷（HIGH，C2-2） | B 只有固定埠與設定改過的埠：Touka 去連的本機模型閘道（LiteLLM、Ollama 等）隔離內連得到也佔得到（花用 API 額度、外送資料、攔下 Touka 送出的 Bearer）；B 超過 64 個時排序後截斷，丟掉高號的埠 | B 由 monitor 算：核心 B 加上 Settings 的上游 URL、`connections.json` 全部條目、路由快照（`ModelManager.route_endpoints()`）、MCP registry 全部條目裡非公網主機的埠，行程存活期間只增不減；新增連線（存檔、快照匯入、啟動補檔、系統還原）立刻進 B；上限 1,024，超過不截斷、判 `none`／`block_ports_overflow`；`connections.json` 還沒讀成功或讀不到（任何一條 `url` 空白也算）判 `none`／`block_ports_incomplete`（兩者核准後仍保留檔案隔離，只擋核心 B 或已知的部分）；讀檔只取 `url`，log、狀態與 `GET /isolation` 都不帶金鑰（只記例外型別名稱）。殘留：80／443／53 不擋；非公網只看字串、不查 DNS（IP、`localhost`、單段名稱與 `.localhost`／`.internal`／`.local`／`.home.arpa` 結尾才算），`nas.lan` 這類區網網域名的上游埠不擋；拿掉的連線要重新啟動才解除；手動改檔最多慢約 10 秒。回歸測試 `test_isolation_monitor_block_ports_security.py`、`test_isolation_block_ports_security.py`、`test_model_route_isolation.py`、`test_settings_snapshot.py` | ADR-0272 |
| 啟動器信任根與失敗代碼可被指令影響（MEDIUM，C2-2） | 啟動器用 `sys.executable`（appuser 擁有的 venv），核准過一次的未隔離指令可以換掉它；失敗代碼從合併輸出解析，指令自己印出合法代碼就能觸發重探；網路設定只在自測時讀；開機自測用黑名單過濾的環境 | `trusted_interpreter()`：`sys._base_executable` 的實體路徑，容器裡整條擁有者鏈要 root、群組與其他人不可寫，不符判 `interpreter_untrusted`；失敗代碼只認獨立的 `--status-fd`（一拿到就 CLOEXEC）；`net_strict` 時每次啟動讀 Fast Open／MPTCP 設定、不安全就拒絕；開機自測用空環境，隔離邊界禁用 `child_python_env`／`get_full_env`／`get_clean_env`。殘留：原生 Linux 沒有信任根。回歸測試 `test_landlock_kernel_pure.py`、`test_relay.py`、`test_isolation_selfcheck_security.py`、`test_sandbox_runner_contract.py`、`test_isolation_boundary_no_full_env.py`，真核心 `test_isolation_linux.py` | ADR-0272 |
| 代理人鎖住工作區的權限（MEDIUM，可用性，C2-2） | Landlock 不擋 chmod：同 uid 的指令能把代理人資料夾、`mcp_servers` 或暫存區改成 000，Touka 的檔案動詞就讀不到 | ResourceManager 碰檔案的方法遇到 Linux 的 EACCES（帶 filename）時，只在白名單（代理人工作區、`managed/<skill>`、`custom/<id>/drive`、暫存區與幾個掛載根）內補回自己擁有的 inode 的擁有者位元（不跟連結、不修多連結檔、拿掉 setid），再依方法決定是否重試一次；受保護路徑與 Touka 自己的狀態一律不修，原例外物件原樣往上丟；有頻率限制（用完標 `permission_relock`）；定期修掛載根；執行器在啟動時與每 5 秒補 ipc 與 state 的擁有者位元，並拿掉這些私有 inode 的群組與其他人位元（`repair_private`；只修自己擁有、不是連結的），代理人把它們改成 777 或 000 不會讓執行器重啟後不服務。殘留：Touka 自己的狀態被鎖不會自動修回（要 `touka-init`），反覆重鎖會間歇失敗，見 ADR。回歸測試 `test_permission_repair_security.py`、`test_owner_repair_pure.py`、`test_resource_manager_permission_repair.py`，真核心 `test_isolation_linux.py` | ADR-0272 |
| 設定檔讀不到時放寬（MEDIUM，C2-2） | `auth_policies.json` 啟動時讀不到退回預設、黑名單是空的，YOLO 下黑名單擋的指令直接放行；`autonomy.json` 讀不到退回「不限輪數、總量上限關閉」；MCP 設定讀不到時安裝或建立以空設定整份寫回（刪掉其他伺服器、重新啟用停用的、id 檢查失效）；設定資料夾列不出來時啟動健檢直接通過 | auth_policies 啟動讀不到改走「政策未載入一律拒絕」（只能聊天）；autonomy 讀不到每一項取最嚴、停止自主執行；兩者 `/health` degraded，`system_notices` 給畫面提示；MCP 寫入端讀不到丟 `PERSISTENCE_ERROR`、檔案不變；健檢列不出設定資料夾就中止啟動。殘留：修好權限要重新啟動；壞 JSON 不在範圍；autonomy 讀不到時在安全設定頁按存檔，會用暫代的最嚴值覆寫原檔並清掉提示（只會更嚴，但原因從畫面上消失）。回歸測試 `test_config_unreadable_fail_closed_security.py`、`test_health_system_notices.py` | ADR-0272 |
| MCP 連線途中失效或從別的 task 關閉會取消建立者（MEDIUM，可用性） | Touka 在建立連線的 task（lifespan、聊天請求、restart／存設定／Hub 安裝請求、工具呼叫）裡進入 SDK 的 Client 與 transport 後一直不退出。遠端 MCP 伺服器在呼叫途中斷線、逾時或回 3xx（dep1 的轉址 hook 擋下），或從別的 task restart、重載、重加這條連線，anyio 都把取消送回建立者，並遞迴殺掉它之後建立的連線：lifespan 被取消後，所有 MCP 連線、Dispatch 監督與背景任務停擺，畫面看起來仍正常，要重開容器才恢復 | 每條連線一個專屬 owner task（`protocols/mcp/owner.py`），連線的進入與退出都只在 owner 內：傳輸出事只結束那一條、記錯誤並停訂閱，不取消呼叫端、不自己重連（仍要手動 restart）；關閉期限 7 秒，到期只取消 owner 自己的 anyio scope，SDK 的 stdio 收尾照常殺行程樹；放進 pool 收斂成 `_install_handle`（先換再關；被換掉的舊連線一定會在期限內關閉（SDK 收尾會殺行程樹））；關機並行關、總期限 7＋1 秒。殘留：stdio 伺服器自己結束時不即時通知（下次呼叫才記錯誤）；transport 子 task 仍帶 workload bootstrap 票（既有，啟用 workload OAuth 前必修）；Proxy 被強殺時，原生 Linux 仍會留下 stdio 子行程（Docker 內隨 PID namespace 收掉；life1 之前就有，另由隔離的 transport 工作處理）；只在 Windows 實測。回歸測試 `tests/unit/test_mcp_connection_isolation_security.py`、`tests/unit/test_mcp_midflight_transport_failure.py`（dep1 的三個 xfail 轉綠） | ADR-0273 |
| 無痕對話讀寫得到舊對話庫（MEDIUM，加嚴） | 無痕不列 `memory_tools`，但檔案動詞 `read／list／find／grep` 與寫入家族的 `scope` 在無痕仍有 `legacy`，唯讀類在 Manual 直接放行，無痕對話讀得到 `legacy/<agent>/` 的原始檔、也寫得進去（寫入會把無痕內容存下，edit 也能拿來反推舊內容）；舊的 `vault_tools` shim 在九個動詞都列出時依 ADR-0269 後繼規則也算列出，同樣走得到 | 無痕時 ToolLayer 改列拿掉 `legacy` 的檔案動詞 schema（共用 schema 不動）；硬叫時九個動詞的入口與 Proxy `vault_tools` 橋（動詞與 shim 共用）都回 `permission_denied`（`denied_scope="legacy"`、`reason="incognito"`），讀取與寫入家族都擋，記憶引擎不被呼叫；判斷是純函式 `utils/auth_mode.incognito_hides_vault`。測試 `tests/unit/test_incognito_legacy_scope_security.py`（先寫紅燈） | ADR-0274 |
| MCP 錯誤訊息遮罩弄壞網址（LOW，可讀性；禁令 23） | 通用路徑規則把 `http://` 的 `p:/` 當磁碟代號（`http://localhost:8000` → `htt<path>`），Unix 規則也吃掉網址路徑，MCP 頁與 log 的連線錯誤讀不出是哪台伺服器 | 遮罩搬到 `utils/mcp_secrets.py` 的 `sanitize_diagnostic`。網址先切出來（結尾同舊規則：空白或引號），http(s) 只顯示合法主機、埠與白名單路徑段（小寫英數與 `._~-`、15 字內、8 字以上不含數字、不是本機根目錄名），第一個不符的段或 `?`、`#` 之後整段 `<redacted>`；帳密、主機不合法、截斷切在網址中間都整段遮。`file:` 的路徑就是本機路徑、其他 scheme 語意不明，一律整段遮。網址以外照舊跑 UNC／Win／Unix，最後整串照舊跑 secret 規則，env 精確遮罩不變。緊貼網址的單段本機路徑補哨兵斜線再遮，維持舊規則借網址斜線遮住的效果。殘留：第一個不符段之前的短小寫段（7 字內，或 15 字內不含數字）會顯示，原本整段被 Unix 規則順帶遮掉；遠端設定網址的各段沒有加進精確遮罩（要另從設定的 `url` 拆段，這次不做）。`test_mcp_error_url_sanitize_security.py` | — |
| 模型帶超長標頭參數讓整台 MCP 熔斷（MEDIUM，可用性） | dep1 只把清單核對的拒絕移出斷路器；模型給的參數放進標頭後超過上限（單值 2048、總和 8192 bytes）仍當上游故障：寫健康頁、計入斷路器、回 `upstream_error`，同一工具錯 3 次整台伺服器停 30 秒 | 改丟 `McpToolArgumentRefusal`，回 `validation_error`（`reason=mcp_header_argument_invalid`；點名標頭、不含參數值；建議提醒非 ASCII 會 base64）。呼叫前的拒絕（清單、參數）共用 `McpToolCallRefusal`，對斷路器中立（`BreakerNeutralError`：不記失敗也不記成功，dep1 的清單拒絕也一樣）；原本記成功會讓穿插的拒絕把真的失敗計數歸零、把半開的斷路器關回去。未處理：伺服器回 JSON-RPC `-32602` 或 HTTP 413 仍計入斷路器。`test_mcp_call_time_catalog_security.py` | ADR-0203 |

### 2026-05-18 第一～二輪審計（C1–N12）

以下弱點已於 commit `7c35f7e` 修復。

| ID | 元件 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **C1** | `ToukaProxy/src/core/security.py` | 硬編碼 JWT 預設密鑰 | 🔴 Critical | 移除公開已知預設值；未設定時自動生成隨機密鑰並記錄警告 |
| **C2** | `ToukaProxy/src/services/auth_service.py` | 預設管理員密碼 | 🔴 Critical | 將 `"admin_password_change_me"` 改為 `secrets.token_urlsafe(16)` 隨機生成 |
| **C3** | `ToukaProxy/src/routers/proxy.py` | Header 注入身份繞過 | 🔴 Critical | 移除 `X-Agent-ID` Header fallback；未驗證請求固定為 `agent_id="Guest"` |
| **C4** | `ToukaProxy/src/routers/editor.py` | 路徑穿越（Path Traversal） | 🔴 Critical | 將 `startswith()` 字串比對改為 `Path.is_relative_to()` 正確邊界檢查 |
| **C5** | `ToukaProxy/src/tools/terminal.py` | Shell 指令注入 | 🔴 Critical | 偵測鏈式 metachar（`; \| && $(...)`）；SafeAuto 下自動升級為 CONFIRM |
| **C6** | `ToukaProxy/src/tools/builtin/evolution.py` | 演化沙箱程式碼注入 | 🔴 Critical | 提取 `_build_jail_code()`；`tool_name` 改用 `json.dumps()` 轉義 |
| **C7** | `ToukaProxy/src/services/sns_gateway.py` | Webhook 無驗簽框架 | 🔴 Critical | 新增 `SNSIncomingEvent.is_verified` 欄位與 `_warn_if_unverified()` 警告。2026-11-19（ADR-0324）：Discord（gateway）與 Telegram（long polling）是用 bot token 建立、平台驗證過的連線，建事件時標 `is_verified=True`；測試要求每個 `SNSIncomingEvent(...)` 字面寫出 `is_verified=`。之後加 webhook 型 adapter 必須驗簽才可設 True |
| **C8** | `ToukaProxy/src/routers/terminal.py` | 終端機審核端點無驗證 | 🔴 Critical | `approve` / `reject` 端點加入 `Depends(get_verified_identity)` 與角色檢查（2026-11-24 收緊成只收人類管理員本人，見外部審查第 12 項） |
| **C9** | `ToukaHeartbeat/awaken.py` | 排程端點無驗證 | 🔴 Critical | `GET/POST/DELETE /v1/schedules` 加入 `verify_schedule_token()` Bearer Token 驗證 |
| **H1** | `ToukaProxy/src/routers/auth.py` | Cookie 缺 Secure 旗標 | 🟠 High | 新增 `SECURE_COOKIES` 設定；生產環境啟用 HttpOnly + Secure；抽出 `_set_refresh_cookie()` SSOT helper |
| **H2** | `ToukaProxy/src/routers/auth.py` | 認證端點無速率限制 | 🟠 High | 新增 `RateLimiter`（IP 滑動視窗）；`/auth/login` 失敗計數，超限回 429；成功後重置 |
| **H3** | `ToukaMemory/src/memory_server/services/manager.py` | 記憶體內容注入 | 🟠 High | 新增 `content_guard.py` `sanitize_memory_content()`；偵測 8 種 Prompt Injection 模式；超長內容截斷 |
| **H4** | `ToukaProxy/src/services/evolution_security.py` | 沙箱環境變數洩漏 | 🟠 High | 擴充黑名單加入 `PYTHON_*`/`LD_*`/`DYLD_*` 等模式；顯式移除 7 個已知危險變數 |
| **H5** | `ToukaProxy/src/config.py` | Heartbeat Token 硬編碼 | 🟠 High | 移除公開預設值 `"touka_heartbeat_secret_2026"`；預設改為空字串 |
| **H6** | `ToukaProxy/src/services/auth_service.py` | Refresh Token 無輪換 | 🟠 High | `refresh_access_token()` 改為同時簽發新 refresh token；`/auth/refresh` 端點設置新 cookie |
| **M1** | `ToukaProxy/src/routers/terminal.py` | CSRF 無防護 | 🟡 Medium | 新增 `csrf_guard.py` `verify_origin()`；approve/reject 端點驗證 `Origin` 標頭，跨域回 403 |
| **M2** | `ToukaProxy/src/routers/terminal.py` | 審核佇列無上限 | 🟡 Medium | 新增 `MAX_PENDING_APPROVALS = 50`；`request_approval()` 在佇列滿時立即返回，防 OOM |
| **M3** | `ToukaProxy/src/services/sns_gateway.py` | ReDoS 風險 | 🟡 Medium | `_ALIAS_PATTERN` 量詞 `+` → `{1,50}`；新增 `_guard_content_length()`（10K 字元上限） |
| **M4** | `ToukaProxy/src/routers/mcp.py` | MCP Config 反序列化未驗證 | 🟡 Medium | `MCPServerItem.command` 加入 `@field_validator` 拒絕 shell metachar；GET 端點透過 Pydantic 驗證 |
| **M5** | `ToukaChat/src/lib/connections.ts` | 前端 Header 注入 | 🟡 Medium | 新增 `sanitizeHeaderValue()` 函式；剝除 `\r \n \x00` 後才設定 `X-Touka-Soul-ID` |
| **M6** | `ToukaHeartbeat/storage_service.py` | Heartbeat Token 明文儲存 | 🟡 Medium | `StorageService._initial_config()` 首次啟動時生成隨機 token 並持久化；重啟後復用 |
| **H5-残留** | `ToukaHeartbeat/config.py`、`routers/heartbeat.py` | Heartbeat Token 殘留硬編碼 | 🟠 High | 兩處殘留 `"touka_heartbeat_secret_2026"` 補修：config.py 預設改 `""`；heartbeat.py 移除 `or` fallback 並加入空 token 早回 |
| **N1/N2** | `ToukaProxy/src/routers/connections.py` | `/ui/connections` 端點無驗證 | 🔴 Critical | 全端點（GET/POST/status）加入 `_require_connections_role()` dependency；`/status` 回傳消毒後結果防憑證外洩 |
| **N3** | `ToukaProxy/src/routers/mcp.py` | MCP Hub Install 無驗證 | 🔴 Critical | `POST /mcp/hub/install` 加入 `Depends(get_verified_identity)` + Owner/admin 角色檢查 |
| **N4** | `ToukaProxy/src/services/auth_service.py` | users.json TOCTOU 競爭條件 | 🟠 High | 新增 `_users_file_lock: threading.Lock`；抽出 `_atomic_users_write(mutate_fn)` 原語；5 個 read-modify-write 方法全部採用原子 pattern |
| **N5** | `ToukaProxy/src/routers/terminal.py` | 終端機審核佇列競爭條件 | 🟠 High | 新增 `_approval_lock: asyncio.Lock`；`approve_command`、`reject_command`、`request_approval` 的狀態修改在鎖內執行 |
| **N6** | `ToukaProxy/src/routers/mcp.py` | NPM Package SSRF | 🟠 High | 新增 `_validate_npm_package_name()` 嚴格正則驗證；`fetch_npm_downloads()` 驗證失敗直接回 0 不發 HTTP；加入 `follow_redirects=False` |
| **N7/N9** | `ToukaProxy/src/services/models/manager.py` | 連線錯誤憑證洩漏 | 🟡 Medium | 新增 `_sanitize_connection_error()` 消毒函式；存入 `_connection_errors` 前呼叫，消除 Bearer/API key 模式 |
| **N8** | `ToukaProxy/src/services/models/fetcher.py` | HTTP follow_redirects=True 允許 SSRF | 🟡 Medium | 改為 `follow_redirects=False`；合法 API 端點不需要重定向 |
| **N10** | `ToukaProxy/src/routers/ui_sessions.py` | Project IDOR | 🟡 Medium | `GET /ui/projects/{id}/overview` 加入 `Depends(get_verified_identity)` + Owner/admin 角色檢查 |
| **N11** | `ToukaProxy/src/services/user_service.py` | user_service TOCTOU 競爭條件 | 🟡 Medium | `delete_user()` 和 `_update_user_in_list()` 改用 `_atomic_users_write(mutate_fn)` 透過鎖定原語操作 |
| **N12** | `ToukaProxy/src/utils/async_db.py` | 動態 SQL placeholder 組裝 | 🟢 Low | `get_home_session_id()` 將 `f"IN ({placeholders})"` 改為固定字面量 `IN (?, ?)`（`possible_ids` 永遠為 2 個元素）|

> 共修復 **33** 項：11 Critical + 10 High + 11 Medium + 1 Low。

### 2026-05-21 第三輪審計（P1–P34）

| ID | 元件 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **P1** | `ToukaProxy/src/main.py:235` | 路徑穿越（Sovereign Output） | 🔴 Critical | `str(...).startswith()` → `Path.is_relative_to()`；與 `routers/editor.py` 保持一致 |
| **P2** | `ToukaChat/src/components/artifacts/ArtifactView.tsx` | Mermaid XSS | 🔴 Critical | `securityLevel:'strict'`；`dangerouslySetInnerHTML` 改為 `DOMPurify.sanitize(svg, { USE_PROFILES: { svg: true, svgFilters: true } })`；`dompurify ^3.4.5` 安裝 |
| **P3** | `ToukaProxy/src/routers/terminal.py` | `/terminal/stream` SSE 無認證 | 🔴 Critical | 加入 `Depends(get_verified_identity)`；從 `endpoint_auth_allowlist.py` 移除（2026-11-24 收緊成只給人類管理員本人，見外部審查第 12 項） |
| **P4** | `ToukaChat/src/lib/connections.ts` | Access Token 存 localStorage | 🔴 Critical | 移除所有 `touka_auth_token` localStorage 操作；改為模組級 `let _accessToken: string \| null = null`；export `setAccessToken/getAccessToken/clearAccessToken`；`AuthContext.tsx` 同步使用 in-memory 函式 |
| **P5** | `ToukaProxy/src/utils/async_db.py` | `append_message_to_session` TOCTOU | 🔴 Critical | 模組級 `_session_locks: dict[str, asyncio.Lock]`；`append_message_to_session` 在鎖內執行 |
| **P6** | `ToukaProxy/src/routers/auth.py` | `/auth/register` 與 `/auth/refresh` 無速率限制 | 🟠 High | 新增 `register_rate_limiter` + `refresh_rate_limiter`（IP 滑動視窗，複用 `RateLimiter`） |
| **P7** | `ToukaProxy/src/services/identity_router.py` | localhost 可 assume 任意 Debugger | 🟠 High | LDH Debugger 分支加入 `owned_agents` 擁有權檢查；admin 免檢 |
| **P8** | `ToukaProxy/Dockerfile`、`ToukaHeartbeat/Dockerfile`、`ToukaChat/Dockerfile` | Docker 以 root 執行 | 🟠 High | 加入 `useradd appuser` + `chown -R appuser /app` + `USER appuser` |
| **P9** | `ToukaProxy/src/routers/connections.py` | `save_connections` 無鎖 | 🟠 High | 模組級 `_connections_lock = threading.Lock()`；POST handler 在鎖內執行 |
| **P10** | `ToukaChat/src/components/PlanTracker.tsx` | postMessage 無 origin 驗證 | 🟠 High | `handleMessage` 開頭加入 `if (event.origin !== window.location.origin) return;`；拒絕所有跨域 postMessage（ADR-0343 PR 4 拆掉 `PlanTracker`；任務清單只從串流事件與讀取入口來，不收視窗訊息） |
| **P11** | `ToukaProxy/src/main.py` | 無安全標頭 | 🟠 High | 新建 `SecurityHeadersMiddleware`；注入 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: strict-origin-when-cross-origin` |
| **P12** | `ToukaChat/src/components/artifacts/ArtifactView.tsx` | iframe CDN 無 SRI | 🟠 High | 移除 `srcdoc` 中的外部 CDN script（Tailwind runtime）；改為內聯最小化 CSS reset；artifact 預覽不需完整 Tailwind runtime |
| **P13** | `ToukaProxy/src/services/auth_service.py` | Refresh Token 輪換不廢止舊 token | 🟡 Medium | Refresh token 加入 `jti` claim（UUID）；`users.json` 新增 `refresh_token_jti` 欄位；舊 token 重用觸發全面撤銷；新 ErrorCode `AUTH_REFRESH_TOKEN_REUSE`（HTTP 401） |
| **P14** | `ToukaProxy/src/routers/debug.py` | Debugger 可執行任意工具 | 🟡 Medium | `/debug/execute` 對 Debugger 角色檢查 `permission_service.get_capabilities_by_id()` 的 `allowed_tools`；Owner/admin 免檢 |
| **P15** | `ToukaProxy/src/config.py` | `SECURE_COOKIES` 預設 False | 🟡 Medium | 預設改 `True`（生產安全）；`.env` 明確覆蓋 `SECURE_COOKIES=false`（開發 HTTP 用） |
| **P16** | `ToukaProxy/src/utils/path_security.py` | Vault 路徑不檢查 symlink | 🟡 Medium | 新建 `validate_no_symlink_escape(path, allowed_root)` — 透過 `Path.resolve()` 解析 symlink 後再做 `is_relative_to()` 邊界檢查 |
| **P17** | `ToukaProxy/src/adapters/gemini_to_openai.py:51` | `ast.literal_eval` 取代 `json.loads` | 🟡 Medium | 改用 `json.loads()`；移除 `import ast` |
| **P18** | `ToukaProxy/src/services/autonomy.py` | 配額讀寫無鎖 | 🟡 Medium | 模組級 `_autonomy_lock = threading.Lock()`；`check_quota` / `consume_quota` 抽出 `*_unlocked` 私有方法並在鎖內呼叫 |
| **P19** | `ToukaProxy/src/main.py` | 請求 Body 無大小限制 | 🟡 Medium | 新建 `RequestSizeLimitMiddleware`；讀取 `Content-Length`，超過 `MAX_REQUEST_BODY_BYTES`（預設 10MB）回 413；新 ErrorCode `REQUEST_TOO_LARGE` |
| **P20** | `ToukaProxy/requirements.txt`、`ToukaHeartbeat/requirements.txt` | 套件版本寬鬆 `>=` | 🟡 Medium | 改為 `~=`（compatible release）；每項固定至目前安裝版本（後由 ADR-0117 uv 單一鎖檔取代） |
| **P21** | `ToukaProxy/src/services/permission_service.py` | 配置熱重載競態 | 🟡 Medium | 模組級 `_config_reload_lock = threading.Lock()`；`_auto_reload_check()` 抽出 `_auto_reload_check_unlocked()` 並在鎖內呼叫 |
| **P22** | `ToukaProxy/src/routers/observability.py` | 觀測端點過多公開 | 🟡 Medium | `/logs`、`/logs/recent`、`/logs/proxy`、`/memory`、`/memory/list`、`/memory/health`、`/tools`、`/tools_stats`、`/system_logs` 全加 `Depends(get_verified_identity)`；從 allowlist 移除 5 條 |
| **P23** | `.env`、`.env.example` | 硬編碼 Heartbeat token | 🟡 Medium | `.env` 改 `HEARTBEAT_TOKEN=`（空值）；`.env.example` 改為 placeholder 說明 |
| **P24** | `ToukaProxy/src/services/identity_router.py` | LDH 自動發卡無速率限制 | 🟢 Low | 模組級 `_ldh_limiter = RateLimiter(max_attempts=30, window_sec=60)`；LDH 分支超限跳過發卡（仍回傳 identity） |
| **P25** | `ToukaProxy/src/services/user_service.py` | 刪除使用者不廢止 session | 🟢 Low | `delete_user()` 在刪除前設 `refresh_token_exp=0`、`refresh_token_jti=None`，立即讓 Cookie 失效 |
| **P26** | `ToukaProxy/src/routers/heartbeat.py:372` | Heartbeat owner 過期邊界競態 | 🟢 Low | `now_sec > exp` → `now_sec >= (exp + 30)`（30 秒容許時鐘偏差的 grace period） |
| **P27** | `ToukaProxy/src/routers/admin.py` | Admin 建立使用者無審計 | 🟢 Low | `create_user()` 與 `update_user()` 成功後以 `logger.warning("AUDIT: ...")` 記錄操作者、目標帳號與角色 |
| **P28** | `ToukaProxy/src/utils/async_db.py` | Session 無 TTL | 🟢 Low | ⚠️ **已撤回（ADR-0259，2026-10-15）**：原修補（本批 2026-05-21，`c8fdd646`）加了 `last_activity_at` 欄位與遷移、`cleanup_expired_sessions()`（lifespan 啟動呼叫）與 `SESSION_TTL_DAYS=90`，但截止值用秒算、`last_activity_at` 存毫秒，上線後從沒刪過任何列；修好單位等於每次啟動把 90 天沒寫入的非家對話整列刪掉、不轉存（非家對話不會被滑動視窗剪進舊對話庫，原文永久消失）。維護者決定正式拿掉：刪 `cleanup_expired_sessions()`、啟動呼叫與 `SESSION_TTL_DAYS`，對話不再自動刪除；`last_activity_at` 欄位、遷移與寫入保留（對話存檔合約仍在用）。刪除改由人類手動刪除或靈魂重置。 |
| **P29** | `ToukaProxy/src/routers/heartbeat.py:387` | DEBUG prefix 日誌洩漏驗證狀態 | 🟢 Low | `logger.info(f"DEBUG: Agent ... passed all checks.")` → `logger.debug("Heartbeat checks passed for %s", ...)` |
| **P30** | `ToukaProxy/src/services/auth_service.py` | Refresh Token Rotation 多 Tab 並發競態（Race Condition） | 🟠 High | `User` model 新增 `previous_refresh_jti` 與 `refresh_jti_rotated_at` 欄位；`_mutate_refresh` 三路徑判斷：(1) 正常輪換 (2) `previous_jti` 在 `AUTH_REFRESH_GRACE_PERIOD_SEC`（30 秒）內的並發請求 (3) 其他 JTI 不符觸發撤銷；`config.py` 新增常數 `AUTH_REFRESH_GRACE_PERIOD_SEC=30`（可環境變數覆蓋） |
| **P31** | `ToukaMemory/src/memory_server/services/mission_manager.py` | 自主任務狀態轉換缺乏有限狀態機約束 | 🟡 Medium | 實作自主任務狀態 FSM 轉換矩陣，防止跳過 `DOING` 步驟直接進入 `DONE` 的邏輯越軌行為，保證狀態流轉一致性 |
| **P32** | `ToukaMemory/src/memory_server/services/mission_manager.py` | FAILED 狀態的特權重置繞過 | 🟠 High | 限制只有具備 `can_supervise_dispatch` 特權標籤或管理員角色（Owner/Debugger/admin）的 Touka Agent 身分才能將狀態重設為 `TODO`，防外部 AI 代理人自我掩蓋失敗 |
| **P33** | `ToukaMemory/src/memory_server/models/mission.py` | 產出物欄位型別混用與覆蓋踩踏 | 🟡 Medium | 將單一產物 `artifact_ref` (str) 與多產物列表 `artifact_refs` (list[str]) 徹底解耦，各自獨立處理，防範互相覆蓋踩踏，並強化路徑穿越與絕對路徑防禦 |
| **P34** | `ToukaProxy/src/routers/observability.py`（`/ui/mission`） | `/ui/mission` API 回傳 model 觸發 500 崩潰 | 🟡 Medium | 將回傳值由 `MissionState` 實體改為 `mission.model_dump()` 字典，消除 FastAPI `ResponseValidationError` 導致的 500 崩潰問題 |

> 共修復 **34** 項：5 Critical + 10 High + 13 Medium + 6 Low。

### 2026-05-26 第四輪審計（D1–D6）

| ID | 元件 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **D1** | `ToukaDispatch/server.py` | 身分偽冒（Agent Identity Spoofing） | 🔴 Critical | 移除所有操作工具的 `agent_id` 參數；新增 `dispatch_handshake` 工具以 `DISPATCH_TOKEN` 換取短命 session token；所有 session 固定綁定 `DispatchAgent` 身分，呼叫方無法透過參數宣稱任意身分取得越權 |
| **D2** | `ToukaDispatch/server.py` | 路徑穿越（Path Traversal via agent_id） | 🔴 Critical | 同 D1 修復：`agent_id` 已從所有工具移除，不再進入路徑拼接（`Path(...) / "personal_drive" / agent_id / "missions"`），路徑穿越攻擊面完全消除 |
| **D3** | `ToukaDispatch/server.py` | MCP 呼叫參數洩漏（DISPATCH_TOKEN in tool params） | 🟠 High | ⚠️ 已由 ADR-0050 重新評估：D3 修復（移除 dispatch_token 參數）造成 D4 零認證缺陷，屬錯誤取捨，已撤回。DISPATCH_TOKEN 在 handshake 時透過參數傳遞，視為已知接受的輕量風險。 |
| **D4** | `ToukaDispatch/server.py` | dispatch_handshake 完全無認證（Auth Bypass） | 🔴 Critical | 恢復 `dispatch_token: str` 參數；新增 `_verify_dispatch_token(provided)` 使用 `secrets.compare_digest` 進行 timing-safe 驗證；空 token 或不符合立即拒絕。（ADR-0050）|
| **D5** | `ToukaDispatch/session_manager.py` | bearer 明文留在 session store／跨 transport 重播 | 🟠 High | bearer 明文不再作 dict key；store 改存 SHA-256 digest，驗證以 `secrets.compare_digest`，並把 session 綁 transport/audience/method。呼叫方自述名稱／版本不保存；跨 transport 使用一律拒絕。（ADR-0201） |
| **D6** | `ToukaDispatch/session_manager.py` | mission credential 重播與非原子 rotation | 🟠 High | mission token 在鎖內原子驗證＋消耗，第二次 handshake 拒絕；新 mission 於同一鎖內升 generation、清舊 credential、撤銷舊 external session。程序重啟不恢復 ephemeral credential。（ADR-0201） |

### Structural Security Improvements（非 CVE，架構層加固）

| 項目 | 說明 |
|------|------|
| **SecurityHeadersMiddleware** | 全域安全標頭注入（nosniff / DENY / referrer-policy）；所有 response 自動附加 |
| **RequestSizeLimitMiddleware** | 請求體大小守門員；超過 10MB 回 413；防止記憶體耗盡攻擊 |
| **uv workspace 單一鎖檔** | root＋各 member `pyproject.toml` 以 `~=`／`==` 宣告，單一 `uv.lock` 固定全圖與 artifact identity（ADR-0117） |
| **Docker non-root** | 三個服務容器（Proxy / Heartbeat / Chat）均加入 `USER appuser`，符合 CIS Docker 基準 |
| **jti Replay Detection** | Refresh token 輪換加入 jti 機制，每個裝置各記一個合法 jti；重用舊 token 立即撤銷全部裝置的 session 並設水位。別處登入不再讓偷到的卡失效（代價見 ADR-0334）；停權與解除停權也撤銷全部，登出只認現存那一處的卡（ADR-0334 修訂） |
| **Guard #22** (pip-audit) | 從 frozen 單一 lock 建立 repo 外 runtime＋build/test 兩 scope；invalid evidence、tool error 與無權威 severity fail-closed，缺 tool 不自動安裝；合法 skip row 保留名稱／原因並以 INCOMPLETE 停止，不放行未查核依賴（ADR-0222） |
| **Guard #23** (npm audit) | ToukaChat／ToukaIDE 各掃 runtime＋full graph；直接 Node＋npm-cli argv、public-registry lock（official registry＋SHA-512）與無憑證 child env，掃描途中 npm 來源被改即中止；invalid evidence／high／critical 阻斷，失敗時列出阻擋套件與 GHSA（ADR-0222、ADR-0282）；維護者核准、單一公告、最多 14 天、只限 full 範圍的例外另列 `excused`（ADR-0321） |
| **Guard #24** (Endpoint Auth Dependency Guard) | AST 掃描所有 FastAPI router 端點，強制每個非豁免端點必須帶有至少一個認證 Depends；grandfather 清單（52 個歷史技術債端點）全部補修完畢（ADR-0034） |
| **SOLID-SRP Heartbeat Token** | `/heartbeat/awaken` 的所有 JWT 驗證邏輯移入獨立的 `verify_heartbeat_token()` Depends 函式；`awaken_agent` body 不再包含任何 token 驗證邏輯 |
| **Guard #25 Native NPM Build Environment** | `scripts/guard_native_npm.py` 靜態掃描前端 `dependencies` 中的 native module（`KNOWN_NATIVE_MODULES` SSOT），驗證 Dockerfile 備妥 `python3 make g++` |
| **測試 fixture 身分匿名化** | 所有測試 fixture 移除真實 Agent ID；production code 中的硬編碼 Agent 名單全數移除（`soul_service.py`、`agent_detector.py`、`brain_persistence.py`） |
| **AGENT_TOKENS 匿名化** | 設計系統 token 鍵名由真實 Agent 名稱改為顏色主題名（Amber/Rose/Emerald），不暴露 Agent 身分 |

### 2026-05-30～06-09 架構安全設計（A1–A25）

A1–A3 依 ADR-0064（Token 隔離）、A4–A6 依 ADR-0067（自動召喚進程隔離）、A7–A8 依 ADR-0066（Skill URL 安裝與解壓）、A9–A13 依 ADR-0069（創建引擎）、A17–A20 為冒煙隔離與匿名化、A21–A25 依 ADR-0074／ADR-0079（策展技能目錄與 MCP 安裝）。

| 編號 | 位置 | 弱點/設計 | 等級 | 緩解措施 |
|------|------|-----------|------|----------|
| **A1** | `ToukaDispatch/session_manager.py` | 委派 Token 隔離 | 🔵 Architecture | `DISPATCH_TOKEN` 主金鑰永遠不離開 Touka 進程邊界；外部 AI 只接收一次性 `mission_token`。ADR-0201 再把它綁定 mission generation、首次 handshake 原子消耗，且 rotation 同時撤銷舊 credential 與 external session。 |
| **A2** | `ToukaDispatch/server.py` | 外部 Session 權限限制 | 🔵 Architecture | `DISPATCH_TOKEN` → internal session；`mission_token` → external session。外部 method allowlist 不含 `dispatch_initialize_mission`，並在每次 request 重驗，而非只信任握手時狀態。（ADR-0064、ADR-0201）|
| **A3** | `ToukaDispatch/server.py` | Board 完整性檢查 | 🔵 Architecture | external session 同時受 `bound_mission_id` 看板一致性與 manager generation 雙閘約束；mission 不符、已替換或跨 transport 使用皆拒絕。（ADR-0064、ADR-0201）|
| **A4** | `ToukaDispatch/server.py` `_build_child_env` | 環境變數隔離（whitelist） | 🔵 Architecture | 自動召喚外部 AI 時，子進程環境採 **whitelist 預設拒絕**：只保留執行必需的系統 env（PATH/SYSTEMROOT/...）+ 三個 DISPATCH_*。全域 `DISPATCH_TOKEN` 主金鑰與所有密鑰（含不帶關鍵字者）一律不傳；外部 AI 只收到一次性 mission_token |
| **A5** | `ToukaDispatch/server.py` `_invoke_external_ai` | 指令注入防護 | 🔵 Architecture | command 全來自 `config/dispatch_hooks.json` 白名單 JSON list，直傳 `subprocess.Popen` + **shell=False**，零字串拼接 → 零指令注入面。fire-and-forget + DEVNULL + close_fds。靜態測試禁 `shell=True` |
| **A6** | `ToukaDispatch/config/dispatch_hooks.json` | 召喚白名單竄改 | 🟠 Operational | 新增外部 AI executor 只改設定檔（CaC）。fail-closed：缺檔/壞檔/未列入 → 不召喚。**部署須限 Owner 寫**（Docker 唯讀層；本機限檔案權限），防竄改注入 command |
| **A7** | `ToukaProxy/src/services/skill_service.py` `install_skill_from_url` | Skill URL 安裝 SSRF | 🟠 High | 由 URL 安裝 `.skill` 僅允許 `ALLOWED_SKILL_DOMAINS` 白名單網域；`follow_redirects=False`；下載大小上限 20MiB。安裝以 `.bak` 原子覆寫 + `finally` 回滾，失敗不留半成品。端點限 Owner/admin |
| **A8** | `ToukaProxy/src/services/resource_manager.py` `extract_archive` | `.skill`/ZIP 解壓路徑穿越與 zip bomb | 🟠 High | 解壓前對每個 entry 以 `Path.resolve()` + `parents` 檢查，拒絕 `../` 路徑穿越與絕對路徑逃逸；zip bomb 防護：entry 數上限 2000、單檔/總解壓上限 50MiB |
| **A9** | `ToukaProxy/src/routers/creation.py` `_require_creation_role` | 創建端點權限提升 | 🔵 Architecture | `/v1/creation/{skill,mcp,scaffold}` 全端點限 Owner/admin；無 token→401 `AUTH_INVALID_TOKEN`、角色不符→403 `AUTH_PERMISSION_DENIED`。agent 對話工具入口同樣先 `_gate(identity)`；驗證/SMOKE 失敗回 200+errors（不洩漏堆疊、不報 500） |
| **A10** | `ToukaProxy/src/services/creation/scaffold.py` | Scaffold 程式碼生成注入 / 路徑穿越 | 🟠 High | 決定性 stub 生成（零 LLM）；識別字須 `isidentifier()` 且非關鍵字；自由文字僅以 `repr()` 轉義為字面值嵌入；型別限白名單；最終 `ast.parse()` 兜底；server 名正規化後須為**單段 slug**（`^[a-z0-9][a-z0-9_-]*$`），擋 `../` 逃逸 `config/mcp_servers/`；已存在或已註冊即拒（不覆寫） |
| **A11** | `ToukaProxy/src/services/creation/`（CreationEngine VALIDATE） | 既有產物被創建流程覆寫竄改 | 🔵 Architecture | CREATE 嚴禁覆寫既有 id——id 衝突於 VALIDATE 關卡擋下；只寫新產物，`data/soul\|custom\|personal_drive\|legacy\|vault` 完全不碰 |
| **A12** | `ToukaProxy/src/services/creation/smoke.py` | SMOKE 候選 server 看見 Touka 密鑰 | 🟠 High | 註冊前沙箱試跑以**淨環境**（`EvolutionPathGuard.get_clean_env()`）啟動候選 MCP server；`asyncio.wait_for` 逾時 + `async with` 保證拆除（重用 ADR-0033 演化沙箱）。2026-10-15 起（ADR-0254）試跑環境改用和正式安裝的 MCP 同一個白名單 `LAUNCH_ENV_ALLOWLIST`＋spec 宣告的 env，不再用 `get_clean_env()` |
| **A13** | `ToukaProxy/src/services/creation/model_judge.py` | LLM 評分意外付費 / 阻斷上線 | 🔵 Architecture | `ModelJudge` 採**雙閘預設關**：`TOUKA_EVAL_JUDGE_ENABLED` ＋ 呼叫時 `eval_scoring=True`，缺一即不計分、零付費呼叫；任何例外/解析失敗 fail-safe 回 0.0，EVAL 後置非阻斷 |
| **A17** | `tests/smoke/smoke_creation_engine.py` | 創建引擎冒煙測試污染配置 | 🟠 High | 測試前後經 `resource_manager` 清除臨時註冊的 MCP server 配置，防止污染 `server_config.json` 與高危測試 server 殘留 |
| **A18** | `docs/` 與 `tests/` | 歷史殘留硬編碼真實 ID 洩漏 | 🟡 Medium | 全面清查並以中性化模擬 ID（Alice、Bob、DebugAgent 等）替代真實 Agent ID |
| **A19** | `ToukaChat` / `ModelManager` | 動態模型發現預設值 fallback 降級洩漏 | 🟢 Low | 釐清發現源為空/出錯時 SSOT 降級至含 Model 1/Model 2 的 default，建立安全發現防線，防止無效模型干擾生產環境 |
| **A20** | `tests/smoke/smoke_group_dispatcher.py` | 參數型別不符 | 🟢 Low | `request_id` 由錯誤的 bool 改回 `str \| None` |
| **A21** | `ToukaProxy/src/services/skill_service.py` `install_skill_from_catalog` ＋ `skill_catalog_service.py` | 真技能逐檔安裝 SSRF／任意來源 | 🟠 High | 只接受策展 `config/skill_catalog.json.example` 內已審 `catalog_id`（使用者不自填 URL/repo）；逐檔抓 `raw.githubusercontent.com/<repo>/<釘 40-hex commit>/<file>`（runtime 零 `api.github.com`）；`follow_redirects=False`、單檔 20MiB／總量 50MiB／檔數 50 上限、逐檔 `resolve()`-containment；驗證通過才 `.bak` 原子上線、失敗 `finally` 回滾 |
| **A22** | 真技能含可執行腳本（`scripts/`） | 安裝即引入可執行碼 | 🟠 High | **信任模型（誠實揭露）**：根本防線是「只裝人工已審、commit-pinned 的策展來源」＋只收 `{Apache-2.0, MIT, BSD-3-Clause}`＋前端「⚠️ 含可執行腳本」警示＋二次確認＋Owner/admin，而非執行期掃描 |
| **A23** | `skill_catalog_service.py` `CatalogFile` ＋ `install_skill_from_catalog` | catalog 內容完整性（GitHub 帳號被黑／MITM／儲存損毀） | 🟠 High | 逐檔釘 `sha256`（`CatalogFile{path,sha256}`）：下載後比對雜湊，不符即 `VALIDATION_ERROR`、不落地；`test_skill_catalog_seed_integrity` 驗每檔 64-hex |
| **A24** | `ToukaChat` `McpInstallModal.tsx` ＋ `mcp/MyServersView.tsx` | MCP 安裝／刪除 UI 警示過輕 | 🟠 High | 安裝 modal 改紅色危險警示＋「我了解風險，安裝」；伺服器刪除前加二次確認。後端 Owner/admin RBAC、`/mcp/scan`、`is_command_safe` 不變 |
| **A25** | `ToukaProxy/src/services/mcp_hub_service.py` ＋ `config/mcp_hub.json(.example)` | 第一方 curated 文件 MCP（mcp-docgen）收錄 | 🟢 Low | 誠實標示 `is_official=false`；命令過 `is_command_safe`；`sync()` 不覆寫 curated 條目；`@TOUKA_OUTPUT@` 解析為受管輸出夾；mcp-docgen 自身有輸出 jail（ADR-0079） |

> 召喚授權鏈：使用者 → RBAC → session_token → `dispatch_initialize_mission`（內部 session only，授權完成點）→ subprocess 召喚是已授權動作的後果，非新授權決策點。
>
> A14–A16（ADR-0072 Skill Hub 同步來源收斂）隨 2026-06-07 persona Skill Hub 子系統移除而退役，對應程式已不存在。

### 2026-06-05 深度對抗式審計（DA1–DA28）

| ID | 元件 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **DA1** | `ToukaProxy/src/routers/config.py` | `/config/env` 無角色檢查、洩漏 JWT 簽章金鑰 | 🟠 High | `GET/POST /config/env`（讀寫 `.env`，含 `TOUKA_AUTH_SECRET`）原僅 `get_current_user`；配合開放註冊，任何使用者可讀簽章金鑰並偽造 admin。改掛 `_require_config_role`（`role=="admin"`），非 admin 回 403 `AUTH_ADMIN_REQUIRED` |
| **DA2** | `ToukaProxy/src/routers/identity.py`、`models/identity.py` | `POST /identity` 角色提升（Owner→admin） | 🟠 High | `POST /identity` 收緊為 admin-only，GET 維持 Owner 可讀；`IdentityMapUpdateRequest` 以 `ASSIGNABLE_AGENT_ROLES` 白名單驗證 role（排除 admin/System；ADR-0141） |
| **DA3** | `ToukaProxy/src/routers/ui_sessions.py` | UI 會話 IDOR（越權讀/寫/刪他人對話） | 🟠 High | 新增 `_can_access_session`（重用 `resource_manager.is_owner`）：admin/Debugger 全見、其餘僅及自身擁有的 agent；list 過濾、單筆越權回 403 |
| **DA4** | `ToukaProxy/src/routers/ui_sessions.py`（projects／legacy）、`utils/async_db.py` | `/ui/projects*` 與 legacy export IDOR | 🟠 High | 擁有權由「專案下會話的 agent」推導：`_can_access_project`（讀）／`_can_modify_project`（寫）；legacy export 限呼叫者擁有的 agent；空專案僅 admin 可讀 |
| **DA5** | `ToukaProxy/src/routers/ui_sessions.py` | `POST /ui/settings/workspace` 無角色檢查 | 🟡 Medium | 寫入全域 workspace 根目錄限 admin；GET 維持已認證可讀 |
| **DA6** | `ToukaProxy/src/tools/terminal.py` | terminal 子進程繼承全部密鑰環境變數 | 🟠 High | 終端子進程改傳 `env=EvolutionPathGuard.get_clean_env()`（名稱含 SECRET/KEY/TOKEN/AUTH/… 及 runtime-control 變數一律剝除，保留 PATH 等功能性變數）。修補當時是 `bash()` 的 3 個 `subprocess.run`；現為 `_execute_core` 經 `execution_broker.spawn_exec`（ADR-0239）的單一非同步子程序 |
| **DA7** | `ToukaProxy/src/services/identity_service.py`、`routers/auth.py` | JWT type 混淆：refresh token 可當 Bearer 用 | 🟡 Medium | `verify_token` 與 `get_current_user` 加 `type not in (None, "access")` 拒絕；refresh 只能在 /auth/refresh 使用 |
| **DA8** | `ToukaDispatch/server.py` | `dispatch_update_task` 缺看板完整性檢查 | 🟠 High | `update_task` 補上與 get_board 相同的 `is_external` ＋ `bound_mission_id` 一致性檢查，陳舊 external session 不能寫入已被替換的 mission |
| **DA9** | `ToukaDispatch/server.py`、`ToukaProxy/src/routers/dispatch_callback.py` | 外部 AI 派發文字未消毒進 agent LLM 脈絡 | 🟡 Medium | `dispatch_update_task` 與 `dispatch_callback` 接上 H3 `sanitize_memory_content`（8000 字截斷＋注入偵測）。**揭露**：H3 擋不住短惡意提詞，真正防線仍是只信任策展／受控來源 |
| **DA10** | `ToukaChat/src/components/artifacts/ArtifactView.tsx`（`WebRenderer`） | Web 產出物 iframe 可被用於釣魚/下載/beacon 外洩 | 🟡 Medium | sandbox 收緊為僅 `allow-scripts`；`srcdoc` 注入 CSP `default-src 'none'; script-src/style-src 'unsafe-inline'; img/font/media-src data: https:; connect-src 'none'; form-action 'none'; base-uri 'none'`。取捨：預覽中的產出物不會發出網路請求 |
| **DA11** | `ToukaProxy/src/routers/heartbeat.py` | 心跳 token 以 `==` 比對（非常數時間） | 🟢 Low | 改 `secrets.compare_digest(service_token.encode(), HEARTBEAT_TOKEN.encode())` |
| **DA12** | `ToukaProxy/src/services/resource_manager.py`（`is_owner`） | 多用戶下 Owner-agent 跨用戶資源主權誤判 | 🟢 Low | `Owner` 角色存取非自身 target 時，target 有明確且不共享的人類擁有者即拒；無主／公共 agent、自身存取與 `System` 角色不受影響 |
| **DA13** | `ToukaProxy/src/tools/editor.py`（`_get_safe_path`） | agent-tool 沙箱以 `startswith()` 判邊界 | 🟢 Low | 改用 `target_path.is_relative_to(drive_path)`（兩者皆已 resolve）；`text_editor` 與 `_get_safe_path` 已於 ADR-0293 刪除 |
| **DA14** | `ToukaProxy/src/tools/builtin/evolution.py`（`verify_mcp_locally`） | model 可用 override 超出 SSOT 沙箱配額 | 🟢 Low | `_clamp_quota`：override 僅在「正數且嚴格小於 SSOT ceiling」時採用，否則回退 ceiling |
| **DA15** | `ToukaProxy/src/services/skill_service.py` | skill/MCP metadata 無跳脫進系統提示 XML | 🟢 Low | dispatcher sync 與每請求注入路徑 `apply_skills_to_request` 以 `quoteattr`／`escape` 跳脫；只封結構越界，殘留純文字提詞注入仍需於安裝時權衡 |
| **DA16** | `ToukaProxy/src/services/evolution_security.py` | `verify_ownership` 死碼 | ⚪ Info | 移除零呼叫的安全劇場方法；演化授權由工具派發層 RBAC／ability 把關 |
| **DA17** | `ToukaProxy/src/routers/debug.py`、`routers/souls.py`（`update_soul`） | 跨用戶 IDOR：讀/匯出/覆寫他人 soul/context | 🔴 High（多用戶） | 三端點加 `resource_manager.is_owner(target, caller)`（admin/Debugger 旁路）：跨擁有者 read→空、export/update→403 |
| **DA18** | `ToukaProxy/src/utils/soul_io.py`、`utils/custom_io.py` | soul/custom 檔案沙箱 `startswith` 繞過＋缺檢查 | 🟡 Medium | 兩檔共 9 個檔案操作改走 `_safe_target` → `validate_no_symlink_escape`（resolved `is_relative_to`，亦擋 symlink/`..` 逃逸） |
| **DA19** | `ToukaProxy/src/tools/builtin/evolution.py`（`request_mcp_creation`） | 演化部署工具永遠失敗（kwarg 錯誤） | 🐛 功能 bug | 改傳 `identity=kwargs.get("identity") or AgentIdentity(agent_id=agent_id)`，對齊 `request_approval` 簽章 |
| **DA20** | `ToukaProxy/src/routers/debug.py`（`debug_execute_tool`） | Debugger 工具白名單一執行就崩潰 | 🐛 功能 bug | 改用 Gate-1 SSOT `get_allowed_tools(identity)` ＋ `is_tool_allowed(tool, allowed)` |
| **DA21** | `ToukaProxy/src/services/auth_service.py`（`ensure_admin_user`）、`user_service.py`、`config.py` | bootstrap admin 密碼明文寫進持久日誌 | 🟠 Medium | 改寫一次性檔 `config/INITIAL_ADMIN_PASSWORD.txt`（經 `resource_manager`），WARNING 只記路徑；首次改密與啟動時（admin 非 temp）自動清理 |
| **DA22** | `ToukaProxy/src/routers/admin.py` | admin 端點回傳完整 `User` 模型（含 bcrypt 雜湊＋refresh JTI） | 🟢 Low | 四個端點改 `response_model=UserOut`（排除敏感欄位）；`openapi.json`／前端型別同步 |
| **DA23** | `auth_service.py`、`identity_service.py`、`routers/auth.py`、`models/user.py` | 帳號停權（`status="suspended"`）從未強制 | 🟠 Medium | 新增 `User.is_active`，在 `verify_token`、`get_current_user`、`authenticate_user`（密碼驗證後檢查、不可枚舉）、`refresh_access_token` 強制 |
| **DA24** | `ToukaProxy/src/routers/heartbeat.py`（`/awaken`） | `security_level` 預設升級 FullYOLO ＋ `init_prompt` 未消毒 | 🟠 Medium | `_resolve_auth_level` 允許清單：僅 `"full"` 給 FullYOLO，未知值 fail-safe 回 SafeAuto；`init_prompt` 經 H3 消毒後才注入 |
| **DA25** | `ToukaProxy/src/routers/auth.py`、`services/user_service.py` | 無自助改密碼端點 | 🟢 Low | 新增 `POST /auth/change-password`（驗當前密碼→設新密碼→清 `is_temp_password`→撤銷 refresh token），僅能改自己 |
| **DA26** | `ToukaProxy/src/services/auth_service.py`（`refresh_access_token`） | refresh JTI 用 `==`/`!=` 比對 | 🟢 Low | 三處 JTI 比對改 `secrets.compare_digest` |
| **DA27** | `ToukaProxy/src/services/resource_manager.py`（`is_protected_path`） | soul/legacy 保護用 `startswith`（sibling 誤判） | 🟢 Low | 改 `p.is_relative_to(soul/legacy_prefix)`，只認真正子路徑 |
| **DA28** | `ToukaProxy/src/services/evolution_security.py`、`tools/builtin/evolution.py` | 演化沙箱無 OS 級資源限制 | 🟠 Medium | POSIX `preexec_fn` 套用核心級 `RLIMIT_FSIZE`／`RLIMIT_CPU`／`RLIMIT_AS`；Windows 無 `resource` 模組時優雅降級回逾時＋JailedWriter（ADR-0076） |

> DA1–DA28：7 High ＋ 9 Medium ＋ 9 Low ＋ 1 Info ＋ 2 功能 bug；DA17–DA28 由 DA11–16 對抗複審補抓。後端每項配 `test_*_security.py`（低風險群收於 `tests/unit/test_low_findings_security.py`），前端 DA10 配 vitest。

### 2026-06-09～12 韌性加固與 Dispatch 併入 Proxy（R1–R4 依 ADR-0078，T1–T4 依 ADR-0082）

| 編號 | 位置 | 弱點/設計 | 等級 | 緩解措施 |
|------|------|-----------|------|----------|
| **R1** | `ToukaProxy/src/services/resource_manager.py`（`write_file_text`/`read_json`） | 非原子寫入導致資料損毀 | 🔵 Architecture | 同目錄 `tempfile.mkstemp`→`flush`+`os.fsync`→`os.replace`，失敗清暫存並拋出；`read_json` 對壞檔記明確 corrupt 告警，不再靜默歸零 |
| **R2** | `ToukaProxy/src/routers/heartbeat.py`（`POST /v1/heartbeat/retrigger`） | 新增「UI 觸發背景自主 AI」的攻擊面 | 🔵 Architecture | 人類擁有者身分（`get_verified_identity` + `is_owner`，非 service token）＋ `can_awaken` ＋ 會話須存在；強制 `SafeAuto`、`pulse_count` 夾 1..5、仍受每日配額約束 |
| **R3** | `ToukaProxy/src/services/process_registry.py`、`tools/terminal.py` | bash 孫進程於逾時/停止後成孤兒 | 🟢 Low | 新行程群組啟動；逾時與 `/stop` 以 `os.killpg`／`taskkill /F /T` 連坐殺整個群組 |
| **R4** | `ToukaProxy/src/utils/async_db.py`（`upsert_session`）、`utils/task_utils.py`（`spawn_logged`） | 併發寫入丟欄位、背景例外被吞 | 🟢 Low | `upsert_session` 以 `_get_session_lock` 串行化；`spawn_logged` 以 `add_done_callback` 記錄背景任務例外 |
| **T1** | `ToukaDispatch/server.py`（`_bind_host()`） | dispatch 原硬編綁定 `0.0.0.0` | 🟢 Low | 預設改 `127.0.0.1`；需對外時以 `DISPATCH_BIND_HOST` 顯式升開。supervisor 以真 modern probe 驗 readiness，不因 localhost 省略 application auth（ADR-0201） |
| **T2** | 根 `.dockerignore`＋`.gitignore` | `.gitignore` 排除 `.dockerignore`，fresh clone 建置時 `COPY . .` 會把 `.env`／活體 config／資料烤進映像 | 🟠 Medium | 建立入版控的根 `.dockerignore`（排除 `.env*`、`ToukaProxy/config/*.json`（保留 `.example`）、`data/`、`backups/` 等）並自 `.gitignore` 移除忽略規則；`tests/lint/test_dockerfile_dispatch.py` 釘住契約 |
| **T3** | `ToukaProxy/src/services/dispatch_supervisor.py` | proxy 內 spawn 子程序的注入面 | 🔵 Architecture | spawn 命令固定為 `[sys.executable, <server.py 解析路徑>]`（無 shell、無外部輸入拼接）；env 由 supervisor 單點注入；新行程群組＋`terminate_process_tree` 關機連坐殺。proxy 重啟會終止 dispatch 整棵樹，看板狀態仍落盤 |
| **T4** | `ToukaProxy/src/routers/dispatch_callback.py` | Docker 模式回呼 URL 錯誤 | 🟢 Fix | supervisor 注入 `TOUKA_PROXY_URL=http://127.0.0.1:<port>`，回呼成立且維持 localhost-only 來源閘（ADR-0051） |

### 2026-06-17 Gemini 金鑰移出 URL query string（禁令 23 同類）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **GK1** | `ToukaProxy/src/routers/models.py`（`check_model_health`） | Gemini 金鑰落 URL query string（日誌/例外洩漏） | 🟠 High | 改走 `headers={"x-goog-api-key": api_key}`、URL 不帶金鑰；例外只回穩定機器碼 |
| **GK2** | `ToukaProxy/src/services/models/fetcher.py`（`fetch_gemini_models`） | 同上（動態模型發現） | 🟠 High | URL 去金鑰 ＋ header；`follow_redirects=False` |
| **GK3** | `ToukaProxy/src/services/models/health.py`（`validate_model_health`） | 同上（背景健康輪詢） | 🟠 High | URL 去金鑰 ＋ header；補 `follow_redirects=False`（含同函式 xai 分支） |
| **GK4** | `ToukaProxy/src/handlers/gemini_handler.py`（`generateContent` 串流） | 同上（主要對話路徑） | 🟠 High | URL 去金鑰 ＋ header；補 `follow_redirects=False`；503 重試日誌不再含金鑰 |
| **GK5** | `ToukaProxy/src/services/gemini_cache_service.py`（`get_or_create_cache`） | 同上（Context Cache 建立） | 🟠 High | URL 去金鑰 ＋ header；補 `follow_redirects=False`（相關檔已隨 ADR-0243 刪除） |
| **GK6** | `ToukaProxy/src/tools/builtin/research.py`（`_search_google`） | `params={"key":...}` 仍併入 `request.url` | 🟡 Medium | 改走 header、徹底移出 URL；補 `follow_redirects=False` |

> 全 repo grep 確認無遺漏；回歸測試 `tests/unit/test_gemini_key_header_security.py` 驗金鑰進 header 不進 URL，並靜態鎖死不再以 `?key=`／`params={"key"}` 帶金鑰。

### 2026-06-21 DebugAgent 破壞性重置複審（ADR-0104）

上線前對抗式複審確認安全核心無破口（無誤刪真實 agent 路徑、安全閘 fail-closed、刪除全 scoped），並修復下列縱深缺陷。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **R2/R8** | `ToukaProxy/src/routers/debug.py`（`_require_reset_role`） | 破壞性端點授權過寬 | 🟠 High | `POST /v1/debug/reset` 收緊為 Owner/admin（排除 Debugger），擋掉 LDH 無認證觸發 |
| **R1** | `ToukaProxy/scripts/manage_backup.py`（`collect_items`） | data 根層 `ui_sessions.db`／`feedback.db` 未納入備份 | 🟠 High | 備份額外納入 data 根層 `*.db`，加回歸測試 |
| **R11** | `ToukaProxy/src/services/agent_reset/primitives.py` | 記憶橋接不可用時 false-clean | 🟡 Medium | 不可用即 raise → `clean=False`，誠實回報 |
| **R7** | `ToukaProxy/src/services/agent_reset/orchestrator.py` | reset 無並行守衛（TOCTOU） | 🟡 Medium | `asyncio.Lock` 序列化；進行中時第二個 reset 直接拒絕 |
| **R3/R4** | `agent_reset/primitives.py`（`RETAINED_STORES`） | 審計表與帳本含 DebugAgent 列未清 | 🟢 Low | 刻意保留審計軌跡，報告透明列出 `retained` |
| **R5** | `agent_reset/primitives.py`（`purge_snapshot`） | `data/snapshots/DebugAgent.md` 未清 | 🟢 Low | 加 snapshot store 清除（經 `is_protected_path` 保護的 `remove_file`） |
| **R9** | `ToukaMemory/src/memory_server/vector.py`（`drop_agent`） | 向量 purge 回傳值低報 | 🟢 Info | 刪除前先 `count()`，回真實點數 |

### 備份與自助資料匯出（軌1／軌2，2026-06-23～24；ADR-0108、ADR-0109、ADR-0110）

BK1–BK3 為備份運維強化，BK4 為下載時即時加密（ADR-0108），BK5 為自動備份排程（ADR-0109），BK6 為使用者自助 GDPR 匯出（ADR-0110）。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **BK1** | `ToukaProxy/src/routers/system.py`（`run_restore`） | 破壞性還原無密碼確認 | 🟠 High | 改採密碼重輸閘（`get_current_user` 需人類 admin JWT ＋ `verify_password`）；被竊 access token 單獨無法觸發。`verify_origin` CSRF 與 `validate_no_symlink_escape` 維持 |
| **BK2** | `ToukaProxy/src/routers/system.py`（`delete_backup`） | 刪除端點的範圍/路徑安全 | 🟢 Low | admin-only ＋ CSRF ＋ `validate_no_symlink_escape`（擋 `../`、`%2f`）＋ 僅允許 `.zip` ＋ 經 ResourceManager 刪除 |
| **BK3** | `ToukaProxy/src/routers/system.py`（`backup_stats`） | `shutil.disk_usage` 未處理 OSError | 🟡 Medium | admin-only；磁碟不可量測時優雅降級 `free_disk_mb=0` |
| **BK4** | `ToukaProxy/src/routers/system.py`（`download_backup`）＋ `services/backup_crypto.py` | 備份下載會把全系統機密以明文外送 | 🟠 High | 下載時即時加密成 WinZip-AES-256，明文 zip 永不出網；admin ＋ CSRF ＋ 路徑守衛 ＋ passphrase ≥12 ＋ `Semaphore(2)` 限併發；加密中途失敗經 ResourceManager 清除半成品 |
| **BK5** | `ToukaProxy/src/routers/system.py`＋`services/backup_scheduler_service.py` | 排程設定端點與自動備份循環的授權/併發/失敗韌性 | 🟡 Medium | `GET/POST /system/backup/schedule` admin-only ＋ POST CSRF ＋ pydantic 驗證（`extra=forbid`）；備份失敗仍消耗窗口、`backup_execution_lock` 序列化手動與排程備份、`_config_lock` 序列化設定 read-modify-write |
| **BK6** | `ToukaProxy/src/services/gdpr_export_service.py`＋`routers/auth.py`（`export_my_data`）＋ ToukaMemory `tools.export_facts` | 自助 GDPR 匯出：個資範圍化、機密排除、唯讀、加密 | 🟠 High | 身分取自 JWT（僅本人）＋ CSRF ＋ 密碼再驗 ＋ 強制 AES-256（密語 ≥12、串流後即刪、取消亦清）；profile 白名單脫敏；facts 經唯讀 `export_facts` 依 `agent_id` 範圍化；純唯讀 |

> 自動與手動備份在伺服器端皆為明文 zip（僅下載時加密）；排程器為單實例最佳努力，停機或時鐘回跳會略過窗口。
>
> BK6 對抗式複審後的修正：①個人硬碟打包逐檔 `validate_no_symlink_escape`，阻斷 symlink／junction 把 `.env`、`users.db` 打包進匯出；②單檔 100 MiB／總量 1 GiB 上限防 OOM；③淨化 arcname 片段防 zip-slip；④`_collect` 移入 `EXPORT_ENCRYPT_SEMAPHORE`。

### 首次設定精靈上線的安全改動（ADR-0118，2026-07-02）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **E17** | `ToukaProxy/src/main.py`（CORS 中介層） | 本機/區網 UI 存取遭 CORS 全面封鎖（可用性） | 🟡 Medium | 新增 `allow_origin_regex` 涵蓋 localhost／`127.0.0.1`／`[::1]`／私有區網任意埠 ＋ `vscode-webview://.*`；公網網域仍走顯式 `ALLOWED_ORIGINS` 白名單（2026-11-30 由 ADR-0337 收窄：只放行開在 Touka 網頁埠的本機與私網網頁，加上明列網址，不再放行 webview） |
| **E21** | `ToukaProxy/src/routers/config.py`（`update_env` 500 分支） | 500 回應洩漏原始例外字串 | 🟢 Low | 移除 `error_output=str(e)`，細節只經 `logger.exception` 進伺服器日誌 |
| **EnvSSOT** | `routers/config.py`＋`src/config.py`（`resolve_env_file_path`）＋`docker-compose.yml` | 精靈寫入密鑰的持久化路徑主權 | 🔵 Architecture | 密鑰只寫入 `resolve_env_file_path()` 解析出的 `.env`，移除裸相對 `".env"`；新增最高優先 `TOUKA_ENV_FILE`；絕不烤進映像；`apply_runtime_env()` 即時同步（compose 掛載點後由 ADR-0151 改為穩定的 `/app/host_root/.env`） |

### 認證挾持與無痕可靠性批（ADR-0131，2026-07-05）

根因為認證身分無聲翻轉：過期人類會話被降級成 DebugAgent。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **L1** | `ToukaProxy/src/services/identity_router.py`（`get_optional_identity`） | LDH「壞卡當無卡」→ 身分挾持 | 🔴 High | 帶失效 token 一律 401 `AUTH_INVALID_TOKEN`、嚴禁降級發卡；LDH 僅保留給真正無卡的本機請求（禁令 60） |
| **L2** | `ToukaChat/src/lib/connections.ts` | 前端無條件採納 `X-New-Auth-Token` | 🔴 High | 僅未登入時採納；搭配送出前 exp 檢查 → single-flight `refreshAccessToken()` |
| **L3** | `ToukaChat/src/hooks/useChatStream.ts`＋`ChatProvider.tsx` | 無痕旗標 wipe 競態 → 無痕訊息以一般模式送出 | 🟠 Medium | 無痕 session id 誕生即登記，發送時旗標＝清單 ∪ 登記；`refreshSessions` 改 merge（ADR-0086） |
| **L4** | `ToukaChat/src/lib/providers/SessionListProvider.tsx`（`syncSession`） | 儲存失敗靜默 | 🟠 Medium | 補 `res.ok` 檢查：失敗 `logSSOTError` ＋ `toast.error`，網路例外同樣可見 |

詳見 [ADR-0131](docs/architecture/adr/0131-auth-renewal-and-ldh-containment.md)。

### 靈魂資料管理步升驗證（ADR-0142，2026-07-10）

靈魂資料的人類面變更（`POST /v1/souls/{id}` 編輯／`DELETE /v1/souls/{id}` 刪除）即使持有有效 admin JWT 也須重新輸入密碼（`AUTH_REAUTH_FAILED` 403＋AUDIT log，不記密碼本身）；agent／assumed-admin 代打結構性無法通過。合法寫入走 `soul_io`（`_safe_target`＋原子寫＋自動備份），直呼 `resource_manager` 寫/刪 soul/legacy 仍被 Soul Protection 擋下；`DebugAgent` 不可經端點刪除。詳見 [ADR-0142](docs/architecture/adr/0142-soul-crud-repair-and-admin-stepup.md)。

### 認證縫三合一批（ADR-0144，2026-07-11）

前置修復：`admin_update_user` 原看鍵不看值，編輯表單送出 `password:""` 會把 admin 密碼覆蓋成 `bcrypt("")`；已由伺服器端 `validate_new_password` ＋「空/缺＝保持不變」修復。同一條縫上的三個缺陷：

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **A1** | `auth_service.py`＋`user_service.py`＋`identity_service.py`＋`routers/auth.py`＋`models/user.py` | 改密碼不撤 access token | 🔴 High | access token 加 `iat`；密碼變更於 `_atomic_users_write` 鎖內蓋 `User.password_changed_at`；`access_token_is_stale` 掛上兩道 Bearer 閘（無 iat 舊 token 在戳記已設時 fail-closed；同秒放行） |
| **A2** | `ToukaChat/src/lib/connections.ts`＋`contexts/AuthContext.tsx` | refresh 判死後前端死循環 | 🟠 Medium | `refreshAccessToken` 對 401/403 清卡並導回登入；網路錯誤/5xx 保留卡；帶模組卡被判 401 → single-flight 續期一次重送一次 |
| **A3** | `identity_router.py`＋`auth_service.py`；`ToukaChat/src/lib/connections.ts` | LDH 跨面發卡（殭屍身分擋登入） | 🔴 High | 後端：LDH 僅限系統未認領（`any_claimed_user()`）；前端：`touka_has_logged_in` 持久旗標，曾登入瀏覽器一律不採納 `X-New-Auth-Token` |

> 刻意代價：iat 秒級解析度留 ≤1s 同秒窗；已認領系統上依賴 LDH 的本機腳本需改用正規憑證。詳見 [ADR-0144](docs/architecture/adr/0144-auth-seam-hardening.md)。

### 權限表示法與設定生命週期收斂（ADR-0196，2026-07-27）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **PRC-P2/P4/P5** | `permission_grants.py`、`permission_service.py`、`permission_defaults.py`、`routers/observability.py` | 多入口各自解析 wildcard／Owner 旁路造成授權分歧；角色 deny 沿繼承誤傳；損壞設定可能抹除明示 deny | 🟠 High | `resolve_grants()` 統一工具／技能／MCP，移除 Owner 硬編；角色 deny self-only＋全域地板約束 Owner；fallback 僅 Owner 修復通道並納 Guard #32。啟動期壞設定 fail-fast；熱重載失敗保留 last-known-good、記 `AUDIT` 並回報 degraded。詳見 [ADR-0196](docs/architecture/adr/0196-permission-representation-convergence.md) |

### ToukaIDE MCP 2026 遷移安全修復（ADR-0202，2026-07-30）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **IDE-P4B-1** | `ToukaIDE/src/utils/authMiddleware.ts`、`mcp/httpBridge.ts` | 空 Bearer 使 MCP endpoint 退化為無認證；跨 Origin 本機請求缺協定層限制 | 🟠 High | 空 server token 回 503 fail-closed；每個 request 統一 Bearer middleware＋constant-time 比對，只綁 `127.0.0.1` 並驗 localhost Host／Origin |
| **IDE-P4B-2** | `ToukaIDE/src/mcp/handlers/FileHandlers.ts`、`mcp/workspacePath.ts` | MCP 檔案工具接受工作區外絕對路徑與 traversal；symlink/junction 可逃逸 | 🟠 High | 先做 workspace lexical jail，再以 nearest-existing-ancestor realpath 驗證；外部絕對路徑、`..`、工作區外 symlink/junction 與無 workspace 全部 fail-closed |
| **IDE-P4B-3** | `ToukaProxy/src/protocols/ide/discovery.py`、`handler.py` | discovery 可攜任意 endpoint；handler 手刻未協商 JSON-RPC | 🟡 Medium | discovery 只接受 loopback base 下的絕對 path、合法 port／mode／非空 token；handler 改走共用 v2 conservative client，關閉時保證 teardown |
| **MCP-P5-1** | `protocols/mcp/catalog.py`、`sdk_adapter.py` | 惡意 resource URI 被誤當本機路徑；超大／偽造 MIME、base64 或 prompt payload | 🟠 High | URI 僅作不可信識別字，拒絕 `file:`／相對／Windows path；MIME、encoding、page/item/bytes/base64 全面限額；文字經 DLP＋prompt-injection 標記，prompt 永遠 untrusted |
| **MCP-P5-2** | `protocols/mcp/schema_validation.py` | 外部 `$ref` SSRF；深層或大量 subschema 耗盡資源 | 🟠 High | 預設 Draft 2020-12；只允許 internal `$ref`／`$dynamicRef`；驗證前 bytes/depth/subschema 上限並施加 validation-time budget，不合法 tool 隔離且不廣告 |
| **MCP-P5-3** | `routers/mcp.py`、`services/permission_service.py` | 管理頁權限者繞過角色的 MCP server grant 讀取第三方 resource／prompt | 🟠 High | Resources／Prompts data plane 除 Owner／Debugger／admin 閘外再查 `is_mcp_server_allowed()`；read/get POST 要求 CSRF Origin |

> 遷移當時以 `npm audit fix` 加 esbuild 0.28.1 將 ToukaIDE advisory 11→2；剩餘為 `@modelcontextprotocol/node@2.0.0` 鎖住、無相容修法的 moderate `@hono/node-server` advisory，未使用 `--force` 或跨主版 override。

### MCP 互動式 OAuth 安全邊界（ADR-0206，2026-08-01）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **MCP-P8A-1** | `protocols/mcp/oauth/store.py`、`keyring.py`、`service.py` | token/state 明文持久化、跨 principal replay、callback 重放 | 🔴 High | AES-256-GCM envelope＋AAD、HMAC(state) lookup、stable slot/full grant tuple、transaction/grant version CAS、refresh/DCR lease；raw state 在 token exchange 前原子單次消耗 |
| **MCP-P8A-2** | `oauth/outbound.py`、`http_client.py`、`client.py` | metadata/token/DCR/revocation/bearer SSRF、DNS rebinding、redirect 或 cleartext credential egress | 🔴 High | 專用 HTTPS-only `httpx2/httpcore2` transport；每次 connection 驗全部 A/AAAA 並 IP-pin，保留 hostname SNI/certificate/Host；禁 redirect、env proxy、HTTP/2 coalescing；私網例外需 exact installation＋origin＋CIDR |
| **MCP-P8A-3** | `routers/mcp_oauth.py`、ToukaChat `useMcpOAuth` | callback code/state 經 log、history、storage 或 postMessage 外洩 | 🔴 High | callback 精確綁 route/method/response mode 且早期限流；nginx `access_log off`；HTML `no-store`/`no-referrer`/nonce CSP＋`history.replaceState`，只向 exact opener origin 傳 opaque status；token 永不進 browser |
| **MCP-P8A-4** | `oauth/profile.py`、`rotation.py`、`routers/system.py`、`manage_backup.py` | stale profile/key worker egress、備份外洩或 restore 覆寫現有 credential | 🔴 High | per-profile mutation/egress fence＋persisted updating intent；managed key rotation FSM；一般備份排除 OAuth DB/WAL/SHM 與 key env；restore collision 回 `MCP_OAUTH_RESTORE_CONFLICT`，不自動覆寫 |

保證範圍限定於 Touka 可控制處：raw state/code/token 不留在 Touka storage、log、trace、API、popup message、browser storage 或 callback 當前 history entry。授權伺服器／瀏覽器管理的跨來源 history 不在控制範圍，以高熵短 TTL、單次 CAS 與立即清理降低殘餘風險。

### MCP workload OAuth 安全邊界（ADR-0207，2026-08-03）

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **MCP-P8B-1** | `oauth/workload/topology.py`、`permit.py` | 多 worker/process 無法共享 in-memory permit，撤權誤把 TTL 當完成 | 🔴 High | 啟用需 local filesystem＋lifespan exclusive lock，第二 process/remote/unknown fail-start；permit 綁 boot/authority epoch/task/ticket/payload，完成須等 send task exit/cancel acknowledge |
| **MCP-P8B-2** | `workload/store.py`、`profile.py`、`delegation.py` | client secret／token endpoint 外洩或被竄改、JSON/SQLite split-brain、舊 generation authority 重用 | 🔴 High | credential 與 metadata snapshot 以 AES-256-GCM＋binding AAD 保存；generation CAS、SQLite digest mirror 與 transition/recovery fence；indeterminate state 不自動修成 active |
| **MCP-P8B-3** | `authority*.py`、`manager.py`、`runtime.py` | foreground/dispatch 誤用 workload credential、tool/args/authority mix-up | 🔴 High | server-derived HEARTBEAT execution kind＋origin 雙重檢查；request-aware HTTP auth 驗實際 JSON-RPC body，tool ticket 單次使用；permit issue 後、begin-send 前再重驗 policy |
| **MCP-P8B-4** | `delegated_authority.py`、P8-A `runtime.py`、`control.py` | owner delegation 複製 token 或 source grant 撤銷後仍可送出 | 🔴 High | delegation 只引用 server-derived exact P8-A active grant，不落 bearer；source disconnect 先 tombstone、cancel/drain 衍生 delegation，durable finalize 前拒絕斷開 source |
| **MCP-P8B-5** | `audit.py`、`exchange.py`、`routers/mcp_oauth_workload.py` | credential egress 無稽核、secret 進 API/UI/backup | 🔴 High | token exchange、delegated refresh、transport bootstrap 與 final MCP bearer 各有 durable audit＋獨立 permit；API 只回 minimal status，前端 secret one-shot；備份排除 workload DB 與 key env |
| **MCP-P8B-6** | `mutation.py`、`control.py`、`rotation.py`、`store.py` | mutation lock 分散、epoch advance 後誤 reopen、restart blocker 未進 admission | 🔴 High | 單一 coordinator；fence 先 claim durable operation ID＋kind；commit 後直到 durable finalize＋task drain 才 complete；permit issue/begin-send 皆讀 `runtime_authority_ready()`，任一 blocker 均 fail-closed |
| **MCP-P8B-7** | `oauth/models.py`、`service.py`、`workload/exchange.py`、`runtime.py` | permit 綁 tool args 而非 OAuth request、ticket replay set 無界 | 🔴 High | 先建立 immutable final OAuth `POST` request/binding，以 secret-free digest 做 audit/permit/begin-send；consumed ticket index 有固定上限與 expiry heap |
| **MCP-P8B-8** | `src/config.py`、`src/core/bootstrap.py`、`tests/conftest.py` | 測試 collection 觸發 import-time production bootstrap 寫入 | 🔴 High | `TOUKA_BOOTSTRAP_ENABLED=false` 阻止 import-time bootstrap；tracked config examples 只 hydration 到 session temp，既有目標不覆寫（ADR-0209） |
| **MCP-P8B-9** | `ToukaChat/.npmrc`、`package*.json`、`src/app/layout.tsx` | mutable 依賴、implicit lifecycle、npm env/proxy override 與 build-time Google Font 外連 | 🔴 High | lock 限 official registry＋SHA-512；install 一律 ignore-scripts；advisory package 採 exact safe pin；display font 改 system stack；npm offline gate 拒絕 inherited override |
| **MCP-P8B-10** | `oauth/models.py`、`service.py`、`outbound.py`、`workload/bootstrap.py` | delegated refresh permit／HTTP wire split-brain、暫時性 audit sink 錯誤永久殺死 maintenance task | 🔴 High | Basic／Post refresh 先建立同一個 frozen、secret-masked prepared request，permit 與 outbound 共用；audit maintenance 對一般 sink 例外只記 type 並固定間隔重試，cancellation 仍傳播 |

Enterprise/SSO、`private_key_jwt`、DPoP、JWT bearer、foreground 與 dispatch workload authority 目前未支援且不會降級。實際啟用受單一 Proxy process、local filesystem、feature flags 與 admin/owner gates 約束；single-process lock 為本機 file lock，不是 distributed lease。

### 子程序執行加固（2026-10-09，ADR-0239 後續；ADR-0137 補記）

ADR-0239 唯讀盤點找到的子程序缺口。每項先有失敗測試，回歸測試集中在 `tests/unit/test_subprocess_hardening_security.py`；子程序一律經 `services/execution_broker.py`。SP3（`/mcp/scan`）由維護者決定直接移除，回歸測試在 `tests/unit/test_mcp_scan_removed_security.py`。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **SP1** | `services/review/evidence.py`、`review_loop.py`、`tools/mission_tools.py` | 互審 `verification_cmd`（agent 撰寫、Auto／YOLO〔當時的 SafeAuto／FullYOLO〕下不經人類審批）繼承完整 Proxy 環境＝繞過 DA6；無行程群組、取消不殺子程序、無逐指令政策；vault 不可用時退回 Proxy 行程 cwd | 🔴 High | 改用 `get_clean_env()`；經 `spawn_exec(..., new_process_group=True)` 以新行程群組啟動，逾時與取消皆 `terminate_process_tree`；`collect_evidence` 必帶 `command_gate`，正式路徑 `policy_command_gate` 沿用終端政策（ALLOW 執行、CONFIRM 需人工核准（2026-10-12 起改為逐條跳卡，見下方 B2）、DENY／未知拒絕；未帶 auth_level＝Manual 無人核准；2026-10-12 起 Auto 的 REVIEW 先問審查員、底線 HUMAN_ONLY 只有人能核准，見下方 FL1、FL5）；vault 不可用直接回錯誤 |
| **SP2** | `tools/terminal.py`（`execute_command`、`_execute_core`） | 政策只會回 `DENY`，程式卻只擋 `BLOCK`——繞過 Gate 2 的直接呼叫端會把 DENY 指令當安全指令立即執行；取消時只註銷不殺子程序 | 🟡 Medium | 只有 ALLOW／CONFIRM 可往下走，其餘一律 `permission_denied`；`CancelledError` 時連坐殺行程樹後再拋出。指令分類（含 C5 升級）收斂為 `permission_service.classify_command`，terminal 與互審共用 |
| **SP3** | `routers/mcp.py`（`POST /mcp/scan`）、Hub 與演化安裝視窗 | 以 `npx -y mcp-scan@latest` 每次執行未釘版、單人維護的第三方套件；子程序繼承完整 Proxy 環境（`TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、provider 金鑰），使用者剛輸入的 MCP env 值以明文寫入暫存檔，逾時或失敗時不刪；同步執行阻塞事件迴圈最多 30 秒。該套件只掃本機 AI 工具設定、不讀傳入的檔案，一般掃描也不以 exit code 表示發現問題，「通過」沒有意義 | 🟠 High | 移除端點、Hub 與演化安裝視窗的掃描按鈕、翻譯 key 與 OpenAPI 路徑；安裝前改由視窗中的完整指令／端點供人工審核，Owner／admin 閘與 `is_command_safe` 不變 |
| **SP4** | `routers/system.py`（還原背景任務） | 用 PATH 上的 `python`（Windows 會落到全域直譯器）且無逾時 | 🟢 Low | 抽成 `_execute_restore`：經 `run_sync` 以 `sys.executable` 執行，失敗記錄、不結束進程；硬逾時已由 ADR-0241 移除（還原逐檔就地覆寫，中途殺掉會半新半舊，卡住時重啟服務） |
| **SP5** | `services/agent_reset/orchestrator.py` | reset 前置備份在事件迴圈內同步執行、未取 `backup_execution_lock`，可與手動／排程備份併發 | 🟢 Low | `system_backup.run_backup_job`：獨立 task 持 `backup_execution_lock`、在執行緒備份、呼叫端以 shield 等待，取消時鎖持有到備份真的結束；手動／匯入前／排程備份共用（ADR-0241） |
| **SP6** | `services/evolution_security.py`、`tools/builtin/evolution.py` | 呼叫端 `env` 合併在淨化結果之後，可把密鑰／`LD_PRELOAD` 加回來；venv 建立與 pip install 無逾時（POSIX 也就沒有 `RLIMIT_CPU`）；三個沙箱子程序（venv、pip、`verify_mcp_locally`）都在 async 工具內同步阻塞事件迴圈 | 🟡 Medium | 呼叫端 env 過同一道 `strip_sensitive_env`（黑名單模式＋顯式移除清單，禁令 19）；venv 120 秒、pip 600 秒逾時；三者皆移入 `asyncio.to_thread` |
| **SP7** | `protocols/mcp/environment.py`（`LaunchEnvironmentPolicy.clean`） | `clean` 不解析 env 哨兵、`production` 會解析 | ⚪ Info | 確認為 ADR-0198 §5 的刻意設計：Creation 候選 server 只拿 spec 明示值，不得經哨兵取得 app_data 根路徑。以測試釘住，未改程式。2026-10-15 起（ADR-0254）啟動環境的底改成白名單：正式安裝的 MCP stdio 伺服器與創建引擎試跑共用模組常數 `LAUNCH_ENV_ALLOWLIST`，`clean` 不再收淨化 base（不再用 `get_clean_env`），試跑的候選伺服器不會拿到比正式伺服器寬的環境；哨兵規則不變（見 2026-09～10 產品修復表「MCP stdio 伺服器繼承全部金鑰」） |
| **SP8** | `AGENTS.md` 禁令 42、本檔 DA6 | 文件漂移：禁令 42 宣稱 `lint_ssot.py` 攔 `subprocess.run`，實際只有 ruff TID251（Guard #44）；DA6 仍描述已不存在的 3 個 `subprocess.run` | ⚪ Info | 禁令 42 已由 ADR-0239 改寫為 broker／TID251／ratchet 分工；DA6 改述現況 |

### 互審驗證指令逐條審批與審批卡完整指令（2026-10-12，ADR-0137 補記）

修掉上一節 SP1 留下的已知殘留（核准 `request_review` 時卡上看不到 `verification_cmd`）。編號沿用 PR #72 複審清單（B＝審核問題、A＝白名單複審），與上方 A1–A25 不同表。每項先有失敗測試。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **B2** | `services/review/evidence.py`、`review_loop.py`、`tools/mission_tools.py`、新 `services/approval_flow.py` | Manual 互動會話核准 `request_review` 卡（卡上只有 `task_id`／`producer_claims`）後，`_hitl_preapproved` 透傳到 `policy_command_gate`，任務板上 CONFIRM 級的 `verification_cmd` 直接執行——人沒在卡上看過那條指令；initialize 卡的 `tasks` 也被截斷，看不到後面任務的指令 | 🟠 High | `policy_command_gate` 改 async、不再接受預核准旗標，改收可選 `approver`：CONFIRM 時有人在場就為**這一條指令**跳一張卡（每條自己的步驟 id `<request_review id>:verify:<n>`，卡上是完整指令），核准才執行；拒絕／逾時不執行；無人在場與子代理（子 loop 收不到卡）不跳卡、不執行；核准後審查中途失敗時該步驟以 `internal_error` 收尾。審批流程抽成 `approval_flow`，`ToolExecutor._await_human_approval` 與互審共用。測試：`tests/unit/test_review_command_approval_security.py` |
| **B1** | `services/review/evidence.py`、`review_loop.py`、`tools/mission_tools.py`、`services/approval_flow.py` | 無人在場（背景心跳、子代理），或有人在場但指令卡逾時／被拒時，CONFIRM 級 `verification_cmd` 沒跑，這一輪照樣送 critic、扣 `review_attempts_total`，扣到上限就永鎖——人沒核准也被鎖死；無人在場時回給代理人的訊息還叫它改用 `execute_command` 自己跑、把輸出貼進 `test_log`（以自填證據取代系統蒐證） | 🟡 Medium | `CommandApprover` 改回審批結果（不再只回 bool），政策閘依結果回固定理由（無人在場 `AWAITING_HUMAN_APPROVAL`、逾時／佇列滿 `NO_HUMAN_DECISION`、被拒 `REJECTED_BY_HUMAN`）；`run_review_round` 見到任一條就把本輪標 `BLOCKED_FOR_HUMAN`，不呼叫 critic、不扣次數、不上鎖、不佔 mission 子 loop 名額；`request_review` 回結構化 `permission_denied`，`review_locked=false`：無人在場與逾時 `reason=human_approval_required`（請等人回來後在對話裡重跑，重跑走逐條跳卡），被拒 `reason=human_rejected_command`（請先問人類怎麼驗證）。往返達上限的永鎖仍回一般審查結果。測試：`tests/unit/test_review_awaiting_human_security.py` |
| **A7** | `services/approval_flow.py`（原 `tool_executor._approval_args_preview`）、`ToukaChat` `ToolApprovalCard.tsx` | 審批卡看不到完整指令：參數預覽把每個字串截到 200 字，前端再單行省略 | 🟡 Medium | `command` 完整上卡，超過 8 KB（模組常數 `APPROVAL_COMMAND_PREVIEW_LIMIT`）才截斷並附 `…[truncated: N more chars not shown]`；其他大載荷仍截到 200 字。前端改換行顯示（`whitespace-pre-wrap break-all`）。測試：`tests/unit/test_approval_card_full_command_security.py`、`ToolApprovalCard.test.tsx` |

### Auto 與地板：三種模式、硬地板與 Auto 審查員（2026-10-12，ADR-0246）

模型層 2c 段。每項先有失敗測試，各列附回歸測試檔；FL1–FL2 的回歸測試在 `tests/unit/test_hard_floor_security.py`。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **FL1** | `models/safety.py`、新 `utils/hard_floor.py`、`services/tool_executor.py`、`services/approval_flow.py` | 刪改資料、讀金鑰、改權限設定、改原始碼、系統破壞全靠設定檔黑名單：黑名單錨在開頭（`cd x; shutdown` 就能繞過），不認 `rm -fr`、`Remove-Item -Recurse`、`docker compose`；FullYOLO 下其他一律放行；設定檔本身也能被改寫 | 🟠 High | 程式常數地板在 `evaluate` 最前面判斷、設定檔關不掉；F1–F4、F7 三種模式都只有人能核准（新效果 `HUMAN_ONLY`：有人在場跳卡，無人在場拒絕；terminal 只認人類審批卡核准後的可信 `_hitl_preapproved`，互審逐條問人，審查員核准不能代替），黑名單與 ReadOnly 的 DENY 照舊優先；F5、F6 先回類別 |
| **FL2** | `services/permission_service.py`（`_load_policies`） | `auth_policies.json` 熱重載解析失敗時整份換成預設，黑名單變空——代理人寫壞規則檔，2 秒內黑名單就消失 | 🟡 Medium | 解析或驗證失敗時保留上一份可用的黑名單，白名單與風險表退回最嚴的預設；啟動時沒有上一份才用預設 |
| **FL3** | `middleware/layers/monitor.py`、`middleware/layers/tool.py`、`routers/ui_sessions.py`、新 `utils/auth_mode.py` | 「只有 admin 或擁有者能開 SafeAuto／FullYOLO」的降級閘在 MonitorLayer，結果會被 ToolLayer 用 session 的值覆寫、實際無效；session 寫入只驗能不能存取對話，不驗能不能開自動模式 | 🟡 Medium | 模式授權移到 session 寫入：存檔後是 Auto／YOLO 的對話只有 admin 或該靈魂的擁有者能寫，其他人存成 Manual；看存檔後的模式與靈魂（改掛靈魂、前擁有者沒帶 auth_level 存檔也重驗）；請求參數不再是模式來源；舊值讀取時對照（ReadOnly、SafeAuto、看不懂→Manual，FullYOLO→YOLO），寫入只收新名稱。測試：`tests/unit/test_auth_mode_authority_security.py`、`tests/unit/test_auth_mode_three_modes.py`、`tests/unit/test_auth_mode_not_wider_security.py` |
| **FL4** | 新 `utils/presence.py`、新 `utils/user_intent.py`、`tools/subagent_tools.py`、`routers/heartbeat.py`、`protocols/manager.py` | `heartbeat_run`／`dispatch_run` 從來沒被設定，「有沒有人在場」只能靠 `resumable_stream`；互動派生的子代理遇到要核准的工具會跳一張送不到人的卡、等 180 秒逾時；心跳的 MCP 呼叫被標成前景 | 🟡 Medium | 心跳 `/awaken`、`/retrigger` 設 `heartbeat_run`，子代理設 `subagent_run`＋`dispatch_run`；`is_human_present` 只看伺服器設的標記；子代理一律無人在場、立刻拒絕、MCP 互動直接 decline；修正分類後 ADR-0207 的 workload OAuth 第一次走得到，以預設關閉的常數維持原本不連線。測試：`tests/unit/test_user_intent_presence_security.py` |
| **FL5** | 新 `services/auto_reviewer.py`、`services/tool_executor.py`、`tools/terminal.py`、`tools/execution_context.py`、`services/review/evidence.py` | 新增「模型代替人放行」的攻擊面：提示注入、偽造核准欄位、審查失敗時放行、審查員推翻底線 | 🔵 Architecture | 審查員只經 `complete_once`、只送到所選模型的廠商、不重試；輸入只有原意／完整參數／環境三個 JSON 跳脫區塊；只收 `{"verdict","reason"}` 型別化判決，任何失敗都轉人或拒絕；核准只以可信 `_approved_by="auto_reviewer"` 傳遞、只滿足 `REVIEW`，模型自帶的欄位被可信情境覆寫；底線與 F5、F6 回 `HUMAN_ONLY`、審查員不會被呼叫；無人在場不送審；同一格被擋連續 3 次或累計 20 次後一律轉人（P7；2026-12-10 起格跟著「這一輪」走、子代理合算另一格、人核准審查員造成的卡只清連續次數、累計熔斷核准也不解除、同一格一次只問一個，ADR-0354。放鬆的理由與擋法見 ADR-0354「風險」）；稽核不記使用者訊息與模型理由（禁令 64）。測試：`tests/unit/test_auto_reviewer_security.py`、`tests/unit/test_auto_review_execution_security.py` |
| **FL6** | `routers/heartbeat.py`、`middleware/layers/tool.py` | 心跳 `security_level` 看不懂的值退回 SafeAuto；KF-4 讓心跳跑 ToolLayer 之後，家對話若照一般路徑讀 session row，會把人類替前景對話選的模式套到無人的排程 run | 🟡 Medium | safe→Auto（無人在場不跑終端與高風險工具、不叫審查員）、full→YOLO（底線仍擋）、看不懂→Manual；心跳只採排程設定時決定的模式、不採 session row，也不跑 MonitorLayer。測試：`tests/unit/test_heartbeat_modes_security.py`、`tests/unit/test_heartbeat_awaken_hardening_security.py` |
| **FL7** | ToukaIDE `mcp/authPolicy.ts`、`mcp/handlers/TerminalHandlers.ts`、新 `mcp/humanApproval.ts`；Proxy 新 `utils/ide_human_approval.py` | IDE 的 SafeAuto 用前綴清單自動放行（`cat `、`ls`、`npm install`…），不看串接，`cat a; curl … \| sh` 會直接跑；黑名單只跳確認；核准的指令先在 VS Code 終端跑一次、再 `spawn` 跑一次 | 🟡 Medium | IDE 只剩 Manual／YOLO、黑名單兩種模式都拒絕；人類在 Touka 卡片核准過的那一次呼叫才帶「由人核准」標記（HMAC-SHA256、金鑰＝IDE session bearer、綁工具名與完整參數、60 秒、nonce 只用一次），審查員與 YOLO 放行不帶；核准的指令只跑一次。測試：`tests/unit/test_ide_human_approval_security.py`、`ToukaIDE/src/__tests__/humanApproval.test.ts`、`mcpServerApproval.test.ts`、`authPolicy.test.ts`、`terminalHandlers.test.ts` |
| **FL8** | `utils/auth_mode.py`（`enforce_incognito_manual`）、`middleware/layers/tool.py`、`tools/subagent_tools.py`（`_run_subagent`）、ToukaChat `ChatProvider` | 無痕是 Manual 只是「不存檔、讀不到 session row」的副作用：無痕請求帶著已存成 Auto／YOLO 的 session id 時，會照存的模式跑；無痕不留紀錄，事後無法追溯代理人做了什麼 | 🟡 Medium | 2026-10-12 決定無痕一律 Manual（收緊）：純函式 `enforce_incognito_manual` 由 ToolLayer 在所有模式來源（存檔、心跳、子代理繼承）之後最後套一次，子代理執行 ctx 在 `_run_subagent` 也套一次；無痕不進存檔端點，原因提示在前端（選單鎖定說明＋要求 Auto／YOLO 時不存檔、toast 說明）。測試：`tests/unit/test_incognito_manual_only_security.py` |
| **FL9** | `routers/autonomy.py`（`POST /v1/autonomy`） | 審查員設定（`auto_review.model` 決定 Auto 的資料送到哪家廠商、`headless_terminal` 讓所有靈魂無人在場的終端指令改成送審）用 `require_privileged`：非 admin 擁有者帶 X-Agent-ID 切成自己的靈魂、靈魂本身、Debugger 都能改，模型也不檢查是否在清單內 | 🟡 Medium | `auto_review` 有變更時另外過 `require_admin_human`（admin 代打不算），其他預算欄位照舊；新設定的模型必須空白或在 reviewer-models 清單內，否則 422；`headless_terminal` 預設關、打開會變寬，需人類決定（R-2c）。測試：`tests/unit/test_autonomy_reviewer_authority_security.py`、`tests/unit/test_auth_mode_not_wider_security.py` |
| **FL10** | `routers/heartbeat.py`（`POST /v1/heartbeat/retrigger`） | 重跑一律以 Auto 執行，但 `is_owner` 對 Debugger 一律放行，也不檢查對話屬於誰：Debugger 能讓任何靈魂以 Auto 跑；擁有靈魂 A 的人拿到別人的 session id，就能讓 A 在那個對話跑（讀到別人的對話、拿別人最後一則訊息當原意、存檔時把對話改掛到 A） | 🟡 Medium | 只在這條路徑收緊、`is_owner` 不改：過 session 寫入同一個模式授權（只有 admin 或人類擁有者）、對話的 `agent_id` 必須是這個靈魂、呼叫者要通過 `_can_access_session`（R-2c）。測試：`tests/integration/test_heartbeat_retrigger.py` |
| **FL11** | `services/sns_gateway.py`、`utils/user_intent.py`、`tools/subagent_tools.py` | SNS home 模式把外人訊息存成普通 user 節點，人類之後在家對話用 Auto 時會被當成人類最近的話送審查員，外人可替代理人授權；前端內嵌的文字附件也一樣；子代理把父代理寫的派工目標當原意送審查員 | 🟡 Medium | SNS 訊息存檔與送出都加固定開頭 `【SNS 外部訊息】`，原意擷取時排除；附件從第一個標記起整段排除；子代理只帶父代理的人類原意（R-2c）。測試：`tests/unit/test_user_intent_presence_security.py`、`tests/unit/test_sns_gateway.py`、`tests/unit/test_auto_reviewer_security.py` |
| **FL12** | `routers/proxy.py`、`middleware/layers/tool.py`、`utils/auth_mode.py` | 無痕強制只看 `request.incognito`：`ui_persistence.mode="incognito"` 但 `incognito=false` 的請求會照存檔的 Auto／YOLO 跑（HTTP 請求會被 schema 擋下，只有內部組出的請求碰得到） | 🔵 Low | 純函式 `request_is_incognito`：兩欄任一是無痕就算無痕，proxy 與 ToolLayer 都看（R-2c）。測試：`tests/unit/test_incognito_manual_only_security.py` |
| **FL13** | `utils/hard_floor.py`、`models/safety.py` | F1、F2、F4 只看路徑裡的目錄名，不認受保護目錄的上層：預設 compose 下 `/app/workspace` 是 repo 根（含 data、`.env`、原始碼），對它或 `/app/ToukaProxy`、`/app/host_root` 這類上層刪除、搬移、覆寫、`git -C`、遞迴讀取，YOLO 下直接放行 | 🟠 High | 動態算出受保護根目錄（資料、repo 根、`.env` 所在目錄、設定目錄），兩句規則：甲，寫入類指令（含 `git -C`、`tar -C`、解壓縮、`find -delete`／`-exec`）的目標是它們本身、底下或上層就是底線（資料 F1、其他 F4），遞迴讀放金鑰的目錄或它的上層算 F2；乙，沒有 Touka 的使用者工作區（`resource_manager.get_workspace_mount()`），本身和上層只擋刪除、搬走或清空（`{ws}/*`、`{ws}/**`、`*.*`、`rsync --delete`、`robocopy /MIR`／`/PURGE`、`git clean`、直譯器的 `rmtree`／`rmSync`／`rmdirSync`／`remove_tree`／`rimraf` 類，以整句含管線判斷；出現刪除呼叫就算寫入）。不在 Docker 時兩邊先 resolve（別名工作區換成真實位置，resolve 失敗就整片保護），重疊就交給甲；Docker 掛載點只有 `/proc/self/mountinfo` 證明工作區與它底下每個子掛載都和錨點分開才豁免「在 repo 根底下」（同裝置 root 不分大小寫比上下層；不同裝置只在兩邊都是實體區塊裝置 major≠0 時假設不重疊，major 0 的 9p／virtiofs／FUSE／overlay 證明不了；唯一例外是錨點為實體區塊裝置上的 Docker named volume〔root 符合 `…/volumes/<名稱>/_data`〕、工作區在另一個裝置，算分開，即 ghcr compose 跑在 Docker Desktop 的設定目錄；理由只在 Docker Desktop 成立〔主機共享看不到 VM 磁碟〕，Linux 原生上靠其他 bind 錨點仍要各自證明分開，每個錨點都要各自證明），證明不了就當成受保護根目錄的上層（R-2c，第 5～6 輪；U2c-R1c）。測試：`tests/unit/test_hard_floor_roots_security.py`、`tests/unit/test_floor_executor_wiring_security.py` |
| **FL14** | `utils/hard_floor.py`、`utils/command_safety.py`、`services/tool_executor.py`、`services/approval_flow.py`、`tools/terminal.py` | F7 被繞：前綴指令只去掉單字、沒去掉參數（`nice`、`timeout`、`env` 等）；`find` 的刪除旗標、經管線交給刪除指令、PowerShell 不寫 `-Command` 直接接指令都漏判；F5 是否成立取決於設定檔有沒有 `action_param`；告訴審查員的 shell 和實際不同；Windows 路徑寫法能讓 F2 失效；IDE 標記在卡片截斷參數時照樣產生 | 🟡 Medium | 已知前綴（sudo／doas／env／nice／ionice／stdbuf／timeout／time／xargs／nohup／exec／command／busybox／setsid／chrt／taskset）連同參數一起跳過；`find -delete`／`-exec rm` 算刪除；`A \| xargs rm`／`Remove-Item` 沿用 A 的目標；powershell／pwsh 沒帶 `-File` 時整段當指令判斷；F5 動詞從 `args["action"]` 取；審查員與執行共用 `effective_shell`（非 Windows 一律 bash）；Windows 路徑去掉 `\\?\`／`\\.\` 前綴、資料串流與結尾的點和空白；審批卡沒截斷任何參數才產生 IDE 標記（R-2c）。測試：`tests/unit/test_hard_floor_roots_security.py`、`tests/unit/test_floor_executor_wiring_security.py` |
| **FL15** | `middleware/layers/tool.py`、`utils/auth_mode.py`、ToukaChat `ChatProvider` | 存下的 Auto／YOLO 不看綁的是哪個 agent：照自己的靈魂 A 存下 Auto 的空對話，第一句前換成另一個認得的 agent B（或自己組請求點名 B），這一輪照 Auto 跑 B；存檔時才重驗降回 Manual | 🔵 Low | ToolLayer 用正式 ID 比對 session 綁的 agent 與這次執行的 agent（前景代打後的 ctx），一致才採用 Auto／YOLO，不一致或沒綁一律 Manual；心跳、子代理、無痕的覆蓋順序不變；前端送出第一句前先重綁空對話並顯示後端存下的模式（R-2c）。測試：`tests/unit/test_auth_mode_authority_security.py`、ToukaChat `ChatProvider.authLevel.test.tsx` |

> 已知限制：
> - shell 文字地板只能盡力而為：先寫檔再執行（先寫腳本、再 `python x.py`）、shell 變數（`$X`、`$env:`）與萬用字元（`.e*v`）、編碼、字串拼接、`cd` 後的相對路徑都能繞過；檔案工具的路徑不經地板（靠 `is_protected_path` 與 vault 監獄）。規則檔被清空或刪掉時仍退回預設。根治要等隔離執行環境（第 5 段）。
> - FL13／FL14 之後仍偏嚴的誤判（只是多問人）：用絕對路徑寫進 repo 底下（mountinfo 證明不重疊的 Docker 工作區掛載點除外，例如 `python /app/ToukaProxy/scripts/x.py`）、寫進 `/app/hf_cache` 這類程式裡沒有 SSOT 的快取掛載點（仍算 F4）、Docker 讀不到 mountinfo 時掛載點整片保護、`/Projects` 和 `/projects` 被當成同一個、Docker Desktop 上工作區和 repo 在不同磁碟機時寫入專案要人核准、btrfs 子卷、ZFS dataset 上的工作區或錨點會判成證明不了、整片保護（推論：它們在 mountinfo 是 major 0 的匿名裝置號，屬偏嚴、不是漏洞）、不在 Docker 時把工作區設在 Touka 資料夾裡面（整片保護，寫入類指令那條規則的直接結果）、程式不在段首（`sudo /venv/python`）、`find . -type f -delete` 沒有檔名篩選、`Copy-Item -Force` 或 `grep -a` 加受保護目錄。仍抓不到：WSL 的 `/mnt/x` 路徑、8.3 短檔名、自訂 `HEARTBEAT_CONFIG_DIR`、不在表上的帶值前綴選項、直接執行受保護目錄裡的腳本；不在 Docker 時，第一次非同步讀取 DB 之前工作區用的是 `HOST_WORKSPACE_ROOT`；「不同裝置不重疊」只限兩顆實體區塊裝置；mountinfo 只讀一次、重新掛載要重啟；先 `cd` 再用相對路徑清空工作區；單獨 `/` 的覆寫（例如 `cp -r x/. /`）；直譯器刪除呼叫只靠字詞比對，混淆寫法抓不到；掛載點裡原本就有、指向 Touka 的連結看不到；工作區本身是 Docker 資料區的 FUSE／NFS 視圖這種極端設定抓不到；例外只看 mountinfo root 字樣，使用者自己的 bind 來源剛好叫 `…/volumes/<x>/_data` 時也會被當成 volume，前提一樣極端（U2c-R1c）。
> - `/v1/debug/execute` 在 YOLO 下也拒絕地板指令（比原本嚴）。
> - 審查員的準確率、拒答率、解析失敗率與延遲都沒有實測（禁令 61），只用假的 Completer 驗證。
> - workload OAuth 刻意維持關閉（`HEARTBEAT_WORKLOAD_OAUTH_ENABLED = False`），要不要打開待人類決定。
> - 無痕對話一律 Manual（人類已決定）：無痕不能用 Auto／YOLO，因此 ④ 的資料外送不涵蓋無痕。
> - IDE 的「由人核准」標記要等 Proxy 轉送 IDE 工具才會在正式環境生效；IDE 終端不再顯示核准的指令；標記金鑰就是 discovery bearer，能讀 discovery 檔的同一使用者行程也能算出標記（與 bearer 本身的信任界線相同）。
> - `auto_review.headless_terminal` 預設關；打開後所有靈魂無人在場的終端指令都送審、審查員放行就執行，超出事先核准的變寬，要不要打開由人類決定（只有人類 admin 能改，FL9）。
> - 這個全域開關之外只有一個窄例外（ADR-0333，維護者 2026-11-26 核准）：有人在場、Auto 或 YOLO 的聊天派出的子代理，在專用空間的專案裡跑的指令照樣送審（Auto）或直接跑（YOLO），只在執行器裡、只在派它的那一輪還在回覆時。心跳、SNS 與其他子代理不受影響。
> - 心跳在 YOLO 下會在無人在場時用 MCP 工具（MCP 工具不經底線分類）；Auto 心跳的未列名 MCP 直接拒絕。
> - Auto 下 F5 的自帶審批工具會出兩張卡（只是多問一次，不放寬）。
> - ④審查員送出的資料：有人在場的 Auto 對話會把最近 3 則人類訊息（各截到 1,000 字）、動作的完整參數與執行環境送到所選模型的廠商；在專用空間的專案裡工作時改成人的訊息最多 20 則、合計 8,000 字，加上專案資料夾的位置（ADR-0356）、這個專案的授權清單（合計最多 6,000 字，ADR-0357）與靈魂請審查員看的、使用者較早說過的話（一輪最多 3 則、每則最多 1,000 字，ADR-0357）；本機只記用量。
> - Auto 的新標準（ADR-0356）讓代理人在專用空間的專案裡執行自己寫的程式而不問人：包在腳本、`make`、`npm run` 裡的刪除、推送與外送，審查員和底線都看不到；網路只擋 Touka 自己的埠。插話、回答提問說的限制，審查員在之後的輪次看不到：要一直有效請寫成一則訊息或放進專案規則。覺得太鬆可以把那段對話切回 Manual，從下一則訊息起生效；要立刻停請按停止。
> - 「這一輪那則是你說的」只看伺服器在你送出那一刻寫下的紀錄（ADR-0357）：別人在你的對話裡加的訊息、改過的字、把你很久以前的話搬到最後當成這一輪說的、說完之後換了專案或資料夾、還原前的紀錄都不算，審查用平常的標準。擋不住的：拿得到你的登入憑證、照網頁格式送的程式；直接換掉資料庫檔或整個資料夾、退回沒有這個功能的版本再還原。
> - 授權清單（ADR-0357）：審查員能把專案主人說過的「以後這類不用問」記成長期授權，之後對得上的動作比較容易放行。只有審查員能記，依據只認主人親口送出的原話（伺服器存的那份；整則都是程式碼或引文、或有看不見字元的訊息不行；夾在自己的話中間的程式碼、引文與直接貼上的文字只靠審查員判斷）：這一輪那則，或代理人用 `cite_owner_message` 指出的、同一段對話較早的話。代理人只能指出是哪一則，給審查員看的是伺服器存的全文；它可以挑對自己有利的舊話，所以看不到全文的（太長、夾附件）、比最近一次取消還早的、當過依據的都不算；那之後主人插過話、回答過提問、拒絕過核准卡、從編輯器擴充說過話，或對話被動過（後來的話被拿掉、改掉、對調，夾了別人的話）的，也不算；其餘由審查員看後面的話有沒有收回；代理人碰不到清單；清單不會自己放行，底線與專案規則照舊蓋過它。審查員是模型，可能把一次性的話記成長期的、或把範圍寫寬：每次記下聊天裡都有提示，不對就刪。允許一個指令等於信任它會跑到的腳本內容。在對話裡說「不要了」只是盡力，要確定請在側欄刪；刪掉之後，同一段對話裡用平常標準審的動作也會跟審查員說有授權收回了，照不照做靠審查員判斷，要當場擋住就按停止。只有專案主人與人類管理員看得到清單、刪得掉，沒有新增或修改的端點。刪掉的一筆留下撤銷紀錄，同一句話不能再建回來；換資料夾、刪專案、還原之後全部不算。
> - 上方舊表 C5、DA24、R2 記的是當時的等級名稱：C5 的串接升級（ALLOW→CONFIRM）現在只在 YOLO 碰得到，Auto 的終端一律送審查員、動態 shell 寫法只有人能核准；DA24 看不懂的值現在退回 Manual；R2 的「強制 SafeAuto」現在是 Auto。
>
> 詳見 ADR-0246。

### 只留靈魂（2026-10-12，ADR-0245）

「未登入聊天（HIGH）」一列（2026-09～10 產品修復表）是本段修掉的既有漏洞。同段一起收緊的代理權限：

- **Guest 退役**：原本同時給未登入訪客、自訂模型與子代理用的 Guest 角色移除；子代理改用專屬的 `Subagent`，工具清單逐項照抄原 Guest（`test_guest_role_retirement.py`）。
- **非靈魂沒有代理權限**：只有靈魂、DebugAgent、DispatchAgent 套用覆寫、類型規則與能力；自訂模型、群聊或任意 ID 一律 Base、沒有工具與能力，因此也不能被心跳喚醒（`test_soul_only_agent_roles.py`）。
- **X-Agent-ID 只切靈魂**：擁有者或管理員用標頭切向非靈魂 ID 一律 403。`POST /identity` 拒絕為其他 ID 寫覆寫（422），`Subagent`／`System` 不可指派。
- **群聊只限靈魂**：別名只解析到靈魂，原始模型 ID 與 regex 不再展開；SNS `@別名` 同樣只到靈魂（`test_group_soul_only.py`），而且只到機器人擁有者的靈魂（ADR-0327，`test_sns_reach_security.py`）。
- **非擁有者不能指定別人的靈魂**（後續修補）：見產品修復表「非擁有者指定別人的靈魂（HIGH）」「自訂模型路徑穿越（HIGH）」「session 歸屬（MEDIUM）」三列；群聊每位成員同樣檢查（`test_soul_target_ownership_security.py`、`test_soul_target_bypass_security.py`）。
- **心跳白名單降級錯誤**：把靈魂加進白名單時不再寫成 `Base` 覆寫（`HeartbeatWhitelist.test.tsx`）。

> 已知殘留：live 權限設定檔已改成新版面；其他 tracked live 設定不改檔，舊值只在讀取時略過並記 AUDIT 警告——`identity_map.json` 裡非靈魂的舊覆寫畫面上看不到、存檔時保留。要清掉須部署者手動改檔。

### 插話入口（2026-10-13，ADR-0249 第 4a、4b 段）

新的輸入入口：使用者在 AI 工作時送出的補充，會在工具邊界（4a）或打斷正在接收的那一輪之後（4b，Ctrl+Enter）放進模型的 context，屬於提示注入面。防護如下（回歸測試 `tests/unit/test_interjection_endpoint_security.py`、`tests/unit/test_interjection_queue.py`、`tests/unit/test_interjection_interrupt.py`）：

- **只有對話擁有者或 admin**：端點先過 `require_human_requester`（人類或 admin 代打；非 admin 的 X-Agent-ID 代打、靈魂 token、DebugAgent 一律 403），再過 `_authorized_stream_state`（串流發起者＋目前能存取這個對話＋同一串流代），和停止端點相同。
- **不能核准、不能改模式**：請求只有 `text`、`urgent`，多送的欄位（核准、模式、工具、角色）一律 422；佇列不碰 HITL、auth_level 或工具政策。
- **跨對話、跨串流不可讀寫**：佇列鍵是 (session_id, stream_id)；端點要求 `stream_id` 等於目前這一代，加入還要串流進行中；串流結束或同一對話開新串流時清空，上一個串流的插話不會漏到下一個。
- **上限**：模組常數，每個串流 10 則、每則 4,000 字、queued 有效 600 秒（過期改成未送達，不交給模型）。
- **存放**：佇列只在記憶體、串流結束即清；已送達的插話存進那一則助理節點的 `interjections[]`（U4a-3，走原本的對話存檔與授權）；無痕對話完全不存。
- **Ctrl+Enter 打斷（4b）**：只在 UI 路徑、只打斷正在接收的上游串流；打斷不了審批等待，`tool_choice=none` 繞不過審批卡或底線；不重試、不算一步。
- **Claude 中途 system**：規則表 `mid_conversation_system` 為真的型號，插話放在 system 角色，使用者文字因此有 system 權威，可能蓋過系統提示的規則；HITL、模式與工具權限由程式強制，不受影響（ADR-0249 已知限制）。
- **外部內容進不來**：佇列唯一的加入入口是這個端點，工具輸出與檢索結果沒有路徑可以加入。

### Claude SDK 1.x 傳輸加固（2026-10-12，ADR-0247）

anthropic SDK 0.83 → 1.11（傳輸改為 httpx2）時一併補上。回歸測試：`tests/unit/test_anthropic_sdk_transport_security.py`、`tests/unit/test_anthropic_base_url_pinned.py`、`tests/unit/test_anthropic_sdk_env_security.py`、`tests/unit/test_model_layer_redirects.py`（AST 守衛）、`tests/unit/test_network_guard.py`。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **SDK1** | `main.py`（主迴圈 client）、`scripts/run_tool_eval_episode.py`、`tests/smoke/manual/live_chat_probe.py` | Claude SDK client 沿用 SDK 預設 http client（`follow_redirects=True`）；遇到轉址會把 `x-api-key` 送到轉址目標（httpx 跨來源只拿掉 `Authorization`） | 🟡 Medium | 建構點注入 `DefaultAsyncHttpxClient(follow_redirects=False)`（`completion.py` 已於 ADR-0244 注入）；factory 的 `with_options(api_key=…)` 沿用同一 client；禁令 22 AST 守衛擴到整個 `ToukaProxy/src`＋`scripts`，並要求 SDK 建構子帶這種 client |
| **SDK2** | `main.py`（主迴圈 client）、`services/completion.py`、`scripts/run_tool_eval_episode.py`、`tests/smoke/manual/live_chat_probe.py` | Claude SDK client 沒有顯式傳 `base_url`；SDK 會改連環境變數 `ANTHROPIC_BASE_URL`，`x-api-key` 一起送到那台主機 | 🟡 Medium | 每個建構點都傳 `src.config.ANTHROPIC_API_BASE_URL`（固定常數，刻意不做成會被環境變數覆寫的 Settings 欄位）；factory 的 `with_options` 沿用原本的 `base_url`；禁令 22 AST 守衛要求 SDK 建構子明寫 `base_url=`，不得是 `None` 或讀環境變數 |
| **SDK3** | `config.py`、`main.py`（主迴圈 client）、`dispatchers/factory.py`（`with_options` 換金鑰）、`services/completion.py` | SDK 1.11 建構 client（含 `with_options` 副本）時讀 `ANTHROPIC_CUSTOM_HEADERS`，能換掉 `x-api-key`、加任意標頭；`ANTHROPIC_LOG=debug` 把完整請求（含無痕內容）寫進日誌；另讀 `ANTHROPIC_AUTH_TOKEN`／profile／身分聯合等變數 | 🟡 Medium | 環境變數已在啟動時清除：`config.py` 載入（`.env` 灌進環境之後）pop 掉 `ANTHROPIC_SDK_ENV_OVERRIDES`（保留 `ANTHROPIC_API_KEY`），三個建構點送出前再清一次（ToukaMemory 匯入時會把 `.env` 再灌回環境）；SDK 已依 `ANTHROPIC_LOG` 調高的 logger 層級一併還原；回歸測試 `tests/unit/test_anthropic_sdk_env_security.py` |

### OpenAI SDK（Responses）傳輸加固（2026-10-13，ADR-0248）

openai SDK 3.24 為 Responses API 新加入（3b）；建構前就照 Claude 的規則加固，以下是預防性措施，沒有已發生的事故。回歸測試：`tests/unit/test_openai_sdk_env_security.py`、`tests/unit/test_responses_request.py`（傳輸層契約，先設好 5 個 `OPENAI_*` 環境變數證明程式沒讀）、`tests/unit/test_model_route_resolution.py`、`tests/unit/test_model_layer_redirects.py`（AST 守衛）。

| 編號 | 位置 | 類型 | 嚴重度 | 修復摘要 |
|----|------|------|--------|---------|
| **SDK4** | `config.py`、`handlers/adapters/responses_adapter.py`、`core/logging_config.py` | openai 3.24 建構或 import 時讀 `OPENAI_CUSTOM_HEADERS`（能塞任意標頭，含 Authorization）、`OPENAI_ORG_ID`／`OPENAI_PROJECT_ID`（加標頭）、`OPENAI_ADMIN_KEY`、`OPENAI_WEBHOOK_SECRET`；`OPENAI_LOG=debug` 會把請求內容寫進日誌 | 🟡 Medium | `OPENAI_SDK_ENV_OVERRIDES` 在 config 載入時與每次建構 openai client 前移除；openai 與 httpx2 logger 釘在 WARNING（`pin_sdk_loggers`，`setup_logging` 也會套）；`OPENAI_API_KEY`／`OPENAI_BASE_URL` 是 Touka 自己的設定名，保留但建構點顯式傳值。清除是整個 Proxy 行程生效（3a 清 `ANTHROPIC_*` 也是）：正式安裝的 MCP 子程序拿不到這些值，需要的 MCP 要在條目的 `env` 裡明寫（2026-10-15 起 MCP 子程序只拿白名單底＋條目 `env`，見產品修復表「MCP stdio 伺服器繼承全部金鑰」）；`.env` 檔本身不改 |
| **SDK5** | `handlers/adapters/responses_adapter.py`、`config.py`、`services/dispatchers/route_family.py` | SDK 拿到 `api_key=None`／`base_url=None` 會改讀環境變數，金鑰可能送到別的主機；預設 http client 跟隨轉址 | 🟡 Medium | 建構點顯式傳 `api_key`、`base_url`（來自路由）與 `DefaultAsyncHttpxClient(follow_redirects=False)`，缺金鑰或 base URL 時不建 client；官方 OpenAI 的目的地是 `config.OPENAI_RESPONSES_BASE_URL` 字串常數，不經會被同名環境變數覆寫的 `OPENAI_BASE_URL` 設定；禁令 22 AST 守衛擴到 openai 建構子（三個參數都要在、不得 None、不得讀環境變數） |
| **SDK6** | `handlers/adapters/responses_adapter.py` | `prompt_cache_key` 若用靈魂名或 session id 原文，會把 Touka 的內部識別送給廠商 | 🟢 Low | 送 `touka-`＋sha256(agent＼0session) 的前 32 碼；一律 `store=false`。殘留：這只是去識別、不是不可逆——沒有 session 時只靠靈魂名，用名字字典猜得出來；R-3b ① 判定不改 HMAC（OpenAI 本來就收到含人格的 instructions） |

### 創建試跑隔離

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| `services/creation/`、`tools/builtin/creation.py`、`routers/creation.py` | 候選 MCP 的 SMOKE／EVAL 未接隔離 runner，HTTP 入口可直接試跑 | 工具從帳本取一次 grant 並共用；HTTP 沒有降級同意，none 不啟動。試跑沿用正式自建／scaffold profile 與 clean env；來源由程式路徑決定。缺少 launch context 時 SMOKE 拒絕、EVAL 不啟動候選程式，不重新取得層級。有隔離時 YOLO 依層級執行；層級 none 時 Auto／YOLO 仍只有人能核准；Auto 原本就受底線 F5 約束。測試：`test_creation_isolation_grant_security.py`。 |

### 換後端網址時的登入憑證與連線清單（2026-11-05，ADR-0297）

| 位置 | 原有缺口 | 嚴重度 | 修復摘要 |
|------|----------|--------|----------|
| `ToukaChat/src/lib/connections.ts` | 瀏覽器的後端網址改變後（別的分頁改了，或後端存的清單改了），記憶體裡的登入憑證會送到新網址；收到的服務可在憑證效期內用這個身分操作舊後端 | 🟠 High | 憑證綁發它的後端，統一出口送出前比對，不符就不帶、不續期、不重送。殘留：沒有生產呼叫端的 `useAgentSSE.ts` 不走統一出口 |
| `ToukaChat/src/hooks/settings/useConnectionSettings.ts` | 後端存的清單能改掉這個瀏覽器的網址，使用者不知情；後端預設範本就有一筆本機網址 | 🟠 High | 後端的清單不再決定連哪裡，Proxy 項目留本機的；回應到達時網址已換就丟棄 |
| `ToukaChat/src/hooks/settings/useConnectionSettings.ts` | 存檔改網址時，整份連線清單（含本機還沒遮罩的金鑰）送到新網址 | 🟠 High | 換網址改走確認流程，切換時清單不送給任何後端；探測新網址不帶任何憑證、不跟隨轉址。殘留：切換後新後端清單是空的或讀取失敗時，之後在新後端存檔可能把舊連線一起送過去 |
| `ToukaChat/src/contexts/AuthContext.tsx`、`src/app/connections/page.tsx` | 換網址的通知可能早於寫入，或別的分頁改了網址完全沒有通知，這個分頁維持登入 | 🟡 Medium | 先寫再通知；聽別的分頁的變更；換網址時向舊後端真的登出。殘留：舊後端連不上時登出不生效，長效 cookie 留著，同主機換埠時之後的請求會帶過去 |

測試：`ToukaChat/src/contexts/__tests__/AuthContext.proxy-switch.security.test.tsx`、`ToukaChat/src/lib/__tests__/connections.token-origin.security.test.ts`、`ToukaChat/e2e-real/connection-switch.spec.ts`。

### 靈魂前情的歷史資料界線（2026-11-07，ADR-0305）

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| `services/soul_prelude_service.py`、`services/mainline_service.py` | 新的前情（剪裁摘要、搬來的舊摘要、合併摘要）會放進靈魂的每一個請求，包含子對話、心跳、群聊；沒有界線的話，舊內容裡的要求會像這次的指令，而且散到比以前更多地方 | 和舊摘要同一套界線（ADR-0257）：內文先 `blank_control_chars`，再 `wrap_historical_data(..., extra_tags=ALL_BLOCK_TAGS)`，所有區塊標籤（含 `<soul_prelude>` 自己）都中和，舊內容不能提早關閉區塊或假造別的區塊；外層 `<soul_prelude>`。無痕不帶前情。回歸測試 `test_soul_prelude_service.py::test_block_is_historical_data_with_tags_neutralized`。殘留：界線擋不住模型自己決定照舊內容做；SNS 家對話被剪掉的外人訊息，摘要照樣進前情（以前進 `context_summary`，範圍只在家）。 |
| `services/dialogue_summarizer.py` | SNS 外人能在自己的訊息裡寫一行像「[時間] user: …」的假擁有者發言，摘要員照抄成決定或待辦，之後跟著前情進心跳與子對話（審查） | 送摘要員的每則壓成一行（`single_line`，換行寫成 `⏎`），假的那行留在外人那一則裡；附給摘要員的前情最後一段、送去合併的各段也壓成一行（第 2 輪審查：這兩個輸入原本沒壓，舊摘要裡假造的標籤或對話列會變成真的）；指示說明以 SNS 外部訊息開頭的是外部人士的要求或說法，不記成擁有者的決定、承諾或待辦。回歸測試 `test_dialogue_summarizer.py::test_forged_owner_line_stays_inside_the_outsider_message`、`test_previous_entry_is_one_line`、`test_soul_prelude_service.py::test_merge_entries_are_one_line_each`。殘留：仍靠摘要模型照指示做；長得像區塊標籤的寫法（零寬字元、全形括號）沒有中和（沿用 ADR-0257）；SNS 頻道與 SNS 群聊的請求也帶前情（維護者 2026-11-07 決定 PR 1 照帶），PR 2b 加子對話回報前再問要不要讓回報進 SNS。 |
| `services/soul_prelude_service.py` | 畫面能寫的 `context_summary` 搬進前情後不受上限限制，會散到靈魂的每一個請求（審查） | 搬家時截到 2,000 token，註明後面截掉了、被摘要的原文在舊對話庫；同一來源只顯示最新一段；單段超過前情上限時截短。回歸測試 `test_soul_prelude_service.py::test_long_legacy_summary_is_cut_when_moved`、`test_a_single_segment_over_the_cap_is_cut`。 |


### 舊家原文的歷史資料界線與舊家唯讀（2026-11-08，ADR-0306）

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| `services/mainline_service.py`、`services/soul_service.py` | 換家後、交接完成前，舊家原文會放進新家、子對話、群聊與心跳（在家時）的請求；沒有界線的話，舊內容裡的要求會像這一輪的指令 | 每段舊家原文包一層 `source="old_home_pending_handover"` 的歷史資料界線（`mark_history`，同家原文的中和規則），只送角色與內容；總量有上限（`OLD_HOME_TOKEN_BUDGET`，只帶尾端）；`tests/unit/test_mainline_service.py`。殘留：SNS 家模式、SNS 獨立頻道（對方都是外人）與 SNS 群聊的請求也帶舊家原文，和家原文、前情一樣（維護者 2026-11-07 決定 PR 1 照帶；2026-11-08 再確認，只有子對話回報不進 SNS，見下一節）；群聊白名單裡別的擁有者的靈魂被外人 @ 時，那個靈魂的家原文與舊家尾端也會進回給外人的請求（家原文是既有行為），2b 不動，列在路線圖候選（維護者 2026-11-08）；2026-11-21 已修（ADR-0327）：外人只叫得到機器人擁有者的靈魂。 |
| `services/proxy_service.py`、`utils/async_db.py`、`routers/ui_interjections.py`、`routers/heartbeat.py`、`routers/ui_sessions.py` | 以前換家只清家標記，舊家還能開新的一輪、插話、換到別的靈魂或被刪，內容離開主線也沒有紀錄 | 舊家由交接紀錄推導；共同入口在 hook 之前擋、准入交易再驗、新增插話與心跳（家模式、頻道、指定、重跑）擋、換靈魂擋、交接開始後（這段舊家最新一筆紀錄交接中、完成、失敗或做到某一步）存檔閘擋寫入、交接完成前不能刪；內部頻道不能設成家；讀不到紀錄時這一輪失敗（不放寬）；`tests/unit/test_old_home_gates.py`、`test_home_transitions.py`、`test_heartbeat_session_scope_security.py` |
| `middleware/layers/monitor.py`、`services/proxy_service.py`、`utils/async_db.py` | 審查第 1 輪：對話編號放在標頭（`x-touka-session-id`、`x-toukachat-session-id`）時共同入口整個跳過舊家檢查，舊家能開新的一輪；共同入口在確認請求者能用這段對話之前就記新家開始用、回「是不是舊家」，知道編號的人能把別人沒用過的新家記成開始用，也能探測 | 對話編號由 `turn_session_id` 解析（本文、兩個標頭），MonitorLayer 與共同入口同一個答案；`check_old_home` 帶請求者身分，用和存檔相同的歸屬與權限規則（`_session_access`），不能用時什麼都不寫、不回舊家狀態，交給後面的層照原樣拒絕；`tests/unit/test_old_home_gates.py::test_a_session_id_sent_in_a_header_is_checked_the_same_way`、`test_a_caller_who_cannot_use_the_conversation_learns_and_marks_nothing` |
| `utils/async_db.py` | 審查第 2 輪：對話列的 `agent_id` 是舊前綴（`ToukaSoulX`）時，人類擁有者比對逐字失敗，共同入口當成「不能用」而略過舊家檢查；後面各層卻把前綴正規化後代打寫入，從 IDE 舊路徑或外部相容路徑送出就能在舊家開新的一輪、回覆寫進舊家 | `_session_access` 另外接受「能驅動這段對話正規化後的靈魂」的請求者（`can_drive_soul`：擁有者、admin、靈魂本身、DebugAgent），和後面各層放行到呼叫模型的條件一致，舊家照樣擋；記新家「開始用」只限這一輪存得進去的請求者（通過存檔檢查或人類），DebugAgent、代打別的靈魂的非人類身分不記（審查第 3 輪），人工測試不會改到別的靈魂的紀錄；不能驅動的人照舊什麼都不知道；`tests/unit/test_old_home_gates.py::test_a_legacy_prefixed_old_home_is_refused_to_whoever_can_drive_the_soul`、`test_only_a_caller_whose_turn_is_saved_marks_the_new_home_started` |

### 子對話回報不進 SNS（2026-11-08，ADR-0307）

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| `services/soul_prelude_service.py`、`services/soul_prelude_merge.py`、`services/mainline_service.py`、`middleware/layers/soul.py`、`services/dispatchers/group.py` | 子對話回報寫進前情之後，SNS 獨立頻道、家模式、群聊的請求（外人觸發）也會帶到，外人問得出私人子對話的內容；回報併進合併段之後同樣會漏 | SNS 請求（`sns_source`）的前情排除子對話回報；合併段吃進回報時來源欄記 `#child-reports`（再併也留著），SNS 連它一起排除，裡面的其他內容也不帶。剪裁摘要員的背景（前情最後一段）也不給有回報內容的段落，回報不會被摘要進 SNS 看得到的 `home_trim`。回歸測試 `tests/unit/test_mainline_service.py::test_sns_requests_leave_out_child_reports`、`tests/unit/test_soul_prelude_service.py::test_a_merged_entry_remembers_it_took_in_child_reports`、`tests/unit/test_home_handover.py::test_the_trim_summarizer_never_sees_child_reports`。殘留：靈魂在家裡的回覆如果提到回報內容，會跟著家原文進 SNS；家原文、剪裁摘要、舊家尾端照舊進 SNS（維護者決定）；回報與退任摘要的內容由摘要員寫，和其他前情一樣包歷史資料界線。 |

### 專案的列檔不跟隨連結、登記的權限（2026-11-25，ADR-0332）

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| `memory_server/tools/core_file_ops.py`（`core_list` 沒有 proxy 時；專案工具走這條） | 先問一項是不是連結，再用會跟隨連結的 `is_dir`／`iterdir` 遞迴：問完之後那一項被換成連結，就會列出專案根外面的名稱（內容讀不到） | 改用 `no_follow.tree_lines`（`walk_pruned`：lstat 判種類、不跟隨地開資料夾、代理人資料夾剪掉），和經 proxy 的列法共用 `render_tree`；`test_core_list_no_follow_security.py` |
| `routers/ui_sessions.py`（`GET /ui/projects/{id}/files`） | 用「解析後還在根裡」決定要不要略過，之後 `is_dir`／`iterdir`／`stat` 都跟隨連結：判斷完被換成連結，就會列出根外面的檔名與大小 | 改經 `ResourceManager.tree_entries`（同上不跟隨、剪掉代理人資料夾，大小是 lstat 的），連結一律不列；另套專用空間的結構層：根是錨點本身、第二層以下，或路上有連結（含一般專案的根之後被換成連到專用空間的連結）一律 403。根被換成連到專用空間以外的一般資料夾時照舊會列出（ADR-0292：根目錄檢查只看解析後在不在工作區），根本身仍先解析再走訪，檢查與走訪之間根被換成別處的窗口照舊（既有）；`test_project_files_no_follow_security.py` |
| `routers/ui_sessions.py`（`POST /ui/projects/save`） | 權限只在寫入前查一次：同時有人用同一個新編號存檔時，後到的會改到先建好的別人專案（`ON CONFLICT DO UPDATE`；原本窗口很短，專用空間的清 HOME 讓它最長 60 秒） | 拿到登記鎖之後再查一次權限；`test_project_space_binding_security.py` |

### 打包遇到 zip 存不下的檔案時間、帶進特殊權限（2026-11-25，ADR-0332 PR B）

從網頁下載專案的防護（只給主人、只放 git 名單上的檔案、不跟隨連結、略過的寫進報告、上限）見 ADR-0332 決定 9 與 `test_project_download_security.py`、`test_git_index_security.py`。

| 位置 | 原有缺口 | 修復摘要 |
|------|----------|----------|
| ToukaMemory `utils/no_follow.zip_open_file`（GDPR 匯出的個人空間檔案、技能打包） | 代理人把自己寫得到的檔案時間改成 1980 年以前或 2107 年以後，zip 存不下，整個匯出或打包失敗（使用者拿不到自己的資料） | 時間夾到 zip 能存的範圍（1980-01-01～2107-12-31）；`test_no_follow_zone.py`、`test_resource_manager_archive.py`、`test_project_download_security.py` |
| ToukaMemory `utils/no_follow.zip_open_file`（同上，另有備份 `scripts/manage_backup.py`） | 檔案的 setuid、setgid、sticky 位元與別人可寫照原樣寫進 zip：在 Linux 用會還原權限、不套 umask 的工具解壓時，拿到帶特殊權限或誰都能改的檔案 | 只留一般檔案與 `rwxr-xr-x` 以內的權限；`test_no_follow_zone.py` |

### 子代理在專用空間的專案裡跑指令（2026-11-26，ADR-0333）

這是經維護者核准的放寬，不是弱點修復。防護：

- 開關只在派出時由伺服器算一次（有人在場、有回覆串流、不是無痕、Auto 或 YOLO、專案在專用空間、不是只能看），模型與用戶端改不到；工具清單與執行兩道政策都擋，其他情況子代理的指令三種模式都 DENY。
- 只在派它的那一輪還在回覆時能跑：比那一輪自己的串流編號（伺服器寫進那一輪的 ctx，沒有串流的請求借不到別人的），新的一輪不會讓舊子代理重新能跑；那一輪結束後收掉還在跑的指令、之後不開；子代理結束時一律收掉它的指令。能跑指令的子代理一律同步派出，不會因為主代理先結束而做到一半。
- 只在執行器裡、只在專用空間的專案裡跑（kind `project`），範圍和靈魂一樣；派出後專案查不到或不在專用空間時一律拒絕，不退回子代理自己的個人空間。底線、黑名單、Auto 的動態 shell、YOLO 的串接照舊被拒，子代理也不走舊的 ToukaUI 審批通道。
- 審查員費用與擋下次數算在派它的靈魂與對話上，多派子代理不能多送審、也不能躲過靈魂的花費上限。

已知限制：開指令前再確認之後、登記之前那一輪結束的指令，要等下一次收（約 0.5 秒）；專案裡的金鑰指令看得到、執行器能上網（同 ADR-0332）；Auto 審查員規則會把「跑代理人自己寫的程式」轉人（對子代理就是拒絕），子代理被擋 3 次後同一對話靈魂的指令也改成跳卡。測試：`test_subagent_project_commands_security.py`、`test_process_registry.py`、`test_dispatcher_resumable.py`。

### 底線少認的寫法：`find` 的括號與 `{}`（ADR-0246）、`git` 選項的短縮寫（ADR-0341）（2026-12-19）

| ID | 檔案 | 弱點 | 嚴重度 | 修復 |
|---|---|---|---|---|
| **FL16** | `utils/hard_floor.py` | 底線把括號、`{}`、`\;` 當成斷句，`find ~ '(' -type f ')' -delete`、`find . -exec ls {} + -delete` 的起點和 `-delete` 不在同一段，刪整個家目錄（F7）、Touka 資料（F1）或工作區（F4）都認不出：YOLO 會直接跑，Auto 交給審查員 | 🟡 Medium | `find` 另外整句判斷（照 shell 的引號與跳脫拆，含內嵌指令與子指令 3 層內），原本的判斷不變，只會更嚴。`test_hard_floor_roots_security.py` |
| **FL17** | `utils/hard_floor.py` | 會跑外部程式的 `git` 選項連縮寫都要算 F8（ADR-0341），但只認四個字元以上（含兩個減號）：`git cat-file --t` 是 `--textconv` 的縮寫，會執行 repo 已經設定好的轉換程式，卻沒算。不加選項的 `git diff`、`git log -p` 本來就會執行同樣的設定（已知限制），所以沒有多出新的途徑 | 🟢 Low | 三個字元的縮寫也算；單獨的 `--` 不算。`test_hard_floor_words_security.py` |

> 殘留：引號不成對、超過 64 KiB 或超過 3 層的指令照原本的判斷；變數、腳本、編碼照舊不追。

## Out of Scope

以下項目**不在**本專案的安全維護範圍內：

- 本機網路環境的整體安全性（防火牆、作業系統設定）
- 上游依賴套件的弱點（請直接向 PyPI / npm 套件維護者通報）
- ToukaProxy 未對外暴露時的網路層攻擊
- 使用者在 YOLO 模式（原 FullYOLO）下主動執行的危險指令（底線 F1–F4、F7、F8 仍只有人能核准）

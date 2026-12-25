# ADR-0206：MCP 互動式 OAuth authorization-code

- **狀態**：Accepted
- **日期**：2026-08-01；2026-12-26 修訂（大審查第 7 批，見「2026-12-26 審查後修訂」）
- **相關**：[ADR-0198](0198-mcp-sdk-neutral-boundary-and-principal-handle-isolation.md)、
  [ADR-0204](0204-mcp-cache-subscriptions-and-boundary-hardening.md)、
  [P8-A 實作計畫](../proposals/mcp-2026-p8a-interactive-oauth-plan.md)

## 脈絡

MCP remote installation 原本只有 `none` 與 `static_headers`。互動式使用者 OAuth 若直接
把 token 放進 server config、process cache 或一般 HTTP client，會破壞 human＋soul
隔離、跨 worker CAS、SSRF／DNS rebinding 防線，以及 callback state 一次性語意。

## 決策

1. P8-A 只支援前景 human 啟動的 authorization-code＋PKCE S256；client credentials、
   enterprise、heartbeat delegation、DPoP 與 durable continuation 延後至 P8-B。
2. 唯一 durable SSOT 是 `config/mcp_oauth.sqlite3`：AES-256-GCM envelope、HMAC lookup、
   slot/grant/registration version、lease/fence 與 durable clock watermark。raw state 只進
   authorization URL 與 inbound callback；資料庫只保存 digest。
3. grant key 綁定 human principal、execution soul、installation/generation、profile/
   generation 與 delegation digest。metadata／CIMD／DCR、refresh、bearer resource 與
   callback token exchange 前均重驗 feature、installation enabled/generation、human、
   MCP grant 與 owner authority；撤權會 freeze exact grant，不能只依 OAuth scope。
4. callback 由全域 policy 精確綁 route、method 與 response mode。預設只開 `form_post`；
   `query` 需明示 ingress canary。parser 對 body、欄位數與單欄 bytes 早期限流；query
   的成功、parser/runtime 失敗與 runtime unavailable 都回 secret-free HTML，先以
   `history.replaceState` 清除 Touka callback 當前 entry。只有成功頁可 postMessage opaque handle。
5. OAuth metadata/token/DCR/revocation 與 bearer MCP resource 使用專用 HTTPS transport：
   禁 redirect/proxy/HTTP2 coalescing，每次 connection 驗全部 DNS answers 並釘 IP。私網
   例外必須同時匹配 profile 的 installation＋exact HTTPS origin＋CIDR。CIDR 不快照進
   長生命 transport handle，而由 profile lock 內的 request-time credential 每次投影。
6. profile mutation 與 credential egress 共用 per-profile cross-process AsyncFileLock；
   SQLite `updating` intent 與 reconciler 在 crash 後 fail-closed（2026-12-26 修訂，見下）。此為鎖邊界定義點，故
   `keyring.py` 與 `profile.py` 各有一處 `FILELOCK_ASYNC_SSOT` 精確豁免。
7. managed key rotation 採 persisted FSM：prepare → dual-read/new-write → drain → retire；
   external source 只能觀察，不能由 API 產生或回傳 key material。worker convergence 只
   snapshot lease 尚存活的 worker；liveness 至少涵蓋三個 maintenance interval，過期 row
   不得永久阻擋 retirement，重新加入者仍須先載入 authoritative ring。（2026-12-26 修訂，見下）

## 結果與邊界

- `oauth_user` installation 改為 request-context lazy handle，且 bearer request 完成前不釋放
  profile fence；registry 沒有 enabled `oauth_user` 時不載入 OAuth key／DB，`none`／
  `static_headers` 舊路徑零 OAuth I/O。
- encrypted durable row 的格式、AEAD 或模型驗證失敗統一 fail-loud 為
  `OAuthStoreCorruptionError`，不得以一般 validation/upstream error 繼續。
- DCR crash-after-response 仍可能在 authorization server 留下 remote orphan；本機只允許
  一個 authoritative registration，且不保存 registration management credential。
- Scenario 8 只保證 raw state/code/token 不留在 Touka 控制的 storage、log 與 callback
  當前 history entry；authorization server／瀏覽器管理的跨來源 history 不在 Touka
  可控制範圍。
- `data/` 不參與此功能；OAuth DB、profile 與 key metadata 只位於 config boundary，備份
  預設排除 DB/WAL/SHM 與所有 key/rotation secret。

## 2026-12-26 審查後修訂

- **決定 7（金鑰來源）**：`managed` 時，`.env` 有這把金鑰就整組以 `.env` 為準（金鑰、舊金鑰、階段、版次）；
  沒有才用啟動時的環境變數。容器的環境變數在建立時就固定，換過金鑰後只有 `.env` 是對的。`external` 不讀 `.env`。
- **兩邊不同時由資料庫決定**：沒有在換金鑰，而 `.env` 是另一把、容器啟動時的那把才是資料庫記的 → 用啟動時的
  那把，並警告要寫回 `.env`。手上已經是正確的那把時，不因為 `.env` 的內容改變而更換。
- 金鑰只在環境變數時**不能換**；`.env` 不是資料庫記的那把、代號相同但內容和正在用的不同，或還留著舊金鑰時也不能
  開始換。都在寫任何東西之前拒絕。
- **代號相同、內容被改過**：資料庫只記代號，開機時照樣以 `.env` 為準；容器建立時就帶著同代號、不同內容的那把時，記一行
  警告（只有設定名稱與代號）。執行中不換掉手上的；換到一半時停下來，等 `.env` 改回來。
- **決定 7（接續）**：最後階段 `.env` 只剩新金鑰，而且沒有任何資料仍用舊金鑰時，直接完成；還有資料在用時停下來，
  手上的舊金鑰也不丟掉。資料庫已經撤回、
  `.env` 卻已經換了的，維護會重新接上。後兩個階段也會搬走晚到的舊資料。
- 開始換金鑰與維護共用一把程序內的鎖，所以**換金鑰只支援一個 Proxy 程序**。判斷其他程序是否還在，看 15 分鐘內
  有沒有心跳；電腦睡著的分不出來。
- 金鑰對不上時不停用功能，開機時記一行警告（只有代號）。開機時換金鑰接不下去，但需要的金鑰都在手上，也不停用
  功能；缺任何一把仍然拒絕。
- `.env` 的內容看不懂時一律拒絕，不產生新的金鑰（空白與註解視為沒寫）；錯誤與 log 不帶 `.env` 的內容。
- 維護一輪失敗只記例外類別，下一輪再試；取消照常往外傳。時鐘倒退也記一行，凍結授權的規則不變。
- **開始連線**：有還沒完成的連線時，再按一次就取消它、給新網址；先開的分頁會失敗。`reused` 欄位留在合約裡。
- **換新憑證**：不是對方說授權失效（`invalid_grant`）的失敗，只要還有換新用的憑證就留著授權，下次呼叫再試。
- **中斷連線**：用和換憑證相同的認證方式通知授權伺服器；對方一直不回答和回錯誤一樣，都回「授權伺服器請求失敗」。
- **決定 6（設定檔）**：版本號不對、或要刪的設定檔不存在時，在凍結任何授權之前就拒絕。

已知限制：

- 換金鑰途中停掉再接續，最多等 15 分鐘才收尾，期間功能照常。
- 金鑰被人清空、或 `.env` 不隨容器保留而重建時，只會提醒，原本的授權救不回來。
- 代號相同、內容被改過，而容器沒有原本那把（第一次啟動才產生金鑰、或已經重建）時，分不出來，也不會提醒。
- 換完金鑰後把換之前的 `.env` 放回去，執行中不會提醒，重開時才看得到警告；那時新的那把可能已經沒有了。
- 中斷連線時對方剛好停機：本機已刪、對方沒有收到，再按一次會顯示成功。
- 對方永久拒絕（例如刪掉了用戶端）時，仍顯示已連接、每次呼叫都失敗；要中斷再連接。
- 沒有連過真的授權伺服器。啟用前必修見 `SECURITY.md`，出問題時的處理見
  [手冊](../../proxy/mcp-workload-oauth-runbook.md)。

測試：`tests/unit/test_mcp_oauth_key_recovery_security.py`、`tests/unit/test_mcp_oauth_connection_security.py`。

## 驗證

- unit/integration：callback、PKCE、metadata、scope、DCR、refresh、rotation、backup、
  logging、兩個 Windows spawn multiprocess lease oracle 與完整 mock AS flow。
- frontend：Vitest hook/component 測試與 Playwright Scenario 8 oracle。
- deployment：真 `nginx -t`、兩個 exact callback location logging canary，以及零掛載、
  `network=none` 的精確 Proxy image lifespan／health／OAuth import／OpenAPI parity smoke。
- shipped Uvicorn entrypoint 回歸鎖同時覆蓋 Dockerfile、PowerShell、Python main、root
  Compose 與 standalone Proxy Compose，避免 command 覆寫重新啟用 access log。
- 單一入口：`scripts/verify_mcp_oauth_p8a.py`。

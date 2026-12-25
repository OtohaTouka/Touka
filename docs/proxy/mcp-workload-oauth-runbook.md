# MCP workload OAuth 單一 Proxy 運維手冊

> 本手冊對應 ADR-0207。P8-B implementation 已提交為 `8e9c59a5`；這不代表 feature flags 已啟用，
> 也不擴張至 enterprise／SSO、foreground、dispatch 或其他未支援模式。
> 「金鑰與連線出問題時」一節也涵蓋使用者授權（ADR-0206）。啟用前必修見 [SECURITY.md](../../SECURITY.md)。

## 啟用前檢查

1. Proxy 啟動命令只有一個 server process，未設定 `--workers`，同一 config 目錄沒有第二個 Proxy。
2. config volume 是本機 filesystem；設定 `TOUKA_MCP_OAUTH_WORKLOAD_FILESYSTEM_KIND=local`。無法證明為 local 時維持 `unknown`，讓啟動 fail-closed。
3. 先保留 `TOUKA_MCP_OAUTH_WORKLOAD_ENABLED=false`、`TOUKA_MCP_OAUTH_DELEGATION_ENABLED=false`，由 admin 建立 profile/credential，再逐一開啟所需模式。
4. MCP installation 必須明示 `auth_mode=oauth_client_credentials` 及 `workload_authority_kind=direct` 或 `owner_delegation`；enterprise/其他方法不會自動降級。

## 正常操作順序

1. Admin 在設定頁建立 non-secret profile。
2. 以一次性 password 欄位送 client ID/secret；確認 credential status，不期待 API 回傳秘密。
3. 明示執行 metadata refresh；API 只回 profile/generation/verified time/status。token endpoint、
   CIDR、scope 與完整 snapshot 僅留在 AES-GCM store，不以 UI/API 揭露。
4. Direct 模式啟用 workload feature。Delegation 模式另由 owner 對自己擁有的 agent 建 exact tool/scope/expiry policy，再啟用 delegation feature。
5. 觀察 recovery 清單與 key rotation 狀態為 stable；任何 pending/recovery row 都先處理，不得把 feature gate 當繞過手段。

## 故障判讀

- **local filesystem topology error**：filesystem kind 未設 local，或 config volume 無法證明為本機。不要改成寬鬆 auto-detect。
- **runtime lock busy**：另一個 Proxy process 已持有 P8-B lock。停止額外 process；不得刪 lock file後同時運行。
- **recovery status 非空**：JSON/SQLite mutation、revocation 或 rotation 曾在 fence 中斷。保存現場並依 recovery ID／authority generation 對帳；task 已確認退出後，以
  `POST /v1/admin/mcp/oauth/workload/recovery/retry` 明示重試。只有 explicit finalize 後項目才消失。工作還在跑時重試，得到的是目前的清單；停了再按一次。
- **transition 類 recovery**：先讀 `GET /v1/admin/mcp/oauth/workload/recovery`，以回傳的 opaque
  `recovery_id` 對帳 non-secret profile/delegation policy。若實際目標應保留且 durable generation/digest
  完全吻合，對 `POST /v1/admin/mcp/oauth/workload/recovery/transitions/{recovery_id}/reconcile` 送
  `{"resolution":"confirm_present"}`；若 reduction 的安全結果應為不存在，送
  `{"resolution":"confirm_absent"}`。endpoint 不接受 caller 自述 generation/digest，會由 server
  對 exact operation、JSON 與 delegation SQLite mirror 重驗。不確定時不得試兩個選項、不得改 DB；
  保留 fail-closed 狀態並進行人工調查。reconcile 後若仍有 revocation/rotation blocker，再執行 retry。
- **audit backlog 達上限**：新 permit 會被拒絕。先恢復 audit sink/drainer，確認 outbox ack 後再重試。
- **source disconnect 失敗**：仍有衍生 delegation send 未退出；等待 task cancellation/exit ack，再重試同一 disconnect。不要直接刪 P8-A grant。

## 金鑰與連線出問題時

沒有另外寫明的，都是使用者授權（ADR-0206，`TOUKA_MCP_OAUTH_KEY*`、`mcp_oauth.sqlite3`）。金鑰的格式是
`v1:<代號>:<內容>`，紀錄裡只會出現代號。

### 開機時出現「The OAuth key in use … is not the one this database was written with」

意思是：現在這把金鑰，不是當初加密授權資料的那把。原本的授權讀不到，畫面會像「沒連過」。

1. **先找原本的金鑰。**
   1. 先把 `.env` 現在的 `TOUKA_MCP_OAUTH_KEY`、`TOUKA_MCP_OAUTH_RETIRED_KEYS`、`TOUKA_MCP_OAUTH_ROTATION_PHASE`、
      `TOUKA_MCP_OAUTH_KEY_EPOCH` 四行**複製到別處**。不要直接覆蓋，現在這把可能也有人在用。
   2. 看警告裡第二個代號，找備份的 `.env` 有沒有 `v1:<那個代號>:…`。
   3. 找到就寫回 `TOUKA_MCP_OAUTH_KEY`，同時把 `TOUKA_MCP_OAUTH_RETIRED_KEYS` 改成 `[]`、
      `TOUKA_MCP_OAUTH_ROTATION_PHASE` 改成 `stable`，重開。警告出現之後才連的，要重連。
2. **找不到就重建。** 舊的授權救不回來，沒有別的辦法。
   1. 停掉 Proxy。
   2. 把設定資料夾裡的 `mcp_oauth.sqlite3`、`mcp_oauth.sqlite3-wal`、`mcp_oauth.sqlite3-shm` 三個檔**移到別處**
      （先不要刪；後兩個不一定有）。
   3. 啟動 Proxy，每個人重新連接帳號。自動註冊的用戶端也會重新註冊。
   4. 到授權網站把舊的授權取消，因為 Touka 已經讀不到它，沒辦法幫你作廢。
   5. 一切正常後再刪掉移走的檔。
3. **不處理也能用**，只是不能再換金鑰：重新連接的帳號正常，按換金鑰會被拒絕。

### 開機時出現「.env holds another OAuth key …」

授權現在都讀得到，但只有這個容器還有那把金鑰，重建後就沒了。**重建之前**把它寫回 `.env`：用
`docker compose exec touka-proxy printenv TOUKA_MCP_OAUTH_KEY` 看現在這把，寫進 `TOUKA_MCP_OAUTH_KEY`，另外兩行照上面
改成 `[]` 與 `stable`，重開。不要把這一行貼給別人。

### 開機時出現「… the key … has other content in .env than when this container was created」

`.env` 那把金鑰的代號沒變、內容卻和容器建立時不同，多半是有人改 `.env` 時打錯。Touka 用的是 `.env` 現在的內容，所以用
原本內容加密的授權讀不到。最前面的 `TOUKA_MCP_OAUTH_KEY` 是使用者授權，`TOUKA_MCP_OAUTH_WORKLOAD_KEY` 是工作授權。

- **授權讀不到**：在**重建容器之前**改回來，重建後這個容器裡的那份就沒了。用
  `docker compose exec touka-proxy printenv <最前面那個名稱>` 看原本的內容，把 `.env` 裡同一個代號的那把改成一樣（在換金鑰的
  途中，它可能在舊金鑰那一行），重開。不要把這一行貼給別人。警告出現之後才連的，要重連。
- **授權都讀得到**（是你把打錯的改對了）：重建容器，警告就會消失。

### 出現「OAuth key change is on hold」或「OAuth maintenance round failed」

功能照常，只有換金鑰暫停（定時的清理有時也會），每五分鐘再試一次。一直出現時：先看 `.env` 能不能寫入、金鑰那幾行有沒有
被改到；換到一半時內容被改到，會停下來等你改回來，手上的金鑰照用；
**改對之前不要重開或重建容器**，重開後會用 `.env` 裡那把接著換完，之後再改回來，舊的授權也讀不到。都沒問題的話，多半是有一筆資料壞了。如果有人用自己
連的工具一直失敗，請他直接**重新連接**一次，壞掉的那筆就會換掉。不用先按中斷，壞掉的那筆中斷不了。

### 開機時出現「MCP OAuth runtime unavailable」

功能這次沒有打開。看後面的 `error_type`：

- `OAuthKeyFormatError`：`.env` 那幾行有打錯、兩行黏在一起、金鑰被加了 `#`，或兩把同名。`.env` 沒有寫金鑰時，看的是容器
  的環境變數。
- `OAuthKeyUnavailableError`：沒有金鑰，也存不進 `.env`（看檔案權限）；或來源設成 `external` 卻沒有給金鑰。
- `OAuthKeyRotationError`、`OAuthStoreCorruptionError`：`.env` 和資料庫停在不同的地方，多半是只還原了其中一個。
  把同一時間的 `.env` 找回來；找不到就照上面重建。
- `ValueError`：看同一段紀錄最後一行的說明。
  - `OAuth managed key ring and rotation phase disagree`：`.env` 的舊金鑰那行和階段那行對不上。沒有在換金鑰時，
    兩行應該是 `[]` 與 `stable`。
  - `OAuth clock rollback fence is active`：電腦的時鐘曾經跳到未來，或現在的時間倒退了。所有授權都已經停用，
    要重新連接。先把時間校正；之前跳到未來的，要等到超過那個時間再開，不想等就重建。

### 出現「The clock went back」

電腦的時間倒退超過 5 秒，所有授權都先停用，每個人要重新連接。先把時間校正好再連；時間曾經跳到未來的，要等到超過
那個時間。

### 全部人都像「沒連過」，又沒有任何警告

- 剛存過 MCP 設定、還沒重開：重開後會恢復。
- 檢查 `.env` 裡 `TOUKA_MCP_OAUTH_KEY` 的內容有沒有被改到。代號相同、內容不同時，只有容器建立時就帶著那把、還沒重建的，
  開機才會提醒；其他情況 Touka 分不出來。

### 「目前無法執行受管 MCP OAuth 金鑰輪替」

- 金鑰只在環境變數、不在 `.env`：先把**同一把**寫進 `.env` 再換。`.env` 不會隨容器保留的部署，先設好 `TOUKA_ENV_FILE`。
- 來源設成 `external`：由你自己的金鑰系統換，新的和舊的要一起給。
- `.env` 寫不進去：看檔案權限。

### 「MCP OAuth 金鑰輪替無法安全推進」

已經有一次在換、`.env` 的金鑰和資料庫的不是同一把、內容和正在用的不同或看不懂，或 `.env` 還留著舊金鑰。先看開機紀錄有
沒有上面幾種警告。內容被改到、程式還沒重開時，先把 `.env` 改對再重開。工作授權另外要等收回的工作停下、修復清單清空；
`.env` 不對時，按重試也可能得到這一句。

### 按中斷連線回「OAuth 授權伺服器請求失敗」

本機的授權已經刪掉，但對方回了錯誤，或 5 秒內沒有回答，不能確定有收到通知。再按一次會顯示成功，那只代表本機沒有東西
可刪。請到授權網站自己取消。

### 放回較舊的委託檔之後，收回回 422、中斷連線回 500（工作授權）

用同一個編號再委託一次，然後再收回或中斷。

### Proxy 起不來，錯誤來自工作授權的金鑰

先把 `TOUKA_MCP_OAUTH_WORKLOAD_ENABLED`、`TOUKA_MCP_OAUTH_DELEGATION_ENABLED` 都設成 `false` 就能開機。再把原本的
`TOUKA_MCP_OAUTH_WORKLOAD_KEY` 找回來；找不到時，把 `mcp_oauth_workload.sqlite3`（含 `-wal`、`-shm`）移到別處，重新填用戶端
密碼、重新委託。這一段只對過程式，沒有實際照做過。

## Key rotation

只從 admin rotation API 啟動 managed rotation。流程會停止新 egress、取消/drain、重加密並 retire 舊 key；external key source 不產生 key material。任何 drain timeout 都視為未完成，保留舊 key 與 recovery fence。

金鑰必須在 `.env`，而且和資料庫用的是同一把，才能開始換。狀態回到 `stable` 之前，不要降版、不要改成外部金鑰、不要只備份
`.env` 或資料庫其中一個。換完之後，不要把換之前的 `.env` 放回去：執行中不會提醒，重開後可能就沒有新的那把了。

## API 最小揭露

Owner delegation list/put response 只包含 delegation ID、execution agent、installation/generation、tool、
scope、generation/status 與時間；不會回傳 owner internal ID、P8-A source slot、source profile/grant
generation 或 grant ID。診斷這些 internal binding 必須在受控 server-side audit/recovery 流程完成，
不得要求前端回填。

## 備份與還原

一般備份保留 non-secret profile/delegation JSON，但排除 `mcp_oauth_workload.sqlite3`、WAL/SHM 與全部 `TOUKA_MCP_OAUTH_WORKLOAD_KEY*`。目的地已有 P8-A/P8-B store 或 key 時 restore 固定回 `MCP_OAUTH_RESTORE_CONFLICT`；不得自動覆寫、刪除或合併。

## 安全停用／回滾

把兩個 P8-B feature gate 設為 false 並重啟唯一 Proxy。這會拒絕新 workload/delegation egress，但保留加密 state 與 audit evidence。不要把 client secret 改存 static headers，也不要移動或刪除 `data/` 下任何內容。

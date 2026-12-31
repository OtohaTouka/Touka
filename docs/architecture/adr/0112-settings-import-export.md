# ADR-0112：設定快照（Config Snapshot）— 可攜、金鑰遮掉的設定匯入／匯出

- **狀態**：✅ 已接受（2026-06-24；**Phase 1 後端＋Phase 2 前端均經 TDD 完成並全綠驗證**，兩階段各經對抗式複審）
- **日期**：2026-06-24；2026-12-24 修訂 D2、2026-12-31 補記滑動視窗那一區（見文末，[ADR-0361](0361-settings-files-are-not-lost.md) 決定 14 的修訂）
- **影響範圍**：ToukaProxy（新 `services/settings_snapshot_service.py`＋`routers/system.py` 兩端點）＋ ToukaChat（Phase 2：EnvSettings 設定快照卡／i18n）
- **關鍵字**：settings import export, config snapshot, portable config, secrets-free, mask, merge vs replace, dry-run preview, pre-import backup, hot-reload, admin-only, CSRF, password re-entry, 設定頁路線圖

## 背景（Context）

設定頁路線圖列有「設定匯入匯出」：讓 admin 把系統的**可調設定**匯出成檔、再匯入到另一機器（克隆設定／版本化／還原已知良好基線）。Touka 已有兩個相鄰但**不同**的機制：

- **系統備份**（ADR-0108/9）＝全加密災難復原快照（含 `.env`＋資料庫＋靈魂＋使用者）。
- **GDPR 匯出**（ADR-0110）＝單一使用者自己的對話／記憶。

兩者皆非「可攜、跨機器的設定旋鈕」。研究（4 維平行 map）盤點 `ToukaProxy/config/` 約 20 個 JSON：約 14 個是 admin 可調的設定旋鈕，其餘為機密／使用者資料／本機綁定／執行期狀態。

## 決策（Decision）

新機制命名 **設定快照（Config Snapshot，`settings_snapshot`）**，與「備份」區隔。維護者決定三件事：**合併為主＋逐區可選覆蓋**、**純 JSON 為主（加密選用）**、**v1 只含 config JSON（不含 .env 微調）**。

### D1 — 範圍（單一 `SECTIONS` 註冊表 SSOT）
`settings_snapshot_service.SECTIONS` 宣告每區的：來源檔、合併策略、匯出脫敏／匯入清洗、熱載入器、是否需重啟。**納入（14 區）**：autonomy、permissions、auth_policies、sliding_window、group_whitelist、instruction_templates、model_pricing、model_context_windows、models_blacklist、models、connections、mcp_servers、skills_custom、backup_schedule。

**EXCLUDE 硬規則**（永不序列化）：`.env` 所有機密（`*_API_KEY`／`TOUKA_AUTH_SECRET`／心跳·派發 token）、`users.json`（PII＋密碼雜湊）、`identity_map` 與 `permissions.agent_mappings`（綁定**本機 agent ID**，跨機器是鬼參照）、`heartbeat_whitelist`、`errors.json`、靈魂／個人資料／資料庫、`mcp_hub.json`（80KB 公開快取、會過期）、執行期欄位（`models.last_seen`、`backup_schedule.last_run_epoch`、健康狀態）。

### D2 — 機密縱深防禦（遮罩 SSOT＋匯入跳過）
> 2026-12-24 修訂：匯出遮的範圍變大、會讓金鑰換去處的那一筆匯入時維持本機，以文末為準。

匯出時：MCP `env` 值與連線 `apiKey` 經 `secrets.mask_value`／null 化（保留鍵名，讓匯入端知道要填哪些）。匯入時：遇遮罩佔位值（`secrets.is_masked`）一律**跳過不覆寫**——絕不用 `••••` 假值蓋掉目標既有真金鑰；被跳過者列入回應 `skipped_secrets` 提示 admin 手動補填。

### D3 — 格式：單一 JSON envelope＋完整性指紋
設定極小且結構化 → **單一 JSON**（可 git diff／審閱／版本化）勝過 ZIP-of-files。`{schema_version, export_kind, manifest{exported_at, sections, excluded, sha256}, sections{key:{data}}}`。每區包 `{data}` 以利 v2 加欄不破 v1。`manifest.sha256` 對正規化 sections 取雜湊＝傳輸完整性／防竄改。**加密選用**：`encrypt=true` 時把該 JSON 封進 zip 後以 ADR-0108 `encrypt_backup_zip`（AES-256）串流下載。

### D4 — 匯入語意：合併為主、安全網齊備
- **合併（預設）**：dict 區深合併（保留未提及鍵）；list 區（models/connections/skills）依 id upsert；`models` 為 `only_existing`（只套設定到目標已存在的同 id 模型，未知 id 警告略過，不造幽靈條目）。**覆蓋（逐區可選）**：整區以快照內容取代。
- **驗證管線**（任一失敗即整批拒絕）：`schema_version ≤ 本機`、`sha256` 比對、體積上限（envelope 2MiB／區 512KiB）、結構檢查。沿用既有 `VALIDATION_ERROR`（不新增錯誤碼）。
- **乾跑預覽**（`dry_run=true`）：只驗證與計算（免密碼、唯讀、不寫入），供前端確認前預覽 applied／warnings／skipped_secrets／requires_restart。
- **匯入前自動備份**：套用前先 `create_backup()`（與排程共用執行鎖）作還原點，檔名回傳；**無自動回滾**（不滿意時手動經 `/system/restore/run` 還原）。
- **熱載入**：autonomy／permissions／models／sliding_window 套用後即時 reload；`mcp_servers`／`model_pricing`／`model_context_windows`（啟動載入）列入回應 `requires_restart`。

### D5 — 端點與授權
`POST /system/settings/export`（admin＋CSRF；唯讀、認得出來的金鑰都遮掉，故無密碼閘；2026-12-24 起明文匯出也記稽核）、`POST /system/settings/import`（admin＋CSRF＋**套用時密碼重輸** DA25；`dry_run` 免密碼）。授權＝系統 `admin` 角色（沿用 `_require_admin`／`get_current_user`），非 `Owner` 使用者角色。

### 替代方案（Rejected）
- **ZIP-of-files**：設定小且需 diff → 單一 JSON 較佳（加密時才包 zip）。
- **一律加密**：設定快照的金鑰已遮掉 → 一律加密失去可審閱性；改為選用。
- **含 .env 微調旋鈕**：需重啟、跨基礎設施風險最高 → v1 排除，未來選配。
- **自動回滾**：複雜且易半套用 → 改「匯入前自動備份＋手動還原」。

## 後果（Consequences）

- ✅ admin 可把系統設定克隆到新機器／版本化／還原基線，constraint-clean（金鑰遮掉、零使用者資料、不碰靈魂）。
- ✅ 合併為主＋乾跑預覽＋匯入前自動備份＋密碼重輸 → 對非技術使用者 safety-first。
- ⚠️ 跨版本 schema 漂移由 `schema_version` 擋未來版＋ sha256 完整性緩解；未知區忽略不阻斷。
- ⚠️ 部分區（MCP／定價／視窗）需重啟才完全生效，回應明列 `requires_restart`，不靜默 stale。

## 驗證
build/validate/apply 全路徑＋機密回填＋only_existing 警告＋replace＋dry_run＋subset＋端點 admin/密碼/dry-run 閘皆經測試覆蓋（Phase 1：20 測，3.12 venv）。openapi+api.ts 重生；`guard_all` 37/37、pytest 2358、smoke 24/24。

**Phase 1 對抗式安全複審（5 個維度；25 findings → 逐項對抗式驗證 → 修 11、其餘駁回/by-design）**：
- **🔴 High 機密遺失**：`replace` 模式與「env=null」會以遮罩假值/null 覆寫真金鑰 → 把 `import_clean_fn` 從「丟棄遮罩」改為「**從目標既有值回填**」（merge＋replace 兩模式皆不丟金鑰；非 dict env 還原既有）。
- **🔴 High 機密漏遮罩**：`secrets.py` 遮罩正則過窄（僅 `API_KEY|SECRET|TOKEN|PASSWORD`）→ 擴充 `_KEY|CREDENTIAL|BEARER|PASSWD`（涵蓋 `ANTHROPIC_KEY` 等 MCP env），全系統遮罩 SSOT 受惠、無測試回歸。
- **🟠 Med 連線 URL 內嵌帳密**：`_export_connections` 去除 `https://user:pass@host` 帳密。
- **🟠 Med 併發競態**：匯入端點加 `_settings_import_lock` 序列化「備份→套用」全程（防 TOCTOU 互相覆寫）。
- **🟠 Med 無聲損毀**：`validate_snapshot` 增驗 list 區包裹鍵須為 list（防 replace 寫損毀／merge 逐字元略過）；`_upsert_list` 對損毀的既有非-list 包裹鍵縱深防禦。
- **🟠 Med 分類修正**：`model_pricing`/`model_context_windows` 實為惰性讀檔（零停機）→ 移除誤標的 `requires_restart`；`connections` 路由快取於啟動探測 → 改標 `requires_restart`。
- **🟢 Low**：`skipped_secrets` 改報「遮罩且目標無值可回填」之真待補填項；`mode` 改 `Literal`；模型匯入欄位顯式常數。
- **駁回/by-design**：cross-instance 懸空參照（執行期已優雅處理）、reloader 失敗無回滾（刻意，有匯入前備份＋requires_restart 揭露）、partial-apply（匯入前備份已記入 AUDIT log）。

**Phase 2 前端（EnvSettings 設定快照卡）**：`SettingsSnapshotCard`——匯出鈕（＋加密選用 checkbox／密語、blob 下載）；匯入選檔 → **自動乾跑預覽**（顯示涵蓋區／警告／待補機密／需重啟）→ merge/replace 模式切換（replace 顯破壞性警告）→「套用」開 Radix 確認框（密碼重輸）→ 套用 → 結果摘要（pre_import_backup／applied／requires_restart）。i18n zh/en（28 鍵×2）。聚焦的對抗式複審證實密碼/dry-run 安全面正確、無機密外洩；修 2 Med 狀態陳舊（預覽失敗清 stale preview、套用後改模式清 result 重啟循環）。前端 4 測；guard 37/37、vitest 813。

## 2026-12-24 修訂：D2 匯出遮哪些、匯入時金鑰不換去處（大審查第 4 批）

**起因**：匯出檔裡還有幾種寫法看得到金鑰；匯入時只還原遮罩，不看那把金鑰要去的地方換了沒有。規則與
[ADR-0361](0361-settings-files-are-not-lost.md) 決定 14 的修訂相同，判斷共用 `utils/stored_credentials.py`。

**匯出**

| 位置 | 遮掉 | 看得到 |
|---|---|---|
| MCP 的環境變數 | 全部的值；名稱留著，匯入端才知道要填哪些 | `true`、`false`、`on`、`off`、`yes`、`no`（唯讀模式這類開關）；`@TOUKA_APPDATA@`、`@TOUKA_OUTPUT@`（每台電腦自己換成實際位置的資料夾代號） |
| MCP 的標頭 | 寫死的值 | 純 `${變數}` |
| MCP 的程式、參數 | 認得出金鑰的那一個（有名稱提示、有金鑰的形狀、夾著帶帳密的網址，或 32 字以上有字母也有數字）；超過 4,096 字的一律遮 | 其他，含映像檔的 sha256 |
| MCP 與連線的網址 | 帳密拿掉；路徑裡很長的一段、不在名單裡的查詢參數、`#` 後面 | 其他 |
| 連線的金鑰 | 一律空的 | |

MCP 與連線都只帶 Touka 認得的欄位；MCP 的環境變數、標頭、參數型別寫錯時也不帶。寫壞的一台只留名稱或只少那個欄位，不會擋住整份匯出。明文匯出
也記一行稽核（誰、是不是明文，不含內容）；管理員切成靈魂代打時，稽核與檔案裡寫的都是他本人。

檔案格式的版本（`schema_version`）改成 2：網址、標頭與參數裡也有遮罩了，舊版 Touka 會把它們當成真的值存進去，所以要讓
舊版拒收新檔。這一版照樣收舊檔。

**匯入**（預覽、套用、合併、覆蓋都一樣）

- **會讓本機存好的金鑰換去處的那一筆，整筆維持本機並列在警告裡**，別筆照常。MCP 看網址、`Host` 標頭、連線方式、
  程式、參數，以及看得到的環境變數與標頭；連線看網址。檔案自己帶了新的連線金鑰就照檔案的。
- 同一台電腦匯出再匯入，設定不變。匯入舊的基準不會弄丟後來才填的金鑰、寫死的標頭與唯讀模式。
- **環境變數在檔案裡沒有值，同一台電腦也還原不了**：維持本機現在的值。其中名稱與內容都不像金鑰的（例如允許的工具清單），
  名稱列在警告裡，才不會以為已經還原。
- 換一台電腦：網址或參數被遮住的那一筆不匯入，會提醒自己加；缺的環境變數與標頭列在 `skipped_secrets`。
- 照檔案更新的，是本機那一筆沒有環境變數（開關除外）、沒有寫死的標頭，程式、參數與網址裡也沒有認得出來的金鑰時（檔案裡的
  網址或參數被遮住時除外）。只要有一個開關以外的環境變數就維持本機：分不出它是不是金鑰。
- 檔案把同一條連線（同一個 `id`）寫兩次時，只算最後一筆。

**限制**

- 只遮認得出來的。很短、沒有特徵、又放在沒有名稱提示的位置（含網址的路徑、少見的旗標名稱、寫法不標準的網址）的字串
  認不出來；整段指令、程式碼或一份設定寫在同一個參數裡時，有些寫法有名稱也認不出來。分享匯出檔前請自己看一遍。
- 寧可多遮：32 字以上有字母和數字的識別碼、不在名單裡的網址參數都會遮掉，換一台電腦時那一筆要自己加。
- 要改有金鑰又換去處的那一筆，請到設定頁；覆蓋模式也不改它。
- 覆蓋模式會拿掉本機檔案裡 Touka 不認得的欄位，因為匯出檔沒有帶。
- 開關以外的環境變數（例如允許的工具清單）換電腦要自己重填，同一台電腦也只會維持現在的值。要整份還原請用系統備份。

**驗證**：`tests/unit/test_settings_snapshot_secrets_security.py`、`test_settings_snapshot.py`、
`test_mcp_origin_sandbox_paths_security.py`；`ToukaChat` 的 `SettingsSnapshotCard.test.tsx`；
`ToukaChat/e2e-real/connection-key-destination.spec.ts`。

## 補記 2026-12-31：滑動視窗那一區帶的是真正在用的設定

滑動視窗與「自動想起以前的對話」的設定存在 data 底下的 `config/sliding_window.json`，這份快照和系統備份讀的卻是設定資料夾裡
同名的那一份（啟動時照範本補出來，除了那時檢查格式，沒有人用）。結果匯出檔裡是預設值、匯入沒有作用，系統備份也沒有收到真正的設定。

- **檔案留在原地**，讓匯出、匯入（`SectionSpec.place`）和系統備份（`manage_backup.WINDOW_SETTINGS`）改用它。不搬檔：
  搬了以後退回舊版，舊版找不到檔，關掉的自動想起會照預設又打開。位置只問 `sliding_window_config.config_path()`。
- 這一區在匯出檔裡多一個 `in_use`。**沒有它的是 0.1.8 以前匯出的，這一區不匯入並列在警告裡**：裡面是沒有人用的預設值，照匯會蓋掉
  真正的設定。格式版本不變，舊版 Touka 照樣收新檔。
- **系統備份只多收這一個檔，不收整個 `data/config`**：`TOUKA_CONFIG_DIR` 可以指到那裡，整個收的話，還原時 `users.json` 會先照規則
  清過，再被原樣的那一份蓋掉。
- 合起來有這一版讀不懂的值（例如手動改壞的檔）時這一區不寫，並列在警告裡：寫進去整份就讀不懂，滑動視窗和自動想起
  都會變成關。
- 還原以前的系統備份，或備份當時從沒存過這一頁：裡面沒有這個檔，這一台現在的設定不變。舊版 Touka 還原新的備份時會略過它，並列在略過的名稱裡。
- 設定資料夾裡沒有人用的那一份照舊會補出來，之後再收。

**驗證**：`tests/unit/test_recall_settings.py`、`test_manage_backup_root.py`、`test_settings_snapshot.py`。

# ADR-0074: Skill 探索中心真技能策展目錄與釘版安裝（Curated Real-Skill Catalog & Pinned Install）

> 🔧 **[ADR-0377](0377-soul-is-not-an-administrator.md) 修訂（2026-12-24）**：安裝技能的兩個端點改成只有管理員能用，靈魂身分不行。
>
> 🔧 **2026-12-29 修訂**：目錄改成「範本＋這台自己的」合併著讀，範本優先；安裝時也檢查授權；安裝時記下每個檔的 sha256；組裝的地方搬到技能資料夾旁邊。見文末「修訂（2026-12-29）」。下文的「讀 `.json`→fallback `.example`」與「`.touka_source.json` 四個欄位」以修訂為準。

## 狀態

✅ 已接受（Phase A 後端＋Phase B 前端 UI＋Phase C 策展內容/工具 皆已實作；2026-06-07 新增「版本追蹤」擴充，見下節）

## 日期

2026-06-04

## 背景

ADR-0072 讓「探索中心」能管理**人格提示詞預設**（persona `system_prompt`）。但官方 [anthropics/skills](https://github.com/anthropics/skills) ＋社群的**真能力型 `.skill`**（含 `scripts/` 可執行腳本）是另一回事：它們走 ADR-0066 的真安裝路徑（`install_skill_from_url` 下載單一 `.skill` zip → 驗證 → 落地 `config/skills/<id>/`）。問題是官方 skill 是 **repo 裡的資料夾**（`tree/main/skills/<name>`，含 `SKILL.md`+`scripts/`+`references/`），非單一 zip → 現有安裝器不夠。

## 問題

1. **真技能含可執行腳本** → 安裝是信任層級的躍升（裝＝腳本進系統、agent 用到時在伺服器執行）。
2. 官方 skill 為 repo 資料夾、非單一 `.skill` → 需「資料夾 → skill」能力。
3. 若開放「貼任意 GitHub 資料夾 URL」→ 需把 `api.github.com` 加入白名單以列舉資料夾、任何 repo folder（含腳本）都能裝，攻擊面大。

## 決策

採「**策展＋逐檔釘 commit-SHA**」最安全路線，鏡像 ADR-0072 釘版模式、最大化重用 `install_skill_from_url` 全套防護。

- **策展目錄 SSOT**：`config/skill_catalog.json.example`（tracked 種子，bootstrap 自癒植入；`SkillCatalogService.get_catalog()` 讀 `.json`→fallback `.example`→空）。每筆＝`{id,name,category,description,repo,commit(40-hex),base_path,files[],author,license}`，**列出確切檔案＋釘 commit**。
- **安裝器 `SkillService.install_skill_from_catalog(catalog_id)`**：只接受 catalog 內已審 id（**使用者不自填 URL**）→ 逐檔抓 `raw.githubusercontent.com/<repo>/<commit>/<base_path>/<file>`（**已在 allowlist、不可變、runtime 零 `api.github.com`**）→ 組裝 staging（逐檔 `resolve()`-containment 穿越檢查）→ 重用 `_validate_skill_dir` ＋抽出的共用 `_atomic_install_from_staging`（`.bak` 原子上線＋失敗回滾）落地。沿用 `follow_redirects=False`＋單檔 20MiB＋總量 50MiB＋檔數 50 上限。
- **Route**：`GET /v1/skills/catalog`（`_require_skills_role`）、`POST /v1/skills/catalog/install`（`_require_owner_role`）。
- **授權準入**：只收開源許可 `{Apache-2.0, MIT, BSD-3-Clause}`；**避開** source-available 的文件類（pdf/docx/pptx/xlsx）；每筆 entry 的 `files[]` 含該 skill 的 `LICENSE`（保留署名）。初始策展（mcp-builder / skill-creator / webapp-testing / gh-address-comments）皆 Apache-2.0。
- **策展工具**（Phase C，dev-time `scripts/`）：用 `api.github.com` git-trees API 列檔產出 catalog 條目；**嚴禁進 runtime `src/`**（runtime 仍只 raw）。

## 後果

- **正面**：真技能可一鍵安裝；攻擊面從「任意網域任意路徑」縮到「策展白名單 id ＋ 釘 commit 的固定 raw host」；100% 重用既有真安裝防護（DRY，`_atomic_install_from_staging` 兩安裝器共用）。
- **信任模型（誠實揭露）**：真技能含**可執行腳本**，根本防線**不是**執行期掃描，而是「**只裝人工已審、commit-pinned 的策展來源**」＋前端「⚠️ 含可執行腳本」警示＋Owner/admin 二次確認。
- **取捨**：runtime 零 `api.github.com`（換得零新 SSRF 面），代價是 catalog 須列出確切 files（由 dev-time 策展工具產出）。
- **Phase A 狀態**：`.example` 先為空 `{"catalog": []}`（不列無法安裝的項目）；Phase C 充實真內容＋真 SHA。

## 版本追蹤擴充（Provenance & Update Detection）（2026-06-07）

catalog 安裝後需能判斷「已裝版本是否落後於目錄釘的新版」並一鍵升級。設計（TDD/SOLID/SSOT/DRY）：

- **安裝來源 SSOT（provenance sidecar）**：`install_skill_from_catalog` 於落地前在技能目錄寫入 `.touka_source.json`＝`{catalog_id, commit, repo, installed_at}`（隨 `_atomic_install_from_staging` 原子上線）。**刻意用 sidecar 而非改寫上游 `SKILL.md`**，保持目錄檔案對 pin 的忠實（利於日後逐檔雜湊）；自建/URL 安裝無此檔。
- **暴露**：`list_skills()` 增 `source_catalog_id` / `source_commit`（`load_config` 連 sidecar 一併快取）；端點仍回 plain dict，**不動 OpenAPI**。
- **狀態衍生（前端純函式）**：`computeCatalogStatus(entry, installed)`（`ToukaChat/src/lib/skill_version.ts`）比對「已裝 `source_commit`」與「目錄 `commit`」→ `not_installed` / `up_to_date` / `update_available`（無 provenance 視為最新、不催更新）。狀態由兩 SSOT 衍生、不另存。
- **升級＝重裝**：UI 對 `update_available` 顯示「可更新」徽章＋「升級至新版」鈕，呼叫既有 `install_skill_from_catalog`（覆寫＝升級，sidecar 更新為新 commit）。DRY，無新安裝路徑。
- **資料主權**：僅寫 `config/skills/<id>/`，不觸碰任何 agent 的 `data/`。

## 內容完整性擴充（Per-File SHA-256）（2026-06-07）

釘 commit 保證來源「不可變」（前提：GitHub 誠實）。為加上防禦縱深（防 GitHub 帳號被黑、MITM、儲存損毀），catalog 改為**逐檔釘 sha256**（TDD/SOLID/SSOT/DRY）：

- **Schema（SSOT-clean）**：`SkillCatalogEntry.files` 由 `list[str]` 改為 `list[CatalogFile]`，每檔 `{path, sha256}`——路徑與雜湊同處一筆，無重複來源；`sha256` 由 `SHA256_RE`（64-hex）驗證格式。
- **安裝驗證**：`install_skill_from_catalog` 逐檔下載後，`hashlib.sha256(data).hexdigest()` 須等於釘值，不符即 `VALIDATION_ERROR`、不落地（於路徑穿越檢查之後、寫檔之前；失敗不留半成品）。
- **策展工具**：`scripts/curate_skill_catalog.py` 逐檔抓 raw 內容算 sha256，emit `files:[{path,sha256}]`（dev-time，仍只 raw、不進 runtime `src/`）。
- **種子**：`.example` 4 entry 全 40 檔已填真實 sha256；`test_skill_catalog_seed_integrity` 驗每檔 64-hex。
- **取捨**：commit pin 已是主要保證，逐檔 sha256 為其上的縱深；代價是 catalog 須含每檔雜湊（由策展工具自動產出）。

## 修訂（2026-12-29）：更新後看得到新技能、安裝時查授權、記下每個檔

### 為什麼改

- 這台的 `skill_catalog.json` 是第一次啟動時從範本複製的，之後優先讀它，所以已經裝好的 Touka 更新後看不到範本新加的技能，「可更新」的提示也從來不會亮。
- 授權名單只有測試在查種子檔，安裝時不查。
- 之後要判斷「這個技能還是不是審過的那一份」，但安裝沒有留下逐檔的記錄。
- 兩種安裝都在 `data/temp` 組好再改名搬進 `config/skills`。用 Docker 時 `data` 與 `config` 是兩個掛載，改名不能跨掛載點。這是照程式、compose 與改名的規則推論的，沒有在 Docker 裡試過。

### 決定

1. **目錄＝範本＋這台自己的，讀的時候合併，不寫回**（`SkillCatalogService.get_catalog`）。範本的條目在前；這台的 `skill_catalog.json` 只補範本沒有的 id，同 id 一律以範本為準。只在這台才有的條目以前就看得到、裝得了，照留。
   - 範本存在卻讀不懂、暫時讀不到：整份不給，看目錄與安裝都回錯誤（409 帶檔名與位置，或 500）。這時不知道哪些 id 該以範本為準，退到這台的就是放寬。原因一直顯示在技能中心，直到讀得到為止。範本不存在：只用這台的。
   - 這台的讀不懂、形狀不對：只用範本的，記警告，檔案不動。
2. **安裝時也檢查授權**：不在 `{Apache-2.0, MIT, BSD-3-Clause}` 就拒絕（`VALIDATION_ERROR`，`reason=license`），還沒下載任何檔。名單是 `skill_catalog_service.ALLOWED_LICENSES`，種子測試用同一份。安裝時只比條目寫的 `license`：有沒有附 `LICENSE` 檔只有種子測試對範本查，檔案內容寫什麼靠人審。
3. **記下每個檔**：`.touka_source.json` 多一欄 `files`（`{相對路徑: sha256}`），列出安裝時寫進去的每個檔，這份記錄本身不算。原本四欄不變，`list_skills` 與 API 不變。這個檔只由目錄安裝寫；從網址裝的包自帶的，安裝時拿掉。
4. **在技能資料夾旁邊組裝**：`config/skills/.import-<隨機>`，和技能在同一個掛載，兩種安裝都用。`.` 開頭不合技能名稱，不會被列成技能；版控已忽略。
5. 從目錄安裝時連不上、對方回錯誤，改回 `NETWORK_CONNECTION_ERROR`（以前是沒有錯誤碼的 500），網址與狀態碼寫進紀錄。條目格式、檔案路徑、sha256 不對時照舊是 `VALIDATION_ERROR`，哪裡不對寫進紀錄。`repo` 只收「擁有者/名稱」，`base_path` 與檔案路徑不收 `..`、`%`、反斜線與控制字元：下載的來源要和畫面、記錄寫的相同。`base_path` 空的條目，網址不再出現雙斜線。刪除技能時一併清掉來源的快取，不然刪掉再自建同名的會亮「可更新」。
6. 目錄加入 `svg-character-redraw`（SVG 角色重繪，MIT）：AI 代理人逐檔讀過，維護者看過結果後核准，釘在 `9b745066117a90e2e2f9a5fdfb6303ee0328f6b1`。
7. **「人工已審」改說「維護者核准」**（維護者 2026-12-30 同意；技能中心的說明、禁令 55 與 `SECURITY.md` 一起改）。目錄裡的技能由維護者挑選、釘住版本，不保證有人逐行讀過：上面那個是 AI 代理人讀的，其他四個沒有找到逐行審查的紀錄。這份 ADR 裡其他地方寫的「已審」「審過的那一份」，指的都是維護者核准、釘住的那一份。

### 記錄怎麼用（給之後要比對的功能）

這次只記，沒有改任何核准或底線。要判斷「還是審過的那一份」時，下面每一條都要成立，讀不到就算不成立：

1. `.touka_source.json` 讀得到，`files` 是物件而且不是空的；每次從磁碟讀，不用載入時的快取。
2. 列出的每個檔都在、是一般檔案、sha256 相同。
3. 沒有多出來的檔。唯一不算的是技能最上層的 `.touka_source.json`；連結與不是一般檔案的東西算多出來的，空資料夾不算。
4. `__pycache__` 不另外排除，出現就不成立：裡面的編譯檔會被直接執行。
5. **現在的範本**（只看範本，`get_template_entries()`）裡有同 id、同 commit 的條目，而且逐檔相同。記錄和檔案放在一起，改得動技能的人也改得動記錄，所以不能只看記錄。

**這五條不防寫得進設定資料夾的人和靈魂**：範本也在設定資料夾裡。寫得進去的是管理員、有 Debugger 角色的（預設只有診斷用的 DebugAgent；不受專案根的保護位置限制），以及擁有者全是管理員、專案範圍又含到那裡的靈魂；它們改得動技能、記錄，也改得動範本。要用這份記錄放寬核准的功能得另外處理，例如這段對話的專案含到 Touka 的設定或程式時一律不成立，或把審過的 sha256 也放在它們寫不到的地方再比一次。

沒有 `files` 的（更新前裝的、從網址裝的、匯出再匯入的）一律不成立，補法是從目錄重裝。重裝與升級換掉整個資料夾，記錄跟著換新；上線失敗還原時，舊檔與舊記錄一起回來。

五條都成立，只代表磁碟上的檔和審過的那一份相同，不代表跑起來的每一行都審過：技能的腳本會用到技能以外的程式與檔案。用這份記錄決定要不要按核准的功能，要自己處理這一點。

### 代價與限制

- **範本撤下的條目不會從每台消失**：這台的檔是當初整份複製的，撤下後那一筆變成「只在這台才有」，照樣裝得了（和以前一樣）。不能靠撤下條目來停用一個技能。
- 從這台的檔案手動刪掉的範本條目會再出現：分不出是人刪的還是新加的。在這台的檔案改過範本條目的，以及匯入設定的 `skills_custom` 裡和範本同 id 的，都沒有作用；已經照自己那一版裝好的會亮「可更新」，升級就是換成範本那一版。
- **範本壞掉時要從同一版的 Touka 換回來，不要移走**：沒有東西會重建範本。移走之後目錄只看這台的舊檔，同 id 回到舊版本，畫面也不再有提示。
- 只在這台才有的條目沒有人審過，畫面上和範本的條目沒有分別，只有技能中心上方的說明寫明。
- 「SVG 角色重繪」要系統的 cairo 程式庫（[ADR-0388](0388-programs-for-souls-commands.md)），映像更新到有它的那一版才畫得出圖；靈魂怎麼找到技能附的檔見 [ADR-0389](0389-skill-files-and-scripts.md)。還沒有真的在 Docker 裡裝過、畫過圖。用 `python` 等直接從技能資料夾跑它的腳本，照舊每次都要人核准；2026-12-30 起教靈魂先複製進專案一次再跑，見 [ADR-0394](0394-read-skill-files-without-approval.md)。
- 用 GHCR 映像安裝的，設定資料夾是 volume，範本不會跟著映像更新，要照 `README_QUICKSTART.md` 第 4 節手動換一次。
- 組裝中途斷電會留下一個 `.import-…` 資料夾（最多約 70 MB），不影響使用，沒有人自動清；裡面有 `.mcp.json` 時，啟動檢查會多記一條警告；從原始碼建映像時會一起進去。
- 從網址安裝時，組裝的那幾秒，還沒檢查過格式的內容已經在執行器唯讀看得到的地方。那個檢查只看 `SKILL.md`，不看腳本，所以沒有少掉一道防線；名稱是隨機的，也不會列給靈魂。
- 匯出再匯入的目錄技能不再有來源，之後不會提醒有新版。
- 同一個 commit 沒有「重新安裝」按鈕，要補記錄得先刪掉再裝。

## 相關 ADR

- **ADR-0066**（Skill Anthropic 標準、真 `.skill` 安裝路徑）——本 ADR 擴充其安裝來源。
- **ADR-0072**（Skill Hub 釘版同步）——釘 commit／`.example` 種子／bootstrap 自癒的母版。
- **ADR-0033**（InfoSec：SSRF／`follow_redirects=False`）、**ADR-0069**（創建主權 Guard #29）。

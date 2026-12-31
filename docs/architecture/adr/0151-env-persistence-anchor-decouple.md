# ADR-0151: 密鑰持久化 .env 錨定 compose 目錄（與 WORKSPACE_ROOT 解耦）＋幽靈檔守衛

## 狀態

✅ 已接受（07-11 認證事故餘波 #5；維護者決定採解耦（推薦），本案只改 compose／程式，既有 .env 由部署者自行處理）

> 🔁 **2026-12-24 修訂**：只重開、沒重建容器時，空的設定用 `.env` 補，金鑰與嵌入模型以 `.env` 為準；
> 決策 3 的守衛因此更少響。見文末。
>
> 🔁 **2026-12-25 修訂**：從網頁的入口換廠商網址要同時給新金鑰，這個入口只收廠商的金鑰與網址、搜尋金鑰和
> 嵌入模型；三把自動產生的金鑰寫成變數又沒有值時改用隨機的；空白的廠商網址等於沒寫。見文末最後一節。

**部分取代 [ADR-0118](0118-setup-wizard-reliability-and-embedding-lifecycle.md)** 的
`TOUKA_ENV_FILE=/app/workspace/.env` 決策（該路徑綁 `WORKSPACE_ROOT`，此處改錨 compose 目錄）。

## 日期

2026-07-12

## 背景

維護者回報「首裝精靈沒把 HEARTBEAT_TOKEN／DISPATCH_TOKEN／TOUKA_AUTH_SECRET 寫進 .env」。
源碼＋本機 Docker 實測定位根因——**不是持久化邏輯，是路徑耦合**：

- **讀**：compose `env_file: .env` 載入「compose 目錄」的 `<repo>/.env` → proxy 讀得正確。
- **寫**：`TOUKA_ENV_FILE=/app/workspace/.env`，而 `/app/workspace` ＝ `${WORKSPACE_ROOT:-.}`
  掛載（ADR-0118）。`WORKSPACE_ROOT` 指到 repo 的上層（例如整個磁碟根）時 → `/app/workspace`
  掛成那個上層 → `TOUKA_ENV_FILE` 解析成 **幽靈 `<上層>/.env`**，只會有自動生成的 token。

三個 token 的「生成即持久化（禁令 15）」＋首裝精靈 `SetupService.apply` **都**寫這份幽靈檔
→ compose 載入的真 .env 永遠是空 token → 每次重啟重生成、登入態不穩。**寫入的 .env 與載入的
.env 靜默分歧**是病根：`WORKSPACE_ROOT`（agent 工作區、可指任意目錄）被拿來兼任「.env 持久化
位置」（必須＝compose 目錄）。任何把 `WORKSPACE_ROOT` 指向 repo 以外的使用者都會中招。

## 決策

**把「.env 持久化目標」與 `WORKSPACE_ROOT` 解耦，改錨定 compose 目錄（`env_file` 實際載入
那份 .env 的所在）。** 維護者的選擇＝「解耦（推薦），支援任意 WORKSPACE_ROOT，另加 fail-loud
守衛」。

1. **穩定掛載 compose 目錄**：proxy 新增 `- ./:/app/host_root`。`./` 恆為 compose 目錄（compose
   ＋ .env 所在），與 `WORKSPACE_ROOT` 無關。
2. **持久化改指它**：`TOUKA_ENV_FILE=/app/host_root/.env`（＝ compose 目錄的 .env ＝ env_file
   載入的同一檔）。`WORKSPACE_ROOT` 恢復單一職責（agent 工作區、可指任意目錄）。
   - **為何是『目錄』掛載而非單檔**：`python-dotenv.set_key` 以 temp 檔＋`rename` 原子覆寫；
     若 .env 本身是 bind-mount 掛載點，rename 會失敗（跨掛載邊界）。故 .env 必須是「目錄掛載內
     的普通檔」——這正是舊制寫 `/app/workspace/.env`（目錄掛載內）能成功的原因，此處沿用。
3. **fail-loud 守衛**：啟動時 `verify_env_persistence_integrity()` 偵測「幽靈檔」——若目前生效
   的探針設定鍵（API 金鑰／WORKSPACE_ROOT／SANCTUARY_DATA_PATH 等，**只來自 .env、不由 proxy
   compose `environment:` 注入**）在持久化 .env 內**一個都沒有**，即 loud `logger.error`（附修
   復指引）。**不中止啟動**（認證仍可用臨時密鑰，中止反而把可用系統變不可用）。
   - **值相符豁免**（對抗式審查 #2 修）：自動持久化的三 token（TOUKA_AUTH_SECRET／DISPATCH_TOKEN
     ／HEARTBEAT_TOKEN）若「檔內值 == 目前生效值（非空）」＝該檔確實被 env_file 載入過 → 絕非
     幽靈、直接豁免。堵真實誤報：operator 以 `-e`／`environment:` 注入 API 金鑰（探針鍵不進
     .env）、.env 只有自動生成 token 的健康部署，原判準會誤報。值比對僅於進程內、不落日誌。

## 實作

- `docker-compose.yml`／`docker-compose.ghcr.yml`（proxy）：加 `- ./:/app/host_root` 掛載；
  `TOUKA_ENV_FILE=/app/workspace/.env` → `/app/host_root/.env`；更新 root-cause-A 註解。
- `ToukaProxy/src/config.py`：新增 `verify_env_persistence_integrity(env_path, environ)`＋
  `_ENV_PERSISTENCE_PROBE_KEYS`＋`_AUTO_PERSISTED_TOKEN_KEYS`（值相符豁免）＋`_read_env_keys`
  （鍵名解析、容忍非 UTF-8 不炸啟動）。判準＝「生效探針鍵全數不在持久化檔」才報（部分重疊不算）
  ＋ token 值往返一致即豁免；缺檔/無生效鍵→回空（全新首跑不誤報）。
  `resolve_env_file_path` docstring 範例路徑更新。
- `ToukaProxy/src/main.py`：lifespan `validate_live_configs()` 後呼叫守衛（同 bootstrap 閘）。
- 文件：SSOT_MASTER_MAP／PROXY_INTERFACE／ToukaProxy README 的 `/app/workspace/.env` 更新為
  `/app/host_root/.env`＋解耦說明；ADR-0118 加 supersede 指標。

## 後果

- **正面**：持久化的 token/密鑰**恆落在 compose 載入的 .env**，與 `WORKSPACE_ROOT` 無關——
  使用者可自由把 agent 工作區指向任意目錄而不再丟金鑰；首裝精靈與自動生成走同一條正確路徑。
- **暴露面（誠實界定）**：`./:/app/host_root` 來源恆為 compose 目錄。**預設（`WORKSPACE_ROOT`
  未設）或指向 compose 目錄的超集（如本案的磁碟根 ⊇ `<repo>`）＝零新增暴露**（compose 目錄本就經
  workspace 掛載）。唯 `WORKSPACE_ROOT` 指向與 compose 目錄**互斥**的路徑（如 /mnt/other）時，
  host_root 才額外把 compose 目錄（含 .env）以檔案形式掛進容器——但**金鑰『值』本就經 env_file
  注入 proxy 程序環境**（os.environ 已含），故此為「檔案可見性」增量、非「金鑰值」新暴露。
- **三條 .env 寫入路徑一致受惠**：自動生成（`persist_generated_secret`）、首裝精靈
  （`SetupService.apply`）、設定頁（`routers/config.py` `POST /config/env`）全部經
  `resolve_env_file_path()` SSOT → 解耦一次到位，無殘留耦合的第二寫入路徑。
- **相容**：預設（`WORKSPACE_ROOT` 未設或＝compose 目錄）行為與過去一致；只有「指向 repo 以外」
  的使用者從『靜默丟金鑰』變成『正確持久化』。dev 即時掛載 `ToukaProxy/src` → 免 `--build`
  即生效；ghcr 需新映像（隨版本發佈）。
- **端到端驗證**：`docker compose config` 實測 `/app/host_root` 來源解析為 `<repo>`（compose
  目錄）、`TOUKA_ENV_FILE=/app/host_root/.env`＝真實 `<repo>/.env`（非上層的幽靈 `.env`）。

## 對抗式審查（18 項提出 → 5 項確認、全為 medium，其餘駁回）

- **已修**：守衛誤報（`environment:` 注入金鑰的健康部署被判幽靈）→ token 值相符豁免；
  非 UTF-8 .env 讀取炸例外 → `_read_env_keys`／`dotenv_values` 容忍；ghcr 標頭＋root README
  殘留 `/app/workspace/.env` 舊路徑 → 更新；heal 步驟缺 heartbeat 半邊 → 補（見下）。
- **誠實界定（native Linux 寫入邊界，pre-existing 非本案引入）**：proxy 以 appuser(1001) 執行，
  `set_key` 需在 `.env` **所在目錄**建 temp 檔＋rename——native Linux 上 compose 目錄若為宿主
  他人 uid 所有（典型 755），寫入 PermissionError → `persist_generated_secret` 捕捉、loud log、
  回 False → token 該窗不持久（**症狀同病根不同**；守衛只抓「寫錯檔」模式、抓不到「寫不進」
  模式——後者已由 persist 自身 log）。**舊制同界限**（`${WORKSPACE_ROOT:-.}` 預設＝同一 compose
  目錄），Windows/Docker Desktop（維護者的平台）不受影響。緩解＝operator 給 compose 目錄 uid 1001
  寫權或 `user:` 覆寫；根治（root entrypoint chown 後 drop）與 ADR-0150 同款、屬另案。

## 限制與邊界（誠實界定）

- 守衛為 **log-only**（不中止啟動）；且採「全數不符才報」＋值相符豁免的保守判準——若使用者把
  「部分」金鑰放 compose `environment:`、「部分」在 .env，可能不觸發（避免誤報的取捨）。解耦
  本身才是治本，守衛是安全網。
- **既有部署的收拾（部署者自行處理）**：本案只改 compose／程式，既有的 .env 由部署者自行處理。步驟：
  1. `docker compose up -d`——proxy 配置變更（新掛載＋env）會自動重建，三 token 自動生成並寫入
     **真** `<repo>/.env`（一次性：TOUKA_AUTH_SECRET 由臨時轉持久＝該次既有登入態失效、需重登）。
  2. `docker compose up -d touka-heartbeat --force-recreate`——heartbeat 的 env_file 值是「容器
     建立時」快照，步驟 1 當輪它拿到的仍是舊（空）HEARTBEAT_TOKEN；重建一次讓它讀到新 token，
     proxy／heartbeat 兩端才對齊（對抗式審查 #5）。
  3. 上層的幽靈 `.env` 可刪；指到上層的 `WORKSPACE_ROOT` 可保留（解耦後已安全）或改回 `<repo>`
     （建議，縮小 workspace 掛載面）。

## 相關

- [ADR-0118](0118-setup-wizard-reliability-and-embedding-lifecycle.md)（本案部分取代其
  `TOUKA_ENV_FILE=/app/workspace/.env` 決策；`resolve_env_file_path` SSOT／`apply_runtime_env`
  即時生效沿用不變）
- [ADR-0150](0150-heartbeat-config-dir-mount.md)（同一類病根：gitignore 的執行期檔在乾淨環境
  缺席／路徑錯配；本案為其姊妹修復）
- 07-11 認證事故餘波清單 #5

## 2026-12-24 修訂：只重開時也讀得到 `.env` 現在的值

**原因**：容器的環境變數在建立時就固定，`restart` 或重開機都不會重讀 `env_file`。第一次安裝時
`.env` 的三把金鑰與廠商金鑰是空的，Proxy 啟動後才產生並寫回；之後只重開，環境仍是空字串，空字串贏過
`.env`，Proxy 就再產生一把、蓋掉原本的（登入全部失效、心跳對不上）。在設定頁換過的廠商金鑰、嵌入模型
也會變回舊的。

**決策**（`config._use_env_file`，在 `Settings()` 之前跑；bootstrap 關閉時不做事）

1. 環境裡有這個鍵、但值是空的：用 `.env` 的值補上。`usable_secret` 對空值也先看 `.env`（ADR-0251 D5）。
2. 有設 `TOUKA_ENV_FILE` 時（內附的 `docker-compose.yml`、`docker-compose.ghcr.yml` 都有設），下列設定
   以 `.env` 為準，環境有值也換掉：`TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、`EMBEDDING_MODEL`、各廠商金鑰與
   Tavily 金鑰。沒設時環境照舊優先。
   - `HEARTBEAT_TOKEN` 不列：心跳容器也拿著舊值，只換 Proxy 會讓兩邊互相拒絕。
   - OAuth 管理金鑰只補空值。
3. **有設 `TOUKA_ENV_FILE` 時，廠商金鑰和它的網址一定來自同一處**（OpenAI、LiteLLM、DeepSeek），否則金鑰會
   送到別人的網址；沒設時只管補空值的那一種：

   | `TOUKA_ENV_FILE` | 情況 | 金鑰用 | 網址用 |
   |---|---|---|---|
   | 有 | 兩邊都沒有能用的金鑰，環境有網址 | 不動 | 不動 |
   | 有 | 兩邊都沒有能用的金鑰，環境沒有網址 | 不動；是註解或變數補出來的就明寫空字串 | `.env` 的；沒寫就是預設 |
   | 有 | `.env` 有金鑰，網址相同 | `.env` | `.env`（沒寫就明寫預設） |
   | 有 | `.env` 有金鑰，網址不同 | 環境的；沒有就明寫空字串 | 環境的 |
   | 有 | 只有環境有金鑰 | 環境的 | 環境的；沒有就明寫預設 |
   | 有 | 環境只有網址，`.env` 有寫金鑰但不能用（寫成變數等） | 明寫空字串 | 環境的 |
   | 沒有 | 環境的金鑰是空字串、`.env` 有，網址相同 | 補 `.env` 的 | 不動 |
   | 沒有 | 同上，但網址不同 | 維持空 | 不動 |
   | 沒有 | 環境的金鑰不是空的，或沒有這個鍵 | 不動 | 不動 |

   「網址相同」＝環境沒寫網址，或和 `.env` 的只差結尾斜線；`.env` 沒寫網址時拿預設網址來比。空字串當成
   沒寫，網址是空字串時照第 1 點補。最後一列照舊，保留「金鑰在系統環境、網址在 `.env`」的本機用法。
   這六個鍵名不分大小寫（`Settings` 也不分）：`.env` 或環境裡同一個鍵有幾種寫法時取最後一個，它是空的
   就當成沒有值。其他鍵名要大寫。
4. 記憶套件匯入得比 `config` 早，會先把 `.env` 缺的鍵補進環境，之後分不出是容器給的還是檔案補的。所以
   `main.py` 最先匯入 `core/bootstrap.py`，記下啟動當下有哪些鍵（`STARTUP_ENV_KEYS`）；第 3 點有設
   `TOUKA_ENV_FILE` 時，「環境」只算這些鍵。不放在 `src/__init__.py`：執行器容器也會先跑它，那裡不該
   多載入檔案或讀環境變數（ADR-0272、禁令 66 ⑥）。
5. `.env` 裡空白的、只有註解的、歷來公開過的、含 NUL 的（寫到一半斷電）、含 `$` 的值當成沒有值，不補空值，
   也不會蓋掉環境裡好的金鑰。
   - 只有註解：`鍵=   # 說明`，compose（v5.8.1 實測）與 python-dotenv 都把那句註解讀成值。整個值是 `#` 後面
     接空白、中文或什麼都沒有才算註解，加了引號也算；`#abc` 是一般的值。環境裡的值是註解時（容器照 compose
     的讀法建立），`.env` 有能用的值就用它補；沒有的話，三把自動產生的金鑰（`usable_secret`）與上表的金鑰
     也當成沒有值，其他廠商金鑰照舊用，那家只會回金鑰錯誤。設定頁與精靈不收這種值。
   - NUL 放不進環境變數，硬放會讓啟動一直失敗。
   - `$` 多半是參照主機變數（`TOUKA_AUTH_SECRET=$MY_SECRET`、`${MY_SECRET:-備用值}`）。只有 compose 展開得了，
     容器裡讀到的不是部署者要的值。看的是展開前的寫法。
   - 三家的網址照 python-dotenv 展開後的值用。用到的 `${名稱}` 有一個沒有值就留原文，不用備用值
     （`${名稱:-備用值}`），也不當成「沒寫網址」：部署者的主機上可能有值，補成備用值或官方網址會把閘道的金鑰
     送過去。留原文的結果是照容器的那一組；容器也沒有網址時，經這個網址的對話連不上，log 會寫是哪個鍵。
     「有值」＝啟動時環境裡有、或 `.env` 前面的行算得出來，不能是空的；網址參照自己的也照這條。
     沒設 `TOUKA_ENV_FILE`、環境裡沒有金鑰或網址時照舊由 `Settings` 自己展開，備用值會生效。
   - 有寫、但 Touka 不知道值的網址也這樣處理，不當成沒寫：`鍵: 值`、只有鍵名（主機的值；這兩種只有 compose
     懂）、含 NUL 的。判斷用 python-dotenv 的解析器一行一行看，不另外比對文字：同一個網址寫好幾行時以最後一行
     為準，參照的變數要在它上面；註解、改了名的鍵（`…_URL.bak`）、多行引號裡的字都不是那個鍵。
   - 檔頭有 BOM（記事本會加）時，`config` 與記憶套件讀 `.env` 都照樣讀得到第一行，有沒有設 `TOUKA_ENV_FILE`
     都一樣。
   - 只管容器建立時已經有的鍵名（內附的 compose 用 `env_file`，`.env` 裡有的鍵都有）。沒用 `env_file` 或
     `--env-file` 載入 `.env` 的部署，金鑰要直接寫值。
6. 第 2、3 點換掉環境的值，或因為網址不同而沒採用 `.env` 的金鑰時，各記一行警告，只寫鍵名。沒有值的
   變數讓網址留原文、而且真的在用時也記。只有「容器有網址、`.env` 的寫成變數」不列：它本來就要重建才會變，
   照警告做也不會消失。
7. 真正在用的 `.env` 已經存在時，啟動不再從範本在根目錄另外複製一份（ADR-0209）：以前只有
   `ToukaProxy/.env` 的安裝會多出一份空的根目錄 `.env`，下次啟動改讀它，設定看起來全部不見。

**後果與限制**

- 決策 3 的守衛看到「檔內值＝目前生效值」就當成健康。補值之後兩邊一定相同，所以它幾乎不會再響；沒有改成
  比對補值前的環境，因為那會把「金鑰由 `environment:` 給」的誤報帶回來。
- 用 `environment:`、`-e` 或 shell 變數另外給第 2 點那些值的部署，優先序反過來，`.env` 贏。嵌入模型因此換掉
  時，側欄的警告會說要改 `.env`。重新嵌入工具讀的是環境變數，兩邊不同時會挑到另一個模型，所以警告要求
  加上 `--model`。
- 有設 `TOUKA_ENV_FILE`、網址用 `environment:` 或 `-e` 給、`.env` 只有金鑰：網址不是預設的那個時，算網址
  不同，不會用 `.env` 的金鑰（猜錯會把金鑰送到別人的網址）。用 `env_file`／`--env-file` 載入 `.env` 的，
  重建就會用到；沒載入的，重建也一樣，那家會一直沒有金鑰。解法是把同一個網址也寫進 `.env`。
- 容器建立時沒有網址、之後才在 `.env` 加上網址：只重開就會用新網址，配的是 `.env` 裡的金鑰（兩個都來自
  `.env`）。金鑰還沒換時，舊金鑰就會送到新網址，所以要兩個一起改好再重開。
- 金鑰用 `environment:` 給、網址只寫在 `.env`，而且有設 `TOUKA_ENV_FILE`：改用預設網址並記警告。
  `env_file` 有正常載入時環境本來就有網址，不會這樣。
- 在畫面清掉的廠商金鑰，只重開會再回來，重建才真的清掉：分不出是清掉的還是環境另外給的。
- 在 `environment:` 給空字串來關掉某個設定，不再有效。
- 「成對」只管啟動時用哪一組。~~設定頁存的金鑰照舊立刻生效，配的是執行中的網址~~（2026-12-25 修訂：設定檔裡的
  網址和執行中的不同時，新金鑰等重開才用）；要換網址時兩個都直接改 `.env` 再重建容器（容器裡已經有別的網址
  時，只重開會照舊用那一組）。
- 含 NUL 的行如果是環境裡沒有的鍵，記憶套件載入 `.env` 時會丟錯、啟動不了（以前就這樣），要手動修好
  `.env`。Touka 自己寫 `.env` 一般是整份換掉；資料夾不能建新檔時才就地寫。
- `HEARTBEAT_TOKEN` 換過之後，Proxy 和心跳兩個容器要一起重建。
- 金鑰或嵌入模型的值含 `$` 時一律照容器的，改了要重建才生效；容器裡是空的（主機變數沒設）時當成沒有金鑰，
  三把自動產生的金鑰照舊產生新的寫回。
- 沒設 `TOUKA_ENV_FILE`、自己掛 `ToukaProxy/.env` 又沒寫 `EMBEDDING_MODEL`：以前靠多複製的那份範本讀到 e5，
  現在要自己明寫，否則用內建的英文模型。同一份範本的 `SECURE_COOKIES=false` 也不再帶進來，改用程式預設的
  `true`：用 http 開 localhost 以外的網址時，瀏覽器不存登入 cookie，每次重新整理都會登出，要自己明寫。
- 環境有舊的 `GROK_API_KEY`、`.env` 只有新的 `XAI_API_KEY` 時，仍先用舊的。
- ~~OAuth 金鑰做過輪替後只重開，已退役清單可能還是舊的~~（2026-12-26 已修：OAuth 的金鑰整組以 `.env` 為準，見 ADR-0206
  的同日修訂）。
- 抄自範本的假金鑰當成有值。
- 設定精靈收到剛好等於遮罩字串的值時不寫入，也不會說明（和設定頁相同）。

## 2026-12-25 修訂：換廠商網址要同時給新金鑰；猜得到的自動金鑰改用隨機的（大審查第 4 批）

**原因**：上一節只管啟動時用哪一組。從網頁的入口（`POST /config/env`，管理員）換廠商網址時，存好的金鑰會跟著
送到新的網址，沒有任何提示；這個入口也能改畫面上沒有的設定。另外，三把自動產生的金鑰寫成變數、這裡又沒有
那個變數時，用的是那段字面或備用值，不是秘密。

**決定**

1. `POST /config/env` 只收 12 個名稱：七把廠商金鑰（`registry.known_provider_key_names()`）、三個廠商網址
   （`config.PROVIDER_KEY_URLS`）、`TAVILY_API_KEY`、`EMBEDDING_MODEL`。其他設定直接改設定檔。
2. 換了 OpenAI、LiteLLM 或 DeepSeek 的網址，要同時給那一家的新金鑰。沒給就整筆拒絕：409
   `SECRET_REENTRY_REQUIRED`，一次列出所有要重填的金鑰，`.env` 不變。寫入前判斷一次，拿到檔案鎖、重讀後再判斷
   一次。判斷只寫在 `utils/env_line.keys_to_reenter`（純函式）；「是不是同一個去處」用
   [ADR-0361](0361-settings-files-are-not-lost.md) 修訂的 `same_destination`。
   - 看的是重開之後真正生效的值（`effective_values`，讀法和啟動時相同）：鍵名不分大小寫，以最後一行為準。
     大小寫不同的兩行值也不同時，用哪一行要看作業系統，當成看不出來。
   - 網址寫成變數時看不出指到哪裡：這次寫了任何一家的網址，就當成換了。
   - 換了網址，而新金鑰寫進去之後生效的仍然不是它（檔案後面還有同一個鍵的舊行），一樣拒絕。
   - 反過來也拒絕：這次填的網址重開後不會生效（檔案後面還有同一個網址的舊行，或網址由下一點的別處決定），
     不然新金鑰會送到舊的網址。這一條不看有沒有金鑰、有沒有給新的。
   - 沒設 `TOUKA_ENV_FILE` 時，重開後用的可能是別處那一份，寫進設定頁的 `.env` 也換不掉：啟動時系統環境變數
     裡就有這個名稱（空的不算，會改用設定檔的值），或記憶套件先讀到的是另一個 `.env`（例如專案根目錄那一個，
     `config_utils.FIRST_ENV_FILES`；啟動時就在的才算）而且裡面有值。那個檔在 Touka 開著時變成讀不出來的
     （例如存成 Big5），當成有值。金鑰是這樣時，先看這一條，再看現在有沒有金鑰、有沒有給新的。
3. **新金鑰等網址生效才開始用**：寫入之後，設定檔裡這一家的網址和執行中的不同時，新金鑰只存檔，不套用、也不拿去
   試；`key_probe` 回 `pending_restart`，畫面會說要重建容器。清空金鑰照舊立刻生效。網址是系統環境變數給的，
   重開也不會變，不用等；是另一個 `.env` 給的，就拿那個檔現在寫的網址來比，讀不出來就等重開。
4. **猜得到的自動金鑰不採用**：`TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、`HEARTBEAT_TOKEN` 在 `.env` 裡整個值是
   `$名稱` 或 `${…}`，而且現在用的就是那段字面或備用值時（`config._unfilled_reference`），`usable_secret` 當成沒有
   值，照既有流程自動產生並寫回。
   - 不受影響：啟動時環境裡已經有這個鍵（內附的 compose 會把變數換成值再給）、bootstrap 關閉、單引號包住而且
     沒有大括號的（`'$abc'` 是使用者自己選的值）、變數給的就是這個值、現在用的是別的值（例如 Touka 開著時才把
     那一行改成變數：沿用現在的，下次啟動再看）。
5. **空白的廠商網址等於沒寫**：空的或只有註解的，啟動時補成預設網址，有沒有設 `TOUKA_ENV_FILE`、有沒有設定檔都
   一樣。寫成變數的不算沒寫，不會補成官方網址，寫在記憶套件先讀到的另一個 `.env` 裡也一樣。變數怎麼展開照
   2026-12-24 修訂的第 5 點；由 `Settings` 自己展開的（備用值會生效），用的是補預設網址之前的環境，所以網址寫成
   跟著另一家的、而那一家沒寫時，不會變成那一家的官方網址。例外：有設 `TOUKA_ENV_FILE`、只有容器的環境有這一家
   的金鑰時，照 2026-12-24 修訂的表用預設網址，並留警告。
6. 寫 `.env` 的入口不收前後有特殊空白（例如全形空白）的值：讀回來時會被去掉，用的和存的就不同。從網頁填的金鑰
   送出前已經去掉前後空白，不會遇到。

**後果與限制**

- 照提示重填仍會被拒的兩種情況：同一把金鑰或同一個網址在檔案裡寫了兩行，要打開 `.env` 刪掉舊的那行；沒設
  `TOUKA_ENV_FILE`，而系統環境變數或先讀到的另一個 `.env` 裡有這把金鑰或這個網址，要直接改那一處。
- 金鑰不是放在 `.env`、而是由容器的環境另外給的部署，也請直接改設定檔，並自己確認網址和金鑰是同一家。直接改檔案
  不經過這些判斷。
- `.env` 的廠商網址寫成變數時，每次存那一家的金鑰都會說要重建容器。
- 只有一部分是變數的值（例如 `abc$NAME`）照字面用。
- 三把金鑰換成隨機的之後，所有人要重新登入一次；`HEARTBEAT_TOKEN` 換過時，Proxy 和心跳要一起重開（容器要一起
  重建）。`TOUKA_AUTH_SECRET` 換掉之後，用驗證碼 App 做本人驗證的帳號（ADR-0352）原本的驗證碼會失效，只能用恢復碼、
  通行密鑰，或由管理員重設；更新日誌寫明更新前要先確認。
- 用內附的 compose、又寫了備用值（`${名稱:-備用值}`）的，程式收到的已經是備用值，看不出來，會照用；要自己改成
  直接寫值。
- 三把金鑰只看設定頁寫的那個 `.env`。不用 Docker、又寫在另一個 `.env`（例如專案根目錄那一個）的變數不會換成
  隨機的，請直接寫值。兩個檔都寫成變數時，第一次啟動換成隨機的，再開一次又回到另一個檔的備用值，兩個都要改。
- 沒設 `TOUKA_ENV_FILE` 時，啟動之後才新增的另一個 `.env` 不會列入決定 2、3 的判斷。
- 看不出是「沒寫」還是「變數沒有值」、一律當成沒寫而用預設網址的兩種情況：環境給的網址是空的，而設定檔裡沒有這一家的
  網址（或沒有設定檔），有沒有設 `TOUKA_ENV_FILE` 都一樣；沒設 `TOUKA_ENV_FILE`，`ToukaMemory/.env` 和專案根目錄的
  `.env` 都在，而網址寫在根目錄那一個。請把網址直接寫進設定檔。

**測試**：`tests/unit/test_env_provider_url_security.py`、`tests/unit/test_env_restart_security.py`、
`tests/unit/test_env_line_break_security.py`、`ToukaChat/e2e-real/provider-key-pending-restart.spec.ts`。

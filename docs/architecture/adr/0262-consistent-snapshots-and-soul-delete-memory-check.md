# ADR-0262：系統快照一致且不互蓋、快照路徑單一來源；刪除靈魂前要先清記憶

- 狀態：✅ 已接受（維護者 2026-10-15 核准記憶系統第二批計畫，刪除靈魂時還有記憶就要求先重置；記憶系統第二批段 6；[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md) 修訂：`child_python_env()` 回傳完整環境〔含金鑰〕，隔離邊界〔`sandbox_kernel/**`、`services/isolation/**`〕不得使用它、`get_full_env` 或 `get_clean_env`；[ADR-0287](0287-hold-heartbeats-during-destructive-ops.md) 修訂決策 9：刪除整段持有破壞性操作鎖、還有心跳在跑回 409、清完家目錄再查一次、取消註冊照實回報；2026-12-26 補記擴大決策 2：對話庫與舊對話庫也取一致複本，先抄對話庫）
- 日期：2026-10-15
- 決策者：維護者
- 影響範圍：ToukaProxy（`scripts/manage_backup.py`、`services/system_backup.py`、`services/backup_scheduler_service.py`、`services/dispatch_supervisor.py`、`routers/system.py`、`routers/souls.py`、新 `services/agent_reset/delete_guard.py`、新 `utils/child_env.py`、`config/errors.json.example`）＋ ToukaMemory（`factual.py`、`vector.py`）＋ ToukaChat（`AgentDataResetCard.tsx`、`lib/error_handler.ts`、i18n、`lib/error_codes.ts` 產生檔）
- 相關：ADR-0030（sqlite3 匯入白名單）、ADR-0052（多 `.env` 根目錄偵測）、ADR-0082（dispatch 子程序）、ADR-0104（重置前先備份）、ADR-0109（自動備份排程：檔名改到秒，前綴與保留策略不變）、ADR-0113（每靈魂重置）、ADR-0142（刪除靈魂步升）、ADR-0151（容器裡 `.env` 在 `/app/host_root`）、ADR-0254（還原狀態端點）、ADR-0256（事實庫是正本、升級備份），決策都不變

> 🔧 **[ADR-0326](0326-deleted-soul-leftovers-not-inherited.md) 修訂（2026-11-20）**：刪除靈魂的範圍多了統計（鎖內刪，刪不掉列進 `skipped`）與心跳排程（放開鎖之後刪，連不上只記警告）；身分設定寫不進去時取消註冊照實回報 `identity_override` 失敗。記憶檢查與先後不變。

## 背景

系統快照（`manage_backup.py` 打包的 zip）與重置前的「先備份」一直沒有真的運作：

1. **腳本路徑錯**：`system_backup._backup_script()` 與 `routers/system._get_scripts_dir()` 指向 `<repo>/scripts/manage_backup.py`，腳本實際在 `ToukaProxy/scripts/`。手動快照、排程快照、設定匯入前與重置前的快照全部以「Backup script missing」失敗；每靈魂重置與 DebugAgent 重置都要先備份，所以一律中止、什麼都沒刪。
2. **容器裡做不出來**：映像沒有 `.env`（`.dockerignore`），容器裡的 `.env` 掛在 `/app/host_root/.env`；腳本從自己的位置往上找含 `SANCTUARY_DATA_PATH` 的 `.env` 找不到。就算找到，`SANCTUARY_DATA_PATH` 是給 compose 用的宿主路徑，容器裡的資料在 `/app/data`；快照寫到的 `/app/backups` 也沒有掛載，容器重建就消失。
3. **資料路徑對不上時會產生空快照**：腳本在資料根不存在時靜默跳過整個資料區，快照照樣「成功」。重置前的快照若是這種空快照，接著真的刪資料，就沒有還原點。本機 `SANCTUARY_DATA_PATH` 與 Proxy 實際用的 `MEMORY_APP_DATA_DIR` 不一致時也會這樣。
4. **同名互蓋**：檔名只到分鐘、用 `"w"` 開檔，同一分鐘做兩份會蓋掉前一份。
5. **複製到寫一半的資料庫**：快照直接讀執行中的 `core_memory.db` 與 Qdrant 各 collection 的 `storage.sqlite`（連 `-journal` 一起），可能夾到未提交的頁面；Qdrant 的 `meta.json` 與 collection 資料夾也可能對不上。
6. **快照失敗回應帶腳本 stderr**：`SYSTEM_BACKUP_FAILED` 的 `error_output` 是腳本 stderr 原文，經 API 回給前端，可能含絕對路徑與像金鑰的字串（禁令 23）。
7. **刪除靈魂不清記憶**：`DELETE /v1/souls/{id}` 只清人格、設定與註冊；刪完後重置會拒絕（重置要求靈魂存在），記憶變成孤兒，同名新靈魂會接手舊記憶。

## 決策

1. **檔名不互蓋、原子發布**：檔名 `{prefix}_YYYYmmdd_HHMMSS.zip`，同一秒撞名加 `_2`、`_3`…。先寫到同資料夾的 `.{stem}.*.partial`（不符 `*.zip`，清單、下載、排程都看不到）並 fsync，再以 `O_EXCL` 佔一個沒人用過的檔名、用暫存檔取代自己剛佔的空檔。絕不覆蓋既有快照；失敗時刪暫存檔。
2. **SQLite 一致複本**：`core_memory.db` 與 Qdrant 各 collection 的 `storage.sqlite` 用 SQLite backup API 取複本（來源開唯讀連線、絕不改動；有寫入交易時等它結束，拿到的是某個提交點），複本 `integrity_check` 不是 `ok` 就失敗。`core_memory.db` 旁的 `-journal`／`-wal`／`-shm` 不收。helper 是 `FactualStore.copy_sqlite_snapshot`，放在 factual.py 是因為 sqlite3 只能在禁令 11 的白名單檔匯入；不加 noqa、不改白名單，也不經 `get_resource_proxy()`（快照子程序不載入 Proxy）。〔2026-12-26 補記：對話庫與舊對話庫也這樣取。〕
3. **Qdrant 以 `meta.json` 為準**：只收 `meta.json` 列出的 collection；複製前後讀到的 `meta.json` 要一字不差，不一樣就重來（最多 5 次），一直在變就讓快照失敗。`.lock` 與沒列在 meta 的殘留資料夾不收。列了但沒有 `storage.sqlite` 的 collection 照實不收它的 storage，還原後 QdrantLocal 自動建一份空的、打得開（QdrantLocal 建 collection 時就會建出空的 `storage.sqlite`，這是例外狀況）。
4. **路徑單一來源**：腳本 `system_backup.backup_script()`（`ToukaProxy/scripts/manage_backup.py`）；快照目錄 `system_backup.backup_dir()`；`routers/system._get_backup_dir` 與排程的 `backups_dir` 是它的別名，快照、清單、下載、刪除、還原、排程清理共用。
5. **Proxy 把路徑交給腳本，不讓它猜**：快照與還原都傳同一組 `--data-root`（`resource_manager.get_base_path()`）、`--env-file`（`resolve_env_file_path()`）、`--config-dir`、`--output-dir`（`system_backup.script_path_args()`）。四個參數要一起給；腳本收到參數就不往上找 `.env`，資料根不存在就失敗——不會產出不含資料的快照，重置因此中止、什麼都不刪。還原把 `.env` 寫回參數給的位置、資料寫進參數給的資料根。手動執行腳本（不給參數）維持舊的猜路徑行為。
6. **快照目錄＝`.env` 所在資料夾的 `backups`（不動 compose）**：容器裡是 `/app/host_root/backups`，也就是宿主 compose 目錄的 `./backups`，容器重建不消失；本機整合模式是 repo 根的 `backups`，和以前相同。
7. **子程序 PYTHONPATH 一個來源**：新 `src/utils/child_env.child_python_env()` 回傳 `settings.get_full_env()` 的複本，PYTHONPATH 依序是 PROXY_ROOT、`ToukaMemory/src`、原本的值（去重保序）。dispatch 子程序、快照、還原三處共用；dispatch 原本那段寫法換成呼叫，行為不變。理由：子程序已經是同一個直譯器（`sys.executable`），但 memory_server 不是安裝的套件（`ToukaMemory/pyproject.toml` 的 `package = false`），只能靠 PYTHONPATH 找到，改用 `-m` 也解決不了；先例是 `DispatchSupervisor.build_child_env` 原本的同一段寫法，Docker 映像的 `ENV PYTHONPATH` 與 `ToukaProxy/run_proxy.ps1` 本來也這樣設。
8. **快照失敗不回腳本輸出**：`SYSTEM_BACKUP_FAILED` 只帶錯誤碼；stderr 先經 `utils/secrets.redact_secrets_from_content` 消毒，再只寫伺服器 log（禁令 23）。還原失敗本來就只記狀態與錯誤碼（ADR-0254）。
9. **刪除靈魂前檢查記憶**：步升、不可刪名單、路徑監獄之後，事實庫該 ID 任何狀態的列（含已封存、待補索引）、向量點、或向量 collection 還在（空的也算）就回 409 `SOUL_MEMORY_NOT_RESET`（1408，附 `facts`、`vectors`、`vector_collection`），什麼都不刪；記憶系統不可用、無法確認時回 503 `SOUL_MEMORY_CHECK_FAILED`（1409），不刪。用 `MemoryManager.count_agent_memory` 與新的 `VectorStore.has_agent_collection`，Guard #45 基準不變。〔ADR-0287 修訂：整段持有破壞性操作鎖並標記目標，和重置、清除互斥；還有心跳在跑就叫它停下、回 409 `SOUL_HEARTBEAT_RUNNING`；清完隔離家目錄後再查一次記憶與活動紀錄；取消註冊有一步失敗回 500 `SOUL_UNREGISTER_INCOMPLETE`。〕
10. **畫面講清楚**：刪除被擋時顯示「這個靈魂還有記憶，請先到『代理人資料重置』重置它，再刪除」；重置因快照失敗中止時，重置卡顯示「系統快照沒有做成，所以這次重置沒有執行，什麼都沒刪。你的操作沒有錯」（前端依錯誤碼 `SYSTEM_BACKUP_FAILED` 選文字，後端錯誤碼不變）。

## 後果

- 重置前的「先備份」第一次真的會做出含資料的快照；做不出來就不刪。以前在本機與容器裡都沒成功過，所以沒有舊快照要搬。
- 快照位置綁在 `.env` 位置上：本機獨立模式（工作目錄在 `ToukaProxy` 底下、沒設 `TOUKA_INTEGRATED`）會變成 `ToukaProxy/backups`（`.gitignore` 的 `backups/` 不限層級，已忽略）。在容器裡另掛 `/app/backups` volume 的做法留作之後的候選（要動兩份 compose 與 GHCR 的 `permission_init.py`）。
- 腳本現在會載入 `memory_server.factual`：手動執行時 PYTHONPATH 要含 `ToukaMemory/src`，沒有時一開始就失敗、不會產出半份快照。
- 快照中途當機會在 `backups` 留下 `.*.partial` 或 `.snapshot-*` 暫存（不符 `*.zip`，畫面看不到），要手動刪。
- 刪除前檢查對所有 ID 生效：本變更前就被刪掉、只剩孤兒記憶的 ID，要「重建同名靈魂 → 重置 → 刪除」才能清（重置要求靈魂存在）。
- Qdrant collection 名把非英數字元換成 `_`，只差符號的兩個 ID 共用一個 collection：其中一個還有向量時另一個刪不掉，重置會一起清掉（既有問題，另案處理碰撞檢查）。
- 刪除前還沒檢查活動時間軸（事件表）；事件表做好後再補。〔ADR-0267 已補：記憶檢查之後再查活動事件，還有就同樣 409 `SOUL_MEMORY_NOT_RESET`（detail `activity_events`），讀不到 503。〕
- `ui_sessions.db`、`feedback.db`、`legacy_history.db` 等其他 SQLite 仍直接複製，不在本次範圍。〔2026-12-26 補記已改成一致複本。〕
- 還原子程序沒有攔截輸出，它的 stderr 直接流進伺服器自己的 stderr、沒有消毒；不經過任何 API 回應。
- 測試：`tests/unit/test_snapshot_consistency.py`、`test_backup_paths_ssot.py`、`test_backup_error_output_security.py`、`test_soul_delete_memory_guard.py`；前端 `AgentDataResetCard.test.tsx`、`SoulStudio.crud.test.tsx`。

## 補記：發布失敗不留下空檔（2026-10-25，舊審查報告丙-1）

- 原本先用 O_EXCL 佔正式檔名、再把暫存檔改名過去；改名失敗時只刪暫存檔，0 位元組的佔位檔留著。排程修剪只看 mtime 數份數，這個空檔被算成一份，結果少留一份真的備份；清除時它也被記成 `not_needed`。拿它還原時打不開、什麼都不寫（安全方向）。
- 改成：改名遇 `PermissionError` 重試 3 次、間隔 0.5 秒（和 `memory_scrub/swap.py` 同值，腳本不載入 Proxy，測試核對兩邊一致）；仍失敗時，佔位檔仍是 0 位元組才刪掉，再把原本的錯誤往外丟（已經不在就略過，刪不掉只印警告），磁碟上不留 `.zip`；暫存檔本身被占用、刪不掉時可能留下 `.partial`（只印警告、原本的錯誤照樣往外丟；它不在清單上、修剪不算，記憶清除會掃掉），腳本回非 0、`create_backup` 照舊回 `SYSTEM_BACKUP_FAILED`、重置照舊中止。改名成功後在 POSIX 上 fsync 資料夾（Windows 略過），失敗只警告、備份仍算完成。
- 排程修剪時 0 位元組的自動備份不算份數、直接刪；人工備份的 0 位元組檔不動。Proxy 的每條備份路徑都經 `run_backup_job` 的備份鎖，修剪碰不到正在佔的檔名；只有人手動用命令列以自動備份的前綴執行時例外，後果也只是那次改名到不存在的目標、照樣成功。
- 沒採用 `os.link` 發布（遇到同名就失敗、不需要佔位檔）：bind mount 上不一定支援硬連結。
- 測試：`tests/unit/test_snapshot_consistency.py`（改名一直失敗時資料夾是空的、失敗幾次後成功並照常數等待、最後一次仍失敗就放棄且不再等、其他錯誤不重試、等待中按 Ctrl+C 也清乾淨、佔位檔已不是空的就不刪、佔位檔或暫存刪不掉時丟出的仍是原本的錯誤並警告、佔位檔已消失不警告、重試常數和 swap 一致、只在 POSIX 對資料夾 fsync、改名後才 fsync 並關掉 fd、fsync 失敗只警告）、`tests/unit/test_backup_scheduler.py`（0 位元組的自動備份不算份數）；兩輪共 21 個突變全紅。

## 補記：對話庫與舊對話庫也取一致複本，先抄對話庫（2026-12-26）

兩個原本就有的弱點，都用會紅的測試重現過：

- 資料根的 `*.db`（`ui_sessions.db`、`feedback.db`）、每個靈魂的舊對話庫 `legacy/<靈魂>/legacy_history.db`，和搬走的 `retired/legacy/**/legacy_history.db` 是直接複製檔案。剛好在寫的時候，備份裡會有還沒提交的內容，數量和內容對不上。
- 舊對話庫排在對話庫前面抄。滑動視窗剪裁先寫進舊對話庫、再從對話庫拿掉；剛好落在兩次複製中間時，那一段兩邊都沒有，還原後就不見了。

改成：

1. **這些庫也用 `FactualStore.copy_sqlite_snapshot` 取一致複本**（`live=True`）。一次抄 `LIVE_COPY_STEP_PAGES` 頁（1,024 頁，約 4 MB）就放開鎖，存檔最多等一段抄完。一段不能大：Docker 掛載的 Windows 資料夾一秒只抄得了約 8 MB，而對話存檔最多等 5 秒、「等你回來」清單只等 1 秒。中途有人存檔就從頭抄；重來與等不到鎖（第一次等 5 秒）合計超過 `LIVE_COPY_MAX_SETBACKS` 次就放棄。記憶庫與 Qdrant 的抄法不變。
2. **先抄資料根的庫，再抄其他資料夾**。剪裁落在中間時最多兩邊都有；搜尋本來就會去掉重複的（ADR-0305），再剪一次時封存也只新增沒有的（同一個 id 不覆寫）。
3. **抄不成就照原樣複製那個檔，不讓整份備份失敗**：壞掉、一直鎖著、一直有人存檔、當掉留下 journal（唯讀連線收不了）。腳本印 `WARNING: data/<檔名> was copied as it is and may be incomplete: <原因>`；Proxy 做的備份把它寫進伺服器 log（`Backup script: WARNING: …`，先消毒；檔名照 ADR-0352 的 `safe_text`，中文會變成 `\x..`），以前成功時腳本的警告會不見。連直接複製也讀不到時照舊整份失敗。記憶庫壞掉照舊失敗。
4. **旁邊的 `-journal`／`-wal`／`-shm`**：抄成一致複本就不收（跟著還原會把好的庫改壞）；照原樣複製時照舊一起收，而且緊接在自己的庫後面抄（中間隔著別的檔、又換了一筆交易，兩個就對不上），還原後打開會自己修好。列出之後、輪到它之前就消失的不算錯；剛好在確認還在和打開來抄之間消失，整份備份仍會失敗，再備份一次即可。資料根的從來不收，還原也不認。
5. **不碰來源**：只開唯讀連線。WAL 模式又沒有人開著的庫，唯讀打開也會在旁邊留下兩個檔，所以不打開、照原樣複製；沒人開著時內容都已經合併進檔案，只有當掉過的才會缺。Touka 在備份範圍裡的庫都不用 WAL；用 WAL 的只有 MCP 授權登入的兩個（在設定資料夾），它們連同金鑰照舊不進備份（ADR-0206、0207）。
6. zip 裡的路徑與檔名、還原的做法都不變；新舊版的備份可以互相還原。

一起看過、沒有改的：記憶庫的升級備份（`vault/core_memory_backups/*.db`）先寫暫存檔再改名，之後不再寫；個人空間與自訂模型資料夾裡的 `.db` 是靈魂或使用者自己的檔案，照 ADR-0293 不跟隨連結地原樣收。

量到的（都是假對話庫）：

- 本機 SSD，310 MB：抄 1.0 秒、檢查 0.4 秒，整份備份 9.2 秒（多數是壓縮）；存檔最多等 0.05 秒。每 1 秒存一次抄得完，每 0.4 秒存一次抄不完。
- Docker 掛載的 Windows 資料夾（Docker Desktop，用一次性容器量）：100 MB 抄 12 秒、檢查 7 秒；300 MB 抄 37 秒、檢查 23 秒。一段最長 0.9 秒，存檔最多等 0.85 秒，沒有失敗。30 MB 每 5 秒存一次抄得完、每 3 秒存一次抄不完；100 MB 每 20 秒存一次抄得完、每 10 秒存一次抄不完。
- 同一個資料夾上一段抄 32 MB 時，一段 4～6 秒，存檔會等到 5 秒而失敗；一段 8 MB 時最長 1.5 秒，超過清單等的 1 秒。

多佔的暫存空間是最大的那一個庫，放進 zip 或抄不成就刪；記憶庫與 Qdrant 的複本照舊留到最後。

限制：

- 抄完之前一直有人存檔時，可能抄不完而照原樣複製（有警告）；庫越大、磁碟越慢越容易，數字見上面。沒有改成最後整份鎖著抄：存檔最多等 5 秒，大的庫或慢的磁碟會讓存檔失敗。
- 複本放在 `backups` 旁邊的暫存資料夾，沒有改放系統暫存：在 Docker 裡會快約三倍，但佔的是容器自己的空間，當機留下的也不在清除連備份會清的範圍（ADR-0270）。

測試：`tests/unit/test_snapshot_consistency.py`、`tests/unit/test_system_backup.py`（警告進 log）；32 個改壞全紅。

---


*Last Updated: 2026-10-15*

# 部署與升級交班

範圍：Dockerfile、compose、發行；更新或升級前要做的事。

這份只放這個範圍沒做完、有未解限制、做完還沒部署或要特別操作的事。總覽見 [HANDOVER](../../HANDOVER.md)，舊內容見 [封存](../changelog/handover-archive-2026-11.md)。做完一項就從這裡刪掉，紀錄寫成 `changelog/entries/` 的一個檔（[寫法](../changelog/README.md)）。

## 現況

- **`0.1.8` 與小幫手 0.19.0 已發布（2026-12-31，main `9a7dc2ff`，PR 444）**：內容是 `dev` 的 `e79dd2df2`（2026-12-30）加上 PR 442、443。下次發布照這裡的順序做。
  - **來源用 `release/<版本>` 分支，合併只用 merge commit**，不要 squash、不要換基底：README 與 `release.json` 指的是歷史裡的 `156479e49`。之後改到小幫手的檔（README 與 `release.json` 以外），版號加一，指紋與安裝指令那兩個 commit 重做。
  - **併進 main 之後馬上手動跑 `ghcr-publish.yml`**（要填版號），核對版號、`latest`、`sha-` 是同一份，看得到了再公告。小幫手一看到 main 就會提示更新、叫人先更新 Touka，用現成映像的人要等映像出來。
  - **按合併之前自己看檢查**：進 `main` 必過的只有 `contracts`（`lint` 和 `pytest` 都過它才會過）、`frontend`、`toukaide`、`landlock` 四項；`container`、`container-scope`、兩份 `e2e-real`、`smoke` 沒跑完或紅了也按得下去。管理員勾「略過規則」時，什麼都擋不住。GitHub 上還有別的檢查在跑時先等它跑完，也請其他人先不要推送：排隊的時候映像會晚很多（2026-12-30 等過 74 分鐘），這段時間小幫手已經在叫人更新。
  - **公開的映像要實際起一次**：compose 檔寫死了五個容器名稱，先抄一份、拿掉每一行 `container_name`、換掉四個埠，再用另外的專案名稱照安裝說明第 3 節分段起來（只換專案名稱和埠，會和正在用的 Touka 撞名）。看健康檢查、登入頁和執行器，登入改過密碼後確認沒帶登入卡的請求是 401。清理只用 `docker compose -p <專案名稱> … down -v`，不要用固定名稱刪，會刪到正在用的那一個。在自己電腦上建的映像不能代替它。下載約 1 GB，先問維護者。
  - **出錯的時候**：三個映像只有一部分失敗時，成功的那幾個已經換了 `latest`，拉的人會拿到新舊混在一起的，要馬上用 `gh run rerun <編號> --failed` 補跑同一個 commit，三個都好了再核對。映像壞了，先不公告，請已經更新的人把 `TOUKA_VERSION` 改回上一版，修好發下一個版號，不要重用版號。急著把 `latest` 換回去，可以重跑上一版那次發布（30 天內；沒有試過，會連上一版的標籤一起換成重建的一份）。`main` 不按 Revert、不強推：revert 過就不能直接把 `main` 併回 `dev`。
  - **`main` 自己也會掃描一次**：PR 裡看過的 CodeQL 警示，合併後會在 `main` 出現。確定是誤報才附理由關掉，關之前問維護者。
  - **再把 main 併回 `dev`**：從 `dev` 開分支把 main 併進去再開 PR，一樣不要 squash。發布分支合併後會被 GitHub 自動刪掉，內容在 main。
  - **更新的順序**：先更新 Touka，再更新小幫手；開放過的資料夾要各選一次靈魂（見 [本機小幫手](local.md)）。給使用者看的事收在「更新之前請看」：[從 0.1.6](../changelog/entries/2026-12-25-before-updating-from-016.md)、[從 0.1.7](../changelog/entries/2026-12-30-before-updating-from-017.md)；每次發布寫一份，並在安裝說明第 4 節加連結。
  - **沒驗過的**：小幫手沒有在 Windows 11 上跑過（維護者 2026-12-25 決定不測就發布，等維護者的電腦換成 Windows 11 再跑自動檢查）；其餘見 ADR-0353 的實測與限制。
- **備份裡的對話庫改成一致複本（2026-12-26，ADR-0262 補記；PR 391）**：已隨 `0.1.8` 發布。對話庫、舊對話庫也先抄一份完整的再打包，並先抄對話庫。備份成功、後端紀錄卻有 `Backup script: WARNING: data/<檔名> was copied as it is and may be incomplete: …` 時，那個檔是照原樣複製的：`stayed busy` 是當時太忙，閒的時候再備份一次；`readonly database` 是上次寫到一半被強制結束，Touka 下次打開那個庫時會自己修好，之後再備份一次；`malformed`、`not a database`、`integrity_check failed` 是那個庫本身有問題，先不要刪舊備份。檔名裡的中文會顯示成 `\x..`（UTF-8 位元組）。備份時 `backups` 所在的磁碟要多留最大那個庫的空間。Docker 掛載的 Windows 資料夾上，100 MB 的對話庫多約 20 秒、300 MB 多約 1 分鐘；存檔最多等 0.85 秒，但 30 MB 的庫每 3 秒、100 MB 的庫每 10 秒存一次就抄不完，會變成 `stayed busy`。每一則回覆的完整紀錄（ADR-0382）更新之後，對話庫長得更快、一輪裡寫得更多次：更新前與更新時的備份要挑沒有對話在跑的時候做，做完看一眼後端紀錄有沒有這一行。之後最好改備份的做法，在對話庫長到幾百 MB 以前。
- **更新維護者的 Docker 後跑檢查腳本（2026-12-30，ADR-0344 修訂）**：`python scripts/after_update_check.py --repo <建置用的資料夾> --account <測試帳號>`，取代請維護者看四件小事。帶 `--account` 會送固定兩則、會花錢，只由継初或継燈在更新後跑一次；同一版只送一次。電腦很忙時先等一下，逾時也算用掉那一次。它看的是映像貼名字的時間，所以順序固定：更新時先貼 `pre-…` 備份、再切資料夾、再建置（切完才貼備份的話，忘了重建網頁會看不出來）；退回時先切資料夾、再把 `pre-…` 標回原名；退回不算更新，只跑 `--free-only`，要送訊息先問維護者。
- **發布前後要核對瀏覽器的版本（2026-12-30，ADR-0396）**：映像裡的 Chromium 跟著 Debian 的安全更新走，不釘版本；發布的映像由 `ghcr-publish.yml` 另外建一次，和檢查過的那一份可能不是同一版。
  - **發布前**：在要發布的分支手動跑一次 `isolation.yml`（`workflow_dispatch`），看 `container` 工作過了，記下它的 `browser_versions` 那一行印的 Chromium 版本。
  - **發布後**：看 `ghcr-publish.yml` 的建置紀錄，`dpkg-query -W chromium-headless-shell` 那一行印的版本要一樣。不一樣就再手動跑一次 `isolation.yml`，過了再公告。
  - **換 Playwright 的規則**：版本寫在 `ToukaProxy/pyproject.toml` 的 `browser` 群組，用 `==`。選「配的 Chromium 主版號不超過 Debian、又最接近」的，上架滿 3 天（禁令 69）。Debian 換了主版號、`container` 工作變紅時就要跟著換。
- **發版後要換升級測試的基準（2026-12-19，ADR-0140）**：`isolation.yml` 最後四步用 0.1.5、0.1.6、0.1.7 與 0.1.8 的設定資料夾啟動新版。發布新版之後，下一版前加上那一版在 main 的 commit（舊的留著），並把角色表新加的工具、`auth_policies.json` 改過的地方、內建技能改過的說明寫進 `README_QUICKSTART.md` 第 4 節：設定資料夾（含技能）不跟著映像更新。它只驗設定資料夾，沒有驗舊的資料庫與帳號檔；要驗整套時，先用舊的公開映像起到 healthy 再換新映像。
- **3a 之後更新 Docker 要一起重裝本機小幫手（2026-12-09，ADR-0353 PR 3a；在 `dev`）**：協議升到第 5 版，0.7.0 的小幫手連新的 Touka 會顯示版本不符、不能用。合併後第一次用 dev 更新維護者的 Docker 時，同時給維護者釘在那個 commit 的一行安裝指令重裝 0.8.0（第 197 項甲）；之後到 0.18.0 都不改協議版號。退回 3a 以前的映像時，0.8.0 的小幫手會停在「Touka 比較舊」，要一起裝回 0.7.0。
- **租約與更新 Docker（2026-12-16，ADR-0353 PR 3c-2；在分支）**：協議版號不變，維護者現在的小幫手 0.8.1 配新的 Touka 照常能用，更新 Docker 不必同時重裝；要用 7 天的租約才重裝 0.8.3。租約開著時把 Touka 退回 3c-2 以前的映像，小幫手會斷一次、自己連回來，租約暫停或結束。還原備份（網頁或命令列）會結束開著的租約：還原腳本替每個帳號寫一個隨機的 `restore_id`，不會把人登出。
- **命令列還原會寫還原標記（2026-12-15，ADR-0357）**：`manage_backup.py restore` 現在先在還原之後的資料根放 `.session-restore-pending`，下次啟動 Proxy 會讓還原進來的對話退出靈魂的搜尋範圍、前情與換家紀錄失效、清掉送出紀錄，再刪掉標記——和網頁還原一樣，以前命令列不會。放不進去（資料夾唯讀、路徑是檔案）就整個不還原、結束碼 5，什麼都沒寫。用 `--new-data-path` 搬家時也一樣。啟動後標記還在，代表失效沒成功：看日誌的 `SESSION_RESTORE_INVALIDATION_FAILED（原因）`，搜尋與 Auto 的寬鬆標準在那之前都不能用；不要手動刪標記。
- **本人驗證存在 users.json（2026-12-09，ADR-0352 PR 1a 在 `dev`、1b 在分支）**：退回本人驗證之前的映像時，舊程式會丟掉 `RefreshSession` 與 `User` 的本人驗證欄位，等於本人驗證被關掉、恢復碼作廢，回到新版要重新登記。從 1b 退回只有 1a 的映像時，還原後待確認的驗證碼 App 會直接變成能用的、通行密鑰被忽略，退回前先在設定頁重新確認或移除待確認的方式。1b 加了 Python 依賴 `webauthn`（py_webauthn 3.0.1 與 cbor2、pyasn1、pyasn1-modules、pyOpenSSL），映像建置時 `uv sync` 會裝。換認證金鑰（`TOUKA_AUTH_SECRET`）會讓所有人的驗證碼 App 解不開，要用恢復碼重新登記；認證金鑰沒能存進 `.env` 時（容器的環境變數是空的、每次重啟都重新產生）不能登記。PR 1a 路由還沒掛，使用者還登記不了，更新 Docker 不受影響；照計畫 PR 2 合併後才更新。
  - **管理員重設**（帳號被鎖、裝置全丟、恢復碼也沒了，或還原後沒有能用的方式；1b）：在主機上一行一個指令——先看會清掉什麼 `docker compose exec proxy python -m scripts.step_up_reset --user <email>`，確定後加 `--yes` 寫請求，再 `docker compose restart proxy`；Proxy 起不來時把 `exec` 換成 `run --rm --no-deps`。預設登出所有地方（`--keep-sessions` 保留）；`--temp-password` 另外印一組暫時密碼（只出現在終端機），一律登出所有地方；Touka 不會強制你改這組密碼（強制改密碼的旗標也決定系統有沒有人認領，單人安裝設了會重新打開免登入發卡），所以重開後**馬上**登入、改密碼、重新打開本人驗證。本機開發版在 ToukaProxy 資料夾跑同一個 `python -m scripts.step_up_reset`。代理人不得對實際安裝跑這個指令。還原報告印的指令用帳號指紋：`--user-sha=<指紋>`（只複製一行，Docker 與主機各一行）；`--list` 列出已登記帳號的指紋、`--list --all` 連沒登記的也列。經網頁還原時報告只在日誌裡：`docker compose logs --no-log-prefix proxy`。還原中止（還原前的 users.json 讀不到或算不出來）時什麼都不寫；查過原因後在主機上加 `--treat-snapshot-unreadable` 再還原，之後用 `--list --all` 逐一看過、需要的用 `--temp-password` 重設；不要移開或刪掉 users.json（會照重灌規則留下備份的恢復碼）。
  - **還原之後**（1b）：備份之後才登記的方式會消失，帶回來的方式變成待確認；有能用的方式就到設定頁重新確認或移除，沒有就用恢復碼重新開始，恢復碼也沒了就跑管理員重設。
- **任務清單新動作要寫進權限設定（2026-12-02，ADR-0343 PR 2；在 `dev`，等下一版）**：`mission_tools` 多了 `add_tasks`、`edit_task`、`remove_task`，repo 的 `ToukaProxy/config/auth_policies.json` 與 `.example` 都列成 `safe`、拿掉舊的 `get`、`init`、`update`。從原始碼跑的（維護者的 Docker 直接掛 repo 的設定資料夾）更新後就生效；**用 GHCR 映像安裝的，設定檔在 `proxy-config` volume 裡、不會自動更新**，升級後要在 `auth_policies.json` 的 `tool_risk.tools.mission_tools.actions` 手動加這三個動作、值 `"safe"`。沒加時它們是 `dangerous`（安全那一側，不會放寬）：Manual 每次要人核准，Auto 每次送審查員、多花額度。見 README_QUICKSTART 第 4 節。
- **每月巡查的通知流程（2026-11-09）**：`.github/workflows/patrol-notify.yml` 給專案暫停期間的每月巡查用，由 github-actions 開 issue 通知維護者；只能從 main 手動觸發。暫停開始時要實際觸發一次，確認維護者收得到。
- **GHCR 的 `touka-init` 遇到特殊項目改成略過（2026-10-23，ADR-0279）**：以前資料裡只要有一個符號連結（Hugging Face 模型快取一定有）、FIFO、socket、多連結檔、setid、延伸屬性就整個拒絕，用過記憶的 GHCR 部署下一次 `up` 起不來。現在這些項目不開啟、不跟進、不修改，結果多一個 `skipped` 計數；四個掛載根目錄與兩個代理人工作區根目錄照舊嚴格；最後驗證連略過的一起比對，中途被換掉仍失敗；代理人或伺服器資料夾底下 `SCAN_SKIP_NAMES` 那些工具資料夾不往下走（init 裡的副本由測試釘住）；還要補擁有者權限位元的 setgid 資料夾在盤點時就拒絕、什麼都不改（補位元會被核心清掉 setgid）。手動跑 init 前先停 executor、heartbeat 與 proxy。CI 容器 job 用建好的 Proxy 映像在真核心上跑 `tests/docker/permission_init_real.py`；觸發路徑加 `permission_init.py`。原始碼版 compose 不受影響。

## 也和這裡有關

- 工具資料夾與暫存區也不跟隨連結；GHCR 升級前要先建資料夾：見 [isolation.md](isolation.md)。
- 沙盒規則不再跟著連結給權限；data 根只認兩種寫法：見 [isolation.md](isolation.md)。
- 刪除湧現指數與端點；外部客戶端要自己拿掉這些欄位：見 [proxy.md](proxy.md)。
- 兩個調度員技能檔改啟動時產生；更新前要先 git restore：見 [proxy.md](proxy.md)。
- 刪靈魂前先清隔離家目錄；舊 ID 要手動刪，密碼錯回 403：見 [isolation.md](isolation.md)。
- 心跳與 SNS 改每靈魂頻道；所有 writer 要一起升級：見 [heartbeat.md](heartbeat.md)。
- MCP 伺服器隔離已接線；升級要重建，仍有多項限制：見 [isolation.md](isolation.md)。
- 不送取樣參數、沒設模型回 409、uv 冷卻期；有後續未做：見 [proxy.md](proxy.md)。
- 全停 Gemini 顯式快取、補金鑰範本；uv 映像待確認：見 [proxy.md](proxy.md)。
- 聊天要登入、Guest 退役、群聊只限靈魂；舊設定讀取時略過，群聊頁存檔會刪掉舊區塊：見 [proxy.md](proxy.md)。
- 升 anthropic SDK、加規則表；舊簡稱不再自動轉，有剩餘風險：見 [proxy.md](proxy.md)。
- 主要模型分兩欄、模型名不分大小寫；現有值要自己確認：見 [proxy.md](proxy.md)。
- 本機測試前置、建置產物宣告、擋公開金鑰；升級要 compose up：見 [proxy.md](proxy.md)。
- 演化先問人、MCP 不再拿金鑰；升級要檢查 MCP 連線：見 [isolation.md](isolation.md)。
- 記憶庫升級、向量失敗不刪事實、記憶來源；有限制與回復步驟：見 [memory.md](memory.md)。
- 修好快照與重置；有記憶的靈魂不能直接刪；快照目錄改位置：見 [proxy.md](proxy.md)。
- 記憶可取代並保留舊版、加安全標記；啟動時自動升級記憶庫：見 [memory.md](memory.md)。
- 對話有時間戳、舊對話直接歸檔；剪裁會開始真的生效：見 [memory.md](memory.md)。
- 門檻依模型查表；EMBEDDING_MODEL 要寫完整；只量 e5-base：見 [memory.md](memory.md)。
- 新增可信活動時間軸，心跳也注入；關機時事件可能丟：見 [memory.md](memory.md)。
- 模型只能叫這一輪列出的工具；舊短名靈魂要重新勾選：見 [proxy.md](proxy.md)。
- 可選擇一併清除備份裡的記憶；VPS 的 nginx 要補設定：見 [memory.md](memory.md)。
- 5.5 小工作少想、價目修正；審查員等待要手動改成 60：見 [proxy.md](proxy.md)。
- 代理人指令進執行器容器；升級要 --build 並確認 healthy：見 [isolation.md](isolation.md)。
- ADR-0293 的後續含 `touka-init` 改成不跟隨連結的權限初始化、部署後重核程式內容：見 [isolation.md](isolation.md)。
- Docker Desktop 上還沒手動驗證 ADR-0293，部署後要用 DebugAgent 跑一輪檔案操作：見 [isolation.md](isolation.md)。
- Heartbeat 的 8082 排程 API 在容器重建前仍接受原本的金鑰值，執行一次 `docker compose up -d` 後關上：見 [heartbeat.md](heartbeat.md)。

## 待排小項

- 容器裡另掛 `/app/backups` volume（不讓快照位置綁在 `.env` 上）留作候選，要動兩份 compose 與 GHCR 的 `permission_init.py`（ADR-0262）。
- 快照腳本手動執行時 PYTHONPATH 要含 `ToukaMemory/src`；快照中途當機會在 `backups` 留下 `.*.partial`／`.snapshot-*` 暫存（勾選清除連備份時會清掉夠舊、形狀完全符合的，其他要手動刪，ADR-0270）；還原子程序的 stderr 直接流進伺服器 stderr、沒有消毒（ADR-0262）。
- 命令列快照連續 600 秒沒有寫入（行程被暫停、或檔案系統時鐘比 Proxy 慢 10 分鐘以上）時，勾選清除連備份會把它的暫存當成中斷殘留刪掉，那次備份在最後改名時失敗、不留壞檔；暫存檔本身被占用刪不掉時會留下 `.partial`，只警告（ADR-0262 與 ADR-0270 的 2026-10-25 補記）。

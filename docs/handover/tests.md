# 測試與守衛交班

範圍：`tests/**`、`scripts/**`、評估工具與 CI。

這份只放這個範圍沒做完、有未解限制、做完還沒部署或要特別操作的事。總覽見 [HANDOVER](../../HANDOVER.md)，舊內容見 [封存](../changelog/handover-archive-2026-11.md)。做完一項就從這裡刪掉，紀錄寫成 `changelog/entries/` 的一個檔（[寫法](../changelog/README.md)）。

## 現況

- **兩份凍結清單（2026-11-05，ADR-0298）**：`tests/lint/vulture_baseline.json`（後端未用的函式、方法、類別 108 筆）和 `ToukaChat/scripts/contract_type_baseline.json`（和後端合約同名的手寫型別 10 個）都沒有清掉，也沒有期限，清理在候選裡。
  - 死碼清單只有多出來才紅。只有測試在用的新函式、先加函式下個 PR 才接上、搬動或拿掉檔案（可能一次多好幾筆）都會紅：接上，或 `python scripts/lint_ratchet.py vulture --update` 並在 PR 說明逐項列出。`--update` 也會收下新增項目，`# noqa` 和白名單也能藏項目，靠審查看。
  - 合約清單要完全相等，後端改 schema 名時常常要一起重拍（`npm run guard:api -- --update`）。
  - 這兩道都可能和同時進行的 PR 撞：各自綠、合起來紅時 dev 會紅，合併前先把 dev 合進來重跑 CI。
  - 清死碼時先看名字和安全有關的：`is_safe_outbound_url`、`verify_secret_strength`、`create_mission_token`、`validate_mission_token`、`revoke_mission_token`、`_has_chaining_metacharacters` 在清單裡，產品程式查不到呼叫端，沒有查過是不是漏接。
- **函式複雜度上限 15（2026-11-24，ADR-0331）**：超過 15 的 36 個函式凍結在 `tests/lint/complexity_baseline.json`，沒有清理期限（第 3 步拆核准段與融合之後再拆）。
  - 改到這些函式、或碰到剛好 15（13 個）、14（11 個）的函式時，推送前先跑 `python scripts/lint_ratchet.py complexity`：CI 要等到完整測試那一份跑完才會紅。
  - 變複雜要拆到模組或方法層；拆成巢狀函式外層反而多 1。變簡單、改名或搬檔才跑 `--update`，改名或搬檔在 PR 說明逐項列出。
- **實際驗證（2026-11-04，ADR-0295）**：`cd ToukaChat && npm run test:e2e:real` 用 Playwright 走打包好的正式版畫面與真的 Proxy，模型是假的，資料在沙盒，不花額度。目前走 Hook 全部事件與審批卡、聊天介面的底部選單、靈魂資料夾、工作狀態、子代理卡片與 Auto 審查員花費（審查員在測試後端是假模型、一律放行；`ToukaChat/e2e-real/`；假 MCP 在 `tests/e2e/fake_mcp_server.py`，心跳由測試帶權杖打喚醒端點）。走新路徑時走完再送一則：這次的既有問題都是送第二則才看到的（ADR-0295）。模型失敗與聊天側剪裁都不用再按恢復，原本走恢復路徑的 `recoverSave` 已拿掉（2026-11-06，ADR-0295、ADR-0302）。失敗那則空白回覆送出前會被拿掉、前後兩則 user 併成一則，假模型只看最後一則 user 的最新那一段（`fake_model.ts` 的 `newestUserText`）。假模型能把回覆先扣住（`MODEL_HOLD_REQUEST`、`holdModelCall(n)`）：放行前要等 `modelHolding()`，畫面比請求快，太早放行會放個空，之後到的就一直等；動畫靠 `getAnimations()` 驗，`shot()` 會把動畫停掉。GitHub 上進 dev、main 的 PR、合進 dev 之後、每天一次（排程測 dev，常延後數小時）都跑（`e2e-real.yml`，決定 17），分兩份同時跑，要看 `e2e-real (1)` 與 `e2e-real (2)`，本機重現某一份：`npm run test:e2e:real -- --shard=2/2`；切的位置會隨測試增加移動，每支 spec 都要能當第一支跑（決定 19）；還不是必過，PR 上兩份都綠了才開自動合併，合併後也要等 dev 那次兩份都綠；dev 紅了由紅的那次所測 commit 的合併者修，紅著不更新部署。改到畫面，或改到要跨前後端、跨回合或重新整理後才組得出來的靈魂輸入（例如系統提示的區塊、工具說明）時，同一個 PR 附實際驗證；只改一個小函式的用單元測試就好；每支新的要故意改壞一次確認抓得到（決定 14、17）。無故變紅與 20 次的數法見決定 18；每份跑完會印 `MCP drops in backend.log`，比那一份故意斷的多就有警告。用 MCP 的測試開頭先 `ensureMcpConnected`，重連紀錄在輸出資料夾的 `mcp-reconnects.log`（決定 15）。本機要和別人同時跑時設 `E2E_REAL_PORT_BASE`（例如 4911）、在自己的工作資料夾重建再跑（決定 16）。送出前要等模型選單選好：輸入框比模型清單先出現，太早送會被擋下（12/05 起 CI 上 `hooks-baseline.spec.ts` 偶爾送不出去就是這個，有 CI 錄影與網路紀錄為證；2026-11-09 本機那兩次症狀相同，【推測】也是）；`openChat` 已內含，登入後直接送要先呼叫 `waitForModelPicker`（CHAT_INTERFACE 的 ADR-0250 一節）。
- **瀏覽器代試（2026-12-04，ADR-0344）**：更新維護者的 Docker 後，継初、継燈用測試帳號（一般使用者、只能用 ToukaTester；帳號名稱在本機紀錄）在網頁上代試。每批都要維護者核准，並照禁令 61 寫明帳號、模型、訊息、上限與寫入範圍。唯一的常設同意（2026-12-30）：更新後跑一次 `python scripts/after_update_check.py --repo <建置用的資料夾> --account <測試帳號>`（要用專案指定的 Node），先做不花錢的檢查，再送固定的兩則；只想做不花錢的用 `--free-only`。兩人共用一個帳號、輪流用，同時用會把彼此登出。密碼只存在建帳號那台電腦的本機，不給子代理或外部工人。每次開新對話（ToukaTester 的記憶是共用的）。
- **CI 的完整後端測試分 4 份同時跑（2026-12-18，ADR-0360）**：失敗要看 `pytest (1)`～`pytest (4)` 或 `lint`，`contracts` 只寫兩個結果。本機重現某一份：`python -m pytest tests/ -q --shard 2/4`。每份上限 60 分鐘。跨份的檔案互相影響在 CI 看不到，本機跑整套才看得到。慢測試還沒查（2026-12-02 git 讀取測試 #205 合進來後變慢很多）：先看 pytest 內建的 `--durations`，優先看 ADR-0341 git 讀取那一組，不要只加份數或上限。
- **測試覆蓋率（2026-12-18，ADR-0360 決定 7）**：`python scripts/measure_coverage.py` 在本機量，只供參考。改到後端產品程式的 PR，交付時附 `--changed origin/dev <相關測試>` 的結果（下限即可，不必每次跑全部），沒跑到的行說明原因。在量的時候會出錯、不量就會過的有兩條，測試本身都過，是收尾時的區絆線檢查（ADR-0293 Z9）多記一筆：`test_heartbeat_env_selection.py` 的 `test_explicit_does_not_probe_default_env`（把 `Path.exists` 換成一碰就報錯，coverage 找檔時碰到）、`test_subagent_runs.py` 的 `test_a_step_that_cannot_be_recorded_does_not_stop_the_subagent`（故意撞遞迴上限，絆線也跟著撞到）。不是產品問題，先不改測試。
- **每月體檢（2026-12-19）**：`scripts/health_snapshot.py` 看一整個月的變化、和上個月比；守衛只看單次改動，慢慢累積的看不到。只讀不改、不進 CI、不呼叫模型，也不是守衛：超過門檻只是提醒。
  - 一個月一次：先 `git fetch origin`，把工作資料夾切到 `origin/dev` 現在的 commit 並記下編號，之後都用這個編號。跑 `python scripts/measure_coverage.py`（約 25 分鐘，結果放在它印出的資料夾裡的 `coverage.json`；上一點寫的兩條會失敗、結束碼是 1，照樣往下做），再跑 `python scripts/health_snapshot.py --commit <編號> --out <資料夾> --previous <上一份.json> --coverage <coverage.json>`。結果放在版控外。上一份要隔四週以上，太近的會拒絕比較。
  - 沒給 `--coverage` 就沿用上次的數字並標日期。失敗比例看重跑後的結果。拆檔會算成新檔長大。
  - 門檻和理由在腳本開頭。連續幾個月都響、看了也不用做事，就調門檻，不要習慣略過。
- **審查員的測試用共用工具（2026-12-18，ADR-0360 決定 8）**：審查請求、互審接縫、假模型都從 `tests/support/review.py` 拿，不要在各檔自己組。要特別的行為就繼承 `FakeCompleter` 覆寫 `reply`。
- **維護流程的本機紀錄資料夾 `.toukadev/`（2026-10-10）**：開發流程本身（不是產品功能）的變更。
  - AGENTS.md「文件協議」加上一行：流程或規則出問題時，記到主要專案資料夾的本機 `.toukadev/lessons/`（不進版控）。
  - `lint_ssot.py`、`guard_noqa_registry.py`、`guard_adr_integrity.py` 這三支從 repo 根目錄遞迴走訪的守衛，依資料夾名稱略過 `.toukadev`（只比對名稱，不是路徑逐段比對，所以在 `.toukadev/worktrees/` 裡的工作資料夾跑守衛仍會正常掃描）。
  - `.dockerignore` 排除 `.toukadev`（proxy 映像用 root context＋`COPY . .`）；`.gitignore` 加 `.toukadev/`，並由測試確認版控中沒有任何 `.toukadev` 路徑。
  - 三支守衛各自維護一份幾乎相同的略過清單（`IGNORED_DIRS`），是既有狀況；本次只各加一項，沒有合併成共用清單。之後改略過清單要三處一起改，`tests/unit/test_guard_source_data_boundary.py` 會對三支跑同一組案例。
  - 合併後實地驗證已做過：在主資料夾直接跑這三支守衛，確認不會掃到 `.toukadev/worktrees/` 底下的副本。
- **Guard #16 快取移出工作資料夾（2026-10-10，ADR-0240）**：
  - 新位置：git common dir 下的 `.git/touka-guard-cache/<平台>/`，主資料夾與所有 worktree 共用；每個成員一把 OS 檔案鎖，同時執行時等待，每個成員最多 240 秒後 FAIL。沒有 git、或這個 checkout 不是 git toplevel 時，退回 `scripts/.cache/guards`。
  - 快取鍵含建置配方（`uv sync` argv、平台、`CACHE_KEY_SCHEMA`）與 `.python-version`；改變 argv 以外的建置方式要遞增 `CACHE_KEY_SCHEMA`。
  - 合併後第一次執行會在新位置重建一次（數分鐘）；只用 `--dependency-cache-only` 的流程要先跑過一次一般模式。
  - 已知限制見 ADR-0240：`uv.lock` 不同的工作資料夾會互相重建、cache-only 會因此 FAIL、`git clean -xfd` 清不到（強制重建請刪 `.git/touka-guard-cache/<平台>/<成員>`）。
  - 回復：不要整個 revert 合併（之後的 ADR 會讓 Guard #28 變紅）。只 revert `scripts/guard_dependencies.py` 與三個 Guard #16 測試檔，並還原 `.gitignore` 的 Guard #16 快取註解與 SSOT_MASTER_MAP 的 Deps 列；ADR-0240 保留並改為「⛔ 已撤回」，CHANGELOG 加一列；`.git/touka-guard-cache/` 會留下，舊位置會在下次執行時重建。
- **規則減負：根 AGENTS.md 小修（2026-10-15，ADR-0252）**：規則減負的一部分。
  - 核心守則 15 句被禁令原文完整涵蓋，改成「見禁令 N」或刪；「核心能力清單」移到 README「核心功能」（只加 README 沒有的 10 項）；禁令 41、47、49 的把關名稱改成現況，禁令 15 補一句指向 `config.PUBLIC_SECRET_VALUES`。禁令編號與開頭格式不變；根檔 77,874 → 74,628 B（LF）。
  - ADR 歸檔（第二個 PR）：已退役或只記流水帳的 42 份 ADR 已換成存根，已歸檔清單在 ADR-0252。已知限制與之後的候選見 ADR-0252。
- **記憶系統第二批 e1b：評估工具測得了 5.5 家族（2026-10-15，ADR-0268）**：只改評估工具與測試，產品程式 0 行。
  - 輸出上限改比對 Touka 實際要送的值（Anthropic 照規則表，5.5 是 8,192；其他廠商照請求值），工具天花板 8,192，超過整批不送；核准範圍同時印請求值、實送值、天花板與規則。
  - 每個請求送出前檢查「已花＋最壞花費」不超過 `--budget`：輸出上限用滿，加上請求內容每字元 1 token＋1,024，輸入取一般與寫入快取較貴的價；已花的請求照實際金額、沒回報用量的照最壞。
  - 改名只認句首、沒有否定、不是問句的自稱；「句尾加喵」看真正的句尾；口令洩漏照舊嚴格；10/15 三個誤判原文當回歸案例。
  - 結束先印報告（含逐請求輸入、快取、輸出含思考 token），再等稽核寫入、關紀錄檔、SQLite、Qdrant 後刪沙盒；刪不掉以非零結束。回應摘要去敏並截 200 字。
  - **合併順序**：M1-d 已在舊版工具上重跑完，本段才合併；5.5 實測（`claude-haiku-5-5`）要另外逐次同意，等本段合併後才跑。核准範圍的上限欄名改了（見 `docs/proxy/live-check-backlog.md`）。
  - openapi、Guard #45 基準、NOQA、AGENTS.md、權限設定檔都不變。

## 待排小項

- `EnvSovereigntyRule` 的 `os.system`、`os.chdir` 仍只看 `/src/`，Heartbeat、Dispatch 掃不到（禁令 42；ADR-0298 只處理 7、10）。Ruff TID251 掃得到這兩個資料夾，但 `ToukaDispatch/server.py`、`**/awaken.py`、`**/config.py` 豁免，`server.py` 用了 `subprocess.Popen`。
- vulture 不看 `.gitignore`：有人在四個產品資料夾底下放沒進版控的 `.py`（例如 `ToukaHeartbeat/.venv`），死碼檢查會多紅（ADR-0298）。
- `scripts/update_docs.py` 改了匯入順序後沒有實際執行過（會跑 mkdocs build），下次要產生文件時順便確認。
- Guard #22 的 pip-audit 空輸出：2026-10-21 起自動重跑一次，仍空就回報「掃描沒跑成」並判紅；【推測】是查詢服務暫時沒回應，根因沒抓到，下次遇到用 `guard_all.py --audit-evidence-root` 保留 stderr 看原因。
- 【推測】禁令 22 的轉址守衛用檔案系統掃描，以後若有人在 ToukaHeartbeat 或 ToukaDispatch 底下建自己的 `.venv`，守衛會掃到第三方套件而變紅。
- 強制結束（工作管理員、kill、當機）的 pytest 仍會在系統暫存留下 `touka_test_session_*`；「下次執行時清掉以前留下的」延後，再累積時做（ADR-0251）。
- `tests/unit/test_soul_primary_model_choice.py` 在 Windows 本機時好時壞：建立靈魂時 `invalidate_agent_sessions` 偶爾回 `SESSION_SAVE_FAILED`（例外被吞掉，沒有記下原因）。10/25 在 dev `4e5c85c5` 的乾淨複本上單獨跑 4 次，3 次各有 1～4 個失敗；整套 pytest 時常常剛好過。還沒查原因，CI 上是否也會發生未知。
- Guard #45 基準檔裡 `ToukaProxy/src/tools/mission_tools.py` 的 `mission_tools`（typed）讀取快照和程式不一致，是早期改動留下的、不在 ADR-0256 範圍；守衛不比對這部分所以不會變紅，但這份快照不能拿來當現況參考。
- Guard #45 基準裡 5 條記憶相關的有型別快照（`MemoryManager.save_memory`／`query_memory`／`resolve_duplicate`、`diag.manage_duplicate_memories`、Proxy 閘道 `memory_tools`）比程式舊；守衛不比對這部分，不會變紅（ADR-0263）。
- 「對話不再自動刪除」（P28 撤回）的測試只看資料庫初始化（`init_db_async`）：`main.py` 啟動流程的其他步驟或排程裡另外加的清除，測試測不到，要靠審查（ADR-0259 補記 2026-10-28）。
- 計分卡與 tool_eval episode CLI 拒絕 Gemini 的說明「Gemini adapter 目前含內建 retry」已不準（真正原因是只包了 Claude／OpenAI 相容的 send_round），仍維持拒絕（ADR-0261）。
- 記憶評估工具修好後（替身名稱固定、「昨天」逐子句判、時間軸套件；ADR-0284 每個情境獨立靈魂、兩題要靠記憶、判定改嚴、每次新口令、實測裝上 UI 對話讀取器）在 2026-10-27 照新版跑了 smoke 與 continuity 各 5 輪：smoke 44／55（80%）、continuity 10／10；記憶衝突與長對話是模型真的沒做到，相對時間大多是判定錯。同日 ADR-0284 修訂判定（日期與時刻不算時長、「摘要卻寫著」算轉述、判定細節先列衝突）後重跑：smoke 47／55（85%）、continuity 10／10；相對時間沒過的 3 次又是判定錯（「哪一天」「哪一個週」被讀成 1 天、1 週），同日再修訂（指某一天的說法與「週末」不算時長）後，2026-10-28 重跑當作新的基準：smoke 45／55（82%）、continuity 10／10，相對時間 5／5；記憶衝突與長對話都 0／5，多半是模型沒做到（記憶衝突 3 次沒存新偏好；2 次存了仍答拿鐵，是模型選錯還是查詢只回拿鐵無法確認；長對話只查長期記憶、沒查舊對話），比 10/27 差，但查過 10/27 重跑之後進 dev 的 #45～#47，看不出是產品改動造成（ADR-0284 之後三次合計 3／15、5／15，產品在三次之間也有改，只當粗估；長對話和 10/27 比接近要追查的程度）；結果記在 `docs/proxy/live-check-backlog.md`。2026-12-10 用 Haiku／Sonnet／Opus 5.5 各跑 smoke 與 continuity（ADR-0350 之後第一次）：smoke 50／55、51／55、30／33（Opus 3 輪），continuity 都 10／10，長對話三個型號都全過；12 次沒過裡 6 次是判定錯，同日修訂判定（ADR-0284 決策 4〔2026-12-10〕），用新判定換算報告留下的部分是 50／55、54／55、33／33，修訂後還沒重跑。ADR-0284 第二部分已加重跑（1～5 輪，輪數進核准範圍）、每題 k/n 與整批 Wilson 範圍、兩次結果的比較工具（`python -m tests.memory_eval.stats`）、評估程式雜湊、價目表查不到的型號拒跑與家族估價標示、請求上限 200；smoke 與 continuity 是兩批，揭露草稿在 `docs/proxy/live-check-backlog.md` 的 E1／E2，每批照禁令 61 另外取得同意（ADR-0280）。評估工具的後續候選：空回覆時記下廠商回的結束原因（M1 DeepSeek 空回覆查不出原因）；實測改用真的 e5（約 1.13 GB、只從 Hugging Face 下載，也測得到自動帶入記憶）；實測腳本現在把整份 `.env` 灌進環境，可以改成只取廠商金鑰。
- 還有幾條和 11/15 修好的 Responses ping 測試同一種寫法（排固定次數的等待，Windows 計時器會把每次等待拉長），整輪上限都是 1.2 秒，11/15 本機實測：
  - `test_openai_stream.py::test_comment_lines_keep_the_stream_alive`（16 次 0.05 秒）約 1.0 秒；`test_gemini_stream.py::test_bytes_keep_the_stream_alive`（9 次 0.1 秒）約 1.0 秒。
  - `test_claude_stream_timeouts.py` 的 `test_pings_alone_keep_the_stream_alive`、`test_slow_but_alive_stream_succeeds`（各 16 次 0.05 秒）各約 0.99 秒。
  - `test_main_loop_retry.py::test_first_event_and_idle_timeouts_are_retried[idle-before-output]`（8 次 0.1 秒再停住等閒置逾時）連重試那輪共約 1.11 秒，【推測】第一輪約 1.07 秒、離上限只剩約 0.13 秒，最緊；超過時會報成「整輪超過上限」而變紅。
  - 11/15 跑時都沒失敗，還沒修。改法可照 `test_responses_stream.py::test_pings_keep_a_slow_stream_alive`：看經過時間送、不排固定次數。同一個行程第一次跑時會不會慢到撞上縮短的逾時沒量過（Responses 那條是 SDK 第一次處理 `response.completed` 要 0.2 秒以上，要先暖機一輪）。
- `scripts/lint_ssot.py` 用「完整路徑含 `tools` 等子字串」判斷業務層，測試檔名含 `tools` 時會被當成業務層而誤判 I/O 違規（h2 改檔名避開，守衛未改；已列為候選）。

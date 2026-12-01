# ADR-0340：git 看得到、靈魂會用

- 狀態：🚧 進行中（PR 5：底線 F8、停寫交班檔、本 ADR 建檔；PR 1a、1b、2、3、4a、4b 待做，最後一個 PR 合併時改「已實作」）
- 日期：2026-12-01
- 決策者：維護者（總覽板第 137 項「全部照建議」：git-integration 一頁計畫第 3 版；第 1 題甲〔終端裡只有「看」與「整理暫存區」的 git 指令照原規則〕、第 2 題甲〔不再寫 `.touka_handover.md`〕、第 3 題甲〔附錄 B 實跑這次不跑〕、第 4 題乙）
- 相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（底線；本 ADR 加 F8，只會更嚴，已回指）、[ADR-0332](0332-dedicated-project-space.md)（決定 9「proxy 與執行器都不跑 git」；本 ADR 把讀取擴大到物件與 refs，仍不跑 git，已回指）、[ADR-0228](0228-native-tool-public-input-contracts.md)（工具合約）、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（執行器與核准）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）
- 影響範圍（PR 5）：`ToukaProxy/src/utils/git_command.py`（新：git 2.47 內建子指令名單、F8 的子指令與每個子指令准許的選項、受保護分支名）、`utils/hard_floor.py`（F8）、`models/safety.py`（說明）、`services/handover_service.py`（刪除）、`routers/ui_sessions.py`（換靈魂不再寫交班檔）、`docs/rules/proxy.md`（禁令 64、§2 底線）
- 影響範圍（之後的 PR，計畫附錄 A3）：`utils/git_index.py`、新 `utils/git_objects.py`、`utils/git_refs.py`、`utils/git_config.py`、`utils/git_ignore.py`、`utils/repo_paths.py`、`utils/turn_files.py`、`services/git_read.py`、`services/git_turn_changes.py`、`services/project_root_gate.py`、`services/resource_manager.py`（不跟隨連結的 git 讀取方法）、`utils/secrets.py`（`find_secrets`）、新工具 `git`／`git_write`、新路由 `routers/project_git.py`、`dispatcher.py` 的 `_pump_ui_stream`、`routers/heartbeat.py`、`utils/tool_step_collector.py`；ToukaChat 的頂列分支、專案側欄 git 區塊、diff 對話框、回合卡片

## 背景

遊戲開發時靈魂會一直改專案裡的檔案。維護者看不到「這一回合改了哪些檔、改了什麼」，也看不到專案在哪個分支；靈魂要用 git 只能在終端打指令，每條都要人按核准或送審查員，而且沒有人替它檢查有沒有把金鑰 commit 進去、是不是 commit 到 main。

另外，換靈魂時 `services/handover_service.py` 會在專案根寫 `.touka_handover.md`，內容有所有靈魂的名字與最近 10 筆專案紀錄；沒有程式或提示要靈魂讀它，專案又是 git repo 時，終端的 `git add -A` 會把這份名單一起 commit。

## 決定

1. **讀取不跑 git**（之後的 PR）：畫面、回合卡片與「看」的工具由 proxy 純 Python 讀 `.git`（index、loose 物件、pack、refs、repo 自己的 config），任何讀取路徑都不啟動子程序；I/O 一律經 `ResourceManager` 的不跟隨連結方法，每個物件讀完都驗 SHA-1。比對一律用不會爆掉的寫法並有輸入上限（自寫 gitignore、有上限的 Myers diff、金鑰分段掃描），不靠逾時。repo 的格式不支援（部分複製、SHA-256、reftable、split／sparse index、`extensions.*`）就說不支援。理由：repo 是靈魂寫得到的，`.git` 的設定可以讓 git 在做事時順便執行程式（hook、fsmonitor、filter、延遲抓取），而「看」不需要人核准。
2. **寫入只有兩個動作**（之後的 PR）：新工具 `git_write`（`dangerous`）只做 `commit` 與 `new_branch`，只在專用空間的專案、在執行器裡跑真的 git，只用不跑 filter、不讀工作區屬性的底層指令，固定加固前綴（`--no-lazy-fetch`、`--work-tree`、`--git-dir`、`core.hooksPath=/dev/null`…）；核准規則和終端指令一樣，子代理一律拒絕（程式常數）。commit 必須寫明分支與檔案：main、master 拒絕；暫存區有清單以外的內容拒絕；內容先檢查完才寫進 git，掃到疑似金鑰、`.env` 與私鑰一類的檔、Touka 自己的密碼檔或根目錄的 `.touka_handover.md` 就拒絕，只說哪個檔哪一行。不提供 push，也不提供切到已經有的分支。
3. **回合卡片**（之後的 PR）：網頁串流泵與心跳脈衝迴圈在回合開始與結束各拍一次專案快照，送串流事件 `turn_files`，存進助理節點欄位 `changedFiles`，不送給模型；按停止的回合不掃不送。
4. **共用專案根閘門**（之後的 PR）：檔案工具、`git` 工具、回合追蹤、畫面端點都用同一道（根路上有連結、受保護的位置、結構層 `refused` 一律拒絕）。
5. **底線 F8：推送、開 PR 與改 git 紀錄、分支或設定的終端指令**（本 PR）。進 `HUMAN_ONLY_CATEGORIES`：三種模式都只有人能核准，審查員與 YOLO 都推翻不了，沒人在場直接拒絕。只看終端指令（`terminal_execute`）。名單只在 `utils/git_command.py`（SSOT），`hard_floor` 從那裡匯入。
   - **不分甲乙**：git 子指令是 `push`、`send-pack`、`http-push`、`send-email`、`imap-send`、`svn`、`p4`、`subtree`；帶連字號的 `git-xxx`；指令是 `gh`、`glab`、`hub`、`tea`；git 子指令不在 git 2.47 內建子指令名單裡（別名、外部指令）。
   - **第 1 題甲**：git 子指令只有「看」與「整理暫存區」的白名單照原規則：`status`、`diff`、`log`、`show`、`ls-files`、`ls-tree`、`cat-file`、`rev-parse`、`rev-list`、`describe`、`grep`、`blame`、`shortlog`、`check-ignore`、`check-attr`、`show-ref`、`for-each-ref`、`help`、`version`、`add`、`rm`、`mv`、`restore`、`init`。`switch`、`checkout`、`branch`、`tag` 每個子指令只准列舉的完整選項字串（例如 `switch -c`、`checkout -b`、`branch --list`、`tag -l`），其他 `-` 開頭的參數一律算 F8，所以短旗標合寫（`-fq`）與長旗標縮寫（`--forc`）也算；`stash` 只准不帶參數或 `list`、`show`。其他子指令（commit、merge、rebase、reset、fetch、pull、update-ref、config、remote、worktree…）都算 F8。
   - **兩層解析**，避免 `grep -rn git src/`、`which git`、`--name tea` 這類被誤擋：
     - 先照 POSIX 規則自己拆句、去掉引號與跳脫（不用 shlex，見「和計畫不同的地方」）：只有不在引號裡的 `;`、`&`、`|`、`(`、`)`、`<`、`>`、換行與反引號才分句，bash 的 `$'…'`、`$"…"` 照引號處理。指令裡有反斜線接 git 的路徑（`.\tools\git.exe`）時，另外照 Windows 規則（反斜線是路徑）拆一次；雙引號裡的 `$(`、反引號與 `)` 另外切開再拆一次。
     - 任何位置：`git`（取 basename、去掉 `.exe`、不分大小寫）後面接著推送一類的子指令（跳過全域選項與它的值），或出現 `git-push` 這類帶連字號的寫法，或 `gh`、`glab` 後面第一個不是選項的詞是 `pr`、`mr`、`repo`、`release`、`api`、`gist`。寧可多擋，例如 `echo "git push"` 也算。整串沒拆的詞也照這層比一次，引號裡的符號不會把 git 和推送拆開。
     - 只在指令位置（一句的開頭、shell 保留字 `if`、`then`、`else`、`elif`、`do`、`while`、`until`、`!`、`{` 後面、`bash -c` 這類的內嵌指令，或包裝指令 `env`、`sudo`、`nohup`、`timeout`、`xargs`、`find -exec`、`uv run`、`uvx`、`npx`、`watch`、`script -c`、`flock`、`parallel` 後面）：認不得的子指令、第 1 題甲的白名單與選項、`gh`、`glab`、`hub`、`tea` 本身、認不得的 git 全域選項、需要值卻在句尾沒有值的全域選項。
     - 子指令照原字串比（git 的內建子指令分大小寫、別名查找不分，repo 設定裡的別名 `git Status` 這類大小寫不同的寫法不在內建名單就算）；推送一類不分大小寫。
     - 只打 `git`、後面沒有子指令（`which git`、`git --version`）不算。內嵌指令（`-c`、`/c`、`-Command`、`--command`、`--call`…後面那一段）與包裝指令後面那段再拆，最多 3 層；更深的看得到 git 一類的詞就算。
   - **直接算 F8**（不細分）：
     - 拿掉引號與跳脫字元（`'`、`"`、`\`、反引號、`^`、`$'`、`$"`）之後才看得到的 git 一類的詞：`g''it`、`g$''it`、PowerShell 的 ``g`it``、cmd 的 `g^it`。git 一類的詞是 `git`、`gh`、`glab`、`hub`、`tea` 與 `git-` 開頭的詞。
     - 引號不成對、或指令超過 64 KiB，而且看得到 git 一類的詞；看不到就不算（和計畫不同，見「和計畫不同的地方」）。
     - 看得到 git 一類的詞，又在指令裡設 `GIT_` 開頭的環境變數（`GIT_DIR=…`、`GIT_CONFIG_COUNT=…`）；git 帶值的 `-c`、`--config-env`、`--exec-path=…`（呼叫時就改設定或換執行程式，等同改 git 設定，多擋可以接受）。
     - git、gh、glab 後面的全域選項超過 16 個（不往下找；`-` 開頭的詞也不當指令名，長指令不會拖慢判斷）。
   - **判斷順序**：F1–F7 都沒命中時才看 F8（涵蓋原本 `if not writes` 會直接放行的情況）；同時命中時回報原本的類別。F1–F7 的判斷與類別一個字都不改，效果相同（都是只有人能核准）。
   - **收尾條件**：只處理能從指令文字直接看到的詞；變數、腳本、`eval`、編碼都不追（Auto 的動態 shell 本來就只有人能核准）；合併之後不再為新的繞法加規則，寫進已知限制（合併前審查找到的照修）。
6. **不再寫 `.touka_handover.md`**（本 PR，第 2 題甲）：刪掉 `services/handover_service.py`，換靈魂存對話時不再寫交班檔；已經有的檔不刪（不改使用者資料）。換手資訊在專案側欄與 git 紀錄都看得到；`git_write` 擋它被 commit（PR 4a）。
7. **受保護分支名** `main`、`master`（不分大小寫）也在 `utils/git_command.py`，PR 4a 的 `git_write` 從那裡匯入。

## 修訂

- **ADR-0246**：底線多一類 F8（三種模式都只有人能核准）；F1–F7 不變，也沒有任何放寬欄位。
- **ADR-0332 決定 9**：「proxy 與執行器都不跑 git」照舊；讀取範圍從 index 擴大到物件與 refs（之後的 PR）。寫入只在 `git_write` 的固定流程、在執行器裡跑。

## 和計畫不同的地方

- **F8 的位置**：計畫寫「放在 `_classify_shell` 的 `if not writes` 之前」。實作放在 F1–F7 都沒命中之後，同樣不會被 `if not writes` 略過；差別只在同時命中時回報哪一類（原本的類別優先），效果一樣。這樣既有測試裡 `git -C <工作區> reset --hard` 這類仍是 F4，F1–F7 的行為不變。
- **不用 shlex**：計畫寫用 shlex 去掉引號與跳脫。shlex 只回詞，分不出 `&` 是不是在引號裡：先照符號分句再交給 shlex 時，`git --namespace '&' push origin main`、`git branch x '&' -D main` 會被切成兩句而漏掉（最後審查 H2）。改成自己照 POSIX 規則拆，引號裡的符號不分句。
- **解析失敗**：計畫寫「解析失敗就算 F8」。照寫的話，引號不成對的 heredoc（`cat > a.md <<'EOF'` 加一行 `Don't …`）在 YOLO 心跳裡也會變成只有人能核准、沒人在場被拒，和 git 無關的指令也受影響。改成拿掉引號與跳脫字元後看得到 git 一類的詞才算；看不到時 shell 也拼不出 git（變數與編碼本來就不追）。

## 後果

- 終端裡的 `git push`、`gh pr create` 一律跳卡給人（YOLO 也一樣），沒人在場直接拒絕；commit、merge、reset、刪或強制移動分支、改 git 設定也一樣，靈魂平常改用 `git_write`。
- 終端裡的 `git status`、`git diff`、`git add`、`git switch -c x` 照原本的模式規則（Auto 送審查員、YOLO 直接跑）。
- 專案根不再出現新的 `.touka_handover.md`。

## 已知限制

- 「一律要人核准」只管得到終端指令文字：靈魂先寫腳本再執行、用變數或 `eval` 拼出指令、或另外裝了能推送的外掛工具（MCP，不經底線）就管不到；執行器能上網，推到不需要帳號的地方不需要憑證。
- cmd 的 `^`、PowerShell 的反引號只在 git 一類的詞上當成跳脫看（直接算 F8）；寫在子指令或選項裡（`git pu^sh`）時照一般字元比，指令位置那層會當成認不得的子指令或選項而算 F8，任何位置那層看不出來。
- 重導向寫在指令前面（`>out git commit`）時，指令位置那層認不出來；推送一類仍由「任何位置」那層擋。
- 任何位置那層會多擋：`echo "git push"`、提到 `gh pr` 的字串都要人核准。
- 白名單裡的子指令（`git diff`、`git log`、`git status`…）仍可能照 repo 已經有的設定執行程式（`core.fsmonitor`、`diff.*.textconv`、`filter.*`、`core.pager`）。設定要先寫進 repo，而終端裡的 `git config` 與帶值的 `-c` 都是 F8；靈魂直接改 `.git/config` 檔案不經底線，和先寫腳本再執行一樣管不到。
- F1–F7 的指令位置還不認 shell 保留字（`if rm …`、`then …`）；F8 已經認。F1–F7 的同一個缺口是後續任務，本 ADR 不改 F1–F7。
- F1–F7 原本的 `_candidates` 遇到一長串包裝選項（`sudo -u a -u a …`）是平方時間（F8 也用同一個 `_candidates`），`bash -c` 疊到約 1,500 層時 F1–F7 會遞迴過深（Python `RecursionError`）。都是後續任務。

## 不採用

- 讀取也在執行器跑 git：repo 設定的 filter、fsmonitor、延遲抓取會在不需要核准的「看」裡執行，非專用空間與沒有執行器的部署也看不到。
- dulwich、pathspec 依賴：前者新版會照設定跑 filter，後者新增執行期依賴而且會被特殊寫法拖住。
- 把交班檔改寫到 `.git` 裡（第 2 題乙）或照舊寫在專案根只靠 git 工具擋（第 2 題丙）。
- 終端裡的 commit 照原本的模式規則（第 1 題乙）：金鑰檢查和主分支保護會被終端繞過。

## 驗證

- PR 5：`tests/unit/test_hard_floor_f8_security.py`（F8 各寫法、最後審查找到的繞法〔大小寫、引號裡的符號、保留字、跳脫、`GIT_` 環境變數與 `-c`、超過 3 層〕、不該擋的、長串選項的判斷時間、三種模式都是 `HUMAN_ONLY`、無人在場拒絕、黑名單 DENY 不放寬、F1–F7 的類別不變、名單常數的來源與一致性）、`tests/unit/test_handover_file.py`（換靈魂存對話不寫交班檔、已經有的不刪）；既有底線測試裡改成 F8 的指令照第 1 題甲調整。
- 之後的 PR：計畫附錄 A9（物件、refs、config、index、gitignore 的安全測試；和真 git 對照；讀取路徑不啟動子程序；容器裡的 commit 與加固；回合卡片；Vitest；`npm run test:e2e:real`）。

## 回復

每個 PR 可以單獨退回。退回本 PR：拿掉 `utils/git_command.py` 與 `hard_floor` 的 F8（底線回到 F1–F7），交班檔照舊寫（還原 `handover_service.py` 與 `ui_sessions.py` 那段）。

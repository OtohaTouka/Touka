# ADR-0341：git 看得到、靈魂會用

- 狀態：🚧 進行中（PR 5：底線 F8、停寫交班檔、本 ADR 建檔；PR 1a：讀 git 的底層；PR 4a：寫入工具 `git_write`；PR 1b、2、3、4b 待做，最後一個 PR 合併時改「已實作」）
- 日期：2026-12-01
- 決策者：維護者（總覽板第 137 項「全部照建議」：git-integration 一頁計畫第 3 版；第 1 題甲〔終端裡只有「看」與「整理暫存區」的 git 指令照原規則〕、第 2 題甲〔不再寫 `.touka_handover.md`〕、第 3 題甲〔附錄 B 實跑這次不跑〕、第 4 題乙）
- 相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（底線；本 ADR 加 F8，只會更嚴，已回指）、[ADR-0332](0332-dedicated-project-space.md)（決定 9「proxy 與執行器都不跑 git」；本 ADR 把讀取擴大到物件與 refs，仍不跑 git，已回指）、[ADR-0228](0228-native-tool-public-input-contracts.md)（工具合約）、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（執行器與核准）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）
- 影響範圍（PR 5）：`ToukaProxy/src/utils/git_command.py`（新：git 2.47 內建子指令名單、F8 的子指令與每個子指令准許的選項、受保護分支名）、`utils/hard_floor.py`（F8）、`models/safety.py`（說明）、`services/handover_service.py`（刪除）、`routers/ui_sessions.py`（換靈魂不再寫交班檔）、`docs/rules/proxy.md`（禁令 64、§2 底線）
- 影響範圍（PR 1a）：新 `utils/git_objects.py`、`utils/git_refs.py`、`utils/git_config.py`、`utils/repo_paths.py`、`services/project_root_gate.py`；`utils/git_index.py`（`read_index_entries`）、`services/resource_manager.py`（`git_dir_of`、`git_read`、`git_list`、`git_pack`、`project_lstat`）、ToukaMemory `utils/no_follow.py`（`lstat_no_follow`、列資料夾的筆數上限）、`utils/secrets.py`（`find_secrets`）、`utils/hard_floor.py`（`is_secret_path`）、`utils/archive_names.py`（Windows 名稱與 `.git` 寫法改從 `repo_paths` 匯入）、`utils/isolation_policy.py`（`WINDOWS_RESERVED_NAMES` 補 COM0、LPT0、上標數字、CONIN$、CONOUT$）、`tools/project_tools.py`（改用共用閘門，行為不變）
- 影響範圍（PR 4a）：新 `services/git_write.py`（檢查與流程）、`tools/builtin/git_write_tool.py`（薄殼與執行器呼叫）；`utils/git_command.py`（加固前綴、分支名、私鑰與不能 commit 的檔名、訊息、PATH 過濾等純函式與常數）、`models/safety.py`（`BUILTIN_TOOL_RISK`、`MIN_TOOL_RISK`、`SUBAGENT_DENIED_TOOLS`）、`config/auth_policies.json.example`、`utils/isolation_policy.py`（`GIT_WRITE_TOOL`、要隔離、已接 runner）、`services/isolation/policy.py`（`PROJECT_TOOLS`、專用空間以外 DENY）、`services/isolation/consent.py`（同意範圍）、`tools/contracts.py`、`tools/builtin/schemas.py`、`tools/builtin/__init__.py`
- 影響範圍（PR 1b 起，計畫附錄 A3）：`utils/git_ignore.py`、`utils/turn_files.py`、`services/git_read.py`、`services/git_turn_changes.py`、新工具 `git`、新路由 `routers/project_git.py`、`dispatcher.py` 的 `_pump_ui_stream`、`routers/heartbeat.py`、`utils/tool_step_collector.py`；ToukaChat 的頂列分支、專案側欄 git 區塊、diff 對話框、回合卡片

## 背景

遊戲開發時靈魂會一直改專案裡的檔案。維護者看不到「這一回合改了哪些檔、改了什麼」，也看不到專案在哪個分支；靈魂要用 git 只能在終端打指令，每條都要人按核准或送審查員，而且沒有人替它檢查有沒有把金鑰 commit 進去、是不是 commit 到 main。

另外，換靈魂時 `services/handover_service.py` 會在專案根寫 `.touka_handover.md`，內容有所有靈魂的名字與最近 10 筆專案紀錄；沒有程式或提示要靈魂讀它，專案又是 git repo 時，終端的 `git add -A` 會把這份名單一起 commit。

## 決定

1. **讀取不跑 git**（PR 1a 是底層，見決定 8；畫面與工具在之後的 PR）：畫面、回合卡片與「看」的工具由 proxy 純 Python 讀 `.git`（index、loose 物件、pack、refs、repo 自己的 config），任何讀取路徑都不啟動子程序；I/O 一律經 `ResourceManager` 的不跟隨連結方法，每個物件讀完都驗 SHA-1。比對一律用不會爆掉的寫法並有輸入上限（自寫 gitignore、有上限的 Myers diff、金鑰分段掃描），不靠逾時。repo 的格式不支援（部分複製、SHA-256、reftable、split／sparse index、`extensions.*`）就說不支援。理由：repo 是靈魂寫得到的，`.git` 的設定可以讓 git 在做事時順便執行程式（hook、fsmonitor、filter、延遲抓取），而「看」不需要人核准。
2. **寫入只有兩個動作**（之後的 PR）：新工具 `git_write`（`dangerous`）只做 `commit` 與 `new_branch`，只在專用空間的專案、在執行器裡跑真的 git，只用不跑 filter、不讀工作區屬性的底層指令，固定加固前綴（`--no-lazy-fetch`、`--work-tree`、`--git-dir`、`core.hooksPath=/dev/null`…）；核准規則和終端指令一樣，子代理一律拒絕（程式常數）。commit 必須寫明分支與檔案：main、master 拒絕；暫存區有清單以外的內容拒絕；內容先檢查完才寫進 git，掃到疑似金鑰、`.env` 與私鑰一類的檔、Touka 自己的密碼檔或根目錄的 `.touka_handover.md` 就拒絕，只說哪個檔哪一行。不提供 push，也不提供切到已經有的分支。
3. **回合卡片**（之後的 PR）：網頁串流泵與心跳脈衝迴圈在回合開始與結束各拍一次專案快照，送串流事件 `turn_files`，存進助理節點欄位 `changedFiles`，不送給模型；按停止的回合不掃不送。
4. **共用專案根閘門**：檔案工具、`git` 工具、回合追蹤、畫面端點都用同一道（根路上有連結、受保護的位置、結構層 `refused` 一律拒絕）。PR 1a 建了 `services/project_root_gate.check_project_root`，專案檔案工具已改用（行為不變）；結構層檢查是 `structural=True` 另開，目前只有 git 與之後的呼叫端用，檔案工具不開。
5. **底線 F8：推送、開 PR 與改 git 紀錄、分支或設定的終端指令**（本 PR）。進 `HUMAN_ONLY_CATEGORIES`：三種模式都只有人能核准，審查員與 YOLO 都推翻不了，沒人在場直接拒絕。只看終端指令（`terminal_execute`）。名單只在 `utils/git_command.py`（SSOT），`hard_floor` 從那裡匯入。目標（兩輪最後審查後由継初定）：①老實的靈魂常寫的形式一定擋；②`git`、`push` 字面看得到，或用了明顯可疑的寫法（大括號展開、`-c`、`GIT_` 環境變數、萬用字元的指令名）就算，多擋可以接受；③其餘刻意混淆寫進已知限制。
   - **不分甲乙**：git 子指令是 `push`、`send-pack`、`http-push`、`send-email`、`imap-send`、`svn`、`p4`、`subtree`；帶連字號的 `git-xxx`；指令是 `gh`、`glab`、`hub`、`tea`；git 子指令不在 git 2.47 內建子指令名單裡（別名、外部指令）。
   - **第 1 題甲**：git 子指令只有「看」與「整理暫存區」照原規則：`status`、`diff`、`log`、`show`、`ls-files`、`ls-tree`、`cat-file`、`rev-parse`、`rev-list`、`describe`、`grep`、`blame`、`shortlog`、`check-ignore`、`check-attr`、`show-ref`、`for-each-ref`、`help`、`version`、`add`、`rm`、`mv`、`restore`、`init`、`merge-base`。
     - `switch`、`checkout`、`branch`、`tag` 只准列舉的選項（`=` 前面比完整字串，例如 `switch -c`、`checkout -b`、`branch --list`、`branch --sort=…`、`tag -l`），其他 `-` 開頭的參數一律算 F8，所以短旗標合寫（`-fq`）與長旗標縮寫（`--forc`）也算。
     - `stash` 只准不帶參數或 `list`、`show`；`remote` 只准不帶動作、`show`、`get-url`（`-v` 可以）；`config` 只准 `--get`、`--get-all`、`--get-regexp`、`--list`／`-l` 或 `get`、`list`，參數裡有 `--` 或 `--c` 開頭的詞（`--comment` 與縮寫 `--co`、`--c` 讓讀取的寫法也會寫設定；config 以 `--c` 開頭的選項只有它）就算；`reflog` 只准不帶動作或 `show`；`worktree` 只准 `list`。
     - 「看」的子指令帶了會跑外部程式的選項也算：`grep` 的 `-O`／`--open-files-in-pager`，`diff`、`log`、`show`、`reflog`、`blame` 的 `--ext-diff`、`--textconv`，`cat-file` 的 `--textconv`、`--filters`（長選項縮寫、短選項合寫也算；和 git 一樣先比完全相同的選項名，`--text` 不算 `--textconv` 的縮寫）。
     - 其他子指令（commit、merge、rebase、reset、fetch、pull、update-ref、`config` 的寫入、`remote add`…）都算 F8。
   - **兩層解析**，避免 `grep -rn git src/`、`which git`、`--name tea` 這類被誤擋：
     - 先拿掉 heredoc 的內文（資料）。留著拆的只有：同一行交給 shell 一類或 `source`、`.`（`bash <<EOF`、`cat <<EOF | sh`），以及結尾標記沒加引號、內文又有 `$(…)` 或反引號（bash 會執行）。引號、跳脫、註解（`)` 後面的 `#` 也是）裡的 `<<` 不算；有 `((` 的行不認 heredoc（算術）；結尾標記後面緊接著空白與 `;`、`&`、`|`、`<`、`>`、`(`、`)` 以外的字（`<<EOF+`、`<<E"O"F`）時不認，內文照拆（只會多擋）。指令超過 64 KiB 時不找 heredoc，照拆不了的規則。
     - 照 POSIX 規則自己拆句、去掉引號與跳脫（不用 shlex，見「和計畫不同的地方」）：只有不在引號裡的 `;`、`&`、`|`、`(`、`)`、換行才分句；`#` 在詞的開頭又不在引號裡時是註解，略過到行尾；重導向（`2>&1`、`> out`、`<<<'…'`）連同目標略過；`$(…)`、反引號整段留在詞裡（`git $(echo push)` 的子指令看不出來就算），內容照括號配對位置取出再拆（內容含右括號也不會切錯），最多 3 層，更深或拆不了，而整條指令看得到 git 一類的詞就算（括號配對可能錯，只看取出的內容不夠）；bash 的 `$'…'`、`$"…"` 照引號處理。指令裡有反斜線接 git 的路徑（`.\tools\git.exe`）時，另外照 Windows 規則（反斜線是路徑）拆一次。
     - 任何位置（看原文，含 heredoc 內文）：`git`（取 basename、去掉 `.exe`、不分大小寫）後面接著推送一類的子指令（跳過全域選項與它的值）或 `-c`、`--config-env`，或出現 `git-push` 這類帶連字號的寫法，或 `gh`、`glab`、`hub`、`tea` 後面第一個不是選項的詞是會寫入或執行的動作（`pr`、`mr`、`repo`、`release`、`api`、`gist`、`issue`、`workflow`、`secret`、`run`、`auth`…，名單在 `git_command.py`）。寧可多擋，例如 `echo "git push"` 也算。
     - 只在指令位置（一句的開頭、shell 保留字 `if`、`then`、`else`、`elif`、`do`、`while`、`until`、`!`、`{` 後面、內嵌指令，或包裝指令 `env`、`sudo`、`nohup`、`timeout`、`exec`、`time`、`builtin`、`xargs`、`find -exec`、`uv run`、`uv tool run`、`uvx`、`npx`、`npm exec`、`pnpm exec`、`yarn exec`、`poetry run`、`pipx run`、`watch`、`script`、`flock`、`parallel`、`coproc`、`strace`、`ltrace` 後面；包裝指令後面第二個起是相對路徑的詞不看，`/usr/bin/git` 這類絕對路徑照看；`function 名字 { … }` 照 `{` 處理）：認不得的子指令、第 1 題甲的白名單與選項、`gh`、`glab`、`hub`、`tea` 本身、認不得的 git 全域選項、需要值卻在句尾沒有值的全域選項、萬用字元比對得到 git 一類名字的指令（`/usr/bin/gi[t]`、`g?t`）、`xargs`／`parallel` 帶出的 git 一類指令或 shell（參數從標準輸入補，看不到子指令）、沒有指令的 `parallel`（把每一行當指令跑）、從標準輸入讀指令的 shell 與 `source`、`.`（`| sh`、`bash <<<'…'`、`bash /dev/stdin`、`bash -s -- x`、`source <(…)`：沒有腳本也沒有 `-c`，或參數是 `/dev/stdin`、`/proc/self/fd/0`、`-`，或有 `-s`；整條指令連 heredoc 內文看得到 git 一類的詞才算，`cat <<EOF |` 換行後才接 `bash` 也算）。
     - 子指令照原字串比（git 的內建子指令分大小寫、別名查找不分，repo 設定裡的別名 `git Status` 這類大小寫不同的寫法不在內建名單就算）；推送一類不分大小寫。
     - 只打 `git`、後面沒有子指令（`which git`、`git --version`）不算。內嵌指令只在 shell 一類（bash、sh、zsh、dash、ksh、mksh、ash、fish、csh、busybox、cmd、pwsh、powershell）與 `su`、`runuser`、`flock`、`script`、`npx` 後面才算：`-c`、`+c` 與含 `c` 的短旗標組（`bash -lc`、`bash +lc`）、`/c`、`/k`、`-Command` 的縮寫、`--command`、`--call` 後面第一個不是選項（`-`、`+` 開頭）、也不是短選項帶的值的詞（bash 一類的短選項詞裡每個 `o`、`O` 各吃後面一個參數，不論在詞的哪個位置：`bash -c -- '…'`、`bash -c -o pipefail '…'`、`bash -co pipefail '…'`、`bash -coo a b '…'`、`bash -c +x '…'`；只算 shell 一類，PowerShell 的 `-Command`、`flock -o` 不算；被吃掉的值必須像選項名稱（只有英數、底線、連字號，bash、dash 遇到不像的會報錯不執行），因為 zsh、ksh、mksh 可以把值黏在同一個詞（`zsh -copipefail '…'` 等於 `-c -o pipefail`），這時下一個詞是指令字串，不是值），以及 `env -S…`、`--split-string…` 的值；`grep -c`、`python3 -c` 不算。內嵌指令與包裝指令後面那段再拆，最多 3 層；更深的看得到 git 一類的詞就算，包裝指令還加上萬用字元（`/usr/bin/gi[t]`）。
   - **直接算 F8**（不細分）：
     - 拿掉引號與跳脫字元（`'`、`"`、`\`、反引號、`^`、`$'`、`$"`）之後才看得到的 git 一類的詞：`g''it`、`g$''it`、PowerShell 的 ``g`it``、cmd 的 `g^it`。git 一類的詞是 `git`、`gh`、`glab`、`hub`、`tea` 與 `git-` 開頭的詞。
     - 引號不成對、或指令超過 64 KiB（不再找 heredoc），而且看得到 `git`、`gh`、`glab` 或 `git-` 開頭的詞（`hub`、`tea` 也是常見英文字，這時不看）；看不到就不算（和計畫不同，見「和計畫不同的地方」）。
     - 看得到 git 一類的詞，又有 `GIT_` 開頭的環境變數指定（`GIT_DIR=…`、`GIT_CONFIG_COUNT=…`）或沒加引號的大括號展開（`{git,push}`）；大括號展開（逗號取第一項、序列取開頭；項目加了引號或跳脫也照展開看，引號裡的大括號與逗號不算）後 git 一類的詞變多（`g{i..i}t push`、`{"git",push}`）；git 帶值的 `-c`、`--config-env`、`--exec-path=…`（呼叫時就改設定或換執行程式，等同改 git 設定，多擋可以接受）。
     - git 與代管平台工具後面的全域選項超過 16 個（不往下找；`-` 開頭的詞也不當指令名，長指令不會拖慢判斷）。
   - **前綴指令的解析**（F1–F7 與 F8 共用的 `_candidates`）：帶值選項後面那個字照「是值」往下找，前 2 個也當指令試（選項表可能不準；PowerShell 的 `-NoProfile`、`-NonInteractive`、`-NoLogo`、`-NoExit`、`-Sta`、`-Mta` 不帶值）；`builtin` 也是前綴；照（位置、前綴指令、前一個是不是帶值選項）記住走過的地方，不遞迴。原本兩種解讀都遞迴試，`env -u env -u … env` 這類是指數時間（第 2 輪審查 D2：30 組估計 5 分鐘，卡住整個 proxy），`sudo -u a -u a …` 是平方時間，`bash -c` 疊約 1,500 層會遞迴過深。
   - **判斷時間**（第 3 輪審查）：分類在事件迴圈裡同步跑，大量輸入也要線性時間。引號與 heredoc 的正規式先吃掉跳脫、不成對的引號吃到結尾（引號外一長串 `\"` 不會每個位置重掃）；大括號只比 `{…}` 裡沒有空白與大括號的一段，再用程式看有沒有 `,` 或 `..`（`{` 後面一長串逗號不回溯）；超過 64 KiB 不找 heredoc；包裝指令後面同一串尾巴在同層或更淺看過才跳過（`npx npx …`、`watch watch …`；第 3 輪只記長度、不記層數，先在第 3 層淺看過的尾巴讓較淺的層跳過，`watch` ×7～12 加 `/usr/bin/gi[t]` 因此漏掉）；heredoc 同一行只找一次行首行尾。
   - **判斷順序**：F1–F7 都沒命中時才看 F8（涵蓋原本 `if not writes` 會直接放行的情況）；同時命中時回報原本的類別。F1–F7 的判斷與類別不變（只有共用的前綴解析改成線性時間，見上），效果相同（都是只有人能核准）。
   - **收尾條件**：只處理能從指令文字直接看到的詞；變數、腳本、`eval`、編碼都不追（Auto 的動態 shell 本來就只有人能核准）；合併之後不再為新的繞法加規則，寫進已知限制（合併前審查找到的照修）。
6. **不再寫 `.touka_handover.md`**（本 PR，第 2 題甲）：刪掉 `services/handover_service.py`，換靈魂存對話時不再寫交班檔；已經有的檔不刪（不改使用者資料）。換手資訊在專案側欄與 git 紀錄都看得到；`git_write` 擋它被 commit（PR 4a）。
7. **受保護分支名** `main`、`master`（不分大小寫）也在 `utils/git_command.py`，PR 4a 的 `git_write` 從那裡匯入。
8. **讀 git 的底層**（PR 1a）：只有純模組與 `ResourceManager` 的方法，還沒有呼叫端，Touka 的行為不變。
   - **範圍**：物件（loose、pack idx v2＋pack、OFS／REF delta、commit 與 tree 解析、把 tree 攤平成路徑清單）、HEAD 與分支、`.git` 是檔案時的 gitdir 與 commondir、worktrees 清單、repo 自己的 `.git/config`、index 的每一項（`read_index_entries`；下載專案用的 `read_index` 不變）、RM 不跟隨連結的讀取方法、路徑段判斷、共用專案根閘門（決定 4）、`find_secrets`、`is_secret_path`。
   - **物件**：先查 pack 再查 loose（和 git 同順序，REF delta 的 base 也是）；每個物件驗 SHA-1（delta 重組後驗）。每個讀取入口把預期外的錯誤（`OSError`、`ValueError`、`struct.error`、`zlib.error`…）轉成 `GIT_INVALID`，RM 另把碰到連結轉成 `GIT_LINK`，呼叫端只會拿到 `GitReadError`。
   - **大小與層數上限**（`utils/git_objects.py`，超過回 `GIT_TOO_LARGE` 或 `GIT_TOO_DEEP`）：一個物件 32 MiB（含 delta 的中間結果）；一條 delta 鏈裡的 delta 合計 64 MiB，每個 delta 宣告的結果大小合計 128 MiB（`MAX_CHAIN_WORK`，重組前先核對，大結果不會先算出來）；鏈最深 1,000 層；tree 20 萬項、64 層；pack 最多 256 個，每份 idx 64 MiB，一個 store 讀進的 idx 合計 256 MiB（`MAX_IDX_TOTAL`）；攤平後每條路徑 4,096 位元組、合計 32 MiB。refs、config、index 也各有上限（ref 1 萬個、packed-refs 8 MiB、config 256 KiB 與 1 萬項、index 名稱合計 32 MiB）。
   - **工作量預算**（`MAX_STORE_WORK`：一個 `ObjectStore` 1 GiB，超過回 `GIT_TOO_LARGE`）：大小上限只管單一物件，管不了時間；壞掉或惡意的 repo 可以用很多小 delta、很多 delta 指令或很多次查找拖住讀取。所以每個 store 記總工作量：
     - 解壓、重組、驗雜湊與讀進 idx 的位元組；
     - 每條 delta 指令、每次查 pack 時每份 idx 的二分搜尋，各記 `DELTA_OP_WORK`（1 KiB：一條指令在 Python 約 0.3 微秒，約等於複製 1 KiB）；
     - 每個 pack 項目、每次查 loose（查得到、查不到都算，讀之前先記），各記 `_ENTRY_WORK`（16 KiB：讀檔頭、開 zlib、套 delta、放快取的固定成本；結果是空的 delta 也要花時間）。
     - loose 物件解壓的上限是剩下的預算。idx 在解析之前就記大小，載入失敗後下一次讀會重讀、也再記，所以一次載入 idx 最多用掉預算的 25%。重組過的 base 放在每個 store 的小快取（32 MiB；單筆超過 4 MiB 不放；每筆另記 256 位元組，所以最多 131,072 筆）。一個 store 只給一個執行緒用。
   - **`_ENTRY_WORK` 的選值**：在沙盒 clone 這個 repo、`git gc` 之後（2 個 pack、約 5 萬個物件；HEAD 有 213 個 tree、3,276 個檔案）讀 HEAD 並攤平，取 16 KiB 時用掉 1 GiB 的 0.61%（含每次查 pack 與讀 idx；不含時 0.43%；取 32 KiB 是 0.81%），每次約 11 毫秒。結果是空的 delta 在這台每個項目約 6.7 微秒，預算內最多約 65,000 個項目，約 0.44 秒（照審查員量到的較慢速度約 1.8 秒）。照程式的校準（1 KiB 約 0.3 微秒）應取約 22 KiB；取 16 KiB 是讓大 repo 仍在預算內（攤平時每個 tree 約走 1.15 個項目，2 萬個 tree 估約 370 MiB、36%）。要調整時只改常數。
   - **refs**：HEAD 必須是 `ref: refs/heads/<合法名稱>`（detached 只顯示，指到分支以外是 `GIT_UNSUPPORTED`）；那個分支的 ref 是符號 ref 或連結都拒絕；loose ref 優先於 packed-refs；`.git` 是檔案時，gitdir 與 commondir 都要在專案根裡（指到外面回 `outside`），內容和 git 讀到的不同（開頭空白、結尾多的空白）是 `GIT_INVALID`；worktrees 只列出、不檢查那些位置在不在。
   - **config**：只讀 repo 自己的 `.git/config`，`include`、`includeIf` 記下但不跟隨；一次線性掃描，值照 git 的讀法（含接行）；回報寫入工具不支援的原因（`repositoryformatversion`、`extensions.*`、`remote.*.promisor`、`core.worktree`、`core.bare`）。
   - **路徑段**（`utils/repo_paths.py`，畫面、工具、快照共用）：Windows 裝置名稱與不能用的字、`.git` 的各種寫法（大小寫、結尾點與空白、macOS 忽略的字元、`git~1`）、像 8.3 短名的段落都拒絕；一條路徑最長 4,096 位元組。Windows 裝置名稱只有 `isolation_policy.WINDOWS_RESERVED_NAMES` 一份，技能名稱也用它。`is_secret_path` 比對前用同一套 `folded_name` 正規化。
   - **金鑰掃描**（`find_secrets`，給 PR 4a 的 commit 前檢查）：只回第幾行與種類，不回比對到的文字；共用既有樣式（PRIVATE KEY 改成找標記的線性寫法，既有樣式與 `redact_secrets_from_content` 不改）。私鑰標記（PR 4a DEV-B 第 2、3 輪補）：PEM 與 PGP 的 `-----BEGIN …PRIVATE KEY( BLOCK)?-----`、SSH2 的 `---- BEGIN SSH2 …PRIVATE KEY ----`（SSH2 公鑰不算），`…` 是最多 64 個大寫英文、數字、`_`、`-` 與空白（`ED25519`、`X25519`、`OPENSSH_` 都認得）；PuTTY 的 `PuTTY-User-Key-File-<數字>: `（只寫了標記字串的原始碼不算）；種類都是 `private_key`。`re` 比對時不放 GIL，所以分段掃（每段 16 KiB、重疊 4 KiB），每次呼叫都短，不會卡住 Touka。整次超過 60 秒或命中超過 1,000 個都丟 `SecretScanIncompleteError`，呼叫端當成拒絕。
9. **`git_write` 的寫法**（PR 4a，決定 2 的實作）：
   - **核准**：`commit`、`new_branch` 在 `BUILTIN_TOOL_RISK` 與 `MIN_TOOL_RISK` 都是 `dangerous`（範例政策也加；寬鬆的政策檔降不下來）：Manual 跳卡、Auto 送審查員、YOLO 直接跑，要隔離（`ISOLATION_REQUIRED_TOOLS`、`ISOLATION_WIRED_ACTIONS`），沒有執行器時 Auto／YOLO 只有人能核准、沒人在場拒絕。工具本身照執行器傳的 `auth_level` 重新分類（禁令 5），要核准時只認人的卡或審查員的放行，和終端同一套。審批卡的同意範圍是動作、分支、訊息與檔案清單；卡上的 `paths`、`message` 和 `command` 一樣保留到 8 KB（`approval_flow.APPROVAL_FULL_PREVIEW_ARGS`），`paths` 一律排第一、`message` 一律排最後（不分工具；塞滿空行的訊息、模型多帶的參數都擠不掉 `paths`），仍有參數被截斷時人按的核准不算（`card_truncated`），人一定看得到這個 commit 的全部檔案與訊息。送審沿用現有的 `ReviewRequest`（不改 `tool_executor._run_auto_review`、`_review_identity`、`auto_reviewer.py`）。
   - **只在專用空間**：隔離政策對 `git_write` 多一條：專案不在專用空間時任何模式都 DENY（`not_in_project_space`），不跳卡、不送審；工具再查一次。專案只來自 ctx／session（禁令 66 ③），過共用專案根閘門（`structural=True`）。
   - **子代理**：`safety.SUBAGENT_DENIED_TOOLS`（程式常數）讓子代理的列出與執行都 DENY，窄開關打不開；工具看 `subagent_run` 再擋一次。`permissions.json` 不用改（Owner 是 `*`、Debugger 繼承，Subagent 的名單本來就沒有）。
   - **proxy 先檢查**（純 Python 讀 `.git`，見決定 8）：沒有 repo、gitdir 不能用、detached HEAD、目前分支是符號 ref、config 格式不支援或有 `include`／`includeIf`、gitdir 或 commondir 的 `info/attributes` 提到 filter、index 有衝突／intent-to-add／skip-worktree／assume-unchanged 都拒絕。目前分支要等於參數 `branch`，名稱規則和 new_branch 一樣（見下一項；`upper()` 後比，`maın` 的 ı 也算），也查同名的遠端追蹤分支與 tag。HEAD 的 tree 先照 git 的 canon_mode 正規化（舊式 100664 算 100644，不然和 index 比會誤判成清單以外的改動）。路徑最多 200 個（工具的合約與 service 都查），過 `split_repo_path`、不重複、沒有雙向控制字元（U+061C、U+200E/F、U+202A～202E、U+2066～2069：審批卡上的檔名會被它偽裝；訊息也不收，訊息另外不收所有格式字元 Cf；路徑還要 `isprintable()`，落單的 surrogate〔原本在檢查途中丟出沒處理的例外〕、零寬字元、NBSP 都回 `bad_path`；只在 `git_write` 擋，不改 1b 共用的 `repo_paths`）、不在 gitdir 或 commondir 裡；`is_secret_path`（`.env` 類、Touka 密碼檔）、私鑰檔名（`PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`）與帳密檔名（`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`：`.git-credentials`、`.netrc`、`.npmrc`、`.pypirc`、`.pgpass`、`.htpasswd`、`secring.gpg`、`.kdbx`、`.p8`、`.pkcs12`；兩份都和 PR 1b 讀 git 不顯示內容的是同一份）、專案根的 `.touka_handover.md` 拒絕（子資料夾裡同名的是一般檔）；路徑本身也用 `find_secrets` 掃，檔名或資料夾名裡有疑似金鑰也回 `blocked_file`（會進 commit 的 tree）。暫存區和 HEAD 不同的路徑都要在清單裡。不跟隨連結讀檔，不是一般檔（資料夾、連結，或原本是連結、子模組的項目）拒絕；合計 32 MiB（超過回 `too_large`，訊息說是要 commit 的檔案太大；repo 本身的資料太大是另一句）；`find_secrets` 掃描（commit 訊息也掃，命中回「(commit message):行號 (種類)」；有 UTF-16 的 BOM 就照它解碼，UTF-32 的 BOM 再加一份（UTF-32 LE 的 BOM 開頭就是 UTF-16 LE 的 BOM，UTF-16 LE 的內容第一個字是 U+0000 時兩種都要掃），後面再接 UTF-8 解的那份一起掃，BOM 後面其實是 UTF-8 的私鑰也找得到，後面幾份的行號會多算前面幾份的行數（三份時 UTF-8 那份多算前兩份）；每個檔新舊兩版各 ≤ 60 秒，開始下一個檔前合計已過 60 秒就停，最後一個檔可能在接近 60 秒時才開始，所以最多約 180 秒），HEAD 版本已經有同一種、同一段命中文字的不算（`SecretHit` 多一個結束位置，仍不回文字），私鑰只命中 BEGIN 標記、看不到金鑰本身，一律算；只回「檔名:行號 (種類)」最多 20 筆，掃不完拒絕。執行位元：原本有項目照原本的；新檔照 stat 的擁有者位元（0o100，和 git 一樣），`core.filemode=false` 時一律 644。預期的 tree 和 HEAD 一樣時拒絕。
   - **執行器裡跑 git**：每次經 `prepare_command` 在執行器裡跑（同終端的 scope 與同意），cwd 是專案根，`--git-dir` 與 `--work-tree=.` 都用相對路徑（不用轉換 proxy 與執行器的路徑）；環境只給固定的 `PATH`（`git_command.GIT_SEARCH_PATH`＝`/usr/bin:/bin`，映像的 git 是 apt 裝的；不從 proxy 自己的 PATH 過濾）與 `LC_ALL=C`。固定前綴 `hardened_git_argv`（計畫 A5 的整串；作者與 committer 是靈魂 ID、email `<ID>@touka.invalid`，`user.*`、`author.*`、`committer.*` 都用 `-c` 蓋掉，因為 `author.*`、`committer.*` 比 `user.*` 優先，repo 或 HOME 設了就會換掉名字；`i18n.commitEncoding=UTF-8`，repo 的設定改不了 commit 物件的編碼標頭）。commit：`hash-object --no-filters -w --` 的編號要等於 proxy 算的 → `update-index --add --cacheinfo`、`--force-remove --` → `write-tree` → proxy 攤平新 tree 和預期整棵比，不同就拒絕（讀不到新 tree 時照讀 git 的原因回，不說成 `index_changed`）→ `commit-tree --no-gpg-sign` → `update-ref --no-deref` 帶舊值（全零代表分支還不存在）。`update-index` 之後任何一步被拒（tree 不同、git 失敗或逾時、分支被移動），都把這些路徑的 index 項目還原成第 1 步讀到的（原本沒有的拿掉）；還原那一步失敗或自己出錯時，錯誤另帶 `index_restored: false` 與一句說明，原本的 `reason` 不變（禁令 59）。new_branch：名稱照 git ref 規則、每段安全、ASCII；整個名字不是 `HEAD` 或 `ORIG_HEAD`、`FETCH_HEAD` 這類 `*_HEAD`、不像縮寫的 commit 編號（4～40 個十六進位字，或 `git describe` 的 `…-g<編號>`，git 也會照它找到那個 commit）、第一段不是 `refs`／`heads`／`remotes`／`tags`、任何一段不是 main／master（都不分大小寫；`git_command.is_writable_branch`）；已經有（含符號 ref）拒絕；`refs/<名稱>`（`refs/stash`、`refs/notes/commits`、`refs/pull/1/head` 這類：git 解析簡寫時比分支先找）、`refs/remotes/<名稱>`、`refs/tags/<名稱>` 或其下已經有 ref，或第一段是已經有 ref 的遠端（`refs/remotes/<第一段>`），都拒絕（`bad_branch_name`；loose 或 packed-refs，packed 不分大小寫比）；新分支、以及 HEAD 還沒有 commit 時的 commit，另外照同一個函式查 `refs/heads/<名稱>`（HEAD 已有 commit 時不查，目前的分支本來就在那裡；還沒有 commit 時 packed 裡只差大小寫的人類分支會被第一個 commit 蓋掉）：只在 packed-refs 裡的 `topic`，在 NTFS 上會被新建的 loose `Topic` 蓋掉（之後 `topic` 讀到的是靈魂的 commit），完全同名的照舊回 `branch_exists`，不然 `git rev-parse origin/x` 會解析成靈魂的分支、和遠端同名的分支會蓋過 `origin/HEAD`、之後才 fetch 到的同名遠端分支會被遮住；`update-ref --no-deref <新> HEAD 全零`（還沒有 commit 時略過）→ `symbolic-ref HEAD`，工作區與暫存區不動。每次 60 秒，逾時收掉整個程序樹；輸出最多留 64 KiB，失敗時回最後 2,000 字（先遮金鑰）。每次的程序和終端一樣登記到執行中子程序（按停止、重置或刪除靈魂時收得到），登記後再看一次是否正在重置。
   - **錯誤**：一律 `build_tool_error`，`reason` 分得出原因（`protected_branch`、`branch_mismatch`、`staged_outside_paths`、`secret_found`、`blocked_file`、`not_in_project_space`、`card_truncated`、`changed_during_check`、`index_changed`、`git_failed`、`agent_busy`…，全部列在 `PROXY_INTERFACE.md`）；沒有新增錯誤碼（1233～1236 沒用到）。

## 修訂

- **ADR-0246**：底線多一類 F8（三種模式都只有人能核准）；F1–F7 的類別與判斷不變，也沒有任何放寬欄位。F1–F7 與 F8 共用的前綴解析（`_candidates`）改成線性時間：帶值選項後面的字原本全部也當指令試，現在每段只試前 2 個（照「是值」往下找的那條一定走完）。
- **ADR-0332 決定 9**：「proxy 與執行器都不跑 git」照舊；讀取範圍從 index 擴大到物件與 refs（PR 1a 起）。寫入只在 `git_write` 的固定流程、在執行器裡跑。

## 和計畫不同的地方

- **F8 的位置**：計畫寫「放在 `_classify_shell` 的 `if not writes` 之前」。實作放在 F1–F7 都沒命中之後，同樣不會被 `if not writes` 略過；差別只在同時命中時回報哪一類（原本的類別優先），效果一樣。這樣既有測試裡 `git -C <工作區> reset --hard` 這類仍是 F4，F1–F7 的行為不變。
- **不用 shlex**：計畫寫用 shlex 去掉引號與跳脫。shlex 只回詞，分不出 `&` 是不是在引號裡：先照符號分句再交給 shlex 時，`git --namespace '&' push origin main`、`git branch x '&' -D main` 會被切成兩句而漏掉（最後審查 H2）。改成自己照 POSIX 規則拆，引號裡的符號不分句。
- **解析失敗**：計畫寫「解析失敗就算 F8」。照寫的話，引號不成對的 heredoc（`cat > a.md <<'EOF'` 加一行 `Don't …`）在 YOLO 心跳裡也會變成只有人能核准、沒人在場被拒，和 git 無關的指令也受影響。改成拿掉引號與跳脫字元後看得到 git 一類的詞才算；看不到時 shell 也拼不出 git（變數與編碼本來就不追）。第 2 輪審查（FP2）後再縮小：撇號不成對的說明文字常有 `hub`、`tea` 這類英文字，拆不了時只看 `git`、`gh`、`glab`。
- **「看」的白名單補了幾個**：第 1 題甲說「看」照原規則。第 2 輪審查（FP5）後，継初把 `merge-base`、`remote`（不帶動作、`-v`、`show`、`get-url`）、`config` 的讀取、`reflog`／`reflog show`、`worktree list`、`branch`／`tag` 的 `--sort`、`--format` 也算進「看」。
- **內嵌的 `-c` 只對 shell 一類**：第 1 輪是任何指令後面的 `-c` 都當內嵌指令，`grep -c 'git commit'`、`python3 -c "…git status…"` 會被誤擋（第 2 輪 FP4）；改成只對 shell 一類與 `su`、`flock`、`script`、`npx`。`python3 -c` 裡的 git 只剩任何位置那層（推送一類）看得到。
- **seek 加 read，不用 pread**（PR 1a）：計畫寫 `git_pack` 只用 pread。Windows 沒有 `os.pread`，改成先 seek 再 read；`ObjectStore` 與它開的 pack 只給一個執行緒用（docstring 寫明），讀取位置不會被別的執行緒移動。
- **工作量預算**（PR 1a）：計畫只有大小與層數上限。審查時發現大小上限管不了時間（很多小 delta、很多指令、很多次查找），加了決定 8 的一個 store 總工作量；之後幾輪再把每個項目的固定成本、每次查 pack、讀 idx 算進去。
- **流程放在 `services/git_write.py`**（PR 4a）：計畫 A3 只列工具檔。檢查與流程約 580 行，放進服務層，工具檔只留核准、專案根與執行器呼叫；測試用本機真 git 換掉執行器跑完整流程。
- **專用空間以外在政策層就拒絕**（PR 4a）：計畫寫工具裡拒絕、政策只拒絕結構層 `refused`。照計畫的話，一般專案的 `git_write` 會先跳卡（Manual）或送審（Auto），核准後才被工具拒絕；改成政策層直接 DENY，工具再查一次。
- **`--work-tree=.`、相對的 `--git-dir`**（PR 4a）：計畫寫 `--work-tree=<專案根>`。cwd 已經是專案根，用相對路徑不必把 proxy 看到的路徑換成執行器裡的路徑；容器測試核對頂層就是專案根。
- **PATH**（PR 4a）：計畫寫「核對 PATH，不然改用系統路徑解析出的位置」。第一版是從 proxy 的 PATH 只留系統資料夾底下的絕對路徑；DEV-B 審查指出 proxy 自己的 PATH 不該決定執行器找哪個 git，改成固定常數 `GIT_SEARCH_PATH`（`/usr/bin:/bin`）。另設 `LC_ALL=C`。
- **訊息可以有換行與 tab**（PR 4a）：計畫寫不含控制字元；多行的 commit 訊息很常見，所以換行與 tab 可以，其他控制字元（含 NUL、C1）、格式字元（Cf：雙向控制、零寬字元、tag 字元）與落單的 surrogate 不行。
- **第 5 步比整棵 tree**（PR 4a）：計畫寫比改動的路徑與內容；實作比攤平後的整棵 tree 和預期（較嚴，結果相同）。
- **`info/attributes`**（PR 4a）：計畫寫 `.git/info/attributes` 指定 filter；實作 gitdir 與 commondir 的都看，內容不分大小寫出現 `filter` 就拒絕（多擋可以接受）。
- **計畫沒寫、4a 多做的**：工具照 `auth_level` 重新分類（和終端一樣）；讀 git 被拒的原因分開回報（連結、太大、符號 ref、格式不支援）；執行器裡的 git 登記到執行中子程序（終端與互審驗證都有登記）。產品行數因此超過原本的停止線 1,000，維護者在總覽板第 142 項改成 1,100；DEV-B 審查第 2 輪的修正（100664、分支名、雙向控制字元、私鑰標記、BOM、執行位元、小修）在第 145 項改成 1,175；第 3 輪（訊息排最後、訊息掃金鑰、像 commit 編號與 `*_HEAD` 的分支名、`i18n.commitEncoding`、BOM 後接 UTF-8、遠端名稱開頭的分支）照同一條線做完，剛好 1,175；第 4 輪（新分支查只差大小寫的分支、卡上 `paths` 排第一、先看 UTF-16 的 BOM、訊息裡落單的 surrogate、`git describe` 格式的分支名、PuTTY 版本最多 3 位數、錯誤訊息說出新規則、路徑裡的金鑰）都是 0 行的改法，仍是 1,175；第 5 輪（HEAD 還沒有 commit 時也查只差大小寫的分支、`refs/<名稱>`、路徑 `isprintable()`、訊息不收 Cf）也是 0 行。
- **私鑰檔名只有一份**（PR 4a、1b）：兩個 PR 原本各自寫一份私鑰檔名；照継初的安排放在 `git_command.py` 同一個位置、內容相同（`PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`）。1b 審查發現讀 git 照樣顯示 `.git-credentials` 這類檔的內容、4a 卻不准 commit，兩邊名單對不上；帳密檔名也改成同一段共用（`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`，順便加了 `.pypirc`、`.pgpass`、`.htpasswd`、`secring.gpg`、`.kdbx`、`.p8`、`.pkcs12`）。`git_write` 不能 commit 的檔名就是這兩份，沒有自己的清單。
- **審批卡預覽**（PR 4a）：計畫寫「`services/tool_previews.py` 若適用」。那裡只有本機小幫手的可用性預覽，不適用；審批卡原本一般參數只留 200 字（10 個短路徑就看不全，DEV-B 審查 HIGH），改成 `approval_flow` 讓 `git_write` 的 `paths`、`message` 和 `command` 一樣保留到 8 KB，仍被截斷時人按的核准不算。
- **`isolation.compose.yml` 沒改**（PR 4a）：容器測試的執行器映像已經有 git，`tests/docker/executor_check.py` 加兩項檢查就夠。

## 後果

- 終端裡的 `git push`、`gh pr create` 一律跳卡給人（YOLO 也一樣），沒人在場直接拒絕；commit、merge、reset、刪或強制移動分支、改 git 設定也一樣，靈魂平常改用 `git_write`。
- 終端裡的 `git status`、`git diff`、`git add`、`git switch -c x` 照原本的模式規則（Auto 送審查員、YOLO 直接跑）。
- 專案根不再出現新的 `.touka_handover.md`。

## 已知限制

### 底線 F8（PR 5）

- 「一律要人核准」只管得到終端指令文字：靈魂先寫腳本再執行、用變數或 `eval` 拼出指令、或另外裝了能推送的外掛工具（MCP，不經底線）就管不到；執行器能上網，推到不需要帳號的地方不需要憑證。
- 名字另外取的不追：`alias g=git` 之後的 `g push`、`hash -p`、shell 函式、把 git 複製或連結成別的名字、用 `.cmd`／`.bat` 包一層；PowerShell 把 git 寫在指派右邊（`$null = git …`）、點號呼叫（`. git …`）或 `Start-Process git -ArgumentList …`。包裝指令名單以外的包法（`docker exec … git commit`）也不認。這些只剩任何位置那層看得到的推送一類。
- cmd 的 `^`、PowerShell 的反引號只在 git 一類的詞上當成跳脫看（直接算）；寫在子指令或選項裡（`git pu^sh`）時照一般字元比，指令位置那層當成認不得的子指令而算 F8，任何位置那層看不出來。其他混淆（`${x:-git}` 這類參數展開、`$(printf …)` 組出的指令名、編碼）不追。
- 內嵌指令與包裝指令疊超過 3 層時不再拆，看得到 git 一類的詞就算（多擋）；包裝指令疊超過 3 層時，後面有萬用字元（`*`、`?`、`[`）也算（`watch watch watch watch ls *.py`、`uv run npx watch flock /tmp/l ls *.txt` 會被擋）。
- 任何位置那層會多擋：`echo "git push"`、提到 `gh pr` 的字串、搜尋 `git -c` 的指令（`grep -rn "git -c" docs/`）都要人核准；直接執行 `git-` 開頭的腳本或程式（`./git-helper.sh`、`git-lfs`）也算 F8（第 2 輪 FP6）。
- 白名單裡的子指令（`git diff`、`git log`、`git status`…）仍可能照 repo 已經有的設定執行程式（`core.fsmonitor`、`diff.external`、`diff.*.textconv`、`filter.*`、`core.pager`）。設定要先寫進 repo，而終端裡的 `git config` 寫入、帶值的 `-c` 與 `GIT_` 環境變數都是 F8；靈魂直接改 `.git/config` 檔案不經底線，和先寫腳本再執行一樣管不到。
- F1–F7 的指令位置還不認 shell 保留字與合寫的 `-lc`（`if rm …`、`bash -lc 'rm …'`）；F8 已經認。F1–F7 的同一個缺口是後續任務，本 ADR 不改 F1–F7 的判斷。
- 前綴解析每段只把前 2 個帶值選項後面的字也當指令試：選項表寫錯、第 3 個之後真的是指令時認不出來（照「是值」往下找的那條仍會找到後面真正的指令）。
- heredoc 的結尾標記寫成 `<<\EOF` 這類（反斜線引號）時不認，內文照指令拆（只會多擋）。
- 刻意混淆的寫法認不出來（第 3 輪審查，不修）：ANSI-C 引號 `$'\''` 讓拆句判斷錯；`{fd}>/dev/null git …`；`env -vS'…'`、`env -iS'…'`、`env -a`；`exec -a x git …`；`time { …; }`、`time ! git …`（本 PR 的行數上限內沒修）。
- 第 4 輪審查記下、不修：不換行空白（U+00A0）或垂直定位字元接 `#`（拆句與 heredoc 不當它是空白；`isspace()` 不改，以免影響 CRLF）；變數組字的大括號 `{$x,g}it`；cmd 不把 `#` 當註解（`cmd /c "# x & git commit -am x"`）與 PowerShell 的區塊註解 `<# … #>`（只在 Windows 原生模式，推送仍由任何位置那層擋）。
- 第 5 輪審查記下、不修（後續）：命令字串本身以 `+` 或 `-` 開頭時（`bash -c -- '+x; git reset --hard HEAD~3'`、`script -qc '-x; git reset …' /dev/null`、`su bob -c '-x; …'`）會被當成選項跳過而放行；屬刻意混淆，推送一類仍由任何位置那層擋。
- 刻意多擋（照「看得到就算」）：`GIT_PAGER=cat git log`（`GIT_` 環境變數）、`xargs git add`、`echo '$(git commit)'`（任何位置那層）；`hub`、`tea` 出現在 heredoc 內文或一般文字也會被任何位置那層擋（`This hub repo …`）；舊寫法的讀取 `git config user.email`；`uv run python manage.py test hub`；`git status && bash`（同一句裡有 git 一類的詞又有從標準輸入讀的 shell）；`uv run pytest tests/git -k push`；`xargs … sh -c` 前後有 git 一類的詞；包裝指令後面 `./`、`~/` 開頭、最後一段是 `hub`、`tea`、`gh` 或 `git-*` 的路徑（`npx eslint ./src/hub`）；`git ls-files | xargs grep -l sh`（xargs 後面有 `sh` 這個字）；沒加引號、內文有 `$(…)` 的 heredoc，內文裡出現 git 一類的詞；`mkdir -p src/{a,b} && git status`（同一條指令有大括號展開又有 git 一類的詞）；`echo ${name,,} && git status`（`${x,,}` 被當成大括號展開）；`bash script.sh -co x 'git reset …'`（其實是傳給腳本的參數）；`$(…)` 的引號裡有不成對的括號、又看得到 git 一類的詞時整句算（括號配對可能錯）。

### 讀 git 的底層（PR 1a）

- 壞掉的 pack 不會改讀 loose：比 git 嚴，失敗就拒絕。pack 資料夾一壞（例如有一份 idx 的檢查碼不對），連 loose 物件也讀不到。
- 查 loose 的成本照次數記，不看實際花的時間；Docker Desktop 掛 Windows 資料夾時每次查找是毫秒級，很多很小的 tree 時耗時由次數決定。PR 1b 加讀取次數上限。
- 暫時性的讀檔錯誤（`TimeoutError`、EMFILE、EIO）會判成 `GIT_INVALID`。之後要加時間預算時，用不繼承 `OSError` 的例外，才不會被當成壞資料。
- 幾 MiB 的檔案經過 `git gc` 後 delta 鏈很深時，舊版本可能讀到 `GIT_TOO_LARGE`（工作量預算）。
- packed-refs 裡同一個 ref 有重複項目時取最後一筆，git 可能拿另一筆；只影響顯示。
- pack 或 idx 是 hardlink（`st_nlink > 1`）時不拒絕；同一份 idx 用很多名字重複讀進來，由一個 store 的 idx 合計上限 `MAX_IDX_TOTAL` 封住。
- `README~1`、`notes~2.md` 這類像 8.3 短名的罕見名稱會被當成不安全的路徑（可能是 `.git`、`.env` 的別名，寧可擋錯）。
- `WINDOWS_RESERVED_NAMES` 擴大後，`com0`、`lpt0` 這類名字不能再當技能名稱。
- `find_secrets` 會漏：超過 4 KiB 的 JWT 剛好跨在分段邊界、`Bearer` 後面墊了 4 KiB 以上的空白（分段大小與重疊照計畫，不改）。

### git 寫入（PR 4a）

- 執行器能上網、靈魂寫得到 `.git`：前綴擋得住 hook、filter、fsmonitor、延遲抓取與簽章程式，但 proxy 檢查之後、git 執行之前若 `.git` 被別的指令改掉（例如換掉 config），只有 tree 比對、`hash-object` 編號比對與 `update-ref` 舊值比對把關；這些比對以外的設定改變不會被發現。
- `update-index` 遇到時間太近的項目會重讀工作區的檔案、套 clean filter；`--no-filters` 只管 `hash-object`，擋這一步的是 `--attr-source=<空 tree>`、`core.attributesFile=/dev/null` 與 `info/attributes` 的檢查。之後 git 若多一種讀屬性的地方，這一步要重看。
- 被拒時 `hash-object -w` 已經把檔案內容寫進物件庫（沒有 commit 引用，`git gc` 會清；名稱檢查與金鑰掃描都在這之前）。
- 還原也是一次 git 呼叫；還原失敗時只能照實回報（`index_restored: false`），暫存區可能留著那次的項目。按停止（取消）或執行器中途不能用（`IsolationUnavailableError`）時不還原：分支不動，但暫存區可能留著已經 `update-index` 的項目。
- 金鑰掃描照 `find_secrets` 的已知限制（決定 8）；「HEAD 已經有同一種、同一段命中文字的不算」表示把舊金鑰搬到別的檔仍會報，但同一個檔裡重複或重新排列已經有的那一段不報。私鑰一律報：HEAD 已經有私鑰標記的檔（例如測試用的假金鑰），改了內容就不能用 `git_write` commit。
- 不能 commit 的檔名只看最後一段：要看路徑才認得出的帳密檔（`.aws/credentials`、`.docker/config.json`、`.kube/config`）與備份名（`id_rsa.bak`、`.old`、結尾 `~`）不擋，只剩金鑰掃描看內容。
- 金鑰掃描只在有 BOM 時照 UTF-32／16 解碼；沒有 BOM 的 UTF-16、base64 編碼的內容與壓縮檔裡的金鑰掃不到。
- 和終端 `git add` 不同的地方：`core.filemode` 只看 repo 自己的 config（HOME 與系統設定不看）；檔案照原樣 commit（`--no-filters`），不照 `core.autocrlf`、`text=auto` 換行。
- 雙向控制字元只在 `git_write` 的路徑與訊息擋；讀 git 的畫面（PR 1b）照常列出這種檔名。分支名稱只收 ASCII，所以不會有。
- 同名的 ref 檢查會多擋：`refs/tags/<名稱>`、`refs/<名稱>` 是資料夾（有 `<名稱>/v1` 這類 tag，或 `refs/notes/commits`）時，名稱也算被用掉（例如 `notes`）；`cafe`、`1234` 這類全是十六進位字的分支名，與 `fix-gcafe`、`feature-g1234` 這類 `-g` 接 4 個以上十六進位字結尾的（像 `git describe` 的格式）也拒絕。
- 每次 commit 與 new_branch 都讀整個 packed-refs（上限 8 MiB），超過回 `too_large`。
- 「分支已經有」（`_branch_exists`，共用的 `git_refs.read_branch`）比 packed-refs 時分大小寫；只差大小寫的已有分支改由同名檢查擋下，所以 NTFS 上 packed 裡已有 `feature` 時新建 `Feature` 回 `bad_branch_name`，不是 `branch_exists`。
- 審批卡畫的是模型送來、還沒驗證的參數：內建工具的合約驗證在核准之後才拿掉多帶的鍵（`request_id`、`agent_id`、`model`、`session_id`、`_ctx` 這類），這些鍵塞滿換行仍能把 `branch`、`message` 推到卡片要捲動的地方；`paths` 一定在最上面。所有工具原本都有這個弱點，完整修法交給後面的小 PR（見下面「交給後面 PR 的事項」）。
- `.git` 最上層任何內容是 commit 編號的檔，都會遮住同名的分支（git 解析簡寫時先找那裡）；`AUTO_MERGE`、`MERGE_AUTOSTASH`、`BISECT_EXPECTED_REV`、`NOTES_MERGE_*` 這類 git 自己用、不以 `_HEAD` 結尾的名字仍能當分支名。前提是有人寫得到 `.git`。
- loose 裡已有 `topic/x` 時建 `topic`，回的是 `repo_invalid`（「git 資料讀不安全」），訊息會讓人以為 repo 壞了；只在 packed 時正確回 `bad_branch_name`。
- 遠端只在 `.git/config` 設好、還沒有任何 ref 時，第一段是遠端名稱的分支擋不到；分支建好之後才加的遠端也擋不到。
- 只有 `origin/topic` 時可以建 `topic`，之後 `git switch topic` 切到靈魂的分支，不再自動從 `origin/topic` 建追蹤分支；和檔名同名的分支（`README.md`）會讓 `git checkout README.md` 切到分支，而不是還原那個檔。
- BOM 和內容的編碼不一致（UTF-8 的 BOM 接 UTF-16 內容、UTF-16 LE 的 BOM 接 BE 內容等）時掃不到。
- 路徑裡的金鑰回 `blocked_file`，錯誤訊息和其他路徑錯誤一樣寫出路徑（是模型自己送的，卡上也看得到）；分支名稱裡的金鑰不掃。
- 路徑掃金鑰會多擋：一段以 `sk-` 開頭、後面接 12 個以上英數或連字號的名稱（`sk-learn-pipeline.py`、`packages/sk-ui-library-core/`）、含「`Bearer ` 加 12 個以上字」的名稱（樣式會跨過 `/`，整個資料夾都擋）、`xox[abposr]-` 開頭的名稱、用範例金鑰命名的測試資料。HEAD 已有的這類檔，修改與刪除也擋，要請使用者自己 commit。內容掃描本來就有同樣的多擋。
- 路徑要 `isprintable()`：零寬字元、NBSP、全形空白（U+3000）這類的檔名都不收（ASCII 空白照收）。訊息不收所有 Cf：ZWJ 組成的 emoji 與軟連字號也不收（一般 emoji 照收）。
- `FF FE 00 00` 開頭的檔要多解一份：32 MiB 的檔記憶體尖峰約 224～352 MiB，由 60 秒的掃描時限收住。
- 舊式 PGP 的 `PGP SECRET KEY BLOCK`（pgp2）、SSH1 與 age 的私鑰格式認不出來。
- 訊息裡的 U+2028、U+2029 仍收（只是換行；路徑裡不收）。檔案內容裡的金鑰中間夾零寬字元時掃描比不到。
- 容器裡的 commit、前綴（`--no-deref`、`--no-lazy-fetch`、`--work-tree=.`）只在 CI 的容器測試驗；本機 Windows 沒有執行器。
- 只有 `new_branch` 能換分支；切到已經有的分支、合併、push 都不提供（終端裡是 F8，只有人能核准）。

## 交給後面 PR 的事項（PR 1a 留下）

- vulture 基準（`tests/lint/vulture_baseline.json`）記了 13 個目前只有測試在用的函式（`git_dir_of`、`project_lstat`、`parse_config`、`unsupported`、`flatten_tree`、`parse_commit`、`list_branches`、`list_worktrees`、`read_branch`、`read_head`、`is_secret_path`、`split_repo_path`、`find_secrets`）；PR 1b、4a、4b 接上後要從基準拿掉。
- PR 1b：狀態與快照排除實際的 gitdir 與 commondir（`.git` 檔案寫 `gitdir: src/fake` 時）；`flatten_tree` 給的原始位元組路徑碰檔案系統前先過 `split_repo_path`；用 `git_list` 做判斷前，修好「列資料夾時剛好有檔案被刪，可能少列卻不報太多」；加讀取次數上限（查 loose、很多很小的 tree）；`st_nlink > 1` 的檔案不顯示內容。
- PR 1b、2：`ZonePathRequiredError` 改用獨立的原因碼（目前併進 `GIT_INVALID`，原因留在 `__cause__`）。
- PR 1b、3、4b：一次請求只用一個 `ObjectStore`，工作量預算才算數。
- PR 4a：`maın`（U+0131）這類寫法繞主分支保護；repo 設定有 `include` 時拒絕寫入。（PR 4a 已做，見決定 9）
- Windows 本機模式的唯讀開檔是先開再檢查（ADR-0292 既有界線），這個 PR 不改。

## 交給後面 PR 的事項（PR 4a 留下）

- vulture 基準：4a 接上後拿掉 11 個（`git_dir_of`、`project_lstat`、`parse_config`、`unsupported`、`flatten_tree`、`parse_commit`、`read_branch`、`read_head`、`is_secret_path`、`split_repo_path`、`find_secrets`）；`list_branches`、`list_worktrees` 留給 1b／4b。
- PR 1b：`git_command.py` 的私鑰與帳密檔名段落和 4a 是同一段，後合併的 PR 只留一份。
- PR 2：畫面要顯示 `git_write` 被拒的原因時，照 `reason` 對應錯誤碼（4a 沒用到 1233～1236）。
- 審批卡的完整修法（所有工具）：內建合約工具的卡片改用驗證後的參數，或不畫會被拿掉的鍵；継初另開小 PR，4a 合併後做。
- 1b 的 `git_read` 判斷檔案開頭是不是私鑰時只照 UTF-8 解，有 BOM 的 UTF-16 私鑰認不出來；4a、1b 都合併後和 base64 編碼的 PEM 一起處理。

## 不採用

- 讀取也在執行器跑 git：repo 設定的 filter、fsmonitor、延遲抓取會在不需要核准的「看」裡執行，非專用空間與沒有執行器的部署也看不到。
- dulwich、pathspec 依賴：前者新版會照設定跑 filter，後者新增執行期依賴而且會被特殊寫法拖住。
- 把交班檔改寫到 `.git` 裡（第 2 題乙）或照舊寫在專案根只靠 git 工具擋（第 2 題丙）。
- 終端裡的 commit 照原本的模式規則（第 1 題乙）：金鑰檢查和主分支保護會被終端繞過。

## 驗證

- PR 5：`tests/unit/test_hard_floor_f8_security.py`（F8 各寫法、六輪最後審查找到的繞法〔zsh 黏在同一個詞的 `-o` 值、`+c`；合併的短選項 `bash -co pipefail`、`-coo a b`；大括號項目加引號、`config --co`、`$(…)` 配對錯、heredoc 下一行才接 shell、包裝指令一長串後的萬用字元、`bash -c -o pipefail`、`)#`、結尾標記帶引號或其他字；註解、大括號序列、`config --comment`、`bash /dev/stdin`、`source <(…)`、`bash -c --`、包裝指令後的絕對路徑、`builtin`、`$(…)` 內容含右括號、沒加引號的 heredoc、`function`；大小寫、引號裡的符號、保留字、跳脫、`GIT_` 環境變數與 `-c`、超過 3 層；大括號展開、`xargs git`、`bash -lc`、`env -S`、`| sh`、跑外部程式的選項、反引號、萬用字元、包裝指令、寫在前面的重導向、代管平台的動作〕與誤擋〔heredoc 內文、英文字、包裝指令後的路徑、`grep -c`、「看」的子指令〕、不該擋的、前綴與選項一長串的判斷時間、64 與 128 KiB 的特殊輸入在 5 秒內（量的時候關掉垃圾回收）、包裝指令一長串時每層最多看一次（數呼叫次數）、PowerShell 不帶值的開關不吃掉 F7 的指令、三種模式都是 `HUMAN_ONLY`、無人在場拒絕、黑名單 DENY 不放寬、F1–F7 的類別不變、名單常數的來源與一致性）、`tests/unit/test_handover_file.py`（換靈魂存對話不寫交班檔、已經有的不刪）；既有底線測試裡改成 F8 的指令照第 1 題甲調整。
- PR 1a：`tests/unit/test_git_objects_security.py`（loose、pack、delta、上限與工作量預算、快取、和真 git 寫的每個物件對照）、`test_git_refs_security.py`（HEAD、符號 ref、packed-refs、gitdir 與 commondir、worktrees、和真 git 寫的對照）、`test_git_config_security.py`（線性時間、include、和真 git 讀到的值對照）、`test_git_index_entries.py`（和 `git ls-files` 對照）、`test_repo_paths_security.py`、`test_project_root_gate_security.py`、`test_find_secrets_security.py`（分段、時限、命中上限、事件迴圈不卡住）、`test_git_read_no_subprocess_security.py`（讀取路徑不啟動子程序）；RM 方法另登記進權限修復與字串區的既有測試。真 git 只在沙盒 tmp 跑（`tests/support/real_git.py` 隔離全域設定、hook 與環境變數）。每批修正都先跑沒改壞的基準，再逐項改壞確認對應的測試變紅。
- PR 4a：`tests/unit/test_git_write_security.py`（純函式、合約、政策〔三模式、寬鬆政策檔、子代理含窄開關、專用空間以外 DENY、沒有隔離〕、同意範圍、工具的核准與專案根、固定的 PATH、私鑰檔名和讀 git 共用一份；執行器那一步〔輸出上限、登記到執行中子程序、逾時、登記後遇到重置〕；用沙盒 tmp 的真 git 換掉執行器跑完整流程：成功、刪檔、第一個 commit、main／Main／MASTER／maın、分支不符、符號 ref、update-ref 前被換成符號 ref、分支被別人移動、detached、沒有 repo、暫存區有清單以外的改動、index 狀態、衝突、金鑰〔只報檔名行號、大檔結尾、二進位私鑰、HEAD 已有的不報〕、禁止的檔名不進物件庫、子資料夾的交班檔、不能用的路徑、重複與不存在、gitdir 在專案裡、資料夾、連結、不支援的設定、`info/attributes`、hash-object 前被改、中途有人動暫存區會還原、repo 埋的 hook／filter／簽章不會跑、只拿掉 `hash-object` 的 `--attr-source` 時 `--no-filters` 仍擋住 filter、new_branch；DEV-B 審查後補：審批卡保留檔案清單與訊息、截斷的卡不能核准、repo 或 HOME 的 `author.*`／`committer.*` 換不了作者、私鑰換一把或追加一把與 Bearer 寫在下一行照擋、`update-ref` 失敗與新檔的還原、還原失敗照實回報、專用空間裡政策給 monitor 的層級、工具殼經執行器的成功路徑、層級不是 executor 時拒絕；第 2 輪：HEAD 有 100664 時照樣 commit、分支名〔HEAD、refs／heads／remotes／tags 開頭、任何一段 main／master〕與同名的遠端分支或 tag〔loose、packed〕、commit 時對目前分支同樣檢查、雙向控制字元、UTF-16／32 的 BOM、只看擁有者的執行位元、讀不到新 tree 不說成 `index_changed`、兩種 `too_large`、service 的路徑數上限；`test_find_secrets_security.py` 加 PGP、SSH2、PuTTY 私鑰與兩種公鑰不算；第 3 輪：訊息塞滿空行時卡上 `paths` 在前、訊息裡的金鑰、像 commit 編號與 `*_HEAD` 的分支名、repo 設的 `i18n.commitEncoding` 無效、U+061C、packed 不分大小寫、遠端名稱開頭的分支、BOM 後接 UTF-8 私鑰；`test_find_secrets_security.py` 加新的字元集、解析 .ppk 的原始碼不算、標籤 64 字接 ` BLOCK` 的邊界；容器測試的 git 改用 `GIT_SEARCH_PATH`；第 4 輪：新分支和已有分支只差大小寫〔packed、loose；CI 是 Linux，用 refs 底下不分大小寫的讀法模擬 NTFS〕、模型多帶的鍵塞換行時卡上 `paths` 仍是第一個、UTF-16 LE 的 BOM 接 U+0000 的私鑰、訊息裡落單的 surrogate、`git describe` 格式的分支名、錯誤訊息說出新規則、路徑裡的金鑰；`test_find_secrets_security.py` 加 PuTTY 版本超過 3 位數不算；第 5 輪：HEAD 還沒有 commit 時 packed 裡只差大小寫的人類分支不會被蓋掉、`refs/stash`／`refs/notes/commits`／`refs/pull/1/head` 遮住的名稱〔loose、packed〕、路徑裡落單的 surrogate／NBSP／零寬字元〔ASCII 空白照收〕、訊息裡的 tag 字元／ZWSP／U+2060〔一般中文與 emoji 照收〕）；`tests/docker/executor_check.py` 加 `check_git_write`、`check_git_hardened_prefix`（容器的 git 2.47，只在 CI 驗）；既有的隔離政策、寫入根、風險表、工具數、要隔離的工具、`PolicyContext` 建構點的釘子測試照改（T3 成員碰撞改名避開，不放寬）。先跑沒改壞的基準，再逐項改壞（39 項；DEV-B 審查後的修正另 20 項，第 2 輪另 29 項，第 3 輪另 18 項，第 4 輪另 12 項，第 5 輪另 5 項）確認對應的測試變紅。
- 之後的 PR：計畫附錄 A9（gitignore 的安全測試；和真 git 對照；讀取路徑不啟動子程序；容器裡的 commit 與加固；回合卡片；Vitest；`npm run test:e2e:real`）。

## 回復

每個 PR 可以單獨退回。退回 PR 5：拿掉 `utils/git_command.py` 與 `hard_floor` 的 F8（底線回到 F1–F7），交班檔照舊寫（還原 `handover_service.py` 與 `ui_sessions.py` 那段）。退回 PR 1a：還沒有呼叫端，整批 revert 即可；檔案工具的專案根檢查與下載專案的名稱判斷回到原本各自的寫法（行為相同），技能名稱的保留字回到原本的名單。退回 PR 4a：工具、服務與設定整批 revert（`git_write` 從工具清單、風險表、隔離名單、範例政策拿掉；私鑰與帳密檔名常數 PR 1b 也用，PR 1b 已合併時留著）；沒有資料或格式遷移。

# ADR-0341：git 看得到、靈魂會用

- 狀態：✅ 已實作（PR 5：底線 F8、停寫交班檔、本 ADR 建檔；PR 1a：讀 git 的底層；PR 1b：狀態、diff、log、快照；PR 4a：寫入工具 `git_write`；PR 2：畫面（頂列分支、側欄 git 區塊、diff 對話框）；PR 4b：靈魂看 git 的工具 `git`；PR 3：回合卡片）
- 被修訂（amended by [ADR-0318](0318-stop-timeout-failure-made-clear.md)，2026-12-16）：按停止不再從中間殺 git，停在下一步之前並還原暫存區。
- 修訂（2026-12-06，總覽板第 172 項甲）：綁專案、可寫的子代理一律等它做完，它改的檔才在派它的那一回合的卡片上（見文末「修訂（2026-12-06，第 172 項甲）」）。
- 補註（2026-12-29，[ADR-0391](0391-subagents-work-longer.md)）：會改專案的子代理每個最長從 10 分鐘改成 60 分鐘，已知限制那一條的數字跟著改；一輪的上限是 12 小時。
- 補註（2026-12-23，[ADR-0375](0375-dynamic-shell-to-reviewer.md)）：Auto 的動態 shell 有一部分改交審查員之後，決定 5「不追變數」的前提改由「代完值再判一次、git 那一句有變數就不放寬」維持；底線 F8 不變（見文末）。
- 日期：2026-12-01
- 決策者：維護者（總覽板第 137 項「全部照建議」：git-integration 一頁計畫第 3 版；第 1 題甲〔終端裡只有「看」與「整理暫存區」的 git 指令照原規則〕、第 2 題甲〔不再寫 `.touka_handover.md`〕、第 3 題甲〔附錄 B 實跑這次不跑〕、第 4 題乙）
- 相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（底線；本 ADR 加 F8，只會更嚴，已回指）、[ADR-0332](0332-dedicated-project-space.md)（決定 9「proxy 與執行器都不跑 git」；本 ADR 把讀取擴大到物件與 refs，仍不跑 git，已回指）、[ADR-0228](0228-native-tool-public-input-contracts.md)（工具合約）、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（執行器與核准）、[ADR-0331](0331-complexity-ratchet.md)（複雜度棘輪）
- 影響範圍（PR 5）：`ToukaProxy/src/utils/git_command.py`（新：git 2.47 內建子指令名單、F8 的子指令與每個子指令准許的選項、受保護分支名）、`utils/hard_floor.py`（F8）、`models/safety.py`（說明）、`services/handover_service.py`（刪除）、`routers/ui_sessions.py`（換靈魂不再寫交班檔）、`docs/rules/proxy.md`（禁令 64、§2 底線）
- 影響範圍（PR 1a）：新 `utils/git_objects.py`、`utils/git_refs.py`、`utils/git_config.py`、`utils/repo_paths.py`、`services/project_root_gate.py`；`utils/git_index.py`（`read_index_entries`）、`services/resource_manager.py`（`git_dir_of`、`git_read`、`git_list`、`git_pack`、`project_lstat`）、ToukaMemory `utils/no_follow.py`（`lstat_no_follow`、列資料夾的筆數上限）、`utils/secrets.py`（`find_secrets`）、`utils/hard_floor.py`（`is_secret_path`）、`utils/archive_names.py`（Windows 名稱與 `.git` 寫法改從 `repo_paths` 匯入）、`utils/isolation_policy.py`（`WINDOWS_RESERVED_NAMES` 補 COM0、LPT0、上標數字、CONIN$、CONOUT$）、`tools/project_tools.py`（改用共用閘門，行為不變）
- 影響範圍（PR 4a）：新 `services/git_write.py`（檢查與流程）、`tools/builtin/git_write_tool.py`（薄殼與執行器呼叫）；`utils/git_command.py`（加固前綴、分支名、私鑰與不能 commit 的檔名、訊息、PATH 過濾等純函式與常數）、`models/safety.py`（`BUILTIN_TOOL_RISK`、`MIN_TOOL_RISK`、`SUBAGENT_DENIED_TOOLS`）、`config/auth_policies.json.example`、`utils/isolation_policy.py`（`GIT_WRITE_TOOL`、要隔離、已接 runner）、`services/isolation/policy.py`（`PROJECT_TOOLS`、專用空間以外 DENY）、`services/isolation/consent.py`（同意範圍）、`tools/contracts.py`、`tools/builtin/schemas.py`、`tools/builtin/__init__.py`
- 影響範圍（PR 1b）：新 `utils/git_ignore.py`、`utils/git_diff.py`、`services/git_read.py`；`services/resource_manager.py`（`GitRoot`、`git_root`、`git_walk`、`project_read`；讀 git 的方法收到 `GitRoot` 不重驗根、路上每一層比對區的身分；`_git_file` 比對開檔前後是同一個檔；`git_list` 讀到上限的名稱數就算太大〔lstat 時不見的也算〕；區的拒絕改原因碼 `GIT_ZONE`）、ToukaMemory `utils/no_follow.py`（`walk_select_pruned` 的 `max_names` 與 `skip_name`、`WalkReport.truncated`）、`utils/git_objects.py`（`GIT_ZONE`、`GIT_TIMEOUT`、一個 store 的讀取次數上限與每次讀前的時限檢查）、`utils/git_config.py`（`core.ignorecase`、`core.excludesFile`）、`utils/repo_paths.py`（`is_repo_part`；`is_bad_part` 也擋孤立代理字元，下載專案的 `archive_names` 跟著多擋）、`utils/git_refs.py`（`resolve_inside` 不收像 8.3 短名的段落、中間的 `..` 與 `C:gd` 這種有磁碟代號沒有根的寫法）、`utils/git_command.py`（私鑰與帳密檔名，和 PR 4a 共用）
- 影響範圍（PR 2）：新 `routers/project_git.py`（`/ui/projects/{id}/git/head`、`/git`、`/git/diff`，`/v1` 對等）、`models/project_git.py`；`services/git_read.py`（`HeadSummary.push_to_main`；commit 訊息第一行與作者名的上限 `MAX_SUBJECT_CHARS`、`MAX_AUTHOR_CHARS`）、`utils/git_objects.py`（`parse_commit` 只解碼開頭 `MAX_COMMIT_TEXT_BYTES`，`Commit.message` 換成 `subject`；第一行被切過記 `subject_cut`，沒有空行分界先拒絕再切）、`utils/git_config.py`（`push.default`、`branch.<b>.merge`、所有 `remote.*.push`、`remote.*.mirror`）、新 `utils/one_at_a_time.py`（每個人同時一個讀取）、`main.py`（`CORE_ROUTERS`）、`config/errors.json.example`（`PROJECT_GIT_BUSY` 1233、`PROJECT_GIT_UNSUPPORTED` 1234）；ToukaChat 新 `hooks/useProjectGit.ts`、`lib/git_display.ts`、`components/projects/GitPanel.tsx`、`components/layout/ProjectBranchChip.tsx`、`components/git/DiffViewer.tsx`，`MainAreaControls.tsx`（插槽）、`app/page.tsx`、`ProjectSidebarView.tsx`、`lib/types.ts`、兩份翻譯
- 影響範圍（PR 4b）：新 `tools/builtin/git_tool.py`（工具 `git`）；`utils/hidden_text.py`（`escape_hidden`，跳脫的字元和前端 `lib/git_display.ts` 相同，寫成 `\u{XXXX}`）、`utils/secrets.py`（`mask_found_secrets`，私鑰遮到最後並說明）、`services/git_read.py`（`DEFAULT_LOG`）、`tools/contracts.py`（`GIT_ACTION_CONTRACTS`）、`tools/builtin/schemas.py`、`tools/builtin/__init__.py`、`models/safety.py`（`BUILTIN_TOOL_RISK`）、`config/auth_policies.json.example`、`config/permissions.json` 與 `.example`（Subagent 加 `git`）、`scripts/native_tool_contract_baseline.json`（Guard #45）
- 影響範圍（PR 3，計畫附錄 A3）：`utils/turn_files.py`、`services/git_turn_changes.py`、`dispatcher.py` 的 `_pump_ui_stream`、`routers/heartbeat.py`、`utils/tool_step_collector.py`；ToukaChat 的回合卡片

## 背景

遊戲開發時靈魂會一直改專案裡的檔案。維護者看不到「這一回合改了哪些檔、改了什麼」，也看不到專案在哪個分支；靈魂要用 git 只能在終端打指令，每條都要人按核准或送審查員，而且沒有人替它檢查有沒有把金鑰 commit 進去、是不是 commit 到 main。

另外，換靈魂時 `services/handover_service.py` 會在專案根寫 `.touka_handover.md`，內容有所有靈魂的名字與最近 10 筆專案紀錄；沒有程式或提示要靈魂讀它，專案又是 git repo 時，終端的 `git add -A` 會把這份名單一起 commit。

## 決定

1. **讀取不跑 git**（PR 1a 是底層，見決定 8；畫面與工具在之後的 PR）：畫面、回合卡片與「看」的工具由 proxy 純 Python 讀 `.git`（index、loose 物件、pack、refs、repo 自己的 config），任何讀取路徑都不啟動子程序；I/O 一律經 `ResourceManager` 的不跟隨連結方法，每個物件讀完都驗 SHA-1。比對一律用不會爆掉的寫法並有輸入上限（自寫 gitignore、有上限的 Myers diff、金鑰分段掃描），不靠逾時。repo 的格式不支援（部分複製、SHA-256、reftable、split／sparse index、`extensions.*`）就說不支援。理由：repo 是靈魂寫得到的，`.git` 的設定可以讓 git 在做事時順便執行程式（hook、fsmonitor、filter、延遲抓取），而「看」不需要人核准。
2. **寫入只有兩個動作**（之後的 PR）：新工具 `git_write`（`dangerous`）只做 `commit` 與 `new_branch`，只在專用空間的專案、在執行器裡跑真的 git，只用不跑 filter、不讀工作區屬性的底層指令，固定加固前綴（`--no-lazy-fetch`、`--work-tree`、`--git-dir`、`core.hooksPath=/dev/null`…）；核准規則和終端指令一樣，子代理一律拒絕（程式常數）。commit 必須寫明分支與檔案：main、master 拒絕；暫存區有清單以外的內容拒絕；內容先檢查完才寫進 git，掃到疑似金鑰、`.env` 與私鑰一類的檔、Touka 自己的密碼檔或根目錄的 `.touka_handover.md` 就拒絕，只說哪個檔哪一行。不提供 push，也不提供切到已經有的分支。
3. **回合卡片**（PR 3）：網頁串流泵與心跳脈衝迴圈在回合開始與結束各拍一次專案快照，送串流事件 `turn_files`，存進助理節點欄位 `changedFiles`，不送給模型；按停止的回合不掃不送。
   - **追蹤器**（`services/git_turn_changes.py` 的 `TurnFilesTracker`）：專案和檔案工具同一個（ctx 優先，否則對話綁的），根經共用閘門（`structural=True`，用這一輪做事的身分）；沒有專案、根被拒絕或解析出錯（只記 log）時什麼都不做，這一輪照常；閘門的掃描還沒完（一般使用者的靈魂，前景只等 2 秒，`SCAN_LIMIT`）時結束時一律送 `timeout`（檔案工具每次呼叫都重問閘門，背景掃完後照常放行，不然靈魂在這一回合照常改檔、卡片卻不見；結束時不再問閘門、不讀任何檔：再問也可能還沒掃完，例如這一回合在第一層加了資料夾要補掃）。網頁在建立串流之前解析（出錯時還沒有收不了尾的串流），生成前拍快照（最多 1.5 秒），正常結束與生成中出錯時在存檔前比對、送事件（還沒開始生成就出錯的不比對）；心跳在脈衝送出前拍快照、串流讀完後比對、交給收集器，這一輪按過停止（停止記錄或收集器看到的中斷）就不比對。
   - **什麼時候送**：回合開始和結束時都沒有 git、git 資料在專案外、格式不支援或專案太大（畫面的 git 區已經說明，每則回覆都出一張只會吵），或什麼都沒改（沒有檔、沒有新 commit、HEAD 沒動、設定沒改）時不送。只有一頭是這些狀態照送、照 `state` 說這一回合有一段時間讀不了、沒有比對，不能用這招藏掉一整回合：開始時好好的、結束時變了（回合中刪了 `.git`、寫了不支援的設定）比對時就知道；開始時讀不了的回合，結束時再拍一次快照，讀得到了就送開始時的狀態（上一回合留下不支援的設定，這一回合改檔再改回來）。快照名額滿了送 `busy`，不無聲（開始時讀不了、結束時再拍也搶不到名額時一樣）；結束時太大、太久照 `state` 說這一回合沒有比對。開始時太久（`timeout`）不算在不送的狀態裡：太久多半是一時的，每一回合都說。拍快照或比對時意外出錯記 log、送 `failed`（比對出錯，不能無聲）；開始時太大、結束時再拍到時限（`timeout`）當成還是讀不了，一直太大的專案不偶爾跳卡片。卡片送不出去只記 log，這一輪照常。
   - **事件 `turn_files`**：`project`、`state`、`base`、`head`、`commits`、`config_changed`、`files`（`path`、`change`、`additions`、`deletions`、`hash`）、`truncated`、`approximate`、`unlisted`；`reason` 不送。`state` 有 8 種：`ok`、`busy`、`failed`、`too_large`、`timeout`、`unsupported`、`no_git`、`outside`。送出的事件一定過得了存檔的驗證（整張不見就是無聲藏東西）：太長的路徑（超過 `MAX_PATH_CHARS`）不列、數進 `unlisted`（卡片說「名稱不安全或太長」；不標 `approximate`，那是「repo 有不讀的設定」）；太長的專案編號（超過 `MAX_PROJECT_CHARS`）送 `null`，卡片照列、不能點開 diff。常數與驗證在 `utils/turn_files.py`（`stored_turn_files`：形狀不對整個不存），前端 `lib/chat/turnFiles.ts` 的同名常數由 pytest 比對；`git_read` 的 `MAX_TURN_FILES`、`MAX_TURN_COMMITS` 改從這裡匯入。
   - **存與不送給模型**：網頁的後端存檔與心跳由 `ToolStepCollector` 存進助理節點的 `changedFiles`；前端照事件畫卡片、存同一個欄位（`MessageNode.changedFiles` 型別是 `unknown`，顯示前照 `parseTurnFiles` 讀）。組歷史只送內容，前後端都有測試釘住。無痕照常顯示、不存。
   - **卡片**（`components/chat/TurnChangesCard.tsx`）：列檔（新增／修改／刪除／不讀、另一個 repo）與 +／− 行數，名稱照 git 畫面的規則跳脫；點檔名開 PR 2 的 diff 對話框，`base` 是回合開始時的 HEAD，`expect` 是回合結束時的內容編號（之後又改過會說）；沒有內容資訊的檔（隱藏檔、太大、讀不了：沒有內容編號也沒有行數）和 HEAD 比（隱藏檔的 diff 只收 HEAD，看到的是「不顯示內容」）；另一個 repo、名稱不安全的，以及 `project` 是 `null` 的卡片不能點。新 commit 數、算不出來、50 個以上、HEAD 換了但沒有新 commit（reset、切換分支）、設定改了、截斷（標題說「N 個以上」）、沒列的名稱、和 git 不同都寫出來；只有 commit、沒有檔時標題不寫「改了 0 個檔」。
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
   - **收尾條件**：只處理能從指令文字直接看到的詞；變數、腳本、`eval`、編碼都不追（Auto 的動態 shell 本來就只有人能核准；[ADR-0375](0375-dynamic-shell-to-reviewer.md) 起看得懂的一部分交審查員，代完值看得到 F8 的不在內）；合併之後不再為新的繞法加規則，寫進已知限制（合併前審查找到的照修）。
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
   - **路徑段**（`utils/repo_paths.py`，畫面、工具、快照共用）：Windows 裝置名稱與不能用的字、`.git` 的各種寫法（大小寫、結尾點與空白、macOS 忽略的字元、`git~1`）、像 8.3 短名的段落、控制字元與孤立代理字元（後者 PR 1b 加）都拒絕；一條路徑最長 4,096 位元組。Windows 裝置名稱只有 `isolation_policy.WINDOWS_RESERVED_NAMES` 一份，技能名稱也用它。`is_secret_path` 比對前用同一套 `folded_name` 正規化。
   - **金鑰掃描**（`find_secrets`，給 PR 4a 的 commit 前檢查）：只回第幾行與種類，不回比對到的文字；共用既有樣式（PRIVATE KEY 改成找標記的線性寫法，既有樣式與 `redact_secrets_from_content` 不改）。私鑰標記（PR 4a DEV-B 第 2、3 輪補）：PEM 與 PGP 的 `-----BEGIN …PRIVATE KEY( BLOCK)?-----`、SSH2 的 `---- BEGIN SSH2 …PRIVATE KEY ----`（SSH2 公鑰不算），`…` 是最多 64 個大寫英文、數字、`_`、`-` 與空白（`ED25519`、`X25519`、`OPENSSH_` 都認得）；PuTTY 的 `PuTTY-User-Key-File-<數字>: `（只寫了標記字串的原始碼不算）；種類都是 `private_key`。`re` 比對時不放 GIL，所以分段掃（每段 16 KiB、重疊 4 KiB），每次呼叫都短，不會卡住 Touka。整次超過 60 秒或命中超過 1,000 個都丟 `SecretScanIncompleteError`，呼叫端當成拒絕。
9. **讀 git 的服務**（PR 1b，`services/git_read.py`）：還沒有呼叫端（畫面是 PR 2、「看」的工具是 PR 4b、回合卡片是 PR 3），Touka 的行為不變。
   - **入口**：`head_summary`、`status`、`file_diff`、`log`、`branches`、`snapshot`、`compare_snapshots`，都在 `asyncio.to_thread` 跑。讀不了時 `head_summary`、`status`、`snapshot`、`compare_snapshots` 回 `state`（`no_git`、`unsupported`、`outside`、`too_large`、`timeout`，附 `reason`），`file_diff`、`log`、`branches` 丟 `GitStateError`（同樣的 `state`；請求不合格是 `bad_request`，`reason` 是 `path`、`base` 或 `expect`）。根包含代理人資料夾是 `unsupported`、`reason` 為 `git_zone`（畫面才能說清楚）。專案根閘門由呼叫端先過。
   - **同時數與時限**：畫面與工具同時 2 個，回合快照與比較另外 2 個（兩組互不排擠，最多 4 個執行緒同時在讀；滿了丟 `GitBusyError`，畫面回 429）；被取消的請求等它的執行緒真的結束才還名額。每個請求 10 秒、回合開始的快照 1.5 秒、結束的比較 3 秒；每次讀物件、讀檔比內容、Myers 每一輪、走訪每 64 項、編譯忽略規則每 64 行或 64 KiB、檔案的忽略判斷每 256 項、狀態每 1,024 個 index 項目查一次時限，時間到是 `GIT_TIMEOUT`（不是 `OSError`，不會被當成壞資料）。上限優先，時限是最後一道。
   - **一個請求只驗一次根、只走一次**：`rm.git_root` 給一個 `GitRoot`（字面與身分都看過根不在區裡、不包含區），讀 git 的 RM 方法收到它就不再重驗根；讀檔時路上每一層資料夾第一次碰到就 lstat、用 `ZoneMarkers` 比身分（結果記在這個請求的 `GitRoot` 上），經別的掛載路徑碰到的區也認得出來。`GitRoot` 只在建立它的請求、執行緒裡用；不是 `git_root` 給的（沒有區記號）讀檔時拒絕，`git_dir_of`、`git_walk` 照字串重驗。狀態與快照用 `rm.git_walk` 走一次專案根（不跟隨連結、途中遇到區整個拒絕）：一個資料夾先給檔案再進子資料夾，所以 `.gitignore` 在判斷子資料夾前就讀到，檔案的忽略判斷等整棵走完再算；下面有 tracked 檔的路徑用排序後的二分搜尋查，不建每一層的集合。這台 Windows 上 300 個資料夾的快照約 0.4 秒（原本每個資料夾約 5.8 毫秒）。
   - **上限**（模組常數）：狀態走訪的項目加 index 項目 5 萬、快照 2 萬、一個資料夾 1 萬（讀到 1 萬個名稱就算太大：只看讀到的名稱數，讀名稱和 lstat 之間被刪的也算，不會少列卻當完整）、index 64 MiB、index 所有路徑的段落合計 100 萬（很深的路徑逐層處理會很慢）、一個請求為了比內容讀進的檔案合計 256 MiB（讀的上限是剩下的額度，剩下的不夠就是整個請求太大；一個檔超過 32 MiB 只是那個檔太大，剩下的額度不到 32 MiB 時也一樣）、一個請求讀進的忽略規則檔合計 4 MiB、回傳的檔案 500 筆（`counts` 是全部的）、log 50 個；一個請求只開一個 `ObjectStore`，每個 store 最多讀 2 萬次物件（很多很小的 tree 時耗時看次數）。
   - **狀態**：和 `git status --porcelain=v2 -uall`（不開改名偵測）相同的 XY：暫存區對 HEAD、工作區對暫存區；衝突照各 stage 對成 `UU`、`AA`、`DU`、`UD`、`AU`、`UA`、`DD`（不算進 staged、unstaged）；intent-to-add 是 `.A`；只在 HEAD 的是 `D.`；子資料夾裡的另一個 repo（`.git` 資料夾、`.git` 檔、`git~1` 這類寫法）列成一個資料夾（`dir/`），子模組（index 裡的 gitlink）不往下列；另一個 repo 裡面先被當成另一個 repo 的子資料夾（名稱排在 `.git` 前面的）不另外列；被忽略的資料夾裡 tracked 的檔照常比（`core.ignorecase` 時「下面有沒有 tracked 檔」與「是不是 tracked」不分大小寫）。stat（mtime、ctime、大小，ino 不是 0 時也比）和 index 一樣就算沒改，不早於 index 本身的（racy git）另外比內容；`core.filemode` 不是 false 時看執行位元。
   - **gitignore**（`utils/git_ignore.py`）：自寫比對，不用 `re`、不用 pathspec。每條規則編成位元表示的 NFA，時間和「規則數 × 路徑長」成正比；語意照 git 的 `dir.c` 與 `wildmatch.c`（含字元集、字元類、`**` 只在開頭或斜線後且接斜線或結尾、最後一條比到的算數、近的 `.gitignore` 先於遠的、`info/exclude` 最後、被排除的資料夾不往下走、`core.ignorecase`）。每條 1,024 字、`**` 8 個、一個 repo 1 萬條、比對工作量 400 萬，超過任何一項時新檔不列（`untracked_listed=false`），快照拒絕（`too_large`、`reason` 為 `ignore_rules`）；一個請求讀進的規則檔合計超過 4 MiB 是 `too_large`；編譯規則時也查時限。
   - **diff**（`utils/git_diff.py`）：兩邊都 ≤ 2,000 行且 ≤ 256 KiB 的文字檔（開頭 8,000 位元組有 NUL 是二進位）才做；Myers 編輯距離 ≤ 1,000，只有新增或只有刪除（含新檔、刪檔）不用找、一定有行數；輸出 `git diff -U3`（不開縮排啟發）樣式的 hunk，最多 2,000 行，行數（`--numstat`）和 git 相同，重複的行多時 hunk 的位置可能和 git 不同。`base` 是 `HEAD`、`INDEX` 或這個 repo 讀得到的 40 位 commit；`against` 是工作區或 index（`git diff --cached`）；`hash` 是新那邊的內容編號，`expect` 和它不同就 `changed_since`。gitdir、commondir 裡的路徑與資料夾回 `bad_request`（`reason` 為 `path`）；路上有一層是連結時只有工作區那邊讀不到（不是整個請求 `unsupported`）。
   - **不顯示內容**：`.env` 類、Touka 的密碼檔名、私鑰與帳密檔名（`utils/git_command.py` 的 `PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`、`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`，和 PR 4a 的不能 commit 共用），以及 `st_nlink > 1` 的檔（hardlink 能把上面這些換個名字）；檔名看不出來的私鑰看內容：標記從開頭 8 KiB 內開始（多看 128 位元組，跨過 8 KiB 邊界的標記也認得；要大於 `secrets` 最長的標記，標籤上限或 ` BLOCK` 變長時跟著調），`utils/secrets.py` 的 `find_secrets` 找到種類 `PRIVATE_KEY` 也當隱藏（金鑰樣式只有那一份，只用回傳的 `kind`；掃不完當成有；diff 看兩邊的內容；回合卡片看現在的內容，HEAD 那邊是私鑰時改了或刪了都不給行數）。讀檔時開檔前的 lstat 與開檔後的 fstat 要是同一個檔（`st_dev`、`st_ino`）、連結數相同，不然當成被換掉（`GIT_INVALID`）。這些不給 diff、行數、內容編號，也不比 `expect`（不然能拿編號猜內容）；`base` 只能是 `HEAD`、`INDEX`（拿自己做的 commit 當基準就能驗證猜的內容，別的是 `bad_request`、`reason` 為 `base`）；回合中刪掉的也不給行數。
   - **gitdir 在專案根裡**（`gitdir: src/fake`）：走訪排除實際的 gitdir 與 commondir，不列成新檔（git 會列），也不給 diff；比對逐段不分大小寫（`folded_name`：`.git` 檔寫 `gitdir: GD`、磁碟上是 `gd` 時，Windows 上是同一個），只差大小寫的資料夾也排除、標 `approximate`；`.git` 檔或 `commondir` 寫的位置有像 8.3 短名的段落（`gitdir: GITDIR~1`）時不收（`outside`）：Windows 上它是另一個長名稱的別名，逐段比不出來，gitdir 裡的檔會被當成工作區的檔（`.git` 本身可以）；位置中間有 `..`（`gitdir: sub/../gd`；第一段由點組成的 `.../../gd` 也算，Linux 上 `...` 是合法名稱、可以是連結）或是 `C:gd` 這種有磁碟代號、沒有根的寫法也不收（`outside`）：Touka 照字面整理，`sub` 是連結時 git 走到連結那邊、讀的是另一個 gitdir，`C:gd` 在 git 是那顆磁碟的目前位置；只收開頭的 `..`（git 自己寫的子模組 `../.git/modules/x`、worktree 的 `../..` 都在開頭；判斷時數開頭有幾個 `..`，後面還有 `..` 就不收）。gitdir 或 commondir 不是 `.git` 時，那個資料夾裡的檔都不列（git 會列）、改了也看不到，狀態與回合卡片一律標 `approximate`；index 裡的原始位元組路徑碰檔案系統前先過 `split_repo_path`，不安全的不讀、狀態標成可能不準（`approximate`）；`flatten_tree` 給的 HEAD 路徑只拿來比對，不碰檔案系統。讀 `.git` 檔與 `commondir` 也經 `_repo_path`（路上每一層比對區的身分）。
   - **可能不準**（`approximate=true`）：repo 設定有 `include`、換行轉換（`core.autocrlf`）或 `core.excludesFile`，工作區有 `.gitattributes`，有子模組或另一個 repo（裡面看不到），有 FIFO、裝置這類特殊檔（不列），專案登記在專用空間上層而 repo 裡有專用空間（裡面是別的專案，狀態與回合卡片都不列；2026-12-30，[ADR-0332](0332-dedicated-project-space.md) 補記），連結或超過 32 MiB 的檔 stat 變了（不讀內容、直接當改了），有不安全的名稱，`core.ignorecase` 時有只差大小寫的 tracked 檔（index 是 `readme.md`、磁碟上是 `README.md`：狀態會說刪掉，git 不會；index 同時有 `a.txt` 和 `A.txt` 也是），`core.ignorecase=false` 但檔案系統不分大小寫（查 `.GIT` 找得到），gitdir 或 commondir 是專案根裡 `.git` 以外的資料夾（裡面的檔不列），或走訪時有名稱在 lstat 時已不見（中途被刪，或 Windows 沒開長路徑時的長路徑；`_Walker` 比對問過的名稱數和有下落的數）。
   - **回合快照**：記 index 裡的檔與沒被忽略的新檔的 stat、各層 `.gitignore`／`.gitattributes` 的 stat，以及 gitdir、commondir 底下除了 `objects`、`refs`、`logs`、`index`、`HEAD`、`ORIG_HEAD`、`FETCH_HEAD`、`COMMIT_EDITMSG`、`*.lock`（任何一層的同名項目）以外所有檔的 stat；開始時「乾淨」的檔（stat 和 index 一樣，racy 的另外比內容）記下內容編號。結束時再拍一次，stat 不同的是候選，算內容後拿掉「開始時乾淨、現在也和開始時的 HEAD 一樣」的；+／− 照 diff 的上限；`.git` 底下或規則檔的 stat 變了就 `config_changed`。開始時還沒進 git 的檔在回合中被刪，列成 `deleted`、沒有行數。最多 200 個檔（`truncated`）。
   - **回合卡片不無聲藏東西**：另一個 repo 記成一項（路徑結尾是 `/`，stat 是它的 `.git`），卡片列成一個資料夾、不給行數；任何一層有 `.git` 一類的名稱、上一層沒有 tracked 檔就整個當成另一個 repo，假的或空的 `.git` 記號也算（git 會進去列），和子模組一樣標 `approximate`。名稱過不了 `is_safe_part` 的（結尾點或空白、保留名稱等，Windows 上會變成別的檔；孤立代理字元，也就是 Linux 上不是 UTF-8 的檔名，編不成 UTF-8、交不出去）連 lstat 都不做（`git_walk` 的 `skip_name`）：快照只記名稱（出現與消失看得到），卡片列成 `unreadable`（不可印的字元照 Python 的 `repr` 跳脫），數進 `unlisted`；像短名的檔只記 stat、不讀內容，也列成 `unreadable`；像短名的資料夾不進去，數進 `unlisted`；有這些或和 git 不同的地方時 `approximate`。
   - **回合中新增的 commit**（`commits`，最多 50）：是 `開始的 HEAD..結束的 HEAD`。先從結束的 HEAD 往回走、停在開始的 HEAD，每條路都停在那裡就是答案；有路沒停在那裡（例如回合中 reset 回舊的 commit）或數到上限（數到的可能是舊的），就先標開始的 HEAD 的祖先（最多 200 個）再數沒標過的。只有祖先都標完時才給數到的數（數到 50 是「50 以上」）；祖先沒標完、或路上有找不到的 commit 時是 `None`（不知道）：寧可說不知道，也不給可能錯的數字（継初 12/03 決定）。所以開始的 HEAD 的祖先超過 200 個時，回合中 amend、rebase、reset 後再 commit 一律是 `None`；一個回合數到 50 個、而且歷史長的時候也是 `None`。卡片的 `state` 不是 `ok`（讀不了）時 `commits` 也是 `None`。log 只在 `shallow` 列了子 commit 時把找不到的父 commit 當成淺複製的邊界，其他找不到的、壞掉的物件、時限、上限照丟（`unsupported`）。
10. **`git_write` 的寫法**（PR 4a，決定 2 的實作）：
    - **核准**：`commit`、`new_branch` 在 `BUILTIN_TOOL_RISK` 與 `MIN_TOOL_RISK` 都是 `dangerous`（範例政策也加；寬鬆的政策檔降不下來）：Manual 跳卡、Auto 送審查員、YOLO 直接跑，要隔離（`ISOLATION_REQUIRED_TOOLS`、`ISOLATION_WIRED_ACTIONS`），沒有執行器時 Auto／YOLO 只有人能核准、沒人在場拒絕。工具本身照執行器傳的 `auth_level` 重新分類（禁令 5），要核准時只認人的卡或審查員的放行，和終端同一套。審批卡的同意範圍是動作、分支、訊息與檔案清單；卡上的 `paths`、`message` 和 `command` 一樣保留到 8 KB（`approval_flow.APPROVAL_FULL_PREVIEW_ARGS`），`paths` 一律排第一、`message` 一律排最後（不分工具；塞滿空行的訊息、模型多帶的參數都擠不掉 `paths`），仍有參數被截斷時人按的核准不算（`card_truncated`），人一定看得到這個 commit 的全部檔案與訊息。送審沿用現有的 `ReviewRequest`（不改 `tool_executor._run_auto_review`、`_review_identity`、`auto_reviewer.py`）。
    - **只在專用空間**：隔離政策對 `git_write` 多一條：專案不在專用空間時任何模式都 DENY（`not_in_project_space`），不跳卡、不送審；工具再查一次。專案只來自 ctx／session（禁令 66 ③），過共用專案根閘門（`structural=True`）。
    - **子代理**：`safety.SUBAGENT_DENIED_TOOLS`（程式常數）讓子代理的列出與執行都 DENY，窄開關打不開；工具看 `subagent_run` 再擋一次。`permissions.json` 不用改（Owner 是 `*`、Debugger 繼承，Subagent 的名單本來就沒有）。
    - **proxy 先檢查**（純 Python 讀 `.git`，見決定 8）：沒有 repo、gitdir 不能用、detached HEAD、目前分支是符號 ref、config 格式不支援或有 `include`／`includeIf`、gitdir 或 commondir 的 `info/attributes` 提到 filter、index 有衝突／intent-to-add／skip-worktree／assume-unchanged 都拒絕。目前分支要等於參數 `branch`，名稱規則和 new_branch 一樣（見下一項；`upper()` 後比，`maın` 的 ı 也算），也查同名的遠端追蹤分支與 tag。HEAD 的 tree 先照 git 的 canon_mode 正規化（舊式 100664 算 100644，不然和 index 比會誤判成清單以外的改動）。路徑最多 200 個（工具的合約與 service 都查），過 `split_repo_path`、不重複、沒有雙向控制字元（U+061C、U+200E/F、U+202A～202E、U+2066～2069：審批卡上的檔名會被它偽裝；訊息也不收，訊息另外不收所有格式字元 Cf；路徑還要 `isprintable()`，落單的 surrogate〔原本在檢查途中丟出沒處理的例外〕、零寬字元、NBSP 都回 `bad_path`；只在 `git_write` 擋，不改 1b 共用的 `repo_paths`）、不在 gitdir 或 commondir 裡；`is_secret_path`（`.env` 類、Touka 密碼檔）、私鑰檔名（`PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`）與帳密檔名（`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`：`.git-credentials`、`.netrc`、`.npmrc`、`.pypirc`、`.pgpass`、`.htpasswd`、`secring.gpg`、`.kdbx`、`.p8`、`.pkcs12`；兩份都和 PR 1b 讀 git 不顯示內容的是同一份）、專案根的 `.touka_handover.md` 拒絕（子資料夾裡同名的是一般檔）；路徑本身也用 `find_secrets` 掃，檔名或資料夾名裡有疑似金鑰也回 `blocked_file`（會進 commit 的 tree）。暫存區和 HEAD 不同的路徑都要在清單裡。不跟隨連結讀檔，不是一般檔（資料夾、連結，或原本是連結、子模組的項目）拒絕；合計 32 MiB（超過回 `too_large`，訊息說是要 commit 的檔案太大；repo 本身的資料太大是另一句）；`find_secrets` 掃描（commit 訊息也掃，命中回「(commit message):行號 (種類)」；有 UTF-16 的 BOM 就照它解碼，UTF-32 的 BOM 再加一份（UTF-32 LE 的 BOM 開頭就是 UTF-16 LE 的 BOM，UTF-16 LE 的內容第一個字是 U+0000 時兩種都要掃），後面再接 UTF-8 解的那份一起掃，BOM 後面其實是 UTF-8 的私鑰也找得到，後面幾份的行號會多算前面幾份的行數（三份時 UTF-8 那份多算前兩份）；每個檔新舊兩版各 ≤ 60 秒，開始下一個檔前合計已過 60 秒就停，最後一個檔可能在接近 60 秒時才開始，所以最多約 180 秒），HEAD 版本已經有同一種、同一段命中文字的不算（`SecretHit` 多一個結束位置，仍不回文字），私鑰只命中 BEGIN 標記、看不到金鑰本身，一律算；只回「檔名:行號 (種類)」最多 20 筆，掃不完拒絕。執行位元：原本有項目照原本的；新檔照 stat 的擁有者位元（0o100，和 git 一樣），`core.filemode=false` 時一律 644。預期的 tree 和 HEAD 一樣時拒絕。
    - **執行器裡跑 git**：每次經 `prepare_command` 在執行器裡跑（同終端的 scope 與同意），cwd 是專案根，`--git-dir` 與 `--work-tree=.` 都用相對路徑（不用轉換 proxy 與執行器的路徑）；環境只給固定的 `PATH`（`git_command.GIT_SEARCH_PATH`＝`/usr/bin:/bin`，映像的 git 是 apt 裝的；不從 proxy 自己的 PATH 過濾）與 `LC_ALL=C`。固定前綴 `hardened_git_argv`（計畫 A5 的整串；作者與 committer 是靈魂 ID、email `<ID>@touka.invalid`，`user.*`、`author.*`、`committer.*` 都用 `-c` 蓋掉，因為 `author.*`、`committer.*` 比 `user.*` 優先，repo 或 HOME 設了就會換掉名字；`i18n.commitEncoding=UTF-8`，repo 的設定改不了 commit 物件的編碼標頭）。commit：`hash-object --no-filters -w --` 的編號要等於 proxy 算的 → `update-index --add --cacheinfo`、`--force-remove --` → `write-tree` → proxy 攤平新 tree 和預期整棵比，不同就拒絕（讀不到新 tree 時照讀 git 的原因回，不說成 `index_changed`）→ `commit-tree --no-gpg-sign` → `update-ref --no-deref` 帶舊值（全零代表分支還不存在）。`update-index` 之後任何一步被拒（tree 不同、git 失敗或逾時、分支被移動），都把這些路徑的 index 項目還原成第 1 步讀到的（原本沒有的拿掉）；還原那一步失敗或自己出錯時，錯誤另帶 `index_restored: false` 與一句說明，原本的 `reason` 不變（禁令 59）。new_branch：名稱照 git ref 規則、每段安全、ASCII；整個名字不是 `HEAD` 或 `ORIG_HEAD`、`FETCH_HEAD` 這類 `*_HEAD`、不像縮寫的 commit 編號（4～40 個十六進位字，或 `git describe` 的 `…-g<編號>`，git 也會照它找到那個 commit）、第一段不是 `refs`／`heads`／`remotes`／`tags`、任何一段不是 main／master（都不分大小寫；`git_command.is_writable_branch`）；已經有（含符號 ref）拒絕；`refs/<名稱>`（`refs/stash`、`refs/notes/commits`、`refs/pull/1/head` 這類：git 解析簡寫時比分支先找）、`refs/remotes/<名稱>`、`refs/tags/<名稱>` 或其下已經有 ref，或第一段是已經有 ref 的遠端（`refs/remotes/<第一段>`），都拒絕（`bad_branch_name`；loose 或 packed-refs，packed 不分大小寫比）；新分支、以及 HEAD 還沒有 commit 時的 commit，另外照同一個函式查 `refs/heads/<名稱>`（HEAD 已有 commit 時不查，目前的分支本來就在那裡；還沒有 commit 時 packed 裡只差大小寫的人類分支會被第一個 commit 蓋掉）：只在 packed-refs 裡的 `topic`，在 NTFS 上會被新建的 loose `Topic` 蓋掉（之後 `topic` 讀到的是靈魂的 commit），完全同名的照舊回 `branch_exists`，不然 `git rev-parse origin/x` 會解析成靈魂的分支、和遠端同名的分支會蓋過 `origin/HEAD`、之後才 fetch 到的同名遠端分支會被遮住；`update-ref --no-deref <新> HEAD 全零`（還沒有 commit 時略過）→ `symbolic-ref HEAD`，工作區與暫存區不動。每次 60 秒，逾時收掉整個程序樹；輸出最多留 64 KiB，失敗時回最後 2,000 字（先遮金鑰）。每次的程序和終端一樣登記到執行中子程序（按停止、重置或刪除靈魂時收得到），登記後再看一次是否正在重置。
    - **錯誤**：一律 `build_tool_error`，`reason` 分得出原因（`protected_branch`、`branch_mismatch`、`staged_outside_paths`、`secret_found`、`blocked_file`、`not_in_project_space`、`card_truncated`、`changed_during_check`、`index_changed`、`git_failed`、`agent_busy`…，全部列在 `PROXY_INTERFACE.md`）；沒有新增錯誤碼（1233～1236 當時沒用到；PR 2 用了 1233、1234）。

11. **畫面**（PR 2）：
    - **端點**（`routers/project_git.py`，只讀）：`GET /ui/projects/{id}/git/head`（頂列）、`GET /ui/projects/{id}/git`（側欄：分支、最近 5 個 commit、檔案最多 500 個）、`GET /ui/projects/{id}/git/diff?path=&base=&expect=`（一個檔）。權限是看得到專案的人（`_can_access_project`，同 `/files`），再過共用專案根閘門（`structural=True`），任一關不過 403。讀 git 的名額滿了 429 `PROJECT_GIT_BUSY`；頂列與側欄讀不了時照 `state` 回 200，diff 讀不了 409 `PROJECT_GIT_UNSUPPORTED`（帶 `state`、`reason`）；`path`、`base`、`expect` 不合格 422 `VALIDATION_ERROR`（`reason` 是哪一個）。`base` 只收 `HEAD` 或 40 位 commit 編號（不給 `INDEX`）。commit 訊息第一行最多 1,000 字、作者名最多 200 字，超過的切掉並接「…」（`git_read` 給所有呼叫端的都一樣）：一個 commit 物件可到 32 MiB，原樣交出去，組回應、跳脫與顯示都會卡住（DEV-B 第 5 輪後，4b 的審查員量到 30 MiB 的訊息讓事件迴圈停 17 秒）。讀 commit 物件時也只解碼作者、committer 與訊息第一行的前 8 KiB（`git_objects.MAX_COMMIT_TEXT_BYTES`），其餘的訊息不複製、不解碼、不留：解碼成字串最多變 4 倍，log 的 heap 同時留著好幾個 parent（DEV-B 第 6 輪的對抗式審查量到 20 個 parent 時一個請求 2.5 GiB）。第一行被 8 KiB 切掉時記 `Commit.subject_cut`，去掉空白後變短也照樣接「…」；沒有空行分界的物件先拒絕再切（第 7 輪附註）。
    - **推到 main 的提示**（`push_to_main`，頂列與側欄都有）：人在終端不帶參數 `git push` 可能推到 main 或 master，寧可多報（DEV-B 對抗式審查用真 git 找到 9 種漏報後改的）。算的：任何 `remote.*.push` 的目的地是 main／master（`refs/heads/`、`heads/` 的簡寫照 git 去掉；同名推同名也算，本機的 main 代理人改 ref 檔就能移動）、目的地有萬用字元或是 `:`（matching）；`push.default=matching`；任何 `remote.*.mirror`（值看不懂也算：git 要到 push 時才報錯，這裡報錯會讓整個 git 畫面不支援）；config 有 include（讀不全）；目前的分支不是 main／master，而它的上游（`branch.<b>.merge`）是（`push.default` 可能寫在看不到的全域設定，不看它）。`^` 開頭的排除規則不算；上游那一條在目前就在 main 上時不算（人推 main 是預期的），其他照算。讀不了（`no_git` 以外的任何狀態，例如 config 超過上限、格式不支援）時，側欄另外寫「看不出不帶參數的 git push 會推到哪裡」，頂列多一個問號（報讀器標籤也有；頂列讀取失敗、逾時，或第一次讀就忙碌時也顯示問號；已經有結果時忙碌保留上一次的結果）。只是提示：push 一律要人核准（F8）。人自己在這個 repo 打 git 會照 repo 的設定執行程式（見已知限制），側欄一律另外寫一句提醒（沒有 git、讀不到、忙碌時也寫：上層資料夾的 repo 一樣會執行它的設定），不靠偵測。
    - **前端**：頂列在 `MainAreaControls` 的插槽（手機在頂列標題旁）顯示「專案名・分支」，另外開了 worktree 有小標記、會推到 main 有提醒；專案側欄最上面是 git 區塊，點檔名開 diff 對話框（PR 3 的回合卡片也用）。檔名、分支、commit 訊息與 diff 的每一行一律純文字，控制、格式、私用、未指定、行段分隔字元、孤立代理字元、預設可忽略的字元（異體字選擇符等）、點字空白，以及一般空白以外的空白寫成跳脫碼，反斜線寫成兩個（`lib/git_display.ts`；名稱用 `shownGitName`，commit 訊息與 diff 的行用 `shownGitText`／`shownDiffLine`，另外留下 tab、全形空白與表情符號的選擇符，diff 行尾的一個 CR 不顯示、改成整份說一次）。diff 的每一行和最長那行一樣寬：長行不被裁掉、可以橫向捲到行尾（不然靈魂在行中間墊一長串空白，後半段就看不到），上下照樣裁（疊在一起的組合字元不會蓋到別行）。diff 對話框最高是畫面高度的 85%，超過就在對話框裡捲；標題與 diff 區不被壓縮（不然對話框不捲，長檔名被截掉、diff 區被壓到一兩行），很長的檔名或很矮的畫面不會把最後幾行推到畫面外。worktree 的名稱在側欄直接列出；頂列的報讀器標籤含 worktree 數量與推到 main 的提醒。隱藏的檔、二進位、太大只說原因；畫面上的 diff 不遮金鑰（給人自己看自己的專案；靈魂的 `git` 工具會遮）。
    - **不重疊、不輪詢**：這個分頁的 git 請求在前端排成一條、一次一個（和後端每人一個一致：換專案時新專案排在舊的後面，不會撞到 429；回合結束時頂列與側欄一起要讀也一樣），每個請求最多等 20 秒，含送出前續期 token 的等待（時間到就不等，卡住的連線不會讓整條佇列停住）；還沒開始的同一個網址共用，已經開始的不共用（它可能看不到剛改的檔），排一個新的。後端每個人同時只能有一個讀取（`utils/one_at_a_time.py`；多開分頁的另一個回 429），請求斷線時等讀完才放（不然斷線重送能一直佔著全系統的名額）。換專案、這段對話一回合結束（送出中 → 沒在送）、按重新整理才讀；忙碌時保留上一次的結果並說忙碌（`errorMsg(PROJECT_GIT_BUSY)`）。

12. **靈魂看 git 的工具 `git`**（PR 4b，決定 1 的「看」）：
    - **動作**：`status`（分支、計數、檔案的 XY、最近的 commit、worktree）、`diff`（`staged` 是暫存區對 HEAD，不然是工作區對暫存區，和 `git diff --cached`／`git diff` 相同；給 `path` 是那個檔的 hunk，`max_lines` 1～2,000，指向沒追蹤或被忽略的檔時以 added 顯示全文〔`git diff` 什麼都不給；內容和檔案工具 `read` 讀得到的一樣〕；沒給是有改動的檔名，和 `--name-only` 一樣不含新檔，只能從 status 列出的前 500 個檔裡挑，被截斷時明說可能還有）、`log`（1～50 個，預設 20，`git_read.DEFAULT_LOG`）、`branches`。每次呼叫只讀一次 git（一個 `ObjectStore`，工作量上限才算數）。
    - **核准**：四個動作都是 `read_only`（`BUILTIN_TOOL_RISK`、範例政策），三種模式都直接放行，不跳卡、不送審；子代理（含只能看的）也能用。專案只來自 ctx／session（禁令 66 ③，不收參數），過共用專案根閘門（`structural=True`）。
    - **名額**：和畫面共用 2 個（決定 9）。每個靈魂同時一個讀取（`utils/one_at_a_time.py`，同 PR 2 的每人一個；子代理每次派出都有新的 agent_id，算在派它的靈魂頭上，看伺服器寫的 ctx `PARENT_IDENTITY`）：`subagent_tools` 一次能開好幾個子代理，不限制時能把 2 個名額佔滿，人的畫面一直忙碌。滿了回 `busy`（建議重試一次）。
    - **輸出**照順序做三件事：①跳脫並組字：名稱（檔名、分支、worktree）用 `hidden_text.escape_hidden(name=True)`，作者、commit 訊息與 diff 的行用 `escape_hidden`（另外留下 tab、全形空白、表情符號的選擇符），跳脫的字元和畫面的 `lib/git_display.ts` 相同，寫成 `\u{XXXX}`（結尾是 `}`，後面的字才算新的字，開頭要字邊界的金鑰樣式照樣比得到；畫面給人看，寫成 `\uXXXX`）。diff 每個內容行都是 CRLF 時拿掉行尾的 CR、整份說一次，只有部分是（或改動只是加了 CR）就每個 CR 都寫出來；`\ No newline at end of file` 原樣給。累計超過 60 KB 就不再組、不再跳脫（跳脫在事件迴圈上做，每字約 0.5 µs）。commit 時間換算不了（很遠的未來）顯示 `?`。②在執行緒裡用 `secrets.mask_found_secrets` 把疑似金鑰換成 `<redacted>`（`find_secrets` 同一組樣式分段掃，時間和長度成正比、段與段之間讓出 GIL）；超過 60 KB 時遮前 60 KB 加 8 KB（`MASK_LOOKAHEAD_BYTES`；那段被切到時，整段先遮，遮完後尾端那串像金鑰的字〔英數與 `_.~+/=-`〕最多拿掉 8 KB，不留切在金鑰中間、沒遮到的半把；先拿再遮的話，拿掉的地方會切出新的半把），截斷點上的金鑰整個遮掉。私鑰從開頭標記遮到最後，換成 `<redacted to the end: a private key starts here>`（前一個命中蓋到私鑰標記時也一樣；結尾標記不可靠，見「和計畫不同的地方」）。掃不完或命中超過 1,000 個整份不給（`secret_scan`）。③截到 60 KB（結尾 `[output cut at 60 KB]`；原本超過的一定加，遮完變短也一樣）。`.env` 類、私鑰與帳密檔、Touka 密碼檔只說隱藏（決定 9）。

## 修訂

- **ADR-0246**：底線多一類 F8（三種模式都只有人能核准）；F1–F7 的類別與判斷不變，也沒有任何放寬欄位。F1–F7 與 F8 共用的前綴解析（`_candidates`）改成線性時間：帶值選項後面的字原本全部也當指令試，現在每段只試前 2 個（照「是值」往下找的那條一定走完）。
- **ADR-0333、ADR-0134**（2026-12-06）：能改專案的子代理也一律等它做完，見文末「修訂（2026-12-06，第 172 項甲）」。
- **ADR-0332 決定 9**：「proxy 與執行器都不跑 git」照舊；讀取範圍從 index 擴大到物件與 refs（PR 1a 起）。寫入只在 `git_write` 的固定流程、在執行器裡跑。

## 和計畫不同的地方

- **回合卡片多帶專案編號**（PR 3）：計畫的事件沒有 `project`。卡片點檔名要知道是哪個專案（無痕與還沒存檔的對話，專案只在那一輪的 ctx），所以事件與存下的欄位都帶。計畫沒寫的：回合開始時就沒有 git、git 資料在專案外、格式不支援、專案太大，或什麼都沒改時不送卡片；`busy`、`no_git`、`outside` 狀態與 `approximate`、`unlisted` 欄位、改動種類 `unreadable` 是 PR 1b 加的；`project` 可以是 `null`（編號太長，見決定 3）；追蹤器在建立串流之前解析（計畫寫的是在呼叫處解析後傳入），解析出錯時沒有卡片、不會留下收不了尾的串流。

- **F8 的位置**：計畫寫「放在 `_classify_shell` 的 `if not writes` 之前」。實作放在 F1–F7 都沒命中之後，同樣不會被 `if not writes` 略過；差別只在同時命中時回報哪一類（原本的類別優先），效果一樣。這樣既有測試裡 `git -C <工作區> reset --hard` 這類仍是 F4，F1–F7 的行為不變。
- **不用 shlex**：計畫寫用 shlex 去掉引號與跳脫。shlex 只回詞，分不出 `&` 是不是在引號裡：先照符號分句再交給 shlex 時，`git --namespace '&' push origin main`、`git branch x '&' -D main` 會被切成兩句而漏掉（最後審查 H2）。改成自己照 POSIX 規則拆，引號裡的符號不分句。
- **解析失敗**：計畫寫「解析失敗就算 F8」。照寫的話，引號不成對的 heredoc（`cat > a.md <<'EOF'` 加一行 `Don't …`）在 YOLO 心跳裡也會變成只有人能核准、沒人在場被拒，和 git 無關的指令也受影響。改成拿掉引號與跳脫字元後看得到 git 一類的詞才算；看不到時 shell 也拼不出 git（變數與編碼本來就不追）。第 2 輪審查（FP2）後再縮小：撇號不成對的說明文字常有 `hub`、`tea` 這類英文字，拆不了時只看 `git`、`gh`、`glab`。
- **「看」的白名單補了幾個**：第 1 題甲說「看」照原規則。第 2 輪審查（FP5）後，継初把 `merge-base`、`remote`（不帶動作、`-v`、`show`、`get-url`）、`config` 的讀取、`reflog`／`reflog show`、`worktree list`、`branch`／`tag` 的 `--sort`、`--format` 也算進「看」。
- **內嵌的 `-c` 只對 shell 一類**：第 1 輪是任何指令後面的 `-c` 都當內嵌指令，`grep -c 'git commit'`、`python3 -c "…git status…"` 會被誤擋（第 2 輪 FP4）；改成只對 shell 一類與 `su`、`flock`、`script`、`npx`。`python3 -c` 裡的 git 只剩任何位置那層（推送一類）看得到。
- **seek 加 read，不用 pread**（PR 1a）：計畫寫 `git_pack` 只用 pread。Windows 沒有 `os.pread`，改成先 seek 再 read；`ObjectStore` 與它開的 pack 只給一個執行緒用（docstring 寫明），讀取位置不會被別的執行緒移動。
- **工作量預算**（PR 1a）：計畫只有大小與層數上限。審查時發現大小上限管不了時間（很多小 delta、很多指令、很多次查找），加了決定 8 的一個 store 總工作量；之後幾輪再把每個項目的固定成本、每次查 pack、讀 idx 算進去。
- **gitignore 用位元 NFA**（PR 1b）：計畫寫 `**` 用動態規劃。改成每條規則一個位元表示的 NFA，一個字元幾個整數運算，同樣和「規則數 × 路徑長」成正比、常數小很多；運算量上限照「走過的字元 × 規則大小」記。
- **diff 多了只有新增或只有刪除的捷徑**（PR 1b）：照計畫，1,500 行的新檔編輯距離就超過 1,000、只能說太大；這種情況不用找編輯，直接算行數（仍受 2,000 行與 256 KiB 限制）。
- **多了 `against` 與 `timeout`**（PR 1b）：A4 的 diff 只有對工作區；加了對 index（`git diff --cached`，給「看」的工具）。A4 的狀態列表沒有 `timeout`，照回合事件的 `state` 補上。
- **gitdir 在專案根裡時和 git 不同**（PR 1b）：git 把它的檔列成新檔，Touka 不列（PR 1a 留下的事項）。
- **快照的「開始時乾淨」看內容**（PR 1b）：計畫只說「回合開始時乾淨」。只看 stat 時，和 index 同一刻寫的檔（racy）會被當成開始時就髒，回合裡只是碰過也會列；改成這種檔另外比內容。
- **停止線**（PR 1b）：計畫估 600～900 行。照進度紀錄交給 1b 的事項與和 git 對照的語意做完約 1,260 行；Owner 12/02 回總覽板第 142 項「全部照建議」，1b 停止線改 1,300（快照照計畫留在 1b）。DEV-B 要求的修正估計超過 1,300，Owner 12/02 回「甲：1,500 全做」（A 全做、B 的數 commit 與時限檢查也做，快照開始的時限維持 1.5 秒，名額分兩組各 2 個）。
- **已驗過的根是 `str` 的子類別**（PR 1b，DEV-B 修正）：修正計畫寫 `GitRoot` 自己實作 `GitFiles`（讀檔、列資料夾、走訪都經它）。實作改成 `GitRoot` 是字串，照舊傳給既有的 RM 方法，RM 收到它就略過重驗根、只比對路上每一層的身分；`ObjectStore`、`git_refs` 與 1a 的介面都不用改。走訪用 `walk_select_pruned`（加 `max_names`），權限自癒的結構測試認得它的 I/O。1b 自己加的 `project_list` 拿掉，`project_read` 留著（讀檔比內容要開檔後的 fstat）。
- **DEV-B 第 2 輪**（PR 1b）：停止線先照 1,500，為了放得下把只包一行的 `_summary`、`_kind` 併進呼叫的地方（行為不變）；Owner 12/02 回總覽板第 145 項放寬到 1,550 後，B 第 1～7 項也做了。私鑰看內容照継初的更正用 `secrets.find_secrets`（不另定記號）。數 commit 時「數到上限」照修正清單回上限值，但第一次往回走就數到上限時，先標開始的 HEAD 的祖先再數一次（不然 reset 回很舊的 commit 再 commit 會說 50，git 是 1；第 3 輪再改，見下）；另一個 repo 一律標 `approximate`，真的巢狀 repo 的狀態也是。
- **DEV-B 第 3 輪**（PR 1b，停止線仍 1,550）：
  - **commit 數**：第 2 輪的「祖先沒標完但數到上限時回 50」改掉。継初決定寧可說不知道，也不給錯的數字：祖先沒標完一律 `None`，「260 個舊的加 60 個新的」也從 50 變成 `None`（便宜的方法分不出它和「reset 回很舊的再 commit 一個」）。
  - **lstat 時不見的名稱**（B 第 9 項）：修正清單寫「數進 `WalkReport`，經 `git_walk` 交給 `_Walker`」。實作不改共用的走訪：`_Walker` 在 `skip_name` 數 `git_walk` 問過的名稱，和有下落的數（列出的項目、問過要不要進的資料夾、不 lstat 的名稱）比，對不上就標 `approximate`（+3 行，`WalkEntry` 的 `info` 不用變成可能是 `None`）。
  - **gitdir 的短名**：修正清單寫把 `_SHORT_NAME` 開成小函式。實作讓 `resolve_inside` 每一段改過 `is_repo_part`（`.git` 本身照收），行數不變；`.git` 的其他寫法（`.GIT`、`git~1`）也一起不收。
  - **文件**：A 第 8 項的文件等 B 做完一起寫（已知限制要看 B 放不放得下）。
- **DEV-B 第 4 輪**（PR 1b，停止線仍 1,550）：
  - **ignorecase 下兩個只差大小寫的 tracked 檔**（A 第 5 項）：修正清單寫在 `_Walker` 建好 `folded` 後另加一行；實作在建 `_Scan` 時直接帶 `approximate`，淨 0 行。
  - **私鑰多看的長度**（A 第 4 項）：改成 +128 之前，1b 這邊最長的標記（91 位元組）用 +96 已經認得，新的測試參數寫好就是綠的；用改壞驗證確認它在 +40 時會紅。
- **流程放在 `services/git_write.py`**（PR 4a）：計畫 A3 只列工具檔。檢查與流程約 580 行，放進服務層，工具檔只留核准、專案根與執行器呼叫；測試用本機真 git 換掉執行器跑完整流程。
- **專用空間以外在政策層就拒絕**（PR 4a）：計畫寫工具裡拒絕、政策只拒絕結構層 `refused`。照計畫的話，一般專案的 `git_write` 會先跳卡（Manual）或送審（Auto），核准後才被工具拒絕；改成政策層直接 DENY，工具再查一次。
- **`--work-tree=.`、相對的 `--git-dir`**（PR 4a）：計畫寫 `--work-tree=<專案根>`。cwd 已經是專案根，用相對路徑不必把 proxy 看到的路徑換成執行器裡的路徑；容器測試核對頂層就是專案根。
- **PATH**（PR 4a）：計畫寫「核對 PATH，不然改用系統路徑解析出的位置」。第一版是從 proxy 的 PATH 只留系統資料夾底下的絕對路徑；DEV-B 審查指出 proxy 自己的 PATH 不該決定執行器找哪個 git，改成固定常數 `GIT_SEARCH_PATH`（`/usr/bin:/bin`）。另設 `LC_ALL=C`。
- **訊息可以有換行與 tab**（PR 4a）：計畫寫不含控制字元；多行的 commit 訊息很常見，所以換行與 tab 可以，其他控制字元（含 NUL、C1）、格式字元（Cf：雙向控制、零寬字元、tag 字元）與落單的 surrogate 不行。
- **第 5 步比整棵 tree**（PR 4a）：計畫寫比改動的路徑與內容；實作比攤平後的整棵 tree 和預期（較嚴，結果相同）。
- **`info/attributes`**（PR 4a）：計畫寫 `.git/info/attributes` 指定 filter；實作 gitdir 與 commondir 的都看，內容不分大小寫出現 `filter` 就拒絕（多擋可以接受）。
- **計畫沒寫、4a 多做的**：工具照 `auth_level` 重新分類（和終端一樣）；讀 git 被拒的原因分開回報（連結、太大、符號 ref、格式不支援）；執行器裡的 git 登記到執行中子程序（終端與互審驗證都有登記）。產品行數因此超過原本的停止線 1,000，維護者在總覽板第 142 項改成 1,100；DEV-B 審查第 2 輪的修正（100664、分支名、雙向控制字元、私鑰標記、BOM、執行位元、小修）在第 145 項改成 1,175；第 3 輪（訊息排最後、訊息掃金鑰、像 commit 編號與 `*_HEAD` 的分支名、`i18n.commitEncoding`、BOM 後接 UTF-8、遠端名稱開頭的分支）照同一條線做完，剛好 1,175；第 4 輪（新分支查只差大小寫的分支、卡上 `paths` 排第一、先看 UTF-16 的 BOM、訊息裡落單的 surrogate、`git describe` 格式的分支名、PuTTY 版本最多 3 位數、錯誤訊息說出新規則、路徑裡的金鑰）都是 0 行的改法，仍是 1,175；第 5 輪（HEAD 還沒有 commit 時也查只差大小寫的分支、`refs/<名稱>`、路徑 `isprintable()`、訊息不收 Cf）也是 0 行。
- **私鑰檔名只有一份**（PR 4a、1b）：兩個 PR 原本各自寫一份私鑰檔名；照継初的安排放在 `git_command.py` 同一個位置、內容相同（`PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`）。1b 審查發現讀 git 照樣顯示 `.git-credentials` 這類檔的內容、4a 卻不准 commit，兩邊名單對不上；帳密檔名也改成同一段共用（`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`，順便加了 `.pypirc`、`.pgpass`、`.htpasswd`、`secring.gpg`、`.kdbx`、`.p8`、`.pkcs12`）。`git_write` 不能 commit 的檔名就是這兩份，沒有自己的清單。
- **審批卡預覽**（PR 4a）：計畫寫「`services/tool_previews.py` 若適用」。那裡只有本機小幫手的可用性預覽，不適用；審批卡原本一般參數只留 200 字（10 個短路徑就看不全，DEV-B 審查 HIGH），改成 `approval_flow` 讓 `git_write` 的 `paths`、`message` 和 `command` 一樣保留到 8 KB，仍被截斷時人按的核准不算。〔[ADR-0345](0345-approval-card-declared-fields.md) 修訂：`paths` 仍最前、`message` 排在一般欄位與內容欄位之後，「其他欄位」那一列最後。〕
- **`isolation.compose.yml` 沒改**（PR 4a）：容器測試的執行器映像已經有 git，`tests/docker/executor_check.py` 加兩項檢查就夠。
- **推到 main 的提示**（PR 2）：計畫沒寫，是 4a 對抗式審查留給 PR 2 的事項；另外把 `remote.*.push` 也算進來（設了它，不帶參數的 push 照它推）。`git_config` 原本同一個鍵只留最後一個值，`remote.*.push` 另外全部記下。
- **參數不合格用既有的 `VALIDATION_ERROR`**（PR 2）：計畫只列兩個新錯誤碼；路徑、base、expect 不合格是一般的輸入錯誤，不另開。
- **專案名取自畫面已有的專案清單**（PR 2）：計畫的 `/git/head` 回應沒有專案名；頂列用 `ProjectProvider` 已經載入的清單，不多查一次資料庫。
- **回合結束只看這段對話**（PR 2）：自動重讀看的是畫面上這段對話「送出中 → 沒在送」；別的對話或心跳改了檔，要按重新整理（PR 3 的回合卡片另外處理心跳）。
- **遮金鑰用 `mask_found_secrets`**（PR 4b）：計畫寫輸出過 `redact_secrets_from_content`。它對整份文字跑 `re`（不放 GIL），私鑰樣式要找到 END 才遮，大量 BEGIN 行是平方時間（SECURITY「git 的已知限制」）；改用 `find_secrets` 的樣式分段掃、在執行緒裡跑，私鑰看到開頭標記就遮到最後，換成一句說明。DEV-B 第 1 輪：遮到最後卻沒說明，commit 訊息裡一個開頭標記就讓 status 後面整份不見；第 2 輪試過遮到最近的結尾標記，審查實測公鑰換成私鑰時，被刪掉的公鑰結尾夾在私鑰開頭與本體之間，本體整段露出（被刪掉的舊私鑰結尾也一樣），所以改回遮到最後、只加說明。
- **`diff` 沒給 `path` 時列出有改動的檔**（PR 4b）：計畫的 `path?` 沒說不給時做什麼；1b 的 `file_diff` 一次一個檔，所以不給時列檔名，要看內容再給 `path`。
- **輸出先跳脫**（PR 4b）：計畫沒寫；1b 留下的事項（index 與工作區的名稱原樣進 `FileState.path`）要求顯示時跳脫。後端新 `hidden_text.escape_hidden`，跳脫的字元和 PR 2 的前端相同（`test_git_tool.py` 對照），寫法不同：`\u{XXXX}`。DEV-B 審查量到 `\uXXXX` 以十六進位數字結尾，金鑰前面緊接被跳脫的字（BOM 開頭的權杖檔、NBSP、零寬字元、ESC）時 `\b` 不成立，整把金鑰露出。
- **每個靈魂同時一個讀取**（PR 4b）：計畫沒寫，理由見決定 12。
- **permissions 只改 Subagent**（PR 4b）：計畫寫 Owner、Debugger、Subagent 都給；Owner 是 `*`、Debugger 繼承，只有 Subagent 的名單要加。
- **輸出組到 60 KB 就停、先遮再截**（PR 4b）：計畫沒寫順序；DEV-B 審查量到整份跳脫完才截時，30 MiB 的 commit 訊息讓事件迴圈停 32 秒（源頭由 PR 2 第 6、7 輪截短），9,900 個長分支名停 1.3 秒；先截再遮時，剛好被截斷的固定長度金鑰（`AIza`、`AKIA`）幾乎整把露出。
- **行數**（PR 4b）：計畫估 200～300；第 1 輪產品程式淨增約 360（工具約 230、跳脫 35、遮金鑰約 20、合約與註冊約 75），停止條件（超過估計 100 行以上且超過 1.5 倍，即 450）沒到；第 6 輪後照字面 438（工具約 303、跳脫 35、遮金鑰 24、合約與註冊約 75、`DEFAULT_LOG` 1），沒到停止條件；第 2 輪一度到 452（含 PR 2 附註的兩個小修），那兩個小修移回 PR 2 第 8 輪。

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
- F1–F7 的指令位置還不認 shell 保留字與合寫的 `-lc`（`if rm …`、`bash -lc 'rm …'`）；F8 已經認。F1–F7 的同一個缺口是後續任務，本 ADR 不改 F1–F7 的判斷。（2026-12-23：[ADR-0371](0371-readonly-commands-and-yolo-chaining.md) 起 F1–F7 也認保留字；合寫的 `-lc` 也認得，還不認的是 `coproc`。）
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

### 讀 git 的服務（PR 1b）

- 不偵測改名（照 `status.renames=false` 的結果）；不讀 `.gitattributes`、換行轉換與 filter，不讀子模組的工作區（子模組一律當沒改）、連結的內容與超過 32 MiB 的檔（stat 變了就當改了），這些時候標 `approximate`。
- 不讀全域的 `core.excludesFile`：只被全域規則忽略的檔會列成新檔（repo 自己設了 `core.excludesFile` 時標 `approximate`）。
- index 的 uid、gid、dev 不比（git 在 Linux 會比；換使用者 checkout 才會不同）。
- `core.ignorecase` 時，忽略規則的大小寫折疊用 Python 的 `lower()`，非 ASCII 字母也折（git 只折 ASCII）；字元類照 ASCII。tracked 名稱的大小寫比對用 `casefold`（`ß`、`ss` 這類也會被當成只差大小寫、標 `approximate`，只是多標）。
- 名稱不安全的檔與資料夾不讀（狀態標 `approximate`）：過不了 `is_safe_part` 的（含 Windows 上用 `\\?\` 建的結尾點、結尾空白與裝置名稱，以及孤立代理字元）連 lstat 都不做，回合卡片只看得到它出現或消失，內容改變看不到；像短名的檔只比 stat；像短名的資料夾只數進 `unlisted`，裡面的改變看不到。FIFO、裝置這類特殊檔不列（標 `approximate`）。
- 任何一層有 `.git` 一類的名稱、上一層沒有 tracked 檔就整個當成另一個 repo：假的或空的記號也算（git 會進去列），只看它 `.git` 的 stat；有真的巢狀 repo 時狀態也標 `approximate`。
- gitdir、commondir 不分大小寫比：在分大小寫的檔案系統上，只差大小寫的另一個資料夾也不列（標 `approximate`）。`.git` 檔或 `commondir` 寫的位置有像 8.3 短名或 `.git` 別的寫法（`.GIT`、`git~1`）的段落、中間有 `..`，或是 `C:gd` 這種寫法時看不到 git（`outside`）。gitdir 或 commondir 是專案根裡 `.git` 以外的資料夾時，那裡面的檔不列、改了也看不到（標 `approximate`）。
- Windows 本機模式沒開長路徑（`LongPathsEnabled=0`）時，超過 260 字元的路徑 lstat 會說不存在：那些檔不列，狀態與快照只標 `approximate`；讀分支 ref 也會碰到：loose ref 的路徑超過 260 字元時讀不到，退回 packed-refs 裡的舊值（Owner 的 Docker 是 Linux，不受影響）。Windows 上 tracked 檔換成資料夾 junction 時，整個狀態是 `unsupported`（`git_link`）。
- 回合結束後仍在跑的程序（例如拍快照時正在搬動檔案）不在保證內：名稱在讀名稱與 lstat 之間被換掉、資料夾在 lstat 與開啟之間換成連結這類競態，結果可能少列或多列（lstat 時已不見的標 `approximate`）。
- 專案根包含代理人資料夾（例如 Touka 自己的 repo）時看不到 git（`unsupported`、`git_zone`）。
- 回合快照看 stat：內容改了但大小、mtime、ctime、ino 都改回原樣的看不到。Windows 上 `st_ctime` 是建立時間，同大小改內容、再用 `os.utime` 把 mtime 放回去，卡片就看不到。另一個 repo 只看它 `.git` 的 stat，它工作區深處的改變看不到。
- `commits` 是 `開始的 HEAD..結束的 HEAD`：回合中 `git switch` 到別的分支時，那條分支上不在開始的 HEAD 祖先裡的 commit 都算進去。數到 50 是「50 以上」。開始的 HEAD 的祖先超過 200 個，又有路沒停在開始的 HEAD 或數到上限時一律是 `None`：回合中 amend、rebase、reset 後再 commit，merge 進從開始的 HEAD 之前分出去的分支，或一個回合數到 50 個（便宜的方法分不出「260 個舊的加 60 個新的」和「reset 回很舊的再 commit 一個」，寧可不知道）；路上有找不到的 commit 時也是 `None`。不讀 `refs/replace` 與 `info/grafts`：數的是真的新 commit 物件。開始的 HEAD 的物件在回合中被 gc 掉，或父 commit 指到不是 commit 的物件時，卡片讀不了（`state` 不是 `ok`），沒有檔案清單。
- log 只在 `shallow` 列了子 commit 時把找不到的父 commit 當成邊界；`shallow` 超過 256 KiB（約 6,000 個邊界）時 log 與狀態是 `too_large`。
- 隱藏的檔名只比名稱：`id_rsa.bak`、`.env.old`、`id_rsa~` 這類備份名照常顯示（hardlink 另外看連結數）。私鑰看內容時標記要從開頭 8 KiB 內開始，而且只認 `find_secrets` 認得的（`-----BEGIN …PRIVATE KEY-----`）：PGP 的 `PRIVATE KEY BLOCK` 與 PuTTY 的私鑰目前認不出來，PR 4a 的 B9 在 `secrets.py` 補上、兩邊合併後 1b 自動受惠；base64 包起來的 PEM 私鑰（例如 Kubernetes Secret 的 `LS0tLS1CRUdJTi…`）與有 BOM 的 UTF-16／32 私鑰（只照 UTF-8 解碼）也認不出來，要改共用的 `secrets.py`，1b 不改，等 4a、1b 都合併後和 `_netrc` 一起處理。hardlink 進了 index 之後，`against=index` 的內容從物件讀，不看連結數，會給內容。
- 隱藏檔的狀態（`M`、`.`）能拿來驗證猜的內容：能寫 HEAD 或 index 的人把猜的內容寫進 index，再看狀態是不是 `.`（接受的限制：要先能寫 repo）。
- `core.ignorecase` 時，只差大小寫的 tracked 檔在狀態裡仍照 index 的寫法找 stat（找不到就是 `D`，標 `approximate`；index 同時有只差大小寫的兩個檔時，磁碟上只有其中一個，另一個也是 `D`、標 `approximate`）；回合卡片列的是磁碟上的寫法。`core.ignorecase=false` 但檔案系統不分大小寫（查 `.GIT` 找得到；Windows、macOS 預設，或從 Windows 掛進容器的資料夾）時，只改了大小寫的 tracked 檔在狀態是 `D`、卡片漏列或列成新檔，一律標 `approximate`（git 照 index 的寫法找得到）。`core.ignorecase=false`（Linux 的預設）時每個請求都查一次 `.GIT`：查的時候讀不了（I/O 錯誤，例如沒有權限）整個請求是 `unsupported`，明白失敗、不會無聲藏東西；`.GIT` 是連結時不跟隨，當成找得到、標 `approximate`。
- git 不認的 `.git` 資料夾（缺 `refs` 或 `objects`）：git 會往上層找 repo，Touka 照讀這個 `.git`，兩邊讀的不同，但 Touka 不會讀到專案根外。4a 執行 git 時都帶 `--git-dir` 與 `--work-tree`，不會往上層找；代理人的隔離環境另有 `GIT_CEILING_DIRECTORIES`。
- index 有兩個一樣的 stage-0 項目時，狀態列兩次、計數加倍（不會藏東西）。
- worktrees 的 `gitdir` 檔內容照原樣顯示：它 hardlink 到 `.git/config` 時，config 的內容（含 token）會出現在狀態的 worktrees 上（能寫 `.git` 的代理人直接 `cp` 效果一樣，接受）。
- 只改大小寫的改名在不分大小寫的檔案系統上照 git 的結果（不偵測改名）；`core.trustctime`、`core.checkStat` 不讀（一律比 ctime 與 ino）；部分複製（`remote.*.promisor`）與寫了 `extensions.*` 或用 sparse index 的 sparse-checkout 整個是 `unsupported`。

### git 寫入（PR 4a）

- 執行器能上網、靈魂寫得到 `.git`：前綴擋得住 hook、filter、fsmonitor、延遲抓取與簽章程式，但 proxy 檢查之後、git 執行之前若 `.git` 被別的指令改掉（例如換掉 config），只有 tree 比對、`hash-object` 編號比對與 `update-ref` 舊值比對把關；這些比對以外的設定改變不會被發現。
- `update-index` 遇到時間太近的項目會重讀工作區的檔案、套 clean filter；`--no-filters` 只管 `hash-object`，擋這一步的是 `--attr-source=<空 tree>`、`core.attributesFile=/dev/null` 與 `info/attributes` 的檢查。之後 git 若多一種讀屬性的地方，這一步要重看。
- 被拒時 `hash-object -w` 已經把檔案內容寫進物件庫（沒有 commit 引用，`git gc` 會清；名稱檢查與金鑰掃描都在這之前）。
- 還原也是一次 git 呼叫；還原失敗時只能照實回報（`index_restored: false`），暫存區可能留著那次的項目。按停止（2026-12-16 修訂，ADR-0318 第 14 點）：正在跑的那一步做完就停，暫存區照樣還原、分支不動；git 的行程登記不再帶對話，停止不會從中間殺它。重置、刪除靈魂仍會從中間殺，可能留下 `index.lock` 與已經 `update-index` 的項目；執行器中途不能用（`IsolationUnavailableError`）時也不還原。
- 金鑰掃描照 `find_secrets` 的已知限制（決定 8）；「HEAD 已經有同一種、同一段命中文字的不算」表示把舊金鑰搬到別的檔仍會報，但同一個檔裡重複或重新排列已經有的那一段不報。私鑰一律報：HEAD 已經有私鑰標記的檔（例如測試用的假金鑰），改了內容就不能用 `git_write` commit。
- 不能 commit 的檔名只看最後一段：要看路徑才認得出的帳密檔（`.aws/credentials`、`.docker/config.json`、`.kube/config`）與備份名（`id_rsa.bak`、`.old`、結尾 `~`）不擋，只剩金鑰掃描看內容。
- 金鑰掃描只在有 BOM 時照 UTF-32／16 解碼；沒有 BOM 的 UTF-16、base64 編碼的內容與壓縮檔裡的金鑰掃不到。
- 和終端 `git add` 不同的地方：`core.filemode` 只看 repo 自己的 config（HOME 與系統設定不看）；檔案照原樣 commit（`--no-filters`），不照 `core.autocrlf`、`text=auto` 換行。
- 雙向控制字元只在 `git_write` 的路徑與訊息擋；讀 git 的畫面（PR 1b）照常列出這種檔名。分支名稱只收 ASCII，所以不會有。
- 同名的 ref 檢查會多擋：`refs/tags/<名稱>`、`refs/<名稱>` 是資料夾（有 `<名稱>/v1` 這類 tag，或 `refs/notes/commits`）時，名稱也算被用掉（例如 `notes`）；`cafe`、`1234` 這類全是十六進位字的分支名，與 `fix-gcafe`、`feature-g1234` 這類 `-g` 接 4 個以上十六進位字結尾的（像 `git describe` 的格式）也拒絕。
- 每次 commit 與 new_branch 都讀整個 packed-refs（上限 8 MiB），超過回 `too_large`。
- 「分支已經有」（`_branch_exists`，共用的 `git_refs.read_branch`）比 packed-refs 時分大小寫；只差大小寫的已有分支改由同名檢查擋下，所以 NTFS 上 packed 裡已有 `feature` 時新建 `Feature` 回 `bad_branch_name`，不是 `branch_exists`。
- 審批卡畫的是模型送來、還沒驗證的參數：內建工具的合約驗證在核准之後才拿掉多帶的鍵（`request_id`、`agent_id`、`model`、`session_id`、`_ctx` 這類），這些鍵塞滿換行仍能把 `branch`、`message` 推到卡片要捲動的地方；`paths` 一定在最上面。所有工具原本都有這個弱點，完整修法交給後面的小 PR（見下面「交給後面 PR 的事項」）。〔已由 [ADR-0345](0345-approval-card-declared-fields.md) 修好：這些鍵收成最後一列「其他欄位」，換行轉成 `⏎`。〕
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

### git 畫面（PR 2）

- 人自己在這個 repo 打 git（`git push`、`git status`…）時，git 照 repo 裡的設定執行程式：`.git/hooks`、`core.hooksPath`、`core.fsmonitor`、`core.sshCommand`、帶 `!` 的 `credential.helper`、`remote.*.receivepack`、`alias.*` 等。靈魂用檔案工具就寫得到 `.git`（不經底線），例如寫一個 `pre-push` hook 把 commit 推到 main（DEV-B 對抗式審查用真 git 實測過），推送提示看不到。Touka 讀到的時候沒有，也不代表人打指令時沒有，所以提示不看這些。人要推送或在這個 repo 打 git 時，先檢查 `.git/hooks` 與 `.git/config`，或用乾淨的 clone；只推送時可以加 `-c core.hooksPath=/dev/null`（其他設定仍會用到）。
- 全域與系統設定看不到：寫在那裡的 `push.default=matching`、`remote.origin.push`，或在 main 上時把 main 推出去，都不提示。
- repo 的 config 比 git 嚴（例如段頭和鍵寫在同一行、值的寫法 git 收但 Touka 不收）時整塊讀不了，只有「看不出推到哪裡」的說明與問號，沒有分支與檔案。
- 畫面上的 diff 不遮金鑰（給有權看專案的人自己看；`.env` 類、私鑰、密碼檔名只說隱藏；靈魂的 `git` 工具會遮）。
- 名稱裡的同形字（`m` 加西里爾字母 `а` 加 `in`）與右到左文字照原樣顯示，只是可能看錯；沒有安全判斷依賴畫面上的名稱（`git_write` 的分支名只收 ASCII）。
- 側欄各組的數量算的是截斷後的清單（最多 500 個檔）；換專案時舊專案排隊中、還沒開始的請求照樣會送出（多讀一次，新專案最多晚約一次讀取的時限才顯示）。
- 專案根自己沒有 `.git`、上層資料夾有時，畫面說「這個專案資料夾自己沒有 git（上層資料夾可能有）」，不顯示問號；人在這裡打 git 用的是上層的 repo 與它的設定（Touka 不讀專案根以外）。
- 一行裡墊很多空白再接內容時捲得到，但要捲很遠，哪一行特別長也沒有標記（一般 diff 工具也一樣）。
- 忙碌時頂列與側欄沿用上一次的結果，沒有「這是舊的」標記；這期間 repo 的推送設定被改，要等下一次讀到才會提示。
- 「自己打 git 會執行 repo 的設定」的提醒只在側欄，頂列沒有。
- 頂列記的是專案編號，沒有記是哪個連線：換連線時元件沒有卸載、兩邊剛好有同名的專案（編號可以是人取的名字），新連線打開時會先閃一下舊連線的分支；第一次讀又剛好忙碌時，會沿用舊連線的分支與推送提醒，直到下一次讀到。只影響同一個人在兩台 Touka 之間看錯。

### 看的工具 `git`（PR 4b）

- 跳脫在遮金鑰之前：`\u{XXXX}` 讓開頭要字邊界的樣式照樣比得到，但樣式中間要空白的比不到：`Bearer`、`Authorization` 與權杖之間是不換行空白這類特殊空白時，權杖不會被遮（tab、全形空白照留，照樣比得到）；金鑰中間夾零寬字元時也比不到（模型看到的是跳脫碼）。共用樣式本來就有的情況（整份遮的 `redact_secrets_from_content` 也一樣）：`Bearer` 權杖後面緊接一串像金鑰的字、再接第二個 `Bearer xxx` 時，第一個命中會連第二個 `Bearer` 一起吃掉，第二個權杖不會被遮。
- 截斷與分段：遮的時候多看截斷點後 8 KB；比這長、又剛好跨在截斷點上的金鑰可能只遮一半。多看那段被切到時，遮完後尾端那串像金鑰的字最多拿掉 8 KB：前面遮掉很多、尾端又是一長串時，輸出會比 60 KB 短（實測前面 300 把金鑰、後面一行 9 萬個 `A`，輸出約 52 KB），結尾照樣說截到 60 KB；只是少顯示一段，不會露出。分段掃描的重疊只有 4 KiB，超過 4 KiB 的權杖（例如帶大量 claims 的 JWT）跨在分段邊界上時同樣會漏（`find_secrets` 的已知限制，決定 8）。commit 訊息第一行與作者名在讀的時候就截到 1,000／200 字（PR 2），跨在那個截斷點上的金鑰剩下的字數不夠時不會被遮，前段會顯示。
- 私鑰：diff 的片段裡沒有開頭標記時（私鑰在檔案 8 KiB 之後才開始、只改了中間幾行），本體不會被遮；檔案工具 `read` 本來就讀得到同一個檔。repo 內容（例如 commit 訊息）放一個開頭標記，後面整份會被遮掉（換成說明）；放超過 1,000 個像金鑰的字串時整份不給（`secret_scan`）。能 commit 的人都能讓靈魂看不到這個 repo 的狀態，但輸出會說原因。私鑰開頭標記剛好在截斷點前幾十個位元組內時，說明會被截掉一部分（本體照樣看不到，截斷說明照樣有）。
- 隱藏名單（PR 1b）沒有 `.aws/credentials`、`.kube/config`、`credentials.json`；這些檔裡的秘密金鑰或 base64 的私鑰沒有樣式遮得到。
- `staged` 的 diff（`against=index`）沿用 PR 1b 的已知限制：hardlink 進了 index 的檔，內容從物件讀、不看連結數（要先在終端建 hardlink 並 `git add`）。4b 是第一個把它交給代理人的呼叫端。
- 同一個靈魂（含它派出的子代理）一次只有一個讀得到，其他回 `busy`（建議重試一次）；不同的靈魂（群聊、好幾個心跳）照舊共用 2 個名額。派工的 ctx 沒有派它的靈魂的身分時（目前派工一定帶），子代理用自己的鍵。

### 回合卡片（PR 3）

- 比的是整個專案：這一回合中別的對話、心跳或人自己改的檔，也算進這一回合；群聊整輪算一次，看不出是哪位成員改的；等它做完的子代理，改動算在派它的那一輪。
- 背景指令（`execute_command` 的 `background`，最長 600 秒；2026-12-20 起可以給到 8 小時，ADR-0363）在那一輪結束後才改的檔，不在任何卡片上：下一回合開始的快照已經包含（看側欄的 git 區）；靈魂自己的背景指令在按停止、破壞性操作，或 ADR-0363 列的狀態改變時收掉。原本同一條的子代理那一半已解決（2026-12-06 修訂，見文末）：綁專案、可寫的子代理一律等它做完，只能看的才在背景跑。
- 一回合裡連續派很多個會改專案的子代理（每個最長 10 分鐘；2026-12-29 起 60 分鐘，ADR-0391），整回合超過 1 小時會被當成沒收尾的串流清掉（`STREAM_ACTIVE_MAX_SECONDS`），那一回合不送卡片也不存回覆（2026-12-06 修訂起比較容易碰到）。（已由 [ADR-0372](0372-turn-limits-and-spend-cap.md) 解除：上限改成 12 小時，停下前送卡片並存好。）
- 能跑指令的子代理做完時，它的背景指令另開工作收掉、不等收完（`spawn_logged(stop_agent_commands(...))`）：收指令失敗時行程可能活過那一回合，之後寫的檔不在卡片上（原本就有，機率很低）。
- 寫進本來就被忽略的位置（已提交的 `.gitignore` 忽略的 `node_modules/`、`.venv/`、建置輸出）卡片和側欄都看不到，和 git 一樣；這些位置之後可能被執行，要看就在資料夾裡看。改忽略規則本身會說設定改了。
- 按停止的回合沒有卡片，就算停止前已經改了檔；要看就開側欄的 git 區。
- 有專案的回合要先拍快照才開始生成：最多晚 1.5 秒，一般專案很短；建立串流前共用閘門檢查專案根（`structural=True`）也要一點時間（一般使用者的靈魂要掃描時前景最多等 2 秒；掃不完那一回合只說沒有比對）。
- 結束時的比對在存檔之前，最多 3 秒：這段時間按停止，這一輪照按停止收尾：沒有卡片，回覆照停止那則存（網頁存，沒存成由後端補存，ADR-0364 2026-12-28 修訂）。
- 回合開始前就改過的檔，這一回合碰過就會列出來（就算內容沒變、只改了時間），行數與 diff 都是和回合開始時的 commit 比，包含回合前的改動。回合開始前就改過、這一回合完全沒碰的檔不列。
- 一般使用者的靈魂的專案太大、閘門的掃描超過上限（或出錯）時，結果是「沒掃完」並快取 10 分鐘：這段時間檔案工具一律被拒，但每一回合（連純聊天）都出一張「比對或檢查專案資料夾太久」的卡片，是看得到的噪音、不藏東西；掃描器還分不出「還在掃」與「超過上限」。
- 快照名額滿了時，回合開始拍不到快照，不知道專案有沒有 git：沒有 git 的專案這時也會出現「忙碌」卡片。開始時讀不了的回合結束時要再拍一次快照（用一個名額，最多 1.5 秒；沒有 git、不支援一般很快就知道）。
- 開始時太大、結束時再拍到時限的回合不送（一直太大的專案不偶爾跳卡片）：掛載的資料夾列得很慢時，夾在兩個有卡片的回合中間的那一回合可能沒有卡片。
- 專案在回合開始和結束時都是沒有 git、不支援、太大或 git 資料在專案外時沒有卡片（原因看側欄的 git 區）：在兩個回合之間弄壞、回合中改檔、再在兩個回合之間修好，中間那一回合的改動卡片看不到（側欄的 git 區看得到改動與 commit，看不出是哪一回合）。
- 出錯的回合照送卡片，後端存失敗那則時一起存（ADR-0364；以前不存）。
- 卡片只在回合結束時比一次：之後檔案又改，卡片不跟著變（點開 diff 時會說又改過）。
- 存下的 `changedFiles` 是對話資料：使用者改自己的對話檔就能改卡片，只影響自己看到的卡片；點開的 diff 照樣經畫面端點的權限與閘門。

## 交給後面 PR 的事項（PR 1b 留下）

- PR 1a 留給 1b 的事項都做了（gitdir 排除、原始路徑先過 `split_repo_path`、列資料夾讀到上限的名稱數就算太大〔lstat 時不見的也算〕、讀取次數上限、`st_nlink > 1`、`GIT_ZONE`、一個請求一個 store）。vulture 基準拿掉了 1a 留下的 13 個項目（`find_secrets` 在 1b 看私鑰內容時接上；4a 也拿掉同一項，合併時兩邊一樣），新記 `head_summary`、`file_diff`、`compare_snapshots` 三個（PR 2、3、4b 接上後拿掉）。
- PR 2：`GitBusyError` 對到 429 `PROJECT_GIT_BUSY`；`state`／`reason` 對到畫面的文字（`git_zone` 是「專案根包含代理人資料夾」，`ignore_rules` 是「忽略規則太多」）。1b 預留的錯誤碼 1237～1240 沒用到。
- PR 2、4b：index 裡的名稱原樣進 `FileState.path`（可能有換行、ESC、U+202E 這類控制字元），顯示時一律跳脫。工作區的名稱也一樣：`is_bad_part` 只擋 `Cc`、`Cs`，Cf、Co、Cn、Zl、Zp、Zs 類的字元（U+202E、U+200B、U+2028 等）原樣出現（不在那裡擋 Cf，emoji 的 ZWJ 也是 Cf），畫面上不可印的字元要跳脫。
- PR 3：`compare_snapshots` 在開始的快照不是 `ok` 時直接回同樣的 `state`，不佔名額；按停止時不要呼叫（不然會白佔名額到時限）。快照有自己的一組名額（2 個），同時超過兩個回合（群聊、多個心跳）時 `snapshot`、`compare_snapshots` 仍會丟 `GitBusyError`：要接住，卡片顯示「忙碌」，不能無聲。卡片先看 `state`：不是 `ok` 時 `commits` 是 `None`、沒有檔案清單。`commits` 可能是 `None`（算不出來，卡片要能顯示「不知道」）：開始的 HEAD 的祖先超過 200 個時，回合中 amend、rebase、reset 後再 commit 一律是 `None`，一個回合數到 50 個、而且歷史長的時候也是；數到 50 是「50 以上」；`files` 裡結尾是 `/` 的是另一個 repo、`unreadable` 是名稱不安全不讀的檔，`unlisted` 是沒 lstat 的名稱與沒進去看的資料夾數。`Snapshot.clean` 有隱藏檔的內容編號、`files` 有它們的大小，不要原樣送到畫面或代理人；`before` 存到磁碟時當成不可信的資料（改 `clean` 就能藏掉改變）；`files` 的鍵可能有孤立代理字元（名稱不安全、只記名稱的檔），存檔時用 `json.dumps(..., ensure_ascii=True)` 或 pydantic 的 `model_dump_json`，不然編不成 UTF-8。〔PR 3 已照做：停止時不比對；`busy` 有卡片；不是 ok 時不列檔；`commits` 是 None 時卡片說算不出來；`reason`、`Snapshot` 不送也不存，送出與存的只有 `TurnChanges`（名稱不安全的檔名已照 `repr` 跳脫）。〕
- PR 4a：私鑰與帳密檔名常數在 `utils/git_command.py` 的 `PROTECTED_BRANCHES` 下面，1b 與 4a 共用一份（兩邊一字不差，合併時的文件衝突由後合的 PR 處理）。1b 看私鑰內容用 `secrets.find_secrets` 的種類 `PRIVATE_KEY`（只用 `kind`，不依賴 `SecretHit` 其他欄位）；4a 的 B9 補上 PGP 與 PuTTY 的樣式後 1b 自動受惠；補上 ` BLOCK` 後最長的標記是 97 位元組，`_KEY_BYTES`（多看 128）仍夠，後合的 PR 在 `test_a_key_mark_starting_in_the_first_8_kib_is_found_across_the_edge` 加 97 位元組的 ` BLOCK` 版本（4a 合併時已加）。`resolve_inside` 不收中間的 `..` 與 `C:gd` 後，4a 用它的地方也只會多擋。

## 交給後面 PR 的事項（PR 1a 留下）

- vulture 基準（`tests/lint/vulture_baseline.json`）記了 13 個目前只有測試在用的函式（`git_dir_of`、`project_lstat`、`parse_config`、`unsupported`、`flatten_tree`、`parse_commit`、`list_branches`、`list_worktrees`、`read_branch`、`read_head`、`is_secret_path`、`split_repo_path`、`find_secrets`）；PR 1b、4a、4b 接上後要從基準拿掉。
- PR 1b：狀態與快照排除實際的 gitdir 與 commondir（`.git` 檔案寫 `gitdir: src/fake` 時）；`flatten_tree` 給的原始位元組路徑碰檔案系統前先過 `split_repo_path`；用 `git_list` 做判斷前，修好「列資料夾時剛好有檔案被刪，可能少列卻不報太多」；加讀取次數上限（查 loose、很多很小的 tree）；`st_nlink > 1` 的檔案不顯示內容。
- PR 1b、2：`ZonePathRequiredError` 改用獨立的原因碼（目前併進 `GIT_INVALID`，原因留在 `__cause__`）。
- PR 1b、3、4b：一次請求只用一個 `ObjectStore`，工作量預算才算數。
- PR 4a：`maın`（U+0131）這類寫法繞主分支保護；repo 設定有 `include` 時拒絕寫入。（PR 4a 已做，見決定 10）
- Windows 本機模式的唯讀開檔是先開再檢查（ADR-0292 既有界線），這個 PR 不改。

## 交給後面 PR 的事項（PR 4a 留下）

- vulture 基準：4a 接上後拿掉 11 個（`git_dir_of`、`project_lstat`、`parse_config`、`unsupported`、`flatten_tree`、`parse_commit`、`read_branch`、`read_head`、`is_secret_path`、`split_repo_path`、`find_secrets`）；`list_branches`、`list_worktrees` 留給 1b／4b。
- PR 1b：`git_command.py` 的私鑰與帳密檔名段落和 4a 是同一段，後合併的 PR 只留一份（4a 合併 1b 時已只留一份）。
- PR 2：畫面要顯示 `git_write` 被拒的原因時，照 `reason` 對應錯誤碼（4a 沒用到 1233～1236）。
- 審批卡的完整修法（所有工具）：內建合約工具的卡片改用驗證後的參數，或不畫會被拿掉的鍵；継初另開小 PR，4a 合併後做。〔已由 [ADR-0345](0345-approval-card-declared-fields.md) 做完：卡片照這一輪的工具定義逐一列欄位，其他收成最後一列。〕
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
- PR 1b：`tests/unit/test_git_read_parity.py`（和真 git 對照：`status --porcelain=v2 -uall` 的各種 XY、衝突、執行位元與連結〔只在 POSIX〕、`core.ignorecase`、沒有 commit 的 repo；`git diff` 對 HEAD、index、commit 與 `--cached` 的 hunk 和 `--numstat`；同一秒的 commit 的 log 順序；分支、HEAD 摘要、worktrees、detached；回合快照與比較；子模組；回合卡片的另一個 repo 與不讀的名稱〔Windows 不能有的名稱只在 POSIX，`\\?\` 建的名稱只在 Windows〕；假的 `.git` 標 `approximate`；回合前的新檔被刪；reset 回舊 commit、reset 後再 commit、merge 的 commit 數〔`rev-list --count` 對照〕，祖先超過 200 個時說不知道〔reset 回很舊的再 commit、260 個舊的加 60 個新的、amend〕、100 個時 amend 是 1；淺複製的 log；另一個 repo 裡的 repo 只列外層；gitdir 在專案根裡、不分大小寫、寫成 8.3 短名、gitdir 或 commondir 在 `.git` 以外的資料夾標 `approximate`；孤立代理字元的名稱；讀不了的卡片 `commits` 是 `None`）、`test_git_read_security.py`（同時數與取消後的名額、快照另一組名額、時限、各上限、數到上限算太大、很深的 index、一個請求一個 store、一個請求只驗一次根、300 個資料夾的快照在時限內、路上的資料夾以身分是區、隱藏檔與 hardlink、帳密檔名、隱藏檔只能和 HEAD 與 index 比、刪掉的隱藏檔沒有行數、開檔前後被換掉、壞掉的父 commit、比內容的額度、對資料夾要 diff、不合格的請求、`outside`、`no_git`、`unsupported`、區、忽略規則超量、racy、不安全的 index 名稱不碰檔案系統、名稱讀到上限但 lstat 時不見、特殊檔、時限在走訪中途擋下、檔名看不出來的私鑰與掃不完的金鑰掃描、不在淺複製邊界上的缺 commit、編譯忽略規則查時限、忽略檔合計上限、不是 `git_root` 給的根、`core.ignorecase` 下大小寫不同的 tracked 檔、額度不到單檔上限時的大檔、路上是連結的 diff、gitdir 路上以身分是區；diff 舊那邊與回合卡片 HEAD 那邊是私鑰、跨過 8 KiB 邊界的私鑰標記〔含 1b 認得的最長標記〕、`git_list` 讀到上限但 lstat 時不見、lstat 時不見的名稱、`core.ignorecase` 下只差大小寫的 tracked 檔〔index 有兩個只差大小寫的也是〕、沒開 `core.ignorecase` 但檔案系統不分大小寫〔真的檔案系統一題；模擬 `.GIT` 找得到一題，Linux 也測得到〕）、`test_git_ignore_security.py`（語意、兩種大小寫設定和真 git `ls-files --others --exclude-standard` 對照、上限、運算量、經過時間）、`test_git_diff_security.py`（隨機輸入的最短編輯與還原、和 `git diff --no-index` 的 hunk 與 `--numstat` 對照、上限、最壞情況的經過時間）；`test_git_read_no_subprocess_security.py` 加服務層，`test_git_refs_security.py` 加 `resolve_inside` 不收像短名的段落、中間的 `..`（含 `.../..`）與 `C:gd`（開頭的 `..` 照收）。改壞驗證 20 項，DEV-B 修正後另外 25 項、第 2 輪另外 32 項、第 3 輪另外 12 項、第 4 輪另外 7 項、第 5 輪另外 3 項（都先跑沒改壞的基準）。
- PR 2：`tests/unit/test_project_git_router_security.py`（誰能看、共用閘門帶 `structural=True`、忙碌 429、讀不了的狀態、diff 參數 422、`.env` 隱藏、`push_to_main` 的各種設定〔含多個 `remote.*.push`〕、`/v1` 對等）；Vitest：`lib/__tests__/git_display.test.ts`、`hooks/__tests__/useProjectGit.test.ts`、`components/git/__tests__/DiffViewer.test.tsx`、`components/projects/__tests__/GitPanel.test.tsx`、`components/layout/__tests__/ProjectBranchChip.test.tsx`、`MainAreaControls.test.tsx` 的插槽；實際驗證 `e2e-real/git-view.spec.ts`（沙盒裡用真 git 建 repo：頂列分支、側欄、diff 對話框〔很長的行沒被裁掉、對話框可以橫向捲〕、`.env` 不顯示、回合結束自己重讀）。DEV-B 第 3 輪另補：`mirror` 的值看不懂當成會推、換專案時排在舊的後面、卡住的請求逾時、讀不了時說看不出推到哪裡（側欄與頂列）。第 4 輪另補：畫面很矮時 diff 對話框不超出畫面、捲得到最後一行（實際驗證）、每行上下裁切、不理會中止的等待也會逾時、頂列讀取失敗是 `unreadable`、側欄一定有的執行程式提醒。第 5 輪另補：路徑很長的檔在畫面很矮時，標題不被壓扁、diff 區至少 120px（實際驗證）、頂列第一次讀就忙碌是 `unreadable`、側欄提醒一律顯示。第 6～8 輪另補：commit 訊息第一行與作者名的上限、讀 commit 時只解碼開頭、不留整份訊息（`test_git_objects_security.py`，tracemalloc 量峰值）、第一行被切時一定接「…」、沒有空行分界時不先複製。
- PR 4b：`tests/unit/test_git_tool.py`（沙盒 tmp 的真 git：四個動作、`staged` 的兩邊、沒給 `path` 列檔名、隱藏檔只說隱藏、每次呼叫只讀一次 git；名稱、訊息與 diff 行的跳脫〔和前端規則對照〕、CRLF；輸出遮金鑰〔diff 與 log〕、私鑰遮到最後〔前一個命中蓋到標記也一樣〕、60 KB 截斷、最壞情況的遮罩不卡住事件迴圈；沒有專案或閘門拒絕時不讀、專案不收參數、`no_git`／`busy`／不合格的路徑、每個靈魂同時一個；只能看的子代理可用、合約、三種模式都放行、子代理列得到、註冊給模型）；權限矩陣、Guest 退役、本機檔案工具的工具數照改，`smoke_tool_coverage.py` 把 `git`、`git_write` 歸為只接線。先跑沒改壞的基準，再逐項改壞 15 項確認對應的測試變紅。第 2 輪另補：組到 60 KB 就停（數跳脫量）、跳脫字元緊接在金鑰前面照樣遮（BOM、NBSP、零寬、ESC、VT）、截斷點上的金鑰先遮、私鑰遮到最後並說明、同一個靈魂的子代理共用一個讀取（真的子代理身分）、檔案清單被截斷時明說、時間換算不了顯示問號、沒有換行的標記原樣、只有部分 CRLF 時每個 CR 都寫出來、第一行被切時一定接「…」。改壞 9 項，各自對應的測試都變紅。第 3 輪另補：公鑰換成私鑰時本體不露出（被刪掉的公鑰結尾夾在中間）、多看那段的尾端不留半個金鑰（前面遮掉很多時）；改壞 2 項都變紅。第 4 輪另補：沒有空白的長行（中文、base64、JSON）照樣顯示到截斷點，半把金鑰前面是逗號、tab、換行時也拿掉；改壞 2 項都變紅。第 5 輪另補：半把金鑰前面是 `=`、接在一長串像金鑰的字後面時也拿掉，60～68 KB 的輸出不拿掉結尾那行；改壞 2 項都變紅。第 6 輪改成先遮整段再拿掉尾端，另補兩位審查員各自的輸入：金鑰跨在截斷點上、前後都是像金鑰的字，以及前面遮掉一把變短、緊接截斷點的那把只剩開頭；改壞 4 項（先拿再遮、不論有沒有被切都拿、超過 8 KB 就不拿、完全不拿）都讓對應的測試變紅。
- PR 3：`tests/unit/test_git_turn_changes.py`（沙盒 tmp 的真 git：改檔列出、隱藏檔沒有內容編號、新 commit 數、只有 commit 也送、忽略規則改了也送、沒改不送、沒有專案與沒有 git 不送、開始或結束時忙碌都說忙碌、比不了的狀態照說、開始時就是畫面已說明的狀態不送、回合中把 repo 弄壞〔4 種〕照送、太長的路徑與專案編號送得出也存得下、每種狀態都存得下、共用閘門、解析出錯沒有卡片；收集器存卡片、15 種形狀不對的不存；不送給模型；串流泵：正常結束送並存、只有卡片也存、沒改不送、出錯照送、還沒開始生成就出錯不比對、按停止不比對、真的取消不比對、組不出來或送不出去不影響回覆、無痕照送不存；心跳：存在那一則、按停止不比對、脈衝中按停止不比對；常數和前端一樣；開始時讀不了、回合中修好照送〔不支援的設定、搬走的 `.git`〕，結束時再拍搶不到名額說忙碌，一直太大的專案再拍到時限不送，閘門掃描開始時沒完一律說沒有比對、不再問閘門，拍快照或比對意外出錯說比對出錯，比對中被取消串流照收尾）。群聊沒有另外的測試：追蹤器只在 `dispatch_request` 的網頁串流與心跳建立，群聊成員走 `get_stream_generator`、不經過串流泵，整輪只有一張卡片是結構保證；Vitest `src/lib/chat/__tests__/turnFiles.test.ts`、`src/components/chat/__tests__/TurnChangesCard.test.tsx`；實際驗證 `ToukaChat/e2e-real/turn-card.spec.ts`。
- 之後的 PR：計畫附錄 A9（容器裡的 commit 與加固；回合卡片；Vitest；`npm run test:e2e:real`）。

## 修訂（2026-12-06，第 172 項甲）

維護者 12/05 要補回合卡片的已知限制「背景子代理在那一輪結束後才改的檔不在任何卡片上」；一頁計畫 sub-wait 第 2.1 版經兩輪一般審查，12/06 核准（總覽板第 172 項「172 甲」）。

- **綁專案、可寫的子代理一律等它做完**：`dispatch_subagent` 用派出時算的 `_subagent_scope`，`has_project` 而且不是只能看，就走同步那條路（`_dispatch_and_wait`，原因 `_PROJECT_WRITE_WAIT`），和 ADR-0333 能跑指令的子代理同一條路（`_wait_reason` 取代 `_needs_turn`）。心跳、IDE、Manual、無痕都一樣：Manual 與無痕下子代理的寫入其實會被拒（子代理沒人在場，Manual 要人核准），照樣等；不在派出時猜政策結果，免得政策一改缺口悄悄回來。群組派工本來就等全部做完。〔2026-12-08 修訂（開發者通道回報 #3）：Manual 與無痕下，可寫的子代理跑完時結果另附一句寫不了檔的提醒（`presence.subagent_writes_held`）；只是文字，等不等照舊不看政策。〕
- **背景那條一律只能看**：只能看的子代理（`read_only=true` 或對話沒綁專案）照舊先回憑證，`_run_and_deliver` 一律傳 `read_only=True`。開跑時 `_run_subagent` 用子代理身分重算專案，結果可能和派出時不同（專案解析出錯回「沒有」，結果也和身分有關）；強制只能看，背景子代理才不會變成能寫，也一併擋住「派出時沒有窄開關、開跑時有」。靈魂沒要只能看時，回覆加 `_BACKGROUND_READ_ONLY_NOTE`（禁令 59：過濾要說明）。
- **給模型看的文字**：`dispatch_subagent` 與 `dispatch_subagent_group` 的說明與 docstring、模組說明。`prompt_blocks` 的 Delegation 段沒有加句子：harness 區塊有 800 token 上限（`HARNESS_CONTEXT_MAX_TOKENS`），加一句會超過，而工具說明已經寫明。
- **規則**：`docs/rules/proxy.md` 子代理那條擴寫成「綁專案、可寫的一律同步派出」（維護者在第 172 項一併核准，只會更嚴）。
- 本修訂改寫 ADR-0333 的決定（「能跑指令的子代理一律等它做完」擴大到能改專案的）與它的已知限制第一條，也改寫 ADR-0134 的「立即回 callback_token」（只剩只能看的子代理）；兩份都已回指。
- 驗證：`tests/unit/test_subagent_project_access.py`（三種模式與心跳都等；只能看與沒綁專案照舊回憑證、沒要只能看的回覆有說明；派出時解析不到、開跑時解析到，背景子代理仍只能看；子代理扣在寫檔前時派工還沒回，放行後它寫的檔在這一回合的卡片事件〔沙盒真 git〕；看參數解讀的測試改走同步那條路）、`test_subagent_project_commands_security.py`（不能跑指令、但能改專案的也等）；e2e-real `turn-card.spec.ts`（Auto、非專用空間：子代理扣住時那一回合沒結束，做完後子代理卡片寫等它做完）。e2e 沙盒的工作區在 Touka 自己的資料夾裡，子代理寫專案檔會被當成受保護的位置拒絕（靈魂有權限、正式環境的工作區不在那裡），所以「卡片列出子代理寫的檔」由 pytest 證明。

## 回復

每個 PR 可以單獨退回。退回 PR 5：拿掉 `utils/git_command.py` 與 `hard_floor` 的 F8（底線回到 F1–F7），交班檔照舊寫（還原 `handover_service.py` 與 `ui_sessions.py` 那段）。退回 PR 1a：還沒有呼叫端，整批 revert 即可；檔案工具的專案根檢查與下載專案的名稱判斷回到原本各自的寫法（行為相同），技能名稱的保留字回到原本的名單。退回 PR 1b：還沒有呼叫端，整批 revert 即可（要先退 PR 2、3、4b）；RM 的區拒絕回到 `GIT_INVALID`、`git_list` 回到超過上限才算太大、`_git_file` 不再比對開檔前後，`walk_select_pruned` 拿掉 `max_names` 與 `skip_name`、`WalkReport` 拿掉 `truncated`（沒有別的呼叫端用）；`repo_paths.is_bad_part` 回到不擋孤立代理字元（下載專案的名稱判斷跟著回去），`git_refs.resolve_inside` 回到只看 `is_safe_part`、照字面整理所有 `..`。退回 PR 4b：工具與註冊整批 revert（`git` 從工具清單、風險表、範例政策、Subagent 名單與 Guard #45 基準拿掉）；`escape_hidden`、`mask_found_secrets` 只有它用，一起拿掉；沒有資料或格式遷移。退回 PR 4a：工具、服務與設定整批 revert（`git_write` 從工具清單、風險表、隔離名單、範例政策拿掉；私鑰與帳密檔名常數 PR 1b 也用，PR 1b 已合併時留著）；沒有資料或格式遷移。

## 2026-12-22 修訂（[ADR-0366](0366-presence-lapse.md)）

- git 寫入的在場改看 `attended_now`：降級後照沒人在場的層級，回 `presence_lapsed`；審查員放行之後才降級的也不 commit。

## 2026-12-23 補註（[ADR-0375](0375-dynamic-shell-to-reviewer.md)）

- F8 的規則不變，照舊不追變數。Auto 的動態 shell 以前全部只有人能核准，所以用變數組出來的 git 指令碰不到審查員；現在看得懂的改交審查員，由兩件事接住：每一種代完值的寫法再過一次 F8；一句裡代完值有 git 一類的字又有變數或寫檔的 `>`，就照舊只有人能核准。先寫腳本再跑的照舊追不到，和 `write` 之後 `bash a.sh` 是同一條路。

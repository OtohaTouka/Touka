# ADR-0375：Auto 的動態 shell，看得懂的改交審查員（C2）

- 狀態：✅ 已實作（第二批 C2）
- 日期：2026-12-23
- 2026-12-24 由 [ADR-0374](0374-away-permit-and-waiting-list.md) 修訂（第二批 D4c）：主人開了離開許可、離開之後，照許可跑的那一條也適用（見文末）
- 決策者：維護者（第二批計畫第 6 版，第 290 項「全部照建議」；一頁計畫第 4 題甲）
- 修訂：[ADR-0246](0246-model-layer-stage-2b-2c.md) 決定 3、決定 4 與決策表、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（「有隔離不放寬任何規則」的例外）、[ADR-0341](0341-git-visible-and-usable.md) 決定 5（「不追變數」的前提）、[ADR-0355](0355-approval-card-stats.md) 決定 9（C2 已做）、[ADR-0371](0371-readonly-commands-and-yolo-chaining.md)（規則 0 之後的去向、終端傳的鍵）
- 影響範圍：ToukaProxy 新 `utils/dynamic_shell.py`；`models/safety.py`（`_human_only_shell`）、`utils/hard_floor.py`（公開 `PROGRAM_STARTERS`、`DELETE_WORDS`、`MOVE_WORDS`、`REMOVE_CALL_RE`；底線的判斷不變）、`services/permission_service.py`（`RELAXATION_KEYS`）、`services/tool_executor.py`、`tools/terminal.py`、`models/autonomy.py`・`config/autonomy.json.example`（開關）、`services/auto_reviewer.py`（在場標準多一句）；ToukaChat `RelaxationSwitches.tsx`（加一列）

## 背景

Auto 下只要指令裡有 `>`、heredoc 或變數，一律只有人能核准，審查員連看都不看。試用時 `pytest > out.log`、`cat > a.py <<'EOF'` 再執行、`PID=$!; kill $PID` 都跳卡，拆成 `write` 加一條指令就不用。當初的理由是「從文字看不出真的會跑什麼」；其中一大部分的值就寫在同一條指令裡，這個理由不成立。

第一版想連「程式再啟動別的程式、改名、藏在腳本裡的動作」都擋，越補越長而且補不完。那些寫法拿掉 `>` 與變數，今天就已經交審查員（`curl … | bash`、`mv .git g`、`ln -s /bin/rm x; ./x -rf .`），不是 C2 打開的，所以這一版不擋。

## 決定

1. **規則 P（唯一的安全主張）**：一條動態指令，它的每一種平常寫法今天就交審查員，才交審查員。平常寫法＝同一條指令代入所有的值、去掉引號：每一種值、`cd` 的每一種成敗各算一種，`> 路徑` 當成寫入那個路徑（和 `tee 路徑` 一樣判）。底線 F1–F8、git、黑名單直接拿來判每一種，不另外寫一份；有一種是只有人能核准或拒絕，整條照舊只有人能核准。改成的是交審查員（`REVIEW`），不是放行。
2. **範圍**：和 ADR-0371 決定 1 的 6 條相同，只是模式只有 Auto、開關是自己的 `relaxations.dynamic_shell_review`。執行器、終端各判一次，兩處都要成立。YOLO、Manual、無痕、子代理、心跳、派工、VS Code、沒有執行器時照舊。（2026-12-24 起多一種：照離開許可跑的那一條，見文末。）
3. **`dynamic_shell_kind` 一字不改**：C1 的規則 0 與統計（ADR-0355）靠它。後面多一個純函式 `dynamic_shell.plain_forms(command)`：看不懂回 `None`、照舊；看得懂回一串平常寫法。
4. **讀法要和 bash 一模一樣，認得的才算**（允許名單，不是黑名單）。不共用 `shell_parse`：底線看不懂時盡量多看到，這裡看不懂就停。引號外的 `\`、雙引號裡的 `\$`、`~`、括號、大括號，`$1`、`${X:-…}`、`$'…'`、沒引號的 heredoc、`>|`、黏著數字、引號或變數的 `>`（`12>f`）都不認得，函式、子 shell、陣列與算術自然進不來。bash 的內建指令只收 `echo printf test [ : true false kill wait cd pwd exit break continue export` 與流程關鍵字，`set` 只收 `-e`、`-u`、`-x`、`-o pipefail`（只會少跑）；其他（`read`、`declare`、`set -f`…）會改值或改變之後怎麼讀，逐一列在名單裡不收，CI 和真的 bash 核對有沒有漏。`printf -v`、`printf %n`、`wait -p`、`test -v` 會改變數，也不收。
5. **除了規則 P，另外不收的只有這幾種**（維護者核准的清單）：
   - 指令字是變數或子指令；`$(…)`、反引號、`<(…)`、`%VAR%`（heredoc 內文裡的不算）；`-enc`，與寫在哪裡都一樣的 `eval`、`invoke-expression`、`iex`。原文看一次、代完值再看一次。
   - 一句裡（代完值）有 git 一類的字（`GIT_COMMAND_WORDS`），又有變數或寫檔的 `>`；一句裡有 shell 或啟動器（`PROGRAM_STARTERS`：`bash`、`xargs`、`env`、`sudo`、`sg`…；名單以外的，例如 `watch`，不算），又有變數。後者連引號與內文裡的 `$`、`>` 也算：`bash -c 'echo $X > f'` 裡面那個 shell 會再代一次；git 那一句引號裡的 `$` 也算，所以 `git grep '$scope'` 照舊要人：會交給 shell 的 git 多半已是 F8，但 `PAGER='…$D…' git log`、`direnv exec . git submodule foreach '…$D…'` 底線看不到，字面拼得出 `.env` 時才擋得住。引號裡的 `>` 不算（`--format='%h -> %s'`）。別的指令引號裡的 `$`、`>` 是字面（`awk '{print $1}' a > b`）。名字用萬用字元寫的，比得上也算（`/bin/ba?h`、`/bin/b[^x]sh` 都算 `bash`，`/usr/bin/g?t` 算 `git`；中括號當成 `*`，裡面有換行也一樣；加了引號、不會展開的不算）。看的是那一句的每一個字，不只程式名，所以 `cat g* > o`、`ls [ab] > o` 也要人；`find . -name '*test*' > o`、`ls *.log > o` 不用。
   - 人在審批卡上看不到的字（`card_text.problems`）：人看不到的，不能變成只有審查員看。
   - 看不懂的寫法。
6. **重導向與 heredoc**：目標是專案裡字面的相對路徑或 `/dev/null`（`<` 相同），前面 `cd` 過的資料夾都接上。`&>` 寫成 `>` 來判：底線會把 `&` 當成斷句。heredoc 只收有引號的；內文當成 `python3 -c 內文` 判，不另外解碼。底線要在同一句看到路徑和刪除才擋得住，所以只收這樣寫就看得全的，其他一律停：
   - 內文交給 shell、啟動器、刪除或搬移指令的不收，隔著管線也算（`cat <<'E' | xargs rm`、`cat <<'E' | bash`、`bash <<'E'`）：內文會變成別人的參數。shell 也一樣，它一邊讀一邊跑，還沒跑到的行是裡面那支程式的標準輸入，不等於 `bash -c 內文`。
   - 腳本自己會刪除、搬移或清空（`shutil.rmtree(sys.argv[1])`、`rm -rf`、`git clean`；名單用底線自己的那一份），而且還有參數、賦值或別段管線的不收：刪的可能是那裡的路徑。只有一支程式讀的照收（`cat > a.sh`、`python3 -`）。
   - 有內文時，管線流進或流出 `if`、`for`、`while` 的不收，接在 `fi`、`done` 後面的 heredoc 也不收：看不出內文給了裡面的誰。

   前三版是把內文另外寫成一句 `echo 內文 | xargs rm` 給底線看，三輪審查每輪都找到新的漏法（管線中段的路徑、參數與賦值、內文裡的 `;`），所以改成停；單獨的 `bash`、`sh` 一開始留著當例外，下一輪審查也找到漏法，一起停。代價是動態指令裡的 `cat <<'E' | xargs …` 照舊要人按；清單先寫進檔案再 `xargs … < 清單` 沒有這個限制，和 `write` 再跑是同一條路。
7. **值**：同一條指令裡設過的名字，每一次設的值都算，不看先後；除非那個賦值一定執行到（開頭、只用 `;` 或換行接著，中間有 `set`、`cd` 也可以），另外算上空的。`$?` 用 1 與 9、`$!` 用空的與 9 代表：今天的規則只特別看這幾個，測試釘住；黏著英文字母或數字的不收（`python$?` 可能是 `python3`）。沒設過的、`X=$Y`、沒加引號又會被拆開或展開的值不收。bash 或執行器自己會給值的名字（`$HOME`、`$PWD`、`$PATH`…）不收：值不在這條指令裡。
8. **上限**：指令 8,000 字（含 heredoc 內文）、32 種寫法、全部合計 12,000 字；每一種寫法都先量長度再寫，超過就停（8,000 字代完可以有幾百 MB）。萬用字元的檔名超過 255 字也停：檔名沒有那麼長，而一長串沒收尾的 `[` 比對要好幾秒。判斷是同步的，這段時間整個服務都停；測試要求最壞的輸入 1.5 秒內判完。
9. **審查員**：輸入不變（本來就看得到完整指令）。只有在場標準（ADR-0356）的「蓋掉沒 commit 的改動」補一句：`>` 會換掉整個檔，看不到檔案在不在這件事本身不是轉人的理由；只清空檔案（`: > f`）、讀寫同一個檔、把一個檔複製過去（`cat a > b`）照 `cp` 蓋掉既有檔看；看得出那個檔是人自己寫的就轉人。
10. **開關**：預設開，規則照 ADR-0370 決定 11，和 C1 的開關互不影響。關掉就和放寬前完全一樣。

## 限制

**底線在平常寫法裡看不到的，這裡也看不到**，交給審查員：程式再啟動別的程式（`curl … | bash`、`find … | perl -lne unlink`、`tar --to-command=sh`）、改名與連結（`mv .git g`）、`cd` 之後的相對檔名（`cd local_bridge; cat pairing.json`）、寫進腳本再組出來的動作（`cat > a.sh <<'EOF'` 再 `bash a.sh`，和 `write` 再 `bash a.sh` 是同一條路）、自己把標準輸入當成檔名清單讀的程式（`tar -T -`、`rsync --files-from=-`；內文只照 `-c 內文` 判）、單獨一支腳本裡路徑和刪除不在同一行的（`python3 - <<'E'`，上一行設 `p`，下一行 `shutil.rmtree(p)`；底線在換行處斷句，`python3 -c` 今天也一樣）。要補就補底線，兩邊一起變嚴。

**在動態指令裡，常用但照舊要人按的**（平常寫法今天交審查員，為了少幾條規則不收；沒有 `>`、`$`、反引號、`eval` 的不是動態指令，和以前一樣交審查員）：`time`、`command -v`、`set +e`、雙引號裡的 `\$`、`find … -exec … \;`、有空格或括號的 `>` 檔名（`> 'app/[id]/page.tsx'`，加了引號也一樣）、超過 8,000 字的（每種寫法合計最多 12,000 字，所以長文字不在 heredoc 裡、內文單引號很多、或值會變時更短，例如用到變數的 `for` 跑 5 圈約 2,000 字）、清單有萬用字元的 `for`、`cd $X`、`while read`、`> $X`、`X=$Y/a`、`cat <<'E' | xargs …`、`cat <<'E' | bash`、`bash <<'E'`、`bash a.sh <<'E'`、會刪檔的 heredoc 腳本又帶參數、環境變數或接管線的（`PYTHONPATH=src python3 - <<'E'`、`python3 - 2>&1 <<'E' | tail`；Python 的 `del`、名叫 `rd` 的變數、內文裡單獨的 `move`（`from game import move`、`{"action": "move"}`）也被當成刪除或搬移；先寫成檔案再跑就交審查員）、沒加引號又裝著空格的值、`( … ) > f`、`{ …; } > f`、`[[ … ]]`、`<<<`。`source` 與 `.` 一律不收，那一句沒有變數也一樣：它會改之後的值與讀法，後面就讀不準（`source .venv/bin/activate && pytest > out.log` 改寫成 `.venv/bin/pytest > out.log`）。

## 測試

`tests/unit/test_dynamic_shell_security.py`：規則 P 用另外產生的平常寫法核對（產生器同時寫出動態指令與它的平常寫法，不問 `plain_forms`），加上讀不懂的寫法、平常指令、上限與時間。`test_dynamic_shell_policy_security.py`：政策、終端分類、放行後真的走到執行、降級。`test_auth_mode_not_wider_security.py`：變寬的格子逐格列出。`tests/integration/test_isolation_linux.py`（只在 Linux CI 跑）：真的執行器，與 300 條隨機指令和真的 bash 對照——讀法是程式對 bash 的理解，對照縮小差距，不能證明沒有差距。e2e-real 的沙盒沒有執行器，只驗設定畫面的開關。

## 2026-12-24 修訂（[ADR-0374](0374-away-permit-and-waiting-list.md)，D4c）

- 決定 2 的「可放寬的一輪」多一種：主人不在，但這一條照離開許可（政策 environment 的 `AWAY_PERMIT_COMMAND`，只由伺服器用 `away_rules` 的結果填；執行器、終端各填一次）。其他條件不變：模式 Auto（主人離開後 YOLO 也當 Auto）、層級 `executor`、不是子代理、開關開著。
- 規則 P、讀法、上限、底線一個字沒改；改成的一樣是交審查員。看不懂的照舊只有人能核准，許可期間沒有人，就是不做。
- 決定 9 的在場標準在許可期間用不到：審查員用平常的標準加 ADR-0374 的 `AWAY_NOTE`，兩段文字都沒改。
- ADR-0371 的「只看不改的指令直接跑」不跟著放寬：許可期間照舊每一條都送審。
- 測試：`tests/unit/test_away_permit_dynamic_shell_security.py`；變寬的格子在 `test_auth_mode_not_wider_security.py`。

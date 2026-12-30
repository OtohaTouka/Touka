# ADR-0371：只看不改的指令免審（C1）

- 狀態：✅ 已實作（第二批 C1）
- 日期：2026-12-22
- 決策者：維護者（第二批計畫第 6 版，第 290 項「全部照建議」；一頁計畫第 4 題甲、第 6 題甲）
- 修訂：[ADR-0246](0246-model-layer-stage-2b-2c.md) 決定 3 與決策表、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（「有隔離不放寬任何規則」的例外）、[ADR-0089](0089-read-only-tool-auto-allow.md)（回歸鎖不變，只加註記）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（Auto 的說法）、[ADR-0355](0355-approval-card-stats.md)（統計多一種列）
- 2026-12-23 由 [ADR-0375](0375-dynamic-shell-to-reviewer.md) 修訂（第二批 C2）：規則 0 照舊讓動態 shell 不算只看不改；其中看得懂的改交審查員，不再一律只有人能核准（見文末）
- 2026-12-25 由 [ADR-0379](0379-yolo-chains-same-as-one-by-one.md) 修訂（第二批 C5）：決定 3 移到之後的 PR 的「YOLO 的一般串接」做好了，只有和一句一句分開下一樣的才直接跑（見文末）
- 2026-12-30 由 [ADR-0394](0394-read-skill-files-without-approval.md) 修訂：決定 2 的「路徑」多收這段對話開著的技能的資料夾（見文末）
- 影響範圍：ToukaProxy 新 `utils/shell_parse.py`（從 `hard_floor` 搬來的拆句器）、新 `utils/readonly_command.py`；`utils/presence.py`（`relaxable_turn`、`RELAXABLE_TURN`）、`services/parent_turn.py`（`on_web_stream`，和 C4 共用）、`models/safety.py`（`attended_executor_relaxation`、`_readonly_command`、`check_statements`）、`utils/hard_floor.py`（`may_match_secret`、`classify_shell_paths`；底線找指令開頭時多跳過保留字與 `exec -a`、`env -a` 的值，兩種都排在原本要試的之後，所以只會多擋）、`services/permission_service.py`（`relaxation`、`RELAXATION_KEYS`）、`tools/terminal.py`、`services/tool_executor.py`、`models/autonomy.py`（`RelaxationsConfig` 加一欄）・`config/autonomy.json.example`（開關）、`utils/review_codes.py`・`approval_stats_rows.py`・`services/approval_stats.py`・`models/approval_stats.py`（統計）、`services/prompt_blocks.py`・`middleware/layers/tool.py`（說明文字）；ToukaChat `ApprovalStats.tsx`・`RelaxationSwitches.tsx`（加一列）・`useSecuritySettings.ts`（存檔只送有改的與關著的開關）・四句說明（決定 10）

## 背景

試用時 Auto 的 `ls`、`cat a.py | head`、`grep -n foo src` 每一條都送審查員：要等、要花錢，審查員也幾乎都放行。YOLO 的 `cd x && npm test` 則因為 C5（串接字元一律升級成要人核准）在網頁聊天裡直接被擋。兩者都是「有人在場、在執行器裡」時沒有必要的摩擦。這份 ADR 只處理前一種（C1）；後一種（C5）移到之後的 PR（決定 3）。

## 決定

1. **範圍**：只有終端指令（`terminal_execute`），下面 6 條都成立才放寬；執行器判一次、終端重新分類時再判一次，兩處都要成立。
   1. 是終端指令。
   2. 模式是 Auto 或 YOLO（降級封頂後的模式，ADR-0366）；看不懂的模式值照舊 CONFIRM。
   3. 這一輪「可以放寬」：`presence.relaxable_turn(ctx, now)`＝`attended_now`（有人在場、沒降級）＋`attended_turn`（有回覆串流、請求者是人類）＋`incognito is False`＋是網頁的那一輪（`parent_turn.on_web_stream`：網頁串流上掛的必須就是這一輪 ctx 裡的時鐘，和 C4 同一個判斷）。子代理、心跳、派工、SNS、VS Code、不帶串流的請求、拿代理人憑證直接打聊天端點的請求一律不成立。VS Code（以及任何拿人類登入卡、不帶 `ui_persistence` 的串流請求）也有回覆串流、人類與時鐘，但那裡沒有「我先離開」、也不能重新計時，只有最後這一條分得出來。
   4. 政策 environment 裡 `subagent_run` 不是 True、`read_only_run` 為假、`isolation_refused` 為空。子代理在 `attended_now` 本來就不成立；政策層再擋一次，窄開關打開的子代理（ADR-0333）照舊送審。
   5. `normalize_isolation(isolation) == "executor"`。
   6. 開關 `relaxations.readonly_commands` 開著（`autonomy_service.relaxations()`；讀不到或寫錯都是關，規則見 [ADR-0370](0370-card-waits-for-owner.md) 決定 11）。
2. **C1：只看不改的指令**（`readonly_command.is_readonly_command`）：Auto 不送審查員，直接 ALLOW（原因 `readonly_command`，metadata 記模式）；YOLO 單獨一句本來就放行，只換原因；串起來時（`cat a.py | head`、`cd sub && ls`）終端那次分類不再升級（`classify_command` 看政策放行的原因是不是 `readonly_command`，不另外再判一次：兩份條件不會走散，長指令也不多算一遍）。新分支在 `_evaluate_rules` 的 Manual 之後、Auto 之前，**不走** read_only 類三種模式都放行的那條路：Manual 照舊跳卡、無痕照舊每條都跳卡。終端風險照舊是 `dangerous`（ADR-0089 回歸鎖）。
   - **規則 0：動態 shell 優先**：`dynamic_shell_kind` 認得的一律不算（`$`、`%VAR%`、`$(…)`、反引號、`eval`／`iex`、`powershell -enc`、寫檔的 `>`；包括 `grep -rn eval .` 這種只是字裡出現的）。Auto 下它們照舊只有人能核准（一頁計畫第 4 題甲；[ADR-0375](0375-dynamic-shell-to-reviewer.md) 起執行器裡看得懂的改交審查員）。
   - **長度、句數與看不見的字元**：1～10,000 字、最多 50 句（一條管線同時開這麼多行程）；長度最先看，太長的不再跑別的比對；看不見的字元、一般空白以外的空白（U+00A0、U+3000）、點字空白、表情選擇符都不算。
   - **原文先掃**：`$`、反引號、`< > ( ) { } \ ~ # !`、換行、`\r`，或拿掉 `&&` 後還有 `&`，不管在不在引號裡都不算。
   - **照 POSIX 拆句**（執行器一律是 Linux 的 bash；日後換別的 shell，C1 不得套用）；每一句第一個字正好是 `ls cat head tail wc grep rg find pwd echo stat du which diff file sort uniq cut tr cd` 之一，不含 `git`（ADR-0341：repo 設定可能讓 git 執行程式，看 git 用唯讀的 git 工具）。
   - **參數逐指令列名單，不用排除法**：會執行程式或寫檔的（`rg --pre`、`sort -o`、`find -exec`／`-delete`／`-fprint*`、`file -C` 等）、跟著連結走出專案的（`-L`、`grep -R`）、會啟動別的程式的（`diff -l`）、永遠不結束的（`tail -f`）、會卡住的（`grep -d`）都不在名單裡。帶值旗標的值預設要過路徑檢查，只有樣式與格式不用；長旗標的值只收 `--x=值`（`--color` 這種可有可無的值，後面的字其實是檔案）；黏在短旗標後面、以 `=` 開頭的值一律不算（`rg -f=/etc/passwd`：rg 會拿掉 `=` 再開檔，路徑檢查看到的卻是 `=/etc/passwd`；`cut -d= -f1` 也因此送審，寫成 `cut -d '=' -f 1` 就免審）；用 `-e`／`-f` 給樣式時第一個位置參數照樣過路徑檢查。`echo` 只有 `-n`、`-e`、`-E`（可合寫）是旗標，其他 `-` 開頭的字 bash 照印，所以 `echo "---"` 這種分隔線免審。`find` 只收名單上的述詞，起點寫在述詞之前。清單裡寫什麼檔就讀什麼檔的（`wc --files0-from`）、搜得到隱藏檔的（`rg --hidden`、`--no-ignore`）、遞迴比對時跟著連結走的（`diff -r`）也不收；`tail +1f` 是 `tail -n +1 -f` 的舊寫法，`head`、`tail` 的位置參數以 `+` 開頭一律不算。
   - **萬用字元**：只有 `ls cat head wc grep du stat echo` 可以有沒加引號的 `*`、`?`；展開後不能以 `-` 開頭（第一個字元是普通字元，或前面有 `--`），檔名就夾帶不了旗標。沒加引號的 `[` 一律不算；以 `.` 開頭又帶萬用字元的一段不收（`.*` 可能展開成 `..`）。旗標帶萬用字元的只收 `--include=*.py`（`rg` 的 `--glob=`、`--iglob=` 一樣）這一種：bash 只會把它展開成 `--include=` 開頭、`.py` 結尾的檔名，還是同一個旗標；`-g *.py`、`--exclude-from=*` 這些照舊不收。`echo` 的字帶萬用字元時也過路徑檢查（`echo /etc/*` 會列出那裡的檔名）。
   - **路徑**：不以 `/` 開頭、沒有 `..` 這一段、沒有磁碟代號；`cd` 只收一個相對路徑。（2026-12-30 起，這段對話開著的技能的資料夾底下也算，[ADR-0394](0394-read-skill-files-without-approval.md)。）
   - **再看一次底線**：底線 F1～F7 看的是原文，看不到引號接起來的檔名（`cat .e"nv"`）、黏在短旗標上的值（`grep -f.env x`）與 `cd` 之後的相對路徑（`cd ToukaHeartbeat && cat config.json`）。這裡把去掉引號、接上 `cd` 過的資料夾、拆開旗標值之後的字再給底線看一次，命中就不算只看不改、照舊送審。`cd` 不一定成功，每一種組合都看；超過 3 個 `cd`，或各種組合加起來超過 40,000 字就不算（判斷在事件迴圈裡同步跑，太長會卡住整個伺服器）。這裡不看 F8：程式名單沒有 `git`，原文那次已經看過。
   - **讀內容的程式另外不收這幾種路徑**（`_needs_review`；帶路徑的旗標值也看）：隱藏檔與隱藏資料夾（`.env.local`、`.git/config`、`.npmrc`；`cat .gitignore` 也因此照舊送審）、私鑰與帳密檔名（`id_rsa`、`*.key`，名單和 git 工具同一份）、檔名裡含有這些或 Touka 密碼檔名的備份與改名（`id_rsa.bak`、`old_id_rsa`、`server.key.old`、`users.json.bak`；`id_rsa.pub` 也因此送審；要看上層資料夾才認得的兩個也算：`ToukaHeartbeat/config.json.bak`、`local_bridge/pairing.json.old`）、名稱後面接 `.env` 的（`prod.env`、`prod.env.local`）、主機的 SSH 金鑰（`ssh_host_*`）、放金鑰的資料夾（`diff config.json ToukaHeartbeat`），以及可能展開成這些的萬用字元（`cat users.jso?`、`head -- *`）：最後一段有萬用字元時，副檔名只收 `SOURCE_KINDS` 加 `txt`、`log`、`csv`（`*.py`、`src/*.md`），所以 `cat id_rs?`、`cat certs/server.ke?`、`cat s*`、`cat README*`、`cat *.bak`、`cat *.yaml` 都送審。沒給路徑就當作讀現在的資料夾：`rg`、`grep -r` 預設搜那裡，所以 `cd .git && rg x` 照舊送審，`cd sub && rg x` 免審；讀標準輸入的也照這樣算，不逐程式列（`cd .github && ls | grep x` 因此也送審）。空的一段與 `.` 不算一段，所以 `cat Touka*/./config.json`、`cat Touka*//config.json` 也擋得住。`.env.<任何字>` 列不完，樣式只拿常見的幾個比，是盡力而為。`ls du stat echo find cd pwd` 只列檔名與大小，不看這一項。備份字樣寫在副檔名前面的（`users.bak.json`、`users_backup.json`）、字母直接黏在後面的（`server.keybak`）、前面直接接字母或數字的（`oldusers.json`、`myid_rsa`）認不出來，會免審；公開的範本與檔名像金鑰的原始碼（`docker.env.example`、`tests/test_id_rsa.py`）反而會送審，寧可偏嚴。
   - **挑檔案的旗標**：`rg -g`／`--glob`／`--iglob`、`-t`／`--type` 與 `grep --include` 只收 `SOURCE_KINDS` 裡的程式碼副檔名（`*.py`）與類型（`py`），其他樣式一律送審。類型不收 `java`：rg 的一個類型是一組樣式，java 還包括 `*.properties`（設定檔）；`-g '*.java'` 照收。rg 連比對到的隱藏檔與隱藏資料夾都搜：`-g '*rc'` 讀得到 `.npmrc`，`-t sh`、`-t all` 讀得到 `.bashrc`。
3. **C5（YOLO 的一般串接照跑）移到之後的 PR**（2026-12-25 已做，[ADR-0379](0379-yolo-chains-same-as-one-by-one.md)）：這個 PR 原本也讓 YOLO 在執行器裡照跑一般的串接（`cd x && npm test`），做法是列出「看不出要跑什麼」的寫法、其他都放行。審查連續幾輪都再找到這份清單漏掉的寫法，十多種藏得住指令的串接會直接跑，所以先拿掉。整條只看不改的串接以外，YOLO 的串接和這個 PR 之前完全一樣：照舊升級成要人核准。
   - 新版在 C2 之後另開 PR，**原則反過來：完全認得的寫法才跑**（每一句的指令字、參數與連接方式都認得），認不得的一律照舊要人按。漏列只會多問一次，不會多放行。
4. **底線與黑名單最後覆蓋**：`cat .env` 照樣是 F2、`ls && git push` 照樣是 F8、`ls; rm -rf /` 照樣被擋。底線自己會拆句，每一句都判；原本 F1～F7 看不到保留字後面的指令（`for i in 1; do rm -rf ~; done`、`if true; then docker compose down; fi`），現在底線找指令時也看保留字後面，三種模式都適用；保留字開頭的那一份仍然留著，`for i in 1; do env -C ~ pwd | xargs rm -rf; done` 要刪的資料夾只有那一份看得到。黑名單原本只拿規則比整串一次，`^cat\s+…` 這種規則只比得到第一句；免審的指令沒有審查員看，所以政策層把每一句（去引號）再各比一次，命中就 DENY（`SafetyRules.check_statements`）。其他指令不多比，和原本一樣。
5. **伺服器算、呼叫端帶不進來**：`RELAXABLE_TURN` 與開關由執行器（政策 environment）與終端（`relaxation` 參數）各自當下算；`get_execution_strategy` 只收 `RELAXATION_KEYS` 裡的鍵，帶不進模式、層級或子代理的鍵；沒給這次執行的隔離層級時不放寬（退回的代理人層級不算）。**終端只傳這幾個鍵**（[ADR-0375](0375-dynamic-shell-to-reviewer.md) 起多一個開關）：終端那次分類沒有窄開關的鍵，傳子代理的鍵會讓窄開關打開的子代理每條指令都變成 DENY。
6. **看板互審的驗證指令分開**：`review/evidence.py` 呼叫 `classify_command` 時不傳 `relaxation`，行為不變。
7. **降級自動失效**：專用空間的層級變 `none`（不是 executor）；靈魂自己的空間 `relaxable_turn` 變 False；按「我先離開」立刻降級，所以離開許可期間不套用。政策判完、清關之前剛好降級的，執行器在清關時收手（`_clear_unless_stopped` 的降級檢查包進 C1），回 `presence_lapsed`；直接呼叫終端時降級的，終端回 `presence_lapsed`（`_policy_refusal`），不說危險指令。
8. **開關**：`relaxations.readonly_commands`，預設開。讀法、誰能改、寫錯時怎麼辦都照放寬類開關的共用規則（ADR-0370 決定 11），這裡只加一個欄位和安全設定「少按卡」裡的一列（「只看不改的指令直接跑」）。關掉立刻生效：執行器與終端每次都當下讀。存檔寫不進去時舊的值照舊生效；審查員與預算那兩區存檔時不送開關；「少按卡」這一區打開的只送和載入時（或上次存成功時）不同的那幾個，關著的每次都送（只會變嚴），後端沿用沒送的。所以早先開著的分頁不管存哪一項，都不會把別處關掉的又打開；畫面上顯示關著的，按儲存就真的關掉，就算別處剛打開過。反過來，別處關掉、這裡還顯示開著的，存檔後照舊是關的，那個分頁重新載入之前畫面上仍是舊值。
9. **統計與稽核**：Auto 下免審放行的終端指令在統計檔記一列 `kind=auto_allow`、碼 `readonly_command`（`approval_stats.record_auto_allow`；無痕不記；hook 要人確認而跳了卡的算卡，不算這個）；回應多 `auto_allows_by_code`，不算進卡數與每天的卡數。和 `block` 不同：`block` 是沒跳卡就被擋，`auto_allow` 是沒跳卡就跑了。稽核照常由 `evaluate_policy` 記，原因 `readonly_command`（稽核照舊只記第一個程式名，不記參數）。開關有變時另外記一行 `AUDIT`：誰改的、改前與改後。
10. **說明文字**：`<approval_context>` 在開關開著、有人在場、是網頁的那一輪時改說法（Auto：執行器裡、在場的人還在操作時，簡單的只看不改指令直接跑）；沒人在場或開關關掉時照舊。YOLO 的說法不變（串接不會自動跑），靈魂照著拆成一條一條也跑得動。終端工具說明補一句；那一段是固定的，VS Code 也看得到，所以寫明是「有人在場的網頁對話」、VS Code 與子代理不適用。畫面上寫「指令都先送審查員」的四句（模式選單的 Auto、審查員設定、專案的「給審查員的規則」）改成寫明例外；規則那一頁另外寫出要關哪個開關才會讓這類指令也送審。

## 剩餘風險

- 只看不改的輸出照樣進模型上下文（例如 `cat` 到被注入的檔案），注入面和現在一樣，免審只是少了審查員那一關。
- 專案裡的連結可以讀到執行器看得到的範圍（會跟連結的旗標不收，但 `cat link` 本身照樣跟著走）。
- **遞迴搜尋會讀到專案裡的 `.env`**：`grep -rn foo .` 會把 `.env` 裡符合的行印出來（`grep -rn "" .` 就是整個檔案），`rg` 遇到專案的 `.ignore` 放行隱藏檔時也一樣；`diff` 兩個資料夾時會比到裡面的隱藏檔。底線本來就不把這種當成讀金鑰，以前 Auto 還有審查員看得到，現在沒有。`grep -r` 是計畫要放行的常用寫法，所以保留；專案的 `.env` 不想給靈魂看到，就不要放進靈魂碰得到的專案。專案裡的 `.git/config`、私鑰也一樣：直接點名會送審，整個資料夾搜尋看得到。Touka 自己的金鑰不在執行器裡。
- `rg -g '*.py'`、`-t py` 也會搜同副檔名的隱藏檔（`.x.py`）；`SOURCE_KINDS` 不含設定檔與 shell 的副檔名，所以讀不到 `.npmrc`、`.bashrc` 這類。
- 統計的「不用問就跑」在交給終端之前就記：終端之後才因為秒數不合法、代理人正在重置而沒跑的也算進去。
- 指令名靠執行器的 PATH 找；環境變數只有 `EXECUTOR_ENV_ALLOWED` 那幾個，不含 `CDPATH`、`BASH_ENV`、`ENV`、`RIPGREP_CONFIG_PATH`、`GREP_OPTIONS`、`MAGIC`（測試釘住）。
- `grep -P` 這類很吃 CPU 的寫法靠指令的時間上限擋。
- **`sort` 會寫暫存檔**：名單不收寫檔的旗標，但輸入太大時 `sort` 自己會把中間結果寫進執行器的暫存區（`TMPDIR`），跑完就刪。`cat big.log big.log … | sort` 同一個檔寫很多次就能放大，現在沒有容量上限，只靠指令的時間上限（前景最多 600 秒；自己指定的背景指令最長 28,800 秒）與按停止。專案裡的檔不會變，最壞是執行器的磁碟空間用滿、之後的指令寫不進暫存檔；沒刪乾淨的，執行器重開時會清。沒有用指令文字擋：同一個檔有很多種寫法（`a`、`./a`、萬用字元），輸出也能從小檔放大（`cut --output-delimiter`），從文字算不出會有多大；`… | sort | uniq -c` 又是這個放寬要涵蓋的常用寫法。要關掉應該在執行器設暫存區的容量上限，對所有指令都有效，不在這個 PR 的範圍。
- 專案規則（禁令 70）與授權清單（ADR-0357）只作用在審查員，管不到免審的指令；PreToolUse hook 照常可以擋，也可以要人確認。
- VS Code、沒有串流的請求、非人類請求者不套用。
- **金鑰檔只認得名單上的名字**：叫別的名字的（`deploy_key`、`token.txt`、`credentials.json`）、名字直接黏在別的字後面的（`myid_rsa`）、連資料夾一起改名的（`ToukaHeartbeat.bak/config.json`），和 `*.txt` 剛好比到的 `id_rsa.txt`，`cat` 照樣免審。名字列不完；不想給靈魂看到的金鑰不要放進專案。
- YOLO 其他的串接與嵌入照舊走舊通道，網頁聊天裡等於被擋、不跳聊天卡（舊候選：有人在場時改跳聊天卡）。（2026-12-25 起，和一句一句分開下一樣的串接直接跑，[ADR-0379](0379-yolo-chains-same-as-one-by-one.md)；其他照舊。）

## 已知限制

- 執行器放行之後、終端再判一次之前，管理員剛好關掉開關：那一條照舊不跑，但訊息說是危險操作，統計已經記成「不用問就跑」。沒有多放行，也很少遇到。
- 直接改 `autonomy.json` 要重開 touka-proxy 才生效；沒重開之前有人在畫面存了設定，檔案會被記憶體裡的舊值蓋掉。要立刻生效請用安全設定「少按卡」的開關。
- e2e-real 的沙盒沒有執行器，C1 走不到：政策由 pytest 與 CI 裡有真執行器的 `tests/integration/test_isolation_linux.py` 驗，e2e-real 只驗統計畫面（後端啟動時先記一列）。

## 2026-12-23 修訂（[ADR-0375](0375-dynamic-shell-to-reviewer.md)）

- 規則 0 不變：動態 shell 一律不算只看不改，不會免審。執行器裡、可放寬的一輪、開關 `relaxations.dynamic_shell_review` 開著時，看得懂的由只有人能核准改成交審查員；兩個開關互不影響。隔離層級「不放寬規則」的例外因此多一項。

## 2026-12-25 修訂（[ADR-0379](0379-yolo-chains-same-as-one-by-one.md)）

- 決定 3：YOLO 的一般串接，拆成一句一句分開下做的事一樣、而且每一句單獨下今天就會直接跑的，現在直接跑。原則就是決定 3 寫的「完全認得的寫法才跑」；認不得的照舊被擋。
- 決定 8：多一個自己的開關 `relaxations.yolo_chains`，預設開。兩個開關各管各的：只關「只看不改的指令直接跑」時，YOLO 裡整條只看不改的串接照新的規則還是會跑，所以以前關掉過它的人，要連新的開關一起關才會和更新前一樣；設定頁的說明已寫明。
- 決定 10：YOLO 的說法改了，新開關開著、有人在場的網頁那一輪，說明寫哪些串接會直接跑、其他的怎麼拆。
- 只看不改的名單沒有改，多一個地方用它：新規則裡 `|` 後面能放的程式。

## 2026-12-30 修訂（[ADR-0394](0394-read-skill-files-without-approval.md)）

- 決定 2 的「路徑」：除了專案裡的相對路徑，多收**這段對話開著的技能的資料夾**底下的絕對路徑。哪幾個由伺服器給（告訴過靈魂位置的那幾個），呼叫端帶不進來；沒給就和以前一樣。
- 那裡比專案嚴：任何一段以點開頭的都不算（不分程式），資料夾本身只給 `ls`、`find`、`du`、`stat`。
- 程式與參數的名單、六個條件、開關、底線與黑名單都沒有變。Auto 不送審；YOLO 裡整條只看不改的串接照跑，和讀專案的檔相同。Manual 照舊跳卡。
- 剩餘風險裡「整個資料夾搜尋會讀到點開頭的檔」「連結會跟著走」「專案規則與授權清單管不到」，對技能的資料夾也成立。
- ADR-0379 的一般串接與看板互審的驗證指令沒有用到這一條。

# ADR-0346：審批卡照實顯示看不見的字元

- 狀態：✅ 已實作（approval-hidden-chars；修訂 ADR-0345 決定 5 與「假註解」「雙向控制字元」兩條已知限制、ADR-0246 的 `request_review` 拒絕原因，均已回指；「其他需要人核准的畫面」與「審查員的理由」兩條已知限制 2026-12-05 由 ADR-0347 延伸處理；「IDE 會再問一次」2026-12-05 更正；2026-12-05 修訂：WSL 終端加 `--exec`，見「修訂」）
- 日期：2026-12-05
- 決策者：維護者（12/05 02:37 對第 162 項第 2 題回「甲」：bash 假註解另開後續；12/05 03:49 核准一頁計畫，最後審查加對抗式複審）。一頁計畫 v4.1 經 DEV-A 四輪。修訂：維護者 12/05 22:10 回「WSL 終端指令被解讀兩次，照計畫修」（總覽板第 168 項，＝ WSL `--exec` 一頁計畫第 1 題甲）；另外兩題（不加對抗式複審、docker-desktop 記進待排小項）是継初代答，維護者看過說明後核准
- 相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（`request_review` 被拒的原因）、[ADR-0345](0345-approval-card-declared-fields.md)（卡片只列宣告的欄位、內容欄位的換行）、[ADR-0335](0335-dev-channel.md)、[ADR-0340](0340-command-output-files-and-project-reviewer-rules.md)（`utils/hidden_text`，看不見的字元的唯一來源）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md) §11（未隔離卡的完整性）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（U2c-7 人按的核准）
- 影響範圍：新 `ToukaProxy/src/utils/card_text.py`（`Rendered`、`render`、`problems`、`plainly_visible`、`marked_flags`、`marked_at`、`marker`、`MARK_OPEN`、`MARK_CLOSE`、`AMBIGUOUS_BREAKS`、`BLANK_LOOKING`、`CARD_MARK_LOOKALIKES`、`EMOJI_SELECTORS`、`RTL_BIDI_CLASSES`）；`utils/hidden_text.py`（公開單字判斷 `is_hidden_character`，行為不變）；`services/approval_flow.py`（`APPROVAL_EXECUTED_ARGS`、`APPROVAL_DEPENDENCY_ARGS`、`CARD_UNSHOWABLE`、`CardArguments.unshowable`、`_executed_field`、`_card_problems`、`_shown` 取代 `_clip`；`approval_preview_truncated` 改名 `approval_card_incomplete`；`approval_denied_error` 多一種 verdict；`await_human_approval` 先判斷再登記）；`tools/builtin/git_write_tool.py`（改用 `approval_card_incomplete`、拒絕訊息）；`services/review/evidence.py`（`CARD_UNSHOWABLE_COMMAND`）、`services/review/review_loop.py`、`tools/mission_tools.py`（互審驗證指令被拒的原因與建議）；`services/tool_executor.py`（說明文字）；`utils/model_text.py`（拿掉 `visible_line_breaks`）；測試 `tests/unit/test_approval_card_text_security.py`（新）、`test_approval_card_fields_security.py`、`test_tool_approval_exits.py`、`test_hook_tool_events_security.py`、`test_review_awaiting_human_security.py` 與三個改名的測試；`ToukaChat/e2e-real/approval-card-hidden-chars.spec.ts`（新）、`e2e-real/lib/constants.ts`（`E2E_CALL_HIDDEN_WRITE`、`E2E_CALL_UNSHOWABLE_WRITE`）；前端程式不動。修訂（wsl-exec）：`tools/terminal.py`（WSL 加 `--exec`）、測試 `tests/unit/test_terminal_wsl_exec_security.py`（新）

## 背景

ADR-0345 的已知限制「bash 指令的假註解」：卡片只把換行類字元轉成 `⏎`，其他看不見的字照原樣送到畫面。本機實測（12/05，只跑 `echo`；Git Bash、PowerShell 7，審查員另以 powershell.exe 5.1 實測一致）：

- `echo ok<X># note; echo EXECUTED`：X 是 FF、VT、單獨的 CR、NEL、U+2028、NBSP 時 bash 印出 `EXECUTED`（井號不是註解），PowerShell 不印；X 是空白加 U+200B、空白加 U+0300、U+2800、U+1D159、U+037E、全形逗號、希伯來字母時兩邊都印。tab、空白兩邊都不印。
- 行尾反斜線後藏一個空白（或 U+FE0F、U+2800）：bash 把下一行當成另一條指令；PowerShell 的反引號同理，反引號接 CRLF 則是正常續行。
- Python 只把單獨的 CR 當換行；pip 讀 requirements 用 `str.splitlines()`（pip 26.2 `req_file.py:168`）。
- 右到左的字（雙向類別 R、AL、AN）會被畫面重排，例如 `rm -rf <U+05D0> * #<U+05D1>`（兩個希伯來字母）依雙向演算法會畫成像 `rm -rf <U+05D1># * <U+05D0>`（推算，未在瀏覽器畫出；本決定不依賴它是否真的發生）。

執行端不只一種（終端依 `env` 用 bash、PowerShell 或 WSL；MCP 的 `command` 不知道），卡片不能只照其中一種畫。

## 決定

1. **卡上畫成記號的字**（`card_text.render`）：寫成 `⟨U+XXXX⟩`（大寫十六進位、至少 4 位）。不用 `\u200b` 這種跳脫碼：指令裡反斜線是語法，跳脫碼和真的指令文字分不出來。畫成記號的有：
   - 看不見的字：`hidden_text.is_hidden_character(…, ignorable=True)`（Cc、Cf、Co、Cs、Cn、Zl、Zp 與預設可忽略的字；tab、LF 除外）；
   - ASCII 空白以外的 Zs（不換行空白、全形空白等）與畫成空白的字 `BLANK_LOOKING`（U+2800、U+1D159，以及設計上就是空白的埃及象形文字 U+13441、U+13442；不求窮盡，測試把名稱含 BLANK、FILLER、SPACE 的「看得見的字」和審過的清單比對）；
   - 沒有可見底字的附加符號（M*）：在開頭、空白／tab／LF 之後、或接在被標記的字之後；表情符號選擇符 U+FE0E、U+FE0F 前一字不是 So 時也標；
   - 雙向類別 R、AL、AN 的字（希伯來、阿拉伯字母與阿拉伯數字）：卡上沒有會被瀏覽器重排的字；
   - Unicode 認定等同 ASCII 的字：NFKC 後是 `#`（U+FF03、U+FE5F），或 NFC 後就是 ASCII（U+037E 希臘問號、U+1FEF、U+212A）。全形標點不標；
   - 卡片自己的記號 `⟨`（U+27E8）、`⏎`（U+23CE）與長得像 `⏎` 的箭頭（U+21B5、U+2B90、U+21B2、U+2936）：模型打不出真的記號；
   - 參數名稱另外把空白與 tab 也畫成記號（前端名稱那格會摺疊空白；`command` 後面接空白的名稱和 `command` 看得出不同）。`(other fields)` 那個固定鍵不經過這裡。
2. **換行**：只有 LF 換行。內容欄位（`command` 與 `APPROVAL_FULL_PREVIEW_ARGS`）的 LF 是真的換行，其他欄位畫成 `⏎`。CR 緊接 LF 時畫 `⟨U+000D⟩` 再接該換行。其他換行字（單獨的 CR、VT、FF、FS、GS、RS、NEL、U+2028、U+2029）會被決定 4 拒絕，不會出現在卡上。
3. **截斷**：照畫好的長度算（上限照舊 200 字、8 KB、未隔離卡 64 KiB），切點不切開記號；只讀到上限附近，大檔不卡事件迴圈。截斷記號裡的數字是沒畫出來的**原字數**。
4. **卡片畫不出執行端讀法時不跳卡**（`card_text.problems`，看整段原始值，含卡上截掉的部分）：
   - P1（任何值與參數名稱）：有決定 2 列的各執行端看法不一的換行字。
   - P2（會被執行的欄位）：`#` 的前一字不是值的開頭、LF、空白、tab 或「看得見的字」。被標記的字一律算不是，而且優先；沒被標記的附加符號往前找底字。
   - P3（會被執行的欄位）：LF 前面往前跳過至少一個「不是看得見的字」後碰到 ASCII `\` 或反引號（續行被打斷）；或緊接 LF（或跳過之後）是 NFKC／NFC 等於 `\`、反引號的非 ASCII 字。反引號接 CRLF 是 PowerShell 的正常續行，不算。
   - P4（依賴清單，`APPROVAL_DEPENDENCY_ARGS`）：清單裡任何字串（含 dict 的鍵與巢狀的值）有 LF（`requirements.txt` 會多出一行）；清單是字串時同樣看。
   - P5（會被執行的欄位）：任何一行有 PEP 263 編碼宣告，而且不是 UTF-8 的寫法（認不得的也算）。Python 讀檔時照宣告解碼，UTF-7 能把看得見的 `+AAo-` 變成換行：卡上是兩行註解，實際多跑一行。Python 只看前兩行，但指令裡用 heredoc 寫的檔案，宣告可能在任何一行。名字只和固定的 UTF-8 寫法比對（`_UTF8_NAMES`，另外 `utf-8-` 開頭的也算），不查編碼表：查不認得的名字會試著匯入模組，結果還會存進不會清的快取。
   - 「看得見的字」（`plainly_visible`，預設拒絕）：ASCII 0x21–0x7E；或非 ASCII、類別 L*／N*／P*、`render` 不會標、`east_asian_width` 不是 F、不是寬的標點，而且 NFKC 後不含 `;&|()<>#\`、反引號與空白。漢字、假名照樣信任。
   - P2、P3 只看每個 `#` 與 LF 前面那一段（`marked_at` 只往前走到附加符號串的開頭；P1 是正規式），大檔不卡事件迴圈；單字判斷記住最近 4,096 個字，ASCII 可見字直接放行。
5. **會被執行的欄位**（`approval_flow._executed_field`，唯一定義）：任何工具的 `command`（含收進「其他欄位」的）、同一個呼叫有 `command` 時的 `args`（內建 `create_mcp` 與 MCP 常見寫法），以及 `APPROVAL_EXECUTED_ARGS` 列的 `evolution_implement_and_verify`、`write_mcp_implementation` 的 `code` 與 `dependencies`。P2、P3 只用在這裡：其他欄位（要寫進檔案的內容、commit 訊息）這次呼叫不會被當成指令讀，而中文內容裡「；#42」很常見。
6. **走訪**（`_card_problems`）：每個參數名稱、每個字串值，以及 list／tuple／set／dict 裡的每個字串葉值與 dict 鍵；迭代不遞迴；層數超過 64 或節點超過 200,000（數字等也算節點）就是「參數太大或太深」，同樣不跳卡；一個參數裡的字串合計超過 4,000,000 字也一樣（模型一次輸出不到這麼多）。
7. **流程**：`await_human_approval` 先算預設上限的卡片，有 `unshowable` 就記一筆 warning（工具名與原因，單行，最多 10 條、每條 200 字，不記值），回新 verdict `card_unshowable`，不登記、不推卡、不問人（和佇列滿一樣）。執行器照舊把非 approved 的 verdict 交給 `approval_denied_error`：模型收到 permission_denied、reason `approval_card_unshowable`，說明是固定英文（不回顯參數），列出每一類寫法怎麼改，並要求「要寫進檔案的內容必須照原樣時，停下告訴使用者，不要為了過卡改內容」。`approval_preview_truncated` 改名 `approval_card_incomplete`（截斷或畫不出來都算），`git_write` 自己的檢查跟著用，拒絕訊息說明兩種原因。互審的驗證指令（`CommandApprover`）：畫面上那一步同樣是 `approval_card_unshowable`；`request_review` 回給模型的 reason 也是 `approval_card_unshowable`（`evidence.CARD_UNSHOWABLE_COMMAND` → `review_loop._HUMAN_GATE`），建議是告訴使用者驗證指令要改寫，不是「等人回來」；這一輪照樣不送審、不計次數、不上鎖。
8. **前端不改**：`ToolApprovalCard` 照字串原樣顯示；被拒的呼叫沒有卡，走既有的 permission_denied 顯示。前提：參數格的外框由左到右，前端不得加 `dir=auto` 或 `unicode-bidi: plaintext`（12/05 `git grep` 查過 ToukaChat 沒有）。

## 和計畫不同的地方

- `render` 回 `Rendered(text, hidden)`（`cut` 是 `hidden > 0`），不是計畫寫的 `(shown, cut)`：截斷記號要原字數。截斷記號的數字因此從「轉換後多出的字數」改成「沒畫出來的原字數」。
- `_executed_field(key, tool, *, has_command)`：只需要「同一個呼叫有沒有 `command`」，不傳整個參數。
- 「畫不出來」的 log 每條原因截到 200 字（`_UNSHOWABLE_LOG_CHARS`），條數沿用 `_FOLDED_LOG_MAX_NAMES`；計畫寫的是整個沿用 `_FOLDED_LOG_*`，但原因前面已經有截到 40 字的名稱，再截到 40 字會看不出原因。
- `git_write` 的 reason 代碼仍是 `card_truncated`（只改說明文字），避免改動既有的拒絕代碼。
- 計畫說執行器與 `CommandApprover` 不用改；實際上互審那條路在 `evidence` 把 `card_unshowable` 歸成「沒等到人」，模型會被叫去「等人回來再試」。最後審查（一般 MEDIUM、對抗式 LOW）之後加了 `CARD_UNSHOWABLE_COMMAND` 與對應的原因和建議。
- 最後審查之後補的：P2、P3 改成只看附近（`marked_at`，計畫本來就這樣寫，初版整段算）；依賴清單的 P4 看所有字串，含 dict 的鍵（對抗式 M2：`write_mcp_implementation` 沒有參數合約，dict 的鍵會被接成 `requirements.txt`）；埃及象形文字的空白字加進 `BLANK_LOOKING`，決定 1 原本寫的「P2、P3 不靠它」不成立（對抗式 M1）；新增 P5 編碼宣告（對抗式 L4，計畫沒有；第 2 輪對抗式 N1：初版用 `codecs.lookup` 查名字，模型可以用大量不同的名字卡住事件迴圈、讓快取一直變大，改成只比對寫法，並改成每一行都看，含 heredoc）；字串合計上限、單字判斷快取與 ASCII 直接放行（對抗式 L1）；依賴清單的 P4 改用自己的常數 `APPROVAL_DEPENDENCY_ARGS`，不再掛在決定顯示長度的長清單上；換行字只留 `AMBIGUOUS_BREAKS` 一份，正規式由它產生（一般 LOW）。

## 已知限制

- 字都看得見、但不懂 shell 會讀錯的寫法：`ok#note`、`ok\ # note`、打出來的 `\n`、引號、heredoc。
- 只是長得像、但 Unicode 不認定相同的字（♯、⧵、ˋ、ǀ、।、⁏、彎引號）照原樣顯示；全形標點不標（P2 只在會被執行的欄位擋它們緊貼 `#`）。
- 長行自動折行剛好讓 `#` 落在下一行開頭、疊很多層的附加符號：之後的畫面工作。
- MCP 工具裡 `command`、`args` 以外的欄位如果被當成指令執行，P2、P3 不套用（仍有記號與 P1）。
- 其他需要人核准的畫面沒有處理：演化部署視窗的程式碼（EvolutionModal）、舊終端通道（`bash_approval_request`）、技能安裝視窗。這次只處理聊天裡的工具審批卡。〔2026-12-05 由 [ADR-0347](0347-approval-windows-hidden-characters.md) 處理〕
- Auto 審查員與 hook 仍拿原始參數，同樣的手法可能騙過審查員（人會在卡上看到記號，審查員不會）。
- list／dict 值照舊寫成 Python 的 `repr`：不可印的字在 repr 裡已經是 `\x0c`、`\u200b` 這種跳脫碼，可印但看不見的字才會變記號，兩種寫法並存。
- 會多出記號的正常內容：組合型 emoji 中間的連接字（U+200D）、接在一般文字後的變體符號（例如 ℹ、‼ 後面接 U+FE0F，鍵帽數字是 `1` 加 U+FE0F、U+20E3）、全形空白、希伯來文與阿拉伯文整段變成碼位。
- 會被拒、要模型改寫的正常寫法：指令或程式裡中文標點或全形英數緊貼 `#`（例如用終端下 `git commit -m "修正（#42）"`）、emoji 或全形空白緊貼 `#`、行尾 `\` 或反引號後面多了空白；Windows 原生模式下 `\` 接 CRLF 的指令；任何參數（含要寫進檔案的內容）裡有換頁字元、單獨的 CR、U+2028。
- 記號會把字數撐大，截斷提早：右到左的字或組合型 emoji 很多時，一般欄位約 26 個字、`git_write` 的訊息約 1,000 字就截斷或被拒（以前是 200、8,192）；截斷的連帶影響照舊（MCP 不帶 `human_approved`、IDE 會再問一次，未隔離卡不能核准）。〔2026-12-05 更正：「IDE 會再問一次」目前不會發生。Touka 只轉送 `openDiff`／`closeDiff` 給 ToukaIDE，IDE 的確認視窗從 Touka 叫不到（ADR-0246 已知限制）；轉送做好之後怎麼做見 [ADR-0347](0347-approval-windows-hidden-characters.md)「不做」第 1 條。〕
- `code` 欄位裡 `\` 接 CRLF 的 Python 續行會被拒（P3 不分執行端，Windows 原生模式下的 shell 指令也一樣）。
- 長得像記號括號的字（〈、‹、❬）與其他像 `⏎` 的箭頭（⮠、↩、⮑、↳）不標：中文內容常用〈〉，而冒充的記號只會多顯示看得見的字，藏不了東西。
- 編碼宣告只看會被執行的欄位裡照字面寫出來的行（含 heredoc）；先用寫檔工具寫一個 `.py` 之後再執行，或用 `printf`、`echo -e` 的跳脫碼產生檔案，都不在這次範圍。
- 編碼宣告會誤擋：任何會被執行的欄位（指令、Python 程式）裡，註解行只要出現 `coding:`、`coding=`（含 `decoding:`、`encoding=` 這類寫法，例如 `# decoding: base64`、`# fix encoding: big5`），後面又不是 UTF-8 的寫法，就不跳卡。Python 自己在前兩行也認這些寫法；第 3 行以後是為了 heredoc 才看，寧可多擋。
- 最壞情況下檢查是線性變慢：大量 `#` 或非 ASCII 字，每百萬字約 1 秒；一個參數的字串合計 4,000,000 字以上直接不跳卡；這個上限每個參數各算，未隔離時同一次呼叫會算兩遍。
- 範圍外、這次沒碰：Auto 審查員的理由（`review_reason`）原樣上卡〔2026-12-05 由 [ADR-0347](0347-approval-windows-hidden-characters.md) 處理，hook 的理由一併〕。（原本這裡還列了「終端在 WSL 沒加 `--exec`」，2026-12-05 已實測並修正，見「修訂」。）
- 右到左重排、全形標點留白、埃及象形文字空白的畫面效果是依 Unicode 規則推算，未在瀏覽器實際畫出。

## 修訂（2026-12-05，wsl-exec）

1. **問題**：本決定假設終端在 WSL 用 bash 讀一次指令，但 `terminal.py` 原本是 `wsl --cd <路徑> bash -c <指令>`。沒加 `--exec` 時，wsl.exe 把剩下的整段命令列原樣交給發行版預設使用者的預設 shell，等於 `$SHELL -c`，指令被讀兩次。Python 用 `list2cmdline` 加的雙引號被外層 shell 當成 shell 的雙引號，沒有空白的指令則完全不加引號。依據（2026-12-05 查證）：`wsl --help` 說 `--exec` 是「不使用預設的 Linux 殼層」執行，`--` 仍經預設 shell；Microsoft 開源的 WSL 原始碼 `src/windows/common/WslClient.cpp` 的 `WslMain`（master `b2145a3f`）註解與程式寫明「非 exec 模式經 `$SHELL -c commandLine`」，exec 模式則用 `CommandLineToArgvW` 拆參數；Microsoft Learn〈Working across file systems〉說命令列原封不動轉給 WSL。
2. **實測**（WSL 3.0.5.0；唯一的發行版是 docker-desktop，預設 shell `/bin/sh`、沒有 bash，所以內層用 `sh -c` 示範同一個機制；只跑 echo、printf 與 `:`；不載入專案程式）：現行寫法下，`echo '$HOME'` 印出 `/root`；單引號裡的 `$(…)`、反引號被執行；`: <<'EOF'` 內文裡的 `$(…)` 被執行；`echo "price \$5"` 印出 `price `；單引號裡的 `c\\d` 變成 `c\d`；沒有空白的 `echo${IFS}'$HOME'` 印出空行。發行版沒有 bash 時，外層 sh 先執行子指令才報 `bash: not found`。加 `--exec` 後，每例都和單一 shell 的讀法相同，`--cd` 照樣生效；`wsl --exec printf %s <字串>` 用 18 種字串（引號、成串反斜線、tab、LF、`$`、反引號、`#`、中文、全形空白、emoji、空字串）往返，位元組全部相同。
3. **影響**：只有在 Windows 原生模式（沒用 Docker）下，某條指令帶 `env="wsl"` 時才會碰到。這條路一定是未隔離執行，要人按過核准，所以不會沒人按就執行；但看卡的人照 bash 讀法以為是文字的部分會被執行，要寫進檔案的內容會被改掉。底線方面，F1–F7 看整段原文、不受影響；F8 先拿掉引號 heredoc 的內文（單一 bash 下那是資料）再判斷，所以內文裡改 git 紀錄的指令（`git reset --hard` 這類）F8 照設計不擋，現行 WSL 卻會執行，卡上就少了「只有人能核准」的標示。
4. **決定**：改成 `wsl --cd <路徑> --exec bash -c <指令>`，`--cd` 一定放在 `--exec` 前面（`--exec` 之後 wsl.exe 不再解析選項）。`--shell-type none` 效果相同；`--` 沒有用。底線不用改：只剩 bash 讀一次，F8 的讀法就和實際執行一致。
5. **行為變化**：WSL 指令的引號與跳脫和一般 bash 相同；發行版沒有 bash 時錯誤訊息從 `bash: not found`（127）變成 WSL 的 `execvpe(bash) failed`（1）；Linux 那邊少一層 shell 行程，預設 shell 的啟動檔（zsh 的 `.zshenv`）不再介入。Docker／Linux（`/bin/bash -c`）與 PowerShell 模式不變。相容性：官方版本紀錄（Microsoft Learn〈Release Notes for WSL〉）中 `--exec` 是 Build 17666／17763（1809）加入，`--cd` 是 Build 21286 加入，能用 `--cd` 的 WSL 一定有 `--exec`。
6. **驗證**：`tests/unit/test_terminal_wsl_exec_security.py`：六種多讀一次就會變的寫法，整串比對 WSL 分支的啟動參數，並確認工作目錄只靠 `--cd`。spawn 用替身、隔離 runner 用 conftest 的替身，Linux CI 也能跑。改壞驗證四項（拿掉 `--exec`、換成 `--`、放到 `--cd` 前面、放到 `bash` 後面）都會變紅，先跑沒改壞的綠基準。
7. **範圍外**：WSL 用的是預設發行版，可能是 Docker Desktop 內部的 docker-desktop（root、在 Docker 的虛擬機裡），這次不擋，記在 proxy 交班的待排小項。

## 驗證

- 單元測試 `tests/unit/test_approval_card_text_security.py`：每類標記各一例、附加符號與選擇符、全形標點與長得像的字不標（釘住現況）、記號冒充、參數名稱、換行與 CRLF、截斷不切開記號；P1～P5 判定表每一格；名稱含 BLANK、FILLER、SPACE 的「看得見的字」和審過的清單一致；性質測試（所有 Zs、Zl、Zp、Cc、Cf、可忽略的字、`BLANK_LOOKING`、雙向類別 R／AL／AN 在 `render` 裡不是被標記就是空白／tab／LF；BMP 與幾個補充平面裡所有不是「看得見的字」的字緊貼 `#` 都被 P2 擋、放在 `\` 與 LF 之間都被 P3 擋）；`card_arguments` 走訪（收起的 `command`、`create_mcp` 的 `args`、卡上截掉之後的部分、參數名稱、巢狀 dict 鍵與 list、太深太大）、依賴清單寫成 dict 或巢狀、字串合計超過上限，與不誤擋（一般欄位的「；#42」、400 項依賴、1,000 個路徑、5 萬個數字）；P2、P3 只讀井號與換行附近；`await_human_approval` 不登記、不推卡；執行器（`execute_command` 的三種假註解、`create_mcp` 的 `args`）與 `CommandApprover` 回 `approval_card_unshowable`；`test_review_awaiting_human_security.py`：互審驗證指令畫不出來時 `request_review` 回 `approval_card_unshowable`、建議告訴使用者，不送審、不計次數、不上鎖。
- 改壞驗證：57 項（每條規則拿掉或放寬一處），全部有測試變紅；先跑沒改壞的綠基準。
- 既有測試：`test_approval_card_fields_security.py` 的換行規則照新規則改；`test_tool_approval_exits.py`、`test_hook_tool_events_security.py` 加 `card_unshowable` 出口。
- 實際驗證 `ToukaChat/e2e-real/approval-card-hidden-chars.spec.ts`：路徑夾著 NBSP、U+200B、U+202E 時，按任何按鈕之前卡上是三個記號、整頁文字裡沒有原字元，重新整理後照樣；路徑夾著 FF 時不跳卡、沒寫檔、模型收到 `approval_card_unshowable`、步驟展開看得到說明。

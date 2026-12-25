# ADR-0347：其他核准畫面也照實畫看不見的字

- 狀態：✅ 已實作（approval-windows-text；延伸 ADR-0346 到聊天工具審批卡以外、仍要人核准的地方；「不做」第 1 條 ToukaIDE 視窗 2026-12-05 更正並定下之後的做法）
- 日期：2026-12-05
- 決策者：維護者（12/05 核准一頁計畫 v2.2，最後審查用一位一般審查員）。計畫經 DEV-A 三輪
- 相關：[ADR-0346](0346-approval-card-hidden-characters.md)（`card_text`：卡上怎麼畫、哪些寫法畫不了）、[ADR-0148](0148-skill-advertising-rbac-and-install-approval.md)（技能安裝自帶視窗）、[ADR-0149](0149-evolution-deploy-approval-wiring.md)（演化部署自帶視窗）、[ADR-0143](0143-hitl-unification.md)（聊天審批 broker；舊終端通道）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（Auto 審查員轉人的理由）、[ADR-0292](0292-hooks.md)（hook 要人確認的理由）
- 影響範圍：新 `ToukaProxy/src/utils/approval_window.py`；`utils/tool_events.py`（理由）；`tools/builtin/evolution.py`（演化部署視窗）；`tools/builtin/system.py`（技能安裝視窗）；`tools/terminal.py`（舊終端通道）；測試與 e2e-real 各一檔；前端不動

## 背景

ADR-0346 讓聊天裡的工具審批卡把看不見的字畫成 `⟨U+XXXX⟩`，畫不出執行端讀法的呼叫不跳卡。它的已知限制列了另外幾處仍把模型或設定檔的文字原樣送到畫面：

- 審批卡上 Auto 審查員轉人的理由（`review_reason`，模型輸出）與 hook 要人確認的理由（`hook_reason`，hook 程式的輸出）；
- 演化部署視窗（`skill_creation_approval_request`，模型寫的 `server.py`）；
- 技能安裝視窗（`skill_install_approval_request`，來自使用者自己放的 `skill_market.json`）；
- 舊終端通道（`bash_approval_request`，送給訂閱 `/terminal/stream` 的外部程式）。

三種視窗都經 `routers/terminal.request_approval`，payload 同時存進 `terminal_history`。

## 決定

1. **在後端畫，前端不改**。`card_text` 是唯一來源，用 Python `unicodedata`（venv 3.12＝Unicode 15）；前端的 `visible_text.ts` 沒有雙向、NFKC、附加符號的規則，另寫一份會變成兩套規則、Unicode 版本也不同。前提：EvolutionModal 與卡上理由那格的外框由左到右，不得加 `dir=auto` 或 `unicode-bidi: plaintext`。
2. **新純函式模組 `utils/approval_window.py`**（禁令 18），各工具決定自己的欄位是哪一種：
   - `shown(value, *, multiline=False, name=False)`：只顯示的值。字串照 `card_text.render` 畫（`limit=None`，不截斷：這些畫面核准的就是整份）；字串清單逐項畫；其他型別原樣。
   - `value_problems(value, *, executed)`：字串或字串清單逐項 `card_text.problems`，清單項前面加索引，不是字串的項不管（型別由呼叫端檢查）。
   - `file_text(source)`：**只給由 CPython 讀的 Python 原始碼檔**，照 Python 讀檔：去掉檔頭一個 U+FEFF，CRLF 換成 LF，剩下的單獨 CR 也換成 LF。12/05 本機實測（venv 3.12.13 與 3.14.8）：位元組寫成檔案後執行，`\`＋LF／CRLF／CR 都是續行、`# note`＋單獨 CR＋`print(...)` 會執行 print、`\r\r\n` 是兩個換行，結果都和 `file_text` 之後再 `compile` 相同；單元測試另以 `io.TextIOWrapper(newline=None)` 逐一對照。其他讀法不同（pip 讀 `requirements.txt` 用 `splitlines`；聊天卡的欄位不只一種讀法，所以維持 ADR-0346 較嚴的規則），不能拿這條換行規則去用。
   - `file_problems(source)`：`value_problems(file_text(source), executed=True)`，另外有 U+0000 就算一條：Python 原始碼不可能含 NUL（整個檔不會執行，不會誤擋）；`.py` 裡放位元組碼時 CPython 會直接執行，marshal 資料一定有零位元組。
   - `usable_as_key(text)`：畫成名稱格（`name=True`）後和原字串相同，也就是沒有空白、tab、換行或任何會被標的字。
3. **審批卡上的理由**（`utils/tool_events.tool_approval_request_event`）：`review_reason`、`hook_reason` 有值時存 `shown(…, multiline=True)`，換行照留；`None` 照舊不帶，空字串照舊是空字串（前端據此顯示「hook 要人確認」）。所有審批卡事件（含互審驗證指令 `CommandApprover`）都經這個 builder。理由不會被執行，只畫、不拒絕。給模型的 `escalation_note` 不變。
4. **演化部署視窗**（`tools/builtin/evolution.request_mcp_creation`）：`server.py` 的內容先 `file_problems`（在執行緒裡算），有問題就不呼叫 `request_approval`、不部署，回 permission_denied、reason `approval_card_unshowable`，說明是部署專用的固定英文（要改的是程式：用 `evolution_implement_and_verify` 改寫；程式必須照原樣時停下告訴使用者）。沒問題時 `source_code` 送 `shown(file_text(…), multiline=True)`，`name`、`description` 與位置參數 `command`（`Create Capability: …`）用 `shown`。核准綁定的 digest 照舊算原始位元組。
5. **技能安裝視窗**（`tools/builtin/system.request_skill_install`）：先把讀市場、找項目、已安裝早退搬進 `_market_skill`（原本複雜度 15）。`command` 必須是字串、`args` 與 `env_requirements` 必須是字串清單（`env_requirements` 沒寫或寫 `null` 都當成不用填，和改動前一樣）；`command`、`args` 是會被執行的欄位（`value_problems(executed=True)`）；每個環境變數名稱要 `usable_as_key`（前端用它當回傳 `env_vars` 的鍵，也直接寫進 `mcp_config["env"]`，不能送記號版）。有問題就不跳視窗，回 permission_denied、reason `approval_card_unshowable`，說明請使用者修正 `skill_market.json`（模型改不了）。沒問題時 `name`、`description`、`permissions`、`skill_id` 用 `shown`，`command` 與 `args` 每項用名稱畫法（空白、tab 也畫成記號：前端用空白把它們接成一行，畫面上的空白只會是分界），`env_requirements` 原樣；位置參數 `command`（`Install Skill: …`，逾時事件 `bash_approval_timeout` 會送它）用畫好的名稱。核准後寫進設定的仍是市場的原值。
6. **舊終端通道**（`tools/terminal.execute_command` 的遺留分支）：在「未隔離」與「沒有訂閱者」兩個既有檢查之後、建 pending 紀錄之前，`value_problems(command, executed=True)` 有結果就回 `approval_denied_error("execute_command", card_unshowable)`（就是一個指令參數，聊天卡的說明適用）。沒問題時 `_approve_then_execute` 把 `shown(command, multiline=True)` 交給 `request_approval` 當顯示用的 `command`（送給訂閱者、存進 `terminal_history`），核准後執行的仍是原字串。
7. **共用的拒絕**：`approval_flow.window_unshowable(name, reasons, *, detail=None)` 記一筆（名稱與原因，單行有上限，不記值）並回 `approval_denied_error(name, card_unshowable, detail=…)`；`approval_denied_error` 多一個可選的 `detail` 換掉預設說明。三處的 reason 都是 `approval_card_unshowable`。`evolution_implement_and_verify(submit_for_deploy=True)` 照舊把部署的回傳以文字接進結果：外層還要帶建置與驗證的結果給模型，整體不是 permission_denied 是刻意的。
8. **「只有 YOLO 會在部署這一步第一次被擋」的推論**：預設設定下，Manual 與 Auto 的實作卡已用同樣的 P1～P5 檢查原始的 `code`（ADR-0346 `APPROVAL_EXECUTED_ARGS`；`evolution_implement_and_verify`、`write_mcp_implementation` 是底線 F5）。記 C＝原始 `code`、D＝寫檔後經 `file_text` 的結果，兩者只差在部分 CR 或 CRLF 變成 LF（Windows 文字模式寫檔把 LF 寫成 CRLF），以及檔頭一個 U+FEFF：實作卡只把它畫成記號（後面接 `#` 時才擋），D 把它去掉，比較寬鬆。P1：D 的換行字都在 C 裡。P2：井號前一字只會從 CR 變成 LF（可信），D 較寬鬆。P3：D 的每一行都落在 C 的往回掃描範圍內；C 那行結尾是 CRLF 時 C 多跳過一個 CR、照樣判斷斷掉，是單獨 CR 時 C 的 P1 擋。P5：D 的每一行都從 LF 或 C 的單獨 CR 之後開始（後者 C 的 P1 擋）。NUL：實作卡只畫成記號、不擋（寫檔後不會新增），但 Python 讀不了含 NUL 的原始碼，驗證就失敗，`submit_for_deploy` 走不到部署；只有直接呼叫舊名稱 `request_mcp_creation` 的部署會在這一步第一次被擋。所以部署才第一次被擋的，只有實作那一步沒有審批卡時（YOLO；在 YOLO 實作、切回其他模式才部署；使用者在 `auth_policies.json` 把演化工具改成 safe），或中間有別的途徑改了 `server.py`。

## 和計畫不同的地方

- 實際驗證的技能市場檔由測試行程直接寫進沙盒 config、測試結束刪掉（`lib/control.ts` 的 `writeSandboxConfig`）；計畫原本寫交給 `serve_real_backend.py` 放。
- DEV-B 審查後補：部署視窗的畫字（`_deploy_window`）原本只有檢查放進執行緒，畫字仍在事件迴圈裡跑；照計畫改成兩者都在執行緒裡算，並加測試釘住。

- 計畫的技能安裝測試把「`command` 裡有 U+200B」列為拒絕；照 ADR-0346 的規則，只有看不見的字（沒有假註解、續行、換行字）是畫成記號、照常跳出，聊天卡也是這樣。實作照規則：畫成記號（測試改成驗記號），拒絕的例子改成 `command` 裡有 `，#`。
- 計畫寫各處各自回固定說明；實作把「記一筆、回拒絕」收成 `approval_flow.window_unshowable`，`approval_denied_error` 多一個 `detail`，三處共用同一個結構化錯誤與 reason。

## 不做（已知限制）

- ToukaIDE 自己跳出的核准視窗（Touka 的卡被截斷、沒帶 `human_approved` 時 IDE 會再問一次）：要另寫一份 IDE 用的規則，或由 Touka 經 `_meta` 帶畫好的字，之後另開。
  〔2026-12-05 更正並定下做法（維護者核准 ide-approval-text 一頁計畫的甲：現在只改文件，跟轉送 IDE 工具一起做）〕IDE 自己的三個畫面（終端指令與 git commit 的確認視窗、寫檔的通知與差異分頁標題）都照參數原字顯示，IDE 沒有畫記號。但上面那句「IDE 會再問一次」目前不會發生：Touka 只轉送 `openDiff`／`closeDiff` 給 ToukaIDE，IDE 沒實作這兩個，終端、寫檔、git commit 從 Touka 叫不到（[ADR-0246](0246-model-layer-stage-2b-2c.md) 已知限制）。等 Touka 轉送 IDE 工具之後，沒有合法「由人核准」記號的呼叫在 IDE 的 Manual 模式都會跳視窗，例如：Auto 審查員放行、Touka 在 YOLO、使用者在 `auth_policies.json` 的 `tool_risk` 把 ToukaUI 工具標低（read_only 三種模式都不跳卡、safe 在 Auto 不跳卡）、卡被截斷，以及兩邊時鐘差太多讓記號被當成過期；前三種情況下 IDE 視窗是人唯一看到的畫面。所以轉送 IDE 工具的那份工作要一起做下面這些，實作前細節另給維護者核准：
  1. **Touka 畫、IDE 只顯示**，規則只留 `card_text` 一份。不在 IDE 另寫：JavaScript 正規式沒有 `Bidi_Class`、`East_Asian_Width`（12/05 以 Node 24.22.3、26.11.1 與 VS Code 1.144.0 內建的 Node 24.22.1 實測），要另產字元表；IDE 的 Unicode 版本跟著 VS Code 走（實測三者都是 17.0，Touka 是 15.0），兩套規則會漂移。理由同決定 1。
  2. Touka 在 `call_ide_tool`（`ProtocolManager` 轉送 IDE 工具走這裡；`tools/editor.py` 的舊 `ide_open_diff` 另外直連、只送 `openDiff`）對每個呼叫、不分模式帶 `_meta["touka.dev/display"]`：要顯示的欄位（`execute_terminal.command` 多行、會被執行；`git_commit.message` 多行；`write_file.file_path` 單行；名單只有一份常數，另寫和 IDE 對照的測試）用 `approval_window.shown` 畫、`value_problems` 判斷。欄位不是字串、畫好後超過上限（例如沿用卡片的 8 KB），或有任何問題時，標成畫不出來。
  3. IDE 把 `⟨U+XXXX⟩`（`⟨U+` 加 4～6 位大寫十六進位、有效碼位、`⟩`；其他任何 `⟨` 都算對不上）還原成原字、單行欄位的 `⏎` 還原成 LF，結果必須等於要執行的原字串才顯示。`⟨`、`⏎` 本身一定被畫成記號（`card_text.CARD_MARK_LOOKALIKES`），還原沒有歧義，不需要字元表。這保證畫面上的就是要執行的；該標的字有沒有標由 `card_text` 負責。不用參數雜湊（避開兩邊 canonical JSON 不同，例如 Python `1.0` 對 JS `1`），也不加 MAC：`_meta` 只有拿到 bearer 的一方送得進來，拿得到 bearer 的程式本來就能自己算核准記號；畫好的字不是授權，重放只會顯示同樣的字。
  4. IDE 要跳視窗時，沒帶、還原對不上、太長（IDE 端也查同一個上限，多一層；上限值和欄位名單放進同一個對照測試）或標成畫不出來，就拒絕（不跳視窗、也不執行），回固定說明；人按允許之後執行的仍是原參數。YOLO 與合法核准記號照舊不問人、直接執行，和這一條無關。影響：Manual 模式下，Touka 以外的程式要跳視窗的呼叫都會被拒；要不要留「純 ASCII 可見字照原樣顯示」的退路，實作時再決定。
  5. 更新與撤回：先更新 Touka 再重裝擴充；只撤 Touka 這半邊、留著 IDE 那半邊，IDE 在 Manual 模式下要跳視窗的呼叫會全部被拒。
  6. 要一起做：暫存檔名改成固定名稱或只留安全的副檔名（現在叫 `<主檔名>.touka-diff<副檔名>`，差異分頁右邊會帶出原檔名）。仍有的限制：檔案內容的差異分頁由 VS Code 自己顯示；差異分頁左邊原檔的路徑列與分頁提示仍是原始路徑。
- 審批卡上「小幫手掃描到的清單」（`preview.text`）：要和小幫手自己視窗上的清單一致才能對照，要一起改，之後另開。
- MCP 伺服器的表單（`mcp_interaction_request` 的 `message`、`schema`）：內容來自 MCP 伺服器，欄位名稱會被當成鍵，要另外設計；`ask_user` 的問題是使用者回答，不是核准執行。
- 不關掉舊終端通道（產品決定）；它的 `bash_start`、`bash_result` 通知與 `/terminal/history` 裡其他事件的指令照舊（不是核准畫面，Touka 也沒有畫面顯示它們）。
- Auto 審查員自己仍看原始參數（ADR-0346 已列）；舊對話裡已存下的理由照舊；展開工具步驟時看到的、給模型的說明（含審查員理由）照舊是原字。
- 演化部署視窗不顯示依賴清單：Manual、Auto 在前一步的審批卡上看過，YOLO 沒有任何畫面顯示（照舊）。〔2026-12-25 由 [ADR-0275](0275-mcp-server-and-creation-trial-isolation.md) 文末修訂：視窗列出整份清單，畫不出 pip 讀法時照本 ADR 不跳視窗。〕
- 技能安裝視窗的空字串參數看不見（前端用空白接成一行）。
- 部署視窗的換行規則只適用於由 CPython 讀的 `server.py`；Linux 上未實跑（CPython 用二進位讀原始碼、換行由它自己的 tokenizer 處理，應該一樣；性質測試在 Linux CI 跑）。
- 設定頁的「從目錄安裝」「輸入網址安裝」（`SkillInstallModal`）是使用者自己發起的動作，不是核准模型的要求。

## 驗證

- 單元測試 `tests/unit/test_approval_windows_text_security.py`：`approval_window` 的畫字、會被執行的值、`file_text`（和標準函式庫的通用換行逐一對照）、`file_problems`（含 NUL、BOM、第 2 行以單獨 CR 隔開的編碼宣告）、`usable_as_key`；理由（builder 與經 `await_human_approval` 送出的卡）；演化部署（記號、五種拒絕、CRLF 與 `\r\r\n` 與單獨 CR 照 Python 換行、digest 仍綁原始位元組）；技能安裝（記號、名稱畫法、十一種拒絕含型別、核准後寫的是原值、送到聊天與 `terminal_history` 的是畫好的）；舊終端（三種拒絕不建紀錄、不呼叫審批、不執行；顯示畫好的、執行原字串；訂閱者與歷史拿到畫好的；沒有訂閱者照舊 `ui_unavailable`）。每條測試結束還原沙盒 config 的共用檔，隨機順序不影響結果。
- 實際驗證 `ToukaChat/e2e-real/approval-windows-hidden-chars.spec.ts`：Auto 審查員轉人的理由在卡上是記號、整頁沒有原字元、重新整理後照樣；技能安裝視窗上名稱與參數的記號、參數裡的空白畫成記號，用 API 拒絕收掉、絕不按核准；參數夾著換頁字元時不跳視窗、模型收到 `approval_card_unshowable`。演化部署視窗在 `evolution-deploy-window.spec.ts` 測（真的建環境與試跑），那裡沒有隱藏字元；部署視窗的隱藏字元靠單元測試（同一個視窗元件）。
- 改壞驗證（先跑沒改壞的綠基準、同環境）：34 項各改一處，每項都有上面的單元測試變紅。改的是：理由不畫（兩種各一）；`shown` 截斷；`usable_as_key` 不看空白、不看 LF；`file_text` 不換 CRLF、只換 CRLF、不去 BOM、去掉所有 U+FEFF；`file_problems` 不看 NUL；演化部署不檢查、只檢查前 200 字、`source_code` 單行畫、不照 Python 讀法、name／description／位置參數沒畫（各一）、拒絕不帶說明；技能安裝 `command`／`args` 不檢查、型別不檢查、env 名稱與型別不檢查、`command`／`args` 不用名稱畫法、送原值、位置參數沒畫、拒絕不帶說明；舊終端不檢查、檢查放到建紀錄之後、顯示原字串、執行畫好的字串；`window_unshowable` 不帶說明。第一次跑時「只檢查前 200 字」沒有測試變紅，補了問題在 2,000 行之後的兩個案例（換頁字元、NUL）才抓到。DEV-B 修正後另加 3 項（舊終端的檢查移到未隔離之前、部署視窗畫字不放執行緒、`env_requirements: null` 當成畫不出來），共 37 項都有測試變紅。

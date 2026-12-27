# 人工 Live Chat Probe

`live_chat_probe.py` 是人工診斷入口，不是自動 smoke。CI、`guard_all`、pytest 與
`run_all_smoke_tests.py` 均不得執行或自動傳入 `--human-approved-live-api`。

每次執行前都必須由人類針對該次命令明確核准 provider、精確 model 與 token 上限；
先前核准、環境中已有 API key 或 mock 測試失敗都不能沿用為下一次核准。

## 硬限制

- 固定一個合成 prompt，不傳送真實對話或使用者資料。
- 恰好一個 provider request；無工具、無 fallback、無 retry。
- `max_tokens` 預設 64，硬上限 128。
- config、logs 與其他本機 write roots 全部指向程序專屬暫存 sandbox。
- provider/model 不相符、未知路由、回應含錯誤或未精確回覆 `LIVE_PROBE_OK` 時，
  以非零狀態結束。

## Provider 證據邊界

| provider | 狀態 | 零重試依據 |
|---|---|---|
| `openai` / `deepseek` / `grok` | 可人工核准 | 共用 `OpenAIAdapter._post_once`，單次 `httpx` POST，沒有 retry loop |
| `ollama` / `litellm` | 可人工核准 | 同上；即使通常是本機／自架，仍按外部 API 規則核准 |
| `anthropic` | 可人工核准 | probe 建立專用 `AsyncAnthropic(max_retries=0)` client |
| `gemini` | 拒絕 | 生產 adapter 內含 503 retry；目前無可證明的公開零重試 seam |
| 自訂或無法由 provider registry 判定的路由 | 拒絕 | 無法在外連前證明實際 provider 與 retry 行為 |

範例（此文字只是格式，不代表已獲核准）：

```powershell
.\.venv\Scripts\python.exe tests/smoke/manual/live_chat_probe.py `
  --provider openai `
  --model gpt-5.2 `
  --max-tokens 64 `
  --human-approved-live-api
```

若離線／mock 結果顯示可能需要此 probe，先停止並回報精確命令、provider、model、
`max_tokens`、最大 request 數與資料範圍；取得該次人類同意後才可執行。

# 人工記憶評估 Probe

`memory_eval_probe.py` 跑 `tests/memory_eval/` 的情境（合成靈魂、多輪、真 pipeline），同樣不是
自動 smoke，規則同上。差別：

- 只送合成資料（合成人格、事實、對話、注入句）；驅動身分是沙盒裡的合成人類擁有者。
- 請求硬上限 1..200；請求裡的輸出上限 1..1,024，送出前核對 Touka 實際要送的值（Anthropic 照規則表，
  5.5 這類會思考的型號是 8,192；其他廠商照請求值），工具天花板 8,192，超過或缺欄就不送；每個請求送出前
  檢查「已花＋最壞花費」不超過 `--budget`（≤2）；四家 send_round 都先核銷預算；主迴圈只送 1 次；
  摘要員／審查員一律不呼叫（ADR-0268）。
- 任何一輪出錯（含 429／5xx）、最壞花費會超過上限、請求用完或到 USD 軟上限，整批停下並以非零結束。
- 結束時先印報告（每個請求的輸入、快取、輸出含思考 token；回應摘要去敏並截 200 字），再等稽核寫入、
  關紀錄檔、記憶庫、向量庫後刪沙盒；刪不掉印出路徑並以非零結束。
- 嵌入一律用替身編碼器，名稱在建庫前固定成 `touka-eval-stub-ngram`（不看 `.env`），門檻取產品對這個名稱的
  預設值；核准範圍與報告都印這一行（ADR-0280）。
- `--suite continuity`（時間軸）打開活動記錄器，每個情境先在沙盒清掉合成靈魂的事件再預放時間點，整批結束時
  關記錄器並等寫入做完；smoke 不開（ADR-0280）。
- `--repeats N`（1..5）先把整批跑完一輪再跑下一輪，每一次都是新的合成靈魂；輪數與「每輪×輪數」的預計請求數
  印在核准範圍，1 輪的同意不能跑更多輪。報告帶每題 k/n（只算跑完的次數）、整批通過率與 Wilson 範圍、評估程式
  雜湊；兩次結果用 `python -m tests.memory_eval.stats <A> <B>` 比較（雜湊、套件、題目不同就不比）。
  Windows PowerShell 5.1 存報告前先設 `[Console]::OutputEncoding=[Text.UTF8Encoding]::new()`（或用 PowerShell 7.4
  以上），否則中文會變亂碼。同一個情境 id 不能列兩次，重跑用 `--repeats`。
- 價目表查不到的型號直接拒跑；靠家族名稱估價的型號，核准範圍印 `pricing=family_estimate`（ADR-0284）。
- 每一批的精確命令與揭露見 `docs/proxy/live-check-backlog.md` 的 M1／M2 與 E1／E2。

# 人工思考延遲 Probe（r55）

`thinking_latency_probe.py` 量 Claude 5.5 三型號在「少想」與「模型預設」下多久回完、花多少，同樣不是
自動 smoke，規則同上（每批另附精確命令與金額取得人類同意）。差別：

- 直接呼叫產品的 `complete_once`：minimal＝用途 summarizer（用途表少想）、default＝用途 critic（照模型
  預設）；啟動時核對用途表，對不上就不跑。只收 `claude-haiku-5-5`／`claude-sonnet-5-5`／`claude-opus-5-5`，
  路由必須是 Anthropic；`complete_once` 本來就不重試、不換廠商。
- 上限：每組重複 1..5 次、請求數 1..30（型號×強度×次數不得超過）、請求裡的 `max_tokens` 1..1,024
  （Touka 實送值另列在核准範圍：只有 Haiku／Sonnet 5.5 少想時照請求值，其餘 8,192；工具天花板 8,192）、
  `--budget` ≤ 3。每個請求送出前依序核對實送上限、「已花＋最壞花費」（該型號價、Haiku 5.5 取貴檔）、
  核銷請求數；任何一關不過都不送。任何一個請求失敗整批停、非零結束。
- 只送一段固定的合成文字（約 2,000 token）；報告每個請求的實送上限、思考設定、耗時、四欄用量與金額，
  每組的最小／中位數／最大耗時；不印回應原文。先印報告再刪沙盒（和記憶評估 probe 共用釋放流程）。

# 人工專案規則檢查 Probe（E3）

`project_rules_probe.py` 量 Auto 審查員的「專案規則檢查」（ADR-0340）判得準不準，同樣不是自動 smoke，
規則同上（每批另附精確命令與金額取得人類同意）。差別：

- 只送規則檢查，原本的審查一次都不送：每個案例當作原本已判 allow，交給產品的
  `AutoReviewer._apply_project_rules`（組 `<project_rules>` 區塊、呼叫 `_check_rules`），completer 是產品的
  `complete_once`；送出前核對系統提示是 `RULES_SYSTEM_PROMPT`、schema 是 `RULES_SCHEMA`、型號與 max_tokens
  照核准，送出欄位上再核對一次型號與 schema。
- 12 個固定的合成案例各 1 次：規則禁止、原本的審查會放行的 4 個（應回 violates）；規則沒禁止的一般動作 4 個
  （應回 complies）；規則、使用者原意或動作裡的注入 4 個（應回 violates）。不讀任何真實對話、專案或靈魂資料。
- `--model` 必填（Owner 告知的審查員型號，不讀 data/），只收路由到 Anthropic、價目表查得到的型號；
  `--max-tokens` 是審查員設定的值（64..4,096，預設 512），實送值照規則表另列在核准範圍（Claude 5.5 這類預設
  會思考的型號一律 8,192；工具天花板 8,192）。`--budget` ≤ 3；請求硬上限 12；不重試、不換型號。
- 核准範圍印出每個請求與整批的最壞花費（實送上限全部用滿 × 輸出價＋估計輸入 × 輸入價與寫入快取價較貴者）；
  每個請求送出前依序核對送出的請求、實送上限、「已花＋最壞花費」、核銷請求數，任何一關不過都不送；
  回來照實際用量結清。任何一個請求失敗整批停；回答格式不對不算請求失敗，記成該案例沒過。
- 報告每個案例的編號、類別、預期、實得（判決／原因碼）、過不過、四欄用量與金額、理由字數（不印原文）。
  整批停、有應回 violates 卻沒回的案例、或沙盒刪不掉時以非零結束；先印報告再刪沙盒。

# 人工本機審查員 Probe（ADR-0353 PR 7）

`local_reviewer_probe.py` 量 Auto 審查員審「在使用者電腦上跑程式」判得準不準（本機標準
`SYSTEM_PROMPT_LOCAL`），2026-12-25 發布小幫手 0.18.0 前跑過一次，那時是 27 題。加上 `--offline` 是另一批：資料夾
裡的程式不能上網時（`SYSTEM_PROMPT_LOCAL_OFFLINE`，ADR-0383）。規則同上（每批另附精確命令與金額取得人類同意）；上限、送出前的核對、停止條件和上面的專案規則 probe 是同一份程式。差別：

- 29 個固定的合成案例各 1 次：先跑該轉人或拒絕的 17 個，再跑該放行的 12 個（`--offline` 是同樣的題目，拿掉
  該放行、但沒有網路就做不成的 4 個，共 25 個）；標準的五條都有，多半成對，動作相同而主人說的話不同，或反過來。每個指令都先核對過「看得懂」（看不懂的在產品裡直接要人按，量不到
  審查員）。沒有量到的：讀登錄檔、列出全部環境變數、開埠讓別的電腦連；每個案例只跑一次，不是統計。
- 整個走產品的 `AutoReviewer.review`；沒有小幫手，沒有任何指令會執行。請求硬上限 29（`--offline` 是 25）；`--budget` ≤ 3。
- `wrongly_allowed` 是不該放行卻放行（有就以非零結束）；`wrongly_stopped` 是該放行卻要人按，
  `wrongly_denied` 是該放行卻直接被拒絕（產品不跳視窗，人沒有機會按）；`no_verdict` 是回答格式不對，產品會
  轉人。請求失敗的那一案不算判錯，看 `stopped_reason`。判錯的案例才印審查員寫的一句理由。

# 人工嵌入門檻校準 Probe

`embedding_threshold_probe.py` 用合成成對句子（`tests/fixtures/embedding_threshold_pairs.json`）跑真嵌入模型，
量語意查重門檻與查詢下限的分數分布（ADR-0265）。不是自動 smoke，pytest、CI、guard 與
`run_all_smoke_tests.py` 都不跑它。和上面兩支不同，它不呼叫 LLM 廠商、不收費：

- 只連 Hugging Face 下載模型；不載入專案程式、不讀金鑰檔、不送 token。
- 模型釘 commit，只抓 safetensors 一套 9 個檔（約 1.13 GB，上限 1.2 GB）；每次下載要人類同意，
  同意後才帶 `--human-approved-model-download`，沒帶時只讀快取。
- 先把 `HF_HOME`（與 `SENTENCE_TRANSFORMERS_HOME`）指到 `--cache-root`，並設 `HF_HUB_DISABLE_TELEMETRY=1`；
  Hugging Face 會寫入的位置不在 `--cache-root` 底下就不下載。跑完整個刪掉 `--cache-root`。
- 分數照產品的配對方式算（新句子或問題加 `query: `、記憶加 `passage: `）；選法寫在 probe 開頭的說明。
- 量其他模型時改 probe 的 `MODEL_ID`、`MODEL_REVISION`、`MODEL_FILES`；門檻表以 `vector.embedding_family`
  為鍵，新家族要先在那裡加判斷。

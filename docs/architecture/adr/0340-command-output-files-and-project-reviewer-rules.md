# ADR-0340：指令輸出存成檔案、審查員看得到專案規則

- 狀態：🟡 部分實作（E2 已實作；E3 在下一個 PR 補上一節）
- 日期：2026-12-01
- 決策者：維護者（總覽板第 136 項「全部照建議」：accept-smalls 一頁計畫第 3 版；E3 第 1、2、3 題都選甲）
- 相關：[ADR-0119](0119-unified-tool-interface-redesign.md)（`execute_command` 非同步審批）、[ADR-0293](0293-agent-folders-no-follow.md)（個人空間的區內方法、不跟隨連結）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（停止）、[ADR-0333](0333-subagent-project-commands.md)（窄開關的子代理、`PARENT_IDENTITY`）、[ADR-0323](0323-group-heartbeat-home-tool-results.md)（給模型的結果截斷）、[ADR-0319](0319-tool-records-carried-into-next-turn.md)（對話存檔每個結果只存前 2,000 字）
- 影響範圍：`ToukaProxy/src/tools/terminal.py`（`save_output`、四條路徑）、`src/utils/command_output_file.py`（新）、`src/services/command_output_store.py`（新）、`src/utils/presence.py`（`is_project_subagent`、`project_subagent_parent`）、`src/services/tool_executor.py`（`_review_identity` 改用 presence）、`src/utils/time_utils.py`（`format_epoch_to_compact_utc`）、`scripts/native_tool_contract_baseline.json`

## 背景

11/30 第 7 項驗收時，靈魂跑完測試要留證據，只能自己把輸出抄進檔案，可能抄錯或省略。Touka 其實拿得到完整輸出，只是沒存下來：給模型的版本超過 4 萬字會截掉中間，畫面上的紀錄每個結果只存前 2,000 字，完整輸出只在記憶體裡。靈魂想自己用 `> 檔案` 存，在 Auto 模式下會變成只有人能核准（導進檔案算動態寫法），所以只好手抄。

## 決定（E2：指令輸出存成檔案）

1. **靈魂說要存才存**：`execute_command` 多一個選填 `save_output`（布林，預設 false）。工具說明寫明「跑測試或需要留證據時一定要設」，也說不要自己用 `>` 導進檔案或手抄。要不要核准照舊只看指令本身。
2. **位置與檔名由 Touka 決定**：固定在個人空間的 `outputs/commands/`，檔名 `<UTC 時間>-<執行編號>.txt`（`20261201T073000Z-ab12cd34.txt`，沒有冒號）；子代理的是 `<UTC 時間>-<執行編號>-sub<子代理代號>.txt`，代號放後面，照檔名排序就是照時間。兩個編號都由伺服器產生，格式不對就不組檔名；模型給的其他參數不影響位置。
3. **內容**：檔頭寫指令（JSON 字串，裡面的換行不會斷開檔頭）、結束碼或「已停止（目前為止的輸出）」、開始與結束時間（台北時間）、輸出位元組數與省略數，接著是 Touka 收到的輸出（`_execute_core` 回給工具的那一份，含逾時訊息與埠提示），換行照原樣，不做轉換。
4. **上限 5 MiB**：超過時保留開頭 1 MiB、結尾 4 MiB（測試結果的摘要通常在最後），切在 UTF-8 字元邊界上，中間註明省略多少位元組。
5. **指紋與結果**：指紋是檔案實際位元組的 sha256。結果附位置（個人空間裡的相對路徑）、大小與 sha256：
   - JSON 結果（例如 `stop_command`、背景指令被停止後的結果）放成 `saved_output` 欄位，排在 `message` 之後、`preview` 之前；不在 JSON 前面接文字，成功判定（`is_tool_success`／`is_tool_error`）與時間尾綴照舊。
   - 文字結果放在第一行（`Full output saved: …`），不用 `Error:`／`❌` 開頭；結束碼的位置（```` ```\n[EXIT_CODE ````）不變，終端自我修復照舊。
   - 兩種都在對話存檔的前 2,000 字裡看得到。沒存時寫原因（`Output not saved: …` 或 `{"not_saved": …}`）。
6. **四條路徑都存，只存一次**：前景、背景、等核准（核准後開始執行才算）、被停止。被停止包括 `stop_command`、整輪按停止、派子代理的那一輪結束；重置或刪除靈魂時（`destructive_ops.is_held`）不存。紀錄上的 `_saving` 是唯一一次寫檔的 future，正常結束與被取消都等同一個；寫檔用 `asyncio.shield` 包住，取消打斷不了。`stop_command` 最多等 10 秒讓背景工作把已收到的部分存好、把位置附上。`_execute_core` 多一個 `parts`，被取消時呼叫端還拿得到已收到的輸出。
7. **存到哪**：主代理存在指令跑的那個個人空間。子代理沒有個人空間，存進派它的靈魂的（窄開關的子代理、伺服器寫的 `PARENT_IDENTITY`）；這個判斷從 `tool_executor._review_identity` 搬到 `utils/presence.py` 的 `project_subagent_parent`，審查員記帳和存檔共用，避免 `terminal` 匯入 `tool_executor` 造成循環。派它的不是靈魂（人類、管理員代打、系統身分，同 `dev_channel_gate`）、正在重置或刪除，或它的個人空間還不存在（不替它建）時不存，結果裡說明。
8. **最多保留 50 個**：每次存完用 `zone_walk` 列一層，只刪符合 Touka 檔名格式的一般檔案（資料夾、連結、其他檔名都不碰），刪用 `zone_remove_file`。同一個代理人的寫檔加刪舊檔用一把行程內的 `asyncio.Lock`：結果存放區本來就在行程內，用檔案鎖還得在個人空間裡留鎖檔。
9. **寫法**：經 ResourceManager 的區內方法（`zone_make_dir`、`zone_write_binary`，路上有連結就拒絕，禁令 68）；這是 proxy 自己寫資料，不是代理人寫的程式，不經隔離 runner（禁令 66）。`zone_write_binary` 是就地寫入、不是原子置換（§11）：寫到一半的檔案比對指紋就會發現；這些檔是證據的副本，不是系統狀態。寫不進去只回原因，不影響指令結果。
10. 重置靈魂時 `outputs/` 會清掉，這些檔案一起清。

## 已知限制（E2）

- 檔案就在靈魂自己的個人空間，靈魂可以用檔案工具改或刪；指紋在結果裡（也進了對話存檔），之後比對才知道被改過。
- 指紋只證明檔案和存下來那一刻一致，不證明輸出本身是真的測試結果：指令是靈魂下的。
- 被 `/stop` 殺掉行程的背景指令照「跑完」存（結束碼是負數），不標「已停止」。
- 整輪被停止的前景指令，結果不會回給模型，只有檔案。
- 鎖只在行程內：Touka 是單一行程，若將來多行程，同一個個人空間同時存時刪舊檔可能多刪或少刪。
- 子代理的代號只取伺服器產生的 8 碼；不顯示模型取的 task_id。

## 代價

- 每個個人空間最壞多佔 50 × 5 MiB＝250 MiB。
- 要存時每次指令多一次寫檔與列一層資料夾。

## E3：審查員看得到專案規則

下一個 PR 補上這一節。

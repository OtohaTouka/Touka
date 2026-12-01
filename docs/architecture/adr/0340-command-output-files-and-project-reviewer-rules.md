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
2. **位置與檔名由 Touka 決定**：固定在個人空間的 `outputs/commands/`，檔名 `<UTC 時間>-<執行編號>.txt`（`20261201T073000Z-ab12cd34.txt`，沒有冒號；時間是存檔時，也就是指令結束或被停止的時間，跑很久的指令才不會因為開始得早排在最舊）；子代理的是 `<UTC 時間>-<執行編號>-sub<子代理代號>.txt`，代號放後面，照檔名排序就是照時間。兩個編號都由伺服器產生，格式不對就不組檔名；模型給的其他參數不影響位置。
3. **內容**：檔頭寫指令（JSON 字串、非 ASCII 字元都跳脫，裡面的換行或 U+2028 這類會被當成換行的字元都斷不開檔頭、偽造不了其他行）、結束碼或「已停止（目前為止的輸出）」、開始與結束時間（台北時間）、輸出位元組數與省略數，接著是 Touka 收到的輸出（`_execute_core` 回給工具的那一份，含逾時訊息與埠提示），換行照原樣，不做轉換。
4. **上限 5 MiB**：超過時保留開頭 1 MiB、結尾 4 MiB（測試結果的摘要通常在最後），切在 UTF-8 字元邊界上，中間註明省略多少位元組。
5. **指紋與結果**：指紋是檔案實際位元組的 sha256。結果附位置（個人空間裡的相對路徑）、大小、sha256 與存在誰的個人空間：
   - JSON 結果（例如 `stop_command`、背景指令被停止後的結果、派子代理的那一輪結束的說明）放成 `saved_output` 欄位（`path`、`bytes`、`sha256`、`saved_in`：`own` 或 `dispatching_soul`），排在第一個鍵（`ok` 或 `error_class`）後面：`message` 會帶完整指令，指令很長時排在它後面就超出對話存檔的前 2,000 字。不在 JSON 前面接文字，成功判定（`is_tool_success`／`is_tool_error`）與時間尾綴照舊。
   - 文字結果放在第一行（`Full output saved: <路徑> (<N> bytes, sha256 <hex>) in your personal drive`；子代理是 `in the personal drive of the soul that dispatched you`），不用 `Error:`／`❌` 開頭；結束碼的位置（```` ```\n[EXIT_CODE ````）不變，終端自我修復照舊。
   - 兩種都在對話存檔的前 2,000 字裡看得到。沒存時寫原因（`Output not saved: …` 或 `{"not_saved": …}`）；`save_output` 不是布林（例如字串 `"true"`）時也是這樣說明，不當成沒要求。
6. **四條路徑都存，只存一次；結果先定案再存**：前景、背景、等核准（核准後開始執行才算）、被停止。被停止包括 `stop_command`、整輪按停止、派子代理的那一輪結束；重置或刪除靈魂時（`destructive_ops.is_held`）不存。
   - 紀錄上的 `_saving` 是唯一一次寫檔的 future，正常結束與被取消都等同一個；寫檔用 `asyncio.shield` 包住，取消打斷不了。
   - 背景與核准後的指令跑完時，先送出結果、把紀錄改成完成，再存檔：存檔途中按停止，`stop_command` 回「已經完成」，結果與結束碼不變，不會把跑完的指令改成「已停止」。前景也是先送出結果再存。
   - 位置由存檔本身在寫完時附到紀錄的結果上（future 的完成回呼），所以等存檔的工作被第二次取消（例如停止之後又碰上重置）也不會漏附。`stop_command` 最多等 10 秒讓工作與存檔寫完；`get_command_result` 拿到已定案的結果、存檔還在寫時也最多等 10 秒；等不到就先回結果，之後再查就有位置。
   - `_execute_core` 多一個 `parts`，被取消時呼叫端還拿得到已收到的輸出。
7. **存到哪**：主代理存在指令跑的那個個人空間。子代理沒有個人空間，存進派它的靈魂的（窄開關的子代理、伺服器寫的 `PARENT_IDENTITY`）；這個判斷從 `tool_executor._review_identity` 搬到 `utils/presence.py` 的 `project_subagent_parent`，審查員記帳和存檔共用，避免 `terminal` 匯入 `tool_executor` 造成循環。子代理的身分是伺服器產生的小寫 `__subagent_<8 碼>__`，前綴放在 `presence.SUBAGENT_ID_PREFIX`，`subagent_tools` 派出時與這裡讀代號共用。派它的不是靈魂（人類、管理員代打、系統身分，同 `dev_channel_gate`）、正在重置或刪除，或它的個人空間還不存在（不替它建）時不存，結果裡說明。
8. **最多保留 50 個**：每次存完用 `zone_walk` 列一層，只刪符合 Touka 檔名格式的一般檔案（資料夾、連結、其他檔名都不碰），刪用 `zone_remove_file`。剛寫好的那個不刪：時鐘往回調或資料夾裡已有時間在未來的檔名時，它可能排在最舊。同一個代理人的寫檔加刪舊檔用一把行程內的 `asyncio.Lock`：Touka 是單一行程（[ADR-0207](0207-mcp-workload-oauth-single-proxy.md)），結果存放區本來就在行程內，用檔案鎖還得在個人空間裡留鎖檔。鎖記下建立時的事件迴圈，換了迴圈就換一把。
9. **寫法**：經 ResourceManager 的區內方法（`zone_make_dir`、`zone_write_binary`，路上有連結就拒絕，禁令 68）；這是 proxy 自己寫資料，不是代理人寫的程式，不經隔離 runner（禁令 66）。`zone_write_binary` 是就地寫入、不是原子置換（§11）：寫到一半的檔案比對指紋就會發現；這些檔是證據的副本，不是系統狀態。寫不進去只回原因，不影響指令結果。
10. **重置與刪除**：重置靈魂時 `outputs/` 會清掉，這些檔案一起清。清之前 `stop_agent_commands` 停掉指令：自己的背景與核准後指令被取消時，會等它們收尾（含它們的存檔，和原本等行程收掉一樣沒有時限）；之後再最多等 10 秒，讓其他已經在寫這個個人空間的存檔寫完（`wait_for_saves`，含前景指令與它派的子代理）；寫檔在拿到鎖之後再查一次重置標記，在等鎖的存檔就不寫。所以清掉之後不會又被寫回來。

## 已知限制（E2）

- 檔案就在靈魂自己的個人空間，靈魂可以用檔案工具改或刪；指紋在結果裡（也進了對話存檔），之後比對才知道被改過。
- 指紋只證明檔案和存下來那一刻一致，不證明輸出本身是真的測試結果：指令是靈魂下的。
- 整輪按停止（`POST /sessions/{id}/stop`）先殺掉這個對話登記的行程、再取消這一輪：行程被殺時指令先回來，前景與背景指令都照「跑完」存（結束碼是負數），不標「已停止」。`stop_command`、重置、派子代理的那一輪結束才標「已停止」。
- 整輪被停止的前景指令，結果不會回給模型，只有檔案。
- 鎖只在行程內（ADR-0207 單一行程）：若將來多行程，同一個個人空間同時存時刪舊檔可能多刪或少刪，重置也等不到別的行程的存檔。
- 停止與取結果等存檔最多 10 秒，等不到就先回結果。重置時，前景與子代理的存檔最多等 10 秒（檔案系統卡住超過 10 秒時照樣往下清，卡住的存檔之後寫完可能留下一個檔案）；自己的背景與核准後指令的存檔會等到寫完，檔案系統卡住時重置也跟著等。
- 時鐘往回調時，新存的檔名可能比舊的早：寫入當下不刪，但下一次存檔時會被當成最舊刪掉。
- 子代理存的檔案算在派它的靈魂的 50 個裡，子代理跑很多指令時會擠掉靈魂自己的舊檔。
- 子代理的代號只取伺服器產生的 8 碼；不顯示模型取的 task_id。
- 帶進下一輪、給模型看的工具紀錄（`utils/tool_records.py`）每個結果只留前 80 字：文字結果的開頭變成存檔那一行，不是指令結果；成功的 JSON 結果（例如 `stop_command`）開頭是 `saved_output`，看不到 `message`。失敗的結果取 `message`，不受影響；畫面與對話存檔不變。
- 「正在重置或刪除」的原因也用在記憶清除期間（同一個 `destructive_ops.hold`），所以說法是 being reset, deleted or cleared。

## 代價

- 每個個人空間最壞多佔 50 × 5 MiB＝250 MiB。
- 要存時每次指令多一次寫檔與列一層資料夾。

## E3：審查員看得到專案規則

下一個 PR 補上這一節。

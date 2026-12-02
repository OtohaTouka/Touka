# ADR-0309：子代理看得到對話綁定的專案，也可以限制成只能看

- 狀態：✅ 已實作。一頁計畫由維護者核准，經兩輪審查。（[ADR-0333](0333-subagent-project-commands.md) 修訂：窄開關打開的子代理也能在專用空間的專案裡跑指令）
- 修訂（2026-12-02，總覽板第 144 項甲）：對話沒綁專案時，子代理一律只能看（見文末「修訂」）。
- 補註（2026-11-17）：按停止時已派出的子代理跟著停，「最長還會跑 10 分鐘」的既有限制解除（[ADR-0318](0318-stop-timeout-failure-made-clear.md) 決定 5）。
- 日期：2026-11-10
- 決策者：維護者
- 相關：[ADR-0134](0134-in-process-subagent-dispatch.md)（子代理派發）、[ADR-0245](0245-model-layer-stage-2a.md)（Subagent 角色）、[ADR-0269](0269-advertised-tool-list-enforcement.md)（只執行列出的工具）、[ADR-0304](0304-identity-safeguards.md)（專案編號不收模型填的值）
- 影響範圍：`ToukaProxy/src/tools/subagent_tools.py`、`src/models/safety.py`、`src/middleware/layers/tool.py`、`src/services/tool_executor.py`、`src/tools/contracts.py`、`src/tools/builtin/schemas.py`、`scripts/native_tool_contract_baseline.json`

## 背景

靈魂派出的子代理沒有 session（`session_id=None`），檔案工具拿不到對話綁定的專案，只會回「No project selected」。要讓靈魂派子代理寫程式、再派另一個審查，子代理得看得到專案，審查者也要能限制成不能改。

## 決定

1. **專案只來自對話的綁定**：派出時用 `session_project_id` 算一次，寫進子代理的 ctx，組裝與執行用同一份（`SubagentScope`）。跑到一半改綁不影響。模型填的編號無效（ADR-0304）。
2. **權限照對話的模式走**：子代理一律算無人在場。Manual 寫入被拒；Auto 可寫，刪除被拒（審查員不審無人在場的工具呼叫）；YOLO 可寫可刪。
3. **工作區、受保護位置、連結的檢查都會跑**：子代理身分不算管理員或 Debugger，也沒有擁有者，所以比靈魂自己嚴。
4. **只能看放在決策表**：`read_only_run` 進 `PolicyContext.environment`，廣告與執行兩個入口都帶。`_evaluate_rules` 在模式決策表之前，非 `read_only` 類一律 DENY，YOLO 放不寬，硬地板也不會把 DENY 放寬。只看 `tool_risk` 分類，不另列工具名單；沒分類的工具走 `default`（dangerous），等於預設拒絕。
5. **`read_only` 由靈魂在派工時給**：`dispatch_subagent` 沒有輸入合約，只有沒給、`null` 或明確的 `false` 算可寫，其他值一律當只能看。群組的每個子任務各算各的。
6. **提示不放真實路徑**：不用 `request.project_id`（`get_project_context` 會寫真實路徑和「You have CRUD permissions」）。子代理的第一則訊息加固定句；路徑解析得到才說有專案（心跳建的家 `project_id` 是 `"default"`）。
7. **給靈魂的說明放在工具描述**：`<harness_context>` 已到 800 token 上限，不加長。

## 後果

- Auto／YOLO 且綁專案的對話，子代理會真的改專案。它被誘導時能改的範圍就是這個專案。
- 按停止只停靈魂，已派出的子代理最長還會跑 10 分鐘（既有限制）。子代理能跑指令之前一定要處理。
- 「只能看」只保證不改檔案：讀得到專案裡所有檔（含專案自己的 `.env`），`research` 也還能用。
- 舊名 `project_tools`、`vault_tools` 要後繼工具全在清單才放行，只能看的子代理連讀也不能用舊名，要用 `read`、`list`、`find`、`grep`。
- `undo` 的鍵只有專案，可寫的子代理能還原靈魂的編輯。
- 同時派多個子代理改同一個檔案，後寫的會蓋掉先寫的，要靠靈魂分工避開。
- 子代理只拿得到靈魂勾選的工具；靈魂沒勾檔案工具，子代理也用不了。

## 驗證

- `tests/unit/test_subagent_project_access.py`：資料庫裡真的有對話與專案，真的派子代理、組工具清單、跑工具與權限判定，只有模型回應是假的。涵蓋讀得到綁定的專案、沒綁或模型自己填都讀不到、跑到一半改綁、工作區外、受保護位置、連結、三種模式的寫入與刪除、只能看的工具清單與決策表、群組各算各的、提示句。
- Docker 上的路徑翻譯，測試碰不到，實際部署到 Docker 時才走得到。
- 前置檢查（2026-11-10，維護者的 Docker Desktop，用完即刪的容器，限制同執行器）：`uv` 裝 pytest 跑通約 2 秒，`npm` 裝 vitest 跑通約 33 秒，共佔 15 MB＋41 MB（下載快取另外約 145 MB）。

## 修訂（2026-12-02，第 144 項甲）

維護者 12/02 在「整體測試」看到子代理說寫了檔、靈魂卻找不到。原因：每個子代理用一個新的臨時身分（`__subagent_xxxxxxxx__`），它的個人空間與記憶都記在這個身分上，子代理結束後沒人看得到；對話沒綁專案時，寫的檔只會落在那裡。維護者選甲（第 144 項「照建議」）。

8. **沒綁專案就只能看**：`_subagent_scope` 在專案路徑解析不到時（沒綁、只是佔位值例如心跳的家 `"default"`、綁了但一時讀不到、沒有對話）把 `read_only` 設成 true，和派工時給 `read_only=true` 走同一條路（決定 4 的 `read_only_run`），派工時給 `false` 也一樣。有效的只能看先算好，再判斷能不能跑指令（ADR-0333）。綁了專案的照舊。
9. **說清楚**：子代理的提示改用 `NO_PROJECT_NOTE`（取代 `READ_ONLY_NOTE`，不重複）：派它的對話沒綁專案、只能看，這種情況寫的檔誰都看不到所以不開放，要交回的內容全部寫在回報裡。`dispatch_subagent` 的說明放 `NO_PROJECT_DISPATCH_RULE`、`read_only` 參數的說明也補一句；`dispatch_subagent_group` 的說明放較短的 `NO_PROJECT_GROUP_RULE` 指回它（省工具說明的字數）；`<harness_context>` 不加長（決定 7）。群組子任務的 `read_only` 參數說明在 `tools/contracts.py`，這次不改（継初的 git 4a 正在改那個檔），群組工具的說明已經寫了。
10. **綁了專案、能寫的也提醒**：另放 `PROJECT_WRITE_NOTE`「要交回的檔案寫在專案裡；`scope="personal"` 是你自己的暫存空間，派你的主代理看不到」。只能看的子代理不放（已經有「你只能查看」，放了會矛盾）。

### 修訂的後果

- 實際少掉的：預設權限（`permissions.json.example` 的 `Subagent` 角色）給子代理的工具裡，寫檔類（`write`、`edit`、`insert`、`undo`、`delete`、`ide_open_diff`，`vault_tools`／`project_tools` 的寫入動作）與 `dev_channel` 的 `report`（ADR-0335 本來就不給只能看的子代理）。指令本來就只在綁了專案、而且窄開關的條件都成立時能跑（ADR-0333）。子代理角色本來就沒有 MCP 工具（`allowed_mcp_servers` 是空的）、記憶工具、`send_message` 這些，本機小幫手也只給靈魂本人，所以這些沒有變。若維護者在權限設定裡另外給了子代理別的工具，沒綁專案時那些不是 `read_only` 類的也會被擋。讀檔、搜尋、`research` 照常；靈魂自己的工具不變。
- 綁了專案、但資料庫一時讀不到專案路徑時，那一次派出的子代理也只能看（往安全的方向錯；寫入本來也會失敗）。
- 以前留下的臨時身分資料夾（例如 `data/custom/__subagent_94a807fb__/`）不清，資料由維護者管理。
- 綁了專案的子代理照舊能寫 `scope="personal"`、`"legacy"`，寫進去的同樣沒人看得到（12/02 的狀況在綁了專案的對話還可能發生）；這次只在提示裡提醒（`PROJECT_WRITE_NOTE`）。要不要擋子代理寫專案以外的範圍，另案。
- 專案資料列在、路徑一時解析不到時，提示寫「沒有綁專案」，但 ctx 仍帶著專案編號；資料庫恢復後讀專案照樣讀得到，寫入照樣被擋。
- 派它的是 Debugger 身分（例如 DebugAgent）時，派工前的判斷用派它的身分解析專案、子代理用自己的身分；工作區外的專案只有 Debugger 解析得到，這種子代理會變成只能看（以前它寫的也看不到）。
- `research` 是 `read_only` 類，照常可用：它會把模型選的查詢字送到外部搜尋服務（既有，非這次新增）。

### 修訂的驗證

- `tests/unit/test_subagent_project_access.py`「沒綁專案：只能看」一節：四種沒綁專案的對話（沒綁、佔位值、路徑解析不到、沒有對話）工具清單只有讀的、寫不進個人空間（對照組：綁了專案的寫得進去；每個測試用自己的檔名，沙盒的資料夾整輪共用）；派工時明確給 `read_only=false`、等結果與背景兩條路、群組都一樣；`_subagent_scope` 在窄開關情境下也是只能看、不能跑指令；提示只有沒專案那一句；綁了專案、能寫的子代理提示提醒個人空間看不到，只能看的不放；兩個派工工具的說明都有新句子。改壞驗證 9／9。

## 回復

還原影響範圍列的檔案與測試，本 ADR 改「⛔ 已撤回」，CHANGELOG 加一列。

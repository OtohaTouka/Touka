# ADR-0383：從 Touka 送一整份工作區設定，小幫手跳一個視窗問

- 狀態：🟡 程式已實作（工作區計畫 W3，小幫手 0.19.0，不發布；0.1.7 發布、W2 合併後才合進 `dev`）。Touka 還沒有畫面（W4），真機還沒測。
- 日期：2026-12-26
- 決策者：維護者（工作區計畫第 3 版，第 312 項「照建議」；2026-12-26「先寫 W3」）
- 修訂：[ADR-0353](0353-local-helper-runs-programs.md)（PR 3b 決定 1、2、5、8，PR 6b 決定 6）、[ADR-0320](0320-ask-the-local-helper-to-open-a-folder.md)（Touka 的請求可以開成可以跑程式的那一種，但走新的入口）、[ADR-0330](0330-local-helper-folders-in-settings.md)（設定頁只能縮小：新的入口可以請求放寬）、[ADR-0382](0382-internet-access-per-folder.md)（決定 2、4、6）
- 影響範圍：`ToukaLocal/touka_local/`（新檔 `workspace.py`、`workspace_window.py`、`workspace_text.py`、`scan_window.py`；`grants.py`、`cages.py`、`service.py`、`run_window.py`、`run_jobs.py`、`starter_python.py`、`signing.py`、`protocol.py`、`folder_report.py`、`app.py`、`view.py`）；ToukaProxy `models/local_bridge.py`、`services/local_bridge.py`、`utils/local_bridge_signing.py`、`routers/local_bridge.py`、`services/local_execution.py`、`tools/builtin/local_terminal.py`

## 背景

開放一個可以跑程式的資料夾，要在小幫手主視窗挑資料夾、選種類、決定要不要放 Python；能不能上網、給誰用又在 Touka 設定頁。維護者希望設定都在 Touka 做，小幫手只跳一個視窗問要不要照做；真的碰系統、授權仍在小幫手。

## 決定

1. **一次送一整份**：`POST /v1/local-bridge/workspaces`，內容是路徑、能不能改、能不能跑程式、能不能上網、要不要放 Python，另加給哪些靈魂（這一版一律空的，W4 才有）。每一格都要說。只給配對的人本人、要信任的來源網頁、要當下驗證。模型的工具合約沒有這個動作。
2. **整份蓋章**：章蓋在全部內容的指紋上，綁工作編號與一次性號碼；`act` 是 `request_workspace`，和其他的章不能互用。改任何一格、任何一個靈魂名稱都對不上。
3. **要改什麼由小幫手自己和名單比**，不聽 Touka 說「變寬」還是「變窄」。沒有比現在寬的，馬上回 `no_change`，**不跳視窗、也不會照著縮小**：縮小走原本的 `folders/revoke`。可以跑程式的要改成一般的，回 `exec_remove_only`；現在就能用的可以跑程式資料夾要放 Python，回 `python_only_new`（裡面可能正在跑）。
4. **比現在寬的一律問人**。視窗寫完整路徑、每一項現在與之後、Touka 說要給誰用（標明是 Touka 說的）、租約，與使用守則；每一格看到最後才按得了「同意」，只能用滑鼠。不能開放的寫原因，只有「知道了」。期限 300 秒，拒絕、知道了、沒人按、同意後沒開成，都算一次沒核准（連續 3 次暫停 10 分鐘，和開放請求共用）。
5. **按了同意才開始檢查與套用**，馬上回 Touka `accepted`，意思是「人同意了、還沒做完」。可以跑程式的照舊先走訪整個資料夾；四類都空、又是第一次的，直接接著做；有東西要看，或那個位置曾經可以跑程式的，一定列出來再按一次（1.5 秒、5 分鐘內）。小幫手這次自己放的 Python 內容一樣就不列。
6. **三種變寬都帶視窗畫出來時看到的那一筆**，在名單的鎖裡再比一次：名單、籠子、縮小的次數有一樣不同，就什麼都不做、也不停程式，請人重新送。`widen` 沒有別的參數能決定變寬哪一種。
7. **打開上網**：正在跑的停掉、籠子換編號 → 名單有沒存好的先存 → 拿掉「已關」的記號、確認真的沒有了 → 存新名單 → 改記憶體。任何一步失敗或當機，重開後都還是關的。視窗上寫了「可以上網」、人也按了同意，就不再被之前的記號壓住（修訂 ADR-0382 決定 4、6）；主視窗自己開放的照舊，關著的還是關著。
8. **一次只開放一個**：從跳視窗到做完、放進去的 Python 收拾好，新的設定、開放請求、主視窗的開放都要等（`approval_busy`）；清單與指令的核准照常。
9. **放得了 Python 才放**：已經有 `touka-python`、小幫手沒有自己的 Python、重新開放時都不放，視窗寫為什麼，其他照做。
10. **「審查時不能上網」蓋進章裡**（ADR-0382 留下的條件）：審查員以為不能上網才放行的指令，內容多一格 `offline: "yes"`。小幫手核對時看一次、Touka 答應後再看一次，現在可以上網就回 `run_network_open`、不跑；之後才打開的，籠子編號已經換了。Touka 換成原本的 `network_unclear`；等小幫手的新回報到了（通常幾秒）再送一次，就會照「可以上網」重審。
11. **只交給看得懂的小幫手**：交出去那一刻看正在輪詢的這一個，低於 0.19.0 就在 Touka 結束成 `helper_too_old`。
12. **不認得的回報一律是「不確定」**（`bad_result`）；交出去之後逾時、斷線是 `result_unknown`。兩種都不能說成「沒有改」。
13. **回報做到哪裡**：`network-report` 多一個必填的 `workspace`，是 `null`，或 `{job, working}`（這次啟動以來最後一個有人同意的、還在不在做），只告訴送來的那個配對。小幫手先讀它、再讀名單。這一版 Touka 只驗格式。

## 給 W4 的規則

- 說「做完了」要全部成立：`job` 是同一件、`working` 是 `false`、和開放名單同一次啟動（`instance` 相同）、名單的 `revision` 不小於這份網路回報的。成功還是沒開成，看名單上有沒有照設定改；小幫手不另外回原因，請人看它的視窗。
- `workspace` 是 `null`、或是別件工作，都是「還不知道」，不是做完了，也不是沒做。
- `apply_revoke` 會重建網路回報的內容，要一起留著 `workspace`。
- 設定頁「要再打開上網，請拿掉再重新開放」「只能在小幫手主視窗開放」這些字，等有畫面時一起改。

## 和核准的計畫不同的

- 回報帶工作編號，不只一個「正在處理」：只有旗標分不出還沒開始和已經做完。
- 走訪、設權限時不擋清單與指令的核准視窗：可能要好幾分鐘。
- 「同意」要看到最後才按得了。
- Touka 的入口在這一版就有：沒有它，蓋章與版本判斷就沒有人用，也測不到整條路。

## 後果與限制

- 被攻破的 Touka 可以請求開放任何資料夾，包括可以跑程式、能上網的；擋它的是小幫手的位置規則和人按不按。視窗第一句就請人想一下是不是自己送的；連續 3 次沒核准會停 10 分鐘。
- 靈魂名單只是 Touka 說的，小幫手不核對也不執行；真正決定誰能用的在 Touka（ADR-0376）。
- 同意之後，小幫手不再把成功或失敗的原因告訴 Touka，只寫在自己的視窗與回報。
- 從 Touka 可以重新開放被停用的資料夾。
- 打開上網時，等人按的指令視窗會關掉，再送一次就好。
- 名單檔、籠子、租約、審查員的規則都沒有變；審查員的提示也沒有變。
- W2 的分支如果有人裝來試，要換成這一版：`network-report` 多了必填的欄位，兩邊版本不同會被拒收，能不能上網就變成「不確定」。0.19.0 還沒發布，所以沒有給兩種格式都收。
- 真機要測（先問維護者）：從 Touka 開放空的、有東西的資料夾，打開上網，套用到一半按停止、結束小幫手、拔網路。

## 測試

小幫手 `tests/unit/local_helper/`：`test_local_helper_workspace.py`（章、比名單、排隊、回報）、`test_local_helper_widen.py`（變寬與打開上網的順序）、`test_local_helper_workspace_text.py`、`test_local_helper_workspace_window.py`（視窗寫什麼、什麼時候按得了、做完才放位置）、`test_local_helper_run_jobs.py`（`offline`）、`test_local_run_both_sides_security.py`（真的小幫手接 Touka）。Touka：`tests/integration/test_local_workspace_router_security.py`、`tests/unit/test_local_bridge_service.py`、`test_local_bridge_signing.py`、`test_local_execution_security.py`、`test_local_protocol_parity.py`。誰能呼叫開放、變寬的函式由 `tests/lint/test_touka_local_boundary.py` 釘住。

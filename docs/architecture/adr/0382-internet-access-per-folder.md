# ADR-0382：可以跑程式的資料夾，能不能上網各自分開

- 狀態：🟡 程式已實作（工作區計畫 W2，小幫手 0.19.0，不發布；0.1.7 發布後才合進 `dev`）。真機還沒測。
- 日期：2026-12-26
- 決策者：維護者（工作區計畫第 3 版，第 312 項「照建議」；2026-12-26「先開始寫」）
- 修訂：[ADR-0353](0353-local-helper-runs-programs.md)（PR 3b 決定 1、PR 4c-2 決定 3：籠子的能力）、[ADR-0330](0330-local-helper-folders-in-settings.md)（2b：設定頁多一種縮小）
- 影響範圍：`ToukaLocal/touka_local/`（`grants.py`、`exec_records.py`、`revoke.py`、`cage_launch.py`、`runs.py`、`run_jobs.py`、`protocol.py`、`connection.py`、`folder_report.py`、`service.py`、`view.py`、`app.py`、`lease_panel.py`）；ToukaProxy `models/local_bridge.py`、`services/local_bridge.py`、`services/local_folder_access.py`、`services/local_execution.py`、`services/local_review.py`、`services/auto_reviewer.py`、`middleware/layers/local_folders.py`、`routers/local_bridge.py`；ToukaChat 設定頁「本機小幫手」

## 背景

籠子裡的程式讀得到資料夾裡的檔案和一些 Windows 紀錄，又一律能上網，等於可能送得出去。有些資料夾只在裝套件時要上網，有些從來不用。維護者希望每個工作區分開決定。

## 決定

1. **每個可以跑程式的資料夾各記一個「能不能上網」**，存在小幫手的名單檔。籠子的能力只有兩種組合：只有 `registryRead`，或再加上網。資料夾沒有這個能力，Windows 就不讓裡面的程式連出去，不是靠看指令擋。
2. **關掉可以在 Touka 按，打開不行**。設定頁的縮小多一種 `no_network`，照舊蓋章、一次性號碼、不跳視窗、不要求本人驗證。Touka 沒有任何請求能打開上網；這一版要再打開，只能在小幫手主視窗拿掉、再重新開放（W3 加確認視窗）。
3. **關掉的順序**：先不讓那個資料夾開新程式、停掉正在跑的 → 改記憶體 → 存檔 → 才又能跑。籠子的編號會換，關掉之前送來、還沒開始的那些作廢。
4. **關掉了就要一直是關的**。存檔之外另寫一個「已關」的記號，記號壓過任何版本的名單檔：名單沒存進去、換回舊名單，重開後都還是關著。兩個都寫不進去時照樣停掉、關掉，但刪掉那個資料夾的基準，要人重新開放才能再用，回 `stopped_not_saved`。
5. **開始程式時只用一個值**：給能力、啟動後核對權杖，都用接到工作時抓的那一筆；恢復執行前在同一把鎖裡再比一次籠子編號，變了就不跑。
6. **名單檔第 2 版**：每筆可以跑程式的一定寫明能不能上網。沒有版本號的舊檔少這一欄，當成可以（一直以來都是）並馬上存成新格式；新格式少這一欄或型別不對，整份當讀不懂，不猜。全新開放的可以上網，確認文字照實寫；停用後重新開放的，沿用原本的設定。
7. **回報另開一個入口** `POST /v1/local-bridge/network-report`，和開放名單用同一個修改次數，先送。不加進開放名單的固定欄位：舊的 Touka 會整份拒收。舊 Touka 回 404 時小幫手 10 分鐘內不再送。小幫手讀不到自己的名單時，兩份都不送，不把「讀不到」說成「一個都沒有」。
8. **Touka 只信對得上的回報**：別次啟動的、比開放名單舊的，都是「不確定」。不確定時設定頁不顯示、也沒有按鈕；靈魂與審查員照「可以上網」說。關掉成功後記憶體裡馬上改；中間還有別的改動（修改次數跳號）時，別的資料夾先變成不確定，等下一份回報。
9. **審查員知道那個資料夾不能上網**，只換提示裡「可以用什麼」那一句，規則逐字不變。能上網與不確定的，提示和原來一個字都不差。審查員以為不能上網、程式要開始時卻不確定了，那個放行作廢，回靈魂再試一次（會重審）。
10. **設定頁照小幫手說的寫**：小幫手回了才說「已關掉」；沒連上時說沒有改、請打開小幫手後再按一次，不排隊。

## 後果與限制

- 關掉的是那個資料夾裡的程式。靈魂自己的上網工具不受影響：它看得到的輸出，仍可能經別的工具送出去。
- 不能上網時裝不了套件，`pip`、`npm` 都連不出去。
- 讀登錄檔的能力不變：程式照樣讀得到使用者環境變數與 Windows 的使用紀錄，只是自己送不出去。
- 審查員「不能上網」那一句沒有用真的模型測過；規則沒有變，發布 0.19.0 前再決定要不要測（要另外核准）。
- 名單檔格式變了（`STATE_FORMAT` 4），0.18.0 讀不懂：裝了 0.19.0 就換不回 0.18.0。`SECURITY_LEVEL` 加到 2。
- 真機要測（先問維護者）：關掉後 Python 開得起來；一般連線、IPv6、UDP、網域查詢、區網、本機其他程式都連不出去。

## 測試

`tests/unit/local_helper/test_local_helper_network.py`（名單格式、關掉的順序、存不進去、重開、回報）、`test_local_run_both_sides_security.py`（真的小幫手接 Touka）、`tests/unit/test_local_bridge_folders.py`、`test_local_execution_security.py`、`test_local_reviewer_security.py`、`test_local_protocol_parity.py`、`tests/integration/test_local_bridge_router.py`；設定頁在 `LocalHelperFolders.test.tsx`；實際驗證 `e2e-real/local-helper.spec.ts`。

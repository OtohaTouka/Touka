# ADR-0376：電腦上的每個資料夾，自己挑哪些靈魂能用

- 狀態：✅ 已實作（工作區計畫 W1）
- 日期：2026-12-24
- 決策者：維護者（工作區計畫第 3 版，第 312 項「照建議」；停止線第 314 項「提高」）
- 修訂：[ADR-0312](0312-local-helper-for-host-files.md)（誰拿得到工具）、[ADR-0330](0330-local-helper-folders-in-settings.md)（設定頁的開放名單）、[ADR-0353](0353-local-helper-runs-programs.md)（哪個靈魂能跑程式）
- 影響範圍：ToukaProxy 新 `services/local_folder_souls.py`（名單檔）、`services/local_folder_access.py`（能不能用）、`services/local_folder_settings.py`（設定頁）、`models/local_folder_souls.py`、`middleware/layers/local_folders.py`；`local_files`、`local_terminal`、`local_execution`、`local_bridge`、`local_runs`、`utils/local_bridge_gate.py`；ToukaChat 設定頁「本機小幫手」。小幫手與協議不變

## 背景

小幫手開放一個資料夾，等於開放給配對的人的每一個靈魂：在小幫手只能選「開放給 Touka」，選不了給誰。維護者希望在 Touka 決定每個工作區給誰用。

## 決定

1. **沒有挑就不能用**。每個資料夾各有一份名單，名單上的靈魂才用得到，看檔案、改檔案、跑程式都算。更新到這一版之後，原本開放的資料夾也要挑過一次。
2. **名單放在 Touka，在 Touka 改就生效**，不用到小幫手按：小幫手已經同意把資料夾交給 Touka，這裡只會再縮小。資料夾開不開放、能不能寫、能不能跑程式，仍然只有小幫手說了算。
3. **名單檔** `data/local_bridge/folder_souls.json`，記配對的人、資料夾路徑的指紋（`sha256`，大小寫不分）、開放時的名稱、靈魂。另開一個檔：配對檔不收多出來的欄位，退回舊版會變成沒配對。換人配對就重新開始。檔案不見、讀不懂、磁碟讀不到，都當成誰都不能用；讀不到時也不寫，免得把沒看到的弄丟。上限 1,000 個資料夾、每個 500 個靈魂。
4. **名稱對到哪個資料夾，看小幫手新鮮的回報**（75 秒內）。靈魂只會說名稱，Touka 用回報裡的路徑對名單。沒有新鮮的回報時不猜：檔案的請求不送，程式不開始，回可以再試的 `folders_unknown`。
5. **每次使用都查，送出去的那一刻再查一次**：列工具、每次呼叫、交給小幫手之前、人核准搬移清單之後、程式開始前。中間被拿掉就不做，也不把已經跑出來的輸出給它看。
6. **還有別的擁有者的靈魂挑不到**，挑過之後才多了擁有者的，馬上不能用，也從名單拿掉。刪除靈魂時一起拿掉，同名的新靈魂不會接到。
7. **拿掉靈魂**：先存名單，再收回等人按的工作、停掉它在那裡跑的程式。有沒有停下來照實說：沒確認的說幾個；看不到小幫手在跑什麼時，說可能還沒停。拿掉整個資料夾時，挑過的也清掉；清不掉就說出來。
8. **靈魂知道自己能用哪些**：請求尾端附 `<local_folders>`（名稱、能做什麼、有沒有暫停），不進歷史，不放路徑。沒被挑到的靈魂不會看到任何資料夾名稱，只有配對的人自己會看到「還沒有給這個靈魂用」和怎麼選。
9. **設定頁**：每個開放的資料夾有「選靈魂」。沒列出來、但還記得給誰的另外列，小幫手沒連上時也能先清掉。給靈魂要對上新鮮的回報；拿掉不用，因為只會變窄。兩個端點都只給配對的人本人；「給」要本人驗證，「拿掉」不用。

## 限制

- 兩次回報之間，人把一個開放名稱拿掉、又用同一個名稱開放別的資料夾，挑給舊資料夾的靈魂會用到新的那個。小幫手一有變動就回報，通常幾秒；回報沒送到時最多 75 秒。協議第 6 版（W2）讓請求帶資料夾編號之後就沒有。
- 名單只認路徑，不認電腦：同一個人換一台電腦配對、開放同樣路徑的資料夾，會沿用原本挑的靈魂。
- 還原舊的 Touka 備份，會一起還原舊名單。
- 退回這一版之前的 Touka，就回到「你自己的靈魂都能用」；小幫手那邊開放的不變。

## 測試

`tests/unit/test_local_folder_souls_security.py`、`test_local_folder_access_security.py`、`test_local_bridge_guard_security.py`、`test_local_folders_notice.py`、`tests/integration/test_local_folder_souls_router.py`；設定頁在 `LocalFolderSouls.test.tsx`、`LocalHelperFolders.test.tsx`；實際驗證 `e2e-real/local-runs.spec.ts`（挑過的能跑，沒挑的沒有工具、也看不到名稱）。

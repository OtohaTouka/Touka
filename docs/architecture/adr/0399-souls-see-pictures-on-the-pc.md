# ADR-0399：靈魂看得到電腦上的圖片

- 狀態：🚧 實作中（一個 PR，小幫手 0.20.0；還沒在真的電腦上試過，試過才發布）
- 日期：2026-12-31
- 決策者：維護者（2026-12-29 第 370 項「照建議」，含「更新之後不另外再問」）
- 修訂：[ADR-0312](0312-local-helper-for-host-files.md)（決定 4：`read` 除了文字檔，也看得到圖片）、[ADR-0353](0353-local-helper-runs-programs.md)（2026-12-26 修訂決定 1：可以跑程式的資料夾裡的圖片也看得到）、[ADR-0363](0363-soul-basic-tools.md)（PR 3a 的圖多一個來源）
- 相關：ADR-0376、ADR-0378（誰用得到那個資料夾不變）、[ADR-0398](0398-one-consent-for-a-workspace.md)（同一版小幫手）
- 影響範圍：`ToukaLocal/touka_local/`（`protocol.py`、`operations.py`、`service.py`、`view.py`、`workspace_text.py`、`app.py`）；ToukaProxy `models/local_bridge.py`、`services/local_bridge.py`、`routers/local_bridge.py`、`services/tool_images.py`、`tools/builtin/local_helper.py`・`schemas.py`；ToukaChat `components/settings/tabs/LocalHelperFolders.tsx`、兩種語言的文字

## 背景

Touka 早就能把圖交給看得懂圖的模型（ADR-0363 PR 3a），只差小幫手這一頭。靈魂在電腦上跑程式畫了一張圖，自己卻看不到，只能猜有沒有畫對；人把照片放在開放的資料夾裡，也要另外拖進對話。

## 決定

1. **不加新動作**：`read` 多一格 `pictures`，只有 Touka 加得了。靈魂自己寫的參數裡沒有這一格，硬塞也不會送出去。**這個模型看得到圖才加**；Touka 知道它看不到時，圖不離開電腦。名單上看得到、廠商卻不收的，圖已經送出去過；同一則回覆第二次被拒絕之後就不再要。
2. **小幫手沿用原本的全部檢查**：位置、連結、雲端佔位檔、像金鑰的檔名、可以跑程式的資料夾另外的把手讀法與硬連結。一次讀進來，看開頭認得出 PNG、JPEG、WebP 才算圖，不解開圖片，所以不用引入圖片解析的套件。一張最多 4 MB；其他檔照舊是 512 KB 以內的文字。
3. **回報的上限只為那一件放寬**：一般的結果照舊 1 MiB。還在等、送出去時要了圖的 `read`，而且回來的剛好是一張圖（只有圖和大小兩格），才到 6 MiB。看的是哪一件，不看內容像不像圖。
4. **Touka 自己再驗一次**種類與大小，用的是專案的圖那一支。圖在變成文字之前就拿出來，工具紀錄、畫面、日誌都只有一行；**只在這一則回覆裡給模型看**。
5. **圖裡寫的字也只是資料**，和文字檔用同一句提醒，說在同一個地方。
6. **更新之後不另外再問**。寫在更新說明和 Touka 設定頁；要 Touka 和小幫手都更新好，圖才看得到，也才會送出去。專案表單、小幫手的同意視窗，和從主視窗直接開放之後，都說看得到圖、圖會整張送給廠商。
7. **協議版號不變**：沒有那一格時，一個位元組都不變。看不到圖的原因由 Touka 說，因為只有它知道：模型看不到圖，或小幫手比 0.20.0 舊。只在檔名像圖片、而且真的讀不了時才補那一句。

## 考慮過但沒選

- **更新後跳一次視窗問**：每個資料夾要多記一種狀態，維護者選了寫清楚就好。
- **另開一個 `read_image` 動作**：舊的小幫手會拒絕，靈魂也要多學一個；看副檔名又不可靠。
- **所有結果都放寬到 6 MiB**：文字也會跟著變大，不需要。
- **由小幫手縮圖**：要在碰得到使用者檔案的程式裡解開圖片，多一塊會出事的地方。
- **照副檔名決定是不是圖**：副檔名可以亂寫。

## 後果與已知限制

- **照片會整張送給模型的廠商，裡面記的拍攝地點也一起送**。畫面、視窗、更新說明都寫了。
- **大張的照片一次看不了幾張**：一則回覆裡最多 14 張、合計約 9 MB 的原檔（ADR-0363 決定 36）。放不下的會換成一句話，請靈魂一次看一張、先記下看到的；要同時並排比較好幾張大照片做不到。
- **不能只擋圖片**：看得到那個資料夾就看得到裡面的圖。要擋就把圖移出去，或不給那個靈魂用。
- 小幫手有幾個地方沒有說看得到圖：舊版 Touka 送來的開放請求（那時看不到圖，等 Touka 更新後才看得到）、主視窗的「切換權限」。從主視窗直接開放一般資料夾的，是開好之後才看到那一句。
- 只看開頭：壞掉的圖、開頭剛好像圖的檔會送給模型；廠商拒絕時照 PR 3a 的做法，換成一句話再送一次。那一句會建議存一份小一點的 PNG，在一般的資料夾靈魂做不到，要請人做。
- 沒有副檔名、或副檔名寫錯的圖，看得到圖的模型照樣看得到；看不到時只聽到「不是文字檔」，不會多說原因。
- 圖裡的字可能是要騙靈魂的，和文字檔一樣，只有提醒，不保證有用。
- 一般的資料夾不擋硬連結，讀文字現在就這樣；可以跑程式的照擋。
- 同樣的開頭檢查寫了兩份（小幫手不能載入 Touka 的程式），由 parity 測試核對。
- 靈魂能看自己的程式存成檔的圖，但**不能擷取使用者的螢幕**：籠子裡擋著（ADR-0353 PR 7c 的截圖實測），這裡沒有改。
- 還沒在真的電腦上試：一般與可以跑程式的資料夾各看一張、接近 4 MB 的要多久、看的時候拿掉資料夾、主視窗那一句看不看得完整。也還沒用真的模型看過。都要先問維護者。

## 測試

- 小幫手：`tests/unit/local_helper/`（`test_local_helper_operations.py`、`test_local_helper_cage_files.py`、`test_local_helper_connection.py`、`test_local_helper_workspace_text.py`、`test_local_helper_approval_view.py`；只在 Windows：`test_local_helper_real_windows.py`、`test_local_helper_cage_files_windows.py`）。
- Touka：`tests/unit/test_local_files_tool.py`（什麼時候要、圖不進文字、原因怎麼說）、`tests/integration/test_local_bridge_router.py`（哪一件可以比較大）、`tests/unit/test_tool_images_security.py`。
- 兩邊一起：`tests/unit/test_local_protocol_parity.py`、`tests/unit/local_helper/test_local_run_both_sides_security.py`。
- 畫面：Vitest 與 `ToukaChat/e2e-real/see-images.spec.ts`、`project-folders.spec.ts`。

*Last Updated: 2026-12-31*

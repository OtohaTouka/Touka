# ADR-0330：設定頁看得到本機小幫手開放的資料夾，並能縮小範圍

- 狀態：✅ 已實作（2a：協議第 3 版、小幫手回報開放名單、配對的人在設定頁看清單、版本不符時說清楚是哪一邊；2b：協議第 4 版、設定頁拿掉與改成只能讀、已開放的直接回、包住上一層的說明）。一頁計畫由維護者核准（2026-11-24，總覽板第 103 項），細節設計審三輪；2b 由維護者 2026-11-25 核准（總覽板第 105 項）。
- 補註（2026-12-09）：[ADR-0353](0353-local-helper-runs-programs.md) 升協議第 5 版。舊小幫手送的舊格式照這裡的做法收下、回 409、記下版本不符（第 5 版的新欄位在模型裡是選填）；小幫手先打招呼，Touka 一律回自己的版號，比較新時小幫手再送一次只帶 `{protocol, helper_version}` 的 poll，讓 Touka 記下來。打招呼的格式永久不變，以後改版時設定頁照樣說得出是哪一邊舊。開放名單每筆多 `executable`；設定頁「改成只能讀」時一併改成不可執行。
- 補註（2026-12-09）：ADR-0353 PR 3b：設定頁對可以跑程式的資料夾按「改成只能讀」或「拿掉」，小幫手一律整筆拿掉、回 `removed`；Touka 改成照小幫手的回報更新設定頁的清單，不再只看請求的改法。名單回報的 `executable` 從小幫手 0.8.1 起可能是 `true`。
- 補註（2026-12-24）：[ADR-0376](0376-choose-souls-for-each-local-folder.md)：每個開放的資料夾要在 Touka 設定頁挑哪些靈魂能用，沒挑的都不能用；小幫手沒連上時也看得到還記得給誰、可以清掉。
- 補註（2026-12-26）：[ADR-0383](0383-internet-access-per-folder.md)：2b 的縮小多第三種 `no_network`（關掉那個資料夾的上網，回 `network: false`）；能不能上網走另一個回報入口，和開放名單共用修改次數。
- 補註（2026-12-26）：[ADR-0384](0384-workspace-settings-from-touka.md)：另有請求放寬的入口，小幫手跳視窗問過人才做；這裡的縮小不變。
- 補註（2026-12-31）：[ADR-0397](0397-tell-souls-what-changed.md) 修訂決定 2 的「只放記憶體」，見那一條下面。
- 日期：2026-11-24
- 決策者：維護者
- 相關：[ADR-0312](0312-local-helper-for-host-files.md)（本機小幫手第一版；本 ADR 修訂它的決定 3）、[ADR-0317](0317-local-helper-follows-touka-approval-mode.md)（配對鑰匙與蓋章；2b 修訂它的決定 1、2）、[ADR-0320](0320-ask-the-local-helper-to-open-a-folder.md)（開放請求；本 ADR 修訂它的決定 2、3 與「不採用」最後兩條）
- 影響範圍（2b）：`ToukaLocal/touka_local/`（`revoke.py` 為新檔；`protocol.py`、`signing.py`、`grants.py`、`open_request.py`、`operations.py`、`service.py`、`view.py`、`app.py`）、`ToukaLocal/install.py`、`ToukaProxy/src/models/local_bridge.py`、`src/utils/local_bridge_signing.py`、`src/services/local_bridge.py`、`src/routers/local_bridge.py`、`scripts/endpoint_auth_admin_required.py`、`ToukaChat` 設定頁（`useLocalFolderRevoke`、`LocalHelperFolderRow` 為新檔；`LocalHelperFolders`、`useLocalHelperFolders`、`LocalHelperOpenFolder`、兩份翻譯）
- 影響範圍（2a）：`ToukaLocal/touka_local/`（`folder_report.py` 為新檔；`protocol.py`、`grants.py`、`connection.py`、`service.py`、`view.py`）、`ToukaLocal/install.py`、`ToukaProxy/src/models/local_bridge.py`、`src/services/local_bridge.py`、`src/routers/local_bridge.py`、`scripts/endpoint_auth_admin_required.py`、`config/errors.json.example`（`LOCAL_HELPER_PROTOCOL_MISMATCH` 訊息）與重產的 `ToukaChat/src/lib/error_codes.ts`、`ToukaChat` 設定頁（`useLocalHelperFolders`、`LocalHelperFolders` 為新檔；`LocalHelperTab`、兩份翻譯）

## 背景

試用時，維護者在設定頁請小幫手開放一個資料夾，Touka 說沒有開放，小幫手主視窗卻顯示開放中：那個資料夾早就開放了，重疊所以被拒絕。設定頁看不到小幫手開放了哪些資料夾，只能到小幫手主視窗看；小幫手 0.4.0 退到背景後，主視窗平常是收著的。

## 決定

### 1. 協議第 3 版；2b 再升第 4 版

- 輪詢的請求與回應欄位都不變，只改版本號。舊小幫手送 `protocol: 2` 通過欄位驗證，在 handler 收到 409，變成「版本不符」；不會因為新欄位被 422 擋下而被當成離線。
- Touka 在驗過權杖、回 409 之前，記下小幫手送來的版本號（只收 1～99）。`/status` 多一個欄位 `version_problem`：20 秒內有版本不符的輪詢、而且現在不是連線中時，是 `helper_older` 或 `touka_older`，否則是 `null`；換配對時清掉。只有權杖對的小幫手留得下紀錄。這不是敏感資訊，其他管理員看到也沒關係。設定頁據此說要重裝小幫手還是更新 Touka，不再顯示「小幫手沒有開著」。
- 小幫手分不出是自己舊還是 Touka 舊，主視窗的說法（`view.py`）與 `LOCAL_HELPER_PROTOCOL_MISMATCH` 的訊息改成兩種都說：先重裝小幫手，重裝後還是這樣就是 Touka 要更新。
- 2b 會改到工作與結果的格式，到時再升第 4 版：2a 之後的 dev 就有一個能安裝的第 3 版小幫手，兩個版本混用時也由 `version_problem` 說清楚，不會收到不認得的工作或結果。

### 2. 小幫手回報開放名單：`POST /local-bridge/folder-report`

- 認證同輪詢：小幫手權杖，只代表這條通道，不轉成身分（禁令 16）。回 200（小幫手只把 200 當成送到）。
- 內容 `{protocol, instance, revision, exposed, folders, omitted}`，每筆 `{name, path, writable, usable}`。
  - 最多 `MAX_REPORTED_FOLDERS = 64` 筆；名稱 300 字、路徑 `MAX_REPORTED_PATH_CHARS = 1024` 字以內；不收控制字元、改變顯示方向的字元與單獨的代理字元。不收的字元是同一份 `UNSAFE_TEXT_PATTERN`（Touka 的 `models/local_bridge.py` 是準，小幫手另存一份，parity 測試核對）。
  - 小幫手送出前先照同一組規則過濾，不合的與超過 64 筆的只算進 `omitted`：手改過的名單有一筆壞資料，整份也不會被拒。設定頁說「還有 N 個沒列出，請看小幫手主視窗」。
- `instance` 是小幫手每次啟動產生一次的亂數；`revision` 是這次啟動以來名單存檔成功的次數（`GrantBook.revision`）。Touka 收到不同的 `instance` 一律取代；同一個 `instance` 只收不比手上舊的（相同的是重送）。較舊的照樣回 200、不存：小幫手比的是「上次送成功的修改次數」，下一次變動或重送就會補上。
- 什麼時候送（`touka_local/folder_report.py`，只在輪詢的執行緒）：輪詢成功之後，名單變了、這次連線還沒送成功過（剛連上、重連、換配對）、或距上次送成功滿 30 秒（暫停中可能因為隨身碟拔掉而變）。送失敗等 30 秒再試，不是每一輪都重送。小幫手被看見（exposed）時照送，並註明。送不出去不影響輪詢。
- 清單從 `GrantBook.snapshot()` 拿：修改次數和名單在同一把鎖裡一起取，鎖外才算每一筆現在能不能用。`usable` 讀開放資料夾本身與它的每一層上層，和模型的 `list`、主視窗的暫停判斷相同。
- Touka 只放記憶體（重啟就沒有），換配對時清掉，別的配對世代的回報丟掉。
  - 補註（2026-12-31）：完整名單與路徑仍只放記憶體。ADR-0397 起，另外存每個資料夾的路徑指紋、名稱、能做什麼、能不能上網、給了哪些靈魂與改變的時間，用來告訴靈魂；不存路徑，不影響判斷。

### 3. 配對的人本人看清單：`GET /local-bridge/folders`

- 人類管理員（`require_admin_human`），而且是產生配對碼的那位（和開放請求共用同一個比對，ADR-0312 決定 5）：別人回 403 `LOCAL_HELPER_NOT_PAIRED_HUMAN`，沒配對回 409 `LOCAL_HELPER_NOT_PAIRED`。登記在 `endpoint_auth_admin_required.py`。
- 回 `{state, exposed, folders, omitted}`：`state` 是 `offline`（小幫手沒連線）、`waiting`（連線中還沒收到回報）、`stale`（超過 75 秒沒有新的回報）或 `ok`，只有 `ok` 時有清單。
- 回應帶 `Cache-Control: no-store`。不放進 `/status`：其他管理員也看得到 `/status`。端點與服務都不把清單內容寫進日誌（測試釘住）。
- 設定頁（`LocalHelperFolders`）：配對了、小幫手開著時顯示；每筆有名稱、完整路徑（可以選取複製）、「只能看」或「可以改」、暫停中的標記；被看見時警告；寫明以小幫手主視窗為準，並說怎麼叫出主視窗（從桌面或 `%LOCALAPPDATA%\ToukaLocal` 開 `ToukaLocal.cmd`）。每 10 秒更新；不是配對的人看到一句說明，之後不再重複讀。清單只放在記憶體，不存進瀏覽器。

### 4. 2b：拿掉、改成只能讀；已開放的直接回；包住上一層的說明（協議第 4 版、小幫手 0.6.0）

- **拿掉、改成只能讀**：`POST /local-bridge/folders/revoke`，參數 `{name, path, change}`（`change` 只能是 `remove` 或 `read_only`；名稱、路徑照回報的上限與不收的字元），人類管理員而且是配對本人、信任的 Origin，登記在 `endpoint_auth_admin_required.py`。
  - Touka 送一件 `revoke` 工作，用配對鑰匙蓋章：`act` 是 `revoke`、`by` 是 `owner_request`、另帶 `change`，`digest` 是路徑的指紋、`shown` 是名稱的指紋（都是 ASCII；Touka、小幫手與 e2e 用同一組固定測資核對）。和開放請求、清單的章不能互用。等 30 秒；交出去就可能已經做了，之後的逾時、離線、換配對一律是「不確定有沒有改」。
  - 小幫手（`touka_local/revoke.py`）驗章：欄位正好三個、型別、長度、單獨的代理字元、章與兩個指紋，一次性號碼只能用一次（和開放請求共用一份）。再由 `GrantBook.shrink` 在名單的鎖裡找名稱（不分大小寫）與路徑都對上的那一筆，找不到回 `not_found`；拿掉，或改成只能讀（已經只能讀就不寫檔）。沒有任何輸入能讓資料夾變成可以改或讓名單變多。不跳視窗、不算停收；被看見時和其他工作一樣回 `helper_exposed`。紀錄檔只寫名稱，主視窗說「Touka 設定頁拿掉了『X』」或「…改成只能看」。
  - 成功時回名稱與 `removed` 或 `writable`，另帶存檔後的 `instance` 與 `revision`：Touka 同步改記憶體裡的清單與修改次數，縮小之前就在路上的舊回報晚到會被丟掉；手上的回報已經比這次縮小新（之後又在主視窗改過）時照它不動；`instance` 不同（小幫手剛重開）就清掉清單，回到「正在等小幫手回報」。小幫手回的錯誤代碼只認 `not_found`、`helper_exposed`、`bad_signature`、`needs_new_pairing`、`io_error`，其他代碼、格式不對與成功卻帶代碼的一律說「不確定有沒有改」（`bad_result`）；交出去之後的逾時、離線、換配對是 `result_unknown`，同樣說不確定。
  - 設定頁（`LocalHelperFolders`、`LocalHelperFolderRow`）：可以改的有「改成只能看」（和清單、主視窗同一個說法），每一列都有「拿掉」，按了先確認（區塊裡的「確定／取消」按鈕；repo 沒有共用的確認對話框元件）；被看見時沒有按鈕；送出中寫「正在請小幫手改」；成功後馬上重讀清單；送出中或已有結果時小幫手斷線，結果照樣顯示。加回或改回可以改仍要到主視窗。
  - 主視窗「復原」遇到那個資料夾已經拿掉、只能讀或暫停中的搬移，另外算（`grant_gone`），並說先加回、改回可以改（或接回隨身碟）再按一次。
- **已開放的直接回**：開放請求的路徑等於或在某個開放資料夾裡面（只比路徑文字，含暫停中的；只有手改名單才會重疊，那時選最深的；多出來的那幾段有受保護的名稱或系統資料夾就不算，照舊跳視窗），小幫手不跳視窗、不算停收，直接回 `already_open` 與名稱、權限、`usable`（讀那個資料夾本身與它的上層，和 `list` 相同，不在服務的鎖裡讀）。停收與驗章、一次性號碼照舊在前面。設定頁說「已經在開放的『X』裡面」，並提醒裡面的 Git 專案、連結與受保護的名稱仍然用不了。
- **包住已開放資料夾的上一層**：照舊跳視窗，是「不能開放」那種（原因 `contains_open`），視窗寫包住了哪些、要開放這一層至少要先拿掉它們。只比路徑文字，不讀磁碟。人按「知道了」或時間到後，回報 `not_opened`／`no_decision` 時帶 `{contains: [...]}`（最多 64 個名稱）；設定頁說「沒有開放：這一層包住了已經開放的…」。沒有包住的請求照舊不帶資料。
- 這兩種回覆只看名單字串，名單本來就給配對本人看；探不出名單以外的位置。其他位置仍一律跳視窗、只回 `not_opened`。

## 後果

- 開放資料夾的完整路徑第一次常駐在 Touka（記憶體）。路徑裡有使用者名稱，算個人資料：只給配對本人；不給模型、工具結果、日誌、聊天串流、瀏覽器儲存與 HTTP 快取。模型的工具照舊只看得到名稱。
- 被攻破的 Touka 多知道開放資料夾在電腦上的位置（它本來就能用工具讀這些資料夾的內容）。它可以不理會或亂顯示回報，影響只在設定頁；小幫手照自己的名單做事，名單仍在使用者電腦上、Touka 換不掉（2b 之後能縮小，見下）。
- 假冒小幫手的程式要有小幫手權杖才能回報；最壞是設定頁顯示錯的清單。
- 已接受的風險：Touka 沒開時佔住同一個埠的程式（ADR-0312 已接受它拿得到權杖）現在也會收到完整路徑清單。
- 2b：被攻破的 Touka 有鑰匙，可以把名單全部拿掉或改成只能讀，小幫手少做事；被拿掉的資料夾在主視窗「復原」會跳過（另外計數並說明），要先加回（同名）或改回可以改才能復原。拿到鑰匙檔的人可以在 Touka 沒開時默默清空名單。
- 單獨的代理字元在縮小名單的參數驗證就擋下、不會送出；但 FastAPI 預設的 422 回應編不出這個字元，實際回的是 500（所有端點都一樣，既有行為）。

## 不採用

- **清單放進輪詢的請求**：新欄位一定要帶時，舊小幫手會收到 422、被當成離線，設定頁也說「沒有開著」。改成另一個端點，輪詢欄位不變。
- **清單放進 `/status`**：其他管理員也看得到 `/status`，而完整路徑只給配對本人。
- **只用修改次數判斷新舊**：小幫手重開後從 0 算，Touka 會一直拒收新清單。加上每次啟動不同的編號。
- **請求上一層時核准後合併**（2b）：被併進去的資料夾在主視窗「復原」會失效，名稱可能被新的一層沿用，權限也會被默默改掉。
- **2a、2b 都用協議第 3 版**：兩個 PR 之間能安裝的版本混用時，會收到不認得的工作或結果。

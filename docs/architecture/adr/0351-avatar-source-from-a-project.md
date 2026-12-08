# ADR-0351：靈魂的形象來源掛在專案上

- 狀態：✅ 已實作（PR 3 後端；PR 4 前端會補決定）
- 日期：2026-12-08
- 決策者：維護者（總覽板第 188 項回「188 全部照建議」：1甲 家對話直接掛專案裡的形象檔與圖片；第 189 項回「189 全部照建議…」，皆 2026-12-08）
- 相關：[ADR-0332](0332-dedicated-project-space.md)（專用空間）、[ADR-0341](0341-git-visible-and-usable.md)（不跟隨連結讀專案、`hidden_file`、每人同時一個）、[ADR-0348](0348-artifact-frame-chat-signal.md)（成品框的對話狀態與點擊，PR 4 修訂）、[ADR-0276](0276-heartbeat-session-scope.md)（範圍版本）、[ADR-0306](0306-home-handover-state.md)（家紀錄：重置清除、刪靈魂前檢查、個資匯出）
- 影響範圍：ToukaProxy 新 `routers/avatar.py`、`services/avatar_source.py`、`services/project_images.py`、`utils/avatar_sources_db.py`、`models/avatar.py`；`utils/async_db.py`（新表、失效與家紀錄清單、刪專案）、`routers/ui_sessions.py`（刪專案）、`services/git_read.py`（`_hidden` 改名公開為 `hidden_file`）、`utils/one_at_a_time.py`（每鍵名額可大於 1）、`services/avatar_service.py`（公開圖片類型清單）、`main.py`、`errors.json.example`、`gdpr_export_service.py`（只匯出自己設的列）；前端只有錯誤碼、翻譯與產生的 `api.ts`

## 背景

Touka 娘交給 ToukaGame 開發（第 188、189 項）：ToukaGame 在自己的專案裡寫形象程式、放生成的圖，Touka 娘只負責扮演。原本形象只能是 Touka 娘自己在回覆裡貼出的成品，ToukaGame 做的形象沒有路送進 Touka 娘的家對話；成品也只能用嵌在程式裡的圖片，一張圖嵌進回覆會變成幾十萬字、每回合重送。

## 決定

1. **形象來源＝一個靈魂、一位人類，指到那位人類自己的一個專案**：新表 `avatar_sources(agent_id, owner_user_id, project_id, scope_version, updated_at)`，主鍵（靈魂, 人類）。靈魂用正式 ID（換家照用）。別人設的看不到，各設各的。
2. **誰能設**（`PUT /ui/avatar-source`，清掉是 `DELETE`）：人類，而且擁有這個靈魂（`owned_agents`）或是人類管理員；靈魂、管理員代打、診斷身分不行。靈魂要用正式寫法（舊前綴、不認得的、不是靈魂的拒絕，同設家）。專案必須是**設的人自己的**（`owner_user_id` 相同；沒有主人的舊專案不行），在專用空間裡（結構層 `ok`、資料夾真的在），過共用專案根閘門（`structural=True`），沒有被別的專案綁著。不合格照原因回 403／422／409。寫入時在同一個交易裡再確認專案還是設的人的（檢查完到寫入之間被刪或換主人就不寫、回 403），不留指到別人專案的列。
3. **讀**：`GET /ui/avatar?agent=&since=` 回清單：入口程式內容、圖片（名稱、大小、sha256）、略過的與原因、版本。`since` 和版本相同時只回版本（`changed: false`）。`GET /ui/avatar/image?agent=&name=&hash=` 逐張回圖片：名稱要在目前清單裡（只比逐字，不做路徑處理），內容編號不符回 409 `AVATAR_IMAGE_CHANGED`（畫面**不帶 `since`** 重抓清單）；回應帶 `X-Content-Type-Options: nosniff`、`Cache-Control: no-store`，合約寫明是 png／jpeg／webp。
4. **每次讀都重新檢查專案**：還是那位人類的、還在專用空間、過閘門、沒被別的專案綁。沒設或已失效回 404 `AVATAR_SOURCE_NOT_SET`；專案不能用回 409 `AVATAR_SOURCE_UNAVAILABLE` 帶原因（`not_your_project`、`not_dedicated_space`、專用空間結構層的原因（例如 `project_linked`）、`folder_missing`、`root_refused`、`folder_taken`，或形象資料夾的問題）。專案沒有「換主人」的路，但刪掉後別人能用同一個編號重建，所以比主人而不是只看列在不在。專案根只讀一次：閘門自己讀到的根和結構層檢查用的不同（兩次讀之間被改過）就當 `root_refused`。這些檢查和讀檔一起算在第 8 點的名額裡。
5. **形象資料夾**：專案根的 `touka-avatar/`，只看第一層（子資料夾與其他檔案不理），全程不跟隨連結（`git_list`、`project_lstat`、`project_read`）。入口 `index.jsx`：最多 256 KB（和 React 成品原始碼一樣）、要是 UTF-8、不能是硬連結或金鑰類內容；缺了、太大、不是文字、是連結整個回 409 帶原因；`touka-avatar` 本身是連結回 `folder_unreadable`。資料夾第一層最多 500 項（含不理的檔案）。
6. **圖片**（共用讀圖函式 `services/project_images.py`，之後生圖的參考圖與看圖也用）：只收 png、jpg、webp，副檔名和檔頭都要對、而且是同一種；單張上限 `MAX_PROJECT_IMAGE_BYTES` 4 MB 只在這裡定義；硬連結、金鑰類檔名或內容、Touka 的密碼檔名當成看不到（`git_read.hidden_file`，和讀 git 同一份）。形象最多 60 張、合計 24 MB（Gemini 1K PNG 約 1～2 MB，分層加表情約 20～40 張）；超過的、不是圖片的、是連結的、讀不了的略過並列在清單的 `skipped`，不讓一張壞圖擋掉整個形象。硬連結和名稱不是合法 UTF-8 的（Linux 的非 UTF-8 位元組、Windows 的孤立代理字元）在掃描時就略過、不佔張數與總量；怪名稱照 `backslashreplace` 跳脫後才列出（原本會讓整份回應編不出來）。
7. **版本與快取**：版本只看名稱、大小、修改時間、ctime、裝置、inode、連結數（不讀內容）；內容編號依同一組值加專案根快取（最多 512 筆），沒變的圖不重讀。連結數放進來，事後被做成硬連結的圖會重讀、被略過；ctime 放進來，原地改寫再用 `utime` 改回修改時間（`cp -p`、解壓縮保留時間也是）在 POSIX 上照樣換版本。圖片端點每次重讀內容，讀到的編號改記進快取：Windows 的 ctime 是建立時間認不出原地改寫，靠這一步讓 409 之後的下一份清單拿到新編號，不會卡在舊編號一直重抓。
8. **同時數**：清單每人同時一個、圖片每人同時 4 個（`OneAtATime` 加了每鍵名額），滿了 429 `AVATAR_SOURCE_BUSY`；工作被 shield，斷線時照跑完才放名額。
9. **什麼時候失效**（列的範圍版本是 1／0 旗標，和前情、換家紀錄同一套）：同名重建、還原備份時設 0（當成沒設，重新設定改回 1）；重置靈魂時清除（列進家紀錄的清除清單）；刪靈魂（解除綁定）、刪專案、刪使用者的專案（含刪帳號、清自己的資料；那位人類設的列全部刪，連指到已不存在專案的列）時刪列。**刪靈魂前的檢查與重置後的自檢不數這張表**：列可能是共同擁有者或人類管理員設的，不該擋主人刪靈魂，而且刪靈魂的解除綁定會刪掉、同名重建時失效，不會留給新靈魂。換家不影響。個資匯出隨家紀錄寫進 `agents/<id>/home_handover.json`，只給匯出的人自己設的列。
10. **錯誤碼**：`AVATAR_SOURCE_NOT_SET`（404）、`AVATAR_SOURCE_UNAVAILABLE`（409）、`AVATAR_SOURCE_BUSY`（429）、`AVATAR_IMAGE_NOT_FOUND`（404）、`AVATAR_IMAGE_CHANGED`（409）；翻譯在 `error.avatar_source.*`（使用者頭像已經用了 `error.avatar.*`）。

## 為什麼這樣選

- 掛在專案上，ToukaGame 改了檔她那邊就更新；圖片逐張抓、依內容編號快取，回覆裡不用嵌圖。
- 只限設的人自己的、專用空間的專案：形象程式會在家對話的預覽框裡跑，來源要是那位人類自己能管的地方；專用空間有結構檢查與不跟隨連結的讀法可以沿用。
- 列進家紀錄而不是另開一套清理：重置、個資匯出一次接上；刪靈魂前的檢查不數它，因為列可能是別人設的，而刪靈魂本身就會清掉。
- 略過壞圖而不是整個拒絕：靈魂寫錯一張圖時畫面照樣能顯示，`skipped` 說得出是哪張、為什麼。

## 修不到的

- **共同擁有的靈魂**：重置時全部人（含人類管理員）設的形象來源一起清。被拿掉擁有權的人的列不會馬上清（讀不到，重置或刪靈魂時清）。
- **版本只看檔案摘要**：Windows 上原地改寫再改回修改時間時版本不變，`since` 會回 `changed: false`；圖片端點回 409 之後畫面要不帶 `since` 重抓，才拿得到新編號。圖片端點每次都重讀並比內容編號，不會給出和清單不一致的內容。
- **全系統沒有讀檔名額**：每人清單一個、圖片 4 個，但沒有像讀 git 那樣的全系統上限；檢查專案時的路徑解析在事件迴圈上做（和讀 git 的端點一樣）。要擋多帳號同時大量讀，之後再加全系統名額。
- **入口讀取與清單不是同一瞬間**：掃描與讀內容之間檔案被換掉，清單可能是新舊混合；下一次輪詢會更正。
- **前端怎麼用**（Blob 送進框、記住檢視、重新整理時機）在 PR 4 補進本 ADR。

## 後果

- 每次讀清單都要列資料夾、對每張候選圖做 lstat；圖片內容只在摘要變了時重讀。
- 專案可以被設成形象來源後再搬走或刪掉；下次讀時說明原因，不會讀到專用空間外。

## 驗證

- `tests/unit/test_project_images.py`：三種圖都收並算 sha256；副檔名與檔頭不符、名單外、沒有副檔名不收；上限；硬連結；連結（路上與最後一段）；不安全的段落與 8.3 短名。
- `tests/unit/test_avatar_source_security.py`：主人設定與讀清單、`since` 相同不給內容；換圖換版本與編號；原地改寫再改回時間，409 之後的清單拿到新編號；沒變的圖不重讀；子資料夾與其他檔案不理；太大、不是圖片、硬連結（不佔張數）、名稱不是 UTF-8、太多、合計太大略過並說原因，略過的圖片端點不給；資料夾剛好到上限還收；形象資料夾、入口、圖片是連結（這台 Windows 不能建 symlink 時略過，Linux CI 跑）；入口缺、資料夾缺、入口太大、不是文字說原因；圖片端點的內容與標頭、編號不符 409、只給清單裡的名稱；誰能設（陌生人、靈魂、管理員代打、不認得或舊寫法的靈魂、別人的專案、一般專案）；各看各的；閘門拒絕、兩次讀到的根不同、被別的專案綁、資料夾不見都不用；寫入時再確認專案主人；刪專案、刪使用者的專案（含孤兒列）、同編號換主人、搬出專用空間、重置（刪靈魂前的計數不含）、同名重建、還原、刪靈魂；換家不影響；忙碌 429；每人 4 個名額；路由有掛上、名額與圖片類型。
- `tests/unit/test_gdpr_export.py`：個資匯出的形象來源只有自己設的列。
- `tests/unit/test_hook_config_change_security.py`：設定與清掉形象來源分在「聊天、對話與專案資料」。

## 還原

把 `avatar_router` 從 `CORE_ROUTERS` 拿掉即停用（表與列留著，不會被讀；重置、刪靈魂、刪專案照樣清）；要整個移除，再拿掉 `async_db` 清單裡的 `avatar_sources` 各行與建表、刪專案與刪使用者專案時的呼叫。

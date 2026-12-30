# ADR-0392：專案的圖用登入身分拿來顯示

- 狀態：✅ 已實作
- 日期：2026-12-29
- 決策者：維護者（2026-12-29 核准「Touka 要做得到 Claude Code 的工作」第三批的計畫，這是其中的 P1）
- 相關：[ADR-0351](0351-avatar-source-from-a-project.md)（讀專案的圖）、[ADR-0363](0363-soul-basic-tools.md)（`@檔案` 讀一個文字檔）、[ADR-0378](0378-project-folder-on-the-users-computer.md)（資料夾在使用者電腦上）、[ADR-0293](0293-agent-folders-no-follow.md)（不跟隨連結）
- 修訂：[ADR-0294](0294-no-auto-load-external-resources.md)（決定 2：有專案的對話裡，相對路徑是專案的檔案）
- 影響範圍：ToukaProxy `services/project_images.py`、`routers/project_files.py`、`middleware/layers/context.py`、`main.py`（CORS 露出一個標頭）、錯誤碼 `PROJECT_IMAGE_BUSY`；ToukaChat 新 `hooks/useSignedPicture.ts`、`lib/projectPictures.ts`、`lib/providers/ProjectPicturesScope.tsx`、`components/markdown/ProjectPicture.tsx`、`components/ui/PictureDialog.tsx`，改 `lib/markdownImagePolicy.ts`、`components/markdown/SafeMarkdown.tsx`、`components/chat/MessageItem.tsx`、`components/projects/ProjectSidebarView.tsx`、`lib/export-utils.ts`、`hooks/useProjects.ts`（下載專案改用共用的存檔）、`hooks/useAvatarSync.ts`、`app/page.tsx`、翻譯

## 背景

靈魂在專案裡畫了圖、存了截圖，使用者在 Touka 裡看不到：回覆裡寫圖片的路徑會變成破圖，檔案清單裡的圖也點不開，要下載整個專案。網頁的 `<img>` 不會帶登入，所以不能直接把網址放進去。

## 決定

1. **後端一個端點給一張圖**：`GET /v1/ui/projects/{id}/image?path=&since=`。誰看得到專案的判斷和檔案清單相同；資料夾的檢查和 `file-text`、git 畫面同一條（`readable_root`）。讀檔走現有的 `ResourceManager.project_read`：不跟隨連結、開檔前後比對同一個檔；硬連結、金鑰類的檔名或內容不給。
2. **只收五種**：PNG、JPEG、WebP、GIF、SVG，副檔名和內容要是同一種，最大 20 MB。給模型看的與形象照舊只收前三種、4 MB。
3. **被拒的原因只有四種**：`missing`、`too_large`、`not_image`、`not_allowed`。連結、硬連結、金鑰與寫法不對的路徑都是 `not_allowed`，不分開說。
4. **SVG 不能在 Touka 的身分下跑程式**：回應帶 `Content-Security-Policy: …; sandbox` 與 `nosniff`；網頁只放進 `<img>`，而且一律變成 `data:` 網址。`<img>` 裡的 SVG 不跑程式、不載入外部檔案；`data:` 在新分頁打開也不是 Touka 的來源（`blob:` 是）。存檔存成一般檔案，不照 SVG 開。
   - **上次沒畫完的先不畫**：內容太重的向量圖能讓整個分頁停住，重新整理又自動畫一次，使用者就進不來了。所以開始畫之前在這個瀏覽器留一個記號，畫好、打不開或捲走時拿掉。載入事件、過了幾個畫格都不能當成畫好：用遮罩的圖，兩個都過了才停住。所以只認停住的網頁做不到的事：瀏覽器說這張已經畫到螢幕上（Element Timing），或這一頁還能處理切走、重新整理、關掉；沒有前者的瀏覽器就等後者。記號還在，下次只說「這張圖上次沒有畫完，可能會讓網頁停住」，按「再試一次」才畫。點陣圖不必：量過很大的 PNG，不會停住。
   - 向量圖放大不會糊，縮圖一律照縮圖的高度畫；只寫比例、沒寫大小的才不會變成一小張。
5. **沒變就不重傳**：回應帶版本（`X-Touka-Image-Version`，由檔案編號、大小、修改時間算出，不露出原值）。帶 `since` 來問、還是同一份就回 204。先確認是一般檔、檔名可以給，才答「沒變」；版本用真正讀到的那一份算。不用 `ETag`：路上的代理可能改寫它。
6. **每人同時 4 張**，查權限也算在內，滿了回 429 `PROJECT_IMAGE_BUSY`，網頁等一下再試。
7. **網頁抓圖只有一處**（`useSignedPicture`）：收 API 路徑，之後別的圖也能用；403、409 的說法現在是寫給專案的，別的圖要用時先補自己的說法。例外是靈魂拿出來的舊照片（[ADR-0277](0277-chat-conversation-search.md)）：走自己的 `useOldPhoto.ts`，伺服器只給一般圖片（沒有 SVG），所以那裡用 `blob:`。
   - 捲到才抓，同時 3 張；同一張有幾處要看也只抓一次；沒人要了就中止。
   - 看過的留在這個分頁的記憶體，合計最多約 64 MB，超過就丟最久沒看的；還在畫面上的不丟。
   - 有工作結束、打開放大畫面、按「再試一次」時才問有沒有換過。那時不在畫面上的圖，捲回來時再問。
   - 明確被拒就把圖拿掉；連不上時留著已經顯示的。登出、換帳號、換後端時全部清掉，還在畫面上的重抓。
8. **回覆裡怎麼寫**：Markdown 圖片，路徑相對於專案資料夾。有協定、以 `/` 開頭、含反斜線或控制字元的都不是專案的路徑，照 ADR-0294 判斷，所以外部網址照舊不載入。跑出專案的路徑不送請求，直接說「路徑不在這個專案裡」。檔名有空白時要用 `<>` 包住。
9. **每一種看不到都用文字說**，不是破圖：找不到、太大、不是看得懂的圖、不能顯示、沒有權限、資料夾在電腦上、讀不到、打不開、上次沒畫完。後面帶著靈魂寫的說明與路徑，找得回來的有「再試一次」。
   - 不是專案路徑的圖（例如寫成完整路徑）和沒有專案的對話，載入失敗時不猜原因、不說檔案壞了：前者提醒專案裡的圖要從專案資料夾寫起，後者提醒專案裡的圖要在有專案的對話才看得到。
10. **放大畫面整頁只有一個**（`PictureDialog`），由 `ProjectPicturesScope` 放：回覆捲出畫面被卸載時不會跟著關。可以看原尺寸、存檔；關掉後焦點回到原來那張圖。
11. **打開對話時底部不跳**：不知道長寬之前先佔住縮圖最高的高度，載入後只會變矮。寫的時候和寫完的那一刻不重抓、不換掉圖片元件。
12. **圖是檔案現在的樣子**：檔案時間比回覆寫完晚 5 秒以上，圖下面寫「之後改過」。寫完的時間取兩種裡最晚的：回覆存下的時間、各步驟做完的時間。晚一點才接回的回覆（[ADR-0364](0364-turn-checkpoints.md)）存的是那一輪開始的時間，只看它的話，步驟裡剛畫好的圖也會被標。
13. **告訴靈魂**：專案在 Touka 裡時，專案說明多一段怎麼寫、收哪幾種，並請它每一輪用新檔名。資料夾在使用者電腦上時不說，因為網頁看不到。

## 已知限制

- 看到的是現在的檔案，不是當時的。背景程式改了檔而沒有工作結束時，要打開放大畫面才會更新。
- 「之後改過」比的是 Touka 那台的檔案時間，和回覆存下的時間（你這台裝置的時鐘）、各步驟做完的時間（Touka 那台的）裡最晚的。你的裝置快了就可能漏標。圖不是在有完成時間的步驟裡畫好的（例如背景指令在最後一個步驟之後才畫完），而你的裝置慢超過幾秒、或那則回覆是晚一點才接回的，沒有人改過也會被標。內容沒變、只有時間變了也會標。
- 對話換過專案時，舊回覆的路徑會對到新的專案：多半變成「找不到」，剛好同名就顯示新專案的那張。
- 內容很重的 SVG 第一次還是會讓分頁變慢或停住，檔案大小擋不住；停住時要自己關掉分頁再打開。記號只記得圖出現在畫面上之前就停住的，出現之後才變慢的（例如動畫）下次照樣會畫；圖載入好時分頁在背景，或停住前後切到別的分頁，記號可能已經拿掉，下次會再停住一次。另一個視窗正在畫同一張（沒有 Element Timing 的瀏覽器是正開著同一張），或瀏覽器當掉過，會被當成沒畫完，按一下就好。只在 Chromium 試過。
- 寫成 `D:/…`、`D:\…` 或 `file:` 的完整路徑，仍顯示「外部圖片（未載入）」，沒有說明與路徑：有協定的一律照外部圖片判斷（決定 9 的提醒只給沒有協定、以 `/` 開頭或含反斜線的）。
- SVG 裡引用的別張圖不會載入，那一塊是空的或一個小破圖圖示；要看得到，得把圖直接放進 SVG。
- 第一次往上捲舊對話時，圖比較矮的地方，下面的字會往上跳一下；看過一次就不會。
- 一則很長的回覆裡看過的大圖，在那則離開畫面之前都留在記憶體，可能超過 64 MB。
- 後端每人 4 張只管到讀完檔，不含送出去的時間；連線很慢時，同時留著的可能更多。
- 圖裡畫了什麼不檢查：截圖拍到的內容看得到，和下載專案一樣。
- 資料夾在使用者電腦上的專案、沒有專案的對話都看不到專案的圖。
- 最後一則回覆比畫面高時，打開對話停在那一則的開頭（原本就這樣，和圖片無關）。
- 檔名有空白又沒有用 `<>` 包住時，Markdown 不當成圖片，畫面上是那一行原本的字。
- 只在 Chromium 實際跑過；Safari、Firefox 沒有測。

## 退回舊版

不改資料庫、不搬資料。還原這個 PR 就回到以前：回覆只存那一行 Markdown，舊回覆的圖變回破圖，專案裡的檔不受影響。

## 驗證

- `tests/unit/test_project_picture_security.py`、`test_project_place_security.py`、`test_project_space_commands_security.py`。
- ToukaChat：`useSignedPicture.test.ts`、`ProjectPicture.test.tsx`、`ProjectPicturesScope.test.tsx`、`ProjectSidebarView.pictures.test.tsx`、`markdownImagePolicy.security.test.ts`。
- 實際驗證：`e2e-real/project-pictures.spec.ts`。

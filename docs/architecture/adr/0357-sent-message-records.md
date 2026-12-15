# ADR-0357：誰說的話，只看伺服器在送出那一刻寫下的紀錄

- 狀態：✅ 已接受（第二批 PR-B0；B1、B2 的授權清單會修訂這一份）。
- 日期：2026-12-15
- 決策者：維護者。
  - 12/15 07:10：授權清單只由審查員依維護者的原話維護，代理人只能指出是哪一則訊息。
  - 12/15 09:57 第 215 項回乙：還原只處理經過 Touka 還原功能的兩條路（網頁與命令列）。
  - 12/15 10:56 第 216 項回甲：核准第二批計畫第 21 版。
- 相關：
  - [ADR-0356](0356-auto-review-attended-project-turns.md)：新標準多一個條件（這一輪那則要有可用的送出紀錄），並修掉它列的「編輯 AI 的回覆」與「在別人那則的回覆上重新產生」兩條限制。
  - [ADR-0354](0354-review-breaker-per-turn-and-manual-task-list.md)：多一個轉人碼 `scope_changed`，和 `interjected` 一樣不計入熔斷。
  - [ADR-0355](0355-approval-card-stats.md)：`scope_changed` 進統計分類與卡上的第一句。
  - [ADR-0081](0081-resumable-stream-cursor-buffer.md)：重新產生不再建新的 user 節點。
  - [ADR-0352](0352-step-up-verification.md)：同一個原則——還原不悄悄放寬。
- 影響範圍：ToukaProxy 新 `utils/owner_message.py`・新 `utils/sent_messages_db.py`・`utils/async_db.py`・`models/session_persistence.py`（`PersistedStreamAdmission` 的 `typed`、`edited_from`）・`routers/ui_sessions.py`（專案寫入）・`services/dispatcher.py`・`services/dispatchers/group.py`・`tools/subagent_tools.py`・`services/attended_review.py`・`services/auto_reviewer.py`・`utils/review_codes.py`・`scripts/manage_backup.py`；ToukaChat `ChatProvider`・`StreamRegistryProvider`・`hooks/useChatStream.ts`・`lib/stream_tree.ts`・`MessageItem`・`lib/review_codes.ts`。

## 背景

ADR-0356 的新標準拿「這一輪那則」當你的話：清單裡的動作要它明確要求才放行。接下來的授權清單（B1、B2）更需要知道「這句話是不是維護者親口說的」。計畫審查第 10～13 輪一直找到新的繞法，根因是同一個：**想從存下來的對話樹推論作者**。對話樹由網頁整棵存回，能寫這段對話的人都能加節點、改文字、搬位置、換專案；再怎麼檢查樹的樣子，都只能證明它現在長這樣，證明不了是誰說的。

## 決定

1. **規則**：一則存下的訊息算某個人親口說的，只有一種來源——那個人從網頁開始一輪的交易裡，依網頁標明「這則是剛從輸入框送出的」，由伺服器寫下的送出紀錄；而且那一則現在的文字和紀錄的指紋相同。對話樹怎麼存、怎麼整理、誰最後存，一律不用來判斷作者；沒有紀錄的一律不算任何人說的。判斷集中在純函式 `utils/owner_message.py`，存取集中在 `utils/sent_messages_db.py`（測試守住別處不碰這張表、沒有改寫紀錄的 SQL）。
2. **什麼時候寫**：只在 `admit_ui_stream`，和開始一輪同一個交易；每一條都要成立：
   - 請求者是人類、版本相符、這則是目前位置的 user 節點（原本就有的檢查）；
   - 這一則是**請求者剛剛那次網頁存檔新增的**：存檔的鎖裡在記憶體記下誰存的、存完的版本、新增了哪些 user 節點（一次新增超過 2 個就不記，例如匯入）。重啟、或中間被別人、靈魂、剪裁存過，就不寫；
   - 網頁標了 `typed`（輸入框送出，含沒送達的插話在回合結束後自動送出），或標了 `edited_from`（改自己那則再送）。後者要求被改的那則有你的紀錄、文字沒被別人動過、專案世代相同、接在同一個位置。兩個都標、或都沒標，不寫。
   紀錄只存文字的指紋，不存文字；第一筆為準。寫紀錄出錯就退回紀錄，這一輪照常開始，只是不當成你說的話。
3. **重新產生沿用原本那則**：不送 `typed`、不寫新紀錄；那則是你在這段對話**全部紀錄裡最新的一筆**才算。不然別人把你很久以前的一句話搬到最後、再誘你按重新產生，就能讓它重新生效。
4. **在哪裡有效**：一句話的效力只認說那句話時的專案世代。`projects` 加 `scope_token`（隨機值）與 `scope_root`（換記號那一刻的資料夾）；建專案、換資料夾、刪掉重建、還原都換新記號，換回來也不會復活。寫專案時拿新資料夾和 `scope_root` 比，不和舊的 `root_path` 比；用到時兩者不同也不算，所以在沒有這個功能的舊版本換過資料夾也擋得到。每次啟動補上空的記號，空的永遠不相符。這兩欄不給用戶端。先後一律比 `review_seq` 這個共用序號，不用主機時間。
5. **每次用到都重讀**：狀態由伺服器寫進 ctx（請求本文進不了；子代理與群聊成員拿掉）。審查時問模型前讀一次，不成立就用原本的標準；問完模型、判了放行之後再讀一次，不成立就轉人，碼 `scope_changed`，花費照算、不計入熔斷。讀不到一律當成不成立。
6. **還原**：
   - 網頁還原本來就在覆寫前寫還原標記；命令列還原（`manage_backup.py restore`）現在也寫，放在**還原之後**的資料根（備份的 `.env` 會換掉現在這份）。標記放不進去就整個不還原，這時 `.env` 也還沒換。每寫完一個資料庫、結束時（成功或失敗）都重寫一次：Proxy 可能在途中重啟、先做了失效並刪掉標記。
   - 標記在的時候，任何送出紀錄都不算。下次啟動先失效再刪標記：清空送出紀錄、換掉每個專案的記號，提交前核對真的做到。
   - 還原進來的資料庫可能自帶觸發器：失效的第一件事是把自己那一個刪掉、用自己的字面常數重建；有認不得的觸發器就整個失敗、留下標記（維持「都不算」）。測試掃描原始碼，確認所有觸發器都登記了。
   - 還原之後要用，請再說一次。
7. **兩個前端修正**（不是安全前提，是修掉既有的錯）：改 AI 的回覆是就地修改，不再當成你的訊息送出；重新產生沿用原本那則，不再複製一則一樣的。

刪對話時由資料庫觸發器一起刪紀錄，涵蓋所有刪除的路徑與將來新加的。

## 和計畫不同的一點

計畫寫「換資料夾、刪專案也取一個序號」。B0 沒有地方存那個號碼，取了也沒有人讀，所以只在寫紀錄時取；B1 的清單撤銷要存 `revoked_seq` 時再取。

## 後果與已知限制

- 命令列還原的行為改變：下次啟動會跑和網頁還原一樣的失效（所有對話退出靈魂的搜尋範圍、前情與換家紀錄失效）。要用命令列搬家的人會看到這個差別，寫進 `docs/handover/deploy.md`。
- 偵測不到：直接換掉資料庫檔或整個資料夾、Docker 磁碟換回舊版、退回沒有這個功能的版本後在那邊還原（維護者接受，第 215 項乙）。網頁還原會換掉整份 `.env`，備份若是搬資料夾之前做的，下次重建容器會改掛舊資料夾，那裡沒有標記，也算這一類。
- 「網頁標明」是用戶端說的：拿得到你的登入憑證、照網頁格式送的程式寫得出紀錄（和 ADR-0356 同一條限制）。這裡擋的是**別人**把話塞成你的。
- 升級之前的訊息沒有紀錄：升級後第一次要重新產生舊訊息時，用原本的標準；再說一句就好。
- 沒有擁有者的對話（心跳自動建的家）照 ADR-0356 一直是原本的標準；這一份沒有放寬。
- 插話說的限制，下一輪的審查員仍然看不到（ADR-0356 的限制，這一份沒有改）。要一直有效的限制請寫成一則訊息或放進專案規則。
- 改過附件的訊息：指紋只算文字，附件換了看不出來。審查員本來就看不到附件內容。

## 驗證

`test_owner_message_security`、`test_sent_messages_security`、`test_restore_marker_security`、`test_attended_review_selection_security`、`test_attended_reviewer_security`、`test_attended_review_execution_security`、`test_dispatcher_resumable`；前端 `stream_tree.regenerate`、`ChatProvider.editRegenerate`、`StreamRegistryProvider.regenerate`；`e2e-real/regenerate-edit.spec.ts`。全部用假模型。

回復：`attended_review` 拿掉 `still_owned` 的條件就回到 ADR-0356 的判斷；新表與新欄位沒有別人讀，可以留著。

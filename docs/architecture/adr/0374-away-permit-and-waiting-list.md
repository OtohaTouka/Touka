# ADR-0374：離開許可與「等你回來」清單

- 狀態：🚧 實作中（第二批 D4a：「等你回來」清單 D4a-1 已實作；離開許可 D4a-2 還沒做；畫面在 D4b）
- 日期：2026-12-23
- 決策者：維護者（第二批計畫第 6 版，第 290 項「全部照建議」）
- 修訂：[ADR-0366](0366-presence-lapse.md)（「降級後沒跳卡就被拒的看不到」改成記進清單）、[ADR-0370](0370-card-waits-for-owner.md)（收回的卡記進清單）
- 影響範圍（D4a-1）：ToukaProxy 新 `utils/waiting_items_db.py`（表、觸發器、保留期）、新 `services/waiting_list.py`（要不要記、原因碼對照、預覽）、新 `models/waiting_list.py`、新 `routers/waiting_list.py`（`GET /ui/sessions/{id}/waiting`）；`services/tool_executor.py`・`services/approval_flow.py`・`tools/terminal.py`・`tools/builtin/`（`local_helper`・`local_terminal`・`system`・`evolution`）（記錄點）、`utils/async_db.py`（`SessionService.note_waiting`・`waiting_items`、建表、還原失效）、`utils/sent_messages_db.py`（`KNOWN_TRIGGERS`）、`utils/mcp_request_identity.py`（`USER_SCOPED_MCP_UNAVAILABLE`）、`main.py`

## 背景

B1a（ADR-0366）之後，你離開 1 小時或按「我先離開」，這一輪照沒人在場的規則繼續做：要人核准的動作直接拒絕，代理人改做別的事。你回來時只看得到最後的回覆，要翻整串工具紀錄才知道哪些事因為你不在而沒做，也看不出是等你一句話就能做，還是審查員認為不該做。

離開許可（D4a-2）會讓你離開前先准一張有範圍、有期限、有花費上限的許可。先做清單，是因為它不放寬任何東西，而且沒有許可也有用。

## 決定

1. **只記錄，不影響判斷**：能不能做、模型看到什麼，都在原本的地方決定好了才記。記不進去（資料庫忙、還原中、任何例外）只寫一行 log，拒絕照常回傳，內容一個字都不變。
2. **哪幾輪會記**（`waiting_list.lists_refusals`）：`turn_lapsed`（這一輪已降級）、`incognito is False`、`ui_persistent_turn is True`、不是群聊成員，全部成立才記。`incognito` 與 `ui_persistent_turn` 要剛好是這個值，欄位不見時不記。在場時的拒絕你當下就看得到；子代理、心跳、派工的 `turn_lapsed` 本來就是假。這一輪已經按了停止或被取代也不記。
3. **在哪裡記**：核准段最後的拒絕（`_clear_for_execution`）、審完才降級（`_clear_unless_stopped`）、因降級收回的卡（`_ask_human`）、你自己授權的 MCP 與你電腦上的指令（`execute_to_queue` 裡政策之前的兩種拒絕，`note_early_refusal`）、終端執行前重算時才降級（`terminal._policy_refusal`）；互審的驗證指令因降級收回的卡（`CommandApprover`）；執行器放行、工具自己才發現你離開了的三種：本機檔案（`local_files`，只記動作和位置）、送給小幫手之後才降級的電腦指令（Touka 最後不答應，或視窗等不到人按）、Manual 下你離開之後才叫的「自己跳卡的工具」（`request_skill_install`、`request_mcp_creation`）。不放進 `_emit_held`：它也用在停止，以及在場時審查員不准。執行器與互審先把拒絕送給畫面才記；工具裡面的（終端執行前、本機檔案、電腦指令、自己跳卡的工具）是記完才回。資料庫忙的時候，記一列最多等 1 秒左右就放棄（`PRAGMA busy_timeout`），不照 SQLite 預設的 5 秒。
4. **原因碼固定**（`WaitingReason`），畫面照碼翻譯；審查員的碼經既有的 `normalize_review_code`、`human_only_detail`，不另外分類。先後是底線、hook、審查員、其他，和核准卡統計（ADR-0355）一樣：

   | 碼 | 什麼時候 |
   |---|---|
   | `presence_lapsed` | 因為你離開才不做：審查員在沒人在場時不受理、只是因為沒有隔離而要人核准、收回的卡、審完才降級、你授權的 MCP、你電腦上的指令與檔案 |
   | `human_only` | 只有你能核准：底線 F1～F8、動態 shell |
   | `hook` | hook 要人確認 |
   | `breaker` | 審查員這一輪擋下太多次 |
   | `review_denied` | 審查員不准 |
   | `review_unavailable` | 審查員沒設定、忙線、失敗，或專案規則讀不到 |
   | `review_escalated` | 審查員或專案規則檢查交給人決定 |
   | `approval_required` | Manual 下本來就要人核准 |

   專用空間降級時，指令是先被改判成 `HUMAN_ONLY`（細項 `unisolated`）才拒絕的。照字面記，連 `ls` 都會顯示「只有你能核准」，所以 `unisolated` 記成 `presence_lapsed`。專用空間裡的動態 shell（例如 `$(…)`）降級後也是先算成沒有隔離，一樣記成 `presence_lapsed`；你回來之後它還是要你核准。
5. **記什麼字**：工具名，和最多 200 字的預覽，兩者都經 `command_preview.shown_command`（先遮金鑰、掃不完整的一段不給）。終端與你電腦上的指令記指令；其他內建工具只看 `action`、`scope`、`path` 三欄，不記內容；MCP 只記名稱。不存審查員寫的理由，它可能引用指令內容。
6. **存放**：表 `waiting_items`，一個動作一列。寫入用 `INSERT … SELECT … FROM user_sessions`：對話不在或沒有主人就 0 列，刪掉對話之後晚到的寫入不會留下東西。每段對話最多 200 列（刪最舊的），每列最久 30 天；過期的在啟動、寫入、讀取時順手刪，不加排程，讀取的 SQL 自己也帶時間條件。啟動與讀取時刪不掉（資料庫忙、還原進來的表長得不一樣）只寫一行 log，不擋啟動、不擋讀取。原因碼不認得的那一列讀取時略過：之後的版本多了新的碼、映像又退回來時，其他列照樣看得到。
7. **什麼時候刪**：刪對話、重置靈魂由觸發器 `waiting_items_follow_session` 在同一筆交易刪；還原備份後整張表換成空的（`forget_all`，`KNOWN_TRIGGERS` 登記過）。清除我的資料與刪除帳號會保留對話（只拿掉專案），清單跟著對話留著，最多 30 天。
8. **誰看得到**：`GET /ui/sessions/{id}/waiting` 只給對話主人本人。管理員、管理員代打、靈魂（含這段對話的靈魂與主人名下的）、Debugger 都是 403；沒有主人的對話誰都看不到。回應 `no-store`，路由等級是只看。

## 已知限制

- **不記的**：停止、無痕、群聊、VS Code 與不帶串流的請求；黑名單與角色授權的拒絕（你在場也一樣被拒）；子代理被拒的動作（會寫進它交回的報告）；自己跳卡的工具在等卡時降級（安裝技能、部署新能力的卡）；互審的驗證指令沒跳卡就因降級不執行的兩種（輪到它時已經降級、審查員看完才降級；互審的結果會寫沒有執行）；git 寫入在工具內部才發現降級的極短空檔。
- **「你離開了」可能不是唯一原因**：執行器剛好掉線時，沒有隔離也記成 `presence_lapsed`；你回來後再叫它做一次，會看到真正的原因。
- **預覽是靈魂寫的字**：畫面要當成不可信的純文字顯示，也不能餵回審查員當成你說的話（禁令 64）。
- **遮金鑰靠樣式**，和工具卡、指令列同一套；認不得的寫法照樣會存進你自己的對話資料庫，例如 `mysql --password 密碼`、`sshpass -p 密碼`、`curl -u 帳號:密碼`、`--api-key 值` 這些中間隔一格的。
- **還不能自己清空**：要清掉只能刪對話、重置靈魂、還原，或等 30 天；家對話不能刪，只能等。你把那則訊息從對話拿掉，清單裡的那一列還在。清空的按鈕留給畫面那一段（D4b）。
- 個人資料匯出目前不含這份清單。
- 被拒的同一個動作重試幾次就記幾列，不合併；超過 200 列時最舊的會被擠掉，靈魂一直重試就能把前面的擠出去。完整的紀錄看對話裡的工具步驟。
- PermissionRequest hook 在你還在場時擋下、寫進清單前剛好滿 1 小時，原因會寫成原本要核准的理由，不是 `hook`。

## 不受影響

所有權限判斷、審查員的輸入、給模型的字、核准卡統計、`execute_to_queue` 送出的事件都和之前一樣。

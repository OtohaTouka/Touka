# ADR-0398：排程記得是誰排的，也認得出是哪一次

- 狀態：✅ 已實作（排程這件事分成十一個 PR，這是第二個；第一個是每週幾，ADR-0230 修訂）
- 日期：2026-12-31
- 決策者：維護者（2026-12-30 核准整份設計與規則字句）
- 修訂：[ADR-0276](0276-heartbeat-session-scope.md)（排程指定的對話不在了就停）、[ADR-0377](0377-soul-is-not-an-administrator.md)（心跳排程核對專案主人）、[ADR-0393](0393-heartbeat-waits-its-turn.md) 決定 5（用編號認同一個排程）、[ADR-0107](0107-user-self-service-data-clearing.md)（清空多一項）、[ADR-0110](0110-gdpr-self-service-data-export.md)（匯出多一份）
- 相關：[ADR-0230](0230-heartbeat-transaction-and-credential-contracts.md)（排程的交易與橋接，不變）、[ADR-0326](0326-deleted-soul-leftovers-not-inherited.md)（刪靈魂時刪排程）、[ADR-0352](0352-step-up-verification.md)（當下驗證）
- 影響範圍：ToukaHeartbeat `models.py`・`schedule_service.py`・`proxy_client.py`；Proxy 新 `utils/schedules_db.py`・新 `services/schedule_book.py`・新 `models/schedule_view.py`；`models/heartbeat_schedule.py`（產生）・`routers/heartbeat.py`・`services/heartbeat_schedule_bridge.py`・`services/after_turn.py`・`services/agent_leftovers.py`・`services/gdpr_export_service.py`・`routers/admin.py`・`routers/auth.py`・`utils/async_db.py`・`utils/auth_mode.py`・`utils/step_up_routes.py`；ToukaChat `components/dashboard/`（新 `ScheduleConfirm.tsx`・`ScheduleList.tsx`・`ScheduleForm.tsx`・`HeartbeatScheduler.tsx`）・新 `lib/schedule_when.ts`・`hooks/useHeartbeatSchedules.ts`・兩個語言檔；`docs/rules/heartbeat.md`

## 背景

排程只存在 ToukaHeartbeat 的設定檔裡，到點時送來的叫醒只有靈魂、提示、模式與對話。主程式因此不知道兩件事：

- **是誰排的**。登入有沒有過期、專案是不是他的，只能查靈魂的第一位主人。
- **是哪一個、哪一次**。同一次送來兩遍會跑兩遍；忙時延後靠提示的字認，兩個提示一樣的排程會被當成同一個；等的時候停用、刪掉或改了模式，照樣跑。

## 決定

1. **兩邊各記各的**：什麼時候叫醒、內容是什麼，照舊以 ToukaHeartbeat 的設定檔為準。誰排的、開著還是停了、跑過哪幾次，記在主程式的資料庫。**能不能跑、用誰的身分跑，只看主程式的表。** 叫醒請求、瀏覽器、Heartbeat 設定檔自稱的「誰排的」「來源」一律不收；它們帶來的內容只拿來和表裡的比。
2. **三張表一次建好**（`ui_sessions.db`）：`schedule_orders`（一個排程一列）、`schedule_runs`（一次一列，主鍵是編號加原定時間）、`schedule_people`。這次用不到的欄位先建著，之後的 PR 不必再改表。不掛觸發器：舊版才還原得了新版的備份。
3. **叫醒多帶三個欄位**：編號、原定時間（毫秒）、時間設定。只有排程到點才帶，要嘛三個都有，要嘛都沒有；缺一個回 422。原定時間由 Heartbeat 從時間設定算出，不是當下的時間，所以晚幾秒送、再送一次都一樣。
4. **先記下這一次，插得進去才跑**：同一個交易裡讀排程、比內容、寫執行紀錄。同一次已經記過就不跑，原本那一列不動。同時來兩個也只有一個插得進去。
5. **不能跑的不跑，留下原因**：不認得的、停用的、靈魂／提示／模式／指定的對話和表裡不同的。只有時間不同的照跑。叫醒請求改不了表裡那一列。
6. **輪到時再看一次**：忙時延後的，開跑之前重讀排程。等的時候停用、刪掉、改了內容或模式、換了排的人，都不跑。
7. **存檔的人就是排的人**：新增、改內容、改時間、改模式、把別人停用的打開，都記到存檔的人名下，因為之後是用他的身分跑。**只有停用不換人。**
8. **先改自己的表，再改 Heartbeat**：存檔先記成「存到一半」，Heartbeat 說存好了才算開著。中間當掉或沒有回話時不猜：之後看到內容（連時間）全部對得上，才算存好；對不上就不跑、請人確認。只有 Heartbeat 明確說沒存，才回到原本那一列。停用與刪除先停自己這邊。這幾件事一次做一個。
9. **要你確認**：開著、但主程式不認得或內容在別處改過的，列在排程頁最上面，寫出靈魂、時間、模式、在哪裡跑與整段提示。一顆按鈕把這幾個都記到他名下，當下驗證一次。要帶看到的那一版：清單變過、有一個不是他管得到的、或有一個已經不用確認，就整批不做。
10. **第一次更新不會停掉任何排程**：第一次讀到 Heartbeat 的清單時，現有的全部抄成「更新前就有」，照舊跑、照舊查第一位主人，畫面寫「更新前就有，沒有記下是誰排的」。之後不再抄，再多出來的都要確認。
11. **查排的那個人**：他還在不在、停權沒有、登入有沒有過期、還管不管得到這個靈魂、看不看得到對話綁的專案。靈魂沒有任何主人時照舊不跑，管理員排的也一樣。
12. **別人排的只說是別人**：畫面與回應不給名字、不給帳號編號。誰看得到、改得到哪些排程，和以前一樣。

### 東西不在了的時候

| 發生什麼 | 排程怎麼樣 |
|---|---|
| 指定的對話刪掉 | 停下，畫面說明原因；編輯後選另一段就能再開。在家與心跳頻道跑的不受影響 |
| 重置靈魂 | 同上 |
| 刪靈魂、同名重建 | 紀錄整個刪掉。Heartbeat 那邊沒刪到的，新靈魂不會接手 |
| 刪帳號 | 他排的全部停下、去掉內容，再從 Heartbeat 刪掉。刪不到的留著停用的一列（只有編號與靈魂），別的主人看得到，可以接手或刪掉 |
| 還原備份 | 紀錄清空，每一個開著的都要重新確認。備份裡的「誰排的」不算 |
| 匯出我的資料 | 多 `schedules.json`：他排的排程與跑過的紀錄。提示的內容在 Heartbeat，不在裡面 |
| 清空我的資料 | 刪他的執行紀錄，最近一小時的除外（同一次再送來要認得出）。排程本身留著 |

刪對話沒有觸發器可以靠，每一條刪 `user_sessions` 的路徑都要呼叫 `schedules_db.stop_strays`。`tests/unit/test_schedule_cleanup.py` 比對呼叫點和 `environment_changes_db`、`turn_records_db` 的一樣多。

### 兩個服務版本不一樣

| 情況 | 會怎樣 |
|---|---|
| 主程式新、Heartbeat 舊 | 叫醒沒有編號，照以前的方式跑：查第一位主人、不記是哪一次、停用與確認都管不到它。所以三個映像要一起重建 |
| 主程式舊、Heartbeat 新 | 多的欄位被忽略，照舊跑 |
| 退回舊版 | 三張表留著無害，之後再升回來接著用；中間新建的、改過內容的要確認。用舊版還原備份時不會清空紀錄（舊版不認得這三張表），升回來之後照備份裡的；跑之前照樣比內容、查排的那個人 |

舊版寫不進表，也認不出之後的版本留下的排程（提示以 `touka-schedule:` 開頭）。這個版本遇到就不跑、不請人確認，也不准在排程頁填這種提示：它看不到那個排程要做什麼。

## 取捨

- **更新前就有的，要等有人存過才查得到是誰**：在那之前照舊查靈魂的第一位主人，也不核對專案主人。要讓它記到名下，打開編輯再存一次。
- **寧可少跑一次**：存檔的那一瞬間剛好到點、Heartbeat 沒有回話、主程式剛好當掉，那一次可能不跑。
- **在別處改了模型或脈衝數，照跑**：只比靈魂、提示、模式與指定的對話。
- 沒有設定 Heartbeat 位址、但它照樣叫得醒主程式的安裝：主程式讀不到清單，所以一直不算抄過；第一次來的照叫醒的內容記成「更新前就有」。等於和以前一樣，但也不會請人確認。
- 沒有記下他最後一次說話是什麼時候（`schedule_people.last_spoke_at` 是空的）：現在沒有功能要讀它。

## 已知限制

- 沒跑成的排程，原因只在資料庫與日誌裡，畫面還看不到（第三個 PR）。
- 忙時延後的只放在記憶體：Touka 重開時在等的仍然不見，那一列留在「等待中」（第三個 PR）。
- Heartbeat 關著時錯過的不補跑（第四個 PR）。
- 停掉的排程不會自己清掉；執行紀錄留 30 天。

## 測試

`tests/unit/test_schedule_runs_security.py`（到點、輪到、查誰）、`test_schedule_owner_security.py`（存檔、存到一半、確認；兩個服務都是真的）、`test_schedule_cleanup.py`（不在了的時候）、`test_heartbeat_schedule_transactions.py`（原定時間）、`ToukaChat/e2e-real/heartbeat-schedules.spec.ts`、`schedules-know-who.spec.ts`（排程服務真的到點叫醒、同一次再送、確認之後會跑、另一位主人改了換人、等的時候停用）。

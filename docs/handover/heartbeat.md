# Heartbeat交班

範圍：`ToukaHeartbeat/**`：排程與喚醒。

這份只放這個範圍沒做完、有未解限制、做完還沒部署或要特別操作的事。總覽見 [HANDOVER](../../HANDOVER.md)，舊內容見 [封存](../changelog/handover-archive-2026-11.md)。做完一項就從這裡刪掉，紀錄寫成 `changelog/entries/` 的一個檔（[寫法](../changelog/README.md)）。

## 現況

- **系統備份帶到心跳的排程（2027-01-01，ADR-0150 補記；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker。
  - 還原後清單在資料根的 `config/restored_schedules.json`，有人打開排程頁才放回心跳；在那之前備份也會把它併進去。
  - 沒做：換電腦還原的完整流程只在沙盒驗過，沒有在兩台真的電腦上走過；心跳容器要再 `docker compose up -d` 一次才會用還原回來的 token。
- **排程記得是誰排的，也認得出是哪一次（2026-12-31，ADR-0400；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker。十一個 PR 的第二個；第三個是沒跑成的清單與提醒。
  - 聊天頁、Touka、ToukaHeartbeat 三個映像要一起重建。只更新 Touka 時，叫醒沒有編號，照以前的方式跑，新的檢查都管不到它。
  - 更新後第一次打開排程頁或第一次叫醒時，把 Heartbeat 現有的抄一次，照舊跑；`system_settings` 的 `schedules_copied` 是抄過的記號。之後在設定檔手動加的，要到排程頁確認。
  - 還原備份之後，開著的排程全部要到排程頁確認一次。退回舊版時三張表留著無害，再升回來接著用。
  - 還沒接的欄位：`schedule_people` 整張沒有人寫；`schedule_orders` 的原話、跑指令、提醒那幾欄也是。表的說明寫在 `utils/schedules_db.py`。
  - 不能跑的原因在 `schedule_runs.reason`；入口擋下的現在大多只寫 `error`，第三個 PR 細分。還有三種記得不夠細：等的時候刪對話、等的時候重置或換主人（都是 `stopped`、沒有原因）；剩下的脈衝在等時登入過期（記成 `stopped`，應該是 `owner_login_expired`）。`not_yours` 也要讓人看得到：刪帳號時可能留下一列已刪帳號的排程，不會跑，畫面上看不出來。
  - 當掉、重開或資料庫寫不進去時，那一列會停在 `arrived`、`waiting` 或 `running`，沒有結束時間，「清空我的資料」也清不到；第三個 PR 啟動時三種都要收。不要改成看 `arrived_at`：單次的可以等超過一小時。
  - 在設定檔裡刪掉的排程，`schedule_orders` 那一列仍是 `on`；設計的 `time_lost` 還沒做，留給第三個 PR。
  - 之後要用新的欄位（誰排的、來源、跑指令、提醒…）一律從主程式的表讀，並把名字加進 `heartbeat_schedule_bridge._NOT_THE_BROWSERS`：名單以外的欄位，瀏覽器送什麼 Heartbeat 就存什麼。`schedule_orders` 存檔是整列重寫，新欄位也要加進 `Order`，否則每次存檔會變回預設值。
  - 同一次再送來回 `skipped`，不是上一次的結果（和設計寫的不同）；第四個 PR 補跑看標頭時要知道。
  - 改 `ToukaHeartbeat/models.py` 的 `DEFAULT_WAKE_PROMPT` 或 `when()` 的寫法，會讓存過的排程對不上、要重新確認。
  - 新增一條刪 `user_sessions` 的路時，要叫 `schedules_db.stop_strays`；`tests/unit/test_schedule_cleanup.py` 會比對。
- **每日排程可以選星期幾，排程頁說得出為什麼不能存（2026-12-30，ADR-0230 修訂；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker。聊天頁、Touka、ToukaHeartbeat 三個映像要一起重建，只重啟不夠（compose 只掛 `awaken.py`）；只更新聊天頁時，選了星期幾的排程會變成每天跑，沒有提示。不用搬資料。
  - 退回舊版前，先到排程頁把有選星期幾的停用，三個映像一起退：舊版看不懂星期幾，會每天跑。
  - 排程再加新的欄位、舊版 ToukaHeartbeat 不懂就會跑錯時，照 `knows_weekdays` 的做法：`/status` 看載入的模型有沒有那一欄，bridge 存之前先問，停用不擋。
  - 還沒做：看得到每筆排程跑過沒有、下一次是什麼時候；叫醒時說是哪幾天。兩個服務在不同容器、版本不一致，只有單元測試驗過。
- **心跳、排程與 SNS 對話歸屬已接線（2026-10-17，ADR-0276）**：執行歷史與所有內容寫入核對精確靈魂，家定位／注入拒絕矛盾或多家；scope 錯誤為 403 `SESSION_SCOPE_MISMATCH`（條件保存沿 typed failed）。心跳／SNS 改每靈魂頻道，舊共享 ID 保留、不搬、不續寫；SNS 跨目標限同一唯一人類擁有者，群聊不寫單靈魂 session。排程設定不預檢 session，執行時拒絕。
  - 人類 UI 可在兩側授權成立時換綁非家對話，非空換綁的 `session_scope_version` 降為 0；嚴格空草稿只保留原值。家欄只經 set_home，須先取消家再換靈魂；一般 save 忽略家欄。生成失敗／取消／no_text 不回滾已提交換綁。
  - 舊列 marker=0、不回填；受管 INSERT 才設 1，公開 API 不回傳。部署後舊 revision 失效，須重讀 snapshot；所有 writer 須一起升級、不混跑。搜尋已由 ADR-0277 接上，舊列與非空換綁列不列入（主人自己打開的除外）；並發首次建家仍可能產生多家、後續拒絕。五個新安全檔共 97 案，測試只用 sandbox／mock；尚未部署。

## 也和這裡有關

- 三種模式、底線與審查員上線；繞過與準確率未解：見 [proxy.md](proxy.md)。
- 主要模型分兩欄、模型名不分大小寫；現有值要自己確認：見 [proxy.md](proxy.md)。
- 本機測試前置、建置產物宣告、擋公開金鑰；升級要 compose up：見 [proxy.md](proxy.md)。
- 新增可信活動時間軸，心跳也注入；關機時事件可能丟：見 [memory.md](memory.md)。

## 待排小項

- Heartbeat 自己的 8082 排程 API 在容器重建前仍接受原本的金鑰值（只綁本機；執行一次 `docker compose up -d` 後關上，ADR-0251）。

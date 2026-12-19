# ADR-0355：核准卡統計與卡上的固定第一句

- 狀態：✅ 已接受（第一批 PR-2）。[ADR-0357](0357-sent-message-records.md) 修訂：2026-12-16 起多一類 `grant`（授權清單的變動）；分類與卡上的第一句多 `scope_changed`（審查期間這段對話的專案或它的資料夾換了），算真的問了模型。
- 日期：2026-12-15
- 決策者：維護者。
  - 12/10 18:40 第 206 項回甲：核准第一批計畫第 5 版（含 PR-2 送審統計）。
  - 12/15 PR-2 細部計畫第 4 版經新上下文的一般與資安審查 3 輪（第 3 輪「照改後不必再審」）。
- 相關：
  - [ADR-0354](0354-review-breaker-per-turn-and-manual-task-list.md)：熔斷的原因碼（`p7_breaker`、`p7_breaker_total`、`p7_no_parent_turn`、`busy`、`stopped`）在這裡分類、寫成卡上的中文。
  - [ADR-0246](0246-model-layer-stage-2b-2c.md)：審批卡、審查員與 `decisions.csv`（本 ADR 不改它）。
  - [ADR-0347](0347-approval-windows-hidden-characters.md)：卡上的理由照卡片規則畫。
- 影響範圍：ToukaProxy 新 `utils/review_codes.py`・新 `utils/approval_stats_rows.py`・新 `services/approval_stats.py`・新 `models/approval_stats.py`・`routers/stats.py`（`GET /stats/approvals`）・`services/approval_flow.py`（`await_human_approval` 的 `stats`、`CommandApprover` 的 `review_code`）・`services/tool_executor.py`・`services/review/evidence.py`・`services/auto_reviewer.py`・`services/resource_manager.py`（`file_size`、`read_file_tail`）・`utils/tool_events.py`・`services/agent_reset/primitives.py`・`config/errors.json.example`（1312）；ToukaChat 新 `lib/review_codes.ts`・新 `hooks/useApprovalStats.ts`・新 `components/sidebar/monitoring/ApprovalStats.tsx`・`components/chat/ToolApprovalCard.tsx`・`lib/stream_tree.ts`・`lib/tree_history.ts`・`SystemMonitoringView.tsx`；`e2e-real/approval-stats.spec.ts`；`scripts/endpoint_auth_admin_required.py`。

## 背景

第二批要把 Auto 改成「有審查的 YOLO」（第 216 項）。改之前要有基準：每張卡為什麼跳、怎麼收場，審查員每次判了什麼、有沒有真的問模型。`decisions.csv` 只記判決，分不出熔斷、沒設審查員、額度用完這些「審查員根本沒看」的轉人。卡上的理由也直接放審查員（模型）的原文，模型可能引用代理人寫在參數裡的話，卡上第一句讀起來像審查員背書。

## 決定

1. **分類碼是單一來源**：`utils/review_codes.py` 的 `ReviewCode`（20 個碼；[ADR-0356](0356-auto-review-attended-project-turns.md) 加 `interjected`，共 21 個）把審查員的開放碼（`failed:{x}`、`project_rules_failed:{x}`）正規化成封閉集合；`ASKED_MODEL` 與 `NOT_ASKED` 剛好分完（有沒有問模型看碼，不看花費：逾時花費也是 0）。`failed:{x}` 依 `FAILURE_CODES` 分成逾時、看不懂、其他（問了）和沒送出、內部錯誤（沒問）；不認得的落 `failed_unknown`。卡分兩欄：為什麼跳卡（`reason`：`human_only` ＞ `hook` ＞ `auto_review` ＞ `policy`）、哪一種卡（`surface`：`tool`、`verification_cmd`）。端點回應每個分類都是 `[{code, count}]`，`code` 用這些 `Literal`；前端用 `Record<…>` 窮舉對照表，後端加碼時前端型別檢查會失敗，直到補翻譯。
2. **記什麼**：全域一個 `stats/approval_cards.csv`（`audit_service.stats_dir`），一列一件事：分鐘取整的時間、`kind`（`review`／`card`；`grant` 是授權清單的變動，碼放在結局那一欄，2026-12-16 由 [ADR-0357](0357-sent-message-records.md) PR-B2a 開始寫）、工具名（`[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}`，不合的記 `other`）、碼、有沒有問模型、判決（`stopped` 是空，不算轉人）、`reason`、`surface`、卡的結局。**不記**對話、使用者、靈魂、參數、理由原文。記錄點：`AutoReviewer.review()` 每次判決；`await_human_approval` 每張卡的結局（`stats` 必填，沒帶就報錯）——推卡之後被取消記 `abandoned`，推卡之前被取消不記；解算者是停止時記 `stopped`，和使用者關掉的 `closed` 分開。
3. **不擋路**：寫入在專用的單執行緒背景佇列，`record_*` 從不往外丟例外、不等寫完；寫不進去只記一筆警告。統計壞掉不影響核准結果，也不影響停止。
4. **不算進來的審批面**：MCP 表單、背景終端、技能安裝、MCP 建立、IDE、本機小幫手（回應模型的 `NotCountedSurface` 是單一來源，`approval_stats.NOT_COUNTED` 由它產生；回應裡照列，畫面上寫明）。統計區塊只在登入者是管理員時掛上（不是管理員連資料都不抓），管理員代打收到 403 再藏起來。
5. **無痕不記**：無痕對話一律 Manual（ADR-0246 U2c-9），審查員不會被呼叫；卡的 ctx 是無痕、或看不出是不是無痕（dict 缺 `incognito` 鍵、沒有 `get`、讀了出錯）也不記（寧可少記）。聊天路徑的 ctx 是 `PipelineContext`（Pydantic，有 `get` 但不是 Mapping），`incognito` 欄位預設 False、兩個聊天端點一律設定；判斷只看有沒有 `get`，不看型別（實際驗證抓到用 Mapping 判斷時正式路徑每張卡都被略過）。
6. **上限與輪替**：單檔 2 MiB，滿了換成 `approval_cards.1.csv`（只留一代）；讀取只讀每個檔的尾端 2 MiB，在寫入那條執行緒上讀（不會讀到寫一半），10 秒讀不完回 503（`APPROVAL_STATS_UNAVAILABLE`）。壞列、超長列、NUL、未來時間的列略過並計數。`oldest_epoch` 是最舊那個檔第一列有效資料的時間：輪替可能讓 30 天不完整，畫面寫「資料從 X 開始」。
7. **只給人類管理員**：`GET /stats/approvals`（`/v1` 同）用 `require_admin_human`，`days` 1～30。統計檔沒有防竄改，只拿來看趨勢；靈魂重置時刻意保留（`RETAINED_STORES`），因為列上沒有靈魂、分不出來。
8. **卡上的第一句固定**：卡片事件多帶 `review_code`（只進前端，不進模型看得到的紀錄）。前端依碼寫第一句：審查員沒看過的碼寫「這次審查員沒有看過這個動作，請看清內容再決定。」，第二句說原因（熔斷寫「核准這張會讓這一輪恢復自動審查」，累計上限寫「核准也不會恢復」）；`model` 寫「審查員看過但沒有放行，要你決定。以下是審查員（模型）寫的話，可能引用代理人的說法：」再附原文；專案規則同理（「以下是規則檢查（模型）寫的話，可能引用代理人的說法」）；審查員出錯寫「沒有給出判決」再說原因（內部錯誤分不出有沒有送出，也用這一句，不說「沒看過」）。原文放在有左邊框的引用區塊裡，看得出模型寫的字從哪裡開始、到哪裡結束。不認得的碼、`other`、只有理由沒有碼（舊串流重播）寫中性的「審查員沒有放行這個動作」再附原文，不拿原文當第一句；理由是空的時寫「審查員沒有寫理由」。給代理人看的英文不變。

## 後果

- 第二批改 Auto 前後可以比：卡數、為什麼跳、熔斷次數、問了模型的比例。
- 舊串流沒有碼的卡照中性第一句顯示；`decisions.csv` 不變。
- 技術債：`SystemMonitoringView` 還沒有註冊表，新區塊仍要改這個檔（AGENTS「新增分頁不應修改核心佈局」）。
- 統計檔可以被有檔案權限的人改；它不是稽核紀錄，稽核仍看 `decisions.csv`。
- 卡與審查共用同一個上限（2 MiB＋一代輪替，約 8 萬列）：沒人在場時每次要審的工具呼叫都寫一列（`headless_*`，不花錢），打轉的代理人可能在幾天內把 30 天內的卡擠出去。畫面上的「資料從 X 開始」會反映出來；第二批要拿統計當基準時先看這個日期，必要時再把卡與審查分檔。
- 統計區塊收到「要先完成本人驗證」這類 403 時顯示那個錯誤，不當成「不是管理員」藏起來。

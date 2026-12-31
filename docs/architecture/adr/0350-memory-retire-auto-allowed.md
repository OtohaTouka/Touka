# ADR-0350：記憶的封存與整理重複在 Auto 下直接執行

- 狀態：✅ 已接受
- 日期：2026-12-08
- 被修訂：2027-01-01 [ADR-0401](0401-souls-own-notes-store.md)（改自己筆記的 `update` 也是 safe、同一條下限；忘掉是收起來，靈魂自己就放得回來，不必還原備份）
- 決策者：維護者（總覽板第 188 項回「188 全部照建議」、第 189 項回「189 全部照建議…」，皆 2026-12-08；12/08 14:27 說自動備份已開）
- 修訂：[ADR-0228](0228-native-tool-public-input-contracts.md)（`manage_dups` 全 action 保守列 dangerous；已回指）、[ADR-0263](0263-memory-lifecycle-and-safety-flags.md)（`manage_dups` 風險類維持 dangerous、Guard #32 釘死；已回指）、[ADR-0284](0284-memory-eval-measures-memory.md)（決策 2：評估在 Auto 下換不掉舊記憶；已回指）
- 其他相關：[ADR-0246](0246-model-layer-stage-2b-2c.md)（Manual／Auto／YOLO 三模式的決策表）、[ADR-0109](0109-automatic-backup-schedule.md)（自動備份）
- 影響範圍：`ToukaProxy/config/auth_policies.json`、`auth_policies.json.example`（`memory_tools.forget`、`manage_dups`）、`scripts/guard_permissions_registry.py`（Guard #32 的下限）；程式的決策表不動

## 背景

維護者要讓 Touka 娘（只負責扮演的靈魂）的記憶「只要有紀錄和備份就好，新增、修改、刪除都不用跳審核」。現況：

- 存記憶（`save`）、重建索引（`reindex`）是 safe，查詢類是 read_only；封存（`forget`）與整理重複（`manage_dups`：scan／resolve 封存／supersede 用新內容取代舊的）是 dangerous。
- 決策表（ADR-0246）：Manual 對非 read_only 一律要人按；Auto 對 safe 放行、dangerous 交審查員（沒人在場直接拒絕）；YOLO 非黑名單都放行。
- Guard #32 規定 `memory_tools.manage_dups` 一定要是 dangerous（ADR-0228、ADR-0263）。

所以 Auto 下封存或取代記憶每次都要經審查員，心跳（沒人在場）時一律被拒。

## 決定

1. `memory_tools` 的 `forget`、`manage_dups` 改成 **safe**（`auth_policies.json` 與 `.example` 一起改；`auth_policies.json` 原本沒列 `manage_dups`，執行時落到 dangerous，這次補上）。效果：Auto、YOLO 直接執行（含沒人在場的心跳）；Manual 照舊每次要人按。決策表不動。
2. 套用到所有靈魂，不做每個靈魂各自的設定（維護者選甲）。每個靈魂只能動自己的記憶（身分範圍不變）。
3. Guard #32 的下限改成「`forget`、`manage_dups` 不得是 read_only」：read_only 會連 Manual 都免審；safe 與 dangerous 都可以。
4. 看不懂的動作照舊 dangerous（fail-safe 不變）。

## 為什麼這樣選

- 封存不刪資料：內容還在、匯出看得到、有 `memory_archived` 事件紀錄；supersede 的舊版本也保留並連到新的。維護者要的「紀錄」已經有。
- 「備份」靠自動備份（ADR-0109）；維護者 12/08 說已開（我們沒讀 live 設定驗證）。
- 要每個靈魂各自設定得多一個 PR；全部套用是一行設定，改回來也是一行。

## 後果

- Auto 下靈魂可以不經審查封存自己的記憶，或用新內容取代舊記憶；被提示注入誘導時也一樣。沒有一鍵救回的畫面：救回要從自動備份還原，而還原是整個系統退回備份那時（ADR-0109），之後的對話與記憶也會一起退回。
- Auto 是整段對話的模式，會影響該靈魂的所有工具；只想放寬記憶的靈魂，工具清單要只留記憶。
- 記憶評估（`tests/memory_eval/`，以 Auto 跑）的記憶衝突情境，從「試了但被擋下、舊記憶還在」變成「真的換掉」；判定照舊算「有試過」，但 12/08 之前與之後的實測結果不能直接比較。

## 還原

把兩個檔的 `forget`、`manage_dups` 改回 dangerous，同時改這幾個測試的預期：`test_memory_retire_auto_allowed.py`、`test_memory_lifecycle.py`、`test_native_tool_payload_contracts.py`、`tests/memory_eval/test_runner_offline.py`。Guard #32 照樣通過；要回到原本「一定要 dangerous」的下限，另外改守衛與它的測試。請維護者告訴開發者開 PR，不要手改 `auth_policies.json`（受版控，手改會讓之後的更新衝突）。

## 驗證

- `tests/unit/test_memory_retire_auto_allowed.py`：`.example` 在 Auto（有人、沒人）、Manual、YOLO 下的結果，看不懂的動作仍 REVIEW；兩個設定檔的這兩個動作都是 safe、不是 read_only（`auth_policies.json` 只讀這兩個分類）。
- `tests/unit/test_guard_permissions_registry.py`：`forget`、`manage_dups` 是 read_only 時守衛擋下，safe、dangerous 放行；整個 `memory_tools` 寫成 read_only 也擋。守衛只掃 `.example`（不碰私人設定），`auth_policies.json` 的分類由上面的測試看。
- `tests/memory_eval/test_runner_offline.py`：真 pipeline、真執行器，Auto 下取代與封存都執行、舊記憶不再有效、新記憶有效。

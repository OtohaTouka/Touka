# ADR-0370：審批卡等到這一輪結束，「我先離開」

- 狀態：✅ 已實作（第二批 C4）
- 2026-12-23 由 [ADR-0374](0374-away-permit-and-waiting-list.md) 修訂：收回的卡記進清單；「我先離開」多立一個旗標（見文末）
- 2026-12-30 由 [ADR-0388](0388-make-a-project-folder-from-the-page.md) 修訂：開關多一欄 `new_project_folder`（決定 11）。它不是少按卡，借的是同一條規則
- 日期：2026-12-22
- 決策者：維護者（第二批計畫第 6 版，第 290 項「全部照建議」）
- 修訂：[ADR-0143](0143-hitl-unification.md)（180 秒自動拒）、[ADR-0318](0318-stop-timeout-failure-made-clear.md)（卡片的出口）、[ADR-0355](0355-approval-card-stats.md)（結局多 `card_stale`）、[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（核准時重記帳本、比對降級去處）、[ADR-0366](0366-presence-lapse.md)（決定 3 的 `left`、降級的說法）、[ADR-0096](0096-live-config-boot-validation.md)（啟動健檢的例外：放寬那一段寫錯不中止啟動）
- 影響範圍：ToukaProxy `services/approval_service.py`（`claim_long_wait`、`MAX_LONG_WAIT_CARDS_PER_SESSION`、`MAX_LONG_WAIT_CARDS`）、`services/approval_flow.py`（`card_waits_for_owner`、`_approved_verdict`、`CARD_STALE`、`card_project`、`CommandApprover._recheck`）、`services/tool_executor.py`（`_card_target`、`_card_recheck`、`_role_allows`、`_ApprovalCall.policy_context`）、`tools/terminal.py`（子代理指令降級的說法）、`services/stream_buffer_service.py`（`note_owner_left`、`owner_clock`）、`routers/ui_interjections.py`（`leave_for_now`）、`models/autonomy.py`（`RelaxationsConfig`、`StoredAutonomyConfig`）、`utils/bootstrap.py`（啟動健檢改用 `StoredAutonomyConfig`）、`services/autonomy.py`（`relaxations()`）、`routers/autonomy.py`（`_current_config`）、`utils/project_rules_db.py`（`read_project_generation`）、`services/isolation/consent.py`（`record_policy` 重記時更新時間戳）、`services/review/evidence.py`（`policy_command_gate` 核准後重判、`CARD_STALE_COMMAND`）・`review_loop.py`、`tools/mission_tools.py`（互審卡作廢的說法）、`services/local_execution.py` 與 `services/isolation/policy.py`（降級的說法）、`utils/tool_events.py`・`review_codes.py`・`tool_records.py`・`step_up_routes.py`・`presence.py`、`handlers/react_core.py`、`config/autonomy.json.example`；ToukaChat `hooks/usePresenceConfirm.ts`、`components/chat/PresenceReminder.tsx`・`ToolApprovalCard.tsx`、`lib/stream_tree.ts`・`tree_history.ts`・`chat/toolRecords.ts`、`ApprovalStats.tsx`、新 `hooks/settings/useRelaxationSettings.ts`・`components/settings/tabs/security/RelaxationSwitches.tsx`

## 背景

審批卡等 180 秒沒人按就自動拒絕（ADR-0143）。你在場、只是去倒杯水，回來卡已經沒了，代理人照「沒人回答」收尾。B1a（ADR-0366）把「在場」改成看你最後一次操作，降級時等著的卡會收回，所以卡片可以安全地等更久：在場時等你，不在場時照沒人在場的規則。

卡片等得久，等待期間情況可能變了：對話換綁了專案、專案改指別的資料夾、執行器掉線、政策重新載入、管理員把工具從角色拿掉、同名的 MCP 換成另一台、同意帳本的紀錄過了 10 分鐘有效期。原本核准只看卡片當初的樣子，核准後照新狀態執行，和卡上寫的不符。

## 決定

1. **哪些卡長等**（`approval_flow.card_waits_for_owner`）：有人在場的網頁那一輪（`attended_turn`：心跳、派工、子代理、沒有回覆串流的請求都不算），開關打開，而且串流緩衝上這一輪網頁串流（有入場資料與擁有者）掛的時鐘就是 ctx 裡這一個（`stream_buffer_service.owner_clock`）。舊路徑（IDE、直接打端點）沒有入口能重新計時，照舊 180 秒。附小幫手清單的卡（本機檔案的搬移與刪除，ADR-0317）也照舊：清單號碼在小幫手那邊 9 分鐘就過期（`PREVIEW_LIFETIME_SECONDS`），等更久的核准不算數、電腦上會再問一次。
2. **模式不設限**：Manual、Auto、YOLO、無痕的網頁那一輪都一樣。計畫給這一項的界線只有「你在場的那一輪」；卡片永遠要人按才放行，這一項改的是等多久，不是誰能放行。
3. **長等的出口**：你按了；按停止（`request_stopped`）；這一輪結束或被新的一輪取代（`own_turn_over`）；降級（最後一次操作滿 1 小時，或按了「我先離開」）。登記時兩個出口（`stopped`、`lapsed`）缺一個就不長等。長等由服務登記（`approval_service.claim_long_wait`）：`PendingApproval.long_wait` 為真時 `wait_for_resolution` 不設時限，簽名不變，MCP 表單與舊呼叫端照舊。
4. **每段對話最多 8 張、全系統最多 25 張在長等**（`MAX_LONG_WAIT_CARDS_PER_SESSION`、`MAX_LONG_WAIT_CARDS`）：同一個工具輪的呼叫是平行的，長等的卡會佔著全域 50 格（`MAX_PENDING`）；全系統的上限讓一個人開很多段對話也佔不滿，別人的卡還排得進來。在登記的鎖裡數，平行跳的卡不會同時過關；超過的照舊 180 秒，不拒絕（拒絕會讓今天 Manual 平行寫檔多被拒，是行為退步）。
5. **卡片事件**：長等的卡 `timeout` 是 null，另帶 `waits_for_owner: true`；其他卡照舊是數字、沒有這個鍵。畫面不倒數，改寫「會等你回來」與收回的條件。
6. **核准那一刻重算**（`approval_flow._approved_verdict`，對所有卡都做，包括 180 秒的卡與開關關掉時；只會收緊）：
   1. 已降級：照降級收回（輪詢還沒看到降級之前、別人在到點那一刻按的核准；請求者本人按會先重新計時）。
   2. 參數的 subject（`consent_subject`）和跳卡時不同：作廢。核准的一定是卡上那條。
   3. `recheck`：執行器的工具（`ToolExecutor._card_recheck`）重讀這一輪的專案（`card_project`：編號、專案世代 `scope_token`、資料夾；讀不到算作廢。只比編號不夠：`/projects/save` 可以把同一個專案改指別的資料夾，刪掉也能用同一個編號重建，核准的動作會在新的資料夾執行）、這台 MCP 的設定（同名的換成別的網址或指令、拿掉、改了設定都作廢，參數只能送到卡片跳出時的那一台；重新連線或重新載入同一份設定不算變）、角色授權（`tool_executor._role_allows`，和跳卡前那一關是同一支：角色的允許與拒絕清單、MCP 清單、全域拒絕清單；政策引擎不看角色，只重跑政策看不到）、重記同意帳本（`policy_level`）、用政策時那一份情境換上新的隔離欄位重跑政策；變成拒絕、或新變成「只有人能核准」就作廢。專案與 MCP 在送審查員之前就讀（`_card_target`）：審查理由講的是那時候的專案，審查期間換了，之後的卡核准也不算數。互審的驗證指令（`CommandApprover._recheck`）重讀專案、看角色還能不能用互審（`mission_tools`）、重算層級；核准之後互審的閘（`policy_command_gate`）用現在的層級再判一次指令政策（黑名單會熱重載），變成拒絕或未知就不執行，新變成「只有人能核准」照作廢處理。
   4. 卡上有隔離標示的呼叫（帳本記過層級的工具）：重記後的 `(level, fallback)` 和卡上不同就作廢（執行器掉線、降級去處變了、紀錄過期而沒人重記）。一般工具的層級只是全域快照，不比對，執行器重啟不讓 `write` 的卡作廢。
   5. 都一樣才照卡上的 features 記同意。重記帳本會更新時間戳（`record_policy`，包括還沒過期的紀錄），長等不受帳本 10 分鐘有效期影響。
   作廢的結局是 `card_stale`（原因碼 `approval_card_stale`，什麼都不執行），模型的建議是「還需要就再呼叫一次，讓新的卡顯示現在的情況」。終端執行當下照舊再算一次層級與底線（第二道防線）。
7. **逾時的說法**：說明加「nobody answered」；建議改成「做別的事或收尾，不要換個寫法或拆開呼叫來繞過核准」，不再用共用的「Do not retry the same call」（兩句會互相矛盾）。其他結局照舊。
8. **「我先離開」**：`POST /ui/sessions/{id}/presence/leave?stream_id=` 呼叫 `stream_buffer_service.note_owner_left`：`left=True`，這一輪立刻降級、推一個 `lapse_in_seconds=0` 的 `presence_touched`；不重新計時、不送給模型、不寫資料庫、不算插話或人又說了話。已經離開時什麼都不做（連按不會把緩衝塞滿）。只收這一輪的請求者（別人與管理員 403、不對的那一輪與已結束 404），掛 `verify_origin`。等著的卡由等待迴圈看到降級後收回（ADR-0366 決定 8）。之後按「我還在」就恢復。路由等級是「不用驗」（收緊類）。按鈕和「我還在」並列；剩 5 分鐘以上時只有一顆小按鈕。
9. **降級的說法兩種原因都通**：模型的錯誤（`presence_lapsed_error`、電腦上執行的 `PRESENCE_LAPSED_RUN`、子代理指令的 `parent_presence_lapsed`）、小提示、卡片徽章、工具紀錄、統計、50 輪用完那句都改成「改用沒人在場的規則（你先離開了，或超過 1 小時沒有操作）」。原因碼照舊是 `presence_lapsed`，事件與回應模型不加 `left` 欄位：畫面看「還有 0 秒」就知道已降級。
10. **開關**：`autonomy.json` 的 `relaxations` 段（`RelaxationsConfig`，第一個放寬類開關，C1～C3 之後加欄位），`card_waits_for_owner` 預設開；畫面在安全設定的「少按卡」，這一項叫「核准卡等你回來」。關掉後新卡回到 180 秒；這是收緊用的開關，不能放寬底線（禁令 64 ①）。「我先離開」與核准時重算都是收緊，不跟著開關。
11. **放寬類的開關共用一條規則**（C 段每一項都一樣，加一項只要在 `RelaxationsConfig` 加一個欄位，規則、全關與下面各處都自動套用）：
    1. 值不是剛好 `true` 就是關（`"true"`、`1`、`null` 都是關），檔案和請求一樣；沒寫的欄位用預設（開）。
    2. 全部關的情況：這一段不是物件、有不認得的鍵（打錯字的「關」不會變成開）、檔案讀不到（degraded）、檔案在但整份壞掉（不是 JSON 物件）。其他設定照舊。唯一來源是 `autonomy_service.relaxations()`（`RelaxationsConfig.effective`）。
    3. 檔案裡這一段寫錯**不中止啟動**：啟動健檢（ADR-0096）用 `StoredAutonomyConfig` 讀，寫錯的照生效值看；不然容器會一直重啟，管理員連設定頁都打不開。退回比較舊的版本、檔案裡有新版本才認得的開關時也一樣開得了機（全部關）。載入時記一行 AUDIT，寫出生效中的值。其他欄位寫錯照舊中止。
    4. GET `/autonomy` 顯示生效中的值（`_current_config()`）。POST 沒送的鍵（或整段）沿用生效中的值，舊客戶端不能靠預設值把關掉的打開；和生效中的值有不同才要人類管理員（`require_admin_human`），一般 Owner 存別的設定不受影響。存檔寫的是整理過的這一段，寫壞的從這裡修好。
    5. 讀不到檔案時存別的設定，寫回去的是全部關；要打開得由人類管理員明確送 `true`。
    6. 請求裡不認得的鍵、不是物件的 `relaxations` 回 422，什麼都不存。

## 已知限制

- **其他等待**：MCP 表單仍是 120 秒，`ask_user` 仍是 600 秒，舊的 `/terminal/approve` 通道（技能安裝、建 MCP、沒人在場的非同步終端）仍是 60 秒×3；IDE、舊路徑、不帶串流的請求仍是 180 秒。
- **1 小時牆**：B1b 拆牆之前，長等最多到這一輪開始後 1 小時（`STREAM_ACTIVE_MAX_SECONDS`）。
- **開關中途關掉**：已經在長等的卡照舊等到出口，只有新的卡回到 180 秒。
- **別人核准**：管理員在別人那一輪按核准不會重新計時；這種核准和今天一樣有效，只是能按的時間變長。到點那一刻按的照降級收回。
- **全系統的長等上限**：一個人開很多段對話可以用掉 25 張長等的額度，這時別人的新卡照舊 180 秒，但不會因此被拒。
- **壞掉的設定檔**：`autonomy.json` 整份壞掉時只有放寬的開關全關，其他欄位照舊用預設；整份不是 JSON 時啟動健檢照舊中止（ADR-0096），改好或刪掉重建。
- **設定匯入**：管理員選「整份取代」、快照裡又沒有 `relaxations` 這一段時，照預設（開）；合併匯入不動沒帶的鍵。
- **重算到執行之間**：重算之後、工具讀專案資料夾之前（同一個程序裡很短的一段）剛好改指資料夾，仍會在新的資料夾執行；這段在這一項之前就有，沒有變長。
- **互審核准後才發現政策變了**：卡片上已經顯示核准，結果寫明是指令政策拒絕；重判在卡片結束之後才做。
- **稽核**：核准的卡在稽核紀錄裡多一筆重算的政策決定。
- **背景執行時的說法**：「我先離開」之後在跑的背景指令照常跑，同 ADR-0366；降級的說法不分是按了離開還是時間到。
- **hook 不重跑**：等卡期間新增、會擋這個工具的 PreToolUse hook 對已經跳出的卡沒有作用，核准後照跑；hook 可能有副作用，重跑不安全。下一次呼叫就會被擋。
- **換角色**：這一輪的角色在開始時就決定；等卡期間管理員把這個靈魂換成別的角色，這一輪照舊用原本的角色，下一輪才生效（改角色本身的授權則馬上算數）。
- **互審審查期間換專案**：互審的驗證指令在審查員看完、跳卡之前才讀專案；審查那一段時間改指資料夾，卡片照新的資料夾，不作廢。
- **專案讀不到**：核准那一刻讀不到這一輪的專案（資料庫錯誤）一律作廢，連跳卡時也讀不到的也一樣，要等資料庫恢復再呼叫一次。
- 「等你回來」的清單（D4a）不在這一項（已由 [ADR-0374](0374-away-permit-and-waiting-list.md) 做：你離開後收回的執行器與互審驗證指令的卡會記一列，自己跳卡的工具不會）。

## 2026-12-23 修訂（[ADR-0374](0374-away-permit-and-waiting-list.md)）

「我先離開」每次按都會在這一輪的時鐘立一個旗標（`reset_breaker`），已經離開也一樣。它仍然不寫資料庫、不查許可；只有這一輪照離開許可做事時才會用掉它，清掉審查員的連續次數。沒開許可時沒有人看這個旗標。開離開許可成功後，伺服器會自己做一次「我先離開」。

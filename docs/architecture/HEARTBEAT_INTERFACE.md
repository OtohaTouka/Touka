# ToukaHeartbeat 介面文件 (Standardized Heartbeat Interface)

> **TL;DR** — `POST /heartbeat/awaken` 需 `X-Heartbeat-Token` 或 service JWT（`sub=heartbeat, type=service`）；token 驗證唯一入口 `verify_heartbeat_token()` Depends（SOLID-SRP）；滑動視窗在 PostHeartbeat finally 區塊觸發，僅家對話，子對話跳過（ADR-0035）。

## 刪除與建立靈魂時的排程（ADR-0326）

- 刪除靈魂：放開破壞性操作鎖之後，Proxy 經排程橋刪這個名字兩種寫法（`<id>`、`ToukaSoul<id>`）的全部排程（讀、帶版本號刪一筆、再讀；版本衝突與找不到就重讀，次數有上限），整段最多 15 秒。名字又屬於某個代理人時不刪。連不上只記警告，刪除照樣成功；這時排程沒有擁有者，喚醒時被拒絕。
- 建立靈魂（含用編輯建立新資料夾）：名字不屬於任何代理人時先刪這個名字的舊排程；心跳位址設定了卻連不上就不建立。沒設心跳位址時不檢查。
- 心跳服務端的 API 不變；Proxy 用的是既有的 `GET /v1/schedules` 與帶 `If-Match` 的 `DELETE /v1/schedules/{id}`。
- 心跳頻道（PR 3a，決定 10）：刪除靈魂、建立靈魂時，舊靈魂留下的心跳頻道（`touka.hb.v1.*`，編號由名字算出）刪掉，同名新靈魂第一次心跳時建新的空頻道，回報位置也是新的。正常流程下刪除前的重置已經刪了它。

## 是哪個排程的哪一次、是誰排的（ADR-0400）

- `/awaken`（含 `/v1`）選填 `schedule_id`、`due_at`（原定時間，毫秒，1 到 `DUE_AT_MAX`）、`when`（時間設定，`HeartbeatSchedule.when()` 的文字）。只有排程到點才帶；三個要一起有，缺一個、或沒有編號而提示以 `touka-schedule:` 開頭，回 422 `HEARTBEAT_SCHEDULE_INVALID`；原定時間超出範圍是一般的欄位錯誤 422。手動 `/trigger` 不帶，照以前的方式跑。請求裡自稱的「誰排的」「來源」一律不收。
- 有編號的先在 `schedule_runs` 記下這一次（主鍵是編號加原定時間），插得進去才繼續。已經來過、或不能跑的，回 202 `{"status": "skipped", "session_id": null}`；原因只寫進表與日誌：`needs_confirm`、`changed_outside`、`conversation_gone`、`stopped`。
- 記下這一次之後的每一個回應（含錯誤）都帶標頭 `X-Touka-Schedule-Run`，值是回應的 `status`，丟出錯誤時是 `refused`。金鑰不對、欄位不對、正在還原、資料庫寫不進去時沒有記，也不帶；沒有預料到的 500 也不帶，那一次在表裡記成 `refused`。Heartbeat 現在還不看這個標頭。
- 能不能跑只看主程式的 `schedule_orders`：靈魂、提示的指紋、模式、指定的對話要和存下的一樣；只有時間不同的照跑。判斷只有一處：`services/schedule_book.why_not`，到點、輪到時、排程頁共用。已經開跑、讓人先說話的那一次不再看排程，只重查排的人，剩下的脈衝照原來的設定做完。
- 有記是誰排的，擁有者那一關改查那個人：不在了、管不到、停權、登入過期都是 403 `HEARTBEAT_ORPHAN_AGENT`，`detail.reason` 寫哪一種（`not_yours`、`account_disabled`、`owner_login_expired`）。靈魂沒有任何主人時照舊拒絕。更新前就有的（`legacy`）照舊查第一位主人。
- 原定時間由 `schedule_service._due_at` 從 APScheduler 的觸發器往回找最多 3,660 秒、不晚於現在的最後一次；同一次再送，時間一樣。
- 還原備份帶回來的排程（ADR-0150 補記）：主程式打開排程頁時照平常的 `GET`／`POST /v1/schedules` 放回來，只加沒有的編號；`/status` 的 `knows_weekdays` 不是真就先不放。沒有人確認過的，到點來叫醒會回 `skipped`。
- 兩邊版本不同：舊的 Heartbeat 不帶編號，照以前的方式跑，停用、確認與「同一次只跑一次」都管不到它；舊的主程式忽略多的欄位。三個映像要一起重建。

## Hook（ADR-0292 決定 17）

- 心跳確定要跑之後發 HeartbeatStart，結束時發 HeartbeatStop（`end` 是結束原因；心跳迴圈本身出例外是 `error`；模型失敗（StopFailure 已發，含 dispatcher 補發的 `unknown`：這一輪裡 Touka 自己出的例外）時 `end` 是 `model_error`，失敗那一脈衝照算跑完、剩下的不跑）；都在背景，不影響心跳。沒有走到開始（權限、歸屬被拒）就都不發。重新觸發也算。

## 對話歸屬與獨立頻道（ADR-0276）

- `/heartbeat/awaken`（含 `/v1`）與 `/v1/heartbeat/retrigger` 在讀歷史及寫入前核對執行靈魂與對話綁定；外靈魂、矛盾家、多家、退休 ID 或非法保留 ID 回 403 `SESSION_SCOPE_MISMATCH`（1221）。Debugger／admin 代打不豁免；retrigger 仍需人類存取權與既有能力閘。
- `session_mode="independent"` 且省略 `session_id`、給空字串或 `pulse_channel_default` 時，解析為每靈魂的 `touka.hb.v1.<完整 SHA-256>`，雜湊輸入為無多餘空白的 UTF-8 JSON `["heartbeat", 正式靈魂ID]`。自己的計算 ID 也可直接指定；明確 `session_id="home"` 或 home mode 仍選家，不把模型預設值誤當成明確指定。
- 獨立頻道不在就建；排程指定的對話不在就停下並說明（ADR-0400：回 404 `SESSION_NOT_FOUND` 或 202 `skipped`，排程記成 `conversation_gone`）。沒有編號的叫醒指定的對話不在時照舊會建。建的時候走 `session_service.open_reused_session`（社群頻道也是）：同一個交易記下舊對話庫裡這個編號的最後一列，以前那段切走的不算新的這一段剪掉的（ADR-0385 決定 10）。舊對話庫讀不到時照常建、照常喚醒。那段對話正在剪裁時，重建要等它寫完才回；超過 Heartbeat 的 10 秒上限時，那一邊只留一行失敗的警告、不重試。
- `touka.` 保留給受管頻道；明確填其他保留 ID，不論是否存在都拒絕。既有頻道綁到外靈魂時拒絕，不覆寫或另挑 ID。舊共享 `pulse_channel_default`／`sns_*` 內容保留、不搬、不續寫，也不作新頻道前情。
- 家候選及樹由同一嚴格快照讀取，只有零候選才可新建；壞家不可當 absence。DB／JSON 失敗為 `SessionPersistenceError`，保存未確認沿 `SESSION_SAVE_FAILED`，不回成功。初始提示保存成功才排背景工作；脈衝中間及最後保存以 CAS 重驗。
- 背景歸屬／保存失敗記固定代碼、結束為 error，不追加錯誤內容、不觸發剪裁；其他錯誤的追加也經儲存閘。回合後剪裁另在歸檔／摘要前核對 scope。
- 排程 bridge、Heartbeat models／client／保存格式不變，沒有新增存檔時的 session 預檢；外靈魂 ID 可留在排程設定，但執行到 Proxy `/awaken` 會拒絕。部署必須一起更新所有 writer，不能混跑舊、新版本。

## 模型溝通層第 2c 段：心跳模式與工具（ADR-0246）

- `security_level` 對應：`safe`→Auto、`full`→YOLO、其他（含大小寫不對）→Manual；`/awaken` 明確帶 `auth_level`（只收 `Manual`／`Auto`／`YOLO`，舊名稱 422）時優先。UI 重跑 `/retrigger` 固定 Auto。
- 心跳一律無人在場（`heartbeat_run`）：Auto 心跳的唯讀與 safe 類工具照跑，終端與高風險工具直接拒絕、不叫審查員；YOLO 心跳的底線 F1–F4、F7、F8 指令仍拒絕；Manual 心跳只跑唯讀工具。`ask_user` 不廣告。
- KF-4：脈衝在 `dispatch_request` 前跑 ToolLayer，請求第一次帶工具；靈魂 `config.json` 的 `enabled_tools` 照樣收斂。ToolLayer 採排程設定時決定的模式，不採家對話 session row 上人類選的模式；脈衝不跑 MonitorLayer。
- 心跳看得到 MCP 工具：YOLO 下會在無人在場時執行（MCP 工具不經底線分類），Auto 下未列名 MCP 屬 dangerous、直接拒絕；workload OAuth 仍維持關閉。
- 原意（審查員的資料）：`/awaken` 用消毒後的 `init_prompt`，`/retrigger` 用 session 樹最後一則人類節點。
- 被誰叫醒（ADR-0322 PR 3）：`/awaken` 選填 `trigger`（`schedule`／`manual`）與 `schedule_mode`（`interval`／`daily`／`once`，選了星期幾的每日排程是 `weekly`），最長 32 字；沒帶或看不懂的字串當沒有說明、記 warning（不含原值）、不回 422（超過 32 字或不是字串仍回 422），`retrigger` 從這裡進不來。ToukaHeartbeat 排程帶 `schedule` 與種類、手動 `/trigger` 帶 `manual`。每個脈衝的 `<continuity>` 寫第幾個、還有幾個、被誰叫醒；`/retrigger` 另寫重跑說明（開始時間在派發前讀出），不寫進對話、不傳初始提示。補充句寫「（第 i／n 個脈衝）」。

## 沒設主要模型（ADR-0250）

- Proxy `POST /v1/heartbeat/awaken`：排程沒帶 `model_override`、靈魂也沒有主要模型時回 409 `AGENT_BRAIN_NOT_SET`（1215），不啟動背景迴圈。以前這一步的檢查不會擋，背景迴圈到送出時才失敗。探針請求照舊在這之前就回；認證、能力與擁有者效期檢查不變。
- 對話忙時等這一輪收尾再跑（ADR-0393；取代 ADR-0372 的略過）：這段對話有一輪正在跑、有請求在等、畫面還沒把那一輪補存完、有另一次心跳在跑或社群那邊正在回時（`home_handover.conversation_busy`；無痕的不算：它不存檔，也不該讓別人擋住你的心跳），`/awaken` 不寫初始提示、不啟動背景迴圈，回 202 `{"status": "deferred", "message", "session_id"}`，在記憶體記一筆待辦（`services/after_turn.py`）。那一輪收尾之後自己開跑，入口的檢查從頭做一次（登入、停權、能力、重置中、家是哪一段、舊家、模型、配額、花費、忙不忙；等的時候重置過或換了主人的不跑，少一位共同主人也算；輪到時正在重置、清除或刪除的先留著，放開標記再看，被重置的那時就丟；指定的對話刪掉了不重建），過不了照原本的方式記原因、不重試。初始提示寫真正開跑的時間，並多一句原本是幾點。由事件觸發，沒有計時器。
- 一段對話留幾筆（ADR-0393）：定時的（`trigger=schedule`、`schedule_mode` 不是 `once`）與手動的，同一個排程只留最新一筆（ADR-0400 起用編號認；沒有編號的看 `init_prompt` 一不一樣），不同的各留一筆，`once` 的各留一筆，全部最多 `MAX_WAITING`（8）筆；定時的等超過 `SCHEDULE_WAIT_SECONDS`（1 小時）不跑。被換掉、放不下、等太久的記 `heartbeat_skipped`（`busy`；放不下時回 202 `status: "skipped"`）。那段對話按停止時，在等的全部取消，記 `stopped`；刪掉時也全部取消，不記。跑到一半剩下的放不下或被停止時，記的是那次心跳的結束（`busy`／`interrupted`），不是略過。Touka 重開後，還沒開跑的不見。
- 背景迴圈（含 `/retrigger`）每個脈衝之前再看一次：忙就停在那裡，剩下的脈衝等那一輪收尾之後接著數、不扣配額；這時不記結束、不剪裁，in-flight 標記留著。接著跑之前再查一次主人與能不能被叫醒，之後的脈衝用靈魂那時的角色；`/retrigger` 另外重讀對話、重算原意（人最後說的話）。延後開跑或接著跑的在關機時被取消，標記也留著，重開後列在 `interrupted_runs`。
- 跑到一半你在這段對話說了話，先接你的（ADR-0393 決定 17～22）：`_run_pulse` 在脈衝開始時把時間寫進 ctx 的 `yields_to_person`（只由伺服器寫，請求本文帶同名的沒有用），`run_react_loop` 原本看有沒有按停止的五處改問 `parent_turn.should_stop`：按了停止，或還有下一步而有人說了話（`person_waiting`：有請求在等或在跑、這個脈衝開始後有人開過一輪、社群正在回；無痕不算，子代理不看；被切斷過、重跑的那一次 `cut_before` 為真，不再看社群）。工具真的開始之前 `tool_executor` 再看一次，不做時回 `reason: "person_first"`，不算被拒。已經寫完、沒有工具要跑的算做完。停下的那個脈衝：內容定稿後排成 `graft` 接回（在你那句前面、比剩下的先做），節點的 `notices` 多一則 `person_first`、不標 `generationStopped`，不加 `done`；剩下的照上一條等。脈衝寫完了但當下存不進去（你剛說話、資料庫忙）也接回、算做完；對話不在了、換成別段、這個脈衝接在後面的那一則在它跑的時候被刪了（第一個脈衝是排程的提示，之後的是「請繼續」；都是 `SESSION_NOT_FOUND`）或歸屬變了，照舊以 `error` 結束。存不進去、這個脈衝開始後還沒有人說過話，而存檔最後一則是 `user`、又不是這個脈衝接在後面的那一則（人剛存好、請求還沒到；只有附件的、按重新產生的都算）：先 `closing_saves.expect_next`，等請求到（最多 10 秒）才接回；這次心跳不剪裁，留給那一輪收尾時剪。每個脈衝開始時看排程的提示在不在現在這一版（人改了更早的訊息或重新產生時不在），不在就再寫一次。收尾途中按停止：剩下的不跑，記 `interrupted`。
- 先檢查再寫（ADR-0323 PR 2）：`/awaken` 在寫初始提示**之前**檢查模型（和脈衝同一套解析，`model_override` 優先）、每日自主配額與花費上限；跑不了就不寫提示、不啟動背景迴圈，記一筆 `heartbeat_skipped`，回真正的錯誤碼：沒設主要模型 409 `AGENT_BRAIN_NOT_SET`（原因 `no_brain`），名字只差大小寫等解析不出來時回 `request_model_name` 丟出的碼（例如 409 `MODEL_NAME_AMBIGUOUS`，原因 `no_model`），配額用完或到花費上限 429 `AUTONOMY_LIMIT_REACHED`（1121，原因 `quota` 或 `budget`，兩種共用一個碼）。探針照舊先寫再回、不檢查。背景迴圈每個脈衝前照舊再檢查一次（同一組檢查，多脈衝之間仍可能用完）。心跳端收到錯誤只記 log、不重試，下一次排程照常。
- 背景迴圈每次脈衝前解析模型（和聊天同一個入口 `request_model_name`：自訂連線送原名、其他轉小寫）；拿不到可用的模型（喚醒後主要模型被清掉、經 `/retrigger` 進來、或名字只差大小寫無法判斷）就記 log、結束這次 run，不丟例外、不寫進對話、不送請求。
- 心跳端只要把 409 當成這次喚醒沒做；靈魂設好主要模型後下一次排程照常。

## 活動紀錄與時間感（記憶系統第二批段 4，ADR-0267）

- Proxy 的背景迴圈（`/awaken` 與 `/retrigger` 共用）在 in-flight 標記寫入後記一筆 `heartbeat_started`，在 `finally` 記 `heartbeat_finished`（`pulses_total`、`pulses_done`、`turns`，結束原因 `completed`／`interrupted`／`quota`／`budget`／`no_model`／`model_error`／`error`／`cancelled`／`busy`（跑到一半對話在忙，剩下的又放不進等待名單）；中途讓別人先、剩下的在等時不記（ADR-0393）；`budget` 也包括脈衝花到一輪的花費上限（剩下的不跑，那則可以按「繼續」，ADR-0372）；`model_error` 另記 `error` 種類，只用 `retry.KNOWN_ERROR_TYPES`）；只記靈魂，DebugAgent 的心跳不記。Proxy 啟動時掃到的 in-flight 標記各記一筆結束原因 `crashed`（帶 `started_ms`，和正常結束同一個鍵、可信紀錄起點以前的不記）；`/awaken` 被擋時記 `heartbeat_skipped`（`reason` 只有 `no_brain`、`no_model`、`quota`、`budget`、`owner_login_expired`、`busy`（這段對話在忙，等的時候被較新的換掉、放不下或等太久，ADR-0393）、`stopped`（等的時候按了停止；刪掉對話不記），同一原因連續被擋只記第一次；前四種 ADR-0323 起在寫初始提示之前檢查）；`<continuity>` 的自主執行那一行看最新一筆（ADR-0318）。滑動視窗的 finally 觸發點與順序不變。
- 每個脈衝送出前，靈魂的請求最後一則 user 尾端附 `<continuity>`（心跳模式：人類多久沒來、上一次自主執行、最近完成、任務看板），只在送出的請求、不寫回對話樹；審查員的原意不含它。心跳另寫一行「沒帶聊天的技能與這段對話的專案說明」（ADR-0323）；這個脈衝有帶專案時改寫成「沒帶聊天的技能，有帶這段對話的專案」（ADR-0393）。不是靈魂的代理人（例如 DebugAgent）拿精簡版：現在時間、沒人在場、第幾個脈衝（有上限時加上這個脈衝最多幾個工具輪）與被誰叫醒、同一句沒帶技能與專案（只有列出的工具），不讀活動紀錄、看板與家。
- 原本的時間前綴保留：nudge 前綴格式逐字不變，時間和區塊的 Current time 是同一個值；第一個脈衝的初始提示前綴是 `/awaken` 寫入當下。
- 靈魂的心跳請求帶主線的前情（`<soul_prelude>`，在家或子對話都帶），不帶家原文（`inject_mainline(mode="heartbeat")`，ADR-0305）。在家時另帶還沒交接完的舊家原文（ADR-0306）。
- 心跳帶這段對話綁的專案（ADR-0393）：每個脈衝組一次 `<project_context>`（和聊天同一個 `project_block`），接在 system 後面。對話主人看得到那個專案、也還能用這個靈魂才帶；`/retrigger` 時專案看按的那個人；有記是誰排的排程，排的人也要看得到，檔案、git、指令工具也照他核對（ADR-0400；更新前就有的，工具不核對）；對話沒有主人（心跳自己建的家與頻道）、主人不在或停權、靈魂換給別人了、專案是別人的、佔位的專案都不帶。專案自己的 `AGENTS.md` 只在對話主人就是專案主人、而且還擁有這個靈魂時帶；`/retrigger` 還要是他本人按的，管理員按別人的對話時只帶說明。讀不到時不帶、心跳照跑，記 log。專用空間的專案改說「沒有人在場，不能跑指令，檔案工具照常」；權限、送審與工具清單都不變。
- 心跳組這段對話自己的歷史時，助理那則存下的工具步驟寫成工具紀錄（`utils/tool_records.annotate_history`，詳細；最近 10～19 輪詳細、再往前 50 輪簡短），所以在家跑時看得到網頁回合用過的工具與結果開頭；假的紀錄標記換掉（ADR-0319）。
- 心跳脈衝用過的工具也存下來（ADR-0319 PR 2，`utils/tool_step_collector.py`）：掛在這個脈衝最後寫入的助理節點的 `steps`，只用了工具、沒寫文字的脈衝也寫一則內容空白的回覆；核准只存結果，結果 2,000 字、參數值 500 字、每則 30 步為上限。畫面因此看得到心跳的工具卡，下一個脈衝的工具紀錄也看得到。
- 失敗怎麼存（ADR-0322 PR 2a）：脈衝的模型失敗時，已經寫出的文字與工具步驟照存，這個脈衝最後寫入的節點加 `generationFailed: true`（一個字都沒寫也留一個空節點），不再把失敗句存成靈魂的回覆；dispatcher 沒接到的例外也這樣收（ADR-0364）；其他地方出例外、整個心跳停下時寫一則空的 `System` 節點加同一個旗標，錯誤原文只進 log。組歷史時加「〔本回合出錯，沒有完成〕」（ADR-0318）。
- 小提示（ADR-0322 PR 2b）：脈衝串流裡的 `turn_notice` 事件不接進回覆文字，存在這個脈衝最後寫入的助理節點的 `notices`；被使用者停止時節點加 `generationStopped: true`，下一個脈衝組歷史時加停止記號（ADR-0318）。組歷史時拿掉舊回覆裡的日誌行。
- 換家之後的舊家（ADR-0306）：`/awaken`（指定這段、家模式讀到家之後才被換走；獨立模式的預設頻道也查，只是防線，現在離開頻道家不建紀錄）與 `/retrigger` 這段都回 409 `SESSION_OLD_HOME_READ_ONLY`，不寫入、不排背景；讀不到交接紀錄時回 `SESSION_SAVE_FAILED`、不放寬。檢查在選好對話之後、寫初始提示之前，兩者不在同一個交易（中間剛好換家時整次跑在舊家，同 IDE 的已知空檔）；跑到一半才換家時剩下的脈衝照樣寫完（排程設的次數；`/retrigger` 最多 5 個）。`/awaken`（每種模式，含指定一段還沒用過的新家）與 `/retrigger` 開新的一輪之前記「新家開始用」；沒有家時建家和設家走同一套交接紀錄，同一個交易裡確認沒有別的家（有就整筆退回）。升級前就當家的頻道換走時不建紀錄，頻道模式照常。
- 靈魂的一次心跳結束時（至少完成一個脈衝、開跑之後沒被重置或刪除），在背景排一次前情維護（換家交接、子對話回報，ADR-0307）；這時這次心跳已經拿掉登記，排程不拉長心跳。跑在獨立頻道（`touka.hb.v1.*`）時，這次維護也替那個頻道寫回報給家；同一頻道上次回報不到 6 小時就等閒置規則補寫，一次只送最近 24 小時（ADR-0319 PR 3）。
- ToukaHeartbeat 服務本身不變。

## 刪除、重置、記憶清除期間（舊審查報告丙-4，ADR-0287）

- 刪除靈魂、重置、記憶清除期間，這個靈魂被標記（`services/destructive_ops.py`）；真的要動手時叫停（重置在預檢通過後、刪除在查心跳時），叫停讓這個靈魂的代數加一，沒做成的操作不動代數。
- `/awaken` 在擁有者與能力檢查之後、找或建對話之前回 409 `AGENT_RESET_IN_PROGRESS`（1415）；寫初始提示之前再看一次代數，找或建對話期間開始的也擋。心跳端把 409 當成這次喚醒沒做，下一次排程照常。
- `/retrigger` 讀完對話之後檢查，同樣回 409、不派發，「上次未完成」照留。
- 兩個入口都把檢查時的代數交給背景迴圈；迴圈開跑時已標記、或之後被叫停過，就不開跑、什麼都不寫（不寫進行中標記、`heartbeat_started`）。登記成功之後才清上一次殘留的中斷旗標。
- 每個脈衝前，標記還在或開跑之後被叫停過就停（結束原因 `interrupted`）；重置先做完也照樣停。中斷旗標被前景訊息清掉時，這個脈衝會跑完，下一個脈衝前才停。這時脈衝的一般錯誤訊息不寫進對話。
- `finally` 遇到同樣情況就不寫 `heartbeat_finished`、不剪裁。進行中標記照舊在剪裁前清；背景活動與登記留到剪裁做完才拿掉（例外或被取消時也拿掉）。
- 刪除時這個靈魂還有心跳在跑：叫它停下（同一個對話的中斷旗標），回 409 `SOUL_HEARTBEAT_RUNNING`（1419），什麼都不清；那次心跳留下的活動紀錄要先重置，建議先暫停這個靈魂的心跳排程。重置時也叫它停下，但照常重置（勾清除時在預檢通過之後才叫停）。
- 心跳派出的子代理不用另外登記：靈魂被重置或刪除時，在跑的、排隊中的約 0.5 秒內自己停（ADR-0391）。

## 發布前來源契約：排程交易與憑證（ADR-0230）

此節為已實作來源候選，B2／B3 階段接受；最終 B6 見 ADR-0230；發布／live 狀態當時記在 HANDOVER，現在只留在開源前的私人歷史。

- HB `GET/POST /v1/schedules`、`DELETE /v1/schedules/{id}` 沿 Bearer secret。GET 保留原欄位 presence，ETag 是 schedules-only canonical revision，不包含 token；mutation 在同一交易 lock 內檢查可選 If-Match。
- 不認得的、在別處改過的排程要人確認才跑：Proxy `POST /v1/heartbeat/schedules/confirm`（ADR-0400，見 [PROXY_INTERFACE](PROXY_INTERFACE.md)）；它只寫主程式的表，不動 Heartbeat。
- 真人管理走 Proxy `/v1/heartbeat/schedules`：fresh human JWT、一般 user 限 owned agents、admin 全域；更新驗舊／新 agent，隱藏 ID 不洩漏。bridge 必帶 If-Match，409 無副作用。
- `models.py` 是純模型 SSOT，`sync_heartbeat_models.py` 生成 Proxy 投影；舊合法 `9:00`／`09:00` 與未指定欄位保持。重複 schedule ID、等價 daily 時間、無效工作及非有限 JSON 拒絕。
- 每週幾（2026-12-30）：每日排程可以帶 `weekdays`（0＝週一到 6＝週日，看台北那一刻是星期幾；空的或沒有這一欄＝每天；超出範圍、不是整數都拒絕；重複的和每日的時間一樣，開著才擋）。只有 `daily` 看它，別的模式帶了沒有作用。
- 時間過了的單次：`POST /v1/schedules` 存成開著、而那個時間已經到了，回 400 `HEARTBEAT_ONCE_IN_PAST`（5113），什麼都不改；停用的照收。只看正在存的那一筆：清單裡有別筆過期時，其他排程照常存、停、刪，開機也照常。
- 兩個服務版本不一致：`GET /status` 的 `knows_weekdays` 說它懂不懂星期幾（看載入的模型有沒有這一欄，不是寫死的）。bridge 存「開著、每日、有星期幾」的排程（和原本那筆合併之後）之前先問；不是明確的 `true`、或問不到，就不送出，回 409 `HEARTBEAT_WEEKDAYS_UNSUPPORTED`（5114）或 502。停用與沒選星期幾的不多問。Docker 只掛 `awaken.py`，更新時要重建 ToukaHeartbeat 的映像，只重啟不夠。
- 退回舊版：舊的 ToukaHeartbeat 不看 `weekdays`，選了星期幾的排程會變成每天跑。退之前先停用它們，兩個映像一起退；設定檔裡的星期幾會留著，再升回來就照舊。
- StorageService 僅確定缺檔時初始化；讀取／解析失敗及 dangling link 保留原件、不生成 token。保存採原子 replace 與 durability 回報；ScheduleService 保存實際 trigger／next_run_time，套用失敗補償一次，不能證明恢復時 degraded。
- runtime 讀取或解析失敗的 persisted state 為 UNKNOWN；pause 失敗的 engine state 為 UNKNOWN。應用 callback 閘阻擋後續 outbound，不宣稱已撤銷既有 in-flight 工作。
- 同一 TokenProvider 供管理、trigger、ProxyClient；共享設定優先，持久 fallback／產品生成維持本機管理用途。共享設定未就緒時 trigger 不建立工作、client 不建 HTTP；shared_ready 只表示本機可提供憑證，不代表 Proxy 健康。
- `TOUKA_ENV_FILE` 明示後優先且不回退其他 env。兩服務需要重新載入同一持久設定；不支援隱含 hot rotation。Proxy plain secret 與合法 service JWT 的既有語意保持。
- client 與 bridge 單送、無 redirect／retry、整體 10 秒；錯誤不回傳原始 exception／輸入。mutation timeout 明示結果未知。HTTP 回應與提交／持久／引擎狀態須分開解讀。
- 出貨錯誤 SSOT 是 `ToukaProxy/config/errors.json.example`，同步 HB／Chat；舊 Proxy registry 缺項只做 in-memory fallback，不修改既存檔。

所有自動化使用 owned env/config/data 與 mock transport，包含 fresh-process restart；詳見 [ADR-0230](adr/0230-heartbeat-transaction-and-credential-contracts.md)。

本文件定義了 ToukaHeartbeat（自主脈衝調度器）的對外 API 端點、排程格式以及單一事實來源 (SSOT)。這套系統負責在背景自動「喚醒」模型代理人，驅動其進行自主思考與任務執行。

---

## 🔗 與記憶系統的獨立性 (Independence from ToukaMemory)

**重要澄清**：ToukaHeartbeat 與 ToukaMemory 是**完全獨立**的兩個系統：

| 維度 | Heartbeat | ToukaMemory |
|-----|-----------|------------|
| **責任** | 排程與預算決策 | 記憶儲存與工具執行 |
| **通訊方式** | HTTP Webhook → Proxy | 整合模式：Python 同行程直接掛載（唯一模式，ADR-0116） |
| **運作模式** | 無 MCP 模式（始終獨立） | 整合模式單一部署（ADR-0116 已退役獨立 MCP 模式） |

**通訊流程**：
1. Heartbeat 定時檢查排程
2. 發送 HTTP Webhook 至 `ToukaProxy:/v1/heartbeat/awaken`
3. Proxy 呼叫 `AutonomyService` 檢查預算
4. 若預算充足，Proxy 將任務註入同行程掛載的記憶系統（整合模式，唯一模式）
5. 記憶系統工具內部透過 `get_resource_proxy()` 取得注入的真實 `ResourceManager`（取不到即 fail-loud，ADR-0116）

**Proxy 的責任**：作為橋接層，不直接實作工具邏輯。

## 🔐 Headless MCP workload OAuth（ADR-0207）

Heartbeat 是 P8-B 唯一允許的 workload execution kind；Heartbeat 本身不保存、不取得 OAuth
client secret 或 user bearer，所有授權、exchange、audit 與 egress permit 均在單一
ToukaProxy process 內完成。

- **Direct**：installation 明示 `oauth_client_credentials`＋`workload_authority_kind=direct`，
  Proxy 以獨立 workload profile/credential 交換短命 access token。
- **Owner delegation**：owner 對自己擁有的 agent 建 exact installation generation＋raw tool＋
  scopes＋expiry policy；Proxy 每次呼叫重驗 exact P8-A active grant，不複製 token。
- **一律拒絕互動**：headless 不開 browser、不等待 popup、不進 MRTR/HITL，也不因 Auto／
  YOLO 推導同意。缺 credential/delegation、過期、撤權、generation/tool/scope 不符皆 fail-loud。
- **撤權次序**：停止新 permit、取消 in-flight task、等待 send task exit acknowledge，再完成
  credential/delegation/source-grant mutation；permit TTL 不可當作完成證據。
- **部署前置**：P8-B 只支援 single Proxy process＋local filesystem exclusive lock；
  Heartbeat 排程器仍可獨立，但不得水平擴展 Proxy workload runtime。

---

## 💓 核心排程 API (Schedules)

Heartbeat 作為一個獨立的調度引擎，提供對自主任務生命週期的 CRUD 操作。

### 🔐 排程 API 認證 (C9 fix) ⭐
所有 `/v1/schedules` 端點（GET / POST / DELETE）**必須**帶有效 Bearer Token：

```
Authorization: Bearer <heartbeat_token>
```

TokenProvider 優先採用共享設定，再由 StorageService 讀持久 token，確定缺檔才初始化／生成並持久化；讀取或解析錯誤不生成替代值。fallback 可供本機管理，outbound 仍要求 shared setting。Token 不符回 HTTP 401。

### 1. 排程清單
- **端點**: `GET /v1/schedules`
- **輸出**: `HeartbeatSchedule[]`
- **認證**：要求 Bearer Token（C9）

### 2. 建立或更新排程
- **端點**: `POST /v1/schedules`
- **認證**：要求 Bearer Token（C9）
- **說明**: 由於 Heartbeat 運行於隔離容器，其 DTO 保持 `agent_id: str` 型別（標註 `# noqa: IDENTITY_SSOT`）。
- **輸入 (HeartbeatSchedule)**:
  ```json
  {
    "id": "optional-id",
    "agent_id": "Charlie",
    "active": true,
    "mode": "interval | daily | once",
    "interval_minutes": 60,
    "daily_times": ["08:00", "22:00"],
    "weekdays": [0, 2, 4], // Optional. 每日排程只在這幾天跑：0＝週一；空的＝每天
    "once_datetime": 171XXXXX, // UNIX Epoch MS
    "pulse_count": 1,
    "pulse_slots": null, // Optional. 若為 null 則自動跟隨 ToukaProxy 的全域「安全設定」
    "init_prompt": "如有需要請處理...",
    "session_mode": "home | independent"
  }
  ```

### 3. 指令手動觸發 (Manual Trigger)
- **端點**: `POST /trigger`
- **說明**: 驗證管理 token 與同次共享 readiness，通過後建立單次喚醒工作；fallback 未就緒不建立 task／HTTP。
- **輸入 (TriggerPayload)**:
  ```json
  {
    "token": "heartbeat_secret",
    "agent_id": "AgentID",
    "pulse_count": 1,
    "pulse_slots": null, // Optional. 指定本次手動脈衝的 ReAct 輪數
    "session_mode": "home"
  }
  ```

---

## 🚥 系統狀態與時間 (Observability)

### 1. 服務狀態
- **端點**: `GET /status`
- **輸出**:
  ```json
  {
    "status": "running",
    "active_jobs": 5,
    "knows_weekdays": true, // 看得懂排程的 weekdays；沒有這一欄就是舊版
    "time_taipei": "2026-04-01 22:40:00",
    "time_utc": "2026-04-01T14:40:00Z"
  }
  ```

---

## 🔄 數據流與 SSOT (Single Source of Truth)

Heartbeat 系統必須嚴格遵守時間 SSOT 與配置統一原則。

| 功能模組 | SSOT 來源 | 存放位置 | 說明 |
| :--- | :--- | :--- | :--- |
| **排程配置** | `config.json` | `/app/config/config.json`（ADR-0150：改掛設定『目錄』/app/config；非 Docker 回退 `/app/config.json`） | 儲存所有 Agent 的喚醒頻率與參數。由 `StorageService` 管理。 |
| **通訊令牌** | TokenProvider | 共享設定優先，其次受管持久 token | fallback僅本機管理；outbound需要共享設定，不能推定Proxy健康。 |
| **執行日誌** | `heartbeat.log` | `/app/heartbeat.log` | 記錄每次觸發的成功與失敗。 |
| **時間基準** | **UNIX Epoch** | 系統層級 | 內部儲存與計算一律使用 Epoch；介面顯示轉為台北時間。 |
| **依賴配置** | `requirements.txt` | `/app/requirements.txt` | 定義執行所需套件。必須包含 `apscheduler` 與 `pydantic-settings`。 |
| **環境配置** | `config.py` | `/app/config.py` | 使用 Pydantic BaseSettings 的強型別配置定義。支援環境感知互斥載入（ADR-0052）：明示TOUKA_ENV_FILE時優先且不回退；未明示才沿原整合／獨立路徑。 |

## 🚦 權限與安全 (Security & Auth)

### 1. 喚醒授權 (Capability Check) ⭐
Proxy 在接收到 `awaken` 請求時，會檢查 `config/identity_map.json`。
*   **規則**：Agent 的 `capabilities` 必須包含 `"heartbeat_awakening"`。
*   **角色綁定**：心跳觸發時，系統會自動載入該 Agent 所屬 RBAC 角色的工具權限。只有靈魂、DebugAgent、DispatchAgent 能有角色與 `heartbeat_awakening`；其他 ID（自訂模型、群聊等）一律 Base、沒有能力，喚醒回 `HEARTBEAT_UNAUTHORIZED_AGENT`（ADR-0245）。
*   **心跳白名單（ToukaChat）**：只列上述三種 ID，依 `/identity/agents` 的有效能力顯示（靈魂經類型規則得到的也算）；授予或撤銷時以有效角色與能力為底，經 `POST /identity` 寫覆寫，不再把靈魂降級成 Base（ADR-0245）。
*   **SSOT**：`identity_map.json` 是唯一的身分權限源碼，原有的 `heartbeat_whitelist.json` 已正式廢除。

### 2. 擁有者 Token 效期檢查 (P26 fix) ⭐
*   Proxy 在執行 `/heartbeat/awaken` 時，比對擁有者最晚的續期卡到期時間（`owner.latest_refresh_exp()`：所有裝置的 session 與升級前的舊欄位取最晚，ADR-0334）是否仍有效。
*   **Grace Period**：比對條件為 `now_sec >= (owner.latest_refresh_exp() + 30)`（加入 30 秒容錯），避免時鐘偏差（clock skew）在臨界點誤拒合法請求。
*   超過 grace period 回傳 `HEARTBEAT_ORPHAN_AGENT`（HTTP 403）。
*   擁有者停權中同樣回 403（原因記成 `owner_login_expired`，日誌寫停權；ADR-0334 修訂）。只看 `users.json` 裡第一位擁有者；只擋新的喚醒，已經在跑的多脈衝會跑完。

### 3. 診斷日誌等級 (P29 fix)
*   Heartbeat 流程中的「驗證通過」等正常狀態訊息必須使用 `logger.debug()`，不得使用 `logger.info()`。
*   `logger.info()` 保留給使用者可見的重要事件（喚醒啟動、任務完成、錯誤警告）。

### 2. 服務令牌驗證 (Service Token Validation — SOLID-SRP) ⭐

`POST /v1/heartbeat/awaken` 採用 **雙重守衛**：

#### 守衛 A：服務層驗證（`verify_heartbeat_token` Depends）

```python
def verify_heartbeat_token(
    request: Request,           # X-Heartbeat-Token header
    req: HeartbeatAwakenRequest,  # req.token body fallback
) -> str:
```

**所有** token 驗證邏輯封裝於此純函式（SSOT）：
1. 提取：`X-Heartbeat-Token` header 優先，其次 `req.token` body
2. 策略 A：若 `HEARTBEAT_TOKEN` 已設定且匹配 → 直接接受
3. 策略 B：解碼 JWT，需 `{"sub": "heartbeat", "type": "service"}`；不符則拋 `HEARTBEAT_INVALID_TOKEN`
4. 任何異常均包裝為 `ToukaException(ErrorCode.HEARTBEAT_INVALID_TOKEN)`

`awaken_agent` body 中**不包含**任何 token 驗證邏輯（由 `test_awaken_agent_body_no_longer_contains_inline_validation()` TDD 靜態確認）。

#### 守衛 B：人類授權驗證（body 邏輯）

- 驗證 Agent 所屬人類擁有者（`users.json` SSOT）
- 驗證 Refresh Token 效期（超過 30 天未登入則拒絕喚醒）
- 擁有者停權中一律拒絕喚醒（停權會撤銷全部；升級前就停權、session 還留著的帳號也擋下；原因記成 `owner_login_expired`，ADR-0334 修訂）
- 擁有者只登出一處時，別處還登入著就照常喚醒；登出最後一處或「登出所有地方」之後才擋（ADR-0336）
- 驗證 Agent 是否具有 `heartbeat_awakening` capability

### 3. 安全策略映射 (Security Level) — DA24 加固 ⭐
Heartbeat 呼叫時會根據請求參數與角色定義決定整次 run 的模式。映射由**允許清單** `ToukaProxy/src/utils/auth_mode.py` 的 `mode_for_level()` 統籌（**SSOT**，ADR-0246）：
*   **`safe` 模式** ⮕ 脈衝期間是 **`Auto`**（無人在場：唯讀與 safe 類照跑，終端與高風險工具直接拒絕、不叫審查員）。
*   **`full` 模式** ⮕ 脈衝期間是 **`YOLO`**（僅限已指派為 `owner` 角色的 Agent；底線 F1–F4、F7、F8 仍拒絕）。
*   **未知值（typo/亂碼）⮕ fail-safe 回 `Manual`**（最嚴，並記 warning）。**DA24 修正**：原邏輯 `"SafeAuto" if level=="safe" else "FullYOLO"` 會把**任何非 `"safe"` 值都升級為 FullYOLO**（全自動、無 HITL）；後來僅明確的 `"full"` 才給全自動，看不懂的值先退回 SafeAuto，2c 起退回 Manual。

---

## 📡 側欄看得到的心跳活動 — ADR-0300

`services/activity_registry.py` 記錄進行中的背景活動（`/v1/stats` 的 `background_activity`），也給 `GET /v1/ui/activity` 的 `background`。心跳結束時另記一筆（`record_finished`，最多 200 筆、只放記憶體），給同一端點的 `finished`：放在 `_process_heartbeat_loop` 內層 `finally` 的最後，前端看到就會下載這段對話，放太早會下載到剪裁前的內容；第一輪之前就停的也要記，對話可能已經寫進去了。probe 與提早 return 不記。

## 🔁 UI 一鍵重新觸發 (Retrigger) — ADR-0078 ⭐

當機/被誤關時，進行中的背景多脈衝迴圈會在 `autonomy_log.json` 留下 in-flight 標記（`AutonomyService.mark_heartbeat_in_flight`，`_process_heartbeat_loop` 起點落盤、`finally` 清除；每次心跳一個鍵 `run_key`，只清自己那一鍵，同一個靈魂並行的兩次互不清掉，ADR-0364；`done` 是做到第幾個脈衝，每個存好就更新，ADR-0393）。掃描結果每次心跳一筆、帶 `kind: "heartbeat"`；`interrupted_runs` 另有網頁那一輪的 `kind: "turn"`（見 PROXY_INTERFACE 1.10b），重新觸發只認心跳那種；刪掉那段對話、或重置那個靈魂之後就不再列（`clear_interrupted_run`、`forget_interrupted_runs`，ADR-0393）；網頁那一輪在原對話按「繼續」（`POST /v1/ui/sessions/{id}/continue`，ADR-0367）。跑到一半的那個脈衝另有存檔點（ADR-0364）：重開後對話裡有一則標「Touka 重開，這一輪做到一半」的回覆，帶做到一半的文字與步驟，編號和完整紀錄同一個，可以按「繼續」。ToukaProxy 啟動時 `scan_and_clear_interrupted()` 掃描各 agent 殘留標記，折進 `GET /v1/stats` 的 `interrupted_runs`，前端系統面板顯示「上次有 N 件沒做完的事」：心跳那幾筆給「重新觸發」按鈕，網頁那一輪給「開啟對話」。`interrupted_runs` 與 `background_activity` 只列呼叫者能存取的靈魂（規則同 `can_access_session`），一般使用者看不到別人靈魂的紀錄（2026-10-28）。

- **端點**: `POST /v1/heartbeat/retrigger`
- **認證**：以**人類擁有者**身分驗證（`get_verified_identity` + `resource_manager.is_owner`），**非** service token——供登入使用者從 UI 直接重跑自己擁有的 agent。
- **守衛**：擁有權守衛（`is_owner`）＋ 能力守衛（`can_awaken`，須具 `heartbeat_awakening`）＋ 會話須存在（404）。重跑一律以 Auto 執行，所以再過 session 寫入同一個模式授權：只有 admin 或人類擁有者（Debugger 旁路與代理身分都 403）；會話的 `agent_id` 必須是這個靈魂、呼叫者要能存取它，否則 403（R-2c，ADR-0246）。
- **專案**：對話綁的專案是別人的（或當下讀不到主人）時回 403 `AUTH_PERMISSION_DENIED`，在任何變動之前，「上次未完成」照留；admin 不受限（ADR-0377）。跑到一半才綁上的專案也照按的那個人核對。
- **安全**：**強制 `Auto`**（UI 重新觸發永不升級 `YOLO`；無人在場不跑終端、不叫審查員）；`pulse_count` 可以不帶：跑「上次未完成」那筆剩下的（總數減 `done`），找不到那筆就跑 1 個；一律夾在 `1..5`；仍受每日配額約束。
- **刪除、重置、清除期間**：回 409 `AGENT_RESET_IN_PROGRESS`、不派發，「上次未完成」照留（ADR-0287）。
- **這段對話有一輪正在跑時**：回 409 `SESSION_TURN_RUNNING`（1235）、不派發，「上次未完成」照留（ADR-0372）。是人按的，不排進等待名單；開跑之後中途碰上忙，剩下的照樣等（ADR-0393）。
- **語意**：不新建會話、不重寫 init prompt——對既有（中斷）會話派發延續脈衝，沿用既有歷史（`_execute_single_pulse` 於上一則為 assistant 時自動補 user nudge 續跑）。第一個脈衝真的開始時（不忙、有額度、有模型）才自 `interrupted_runs` 移除（`clear_interrupted_run`）；全部略過就留著，可以再按一次（面板收到 202 就先把那筆藏起來，重新整理後才看得到；ADR-0372）。
- **輸入**:
  ```json
  { "agent_id": "Charlie", "session_id": "home_Charlie_xxxx" }
  ```
- **輸出**: HTTP 202 `{ "status": "accepted", "session_id": "...", "message": "..." }`

---

## 📡 脈衝通訊協議 (Proxy Awakening)

當排程觸發時，Heartbeat 會向 `ToukaProxy` 發送 `POST /v1/heartbeat/awaken` 請求。Payload 包含：
- **`init_prompt`**: 自動注入當前時間標記（如 `【目前系統時間：2026-04-01 22:40:00 (週三)】`），下一行寫「〔這是排程心跳的預設提示，由系統送出，不是人當下說的話〕」（ADR-0323；開頭那行不變，舊提示不回頭改）。**DA24 加固**：呼叫端可控的 `init_prompt` 在注入 agent 特權 LLM 脈絡前，先經 H3 `sanitize_memory_content`（8000 字截斷＋注入偵測）消毒；傳給背景脈衝 loop 的也是消毒版。
- **`agent_id`**: 指定要喚醒的代理人。
- **`pulse_count`**: 該次喚醒允許執行的最大連鎖反應次數。
- **`session_id`**: 指定對話發生的頻道（通常為 `home`）。

**多脈衝之間的 nudge**：脈衝補給以 user 角色、`name=user_intent.SYSTEM_SPEAKER` 寫進對話樹（另一種「自主行動階段完成」是模型寫出「--- … 自主行動」時切段插的，ADR-0323 拿掉切段後不再產生，舊對話裡的照舊帶這個 name；每個脈衝整段存成一則）；審查員據此判斷不是人話，前端的訊息導覽列據此不畫線（雙端常數，`test_system_speaker_contract.py` 核對）。初始提示不帶這個 name。

## 📦 部署與執行規範 (Deployment) ⭐
為了確保容器環境的穩定性，ToukaHeartbeat 遵循以下規則：
1. **絕對匯入**：嚴禁使用相對匯入（如 `from .config import ...`）。
2. **組件解耦 (SOLID)**：核心邏輯必須拆分為 `StorageService` (IO)、`ProxyClient` (Network) 與 `awaken.py` (Scheduler/Router)。
3. **部署等價性 (Parity Check)**：在每次 Docker Build 之前，必須執行 `scripts/guard_dependencies.py` 通過「Dockerfile 物理完整性檢查」，確保所有本地模組均已包含在 `COPY` 範疇中。
4. **鏡像打包**：Dockerfile 應優先使用 `COPY . .` 並搭配 `.dockerignore` 以防止遺漏重構後的新模組。

---

## 🔄 PostHeartbeat Hook：滑動視窗（Sliding Window）⭐

`_process_heartbeat_loop` 的 `finally` 區塊在家對話且結束原因不是 error、deferred（讓別人先，剩下的在等）時觸發滑動視窗檢查；歸屬或持久化失敗不剪裁（ADR-0276）：

```python
finally:
    if is_home_mode and end not in ("error", "deferred"):
        # 第三個參數：正在回覆的對話不剪（ADR-0372）；剩下的在等時不叫，那一輪自己會剪（ADR-0393）
        await sliding_window_service.check_and_trim(identity, final_session_id, abandon)
```

**行為規則**：
- **家對話**：`check_and_trim()` 先驗執行靈魂與對話歸屬，再估算 token 用量；超過 `trigger_pct` 時先歸檔進舊對話庫，再以 CAS 更新 Session，剪掉的部分在同一交易寫成靈魂前情的一段；剪完之後前情超過上限時在背景合併最舊的幾段，剪裁不等它（ADR-0092、ADR-0264、ADR-0305）。
- **子對話**：完全跳過，`is_home_mode=False` 時不呼叫 hook。
- **失敗隔離**：hook 拋出例外時，`logger.exception` 記錄後略過，不影響 heartbeat 整體結果。

**設定 SSOT**：data 底下的 `config/sliding_window.json`（由 `GET/POST /v1/system/sliding_window` 管理）。

----
*Updated to Sliding Window PostHeartbeat Hook v1.4.0 (2026-05-21)*
*+ ADR-0078：UI 一鍵重新觸發（`/v1/heartbeat/retrigger`）＋ in-flight 標記/當機復原可見化 (2026-06-09)*

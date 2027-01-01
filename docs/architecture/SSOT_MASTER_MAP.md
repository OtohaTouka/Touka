# Touka 系統全球單一事實來源 (SSOT Master Map)

## 子代理的結果講清楚（2026-11-16，ADR-0318）

| 事實 | 唯一來源 | 使用者 |
|---|---|---|
| 模型失敗的種類（固定名稱，表外的當 `unknown`） | `ToukaProxy/src/handlers/adapters/retry.py` `KNOWN_ERROR_TYPES`（由 `_STATUS_ERROR_TYPES`、`_BODY_ERROR_TYPES` 推導）；這一輪的種類寫在 `ctx.model_error_type`（`react_core.fail_round`） | `subagent_tools.SubagentModelError` |
| 子代理結果的結局（完成、部分完成或未確認、失敗）與說法 | `tools/subagent_tools.py` `_OUTCOME_WORDS`、`_outcome` | `dispatch_subagent_group`、同步 `dispatch_subagent` |
| 還在跑與最近結束的子代理（標籤、派它的靈魂、對話、開始或結束時間；結束的另有結果種類、讀結果的憑證、讀過沒有，ADR-0319 PR 4；或讀全文的編號，ADR-0359） | `ToukaProxy/src/services/subagent_registry.py` `subagent_registry`（`FINISHED_PER_CONVERSATION`、`OUTPUTS_PER_CONVERSATION`、`FINISHED_KEEP_SECONDS`） | `subagent_tools._run_subagent`（登記、移除）、`subagent_tools._list_for_next_turn`（背景派出的，以及另存了全文的，結束時記下）、`mission_tools`（`await_dispatch_result` 拿到結果標成讀過）、`continuity_service.running_subagents_line`、`finished_subagents_line` |
| 子代理給畫面的資料（ADR-0342 PR B）：工作狀態每列的欄位與長度、統計資料夾裡的 `subagent.json` | `ToukaProxy/src/models/session_activity.py` `RunningSubagentActivity`（`ACTIVITY_LABEL_CHARS`、`ACTIVITY_GOAL_CHARS`）；`src/models/subagent_origin.py` `SubagentOrigin`（`ORIGIN_FILE`、`ORIGIN_LABEL_CHARS`、`ORIGIN_GOAL_CHARS`）；登記表留的目標長度 `subagent_registry.GOAL_KEEP_CHARS` | `routers/ui_sessions.py`（`/v1/ui/activity` 的 `subagents`）、`subagent_tools._note_origin`、`routers/stats.py`（`/v1/stats` 的 `subagents`）；前端 `lib/session_activity.ts`、`SubagentCard.tsx`（卡片目標也是前 80 字）、`TokenUsage.tsx` |
| 工具紀錄（雙端，ADR-0319） | 後端 `utils/tool_records.py`（寫法、視窗、`annotate_history`）＋`utils/tool_record_marks.py`（固定標記、防偽、`SPACE_CLASS`）；前端 `lib/chat/toolRecords.ts`；黃金案例檔 `ToukaChat/src/lib/chat/__tests__/toolRecords.golden.json`，`test_tool_records.py` 另核對常數與 `utils/secrets.py` 樣式（含紀錄專用的 `_RECORD_EXTRA_KEY_RE`、`_RECORD_KEY_VALUE_RE`，樣式一律 `re.ASCII`，ADR-0324）；後端收集工具步驟 `utils/tool_step_collector.py`（心跳、網頁文字版存檔、SNS 存 `steps`，形狀同前端 `ToolStep`） | 網頁的歷史 `web_history`、前端 `buildApiHistory`、心跳組歷史、家原文 `home_messages_of`、摘要員與 SNS 頻道歷史 `sns_channel_history`（簡短）、滑動視窗本地估算、`guard_service.detect_record_imitation`、`sanitize_history` |
| 網頁這一輪送給模型的歷史怎麼組、一段對話的照片最多附多少（ADR-0386） | 後端 `ToukaProxy/src/utils/web_history.py` `web_history`（從存檔組）、`first_sent_image`、`MAX_IMAGES_CHARS`、`KEEP_IMAGES_CHARS`、`MAX_IMAGES`、`KEEP_IMAGES`、`IMAGE_LEFT_OUT`（帶那一則的編號，靈魂可以再看一次）；附件檔名怎麼清 `safe_file_name`；前端 `lib/chat/buildApiMessage.ts` `buildApiHistory`（無痕、舊版伺服器的補送）；兩邊的字由黃金案例檔 `ToukaChat/src/lib/chat/__tests__/webHistory.golden.json` 鎖住 | `routers/proxy.py` `_fill_stored_history`、`StreamRegistryProvider` |
| 存檔送的差異怎麼算、怎麼接回去（雙端，ADR-0387） | 形狀 `ToukaProxy/src/models/session_persistence.py` `MessagePatch`、`NodeLinks`；算差異 前端 `lib/message_patch.ts` `diffTree`；接回去 後端 `utils/message_patch.py` `apply_patch`；兩邊由黃金案例檔 `ToukaChat/src/lib/__tests__/messagePatch.golden.json` 鎖住 | `SessionListProvider` `save`；`routers/ui_sessions.py` `_patched` |
| 群聊成員看到的訊息（ADR-0322） | `ToukaProxy/src/utils/group_member_view.py`：畫面標籤與分隔（`MEMBER_LABEL_TEMPLATE`、`MEMBER_SEPARATOR`）、群聊成員發言的開頭結尾與防偽（`neutralize_peer_markers`、`peer_marker_index`）、切段與歸屬（`split_group_turn`、`member_messages`）、群聊說明（`awareness_note`、`GROUP_NO_TOOLS_NOTE`）、串流守門（`LabelGuard`）、成員出錯記號（`MEMBER_FAILED_MARK_TEMPLATE`、`member_failed_mark`，ADR-0323）、別名字元（`ALIAS_CHAR_CLASS`）；相鄰 user 合併 `adapters/content_normalize.py` `merge_adjacent_users`（SNS 頻道歷史目前還用自己的合併） | 群聊分發器 `services/dispatchers/group.py`、點名解析 `group_router`、審查員原意 `user_intent`、歷史中和 `soul_service._neutralize_history` |
| 畫面上的小提示（雙端，ADR-0322 PR 2b） | 後端 `utils/turn_notices.py` `TURN_NOTICE_EVENT`、`NOTICE_KINDS`、`MAX_NOTICES_PER_NODE`、`MAX_NOTICE_CHARS`、舊日誌行樣式 `LEGACY_LOG_LINES`／`LEGACY_LOG_MAX_MIDDLE` 與 `strip_legacy_log_lines()`＋前端 `lib/chat/turnNotices.ts` 同名常數，比對測試 `test_turn_notices.py`；黃金案例 `lib/chat/__tests__/legacyLogLines.golden.json` 前後端共用；單一工具的種類 `PER_TOOL_NOTICE_KINDS`（ADR-0342）同樣兩端同名常數一字不差 |
| 回合卡片（雙端，ADR-0341 PR 3） | 後端 `utils/turn_files.py` `TURN_FILES_EVENT`、`CHANGED_FILES_FIELD`、`MAX_TURN_FILES`、`MAX_TURN_COMMITS`、`MAX_PATH_CHARS`、`MAX_PROJECT_CHARS`、`TURN_FILES_STATES`、`FILE_CHANGES` 與 `stored_turn_files()`（`services/git_read` 的兩個上限從這裡匯入）＋前端 `lib/chat/turnFiles.ts` 同名常數與 `parseTurnFiles()`（pytest 比對）；事件由 `services/git_turn_changes.py` 組 |
| 回覆文字與工具步驟的位置（雙端，ADR-0342） | 什麼算回覆文字：後端 `utils/text_position.py` `sse_text_delta`、`utf16_len`＋前端 `lib/chat/streamText.ts` `sseTextDelta`；步驟的 `textAt`／`finishedAt`／`durationMs`／`blocked`：後端 `utils/tool_step_collector.py`（`MAX_BLOCKED_STEPS`、`node_fields(text_shift=, text_length=)`）＋前端 `lib/stream_tree.ts` `applyEventToTree`；黃金案例 `ToukaChat/src/lib/chat/__tests__/toolTimeline.golden.json` 前後端共用（`test_tool_timeline.py`、`toolTimeline.test.ts`）；完成時間 `utils/tool_events.py` `stamp_finished_at` | 畫面 `lib/chat/replyTimeline.ts`（`ReplyTimeline`、`ToolGroupRow`）、心跳／網頁文字版／IDE／SNS 存檔、工具紀錄跳過 `blocked` |
| 上一輪沒做完的記號（雙端） | 後端 `utils/interjection_notes.py` `TURN_STOPPED_NOTE`、`TURN_FAILED_NOTE`，SNS 沒有完整送到的 `TURN_UNDELIVERED_NOTE_TEMPLATE`、`DELIVERY_PLATFORM_NAMES`、`OTHER_PLATFORM_NAME`（ADR-0322）＋前端 `lib/chat/turnNotes.ts` 同名常數，純文字比對測試 `test_previous_turn_marks.py`（含 `test_platform_names_are_identical_to_the_frontend`） | `annotate_node`、前端 `buildApiHistory` |
| 心跳在入口被擋、或等的時候被取消的原因 | `services/continuity_events.py` `HeartbeatSkip` | `routers/heartbeat.py` 的 `/awaken`、`services/after_turn.py`、`continuity_service._run_line` |
| 排程是誰排的、開著還是停了、哪一次跑過（ADR-0400） | `ToukaProxy/src/utils/schedules_db.py`（`schedule_orders`、`schedule_runs`、`schedule_people`；時間與提示仍以 ToukaHeartbeat 的設定檔為準）；叫醒請求、瀏覽器與 Heartbeat 自稱的都不算 | 只有 `services/schedule_book.py` 讀來判斷；刪 `user_sessions` 的每一處都叫 `stop_strays`（`async_db.py`，測試比對呼叫點）；刪靈魂、刪帳號、還原、匯出、清空各叫自己的那一個 |
| 排程的這一次能不能跑、內容有沒有在別處改過（ADR-0400） | `ToukaProxy/src/services/schedule_book.py` `why_not()`、`content()`；時間設定與空白提示的文字是 `ToukaHeartbeat/models.py` `HeartbeatSchedule.when()`、`wake_prompt()`、`DEFAULT_WAKE_PROMPT`（產生到 Proxy；改那一句，提示空白的排程全部要重新確認） | 到點與輪到時（`routers/heartbeat.py`）、排程頁（`heartbeat_schedule_bridge.py`） |
| 等這一輪收尾才開跑的心跳：留幾筆、定時的等多久、什麼時候看一次（ADR-0393） | `ToukaProxy/src/services/after_turn.py`（`MAX_WAITING`、`SCHEDULE_WAIT_SECONDS`；只在記憶體、由事件觸發，不准有計時器或等待，測試釘住）；「忙不忙」是 `home_handover.conversation_busy`，在 `main.py` 啟動時綁進來 | `routers/heartbeat.py`；看一次的地方：`stream_buffer_service`、`dispatcher._maybe_trim_after_chat`、`reply_in_flight`、心跳 `finally`、`destructive_ops.release`（重置、清除、刪除放開標記）；取消：`routers/ui_sessions.py` |
| 心跳跑到一半有沒有人說話、下一步要不要停（ADR-0393） | `ToukaProxy/src/services/parent_turn.py` 的 `person_waiting()`、`should_stop()`；ctx 的鍵 `YIELDS_TO_PERSON`（只有 `routers/heartbeat._run_pulse` 寫）、`CUT_FOR_PERSON` 與 `CUT_BEFORE`（重跑的那一次不再看社群）；「這段對話有沒有人說過話」是 `stream_buffer_service.spoken_since()`；工具沒開始的原因碼 `PERSON_FIRST_REASON`（`services/hooks/tool_hooks.py`） | `handlers/react_core.py`（五處）、`services/tool_executor.py`、`routers/heartbeat.py` |
| 馬上會送出來的那一則（排隊的下一句、剛存好的那句）還沒送達，先等它（ADR-0393） | `ToukaProxy/src/services/chat_trim_wait.py` 的 `expect_next()`、`next_came()`（上限和收尾保存同一個 `CLOSING_SAVE_WAIT_SECONDS`） | 只有 `StreamBufferService._complete` 與 `routers/heartbeat.py` 的 `save_pulse` 登記（測試釘住）；`pending_request` 放行；`home_handover.conversation_busy` 經 `is_waiting` 看 |
| 這次請求是不是群聊（模型名 `ToukaGroup` 不分大小寫，ADR-0323） | `ToukaProxy/src/utils/mcp_request_identity.py` `is_group_model`（`GROUP_MODEL`） | `SoulLayer`、`ToolLayer`、`SkillLayer`、`services/dispatcher.py` 群聊路由、`user_scoped_mcp_allowed`、`utils/local_bridge_gate.py` |
| 對話種類、心跳第幾個脈衝與被誰叫醒（觸發與排程種類只認固定值，ADR-0322 PR 3；選了星期幾的每日排程是 `weekly`，ToukaHeartbeat 送的時候才算，不是排程的模式） | `services/continuity_service.py` `KIND_*`、`HeartbeatWake`、`HEARTBEAT_TRIGGERS`、`SCHEDULE_MODES`、`RETRIGGER` | `routers/heartbeat.py` 的 `/awaken`、`/retrigger`、背景迴圈與補充句 |
| SNS 訊息開頭的發言者行（名稱中和、代號、附件數） | `utils/sns_sender.py` `sns_message_content`、`SENDER_NAME_MAX` | `services/sns_gateway.py`、`adapters/discord_bot.py`、`adapters/telegram_bot.py` |
| 誰核准的說明、審查員理由的上限、停止時多久看一次待審的卡 | `services/approval_flow.py` `APPROVED_BY_PERSON_NOTE`、`APPROVED_BY_REVIEWER_NOTE`、`MAX_REVIEW_REASON_CHARS`、`APPROVAL_STOP_CHECK_SECONDS` | `tool_executor` 的核准路徑、`approval_denied_error` |
| 子代理的名額：一段對話同時幾個、全系統幾個、沒人在場的最多排多久、多久看一次該不該停（ADR-0391） | `services/subagent_slots.py`（`MAX_SUBAGENTS_PER_CONVERSATION`、`MAX_SUBAGENTS_IN_SYSTEM`、`UNATTENDED_QUEUE_SECONDS`、`STOP_CHECK_SECONDS`；`subagent_slots.hold`） | `subagent_tools._run_subagent`（三條派工路都經過）、`_cancel_when_parent_stops`、`mission_tools`（等結果時多久看一次插話）、`tools/builtin/schemas.py`（給靈魂的說明） |
| 一輪屬於誰（開它的人與做事的靈魂），失去存取時照它停 | `services/running_commands.py` `turn_scopes` | `dispatcher`（建串流、開始前再查一次）、`subagent_tools._called_off` |
| 站內等結果憑證的壽命 | `services/dispatch_callback_store.py` `IN_PROCESS_TOKEN_GRACE_SECONDS`、`IN_PROCESS_TOKEN_LIFETIME_SECONDS` | `DispatchCallbackStore`（`register`、`deliver` 記到期時間，`_drop_expired` 清） |
| 子代理耐久結果的位置、檔名與保留期限（data 底下的系統暫存，代理人寫不到；ADR-0324） | `services/subagent_results.py`（`_SUBDIR`、`RESULT_RETENTION_SECONDS`、`prune_expired_results`；位置經 `resource_manager.get_temp_path`） | `subagent_tools._persist_durable`、`mission_tools`（`await_dispatch_result`）、`main.py` 啟動時清一次；重置的 `RETAINED_STORES`、GDPR 匯出的 `EXPORT_EXCLUDED` 列出它 |
| 子代理完整結果的位置、上限與保留（同一種系統暫存；無痕只在記憶體；ADR-0359） | `services/subagent_outputs.py`（`save_output`、`load_output`、`prune_expired_outputs`）；檔名與到期清理的共用做法是 `services/temp_records.py`（`record_name`、`prune_older_than`） | `subagent_tools._put_away`、`tools/builtin/subagent_output.py`（`read_subagent_output`）、`main.py` 啟動時清一次；重置的 `RETAINED_STORES`、GDPR 匯出的 `EXPORT_EXCLUDED` 列出它 |
| 子代理的步驟紀錄（畫面看的；位置、保留、記憶體筆數；ADR-0359） | `services/subagent_runs.py`（`open_run`、`finish_run`、`abandon_run`、`held_run`、`stored_run`、`prune_expired_runs`）；遮金鑰是 `utils/step_redaction.py`（認得的截斷說明列在它的 `_NOTES`；說明的字在 `utils/command_output_buffer.py` 的 `TRUNCATED`、`OMITTED_NOTE`、`SKIPPED_NOTE` 與 `utils/tool_result_cap.py`） | `subagent_tools._settle`、`_put_away`、`routers/subagent_runs.py`、`main.py` 啟動時清一次；重置的 `RETAINED_STORES`、GDPR 匯出的 `EXPORT_EXCLUDED` 列出它 |
| 每一則回覆的完整紀錄（截短之前的工具結果、想的內容、子代理交回的話，和 `@檔案` 當時的內容；ADR-0382） | 表與查詢：`utils/turn_records_db.py`（`turn_records`；刪對話的路徑要呼叫 `forget_session` 或 `forget_agent`；讀一則的全部 `of_message`；由新到舊找字 `newest_records`）；一筆的內容、遮掩、單欄上限與解開（`unpack`、`MAX_RECORD_BYTES`）：`utils/turn_record_body.py`；從送來的字分出附的檔：同檔 `sent_files`（標記用 `utils/user_intent.py` 的 `ATTACHMENT_MARKERS`）；收事件、背景寫入與整則的上限：`services/turn_records.py`；刪掉一則的標記（`kind="removed"` 的一列）：`turn_records_db.follow_save`；啟動清除與保留天數：`services/turn_record_cleanup.py`（`KEEP_REMOVED_MS`） | `utils/tool_step_collector.py`（截短之前交出去）、`services/dispatcher.py`、`routers/heartbeat.py`、`services/sns_gateway.py`、`services/subagent_runs.py`、`routers/proxy.py`（`start_web_records`）、`utils/async_db.py`（建表、存檔時標記、刪除、還原）、`main.py`（啟動清除）；清除時用 `ResourceManager.legacy_archive_files`（每個舊對話庫的名字與檔案）與 `LegacyStore.stored_ids` 看舊對話庫；GDPR 匯出的 `EXPORT_EXCLUDED` 列出它；靈魂讀以前的一則 `services/conversation_beside.py`（ADR-0277） |
| 誰看得到一個子代理（在跑的清單、步驟、完整輸出） | `routers/subagent_runs.py` `subagent_visible` | `GET /ui/activity` 的 `subagents`、兩個 `subagent-run` 入口 |
| 子代理結果的長度上限與省略標示（保留結尾） | `tools/subagent_tools.py` `_RESULT_SUMMARY_MAX`、`OMITTED_HEAD_NOTE`、`_keep_tail` | 子代理的成功、逾時、模型錯誤結果 |

## 系統說明保留、模式與核准說明（2026-11-16，ADR-0316）

| 事實 | 唯一來源 | 使用者 |
|---|---|---|
| 用戶端原本送來的 system（入口記一次、每次覆寫）與「系統加的部分」的切分 | `ToukaProxy/src/services/client_system.py` `capture`、`split`、`CLIENT_SYSTEM_KEY`；寫入點 `middleware/pipeline.py` `ProxyPipeline.execute` | `SoulService.apply_soul_to_request`（靈魂層、群聊、心跳） |
| 系統區塊的分類：不變、會變、接在訊息尾端（`ALL_BLOCK_TAGS` 每個剛好一組） | `services/prompt_blocks.py` `STABLE_SYSTEM_TAGS`、`VOLATILE_SYSTEM_TAGS`、`REQUEST_TAIL_TAGS` | Claude 快取重排、快照、測試 |
| 模式、在場與核准的說法 | `prompt_blocks.build_approval_context`（區塊 `APPROVAL_CONTEXT`） | ToolLayer（有列工具就注入） |
| 這一輪會停在哪裡、哪些做不了的說法（ADR-0316 補註 2026-12-31） | `services/turn_limits.py` `turn_limits`；名單從 `permission_service.policies` 算，數字從各自的常數帶 | `build_approval_context(limits=…)`（ToolLayer） |
| 綁的專案讓每一條指令都要人按嗎（一般專案、有設執行器；ADR-0332） | `services/command_place.py` `every_command_asks` | 專案說明（ContextLayer）、`command_rule` |
| 這一輪的指令照模式的規則跑、每一條都要人按，還是一定被拒絕（ADR-0316） | `services/command_place.py` `command_rule` | 專案說明、`<approval_context>`（ToolLayer、`turn_limits`） |
| 靈魂的指令在執行器裡有哪些程式、套件怎麼裝的說法（ADR-0388） | `prompt_blocks.build_execution_environment`（區塊 `EXECUTION_ENVIRONMENT`）；真的裝了什麼看 `ToukaProxy/Dockerfile`，測試核對兩邊 | ToolLayer（`_inject_execution_environment` 的三個條件都成立才注入；心跳看 `files_place`） |
| 這一輪的 `execute_command` 在哪裡跑：執行器、和 Touka 同一台、打不開（ADR-0389） | `services/command_place.py`：`command_place`；`files_place` 再扣掉每一條都會被拒絕的時候（問 `command_rule`；專案的範圍由 ContextLayer 寫進 ctx 的 `PROJECT_SPACE`） | `<execution_environment>`（有人在場看 `command_place`，心跳看 `files_place`）；`<skill_files>`、`activate_skill` 的回覆（`files_place`） |
| 開著的技能帶了哪些檔、怎麼打開的說法；這一輪給過哪些技能說明（ADR-0389）；這一輪告訴過靈魂位置的技能資料夾、教它複製一次的指令（ADR-0394） | `services/skill_files.py`（`files_block`、`opened_reply`、`TurnSkills`，區塊 `SKILL_FILES`；`open_skill_folders`、`COPY_ONCE`）；有哪些檔、哪些檔名能列只在 `SkillService.list_skill_files`（`MAX_FILES_SHOWN`、`MAX_FILES_WALKED`） | ToolLayer（每次建新的 `TurnSkills`）、`activate_skill`、`react_core._compact`（換成摘要後重設，`folders` 不清）；`open_skill_folders`：Gate 2（`tool_executor`）、終端；`COPY_ONCE`：`tests/docker/executor_check.py` |
| 靈魂自己裝的套件預設等幾天（ADR-0388） | `ToukaProxy/Dockerfile` 寫的三個設定檔：`/etc/uv/uv.toml`、npm 內建的 `npmrc`、`/etc/pip.conf`；數字和 Touka 自己的依賴（ADR-0299）由 `tests/unit/test_uv_dependency_cooldown.py` 釘成同一個 | 映像裡的 uv、npm、pip（含用 `uvx`、`npx` 啟動的 MCP 伺服器）；專案自己的設定優先 |
| 記憶工具不能用的說明（ADR-0323） | `prompt_blocks.build_degraded_note`（`DEGRADED_NOTE_TEMPLATE`） | 四家轉接器的 `prepare_request`（`convert_to_openai` 不再加） |
| 給模型的單一工具結果上限與截斷說明（ADR-0323） | `ToukaProxy/src/utils/tool_result_cap.py`（`MAX_TOOL_RESULT_CHARS`、`TRUNCATION_NOTE_TEMPLATE`、`cap_tool_result`；讀檔結果給畫面的上限 `MAX_SCREEN_CHARS`、`cap_for_screen`，ADR-0363） | `tool_executor.execute_to_queue(for_model=True)`（只有 ReAct 迴圈，給模型和給畫面的兩份都是） |
| 這一輪實際送出的請求有沒有工具（ADR-0323） | `handlers/adapters/base.round_has_tools` | 四家的誠實度檢查、`hold_tool_setting` |
| 看板每格的圖示、狀態字與原因；清單文字壓成一行、中和區塊標籤（ADR-0343 PR 3 自 `context.py` 搬來） | `ToukaProxy/src/services/mission_status.py` `TASK_ICONS`、`task_status_parts`、`task_reason`、`board_text` | `<mission_awareness>`（`middleware/layers/context.py`）、`mission_tools` 的 `get_board` |
| 任務清單的畫面資料（精簡版、完整版）、串流事件 `task_list`（ADR-0343 PR 3） | 模型 `ToukaProxy/src/models/task_list.py`（純合約、`SCREEN_LIMITS` 照抄存檔上限，測試釘住）；轉換與事件只在 `ToukaProxy/src/utils/task_list_events.py`（`TASK_LIST_EVENT_TYPE`、`task_list_summary`、`task_list_view`、`task_list_event`）；`TaskListEvent` 登記在 `models/session_persistence.py` `TRANSPORT_MODELS` | `mission_tools` 收尾（`_push_task_list`）、`routers/ui_sessions.py` `GET /v1/ui/sessions/{session_id}/task-list`、前端 `api.ts` |
| 網頁的任務清單資料（精簡版、完整版、展開狀態、做完的記號；ADR-0343 PR 4） | `ToukaChat/src/lib/chat/taskListStore.ts`（`applyTaskListEvent`、`applyTaskListView`、`needsFullRead`、`clearTaskLists`）；串流事件型別字串 `ToukaChat/src/lib/chat/taskListEvent.ts`（`TASK_LIST_EVENT`，傳輸層不匯入 store）；讀取只在 `ToukaChat/src/hooks/useTaskList.ts`（`loadTaskList`、`useTaskListSync`） | `StreamRegistryProvider`（串流事件）、`connections.ts` 白名單、`SessionListProvider.ensureScope`（清空）、`ChatArea`／`ChatFooter`、`TaskListDock`、`components/task-list/TaskListPanel` |
| 任務清單的存檔格式與上限（每段對話一張，ADR-0343）：第 2 版、`""` 是不屬於任何對話的那張、對話編號的格式、目標／測試紀錄頭尾／產出檔案／卡住原因／步驟數與描述／每個代理人的張數與檔案大小 | `ToukaMemory/src/memory_server/services/mission_manager.py`（`BOOK_FORMAT`、`NO_CONVERSATION`、`DISPATCH_AGENT_ID`、`MAX_CONVERSATION_KEY_CHARS`、`is_valid_conversation_key`、`MAX_GOAL_CHARS`、`MAX_TASK_DESCRIPTION_CHARS`、`MAX_TASKS_PER_BOARD`、`MAX_TEST_LOG_HEAD_CHARS`、`MAX_TEST_LOG_TAIL_CHARS`、`MAX_ARTIFACT_REFS`、`MAX_BOARDS_PER_AGENT`、`MAX_BOOK_BYTES`、`HOME_BINDING_MARKER`；PR 2：`MAX_TASK_ID_CHARS`、`MAX_VERIFICATION_CMD_CHARS`、`MAX_VERDICT_CHARS`、`MAX_ARTIFACT_REF_CHARS`、`MAX_REMOVED_RECORDS`、`MAX_REMOVED_TASK_IDS`、`REMOVED_TASKS_KEY`、`REMOVED_IDS_KEY`、放不下時可以清的沒做完清單 `STALE_OPEN_BOARD_DAYS`；工具結果那一句是 `tools/mission_tools.py` 的 `IDLE_LISTS_CLEARED_NOTE`）；模型 `models/mission.py` `MissionBook` | `mission_tools`、公開合約 `tools/contracts.py`（描述與步數的 `max_length`）、ToolLayer 注入、現在時間區塊、互審、`services/mission_boards.py`、匯出 |
| 任務清單的步驟規則（ADR-0343 PR 2）：相依存在與找環、步驟狀態圖與權限、總體狀態、什麼時候可以整張換新 | `ToukaMemory/src/memory_server/services/mission_manager.py` 純函式 `check_dependency_graph`、`check_transition`、`recompute_status`、`can_replace`；規則擋下丟 `TaskListRuleError` | `MissionManager` 的建立、更新、加、改、拿掉；ToukaDispatch 經同一個 `MissionManager` |
| 任務清單用哪段對話（對話存在、綁看板擁有者、呼叫者能驅動、發請求的人能用這段對話；換靈魂後第一輪的放寬） | `ToukaProxy/src/services/mission_conversation.py` `board_conversation`（查詢 `async_db.session_service.session_binding`；旗標 `ui_persistent_turn` 只由 `routers/proxy._authorize_ui_persistence` 設） | `mission_tools`、`middleware/layers/tool.py`、`continuity_service.inject_continuity`、互審 `run_review_round`（經 `mission_tools` 傳） |
| 這一輪列出哪些內建工具（過濾規則：開發者通道不能用、無痕不提供任務清單） | `ToukaProxy/src/tools/builtin/offered_schemas.py`（`offered_builtin_schemas`、`_HIDING_RULES`；開發者通道判斷 `dev_channel_tool.dev_channel_offered`） | `middleware/layers/tool.py` `ToolLayer` |
| 子代理的時限、一次最多等多久、外部派工沒接通的說法 | `tools/contracts.py` `SUBAGENT_TIMEOUT_SECONDS`（人開的那一輪派的）、`UNATTENDED_SUBAGENT_TIMEOUT_SECONDS`（其他）、`MAX_SUBAGENT_MINUTES`、`MAX_AWAIT_SECONDS`（`await_dispatch_result` 的上限）、`limit_minutes`（說明用的分鐘數）、`EXTERNAL_DISPATCH_NOTE` | `subagent_tools`（`_time_limit` 決定這一次幾秒；執行與派工情境 `_dispatch_situation`）、`mission_tools`（等候訊息、initialize） |
| 指令可以跑多久、同時幾個（ADR-0363） | `ToukaProxy/src/utils/command_limits.py`（`time_limit`、`MAX_RUNNING_IN_BACKGROUND`）；執行器自己的上限 `services/isolation/executor_session.py`（`MAX_SECONDS`、`LONG_MAX_SECONDS`、`seconds_limit`） | `tools/terminal.py`、`runners.py` |
| 公開的模型清單，沒登入看得到什麼（ADR-0034 2026-12-26 修訂） | 登入卡 `ToukaProxy/src/services/identity_router.py` `get_presented_identity`（沒帶回 None、壞卡 401）；哪些算一般模型 `services/models/manager.py` `ModelManager.is_official_model`（來源記在 `models.json` 每筆的 `unofficial`，`_merge_models` 寫）；網址是不是改成中轉站 `services/providers/registry.py` `is_relayed` | `routers/models.py` 三個公開的 GET、`routers/proxy.py` `proxy_models_list` |
| 在跑的指令屬於誰、狀態改變時停哪些（ADR-0363） | `ToukaProxy/src/services/running_commands.py`（`running_commands`、`command_owner`、`*_scope`）；帳號變動比對前後 `utils/user_access.py`，只由 `AuthService._atomic_users_write` 叫停；一輪的起點 `TURN_MARK_KEY` 只由 `identity_router`、心跳的兩個入口與 `sns_gateway` 寫；一次工具呼叫的範圍由 `services/command_ownership.py` 組 | `tools/terminal.py`、`mission_tools.py`、`git_write_tool.py`、`project_binding.py`、`routers/ui_sessions.py`、`routers/system.py` |
| 畫面上的背景指令：列在哪段對話、給看的字、誰停得掉（ADR-0363 PR 2b） | `ToukaProxy/src/services/background_commands.py`；歸屬 `services/command_ownership.py` `shown_in`；遮金鑰與截短 `utils/command_preview.py`；形狀 `models/session_activity.py` `BackgroundCommand` | `routers/ui_sessions.py`；前端 `hooks/useBackgroundCommands.ts`、`components/chat/BackgroundCommandsDock.tsx` |
| 背景指令結束的通知與結束結果（ADR-0365）：誰拿得到、結果怎麼算、怎麼包成資料 | `ToukaProxy/src/services/command_notices.py`（記憶體裡的 `command_notices`、`notice_key`、`outcome_of`、`take_block`；取走並接上、把接上的那一段交給呼叫端 `take_and_attach`，ADR-0368）；結束結果只記在 `tools/terminal.py` `_on_finished`（紀錄的 `outcome`；是不是整段對話的停止殺掉的看 `services/process_registry.py` `stopped_by_session`） | `services/tool_executor.py`（最後的 `return`）、`services/continuity_service.py` `finished_commands_line`、`services/background_commands.py`、`terminal.get_command_result` |
| 工具帶回的圖：收哪些、請求裡最多幾張、換掉時說什麼（ADR-0363 PR 3a） | `ToukaProxy/src/services/tool_images.py`（`ToolImages`、`SentImages`、`MAX_SENT_*`、`KEEP_*`；連歷史帶的一起算最多幾張 `MAX_REQUEST_IMAGES`）；單張大小 `services/project_images.py` `MAX_PROJECT_IMAGE_BYTES`，以前對話的照片 `services/conversation_photos.py` `MAX_PHOTO_BYTES`；哪些模型看得到 `services/models/model_rules.py` `sees_tool_images`；一張圖估幾個 token `utils/token_estimator.py` `IMAGE_TOKENS` | `handlers/react_core.py`、四個 adapter、`tools/file_verbs.py`、`tools/builtin/local_helper.py`（使用者電腦上的圖，ADR-0399）、`services/tool_executor.py` |
| 一輪內清掉較早的工具結果：什麼時候清、清到哪裡、不清哪些、換成什麼（ADR-0368） | `ToukaProxy/src/services/context_room.py`（`CLEAR_AT_SHARE`、`CLEAR_TO_SHARE`、`MIN_CLEARED_CHARS`、`NEVER_CLEARED_TOOLS`、`CLEARED_RESULT_NOTE`；清掉後接著留下的背景指令通知 `cleared_text`、長短不算通知 `result_clearable`）；各家怎麼換 `handlers/adapters/base.py` `ResultSlots`；內容太長的認法 `handlers/adapters/retry.py`（`CONTEXT_TOO_LONG`） | `react_core`（`_clear_to_fit`、`_resend_lines`）、四家 adapter |
| 一輪內摘要整理：什麼時候整理、保留幾步、換進去的那一則怎麼組、摘要員與花費帳（ADR-0369） | `ToukaProxy/src/services/compactor.py`（`KEEP_STEPS`、`COMPACT_MIN_TOKENS`、`BLOCK_NOTE`、`compaction_text`）；門檻與沒效次數 `services/context_room.py`（`COMPACT_AT_SHARE`、`MAX_INEFFECTIVE_COMPACTIONS`）；各家怎麼換 `handlers/adapters/base.py`（`cut_history`、`replace_history`）；拿掉思考區塊 `model_rules.binds_thinking`（整理、清理、換圖都經 `ResultSlots.bound`） | `react_core`（`_make_room`、`_recover`、`_compact`）、`routers/heartbeat.py`、`tools/subagent_tools.py`（花費帳歸零） |
| 這段對話的思考強度（ADR-0363 PR 7） | 模型收哪些等級 `ToukaProxy/src/services/models/model_rules.py`（`effort_levels`），經 `services/dispatchers/route_family.py` 給 `services/effort.py`；選了什麼記在瀏覽器 `ToukaChat/src/lib/effort.ts` | `routers/effort.py`；`hooks/useEffortLevels.ts`、`components/chat/EffortSelector.tsx`、`hooks/useChatStream.ts` |
| 輸入框的 `@檔案`：能附哪些檔、多大、怎麼接在訊息後面（ADR-0363 PR 6） | 讀檔 `ToukaProxy/src/services/project_text.py`（`MAX_TEXT_BYTES`）；寫法與個數 `ToukaChat/src/lib/mentions.ts`（`MAX_MENTIONED_FILES`），後端找網址時要略過它，寫法同步在 `utils/user_intent.py`（`FILE_MENTION`）；接在後面的標記 `lib/chat/uploadClassify.ts` `buildTextInlinePart`，後端認它的是 `utils/user_intent.py` `ATTACHMENT_MARKERS` | `routers/project_files.py`；前端 `hooks/useChatStream.ts`、`components/ui/MentionInput.tsx` |
| 抓網頁：哪些網址能抓、是不是公網、一次多大（ADR-0363 PR 5） | 網址寫法與公網位址 `ToukaProxy/src/utils/public_url.py`；出現過的網址與次數 `services/web_access.py`（`WebAccess`，由 `MonitorLayer` 與心跳放進 ctx）；網頁能報的編碼 `services/web_page.py` `_CHARSETS`；連線與大小 `services/web_page.py` | `tools/builtin/web_fetch.py`、`research.py`、`handlers/interjections.py` |
| 專案自己的 `AGENTS.md`：找哪些檔、多大、一輪給幾次（ADR-0363 PR 4） | `ToukaProxy/src/services/project_rules_context.py`（`ProjectRules`、`RULE_FILES`、`ROOT_BYTES`、`FOLDER_BYTES`、`TURN_FOLDER_BYTES`）；誰會帶到 `routers/proxy._authorize_request_project`（心跳是 `routers/heartbeat._project_for_pulse`，ADR-0393），結果寫 `PipelineContext.project_rules_allowed`；讀檔 `resource_manager.read_project_rules_file` | `middleware/layers/context.py`、`tool_executor.py`、`tools/subagent_tools.py` |
| 讀 PDF 與 notebook：一次幾頁、多大、多少字、逾時（ADR-0363 PR 3b） | `ToukaProxy/src/services/document_text.py`（`MAX_PDF_PAGES`、`MAX_PDF_BYTES`、`MAX_NOTEBOOK_BYTES`、`MAX_PAGE_CHARS`、`PDF_SECONDS`）；行程的記憶體與 CPU 上限 `utils/document_child.py` | `tools/file_verbs.py`（`read`） |
| 確定一個代理人或專案在執行器裡的行程都沒了（清 HOME 之前） | `services/isolation/executor_client.py` `stop_owner`（執行器端 `ExecutorServer.stop_owner`）；行程是哪條指令的看標記：`executor_session.py` `mark_argument`、`read_mark` | `home_wipe._stop_running`、`sandbox_kernel/launcher.py`（`--mark`；不准改別人的上限在 `landlock.limits_filter`） |
| 指令輸出留多少、即時輸出多久送一次（ADR-0363） | `ToukaProxy/src/utils/command_output_buffer.py`（`CommandOutput`、`LiveOutput`、`MAX_SAVED_OUTPUT_BYTES`、`SAVED_HEAD_BYTES`） | `tools/terminal.py`、`command_output_file.py` |
| 存下的指令輸出：檔名、保留數、檔頭、指紋、附到結果的寫法（ADR-0340） | `ToukaProxy/src/utils/command_output_file.py`（`MAX_SAVED_OUTPUT_FILES`、`COMMANDS_DIR`、`saved_file_name`、`attach_save_note`）；存到哪、寫檔與刪舊檔 `services/command_output_store.py`（`resolve_target`、`save_command_output`、重置前等存檔寫完的 `wait_for_saves`） | `tools/terminal.py`（前景、背景、等核准、被停止；`stop_agent_commands`） |
| 窄開關的子代理算誰的（審查員的費用、存下的指令輸出；ADR-0340）；子代理身分的前綴 | `utils/presence.py` `is_project_subagent`、`project_subagent_parent`、`SUBAGENT_ID_PREFIX` | `tool_executor._review_identity`、`services/command_output_store.py`、`subagent_tools`（派出時產生身分）、`utils/command_output_file.subagent_tag` |
| 沒人在場時需要核准的動作交給誰、被擋後的建議 | `utils/presence.py` `no_human_followup`、`blocked_call_suggestion` | `<approval_context>`、`ToolExecutor`、`approval_flow`、`tools/terminal.py` |

## 請求帶的專案要核對（2026-11-16，ADR-0304 補記）

| 事實 | 唯一來源 | 使用者 |
|---|---|---|
| 心跳建家的佔位專案編號（不是專案） | `ToukaProxy/src/utils/async_db.py` `PLACEHOLDER_PROJECT_ID` | `routers/heartbeat.py`（寫入）、`routers/proxy.py`、`isolation/policy.session_project_id`、`routers/ui_sessions.py`（存、刪） |
| 聊天請求帶的專案能不能用 | `routers/proxy._authorize_request_project`（規則沿用 `ui_sessions._can_access_project`），結果寫 `PipelineContext.project_authorized` | ContextLayer（只認這個標記注入 `<project_context>`） |
| 聊天請求帶的對話能不能用（ADR-0377） | `routers/proxy._authorize_request_session`（編號 `monitor.turn_session_id`、規則 `can_access_session`） | 兩個聊天端點（最先檢查） |
| 對話綁的專案這次能不能用（ADR-0377） | `isolation/policy.usable_project`；要說原因用 `project_refusal`／`project_error`（同時問在不在 Touka 裡，ADR-0378；只問是誰的用 `owner_refusal`；要核對誰寫在 `PipelineContext.session_project_requester`，由 `authorization_gateway.project_requester` 決定） | `session_project_id` 的所有使用者、審批卡（`approval_flow.card_project`）、重新觸發心跳；審查員的專案規則不看這個，誰開口都檢查 |

## 模型輸出的外部資源不自動載入、本機連線資訊只給自己（2026-10-30，ADR-0294）

- Markdown 圖片載不載入：ToukaChat `src/lib/markdownImagePolicy.ts` 的 `decideMarkdownImage`（純函式，解析後比來源；後端來源由呼叫端傳 `getActiveProxyUrl()`）。
- 要登入才拿得到的圖（ADR-0392）：抓、共用、清掉只有 ToukaChat `src/hooks/useSignedPicture.ts`（`MAX_PICTURE_FETCHES`、`MAX_PICTURE_MEMORY`）；例外是靈魂拿出來的舊照片（ADR-0277），走 `src/hooks/useOldPhoto.ts`，伺服器只給一般圖片；放大畫面只有 `src/components/ui/PictureDialog.tsx`；專案圖片的網址與哪些檔名算圖片在 `src/lib/projectPictures.ts`。
- 顯示模型輸出的 Markdown：只用 `src/components/markdown/SafeMarkdown.tsx`（`img` 固定交給 `MarkdownImage`、不收 rehype 外掛）；`tests/lint/test_chat_markdown_render_security.py` 釘住只有它能匯入 `react-markdown`。
- 流程圖：畫圖只經 `src/lib/artifacts/mermaidSandbox.ts` 的 `renderMermaidInSandbox`（隱藏沙箱框，沿用 `sandbox.ts` 的 `ARTIFACT_SANDBOX`／`ARTIFACT_CSP`；框裡的 mermaid 瀏覽器版由 `gen:artifact-runtime` 產生成 `src/generated/mermaidRuntime.ts`，產品程式不匯入 `mermaid`）；設定只有 `src/lib/artifacts/mermaidConfig.ts` 的 `MERMAID_CONFIG`（`secure` 的預設項目與三個樣式欄位），輸出消毒只有 `src/lib/artifacts/sanitizeMermaidSvg.ts`（專屬 DOMPurify 實例）。
- ToukaIDE 讀寫檔：路徑只經 `src/mcp/workspacePath.ts` 的 `resolveWorkspacePath`（找最近存在的上層用 `lstat`），讀寫只經 `src/mcp/noFollowFile.ts` 的 `readFileNoFollow`、`writeFileNoFollow`；`read_file`、`FileHandlers` 直接寫與 `diffManager` 讀原檔、按接受都用這些。
- IDE 連線資訊檔的權限：寫的一方是 ToukaIDE `src/mcp/discoveryFile.ts`（`writeDiscoveryFile`，判斷是 `isSafeTempRoot`、`privateDirVerdict`），讀的一方是 ToukaProxy `src/protocols/ide/discovery.py`（`_is_private`、`_private_folders`、`_read_discovery`）。兩邊語言不同、各自執行，所以各有一份；規則以 ADR-0294 決定 9 為準，改一邊要同時改另一邊。內容格式仍是 `contracts.ts` 的 `buildDiscoveryPayload()`。

## 代理人資料夾不跟隨連結（2026-10-30，ADR-0293）

- 區與錨點的唯一定義：ToukaMemory `utils/zone_paths.py`（`Anchor`、`ENFORCED_ANCHORS`、`ALL_ANCHORS`、`anchor_dirname`；判斷只有 `zone_of`、`contains_zone`、`anchor_at`，呼叫端明確傳錨點集合）。目前的 data 根由 `resource_manager` 載入時以 `set_roots_provider` 登記，讀取一律 `current_roots()`；隔離層用 `services/isolation/profiles.layout_zone_roots(layout)`。
- 區裡的路徑：`ZonePath`，只由 `ResourceManager` 的 `agent_drive`、`agent_drive_for`、`soul_drive`、`custom_drive`、`outputs_dir`、`uploads_dir`、`tool_root`、`sandbox_state_proxy`／`sandbox_state_dir`、`anchor_root`（只限明列的呼叫點）與 `zone_rel_from_abs` 交出；I/O 只經 RM 的 `zone_*` 方法（`IResourceProxy` 有對應方法）。字串方法碰區丟 `ZonePathRequiredError`（`resource_manager._plain`／`_plain_tree`；遞迴走訪用 `walk_pruned` 剪掉區）。
- 交給子行程或回檔：`ResourceManager.zone_handoff`（登記表在 `zone_paths`，`HandoffKind`、`is_handed_off`）；包住的 MCP 的 cwd `ResourceManager.handoff_cwd`；檔案下載 `services/zone_file_response.py` 的 `ZoneFileResponse`。
- 區字串（交給沙盒規則、argv、部署條目的資料）：`ResourceManager.zone_text`；回傳或收區字串的函式由 `tests/lint/test_zone_path_guard.py` 的 TF 算出，釘在 `ZONE_TEXT_PRODUCERS`／`ZONE_TEXT_RECEIVERS`，去處只准 `G4_DESTINATIONS`／`G4_ALLOWED`（ADR-0293 PR 2）。
- sandbox state 根（ST）：RM 的 `_state_setting_or_default`（`_zone_roots` 用）與 `sandbox_state_root`；Touka 要在 ST 讀寫的路徑只經 `services/isolation/profiles.proxy_state_zone`／`proxy_state_owner`（版面與 RM 不一致時在建資料夾前丟 `ProfileError`）。
- 技能名稱：`utils/isolation_policy.is_skill_segment`（`validate_skill_id`、`tool_root`、`SkillService._skill_dir` 與 `SkillModel` 都只經它；執行器保留名單引用 `sandbox_kernel/spec.listing_kind`）。`config/skills/<名稱>` 只經 `SkillService._skill_dir` 解析（另擋只差大小寫的別名，目錄名稱用 `ResourceManager.list_child_names`）；更新、安裝、刪除時的系統技能保護只經 `SkillService._refuse_system_skill`（`_is_system_skill`）；內建系統技能名稱 `RESERVED_SYSTEM_SKILL_IDS` 定義在 `skill_service`，`SkillLayer` 引用同一份。演化技能資料夾的 `ZonePath` 由 `EvolutionPathGuard.tool_zone` 交出。
- 靈魂與代理人名稱（ADR-0303）：拼路徑前一律 `is_zone_segment`。靈魂資料夾只經 `SoulService._soul_dir`，名稱要逐字出現在目錄列表，別名不算靈魂。名稱與別名檢查只經 `soul_io`：新的代理人 ID（靈魂、自訂模型）用 `check_new_agent_name`（`soul`、`legacy`、`custom`、`stats` 與個人空間；不收 `~` 與系統代理人的名稱），刪除用 `check_soul_name`，編輯既有靈魂用 `check_soul_folder_name`；個人空間用區內走訪。目標代理人的「認得」檢查只經 `agent_service.check_known_target`，內容快照與舊對話端點共用（範圍是代理人清單）。`is_owner` 的「逐字已知」判斷是 `agent_service.is_known_id`（不含群組這類設定項目）。靈魂資料夾名稱以根目錄修改時間為鍵快取，最多沿用 2 秒，只用來確認名稱在列表裡，不在就重列。靈魂身分編輯靈魂、讀內容快照與舊對話統計的範圍是 `authorization_gateway.require_own_soul`（擁有它的每一位都要擁有目標）。SNS 外人叫得到哪些靈魂另見 §3-K（ADR-0327）的 `sns_may_reach`，兩者不能互相替代。解析前比對磁碟或分享開頭，只經 `memory_server.utils.drive_bound.same_drive`（Windows 原樣交給系統的內部路徑寫法一律不收），檔案工具 `_enforce_root_bound` 與 `ResourceManager.is_within_workspace` 共用。
- 破壞性操作前的連結檢查：`services/agent_reset/orchestrator.refuse_linked_drive`（重置、刪除靈魂、刪除與改名自訂模型共用，錯誤碼 `AGENT_DRIVE_LINKED`）；停掉代理人的指令：`tools/terminal.stop_agent_commands`；改名 `ResourceManager.rename_agent_container`，刪自訂模型資料夾 `ResourceManager.remove_custom_model_dir`；刪除自訂模型資料夾只經 `routers/custom_models._remove_model_dir`（刪除路由、`/v1/models` 的刪除與建立失敗的回滾都經它）。
- 設了 `vault_jail_arg` 的 MCP 伺服器：`services/mcp_vault_jail.apply` 以固定原因拒絕（`tool_executor` 在審批卡與 hook 之前呼叫）。
- 例外被產品程式接住也看得到：`zone_paths.add_observer`／`report`（`ZoneEvent`）；測試期間的絆線與紀錄在 `tests/support/`，換 data 根只經 `zone_data_root` fixture 與 `tests/support/zone_roots.point_zone_roots`。

## Hook（2026-10-28，ADR-0292）

- 設定唯一來源：`config/hooks.json`（`models/hooks.py` 的 `HooksConfig`；種子 `hooks.json.example`，預設關閉）。只經 `PUT /v1/hooks`（人類 admin）改；代理人用終端讀寫屬底線 F2（標頭可能有權杖；檔案動詞與 MCP 不經底線，靠專案根限制）。不在設定匯出／匯入裡。
- hook 腳本：設定資料夾的 `hooks/`（`services/hooks/paths.py` 的 `HOOKS_DIR_NAME`），也是 command hook 的工作目錄；參數裡的路徑必須在這裡，程式在別處時不能指到代理人寫得到的地方（資料根、sandbox state、執行器、工作區根、專案根、MCP 可寫資料夾與它們的對映路徑）。不進版控也不進映像。
- 一般使用者的專案根能不能用：`services/isolation/profiles.project_root_reason`（登記、列檔、專案檔案工具三處共用；管理員與 Debugger 由 `resource_manager.bypasses_project_jail` 放行，專案檔案工具另外放行只有管理員擁有的靈魂：`authorization_gateway.only_admins_own`）。
- 執行與合併結果的唯一入口：`services/hooks/service.py` 的 `hook_service`；解讀規則 `outcome.py`，比對規則 `matcher.py`，執行 `runners.py`（command 經 `execution_broker.spawn_exec`、不經 shell）。
- 事件清單與「不帶對話內容的事件」：`models/hooks.py` 的 `WIRED_EVENTS`、`MATCHER_EVENTS`、`NO_CONVERSATION_EVENTS`；生命週期事件的內容與時點：`services/hooks/lifecycle.py`；ConfigChange 的區段名稱：同檔的 `ConfigSection`，每個會改狀態的路由在 `tests/unit/test_hook_config_change_security.py` 分類。
- 接線點：UserPromptSubmit＝`middleware/layers/hooks.py` 的 `HookLayer`（只在 `ctx.run_hooks`），插話＝`services/hooks/interjection_hooks.py`（`routers/ui_interjections.py` 進佇列前）；PreToolUse／PostToolUse＝`tool_executor.py`（`services/hooks/tool_hooks.py`）；Stop＝`react_core.py`（`services/hooks/stop_hooks.py`）。
- 回給模型的文字：`<hook_output>` 區塊（`prompt_blocks.HOOK_OUTPUT`，`events.wrap_hook_output`）；工具結果經 `events.attach_to_tool_result`。
- 執行紀錄：`hook_service.runs()`，只在記憶體、最新 50 筆。
- 代理人檔案動詞不跟隨連結的 I/O：ToukaMemory `utils/no_follow.py`（`core_file_ops` 直接用；ToukaProxy 的 `ResourceManager` 以 `*_no_follow` 方法包一層，`IResourceProxy` 有對應方法）。根是代理人資料夾時改走區內方法（ADR-0293，見「代理人資料夾不跟隨連結」一節）。和 `core_file_ops.py`、`zone_paths.py`、`resource_manager.py` 一樣列在 `lint_ssot.py` 的 I/O 白名單。
- 檔案動詞的規則（ADR-0363），都在 ToukaMemory `tools/`：換行與編碼 `file_text.py`；看過哪一版與復原 `file_journal.py`（帳只有 `file_verbs._JOURNALS` 一份）；搜尋的限制、時間上限與翻頁 `file_search.py`；錯誤類別與參數檢查 `file_op_args.py`。
- 被擋下的一輪在前端怎麼處理：`ToukaChat/src/lib/stream_tree.ts` 的 `dropBlockedTurn`（`StreamRegistryProvider` 存回、`ChatProvider` 放回輸入框）。

## 舊審查報告乙-3：記憶讀寫在哪條執行緒上跑（2026-10-27，ADR-0288）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 記憶讀寫排在哪裡跑（整個行程一條單執行緒工作者 `touka-memory`；主迴圈 await、別的執行緒同步等、工作者裡直接跑；帶呼叫端 contextvars；等待被取消後才失敗的記到 log；持鎖做破壞性操作的做完才放手） | `ToukaMemory/src/memory_server/utils/memory_worker.py`（`run_memory_job`、`run_memory_job_to_end`、`run_memory_job_blocking`、`in_memory_worker`、`MemoryWorkerMisuseError`） | 記憶工具（存、查、forget、manage_dups、reindex、診斷、隨機回想、對話搜尋、匯出）、記憶列表與切換嵌入模型端點（偵測與套用一個工作，`embedding_service.switch_model`）、設定介面的換模型評估與 `/v1/memory` 的語意索引重算（ADR-0315）、刪除靈魂前的記憶檢查、重置的清記憶（做完才放手）與重算、舊對話統計與同步端點、測試沙盒釋放步驟 |
| 向量庫的執行緒保險（公開方法整段持鎖；建單例與重置互斥） | `ToukaMemory/src/memory_server/vector.py` `_STORE_LOCK`；`services/manager.py` `_VECTOR_STORE_LOCK` | `VectorStore` 的公開方法、`MemoryManager.get_vector_store`、`reset_singletons` |
| 寫 `.env` 的互斥（讀改寫整段持鎖；只管這個行程） | `ToukaProxy/src/config.py` `ENV_FILE_LOCK` | 設定頁 `POST /v1/config/env`（`routers/config.py`）、首裝精靈 `SetupService.apply`、`persist_generated_secret`、`persist_generated_secrets`、切換嵌入模型 `embedding_service.apply_switch` |

## MCP 伺服器與創建試跑的隔離（C2-3）

決策見 ADR-0275。來源與額外資料夾不放入 `server_config.json`；設定、判定、傳輸各有自己的來源，不由 UI 推導權限。

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 來源值、分類值、可隔離／已接線工具、額外資料夾上限 | `utils/isolation_policy.py`（`MCP_ORIGINS`、`MCP_SELF_ORIGINS`、`MCP_THIRD_PARTY_ORIGINS`、`ISOLATION_WIRED_ACTIONS`） | 來源分類、政策、模型與啟動器橋接 |
| 來源分類、引用路徑、部署程式辨識；啟發式只會更嚴，授與只用字面位置（ADR-0293 決定 16） | `utils/mcp_origin.py`（`classify`、`referenced_paths`、`deployed_skills`） | `mcp_launch`、隔離設定端點、演化凍結 |
| 隔離紀錄位置、原子寫入鎖、讀不到／過期語意與程式身分雜湊 | `services/mcp_isolation_store.py`（`McpIsolationStore`、`bound_of`）；`get_config_dir()` 下的 `mcp_server_isolation.json` | Hub、技能安裝、創建、演化、設定存檔與匯入；bootstrap 只播種 `.example` |
| 設定與手動啟動的 API 模型 | `models/mcp_isolation.py`；`routers/mcp.py` 的 GET／PUT isolation 與 restart | `useMcpIsolation`、`useMcpSettings`、手動啟動確認框 |
| 每台的啟動判定、啟動帳本、等待 660 秒、手動同意 | `services/isolation/mcp_launch.py`（`mcp_launcher`、`mcp_launch_book`、`McpManualStart`） | manager、`GET /mcp/list`、`GET /isolation`、創建試跑 |
| 自建／第三方／scaffold 的路徑、APPDATA 對映、雜湊 state 段名；分類及凍結的 cwd／state home 基準 | `services/isolation/mcp_profiles.py`（`mcp_classification_bases` 共用解析基準） | `mcp_launch`、`evolution_command`；自建可在執行器，第三方／scaffold 只在 Proxy |
| 條目環境與啟動器環境分離 | `sandbox_kernel/spec.py`（`exec_env`、`EXEC_ENV_NAME_PATTERN`、保留名稱與 loader 過濾）；`launcher._exec` 限制後合併；`runners.checked_exec_env` 先濾保留名稱 | `mcp_launch`、`executor_session`、`protocols/mcp/environment.py` 的 `launcher_base` |
| 隔離 stdio、EOF 模式、stderr 上限與關閉順序 | `protocols/mcp/isolated_stdio.py`（`McpIsolatedLaunch`、`isolated_stdio_client`）；`utils/mcp_secrets.py` 共用遮罩 | `client`、manager、演化驗證、創建 SMOKE／EVAL |
| 每台連線鎖、generation、重連排程與關機閘 | `protocols/manager.py`（`_judge`、`_reconnect`、`schedule_relaunch`、`begin_shutdown`） | 啟動、設定變更、隔離 listener、隔離 shared stdio 失聯 |
| 創建一次授權的傳遞與本機層級選擇 | `services/creation/kinds.py`（`CreationLaunchContext`）；`services/isolation/policy.py` | 創建工具／HTTP → 引擎 SMOKE、COMMIT、EVAL；scaffold 看本機 |
| 部署凍結、技能鎖、兩檔快照、核准後重建（`.venv` 照清單建過的記號 `_ENVIRONMENT`）與協定驗證 | `services/isolation/evolution_command.py`、`tools/builtin/evolution.py`（`_verify_mcp`、`_still_approved`、`_build_environment`、`_rebuild_for_deploy`、`_save_deployment`）；配額／路徑守衛在 `services/evolution_security.py` | 四個演化入口、profile 取得、部署與 MCP 協定驗證 |
| 未隔離卡片的內容完整性 | `services/approval_flow.py`、`services/tool_executor.py` | 後端核准閘與 ToukaChat 審批卡 |
| 設定頁隔離徽章／啟動確認／側欄台數 | `McpIsolationBadge`、`McpManualStartDialog`、`IsolationBanner`；資料經 `useMcpIsolation`／`useIsolationStatus` | ToukaChat；原生 Windows 不計未隔離第三方，等待仍提示 |

隔離設定鎖、同意帳本與技能鎖同樣以單一 Proxy 行程為前提（ADR-0207）；要支援多行程須先換跨行程鎖。

## life1：MCP 連線持有者（2026-10-16，ADR-0273）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| MCP 連線持有者（連線的進入與退出都只在這個 task；關閉期限 `OWNER_CLOSE_SECONDS` 7 秒＋`OWNER_CLOSE_GRACE_SECONDS` 1 秒寬限） | `ToukaProxy/src/protocols/mcp/owner.py` `McpConnectionOwner`（`start`、`aclose`、`abort`、`alive`） | `ProtocolManager.connect_server`、`cleanup`；`LegacyMcpHandle.close` |
| 連線放進 pool 的唯一入口（先換再關） | `ProtocolManager._install_handle`（`HandlePool.swap`） | `connect_server` |
| 失聯通知與重連入口（hook 同步；只為隔離 shared stdio 排重連，direct／遠端不重連） | `ProtocolManager._on_connection_lost` → `_connection_lost_hook(key, error, owner)` | owner task；隔離重連排程 |

## 隔離第二批（iso-c2）第二段：執行器容器（2026-10-16，ADR-0272）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 控制通道的 frame 格式、上限、ERROR 代碼、ipc 檔名、權杖與 `boot_id` 格式、`block_ports_digest` | `ToukaProxy/src/sandbox_kernel/framing.py` | relay、`executor_client`、`executor_server`／`executor_session` |
| proxy 端的 relay 與它的失敗代碼 | `sandbox_kernel/relay.py`（`read_token`）、`spec.RELAY_FAILURE_CODES` | `ExecutorRunner`、`executor_client`、monitor 的 `report_failure` |
| 可信直譯器、狀態 fd 的編碼與解析、`net_strict`、封鎖埠上限與固定埠、執行器 env 允許清單 | `sandbox_kernel/spec.py`（`trusted_interpreter`、`owner_chain_issue`、`encode_status`／`parse_status`、`MAX_BLOCK_PORTS`、`DEFAULT_BLOCK_PORTS`、`EXECUTOR_ENV_ALLOWED`、`EXECUTOR_GIT_CONFIG`、`filter_executor_env`、`executor_env_issue`） | 啟動器、relay、`runners`、`status`、`profiles`、執行器伺服器 |
| 擁有者位元的路徑鏈修復；執行器自己的私有 inode（W6）另外拿掉群組與其他人的位元 | `sandbox_kernel/owner_repair.py` `repair_chain`、`repair_private`（`owner_mode`、`private_mode`） | `services/isolation/repair.py`（只用 `repair_chain`）、執行器伺服器（兩者） |
| 執行器伺服器（啟動、START 驗證、規則集快取、subreaper、伺服器端自癒）與它的程式清單 | `services/isolation/executor_server.py`（`EXECUTOR_CODE_FILES`、`executor_code_digest`、`config_problem`）＋`executor_session.py`（`KIND_LAYOUT`、START 上限） | `touka-executor` 的 command；monitor 的 `server_digest`；`tests/lint/test_executor_server_imports.py` |
| READY 的格式與逐項核對、健康檢查、執行器應掛的 roots | `services/isolation/executor_client.py`（`parse_ready`、`ready_issue`、`check_health`）、`status.expected_executor_roots` | `IsolationMonitor`、伺服器端的合約測試、compose 測試 |
| 封鎖埠 B 的組成（核心 B、Settings 上游清單、非公網判斷、`connections.json` 與 registry 的讀法）；實際的 B | `services/isolation/block_ports.py`（`core_block_ports`、`SETTINGS_UPSTREAM_URLS`、`UNBLOCKABLE_PORTS`、`is_non_public_host`、`read_connection_ports`、`read_registry_ports`）；`isolation_monitor.block_ports(location)` | profile、健康檢查、卡片 |
| 路由快照（設定裡全部連線＋目前路由，唯讀）與寫檔後的重讀 | `ModelManager.route_endpoints()`、`reload_connections()`（`main.py` 以 `isolation_monitor.add_upstream_source` 接上） | monitor；連線存檔、設定快照匯入、啟動補檔、系統還原 |
| 執行器範圍、降級去處、卡片欄位與 ack | `status.executor_scope_issue`／`fallback_for`；`consent.Fallback`（含 `executor`）與 `PolicyRecord.executor_eligible`；`approval_flow.CardIsolation`（`expected`、`net`、`block_ports_issue`、`local_issue`） | `runners`、`approval_flow`、ToukaChat 卡片 |
| 權限自癒的裝飾器、豁免與掛鉤注入 | `utils/permission_repair.py`（`permission_repair`、`permission_repair_exempt`、`set_permission_repair`） | `resource_manager.py` 每個碰檔案的公開方法（`tests/lint/test_resource_manager_permission_repair.py` 釘選） |
| 自癒白名單、保護層、頻率限制與計數 | `services/isolation/repair.py`（`PermissionRepairService`、`install`） | monitor（`ensure_ready` 安裝、定期修根、`_state_issue`）、`GET /isolation` 的 `repairs` |
| 隔離狀態端點與通用提示代碼 | `routers/observability.py`（`GET /isolation`、`SYSTEM_NOTICE_*`、`collect_system_notices`）＋`models/observability.py`（`IsolationStatusResponse`、`SystemNotice`） | ToukaChat `useIsolationStatus`、`SystemStatusContext` |
| 卡片與橫幅的文案規則、原因說明的翻譯位置 | ToukaChat `lib/isolation_wording.ts`、`hooks/useIsolationReasonText.ts`；翻譯 `chat.tool_approval_card.isolation.*`、`sidebar.isolation_banner.*`、`sidebar.system_notice.*` | `IsolationNotice`、`IsolationBanner`、`SystemNoticeBar` |
| 設定讀不到時的健康度 | `autonomy_service.config_health`（`autonomy_config_unreadable`）、`permission_service.permission_config_health`（`auth_policies_unreadable`）；註冊開關讀不懂是 `registration.registration_open()` 回 `None`（`registration_unreadable`，ADR-0381）；會再寫回的設定 `utils/config_document.read_for_update`（ADR-0361） | `/health` 的 `status` 與 `system_notices`；409 `CONFIG_UNREADABLE`（`file`、`where`）與 `PERSISTENCE_ERROR` |
| 換掉整個檔（暫存檔、重試、`.env` 的權限位元） | `utils/atomic_file.py`（`swap_in`、`replace_env_text`），一般檔案經 `ResourceManager.write_file_text` | 存設定的每個入口 |
| 設定檔是真的不在，還是別人正在換它 | `utils/atomic_file.py`（`really_missing`、`read_again`、`read_env_text`；只建新檔用 `create_only`）；`manage_backup.py` 不載入 Proxy，另有一份，測試核對等待的時間 | 把「沒有檔」當成預設值或空設定的讀取（ADR-0361 決定 19；還沒走它的列在該 ADR 的限制） |
| 隔離邊界不碰完整環境 | `tests/lint/test_isolation_boundary_no_full_env.py`（`child_python_env`、`get_full_env`、`get_clean_env`）；`utils/child_env.py` 的說明 | `sandbox_kernel/**`、`services/isolation/**` |
| 執行器容器、ipc 與 state volume | 三份 compose 的 `touka-executor`、volume `touka-exec-ipc`、`touka-executor-state`、網路 `touka-exec-net`；Dockerfile 預建 `/app/ipc/executor`、`/app/executor_state` | `test_executor_compose_security.py` 釘住 |
| Linux 隔離 CI 的判定 | `.github/workflows/isolation.yml`＋`scripts/ci/isolation_junit_check.py` | GitHub Actions |
| GHCR `touka-init` 不往下走的工具資料夾名單（ADR-0279） | `ToukaProxy/src/utils/touka_dirs.py` `SCAN_SKIP_NAMES`；`ToukaHeartbeat/permission_init.py` `TOOL_DIR_NAMES` 是副本（init 獨立執行、不能匯入 Proxy），由 `test_tool_directory_names_match_the_project_scan_skip_list` 釘住相同 | `permission_init` 的代理人工作區走訪 |

## 隔離第二批（iso-c2）第一段：代理人指令的隔離（2026-10-15，ADR-0272）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 隔離層級的值與正規化（缺值、看不懂當 `none`）、要隔離的工具、已接上 runner 的動作、要隔離卻沒接 runner 的工具（審批卡依工具標「未隔離」）、feature 對照、Touka 目錄底下不能授權的頂層名稱（和 `git ls-files`、`.gitignore` 雙向同步） | `ToukaProxy/src/utils/isolation_policy.py`（`ISOLATION_REQUIRED_TOOLS`、`ISOLATION_WIRED_ACTIONS`、`ISOLATION_UNWIRED_TOOLS`、`RUNNER_NOT_WIRED`、`normalize_isolation`、`landlock_features`、`TOUKA_TOPLEVEL_PROTECTED`） | `models/safety.py`、`permission_service`、`approval_flow`、`tools/terminal.py`、`services/isolation/*`、`utils/touka_dirs.py` |
| Landlock ABI 門檻（`MIN_ABI` 3、`MIN_NET_ABI` 4、`VERIFIED_ABI_MAX` 7、`effective_abi`） | `ToukaProxy/src/sandbox_kernel/landlock.py`（`isolation_policy` 以 `EXECUTOR_LAYER_MIN_ABI`、`LANDLOCK_LAYER_MIN_ABI` 別名匯入，不另存） | 啟動器、`isolation_policy`、`status` |
| 一次執行「完全沒有網路」（ADR-0396） | 擋什麼：`sandbox_kernel/landlock.py` `no_network_filter`；套用與試開：`launcher.py` `_cut_network`；要求的入口只有 `services/isolation/agent_command.py` `prepare_command(no_network=True)`（`ExecRequest.no_network`） | 兩種 runner；`DirectRunner` 一律拒絕。目前產品裡沒有人要求（`tests/unit/test_no_network_security.py` 逐處核對） |
| 啟動器 spec 的版本、欄位（含 `parent_pid`）、上限、九個公開設定檔名、失敗標記與代碼、自測的網路設定代碼（也是卡片原因）、kernel 雜湊、自測輸出解析 | `ToukaProxy/src/sandbox_kernel/spec.py`（`SPEC_VERSION`、`parse_spec`、`PUBLIC_CONFIG_NAMES`、`FAILURE_CODES`、`NET_SYSCTL_CODES`、`kernel_digest`、`parse_selftest_output`） | `launcher.py`、`services/isolation/{profiles,runners,status}` |
| 唯一能 exec 的地方（只用標準函式庫、`python -I -S`） | `ToukaProxy/src/sandbox_kernel/launcher.py`；容器內只從 `TOUKA_SANDBOX_KERNEL_DIR`（映像 `/opt/touka-sandbox`）載入 | `LandlockRunner`、`IsolationMonitor` 自測；`tests/lint/test_security_kernel_ratchet.py` 執法 |
| 層級判定（`local_landlock` 與 `level`、時序、重探） | `services/isolation/status.py` `isolation_monitor`（`IsolationMonitor`：`snapshot`、`ensure_ready`、`level_for`、`fallback_for`、`report_failure`；`CHECK_FAILED` 只在這裡定義） | `policy`、`runners`、`agent_command`、`approval_flow`、`auto_reviewer`、`permission_service` |
| 政策當下的層級與專案根（只來自 ctx／session，不讀模型參數；只看內建工具）、工具拿到的專案編號（ADR-0304）、審查員看的層級 | `services/isolation/policy.py`（`policy_level`、`session_project_id`、`session_project_root`、`reviewer_level`） | `tool_executor`（注入檔案工具的 `project_id`）、`tools/terminal.py`、`approval_flow.CommandApprover` |
| 未隔離同意（subject、一次性、10 分鐘、上限 4,096） | `services/isolation/consent.py` `consent_ledger`（`consent_subject`、`ConsentKey.of`） | `policy`、`approval_flow`、`agent_command`、`evolution_command` |
| 選 runner 與「降級要先經人核准」 | `services/isolation/runners.py` `runner_broker`（`RunnerBroker.acquire`、`LaunchPlan.release`；固定維護指令用的 `acquire_maintenance`） | `agent_command`、`evolution_command`、`home_wipe`（刪除靈魂時清家目錄） |
| profile、永不授權、封鎖埠、環境變數改寫（含 `PYTEST_ADDOPTS`） | `services/isolation/profiles.py`（`build_agent_command_profile`、`build_evolution_profile`、`authorize_derived_path`、`_in_own_drive`（依身分）、`layout_zone_roots`、`fixed_protected`、`blocked_ports`、`sandbox_env`） | `agent_command`、`evolution_command`、`status`、`approval_flow` |
| Touka 目錄偵測（往上到鏡像根、往下 3 層、資料根名稱、快取與背景續掃） | 標記與資料根名稱在 `sandbox_kernel/spec.py`（`TOUKA_MARKERS`、`DATA_ROOT_NAMES`、`fold_name`、`listing_kind`，C2-2 搬入、執行器伺服器共用）；`utils/touka_dirs.py`＋`services/isolation/project_scan.py` `project_scanner` | `profiles.touka_directory_verdict`、執行器伺服器的 roots 檢查 |
| 代理人指令與演化接上 runner | `services/isolation/agent_command.py`（`take_grant`、`command_scope`、`command_level`、`prepare_command`）、`services/isolation/evolution_command.py` | `tools/terminal.py`、`services/review/evidence.py`；`tools/builtin/evolution.py`、`evolution_security.py` |
| 審批卡的隔離標示與 `isolation_ack` | `services/approval_flow.py`（`CardIsolation`、`card_isolation`、`ISOLATION_ACK_FIELD`）；事件欄位 `utils/tool_events.py` | `ToukaChat` `stream_tree.ts`、`ToolApprovalCard.tsx`（翻譯 `chat.tool_approval_card.isolation.*`） |
| 是否在容器內（看 `/.dockerenv`） | `config.is_container_runtime` | `config.get_app_data_dir`、`profiles.current_layout` |
| 隔離暫存區（代理人的 HOME／TMP／快取；不在 data、不進備份） | named volume `touka-sandbox-state`（三份 compose）→ `TOUKA_SANDBOX_STATE_DIR`；映像預建 appuser 0700 | `profiles.state_dirs`、`status` 的健康檢查 |
| 測試替身（層級釘 `landlock`、runner 直通、每測試清帳本；`real_isolation` 退出） | `tests/conftest.py`＋`tests/support/isolation.py` | 全部 pytest；只有 `tests/integration/test_isolation_linux.py` 用真的 |

## Claude 5.5 依用途少想、送前最壞花費、價目分檔（2026-10-16，ADR-0271）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 用途→思考強度（審查員、互審刻意不列） | `ToukaProxy/src/services/completion.py` `_THINKING_PROFILES`、`thinking_profile_for`、`PURPOSE_INLINE_COMPLETION` | `complete_once` 的 `_adapter_context`；`routers/proxy.py` |
| 思考強度的鍵與型別（寫：proxy.py、completion；讀：只有 ClaudeAdapter，靜態測試釘住） | `handlers/adapters/base.py` `THINKING_PROFILE_KEY`、`ThinkingProfile` | `ClaudeAdapter.prepare_request` |
| 用途標頭白名單 | `routers/proxy.py` `PURPOSE_HEADER`、`_CLIENT_PURPOSES`、`_client_thinking_profile` | `_apply_chat_request_context`（兩個聊天端點） |
| 型號收的 effort 與關思考方式（5.5 三列；5.6 以後照舊） | `services/models/model_rules.py` `CLAUDE_EFFORT_LEVELS`、`THINKING_OFF_MAX_EFFORT`、`ModelRules.effort_levels`／`thinking_off_mode`、`claude_thinking_plan`、`claude_send_max_tokens(thinking_off=)` | `claude_adapter`（讀者名單不變） |
| OpenAI `stop` → Claude `stop_sequences` 過濾 | `adapters/openai_to_claude.py` `claude_stop_sequences` | `claude_adapter`（OpenAI 入口） |
| 送前最壞花費估算 | `services/cost_guard.py`（`estimate_input_tokens`、`worst_case_input_price`、`worst_case_usd`、`worst_case_call_usd`）；人工實測的 `tests/memory_eval/live_bounds.py` 是同一估法的測試側副本，parity 測試釘住 | `complete_once` |
| 送前是否超過上限 | `services/autonomy.py` `AutonomyService.would_exceed`（與 `is_over_budget` 共用 `_cap_limit`） | `complete_once` |
| 分檔計價（每請求依含快取讀寫的提示長度） | `services/providers/pricing.py` `Rate.long_prompt`、`for_prompt`、`cost_usd`、`flat_cost_usd`、`HAIKU_5_5_LONG_PROMPT_TOKENS` | `telemetry`、`cost_guard`、計分卡估算 |
| 內建價目表、查證日期、家族估價、已公告的漲價（ADR-0311） | `services/providers/pricing.py` `_BUILTIN_PRICING`、`PRICING_VERIFIED_AT`、`_FAMILY_KEYS`、`_EXACT_ONLY_KEYS`、`_SCHEDULED_PRICING` | `telemetry`、`cost_guard`、`services/models/pricing_status.py` |
| 每日用量與快取命中率（ADR-0311） | `services/telemetry.py` `DAILY_USAGE_RETENTION_DAYS`、`CACHE_HIT_WINDOW_DAYS`、`cache_hit_rates` | `routers/stats.py` |
| 整次 run 金額（畫面 `token_usage` 與稽核 CSV 同一個值） | `services/telemetry.py` `run_cost_usd`、`is_long_prompt`；`handlers/react_core.py` `_RunUsage.long_totals` | `react_core`、`log_usage_audit(cost_usd=)` |
| 這一回合 Auto 審查員的花費（畫面另外一顆，不加進 `token_usage`；ADR-0342 PR C） | `services/auto_reviewer.py` `ReviewUsage`、`_usage_of`、`REVIEW_USAGE_CTX`；`services/tool_executor.py` `_report_review_usage`；`utils/progress_events.py` `review_usage_event` | `ToolExecutor` 送審處；子代理（`tools/subagent_tools.py`）與心跳的每個脈衝（`routers/heartbeat.py`）歸零；ToukaChat `useProgress.describeProgress`、`AgentActivityStrip` |
| 審查員等待預設與上限 | `models/autonomy.py` `AutoReviewConfig.timeout_s`（60，`gt=0, le=120`）＋`config/autonomy.json.example`；前端 `useAutoReviewSettings` `REVIEWER_TIMEOUT_MAX_S`（對齊 `le=120`） | `auto_reviewer._config`；ToukaChat 審查員卡片 |
| 放寬類的開關（第二批 C 段） | `models/autonomy.py` `RelaxationsConfig`（一欄一個開關，預設 true；只有剛好 `true` 是開，`effective()` 對寫壞的一段回全關）＋`config/autonomy.json.example` 的 `relaxations`；實際生效的值只看 `autonomy_service.relaxations()`（讀不到、整份壞掉或這一段寫壞時全關），`routers/autonomy._current_config()` 給 GET 與 POST 比對；啟動健檢用 `StoredAutonomyConfig`（這一段寫錯不中止）；沒送的鍵沿用、只有人類 admin 能改。ADR-0370 決定 11。欄位：`card_waits_for_owner`（C4）、`readonly_commands`（C1，ADR-0371）、`dynamic_shell_review`（C2，ADR-0375）、`yolo_chains`（C5，ADR-0379）、`new_project_folder`（23-a，ADR-0395；不是放寬指令，借同一條規則） |
| 人工實測的最壞估價取貴檔 | `tests/smoke/manual/memory_eval_probe.py` `_dearest_rate` | 記憶評估工具、`thinking_latency_probe.py` |
| 記憶評估的價目依據（查不到拒跑、家族估價標示；ADR-0284） | `tests/smoke/manual/memory_eval_probe.py` `_price_basis`（讀 `pricing.resolve` 與價目表私有部分） | 記憶評估工具（延遲實測腳本不用） |
| 記憶評估的通過率範圍、兩次比較、評估程式雜湊（ADR-0284） | `tests/memory_eval/stats.py`（`wilson`、`newcombe`、`eval_code_hash`、`EVAL_CODE_FILES`、`compare_reports`） | `runner.BatchReport`、`memory_eval_probe.py`、比較工具 `python -m tests.memory_eval.stats` |

## 記憶系統第二批：段 7 清除連備份（2026-10-15，ADR-0270）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 快照清單規則（頂層一般檔、不是點開頭、名稱不含 `:`、`.zip` 不分大小寫）與路徑種類（不跟連結） | `ToukaProxy/src/services/system_backup.py` `is_snapshot_name`、`path_kind`、`list_snapshot_files`（`strict` 給清除用）、`is_listed_snapshot` | `routers/system`（清單、統計、下載、刪除、還原）、`backup_scheduler_service` 修剪、`create_backup` 的新檔名、清除 |
| 清除時要處理的表（fail closed） | `ToukaMemory/src/memory_server/factual.py` `MEMORY_SCRUB_TABLES` | `inspect_store_image`、`scrub_store_image`、`compact_after_reset` |
| 升級與清除升級備份的互斥 | `factual._UPGRADE_BACKUP_LOCK`（`upgrade_backup_lock()`、`FactualStore._upgrade_with_backup_lock`） | 升級、`memory_scrub/upgrade_backups` |
| 清除進行中旗標 | `ToukaProxy/src/services/memory_scrub/__init__.py` `begin`、`in_progress`、`ScrubSession` | 重置協調器（`reset_in_progress`）、還原端點 |
| 重置、清除或刪除靈魂進行中（全系統一把） | `services/agent_reset/orchestrator.py` `reset_in_progress()`、`destructive_op()`（不等待取鎖並標記目標，ADR-0287） | 還原端點、重置、刪除靈魂 |
| 這個靈魂正在刪除、重置或清除；這個靈魂還有心跳在跑 | `services/destructive_ops.py`（`hold`／`release`／`is_held`、`start_heartbeat`／`end_heartbeat`、`stop_heartbeats`；ADR-0287） | 心跳迴圈、`/awaken`、`/retrigger`、刪除靈魂、重置、清除 |
| 最後一次重置的結果（只在記憶體，重啟後 idle；放鎖、清旗標前記好） | `services/agent_reset/last_result.py`（`start`、`ResetRun`、`recording`、`last_reset`；ADR-0289） | 重置協調器、清除工作的 `on_report`、`GET /v1/admin/agents/reset/last`、ToukaChat 重置卡 |
| 清除的原因代碼與完成判定 | `ToukaProxy/src/models/memory_scrub.py` `ScrubReason`、`MemoryScrubReport.build`；Memory 端 `factual.ScrubFailure`（值都在 `ScrubReason` 裡） | 重置回應、結果稽核、ToukaChat 結果畫面 |
| 清除稽核的格式（一份） | `services/memory_scrub/orchestrator.py` `audit_result`、`audit_rejected`（路由經 `agent_reset.orchestrator.scrub_rejected`） | 路由、重置協調器 |
| 換檔順序、戳記、連結判斷、改名重試 | `services/memory_scrub/swap.py`（`replace_verified`、`stamp`、`folder_problem`、`RENAME_ATTEMPTS`） | 升級備份與快照清除 |
| collection 名稱、點 ID、Qdrant 本機版面常數、不分大小寫的比較 | `ToukaMemory/src/memory_server/utils/collection_names.py`（`collection_name_for`、`fact_point_id`、`names_fold_equal`、`QDRANT_*`） | `VectorStore`、`memory_collection_guard`、快照清除、線上 collection 磁碟核對 |
| collection 撞名判定（已知 ID 四個來源、改名只排除名稱來源） | `ToukaProxy/src/services/memory_collection_guard.py`（`known_memory_ids`、`colliding_ids`、`assert_id_free`、`point_ids_of`） | 一般重置、刪除前檢查、清除預檢、建立靈魂與自訂模型 |
| agents_registry 的鍵（讀不到就拒絕） | `services/agent_service.py` `registered_ids`；`utils/config_utils.config_file_exists` | 撞名判定 |
| 快照腳本的暫存名稱 | `ToukaProxy/scripts/manage_backup.py` `PARTIAL_SUFFIX`、`SNAPSHOT_WORKDIR_PREFIX`、還原解壓用的 `RESTORE_WORKDIR`；Proxy 端同值 `memory_scrub/leftovers.P1_*`（S20 核對） | 中斷暫存清理 |
| 新錯誤碼 | `errors.json.example` 1410～1417（`MEMORY_SCRUB_*`、`SYSTEM_RESTORE_IN_PROGRESS`、`AGENT_RESET_IN_PROGRESS`、`AGENT_ID_*`）→ `sync_errors.py` | 重置、還原、建立端點；ToukaChat |
| 只有重置端點加長的反向代理逾時 | `nginx/nginx.conf.example` 重置端點的 location（30 分鐘） | 部署 |

## 安全修補 h2：這一輪列給模型的工具（2026-10-15，ADR-0269）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 這一輪實際列給模型的工具（原生工具名；MCP 的（伺服器, 裸工具名）；不可變、不做 I/O） | `ToukaProxy/src/models/advertised_tools.py` `AdvertisedTools`（`from_schemas`、`permits_native`、`permits_mcp`、`has_server`；各工具宣告的欄位 `native_fields`／`mcp_fields`／`fields_of`，不參與相等比較，ADR-0345）；存在 `PipelineContext.advertised_tools`（`models/context.py`，`InstanceOf[AdvertisedTools] \| None`） | `services/tool_executor.py`：`execute_to_queue` 讀一次，交給 `_offer_denial` 核對與 `_card_fields` 查審批卡的欄位（只讀） |
| 工具參數 schema 宣告的欄位（根層 properties 在前、只在根層 oneOf／anyOf／allOf 分支裡的補在後） | `ToukaProxy/src/utils/schema_fields.py` `declared_fields`、`branch_property_variants`、`ROOT_COMBINATORS` | `models/advertised_tools.py`、`adapters/tool_schema._anthropic_input_schema`、`services/tool_executor._LEGACY_CARD_FIELDS` |
| 審批卡上的參數（逐一列的欄位、收起的「其他欄位」、截斷判斷一次算出） | `ToukaProxy/src/services/approval_flow.py` `card_arguments`、`CARD_OTHER_FIELDS_KEY`、`NATIVE_CARD_RESERVED`、`MCP_CARD_RESERVED`、`APPROVAL_FULL_PREVIEW_ARGS`（內容欄位）、`APPROVAL_LONG_PREVIEW_ARGS`、`APPROVAL_EXECUTED_ARGS`（會被執行的欄位，`_executed_field`）、`APPROVAL_DEPENDENCY_ARGS`（依賴清單）、`CARD_UNSHOWABLE`（互審的對應理由 `review/evidence.CARD_UNSHOWABLE_COMMAND`）；字怎麼畫、哪些寫法畫不了 `ToukaProxy/src/utils/card_text.py`（`render`、`problems`、`plainly_visible`，ADR-0346）；審批卡以外的核准畫面怎麼套用它 `ToukaProxy/src/utils/approval_window.py`（`shown`、`value_problems`、照 CPython 讀檔換行的 `file_text`／`file_problems`、`usable_as_key`），畫不出來時的拒絕 `approval_flow.window_unshowable`（ADR-0347） | `await_human_approval`、`ToolExecutor._ask_human`、`git_write_tool`（`approval_card_incomplete`）；`tool_events.tool_approval_request_event`（審查員與 hook 理由）、`evolution.request_mcp_creation`（部署視窗）、`system.request_skill_install`（技能安裝視窗）、`terminal.execute_command`（舊終端通道） |
| 誰能寫這份清單（結構測試 C3 釘住） | 正式程式只有兩處：`middleware/layers/tool.py` `ToolLayer`（由 `_inject_tools` 回傳的實際注入、去重後 schema 算，一律覆寫）、`tools/subagent_tools.py` `_run_subagent`（子代理自己組裝的 `request.tools`）；測試例外只有 `tests/tool_eval/live_episode.py` | 所有經 `run_react_loop` 的模型迴圈 |
| 舊名工具 → 後繼正式工具（後繼全部列出才放行；鍵＝Guard #45 基準的 `legacy_tools`） | `ToukaProxy/src/tools/builtin/__init__.py` `LEGACY_ADVERTISED_SUCCESSORS`（`MappingProxyType`） | `AdvertisedTools.permits_native` ← `ToolExecutor._offer_denial` |
| 執行器要不要核對清單（只能用名稱指定、建立後唯讀；預設開，ADR-0285 甲-3；結構測試 C2 只准 `debug_execute_tool` 用字面 `False` 關） | `ToolExecutor(..., *, enforce_advertised=True)`：`handlers/react_core.py` `run_react_loop` 明寫 `True` 並在建好後再檢查一次（沒開就 `SYSTEM_ERROR`）；`routers/debug.py` `debug_execute_tool` 寫 `False` | 模型迴圈與其他建立點；人按的 `/debug/execute` |
| 子代理一定拿掉的工具（請求與清單同步） | `tools/subagent_tools.py` `_SUBAGENT_STRIPPED_TOOLS`（`dispatch_subagent`、`dispatch_subagent_group`） | `_assemble_subagent_request`、`_run_subagent` |

## ADR-0269 的後續：工具使用分三種、使用者授權的 MCP、工具清單比對（2026-10-24，ADR-0281 T3、T1、T2）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 這一輪的工具使用：試過（集合本身，被擋也算）、執行過（真正交給 handler 時）、存成功（結果判定成功時）；限定名 `name.action` | `ToukaProxy/src/utils/tool_usage.py` `ToolUsage`、`record_tool_usage`／`record_tool_executed`／`record_tool_succeeded`、`executed_tools`／`succeeded_tools` | 記：`ToolExecutor.execute_to_queue`；讀：幻覺偵測（試過）、查證守衛（執行過）、記憶守衛（存成功）；建立：`react_core.run_react_loop` |
| 能不能用使用者各自授權（`oauth_user`）的 MCP：已驗證的靈魂身分且就是對話目標、人在場、不是群聊（`ToukaGroup`／`group_member_run`）、有原始人類 | `ToukaProxy/src/utils/mcp_request_identity.py` `user_scoped_mcp_allowed`（純函式）、`GROUP_MEMBER_FLAG` | ToolLayer（組清單）、`ToolExecutor._user_scope_denial`（第二層防線，原因 `user_scoped_mcp_unavailable`）；群聊分發器設旗標 |
| MCP 操作的請求上下文（來源、執行種類、原始人類） | `utils/mcp_request_identity.py` `mcp_request_context` | ToolLayer（組清單）、`ToolExecutor`（呼叫 MCP） |
| 組清單時只為 `oauth_user` 帶身分、先查授權、第一次連線上限、連線中不重開、失敗冷卻 | `protocols/manager.py` `get_all_tools`、`_user_scoped_listing_handle`、`USER_SCOPED_CONNECT_TIMEOUT_S`、`USER_SCOPED_RETRY_COOLDOWN_S` | ToolLayer |
| 靈魂與自訂模型工具清單（`enabled_tools`）的比對：名稱、`伺服器/工具` 這一對、舊長名；不生效的寫法；終端配套工具 | `ToukaProxy/src/utils/soul_tool_selection.py` `ToolSelection`、`TOOL_COMPANIONS`、`companions_of`（純函式） | ToolLayer（最後過濾、配套、自訂模型連線、`<mcp_unavailable>` 過濾、舊短名警告）；`/v1/tools_stats` 的 `tool_companions` |
| 畫面存工具清單的格式與「勾了沒」（MCP 存 `伺服器/工具`、舊長名算勾了、保留看不到的條目） | `ToukaChat/src/lib/soul_tools.ts`；讀清單 `hooks/useSoulToolCatalog.ts` | `components/studio/SoulToolPicker.tsx`（SoulStudio 建立與編輯） |
| 組清單用的只讀授權查詢（不推進時鐘、不寫、不解密；懸空指標算損毀） | `protocols/mcp/oauth/runtime.py` `has_usable_grant` → `oauth/store.py` `OAuthSqliteStore.has_usable_grant` | `ProtocolManager._user_scoped_listing_handle` |
| 設定好但沒連上的共用 MCP（只看狀態、不連線）與說明區塊 | `ProtocolManager.unavailable_shared_servers`；區塊 tag `prompt_blocks.MCP_UNAVAILABLE`（在 `ALL_BLOCK_TAGS`、`VOLATILE_SYSTEM_TAGS`） | ToolLayer 依軸 B 過濾後注入 |
| 開了「MCP」（動態掛載）時可以連和已經連上哪些伺服器；要個人登入、這一輪沒有工具的伺服器的說明（ADR-0316 補註 2026-12-31） | `middleware/layers/tool.py` `_listable_servers`（讀 `ProtocolRegistry.get_all_servers`）；區塊 tag `prompt_blocks.MCP_REGISTRY`（會變的那一組），個人登入的寫在 `MCP_UNAVAILABLE` | `ToolLayer._inject_server_notes` |
| 靈魂有沒有自己的機器人在跑（沒有就不列 `send_message`、改成說明） | `services/bot_service.py` `BotService.has_bot`，經 `services/own_bots.py` 接給工具清單（兩邊不能互相載入） | ToolLayer |
| 已降級的一輪最多再跑幾輪（沒人在場的 50，或離開許可寫的） | `services/turn_spend.py` `rounds_while_away` | ReAct 的工具輪預算、`agent_control` 的 `get_status` |
| 這段對話有沒有還在跑或還要開跑的心跳（接回做到的內容不算） | 在跑：`services/destructive_ops.py` `conversations_with_heartbeats`；在等：`services/after_turn.py` `AfterTurn.work_waiting` | `<continuity>` 的 `WAITING_WORK` 那一行 |

## 記憶系統第二批：段 4 可信活動時間軸與時間感（2026-10-15，ADR-0267）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 可信活動事件表（只有中繼資料、trust 寫死 `'system'`、epoch 毫秒）的結構與讀寫 | 建表 `ToukaProxy/src/utils/async_db.py` `init_db_async`；讀寫 `ToukaProxy/src/utils/continuity_events_db.py`（`EventRow`、`insert_event`、`read_snapshot`、`count_agent_events`、`purge_agent_events`、`list_agent_events`） | 記錄器、continuity、重置、刪除前檢查、GDPR 匯出 |
| 可信紀錄起點 | `system_settings` 的 `trusted_timeline_epoch`（`async_db.TRUSTED_TIMELINE_EPOCH_KEY`，第一次建表時寫）與 `trusted_timeline_epoch:<靈魂>`（`continuity_events_db.agent_epoch_key`，重置時寫） | continuity 的起點行 |
| 事件種類、event_id 規則、模型寫的 id 怎麼顯示、誰的事件不記 | `ToukaProxy/src/services/continuity_events.py`（`EVENT_KINDS`、`REPEATABLE_KINDS`、`event_id`、`safe_ref`、`hashed_ref`、`events_scope`、`record_user_turn`、`record_*`；群聊與 SNS 說過話 `note_group_member_spoke`、`GROUP_SPOKEN_SOULS`、`GROUP_NO_SESSION_SUBJECT`，ADR-0323） | SoulLayer、心跳迴圈、`mission_tools`、記憶閘道、群聊分發器、SNS 入口、continuity |
| 唯一的寫入入口（同步、不阻塞、照呼叫順序逐筆寫） | `continuity_events.ContinuityEventRecorder`（`main.py` 啟動時 `start_recording`、關機時 `stop_recording`）；Memory 端只認 `memory_server.protocols.IContinuityEventRecorder`，經 `memory_server/services/event_recorder.py` 登記 | 上面所有掛點；`MemoryManager.save_memory`、`lifecycle.update_note`／`forget_note` |

## 記憶系統第二批：段 T4 對話時間戳、摘要時間範圍、舊對話直接歸檔（2026-10-15，ADR-0264）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 對話樹節點的時間（前端蓋、毫秒、已有的不動）與秒／毫秒統一 | `ToukaChat/src/lib/stream_tree.ts`（`buildUserTurnTree` 的 `timestamp`、`stampNodeTime`）；`ToukaChat/src/lib/time_utils.ts` `toEpochMs` | `StreamRegistryProvider`（送出時間只取一次、`persistDone` 蓋完成時間）、`export-utils.formatToOpenWebUI` |
| 對話紀錄時間給模型看時的來源說明 | `ToukaProxy/src/utils/time_utils.py` `CONVERSATION_RECORD_TIME_NOTE` | `continuity_service._previous_turn_line`（對話樹那條才加）、`dialogue_summarizer.summary_time_range` |
| 前情摘要的時間範圍行與送摘要員的每行時間 | `ToukaProxy/src/services/dialogue_summarizer.py`（`summary_time_range`、`_dialogue_lines`、`_SYSTEM`；分段上限 `SUMMARY_REQUEST_TOKEN_CAP`、`CHUNK_TOKENS`、`SUMMARY_TOTAL_TOKEN_CAP`、`MAX_PARALLEL_CHUNKS`、前情最後一段上限 `PREVIOUS_MAX_TOKENS`） | `summarize_dialogue` ← `SlidingWindowService` 剪裁（寫成靈魂前情的一段，ADR-0305）；`summarize_entries` ← 前情合併 |
| 靈魂前情的資料表與讀寫 | `ToukaProxy/src/utils/soul_prelude_db.py`（`SEGMENT_KINDS`、`insert_segment_tx`、`list_live_segments`、`merge_segments`、生命週期的 count／purge／list）；建表在 `async_db.init_db_async` | `soul_prelude_service`、`soul_prelude_merge`、`SlidingWindowService`（`after_write`）、`agent_reset.primitives`、`delete_guard.assert_prelude_cleared`、`gdpr_export_service`（ADR-0305） |
| 前情的顯示規則與組法 | `ToukaProxy/src/services/soul_prelude_service.py`（`visible_segments`、`prelude_view`、`render_prelude`、`summaries_shown_for`、`migrate_legacy_summary`、`trim_segment`、`PRELUDE_MAX_SEGMENTS`、`LEGACY_SUMMARY_MAX_TOKENS`）；合併在 `soul_prelude_merge.py`（`merge_if_needed`、`MERGE_MAX_TOKENS`、`MERGE_MIN_TOKENS`、`MERGE_RETRY_AFTER_MS`） | `mainline_service.inject_mainline`、`SlidingWindowService.check_and_trim`、`routers/ui_sessions` 設家（ADR-0305） |
| 主線怎麼組（帶不帶前情、家原文） | `ToukaProxy/src/services/mainline_service.py`（`inject_mainline`、`MainlineMode`；`own_summary` 插對話自己的舊摘要） | `SoulLayer`、`dispatchers/group.py`、`routers/heartbeat.py`（ADR-0305） |
| 換家交接紀錄、舊家的推導與回報位置（ADR-0306） | `ToukaProxy/src/utils/home_transitions.py`（`apply_home_change` 狀態對照表、`is_old_home`、`blocks_delete`、`handover_started`、`mark_started`、`forget_session`、`unfinished_old_homes`、`create_tables`；表 `soul_home_transitions`、`soul_child_report_marks`）；對外經 `async_db.SessionService`（`set_home`、`check_old_home`、`read_unfinished_old_homes`、生命週期的 count／purge／list） | 設家路由、共同入口 `proxy_service._run_request`、准入、存檔閘、刪除閘、插話、心跳、主線、重置與 GDPR 匯出 |
| 換家交接工作與子對話回報（ADR-0307） | `ToukaProxy/src/services/home_handover.py`（`schedule`、`maintain`、`unreported_children`；上限常數 `RETIRED_MAX_TOKENS`、`REPORT_MAX_TOKENS`、`REPORTS_PER_PASS`、`CHILD_IDLE_MS`、`CHANNEL_REPORT_EVERY_MS`、`CHANNEL_REPORT_WINDOW_MS`、`UNREPORTED_CACHE_MS`）；回報對象 `ToukaProxy/src/utils/session_scope.py`（`can_be_reported`、`is_heartbeat_channel`，ADR-0319）、`ToukaProxy/src/utils/home_handover_db.py`（`HANDOVER_MAX_FAILURES`、步驟常數、`claim`、`advance`、`finish`、`list_failed_handovers`、`write_report`）；每靈魂一把鎖 `ToukaProxy/src/services/soul_locks.py`（`soul_lock`）；SNS 回覆在跑 `ToukaProxy/src/services/reply_in_flight.py` | 禁令 28 的兩個觸發點（`dispatcher._maybe_trim_after_chat`、心跳 `finally`）、`/v1/stats` |
| 回合存檔點：網頁持久對話的一輪、心跳的一個脈衝，沒走完或沒存成的（ADR-0364） | 表 `turn_checkpoints` 的讀寫與刪除觸發器 `ToukaProxy/src/utils/turn_checkpoints_db.py`（`open_checkpoint`、`mark_began`、`save_progress`、`discard`、`follow_save`〔存對話的同一個交易刪，所有存法都經過它〕、`SETTLED`〔定稿的記號〕、`all_checkpoints`、`forget_all`；觸發器登記在 `sent_messages_db.KNOWN_TRIGGERS`）；對外經 `async_db.SessionService`（`admit_ui_stream(turn_model=)`、`open_pulse_checkpoint` 建列、`mark_turn_began`、`save_turn_progress`、`discard_turn_checkpoint`、`turn_checkpoints`、`merge_turn_checkpoint`〔放在哪裡〕）；一輪的寫入時機與「上次未完成」`ToukaProxy/src/services/turn_checkpoints.py`（`TurnCheckpoint`、`pulse_checkpoint`、`LATE_SAVE_SECONDS`〔沒有人存時多久後由後端接回〕、`merge_interrupted_turns`、`interrupted_turns_for`）；合併時節點多的欄位 `utils/interrupted_turn.py`（含「繼續」的 `continuable`、`is_continue_prompt`、`CONTINUE_PROMPT`；端點 `routers/ui_continue.py`、`SessionService.continue_interrupted_turn`，ADR-0367） | `dispatcher._pump_ui_stream`、`routers/heartbeat.py`、`main.py` 啟動、`routers/stats.py`、`continuity_service`、`tool_records`（結果不明） |
| 「等你回來」清單：你離開之後被擋下的動作（ADR-0374） | 要不要記、原因碼對照與預覽 `ToukaProxy/src/services/waiting_list.py`（`lists_refusals`、`REVIEW_REASONS`、`waiting_reason`、`note`、`note_early_refusal`）；表 `waiting_items` 的讀寫、上限與保留期 `ToukaProxy/src/utils/waiting_items_db.py`（`MAX_WAITING_ITEMS`、`WAITING_ITEM_KEEP_MS`、`clear_items`、`forget_all`；觸發器登記在 `sent_messages_db.KNOWN_TRIGGERS`）；原因碼 `models/waiting_list.py` `WaitingReason`；對外經 `async_db.SessionService`（`note_waiting`、`waiting_items`、`clear_waiting`） | `tool_executor`、`approval_flow.CommandApprover`、`tools/terminal._policy_refusal`、`tools/builtin/`（`local_helper`、`local_terminal`、`system`、`evolution`）（只寫）；`routers/waiting_list.py`（只給對話主人讀與清掉）；畫面 `ToukaChat/src/hooks/useWaitingList.ts` |
| 離開許可：主人離開之後，那一輪能不能在專案裡繼續跑指令（ADR-0374） | 判斷 `ToukaProxy/src/utils/away_permit.py`（`turn_may_use_permit`、`permit_rules`、`away_turn`）；開、結束、即時檢查與已花 `services/away_permits.py`（`AwayPermitService`、`ending`）；表 `away_permits` 與觸發器 `utils/away_permits_db.py`；指令再比資料夾 `services/isolation/policy.away_rules`（「這一條照許可」只看它的結果；放進政策 environment 的鍵是 `presence.AWAY_PERMIT_COMMAND`，由執行器與終端各填一次）；開關與名單 `autonomy.json` 的 `away_permit`（`autonomy_service.away_permit()`）；帳號現況 `services/live_account.live_person` | `tools/terminal.py`、`tool_executor`（`_away_permit_id`）、`auto_reviewer`（`AWAY_NOTE`、`REFUSED_NOTE`；這一輪插的話與拒絕 `human_voice.said_this_turn`）、`turn_spend.follow_permit`、`react_core`；放進 ctx 只有 `routers/proxy.py`，清掉只有 `subagent_tools`；端點 `routers/away_permit.py`；結束條件 `utils/async_db.py`、`routers/{ui_sessions,admin,system,autonomy}.py` |
| 系統把對話歸檔進舊對話庫（`legacy/` 不寫檔、不搬檔；訊息只新增，同一則補成整則；要刪只能整段刪，見下一列） | `ToukaMemory/src/memory_server/services/legacy_sync.py` `LegacySyncService.archive_payload` → `legacy_store.py` `LegacyStore.archive`（一個交易） | 滑動視窗剪裁 ACID-A、換家交接（`home_handover`）、手動切分（`session_split`）、`sync_all_json_to_db`；兩個 tools 目錄不得引用（`test_legacy_archive.py` 釘住） |
| 剪一段對話樹：剪掉的主線、剪掉的分支、留下的樹（ADR-0264 修訂） | `ToukaProxy/src/utils/tree_cut.py` `cut_tree`（主線與每一則掛在哪：`trunk_places`） | 滑動視窗剪裁、手動切分；前端 `trim_graft.ts` 照共用範例 `tests/fixtures/sliding_window_trim.json` 認形狀 |
| 剪掉的怎麼歸檔、確認數怎麼核對；沒走的分支的對話編號 | `ToukaProxy/src/services/sliding_window_service.py` `archive_cut`；`ToukaMemory/src/memory_server/models/conversation_search.py` `BRANCHES_SUFFIX`、`base_session_id` | 滑動視窗剪裁 ACID-A、手動切分；`conversation_ref`、`LegacyStore.archive`、`memory_source_resolver` |
| 一則訊息存進舊對話庫的樣子（整則去掉 `childrenIds`、加記號 `archived_whole`、搬走的加 `archived_cut`；ADR-0264 修訂） | `ToukaProxy/src/utils/history_manager.py` `archived_node` | 滑動視窗剪裁 `archive_cut`、換家交接 `home_handover._export_node`（先併插話） |
| 刪對話時靈魂那裡的第二份：有沒有、誰能一起刪、怎麼刪（ADR-0390） | `ToukaProxy/src/services/soul_copies.py`（`look`、`delete_both`、`drop_model_copy`）；是不是靈魂的看資料夾、登記簿與擁有者（`_is_soul`），不看設定檔；誰能刪用 `recall_talks.Viewer.owns` 加 `resource_manager.is_owner`；整段刪 `LegacyStore.drop_session`；哪幾段前情全部是它的 `_trace`，失效 `soul_prelude_db.forget_segments_tx` | 只有 `routers/ui_sessions.py`；先後（先刪靈魂那份、再刪對話）只在 `async_db.conditional_delete_session(erase_copy=…)`，不要另外寫一條；畫面 `useSessionActions`＋`SoulCopyDialog` |
| 手動切分：切在哪裡、誰可以切、哪些情形擋下（ADR-0264 修訂） | `ToukaProxy/src/services/session_split.py` `split_session`（留多少：`KEEP_ROUNDS`、`KEEP_BYTES`、`OVERHEAD_BYTES`）；這段對話忙不忙 `home_handover.conversation_busy`（換家交接、心跳要不要等也用它，ADR-0393）；鎖 `SlidingWindowService.hold` | 只有 `routers/ui_split.py`（測試釘住）；畫面 `SessionListProvider.splitSession` |
| 往上滑看剪掉的訊息：從舊對話庫挑哪幾則、什麼先後（ADR-0302 修訂） | `ToukaProxy/src/services/earlier_messages.py` `trimmed_trunk`（主線照上一則走；每一批的交界照前情記的「剪到哪一則」，沒有這一筆的照寫入先後；寧可多不可漏）、`read_trims`＋`read_trunk`（讀記號與剪點、照它們挑，往上滑、自動想起和查對話的前後文共用）、`read_page`（一頁的上限 `PAGE_MAX_MESSAGES`、`PAGE_MAX_BYTES`）；一段對話剪下的在哪個靈魂的舊對話庫 `soul_of`（看照片的端點共用）；剪到哪一則 `utils/soul_prelude_db.list_trim_cuts`；編號去掉版本 `memory_server` `conversation_search.base_message_id`；併過的插話與記號拿掉 `utils/interjection_notes.without_notes` | `routers/earlier_messages.py` `GET /v1/ui/sessions/{id}/earlier-messages`（只給畫面，不進模型） |
| 重置靈魂時整個清掉舊對話庫（人勾了才清；ADR-0390 決定 7） | `ToukaProxy/src/services/agent_reset/primitives.py` `OLD_CONVERSATIONS`（`purge_old_conversations`、`remaining_old_conversations`；刪資料夾用 `soul_io.remove_soul_storage_dir`，名字先過 `soul_io.check_soul_name`），不在 `ALL_STORES`，沒勾時照 `RETAINED_STORES` 列成保留 | 只有 `orchestrator.reset_agent_data(clear_old_conversations=True)`（排在 `ALL_STORES` 前面，只給非代打的人類管理員）；DebugAgent 重置不用它；畫面 `AgentResetOldConversations.tsx` |
| 編號會重用的對話（心跳與社群頻道、排程指定的），從舊對話庫哪一列之後算它剪掉的（ADR-0385 決定 10） | `system_settings` 的 `archive_start:<對話編號>`（`async_db.ARCHIVE_START_KEY`）：`async_db.SessionService.open_reused_session` 在建立的同一個交易寫，`async_db.archive_start` 讀，換靈魂時 `async_db._move_report_mark` 清掉（存檔與開始一輪都經過它）；沒記是 0，不知道是 SQLite 整數上限。搬進舊對話庫的和重建的輪流做：`async_db.trim_lock` | `earlier_messages.read_trims`（往上滑的端點、自動想起） |
| 自動想起收哪些對話、哪幾則、算誰說的（ADR-0385） | `ToukaProxy/src/services/recall_talks.py` `Viewer`（主人、社群頻道、範圍記號）、`recallable_sessions`、`read_talk`（主線照 `earlier_messages.read_trunk`，誰說的照 `sent_messages_db.authors_of`；有別的擁有者時字還要對得上指紋） | `recall_index`（建、重讀）、`recall_service`（放之前核對、「提過幾次」） |
| 他的記憶頁：誰打得開、看得到哪幾件、收起來與放回（ADR-0403） | `ToukaProxy/src/services/soul_notes_page.py`（`his_soul`、`page`、`act`）；看得到哪幾件不另外寫，用 `memory_teller.teller_in_view`；讀用 `memory_server/services/front.py` `read_all`，寫用 `lifecycle.forget_note`、`update_note`；是不是主人只用 `utils/agent_spellings.py` `owns` | 只有 `routers/soul_notes.py` |
| 這一次真的寫成了哪幾件筆記，不含內容（ADR-0403） | `ToukaMemory/src/memory_server/services/event_recorder.py` `note_done`（寫的一端，提交之後叫）、`notes_done`（收的一端）、`DoneKind`（五種） | `lifecycle.py`、`manager.py` 寫；記憶閘道 `tools/builtin/memory.py` 收 |
| 自動想起：靈魂自己記下的事能不能主動放給某個人看（ADR-0385 決定 5-1） | `ToukaProxy/src/services/recall_talks.py` `may_bring_up`（每一版都要有一個來源能放；分不出是誰的，沒有別的擁有者才放）；找哪幾件在 `services/recall_notes.py` | `recall_notes.notes_about`；記憶工具的 `query` 不走這裡，靈魂自己查得到全部 |
| 「系統當時想起」：小提示 `recalled` 的參數、歷史裡那一行怎麼組與長什麼樣（ADR-0385） | 組字只在 `ToukaProxy/src/utils/recalled_note.py` `recalled_notice`；樣子兩端各一份、一字不差：後端 `_NOTE_RE`＋前端 `lib/chat/recalledNote.ts` `NOTE_RE`，黃金案例 `ToukaChat/src/lib/chat/__tests__/toolRecords.golden.json` 的 `recalled`；詞的樣子跟著 `recall_select` 切得出來的走（`test_recalled_note.py` 釘住） | 後端 `annotate_node`、前端 `buildApiHistory`（只核對、原樣接上）；畫面 `RecalledNotice.tsx` |
| 自動想起挑哪幾則：分數、線、限制的字表（ADR-0385；切字在 `memory_server/utils/words.py`，ADR-0401） | `ToukaProxy/src/utils/recall_select.py` `tokens`、`plan`、`weigh`、`match_queries`、`choose`；改了要過 `tests/unit/test_recall_on_product.py` 的考卷，保留卷只看分數 | `recall_index.look` |
| 他這句在問哪一段時間：認得的說法、換成台北時間的一段、一天算到幾點（ADR-0385 決定 1-1） | `ToukaProxy/src/utils/recall_when.py` `asked_about`（純函式；中文數字用 `memory_server/utils/words.NUMBERS`，台北日界用 `legacy_time`） | `recall_service._find` |
| 自動想起的時限、放幾個字、最多幾份索引；開著嗎（ADR-0385） | `ToukaProxy/src/services/recall_service.py` 開頭的常數；開關 `services/sliding_window_config.py` `recall_enabled`（預設 `RECALL_BY_DEFAULT`） | SoulLayer、開機與關機（`main.py`） |
| 靈魂眼前的筆記：什麼時候換、等多久、留幾份、看不到與打不開時說的話（ADR-0402） | `ToukaProxy/src/services/notes_in_view.py`（`put_in_view`、`_Copy.still_good`、`WAIT_MS`、`MOST_COPIES`、`CLAUDE_KEEPS_MS`、`OTHERS_KEEP_MS`、`ONE_DAY_MS`、`CLOSED`、`OPENING_FAILED`）；開關與字數 `services/sliding_window_config.py` `notes_in_view`（預設 `NOTES_IN_VIEW_BY_DEFAULT`、`NOTES_IN_VIEW_CHARS`）；兩份檔怎麼排 `ToukaMemory/src/memory_server/services/front.py` `compose` | `mainline_service.inject_mainline`、`react_core`、`ToolLayer`、記憶閘道 `tools/builtin/memory.py` |
| 小提示 `own_notes` 的參數與 VS Code 印的字（ADR-0403） | `ToukaProxy/src/utils/turn_notices.py` `own_notes_notice`、`OWN_NOTES_TEXTS`；網頁的字在翻譯目錄 `own_notes.line`，中文兩邊由 `test_turn_notices.py` 比對；一行怎麼合 `ToukaChat/src/components/chat/OwnNotesLine.tsx`；點開的視窗與資料 `SoulNotesDialog.tsx`、`useSoulNotes.ts` | 回覆下面的灰字、VS Code、對話的「⋯」 |
| 手動同步的已處理紀錄（檔名, 內容 SHA-256） | 舊對話庫表 `processed_files`（`LegacyStore.processed_keys`、`LegacySyncService.file_status`） | `sync_all_json_to_db`（重跑跳過）、`GET /v1/stats/legacy/{agent_id}`（`archived_files`／`pending_files`） |
| 聊天側剪裁的身分（家對話所屬的靈魂，不用請求者） | `ToukaProxy/src/services/dispatcher.py` `_home_soul_identity`（`home_for_agent`；判定與設家相同，身分建法與心跳相同） | `_maybe_trim_after_chat` |
| 在訊息內容尾端附一段文字（多模態 JSON 字串先還原成 list） | `ToukaProxy/src/adapters/content_normalize.py` `append_text_part` | `content_normalize.append_to_last_user`（`continuity_service`、`HookLayer` 共用）、`ContextLayer._append_context`（`<ide_context>`） |

## 左側邊欄的工作狀態（2026-11-06，ADR-0300）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 查詢的間隔與上限、狀態型別、優先序 | `ToukaChat/src/lib/session_activity.ts`（`ACTIVITY_POLL_MS`、`MAX_ACTIVITY_FAILURES`、`MAX_DISCOVERIES_PER_POLL`、`MAX_UNREADABLE_ATTEMPTS`、`mostUrgentStatus`） | `useActivityPoll`、`useSessionDiscovery`、`SessionActivityProvider`、`SessionTree` |
| 每段對話現在是什麼狀態 | `ToukaChat/src/lib/providers/SessionActivityProvider.tsx` `statusOf`（本地串流來自 `StreamRegistryProvider`，心跳與別處的串流來自查詢） | `SessionItem`、`SessionTree`、`ProjectSidebarView`、`MainAreaControls`、`MobileMenuButton`、`SessionUpdatedNotice` |
| 清單沒有的對話怎麼加進來 | `SessionListProvider.discoverSession`（下載單筆、帶版本；工作狀態查詢不呼叫 `refreshSessions`） | `useSessionDiscovery` |
| 呼吸動畫 | `ToukaChat/src/app/globals.css` `touka-breathe`、`animate-breathe` | `SessionStatusMark.tsx` |
| 要不要減少動態 | `ToukaChat/src/hooks/useReducedMotionPreference.ts`（App 設定優先，「跟隨系統」才看系統） | `SessionStatusMark.tsx` |
| 心跳結束紀錄 | `ToukaProxy/src/services/activity_registry.py` `record_finished`、`finished_since`（`MAX_FINISHED_ACTIVITY`） | `routers/heartbeat.py`、`routers/ui_sessions.py` |
| 誰看得到哪個靈魂的活動 | `ToukaProxy/src/utils/activity_visibility.py` | `routers/stats.py`、`routers/ui_sessions.py` |
| 這個人自己開的進行中串流（不碰資料庫） | `ToukaProxy/src/services/stream_buffer_service.py` `active_session_ids_of` | `routers/ui_sessions.py` |

## 記憶系統第二批：段 L 記憶會演變與安全標記（2026-10-15，ADR-0263）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 事實的生命週期狀態值 | `ToukaMemory/src/memory_server/factual.py` `FactStatus`（`superseded`、`hidden_by_him`、`hidden_by_soul`；存在 v2 的 `status` 欄，連結在 `superseded_by`） | `FactualStore.add_part`／`mark_parts`／`superseded_history`、`services/notes.threads` |
| 哪幾列算同一條、先後、哪些不出現（ADR-0401） | `ToukaMemory/src/memory_server/services/notes.py`（`threads`、`Note`） | `query`、`update`、`forget`；Proxy 的 `memory_teller._his_unlabelled` |
| 新記憶的寫入檢查（save 與 update 共用：消毒、安全標記、一字不差的、很像的）、改與補充、收起來與放回、一字不差時補什麼（`confirmed`、`said_again`，ADR-0401） | `ToukaMemory/src/memory_server/services/lifecycle.py`（`check_new_memory`、`said_again`、`update_note`、`forget_note`；常數 `DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD`、`DUPLICATE_SIMILARITY_THRESHOLDS`（以嵌入模型家族為鍵，`duplicate_similarity_threshold()` 查表，ADR-0265）、`DUPLICATE_CANDIDATES_PER_FACT`） | `MemoryManager.save_memory`／`find_duplicates`；`memory_tools` 的 `update`、`forget`、`manage_dups` |
| 記憶的安全標記（偵測與名稱；只標記、不改內容） | `ToukaMemory/src/memory_server/utils/content_guard.py`（`memory_safety_flags`、`SAFETY_FLAG_PROMPT_INJECTION`、`SAFETY_FLAG_UNREADABLE`；存在 v2 的 `safety_flags` 欄，不是 NULL 就算有標記） | `lifecycle.check_new_memory`、`FactualStore._row_to_fact`／`query_facts(exclude_flagged)`／`count_flagged_facts`、`tools/recall.random_recall`、`tools/diag.memory_diagnostics` |
| 切字：不常見的詞、每個詞、兩字一組與日期（ADR-0401；字表與規則從自動想起搬來） | `ToukaMemory/src/memory_server/utils/words.py`（`uncommon`、`every_word`、`grams`、`lone`、`join`、`NUMBERS`、`WORD`）；改了要重考 `tests/unit/test_recall_on_product.py` | `lifecycle.check_new_memory`、`ToukaProxy/src/utils/his_words.py`、`recall_select.py`、`recall_when.py` |
| 一筆筆記是誰說的（`told_by`）、怎麼知道的（`origin`）、這位主人看不看得到（ADR-0401） | 值與顯示的字 `ToukaMemory/src/memory_server/models/teller.py`（`Teller.may_see` 是唯一的一道門、`ORIGIN_LABELS`）；是哪一位、沒記的裡面哪幾段是他的（`_his_unlabelled`，照 `recall_talks.may_bring_up`）、核對是不是他說的只在 `ToukaProxy/src/services/memory_teller.py` 的 `before_save`、`who_asks` 與 `utils/his_words.py`（`HIS_MESSAGES`、`YES`） | 記憶閘道 `tools/builtin/memory.py`、`lifecycle`、`manager.query_memory`、`tools/recall.py`、`tools.export_facts` |
| 封存時向量沒同步的標記與補上 | `ToukaMemory/src/memory_server/services/index_state.py`（`archive_in_index`、`reindex_facts`） | `lifecycle.update_note`、`lifecycle.forget_note`、`memory_tools(action="reindex")` |

## 記憶系統第二批：段 6 系統快照、刪除靈魂前檢查（2026-10-15，ADR-0262）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 快照／還原腳本的位置 | `ToukaProxy/src/services/system_backup.py` `backup_script()`（`ToukaProxy/scripts/manage_backup.py`） | `create_backup`、`routers/system.run_restore` |
| 系統快照目錄（`.env` 所在資料夾的 `backups`） | `system_backup.backup_dir()` | 快照輸出、`routers/system._get_backup_dir`（清單、統計、下載、刪除、還原）、`backup_scheduler_service.backups_dir`（排程清理）；三個名字指同一個函式 |
| 交給快照／還原腳本的路徑（資料根、`.env`、設定目錄、輸出目錄） | `system_backup.script_path_args()` | `create_backup`、`routers/system._execute_restore` |
| Python 子程序環境（PYTHONPATH＝PROXY_ROOT、`ToukaMemory/src`、原本的值，去重保序） | `ToukaProxy/src/utils/child_env.py` `child_python_env()` | `DispatchSupervisor.build_child_env`、`create_backup`、`_execute_restore` |
| 系統備份裡的心跳排程、還原後等著放回去的清單（ADR-0150 補記） | 找檔與寫檔 `manage_backup.py` `PathResolver.get_heartbeat_config_in_use`、`WAITING_SCHEDULES`；Proxy 讀寫 `services/restored_schedules.py`（`place()` 與腳本由測試核對一致），放回去只有 `HeartbeatScheduleBridge.list` | 四種備份、還原、排程頁、刪靈魂與建同名靈魂 |
| 執行中 SQLite 的一致複本 | `ToukaMemory/src/memory_server/factual.py` `FactualStore.copy_sqlite_snapshot`（隨時有人存檔的庫加 `live=True`：`LIVE_COPY_STEP_PAGES`、`LIVE_COPY_MAX_SETBACKS`） | `manage_backup.py`（`core_memory.db`、Qdrant 各 `storage.sqlite`；資料根的 `*.db` 與 `legacy`、`retired` 裡的 `*.db` 用 `live=True`） |
| 刪除靈魂前「還有記憶」的判斷 | `ToukaProxy/src/services/agent_reset/delete_guard.py` `assert_memory_cleared`（`count_agent_memory`＋`VectorStore.has_agent_collection`） | `routers/souls.delete_soul` |
| 新錯誤碼 | `errors.json.example` `SOUL_MEMORY_NOT_RESET`（1408／409）、`SOUL_MEMORY_CHECK_FAILED`（1409／503）→ `sync_errors.py` | 刪除靈魂端點、ToukaChat SoulStudio toast |

## 記憶系統第二批：段 T1 舊對話時間、P28 撤回（2026-10-15，ADR-0258、ADR-0259）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 秒／毫秒換算（小於 1e11 視為秒）、給模型看的台北時間格式（標 `Asia/Taipei`）、`YYYY-MM-DD` 台北日界、秒範圍換毫秒 | `ToukaMemory/src/memory_server/utils/legacy_time.py`（`SECONDS_CUTOFF`、`to_epoch_ms`、`format_taipei`、`taipei_day_start`、`seconds_range_to_ms`；純函式、不取現在時間） | `services/legacy_store`（寫入、查詢與排序）、`services/legacy_sync`、`tools/legacy_vault.search_conversations`、`tools/recall.random_recall`、`services/manager.normalize_time_range`／`query_memory` |
| 對話是否自動刪除 | 不自動刪除（P28 撤回；沒有 TTL 設定、沒有清除函式） | 刪除只經人類手動刪除或靈魂重置；`tests/unit/test_sec_batch_epsilon.py` 釘住 |

## 記憶系統第一批：段 6 現在時間區塊、歷史資料界線（2026-10-15，ADR-0257）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| `<continuity>` 區塊（現在時間、距這個對話上一輪多久、任務看板時間）的 tag、組字與記憶體紀錄上限 | tag `ToukaProxy/src/services/prompt_blocks.py` `CONTINUITY`（列在 `ALL_BLOCK_TAGS`，不列 `VOLATILE_SYSTEM_TAGS`）；組字 `ToukaProxy/src/services/continuity_service.py`（`build_continuity_block`、`inject_continuity`；開頭說明 `HEADER`、時間行與對話種類定義在 `continuity_lines.py`，群聊成員的精簡版 `continuity_lines.build_group_member_continuity`（ADR-0323）、`elapsed_seconds`、`format_elapsed`、`last_backend_timestamp_ms`、`MAX_TRACKED_SESSIONS`、較早幾輪那一行的 `EARLIER_TURNS_SHOWN`、`EARLIER_TURNS_BREAK_SECONDS`、`EARLIER_BREAK_NOTE`，查詢在 `utils/continuity_events_db.py` 的 `_TURNS_HERE`、`_LATEST_BREAK_HERE`） | `middleware/layers/soul.py` `SoulLayer`（靈魂路，`session_bound` 或無痕）；`context_snapshot_service.BLOCK_META`〔ADR-0267：v1 另讀活動事件，心跳由 `routers/heartbeat._execute_single_pulse` 也注入〕 |
| 只在這一次請求附在最後一則 user 訊息尾端、不進下一輪歷史的區塊 | `ToukaProxy/src/services/prompt_blocks.py` `REQUEST_TAIL_TAGS`（`IDE_CONTEXT`、`CONTINUITY`、`HOOK_OUTPUT`、`DEV_CHANNEL_NOTICE`、`LOCAL_FOLDERS`、`ARTIFACT_CHECKS`、`COMMAND_NOTICES`、`RECALLED`、`ENVIRONMENT_CHANGES`；實際接上去時 `ENVIRONMENT_CHANGES` 一定是最後一段） | `adapters/openai_to_claude.py` `convert_openai_to_anthropic` 的斷點 2（`_mark_history_breakpoint`、`_split_request_tail`：Claude 歷史快取斷點打在這些區塊之前） |
| 成品預覽結果（`<artifact_checks>`）的驗證、上限、說明文字與組字（安全，禁令 18；ADR-0339） | `ToukaProxy/src/utils/artifact_checks.py`（`ArtifactCheck`、`MAX_ITEMS`、`MAX_PROBLEMS`、`MAX_MORE`、`MAX_TITLE_CHARS`、`MAX_PROBLEM_CHARS`、`INTRO`、`parse_artifact_checks`、`build_artifact_checks_text`；文字清理共用 `utils/tool_records.py` 的 `clean_record_text`）；前端訊息格式與時間常數 `ToukaChat/src/lib/artifacts/renderCheck.ts`，回報程式 `sandbox.ts` 的 `buildCheckReporter` | `middleware/layers/context.py` 的 `ContextLayer`；`hooks/useArtifactRenderReport.ts`、`lib/artifacts/renderCheckResults.ts`、`StreamRegistryProvider` |
| 歷史資料界線的文字與中和規則（安全，禁令 18、20） | `ToukaMemory/src/memory_server/utils/historical_data.py`（`HISTORICAL_DATA_CLOSE`、`historical_data_open`、`neutralize_historical_tags`、`neutralize_tags`（ADR-0285）、`wrap_historical_data`） | `MemoryManager.query_memory`、`tools/recall.random_recall`、`SoulService.inject_context_summary`、`SoulService.inject_home_messages`（`mark_history`）、`sns_channel_history.channel_history`（`mark_history`，ADR-0319 PR 4）、`soul_prelude_service.render_prelude`（ADR-0305）；Proxy 從這裡匯入 |
| 模型寫的文字進 prompt 前的單行化與控制字元處理（安全，禁令 18；必須在 tag 中和之前） | `ToukaProxy/src/utils/model_text.py`（`single_line`、`blank_control_chars`、`LINE_BREAK_MARK`，ADR-0285） | `middleware/layers/context.py` 的 `render_mission_block`（ToolLayer 注入的 `<mission_awareness>`）、`services/soul_service.py` 的前情摘要與家對話、`services/soul_prelude_service.py` 的 `<soul_prelude>`、`services/dialogue_summarizer.py` 送摘要員的每則訊息（ADR-0305） |

## 記憶系統第一批：段 2～4 記憶庫升級、事實庫是正本、記憶來源（2026-10-15，ADR-0256）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 記憶庫結構版本、升級備份的位置與份數、結構狀態 | `ToukaMemory/src/memory_server/factual.py`（`FACTS_SCHEMA_STEPS` ↔ `PRAGMA user_version`；`FACTS_BACKUP_DIR_NAME`、`FACTS_BACKUP_KEEP`、`FACTS_BACKUP_SPACE_FACTOR`、`FACTS_SCHEMA_LOCK_TIMEOUT_S`、`FACTS_STATUS_RECHECK_TIMEOUT_S`；`FactsSchemaStatus`） | `FactualStore.shared()` ← `main._prepare_memory_store`（啟動時升級）；`services/reembed.open_factual_store_for_reembed`（不升級）；`routers/observability.memory_schema_notices`；重置保留清單 `agent_reset/primitives.RETAINED_STORES` |
| 事實在語意索引裡的狀態值 | `ToukaMemory/src/memory_server/factual.py` `EmbeddingState`（`unverified`／`ready`／`failed`，存在 v1 的 `embedding_state` 欄） | `services/index_state`、`FactualStore.count_embedding_states`／`list_pending_index`／`set_embedding_state` |
| 存記憶寫索引、封存時同步索引、手動補索引 | `ToukaMemory/src/memory_server/services/index_state.py`（`index_new_fact`、`archive_in_index`、`reindex_facts`；一次上限 `MAX_REINDEX_FACTS`） | `MemoryManager.save_memory`、`lifecycle.update_note`／`forget_note`；`tools/diag.reindex_memories` ← `memory_tools(action="reindex")` |
| 記憶來源的形狀、指紋算法與顯示文字 | `ToukaMemory/src/memory_server/models/source_ref.py`（`SourceRef`、`SourceKind`、`SourceStatus`、`content_fingerprint`、`load_sources`、`describe_sources`、`SOURCE_*` 文字；存在 v1 的 `sources` 欄） | `FactualStore.save_fact`／`_row_to_fact`、`MemoryManager.query_memory`、`MemorySourceResolver` |
| 記憶來源的記下與查回（只用可信執行資訊；先查對話樹、再查舊對話庫） | `ToukaProxy/src/services/memory_source_resolver.py` `MemorySourceResolver`（實作 `memory_server.protocols.ISourceResolver`；單例由 `src/tools/builtin/memory.py` 持有） | 記憶閘道 `memory_tools`：`save` 附 `source_context`；`query` 帶 `include_sources` 時附 `source_resolver` |
| 觸發這輪的已保存 user 節點 | `PipelineContext.source_message_id`（只由 `routers/proxy._authorize_ui_persistence` 的 UI 持久模式與 `routers/heartbeat._execute_single_pulse` 寫入） | `MemorySourceResolver.capture` |
| 事實在向量庫的 point id | `ToukaMemory/src/memory_server/vector.py` `fact_point_id` | `VectorStore.save_vector`／`indexed_fact_ids`、`services/reembed.reembed_agent` |

## 記憶系統第一批：段 5 個人空間目錄（2026-10-15，ADR-0255）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 個人空間目錄（`personal_catalog`，`.touka/catalog.json`）＝衍生快取，正本是檔案系統：記哪些 metadata、只信任自己寫出的內容、隱藏與拒寫的名稱、略過的目錄與檔名、筆數與讀取上限、根目錄 `list` 的提示行 | `ToukaMemory/src/memory_server/services/personal_catalog.py`（常數 `CATALOG_DIR_NAME`、`CATALOG_FILE_NAME`、`CATALOG_HIDDEN_NAMES`、`CATALOG_SKIP_DIR_NAMES`、`CATALOG_SKIP_ROOT_DIRS`、`CATALOG_SKIP_FILE_GLOBS`、`CATALOG_MAX_ENTRIES`、`CATALOG_READ_MAX_BYTES`、`CATALOG_TITLE_MAX_CHARS`、`CATALOG_HINT`、`SYSTEM_ROOT_DIRS`；模型 `PersonalCatalog`、`CatalogEntry`；例外 `CatalogPathDeniedError`、`SystemFolderDeniedError`；看板資料夾名稱 `mission_manager.MISSIONS_DIR_NAME`）；掃描經資源代理 `IResourceProxy.stat_files`、`read_file_binary` | Memory `vault_tools` 的 personal 分支 → `run_vault_action`；Proxy vault 橋接層（`tools/vault_tools.py`，`CatalogPathDeniedError`、`SystemFolderDeniedError` → `permission_denied`） |

## 隔離第一批（iso-c1）：小件修補與執行路徑缺口（2026-10-15，ADR-0254）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| MCP stdio 子程序可以從父環境繼承哪些變數（白名單底；`PATH`、`HOME`、`SYSTEMROOT` 一類由 MCP SDK 的 `get_default_environment()` 帶；Windows 名稱不分大小寫） | `ToukaProxy/src/protocols/mcp/environment.py` `LAUNCH_ENV_ALLOWLIST`（`LaunchEnvironmentPolicy.production`／`clean` 共用） | 正式安裝的 MCP stdio 伺服器（白名單＋條目 `env`＋`TOOL_BASE_URL`）、創建引擎試跑 `services/creation/smoke.py`（白名單＋spec `env`、不解析哨兵） |
| 哪些工具的結果要做終端自我修復（`[EXIT_CODE: N]` 非 0 附提示）與重複查詢只計一次的上限 | `services/tool_executor.py` `TERMINAL_REPAIR_TOOLS`、`MAX_TRACKED_REPAIR_RESULTS` | `ToolExecutor` 的終端修復區塊 |
| 演化沙盒 venv 的 Python 路徑（`<工具沙盒根>/.venv/Scripts/python.exe`，POSIX `bin/python`） | `tools/builtin/evolution.py` `_venv_python`（`_VENV_DIR`） | 建 venv、pip 安裝（試跑與部署的重建）、`verify_mcp_locally`、`request_mcp_creation` 寫進 `server_config.json` 的 `command` |
| 演化與系統工具的 MCP 設定檔名 | `utils/config_utils.py` `MCP_CONFIG_FILENAME` | `tools/builtin/evolution.py`、`tools/builtin/system.py`、`services/isolation/evolution_command.py` |
| 可當基礎／主要模型的一般模型（前端下拉；不列 `is_agent`、`owned_by` 是 human 或 touka） | `ToukaChat/src/lib/default_model.ts` `isSelectableBaseModel` | `ModelStudio` 基礎引擎下拉、`SoulStudio` 主要模型下拉 |
| 最後一次還原的結果（`idle`／`running`／`failed`＋錯誤碼，只在記憶體） | `routers/system.py` `_last_restore`／`_record_restore`；模型 `models/system_restore.py` `RestoreStatus` | `GET /v1/system/restore/status`；ToukaChat `hooks/useRestoreWatch.ts`（`EnvSettings`） |

## 記憶系統第一批 PR-1（2026-10-15，ADR-0253）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 記憶提示的代碼與等級（只給畫面看，不影響模型） | `ToukaProxy/src/routers/observability.py` 的 `MEMORY_NOTICE_*` 常數（等級 `MEMORY_NOTICE_LEVEL_INFO`、`MEMORY_NOTICE_LEVEL_WARNING`；代碼 `MEMORY_NOTICE_UNMIGRATED_LEGACY_FACTS`）；產生函式 `collect_memory_notices`。記憶庫結構提示由 `memory_schema_notices`（`_SCHEMA_STATUS_NOTICES`＋`MEMORY_NOTICE_NEW_STORE_BESIDE_BACKUPS`）每次請求即時算，狀態來源 `FactualStore.existing_shared()`（ADR-0256） | `main._lifespan_runtime`（啟動算一次存進 `app.state.context`）、`GET /v1/memory` 的 `memory_notices`；前端代碼→翻譯 key 對照在 `ToukaChat/src/components/sidebar/MemoryNoticeBar.tsx` `NOTICE_MESSAGE_KEYS` |
| 前端「記憶提示裡有沒有警告級」 | `ToukaChat/src/lib/memoryNotices.ts` `hasMemoryWarning` | `LeftSidebar` → `SidebarIdentity` 的警告標記 |
| 前端記憶提示的解析（選填、格式不對略過、看不懂的等級當資訊級） | `ToukaChat/src/lib/SystemStatusContext.tsx`（`MemoryNotice` 型別、`parseMemoryNotices`） | `RightSidebar` 的 `MemoryNoticeBar`、`LeftSidebar` |
| 哪些靈魂有沒搬入的舊版事實檔（只看檔名） | `ToukaMemory/src/memory_server/factual.py` `find_unmigrated_jsonl_agents`（`LEGACY_FACTS_JSONL_PATTERN`） | `collect_memory_notices`、`tools/diag.memory_diagnostics` |
| Memory 模型看不到的內部 action | `ToukaMemory/src/memory_server/tools/contracts.py` `MEMORY_INTERNAL_ACTIONS` | Guard #45 以 AST 讀取（`assigned_string_set`）；確切清單由 `test_native_contract_invariants.py::test_memory_internal_actions_exact` 釘住 |
| 重複記憶掃描的上限與門檻 | `ToukaMemory/src/memory_server/services/lifecycle.py`：`MAX_DUPLICATE_SCAN_FACTS`、相似度門檻 `duplicate_similarity_threshold()`（依嵌入模型家族查表，ADR-0265）與候選數 `DUPLICATE_CANDIDATES_PER_FACT`（ADR-0263） | `MemoryManager.find_duplicates` ← `manage_dups` 的 scan；`lifecycle.check_new_memory` 列很像的（ADR-0401） |
| 嵌入模型家族（要不要加 e5 的 `query:`／`passage:` 前綴、用哪組門檻） | `ToukaMemory/src/memory_server/vector.py` `embedding_family()`（ADR-0265） | `_format_for_embedding`、`query_score_floor`、`lifecycle.duplicate_similarity_threshold` |
| 語意查詢的相似度下限 | `ToukaMemory/src/memory_server/vector.py`（`DEFAULT_QUERY_SCORE_FLOOR`、`QUERY_SCORE_FLOORS`、`query_score_floor()`；ADR-0265） | `VectorStore.query_vectors`（`score_threshold` 沒給時） |
| 記憶的語意索引用哪個模型（索引記號鍵名、模型名稱正規化、已知長度表、判定規則、側欄比對狀態、換模型的即時評估） | `ToukaMemory/src/memory_server/utils/embedding_index.py`（ADR-0315）；抽查筆數與門檻在 `services/index_check.py`；`meta.json` 格式在 `utils/qdrant_meta.py`；內建預設模型 `config_utils.DEFAULT_EMBEDDING_MODEL` | `VectorStore._ensure_collection`、`reembed_agent`、`MemoryManager.get_vector_store` 掛的抽查、Proxy `embedding_service`（確認規則、設定檔裡的模型）、`/v1/memory` 提示與啟動檢查、重建工具 |
| 舊對話目錄的解析 | `MemoryManager.get_legacy_dir(identity, resource_proxy=…)`（資源代理的 `get_vault_path` 解析得到時只回路徑、不建目錄） | `LegacySyncService._legacy_dir`（`get_store`、`sync_all_json_to_db`、`archive_payload`、`file_status`） |

## Touka 開發環境整理（2026-10-14，ADR-0251）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 三把自動持久化金鑰（`HEARTBEAT_TOKEN`、`TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`）歷來公開過的值與拒用判斷（比對鍵名＋值、去掉前後空白；公開值、空值、整個寫成變數卻沒有值的，先沿用 `.env` 已存的能用的值，否則交給產生並寫回；ADR-0151 修訂） | `ToukaProxy/src/config.py`（`PUBLIC_SECRET_VALUES`、`is_public_secret`、`usable_secret`） | 四個模組：`config._resolve_heartbeat_token`、`core/security.py` `AuthSecretManager.get_secret`、`services/dispatch_supervisor.py` `DispatchSupervisor.build_child_env`、`services/setup_service.py` `SetupService._is_dispatch_token_default` 與 `SetupService.apply`（`_reject_public_secret`，ADR-0254）；範本檢查 `test_sec_batch_delta.py::test_env_example_has_no_real_secrets` |
| pytest 刪沙盒前要先釋放的東西與順序（等稽核寫入 → 等記憶工作者 → 等密碼執行緒〔ADR-0380〕 → 關 Qdrant client → 關 SQLite → 關 log handler） | `tests/conftest.py` `SANDBOX_RELEASE_STEPS`；刪除與殘留回報 `tests/sandbox_cleanup.py` `remove_session_sandbox` | conftest 的三個收尾點（`mkdtemp` 後的 atexit、session fixture、`pytest_sessionfinish`）；新的 handle 來源加在清單裡 |
| 可以不問人直接刪的建置產物（7 行，從 repo 根算起） | 根目錄 `rebuildable-outputs.txt`（格式以開發流程的清理檢查為準，由 `tests/unit/test_rebuildable_outputs_declaration.py` 先檢查） | 開發流程的清理檢查（只讀 `origin/HEAD` 指到的預設分支上的這個檔） |

## Touka 待排小任務（2026-10-14，ADR-0250）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 靈魂存檔要不要換主要模型（人類、有指定、改了值或還沒有主要模型） | `utils/brain_persistence.py`（`should_set_active_brain`、`normalize_model_choice`） | `routers/souls.update_soul`；建立靈魂 `routers/souls.create_soul` 也用 `normalize_model_choice`（ADR-0254） |
| 哪些模型名能當靈魂的主要模型（啟用中的自訂連線，或模型清單裡非代理、`owned_by` 不是 human／touka 的模型） | `services/dispatchers/route_family.py` `is_selectable_brain`（只用 `RouteCatalog` 的 `resolve_custom_route`、`get_models`） | `routers/souls.update_soul`、`routers/souls.create_soul`（ADR-0254）；畫面下拉用同一組條件過濾（`isSelectableBaseModel`：`SoulStudio`、`ModelStudio`） |
| 自訂連線模型名查表（先完全相同、不分大小寫只有一個才用、兩個以上 409、停用照舊；`CustomRouteResolution.original_name` 帶原名） | `services/models/manager.py` `ModelManager.resolve_custom_route`（唯一入口） | `route_family()`、`resolve_model_route()`、`is_selectable_brain`、`request_model_name` |
| 靈魂存的模型名 → 請求用的名字（自訂連線回原名、其他轉小寫、模糊丟 409） | `ModelManager.request_model_name` | `middleware/layers/soul.py`、`services/dispatchers/group.py`、`tools/subagent_tools.py`、`routers/heartbeat.py` 脈衝 |
| 模型名只差大小寫無法判斷 | `errors.json.example` `MODEL_NAME_AMBIGUOUS`（1220／409）→ `sync_errors.py`（ToukaChat `error_codes.ts`、ToukaHeartbeat `error_codes.py`；兩語翻譯 `error.model.name_ambiguous`） | `resolve_custom_route`；靈魂存檔、聊天、群聊、心跳 |
| 自訂模型新 ID 撞名（和靈魂 ID 或其他自訂模型不分大小寫相同） | `routers/custom_models.py` `_validate_new_model_id`（`_names_a_soul` 比對靈魂 ID 清單，不靠檔案系統） | 建立與改名 |
| 前端預設的一般模型（第一個啟用、沒隱藏、非代理、不離線） | `ToukaChat/src/lib/default_model.ts` `pickDefaultModel` | `ModelProvider`（清單載入後的初選）、`ChatProvider`（新對話離開靈魂時） |
| openapi 合併（純函式，不載入產品程式） | `scripts/openapi_merge.py`（`merge_schemas(..., transport_models=)`、`OpenAPIMergeConflict`）；沙盒入口 `scripts/update_openapi.py` | `update_openapi.py`（`update_docs.py` 經它）、`test_api_schema_sync.py`、`test_heartbeat_models_sync.py`、`test_session_persistence_contract.py` |
| 逾時後殺行程樹並有界回收、取消往上拋 | `services/process_registry.py` `reap_process_tree`（`reap_cancelled_process` 包它並吞掉取消） | `tools/terminal.py`、`services/review/evidence.py` 的逾時分支 |
| knip 的分析範圍（不靠 `.gitignore`；產生檔與建置產物移出相依圖） | `ToukaChat/knip.config.ts` 的 `project` 排除樣式＋`package.json` `guard:prune` 的 `--no-gitignore`；被 gitignore 的路徑逐條分類在 `tests/unit/test_knip_worktree_parity.py` | Guard #20 |

## 模型溝通層第 4a 段：工具邊界插話（2026-10-13，ADR-0249）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 插話佇列（鍵 (session_id, stream_id)、10 則／4,000 字／TTL 12 小時〔和一輪的上限一樣，ADR-0391〕、狀態流轉）、哪些存進那一則 | `services/interjection_queue.py`（`InterjectionQueue` Protocol、`InMemoryInterjectionQueue`、`interjection_queue` 單例、`interjections_to_keep`） | 插話端點、`StreamBufferService`（串流結束、換代時清空）、`react_core`（經 `handlers/interjections.py` 取出）、`dispatcher._persist_ui_assistant_turn` |
| 插話 SSE 事件名稱與欄位（雙端） | 後端 `services/interjection_queue.py`（`INTERJECTION_DELIVERED_EVENT`、`INTERJECTION_UNDELIVERED_EVENT`、產生函式）＋前端 `lib/chat/interjections.ts`（同名常數），跨端測試 `test_interjection_sse_contract.py` | `handlers/interjections.py`；`connections.ts` 白名單、`interjectionStore` |
| 工具步驟之間送給模型的範本句 | `handlers/adapters/base.py`（`INTERJECTION_TEMPLATE`、`interjection_text`） | 四家 `append_interjection` |
| 歷史重組標註（雙端） | 後端 `utils/interjection_notes.py`（`INTERJECTION_NOTE_TEMPLATE`、`with_interjection_notes`、`annotate_node`）＋前端 `lib/chat/interjections.ts`（`INTERJECTION_NOTE_TEMPLATE`、`withInterjectionNotes`），純文字比對測試 `test_interjection_notes.py` | 前端 `buildApiHistory`；心跳脈衝、`async_db.home_messages_of`（主線帶家與舊家原文）、`dialogue_summarizer` |
| 人類呼叫者閘（人類或 admin 代打） | `services/authorization_gateway.py` `require_human_requester` | 插話三端點 |

## 模型溝通層第 2c 段：三種模式、底線與審查員（2026-10-12，ADR-0246）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| git 指令名單：git 2.47 內建子指令、F8 的推送一類與代管平台工具、看與整理暫存區的子指令、每個子指令准許的選項、全域選項、受保護分支名、私鑰與帳密檔名（`PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`、`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`）、`git_write` 的加固前綴與檢查（ADR-0341） | `src/utils/git_command.py` | `hard_floor` 的 F8；`git_write`（受保護分支名與 `is_writable_branch`、私鑰與不能 commit 的檔名、`has_bidi_control`、`hardened_git_argv`、執行器的固定 PATH `GIT_SEARCH_PATH`）；之後讀 git 的狀態（私鑰與帳密檔名不顯示內容） |
| 讀專案裡的圖片（ADR-0351；給人看的 ADR-0392）：收哪幾種（副檔名與檔頭同一種）、單張上限、被拒的原因代碼、版本怎麼算 | `src/services/project_images.py`（給模型與形象：`MAX_PROJECT_IMAGE_BYTES`、`image_kind`、`read_project_image`；給人看：`MAX_SHOWN_PICTURE_BYTES`、`SHOWN_MEDIA_TYPES`、`read_shown_picture`；`ProjectImageError`）；每人同時幾張 `src/routers/project_files.py` `MAX_PICTURE_READS`；檔頭判斷沿用 `services/avatar_service.detect_image`，看不到的檔沿用 `services/git_read.hidden_file` | 形象來源（`services/avatar_source.py`）；之後生圖的參考圖與看圖 |
| 形象來源（ADR-0351）：資料夾與入口名稱、入口與張數與合計上限、資料夾第一層項數、略過與讀不了的原因代碼、版本長度；每人同時數 | `src/services/avatar_source.py`（`AVATAR_DIR`、`AVATAR_ENTRY`、`MAX_AVATAR_ENTRY_BYTES`、`MAX_AVATAR_IMAGES`、`MAX_AVATAR_TOTAL_BYTES`、`MAX_AVATAR_DIR_ENTRIES`、`HASH_CACHE_SIZE`、`VERSION_CHARS`）；`src/routers/avatar.py`（`MAX_IMAGE_READS`）；表 `avatar_sources` 的讀寫 `src/utils/avatar_sources_db.py`，建表、失效、家紀錄與刪專案在 `src/utils/async_db.py` | `routers/avatar.py`；前端形象（PR 4） |
| 硬地板類別（F1–F8）與「只有人能核准」的類別（程式常數，設定檔關不掉） | `src/utils/hard_floor.py`（`classify_hard_floor`、`HUMAN_ONLY_CATEGORIES`） | `AuthPoliciesConfig.evaluate` 最前面（Gate 2、`classify_command`、MCP MRTR、工具廣告都經過它） |
| 照 shell 規則拆句、去掉引號（底線與只看不改共用；ADR-0371） | `src/utils/shell_parse.py`（`shell_statements`、`shell_words`、`substitutions`） | `hard_floor`（F8 與 find）、`readonly_command` |
| 動態 shell 看不看得懂、每一種平常寫法（放寬用，看不懂就停；和底線的拆句器刻意分開；ADR-0375） | `src/utils/dynamic_shell.py`（`plain_forms`、四個上限）；哪些程式會把參數或輸入再當指令跑 `hard_floor.PROGRAM_STARTERS` | `models/safety._human_only_shell`（拿底線與黑名單判每一種） |
| YOLO 的串接等不等於一句一句分開下、每一句單獨下的平常寫法（看不懂就停；ADR-0379） | `src/utils/dynamic_shell.py`（`chain_forms`、`MAX_CHAIN_FORMS`；讀法和上一列共用，`\|` 後面能放的程式看 `readonly_command` 與同檔的名單） | `models/safety` 的 YOLO 那一格（`_clean`：拿底線與黑名單判每一種，放行時帶原因 `yolo_chains`）、`PermissionService.classify_command` 看那個原因（不升級） |
| `HUMAN_ONLY` 無人在場的錯誤 | `approval_flow.human_only_unavailable_error` | `ToolExecutor`、`tools/terminal`（離開許可審過之後才變成只有人能核准，ADR-0374） |
| 三種模式名稱與舊值讀取對照 | `src/utils/auth_mode.py`（`AuthMode`、`AUTH_MODE_READ_MAP`、`normalize_auth_mode`） | 儲存層讀取、ToolLayer、`ui_sessions`、`debug`、`heartbeat`、MCP MRTR；前端型別來自 openapi |
| 無痕一律 Manual | `auth_mode.enforce_incognito_manual` | ToolLayer（所有模式來源之後最後套一次）、`subagent_tools._run_subagent`（子代理執行 ctx） |
| 無痕碰不到的檔案範圍（舊對話庫，讀寫都擋；ADR-0274） | `auth_mode.INCOGNITO_HIDDEN_VAULTS`、`auth_mode.incognito_hides_vault` | ToolLayer 改列 `file_verbs.file_verb_schema` 投影的版本；`file_verbs._scope_error`（九個動詞入口）與 Proxy `vault_tools` 橋（含舊 shim）拒絕 |
| 子代理寫不到的檔案範圍（個人空間、舊對話庫，只擋寫；ADR-0309 再修訂） | `presence.SUBAGENT_UNWRITABLE_VAULTS`、`presence.is_subagent_run`、`presence.subagent_cannot_write` | ToolLayer 改列 `file_verbs.file_verb_schema` 投影的版本（寫入動詞只剩 project）；`file_verbs._scope_error`（寫入動詞）與 Proxy `vault_tools` 橋（讀以外的動作）拒絕，句子在 `vault_tools.subagent_scope_error` |
| 誰能把對話存成 Auto／YOLO | `auth_mode.authorize_auth_mode`，只由 `ui_sessions._authorized_changes`（對話存檔）呼叫 | 對話存檔；MonitorLayer 不再判斷 |
| 三模式決策表（含 Auto 的 `REVIEW` 與動態 shell `HUMAN_ONLY`；執行器裡看得懂的動態 shell 是 `REVIEW`，ADR-0375，照離開許可跑的那一條也是，ADR-0374） | `AuthPoliciesConfig._evaluate_rules`（`models/safety.py`）；動態 shell 偵測與分類 `command_safety.dynamic_shell_kind`（ADR-0355 決定 9） | Gate 1、Gate 2、`classify_command`、MCP MRTR |
| C 段放寬的共同條件（執行器裡、可放寬的一輪、Auto／YOLO、不是子代理、開關開著；ADR-0371） | `models/safety.attended_executor_relaxation`；這一輪可不可以放寬 `presence.relaxable_turn`（政策 environment 鍵 `RELAXABLE_TURN`）；是不是網頁的那一輪 `parent_turn.on_web_stream`（C4 的 `card_waits_for_owner` 也用它）；呼叫端能帶的鍵 `permission_service.RELAXATION_KEYS` | Gate 2（`tool_executor`）、`classify_command`（終端只傳這一輪、照不照離開許可與各自的開關）；離開許可只算在動態 shell 那一項（`or_permit`，ADR-0374） |
| 只看不改的指令（程式名單、逐指令的參數名單、長度與句數上限；ADR-0371） | `src/utils/readonly_command.py`（`is_readonly_command`、`SKILL_FOLDERS`：政策 environment 的鍵，開著的技能的資料夾也算，ADR-0394；`READONLY_PROGRAMS`、`MAX_READONLY_COMMAND_CHARS`、`MAX_READONLY_STATEMENTS`、`SOURCE_KINDS`、`READONLY_COMMAND_REASON`） | `models/safety._readonly_command`（Auto 不送審）、`PermissionService.classify_command` 看它放行的原因（YOLO 的串接不升級）；統計碼 `review_codes.AUTO_ALLOW_CODES` |
| 只看不改指令免審開著沒（`relaxations.readonly_commands`；ADR-0371） | `autonomy_service.relaxations().readonly_commands`（規則見上面「放寬類的開關」，ADR-0370） | `tool_executor`、`tools/terminal`、ToolLayer 的 `<approval_context>` |
| 看得懂的動態 shell 改交審查員開著沒（`relaxations.dynamic_shell_review`；ADR-0375） | `autonomy_service.relaxations().dynamic_shell_review`（規則見上面「放寬類的開關」，ADR-0370） | `tool_executor`、`tools/terminal` |
| YOLO 的串接直接跑開著沒（`relaxations.yolo_chains`；ADR-0379） | `autonomy_service.relaxations().yolo_chains`（規則見上面「放寬類的開關」，ADR-0370） | `tools/terminal`（只有終端會把串接升級）、ToolLayer 的 `<approval_context>`（層級是 `landlock` 時照舊勸它拆開） |
| 專案頁可不可以建新資料夾（`relaxations.new_project_folder`；ADR-0395） | `autonomy_service.relaxations().new_project_folder`（規則見上面「放寬類的開關」，ADR-0370） | `services/project_creation.py`（按下去與 `GET /ui/settings/workspace` 的 `new_folder` 用同一段） |
| 靈魂讀到的「哪些串接直接跑、其他怎麼拆」（ADR-0379） | `prompt_blocks.YOLO_CHAIN_RULE` | `build_approval_context`、`tools/terminal` 被擋時的建議 |
| 有沒有人在場 | `src/utils/presence.py`（`is_human_present`，只看伺服器設的 `heartbeat_run`／`subagent_run`／`dispatch_run`） | ToolExecutor、ToolLayer、MCP 互動出口 |
| 使用者原意（審查員的資料） | `src/utils/user_intent.py`（`UserIntent`） | MonitorLayer、心跳、UI 重跑、子代理 → 審查員 |
| 使用者原意（新標準，範圍較大；ADR-0356） | `src/utils/user_intent.py` `chat_intent_attended`（`AttendedIntent`、`ATTENDED_MAX_MESSAGES`、`ATTENDED_TOTAL_CHARS`）；存下的一則話寫成什麼字 `said_in`（只看 `role` 與 `content`）；只在 `sent_messages_db.record_turn` 算，放在 `SentState.intent`，不看請求帶來的訊息（ADR-0357） | `admit_ui_stream` → dispatcher → `attended_review` |
| Auto 審查員能不能用新標準（ADR-0356） | `src/services/attended_review.py` `attended_context_for`；提示 `auto_reviewer.SYSTEM_PROMPT_ATTENDED`、沙盒暫存名稱 `ATTENDED_ALLOWED_NAMES` | `ToolExecutor._run_auto_review` |
| 這一輪進行中人又說了幾次話（ADR-0356） | `src/services/stream_buffer_service.py` `StreamEntry.human_inputs`（`note_human_input`、`human_inputs`；不在進行中回 None） | 插話端點、`ask_user` 回答、`pending_request`、拒絕核准卡（`approval_flow.note_human_rejection`） → `attended_review`、`auto_reviewer` |
| 一則存下的訊息算不算某個人說的（ADR-0357） | 判斷 `src/utils/owner_message.py`（`latest_usable`、`in_current_scope`、`content_fingerprint`、ctx 鍵 `SENT_STATE_KEY`）；紀錄表 `human_sent_messages` 與存取 `src/utils/sent_messages_db.py`（只由 `async_db.admit_ui_stream` 寫、還原失效清） | `dispatcher` → `attended_review` |
| 在使用者電腦上跑的指令看不看得懂（ADR-0353） | `src/utils/local_command.py` `read_local_command`（允許的字、程式的位置、`READS_AGAIN`、輸入內容）；動作與工具名稱 `src/utils/isolation_policy.py` `LOCAL_EXECUTE_ACTION`、`LOCAL_TERMINAL_TOOL` | `models/safety.py` `_evaluate_local`；PR 6 起小幫手有同一份 |
| 審查本機指令看得到的人話與標準（ADR-0353） | `src/services/local_review.py` `local_review_for`；`SentState.unbroken`、`missing_earlier` 由 `sent_messages_db` 在開始一輪時算；提示 `auto_reviewer.SYSTEM_PROMPT_LOCAL` | `ToolExecutor._run_auto_review` |
| 在使用者電腦上跑程式：誰能用（ADR-0353 PR 6a） | `src/utils/local_bridge_gate.py` `local_run_availability`（純函式，列工具與執行共用）；這一輪的起點 `LocalTurn`（`LOCAL_TURN_KEY`）只由 `routers/proxy.py` 呼叫 `local_execution.begin_local_turn` 寫；哪一版小幫手 `models/local_bridge.py` `helper_runs_commands` | `middleware/layers/tool.py`、`services/local_execution.py` |
| 在使用者電腦上跑程式：核對、誰決定的、開始前最後一次確認（ADR-0353 PR 6a） | `src/services/local_execution.py` `prepare_local_call`、`LocalCall`、`StartCheck` | `ToolExecutor`、`tools/builtin/local_terminal.py` |
| 在使用者電腦上開過的程式、停止、輸出（ADR-0353 PR 6a） | `src/services/local_runs.py` `LocalRuns`（只在記憶體） | `tools/builtin/local_terminal.py` |
| 嚴格查配對的人的帳號（ADR-0353 PR 6a；讀不到就是不能跑） | `src/services/paired_account.py` `paired_account_now`；寬鬆的 `read_paired_account` 只准 poll 用 | `services/local_execution.py` |
| 這一輪人的回答（拒絕過、沒人按；ADR-0353 PR 6a） | `src/services/stream_buffer_service.py` `TurnAnswers`；「人說了不」只經 `services/human_voice.py` `human_refused` | `models/safety.py` `_evaluate_local` |
| 建新的專案資料夾並登記（ADR-0395） | `services/project_creation.py`：`check`（能不能建：不建任何東西）、`create`（登記鎖裡再看一次、建、清 HOME、登記，失敗收回空的）、`state`（給畫面的原因）；給之後別的入口共用。名稱用 `isolation_policy.is_skill_segment`，寫得進去與刪空資料夾用 `ResourceManager.can_write_dir`、`remove_empty_dir`，寫入用 `project_workspaces.write_project`，回應模型在 `models/projects.py` | `routers/project_creation.py`、`ui_sessions`（`GET /ui/settings/workspace`） |
| 專案世代（換資料夾、刪掉重建、還原就換；ADR-0357） | `projects.scope_token`、`scope_root`，`sent_messages_db.scope_for_write`（寫專案）、`prepare_tables`（啟動補）、`scope_of_session`（讀現在的） | `project_workspaces.write_project`、`init_db_async`、`SessionService.project_scope_now` |
| 先後順序的共用序號（ADR-0357） | 表 `review_seq`（一列），`sent_messages_db.next_seq` | 送出紀錄、授權清單的建立與撤銷 |
| 專案的授權清單（ADR-0357） | 表 `project_review_grants` 與存取 `src/utils/review_grants_db.py`（撤銷不刪列；上限 `MAX_REVIEW_GRANTS_PER_PROJECT`）；讀寫只走 `SessionService`（`_grants_db` 會看還原標記）；哪些能當依據、給審查員的內容 `src/utils/grant_evidence.py`；判決格式與解析 `src/utils/attended_verdict.py`；「自己的字」`src/utils/own_words.py`；代理人引用較早的話：比對與上限 `src/utils/owner_citation.py`、這一輪引用了哪幾則在 `StreamEntry.citations`、找得到哪幾則 `SentState.earlier`（開始那一輪時算）＋`grant_evidence.citable`（每次現讀）；主人開了口、對話裡卻沒有紀錄時的記號 `src/services/human_voice.py`（列出三種入口與不算開口的） | `routers/review_grants.py`（看與刪）、`services/review_grants.py`（審查員讀、記下、取消）、`services/owner_citation.py`（引用）、`ui_sessions`（換資料夾、刪專案）、`async_db`（清除個人資料、還原）、`gdpr_export_service`（匯出） |
| 對話資料庫裡的觸發器名單（ADR-0357） | `sent_messages_db.KNOWN_TRIGGERS`；新增觸發器要登記並在 `forget_all` 重建，不然每次還原都失敗；檢視表、虛擬表也不行（`test_sent_messages_security` 掃描） | `invalidate_restored_sessions` |
| 還原標記的檔名（雙端） | Proxy `async_db.get_restore_pending_path`；腳本 `manage_backup.RESTORE_PENDING_FILENAME`（測試核對一致） | 網頁還原、命令列還原、啟動補做失效、`project_scope_now` |
| 系統寫進對話的 user 訊息標記（雙端） | 後端 `src/utils/user_intent.py` 的 `SYSTEM_SPEAKER`＋前端 `lib/chat/messageNavigation.ts`（同名常數），跨端測試 `test_system_speaker_contract.py`（也核對心跳寫入端）；心跳初始提示的開頭字串 `HEARTBEAT_INIT_PREFIX`＋前端 `lib/system_graft.ts` 的 `HEARTBEAT_PROMPT_PREFIX`，同一支測試核對（ADR-0393） | 心跳 nudge 寫入（`routers/heartbeat.py`）、審查員原意過濾、前端訊息導覽列 |
| Auto 審查員（輸入格式、判決解析、P7 計數） | `services/auto_reviewer.py`；設定 `AutoReviewConfig`（`autonomy.json` 的 `auto_review`）；P7 的格（ADR-0354）：`BreakerCell`、`BreakerScope`、沒人在場那張表 `ReviewBreaker`（唯一一份是模組層級的 `unattended_breakers`；`AutoReviewer` 不持有計數），取格 `breaker_cell_for`，算哪一種 `utils/presence.breaker_kind`、`attended_turn` | ToolExecutor、互審 `policy_command_gate`（`CommandReviewer.human_approved`）、`subagent_tools._mark_subagent_run`、聊天端點 `_apply_chat_request_context` |
| Manual 下不跳卡的內部記帳（ADR-0354） | `models/safety.py` `MANUAL_NO_CARD_ACTIONS`、`_manual_own_task_list`；參數判斷 `utils/task_list_bookkeeping.own_task_list_bookkeeping`（和 `MissionManager._resolve_target_agent_id` 一致，測試釘住） | `tool_executor._own_task_list`（environment 的 `own_task_list`、`attended_turn`） |
| 審查員核准的可信欄位 | `tools/execution_context.py` 的 `_approved_by`＝`APPROVED_BY_AUTO_REVIEWER` | ToolExecutor → terminal（只滿足 `REVIEW`） |
| 心跳 `security_level` → 模式 | `utils/auth_mode.mode_for_level` | `/awaken`、`/retrigger`、排程表（`schedule_book`）；前端 `heartbeat_mode.ts` 只做顯示對照 |
| 排程到點時是不是在家對話跑 | `routers/heartbeat._wants_home` | `/awaken`；前端 `heartbeat_mode.ts` 的 `wakesAtHome()` 只做顯示對照 |
| IDE「由人核准」標記格式 | Proxy `utils/ide_human_approval.py`（產生）＋ `ToukaIDE/src/mcp/humanApproval.ts`（驗證），兩邊共用測試向量 | `call_ide_tool`、IDE MCP server |

## 模型溝通層第 3b 段（2026-10-13，ADR-0248）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 串流逾時（首事件 120 秒／閒置 60 秒推測值／整輪 1,800 秒）、逾時文字、位元組層的「還活著」計時 | `handlers/adapters/stream_timeout.py`（`RoundClock`、`FIRST_EVENT_TIMEOUT_S`／`IDLE_TIMEOUT_S`／`ROUND_TIMEOUT_S`、`liveness_event_hooks()`） | 四家 adapter 的串流路徑；`main.py` 主迴圈 Anthropic client 與 Responses client 的 httpx2 hook；`retry.on_timeout` |
| 一輪的帳與花費上限（ADR-0372） | `services/turn_spend.py`（`TurnSpend`、`turn_spend`、`bind_turn_spend`、`book_side_call`）；上限 `autonomy.json` 的 `turn_cap`（`AutonomyService.turn_cap_usd`） | 記帳點只有 `react_core._RunUsage` 與 `completion`（AST 守衛）；`dispatchers/group.py`、`subagent_tools`、`routers/heartbeat.py` 只決定共用或重開 |
| SSE 解析與串流彙整（Chat chunk、Gemini 規則見 ADR-0248 決策 5） | `handlers/adapters/sse_stream.py`（`sse_data`、`ChatStreamAggregator`、`GeminiStreamAggregator`、`StreamShapeError`） | `openai_adapter`、`gemini_adapter` |
| 哪些錯誤可以重試、哪些算忙線、額度代碼、retry-after 解析（ADR-0373） | `handlers/adapters/retry.py`（`RETRYABLE_STATUS`、`MAX_RETRY_AFTER_S`、`retry_after_s`〔廠商原值〕、`on_status`、`on_timeout`、`_QUOTA_CODES`；忙線等多久 `patient_wait`、`BUSY_RETRIES`、`MAX_BUSY_WAIT_S`、`MAX_TURN_WAIT_S`） | 四家 adapter 標記；重送只在 `react_core._send_step`（`MAX_SEND_ATTEMPTS`、`RETRY_BACKOFF_S`、`_retry_sleep`）；累計等待 `TurnSpend.waited_s`；誰能久等、自動接續 `react_core._web_turn`、`_long_turn` |
| 寫到輸出上限自動接著寫（ADR-0373） | `react_core`（`MAX_CONTINUATIONS`、`_may_continue`、`_continue_after_cut`）；接上的話 `adapters/base.CONTINUE_WRITING_NOTE` | 四家 `append_continuation` |
| 下游 finish_reason 對照與拒答／安全過濾提示 | `react_core._FINISH_REASONS`、`_REFUSAL_NOTICE`、`_SAFETY_NOTICE`（停止原因來自各 adapter 的 `stop_reason`） | 主迴圈終端 chunk |
| 沒跑完那一輪的用量估算 | `handlers/adapters/usage.py`（`estimate_partial_usage`、`PartialUsage`）；`ProviderAdapter.partial_usage` | `react_core`（取消、RoundError、重試放棄的那次）；`complete_once` 不用 |
| 已知相容廠商（才串流、才送 `include_usage`） | `services/models/model_rules.py` `COMPAT_STREAM_PROVIDERS`（看 route 的 provider） | `openai_adapter` |
| Responses 路由判定與目的地 | `route_family.resolve_model_route` 的 `responses` 種類；`config.OPENAI_RESPONSES_BASE_URL`（字串常數）；是不是官方網址只問 `registry.is_official_openai`（設了中轉站就走 Chat） | `factory`（`handle_responses_request`）、`complete_once`；同一個判斷也用在下架提醒與金鑰探測 |
| OpenAI 相容廠商的對話網址與模型清單網址 | `registry.chat_completions_url`、`registry.models_list_url`（OpenAI 的模型清單、金鑰測試、健康檢查都問設定的網址） | `route_family`、`routers/models.py`、`services/models/fetcher.py` |
| openai SDK 會讀的請求相關環境變數 | `config.py` `OPENAI_SDK_ENV_OVERRIDES`＋`strip_openai_sdk_env_overrides()`；SDK logger 層級 `pin_sdk_loggers()` | config 載入、`setup_logging`、每次建構 openai client 前 |
| Anthropic 形狀請求轉 OpenAI（含 tool_use／tool_result、list system，KF-9） | `services/dispatchers/utils.py` `convert_to_openai` | `factory` 的非 Claude 路由 |

## 模型溝通層第 3a 段（2026-10-12，ADR-0247）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 每模型送出規則（家族／版本樣式；取代第 0 段的 `claude_model_rules`；不拿來過濾模型發現，禁令 39） | `services/models/model_rules.py`（`rules_for`／`claude_rules`；Claude 非串流上限 `CLAUDE_NONSTREAMING_MAX_TOKENS`，3b 起只在主迴圈不串流送出時套用（`claude_nonstream_cap`）；context window 仍是 `context_window_registry`） | 只准 `claude_adapter`（`allows_forced_tool_choice`；ADR-0271 起思考參數經 `claude_thinking_plan`、輸出上限經 `claude_send_max_tokens`，原本是 `normalize_thinking`）、`openai_to_claude`（`-thinking`、`claude_send_max_tokens`）匯入（AST 匯入圖測試）；3b 加 `openai_adapter`、`gemini_adapter`、`responses_adapter`、`route_family`（`uses_responses_api`）；4a 起 `mid_conversation_system` 由 `claude_adapter.append_interjection` 讀取（讀取者清單見 `test_model_rules.py` 的 `_RULES_IMPORTERS`） |
| Claude API 目的地（固定常數，刻意不做成 Settings 欄位，不讀 `ANTHROPIC_BASE_URL`）；SDK 會讀的請求相關環境變數 | `config.py` `ANTHROPIC_API_BASE_URL`；`ANTHROPIC_SDK_ENV_OVERRIDES`＋`strip_anthropic_sdk_env_overrides()`（載入時與三個 SDK 建構點清除） | `main.py` 主迴圈 client、`complete_once`、`models/fetcher` 模型發現、`routers/models` 健康檢查、工具評測腳本與人工 probe；禁令 22 AST 守衛要求每個 SDK 建構點明寫 |

## 模型溝通層第 1b 段（2026-10-12，ADR-0244）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 一次性模型呼叫（單次、不帶工具、記帳、成本上限、結構化非成功） | `services/completion.py` `complete_once`（`Completer` Protocol、`CompletionResult`） | `dialogue_summarizer`、`review_loop.build_critic_completer`、`creation/model_judge`（main 注入） |
| 用量正規化四欄（未快取輸入／快取讀／快取寫／輸出） | `handlers/adapters/usage.py` `normalized_usage`／`split_included_cache` | 三家 adapter 的 `extract_usage` → `react_core` 每輪入帳、`complete_once`、`telemetry` |
| 模型名→路由＋連線資訊 | `services/dispatchers/route_family.py` `resolve_model_route`（純函式） | `dispatchers/factory.get_stream_generator`、`complete_once` |

## 模型溝通層第 0 段（2026-10-11，ADR-0241）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 不送給廠商的取樣參數名稱 | `handlers/adapters/sampling.py` `SAMPLING_PARAM_NAMES` | OpenAI 相容 adapter、跨 adapter 契約測試 |
| 模型會被送到哪一家 | `services/dispatchers/route_family.py`（`route_family`／`native_family`） | factory 兩個判斷式、`proxy_service` 同家備援 |
| 自動測試能連哪裡 | `tests/network_guard.py` | `tests/conftest.py`、`tests/smoke/lib/sandbox_env.py` |
| 備份鎖持有到備份結束 | `system_backup.run_backup_job` | 手動、匯入前、重置前、排程備份 |
| 取消時殺行程樹並有界回收 | `process_registry.reap_cancelled_process` | terminal、互審蒐證 |
| 沒設主要模型 | `errors.json.example` `AGENT_BRAIN_NOT_SET`（1215／409）→ `sync_errors.py` | `SoulLayer`、ToukaChat `useAgentBrainNotice` |
| 心跳因每日配額或花費上限沒跑（ADR-0323） | `errors.json.example` `AUTONOMY_LIMIT_REACHED`（1121／429）→ `sync_errors.py`；檢查 `routers/heartbeat._autonomy_limit`（入口與每個脈衝前共用） | `/awaken`、背景迴圈 |

## 任務／對話保存結果（可靠性 R2，2026-09-21）

| 責任 | 唯一來源 | 消費／驗證 |
|---|---|---|
| SaveResult／snapshot／SSE模型 | Proxy `models/session_persistence.py` | shared OpenAPI merge→api.ts→types.ts alias |
| strict row／revision／conditional commit | Proxy `utils/async_db.py` | SQLite原子CAS、owner／absence／generation、owned故障注入 |
| 固定ID assistant保存 | Proxy `utils/history_manager.py` | 明示UI producer，非legacy保證 |
| terminal／stream fence | Proxy `services/stream_buffer_service.py` | UI dispatcher、state／resume／stop |
| UTF-8／終態解碼 | Chat `lib/connections.ts` | live與cursor resume共用 |
| 同scope/session writer | Chat `SessionListProvider.tsx` | 純轉換、保留草稿、核對／僅重試保存（比失敗那次的底，ADR-0313）／改用存檔內容 |
| 任務保存失敗 | Memory `mission_manager.py` | Proxy `mission_tools.py`安全錯誤映射 |

原session owner授權來源不變；14欄DB revision readset不等於前端可寫欄位集合。
詳 [ADR-0231](adr/0231-session-persistence-outcomes-and-revisions.md)。


## Heartbeat 交易、錯誤與安全來源（2026-09-16）

| 責任 | 唯一來源 | 消費／驗證 |
| --- | --- | --- |
| HB排程／持久模型 | `ToukaHeartbeat/models.py` | HB驗證；sync_heartbeat_models生成Proxy投影；OpenAPI→Chat |
| 排程的星期幾（0＝週一，空的＝每天） | `ToukaHeartbeat/models.py` 的 `HeartbeatSchedule.weekdays` | `schedule_service._plan_schedule`；`/status` 的 `knows_weekdays` 從模型推出，bridge 的 `_require_weekdays` 看它；前端 `WeekdayPicker.tsx`、`ScheduleForm.tsx` |
| 設定原bytes／原子提交 | `ToukaHeartbeat/storage_service.py` | owned fault injection／舊原件保留 |
| revision／jobs協調 | `ToukaHeartbeat/schedule_service.py` | 同一transaction lock、precise job snapshot／補償 |
| token解析 | `ToukaHeartbeat/token_provider.py` | 管理／trigger／client共用；不宣稱遠端ready |
| 真人排程權限與上游 | `ToukaProxy/src/services/heartbeat_schedule_bridge.py` | human route／old-new owner／If-Match CAS；系統清理 `delete_for_agent`（刪、建靈魂時用，ADR-0326） |
| 出貨錯誤定義 | `ToukaProxy/config/errors.json.example` | sync_errors 生成 HB、Chat 與 Proxy 的 `src/core/error_definitions.json`（不讀設定資料夾的範本，ADR-0140）；Proxy 既有 registry 缺項 in-memory 補齊 |
| 安全設定來源驗證 | Guard32的required examples＋fallback | 不讀取私有現場設定 |
| 出貨技能MCP宣告 | Guard37的SHIPPED_MCP_DECLARATIONS | required hub example；不glob未列宣告 |
| 前端 CI | `.github/workflows/native-tool-contracts.yml` 的 `frontend` job；最後一步從 repo 根目錄跑 ESLint 棘輪 Guard #35（ADR-0278） | 每次 PR／push 都跑，不做影響判斷；`tests/lint/test_ci_pr_checks.py` 釘住 Guard #35 那一步 |
| 完整後端測試 CI（ADR-0360） | 同一個 workflow 的 `pytest` job 分 4 份同時跑（`--shard i/4`）；哪個檔歸哪一份只由 `scripts/pytest_shard_plugin.py` 的 `shard_of` 決定；必過檢查 `contracts` 只判定 `lint` 與 `pytest` 都是 success | 每次 PR／push；份數在 workflow 與 `tests/lint/test_ci_pr_checks.py` 的 `SHARDS`，要一起改 |
| 測試覆蓋率的範圍（ADR-0360 決定 7） | `pyproject.toml` 的 `[tool.coverage]`（和 `lint_ratchet.PRODUCT_SOURCE_ROOTS` 相同，測試釘住）；量與報告在 `scripts/measure_coverage.py` | 只在本機跑，不擋、CI 不跑 |
| Auto 審查員的測試替身（ADR-0360 決定 8） | `tests/support/review.py` | 審查員的單元測試；假模型的參數取自 `complete_once` |
| 後端 pyflakes CI（ADR-0254） | 同一個 workflow 的 `lint` job：鎖定版 `ruff check --no-cache --config ruff.toml --select F ToukaProxy/src ToukaMemory/src ToukaHeartbeat ToukaDispatch ToukaLocal`（挑檔參數和完整 ruff 共用 `lint_ratchet.RUFF_CHECK_ARGS`，ADR-0278 §8） | 每次 PR／push；`tests/lint/test_ci_pr_checks.py` 釘住 |
| 完整 ruff 只減不增（ADR-0278） | `scripts/lint_ratchet.py` 收集與重拍；基準 `tests/lint/ruff_baseline.json`；`tests/lint/test_ruff_ratchet.py` 要求每條規則數量完全相等 | 在 `pytest` job 裡執行；改善後同一個 PR 重拍基準。git 會收的 Python 檔 ruff 都要看得到，由 `tests/lint/test_ruff_sees_every_file.py` 比對（§8，也涵蓋 Guard #44） |
| 型別檢查只減不增（ADR-0278 §7） | pyrefly，範圍與設定在 `pyproject.toml` 的 `[tool.pyrefly]`（平台固定 linux）；`scripts/lint_ratchet.py pyrefly` 收集與重拍；基準 `tests/lint/pyrefly_baseline.json`；`tests/lint/test_pyrefly_ratchet.py` 要求每種錯誤數量完全相等 | 在 `pytest` job 裡執行；改善或升級 pyrefly 後同一個 PR 重拍基準 |
| 未用定義不得增加（ADR-0298） | vulture，參數在 `scripts/lint_ratchet.py`；基準 `tests/lint/vulture_baseline.json`；`tests/lint/test_vulture_ratchet.py` | 在 `pytest` job 裡執行；只有多出來才紅，少了不紅（和 ruff、pyrefly 的完全相等不同）；基準變長要在 PR 說明逐項列出 |
| 函式複雜度只減不增（ADR-0331） | ruff C901，上限與參數在 `scripts/lint_ratchet.py`（`MAX_COMPLEXITY`、`COMPLEXITY_ARGS`）；基準 `tests/lint/complexity_baseline.json`；`tests/lint/test_complexity_ratchet.py` | 在 `pytest` job 裡執行；兩個方向都紅：變多要拆，變少、改名或搬檔要重拍 |
| 合約同名手寫型別（ADR-0298） | `ToukaChat/scripts/guard_frontend.ts`（Guard #2）與 `ToukaChat/scripts/lib/contract_type_guard_logic.ts`；基準 `ToukaChat/scripts/contract_type_baseline.json` | 在 `frontend` job 的 `guard:api` 執行；要完全相等，重拍用 `npm run guard:api -- --update` |
| ToukaIDE CI（ADR-0254） | 同一個 workflow 的 `toukaide` job（Node 24.22.3、npm 11.19.1）：`install:controlled`、`test`、`typecheck`、`compile` 依序 | 每次 PR／push；`package` 只在本機；`tests/lint/test_ci_pr_checks.py` 釘住 |

詳 [ADR-0230](adr/0230-heartbeat-transaction-and-credential-contracts.md)。

## 代理人撰寫指令的政策與執行邊界（2026-10-09）

| 責任 | 唯一來源 | 使用者 |
|---|---|---|
| 指令 → ALLOW／CONFIRM／REVIEW／HUMAN_ONLY／DENY（含 C5 串接字元升級；2c 起含底線與 Auto 審查員，ADR-0246；執行器裡、可放寬的一輪，整條只看不改的串接不升級，ADR-0371，和一句一句分開下一樣的也不升級，ADR-0379；Auto 看得懂的動態 shell 是 REVIEW，ADR-0375、0374） | `PermissionService.classify_command`（`relaxation` 只有終端傳） | `execute_command`、互審 `policy_command_gate`（不傳 `relaxation`，照舊） |
| 串接字元偵測（純函式） | `src/utils/command_safety.py` | 同上 |
| 子程序淨化環境（呼叫端 env 亦過同一道過濾） | `EvolutionPathGuard.get_clean_env`／`strip_sensitive_env` | terminal、互審蒐證、演化沙箱 |
| 子程序啟動與新行程群組 | `execution_broker.spawn_exec`／`run_sync`（ADR-0239） | 全部子程序（例外見 `tests/lint/test_security_kernel_ratchet.py`） |
| 連坐殺行程樹 | `process_registry.terminate_process_tree` | terminal、互審蒐證、dispatch supervisor |
| 政策稽核帳本的 resource 欄（終端指令只記程式名稱和長度，其他列只記工具名稱） | `src/utils/audit_resource.py`（`audit_resource_for`；金鑰樣式仍以 `utils/secrets.py` 為準，ADR-0283） | `PolicyAuditService._sync_log_write`（`stats/decisions.csv`） |
| 審查員分類碼、卡的分類（為什麼跳卡、哪一種卡）與結局（ADR-0355） | `src/utils/review_codes.py`（前端對照表 `ToukaChat/src/lib/review_codes.ts` 與 `monitoring/ApprovalStats.tsx` 用產生的型別窮舉） | `approval_stats`（`stats/approval_cards.csv`）、`GET /v1/stats/approvals`、卡片事件 `review_code` |

見 SECURITY.md SP1–SP8、[ADR-0239](adr/0239-authorization-gateway-and-execution-broker.md)、[ADR-0283](adr/0283-policy-ledger-command-summary.md) 與 [ADR-0137 補記](adr/0137-adversarial-review-subsystem.md)。

## 可信工具執行分類（2026-09-16）

`ToukaProxy/src/tools/execution_policy.py` 為純分類／binding 契約；`tools/builtin/__init__.py` 在可信註冊時建立 immutable callable binding。
ToolExecutor 只對同一已解析 handler 使用例外，模型參數不參與分類；Guard45 檢查有限 AST 接線與分類 metadata。
角色 grant 仍沿 `PermissionService.resolve_grants`，風險仍沿 `AuthPoliciesConfig`；本項不建立第二份權限表。見[ADR-0229](adr/0229-trusted-tool-execution-classification.md)。

## 原生工具合約 SSOT（2026-09-15）

| 責任 | 唯一來源 | 執法 |
|---|---|---|
| Memory公開輸入/action | `ToukaMemory/src/memory_server/tools/contracts.py` | schema生成＋public validation |
| 其餘typed原生工具（`PUBLIC_TOOL_CONTRACTS` 除 memory_tools 外） | `ToukaProxy/src/tools/contracts.py` | schema生成＋executor入口 |
| 有合約的舊名工具（照後繼工具共同欄位） | `ToukaProxy/src/tools/contracts.py` 的 `LEGACY_TOOL_CONTRACTS` | executor入口（不產生schema、不算typed；ADR-0228 修訂） |
| trusted runtime kwargs | `ToukaProxy/src/tools/execution_context.py` | 移除模型reserved值、Context注入 |
| native角色grant | PermissionService.resolve_grants／RoleGrants.tools | ToolExecutor執行面，先於PaC/HITL |
| action風險 | `auth_policies.json.example` 的tool_risk | Guard32＋Guard45；記憶的forget、manage_dups、update是safe、不得read_only（ADR-0350、ADR-0401）；使用者的設定檔沒列update時照他的save與manage_dups裡較嚴的（`models/safety.with_builtin_tool_risk`） |
| 有限consumer分類 | `scripts/native_tool_contract_baseline.json` | Guard45 AST-only，非schema第二份拷貝 |

Guard45＋sandbox runtime/provider/backend測試分工及metadata更新界線見[ADR-0228](adr/0228-native-tool-public-input-contracts.md)。

本文件將 Touka 系統中分佈於各模組的「單一事實來源 (SSOT)」進行彙整。這份地圖定義了所有物理檔案、資料庫與邏輯配置的權威來源，旨在消除資料冗餘與狀態不一致。

> **驗證方法 SSOT**：[testing_guide](../guides/testing_guide.md) 明定優先現有 tests／guards／sandbox／mocks；Guard16 必要 member venv 與 Guard22/23 無憑證 audit 暫存保留。

---

## 🌍 基礎資料主權 (Data Sovereignty)

系統所有物理資料皆相對于 `AppDataDir`。

- **Docker 環境基準**: 未明示或僅給相對 `MEMORY_APP_DATA_DIR` 時使用 `/app/data`；顯式絕對覆寫保留原值，供受控 sandbox／部署定址（ADR-0209）。
- **宿主機環境基準**: 由 `.env` 中的 `MEMORY_APP_DATA_DIR` 或 `SANCTUARY_DATA_PATH` 定義 (SSOT)。
- **路徑主權隔離 (Path SSOT)**: 系統實施 **TID251 (Physical Path Ban)** 法律。嚴禁在代碼中寫死絕對路徑。
- **單一存取通道 (Resource Prison)**: 所有物理定址與 I/O 操作必須透過 `ResourceManager` 執行。嚴禁調用 Python 內建 `open()` 或 `os` 模組進行直接操作。
  - **原子寫入 (Atomic Write) ⭐ — ADR-0078**: `ResourceManager.write_file_text`（連帶 `write_json`）採原子寫入——同目錄 `tempfile.mkstemp` → 寫入 + `flush` + `os.fsync` → `os.replace`（同檔系統原子置換）；失敗清暫存並拋出。**一處改、全體 JSON 寫入者受惠**（autonomy_log / token_usage / mission / sessions-JSON / schedules），杜絕寫到一半當機導致檔案損毀。`read_json` 對 `JSONDecodeError` 記**明確 corrupt 告警**（不再靜默歸零）。
  - **資源代理依賴反轉 ⭐ — ADR-0116**: ToukaMemory 以同行程函式庫整合於 ToukaProxy（**整合模式單一部署，獨立 MCP 模式已退役**）。所有 I/O 經 `get_resource_proxy()` 工廠取得 ToukaProxy 的真實 `ResourceManager`（實作 `memory_server.protocols.IResourceProxy` 協定，含完整身分隔離與路徑保護）；取不到即 **fail-loud**，不再有 `_FallbackResourceProxy` 降級代理（其 `get_vault_path→None`／`is_protected_path→False` 等同關閉隔離與保護）。依賴反轉接縫保留以維持解耦（Guard #21 邊界守衛續存，正當性改為「解耦」）。
- **配置主權 (Env SSOT)** ⭐: 全系統環境變數與靜態配置統一收攏於 `ToukaProxy/src/config.py` (後端) 與 `ToukaChat/src/lib/config.ts` (前端)。嚴禁在業務邏輯中調用 `os.environ` 或 `process.env`。後端（含 `ToukaProxy` 與 `ToukaHeartbeat`）支援環境感知（Environment-Aware）的 `.env` 互斥載入機制，整合執行時僅加載根目錄 `.env`，獨立執行時僅加載子專案自身的 `.env`，防止配置污染與越權覆蓋。
  - **`.env` 路徑解析 SSOT（`resolve_env_file_path`）⭐ — ADR-0118（extends ADR-0052／禁令38，2026-07-02）**: 全系統對 `.env` 的讀寫路徑一律經 `src.config.resolve_env_file_path()` 解析（禁裸相對 `".env"`）。優先級：**環境覆寫 `TOUKA_ENV_FILE`（最高）** > 整合模式（根目錄 `.env`）> 獨立模式（子專案 `.env`）自動偵測。`docker-compose.yml` 設 `TOUKA_ENV_FILE=/app/host_root/.env`（**ADR-0151**：`./:/app/host_root` 恆掛 compose 目錄＝`env_file` 載入的同一 .env，與 `WORKSPACE_ROOT` **解耦**；舊制 `/app/workspace/.env` 綁 `WORKSPACE_ROOT`，指向 repo 以外即寫進沒人讀的幽靈 .env）→ 首裝精靈與自動生成的金鑰**跨容器重建持久化**。容器只重開、沒重建時環境還是建立當時的值，`config._use_env_file()` 在 `Settings()` 之前用 `.env` 補空值，並套用以 `.env` 為準的設定（`ENV_FILE_WINS`；廠商金鑰和網址一組，`PROVIDER_KEY_URLS`；ADR-0151 修訂）。`routers/config.py` 寫入後由 `apply_runtime_env()` 同步 `os.environ` ＋ `settings` ＋ 模組級 `src.config` 常數（**免重啟即時生效**）。
- **身分物件化定址 (Identity Anchoring)**: 全系統 Service 層、Router 層與 Resource 層嚴禁使用 `str` ID，必須統一傳遞經認證的 `AgentIdentity` 物件。系統實施「物理路徑監獄」，將代理人強制鎖定在其屬 ID 子目錄中。
- **設定與狀態隔離**: `ToukaProxy/config/` 下的 `.json` 檔案被視為「本地狀態」，不進入 Git 追蹤，具備自癒引導能力。

---

## 🛠️ 配置自癒與引導 (Self-Healing Bootstrap)

系統採用「開箱即用」的自癒機制，確保新環境部署時的穩定性：

1. **自動引導 (Bootstrap)**：啟動時由 `src/core/bootstrap.py` 檢查必需的 `.env` 與 `config/*.json`。若遺失，則從對應的 `.example` 範本恢復（真正在用的 `.env` 已存在時，不在根目錄另外複製一份）。設定範本 hydration 的唯一入口為 `hydrate_config_examples(source_dir, target_dir)`；production 可同目錄恢復，測試必須從 tracked source 補到 session temp target，且只補缺、不覆寫（ADR-0209）。
2. **引導隔離區 (Whitelist)**：環境變數與進程操縱權限僅限於「引導者 (Bootstrappers)」白名單檔案。
3. **範本一致性**：開發者在新增設定項時，必須同步更新 `.example` 以作為 SSOT 恢復基準。
4. **安全保護**：自癒機制**絕對不會**覆蓋已存在的本地檔案，保護使用者的私人配置。

---

## 🚑 狀態恢復指南 (State Recovery Guide)

當發生系統異常或「幽靈 Agent」現象（UI 顯示但實體不存在）時，請遵循以下恢復流程：

### 1. 數據糾偏與 ID 歸一化 (Data Normalization & ID Unification) ⭐
- **原則**：系統實施 ID 簡潔化，全面移除 `ToukaSoul` 前綴。正式 ID 必須與物理目錄名（`soul/`）強一致。
- **糾偏**：當發生 ID 不一致（如 UI 仍使用舊版前綴）時，由 `AgentService.identify_agent` 進行單向映射糾偏，並在 API 回傳時強制轉換為正式 ID。
- **症狀**：側邊欄顯示 Agent 但點擊無反應，或是出現重複的 Agent。
- **恢復**：手動檢查 `config/models.json`，將帶有前綴的 `id` 改為簡潔版（如 `ToukaSoulAlice` -> `Alice`）。

### 2. 重置為預設配置 (Factory Reset)
- **需求**：設定檔損壞或想重新開始。
- **操作**：
    1. 備援並刪除 `config/` 下目標的 `.json` 檔案。
    2. 重啟 `ToukaProxy`。
    3. 系統將自動從 `.example` 重新生成純淨的初始設定。

---

## 🗺️ 物理資料存儲對照表 (Physical Layer)

| 功能模組 | SSOT 物理位址 (容器內) | 資料型態 | 權威說明 |
| :--- | :--- | :--- | :--- |
| **全域配置** | `/app/.env` | `${PROJECT_ROOT}/.env` | 環境變數優先於這個檔；例外是空的環境變數，以及有設 `TOUKA_ENV_FILE` 時的金鑰與嵌入模型（以檔案為準，ADR-0151 修訂）。實際讀寫路徑由 `src.config.resolve_env_file_path()` 解析（見 Env SSOT），可經 **`TOUKA_ENV_FILE`** 覆寫（Docker 下＝`/app/host_root/.env`，ADR-0151 錨 compose 目錄／與 WORKSPACE_ROOT 解耦）。 |
| **自定義模型 (L2)** | `/app/data/custom/{id}` | `${SANCTUARY_DATA_PATH}/custom/{id}` | 包含 `config.json` 與 `system_prompt.md`。ID 為名稱轉換後的 Slug。 |
| **靈魂定義 (L1)** | `/app/data/soul/{id}` | `${SANCTUARY_DATA_PATH}/soul/{id}` | 包含 `soul.md` 與性格設定 |
| **原生模型 (L0)** | `/app/config/models.json` | `${PROJECT_ROOT}/ToukaProxy/config/models.json` | 靜態註冊的原生 LLM 清單 |
| **對話會話** | `/app/data/ui_sessions.db` | `${SANCTUARY_DATA_PATH}/ui_sessions.db" | SQLite 資料庫 |
| **統計與日誌** | `/app/data/stats/{id}/` | `${SANCTUARY_DATA_PATH}/stats/{id}/` | **分級統計 SSOT**: 依 Agent ID 強制隔離。 |
| **系統日誌** | `/app/data/logs/{id}/` | `${SANCTUARY_DATA_PATH}/logs/{id}/` | **分級日誌 SSOT**: 依 Agent ID 強制隔離。 |
| **舊對話存儲庫**| `/app/data/legacy/{id}/legacy_history.db` | `${SANCTUARY_DATA_PATH}/legacy/{id}/legacy_history.db` | **Legacy SSOT**: 搬遷後舊對話高效檢索的神經中樞。訊息 `timestamp` 一律毫秒：寫入經 `memory_server.utils.legacy_time.to_epoch_ms`（秒、數字字串、帶時區 ISO 都換算），修正前寫入的秒列在查詢與排序時才換算、不改既有列（ADR-0258）。系統歸檔（滑動視窗、切分存入、手動同步）只經 `archive_payload` 直接寫這個庫，訊息只新增不覆寫；剪裁、換家、切分存整則（圖片、步驟等在 `metadata`，有記號 `archived_whole`）；表 `processed_files` 記手動同步已處理的（檔名, 內容雜湊）（ADR-0264）。 |
| **使用者頭像 (Avatars)** | `/app/data/avatars/{user_id}.{ext}` | `${SANCTUARY_DATA_PATH}/avatars/{user_id}.{ext}` | **Avatar SSOT**（ADR-0106）：頭像上傳檔，單檔/人、由 `avatar_service` 經 `ResourceManager.get_avatars_dir()` 定址、magic-byte 驗證（jpeg/png/webp、禁 SVG）、`is_relative_to` 防穿越。**已納入 `manage_backup.py` SANCTUARY_FOLDERS**。`users.json.avatar_url` 存服務路徑 `/v1/users/{id}/avatar?v=`（破快取）或舊外部 URL。公開 `GET` 服務（`<img>` 顯示內容）。 |
| **系統配置** | `${TOUKA_CONFIG_DIR}` | `${PROJECT_ROOT}/ToukaProxy/config` | **設定 SSOT**: 支援環境變數動態覆寫。 |
| **MCP OAuth 非秘密 Profile** | `${TOUKA_CONFIG_DIR}/mcp_oauth_profiles.json` | `JSON → OAuthProfile` | **OAuth Profile SSOT（ADR-0206）**：保存 immutable generation、callback binding、trusted public origin、CIMD/DCR issuer allowlist、exact private-network exception、scope policy 與 enabled；不含 credential。只有 verified human admin 可修改，per-profile AsyncFileLock＋SQLite updating fence 使 mutation 與 credential egress 互斥。 |
| **MCP OAuth Credential State** | `${TOUKA_CONFIG_DIR}/mcp_oauth.sqlite3`（含 WAL/SHM） | `SQLite + AES-256-GCM envelope` | **OAuth Runtime SSOT（ADR-0206）**：stable slot／active grant pointer、transaction HMAC lookup、encrypted grant/registration payload、CAS version、lease/fence、durable clock watermark 與 rotation phase。raw state 不落庫；`data/` 不參與此功能。一般備份固定排除 DB/WAL/SHM。 |
| **MCP OAuth Key Ring** | `.env: TOUKA_MCP_OAUTH_KEY*` | `Sensitive Environment` | **OAuth Key SSOT（ADR-0206）**：專用 32-byte current／retiring key、source、epoch 與 rotation phase；不得重用 JWT/Dispatch/Heartbeat key。`managed` 以 `.env` 為準，沒有才用容器的環境變數；兩邊不同時由資料庫記的那把決定（只限使用者授權）。managed mode 以 atomic secret writer 轉動，external mode 不由 API 產生 key material；備份與 API 永不輸出 key。 |
| **MCP Workload OAuth 非秘密 Profile** | `${TOUKA_CONFIG_DIR}/mcp_oauth_workload_profiles.json` | `JSON → WorkloadProfilePolicy` | **P8-B direct policy SSOT（ADR-0207）**：profile/generation、issuer/resource/token method、exact private-network policy 與 scope；不含 client ID/secret。admin mutation 以 generation CAS＋AsyncFileLock，JSON/SQLite transition 未收斂時資料面 fail-closed。 |
| **MCP Workload Owner Delegation** | `${TOUKA_CONFIG_DIR}/mcp_oauth_workload_delegations.json` | `JSON → WorkloadDelegationPolicy` | **P8-B delegated authority SSOT（ADR-0207）**：owner＋execution agent＋installation/generation＋profile/generation＋P8-A grant ID/version＋raw tool＋scope＋expiry。source grant fields 只由 server 推導；SQLite 保存 exact digest mirror，不保存 bearer。版本取檔案與歷來紀錄（收回過的也算）的最大值加 1。 |
| **MCP Workload Credential／Runtime** | `${TOUKA_CONFIG_DIR}/mcp_oauth_workload.sqlite3`（含 WAL/SHM） | `SQLite + AES-256-GCM envelope` | **P8-B secret/runtime SSOT（ADR-0207）**：client ID/secret、metadata snapshot、delegation mirror、authority epoch、exact active mutation operation ID/kind、revocation/rotation/recovery FSM 與 durable audit outbox。revocation row 保存 source-slot digest＋mutation operation ID；`runtime_authority_ready()` 同時納入 transition/revocation/rotation/recovery-required/durable owner blocker。audit sink 暫時失敗時 pending row 不 ack，maintenance 以固定間隔重試且 cancellation 可終止。舊 row 無可證 owner 時只遷移為 `recovery_required`。只在 single Proxy process＋local filesystem lock 下啟用；一般備份固定排除 DB/WAL/SHM。 |
| **MCP Workload Key Ring** | `.env: TOUKA_MCP_OAUTH_WORKLOAD_KEY*` | `Sensitive Environment` | **P8-B key SSOT（ADR-0207）**：獨立 current/retiring/source/phase/epoch，不得重用 P8-A key；`managed` 以 `.env` 為準，沒有才用容器的環境變數，`.env` 是別把時拒絕啟動；managed rotation 先 drain boot-local egress permit再 retire，external mode不由 API 產生 key。備份/API 永不輸出。 |
| **MCP Workload Topology／Permit** | `${TOUKA_CONFIG_DIR}/mcp_oauth_p8b_runtime.lock`＋Proxy process memory | `OS exclusive lock + boot-local immutable permit` | **單一 process 正確性 SSOT（ADR-0207）**：filesystem kind 必須明示 local；第二 process/remote/unknown 拒絕啟動。bootstrap 的單一 `WorkloadAuthorityMutationCoordinator` 由 control/rotation 共用，擁有 mutation lock 與 exact global-fence token；fence complete 同時核對 durable operation owner，restart 只能從 store 的 exact owner 重建。permit admission 同時重驗 durable readiness。OAuth credential attempt 綁 final frozen `POST` request 的 secret-free digest，delegated refresh 的 permit/send 必須消費同一 prepared request；tool-ticket replay index固定容量並按 expiry prune。TTL 只限制 begin-send，完成需 task exit/cancel ack。 |
| **本機 runtime／GHCR 發行** | `docs/architecture/adr/0220-local-only-github-ghcr-release-profile.md`＋`docs/architecture/adr/0238-retire-release-qualification-machinery.md`＋`.github/workflows/ghcr-publish.yml` | maintainer-selected policy＋最小 publish workflow | **本機邊界與最小發行 SSOT（ADR-0220／0238）**：Touka 產品的**本機 runtime／data**不上雲；GitHub 只承載原始碼與 CI，GHCR 只承載 `touka-proxy`／`touka-heartbeat`／`touka-chat` 三映像。只接受手動觸發：一律發布 `sha-<commit>`，填入 `version` 時另發布該版號＋`latest`（不用 tag 觸發，避免與 ToukaIDE Marketplace 的 `v*` tag 衝突）；不再有 qualification、seal、receipt 或 readback 程序。 |
| **Modern-only MCP Policy** | `docs/architecture/adr/0221-modern-only-local-cold-cutover.md` | maintainer-selected retirement policy | **本機 legacy 退場 SSOT（ADR-0221 modern-only 部分；其發行／冷切換程序已由 ADR-0238 取代）**：所有 client 只在同一本機、沒有舊版使用需求；保留 modern request-scoped SSE，舊 HTTP+SSE 入口回 404。不安排 legacy 調查／遷移。 |
| **ToukaIDE Deterministic VSIX** | `ToukaIDE/package.json`＋`ToukaIDE/scripts/deterministic_vsix.py` | package projection＋offline normalizer／verifier | **Universal VSIX byte identity SSOT**：extension identity與版本由 `deterministic_vsix.py` 固定（現行`touka-ai.toukaide@0.3.0`）、MIT；repo-root hash-bound`LICENSE`只注入repo外staging，不新增tracked`ToukaIDE/LICENSE`。Verifier要求 `EXPECTED_MEMBERS` 全等、無native payload／unsafe path／duplicate，normalizer固定order／timestamp／mode／stored ZIP並create-only。這只證明offline deterministic boundary，不代表`vsce package`、Marketplace publish或readback已完成。 |
| **ToukaIDE Marketplace Candidate** | `ToukaIDE/package.json`＋`package-lock.json`＋`scripts/build_marketplace_candidate.py`＋`scripts/deterministic_vsix.py` | `touka.ide.marketplace-candidate.v1` canonical manifest＋一份universal VSIX | **現行IDE發行SSOT（ADR-0218）**：`@vscode/vsce@4.1.1` direct exact pin；以 exact Node 直接執行 package-local npm 與 repo-local vsce。Builder要求clean release inputs與版本tag→HEAD，bundle後重驗source，repo外create-only輸出並綁commit／tag／publisher／MIT／archive與exact members。Marketplace登入／upload／readback仍是獨立人工gate；Open VSX不在範圍。步驟見`docs/guides/toukaide-marketplace-release.md`。 |
| **Dependency Audit Coverage／CPU Source Identity** | `scripts/dependency_audit_coverage.py`＋`docs/security/torch-cpu-advisory-identity.json` | frozen lock projection＋exact query pairing＋官方來源紀錄 | **ADR-0223 coverage/error-path 實作切片已接受**：覆蓋跨平台 marker，CPU advisory 身分綁官方來源與 hash；first-party editable 由 workspace 身分獨立分類。缺列、錯配、未證明來源／skip 均 INCOMPLETE；JSON 不是版本 lock 或弱點豁免清單。 |
| **SNS 表單憑證與退役 Storage Keys** | SNS 單一領域 Hook＋`ToukaChat/src/hooks/useLocalStorage.ts` 清除接縫 | React memory-only state＋精確 retired-key 清單 | **ADR-0224 SNS 修復切片與完整前端驗證已接受**：全 app 接線清除舊 SNS keys，不讀回秘密、不清無關 storage；單 Hook 擁有表單，成功／失敗／卸載 scrub。尚未部署，關閉／離線舊 client 必須載入新版才能清除；不宣稱 secure erase 或已全數清空。 |
| **瀏覽器連線清單的金鑰遮罩** | `ToukaProxy/src/utils/secrets.py` 的 `MASK`（正本）＋`ToukaChat/src/lib/secretMask.ts` 的 `SECRET_MASK`（鏡像） | 字面常數；`tests/lint/test_connection_key_mask_security.py` 釘兩邊逐字相同，也逐行攔下新增的未遮罩寫入點 | 瀏覽器的 `touka_connections` 只存遮罩：`lib/connections.ts` 的 `maskConnectionKeys` 經 `useStoredConnections` 與 `publishConnections` 套在每次讀寫；`StoredConnectionKeyCleanup` 換掉舊版存的真值。後端收到遮罩就保留它存的真值，沒有就存成沒有金鑰；網址換了去處就拒絕（見 §3-K「存好的金鑰」）。 |
| **自癒範本** | `ToukaProxy/config/*.json.example` → `${TOUKA_CONFIG_DIR}/*.json` | `Git Tracked → Runtime` | **SSOT 恢復基準（ADR-0209）**：來源範本唯讀且受 Git 追蹤；只在目標缺少時建立 runtime JSON，不覆寫既有設定。Production 來源／目標可同目錄；pytest 目標只能是 session temp sandbox。 |
| **認證密鑰 (Secret)**| `.env: TOUKA_AUTH_SECRET` | `Sensitive Environment` | **認證 SSOT**: 簽署與驗證 JWT Token 的唯一事實來源。公開值拒用見 ADR-0251（`config.PUBLIC_SECRET_VALUES`）。 |
| **身分與能力 (Ident)** | `${TOUKA_CONFIG_DIR}/identity_map.json` | `JSON` | 身分標籤規則、個體角色 Override (role)、**心跳喚醒權限 (capabilities: heartbeat_awakening)** 與 **工作分派特權代理 (capabilities: can_supervise_dispatch)** 的權威來源。寫入只經 `permission_service.edit_identity_map`（行程鎖、鎖內重讀磁碟、原子寫入後立刻重載，ADR-0326）。 |
| **角色權限 (Permissions)** | `${TOUKA_CONFIG_DIR}/permissions.json` | `JSON → PermissionsConfig` | **權限 wire SSOT（ADR-0196）**：角色工具／技能／MCP allow 與 self-only deny、全域 deny 地板。執行期有效答案唯一由 `PermissionService.resolve_grants()` 解析為不可變 `RoleGrants`；bootstrap fallback 原始資料在 `src/utils/permission_defaults.py`，只保留 Owner 修復通道。生產／`.example`／fallback 同受 Guard #32 管制；啟動壞檔 fail-fast，熱重載壞檔保留 last-known-good＋degraded health。 |
| **群聊白名單 (Alias)**| `${TOUKA_CONFIG_DIR}/group_whitelist.json` | `JSON` | **群聊 SSOT**: 定義 `@別名` (Key) 與 **靈魂 ID** (Value) 的映射關係；只認 `ToukaSoul` 區，舊 `Native`／`Custom` 區讀到就略過並記警告、不改檔（群聊只限靈魂，ADR-0245）。 |
| **安全策略 (Safety)** | `/app/config/auth_policies.json` | `JSON` | 核心 Regex 黑名單與工具風險分類（`tool_risk`）；三種模式的決策表在 `models/safety.py`，底線是程式常數（`utils/hard_floor.py`），都不在此檔、設定檔關不掉（ADR-0246）。 |
| **測試基礎設施 (Tests)** | `/tests/` | `Python (Pytest)` | **測試大一統 SSOT**。全系統的所有邏輯、安全性與整合驗證一律在此通過；pytest／Vitest／自動 smoke 均不得依賴實體資料寫入或計量 API。 |
| **Smoke 執行分類／Live API 人工閘** | `tests/smoke/manifest.py` ＋ `tests/live_api_policy.py` | immutable Python registry | **ADR-0214 執行分類 SSOT**：`manifest.py` 使每個 smoke path 恰好分類一次，自動的那組由 CI 的 `smoke` job 跑（`tests/lint/test_ci_pr_checks.py` 釘住）；`AUTOMATED_SANDBOXED` 只含逐程序 temp write-root sandbox、provider mock／credential-shaped env scrub 與零計量 API 項目，manual／metered 項目永久排除 automation並顯示 `NOT RUN — HUMAN APPROVAL REQUIRED`。`live_api_policy.py` 提供人工 operation 分類、CLI preflight、exact scope capability 與 request budget；改造後的 CLI 每次須先取得人類有界同意再帶 `--human-approved-live-api`（唯一的常設同意寫在 `standing_consent`，ADR-0344），但旗標不是身分認證或不可偽造的人類意志證明。Debug Center endpoint 目前只列分類，後端尚未消費 capability。Credential scrub／offline flags 不等於 OS egress jail。 |
| **自主任務看板** | `<data>/missions/<sha256(逐字編號)>.json`（`mission_manager.mission_board_path`） | `JSON (Pydantic)` | **Mission Board SSOT**: 儲存 Agent 目前進行中的任務樹與進度。不在任何代理人資料夾裡，代理人的終端與第三方 MCP 碰不到；只經 `MissionManager` 讀寫，升級前個人空間裡的 `missions/current_mission.json` 在啟動時搬一次（記號 `missions/.migrated`，ADR-0325）。`DispatchAgent` 的看板同一個規則（路徑只看編號），支援具備 `can_supervise_dispatch` 權限的跨身分代理讀寫。任務狀態更新強制執行 FSM 狀態轉換矩陣與 `FAILED` 狀態特權重置限制，且產出物屬性解耦為 `artifact_ref` (str) 與 `artifact_refs` (list[str]) 以防覆蓋踩踏。 |
| **API 合約 (OpenAPI)**| `openapi.json` | `JSON (Git Tracked)` | **Contract SSOT**: 後端 Pydantic 模型的物理導出基準。由 `test_api_schema_sync.py` (後端) 與 `guard_frontend.ts` (前端) 強制校驗同步性。 |
| **工具定義 (Schema)** | `schemas.py` | `${TOUKA_MEMORY}/tools/schemas.py` | **Tool SSOT**: 所有記憶與檔案庫工具的參數定義權威來源。 |
| **工具執行中繼資料** | `ToukaProxy/src/tools/execution_context.py` | `ToolExecutionContextKwargs`＋`EXECUTION_CONTEXT_KWARG_NAMES`＋builder | **Execution metadata SSOT（ADR-0214）**：ToolExecutor 注入的 request／session／model／HITL／event／context kwargs 唯一清單；領域身分 `identity` 不屬於此集合。Memory gateway 必須依此集合剝除中繼資料與 `resource_proxy`，但保留 identity 與記憶領域參數。 |
| **自定義連線** | `connections.json` | `${TOUKA_CONFIG_DIR}/connections.json` | **Connection SSOT**: 自定義 OpenAI 相容模型來源的權威定義。 |
| **模型發現快取** | `models.json` | `${TOUKA_CONFIG_DIR}/models.json` | **Model Cache SSOT**: 經發現與健康檢查後的模型狀態持久化層。 |
| **錯誤碼定義** | `errors.json` | `${TOUKA_CONFIG_DIR}/errors.json` | **Error SSOT**: 跨端唯一錯誤代碼、狀態碼與 i18n 映射來源。由 `sync_errors.py` 同步至前端。 |
| **翻譯目錄 (i18n)** | `locales/<lng>/translation.json` ＋ `locales/index.ts`（語言註冊表） | `ToukaChat/src/locales/` | **Translation Catalog SSOT**（ADR-0093）：react-i18next 翻譯目錄，一語言一檔；`zh-TW` 為來源語言、`en` 為國際參考、其餘社群語言。`index.ts` barrel export `SOURCE_LNG`/`SUPPORTED_LNGS`/`i18nResources`（新增語言＝放檔＋加一行）。由 **Guard #33**（`guard_i18n.ts`）以 zh-TW 為基準驗證跨語言 key 同步（多餘/拼錯＝錯誤、`en` 不完整＝錯誤、社群語言缺 key＝警告、複數 `*_one/_other` 允許）。錯誤訊息 `error.*` 橋接 `errors.json` 的 `i18n` key（ADR-0014），由 `errorMsg()` 在地化。`fallbackLng='en'`；語言記憶由 `i18next-browser-languagedetector` 寫 localStorage `touka_lang`。⚠️ 勿開 `nonExplicitSupportedLngs`（會壞 zh-TW 解析）。 |
| **滑動視窗設定** | `sliding_window.json` | `${SANCTUARY_DATA_PATH}/config/sliding_window.json`（`sliding_window_config.config_path()`；設定資料夾裡同名的那一份執行時沒有人用，只有啟動時檢查格式） | **SlidingWindow SSOT**（ADR-0035 amended by ADR-0092）：家對話滑動視窗的啟用狀態與 **token 百分比規則**（`trigger_pct` 觸發／`target_floor_pct` 地板／`summary_budget_pct` 摘要上限／`min_keep_pairs`／`summary_model`，預設 `claude-haiku-5-5`）與前情設定（`prelude_summary_enabled`／`prelude_max_tokens`，ADR-0305）。由 `sliding_window_config.load_sliding_window_config()` 讀取（`SlidingWindowService.load_config()` 轉呼叫），`POST /v1/system/sliding_window` 更新（admin only）。觸發點兩處（heartbeat finally ＋ dispatcher turn 落盤後、經 per-session 鎖；禁令 28/57）。舊 `keep_rounds`/`upper_limit_rounds` 為 deprecated 相容欄位（則數計算 SSOT `count_rounds_from_linear` 保留供 session 列表/ContextMeter 顯示）。 |
| **Hook 設定** | `hooks.json` | `${TOUKA_CONFIG_DIR}/hooks.json` | **Hook SSOT**（ADR-0292）：`enabled` 與 `{事件: [{matcher, hooks: [command／http]}]}`，預設關閉。由 `hook_service` 每次使用前比對內容 SHA-256 重讀，壞檔、讀不到或被刪掉時沿用上一份好的；只經 `PUT /v1/hooks`（人類 admin、revision CAS、存檔前查路徑）更新；代理人用終端讀寫屬底線 F2。腳本與參數裡的路徑放同資料夾的 `hooks/`。 |
| **Context Token 量測** | `context_window_registry._BUILTIN_WINDOWS` ＋ `config/model_context_windows.json` | code 表＋JSON 覆蓋 | **Context Window SSOT**（ADR-0092）：模型 context window（token）分母（ADR-0368 起也是一輪內清掉較早工具結果的分母）；同一張表每列另有家對話上限，`get_home_window(model)` 給家對話滑動視窗（Claude 1M 型號 200K，ADR-0369）。`get_context_window(model)` 內建表為主、JSON `windows`/`_default` 覆蓋、未知回 128K。`token_estimator.estimate_tokens/estimate_messages_tokens`（CJK 感知、fail-safe、永不拋例外）為 token 估算唯一入口；`context_breakdown.compute_context_breakdown` 以 authoritative `input_tokens` 校正分類別用量（供 ContextMeter）。 |
| **Prompt 區塊邊界** | `prompt_blocks.py`（tag 常數＋`wrap_block`） | `ToukaProxy/src/services/prompt_blocks.py` | **Prompt Delimiter SSOT**（ADR-0092 B0）：各 context 區塊以一致 XML tag 包覆（`<persona>`/`<project_context>`/`<ide_context>`/`<mission_awareness>`/`<capabilities>`/`<conversation_summary>`/`<soul_prelude>`/`<own_notes>`），供 breakdown 單一 parser 切段；`ALL_BLOCK_TAGS` 為列舉來源。soul 外層 `<persona>` 內文逐字不變（不碰 `data/soul`）。 |
| **對話摘要欄位** | `user_sessions.context_summary` | `ui_sessions.db` | **Context Summary SSOT**（ADR-0092 D）：session 級「被剪舊對話的摘要」（替換式、不進對話訊息樹故不被再剪/再算/再摘要）。ADR-0305 起剪裁不再寫入（摘要改寫進靈魂前情）；家對話的舊摘要在設家、換家或第一次讀前情時搬成前情的 `legacy_summary` 段落（搬過又失效的不再搬）；每段對話（家與子對話一樣）照舊注入自己的這欄為 `<conversation_summary>`，只有這一輪前情原文照登同一段時不注入（SoulLayer 經 `mainline_service.inject_mainline(own_summary=True)`；無痕不注入）。畫面不顯示這欄，存檔時原樣送回。文字第一行是系統寫的時間範圍（ADR-0264）。 |
| **依賴主權 (Deps)** | root＋四member `pyproject.toml` → 單一`uv.lock` | uv workspace | **Dependency SSOT（ADR-0117／0222）**：人只改root或member的抽象dependency declaration（`~=`／`==`，禁`>=`），`uv.lock`是生成且不可手改的全workspace唯一lock；現行members為Proxy、Memory、Heartbeat、Dispatch，torch CPU來源亦鎖在其中。佈建一律`uv sync --all-packages`，裸`uv sync`會把虛擬root同步成空環境。Guard #16驗current-lock sandbox import與Docker parity，沙盒快取在git common dir（`.git/touka-guard-cache/<platform>/`，所有worktree共用、成員鎖序列化，鍵含uv sync配方與`.python-version`；ADR-0240）；#30離線驗declaration↔lock與Python版本。Guard #22固定把frozen lock匯出成repo外`runtime --no-dev`與`build-test --all-groups`兩scope，再以locked pip-audit fail-closed判讀；缺tool不安裝、空白／非JSON／錯誤exit與無權威severity不得成為clean。 |
| **Frontend 供應鏈** | `ToukaChat/package.json`＋`package-lock.json`＋`.npmrc`；`ToukaIDE/package.json`＋`package-lock.json` | npm policy／resolution／lifecycle／audit | **ADR-0174／0222**：Guard #23 的公告例外只在 `scripts/guard_node_cve.py` 的 `ADVISORY_EXCEPTIONS`（ADR-0321，維護者核准、最多 14 天、只限 full 範圍）。Chat build toolchain以engines／packageManager／devEngines精確鎖定Node.js／npm（版本以`package.json`為準）；`next`與`eslint-config-next`的direct spec均exact，lock為解析SSOT，專案不維持`sharp` override。IDE以packageManager／devEngines鎖同一build toolchain，但extension runtime/API floor保持Node 20／VS Code 1.90。lock package只允許official registry＋SHA-512 integrity；install永遠`ignore-scripts`／`no-audit`／`no-fund`。`scripts/hermetic_gate/npm_offline_gate.py`是六鍵純policy/parser與offline cache-only lifecycle SSOT（Guard23共用）；bundle allowance僅替補有official／SHA512父tarball明示宣告的缺失child欄位，所有明示URL/integrity先驗；固定NEXT_TELEMETRY_DISABLED=1。`scripts/guard_all.py`在local guards前驗exact Chat runtime與Node user-profile capability。Guard #23由`guard_node_cve.py`直接以絕對Node＋npm-cli argv掃Chat／IDE各runtime與full graph，使用repo外最小無憑證環境與public registry，parser／exit不一致fail-closed，且永不fix／install／retry；ADR-0282起也以`validate_lockfile`驗每個套件的official registry＋SHA-512，掃描途中`.npmrc`、`package.json`或lock被改就中止，失敗時列出阻擋套件與GHSA。Docker build停用Next telemetry，production Chat只用本地`serve`且停用update check。 |
| **Production image provenance** | 三產品 Dockerfile（`ToukaProxy/Dockerfile`、`ToukaHeartbeat/Dockerfile`、`ToukaChat/Dockerfile.prod`） | digest 釘版官方 base＋Debian 安全更新 | **ADR-0238**：Python 基底為 digest 釘版的官方 `python:3.12-slim-trixie`；Node／npm 直接由 digest 釘版官方 node 映像複製；Debian 套件以 `apt-get upgrade` 取官方安全更新。Chat 安裝官方原版 npm 套件，不再做 braces 回補（ADR-0282）。不再自編 Node、自組 npm、重編 Debian 套件或做映像 qualification；一般 `docker compose build` 即可建置。三個映像的 `/app` 都帶 repo 根的 LICENSE、NOTICE：Chat 的 build context 只有 `ToukaChat/`，授權檔取自具名 context `touka-root`（compose 的 `additional_contexts`、GHCR 發布的 `build-contexts` 已設好；手動 `docker build` 要加 `--build-context touka-root=.`，沒加時建置失敗）；Chat runner 以 `--omit=optional` 安裝，不帶進 sharp 的 LGPL libvips（`tests/lint/test_release_licensing.py`）。Proxy 映像複製的 node 與 uv 帶著授權檔：Node 的 LICENSE 從同一個 node 映像複製到 `/usr/local/share/doc/node/LICENSE`；官方 uv 映像不帶授權檔，原文放在 `ToukaProxy/licenses/uv`，複製到 `/usr/local/share/doc/uv/`；NOTICE 寫明位置，同一支測試釘住（之後新增複製 node 或 uv 的映像也適用）。 |
| **Embedding 模型 (ML)** | `.env: EMBEDDING_MODEL` | 環境變數覆蓋；有設 `TOUKA_ENV_FILE` 時 `.env` 優先（ADR-0151 修訂） | **Embedding SSOT**（ADR-0053、ADR-0070；download/switch 生命週期 ADR-0118；新安裝預設 ADR-0314）：ToukaMemory 語意向量化的 SentenceTransformer 模型。**新安裝的範例設定（根目錄與 `ToukaProxy/` 的 `.env.example`）寫 `intfloat/multilingual-e5-base`（768 維、多語、MIT），設定精靈的選單也有它（標成中文推薦）**；e5 系列需 `query:`/`passage:` 非對稱前綴，由 `vector._format_for_embedding()` 依模型名自動處理（非 e5 不加、向後相容）。查重門檻與查詢下限用同一個家族判斷（`vector.embedding_family`）查表（ADR-0265；e5 0.93／0.65，其他 0.92／0.3）；換成 e5 以外的模型或 e5 其他尺寸時重跑人工 probe `tests/smoke/manual/embedding_threshold_probe.py`。`EMBEDDING_MODEL` 要寫完整的 `intfloat/multilingual-e5-base`：少了組織時 sentence-transformers 會補成不存在的 `sentence-transformers/multilingual-e5-base` 而載入失敗。程式內建預設仍為 `all-MiniLM-L6-v2`（設定檔沒寫這一行的舊安裝用它，升級不換模型）。由 `config_utils.get_embedding_model_name()` 讀取，`VectorStore`/`MemoryManager` 使用。**換模型若維度改變，須以 `ToukaMemory/scripts/reembed_memory.py` 從 FactualStore 重建向量（建新+置換，因 Qdrant local 無法原地改維度）。**<br>**下載／切換生命週期 SSOT（`ToukaProxy/src/services/embedding_service.py`）⭐ — ADR-0118（2026-07-02）**：三動作嚴格分離——**(1) DOWNLOAD**＝抓模型檔至 HF cache（背景任務＋輪詢狀態、逐檔 `hf_hub_download` byte 進度、只抓 sentence-transformers 用得到的檔（`select_download_files`：排除 ONNX、OpenVINO 等格式，有 safetensors 時不抓 `pytorch_model*.bin`；ADR-0314）、`snapshot_download local_files_only` 快取跳過；**純加法**，永不 `force_download`、不刪任何模型，不碰向量/事實）；**(2) SWITCH**＝寫 `EMBEDDING_MODEL` ＋ 重置 `MemoryManager` 單例（免重啟），`evaluate_switch` **預設要使用者確認（`force` 旗標）**，只有即時評估證明安全（沒有記憶、沒有索引、索引全部相符）才不用；`POST /v1/config/env` 與 `POST /v1/admin/setup/apply` 用同一條規則（要確認的回 409，ADR-0315）；**(3) RE-EMBED**＝離線維運限定（`reembed_memory.py`），**永不自動觸發**、只讀事實、不升級記憶庫結構（版本落後就拒絕執行；事實為無損 SSOT、向量為衍生索引）。端點：`POST /v1/admin/setup/embedding/download`、`GET /v1/admin/setup/embedding/download-status`、`POST /v1/admin/setup/embedding/switch {model, force}`。 |
| **HF 模型快取 (HF Cache)** | `/app/hf_cache`（`.env: HF_HOME`） | Docker named volume `hf-cache` | **HF Cache SSOT**（ADR-0118 extends ADR-0038，2026-07-02）：HuggingFace hub 快取根，**單一變數 `HF_HOME` 同時涵蓋**首裝精靈的 embedding 下載與 `vector.py` runtime `SentenceTransformer` 載入（兩者共用同一 hub cache）。`docker-compose.yml` 新增頂層 named volume `hf-cache` 掛於 touka-proxy 的 `/app/hf_cache`；`touka-init` 掛同一 volume 並 `chown /app/hf_cache 1001:1001`（新建 named volume 為 root 所有，appuser 需先 chown 方可寫，**強制**）。`docker compose up --build` 保留已下載模型；`docker compose down -v` 清空。無 Dockerfile 變更。 |
| **向量記憶雙庫** | `vault/core_memory.db` ＋ `vault/_qdrant_db/` | 各 agent 資料目錄 | **Memory SSOT**（ADR-0070）：記憶**雙寫**——`FactualStore`（`core_memory.db`，**無損事實**、SQLite、content 逐字、權威來源）＋ `VectorStore`（Qdrant，語義**索引**）。事實以 FactualStore 為準、可由其重建向量；查詢雙軌（SQL 精確 ＋ 向量語義）。索引可丟可重建，事實不可。結構版本由 `factual.FACTS_SCHEMA_STEPS` ↔ `PRAGMA user_version` 管；只在 Proxy 啟動時經 `FactualStore.shared()` 升級，離線工具 `allow_schema_upgrade=False`、版本落後就拒絕；升級前備份到 vault 裡、`core_memory.db` 旁的 `FACTS_BACKUP_DIR_NAME` 資料夾，份數 `FACTS_BACKUP_KEEP`；失敗狀態 `FactsSchemaStatus` 經 `/v1/memory` 的 `memory_notices` 顯示。向量寫不進去不刪事實：標 `EmbeddingState.FAILED`，語意結果一律回查事實庫，`memory_tools(action="reindex")` 手動補（`services/index_state.py`）（ADR-0256）。 |
| **人類使用者 (Users)** | `users.json` | `${TOUKA_CONFIG_DIR}/users.json` | **User SSOT**: 全系統人類使用者帳號、密碼 Hash、每個裝置的續期卡（`refresh_sessions`：jti replay 防護與寬限，最晚到期時間只由 `models/user.py` 的 `latest_refresh_exp` 算；升級前的 `refresh_token_jti` 等舊欄位只給舊卡轉換，ADR-0334）、帳號 `status` 與 **Agent 擁有權 (owned_agents)** 的唯一事實來源。重用、停權與解除停權、登出所有地方的撤銷全部只走 `auth_service.revoke_all_sessions`（清 session 並設只往後移的 `tokens_revoked_at` 水位，ADR-0334 修訂）；「登出」只拿掉那一處（`_log_out_place`），兩種登出都由 `_live_place` 驗卡，access token 帶 `sid`（ADR-0336）；心跳守衛 B 另查擁有者 `is_active`。**帳號是否可用**由衍生 property `User.is_active`（`status=="active"`，DA23）判定，於登入/`verify_token`/`get_current_user`/refresh 四閘門強制。 |
| **專案歸屬 (Projects)** | `projects.owner_user_id`（ui_sessions.db） | `${SANCTUARY_DATA_PATH}/ui_sessions.db` | **Project Ownership SSOT**（ADR-0107）：`projects` 表 `owner_user_id` 欄位＝專案明確人類擁有者（`save_project` 於建立時由人類 JWT sub 設定）。存取控制「明確 owner 優先、無 owner（legacy）退回 session agent 反推」。自助清空（`POST /v1/auth/clear-my-data`）刪 owner 相符的設定列、sessions `project_id` 置 NULL（保留對話）、**不刪 `root_path` 實體資料夾**。 |
| **會話歸屬 (Sessions)** | `user_sessions.owner_user_id`（ui_sessions.db） | `${SANCTUARY_DATA_PATH}/ui_sessions.db` | **Session Ownership SSOT**（ADR-0132，ADR-0107 同構）：session 明確人類擁有者——human 建立時記錄（`save_session` server-side attribution、client 不可指定）、**僅 INSERT 寫入、UPDATE 永不改**。授權為**聯集通道**（admin/Debugger → owner 本人 → 既有 agent-derived `is_owner`，零縮窄）；NULL＝legacy 行為不變。出口（list/get）一律 pop（internal authz field）。`upsert_session` 的 `identity` 參數語意固定為「session 所屬 agent」（human 呼叫者不再污染 `agent_id`）。legacy NULL rows 由 `scripts/backfill_session_owner.py`（dry-run 預設、只填 NULL、冪等）手動歸屬。 |
| **首裝 admin 密碼 (DA21)** | `INITIAL_ADMIN_PASSWORD.txt` | `${TOUKA_CONFIG_DIR}/INITIAL_ADMIN_PASSWORD.txt` | **Bootstrap PW SSOT**（路徑＝`config.get_initial_admin_password_file()`）：首次無 admin 時寫入隨機初始密碼的**一次性檔**，供操作者取回，**取代**原本明文寫持久日誌的作法（日誌僅記路徑）。首次改密或啟動時（admin 非臨時密碼）由 `resource_manager.remove_file` 自動清除。 |
| **Session TTL 設定（已退役）** | — | — | **已撤回（ADR-0259）**：P28 的 `SESSION_TTL_DAYS` 與 `cleanup_expired_sessions()` 已刪除，對話不再自動刪除。`user_sessions.last_activity_at` 欄位保留，只記最後一次寫入時間，不再驅動任何刪除。 |
| **請求體大小限制** | `config.py: MAX_REQUEST_BODY_BYTES` | 環境變數覆蓋 | **Request Size SSOT**（P19）：`RequestSizeLimitMiddleware` 讀取此值；預設 10MB；超限回 413 `REQUEST_TOO_LARGE`。 |
| **技能目錄 (Skills)** | `${TOUKA_CONFIG_DIR}/skills/<skill-id>/` | `目錄 (SKILL.md)` | **Skills SSOT**（ADR-0066）：每個技能為一目錄，含 Anthropic 標準 `SKILL.md`（YAML frontmatter，`name`+`description` 必填；Touka 擴充欄位 `display-name`/`category`/`author`/`is_system` 收於 `metadata:` 子欄位以通過標準 `quick_validate`）+ 選填 `.mcp.json`（MCP 連線）/`scripts/`/`references/`/`assets/`。`mcp_servers` 改由同目錄 `.mcp.json` 的 top-level keys 推導（不再是 frontmatter 欄位）。由 `SkillService` 以三層 Progressive Disclosure 載入（metadata 常駐 → body 觸發 → resources 按需），`GET /v1/skills/list` 回傳。`.skill`（ZIP）可經 `GET /v1/skills/{id}/export` 打包、`POST /v1/skills/install` 由 URL 安裝。`is_system: true` 的技能受保護不可刪除。兩個系統調度員（`system-mcp-dispatcher`、`system-skill-dispatcher`）是 Proxy 啟動時（lifespan，設定自癒與 MCP 名稱遷移之後）依 `server_config.json` 與已裝技能產生的檔，內容沒變不重寫、不進版控（ADR-0290）。 || **Skill Catalog 安裝 (Real-Skill Catalog)** | `config/skill_catalog.json.example` | tracked 種子（JSON） | **Skill Catalog SSOT**（ADR-0074）：真技能（能力型 `.skill`，含 `scripts/`）的安裝策展來源。每筆 `{id,name,category,description,repo,commit(40-hex),base_path,files[],author,license}`；`install_skill_from_catalog` **只認 catalog 內已審 id**（使用者不自填 URL），逐檔抓 `raw.githubusercontent.com/<repo>/<commit>/...`（**runtime 零 `api.github.com`**），重用既有真安裝防護（路徑穿越／大小上限／`.bak` 原子上線）。bootstrap 自癒植入；`get_catalog()` 讀的時候合併：範本優先，這台的 `skill_catalog.json` 只補範本沒有的 id，不寫回，範本讀不懂時整份不給（2026-12-29 修訂）。只收 `{Apache-2.0, MIT, BSD-3-Clause}`（`skill_catalog_service.ALLOWED_LICENSES`，安裝時也擋；避開 source-available 文件類；entry files 含 LICENSE）；含可執行腳本須 UI 警示＋二次確認＋管理員。策展工具 `scripts/curate_skill_catalog.py` 屬 dev-time（用 api.github.com 列檔），嚴禁進 runtime `src/`。**版本追蹤**：安裝在技能目錄寫 `.touka_source.json`（`{catalog_id,commit,repo,installed_at,files}`，`files` 是每個檔的相對路徑與 sha256）為**安裝來源 SSOT**（不改寫上游 SKILL.md；只由目錄安裝寫，從網址裝的包自帶的會拿掉）；`list_skills` 暴露 `source_commit`，前端純函式 `computeCatalogStatus` 衍生「最新／可更新」，升級＝重裝（覆寫並更新 sidecar）。**內容完整性**：每檔釘 `sha256`（`CatalogFile{path,sha256}`，path 與 hash 同處一筆），安裝逐檔比對下載內容雜湊、不符即拒（commit pin 之上的防禦縱深）。 |
| **派發召喚白名單 (Dispatch Hooks)** | `ToukaDispatch/config/dispatch_hooks.json` | `JSON` | **Auto-Invoke SSOT**（ADR-0067）：`on_mission_created.<executor>` 定義自動召喚外部 AI 的 `command`（白名單 list，`shell=False` 零注入）與 `pass_env`。`dispatch_initialize_mission(..., auto_invoke=<executor>)` 依此白名單，以 env var 傳遞一次性 `mission_token`（非全域 `DISPATCH_TOKEN`）召喚外部 AI。新增 executor 只改此檔（Configuration-as-Code），fail-closed（缺檔/壞檔/未列入 → 不召喚，mission 仍建立）。部署須限 Owner 寫。 |
| **創建編排 (Creation Engine)** | `ToukaProxy/src/services/creation/` | `CreationEngine` | **Creation SSOT**（ADR-0069）：MCP 與 Skill 創建的單一編排入口。`creation_engine.create(kind, spec)` 執行 VALIDATE → SMOKE → COMMIT →（後置）EVAL 流水線；`CreationKind` 策略（`skill`/`mcp`）分別委派 `SkillService.update_skill`（`config/skills/` SSOT）與 `MCPHubService.register_server`（`server_config.json` SSOT），不另立事實來源。CREATE 不覆寫既有 id（保護既有 agent 資料）。命令安全統一於 `src/utils/mcp_security.py`。SMOKE 試跑（淨環境啟動 MCP 握手 / skill 乾跑、逾時+保證拆除）與 EVAL（commit 後**非阻斷**生成唯讀評測基線 `config/evals/<kind>/<id>.eval.md`、LLM 計分預設關閉）已實作；該評測基線為**衍生回歸物、非新 SSOT**。SCAFFOLD（Phase C）：`McpScaffolder`（`creation/scaffold.py`）決定性 stub 生成 FastMCP server 至 `config/mcp_servers/<name>/server.py`（衍生產物、`command=sys.executable`），餵入既有 create 流水線；注入防護以 `repr()` 轉義＋識別字校驗＋`ast.parse` 兜底＋路徑 slug 防穿越；不覆寫既有產物；名稱正規化統一於 `creation/naming.py`。Phase D（對外開放）：`/v1/creation` 路由（`routers/creation.py`，管理員）＋ agent 工具（`tools/builtin/creation.py`）共用薄門面 `services/creation/api.py`（DRY/SSOT）；`ModelJudge`（`model_judge.py`）把 Phase B 的 Judge 接縫接上 LLM（雙閘預設關、零成本）；Creation Sovereignty Guard #29（`scripts/guard_creation_sovereignty.py`）強制路由管理員把關＋禁繞引擎直寫。 |
| **架構守衛編號 (Guards)** | `scripts/guard_all.py` | `scripts/guard_all.py` | **守衛編號與順序 SSOT**：以 `guard_all.py` 任務陣列為 44 道關卡（#1～#41、#44～#46）的唯一事實來源（#28 ADR 完整性、#29 創建主權、#30 環境一致性、#31 孤兒測試、#44 Ruff Banned-API、#45 原生工具契約、#46 規則分流）。#42 Release Workflow Gate 與 #43 ghcr Compose Pull-Purity 已由 ADR-0238 退役，編號不重用。所有文件編號與控制台輸出必須與其對齊。 |
| **規則與交班分流 (Doc Routing)** | `AGENTS.md` 的標籤＋`docs/rules/modules.json` | 標籤、JSON | **規則適用範圍 SSOT**（ADR-0296）：規則的模組與全文位置在 `AGENTS.md` 的標籤，模組與每條規則對到的路徑在 `modules.json`。`scripts/applicable_rules.py` 讀這兩處列出適用的規則與交班檔，Guard #46 核對一致。 |
| **測試收錄 (Test Include / Orphan Guard)** | `ToukaChat/scripts/lib/orphaned_tests_logic.ts: TEST_INCLUDE_GLOBS` | TS 常數陣列 | **測試收錄 SSOT**：vitest `test.include` 與「孤兒測試守衛」（Guard #31，`scripts/guard_orphaned_tests.ts`）共用同一份 glob（`src/`、`tests/`、`scripts/` 下 `*.{test,spec}.{ts,tsx}`），防止測試檔落在收錄範圍外而**靜默不執行**。配套：`guard:time`（#3）擴充禁用 Date 顯示方法 `.toLocaleString/.toDateString/.toTimeString`，強制日期顯示走 `formatToTaipeiTime`（時區一致），數字格式化改用 `Intl.NumberFormat`。 |
| **MCP Hub 分類 (Hub Category)** | `ToukaProxy/src/utils/mcp_category.py: MCP_HUB_CATEGORIES` | 模組常數（tuple） | **MCP Hub 分類 taxonomy SSOT**：hub server 功能性分類（`Browser`/`Dev`/`File`/`Database`/`Utils`）的唯一來源。純函式 `classify_mcp_category(name, description, npm_package)`（word-boundary 關鍵字、catch-all `Utils`，恆回傳合法分類）於 `MCPHubService` 同步時標記 `category`，**取代**舊的 `Official`/`Community`（官方/社群身分改由獨立的 `source`/`is_official` 欄位保留、不流失訊號）。`MCPHubServerItem.category` 經 OpenAPI 契約（`update_openapi.py`→`sync-api`）流到前端；`McpHubView` 由 hub 資料**衍生**分類頁籤（不硬編 `["All",...]`）→ 從根本杜絕前後端分類漂移與「除『全部』外永遠空白」的頁籤 bug。 |
| **文件 MCP 整併 (mcp-docgen)** | `config/mcp_hub.json`(.example) curated 條目 ＋ `config/skills/document-generator/` | tracked 種子＋技能目錄 | **mcp-docgen 整併 SSOT**（ADR-0079）：第一方開源文件 MCP（PyPI `mcp-docgen`，MIT，clean-room）以 curated 條目（`id=curated-mcp-docgen`、`source=curated`、`is_official=false` 誠實標示非官方、`category=File`、recipe `uvx mcp-docgen`、`env.MCP_DOCGEN_OUTPUT_DIR=@TOUKA_OUTPUT@`）收錄 MCP Hub。`MCPHubService.sync()` 保留 `source=="curated"`（外部清單不覆寫第一方）；`install()` 把哨兵 `@TOUKA_OUTPUT@` 解析為 `resource_manager.get_temp_path("docgen_output")` 共用輸出夾。薄技能 `document-generator`（`.mcp.json` 宣告 `mcp-docgen`）教 agent 三工具與 Markdown 慣例；bootstrap ESSENTIAL_CONFIGS 含 `mcp_hub.json`（缺檔自癒）。per-agent 輸出隔離列未來增強。 |

---

## 🧠 邏輯事實與準則 (Logical Layer)

### 1. 時間 SSOT 原則
*   **基準來源**: 全系統時間獲取必須透過 `src.utils.time_utils` (後端) 或 `src/lib/time_utils.ts` (前端)。**由 `lint_ssot.py` (後端 AST) 與 `guard_time.ts` (前端) 進行靜態稽核與強制執行。**
*   **儲存與計算**: 系統內部一律使用 **UNIX Epoch Time (int/ms 或 float/s)** 作為唯一時間基準。
*   **呈現層轉換**: 僅在 UI、日誌輸出或 Prompt 注入時轉換為 **Asia/Taipei (UTC+8)**。使用 `formatToTaipeiDate` 系列函式確保顯示一致。
*   **給模型看的歷史時間**: 舊對話搜尋、隨機回想（舊對話與事實）、查記憶的日期一律經 `memory_server.utils.legacy_time.format_taipei`，台北時間並標 `Asia/Taipei`，與 `<continuity>` 同時區；`YYYY-MM-DD` 日期參數當成台北的一整天（`taipei_day_start`）。Memory 不能 import Proxy 的 `time_utils`，這是 Memory 端的純函式（不取現在時間；現在時間仍經 `config_utils.get_current_epoch`）（ADR-0258）。

### 2. 路徑安全主權 (Path Security SSOT) ⭐
*   **邊界檢查**：所有用戶可控的路徑輸入必須使用 `Path.is_relative_to(allowed_root)` 執行邊界檢查（禁止 `str.startswith()`）。
*   **Symlink 防護**：Vault 路徑存取前必須呼叫 `validate_no_symlink_escape(path, allowed_root)`（`ToukaProxy/src/utils/path_security.py`），透過 `Path.resolve()` 解析所有 symlink 後再行邊界檢查。
*   **雙重保護**：`is_relative_to()` + `validate_no_symlink_escape()` 組合確保路徑穿越與 symlink 逃逸均被封堵。

### 3. 身分物件化主權 (Identity SSOT) ⭐
*   **物件化依賴**: 系統 Service 層、Middleware 層、Router 層與 Resource 層嚴禁使用 `agent_id: str` 進行資源定位，必須統一傳遞經認證的 `AgentIdentity` 物件。
*   **路由層強制校驗**: `/ui/custom_models` 等涉及物理檔案 CRUD 的路由，必須在端點內部將 `model_id` 轉換為 `AgentIdentity` 物件後方可調用 Service 層。
*   **主權隔離 (Prison Principle)**: `ResourceManager` 根據 `AgentIdentity` 物件解析資源路徑。Agent 被鎖定在其所屬的 `Soul`, `Personal`, `Stats`, `Logs` 目錄中，嚴禁越權訪問。
*   **自主任務分派代理**: 系統對 `DispatchAgent` 的任務看板實施「能力代理 (Capability Assumption)」。如果目前發起請求的 `AgentIdentity` 在 `capabilities` 中包含 `"can_supervise_dispatch"`，`MissionManager` 將被授權繞過物理監獄，代理存取並操作 `DispatchAgent` 的個人看板。未獲授權的請求將直接被權限層阻斷。
*   **LDH 首裝限定 ⭐**: 只有系統未認領、完全未附 Authorization 的受信任本機請求可走 LDH。失效 token 一律 401；系統認領後無卡本機請求也 fail-loud，不再鑄 DebugAgent 卡（ADR-0131／0144、禁令 60）。首裝卡帶記號（`identity_service.LDH_CARD_SOURCE`），認領後驗卡一律拒絕；發卡與驗卡的角色都由 `identity_service.ldh_identity` 決定；使用者只收 access token（ADR-0304）。

### 3-K. 資訊安全守衛層：對話歸屬（ADR-0276）

其他跨切面守衛見 [LEGAL_ARCH §3-K](LEGAL_ARCH.md#3-k-資訊安全守衛層-infosec-guards-)；此處登記對話歸屬的單一來源。

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/session_scope.py` | `require_session_scope`、`can_rebind_session`、`is_empty_draft`、`is_ui_turn_base` 與 `channel_session_id`：精確綁定、家一致、退休／保留 ID、人類 UI 換綁條件及完整 JSON 座標雜湊；不自行解析身分或碰資料庫。 |
| `ToukaProxy/src/utils/async_db.py` | `_check_session_write`＋`SessionService._save_session`：正式 ID 解析、兩側授權、session 鎖＋IMMEDIATE 交易、嚴格讀取與 CAS、受管 INSERT marker=1／非空 UI 換綁降為 0；`save_ui_session`／`admit_ui_stream` 是人類換綁專用入口，`read_execution_snapshot`／`read_home_snapshot` 驗執行及家歷史，`set_home` 先驗目標再改家。 |
| `ToukaMemory/src/memory_server/protocols.py` | `IResourceProxy.query_ui_conversations` 繼承 `IConversationReader`：Memory 查 UI 的唯一接縫，傳可信 identity 與篩選／分頁參數（`ref`：只要這一則），回 `ConversationPage`，不暴露 DB 路徑；`IConversationBeside` 是讀一則旁邊的內容、前後文，和另外找附件與工具結果裡的字的接縫，由記憶閘道交進來（ADR-0277）。 |
| `ToukaProxy/src/services/resource_manager.py`、`src/main.py` | 啟動時 `bind_ui_conversation_reader(session_service)`；查詢只委派，未綁回 internal_error，沿 delegates 豁免，不另加權限修復類別（ADR-0277）。 |
| `ToukaProxy/src/utils/async_db.py` 的 `SessionService.searchable`、`query_ui_conversations` | `searchable` 是唯一判斷「這個靈魂現在查得到哪幾段對話」的地方，查、讀一則、前後文、另外找到的與完整紀錄都走它，不要另寫一套；普通讀取交易先驗全部家候選再讀內容；`_canonical_session_agent`／`agent_service.identify_agent` 是兩側正式 ID 來源，`session_scope.require_conversation_actor`／`is_searchable_session` 與 `require_scope` 判身分、marker、退休 ID 及綁定（ADR-0277）。 |
| `ToukaProxy/src/utils/async_db.py` 的 `get_restore_pending_path`／`SessionService` 還原方法 | 持久標記名稱與資料根位置的唯一來源；`mark_restore_pending` 經 ResourceManager 原子寫入，`invalidate_restored_sessions` 降全部列成功後刪標記。UI 搜尋讀列前檢查；startup migration 後經 `recover_pending_restore` 補降，失敗保留標記並記固定碼（ADR-0277）。 |
| `ToukaProxy/src/services/ui_conversation_reader.py` | 純樹驗證、目前祖先鏈與沒走的分支（`open_talk`）、文字投影、一段對話裡找字（`look_in`，含沒走的分支；`Talk.held` 給每一則和它帶著的）、挑對話的樣式（`like_patterns`）、內容／角色／時間（`in_dates`）篩選與分頁；不持連線（ADR-0277）。 |
| `ToukaProxy/src/services/conversation_beside.py` | 讀一則旁邊的內容（`read`）、同一條線上的前後幾則（`around`）、另外找附件與工具結果裡的字（`find`，時限 `SEARCH_MS`、`ARCHIVE_MS`）；先用 `searchable` 或靈魂自己的舊對話庫找到那一則才讀完整紀錄，找到的字屬於哪一則也這樣核對；沒做成（`find` 是有地方沒找成）回 None，呈現那邊寫明（ADR-0277、0382 決定 16）。看以前的照片時（`look`）只拿照片；舊對話庫裡的，那段對話要還在、還是同一段，換家存的複本那一則也要還在；他自己匯入的檔除外（`_refuse_deleted`、`LegacyStore.is_imported`）。`beside_for` 是記憶閘道用的，`photo_of` 給人看是哪一張。 |
| `ToukaProxy/src/services/conversation_photos.py` | 靈魂把以前的一張照片拿出來再看一次（ADR-0277，2026-12-29 照片修訂）：什麼時候可以（`refused_look`：他本人在網頁的那一輪）、一次回覆幾張（`MAX_LOOKS`）、單張多大（`MAX_PHOTO_BYTES`）、沒有給成的原因（`PhotoNotShownError`）。畫面那一行在 `ToukaChat/src/components/chat/OldPhoto.tsx`（`oldPhotoRef` 認出這種步驟），存檔不丟這一步 `utils/tool_step_collector.py` `_saw_old_photo`。 |
| `ToukaProxy/src/utils/conversation_sections.py` | 純函式：附件、插話、步驟、思考的先後與標題，哪一種怎麼遮金鑰，沒送達的插話、圖片（`PHOTO`、`IMAGE_NOT_HERE`）、少了的步驟寫什麼；找的時候比哪些字（`own_words`）、那一則的文字算不算列過（`says`）、遮過還在才算（`still_there`）、每一邊最多幾則（`MOST`）、已經列過的不佔位子（`newest`）（ADR-0277）。 |
| `ToukaMemory/src/memory_server/models/conversation_search.py`、`tools/legacy_vault.py` | 前者定義 row/page、固定錯誤、共用排序鍵、指一則訊息用的編號（`conversation_ref`）、旁邊的一份（`Section`）與另外找到的（`Beside`），後者選來源、合併後切頁、另外找到的怎麼寫、整句沒有時拆開找、讀一則全文的分段（`FULL_TEXT_PART_CHARS`）、目錄與系統標題、包歷史界線；LegacyStore 先正規化異常時間再計數／切頁（ADR-0277）。 |

`session_scope_version` 舊列預設 0、公開投影不回傳、UPDATE 不提升（主人自己打開的記成 2，只影響查對話與自動想起）；聊天搜尋須同時驗精確靈魂歸屬，不能把 marker 當授權或逐則作者證明（ADR-0277）。所有 writer 一起升級；舊共享頻道不搬移、不續寫。

### 3-K. 資訊安全守衛層：本機小幫手（ADR-0312、ADR-0317、ADR-0320、ADR-0329、ADR-0338、ADR-0353、ADR-0399）

協議的準在 `ToukaProxy/src/models/local_bridge.py`；小幫手不能載入 Touka 的程式，所以 `ToukaLocal/touka_local/protocol.py` 另存一份，`tests/unit/test_local_protocol_parity.py` 核對兩邊相同。

| 項目 | SSOT |
|---|---|
| 通道的資料合約 | `ToukaProxy/src/models/local_bridge.py` |
| 誰拿得到工具 | `ToukaProxy/src/utils/local_bridge_gate.py` |
| 權杖比對 | `ToukaProxy/src/utils/local_bridge_token.py` |
| 工作佇列與期限 | `ToukaProxy/src/services/local_bridge.py` |
| 配對資料 | `ToukaProxy/src/services/local_bridge_pairing.py` |
| 決定的章、誰決定的 | `ToukaProxy/src/utils/local_bridge_signing.py`；小幫手另存一份 `ToukaLocal/touka_local/signing.py`，兩邊用同一組固定測資 |
| 開放請求的章（ADR-0320） | 同上兩檔的 `sign_open_request`（`act` 是 `request_open`，和清單的章不能互用）；小幫手核對在 `open_request_signature_ok` |
| 開放請求的驗章、停收、視窗時間 | `ToukaLocal/touka_local/open_request.py`（`OPEN_DECISION_SECONDS` 與 Touka 的同名常數由 parity 測試核對） |
| 開放名單回報的欄位、上限、不收的字元（ADR-0330） | `ToukaProxy/src/models/local_bridge.py` 的 `LocalFolderReport`、`MAX_REPORTED_FOLDERS`、`MAX_REPORTED_PATH_CHARS`、`UNSAFE_TEXT_PATTERN`（`services/local_bridge.py` 的結果名稱檢查也用它）；小幫手 `protocol.py` 另存一份，parity 測試核對 |
| 開放名單什麼時候回報、新舊怎麼比（ADR-0330） | 小幫手 `ToukaLocal/touka_local/folder_report.py`（`FOLDER_REPORT_SECONDS`）與 `grants.py` 的 `revision`、`snapshot()`；Touka `services/local_bridge.py` 的 `accept_report`、`folder_list`（`FOLDER_REPORT_MAX_AGE_SECONDS`）、`version_problem` |
| 縮小名單的章與驗章（ADR-0330 2b） | Touka `utils/local_bridge_signing.py` 與小幫手 `touka_local/signing.py` 的 `sign_revoke`（`act` 是 `revoke`，三方用同一組固定測資）；小幫手驗章與回報格式在 `touka_local/revoke.py`，縮小在 `grants.py` 的 `shrink`；Touka 怎麼讀回報在 `services/local_bridge.py` 的 `revoke_result_from`、`apply_revoke` |
| 資料夾裡的程式能不能上網（ADR-0383） | 準的那一份在小幫手 `ToukaLocal/touka_local/grants.py` 的 `Grant.network`（`grants.json` 第 2 版），`exec_records.py` 的「已關」記號（`network_closed`）在就是關著，壓過名單檔；主視窗第一次開放會是什麼由 `GrantBook.opens_online` 決定（從 Touka 送來的照視窗寫的，ADR-0384）；籠子能力只有 `cage_launch.py` 的 `OFFLINE`、`ONLINE`；回報欄位兩邊的 `protocol.py`、`models/local_bridge.py`（parity 測試核對）；Touka 只留小幫手說的，對不上是不確定（`services/local_bridge.py` 的 `_network_as_of`） |
| 從 Touka 送一整份工作區設定（ADR-0384） | 是不是變寬、要做什麼只由小幫手 `ToukaLocal/touka_local/workspace.py` 的 `what_to_do` 決定；同意之後只走 `grants.py` 的 `add`（一般的新開放）、`widen` 與 `cages.py` 的 `open_executable`；章在兩邊的 `sign_workspace`、`args_digest`（`act` 是 `request_workspace`，兩邊同一組固定測資）；期限 `WORKSPACE_DECISION_SECONDS` 兩邊各一份（小幫手 `workspace.py`、Touka `services/local_bridge.py`，parity 測試核對）；能用的小幫手版本 `helper_takes_workspace`（`models/local_bridge.py`；登記時和交出去那一刻都用它）。請小幫手建資料夾（ADR-0398）：位置能不能建只看 `grants.py` 的 `check_new_exec_folder`（什麼都不寫），真的建只在 `create_exec_folder`。Touka 這一側：送出前的檢查、做好了沒、確定沒做的代碼只在 `services/local_workspaces.py`（`workspace_seen` 是通道唯一的說法）；還不算數的靈魂只在 `services/local_workspace_wishes.py`（記憶體、一件），誰能用仍然只看名單檔 `services/local_folder_souls.py` |
| 電腦上的資料夾給哪些靈魂用（ADR-0376） | 名單檔與資料夾編號 `ToukaProxy/src/services/local_folder_souls.py`（`folder_key`、`LocalFolderSoulsStore`）；現在能不能用只問 `services/local_folder_access.py`（憑什麼能用只在 `basis_of`：名單，加上這段對話的專案，ADR-0378；`FolderPass`、`folders_for` 都從它來；列工具與附名單共用 `basis_ready` 問到的那一份，執行時一律重新問；哪些資料夾看得到檔案只在 `can_look`，照 `models/local_bridge.helper_shows_program_folders`），答案是 `utils/local_bridge_gate.MayUse`（可以、不可以、現在查不到）；變少之後馬上再看一次 `services/local_folder_recheck.py`；設定頁的給與拿掉 `services/local_folder_settings.py`；格式與上限 `models/local_folder_souls.py`；給靈魂看的 `<local_folders>` 在 `middleware/layers/local_folders.py` |
| 使用者電腦的設定什麼時候變了（ADR-0397） | 種類、每種能有的值、存什麼：`ToukaProxy/src/models/environment.py`（`ChangeKind`、`VALUES`、`EnvironmentChange`）；表、保留天數與上限、刪除：`utils/environment_changes_db.py`（`environment_seen` 上次的樣子、`environment_changes` 變動；沒有觸發器，刪對話的路徑要在同一個交易裡呼叫 `forget_strays`）；什麼時候算變了、誰改的、要告訴誰：`services/environment_record.py`，只有它寫；小幫手現在的樣子只問 `services/local_bridge.py` 的 `helper_now` 與 `folder_list`。任何能不能做的判斷不讀這兩張表（`tests/integration/test_environment_record_endpoints.py` 列出碰得到的檔案） |
| 設定改過了怎麼告訴靈魂（ADR-0397） | 句子、怎麼合、小提示 `environment_changed` 的參數、歷史裡「系統當時告知」那一行：只在 `ToukaProxy/src/utils/environment_note.py`（`_WORDS` 一版一份，舊版不能改，測試逐句釘住）；哪些對話會說、說到哪裡、`<local_folders>` 的 `(since …)`：`middleware/layers/environment_notice.py`（`hears_changes`、`line_of`、`since`）；固定的那句說明：`services/prompt_blocks.py` `build_harness_context`。畫面的中英文句子另外在前端 `chat.turn_notice.environment`，只看參數 |
| 已開放的直接回、包住上一層（ADR-0330 2b） | 小幫手 `touka_local/open_request.py` 的 `already_open`、`contained_by`、`MAX_CONTAINED_NAMES`（與 Touka `models/local_bridge.py` 的同名常數由 parity 測試核對）；Touka 怎麼讀在 `services/local_bridge.py` 的 `open_result_from` |
| 一定要帶信任 Origin 的端點 | `ToukaProxy/src/utils/csrf_guard.py` 的 `require_trusted_origin`（開放請求，以及舊的終端核准與拒絕，ADR-0033 修訂 2026-11-24；其他端點照舊 `verify_origin`；信任的來源是 ADR-0337 的 Touka 網頁名單） |
| 先確認是 Touka、poll 回覆的章（ADR-0353） | 通道鑰匙、鑰匙編號、`sign_hello`、`sign_poll` 在 Touka `utils/local_bridge_signing.py` 與小幫手 `touka_local/signing.py`（小幫手另有 `hello_proof_ok`、`poll_signature_ok`；三方用同一組固定測資）；章的標頭 `SIGNATURE_HEADER` 在兩邊的 `protocol.py`／`models/local_bridge.py`，parity 測試核對；打招呼的格式永久不變 |
| 打招呼只收本機的 Host（ADR-0353） | `ToukaProxy/src/utils/local_bridge_host.py` 的 `is_loopback_host` |
| 小幫手回報的租約（Touka 端，只供參考，ADR-0353） | `ToukaProxy/src/services/local_bridge.py` 的 `lease_active`（之後的閘門用它之外，派工當下還要另外嚴格查帳號）、`lease_seconds_left`、`request_end_lease`；給設定頁看的狀態在 `lease_view`；上限 `MAX_LEASE_SECONDS` 在 `models/local_bridge.py`，小幫手 `protocol.py` 另存一份 |
| 租約與程式的回報（只給人看，ADR-0353 PR 7a） | 欄位與上限：Touka `models/local_bridge.py` 的 `LocalRunReport`、`MAX_REPORTED_RUNS`、`MAX_REPORTED_ENDED`、`MAX_REPORTED_COMMAND_CHARS`，小幫手 `protocol.py` 另存一份（parity 測試核對）；什麼時候送、送什麼：小幫手 `run_report.py`，租約的樣子 `lease.py` 的 `tell`、程式 `runs.py` 的 `told_to`；Touka 收下與給設定頁看：`services/local_bridge.py` 的 `accept_run_report`、`lease_view`、`run_list`；從設定頁停：`services/local_runs.py` 的 `stop_from_page`；哪一版會回報：`helper_reports_runs` |
| 帳號標記（ADR-0353 PR 3c-2：帳號有沒有變、要不要收回本機租約） | 算法：`ToukaProxy/src/models/user.py` 的 `User.account_mark`；送給小幫手：`services/local_lease_signal.py` 的 `read_paired_account`（只准 `routers/local_bridge.py` 的 poll 用，`tests/unit/test_local_lease_signal.py` 釘住；閘門用嚴格判斷）；哪一版小幫手看得懂：`models/local_bridge.py` 的 `helper_reads_account`；還原的隨機編號 `restore_id` 由 `scripts/manage_backup.py` 寫 |
| 可以跑程式的位置規則（ADR-0353 PR 3b） | `ToukaLocal/touka_local/exec_locations.py` 的 `ExecLocations`；要讀的系統資訊由 `app.exec_location_sources` 注入，已知資料夾清單 `KNOWN_FOLDERS` |
| 曾經可以跑程式的位置、人看過的自動執行檔（ADR-0353 PR 3b、4e） | `ToukaLocal/touka_local/exec_records.py` 的 `ExecRecords`（`exec_revoked.json`，上限 `MAX_REVOKED_RECORDS`；`exec_baseline\`） |
| 走訪、上限、顯示哪幾筆、哪些算自動執行（ADR-0353 PR 3b、4e） | `ToukaLocal/touka_local/executable_scan.py` 的 `scan_folder`、`shown_items`、`accepted`（開放前與定期檢查共用）；`rules.py` 的 `auto_run_rank`、`COMMON_COMMANDS`；哪些資料夾算 git 倉庫、哪些設定不用看在 `git_files.py` |
| 定期檢查：什麼時候看、怎麼比、要人看的、停用（ADR-0353 PR 4e） | `ToukaLocal/touka_local/cage_watch.py` 的 `CageWatch`、`DriveWatch`；停用與「看過了」只有它叫得到（`grants.py` 的 `stop_using`、`accept_baseline`），`tests/lint/test_touka_local_boundary.py` 釘住 |
| 小幫手的租約（真正決定能不能跑的那一份，ADR-0353 PR 3c-1） | `ToukaLocal/touka_local/lease.py` 的 `LeaseBook`（`lease.json`；最長沿用 `protocol.py` 的 `MAX_LEASE_SECONDS`）；service 只拿得到 `LeaseSignal`；兩邊在 `service.py` 的 `connect_lease` 接起來 |
| 開租約的兩條路（ADR-0353 PR 3c-2、ADR-0398） | 都到 `LeaseBook.start_lease`，都要人在電腦上按。順便開的（0.20.0 起）：`workspace_window.py` 的同意視窗 → `lease_offer.py` 的 `LeaseOffers`（票和字是同一份 `LeaseOffer`），`tests/lint/test_touka_local_agreed_lease.py` 釘住。系統匣 → `ToukaLocal/touka_local/lease_panel.py` 的 `LeasePanel.ask_to_start`（確認框）→ `lease.py` 的 `LeaseBook.start_lease`（`StartTicket`）；`tests/lint/test_touka_local_boundary.py` 釘住 |
| 電腦上的圖：哪些算圖、一張多大、回報可以多大（ADR-0399） | 哪些算圖 `services/avatar_service.py` `detect_image`、單張 `services/project_images.py` `MAX_PROJECT_IMAGE_BYTES`、那一件的回報 `ToukaProxy/src/models/local_bridge.py` `MAX_PICTURE_RESULT_BYTES`；小幫手另存一份（`ToukaLocal/touka_local/operations.py` `_is_picture`、`protocol.py` `MAX_PICTURE_*`），`tests/unit/test_local_protocol_parity.py` 核對。哪一件可以比較大只由 `services/local_bridge.py` 的 `result_limit` 決定 |
| Touka 資料夾的權限怎樣算太寬、收緊的指令、多久看一次（ADR-0353 PR 4a） | `ToukaLocal/touka_local/touka_folder.py` 的 `FolderCheck`、`tighten_command`、`FolderWatch`；原始資料由 `winapi.file_access` 讀；租約從 `HelperService.lease_problem` 問 |
| 籠子的資料夾權限表、識別碼怎麼算（ADR-0353 PR 4b） | `ToukaLocal/touka_local/cage_folder.py` 的 `permission_table`、`cage_sid`；系統呼叫只在 `cage_api.py` |
| 籠子的紀錄、開放與收回的順序（ADR-0353 PR 4b） | `ToukaLocal/touka_local/cages.py` 的 `Cage`、`CageKeeper`；和開放名單一起存，只由 `GrantBook._save` 寫（`grants.json` 的 `cages`） |
| 跑程式的工作怎麼核對、順序（ADR-0353 PR 4c-1） | `ToukaLocal/touka_local/run_jobs.py` 的 `RunJobs`；指令與輸入內容收不收在 `cage_boot.py` 的 `check_command`、`check_names`；欄位與誰決定的在 `protocol.py` 的 `RUN_FIELDS`、`DECIDED_BY_RUN`；章在 `signing.py` 的 `sign_run`、`sign_run_confirm`（固定測資在 `test_local_helper_run_signing.py`，Touka 端 PR 6 用同一組） |
| 可以跑到什麼時候（ADR-0353 PR 4c-1、4d） | `ToukaLocal/touka_local/run_until.py` 的 `RunUntil`（新的與正在跑的各一個期限，`HOLD_SECONDS`）；三格各由 `LeaseBook`、`HelperService`、`FolderWatch` 寫；哪些籠子現在能跑（`RunCages`）只由 `GrantBook` 寫 |
| 要人按的指令：等著的內容、長度上限、視窗什麼時候自己關（ADR-0353 PR 4d） | `ToukaLocal/touka_local/run_request.py` 的 `RunRequest`、`check_askable`；`run_jobs.py` 的 `RunJobs.gone`、`RunJobs.start`。核准只有 `run_window.py` 的「核准」鍵叫得到，`tests/lint/test_touka_local_boundary.py` 釘住 |
| 靈魂寫的字怎麼給人看、要小心的地方、沒有跑的原因（ADR-0353 PR 4d） | `ToukaLocal/touka_local/run_text.py`；視窗、清單都用這一份 |
| 靈魂的程式：開始、停止、輸出、收乾淨（ADR-0353 PR 4c-2） | `ToukaLocal/touka_local/runs.py` 的 `Runs`；名額、保留多少、多久看一次的數字都在這裡。結束 Job、恢復執行各只有一處，`tests/lint/test_touka_local_boundary.py` 釘住 |
| 籠子程式怎麼開（ADR-0353 PR 4c-2） | `ToukaLocal/touka_local/cage_launch.py` 的 `Launcher`、`Desks`、`OFFLINE`／`ONLINE`（能力）、`environment`；啟動的那一行與 Python 的補丁在 `cage_boot.py` 的 `start_line`、`PYTHON_PATCH`；籠子只能讀的資料夾、要跑的位置在 `cage_folder.py` 的 `SharedFolder`、`place_to_run`；權限表的位元組在 `acl.py`；系統呼叫只在 `cage_launch_api.py` |
| 籠子停乾淨了沒（ADR-0353 PR 4c-2） | `ToukaLocal/touka_local/cage_sweep.py` 的 `sweep`；系統呼叫只在 `cage_sweep_api.py`（只有它能結束 Job 以外的程式） |
| 跑程式的紀錄（ADR-0353 PR 4c-2） | `ToukaLocal/touka_local/run_records.py` 的 `CageRuns`（`cage_runs.json`）與 `RunLog`（`runs` 資料夾） |
| 小幫手能呼叫的 Win32 函式與 DLL（ADR-0353 PR 3b、4b） | `tests/lint/test_touka_local_win32_allowlist.py` 的 `ALLOWED`（`winapi.py`、`cage_api.py` 各一份） |
| 核准前的預覽 | `ToukaProxy/src/services/tool_previews.py`（註冊表 `PREVIEWERS`） |
| 小幫手沒做成時的說法 | `ToukaProxy/src/services/local_bridge_results.py` |
| 風險下限 | `ToukaProxy/src/models/safety.py` 的 `MIN_TOOL_RISK` |
| 小幫手的底線與總量 | `ToukaLocal/touka_local/floors.py`（數字只在這裡，協議改不到） |
| 小幫手能用的模組與 Tcl 窄口（ADR-0312、ADR-0338） | `tests/lint/test_touka_local_boundary.py`（允許清單；只有 `touka_local/tray.py` 能叫 `tk systray`、`tk sysnotify`）；按鈕指令名稱的執行時核對在 `touka_local/tray.py` 的 `_checked` |
| 系統匣的字（ADR-0338） | `ToukaLocal/touka_local/view.py` 的 `TRAY_*`、`_TRAY_SHORT`、`_TRAY_ORDER`、`tray_tooltip`、`tray_notice` |
| 小幫手要安裝的檔案、版面與格式的號碼 | `ToukaLocal/manifest.json`（`local_helper_pins.py --write` 從原始碼產生）；`LAYOUT` 在 `touka_local/versions.py`，`STATE_FORMAT`、`SECURITY_LEVEL` 在 `touka_local/__init__.py`；怎麼讀與核對只有 `versions.py` 一份（ADR-0358）；`install.ps1` 的雜湊清單由 `scripts/local_helper_pins.py` 產生，測試核對（ADR-0329） |
| 小幫手發布給使用者的是哪一版 | `ToukaLocal/release.json`（`local_helper_pins.py --commit … --release …` 產生）；README 那一行指同一個 commit；能不能發布看 `touka_local/__init__.py` 的 `RELEASABLE`（ADR-0358） |
| 一行指令的樣板、釘住的 Python | 樣板在 `scripts/local_helper_pins.py` 的 `ONE_LINE_TEMPLATE`（README 只能有一份）；Python 版本、網址、sha256 在 `ToukaLocal/install.ps1` 頂端（ADR-0329） |
| 開機啟動的位置 | `ToukaLocal/install.py` 的 `_STARTUP_FOLDER`，小幫手 `settings.py` 的 `STARTUP_FOLDER` 另存一份，測試核對（ADR-0329） |

### 3-K. 資訊安全守衛層：專用空間（ADR-0332）

| 項目 | SSOT |
|---|---|
| 專用空間的位置（錨點） | `ToukaProxy/src/config.py` 的 `TOUKA_PROJECTS_DIR`（compose 設）→ `services/isolation/profiles.configured_projects_root()` → `SandboxLayout.projects_root`；資料夾名 `services/isolation/executor_session.PROJECT_ROOT_NAME`。不跟著工作區設定 |
| 上層的專案碰不碰得到裡面（2026-12-30） | ToukaMemory `utils/zone_paths.space_closed_to`、`ProjectSpace`；位置經 `resource_manager._zone_roots` 帶進 `ZoneRoots.space_root`。問的地方：`core_file_ops._place`、`no_follow._walk_dir`、`ResourceManager._git_root`／`_zone_checked`／`read_project_rules_file`／`tree_entries`（起點）。指令：`services/isolation/project_space.contains_space`（問 `ProjectSpace.is_under`），`status.level_for` 與 `agent_command.command_scope` 用它，層級 `none`、原因 `contains_project_space` |
| 結構層（在不在、被拒的原因） | `services/isolation/project_space.structural_scope`（純函式；原因常數在同檔）、`is_project_folder` |
| 執行層（執行器、READY 的專案根、掃描、在場） | `services/isolation/status.IsolationMonitor.level_for(..., attended)` 的 `_dedicated_level`、`_dedicated_executor_issue` |
| 被拒時的政策與給模型的訊息 | `models/safety.PROJECT_SPACE_DENY_PREFIX`、`_refused_project`；`services/isolation/policy.denial_text` |
| 專案指令的 profile 與 runner 的最後一道 | `services/isolation/profiles.build_project_command_profile`（只有執行器位置）；`runners.ProfileSource.dedicated` |
| 執行器端的專案根與 kind | `services/isolation/executor_server.checked_project_root`；`executor_session.KIND_LAYOUT["project"]`、`PROJECT_KIND` |
| 登記規則與順序、清 HOME | `services/isolation/project_binding`（`binding_lock`、`prepare_binding`、`forget_bindings`、`clear_owned_projects`）；清除經 `home_wipe.wipe_project_home` |
| 資料夾上一位主人是誰、誰能再登記（2026-12-30） | 表 `ui_sessions.db` 的 `project_folder_owners`，讀寫只在 `utils/folder_owners_db.py`；會放開專案資料夾的寫入（存專案、刪專案、`clear_projects_owned_by`）在同一個交易裡叫 `note`，啟動時 `note_registered` 把登記著的都記一次；存的是資料夾名稱；誰能登記是 `project_binding._kept_from` |
| 底線的掛載證明 | `utils/hard_floor.mounts_separate` 的 `project_space` 參數（呼叫端 `_project_space()`） |
| 列樹的排版與預設隱藏 | ToukaMemory `utils/no_follow.render_tree`、`LIST_HIDDEN`、`tree_lines`；專案檔案清單頁、技能附檔清單經 `ResourceManager.tree_entries`（`max_entries` 限走訪與每個資料夾讀幾個名稱，`report` 回報列不完整） |
| 專案頁的原因說明 | `ToukaChat/src/lib/project_save_wording.ts`（`projectSaveFailureText`） |
| 下載專案的上限、略過規則與報告（PR B） | `services/project_download.py`（`MAX_*`、`SKIP_*`、`REPORT_NAME`、同時一個的 `_DOWNLOAD_SLOT`）；名稱的判斷、比對鍵與顯示 `utils/archive_names.py`（`name_problem`、`case_key`、`shown`；Windows 名稱與 `.git` 寫法的底層判斷在 `utils/repo_paths.py`）；名單 `utils/git_index.read_index`（index 的原因常數在同檔）；讀名單與走訪 `ResourceManager.read_git_index`、`project_walk`（`no_follow.walk_select_pruned`）；`.env` 判定 `utils/hard_floor.is_env_file_name` |
| 下載的權限 | `routers/ui_sessions._can_download_project`（比讀取窄）；資料夾只屬於這個專案 `project_binding.owns_folder` |
| 送完就刪的回應、zip 的時間範圍 | `utils/temp_file_response.TempFileResponse`；ToukaMemory `utils/no_follow._zip_time`（`zip_open_file` 共用） |
| 下載的說明與檔名 | `ToukaChat/src/lib/project_download.ts`（`projectDownloadFailureText`、`projectDownloadFileName`）；呼叫 `hooks/useProjects.downloadProject` |

### 3-K. 資訊安全守衛層：子代理在專案裡跑指令（ADR-0333）

| 項目 | SSOT |
|---|---|
| 窄開關（派出時算一次）與 ctx 欄位名 | `utils/presence.subagent_project_commands`（模式用 `auth_mode.AUTO_MODES`）；`SUBAGENT_PROJECT_COMMANDS`、`PARENT_SESSION_ID`、`PARENT_STREAM_ID`、`PARENT_IDENTITY`；寫入只在 `tools/subagent_tools._mark_subagent_run`（`_subagent_scope` 算；派出前 `_wait_reason` 決定要不要同步：能跑指令或能改專案就同步，ADR-0341 修訂） |
| 指令算不算有人在場 | `utils/presence.commands_attended`（`policy._decide`、`terminal.execute_command` 用） |
| 派它的那一輪還在不在 | `services/parent_turn`（`current_stream_id`、`turn_active`、`parent_turn_active`、`subagent_turn_over`、`ParentTurnEndedError`）；這一輪自己的編號 `presence.TURN_STREAM_ID`，只由 `dispatcher.dispatch_request` 建好串流緩衝後寫；底層 `stream_buffer_service.is_stream_active` |
| 政策的拒絕與原因 | `models/safety._subagent_command_denial`、`SUBAGENT_COMMAND_TOOLS`、`SUBAGENT_DENY_PREFIX` 與原因常數；子代理只在專用空間的專案 `services/isolation/policy._decide`；`PARENT_TURN_ENDED` 在 `utils/presence`；給模型的說法 `services/isolation/policy.denial_text` |
| 審查員送不送、記在誰身上 | `services/auto_reviewer.ReviewRequest.subagent_command`；`services/tool_executor._review_identity`；擋下次數算在哪一格見 `auto_reviewer.breaker_cell_for`（ADR-0354） |
| 專案規則檢查（只把放行改成轉人；禁令 70、ADR-0340 E3） | `services/auto_reviewer`（`RULES_SYSTEM_PROMPT`、`RULES_SCHEMA`、`_check_rules`、`AutoReviewer._apply_project_rules`、`ReviewRequest.project_lookup`）；這一輪的專案 `services/isolation/policy.session_project_id_strict`（讀不到丟例外，`project_rules_db.read_session_project`）；規則欄位與上限 `utils/project_rules_db`（`MAX_REVIEWER_RULES_CHARS`、`RULES_ALLOWED_SPACING`、`read_reviewer_rules`、`write_reviewer_rules`）；看不見的字元 `utils/hidden_text`（`has_hidden_characters`、`remove_hidden_characters`）；誰能改 `services/authorization_gateway.can_edit_project_reviewer_rules`；匯入的檔名與讀上限 `utils/project_rules_file`、讀檔 `resource_manager.read_project_rules_file` |
| 那一輪結束時收指令 | `tools/subagent_tools._TurnCommands`；`tools/terminal.stop_agent_commands(..., error=)`；登記表的鎖 `process_registry.ProcessRegistry._agent_lock` |

### 3-K. 資訊安全守衛層：登入憑證綁後端（ADR-0297）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaChat/src/lib/connections.ts` 的 `cardFor` | 憑證只送回發它的後端；`fetchTouka`、`fetchChatStream`、`captureRequestScope` 都經它取卡。`getAccessToken()` 只回答「手上有沒有卡」，不能拿來送出。 |
| `ToukaChat/src/lib/connections.ts` 的 `activeConnectionOf`、`activeProxyUrlOf`、`normalizeProxyUrl` | 一份清單裡哪一筆決定後端、會連到哪個網址、兩個網址是否同一台的唯一判斷。 |
| `ToukaChat/src/lib/connections.ts` 的 `publishConnections`、`keepActiveProxy` | 前者是寫入清單並通知的唯一入口（先寫再發）；後者讓後端的清單不能改掉這個瀏覽器的網址。兩者經手的清單金鑰都只有遮罩（`maskConnectionKeys`，見上方「瀏覽器連線清單的金鑰遮罩」）。 |
| `ToukaChat/src/hooks/settings/useConnectionSettings.ts` 的 `switchProxy` | 設定頁換後端的唯一入口：確認、探測、向舊後端登出、切換；清單不送給任何後端。沒有入口的 `/connections` 舊頁打網址仍到得了，它只走 `publishConnections`，由 `AuthContext` 登出。 |
| `ToukaChat/src/lib/healthResponse.ts` 的 `validHealth` | `/v1/health` 回應形狀的唯一判斷，系統狀態與換網址前的探測共用。 |

### 3-K. 資訊安全守衛層：刪掉的靈魂留下的東西（ADR-0326）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/agent_spellings.py` 的 `legacy_spellings`、`is_same_agent` | 一個名字的兩種寫法（`<id>`、`ToukaSoul<id>`；DebugAgent 兩格都是自己）。對話查詢、清排程、清身分對照都用它，SQL 照舊固定 `IN (?, ?)`。`is_same_agent` 比兩個編號是不是同一個代理人（兩邊都可以帶前綴，只差大小寫的是另一個），靈魂挑自己的機器人用它。 |
| `ToukaProxy/src/services/agent_leftovers.py` | 清掉以名字為鍵、靈魂刪了還留著的東西：建立時 `clear_for_new_soul`（排程→電腦上能用的資料夾〔ADR-0376〕→機器人→身分對照→統計→對話→封存與個人空間〔ADR-0328〕，失敗就不建立）；自訂模型建立與改名前 `clear_for_new_custom_model`、刪除後 `release_after_custom_model_delete`（PR 3a，只做對話）、刪除時 `remove_stats_on_soul_delete`、鎖內取消註冊之後的 `release_sessions_on_soul_delete`（PR 3a）與鎖外的 `clean_up_after_delete`（機器人一律停用→排程→等機器人停下來，沒清成的回給 `skipped`；PR 1 時叫 `remove_schedules_after_delete`）（15 秒，不往外丟）。系統用的排程橋只在這裡建。 |
| `ToukaProxy/src/services/resource_manager.py` 的 `get_retired_dir`（`RETIRED_DIR_NAME`）、`retire_legacy_dir` | 退役資料夾 `data/retired` 的唯一來源與唯一寫入者（ADR-0328）：建立靈魂時把殘留的 `legacy/<名字>` 不跟隨連結地搬到 `retired/legacy/<毫秒時間>-<名字>`；`is_protected_path` 擋代理人寫入；備份清單 `manage_backup.SANCTUARY_FOLDERS` 收它。什麼時候搬由 `agent_leftovers` 決定。 |
| `ToukaMemory/src/memory_server/utils/no_follow.py` 的 `move_entry_no_follow` | 不跟隨連結的跨資料夾搬移（只改名、不複製，ADR-0328）；`rename_entry_no_follow` 是它的同資料夾版本。 |
| `ToukaProxy/src/utils/async_db.py` 的 `release_agent_sessions`、`former_agent_id` | 舊對話解除綁定的唯一入口（ADR-0326 PR 3a）：一個交易刪掉靈魂自己的頻道、其他對話與家的標記解除綁定（`former_agent_id` 記原名字）、回報位置刪掉、前情與換家紀錄設失效；`former_agent_id` 只由它寫。什麼時候呼叫由 `agent_leftovers` 決定（刪除靈魂、刪除自訂模型、建立靈魂、建立與改名自訂模型）。前端顯示原本對象的唯一定義是 `ToukaChat/src/lib/session_tree.ts` 的 `formerAgentName`。 |
| `ToukaProxy/src/services/bot_service.py` 的 `disable_bots_for`、`stop_adapters`、`locked`、`flatten_agent_id`、`disable_bound` | SNS 機器人的唯一停用入口（PR 2）：鎖內嚴格讀 `bots.json`、純函式 `disable_bound` 關掉綁著兩種寫法的條目、正在跑的標 `retired` 並移出執行清單（沒有 await），再由 `stop_adapters` 平行停（各自 `BOT_STOP_SECONDS`）。`locked()` 是 `bots.json` 讀改寫的程序內鎖，設定頁的讀取遷移、存檔與停用共用；`flatten_agent_id` 是舊格式 `agent_id` 攤平的唯一定義（從 `routers/bots.py` 搬來）。閘道看 `BaseSNSAdapter.retired` 拒絕停用的機器人。 |
| `ToukaProxy/src/services/mission_boards.py` 的 `is_unclaimed`／`new_board_unclaimed` | 「這個名字沒人用」的唯一判斷，清看板與清殘留共用。 |
| `ToukaProxy/src/services/permission_service.py` 的 `edit_identity_map`、`remove_agent_overrides` | 身分對照的唯一寫入口：行程鎖內重讀磁碟、改、原子寫入、立刻重載。檔案讀不到或不是物件時，`edit_identity_map` 把 None 交給呼叫端決定（`remove_agent_overrides` 不寫；`/identity` 存檔照寫管理員送來的內容）。 |

### 3-K. 資訊安全守衛層：SNS 外人叫得到的靈魂（ADR-0327）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/sns_reach.py` 的 `sns_may_reach` | 機器人綁的靈魂的外人能不能叫到某個靈魂：同一個靈魂可以，否則來源要恰好一位人類擁有者、而且這位也擁有目標。閘道「不加 @ 轉給別的靈魂」與群聊分發器共用。和 `authorization_gateway.shares_human_owner` 不同（多了同一個靈魂、來源恰好一位擁有者），不能互相替代。 |
| `ToukaProxy/src/models/context.py` 的 `PipelineContext.sns_soul` | 只由 SNS 閘道寫入（機器人綁的靈魂，正式化過）；群聊沒有呼叫者身分時的檢查依據，有身分時不讀。 |
| `ToukaProxy/src/services/dispatchers/group.py` 的 `_refusal` | 群聊名單的唯一放行判斷：有身分用 `can_drive_soul`，沒有身分照 `sns_soul` 用 `sns_may_reach`，兩者都沒有就不派發。 |
| `ToukaProxy/src/utils/sns_address.py` 的 `MENTION`、`group_mentions_only`、`without_addresses` | 外人訊息裡什麼算點名的唯一規則（2026-12-25）：要在群聊白名單裡、同一個靈魂只算第一次；找名字之前拿掉信箱與網址。別名用的字和群聊解析共用 `group_member_view.ALIAS_CHAR_CLASS`。 |
| `ToukaProxy/src/services/sns_gateway.py` 的 `_route`、`_named_soul` | 外人訊息由誰回答的唯一判斷，排隊前後各算一次、不同就拒絕；換到別的靈魂只有 `sns_may_reach` 這一條路，其他一律由機器人自己的靈魂回答。裡面沒有 `await`，排隊前也不要加，否則先後順序會亂。 |
| `ToukaProxy/src/services/reply_in_flight.py` 的 `in_turn` | 外人訊息與送出的排隊（同一把鍵一次 `at_once` 個，平常是一個；照先來後到；最多等 `TURN_WAIT_SECONDS`，`patient` 的一直等）。順序固定是「人 → 對話 → 名額 → 送出」，不要反過來。名額＝一台機器人同時最多回幾則（`sns_gateway.MAX_REPLIES_AT_ONCE`），照平台與機器人綁的靈魂算，不跟著機器人物件。平台套件要同時交出多則才排得到（Telegram 的 `concurrent_updates`）。`total()` 給 `active_work`（含排隊中的），`is_replying` 給換家交接（只算正在回的）。 |
| `ToukaProxy/src/services/bot_service.py` 的 `send_external_message` | 靈魂主動發訊息的唯一出口：只挑綁著這個靈魂的機器人（`is_same_agent`），沒有就不送；送到一半那台停用就停下。 |
| `ToukaProxy/src/utils/sns_split.py` 的 `split_message` 與 `ToukaProxy/src/protocols/sns_base.py` 的 `send_parts` | 太長的訊息怎麼切、最多幾段（`MAX_SNS_PARTS`）、照順序送、送到幾段（`SentParts`）；各平台只寫 `_send_text` 與 `max_chars`。連不上再試的間隔也在 `sns_base.py`（`retry_waits`）。 |

### 3-K. 資訊安全守衛層：存好的金鑰（ADR-0361 決定 14 修訂）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/stored_credentials.py` 的 `same_destination`、`mcp_secret_would_move` | 補回存好的金鑰之前，「去處變了嗎」的唯一判斷（純函式）：連線存檔、MCP 設定頁存檔、MCP Hub 更新、設定匯入、設定頁換廠商網址（`env_line.keys_to_reenter`）共用。新的「遮罩換回原值」入口也要先問它。前端 `ToukaChat/src/lib/connectionEdit.ts` 的 `sameDestination` 只決定要不要先提醒，不是判斷依據。 |
| 同檔的 `restore_masked`、`has_masks` | 遮罩換回原值；找不到原值時回名稱，由呼叫端拒絕或列出，不補空字串。 |
| 同檔的 `mask_mcp_entry`、`mask_url`、`mask_args` | MCP 條目與網址給人看的樣子：設定頁與匯出檔共用，匯出檔遮得更多。金鑰的名稱與形狀仍以 `utils/secrets.py` 為準，這裡只補標頭、參數與網址的位置。 |
| 同檔的 `entry_secrets` | MCP 錯誤訊息要遮的實值（環境變數、寫死的標頭、帶金鑰的參數），`protocols/manager.py` 用；遮的動作仍是 `utils/mcp_secrets.py`。 |

### 3-K. 資訊安全守衛層：開發者通道（ADR-0335）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/services/dev_channel_store.py` 的 `dev_channel_dir`、`get_dev_channel_store` | 通道資料位置（`data/dev_channel/`）與唯一讀寫者：讀不拿鎖、不建資料夾；寫在 `AsyncFileLock` 裡原子置換、不跟隨連結；壞檔改名留著。開關、開啟者、憑證雜湊也在這裡（`state.json`）；開關與開啟者在鎖裡檢查，開發者的標狀態、發公告在鎖裡再確認開關與憑證沒換（PR 1b）。 |
| `ToukaProxy/src/models/dev_channel.py` | 長度、次數、存量上限的常數；`tools/contracts.py` 與存檔邏輯都引用，不重寫數字。 |
| `ToukaProxy/src/utils/dev_channel_gate.py` 的 `channel_soul`、`conversation_excluded` | 誰能用通道的唯一判斷（列出、執行、提醒都用它）；無痕、群聊、SNS 的排除條件失敗紀錄也共用。 |
| `ToukaProxy/src/utils/tool_outcome.py` 的 `result_counts_as_success` | 工具結果算不算成功：畫面、hook、失敗紀錄共用（原本寫在 `tool_executor` 裡）。 |
| `ToukaProxy/src/utils/dev_channel_redact.py` 的 `redact_report_text` | 回報與失敗片段存下前的遮罩；金鑰形狀用 `secrets.mask_found_secrets`（沒貼完整的私鑰從開頭標記遮到最後，掃不完就整段不給）。 |
| `ToukaProxy/src/services/dev_channel_failures.py` | 最近工具失敗（只在記憶體，以靈魂與對話分開）；只由 `react_core.run_react_loop` 寫。 |
| `ToukaProxy/src/services/dev_channel_auth.py` 的 `require_dev_channel_token` | 開發者入口唯一的閘：開關檔讀檔出錯時不判斷憑證、一律 503 `DEV_CHANNEL_BUSY`；其餘憑證錯 401、開關關著或開啟者已不是啟用中的管理員 404；只回開關狀態，不產生身分。 |
| `ToukaProxy/src/services/authorization_gateway.py` 的 `is_active_admin` | 開啟者現在是不是啟用中的管理員（開發者閘與 `owned_only_by_active_admin` 共用）。 |
| `ToukaProxy/src/utils/hidden_text.py` 的 `has_hidden_characters` | 看不見的字元（控制、格式、私用、代理對、未指派、行與段落分隔）判斷；開發者通道的公告與對象用它拒收；審批卡用單字判斷 `is_hidden_character` 決定哪些字畫成記號（`utils/card_text`，ADR-0346）。另有兩份同樣的類別清單：命令列小工具（只用標準函式庫）與設定頁的 `ToukaChat/src/lib/visible_text.ts`（兩者再加變體選擇符，用來顯示時跳脫）；`test_dev_channel_cli.py` 與 `test_dev_channel_visible_text_sync.py` 比對三份一致。同檔的 `escape_hidden` 是 git 工具的顯示跳脫（見「靈魂看 git 的工具」那列）。 |
| `ToukaProxy/src/services/active_work.py` 的 `active_work_counts` | 正在跑的工作數量（八類加合計；`waiting` 是等這一輪收尾才開跑的心跳，心跳從開跑就算進 `activities`，ADR-0393；串流含還沒開始串流的網頁請求，SNS 含排隊中的外人訊息；要在事件迴圈上呼叫）；開發者入口與遊戲開發期間更新 Docker 前的檢查都用它，各類數字只從各自的登記表算。 |

### 3-K. 資訊安全守衛層：只信任 Touka 自己的網頁（ADR-0337）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/ui_origin.py` 的 `is_ui_origin`、`UI_ORIGIN_POLICY` | 哪些網頁算 Touka 自己的唯一判斷：本機或私網、開在 Touka 網頁埠（`CHAT_PORT`，沒設就是 `DEFAULT_UI_PORT`），加上明確設定的 `UI_DEFAULT_URL` 與 `ALLOWED_ORIGINS`。CORS（`middleware/ui_origin_cors.py` 的 `UiOriginCORSMiddleware`）與 `csrf_guard` 的 `verify_origin`、`require_trusted_origin` 都用它，不另外列名單。`UI_DEFAULT_URL` 有沒有明確設定只看 `explicit_ui_default_url`。 |
| `ToukaProxy/src/utils/ports.py` 的 `parse_port`、`url_port`、`WEB_SCHEMES` | 設定值與網址裡的埠號（範圍上限沿用 `sandbox_kernel/spec.py` 的 `MAX_PORT`；`url_port` 不補預設埠）；名單與隔離層 `profiles.blocked_ports` 共用。`WEB_SCHEMES` 是 http／https 沒寫埠時的預設埠，網頁來源名單與通行密鑰來源（ADR-0352）共用。 |
| `ToukaChat/src/lib/framed.ts` 的 `isFramed` | 網頁有沒有被放在框裡（不分來源）；`components/security/FrameGuard.tsx` 在模組載入時用它決定要不要掛上整個網頁。正式映像另由 `ToukaChat/public/serve.json` 回不准框住、頁面裡的框不能換網址的標頭（2026-12-08 起 `frame-src 'none'`，ADR-0337 修訂）；它是網頁標頭的唯一來源，實際驗證的網頁伺服器（`e2e-real/lib/static_web.ts`）也照它加。 |

### 3-K. 資訊安全守衛層：登入次數與重打密碼（ADR-0380）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/client_source.py` 的 `client_source` | 登入與註冊的次數照哪個來源算的唯一判斷（純函式）：連線的位址，IPv6 照前 64 位元；`CLOUD_MODE` 開著、連進來的是私網或本機，而且代理寫的兩個標頭一致時才看標頭。別處要照來源計次也用它，不要自己讀標頭。 |
| `ToukaProxy/src/utils/rate_limiter.py` 的 `RateLimiter`、`take` | 一段時間內幾次的計數（只在記憶體、只在事件迴圈上用）。好幾格要「都還沒滿才各記一次」用 `take`；先記次數再做事。 |
| `ToukaProxy/src/services/password_work.py` 的 `confirm_password`、`count_password_attempt` | 「再打一次密碼」的唯一入口與共用的次數（`PASSWORD_RETRY_MAX`、`PASSWORD_PLACE_FACTOR`、`PASSWORD_RETRY_WINDOW_SEC`）：照登入的那一處算，驗完重讀帳號。端點不直接呼叫 `verify_password`；改密碼在寫入的鎖裡核對，只用後者。登入與註冊的格子在 `routers/auth.py`。 |
| 同檔的 `run_password_work`、`run_password_retry` | 含 bcrypt 的工作一律在專用的執行緒跑，不在事件迴圈上算：登入與註冊兩條、重打密碼一條，各排各的。計數器不能跨執行緒，要先記好再呼叫。 |
| `ToukaProxy/src/services/auth_service.py` 的 `require_unchanged` | 驗完密碼之後，帳號和登入是不是還和驗的時候一樣（被刪、停權、換了密碼、登出就 401）的唯一一份；`confirm_password` 與 `UserService.change_own_password` 共用。 |
| `ToukaProxy/src/services/auth_service.py` 的 `refresh_token_place` | 續期次數的鍵：這張續期卡是哪一處登入。 |
| `ToukaProxy/src/services/registration.py` 的 `registration_open`、`refuse_if_registration_closed`、`save_registration` | 能不能自己註冊帳號的唯一判斷與寫入（ADR-0381）。管理員的選擇在 `${TOUKA_CONFIG_DIR}/registration.json`（格式 `models/user.RegistrationSetting`），沒有檔才照 `CLOUD_MODE`；讀不懂回 `None`、當作關。**不要附 `.example`**：啟動補檔等於替人選過。不在設定匯出裡，備份會帶。 |
| `ToukaProxy/src/routers/auth.py` 的 `PROFILE_NAME_MAX_CHARS`、`PROFILE_URL_MAX_CHARS`、`PROFILE_BIO_MAX_CHARS` | 自己改個人資料時每一欄的上限（ADR-0381），設定頁 `profile_too_long` 的數字跟著它（輸入框不放 `maxLength`）。不要寫在 `User` 上：已經存了超長內容時，整份帳號檔會讀不進來。 |

### 3-K. 資訊安全守衛層：本人驗證（ADR-0352）

| 來源 | 責任與使用邊界 |
|---|---|
| `ToukaProxy/src/utils/step_up_policy.py` | 常數（票與登記期限、恢復碼數量與長度、TOTP 參數、兩層暫停門檻與上限、恢復嘗試上限、`STEP_UP_TICKET_HEADER`；1b：`WEBAUTHN_*`（RP ID、challenge、期限、把數、大小上限、限速）、`RECOVERY_PENDING_TTL_SEC`、`RECONFIRM_TTL_SEC`、`RESET_REQUEST_DIRNAME`、`RESET_REQUEST_MAX_AGE_SEC`；2a：`VIEW_WINDOW_SEC`、`ACTION_WINDOW_SEC`、`STEP_UP_ENROLLMENT_OPEN`、`DIGEST_CONTEXT_HEADERS`、`STEP_UP_ATTEMPTS_*`）與純判斷：期限（存發出時間）、暫停、計算窗、請求摘要、表單判斷、恢復碼、一次性憑證、TOTP 秘密封存、通行密鑰接受的來源 `webauthn_origins`。只在這裡定義 |
| `ToukaProxy/src/utils/totp.py` | RFC 6238 的產生、核對（回傳對上的時間步）與 `otpauth://` 網址 |
| `ToukaProxy/src/utils/step_up_routes.py` | 路由驗證等級表（ADR-0352 PR 2a）：`StepUpLevel`、`ROUTE_LEVELS`（鍵是端點函式的模組加名稱）、端點裡再升級的 `UPGRADES_IN_ENDPOINT`、「只影響自己」的 `SELF_ONLY_ROUTES`。只在這裡定義；守衛 `tests/unit/test_step_up_route_levels.py` 列舉正式 app 的路由核對 |
| `ToukaProxy/src/services/authorization_gateway.py` 的 `step_up_gate`、`fresh_request_from`、`require_fresh_now` | 全 app 的驗證閘（掛在 `FastAPI(dependencies=...)`）；從請求取當下驗證要看的欄位的唯一一份；端點裡依內容升級成當下驗證 |
| `ToukaProxy/src/services/identity_service.py` 的 `classify_bearer`、`decode_bearer` | Bearer 卡的分類（人類、代理、首裝卡、無效）的唯一一份，`verify_token` 與驗證閘共用；人的登入卡查不到帳號就是無效（ADR-0380）；`decode_bearer` 是驗證閘解卡用的（選項和 `verify_token`、`get_current_user` 一致）。「系統已認領」是 `auth_service.users_claimed` |
| `ToukaProxy/src/models/step_up.py`、`models/user.py` | users.json 的本人驗證欄位：每處的 `verified_at`、失敗與暫停、恢復嘗試、`fresh_ticket`；帳號層 `User.step_up`。`UserOut` 不帶出 |
| `ToukaProxy/src/services/step_up_service.py` | TOTP 的登記、確認、驗證、恢復，重發恢復碼、移除 TOTP、關閉、單次票、狀態（經 `_atomic_users_write`）；當下驗證的判斷 `require_fresh_now`（驗證閘、依賴與端點升級共用；讀 users.json 出錯一律拒絕）、時間窗 `require_recent`、有管理員登記後沒打開的帳號受限 `enrollment_blocks`（2a D6）；帳號之間的規則 `check_global_change`（2a 起看管理員、回 1126；管理員對使用者的寫入、還原、下載備份、寫 `.env`）、還原中的旗標 |
| `ToukaProxy/src/services/step_up_core.py` | 本人驗證服務共用的唯一一份：`FreshVerification`（帶票的方式版本）、已登記 `is_step_up_enrolled`、能用的 `usable_totp`／`usable_keys`／`has_usable`、恢復進行中 `recovery_until`、失效規則 `methods_changed`／`turn_off`／`remove_or_turn_off`（ADR-0352 第 15 點的表）、失敗與暫停、恢復的前半段 |
| `ToukaProxy/src/services/step_up_webauthn_service.py`、`step_up_reconfirm_service.py`、`step_up_reset_service.py` | 通行密鑰的登記、驗證、恢復、重試、移除；重新確認還原帶回來的方式（兩步）；管理員重設請求的寫入與 Proxy 啟動時套用（`apply_step_up_reset_requests`，只在 `main.py` 的 lifespan 呼叫） |
| `ToukaProxy/src/utils/webauthn_ceremony.py` | 唯一匯入 py_webauthn 的模組（測試釘住）：選項、登記與驗證的核對；補套件不做的 `crossOrigin`、`credential_id` 長度、RSA 長度檢查；任何例外都轉成失敗 |
| `ToukaProxy/src/utils/env_line.py` 的 `breaks_env_line`、`safe_env_value`、`safe_model_name`、`merge_env_text`、`effective_values`、`keys_to_reenter` | 寫進 `.env` 的鍵與值：兩個讀者（python-dotenv、Docker compose）都讀成同一行、同一個設定（設定精靈的請求模型與 `SetupService.apply` 經 `setup_value_problem`、設定頁 `EnvUpdate`、換嵌入模型的請求模型與 `apply_switch` 都用它）；`merge_env_text` 算出整份新內容，設定精靈與設定頁一次換檔；`keys_to_reenter` 看設定頁換廠商網址時，哪幾把存好的金鑰會跟過去、哪幾家填的網址重開後不會生效（`effective_values` 照重開的讀法讀檔） |
| `ToukaProxy/src/services/authorization_gateway.py` 的 `require_fresh_verification`、`acting_user_id` | 當下驗證的唯一依賴（只從請求取出欄位，交給 `check_fresh_request`）；帳號之間的規則找執行者（Bearer 的 `sub`） |
| `ToukaProxy/src/core/security.py` 的 `AuthSecretManager.is_persistent` | 認證金鑰下次重啟還是不是同一把（不是就拒絕登記 TOTP；`.env` 存不存在看 `config.env_file_exists`） |
| `ToukaProxy/scripts/manage_backup.py` 的 `scrub_step_up_verification`、`STEP_UP_SESSION_FIELDS`、`STEP_UP_USER_FIELDS`、`STEP_UP_MERGE_FIELDS`、`TOTP_FIELDS`、`WEBAUTHN_FIELDS`、`WEBAUTHN_MAX_CREDENTIALS`、`WEBAUTHN_NAME_MAX_CHARS`、`_SEALED`、`_B64URL`、`lock_active`、`_enrolled`、`_usable`、`_snapshot_users`，以及 `safe_text`、`account_fingerprint` | 還原時清掉的欄位、帶回來的方式和還原前的 users.json 比對、帶過來時照模型格式重建，以及還原報告的轉碼與帳號指紋（腳本不載入 Proxy：欄位集合、上限、正規式由測試和 models 與 `step_up_policy` 核對；`lock_active` 照抄 `step_up_policy.lock_active`、`_enrolled`／`_usable` 照抄 `step_up_core.is_step_up_enrolled`／`has_usable`、`_snapshot_users` 的最外層照 `AuthService._read_users`，都由測試逐案比對；`safe_text`、`account_fingerprint` 和 `step_up_reset.py` 的同名函式由測試核對一致） |
| `ToukaProxy/scripts/step_up_reset.py` | 管理員重設的主機指令：只讀 users.json、寫請求檔，不寫 users.json；`--user-sha` 照指紋選帳號、`--list [--all]` 只讀清單 |

### 3-K. 資訊安全守衛層：讀 git（ADR-0341）

repo 是代理人寫得到的：讀取一律在 proxy 內用純 Python 讀 `.git`，**任何讀取路徑都不啟動子程序**（`tests/unit/test_git_read_no_subprocess_security.py`），每個物件驗 SHA-1，所有 I/O 不跟隨連結。

| 項目 | SSOT |
|---|---|
| 讀取的錯誤代碼與例外 | `ToukaProxy/src/utils/git_objects.py` 的 `GIT_*`、`GitReadError`（refs、config 共用）、讀取入口最外層的 `controlled`（RM 另加 `_git_errors`：連結 `GIT_LINK`、代理人資料夾 `GIT_ZONE`、其他 `GIT_INVALID`；時限 `GIT_TIMEOUT`）；讀檔的合約 `GitFiles`（`ResourceManager` 實作） |
| 物件（loose、pack idx v2、OFS／REF delta、commit、tree）與上限 | `utils/git_objects.py`：`ObjectStore`、`parse_loose`、`apply_delta`、`PackIndex`、`parse_tree`、`flatten_tree`、`parse_commit`；上限 `MAX_OBJECT_BYTES`、`MAX_COMMIT_TEXT_BYTES`（commit 的作者、committer 與訊息第一行各只解碼這麼多；第一行被切過記 `Commit.subject_cut`）、`MAX_CHAIN_BYTES`、`MAX_CHAIN_WORK`（重組前核對）、`MAX_STORE_WORK`、`DELTA_OP_WORK` 與 `_ENTRY_WORK`（一個 store 的工作量；每個 pack 項目與每次查 loose 另記固定成本，每次查 pack 記 pack 數 × `DELTA_OP_WORK`，讀進的 idx 記大小）、`MAX_IDX_TOTAL`、`MAX_FLAT_PATH_BYTES`、`MAX_DELTA_DEPTH`、`MAX_TREE_ENTRIES`、`MAX_TREE_DEPTH`、`MAX_PACKS`、`MAX_IDX_BYTES` |
| HEAD、分支、gitdir、worktrees | `utils/git_refs.py`：`parse_head`（只接受 `refs/heads/<名稱>`）、`is_branch_name`、`read_branch`（符號 ref 丟 `GIT_SYMBOLIC`）、`list_branches`、`list_worktrees`、`resolve_inside`、`GitDirs` 與 `GITDIR_*` |
| repo 自己的設定 | `utils/git_config.py` 的 `parse_config`、`RepoConfig.unsupported`、`UNSUPPORTED_*`（不跟隨 include） |
| index 的每一項 | `utils/git_index.read_index_entries`（`read_index` 給下載專案，不變） |
| 讀 `.git` 的 I/O（不跟隨連結） | `ResourceManager.git_dir_of`、`git_read`、`git_list`、`git_pack`、`project_lstat`；ToukaMemory `utils/no_follow.lstat_no_follow` |
| 路徑段的安全判斷 | `utils/repo_paths.py`：`is_safe_part`（RM 的 git 方法每一段都過；控制字元與孤立代理字元也擋）、`split_repo_path`（另擋 `.git` 的各種寫法與像 8.3 短名的段落；`.git` 檔與 `commondir` 寫的位置也照這個擋，`.git` 本身可以）；Windows 名稱與 `.git` 寫法的底層判斷 `is_bad_part`、`is_git_name`、`folded_name` 也給 `archive_names` 用；保留名稱只有 `utils/isolation_policy.WINDOWS_RESERVED_NAMES` 一份（技能名稱共用） |
| 共用專案根閘門 | `services/project_root_gate.check_project_root`（專案檔案工具已改用；`structural=True` 另看專用空間的結構層）；不能用時給模型的說法是同檔的 `root_refusal`（檔案工具與 `git` 共用；只決定怎麼說，擋不擋看 `ProjectRootVerdict`） |
| 專案的資料夾在哪裡（ADR-0378） | `services/project_place.place_of`（Touka 裡、使用者的電腦上、沒有專案、無法確認）；資料是 `ui_sessions.db` 的 `projects.root_path`（空的＝電腦上）加 `project_local_folders`；算不算在電腦上只有 `utils/project_folders_db.on_computer` 一份，SQL 也只在那一檔（`async_db.read_project_place` 是自己開連線的包裝）；給模型的說法 `PLACE_REFUSALS`、`told_to_soul` 也在同一檔 |
| 怎麼改專案的資料夾（ADR-0378） | `services/project_workspaces.change_of`（哪一種改動、要不要當下驗證、換不換專案世代、寫什麼）；比對碼 `seen_of`；`project_local_folders` 的讀寫只在 `utils/project_folders_db.py`；欄位 `models/project_local_folders.py` 的 `ProjectPlaceWish`、`ProjectPlaceView` |
| 專案清單（前端） | `ToukaChat/src/lib/providers/ProjectProvider.tsx` 的 `useProjects`（`projects`、`isLoading`、`refreshProjects`）；`hooks/useProjects` 只有動作，存檔或刪除後由專案頁重抓 |
| 靈魂的筆記不記的（密碼、金鑰、卡號、身分證字號，ADR-0401） | `utils/secrets.looks_private`（`_NOT_FOR_NOTES` 加上 `find_secrets`；掃不完算有） | `services/memory_teller.refuse_secret`（`before_save` 與沒有本文的動作） |
| 金鑰掃描（commit 前的檢查用） | `utils/secrets.find_secrets`、`SecretHit`、`SecretScanIncompleteError`（逾時或命中太多）；分段與時限 `SECRET_SCAN_*`；樣式仍是同檔的 `_CONTENT_SECRET_PATTERNS`（PRIVATE KEY 那條具名為 `_PRIVATE_KEY_PATTERN`，新掃描改找標記；JWT 那條具名為 `_JWT_PATTERN`，新掃描改用線性的 `_jwts`）。整份文字一次遮的是 `redact_secrets_from_content`，每條樣式都經 `_spans` 找位置（那兩條換成線性的找法，結果一字不差）。別的樣式要比對沒有長度上限的文字時用同檔的 `scan`（分段、每段之間停一下，ADR-0359 修訂） |
| 金鑰檔名（`.env` 類、Touka 的密碼檔） | `utils/hard_floor.is_secret_path`（共用 `SECRET_FILES`、`SECRET_TAILS`、`is_env_file_name`） |
| 讀 git 的服務（狀態、diff、log、分支、HEAD、回合快照） | `services/git_read.py`（commit 訊息與作者名的上限 `MAX_SUBJECT_CHARS`、`MAX_AUTHOR_CHARS`）：入口 `head_summary`、`status`、`file_diff`、`log`、`branches`、`snapshot`、`compare_snapshots`；`state` 常數（`OK`、`NO_GIT`、`UNSUPPORTED`、`OUTSIDE`、`TOO_LARGE`、`TIMEOUT`、`BAD_REQUEST`）、`GitBusyError`、`GitStateError`；同時數 `MAX_PARALLEL_READS`（畫面與工具）、`MAX_PARALLEL_SNAPSHOTS`（回合快照），時限 `READ_SECONDS`、`SNAPSHOT_*_SECONDS`、上限 `MAX_STATUS_PATHS`、`MAX_SNAPSHOT_PATHS`、`MAX_DIR_ENTRIES`、`MAX_INDEX_BYTES`、`MAX_INDEX_SEGMENTS`、`MAX_HASH_BYTES`、`MAX_IGNORE_TOTAL`、`MAX_STATUS_FILES`、`MAX_LOG`、`MAX_TURN_FILES`、`MAX_TURN_COMMITS`、`MAX_TURN_ANCESTORS`；一個 store 的讀取次數 `git_objects.MAX_STORE_READS` |
| gitignore 比對 | `utils/git_ignore.py`：`Ignores`、`IgnoreLimitError`、上限 `MAX_RULE_CHARS`、`MAX_DOUBLE_STARS`、`MAX_RULES`、`MAX_IGNORE_BYTES`、`MAX_IGNORE_WORK`；`core.ignorecase` 由 `git_config.RepoConfig.ignorecase` 讀 |
| 文字 diff | `utils/git_diff.py`：`text_diff`、`is_binary`、`TextDiff`、上限 `MAX_DIFF_BYTES`、`MAX_DIFF_LINES`、`MAX_EDIT_DISTANCE`、`CONTEXT_LINES` |
| 不顯示內容的私鑰與帳密檔名 | `utils/git_command.py` 的 `PRIVATE_KEY_NAMES`、`PRIVATE_KEY_SUFFIXES`、`CREDENTIAL_FILE_NAMES`、`CREDENTIAL_FILE_SUFFIXES`（讀 git 不顯示、PR 4a 的 `git_write` 不 commit；比對前 `repo_paths.folded_name`）；另加 `st_nlink > 1` 的檔與私鑰標記從開頭 8 KiB 內開始的檔（`git_read._hidden`；私鑰用 `secrets.find_secrets` 的 `PRIVATE_KEY`） |
| 讀 git 的專案根、走訪與讀專案檔（帶 stat） | `ResourceManager.git_root`（一個請求一個 `GitRoot`：根與區只驗一次，之後路上每一層比對區的身分）、`git_walk`（走一次專案根、連結也列出、`skip_name` 的名稱不 lstat、資料夾讀到 `max_names` 個名稱算太大、途中遇到區整個拒絕）、`project_read`（附開檔後的 fstat；開檔前後要是同一個檔） |
| git 寫入（`commit`、`new_branch`，PR 4a） | 檢查與流程 `services/git_write.py`（`commit`、`new_branch`、`GitRunner` 合約、`GitWriteRefused`）；工具與執行器呼叫 `tools/builtin/git_write_tool.py`（`ExecutorGit`）；前綴、分支名、檔名與訊息的判斷 `utils/git_command.py`；風險 `models/safety.py` 的 `BUILTIN_TOOL_RISK`、`MIN_TOOL_RISK`、`SUBAGENT_DENIED_TOOLS`；專用空間以外 DENY `services/isolation/policy.py` |
| git 畫面（頂列、側欄、diff，PR 2） | 端點 `routers/project_git.py`（`/ui/projects/{id}/git/head`、`/git`、`/git/diff`；回應 `models/project_git.py`）；推到 main 的判斷 `services/git_read._push_to_main`（設定來自 `utils/git_config.py` 的 `push_default`、`merges`、`push_specs`）；前端資料層 `hooks/useProjectGit.ts`、顯示跳脫與狀態說明 `lib/git_display.ts`（`shownGitText`、`gitStateKey`、`gitFileGroups`） |
| 靈魂看 git 的工具 `git`（PR 4b） | `tools/builtin/git_tool.py`（`git`、`ACTIONS`、`MAX_OUTPUT_BYTES`、`MASK_LOOKAHEAD_BYTES`、每個靈魂同時一個讀取 `_PER_SOUL`，子代理算派它的靈魂）；log 的預設與上限 `services/git_read.py` 的 `DEFAULT_LOG`、`MAX_LOG`；合約 `tools/contracts.py` 的 `GIT_ACTION_CONTRACTS`；顯示跳脫 `utils/hidden_text.escape_hidden`（字元同前端 `lib/git_display.ts`，寫成 `\u{XXXX}`，`test_git_tool.py` 對照）；遮金鑰 `utils/secrets.mask_found_secrets`（`find_secrets` 的樣式；私鑰從開頭標記遮到最後，換成 `PRIVATE_KEY_TO_END`） |

### 3-K. 資訊安全守衛層：「在場」看最後一次操作（ADR-0366）

- `utils/presence.PRESENCE_LAPSE_SECONDS`（3600，程式常數，設定檔改不到）與 `TurnPresence`（這一輪的時鐘，只由伺服器寫；複製回傳自己）。降級的判斷只經 `presence_lapsed`／`attended_now`／`turn_lapsed`，YOLO 封頂只經 `effective_auth_level`；`now` 由呼叫端用 `get_current_epoch()` 取。
- 時鐘只由聊天端點建（`routers/proxy._apply_chat_request_context` 的 `TURN_PRESENCE`），子代理看 `PARENT_PRESENCE`；更新只經 `stream_buffer_service.note_owner_action`（請求者本人、這段對話、這一輪）。設 `resumable_stream` 的地方都要放時鐘（`tests/unit/test_presence_clock_security.py` 的 AST 守衛）。
- 收回的卡的解算者只有 `approval_flow.LAPSED_RESOLVER`，結果是 `PRESENCE_LAPSED_VERDICT`（＝統計的 `lapsed`）；給模型的錯誤只經 `approval_flow.presence_lapsed_error`（`reason: presence_lapsed`）；窄開關子代理的指令是 `parent_presence_lapsed`（`isolation/policy.py`、`tools/terminal.py`）。
- 政策放行之後才降級的，執行前擋兩層：`ToolExecutor._clear_unless_stopped`（用在場標準審過的，不分工具）、`agent_command.command_scope`（專用空間的 executor grant 降成 `none`）。

### 4. 工具調用大一統 (Unified Tooling SSOT)
*   **調用模式**: 系統全面收攏為 **Command-Action Dispatcher** 模式。
*   **身份感知執行**: 所有工具執行前必須通過 `PermissionService` 的二次驗證，並強制將 `AgentIdentity` 注入操作上下文，防止參數劫持。
*   **角色授權解析（ADR-0196）**: `PermissionService.resolve_grants(agent_role)` 是原生工具／技能／MCP 的唯一有效權限解析器；allow 沿角色鏈累加、角色 deny self-only、跨角色拒絕只走 `global_denied_*` 地板且約束 Owner。`permissions.json` 不含 `auth_level`；後者屬 per-session／request ABAC／HITL，由 `auth_policies.json` 處理。
*   **模型管理主權 (Model Management)** ⭐: `ModelManager` 為模型發現與健康檢查的唯一調度中心。
    - **屬性持久化**：模型屬性（如 `enabled`, `visibility`）由持久化層保護，動態抓取的新模型僅更新 `last_seen` 狀態與來源記號 `unofficial`（ADR-0034 修訂），不得覆蓋使用者手動設定。
    - **靈魂硬保護 (Soul Guard)**：系統強制實施「靈魂主權保護」。只要物理目錄 `data/soul/{id}` 存在，該 ID 即被視為永不離線的實體，受 Pruning 豁免保護。
    - **配置動態合併**：發現物理代理人後，系統會自動合併 `models.json` 中的顯示名稱（Name）與屬性，實現「發現即繼承」的無縫體驗。
    - **執行期路由 SSOT（ADR-0208）**：`ModelManager._custom_routes` 的不可變
      `CustomModelRoute` 是自訂模型 endpoint＋key 的唯一執行來源；整張表在探索完成後原子替換，
      不持久化、不投影 API。`provider=proxy` 是 Chat 控制面，固定排除於上游探索。
*   **供應商金鑰即時存取主權 (Provider Key Access SSOT)** ⭐ — ADR-0118（extends ADR-0099，2026-07-02）: 供應商 API 金鑰的**即時（live）**存取唯一入口為 `registry.get_key(...)` 與新增便利函式 `registry.get_key_by_id(provider_id)`；**嚴禁**於模組載入時綁定快照常數（如 `from src.config import GEMINI_API_KEY`，重載後即失效）。`dispatchers/factory.py`：gemini 分支改用 `registry.get_key_by_id("gemini")`（live）；claude 分支每請求以 `anthropic_client.with_options(api_key=registry.get_key_by_id("anthropic"))` 套用（共用 httpx pool）；OpenAI-相容供應商本即經 `get_provider_info→registry.get_key` live。
*   **供應商狀態衍生主權 (Provider Status Derivation SSOT)** ⭐ — ADR-0118（extends ADR-0099，2026-07-02）: 首裝精靈的已配置金鑰供應商清單由 `registry.discoverable_specs()`（SSOT）**衍生**，取代原本會漏掉 `deepseek`（導致已配置的 DeepSeek 金鑰恆顯示「未設定」）的硬編碼字典；金鑰值仍即時讀 `os.environ`，`tavily`（非供應商的搜尋金鑰）另行加入。

### 5. 前端狀態與設定 SSOT (Frontend State & Settings)
*   **上帝元件消除 (No God Components)**: 嚴禁在單一 View 元件中堆疊跨領域的狀態。
*   **領域資料鉤子 (Domain-Specific Hooks)**: 前端狀態必須透過專屬的 Custom Hooks 作為單一事實來源。
*   **設計代碼化與 Token 主權 (DaC)**: 視覺樣式的唯一事實來源為 `tokens.ts` (CSS 變數)。
*   **側邊欄折疊狀態 SSOT (Sidebar Collapsed SSOT)**: 側邊欄折疊狀態由 `page.tsx` 作為單一 facts 來源進行 `useLocalStorage` 持久化，並將 `isCollapsed` 狀態單向傳遞給無狀態的 `LeftSidebar` 元件，消除雙重 State 的潛在不同步風險。

### 6. 自主預算主權 (Autonomy Budget SSOT) ⭐
*   **優先級鏈**: 請求指定 (`pulse_slots`) > 全域配置 (`autonomy.json`) > 系統保底 (5 Slots)。
*   **循環攔截**: 預算耗盡時由 `RhythmService` 強制終止 `ReAct` 循環，並注入 Nudge 提示。
*   **配額保護**: 每日請求次數受 `AutonomyService` 監控，達上限後自動拒絕非同步喚醒。

### 7. 多使用者 RBAC 與身分隔離 (Multi-User RBAC) ⭐
*   **多租戶主權 (Multi-Tenancy)**: 系統區分「人類」與「代理人」。使用者透過 `users.json` (SSOT) 綁定其 `owned_agents`。
*   **硬隔離執法**: 任何對代理人資源（Soul, Memory, Vault）的請求，必須通過 `IdentityRouter` 驗證請求者是否擁有該 `agent_id` 的主權。
*   **個人檔案 SSOT**: 使用者的顯示名稱與元數據儲存於 `users.json`，由 `/v1/auth/me` 端點進行全系統同步。

### 8. 會話管理主權 (Session Sovereignty) ⭐
*   **Cookie 基準**: 全系統 `refresh_token` Cookie 必須強制設定為 `path="/"`。由 `auth.py` 統一管理發放與銷毀。
*   **憑證透傳 (CORS)**: 前端所有核心 API 請求必須開啟 `credentials: 'include'`，確保瀏覽器能正確處理跨來源會話憑證。

### 9. 部署等價性主權 (Deployment Parity) ⭐
*   **實體完整性**: 微服務 Docker 鏡像內容必須與開發環境之模組匯入鏈對等。
*   **執法**: 透過 `guard_dependencies.py` 的「Dockerfile 物理完整性檢查」功能，驗證 `Dockerfile` 是否完整包含了目錄下所有被本地匯入的 `.py` 檔案。

### 10. 架構守衛編號與順序 SSOT ⭐
*   **單一事實來源**：以 `scripts/guard_all.py` 中的 `tasks` 陣列物理順序為全系統架構守衛的唯一事實來源。
*   **編號規則**：共有 31 個架構守衛，編號必須嚴格為 `Guard #1` 到 `Guard #31`，且與 `guard_all.py` 中的索引對齊。
*   **同步要求**：所有代碼註解、控制台輸出及架構說明文件中的守衛編號必須與 `guard_all.py` 物理順序強一致。

---

> 📋 法規執法細則請見 [docs/architecture/LEGAL_ARCH.md](LEGAL_ARCH.md)。

## 🛡️ 法規即代碼摘要 (Legal Architecture — Key Prohibitions)

| 規則 | 禁令摘要 | 守衛 |
|------|---------|------|
| TID251 | 嚴禁硬編碼磁碟路徑；必須透過 `ResourceManager` | ruff（Guard #44）；另有 `lint_ssot.py` PathLiteralRule（PATH_LITERAL_SSOT） |
| ENV_SSOT_VIOLATION | 嚴禁 `os.environ`/`os.system`/`os.chdir`；必須 `src.config` | `lint_ssot.py` EnvSovereigntyRule |
| ERROR_SSOT_VIOLATION | 嚴禁 `HTTPException(detail="...")` 硬編碼；必須 `ErrorCode` | `lint_ssot.py` ErrorSovereigntyRule |
| RAISE_STRING_BAN | 嚴禁 `raise ValueError("...")` 帶字串；必須 `ToukaException` | `lint_ssot.py` RaiseHardcodedStringRule |
| TIME_SSOT_VIOLATION | 嚴禁 `datetime.now()`/`time.time()`；必須 `time_utils` | `lint_ssot.py` TimeSovereigntyRule |
| PRINT_BAN | 嚴禁業務層 `print()`；必須 `logging.getLogger()` | `lint_ssot.py` PrintBanRule |
| FETCH_SSOT | 嚴禁前端 `fetch()`；必須 `fetchTouka()` | `guard_fetch.ts` |
| LOCALSTORAGE_SSOT | 嚴禁前端 `localStorage.*`；必須 `useLocalStorage` hook | `guard_localStorage.ts` |
| BCRYPT_IMPORT_SSOT | 嚴禁非授權檔案 `import bcrypt`；白名單 `auth_service.py` | `lint_ssot.py` BcryptImportRule |
| SQLITE3_IMPORT_BAN | 嚴禁非授權檔案 `import sqlite3`；白名單三個 SSOT 入口 | `lint_ssot.py` Sqlite3ImportRule |
| CONSOLE_BAN | 嚴禁前端 `console.*`；`error_handler.ts` 靠行內 `// noqa` | `guard_console.ts` (Guard #15) |
| MODULE_BOUNDARY | 嚴禁 ToukaMemory import ToukaProxy 內部模組 | `guard_module_boundaries.py` (Guard #21) |
| ENDPOINT_AUTH | 所有非公開端點必須有 Depends 認證守衛 | `guard_endpoint_auth.py` (Guard #24) |
| XAGENTID_IDENTITY | 嚴禁前端手動注入 `X-Agent-ID` Header | `guard_xAgentId.ts` (Guard #13) |
| EVENTSOURCE_TOKEN | 嚴禁建立不帶 Token 的 EventSource 串流連線 | `guard_eventSource.ts` (Guard #14) |


## 🚦 優先級與衝突處理 (Conflict Resolution)

當多個來源發生衝突時，遵循以下優先順序：
1. **實體路徑內容** > 軟連結/虛擬目錄。
2. **.env 配置** > 實體路徑。
3. **AgentIdentity 物件** > 請求參數中的 agent_id 字符串。
4. **UNIX Epoch** > 格式化日期字串。
5. **Bridge Adapter (lib/bridge.ts)** > 手動環境偵測邏輯。

# NOQA Registry（例外豁免登記簿）

## 說明

本文件追蹤全系統的 `# noqa` 指令，記錄每處豁免的原因、修復狀態與優先度。

- **架構背景**：參見 [ADR-0023](adr/0023-dynamic-ssot-suppression-with-noqa.md)
- **核心原則**：每個 `# noqa` 必須綁定特定規則 ID（如 `# noqa: ARG002`），禁止全行抑制（裸 `# noqa`）
- **適用範圍**：僅記錄「架構決策型」豁免（基礎建設層），一般 Ruff 格式類豁免（E501、I001 等）不在此列
- **統計數據**：以下方統計表為準，逐規則計數由 Guard #19（`scripts/guard_noqa_registry.py`）對代碼庫實掃執法。
- **2026-10-08 ADR-0238**：隨發版資格腳本、容器安全管線、MCP rollout evidence 與對應測試刪除的豁免，已同步自統計表與明細移除；舊批次帳本不再保留。

---

## 全系統統計 (Global Statistics)

ADR-0276 移除 SNS gateway 延遲匯入 main 的 `LOCAL_IMPORT_BAN`（26 → 25），以及家查詢改固定 SQL 後的 `S608`（其他合計 326 → 325）；未新增豁免。

ADR-0325 任務看板搬到 `data/missions`、路徑只看編號：刪掉跨身分定址的 `agent_drive_for`（`resource_manager`、`protocols`；以前登記成 `get_vault_path_for_agent`），`IDENTITY_SSOT`（41 → 39）與它延遲匯入 `identity_service` 的 `LOCAL_IMPORT_BAN`（24 → 23）各少；未新增豁免。

ADR-0293 移除個人空間的備援 I/O：`MemoryManager.get_personal_drive_dir` 與 `MissionManager._get_lock` 建資料夾的 `IO_PRISON_VIOLATION`（13 → 11），以及終端工具 `_get_agent_drive_path` 延遲匯入 ResourceManager 的 `LOCAL_IMPORT_BAN`（25 → 24）；新增 3 處測試豁免：`PATH_LITERAL_SSOT`（5 → 6）與 `ENV_SSOT_VIOLATION`（36 → 38），明細見「測試與驗證」。

| 規則 ID | 數量 | 說明 |
|---------|------|------|
| `TIME_SSOT_VIOLATION` | 1 | ADR-0321：`scripts/guard_node_cve.py` 的 `_current_time` 用 `datetime.now(UTC)` 判斷公告例外是否到期；獨立守衛不載入專案程式、拿不到 time_utils，測試以 monkeypatch 換掉。（原有的本機發版工具的 epoch／clock-port 呼叫已隨 ADR-0238 移除。） |
| `B008` | 289 | FastAPI 依賴注入 (Depends) 在參數預設值中的調用（+2 ADR-0400 `routers/heartbeat.py` 確認排程的端點；+1 ADR-0277 照片修訂 `routers/earlier_messages.py` `get_looked_at_photo`（靈魂拿出來看的那張照片）；+1 ADR-0302 修訂 `routers/earlier_messages.py` 往上滑看剪掉的訊息；-1 ADR-0377 刪掉 `services/authorization_gateway.py` `require_owner_or_admin`；+1 ADR-0374 `routers/waiting_list.py` `clear_waiting_items`（清掉看過的「等你回來」）；+3 ADR-0374 `routers/away_permit.py` 離開許可的看、開、結束；+1 ADR-0374 `routers/waiting_list.py` `list_waiting_items`（「等你回來」清單）；+1 ADR-0370 `routers/ui_interjections.py` `leave_for_now`（「我先離開」）；+1 ADR-0367 `routers/ui_continue.py` 按「繼續」；+1 ADR-0366 `routers/ui_interjections.py` `confirm_presence`（「我還在」）；-1 ADR-0363 PR 6 刪掉 `routers/editor.py`；-1 ADR-0361 修訂拿掉 `routers/observability.py` `get_recent_events`（系統事件）；+2 ADR-0359 PR 2 `routers/subagent_runs.py` 子代理的步驟與完整輸出；+2 ADR-0357 PR-B1 `routers/review_grants.py` 授權清單的看與刪；+10 ADR-0352 PR 2a：`routers/ui_sessions.py` `downgrade_session_to_manual`（切回 Manual）1、`tests/unit/test_step_up_gate.py` 迷你 app 的測試端點 9；+14 ADR-0352 PR 1b：`routers/step_up.py` 13（通行密鑰、恢復、重新確認、移除、關閉的新端點）、`tests/unit/test_step_up_fresh_gate.py` 的測試端點 1；+17 ADR-0352 本人驗證：`routers/step_up.py` 10、`authorization_gateway.require_fresh_verification` 2、`routers/auth.get_current_user_session` 2、`tests/unit/test_step_up_fresh_gate.py` 的測試端點 3；-1 ADR-0343 PR 4 拿掉舊入口 `routers/ui_sessions.py` `get_current_mission`（`/ui/mission`）；+1 ADR-0343 PR 3 `routers/ui_sessions.py` `get_session_task_list`（任務清單讀取入口）；+3 ADR-0340 E3 `routers/project_rules.py` 規則的讀、存、匯入；+1 ADR-0336 `routers/auth.py` `logout_all`（登出所有地方）；+1 ADR-0332 PR B `routers/ui_sessions.py` `download_project`；+1 2026-11-09 `routers/heartbeat.py` `test_heartbeat_connectivity` 改要管理員；+1 ADR-0300 `routers/ui_sessions.py` `get_session_activity`；-5 刪掉沒掛載、走不到的排程 CRUD `routers/scheduler.py`；+4 ADR-0249 U4a-1 插話三端點與 `require_human_requester`；+1 ADR-0246 U2c-6 `routers/autonomy.py` `list_reviewer_models`；+1 ADR-0195 `routers/mcp.py` `list_server_tools`；+11 ADR-0203 P5 resources/prompts；+3 ADR-0205 HITL；+21 ADR-0206 P8-A OAuth；query callback runtime 改 route 內解析；+31 ADR-0207 P8-B workload admin/owner control plane；-1 移除 `POST /mcp/scan`）|
| `LOCAL_IMPORT_BAN` | 22 | −1 ADR-0151 修訂 `config._trigger_bootstrap`（`core/bootstrap.py` 改在檔案開頭匯入）；循環匯入與初始化時序的合法延遲匯入；−1 ADR-0325 刪 `ResourceManager.agent_drive_for`（延遲匯入 `identity_service`）；SNS gateway 已改由啟動注入 context，不再列入（ADR-0276）；終端工具改用頂層匯入的區內方法，不再列入（ADR-0293）；+1 ADR-0303 `ResourceManager._is_known_agent` 延遲載入 `agent_service`；−1 ADR-0306 家訊息注入不再自己讀家（拿掉 `get_home_messages` 的延遲匯入）。其餘位置見下方明細。 |
| `S603` | 35 | （+1 ADR-0385 `tests/lint/test_isolation_ci_workflow.py` 照 CI 那一行跑一次 SQLite 的檢查；+1 ADR-0295 決定 19 `tests/lint/test_e2e_real_contract.py` 用 bash 跑 workflow 的斷線檢查腳本；+1 ADR-0151 修訂 `tests/unit/test_env_restart_security.py` 另開程序照正式順序匯入；+1 ADR-0353 PR 3b `tests/unit/local_helper/test_local_helper_real_windows.py` 用 icacls 改測試自己的暫存資料夾權限；+1 2026-11-09 `tests/lint/test_patrol_notify_workflow.py` 跑假的 gh）子進程調用安全性：固定 argv、`shell=False` 的受控子進程咽喉（測試 harness、CVE audit 守衛、ToukaIDE Marketplace 候選建置、offline npm gate 等；+1 ADR-0251 測試沙盒收尾的子程序 pytest；+1 ADR-0256 記憶庫升級測試寫一半就當掉的子程序；+1 ADR-0278 ruff 棘輪收集；+1 ADR-0278 tests/README 列表核對的 git ls-files；+1 映像授權檢查列出版控中的 Dockerfile 的 git ls-files）。 |
| `SLF001` | 80 | 跨類別私有成員存取（+1 ADR-0352 `services/step_up_service.py` 的 `StepUpService._write` 呼叫 `AuthService._atomic_users_write`；+4 ADR-0326 PR 3a `tests/unit/test_samename_sessions_security.py`，見測試明細；+4 ADR-0326 `tests/unit/test_samename_takeover_security.py`，見測試明細；-2 ADR-0253 `services/legacy_sync.py` 改用公開的 `MemoryManager.get_legacy_dir`；P2 -3：刪除 `_get_effective_permissions` 私有測試接點；P5 +1：`PermissionService.reset_singleton()` 重設不可變 `_permission_config_health` 快照；+1 ADR-0195 tests/unit/test_mcp_server_tools_endpoint.py 注入 `_active_sessions` 建立「已連線」態以做 HTTP 級端點測試；+4 ADR-0195 tests/unit/test_mcp_tool_governance.py 直接注入 ProtocolManager 的 `_active_sessions`／`_circuit_breakers` 以建立不含真實子進程的受控連線態；-1 ADR-0146 test_mission_stop_gate 隨 nudge 退役刪除；+4 ADR-0148 test_skill_registry_rbac 注入/還原 skill_service._metadata 測試 seed；+5 P3 認證縫 test_auth_seam_hardening_p3 顯式建立/毒化沙箱 users.json（_atomic_users_write 清空／注入毒化／改水位／改密碼快照）＋user_service.create_user 單閉包呼叫 _atomic_users_write；+1 G03 test_ldh_cardless_no_type_flag 清空沙箱 users.json 設「未認領」LDH 前提；+1 G05 test_soul_stepup_audit 清空沙箱 users.json 建 admin 驗步升 AUDIT；+4 G07 test_soul_model_registration_cache 存取 model_manager._models_cache／_save_config 與 souls._update_models_config 源碼驗快取權威；+1 G13 test_env_persistence_anchor 讀 config._ENV_PERSISTENCE_PROBE_KEYS 驗 compose environment parity；+3 G20/G22 test_soul_model_registration_cache 讀 model_manager._models_cache 驗冪等/裸條目；-1 ADR-0208 connections status 改用 public diagnostics getter；+1 演化 MCP 驗證沿用 `EvolutionPathGuard._build_rlimit_preexec`，保持直接執行與啟動器的配額同源；+2 ADR-0254 H12 補記：`UserService.rename_owned_agent` 用一次 `_atomic_users_write` 把所有人清單裡的舊 ID 換成新 ID、`claim_owned_agent` 新建時一次換掉這個 ID 的擁有權） |
| `PTH121` | 1 | 演化技能的實體別名判斷使用 `os.path.samefile`，可對不分大小寫的掛載注入一致的測試接點。 |
| `ARG002` | 4 | 介面協議規定的未使用參數（+4 ADR-0137 NoopReviewer.review 實作 Reviewer Protocol 對稱簽名，哨兵無條件放行不使用參數） |
| `TID251` | 4 | 物理路徑禁令 (Path Ban)／受控 `subprocess` 匯入／隔離啟動器組目標環境／小幫手的真實時間：僅限明細表所列的基礎建設與測試咽喉（+1 ADR-0275 `sandbox_kernel/launcher.py` `_exec`；+1 ADR-0353 PR 3b `ToukaLocal/touka_local/grants.py` 走訪時間）。 |
| `IO_PRISON_VIOLATION` | 10 | I/O 監獄違規（備援實作、引導邏輯或獨立容器存取）；明細見下表（+3 ADR-0272 執行器伺服器；−2 ADR-0293 個人空間與任務鎖的備援建資料夾；−1 ADR-0361 記憶診斷讀登記表的備援）。 |
| `IDENTITY_SSOT` | 39 | 身分物件化違規（ADR-0325 −2：刪 `resource_manager`／`protocols` 的 `agent_drive_for(agent_id: str)`，看板路徑只看編號、不再跨身分查註冊身分；ADR-0315 +1：`memory_server/utils/collection_names.py` 的 `collection_name_for_agent_id(agent_id: str)`——事實庫列出有記憶的 agent 是 id 字串、ToukaMemory 不能建 `AgentIdentity`，只算向量 collection 名稱不做授權；獨立容器協約、路由層 URL 參數、回應模型欄位、鎖原語 key 或誤判；含 debug.py `_read_last_payload(agent_id)` 依 payload log 的 agent_id 字串比對；跨身分看板定址修復淨 +1：-1 mission_manager 移除硬編 role="Base" 的 `_PathIdentity`，+2 `resource_manager`/`protocols` 的 `get_vault_path_for_agent(agent_id: str)`——跨身分定址入口以 agent_id 字串為鍵，於函式內查真實註冊身分後才物件化；ADR-0142 soul CRUD 修復 +3：`routers/souls.py` 的 `delete_soul(soul_id)` 端點＋`_remove_from_all_owned_agents(soul_id)`／`_remove_identity_override(soul_id)` 清除輔助，soul_id 為攻擊者可控的 URL path 字串、於函式內過路徑監獄後才操作，同既有 `update_soul(soul_id)` 慣例；hitl-unification H2 +1：`services/approval_service.py` 的 `PendingApproval.agent_id`——待批快照的顯示／owned_agents 比對用字串，授權判定主體是解算端點的已驗證 `AgentIdentity`；ADR-0214 +1：execution context 的 legacy `agent_id` kwargs 是已驗證 identity 的字串投影，不是授權 principal；ADR-0304 +1：`services/identity_service.py` 的 `ldh_identity(target_id)` 把首裝卡上的 id 字串轉成身分物件，是建立 `AgentIdentity` 的入口） |
| `TRY003` | 23 | 例外訊息過長或直接寫在 raise 中 (基礎建設底層 + Pydantic 模型驗證器 + setup_service.py 輸入驗證 + embedding_service.py apply_switch 空值檢查；+1 ADR-0137 test_reviewer 測試替身模擬傳輸失敗) |
| `FETCH_SSOT` | 7 | 前端直接 fetch() 合法豁免（fetchTouka 核心定義、多供應商 SSE 串流、外部 URL 入參、認證續期直呼 refresh 避免遞迴、換網址前不帶憑證的探測） |
| `BASICCONFIG_BAN` | 2 | MCP 伺服器必須將日誌導向 stderr 以保護 stdout 為 JSON-RPC 通訊通道 |
| `LOCALSTORAGE_SSOT` | 12 | 前端直接 localStorage 合法豁免：Theme／外觀偏好 SSOT 初始化與寫入（純字串/CSS） |
| `RAISE_STRING_BAN` | 17 | 後端 raise硬編碼字串合法豁免（已全面重構為自定義異常）；+3 ADR-0135 mission_manager.finalize_mission（空 verdict／無 mission／未全 DONE 校驗，沿用同檔既有慣例）；+7 ADR-0137 mission_manager 互審 gate（_save_mission_unlocked 落盤不變式 review gate＋cmd 鎖 ×2、record_review can_review／review_status／無 mission／自簽／task 不存在 ×5）；-7 ADR-0343 PR 2 mission_manager 步驟規則改丟自訂的 `TaskListRuleError`（initialize 相依不存在／成環 ×2、update_task 狀態圖／重設失敗／BLOCKED 原因／相依未完成 ×4、record_review task 不存在 ×1）；-6 ADR-0343 PR 2 審查修正 finalize_mission ×3、record_review review_status／無 mission／自簽 ×3 同樣改丟 `TaskListRuleError`（record_review 的 can_review 是 `PermissionError`，留著） |
| `BCRYPT_IMPORT_SSOT` | 0 | 目前無豁免（auth_service.py 為白名單，不需 noqa） |
| `SQLITE3_IMPORT_BAN` | 0 | 目前無豁免（原 container-security runtime smoke 已隨 ADR-0238 移除）。 |
| `FILELOCK_ASYNC_SSOT` | 7 | 服務層必須使用 AsyncFileLock；mission_lock.py 為既有定義點（ADR-0049）；ADR-0206 keyring atomic writer 與 OAuth profile fence；ADR-0207 workload profile/delegation JSON generation CAS 各一個定義點 |
| `PATH_LITERAL_SSOT` | 23 | 硬編碼物理路徑合法豁免：`test_io_prison.py` 的惡意攻擊 payload 字面量（`C:\Windows\win.ini`／`Z:\` 跨磁碟逃逸樣本）——path-escape 安全測試本質需要真實注入路徑，非業務路徑；+3 ADR-0303 `test_drive_bound.py` 的 Windows 路徑字串（純字串比對，不碰檔案系統）；+1 ADR-0303 `test_soul_name_path_security.py` 的 `HOST_WORKSPACE`（Docker 裡主機 Windows 路徑的樣本字串，只在 Linux 解析成相對路徑）；+9 ADR-0312 `test_local_bridge_service.py` 的掛載路徑樣本（純字串轉換，不碰檔案系統）；+2 ADR-0353 PR 5 `tests/support/local_commands.py` 的指令樣本（純字串比對）。 |
| `CONSOLE_BAN` | 1 | 前端直接 console.log/warn/error 合法豁免：`error_handler.ts` L76 是 `logSSOTError()` 的 SSOT 封裝層 |
| `ERROR_SSOT_VIOLATION` | 1 | 明示 UI admission 的固定 typed precommit 衝突結果須 HTTP 409；不反射原輸入。 |
| `PAC_MANUAL_LEVEL_CHECK` | 5 | 安全測試合法豁免：`test_native_tool_payload_contracts.py`（1）、`test_session_persistence_ordering.py`（2）、`test_auth_mode_authority_security.py`（2）讀回被保護的 auth_level 驗證既有安全級或舊值對照，非生產中介層手刻策略判定（ADR-0246 U2c-4：E01 測試改用屬性斷言 -5，舊值讀取對照斷言 +2） |
| `ENV_SSOT_VIOLATION` | 43 | 測試與開發基礎建設中的環境變數存取限制豁免：setup_service.py os.environ 直讀（ADR-0053）、隔離啟動器組交給目標的環境（ADR-0275，+1）、實際驗證的後端入口（ADR-0295，+1）、ToukaDispatch `_build_child_env`（ADR-0067）與 `_bind_host`（ADR-0082）、offline npm gate CLI 邊界、ADR-0214 manual CLI／sandbox policy 測試、ADR-0218 Marketplace release CLI 子環境、characterization harness 的 CI 缺檔閘（model-p1a）、小幫手發布檢查的 CI 閘（ADR-0358）、更新 Docker 後的檢查腳本交給瀏覽器的環境（ADR-0344，+1）等；明細見下表。 |
| `PLW0603` | 6 | Singleton 模組級變數 global 宣告（dispatch_callback_store.py、ask_user_store.py get/reset；+2 ADR-0137 review/budget.py ReviewBudgetLedger get/reset 單例） |
| `BLE001` | 16 | 靜默失敗的非同步回呼（ADR-0051：回呼失敗不應中斷主流程）；+2 ADR-0138 subagent_tools 耐久落盤 best-effort（_persist_durable 失敗不得沉掉已交付結果）＋fan-out 隔離（run_subagent_group 一子失敗不沉全組）；+4 軌B Batch 6 DebugAgent 重置 best-effort 容錯（agent_reset：guard.py 列舉失敗保守拒絕、primitives.py 記憶系統不可用降級、orchestrator.py 單 store 失敗收進報告不中斷 ×2）；+1 ADR-0113 guard.py `_is_real_persona_strict` 列舉失敗 fail-closed；+4 bug① embedding_service.py 防禦式降級（下載背景任務落狀態、記憶存在性偵測、目前模型查詢、向量單例重置——記憶系統未載入/異常皆不得逸出）；-1 ADR-0146 mission_stop_gate 隨 nudge 續圈退役刪除（原 board_allows_stop 看板查詢 fail-open 豁免）；+1 ADR-0137 GroundedReviewer completer 傳輸失敗 fail-closed REJECT（審查傳輸壞掉必須擋而非放行）；+3 ADR-0270 清除連備份的三層邊界（`memory_scrub/swap.py` 每一檔、`memory_scrub/orchestrator.py` 每一類別與重查、`run_after_reset` 整個清除的安全網：意外只記日誌、回報原因代碼，不中斷其他檔、端點照常回報告）；-1 ADR-0359 fan-out 隔離改由三條派工路共用的 `_settle` 做，不用豁免 |
| 其他 (`S102`, `S104`, `S105`, `S108`, `S602`, `S607`, `TC001/TC002/TC003`, `T201` 等) | 369 | （+2 ADR-0403：`tests/unit/test_soul_notes_page.py` 的 `S608`（弄壞一欄用的欄名只來自這個檔寫死的清單）、`S311`（固定種子的亂數，不是安全用途）；+1 ADR-0395 `models/projects.py` 的 `TC002`：專案登記的模型搬出路由；±0 ADR-0393 第二個 PR：`routers/heartbeat.py` 剩下的脈衝接著跑之前，對話已經刪掉就丟出原因、由同一處收尾（`TRY301` +1）；同一個檔的 `init_prompt` 現在真的用到，拿掉 `ARG001`；+2 ADR-0393：`routers/heartbeat.py` 剩下的脈衝接著跑之前，主人的指令被叫停過就丟出原因、由同一處收尾（`TRY301`）；`tests/unit/test_heartbeat_project_context_security.py` 的 `S608`（欄名來自測試自己寫死的參數）；+2 ADR-0364 2026-12-28 修訂：`tests/unit/test_heartbeat_checkpoints.py`、`tests/unit/test_turn_checkpoints.py` 的 `S608` 各一（表名、欄名只來自測試自己寫死的參數）；+2 ADR-0387：`routers/ui_sessions.py` 匯入 `MessagePatch` 的 `TC001`（`SessionModel` 的欄位型別，執行時要在）、`tests/unit/test_message_patch.py` 的 `PT011`（接不上的原因有兩種例外，都是 `ValueError`）；-1 ADR-0386：`routers/proxy.py` 匯入請求類別的 `TC001`，現在執行時真的用到；+5 ADR-0380：`TC001` 三個，`routers/auth.py`、`souls.py`、`system.py` 匯入 `SignInCard`（FastAPI 執行時要解析型別標註）；`TC002` 一個，`services/password_work.py` 匯入 FastAPI 的 `Request`，同一個原因；`S107` 一個，`tests/unit/test_login_limits_security.py` 測試用的預設密碼；+1 ADR-0378 W1b-4：`routers/ui_sessions.py` 同一個匯入拆成兩行，`TC001` 各標一次；+2 ADR-0378 W1b-2：`routers/ui_sessions.py` 的 `TC001`（FastAPI 執行時要解析 `ProjectPlaceWish`、`ProjectPlaceView`）、`tests/unit/test_project_workspaces_security.py` 的 `S608`（欄名來自同一張表）；+1 ADR-0378 `models/project_local_folders.py` 的 `TC002`：`FolderKey` 是 Pydantic 欄位的型別，執行時要匯入得到；−2 ADR-0054 修訂：刪掉 `tests/unit/test_vitest_config_schema.py` 的型別檢查，`S602`、`S607` 各一；+1 ADR-0357 PR-B1 `routers/review_grants.py` 的 `TC001`（同 `project_rules.py`）；+1 ADR-0353 PR 3b 同一行 icacls 的 `S607`）安全、工具或基礎建設類架構豁免（ADR-0352 PR 1a：`routers/setup.py` 的 `Request` 匯入多 1 個 `TC002`（FastAPI 要在執行時解析）、`routers/system.py` 的 `AuthService` 改成執行時也用，拿掉 1 個 `TC001`，合計不變。ADR-0340 E3 `routers/project_rules.py` 與 ADR-0341 PR 2 `routers/project_git.py` 各 1 個 `TC001`（`AgentIdentity` 要留在執行時給 FastAPI 解析依賴；E3 當時沒同步，這次一起補，350 → 352）。ADR-0326：身分對照路由在執行時要用 `AgentOverride` 驗證，拿掉它的 `TC001`；新測試的假心跳金鑰多 1 個 `S105`；合計不變。ADR-0293 用同一掃描法重新清點：dev 上已是 346，先前幾次增減沒有同步改數字；這次測試多 5 個（`test_zone_paths.py` 故意誤用 ZonePath 的寫法：`SIM115`、`PTH123`、`PTH118`、`UP031`×2）、終端工具拿掉備援取個人空間時少 1 個 `S110`，合計 350。以下是先前的紀錄：2026-10-14 實際清點，ADR-0251 重新清點：用 Guard #19 同一掃描法（tokenize 只算行內 noqa、同一組略過資料夾），統計表沒有獨立列、也不是格式類 `E402`／`E501` 的規則合計 325，其中括號列出的 11 個代號共 269（`T201` 144、`TC001` 61、`TC002` 23、`S105` 18、`S607` 8、`TC003` 5、`S104` 4、`S602` 3、`S102` 1、`S108` 1、`S314` 1）；ADR-0251 刪掉讀真 `.env` 的測試時少 1 個 `S105`（19 → 18、合計 327 → 326）；刪掉沒掛載的排程 CRUD `routers/scheduler.py` 時少 1 個 `TC001`（62 → 61、合計 326 → 325）；ADR-0272 的 CI junit 核對腳本 `scripts/ci/isolation_junit_check.py` 只在 CI、只讀同一個 job 剛由 pytest 產生的 junit（輸入可信；腳本不在映像裡），多 1 個 `S314`（合計 325 → 326）；舊值 39 不是掃描數，ADR-0250 已照實更正。這一列不受 Guard #19 檢查。B4 刪 Proxy 排程引擎時 `scheduler_service.py` 的 `S501` 隨 `verify=False` 一起移除；ADR-0082 ToukaDispatch；routers/stats.py runtime `Request`；routers/system.py runtime DI types；ADR-0207 workload models的 Pydantic runtime schema＋workload router 的 FastAPI runtime Request/identity/body models） |

---

## 狀態圖例

| 標記 | 說明 |
|------|------|
| 🔴 **不可修復** | 受協議契約或架構設計約束，豁免是必要的 |
| 🟡 **可修復（低優先）** | 技術債，不影響功能，可於未來迭代改善 |
| 🟢 **已修復** | 豁免已移除 |

---

## ToukaHeartbeat（`ToukaHeartbeat/`）

### `awaken.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L271 | `S104` | 🔴 不可修復 | 監聽所有介面 (0.0.0.0) 以支援 Docker 容器內外部通訊 |
| L84, L101 | `IDENTITY_SSOT` | 🔴 不可修復 | ToukaHeartbeat 為獨立 Docker 容器，不包含 ToukaProxy 依賴，無法 import `AgentIdentity` 物件。 |

### `storage_service.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L24, L33 | `IO_PRISON_VIOLATION` | 🔴 不可修復 | 獨立容器本地配置存取：Heartbeat 負責自身排程持久化，無法透過 Proxy 的 ResourceManager 操作實體檔案。 |

---

## ToukaMemory（`ToukaMemory/src/memory_server/`）

### `services/manager.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| (已刪除) | `IO_PRISON_VIOLATION` | 🟢 已修復 | ADR-0293：`get_personal_drive_dir` 改成回 ResourceManager 的區內路徑（`ZonePath`），不建資料夾、沒有備援路徑 |
| L95 | `IO_PRISON_VIOLATION` | 🔴 不可修復 | `MemoryManager.get_legacy_dir()` 同上，MCP 模式備援 I/O |
| (已刪除) | `IO_PRISON_VIOLATION` | 🟢 已修復 | ADR-0361：`MemoryManager._load_registry()` 只給記憶診斷換名字用，一起刪掉 |

### `services/legacy_sync.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| (已刪除) | `ARG002` | 🟢 已修復 | ADR-0362：沒人用的 `export_session_to_json()` 一起刪掉 |

### `services/mission_lock.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L15 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | ADR-0049：mission_lock.py 是 AsyncFileLock 的唯一定義點，本身即為封裝層，此豁免允許定義點 import |
| L38 | `IDENTITY_SSOT` | 🔴 不可修復 | ADR-0049：`MissionLock.__init__` 接收 `agent_id: str`（低階鎖原語，呼叫方 `MissionManager._get_lock` 已完成身分校驗，此處僅需 string key） |

### `services/mission_manager.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| (已刪除) | `LOCAL_IMPORT_BAN` | 🟢 已修復 | C2 修復：以模組頂層 `_PathIdentity` 替換 `_get_mission_path` 內的 FallbackIdentity，消除延遲匯入 |
| (已刪除) | `IDENTITY_SSOT` | 🟢 已修復 | 跨身分定址修復：刪除硬編 role="Base" 的 `_PathIdentity`，`_get_mission_path` 跨身分改由 `proxy.get_vault_path_for_agent(agent_id)` 依真實註冊身分決定論定址（ADR-0116 已退役獨立 MCP 模式，原「無 AgentIdentity 可用」前提消失） |
| L47 | `IDENTITY_SSOT` | 🔴 不可修復 | ADR-0049：`_get_lock(agent_id: str)` 內部輔助方法，`agent_id` 已由呼叫鏈的 `_resolve_target_agent_id` 驗證後傳入 |
| (已刪除) | `IO_PRISON_VIOLATION` | 🟢 已修復 | ADR-0293：鎖定目錄改在 `temp/locks/missions`、經 `get_resource_proxy().make_dir` 建立 |
| (已刪除) | `RAISE_STRING_BAN` | 🟢 已修復 | ADR-0343 PR 2：任務看板相依、狀態機流轉、特權重置、BLOCKED 原因的檢查搬到純函式 `check_dependency_graph`／`check_transition`，改丟自訂的 `TaskListRuleError`（繼承 `ValueError`） |
| (已刪除) `finalize_mission` (×3)、`record_review` (×3) | `RAISE_STRING_BAN` | 🟢 已修復 | ADR-0343 PR 2 審查修正：空 verdict／無 mission／未全 DONE、review_status／無 mission／自簽改丟 `TaskListRuleError`（繼承 `ValueError`） |

### `protocols.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| (已刪除) `agent_drive_for`（舊名 `get_vault_path_for_agent`） | `IDENTITY_SSOT` | 🟢 已修復 | ADR-0325：看板在 `data/missions`，路徑只看編號，跨身分定址入口沒有呼叫端，刪掉 |

### `models/mission.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L64 | `IDENTITY_SSOT` | 🔴 不可修復 | 任務看板模型需支援 MCP 協定邊界之 JSON 序列化，且 Memory 與 Proxy 程式碼解耦，無法直接使用物件身分。 |

### `server.py`（ADR-0116：獨立 MCP 進入點 `memory_server/server.py` 已整檔刪除，原 L31/L175 IDENTITY_SSOT 豁免隨之消除）

### `utils/collection_names.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| `collection_name_for_agent_id` | `IDENTITY_SSOT` | 🔴 不可修復 | ADR-0315：比對嵌入模型時，事實庫列出有記憶的 agent 只有 id 字串，ToukaMemory 不能匯入 Proxy 的 `AgentIdentity`（禁令 14）；函式只把 id 換成向量 collection 名稱（和 `collection_name_for(identity)` 同一條規則），不做授權 |

### `tools/diag.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L95 | `IDENTITY_SSOT` | 🔴 不可修復 | **誤判排除**：`manage_duplicate_memories` 的 `target_id` 是要封存的事實 ID，不是代理人身分（原本寫「同上」，指的 `server.py` 列已隨 ADR-0116 刪除）。 |

---

## ToukaProxy（`ToukaProxy/src/`）

### 路由層 (Routers)

| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `routers/auth.py` | L72-L428 | `B008` | 🔴 不可修復 | FastAPI 依賴注入專用模式，將 `Depends()`／`File()` 置於參數預設值符合框架慣例（含 DA25 `/auth/change-password`、P3 自助個資端點 `PATCH /auth/me`、ADR-0106 `/auth/avatar` 上傳/刪除、ADR-0107 `/auth/clear-my-data` 自助清空、ADR-0110 `/auth/export-my-data` 自助 GDPR 匯出、ADR-0336 `/auth/logout/all` 登出所有地方）|
| `routers/step_up.py` | 本人驗證 16 個端點（ADR-0352 1a 7 個、1b 9 個，PR 2a 掛上） | `B008` | 🔴 不可修復 | FastAPI 依賴注入：`get_current_user_session`、`require_fresh_verification`（來源檢查 `verify_origin` 掛在路由裝飾器的 `dependencies`，不是參數預設值，不算） |
| `routers/custom_models.py` | L41, L58, L75, L95 | `IDENTITY_SSOT` | 🔴 不可修復 | FastAPI 路由層端點簽章：`model_id: str` 由 URL path parameter 提取，類型轉換在函式體內完成 |
| `routers/observability.py` | L165 | `LOCAL_IMPORT_BAN` | 🟡 可修復（低） | `get_memory_list` 在函式內 `from memory_server.tools import get_manager`。原本的理由（ToukaProxy 不含 ToukaMemory 時靠 `except ImportError` 降級）已不成立：ADR-0116 後 Proxy 一律整合 ToukaMemory，ADR-0253 起本檔頂層也匯入 `memory_server.factual`，缺 ToukaMemory 時整個模組就載入失敗，走不到這個分支。改成頂層匯入即可拿掉這個 noqa 與 `except ImportError` 分支（`memory_server.tools` 對 `src` 只有型別檢查用的匯入；未實測，待改程式時驗證） |
| `routers/observability.py` | memory/list、logs（×2 別名＋×2 實體）端點 | `B008` | 🔴 不可修復 | FastAPI 依賴注入：2026-07-07 權限稽查收緊——五端點三元組閘的 get_verified_identity 注入 |
| `routers/debug.py` | tools / context-snapshot(+export) / execute / scorecard run / scorecard stream / reset 端點 | `B008` | 🔴 不可修復 | 同上（軌B 批次1 新增 scorecard run/stream；Batch 6 新增 `/debug/reset` DebugAgent 重置端點的 get_verified_identity 注入）|
| `routers/terminal.py` | approve, reject endpoints | `B008` | 🔴 不可修復 | C8 安全修復：terminal approve/reject 加入 Depends(get_verified_identity) |
| `ToukaHeartbeat/awaken.py` | schedule endpoints | `B008` | 🔴 不可修復 | C9 安全修復：heartbeat schedule CRUD 加入 Depends(verify_schedule_token) |
| `routers/connections.py` | list, save, status endpoints | `B008` | 🔴 不可修復 | N1/N2 安全修復：connections CRUD 加入 Depends(_require_connections_role) |
| `routers/mcp.py` | hub/install、tools/resources/templates/read/prompts/get endpoints | `B008` | 🔴 不可修復 | N3 安全修復與 ADR-0203：MCP 管理／data-plane 端點使用 FastAPI Depends 注入角色閘與 lifespan-scoped ProtocolManager |
| `routers/mcp_oauth.py` | control/admin/callback endpoints（21） | `B008` | 🔴 不可修復 | ADR-0206：OAuth request identity、runtime、manager、human-admin 與 rotation 服務使用 FastAPI `Depends()` 注入；query callback 為確保 runtime unavailable 亦能清除 history，改在 route 內解析 runtime。callback 本身不信任瀏覽器身分，僅以一次性 state CAS 解算。 |
| `routers/heartbeat.py` | test connectivity endpoint | `B008` | 🔴 不可修復 | FastAPI 依賴注入模式，心跳連通測試的管理員閘 |
| `routers/heartbeat.py` | awaken endpoint | `B008` | 🔴 不可修復 | FastAPI 依賴注入模式，heartbeat awaken 端點的 AuthService 注入 |
| `routers/heartbeat.py` | confirm_human_heartbeat_schedules | `B008` | 🔴 不可修復 | ADR-0400 確認排程的端點：`If-Match` 標頭與 `get_current_user` 注入 |
| `routers/heartbeat.py` | retrigger endpoint | `B008` | 🔴 不可修復 | P5c bonus：UI 一鍵重新觸發端點的 get_verified_identity（人類擁有者）注入 |
| `routers/debug.py` | context-snapshot 路由 + `_read_last_payload` | `IDENTITY_SSOT` | 🔴 不可修復 | FastAPI 路由層：`agent_id: str` 為 URL query 參數；`_read_last_payload(agent_id)` 依 proxy_payload.log 內記錄的 agent_id 字串比對最近一筆 payload（ADR-0133 static vs 實際送出對照）——皆為字串鍵，AgentIdentity 轉換在函式體進行 |
| `routers/debug.py` | L195, L207 | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | 延遲載入 `permission_service` 與 `app` 實例（破壞循環導入）；IDOR 修復後 `resource_manager` 已改模組頂層匯入、不再需要延遲 |
| `services/identity_router.py` | L65, L187 | `B008` | 🔴 不可修復 | FastAPI 依賴注入同上（含 InfoSec 修復後新增的第二個 get_verified_identity 函式；ADR-0131 LDH 收斂刪行後行號 -3） |
| `routers/models.py` | L97, L225, L248, L267, L288 | `IDENTITY_SSOT` | 🔴 不可修復 | FastAPI 路由層：`model_id: str` 為 URL path 參數，AgentIdentity 轉換在函式體進行 |
| `routers/models.py` | L75 | `IDENTITY_SSOT` | 🔴 不可修復 | `ModelHealthResponse.model_id` 為模型識別碼而非代理人身分，API 合約必須為純字串（2026-06-11 code review 修復 #5：原誤型別為 AgentIdentity 導致回應序列化成物件） |
| `routers/custom_models.py` | L38 | `IDENTITY_SSOT` | 🔴 不可修復 | `_get_model_lock(model_id: str)` 為低階鎖原語（per-model-id TOCTOU 串行化，2026-06-11 code review 次要修復），僅需 string key；身分校驗由呼叫端路由完成（同 `mission_lock.py` 前例） |
| `routers/souls.py` | L138, L164, L194 | `IDENTITY_SSOT` | 🔴 不可修復 | FastAPI 路由層：`soul_id: str` 為 URL path 參數，同上 |
| `services/approval_service.py` | `PendingApproval.agent_id` | `IDENTITY_SSOT` | 🔴 不可修復 | hitl-unification H2：待批快照欄位——顯示與 `owned_agents` 所有權比對用的 agent 識別字串；授權判定主體是解算端點（tools_approval.py）的已驗證 `AgentIdentity`，非此欄位 |
| `routers/tools_approval.py` | approve_tool_call, reject_tool_call, cancel_tool_interaction | `B008` | 🔴 不可修復 | hitl-unification H2／ADR-0205：統一審批／MRTR 解算端點的 get_verified_identity 依賴注入（Guard #24 合規；is_human 硬性閘在函式體） |
| `routers/stats.py` | get_legacy_sync_stats, trigger_legacy_sync | `IDENTITY_SSOT` | 🔴 不可修復 | FastAPI 路由層：`agent_id: str` 為 URL path 參數；`AgentIdentity.from_str()` 轉換在函式體內完成，is_owner() 執行授權驗證 |
| `routers/stats.py` | import 區 | `TC002` | 🔴 不可修復 | ADR-0082：`Request` 用於 `/stats` 端點簽名取 `app.state.dispatch_supervisor`；FastAPI DI 需執行期型別（同 heartbeat.py / dispatch_callback.py 慣例） |
| `routers/system.py` | get_sliding_window_config, update_sliding_window_config, run_restore (get_current_user + auth_service 密碼閘), backup_stats, delete_backup, download_backup, get_backup_schedule, update_backup_schedule, export_settings, import_settings (get_current_user + auth_service 密碼閘) | `B008` | 🔴 不可修復 | FastAPI 依賴注入專用模式，Depends() 置於參數預設值（軌1 Phase 1：還原密碼閘/刪除/統計；Phase 2：加密下載，登入密碼閘用 Annotated、不加豁免；Phase 3：排程讀寫端點；ADR-0112：設定快照匯出/匯入端點） |
| `models/sliding_window.py` | keep_must_be_positive, upper_must_exceed_keep | `TRY003` | 🟢 已修復 | 已重構為專屬例外 SlidingWindowValidationError |

### MCP OAuth 基礎設施（ADR-0206）

| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `protocols/mcp/oauth/keyring.py` | L21 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | keyring atomic secret writer 的單一跨 coroutine／process 鎖定邊界；不得退回同步 `FileLock` 阻塞事件迴圈。 |
| `protocols/mcp/oauth/profile.py` | L17 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | per-profile mutation／egress fence 的單一跨 coroutine／process 鎖定邊界，防止 profile 變更與 discovery/DCR/token request 競態。 |
| `protocols/mcp/oauth/workload/models.py` | L1 | `TC002` | 🔴 不可修復 | `SecretStr` 與 `OAuthAuthorizationSlotKey` 參與 Pydantic 執行期 schema／nested validation，移入 TYPE_CHECKING 會留下未完成模型。 |
| `services/local_bridge_pairing.py` | import 區 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | 小幫手配對檔換新與解除的 read-modify-write 要經檔案鎖（禁令 21、37，ADR-0312） |
| `services/local_folder_souls.py` | import 區 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | 哪些靈魂能用電腦上的資料夾，改名單的 read-modify-write 要經檔案鎖（禁令 21、37，ADR-0376） |
| `protocols/mcp/oauth/workload/profile.py` | import 區 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | workload profile JSON generation CAS 的單一跨 coroutine/process mutation lock；同步 FileLock 會阻塞事件迴圈。 |
| `protocols/mcp/oauth/workload/delegation.py` | import 區 | `FILELOCK_ASYNC_SSOT` | 🔴 不可修復 | owner delegation JSON generation CAS 的單一跨 coroutine/process mutation lock。 |
| `routers/mcp_oauth_workload.py` | control endpoints（27） | `B008` | 🔴 不可修復 | ADR-0207：admin/owner identity、lifespan control、rotation services 使用 FastAPI `Depends()` 注入。 |
| `routers/mcp_oauth_workload.py` | import 區（4） | `TC001/TC002` | 🔴 不可修復 | `Request`、`AgentIdentity` 與兩個 request body model 必須留在 runtime globals，供 FastAPI 在 postponed annotations 下解算路由依賴與 body schema。 |
| `routers/mcp_oauth_workload.py` | owner delegation routes（3） | `IDENTITY_SSOT` | 🔴 不可修復 | `agent_id` 是未信任 URL path 識別字；路由同時注入已驗證 `AgentIdentity`，control service 以 request human principal＋active owner mapping 授權後才使用此鍵，不能把 path parameter 型別改成 identity object。 |

| `routers/dispatch_callback.py` | L17 | `TC002` | 🔴 不可修復 | ADR-0051：`Request` 用於 FastAPI dependency `verify_dispatch_callback` 的執行時期注入（`request.client.host` IP 驗證），無法移入 TYPE_CHECKING 區塊 |
| `routers/dispatch_callback.py` | L35, L70 | `B008` | 🔴 不可修復 | FastAPI 依賴注入：`Header(alias=...)` 與 `Depends(verify_dispatch_callback)` 在參數預設值中使用 |
| `routers/setup.py` | L42, L43, L52, L53 | `B008` | 🔴 不可修復 | ADR-0053：Setup 端點的 `require_admin` 與 `get_setup_service` 依賴注入，符合 FastAPI Depends 慣例 |
| `routers/skills.py` | `export_skill`, `install_skill`, `get_skill_catalog`, `install_catalog_skill` | `B008` | 🔴 不可修復 | ADR-0066/0074：技能 export/install + 真技能策展目錄端點的依賴注入 |
| `routers/creation.py` | `create_skill_endpoint`, `create_mcp_endpoint`, `scaffold_mcp_endpoint` | `B008` | 🔴 不可修復 | ADR-0069 Phase D：創建端點管理員依賴注入（Depends 置於參數預設值） |
| `routers/project_rules.py` | get_reviewer_rules, save_reviewer_rules, import_reviewer_rules | `B008` | 🔴 不可修復 | ADR-0340 E3 給審查員的規則三端點的 `_require_authenticated` 依賴注入（Guard #24 合規） |
| `routers/ui_sessions.py` | resume_session_stream, list_active_streams, get_session_activity, get_session_task_list | `B008` | 🔴 不可修復 | ADR-0081 可恢復串流端點、ADR-0300 側欄工作狀態端點與 ADR-0343 PR 3 任務清單讀取入口的 `_require_authenticated` 依賴注入（Guard #24 合規） |
| `routers/ui_interjections.py` | add_interjection, list_interjections, retract_interjection, confirm_presence, leave_for_now | `B008` | 🔴 不可修復 | ADR-0249 插話端點、ADR-0366「我還在」與 ADR-0370「我先離開」的 `_require_human_requester` 依賴注入（Guard #24 合規） |
| `routers/away_permit.py` | get_away_permit, open_away_permit, end_away_permit | `B008` | 🔴 不可修復 | ADR-0374 離開許可三端點的 `require_human_requester` 依賴注入（Guard #24 合規） |
| `routers/ui_split.py` | 手動切分端點 | `B008` | 🔴 不可修復 | ADR-0264 手動切分端點的 `_require_authenticated` 依賴注入（Guard #24）；取代 `ui_sessions.py` 的匯出端點，總數不變 |
| `routers/ui_continue.py` | continue_interrupted_turn | `B008` | 🔴 不可修復 | ADR-0367 按「繼續」端點的 `_require_authenticated` 依賴注入（Guard #24） |
| `routers/feedback.py` | `submit_feedback`, `get_session_feedback`, `get_recent_feedback` | `B008` | 🔴 不可修復 | ADR-0084：回饋端點（提交/還原/檢視）的依賴注入（Depends 置於參數預設值；含 owner-gate） |
| `routers/chat_upload.py` | `upload_chat_file`（`File(...)`／`Form(...)`／`Depends(get_verified_identity)`） | `B008` | 🔴 不可修復 | 聊天上傳 Phase 2：multipart 上傳端點的 FastAPI 依賴注入（File/Form/Depends 置於參數預設值，框架慣例）|
| `routers/ask_user.py` | `submit_answer` | `B008` | 🔴 不可修復 | ADR-0085：ask_user 答案端點的依賴注入（Depends 置於參數預設值） |

### 服務層 (Services)

| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `services/dispatch_callback_store.py` | L109, L117 | `PLW0603` | 🔴 不可修復 | ADR-0051 Singleton 模式：`get_callback_store` 與 `_reset_callback_store` 需要 `global _store` 宣告維護模組級 singleton；等同既有 `session_manager.py` 等 Singleton 模式 |
| `services/ask_user_store.py` | `get_ask_user_store`, `_reset_ask_user_store` | `PLW0603` | 🔴 不可修復 | ADR-0085 Singleton 模式：同 dispatch_callback_store，`global _store` 維護模組級 singleton |
| `services/setup_service.py` | L85, L89, L98, L101, L118, L121, L124 | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0053：`SetupService` 必須讀取目前生效的環境變數（非 Pydantic Settings 快取），以回報系統的真實設定狀態；含 bug② `_is_workspace_root_default`（WORKSPACE_ROOT）＋D#15 `_get_configured_api_keys` 改 registry 衍生 provider 清單（值仍讀 os.environ、含 tavily）|
| `services/setup_service.py` | L37, L40, L150, L156, L170 | `TRY003` | 🔴 不可修復 | ADR-0053：欄位輸入驗證錯誤訊息需說明具體欄位名稱（如 "dispatch_token must not be empty"），採局部變數模式；L37/L40 為 bug② `_validate_host_dir`（宿主目錄非空／原生模式目錄存在驗證）helper |
| `services/auth_service.py` | L54 | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | `resource_manager` 初始化時序競態破壞 |
| `services/telemetry.py` | L12 | `TID251` | 🔴 不可修復 | 舊版背景任務的物理路徑定址 (SSOT 豁免) |
| `ToukaLocal/touka_local/grants.py` | `GrantBook.__init__`（`clock`） | `TID251` | 🔴 不可修復 | ADR-0353 PR 3b：走訪完成時間存進基準、確認時判斷過期，要真實時間；小幫手是獨立的 Windows 程式，載入不到 `time_utils`（同 `operations.py` 的 per-file-ignores，ADR-0312） |
| `services/authorization_gateway.py` | 4 個共用授權函式＋`require_human_requester`（ADR-0249）的 `Depends(get_verified_identity)`；`require_fresh_verification`（ADR-0352）的 `get_verified_identity` 與 `auth_scheme` | `B008` | 🔴 不可修復 | ADR-0239：Authorization Gateway；各 router 的 `_require_*` 改為指向這些函式的別名（ADR-0377 刪掉 `require_owner_or_admin`），原本分散的 B008 收斂於此 |
| `services/execution_broker.py` | `run_sync` | `S603` | 🔴 不可修復 | ADR-0239：同步子程序的單一啟動入口，純轉傳 argv／kwargs；TID251 由 `ruff.toml` per-file-ignores 豁免 |
| `services/permission_service.py` | L76-L89 | `SLF001` | 🔴 不可修復 | 單例模式重設時存取內部屬性；P5 同步清除 `_permission_config_health`，避免測試單例沿用 degraded 快照 |
| `services/resource_manager.py` | L54, L389, `_is_known_agent` | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | `async_db` 反向導入破壞；（`agent_drive_for` 延遲載入 `identity_service` 那處已隨 ADR-0325 刪掉）；`_is_known_agent` 延遲載入 `agent_service`，破 agent_service→soul_io／custom_io→resource_manager 循環（ADR-0303） |
| `services/resource_manager.py` | (已刪除) `agent_drive_for` | `IDENTITY_SSOT` | 🟢 已修復 | ADR-0325：看板路徑只看編號，不再跨身分查註冊身分，方法刪掉 |
| `services/skill_service.py` | L30 | `SLF001` | 🔴 不可修復 | 單例重設 |
| `services/sns_gateway.py` | 已移除 | `LOCAL_IMPORT_BAN` | 🟢 已修復 | ADR-0276：啟動時注入服務 context，事件入口不再延遲匯入 main。 |
| `services/soul_service.py` | `_resource_manager`, `inject_context_summary` | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | `soul_service`/`resource_manager`/`async_db` 循環破壞（含 ADR-0092 context_summary 讀取）；原本 `get_soul_data` 裡的那一處移到 `_resource_manager`，`get_soul_data` 與 `_soul_dir` 共用（ADR-0303，數量不變）；`inject_home_messages` 那一處 ADR-0306 拿掉（主線讀家後交給它） |
| `services/context_snapshot_service.py` | `get_context_snapshot` harness (×3) | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | ADR-0133：快照 harness 於函式內延遲載入 `AnthropicRequest`／`PipelineContext`／`proxy_service.pipeline`——後者匯入整條中介層 pipeline，頂層匯入會與 services 層形成重循環 |
| `tools/subagent_tools.py` | `_assemble_subagent_request` | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | Phase 1 in-process 子代理：組裝走真實 `proxy_service.pipeline`（ADR-0133 同款 harness），頂層匯入會經 middleware→tools 形成重循環 |
| `services/user_service.py` | L87, L111, L149, L246, L289, L307, L316, L331, L346, L360 | `SLF001` | 🔴 不可修復 | 呼叫 `AuthService` 的私有 `_atomic_users_write` 進行 users.json 的安全原子落庫 (N11 fix；含 DA25 `change_own_password` 自助改密碼；L307、L322 是 ADR-0254 H12 補記的 `rename_owned_agent`、`claim_owned_agent`) |
| `services/step_up_service.py` | `StepUpService._write` | `SLF001` | 🔴 不可修復 | ADR-0352：本人驗證的每次寫入在 users.json 的同一把鎖裡判斷與修改（禁令 21），和 `user_service.py` 相同，經 `AuthService._atomic_users_write` |
| `services/agent_reset/guard.py` | L33 | `BLE001` | 🔴 不可修復 | 軌B Batch 6：`_has_real_persona` 列舉真實 agent 失敗時無法證明目標「非真實 agent」，保守視為有 persona→拒絕重置（fail-closed 安全閘） |
| `services/agent_reset/primitives.py` | L151 | `BLE001` | 🔴 不可修復 | 軌B Batch 6：同行程記憶模組（ToukaMemory）未載入或初始化失敗時整段不可用，`_memory_manager` 須廣捕優雅降級為「跳過記憶清除」，不得中斷其餘 store 清除 |
| `services/agent_reset/orchestrator.py` | L169, L180 | `BLE001` | 🔴 不可修復 | 軌B Batch 6：破壞性重置採 best-effort——單一 store 的 purge（L169）或殘留自檢（L180）失敗須收進報告並續清其餘 store，不可因單點失敗中斷整體清除 |
| `services/memory_scrub/swap.py` | `guard_item` | `BLE001` | 🔴 不可修復 | ADR-0270：清除連備份「一檔一個邊界」——任何一檔的意外只記日誌、記成這一檔的 `internal_error` 失敗項目，不中斷其他檔；已知的失敗（記憶庫、檔案、zip 錯誤）在前面各自轉成原因代碼 |
| `services/memory_scrub/orchestrator.py` | `_attempt` | `BLE001` | 🔴 不可修復 | ADR-0270：每一類別與重查的邊界——類別本身出錯時留下 `kind=category` 的失敗項目（`internal_error`），重查失敗記成未知；不讓一類的意外吞掉其他類別與稽核 |
| `services/memory_scrub/orchestrator.py` | `run_after_reset` | `BLE001` | 🔴 不可修復 | ADR-0270：清除開始後的安全網——重置已經成功，任何一般意外都改成 `ran=True、complete=False、reason=internal_error` 的報告（端點照常 200）並補寫結果稽核；`CancelledError` 照樣往外丟 |
| `services/isolation/executor_server.py` | `make_private_dir`、`_claim_ipc`（×2） | `IO_PRISON_VIOLATION` | 🔴 不可修復 | ADR-0272 §2.1：執行器伺服器跑在獨立的 `touka-executor` 容器，依設計不可載入 `src.config`／ResourceManager（匯入邊界由 `tests/lint/test_executor_server_imports.py` 釘住），同 Heartbeat「獨立容器本地檔案存取」先例。三處：建自己的 state 資料夾（`Path.mkdir`，0700）、ipc 的 flock 鎖檔（`os.open`）、啟動時刪殘留的 socket 與 `alive`（`Path.unlink`）。其餘檔案動作用 mkstemp＋`Path.replace`、umask 建 socket、`os.scandir`、`read_bytes`、`shutil.rmtree`，不需豁免 |
| `services/identity_service.py` | `ldh_identity` | `IDENTITY_SSOT` | 🔴 不可修復 | ADR-0304：首裝卡發卡（`X-Agent-ID`）與驗卡（JWT 的 `sub`）手上只有 id 字串，這個函式就是把它轉成 `AgentIdentity` 的地方（同檔 `get_identity(identity_id)` 的角色），轉換之前沒有身分物件可傳 |
| `sandbox_kernel/launcher.py` | `_exec`（`target_env`） | `TID251`、`ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0275 §4：啟動器是信任根，只能用標準函式庫、以 `python -I -S` 依路徑執行（禁令 66②），不能經 `src.config`；`os.environ` 是 spawn 端已經過允許清單的那份環境。只在套完 Landlock、rlimit、關 fd 之後讀一次，和 spec 的 `exec_env`（已驗證、禁令 19 那一套已移除）合併成交給 `execvpe` 的環境，不當設定讀、也不寫回自己的 `os.environ`。同 ToukaDispatch `_build_child_env`「獨立進程無法依賴 `src.config`」先例 |
| `ToukaLocal/install.py`、`ToukaLocal/touka_local/app.py` | `run`、`main` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0312：小幫手跑在容器外，載入不到 `src.config`；只在入口讀 Windows 的使用者資料夾位置 |

### 工具與工具箱 (Tools & Utils)

| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `tools/grok_imagine_server.py` | L15 | `BASICCONFIG_BAN` | 🔴 不可修復 | 獨立 MCP 伺服器必須將日誌導向 stderr 以保護 stdout 作為 JSON-RPC 通訊通道；無法共用 `logging_config.py` 的 setup_logging()（後者輸出至 stdout） |
| `tools/execution_context.py` | `ToolExecutionContextKwargs.agent_id` | `IDENTITY_SSOT` | 🔴 不可修復 | ADR-0214：builder 只接受已驗證 `AgentIdentity`；此欄位是投影給 legacy tool kwargs 的字串 metadata，不作授權 principal。 |
| `models/history.py` | L28 | `RAISE_STRING_BAN` | 🟢 已修復 | 已重構為自定義 HistoryValidationError |
| `protocols/manager.py` | L106 | `RAISE_STRING_BAN` | 🟢 已修復 | 已重構為自定義 ProtocolError |
| `tests/unit/test_h1_h2_h6_security.py` | L162 | `S105` | 🔴 不可修復 | 測試 mock 設定 refresh_token_jti 欄位為已知測試字串，非真實密碼 |
| `main.py` | L9 | `F401` | 🔴 不可修復 | 要比 `memory_server` 早載入，先記下環境原本有哪些鍵（ADR-0151 修訂） |
| `main.py` | L29 | `F401` | 🔴 不可修復 | 確保 `config` 優先載入以設定環境變數 |
| `main.py` | L88 | `TRY003`, `TRY301` | 🔴 不可修復 | 啟動階段的異常捕獲與提示 |
| `main.py` | L212 | `B008` | 🔴 不可修復 | FastAPI 依賴注入 |
| `tools/editor.py` | L38-L52 | `TRY003` | 🟢 已修復 | 已將權限異常訊息提取至局部變數 |
| `tools/editor.py` | L83-L89 | `ARG001` | 🔴 不可修復 | 統一工具介面協議規定的未使用參數 |
| `tools/editor.py` | L125 | `S104` | 🔴 不可修復 | 監聽全介面 (IDE 通訊) |
| `utils/async_db.py` | 已移除 | `S608` | 🟢 已修復 | ADR-0276：嚴格家快照採固定 SQL 字面量與兩個參數，不再需要豁免。 |
| `utils/custom_io.py` | L13 | `TID251` | 🔴 不可修復 | 跨模組物理路徑解析備援 |
| `services/process_registry.py` | L30 | `S603`, `S607` | 🔴 不可修復 | P5d：Windows `taskkill /F /T` 連坐殺 bash 孫進程；固定參數 list + shell=False，零注入面 |

---

## ToukaDispatch（`ToukaDispatch/`）

### `server.py`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L30, L43 | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ToukaDispatch 為獨立進程入口點（ADR-0082 後由 proxy spawn，仍非 proxy 模組），無法依賴 ToukaProxy 的 `src.config` 模組；必須直接讀取 `DISPATCH_PORT`、`DISPATCH_TOKEN` 環境變數（Vuln 3：`import secrets` 移除後行號位移，淨計數不變） |
| L33 | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | `TOUKA_PROXY_URL`：ADR-0051 回呼通道需要 ToukaProxy URL；獨立進程無法從 ToukaProxy `src.config` 讀取，必須直接讀取環境變數（ADR-0082 後由 DispatchSupervisor 注入 localhost 值） |
| `_bind_host` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0082：綁定位址 secure-by-default（預設 127.0.0.1、compose 顯式升開）；獨立進程入口點直讀 `DISPATCH_BIND_HOST`（原 L38 硬編 `0.0.0.0` 的 `S104` 豁免隨之移除） |
| `_build_child_env` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0067：自動召喚需 whitelist 淨化 `dict(os.environ)` 後傳給外部 AI 子進程；獨立進程直讀環境變數 |
| `_invoke_external_ai` | `S603` | 🔴 不可修復 | ADR-0067：fire-and-forget 召喚外部 AI；command 全來自 dispatch_hooks.json 白名單 list + shell=False，零指令注入面 |
| L52 | `IDENTITY_SSOT` | 🔴 不可修復 | `_DispatchIdentity` 使用 `agent_id: str` 欄位——獨立容器協約，無法 import ToukaProxy `AgentIdentity` |
| L237, L263 | `BLE001` | 🔴 不可修復 | ADR-0051：`_notify_touka_proxy` 與回呼觸發段落需靜默失敗——回呼網路失敗不應中斷外部 AI 的主要任務回報 |

---

## 腳本與工具（`scripts/`）

| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `lint_ssot.py` | L11 | `TC003` | 🔴 不可修復 | `Iterator` 用於 `get_files()` 的執行時期型別標註，無 `from __future__ import annotations` 時移入 TYPE_CHECKING 會導致 `NameError` |
| `backfill_session_owner.py` | L36, L50 | `LOCAL_IMPORT_BAN` | 🔴 不可修復 | 一次性運維腳本的 script-only 延遲載入（`src.config`／`src.utils.async_db`）：頂層匯入會使 `--help` 都觸發完整 config 載入（bootstrap/load_dotenv）；亦利於測試以 importlib 沙盒載入 |
| `hermetic_gate/npm_offline_gate.py` | `_run` | `S603` | 🔴 不可修復 | P8-B RED 1 只接受 resolved absolute npm executable 與固定 lifecycle argv，`shell=False`；offline cache miss／非零 exit fail-loud。 |
| `after_update_check.py` | `in_the_browser` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0344：容器外的命令列，載入不到 `src.config`；把目前的環境交給 Playwright，但拿掉 `DEBUG`、`PWDEBUG`（除錯紀錄會寫出密碼），另加結果資料夾、測試帳號與密碼檔的位置（不含密碼）。 |
| `hermetic_gate/npm_offline_gate.py` | CLI environment | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | 獨立 hermetic CLI 必須先看 inherited keys，大小寫不敏感拒絕 npm/proxy overrides，再重建 credential-free allowlist child env；production 業務碼不直接讀 env。 |
| `record_tool_eval_baseline.py` | pre-import sandbox environment | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0214 manual CLI 在 provider-capable product import 前，必須把 config／bootstrap／dynamic model／dispatch／judge／search 寫入面錨定至受控設定。 |
| `ToukaIDE/scripts/build_marketplace_candidate.py` | `_offline_child_environment`, `_run_subprocess` | `ENV_SSOT_VIOLATION`, `S603` | 🔴 不可修復 | ADR-0218：release CLI複製child env後移除publish bearer並強制npm offline；單一離線子進程咽喉只接受解析後的Node、驗證過的package-local npm／repo-local vsce JavaScript entry與固定Git argv；`shell=False`，且不含login／publish。 |

---

### 固定子程序入口（ADR-0278；braces 回補的入口已由 ADR-0282 退役）

| 路徑／接點 | 規則 | 原因與限制 |
| --- | --- | --- |
| `scripts/lint_ratchet.py::_run` | `S603` ×1 | ADR-0278、ADR-0298、ADR-0331：ruff、pyrefly、vulture、複雜度與 git 共用的子程序入口。git 用 `shutil.which` 解析出的執行檔跑固定 argv：比對時只跑 `ls-files`（ADR-0278 §8，找不到 git 或異常結束就失敗），測試在暫存小 repo 另跑 `init`、`add -f`、`hash-object -w`、`update-index`；工具以 `sys.executable -m <工具>` 跑固定 argv（ruff：五個產品資料夾、`--no-cache`、JSON 輸出；pyrefly：`--config pyproject.toml`、目前的直譯器、JSON 輸出；vulture：五個產品資料夾加白名單、固定門檻與排除的裝飾器；複雜度：ruff C901 的固定參數 `COMPLEXITY_ARGS`，可在暫存小專案的資料夾跑），`shell=False`、有逾時；工具異常結束就失敗，不當成 0 個違規。 |
| `tests/lint/test_tests_readme_listing.py::git_ls_files` | `S603` ×1 | ADR-0278：以 `shutil.which` 解析出的 git 跑固定 argv `ls-files -z -- <pathspec>`（`tests` 或全 repo），`shell=False`、`check=True`；找不到 git 就失敗、不跳過。 |
| `tests/lint/test_release_licensing.py::_dockerfiles` | `S603` ×1 | 映像授權檢查：以 `shutil.which` 解析出的 git 跑固定 argv `ls-files -z`，從結果挑出版控中的 Dockerfile，`shell=False`、`check=True`；找不到 git 就失敗、不跳過。 |
| `scripts/list_theme_violations.py`、`scripts/summarize_theme_violations.py` 的固定shell命令 | `S602` ×2 | 保留既有命令／診斷語義；不接收自由shell輸入。 |

## 測試與驗證（`tests/`）

Q12（2026-09-09）新增 1 處 `PATH_LITERAL_SSOT`：本筆 aggregate 315→316、該規則 7→8；僅固定官方映像 Config 樣本，沒有變更業務路徑解析。


| 檔案 | 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|------|
| `unit/test_p8b_supply_chain_gate.py` | Dockerfile PATH oracle | `PATH_LITERAL_SSOT` | 🔴 不可修復 | 精確核對 Dockerfile PATH 契約的 fixture 字串，非執行期存取；不拆接或弱化 equality。 |
| `unit/test_hard_floor_roots_security.py` | L751, L752 | `PATH_LITERAL_SSOT` | 🔴 不可修復 | 核對 `ResourceManager` 在 Docker 回傳的容器工作區掛載點（compose 的 `/app/workspace`）；期望值必須是字面值，不能用被測的產品屬性算（ADR-0246 R-2c）。其他仿佈局測試改用中性前綴 `/ctr`，不需要豁免。 |
| `integration/test_api_schema_sync.py` | L58 | `TRY003` | 🔴 不可修復 | 測試失敗時的詳細錯誤提示 |
| `integration/test_docker_deployment.py` | L104, L121 | `S603` | 🔴 不可修復 | 獲取出錯容器的運行日誌以便 debug |
| `integration/test_session_sandbox_no_residue.py` | `_run_child_pytest` | `S603` | 🔴 不可修復 | ADR-0251：E2E 用子程序跑這個直譯器的 pytest，確認程序結束後系統暫存沒有留下 `touka_test_session_*`；argv 固定、`shell=False`、乾淨環境、有逾時。 |
| `unit/test_facts_schema_migration.py` | L792（`test_t20_crash_journal_is_rolled_back_on_reopen`） | `S603` | 🔴 不可修復 | ADR-0256：要模擬升級中途當掉、留下殘留 journal，只能讓真的子程序在交易寫到一半時 `os._exit(1)`。子程序只用標準庫（`os`、`sqlite3`、`sys`），以 `sys.executable -I` 啟動（隔離模式：不讀 `PYTHONPATH`、不載入專案程式）；argv 固定、`shell=False`、有逾時，只寫 pytest `tmp_path` 裡合成的 DB。 |
| `smoke/run_all_smoke_tests.py` | L48 | `S603` | 🔴 不可修復 | 冒煙測試自動化指令執行 |
| `unit/test_samename_takeover_security.py` | L617、L805、L824、L833 | `SLF001` | 🔴 不可修復 | ADR-0326：用 `_atomic_users_write` 在沙箱 users.json 放擁有清單；呼叫 MonitorLayer 換身分的那一步，鎖住「聊自訂模型時身分仍是人類」；取系統清理用的排程橋（只給 `agent_leftovers` 用，不開放成公開函式）測逐筆刪除 |
| `unit/test_samename_sessions_security.py` | L243、L320、L321、L654 | `SLF001` | 🔴 不可修復 | ADR-0326 PR 3a：呼叫 GDPR 匯出收集那步，驗原本的人類匯出時還拿得到解除綁定的對話；直接問專案的讀、改權限判斷，驗新擁有者碰不到沒有擁有者的舊專案；包住取消註冊那步，驗解除綁定發生在鎖內、取消註冊之後 |
| `unit/test_ldh_cardless_no_type_flag.py` | L44 | `SLF001` | 🔴 不可修復 | G03 回歸鎖需直接呼叫 `_atomic_users_write` 清空沙箱 users.json，建立「系統未認領」的 LDH 前提 |
| `unit/test_soul_stepup_audit.py` | L27 | `SLF001` | 🔴 不可修復 | G05 AUDIT 回歸鎖需直接呼叫 `_atomic_users_write` 清空沙箱 users.json，建立 admin 驗步升稽核軌跡 |
| `unit/test_soul_model_registration_cache.py` | L34, L40, L43, L54, ＋G20/G22 | `SLF001` | 🔴 不可修復 | G07 快取權威回歸鎖需直接讀 `model_manager._models_cache`／呼叫 `_save_config`、並 `inspect.getsource(souls._update_models_config)` 驗不繞快取直寫；G20/G22 冪等/裸條目驗證亦需讀 `_models_cache` |
| `unit/test_env_persistence_anchor.py` | L55 | `SLF001` | 🔴 不可修復 | G13 探針鍵純度守衛需讀 `config._ENV_PERSISTENCE_PROBE_KEYS` 與雙 compose 的 proxy environment 做交集為空斷言 |
| `unit/test_rhythm_logic.py` | L42 | `SLF001` | 🔴 不可修復 | 測試內部狀態決策邏輯 |
| `unit/test_user_service_concurrency.py` | L42, L99 | `SLF001` | 🔴 不可修復 | 並發測試需直接呼叫 `_atomic_users_write` 設置 token 狀態與模擬競態旋轉 |
| `unit/test_auth_service_data_resilience.py` | L71, L90, L107, L131, L153, L154, L179, L185 | `SLF001` | 🔴 不可修復 | 資料韌性測試需直接呼叫 `_read_users`、`_write_users`、`_atomic_users_write` 驗證內部行為 |
| `unit/test_heartbeat_token_ssot.py` | L87 | `SLF001` | 🔴 不可修復 | Token 優先鏈測試需存取 `StorageService._env_token` 驗證注入值 |
| `unit/test_mission_manager_bugfixes.py` | L246 | `SLF001` | 🔴 不可修復 | C2 修復驗證：直接呼叫 `_resolve_target_agent_id` 確認非 Supervisor 身分拋出 PermissionError |
| `unit/test_permission_service.py` | 多處 | `SLF001` | 🔴 不可修復 | PermissionService 突變補測：直接呼叫 `_check_pattern`／`_load_config`／`_load_identity_map`／`_load_policies` 驗證私有載入與安全邏輯邊界；P2 授權解析改走公開 `resolve_grants` |
| `unit/test_permission_service_sandbox_isolation.py` | L34-L83 | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | 測試動態切換 TOUKA_CONFIG_DIR 環境變數與路徑重置。 |
| `unit/test_live_api_consent.py` | process environment oracle | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0214 回歸鎖須驗證 pytest 在任何產品 import 前停用計量功能、清空 provider credential 並錨定 sandbox env file。 |
| `e2e/serve_real_backend.py` | 模組頂層 `os.environ.update` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0295：測試用的後端入口要在沙盒建好之後、載入產品之前設定環境。`enable_smoke_sandbox` 會覆寫 `_SANDBOX_FLAGS`（這四個變數裡只有 `ENABLE_DYNAMIC_MODELS` 在內），所以這一個不能由上層帶進來；其他三個放在一起，讓這個環境的設定集中在一處。 |
| `unit/test_smoke_sandbox_governance.py` | process environment mutation oracle | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0214 回歸鎖須對 sandbox helper 的 process environment mutation 做完整斷言，並在 `finally` 還原原始 mapping。 |
| `unit/test_isolation_zone_shapes.py` | `test_whitelist_by_shape` 的 `st/proxy/home/x` | `PATH_LITERAL_SSOT` | 🔴 不可修復 | ADR-0293：相對於假 state 根的版面路徑，`home` 是 sandbox state 真實的資料夾名（`isolation/profiles.py`），不是實體路徑；換成別的名字就不是真實版面。 |
| `unit/test_local_bridge_service.py` | `test_host_mount_roots` | `PATH_LITERAL_SSOT` | 🔴 不可修復 | ADR-0312：驗證 Windows 絕對路徑和各種 POSIX 寫法的 Windows 磁碟會被當成主機路徑送給小幫手，字面量就是測資 |
| `support/local_commands.py` | `PLAIN`、`UNCLEAR` 各 1 處 | `PATH_LITERAL_SSOT` | 🔴 不可修復 | ADR-0353 PR 5：驗證指令參數裡的 Windows 路徑原樣交給程式、程式的位置不能是絕對路徑，字面量就是測資，不碰檔案系統。 |
| `unit/test_zone_tripwire.py` | `test_the_full_run_flag_is_not_inherited_by_child_runs` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0293 Z9：確認 conftest 已從行程環境移除全量檢查旗標（`TOUKA_Z9_FULL_RUN`），測試再開的 pytest 不會繼承。 |
| `zone_mutations.py` | `_env` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0293：改壞清單執行器只用標準函式庫，複製目前環境給子 pytest，去掉全量檢查旗標、補上複本的 `PYTHONPATH`。 |
| `proxy/characterization/harness.py` | `_is_ci` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | model-p1a U4：讀 `CI`（GitHub Actions 預設 `CI=true`），CI 上缺 golden 改為失敗、本機維持錄製＋skip；測試基建門檻，非產品設定。 |
| `unit/local_helper/test_local_helper_release.py` | `test_what_this_repository_publishes` | `ENV_SSOT_VIOLATION` | 🔴 不可修復 | ADR-0358：讀 `CI`：本機沒有 `origin/main`、`origin/dev` 時略過版號比較，CI 上缺了要失敗；測試門檻，非產品設定。 |
| `integration/test_server_lifecycle.py` | L37 | `S603` | 🔴 不可修復 | 啟動與中斷 ToukaProxy 伺服器整合測試，需要呼叫 subprocess.Popen |

---

---

## ToukaChat（`ToukaChat/src/`）

### `src/lib/ThemeContext.tsx`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L26, L34 | `LOCALSTORAGE_SSOT` | 🔴 不可修復 | Theme SSOT 初始化讀取，純字串，SSR 相容需直接存取 |
| L73, L79 | `LOCALSTORAGE_SSOT` | 🔴 不可修復 | CSS 變數應用前必須先持久化，且需同步觸發 `applyTheme/applyFontSize` |

### `src/lib/SystemStatusContext.tsx`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L37 | `LOCALSTORAGE_SSOT` | 🟢 已修復 | 已改用 getLocalStorageItem 規格化讀取 |

### `src/hooks/settings/useSettingsTab.ts`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L18, L27 | `LOCALSTORAGE_SSOT` | 🟢 已修復 | 已改用 useLocalStorage 統一存取 |

### `src/app/page.tsx`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L76 | `LOCALSTORAGE_SSOT` | 🟢 已修復 | 已改用 getLocalStorageItem 規格化讀取 |

### `src/lib/connections.ts`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L63 | `FETCH_SSOT` | 🔴 不可修復 | `refreshAccessToken` 認證續期直呼 `/auth/refresh`；不可經 `fetchTouka`（否則觸發其送出前續期而遞迴），且為 single-flight SSOT |
| L232 | `FETCH_SSOT` | 🔴 不可修復 | `fetchTouka` 核心定義：此處即為授權的 HTTP 客戶端 SSOT，必須調用原始 `fetch` |
| L371 | `FETCH_SSOT` | 🔴 不可修復 | `fetchChatStream` 多供應商 SSE 串流（Ollama/OpenAI/xAI），URL 格式與 `fetchTouka(proxyUrl, path)` 簽名不相容，且 Auth 已手動嵌入 Headers |
| L350 | `FETCH_SSOT` | 🔴 不可修復 | `isProxyReachable` 換網址前探測新後端：必須不帶任何憑證、不跟隨轉址，`fetchTouka` 一律帶 cookie，不能共用 |

### `src/hooks/useAgentSSE.ts`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L93 | `FETCH_SSOT` | 🟡 可修復（低） | SSE 串流 fetch 連線在 hook 內部定義，需自行傳入 streamUrl |
| L133 | `FETCH_SSOT` | 🟡 可修復（低） | Hook 接受呼叫方提供的完整 URL（`postUrl`），可能含 IDE 外部端點，無法拆分為 `fetchTouka(proxyUrl, path)` 格式；未來可重構 hook 介面為 `(proxyUrl, path)` 形式 |
| L155 | `FETCH_SSOT` | 🔴 不可修復 | Fire-and-forget LSP 健康探針（`.catch(() => {})`），無需 Auth，改用 fetchTouka 無實質安全收益 |

### `src/lib/error_handler.ts`

| 行號 | 規則 | 狀態 | 原因 |
|------|------|------|------|
| L76 | `CONSOLE_BAN` | 🔴 不可修復 | `logSSOTError()` 是全系統 Console 呼叫的 **SSOT 封裝層**，其內部必須呼叫 `console.error` 以完成日誌輸出職責。行級豁免精確限定於此行，不允許擴散至其他位置。 |


---

## 擴充指引

新增 `# noqa` 時，請同步在此文件補充一列，格式如下：

```
| L行號 | `規則代碼` | 🔴/🟡 狀態 | 一句話說明豁免原因 |
```

> 若同一規則在同一檔案多次出現，可合併為一列並標註行號範圍（如 `L53, L69`）。

### ADR-0228 原生工具契約（2026-09-15；精確 +2）

| 檔案／欄位 | 規則 | 理由 |
|---|---|---|
| `ToukaMemory/src/memory_server/tools/contracts.py`／`MemoryDuplicatesInput.target_id` | `IDENTITY_SSOT` | factual 記錄識別字，並非授權 principal；身分仍由已驗證 context 注入。 |
| `tests/unit/test_native_tool_payload_contracts.py`／context 注入斷言 | `PAC_MANUAL_LEVEL_CHECK` | 只核對正式執行入口傳給 backend 的既有安全級，不在產品重刻策略。 |


## 可靠性 R2 精確增量（2026-09-21，來源候選）

| 檔案／接點 | 規則 | 理由 |
|---|---|---|
| `ToukaProxy/src/routers/ui_sessions.py`／stream state Depends | `B008` +1 | FastAPI 執行期依賴注入，沿原認證門檻。 |
| 同檔／SessionSnapshotResponse import | `TC001` +1 | FastAPI 在 runtime 解算回傳型別，不可移至 TYPE_CHECKING。 |
| `ToukaProxy/src/routers/proxy.py`／UI admission | `ERROR_SSOT_VIOLATION` +1 | 固定 `FailedResult` envelope 的 precommit revision 衝突以 409 拒絕；沒有原輸入或 cause。 |
| `tests/unit/test_session_persistence_ordering.py`／auth_level 讀回 | `PAC_MANUAL_LEVEL_CHECK` +2 | owned SQLite 回歸斷言 None 不變更既有安全級，非產品授權判定。 |
| 同檔／三處故障注入 SQL | `S608` +3 | column 僅來自有限 pytest 參數，值仍參數化，資料庫由 owned fixture 建立。 |

Guard19 的標準規則集合不統計 TC001／S608；此處登錄理由，不虛增架構規則總數。歷史 211 起點不變。


## ADR-0246 U2c-4 精確增減（2026-10-12）

| 檔案／接點 | 規則 | 理由 |
|---|---|---|
| `ToukaProxy/src/routers/ui_sessions.py`、`routers/debug.py`、`routers/heartbeat.py`／`AuthMode` import | `TC001` +3 | 三模式 Literal 用在 Pydantic request model 欄位；模組有 postponed annotations，移入 TYPE_CHECKING 會留下未完成的 schema。 |
| `tests/unit/test_monitor_authlevel_gate.py` | `PAC_MANUAL_LEVEL_CHECK` -5 | 模式授權移到 session 寫入；本檔改斷言 MonitorLayer 不產生模式，用 `ctx.auth_level` 屬性讀取，不再需要豁免。 |
| `tests/unit/test_auth_mode_authority_security.py`／快照與清單讀回 | `PAC_MANUAL_LEVEL_CHECK` +2 | 沙箱 DB 寫入舊值後，斷言公開快照與清單回傳對照後的模式名稱；非產品授權判定。 |

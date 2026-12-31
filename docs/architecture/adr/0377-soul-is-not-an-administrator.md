# ADR-0377：靈魂不是管理員；對話可以共用，專案不行

- 狀態：✅ 已實作（大審查第 3 批，越權）
- 2026-12-24：[ADR-0378](0378-project-folder-on-the-users-computer.md) 在同一個問題後面多問「專案在哪裡」（決定 9、11 的原因多兩種），並補上限制 13。決定 11 最後一句收緊：沒有驗證指令的互審，只有專案是別人的時才照常；讀不到主人或位置時不審，在電腦上時等人確認。
- 2026-12-25：補決定 14（維護者決定），限制 1 解除。
- 2026-12-31：[ADR-0400](0400-schedules-know-who.md) 修訂：有記是誰排的排程會核對專案主人；更新前就有、還沒記到誰名下的照舊不核對。
- 日期：2026-12-24
- 決策者：維護者（核准大審查第 3 批的計畫；規則文字「Owner／管理員」改「管理員」另外同意）
- 修訂：[ADR-0239](0239-authorization-gateway-and-execution-broker.md)（拿掉 `require_owner_or_admin`，`require_privileged` 改看管理員與 Debugger）、[ADR-0104](0104-debugagent-destructive-reset.md)（重置改成只有管理員，當時否決過）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（自主設定與審查員清單的端點）、[ADR-0303](0303-soul-names-and-who-can-create-souls.md)（`shares_human_owner` 收緊、系統代理人的名稱不能取）、[ADR-0147](0147-soul-role-type-binding.md)（DebugAgent、DispatchAgent 不算靈魂）、[ADR-0304](0304-identity-safeguards.md) 決定 5（對話綁的專案每次使用都核對）、[ADR-0372](0372-turn-limits-and-spend-cap.md) 決定 11（檢查搬到聊天入口最前面）、[ADR-0309](0309-subagent-project-and-read-only.md)（子代理「沒有專案」的說明）、[ADR-0069](0069-touka-native-creation-engine.md)、[ADR-0074](0074-skill-catalog-curated-real-skill-install.md)、[ADR-0084](0084-message-feedback-collection.md)（建立、安裝與看所有回饋的端點改成只有管理員）、[ADR-0148](0148-skill-advertising-rbac-and-install-approval.md)、[ADR-0149](0149-evolution-deploy-approval-wiring.md)（對話裡的安裝與部署只給主人全是管理員的靈魂）
- 相關：[ADR-0141](0141-role-plane-separation.md)（人類與代理人的權限分開）、[ADR-0154](0154-foreground-soul-identity-assumption.md)（在網頁聊天時換成靈魂的身分）、[ADR-0245](0245-model-layer-stage-2a.md)（`X-Agent-ID` 只能切進靈魂）、[ADR-0327](0327-sns-reach-only-the-bot-owners-souls.md)（SNS 另有自己的規則；它照留的「一般使用者能改機器人綁誰」由這次的 A 關上）、[ADR-0343](0343-task-list-per-conversation.md)（`/debug/execute` 現在只剩管理員與 Debugger）
- 影響範圍：ToukaProxy `services/authorization_gateway.py`、`services/identity_router.py`、`services/isolation/policy.py`、`services/approval_flow.py`、`services/soul_service.py`、`models/context.py`、`routers/`（`bots`・`creation`・`debug`・`feedback`・`group_settings`・`heartbeat`・`mcp`・`proxy`・`skills`・`souls`・`stats`；其他只改說明文字）、`tools/`（`terminal`・`mission_tools`・`project_tools`・`subagent_tools`・`builtin/git_tool`・`builtin/creation`・`builtin/evolution`・`builtin/system`）、`services/tool_executor.py`、`utils/project_rules_db.py`、`utils/soul_io.py`、`scripts/native_tool_contract_baseline.json`；ToukaChat 只有 `api.ts` 的說明文字與一句註解。沒有新端點、沒有新錯誤碼，網頁不用改

## 背景

一般帳號打 API 時可以帶 `X-Agent-ID` 切成自己擁有的靈魂，身分就變成那個靈魂、角色是 `Owner`。`Owner` 的意思是「在對話裡可以用自己的工具」，可是很多管全系統的端點也放行它：連線與金鑰設定、機器人、MCP、技能、模型、自主設定、所有人的記憶與紀錄。所以有靈魂的一般帳號，等於也能碰管理員的設定。網頁、VS Code 外掛、小幫手都不送這個標頭，平常用不到；要自己組請求。

聊天入口另外有一個缺口：請求帶的對話編號只在一部分情況下核對過是誰的。兩個人共同擁有一個靈魂時，對話可以一起用（這是刻意的），但對話綁的專案也跟著能用，沒有再問專案是誰的。

系統自己用的兩個名稱（`DebugAgent`、`DispatchAgent`）也沒有擋：同名的靈魂會拿到系統代理人的角色。

## 決定

### A. 管全系統的設定，靈魂不行

1. **兩件事分開看**：管全系統的設定只看管理員權威（含管理員代打）與 Debugger；`Owner` 角色只管對話裡的工具。`AgentIdentity` 的判斷函式一個都沒改，改的是「哪些門用哪一個」。
2. **收的範圍**：58 個端點。56 個回 403；`GET /debug/tools` 照舊回空清單；`GET /souls` 只看得到自己。其中 11 個改成只有管理員，錯誤碼從 `AUTH_PERMISSION_DENIED`（群聊名單是 `AUTH_OWNER_REQUIRED`）變成 `AUTH_ADMIN_REQUIRED`：機器人兩個、建立三個、看所有人的回饋、安裝技能兩個、重置 DebugAgent、群聊名單、從 MCP 清單安裝。`AUTH_OWNER_REQUIRED` 沒有人用了，編號留著不重用。
3. **靈魂被指派成 Debugger 也一樣**：一般帳號切進去照 `Owner` 算，工具不會變少（Debugger 繼承 Owner）。靈魂自己的登入卡目前只有首次安裝用；以後要發，角色也要先經過這個轉換。
4. **切成靈魂之後，看別的靈魂要「擁有我的每一位都擁有它」**：切換之後看不出是哪一位主人在用，只要有一位沒有目標，就可能是他。以前只要有一位同時擁有就過。用在編輯靈魂、兩個內容快照、兩個舊對話統計（`require_own_soul`）；沒有主人的靈魂都不行。代價：靈魂 X 由你和管理員共有、Z 只有你有時，切成 X 不能改 Z，要直接切成 Z。
5. **上一次真正送給模型的內容**（快照的 `include_last_payload`）只有管理員與 Debugger 看得到：它不分是誰那一輪的，共同擁有者的內容也在裡面。
6. **別名不改名**（`_require_creation_role` 等）：守衛認名字。`mcp.py`、`group_settings.py` 與重置的三個檢查留在函式裡，不改成 `Depends`，本文寫錯時照舊先回 422。這三個與另外 8 個端點的依賴由測試釘住。

### B. 對話編號要核對；專案每次都核對主人

7. **聊天入口最先核對對話編號**（`routers/proxy._authorize_request_session`）：編號放在本文或兩個標頭、有沒有要存檔、是不是無痕都一樣。不能用回 403；讀不到是誰的回 `SESSION_SAVE_FAILED`，不放行；不存在的編號照舊當新對話。用的編號和後面真的會用的是同一個（`turn_session_id`）。
8. **對話可以共用，專案不行**：共同擁有一個靈魂的人照舊能一起用對話，對話綁的專案只有專案主人（與管理員、Debugger）開口的那一輪用得到。沒有主人的舊專案照舊。專案主人寫的「給審查員的規則」不看是誰開口：它只會讓審查變嚴，對方開口的那一輪也照樣檢查，讀不到就轉人（禁令 70）。
9. **不能用就拒絕，並說原因**，不當成「沒有專案」。當成沒有，指令會改在靈魂的個人空間跑，看起來像成功了。原因有兩種：專案是別人的（`project_of_another_user`）、當下讀不到主人（`project_owner_unread`，請模型再試一次），免得主人自己的指令因為資料庫忙一下就跑到別的地方。
10. **每次用專案都核對，不在開始時算一次**：對話可能在這一輪中途才綁上專案，或換了主人。代價是每次多一個小查詢。要核對誰記在 `PipelineContext.session_project_requester`（沒寫＝不核對），群聊成員與子代理從父的那一輪複製，照同一個人核對。
11. **要跑指令的擋兩次**：判斷要不要核准之前先擋（不跳卡、不送審查員，三種模式都一樣）；真正執行前，讀完專案與資料夾之後再擋一次。第二次放在讀完之後是刻意的：先問再讀，主人剛好在中間換掉時，指令會跑到個人空間。任務的驗證指令不經過第一道，所以在互審前擋；沒有驗證指令的互審照常。
12. **重新觸發心跳照同一條規則**：對話綁的專案是別人的就回 403，在任何變動之前，「上次沒做完」那一筆留給專案主人。

### C. 系統用的名稱

13. **不能再把靈魂或自訂模型取名 `DebugAgent`、`DispatchAgent`**，不分大小寫，建立、用編輯建立或轉換、改名都一樣（422 `VALIDATION_ERROR`；自訂模型照舊 409）。升級前就有的同名資料夾不當成靈魂、不刪檔案。A 和 C 要一起上：`DebugAgent` 的角色是 Debugger，少了 C，叫這個名字的靈魂仍過得了設定的門。

### D. 對話裡會寫進全系統設定的工具（2026-12-25）

14. **對話裡能加技能或 MCP 的，只有主人全是管理員的靈魂**；管理員自己在設定頁加。技能和 MCP 是整個系統共用的，一般帳號的靈魂在對話裡加一個，所有人的靈魂都會用到；三個建立工具在 Manual、Auto 會跳核准卡，但按的人就是那個帳號自己，YOLO 連卡都沒有（部署與安裝自帶的視窗本來就只有管理員按得了，一起先擋，免得白等）。擋五個工具（`tools/builtin/creation.py` 的 `SYSTEM_TOOLS`）：建立的 `create_skill`、`create_mcp`、`scaffold_mcp`，部署演化工具的 `request_mcp_creation`，從內建市集安裝的 `request_skill_install`。主人裡只要有一位一般帳號就不行（和管理員共有的也是），讀不到主人就拒絕，請模型再試一次。沒有主人的靈魂也不行：不知道它替誰做事，不能當成管理員的；管理員在「使用者管理」把它給一位管理員就好，拒絕時會這樣說。執行器在跳卡、送審之前先擋，工具自己再擋一次，等自帶視窗之後也再看一次：那段時間主人可能換過；這時按核准的人在視窗上仍看到成功，真正的結果（沒有安裝）寫在對話裡。演化工具的提案、寫程式與試跑照舊；要求試跑完直接部署的，一開始就擋。草稿資料夾仍共用，所以管理員的靈魂部署時只用核准的內容重建（[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md) 的 2026-12-25 修訂）。

## 考慮過、沒有採用

- **看不能用的專案時當成沒有專案**：見決定 9。
- **只在一輪開始時核對一次專案主人**：見決定 10。
- **用不到專案的那一輪，連專案的審查規則也不看**：和專案無關的工具在那一輪照樣能用，少了這次檢查就比以前寬。所以查規則用的專案（`session_project_id_strict`）和「能不能用」（`usable_project`）分開。
- **改看登入的那個人是誰，不收緊「同一位主人」**：編輯靈魂的函式拿不到請求，非網頁的登入卡也沒有這個值。
- **ADR-0104 當時否決「重置只給管理員」**，理由是人類擁有者的角色可能是 `Owner`，按鈕會失效。現在人類只有管理員與一般使用者兩種，這個理由不成立。

## 一般使用者會感覺到的改變

設定那一段沒有人會感覺到。對話那一段有三種：

1. 接著聊共同擁有者的對話時，用不到對方的專案，工具會說明。
2. 沒有主人的舊對話，從外掛或直接打 API 會從 200 變成 403；網頁本來就讀不到它。
3. 管理員把自己的專案綁到一般使用者的對話時，那位使用者用不到。

2026-12-25 再多一種：請靈魂加技能或 MCP 時會被拒絕，要請管理員到設定頁做。管理員和一般帳號共有的靈魂也一樣。

## 限制

1. （2026-12-25 由決定 14 收掉：對話裡會寫進全系統設定的工具，只剩主人全是管理員的靈魂能用。沒有隔離的安裝裡，靈魂的主人核准的指令與建置仍改得到這些設定檔，所以帳號照舊只適合給信任的人。）
2. **保證的範圍是專案登記的主人**：核對的是專案登記時記下的主人；非人類身分建的專案沒有主人，照舊放行。
3. **心跳排程不核對**：排程還沒有記下是誰建的，喚醒時也不知道。要改排程的資料，另外做。
4. **擋的是直接用**：共用的對話仍是共用的，雙方都能留言、改模式、按一般的核准卡，這些會影響對方正在進行的這一輪和之後的，包括核准專案主人那一輪在他的專案裡跑的指令（原本就是這樣，另外處理）。取背景指令的結果與停止它，只看是不是同一個靈魂，不看是誰開的，所以共同擁有者開的那一條也算在內，包括在他的專案裡跑的（原本就有，另外處理）。
5. 403 會讓人知道「這個編號有對話」，沒有內容、標題或是誰的。不存在的編號就是新對話，藏不掉，接受。
6. 升級前就叫 `DebugAgent`、`DispatchAgent` 的靈魂仍會出現在清單，選了也不是靈魂；檔案要自己搬，人設資料夾和個人空間兩處都要。管理員把 `DebugAgent` 填進某人擁有的清單時，那個人看得到它的對話，但切不過去。
7. 切成自己靈魂的人（只有直接打 API 才會）用不到自己的專案，和專案頁現在的規則一致。
8. 沒有主人的舊對話（沒綁代理人的，或綁一般模型的），一般使用者直接打 API 也不能再用。`scripts/backfill_session_owner.py` 會把**所有**沒有主人的對話都歸給同一個人，包括心跳替別人的靈魂建的，所以只有單人部署可以用它補（預設只試算，由維護者自己跑）；多人部署不要用，目前沒有逐段補的工具，那些對話只有管理員能接著用。
9. 開著的終端串流在管理員被降權之後不會斷，原本就有，另外處理。（這一項原本還有一半：被刪除帳號的登入卡在到期前還能聊天。2026-12-25 已修，[ADR-0380](0380-sign-in-limits-and-password-work.md)。）
10. MCP 的資源與提示詞五個端點，管理員原本就 403，現在只剩 Debugger 能用。修它等於放寬，不放在這裡。
11. 管理員把某人的靈魂指派成 Debugger 時，它在網頁對話裡用工具仍是 Debugger 的權限；這是管理員自己設的。
12. 讀不到專案主人時，看、修改、刪除專案的檢查仍會改看對話歸屬（原本就有），工具這一側已經改成拒絕。
13. 資料庫剛好只有讀專案那一次失敗、後面的核對又成功時，指令仍可能在靈魂的個人空間跑；碰不到別人的專案，和以前一樣。（ADR-0378 已補上：兩次讀到的對不起來就拒絕。）
14. 靈魂主動發訊息時用哪一個機器人，還沒有照擁有者挑，之後的 PR 處理。

## 測試

`tests/unit/test_soul_switch_authority_security.py`：58 個端點逐一用「一般帳號切成自己的靈魂」打，數量也釘住；被指派成 Debugger 的靈魂、共有的靈魂、管理員與首次安裝的對照組；三個留在函式裡的檢查與另外 8 個端點的依賴用程式結構釘住。`tests/unit/test_chat_session_access_security.py`：對話編號的每一種帶法、讀不到、中途才建立或綁專案、換主人、三種模式都不跳卡不送審、檔案與 git 說原因、互審、子代理與群聊、專案的審查規則每個人開口都照樣檢查、等核准卡時換主人就作廢。`tests/integration/test_heartbeat_retrigger.py`、`tests/unit/test_soul_name_path_security.py`、`tests/unit/test_soul_only_agent_roles.py`。實際驗證：`ToukaChat/e2e-real/shared-conversation-project.spec.ts`（兩個一般帳號、一段共用的對話、其中一人的專案）。

決定 14：`tests/unit/test_system_tools_ownership_security.py` 把五個工具都經真的執行器跑：主人只有一般帳號、和管理員共有、沒有主人，三種模式都不跳卡、不送審、設定檔不變；工具自己也擋；主人全是管理員的照舊；讀不到主人就拒絕。另有一條看程式結構：之後有新工具用測試認得的呼叫（建立引擎、技能服務、MCP Hub、存設定檔）寫進這些設定，沒加進名單就會失敗；全新的寫法要自己加進去。瀏覽器的實際驗證在 `ToukaChat/e2e-real/approval-windows-hidden-chars.spec.ts`。

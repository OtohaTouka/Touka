# Touka 測試指南 (Testing Guide)

測試主權與沙盒規則見 [AGENTS.md](../AGENTS.md)。記憶系統為整合模式單一部署（ADR-0116）：測試一律透過 `ResourceManager` 與沙盒 fixture 存取資料，取不到即 fail-loud，不提供獨立 MCP 降級模式。

---

## 核心守則

1. **測試優先 (TDD)**：修改代碼前應先確保現有測試通過。
2. **身分匿名化**：測試 fixture 嚴禁使用真實 Agent ID。統一使用 `"Alice"`, `"Bob"`, `"Charlie"`, `"DebugAgent"`, `"AgentAlpha"` 等中性名稱。
3. **沙盒主權**：所有測試必須遵守 `conftest.py` 的沙盒邏輯，禁止繞過 `ResourceManager` 直接讀寫實體 `data/`。
4. **新端點守則**：新增的 FastAPI 路由必須帶 `Depends(get_verified_identity)` 或等效守衛，否則 Guard #24 會在 `guard_all.py` 失敗。

---

## 快速執行

```powershell
# 全量（推薦）
pytest tests/

# 單元測試
pytest tests/unit/

# 整合測試
pytest tests/integration/

# 靜態守衛 + lint（44 道關卡）
python scripts/guard_all.py
```

### 隨機次序測試 (Random-Order Testing) ⭐

後端 pytest 與前端 vitest **皆以隨機次序執行**，持續驗證測試隔離、揪出「某測試殘留全域狀態污染後續測試」的次序耦合 bug。**新測試務必不依賴執行順序**（共享狀態請於 fixture/teardown 清乾淨；後端已由 `conftest.py` 每測試重置 7 個單例）。

```powershell
# 後端：pytest/pytest-asyncio/pytest-randomly 已納入 uv.lock 的 dev group（ADR-0117），
# `uv sync --all-packages` 佈建即含 → pytest 自動打亂並印 seed
pytest tests/                              # 每次輸出 "Using --randomly-seed=N"
pytest tests/ -p no:randomly               # 暫時關閉隨機（除錯用）
pytest tests/ --randomly-seed=12345        # 用指定 seed 100% 重現某次失敗

# 前端：vitest.config.ts 已設 sequence.shuffle=true
cd ToukaChat
npm run test                               # 每次輸出 Running tests with seed "N"
npx vitest run --sequence.seed=12345       # 用指定 seed 重現
```

---

## 目錄結構

```
tests/
├── conftest.py                  # 全域沙盒 fixtures（SessionTmpDataRoot、mock_identity 等）
├── sandbox_cleanup.py           # session 沙盒收尾 helper（只用標準函式庫，conftest 注入釋放步驟；ADR-0251）
├── unit/                        # 純邏輯、Service 層、靜態稽核（不啟動 HTTP server）
├── integration/                 # 端到端流程（TestClient / AsyncClient）
├── proxy/                       # Proxy handler 主權與韌性
├── lint/                        # 靜態分析守衛的 TDD 測試
├── memory_eval/                 # 記憶長期穩定性評估：情境、規則判定、合成資料、多輪 driver、送前花費界線（離線；真模型只走人工 probe，ADR-0261、ADR-0268）
├── support/                     # 共用測試替身（隔離層，ADR-0272）
├── docker/                      # Linux 隔離測試映像、突變腳本與執行器端到端資產（ADR-0272）
├── e2e/                         # 實際驗證的真後端啟動程式與假 MCP（含只給測試用的斷線開關）；測試本身在 ToukaChat/e2e-real（ADR-0295）
└── smoke/                       # 需真實服務運行的人工冒煙腳本
```

---

## 一、單元測試 (`tests/unit/`)

### Auto 審查員的新標準：人在場、在專用空間的專案裡預設放行（ADR-0356）

| 檔案 | 說明 |
|---|---|
| `unit/test_user_intent_attended_security.py` | 範圍較大的原意：第一則與這一輪這則必含、20 則與 8,000 字上限、放不下就停並算出略掉幾則；每則都是存下的原文，寫成什麼字只看 `role` 與 `content`；讀不到或太長會標出來；舊過濾照舊、舊的 `chat_intent` 不變 |
| `unit/test_attended_intent_wiring_security.py` | 審查員新標準看到的原意只有一個來源：開始那一輪的交易裡存下的對話；別人的對話、點擊送出的沒有，算不出來那一輪照常開始；請求的訊息只給原本的標準；子代理拿不到 |
| `unit/test_mid_turn_human_input_security.py` | 這一輪人又開口的計數：插話在 hook 之前就記、被擋下也算、列出與收回不算；回答提問、別的分頁送新訊息；串流結束或換代回 None，晚到的不加到新的一輪；同時在資料庫記「這時開過口」（無痕不寫、寫不進去不擋人說話），而且只有一個入口 |
| `unit/test_attended_review_selection_security.py` | 什麼時候能用新標準：每個條件各缺一個都照舊；`refused` 的專案、查詢出錯、指定別的模型（含群組任一個）、形狀不對的參數都照舊；模型的參數改不了 |
| `unit/test_attended_reviewer_security.py` | 新提示與輸入逐字釘住、規則順序與清單；授權清單只在最後放行才記、取消都照做、舊標準動不到；暫存位置的名稱和沙盒一致；排隊時插話改送舊輸入、審查期間插話轉人、停止不放行，都不記進熔斷；舊標準與互審不受影響 |
| `unit/test_local_command_security.py` | ADR-0353 PR 5：在使用者電腦上跑的指令看不看得懂：固定表、全部 Unicode 字元各放三個位置、產生 2,000 行再各加一個字、輸入內容與編碼宣告、名單和小幫手相同 |
| `unit/test_local_policy_security.py` | ADR-0353 PR 5：三種模式各怎麼決定、少給一個值就往嚴、黑名單、設定檔放不寬、只有工具名稱時拒絕、稽核不記指令 |
| `unit/test_local_words_security.py` | ADR-0353 PR 5：審查員看得到哪些人話：碰到看不到的就停並標出來、上限、重新產生、沒有綁專案、還原中；哪些情況整個不能用 |
| `unit/test_local_reviewer_security.py` | ADR-0353 PR 5：本機標準的提示與輸入逐字釘住、沒有核對過的話不問模型、中途說話與停止、專案規則照舊、執行器怎麼送審 |
| `unit/test_local_run_channel_security.py` | ADR-0353 PR 6a：跑程式的通道：章和小幫手同一組固定測資、派工當下的條件、只回一次「要」、停止不佔名額 |
| `unit/test_local_execution_security.py` | ADR-0353 PR 6a：走真的執行器：誰能用、一份值走到底、起點與帳號、拒絕之後都要人按、開始前那一刻的每個條件、不建審批卡、結果寫那一次能不能上網 |
| `unit/test_local_run_gate_security.py` | ADR-0353 PR 6a：誰能用的每一個條件一次改一個；嚴格查帳號：讀不到、還原中、停權、降級都不能跑 |
| `unit/test_local_runs_security.py` | ADR-0353 PR 6a：開過的程式：只給開它的人、停止重送到成功、先遮再截短、一頁一頁讀、看不懂的回覆不算結束；PR 7-0：四種私鑰跨段、跨頁、比一頁長、標記切成一半、兩把接在同一行都遮 |
| `unit/test_local_run_offer_security.py` | ADR-0353 PR 6a：從聊天端點那一步到工具清單：列不列、缺什麼時告訴本人、複製的 ctx 清掉起點；ADR-0378：資料庫剛好忙時，列工具與附名單只問一次、先等一下，別種回合不查也不等，執行時重新問（真的資料庫與鎖） |
| `unit/test_attended_review_execution_security.py` | 從執行器走到審查員（真的串流、假模型）：看不到助理文字、工具結果與 @ 檔案內容；審查期間插話跳卡、那一輪結束不執行；拒絕或關掉核准卡之後改用原本的標準（逾時與停止不算） |
| `unit/test_owner_message_security.py` | 「算不算你說的」的純判斷（ADR-0357）：每個條件各缺一個都不算、空的世代記號永遠不相符；守衛：紀錄表只有自己的模組碰、狀態與紀錄只從開始一輪進來、沒有改寫紀錄的 SQL |
| `unit/test_sent_messages_security.py` | 送出紀錄與專案世代（真的沙盒資料庫）：網頁沒標、別人存的、重啟過、一次新增太多則都不寫；改過的字、把舊話搬到最後、刪掉較新那則都不算；編輯要是你自己沒被動過的那則；換資料夾、刪掉重建、搬到別的專案；四種刪除一起刪紀錄；樹裡的 `id` 借用別則時整棵不認；還原失效（舊備份、空的專案編號、動過手腳的表、欄位、檢視表與觸發器、記號沒換到） |
| `unit/test_restore_marker_security.py` | 命令列還原的標記：放在還原之後的資料根、放不進去就什麼都不寫、換上資料庫的前後與失敗時都還在、剛好被占用會再試、下次啟動補做失效；檔名和 Proxy 一致 |
| `unit/test_owner_citation_security.py` | 請審查員看使用者較早說過的那句（ADR-0357，真的沙盒資料庫與串流）：哪些話找得到、剛好一則、給審查員完整原文、記進清單的是伺服器存的字；夾附件的、之後有話看不到或對話被動過的（拿掉、改字、對調、夾了別人的話、插話）都找不到；別人在收回那則加別的欄位、進行中改了再改回來都不影響看到的與核對的；誰不能用、上限、不再讀對話；每次送審再核對；工具只在 Auto 有人在場的專案對話列出、子代理一律不給 |
| `unit/test_attended_verdict_security.py` | 新標準的七欄判決與給審查員看的清單（ADR-0357，純函式）：欄位對不上、沒列給它的編號整份不算；哪些話不能當依據；清單放不下整筆略過、不節錄；程式碼與引文不算自己的字 |
| `unit/test_review_grant_settle_security.py` | 審查員記下、取消授權（真的沙盒資料庫）：寫入當下每個條件再查一次、撤銷之後只認之後的話、改掉一筆、上限 50、記不成時取消照樣生效；還原中、讀不到、讀太久都用原本的標準 |
| `unit/test_review_grant_notices.py` | 記下與取消授權的聊天提示：原話超過 300 字會截斷並標出；沒有變動就沒有提示 |
| `unit/test_review_grants_security.py` | 授權清單的存放（真的沙盒資料庫）：只列現在有效的、完整原話；刪除留下撤銷紀錄並取序號；只有專案主人與人類管理員能看與刪、沒有新增的端點；換資料夾、刪專案兩條路、還原之後都不算；同一則原話只能有一筆 |
| `ToukaChat/src/lib/__tests__/stream_tree.regenerate.test.ts` | 重新產生沿用原本那則、被擋下只拿掉空回覆、就地改文字並拿掉工具步驟的位置，靈魂原本寫的只留第一份、改回原樣就不留 |
| `ToukaChat/src/lib/providers/__tests__/ChatProvider.editRegenerate.test.tsx` | 這一輪那則怎麼來的由誰標：打字、編輯、重新產生、改 AI 的回覆（不送出，原本寫的一起存） |
| `ToukaChat/src/lib/providers/__tests__/StreamRegistryProvider.regenerate.test.tsx` | 送給後端的 `typed`、`edited_from`；重新產生不建新節點、被 hook 擋下還原；無痕不帶 |
| `ToukaChat/src/lib/providers/__tests__/StreamRegistryProvider.stopSaved.test.tsx` | ADR-0231 決定 6：停好了存一次、答應之前不收下一則並說明、沒送到照舊提示、核准卡不收走；做到一半的步驟標法、後端已存好時不蓋掉、存好（或之後換上存檔）後跟得上別處的下一輪；「再停一次」停成了補標結果不明、已存好或接回的不動，接回時拿掉停止標示 |
| `ToukaChat/src/hooks/__tests__/useChatStream.appendPoint.test.tsx` | 下一則接在畫面上的最後一則：刪掉重新產生的回覆之後、心跳或別的視窗寫進來之後；「繼續」的提示懸空時接在被打斷那則；指定靈魂時照指定的送 |
| `ToukaChat/e2e-real/regenerate-edit.spec.ts` | 實際驗證：送出、重新產生、刪掉新回覆再接著說、改 AI 的回覆、改自己的話，並核對沙盒資料庫裡的送出紀錄 |
| `ToukaChat/e2e-real/reset-old-talks.spec.ts` | 實際驗證（ADR-0390 決定 7）：重置靈魂時不勾，舊對話庫一則沒少、結果說沒有清；勾了「連舊對話也清掉」，資料夾整個不見、結果說清掉了，重置前自動做的那份備份裡還有，重新整理後按「查看結果」還看得到；旁邊沒重置的靈魂的對話還在；手機寬度時對話框整塊在畫面裡，兩個都勾、比畫面高時在裡面捲；伺服器不認得這個勾時說什麼都沒有重置、表單還在，和沒清完的字（這兩次的回應是假的） |
| `ToukaChat/e2e-real/delete-soul-copy.spec.ts` | 實際驗證（ADR-0390）：以前的家按刪除跳視窗，按 Esc、點外面什麼都不動；只刪我這邊的，舊對話庫與摘要都還在；連靈魂那份也刪就都沒了，重新整理後家照樣聊得下去；切分過的說大約幾則，手機寬度整塊看得到、取消只關視窗；伺服器查不出來時不給一起刪；開始刪了之後取消、Esc 都關不掉視窗；沒有第二份的照舊點兩下；開著別段時被心跳寫了東西的，連靈魂那份、只有一份的都按一次就刪得掉；按下刪除之後別的視窗才說話的（這一頁自己讀到了、或還沒讀到），在別的視窗改寫了心跳的回覆、把心跳的提示改過重送、重新產生時回答了它的問題的，都先說剛有新內容、什麼都不刪，再按一次才刪 |
| `ToukaChat/e2e-real/split-conversation.spec.ts` | 實際驗證（ADR-0264 修訂，桌面與 375×812，前後端不同埠）：一段約 8 MB、有照片與分支的對話接著傳 5 張照片，長過一次請求的上限也送得出去，每次存檔只有那一張或那則回覆的大小（ADR-0387），重新整理後照片都在，從側欄按「切分」後舊對話庫加存檔一則不少；一則自己就太大時說得出原因、不給「切分」，字和照片都還在、沒有擋住「傳送」，改短再送就成功、提示跟著收掉；手機上、伺服器是只收整棵的舊版時照舊說整段太大，關掉提示後聊天區上方還按得到「切分」；家對話剪過、往上拿過再切（ADR-0302）：提示說往上滑還看得到，正在看的不動，一路往上每一則剛好一次，重新整理後也是，照片在 |
| `ToukaChat/e2e-real/long-history.spec.ts` | 實際驗證（ADR-0386）：再說一句、重新產生、修改重送、切回另一條分支再說，瀏覽器每次只送這一則，模型看得到那條分支的每一則、照片、做過的步驟與插話；24 張照片的對話，較早的換成一句話、最新的照附，存檔與畫面一張不少；無痕照舊送整段 |
| `ToukaChat/e2e-real/cite-owner-message.spec.ts` | 實際驗證：在輸入框說過「以後都不用問」，之後靈魂引用那句、審查員看到完整原文並記下，聊天有提示、側欄看得到；Manual 與子代理看不到這個工具 |
| `ToukaChat/e2e-real/review-grants.spec.ts` | 實際驗證：專案側欄看授權的原話、打開出處、刪掉一筆後重讀也不回來 |
| `ToukaChat/e2e-real/card-wait.spec.ts` | 實際驗證（ADR-0370）：你在場時審批卡不倒數、寫「會等你回來」，重新整理後一樣；按「我先離開」卡片收回、顯示收回的徽章，提醒列改說已降級、只留「我還在」；按「我還在」收起、只剩「我先離開」；最後沒有留下在跑的串流。安全設定「少按卡」的每一個開關：關掉存檔，重新開頁還是關、其他設定不變，再打開也一樣；「只看不改」那一項的說明寫到開著的技能附的檔，淺色、深色、手機寬都看得完整（ADR-0394）；一般使用者看不到安全設定 |
| `ToukaChat/e2e-real/yolo-chains.spec.ts` | 實際驗證（ADR-0379）：安全設定「YOLO 可以把指令串在一起跑」預設開，關掉存檔後其他設定不變；沙盒沒有執行器，所以開或關，串接都跳「未隔離」的卡、拒絕後什麼都沒做，靈魂讀到的也是「每一條都會跳卡」。真的跑完一條由 `tests/integration/test_isolation_linux.py` 驗；同一次也看沒有執行器時靈魂讀不到 `<execution_environment>`（ADR-0388） |
| `ToukaChat/e2e-real/new-project-folder.spec.ts` | 實際驗證（ADR-0395，深淺色與 390 寬都截圖）：填名稱就建好、開得了專案的對話、同名的不蓋掉、執行器沒好時說得出來、管理員關掉之後只剩路徑；沙盒沒有執行器，「準備好了」與「清 HOME」是替身 |
| `ToukaChat/e2e-real/skill-files.spec.ts` | 實際驗證（ADR-0389，桌面與 375 寬、深淺色都截圖）：靈魂開一個帶附檔的技能，同一輪就拿到說明、位置與清單，照那個位置讀得到參考檔，畫面上兩步都打得開、重新整理後還在；下一輪系統提示裡說明與清單各只有一份；沒有執行器時不教複製進專案（ADR-0394）。沙盒沒有執行器，執行器裡的由 `tests/docker/executor_check.py` 驗 |
| `ToukaChat/e2e-real/away-permit.spec.ts` | 實際驗證（ADR-0374 的畫面，桌面與 375×812、深淺色都截圖、不能橫向捲動）：設定頁打開並勾選帳號，重新開頁還在、其他設定不變、金額清空或超過上限不能存，開著的舊分頁不會把別處關掉的帶回來；開離開許可（目標與金額一開始是空的）、橫幅、「我還在」、再離開、第二個分頁、重新整理、結束；「等你回來」清單在那一輪結束前就出現、檔名照字面、清掉後重新整理也沒有；填到一半那一輪結束，開始鍵旁邊看得到原因、關掉後焦點還在；按結束後馬上打字，游標不被搶走；兩個分頁各填一張，第二頁說沒開成、字還在；停止後說明原因與花費，按「知道了」不再出現；沒勾選的帳號看不到、沒有專案的說原因；往上捲也看得到「快到點」的預告、不會被拉回最下面；一輪有好幾張工具卡、任務清單中途才出現時，畫面一直跟著最新內容 |
| `ToukaChat/e2e-real/local-helper.spec.ts` | 實際驗證：配對、請小幫手開放資料夾、看開放名單、改成只能看；章和三方共用的固定測資相同（假小幫手在 `lib/fake_helper.ts`） |
| `ToukaChat/e2e-real/project-folders.spec.ts` | 實際驗證（ADR-0378）：在專案頁選電腦上的資料夾，從專案開的對話馬上用得到；小幫手 0.19.0 時直接讀得到裡面的檔案；改回 Touka 裡就用不到，再改回電腦上；小幫手離線時不說成沒開放；一般使用者看不到選項、也不問小幫手 |
| `ToukaChat/e2e-real/workspaces.spec.ts` | 實際驗證（ADR-0384）：小幫手 0.19.0 起設定頁換成「新增工作區」；選好送出、小幫手核對章、同意後勾的靈魂馬上用得到、沒勾的用不到；放寬被拒絕時說原因，重新整理還在；從專案表單新增，做好自動勾、存了之後專案對話用得到 |
| `ToukaChat/e2e-real/local-runs.spec.ts` | 實際驗證（ADR-0353 PR 7b）：租約的各種狀態與結束、在跑的程式與停止（沒送到、還沒確認、之後斷線，各說各的）、從對話跑時「等你到小幫手按」與側欄，重新整理還在；靈魂還有別的擁有者時不給它用、但模型知道原因；專案選了電腦上的資料夾時，從專案開的對話才用得到，跑到一半改回 Touka 裡就停（ADR-0378） |
| `ToukaChat/src/hooks/settings/__tests__/useLocalRuns.test.ts`、`src/components/settings/tabs/__tests__/LocalLeasePanel.test.tsx`、`LocalRunsPanel.test.tsx` | 設定頁的租約與在跑的程式：一種狀態一句話、每個原因代碼、確認到一半換了租約不會結束到新的、停止的三種回答 |
| `ToukaChat/src/lib/__tests__/stream_tree.toolWaiting.test.ts`、`src/lib/providers/__tests__/StreamRegistryProvider.toolWaiting.test.tsx`、`src/components/chat/__tests__/ToolStepRow.localProgram.test.tsx` | 對話裡在使用者電腦上跑的那一列：在等小幫手（事件白名單、不留 `false`、串流怎麼結束都拿掉）、隔離在哪個資料夾、沒有跑的原因 |
| `ToukaChat/e2e-real/home-history.spec.ts` | 實際驗證（ADR-0302 2026-12-26 修訂）：家對話剪過之後，往上滑看得到剪掉的原文、圖片、上傳的檔名與工具步驟，只能看，再送一則模型收不到，重新整理後還在，對剪掉的按的讚也在；剪的那一刻、往上載入（改過視窗寬度又放慢處理器也一樣）、慢慢滑時正在看的那則不動；分頁放著時剪了好幾次也不漏；拿不到可以再試，提示不擋最上面那則；以前只存文字的寫清楚；一般對話不往上問；細線在長名字、緊湊版面、手機寬度、深淺色都放得下（量捲動的工具在 `lib/history.ts`） |
| `ToukaChat/src/components/chat/__tests__/RecalledNotice.test.tsx` | ADR-0385 的灰字：收合、點開看日期與對話名稱、按名稱打開那段、八則都列而且用現在的名稱、就是現在這一段時寫明是這段、沒有按鈕、清單讀好了才說已刪除、只有「提過幾次」或只有自己記下的時不說 0 則、專案名稱、記下的只寫日期而且日期壞掉也照列、問日期時收合那行想起幾則與翻了哪幾天都寫、鍵盤到得了、壞掉的參數只少那一點 |
| `ToukaChat/src/hooks/settings/__tests__/useSlidingWindowSettings.test.ts` | ADR-0385 的開關：沒動過不送、動過只送那一次、讀不到設定時不知道也不送 |
| `ToukaChat/e2e-real/recall.spec.ts` | 實際驗證（ADR-0385）：設定頁打開，在一段對話說過敏的事、另一段說想煮蝦子，請求裡有那一則、回覆下面有灰字、鍵盤點得開、按名稱打開那段；再說一句，上一則回覆帶著存下的那一行；重新整理還在；關掉就沒有；刪掉那段就不再想起、舊的灰字說已刪除；深淺色與 375 寬都截圖、不能橫向捲動；想起的就在目前這段時寫「這段對話較早的部分」、沒有按鈕；別的專案說過的、靈魂自己記下的，請求裡與灰字都寫明，手機寬時名稱不被切掉，下一輪那一行帶著「你記下的」日期；問「今天我們聊過什麼」時請求裡有那天的清單與他說的那一句、灰字寫翻了哪一天、下一輪那一行還在 |
| `ToukaChat/src/components/settings/tabs/__tests__/ClosedTalksCard.test.tsx` | ADR-0277 的「想不起來的舊對話」：列名稱、靈魂、幾則，一開始都不勾，確認後才送、只送挑的，打開過又回到清單的不會已經勾好，全選與取消，沒有就不出現、只有不能打開的只說一句，出錯說原因、還能再按 |
| `ToukaChat/e2e-real/closed-talks.spec.ts` | 實際驗證（ADR-0277）：換過靈魂的對話打開前想不起來，在設定頁打開之後，新對話送出的請求裡有那一則；開著的那段照樣能繼續說、存得進去；很多段時清單自己捲、全選一次打開，只剩讀不了的時候只說一句、沒有按鈕；深淺色與 375 寬都截圖、不能橫向捲動 |
| `ToukaChat/e2e-real/model-list-login.spec.ts` | 實際驗證（ADR-0034 2026-12-26 修訂）：登入頁直接打模型清單看不到靈魂與自訂模型；登入、重新整理、登出換帳號後選單完整、選好的靈魂不變；登入卡失效時自動續期重讀 |
| `ToukaChat/e2e-real/login-page.spec.ts` | 實際驗證：登入頁與註冊頁重新整理後還在、表單在畫面中間；打錯網址會回到首頁或登入頁；管理員關掉自己註冊後，開著的舊表單送不出去、按「Login」回登入頁和重新整理後都改說找管理員，用鍵盤按開關焦點不會掉（ADR-0381） |
| `ToukaChat/e2e-real/password-tries.spec.ts` | 實際驗證（ADR-0380）：改密碼連錯 10 次後，畫面說怎麼繼續、人還在設定頁沒有被登出；照它說的登出再登入，馬上能改 |
| `ToukaChat/e2e-real/tools-page.spec.ts` | 實際驗證：拿掉外掛後，工具頁照常列出內建與記憶工具，也搜尋得到（ADR-0362） |
| `ToukaChat/e2e-real/heartbeat-schedules.spec.ts` | 實際驗證（真的 ToukaHeartbeat，ADR-0295 決定 20）：每週一三五，存好、重新整理都還在，服務存下來的也是；取消編輯之後新增不會是 YOLO。時間過了的單次寫「時間已過」，打開它會說原因、不會變成開著；改好時間就能直接存，不用重新載入。編輯到一半別處改過同一筆，第一次存不進去，會說再存會蓋掉什麼，重新編輯就是新的。編輯停用的 YOLO 單次排程，不改就存，每一格都不變，時間和清單一樣（瀏覽器在台北與紐約各一次）；過去的時間不能存。每日固定的不會多一個 08:00，挑了時間沒按加會幫忙加。深淺色與 375 寬都截圖、每一格夠寬、不能橫向捲動；在別處加的、改過的列在「要你確認」，按一次都變成你排的（ADR-0400） |
| `ToukaChat/e2e-real/schedules-know-who.spec.ts` | **ADR-0400** 實際驗證（真的 ToukaHeartbeat）：在排程頁建的寫「你排的」，到點排程服務自己叫醒，同一次再送一遍、同時送兩個都只多一則回覆；直接加在設定檔裡的不跑、列在「要你確認」，按了確認下一次就跑，有話要讀的卡片不變淡，沒跑成的那一次不補；另一位主人改了提示就換成他、只停用不換、畫面不寫別人是誰；對話在忙時停用一個，輪到了不跑，另一個提示一樣的照跑；指定的對話刪掉就停下並寫原因。電腦與 375 寬都截圖，不能橫向捲動、刪除按鈕不超出卡片 |
| `ToukaChat/e2e-real/restored-schedules.spec.ts` | **ADR-0150 補記** 實際驗證（真的 ToukaHeartbeat、真的備份腳本）：備份沒帶到心跳排程時跳提醒、自己關掉才消失，帶到就不提醒；還原帶回來的排程列在「要你確認」，沒確認到點不跑，按了確認下一次就跑 |
| `ToukaChat/e2e-real/connection-key-destination.spec.ts` | 實際驗證（ADR-0361 決定 14、ADR-0112 D2、ADR-0108 的修訂）：連線換網址時金鑰欄自己打開，重填、留空各一次；開著的舊頁存檔被拒絕並說出是哪一條、檔案不變，清掉別處填的金鑰時也說出是哪一條；正在連的 Touka 改供應商時先說會換後端，沒確認就沒變；MCP 改名字要重填；匯出檔沒有金鑰、匯入時會換去處的那一筆不動並列出來；下載備份的登入密碼打錯與打對；手機看得完說明、不橫向捲動 |
| `ToukaChat/src/hooks/__tests__/useProjectReviewGrants.test.ts`、`src/components/projects/__tests__/ProjectReviewGrants.test.tsx` | 授權清單的讀與刪、403 不當錯誤、讀不到要說、晚到的舊回應不蓋過；完整原話、看不見的字元標出來、刪之前確認 |
| `ToukaChat/src/lib/__tests__/stream_tree.origin.test.ts` | 點擊送出在 user 節點寫 `touch`，打字送出的沒有這個欄位 |
| `ToukaChat/e2e-real/auto-review-notice.spec.ts` | 實際驗證：設定頁寫明審查員會收到哪些內容 |

### 核准卡統計與卡上的固定第一句（ADR-0355）

| 檔案 | 說明 |
|---|---|
| `unit/test_review_codes.py` | 分類碼的單一來源：字面 Literal 與 `REVIEW_CODES` 一致、`ASKED_MODEL`／`NOT_ASKED` 剛好分完；AST 掃描 `auto_reviewer.py` 的每個碼都不落 `other`；`completion` 的失敗原因都有對應碼；開放碼正規化；卡的結局（停止與關掉分開、隔離兩種照原名、未知落 `other`）；為什麼跳卡的優先順序；工具名樣式；第二批 A3：只有人能核准的原因只讀決策寫的鍵、碼和底線一致、被擋的碼 |
| `unit/test_approval_stats_rows.py` | 統計列的純函式：欄位與順序、分鐘取整、`stopped` 判決是空；解析壞列、超長列、NUL、BOM、表頭、從中間讀丟第一列、最後一列沒換行丟掉、未來時間略過並計數；彙總的分類、前 20 個工具、台北日期分天（UTC 16:00 換日）、`oldest_epoch` 不被壞列拉到 1970；第二批 A3：第 10 欄只有人能核准的原因只收在 human_only 的卡、block 列、舊的 9 欄表頭與列照讀、新舊混在一檔、block 不算進卡數 |
| `unit/test_approval_stats_service.py` | 統計服務：`record_*` 遇到怪輸入與 submit 失敗不往外丟、背景寫入失敗只警告、滿 2 MiB 輪替、`.1` 與現在的檔各讀一次（剛好的列數）、只讀尾端、讀取逾時與讀不到回 503、無痕或缺鍵不寫（含聊天路徑的 `PipelineContext`）、不算在內的審批面只有一份來源、靈魂重置時保留這個檔；`record_block`、升級前的 9 欄 `.1` 和新檔一起讀不略過 |
| `unit/test_request_log_pictures.py` | 請求紀錄（`logs/proxy_payload.log`）不放圖片：三家的寫法與夾在文字裡的都換成「哪一種、約多大」、要送給模型的那一份不動、短的例子與看不出種類的照舊、很長的一行不卡 |
| `unit/test_resource_manager_tail.py` | ResourceManager 新的 `file_size`、`read_file_tail`：只讀尾端（大檔不整檔讀）、取大小之後檔案又變長仍只讀上限、不存在、剛好等於上限算從檔頭讀；碰到代理人資料夾就拒絕由 `test_resource_manager_string_zone.py` 的單一路徑清單負責，自癒裝飾器由 `tests/lint/test_resource_manager_permission_repair.py` 負責 |
| `unit/test_approval_stats_recording.py` | 記錄點：執行器的工具卡（Manual 是 policy、審查員轉人帶碼、無痕或缺鍵略過）與四種原因的優先順序；`await_human_approval` 每種結局（核准、拒絕、關掉、停止、排隊滿、畫不出來、推卡後取消記 `abandoned`、推卡前取消不記）；統計壞掉不改結果也不擋取消；互審驗證指令卡依策略分類並帶碼；審查員每次判決都記；`review_code` 不進模型看得到的紀錄；無痕一律 Manual、審查員不被呼叫、不寫統計；沒帶統計分類就報錯；只有人能核准的卡帶原因（寫檔、變數、沒有隔離，走一次執行器） |
| `unit/test_terminal_refusal_stats.py` | 舊終端通道的拒絕（ADR-0355 第二批 A3）：YOLO 串接、沒有人能核准、沒有隔離各記一種 block，原因碼照舊、說法不提 ToukaUI、拒絕前不廣播 `bash_start`；無痕或缺鍵不記；畫不出來的不記；有舊通道訂閱者時照舊等核准、不記 |
| `unit/test_approval_stats_endpoint_security.py` ⭐ | `GET /stats/approvals`：只有人類管理員（代打、靈魂、一般使用者、沒登入都擋，`/v1` 與根路徑）；`days` 邊界與 422；回應只有分類數字、不含對話與使用者；壞列略過並計數；讀不到回 503 |
| `ToukaChat/src/lib/__tests__/review_codes.test.ts` | 前端對照表：卡與統計的每個翻譯鍵兩種語言都有；只收已知碼（未知碼、非字串、物件內建名都不收）；各類碼的第一句與是否附原文（空理由不附、`other` 用中性第一句）；英文清單的分隔符是逗號 |
| `ToukaChat/src/hooks/__tests__/useApprovalStats.test.ts` | 統計資料層：成功、401 與「不是管理員」的 403 藏起來、要先完成本人驗證的 403 帶著原因顯示錯誤、503 與網路錯誤、統計頁沒開著不讀 |
| `ToukaChat/src/components/sidebar/monitoring/__tests__/ApprovalStats.test.tsx` | 統計頁區塊：總數、分類翻譯、資料起日、不算在內的審批面、切 30 天、非管理員整塊不顯示、讀不到、要先完成本人驗證時顯示那個錯誤、沒有資料（有讀不懂的列仍看得到）、讀取中先不畫 |

既有測試照 ADR-0355 調整：直接呼叫 `await_human_approval` 的測試帶略過統計的分類；`policy_command_gate` 的假 approver 收 `review_code`；`ToolApprovalCard.test.tsx` 的審查員理由改成中性第一句再附原文，並加各類碼的第一句；`stream_tree.approval.test.ts` 加收碼；`SystemMonitoringView.test.tsx` 加只有管理員才有這塊（非管理員連資料都不抓）；`test_resource_manager_string_zone.py` 的單一路徑清單加兩個新方法；`test_step_up_route_levels.py` 加這個端點的等級。

### git 看得到、靈魂會用（ADR-0341）

| 檔案 | 說明 |
|---|---|
| `unit/test_hard_floor_f8_security.py` ⭐ | **底線 F8**（git-integration PR 5）：推送一類、`gh`／`glab`／`hub`／`tea`、別名與外部指令、認不得的全域選項，含包裝指令（`env`、`find -exec`、`uv run`、`npx`、`watch`、`script -c`、`flock`、`parallel`…）、內嵌指令、路徑與大小寫、`g''it`、`g\it` 這類寫法；只有「任何位置」那層看得到的寫法（拿掉推送判斷會變紅）；第 1 題甲的 commit、merge、reset、強制移動或刪分支、改設定、`stash` 的 drop／pop、合寫與縮寫的選項；不擋的看、整理暫存區、准許的選項與只是提到 git 的指令（`grep -rn git src/`、`which git`、`--name tea`、引號不成對的 heredoc、Windows 路徑）；引號不成對時看得到 git 一類的詞才算；最後審查找到的繞法（大小寫不同的子指令、引號裡的 `&`、`;`、shell 保留字、`g$''it`／``g`it``／`g^it`、`GIT_` 環境變數、帶值的 `-c`、`--config-env`、`--exec-path=`）與修完仍不擋的（引號裡的符號、`if … then`、`while read`）；超過 3 層的內嵌指令；長串選項的判斷時間；第 2 輪最後審查的繞法（大括號展開、`-c` 與保留字、`xargs git`、`bash -lc`、`env -S`、`| sh`、`bash <<<`、跑外部程式的選項、反引號、`$'…'`、萬用字元、包裝指令、寫在前面的重導向、代管平台的動作）與誤擋（heredoc 內文、拆不了時的英文字、包裝指令後的路徑、`grep -c`、`python3 -c`、補進「看」的子指令與選項），heredoc 修正不能拿來藏指令（引號、算術裡的 `<<`）；第 3 輪的繞法（註解、大括號序列、`config --comment`、從標準輸入讀的其他寫法、`bash -c --`、包裝指令後的絕對路徑、`builtin`、`$(…)` 內容含右括號、沒加引號的 heredoc、`function`）與誤擋（註解裡的撇號、`--text`），第 4 輪的繞法（大括號項目加引號、`config --co`、`$(…)` 配對錯、heredoc 下一行才接 shell、包裝指令一長串後的萬用字元、`bash -c -o pipefail`、`)#`、結尾標記帶引號或其他字）與誤擋（引號裡的大括號），第 6 輪 zsh 黏在同一個詞的 `-o` 值與 `+c`（bash 的 `-copipefail pipefail`、有連字號的選項名是釘子），第 5 輪合併的短選項（`bash -co pipefail`、`-coo a b`；`flock -oc`、PowerShell 的 `-Command` 是釘子），PowerShell 不帶值的開關不吃掉 F7 的指令，`$(…)` 疊超過 3 層，包裝指令一長串時每層最多看一次（數呼叫次數），九種特殊輸入（含同一行很多個 `<<`）在 64、128 KiB 都在 5 秒內（量的時候關掉垃圾回收）；前綴與選項一長串的判斷時間（指數、平方、遞迴過深，`sudo -u a … rm -rf /` 仍是 F7）；內嵌指令再拆一層；F1–F7 同時命中時回報原本的類別；三種模式都是 `HUMAN_ONLY`、黑名單 DENY 不放寬、不是 F8 的照原本的模式規則；YOLO 沒人在場經 `ToolExecutor` 拒絕（對照組 `git status` 會跑）；名單的來源版本與一致性。 |
| `unit/test_handover_file.py` | **不再寫交班檔**（第 2 題甲）：換靈魂存對話後專案根沒有 `.touka_handover.md`、已經有的原樣留著、寫交班檔的服務整個拿掉。 |

既有測試照第 1 題甲調整：`test_hard_floor_security.py`、`test_hard_floor_roots_security.py` 的一般指令清單把 `git commit` 換成 `git log --grep`（commit 現在是 F8，原本要驗的「引號裡的字不被誤判」不變）；`test_request_project_ownership_security.py` 拿掉「佔位編號不寫交班檔」那條（交班檔整個不寫了，由 `test_handover_file.py` 接手）。

### 回覆的排版（2026-12-01，路線圖第 19 項 A1）

| 檔案 | 說明 |
|---|---|
| `markdownBlockComponents.test.tsx`（ToukaChat） | **回覆的區塊樣式**：段落與緊湊清單項目保留自己換的行；清單、巢狀清單、鬆散項目、引用裡沒有夾在區塊之間的空白文字，項目裡的程式碼、標題、分隔線、引用、表格後面接文字也一樣；不換行空白與字之間的空白留著；鬆散清單的項目間距比項目裡的段落寬；硬換行只換一次；清單有符號與編號、有序清單保留起始編號、勾選項目不加符號但同一清單的一般項目有；六級標題加粗；引用、分隔線、表格格子的線用字色加透明度、引用不變灰也不降透明度；表格格子有框與內距；Markdown 的 node 不會漏到頁面上（`MessageItem.test.tsx` 另測兩種回覆框都用區塊間距、只在放不下時斷字、回覆框本身不保留換行、程式碼不帶 node，以及使用者自己打的換行） |

### 每個裝置一張續期卡（ADR-0334）

| 檔案 | 說明 |
|---|---|
| `unit/test_refresh_sessions.py` | **每個裝置一張續期卡**（login-refresh PR 2）：登入建一筆、refresh token 帶 sid、access token 也帶同一個 sid（ADR-0336）；兩處各自續期、別處登入不讓這裡過期；寬限內拿到這處目前的卡（jti、exp 一樣，不拉長寬限）、回應先後順序不影響；重用撤銷全部（含舊欄位）；登出、改密碼、管理員改密碼、刪帳號；舊卡轉換、30 秒內寬限、超過算重用、攻擊者先轉換、轉換前的重用連 session 一起清；第 11 處擠掉最久沒用的且只回無效；登入清掉過期的；sid 不是字串或不存在只回無效；停權先於重用；最晚到期時間；心跳守衛 B；`/auth/me` 與 `/admin/users` 的 `refresh_token_exp`；回應與個資匯出不帶 session；30 秒內不再換卡、同一秒與時鐘往回跳時新的留下、同一個瀏覽器重新登入換掉原本那筆（服務與端點）、舊寬限內的上一張舊卡、沒有新欄位的舊 `users.json`、只有舊欄位的 `/auth/me` |
| `unit/test_session_revoke_security.py` | **登出與停權加嚴**（session-revoke PR A，ADR-0334 修訂）：停權與解除停權都撤銷全部並設水位（含升級前就停權的帳號）、只改其他欄位不撤銷、登入與停權同時發生不留 session、判定重用設水位與殘留舊卡只回無效、水位不往回、水位超前時登入作廢、登出只認現存那一處的卡（各種作廢卡、舊卡兩種狀態、轉換後的另一張舊卡）、`LogoutResult` 回應與 cookie、心跳擋停權中的擁有者並在日誌寫停權；**只登出這裡與登出所有地方**（session-revoke PR B，ADR-0336）：access token 帶 sid、只登出這一處只移除那一筆且那處的 access token 立刻失效、作廢與舊卡、sid 不對的 access token、兩個端點（另一個瀏覽器還在登入或被登出）與 `/v1` 對等 |
| `unit/test_ui_origin_security.py` | **後端只信任 Touka 自己的網頁**（ui-origin，ADR-0337）：名單（沒設定時本機三種名字與區網 IP 的 3001 放行、其他埠與形狀不對的不放行；`CHAT_PORT` 取代 3001；明列網址正規化；`*`、`null` 等壞條目丟掉並記名稱；`UI_DEFAULT_URL` 只在明確設定時算）、埠的解析（`parse_port`、`url_port` 不補預設埠）、真 app 的 CORS（網頁埠的預檢與一般回應放行，其他埠、webview、`null` 不放行，`*` 設定不會全開，只有一層 CORS 中介層）、設定頁的來源檢查用同一份名單、四個 cookie 入口（根路徑與 `/v1`）從其他埠來的 403 且 session 不動、不用掉續期與登入次數，網頁埠與沒帶 Origin 的照常 |

### 專用空間的專案在執行器裡跑（ADR-0332）

| 檔案 | 說明 |
|---|---|
| `unit/test_executor_project_kind_security.py` | **執行器的 kind `project`**：`--project-root` 和讀寫根分開驗（不存在、連結、不是資料夾、名稱不對、巢狀時 READY 的 `project_root` 是 null、其他 kind 照常服務）；START 的目標、cwd、讀寫範圍與 `state/project/<名稱>`；`_prepare_dirs` 不修專案內容、`_maintain` 只修根本身；`parse_ready` 收 `project_root` |
| `unit/test_project_space_scope_security.py` | **結構層**：錨點只從部署設定來；錨點外 `outside`、第一層 `ok`；錨點本身、第二層、不安全名稱、連結與 `..`、沒有專用空間卻用了這個名稱都是 `refused` |
| `unit/test_isolation_project_level_security.py` | **執行層**：執行器層、READY 的專案根、掃描、在場都過才是 executor；任何一項不過是 `refused`；只有沒人在場是 none；READY 不符只影響專用空間的專案 |
| `unit/test_project_space_policy_security.py` | **被拒時的政策**：任何模式都是 DENY、不跳卡；訊息分暫時與永久；政策層級帶「有人在場」；判定出錯時專用空間的專案照樣直接拒絕（暫時的） |
| `unit/test_project_space_runner_security.py` | **profile 與 runner 的最後一道**：專案 profile 只在執行器位置、不給個人空間、掃描不過標成沒授權；組不出來一律拒絕；broker 有降級同意也不退回本機 |
| `unit/test_project_space_commands_security.py` | **指令從哪裡開始**：終端（前景、背景）與互審驗證指令的 START cwd 是專案根、relay 從 kernel 資料夾啟動；在場一路帶到層級；被拒時互審回 `NO_ISOLATED_ENVIRONMENT`；專案說明多兩句（含被擋時直接拒絕），只讀登記的根、不經工作區檢查 |
| `unit/test_project_space_binding_security.py` | **登記規則**：一資料夾一專案（三種寫法 × 三種身分）、順序（被拒的不清 HOME）、同時兩個存檔、第一次綁定才清、清不掉不寫入、上一位主人自己能再登記、清除期間資料庫不被鎖、刪除後盡力清（等鎖時已被別人登記就不清）；只差大小寫是另一個資料夾、拿到鎖再查權限、別處的連結迴圈不讓登記出錯；後端每個被拒原因與清不掉 HOME 的永久原因在專案頁都有兩語文案 |
| `unit/test_project_space_parent_commands_security.py` | **登記在上層的專案，指令只有人能核准**（ADR-0332 補記）：沒有執行器、用本機 Landlock 的部署，層級改成 `none`、原因 `contains_project_space`；Auto 不送審查員、YOLO 不直接跑；連結、別的掛載點、專用空間還沒建立都認得；執行前再看一次（終端與互審的驗證指令）；核准後照卡片在本機 Landlock 裡跑；工作區根本身照舊是受保護位置、核准後未隔離；有執行器、沒設專用空間、專用空間裡的與無關的專案都照舊；原因代碼在審批卡有兩語說明 |
| `unit/test_project_space_parent_security.py` | **登記在上層的專案碰不到裡面的專案**（ADR-0332 補記）：管理員與一般帳號登記整個工作區、專用空間本身；讀、寫、改、插入、復原、刪、列、找、搜尋、子代理、舊工具名、畫面的檔案清單、`@檔案`、圖片、git 狀態與 diff（含暫存區與 HEAD 記得的檔）、回合變更、規則檔載入與匯入、下載、形象都碰不到，也不會多出東西；說得出原因、略過時寫明；大小寫、`..`、連結、別的掛載點、還沒建立、設在別處與沒設定都對；專用空間以外的檔、專用空間裡自己的檔照舊能用 |
| `unit/test_core_list_no_follow_security.py` | **列檔案沒有 proxy 時也不跟隨連結**（禁令 20）：「是不是連結」問完才換成連結也不進入；和經 proxy 的列法同樣隱藏、深度與標示；三條路都有項目上限、截斷會說明而且可能沒列完的每一層都標出來、走訪有關掉、不擋別的工作 |
| `unit/test_git_index_security.py` | **讀 git 的 index**（ADR-0332 PR B）：v2～v4（延伸旗標、v4 前綴壓縮）與真的 git 產生的 index；連結、子模組分開、衝突算一個；split／sparse index、SHA-256（含加了 skipHash 的）、不認得的必要擴充段讀不懂；長度、填充、名稱、檢查碼不對是壞掉；項目數與展開後的名稱總長有上限 |
| `unit/test_git_index_entries.py` | **index 的每一項**（讀 git，ADR-0341）：stat（含 ctime）、物件編號、stage、intent-to-add／skip-worktree／assume-unchanged；和 `read_index` 同一套檢查，另外拒絕保留的延伸旗標；`read_index` 不變；和真的 git `ls-files -s` 對照 |
| `unit/test_git_objects_security.py` | **讀 git 的物件**（ADR-0341）：loose、idx v2＋pack、OFS／REF delta、commit 與 tree；每個物件驗 SHA-1（delta 重組後也驗）、zlib 炸彈停在上限、delta 迴圈與長鏈、偏移越界、idx／pack 的檢查碼與版本、壞 tree 與 commit 各有固定原因；tree 展開的層數與項目上限；一條鏈宣告的結果總量在重組前核對（每層 32 MiB 的長鏈不重組就拒絕）、一個 store 的工作量預算（指令數、每個 pack 項目與每次查 loose 的固定成本、驗雜湊也算，每次查 pack 照 pack 數記、載入失敗後重讀 idx 也記；loose 只在剩下的預算內解壓）、重組過的 base 重用（快取筆數有上限）、先查 pack 再查 loose、複製指令先比剩下的空間、idx 總量上限、檢查沒過的 pack 當下關檔；補零的 tree 模式照 git 讀；展開的路徑每條與總長都有上限；大偏移放 2**64-1、pack 開完被截短、commit 時間 5,000 位數與 `GitFiles` 漏出的各種例外都變成 `GitReadError`；和真的 git（loose 與 repack 後）逐一比對 |
| `unit/test_git_refs_security.py` | **讀 git 的 refs 與 gitdir**（ADR-0341）：HEAD 只接受 `refs/heads/<合法名稱>`（detached 只給畫面）、分支是符號 ref 或連結都拒絕、名稱照 `check-ref-format`、loose 蓋過 packed-refs、worktrees 只顯示；RM 的 git 方法不跟隨連結（`.git`、`.git` 裡的資料夾、ref 本身；檔案連結只在 POSIX 建得了）、段落不安全或太大有固定原因、`.git` 檔案與 commondir 只能指專案根內（中間的 `..`〔含 `.../..`〕、`C:gd`、像短名的段落不收，開頭的 `..` 照收）；packed-refs 超過 1 萬個 ref 仍讀得到 HEAD 的分支；`ref:` 後的空白可有可無、結尾空白照 git；Windows 上不安全的分支名稱 loose、packed 都不列；`commondir` 是連結時狀態是 `git_is_link`；`.git` 檔與 `commondir` 多了空白是 `GIT_INVALID`；走 refs/heads 看過的項目總數有上限；RM 的 git 方法只丟 `GitReadError`（區、連結、I/O 錯誤）、小檔依實際大小讀、列很大的資料夾讀到上限加一就停；和真的 git 的分支、worktree、config 對照 |
| `unit/test_git_config_security.py` | **讀 repo 的 `.git/config`**（ADR-0341）：語法（大小寫、子段、引號與跳脫、註解、接行）、include 只記下不跟隨、git 寫入工具不支援的原因（版本、extensions、promisor、`core.worktree`、`core.bare`）、壞的與太多項；全是換行的 256 KiB 是線性時間；結尾是反斜線的註解（整行、行內、段頭後）是 `GIT_INVALID`，不會藏住下一行；值裡的接行和真的 git 對照；`repositoryformatversion` 只收 1～9 個 ASCII 數字 |
| `unit/test_git_read_no_subprocess_security.py` | **讀 git 不啟動子程序**（ADR-0341）：`execution_broker`、`subprocess`、`os` 的 exec／spawn 全換成會失敗的替身，RM 讀手工組的 repo（loose、pack、delta、refs、config、index、worktrees）仍全部成功、替身沒被叫到；PR 1b 的服務層（狀態、diff、log、分支、HEAD、快照與比較，在執行緒裡跑）也一樣 |
| `unit/test_git_read_parity.py` | **讀 git 的服務和真 git 對照**（ADR-0341 PR 1b）：`status --porcelain=v2 -uall` 的各種 XY（暫存、工作區、刪除、intent-to-add、被忽略資料夾裡的 tracked 檔、子資料夾的 repo、同大小的修改）、衝突、執行位元與連結（只在 POSIX）、skip-worktree 與 assume-unchanged、`core.ignorecase`、沒有 commit 的 repo；`git diff` 對 HEAD、index、commit 與 `--cached` 的 hunk 和 `--numstat`；新檔（含新資料夾）、二進位、舊的或新的那邊太大、`changed_since`、輸出行數上限；同一秒的 commit 的 log 順序；分支、HEAD 摘要、worktrees、detached；回合快照與比較（只碰過、開始時就髒、回合中 commit 與 commit 數、reset 回舊 commit 不算新的與算不出來、檔案數截斷、設定與規則檔變了、另一個 repo 與不安全的名稱列出來不讀、Windows 不能有的名稱只在 POSIX）；子模組；gitdir 在專案根裡時不列（和 git 不同）、不給 diff，不分大小寫比、寫成 8.3 短名時不收，在 `.git` 以外的資料夾時標 `approximate`；孤立代理字元的名稱列成無法顯示、不丟例外；commit 數算不出來時是 `None`（祖先超過 200 個、讀不了的卡片） |
| `unit/test_git_read_security.py` | **讀 git 的服務的上限與界線**（ADR-0341 PR 1b）：同時數上限與被取消的請求等執行緒結束才還名額、回合快照另一組名額、時限（每次問時間都過 1,000 秒）、走訪與資料夾項目上限（數到上限就算太大；`.git` 底下的項目也算進快照上限）、回傳檔案數、比內容讀的位元組、一個 store 的讀取次數、一個請求一個 store、一個請求只驗一次根、很深的 index、300 個資料夾的快照在時限內、log 與 diff 行數的夾限；`.env`、私鑰、帳密檔、Touka 密碼檔與 hardlink 不給內容、行數與編號（只能和 HEAD、index 比，刪掉的也沒有行數）；開檔前後被換掉；比內容的額度；壞掉的父 commit 照丟；路上的資料夾以身分是區；不合格的路徑、`against`、`base`、`expect`；gitdir 在外面、沒有 git、不支援的版本、根包含代理人資料夾（`git_zone`）；壞 index；忽略規則超量（含走訪中途運算量用完）時新檔不列、快照拒絕；racy git 要比內容；不安全的 index 名稱不碰檔案系統；檔名看不出來的私鑰看內容（diff 舊那邊、卡片 HEAD 那邊、跨過 8 KiB 邊界與最長的標記、掃不完當成有）；名稱讀到上限或 lstat 時不見標 `approximate`；`core.ignorecase` 下只差大小寫的 tracked 檔；沒開 `core.ignorecase` 但檔案系統不分大小寫（模擬 `.GIT` 找得到，Linux 也測） |
| `unit/test_git_ignore_security.py` | **gitignore 自寫比對**（ADR-0341 PR 1b）：語意（註解、跳脫、結尾空白、反轉、只比資料夾、有斜線與沒斜線、`**` 只在斜線旁、字元集與字元類、BOM、CRLF）、`core.ignorecase`、近的規則檔優先與 `info/exclude` 最後、每條長度、`**` 數、規則數與運算量上限、惡意規則與 1 萬條規則對 2 萬條路徑的經過時間（關掉垃圾回收量）；兩種大小寫設定和真 git `ls-files --others --exclude-standard` 對照 |
| `unit/test_git_diff_security.py` | **有上限的 Myers diff**（ADR-0341 PR 1b）：隨機輸入的編輯最短（和 LCS 比）且能還原、沒有結尾換行、CR 留在行裡、大小／行數／二進位／編輯距離上限、只有新增或只有刪除的檔超過距離上限也有行數、輸出行數上限、時限檢查、最壞情況的經過時間；和真 git `diff --no-index` 的 hunk 與 `--numstat` 對照 |
| `unit/test_project_images.py` | **讀專案裡的圖片**（ADR-0351）：png、jpg、webp 都收並算 sha256；副檔名和檔頭不是同一種、不在名單、沒有副檔名不收；單張上限；硬連結看不到；連結（路上與最後一段，Windows 沒權限時略過）；不安全的段落與 8.3 短名。 |
| `unit/test_totp.py` | **TOTP 純函式**（ADR-0352）：RFC 6238 附錄 B 的 SHA-1 向量（取 6 位）、前後各一步、超出視窗、格式不對的碼與秘密、秘密長度與隨機、`otpauth://` 網址的參數。 |
| `unit/test_step_up_policy.py` | **本人驗證的純規則**（ADR-0352）：期限存發出時間（未來的無效）、暫停加倍與上限、時鐘往回跳最多兩倍、計算窗重開、請求摘要（每個欄位、欄位之間不混淆、方法大小寫與 X-Agent-ID 空白、用行程內金鑰、存下來的摘要沒金鑰算不回去、含使用者與那一處）、表單判斷、恢復碼格式與正規化、綁使用者的雜湊、一次性憑證、秘密封存（版本、每次不同 nonce、換金鑰或使用者或被改就解不開）。 |
| `unit/test_auth_secret_persistence.py` | **認證金鑰下次重啟還是不是同一把**（ADR-0352 `is_persistent`）：設定的且和 `.env` 相同、環境變數注入、這個行程自己產生、`.env` 改了沒重啟、`.env` 改成空的、`.env` 不存在、讀不到 `.env`；`config.env_file_exists` 跟著解析出的路徑。 |
| `unit/test_step_up_service.py` | **本人驗證服務**（ADR-0352）：打開要密碼（錯了算這處的失敗、會暫停）、金鑰可能會變時拒絕、只存雜湊與封存；確認要同一處、沒過期、登記憑證（不對不計次）、碼錯不作廢；確認後恢復碼、清其他處；換手機要當下驗證、清其他處、舊秘密失效；用途重核；同一組碼不能用兩次（含登記那組）；單次票綁摘要與那處、只能用一次、過期與未來發出無效；兩層暫停（帳號層成功不歸零、跨處累計、一天後或時鐘往回跳重開）；還原中、金鑰換了、沒登記都不能驗證；恢復兩邊都要、同一個錯誤、每處上限、暫停中可用、成功後歸零並直接重新登記、用過的碼與別處拿不到；重發恢復碼與關閉要當下驗證、關閉一次清乾淨；續期保留、新登入沒驗證、登出所有地方後沒有；密碼在鎖外被改時作廢；狀態不含秘密；重用偵測、管理員改密碼也會清掉驗證。1b：服務收帶方式版本的 `fresh`，`consume_fresh_ticket` 回版本；恢復確認不綁那一處（換一處也能用登記憑證完成）；恢復會清掉通行密鑰。 |
| `unit/test_step_up_fresh_gate.py` | **當下驗證的依賴**（ADR-0352 `require_fresh_verification`）：沒打開的通過；打開的沒票 403 附伺服器算的摘要；帶票通過一次、重放拒絕；換內容、查詢字串、X-Agent-ID、過期、未來發出、別處的票都拒絕；admin 代打看自己那處；代理卡在沒有管理員打開時通過、有管理員打開時拒絕；沒有 `sid` 的舊卡 401；表單請求拒絕；users.json 壞掉時拒絕；還原中 409；對不上的票（亂填、別的內容）不寫 users.json，對得上才作廢。 |
| `unit/test_step_up_router.py` | **本人驗證端點**（ADR-0352）：2a 起掛進 `CORE_ROUTERS`（`/v1` 對等）；登記流程與 `no-store`；密碼錯；驗證換票後才能重發恢復碼、換手機、關閉；恢復流程；沒有 `sid` 的卡 401；多的欄位 422；6 個會改東西的端點都查來源，來源不對的請求不會把票作廢。1b：16 個端點的來源、`no-store` 與 sid；通行密鑰的登記、驗證、移除、關閉、恢復與重試、重新確認經端點走通；options、verify、登記確認、恢復重試、重新確認第二步共用每處的限速（429）。 |
| `unit/test_step_up_cross_account.py` | **帳號之間的規則**（ADR-0352 `check_global_change`；每條在「有閘道」與「拿掉閘道、只剩端點」兩種 app 各跑一次，證明端點那一道自己擋得住）：沒人打開時照舊；有管理員打開時，沒打開或找不到的執行者被拒、打開的通過；沒打開的管理員不能建立帳號、替沒打開的人升權或改密碼、改刪任何人（同一次寫入裡判斷，資料不變），打開的可以；端點用 Bearer 找執行者、管理員代打靈魂仍是自己；有管理員打開時，沒打開的管理員不能還原、下載備份、經 setup 寫任何欄位、換嵌入模型、寫 `.env`，打開的能通過這道檢查。 |
| `unit/test_step_up_route_levels.py` | **路由驗證等級表的守衛**（ADR-0352 PR 2a）：列舉正式 app 的路由，會改東西的都列了、每個鍵剛好對到一個端點；`SELF` 只給 `/auth/step-up`；端點裡升級的五個是 `ACTION` 而且原始碼呼叫升級；`FRESH` 的路由不收表單；`PUBLIC` 的路由不掛人類的登入依賴；每個 API 路由的第一個依賴是驗證閘；幾條真路徑對到的等級。 |
| `unit/test_step_up_gate.py` | **全 app 的驗證閘**（ADR-0352 PR 2a，迷你 app 掛同一個閘）：沒人打開全部通過；24 小時與 1 小時的窗；`NONE` 免驗證；單次票只能用一次、不帶內容參數也能算摘要；別的來源不會把票作廢；小寫 `bearer`；沒列的會改東西的路由當 `ACTION`；管理員代打看自己；壞卡、登出的 sid、沒 sid 的舊卡由端點回 401；代理卡；被刪帳號的卡回 401（ADR-0380）；首裝卡在有人打開時拒絕；讀不到 users.json 拒絕；還原中 409；有管理員打開後沒打開的帳號受限（含停權的管理員不算）；WebSocket 別的來源 1008；`classify_bearer` 和 `verify_token` 一致；三個情境標頭各自綁進摘要（換一個的值票就對不上）。 |
| `unit/test_step_up_endpoint_upgrades.py` | **正式 app 上的端點升級與其他 2a 項目**（ADR-0352 PR 2a）：存檔把模式往上切要票、往下或不變不用；切回 Manual 的新入口（不用驗證、回版本、不存在 404、別人的 403）；設定快照真的套用、新建專案或改路徑、帶隔離同意重啟 MCP 要票；沒打開的帳號建新的專案資料夾不問，有管理員打開之後要先打開自己的（ADR-0395）；有管理員打開後沒打開的帳號在真端點被擋、改自己密碼不擋；帳號之間的規則改看管理員與 1126；首裝流程不發卡（讀不到也不發）；不能從關閉打開的情況；摘要綁三個標頭；TOTP 驗證共用限速；四個會比密碼的入口（開始登記 TOTP、通行密鑰、兩種恢復）在比對前算進同一處的限速；有管理員打開後其他人（管理員與一般使用者、TOTP 與通行密鑰）照樣能打開自己的；沒打開的帳號打移除、關閉、重發恢復碼、重新確認被拒而且不寫 users.json；重新確認的第一步也算進限速；切回 Manual 遇到唯讀的舊家回失敗；請改密碼的旗標；路由掛在兩個前綴。 |
| `unit/test_step_up_restore_scrub.py` | **還原時清掉本人驗證狀態**（ADR-0352）：清每處的驗證時間與票、登記中的秘密，登記好的方式留著；讀不懂原樣回傳、欄位型別不對的略過不中斷；欄位名稱和 models 一致；還原 users.json 寫的是清過的版本、不留暫存檔；大小寫不同或結尾多了句點、空白的名稱也清；保留原本的檔案權限（只在 POSIX 跑）；經 `RestoreEngine.run_restore` 整段還原寫出清過的版本；經 Touka 還原時子程序跑的期間本人驗證不能用、失敗後恢復。1b：和還原前的 users.json 比對（同一個留著、計數取大、公鑰不同用還原前的、只在備份的待確認、恢復碼取交集、還原前確定沒登記的移除、看不懂走保守、重灌後還原保留恢復碼、個別被刪的清空、方式版本取大加一、重跑不變寬鬆、還原前確定沒登記時清掉恢復碼發出時間、已套用的重設請求記號用還原前的、備份裡 id 不是字串不中斷），欄位名稱和 models 對齊；還原後 `temp_password_set_at` 跟著備份；還原前才有的方式照模型格式重建後帶過來並待確認（跨帳號、上限、不合格的不帶）、看不懂的快照不當重灌、固定 seed 的怪資料與性質測試（ADR-0352 決定 17 修訂）；暫停只看還原這一刻仍在暫停中的（和 `lock_active` 逐案比對）、從還原前抄的公鑰與時間先檢查格式、兩邊都是怪資料也不中斷 |
| `unit/test_step_up_restore_report.py` | **還原的「先算好再寫」與報告**（ADR-0352 決定 17、20）：快照讀不到或算不出來時什麼都不寫、以非 0 結束且不印例外內容；`--treat-snapshot-unreadable`；別名成員用同一份快照；寫出後後面的成員出錯也印報告；五類分類、管理員在前、只有要主機重設的附兩行指令；整段輸出貼進終端機不會被執行；腳本抄的判斷（已登記、能用、快照最外層）和 Proxy 逐案比對；可能就是 users.json 的其他名稱（短檔名、替代資料流、硬連結、`users.json.example`）被略過；快照裡的壞項目只略過那一筆、有壞項目時不算重灌；重複 id 不附指令；重灌時仍列出不見的已登記帳號；寫出後讀不到印報告無法產生 |
| `unit/test_step_up_webauthn_policy.py` | **通行密鑰的純規則與套件包裝**（ADR-0352 PR 1b）：允許的來源（網頁埠的 localhost、明列的 localhost、80／443 省略，IP 不收）；登記與驗證選項；三種演算法與 packed 自我證明；來源、RP ID、沒有使用者驗證、`crossOrigin`、challenge、太長的憑證 id、RSA 1024 都失敗；計數倒退失敗、兩邊 0 通過；別把金鑰簽的、壞輸入與壞公鑰都只回失敗；只有包裝層匯入套件。 |
| `unit/test_step_up_webauthn.py` | **本人驗證 PR 1b 的流程**（ADR-0352，用測試用的軟體驗證器走真的 py_webauthn）：通行密鑰的打開、加一把（要目前版本的票）、10 把上限、登記憑證錯不計次、登記用一次、每種不符都失敗不計次、跨帳號與同帳號都不能重複、綁那一處與期限；驗證發票與計數、challenge 只能用一次、陌生、別人或冒名的金鑰、計數倒退、不計入暫停、壞輸入也清 challenge、待確認的不能用（有另一把能用時也一樣）；失效規則（移除、關閉、別處的票與 challenge）；恢復進行中舊方式不能用、放棄後恢復、另一次恢復取代、恢復不綁那一處、失敗後重試不用新恢復碼、同一個驗證器可重新登記；重新確認的兩步（要票、密碼、待確認；綁那一把、用一次、期限、版本改變失效、TOTP 要更新的碼）；狀態不含秘密。 |
| `unit/test_step_up_reset.py` | **管理員重設本人驗證**（ADR-0352 PR 1b，全在 conftest 沙盒）：沒有 `--yes` 不寫；只寫請求檔、不碰 users.json；暫時密碼只印一次、檔裡只有雜湊；備份不收請求資料夾；Proxy 套用時關閉並預設登出所有地方、`--keep-sessions` 保留但清狀態；暫時密碼換掉密碼、一律登出、記下改密碼時間、系統仍算有人認領（不重新打開免登入發卡），指令拒絕和 `--keep-sessions` 一起用；套用前改過方式版本照樣套用；同一份只套用一次；超過一天丟掉；以內容為準不看檔名；不跟隨連結；壞檔、找不到使用者、users.json 讀不到、列資料夾或刪檔丟出非檔案錯誤、資料夾裡真的有連結迴圈（Windows 用 junction）都只記警告；只在 lifespan 套用；`--user-sha` 照指紋選帳號（格式、0 筆、2 筆拒絕）、`--list [--all]` 只讀、選項互斥、預覽轉碼、兩個腳本的轉碼與指紋一致 |
| `unit/test_env_restart_security.py` | **只重開、沒重建容器時的設定**（ADR-0151 修訂）：照正式啟動順序跑——空值用 `.env` 補；有設 `TOUKA_ENV_FILE` 時金鑰與嵌入模型以 `.env` 為準，沒設時照環境；OpenAI、LiteLLM、DeepSeek 的金鑰和網址一定來自同一處（鍵名大小寫都算），照 log 的建議做就會恢復、清空的金鑰不會被小寫那行補回來；公開過的、空白的、含 NUL 的值不蓋掉好的；參照主機變數（含 `$`）的金鑰與模型照容器的，網址照舊展開；環境裡空的大寫不會蓋掉後面小寫的值；bootstrap 關閉或沒有檔案時不動；警告只有鍵名；兩張表和 registry 一致；三把自動產生的金鑰寫成變數卻沒有值時改用隨機的並寫回，有值的、自己選的、開著時才改成變數的照用現在的；另開程序照 `main.py` 與 `step_up_reset` 的匯入順序，確認啟動時的鍵記在記憶套件補值之前。所有 `.env` 都在 `tmp_path`。 |
| `unit/test_env_line_break_security.py` | **寫進 `.env` 的鍵與值**（2026-12-09，ADR-0352 PR 1a 審查）：`str.splitlines` 會切的每種字元與 NUL、值以引號開頭、寫不成 UTF-8 的值（設定頁送進來時檔案不變）、前後有全形空白這類特殊空白、設定頁不收的鍵、模型名稱帶引號或反斜線或空白或 `#`、`$`、多段路徑都拒絕，一般的值（含 Windows 路徑）照收；值帶 `$` 或空白後面的 `#` 也拒絕；`export 鍵=`、`鍵 = 值` 就地換掉、不在檔尾多一行；設定精靈每個欄位、每種寫法檔案都不變；精靈、設定頁、換嵌入模型三個端點的注入寫法回 422；`apply_switch` 也擋。 |
| `unit/test_avatar_source_security.py` | **靈魂的形象來源**（ADR-0351）：主人設定與讀清單、`since` 相同不給內容；換圖換版本與內容編號；原地改寫再改回時間時 409 之後拿到新編號；沒變的圖不重讀；子資料夾與其他檔案不理；太大、不是圖片、硬連結（不佔張數）、名稱不是 UTF-8、太多、合計太大略過並說原因，略過的不給；資料夾剛好到上限還收；形象資料夾、入口、圖片是連結（不能建 symlink 時略過）；入口缺、資料夾缺、入口太大、不是文字說原因；圖片端點的內容與標頭、編號不符 409、只給清單裡的名稱；誰能設（陌生人、靈魂、管理員代打、不認得或舊寫法的靈魂、別人的專案、一般專案）、各看各的；閘門拒絕、兩次讀到的根不同、被別的專案綁、資料夾不見都不用；寫入時再確認專案主人；一個人設過的全部列；刪專案、刪使用者的專案（含孤兒列）、同編號換主人、搬出專用空間、重置（刪靈魂前的計數不含）、同名重建、還原、刪靈魂時失效，換家不影響；忙碌 429、每人 4 個名額、路由的名額與圖片類型。 |
| `unit/test_project_git_router_security.py` | **專案的 git 畫面端點**（ADR-0341 PR 2）：看得到專案的人才能讀、共用專案根閘門帶 `structural=True`、名額滿了 429、讀不了照狀態回（diff 409）、diff 參數不合格 422、`.env` 不顯示內容、`push_to_main` 的各種設定（含多個 `remote.*.push`）、`/v1` 對等 |
| `unit/test_git_turn_changes.py` | **回合卡片**（ADR-0341 PR 3）：沙盒 tmp 的真 git；追蹤器列出改的檔與新 commit、沒改與開始時就沒有 git 不送、回合中把 repo 弄壞照送、忙碌與比不了的狀態照說、送出的卡片一定存得下、共用閘門；收集器只存形狀對的卡片；不送給模型；網頁串流泵與心跳：正常結束與出錯送、按停止與還沒生成就出錯不比對、組不出來或送不出去不影響回覆、無痕不存；常數和前端一樣 |
| `unit/test_repo_paths_security.py` | **repo 裡的路徑段**（ADR-0341）：單一安全段且 Windows 上也是同一個名稱（保留名稱、`:` 等字元、結尾點與空白、控制字元）；repo 內路徑的任何一段不能是 `.git`（含短名稱、macOS 忽略的字元與先轉大寫才相同的寫法，如 `.gıt`）；Windows 保留名稱只有一份（`isolation_policy.WINDOWS_RESERVED_NAMES`，技能名稱共用）；像 8.3 短名的段落（含雜湊型 `GIxxxx~1`）拒絕 |
| `unit/test_project_root_gate_security.py` | **共用專案根閘門**（ADR-0341）：找不到、代理人的根路上有連結（人類不擋）、受保護的位置（只有管理員擁有的靈魂不限）、要求時看專用空間結構層的 `refused`、根的連結有迴圈當成拒絕；檔案工具的行為由 `test_project_root_protected_security.py` 照舊釘住 |
| `unit/test_project_root_refusal_wording.py` | **專案資料夾不能用時說真正的原因**（遊戲彩排第 10 點）：`git` 和檔案工具同一份說法（檔案工具原文一字不變）、專用空間五種原因各說各的、訊息不帶路徑；說法給不出來時仍然拒絕；沒有專案照舊 `no_project`。另釘 `GET /ui/settings/workspace` 的 `project_space`：照著寫真的登記得了，沒有專用空間或寫不到時是 null |
| `unit/test_find_secrets_security.py` | **金鑰掃描 `find_secrets`**（ADR-0341）：每種樣式只回位置、行號與種類；PRIVATE KEY 只看 BEGIN 標記且大量 BEGIN 行是線性；PGP、SSH2、PuTTY 私鑰與標籤的字元集（數字、`_`、`-`，如 `ED25519`），兩種公鑰、解析 .ppk 的原始碼與超過 3 位數的 PuTTY 版本不算，標籤 64 字接 ` BLOCK` 的邊界；JWT 換成線性的找法、位置和樣式本身一模一樣，重複的輸入有時間上限、每次 `re` 只看一段；分段比對 `scan` 跨段的命中只算一次、每 64 KB 真的停一下；4,000 字的長權杖放在哪裡都找得到；跨段落邊界只算一次、段落邊界不多出命中；命中超過上限與逾時都丟例外（不靜默截斷）、掃描 32 MiB 時事件迴圈仍有回應；共用樣式與遮罩不變；`hard_floor.is_secret_path`（結尾點與空白、macOS 忽略的字元照比對） |
| `unit/test_redact_content_security.py` | **整份文字一次遮金鑰 `redact_secrets_from_content`**（ADR-0359 第二次修訂）：私鑰沒有結尾、好幾把、開頭與結尾交錯時遮哪裡；各種片段的組合和逐條樣式依序取代一字不差（含第二個回傳值）；找不到結尾只找一次（數次數）、長的文字有時間上限；超過 64 KB 每條樣式之後真的停一下，錯誤輸出的一行不會這麼長 |
| `unit/test_approval_card_fields_security.py` | **審批卡只逐一列出工具宣告的欄位**（ADR-0345，approval-args）：照這一輪的工具定義逐一列、舊名用舊工具自己的欄位、MCP 合併根層分支的欄位；系統鍵、數字鍵（宣告過也收）、沒宣告的鍵與同名的收起列收成最後一列「其他欄位」（短的在前、截到 200 字）；`paths`、一般欄位、長清單、內容欄位、`message`、其他欄位的順序；換行（ADR-0346 起只有 LF 換行：一般欄位畫成 ⏎、內容欄位是真的換行，CRLF 的 CR 畫成記號，其他換行字整個呼叫不跳卡）；依賴清單到 8 KB、排在一般欄位之後與程式碼之前（照真的演化工具定義）；拿不到清單時的保守規則（原生與 MCP 各自的系統鍵）；預覽與截斷一次算出、收起列被截時 MCP 不帶 `human_approved`；執行器的終端、合約工具、記憶工具、舊名與 MCP 卡；原 dict 不被改；log 只記系統鍵名稱（單行、有上限）；`AdvertisedTools` 能 deepcopy |
| `unit/test_approval_windows_text_security.py` | **其他核准畫面也照實畫看不見的字**（ADR-0347，approval-windows-text）：`approval_window` 的畫字（字串、清單、名稱畫法、不截斷）、會被執行的值、照 Python 讀檔換行的 `file_text`（和標準函式庫的通用換行逐一對照）、`file_problems`（含 NUL）、`usable_as_key`；審批卡上的審查員與 hook 理由畫成記號、換行照留、經 `await_human_approval` 送出的卡也一樣；演化部署視窗（記號、畫不出來就不部署、問題在很後面也一樣、照 Python 讀檔換行、digest 仍綁原始位元組、檢查與畫字都在執行緒裡、經 `evolution_implement_and_verify` 時拒絕原因照樣看得到）；技能安裝視窗（記號、指令與參數的空白、型別與環境變數名稱、`env_requirements` 寫 null 照舊、市場缺檔／讀不到／沒有這項的早退、核准後寫原值、送到聊天與 `terminal_history` 的是畫好的）；舊終端通道（畫不出來就不建紀錄、顯示畫好的、執行原字串）；每條測試還原沙盒 config 的共用檔 |
| `unit/test_approval_card_text_security.py` | **審批卡照實顯示看不見的字元**（ADR-0346，approval-hidden-chars）：`card_text.render` 每類記號各一例（看不見的字、ASCII 以外的空白、畫成空白的符號、沒有底字的附加符號與表情符號選擇符、右到左的字、等同 ASCII 的字、卡片自己的記號）、全形標點與長得像的字照原樣、參數名稱另標空白、換行與 CRLF、截斷不切開記號；`problems` 的 P1～P5 判定表每一格（P5 是 UTF-8 以外的編碼宣告）；名稱含 BLANK、FILLER、SPACE 的「看得見的字」和審過的清單一致；依賴清單寫成 dict 或巢狀；性質測試（該標的字都被標、不是「看得見的字」的字緊貼 `#` 或夾在 `\` 與 LF 之間都被擋，BMP 與補充平面取樣）；`card_arguments` 走訪參數名稱、巢狀值與 dict 鍵、卡上截掉之後的部分、太深太大，不誤擋一般欄位的「；#42」與大量依賴、路徑、數字；`render` 只讀到上限附近、P2／P3 只讀井號與換行附近（`marked_at` 和 `marked_flags` 相同）；`await_human_approval` 不登記不推卡、執行器與 `CommandApprover` 回 `approval_card_unshowable`、log 只記名稱與原因 |
| `unit/test_terminal_wsl_exec_security.py` | **WSL 終端只讓 bash 讀一次指令**（ADR-0346 修訂，wsl-exec）：六種多讀一次就會變的寫法（單引號裡的 `$HOME`、`$(…)`、反引號、反斜線，引號 heredoc，沒有空白的指令），整串比對 WSL 分支的啟動參數 `wsl --cd <路徑> --exec bash -c <指令>`，工作目錄只靠 `--cd`；spawn 與隔離 runner 用替身 |
| `unit/test_legacy_tool_contract_security.py` | **舊名 `write_mcp_implementation` 照後繼工具的共同欄位驗證**（ADR-0228 修訂，mcp-shim-contract；工具換成記錄器，不建 venv、不跑 pip）：依賴是字串、dict、清單有非字串、空字串、空 dict 都拒絕；程式碼不是字串或沒給、多塞欄位拒絕，錯誤不回顯模型送的值；正常清單、沒給、`None`、空清單原樣通過；真執行器拒絕時工具沒被叫，人核准後仍回錯誤、不執行；驗證後可信參數照樣注入，模型自己帶的執行中繼參數被換成可信值；名單精確、後繼合約繼承同一份共同欄位，子類別不重新宣告、不另加或用同名蓋掉檢查、不改 `model_config`、不定義 `model_post_init`／`__init__`；舊名卡片欄位、函式參數與合約相同 |
| `unit/test_git_write_security.py` | **git 寫入工具 `git_write`**（ADR-0341 PR 4a）：分支名（`upper()` 比 main／master 與任何一段、`HEAD` 與 `*_HEAD`、像 commit 編號與 `git describe` 的格式、refs／heads／remotes／tags 開頭、只收 ASCII、同名的遠端分支與 tag、遠端名稱開頭、新分支和已有分支只差大小寫〔含 HEAD 還沒有 commit 時的 commit〕、`refs/stash` 這類 `refs/<名稱>`、錯誤訊息說出規則）、不能 commit 的檔名（私鑰與帳密檔名和讀 git 共用一份）與路徑裡的金鑰、訊息與路徑的雙向控制字元、路徑要 `isprintable()`、訊息裡落單的 surrogate 與格式字元（Cf）、訊息裡的金鑰、審批卡上 `paths` 排第一與訊息排最後（含模型多帶的鍵）、`i18n.commitEncoding`、BOM 後接 UTF-8 的私鑰、UTF-16 LE 的 BOM 接 U+0000、加固前綴、固定的 PATH、UTF-16／32 的 BOM、執行位元、HEAD 的 100664；合約；政策（三模式、寬鬆政策檔降不下來、子代理含窄開關、專用空間以外 DENY、沒有隔離）與同意範圍；工具的核准與專案根；執行器那一步（輸出上限、登記到執行中子程序、逾時、登記後遇到重置）；用沙盒 tmp 的真 git 換掉執行器跑完整流程（成功、刪檔、第一個 commit、受保護與不符的分支、符號 ref 與被移動的分支、暫存區與 index 狀態、金鑰與禁止的檔名不進物件庫、不能用的路徑、不支援的設定與 `info/attributes`、中途被改會還原、repo 埋的 hook／filter／簽章不會跑、new_branch） |
| `unit/test_git_tool.py` | **靈魂看 git 的工具 `git`**（ADR-0341 PR 4b）：沙盒 tmp 的真 git；status、diff（`staged` 的兩邊、沒給 `path` 列檔名）、log、branches，隱藏檔只說隱藏、每次呼叫只讀一次 git；名稱、訊息與 diff 行的跳脫（字元和前端對照、寫成 `\u{XXXX}`）、跳脫字元緊接在金鑰前面照樣遮、CRLF（全部或部分）、沒有換行的標記、第一行被切時接「…」、時間換算不了；遮金鑰（私鑰遮到最後並說明，公鑰換成私鑰時本體不露出）、組到 60 KB 就停、截斷點上的金鑰先遮、多看那段的尾端不留半個金鑰、沒有空白的長行照樣顯示到截斷點、最壞情況的遮罩不卡住事件迴圈；檔案清單被截斷時明說；沒有專案或閘門拒絕時不讀、專案不收參數、錯誤的 `reason`、每個靈魂（含它派出的子代理）同時一個讀取；三種模式都放行、只能看的子代理可用、合約與註冊。 |
| `support/dynamic_shell.py` | （ADR-0375）試用時的兩條動態指令原文，與「讀法和真的 bash 對照」：隨機指令、在執行器裡跑的對照腳本、哪裡讀錯；無獨立測試。 |
| `support/yolo_chains.py` | （ADR-0379）YOLO 串接的例子：要跑的、照舊擋的、使用者自己加的黑名單，和兩個固定種子的產生器（隨機串接、`cd` 加短路徑）；只拿來判斷，不會執行；無獨立測試。 |
| `support/skill_catalogs.py` | （ADR-0074）技能目錄的測試共用：在設定資料夾放範本與這台的目錄、把沙盒原本那兩份收起來再放回去；無獨立測試。 |
| `support/git_builders.py` | 手工組 git 的物件、pack、idx、index 與記憶體裡的 `GitFiles` 替身（讀 git 的測試共用；無獨立測試）。 |
| `support/real_git.py` | 在沙盒跑真的 git（和讀 git 的結果比對）：不讀使用者與系統的 git 設定、HOME 指沙盒、關掉 hook、簽章、範本與 fsmonitor（讀 git 的測試共用；無獨立測試）。 |
| `unit/test_project_download_security.py` | **從網頁下載專案**（ADR-0332 PR B）：只有主人本人（沒主人的舊專案只給人類管理員）；只有專用空間；根目錄檢查與別的專案也綁著時說得出原因；git 的問題各有原因；只放名單上的檔案、在專案資料夾底下；每一種略過（名稱、會變成 repository 的、連結、子模組、硬連結、不是檔案、不見了、讀不到）寫進報告且跳脫、截短；解壓後用真的 git 確認不是 repository；時間夾邊界；上限；沒追蹤的資料夾不進去；碰到代理人資料夾整個拒絕；同時一個；取消與斷線時刪 zip；每個原因兩語都有說明 |
| `unit/test_archive_names.py` | **zip 裡的名稱**（ADR-0332 PR B；禁令 18）：不能放的原因（git 的資料夾、會讓資料夾變成 repository 的、Windows 不能用的、雙向控制字元、捷徑類、`.env`）、一般名稱照放；不分大小寫的比對鍵；報告裡的跳脫與截短 |
| `project_download.test.ts`、`useProjects.download.test.ts`、`ProjectsView.download.test.tsx`（ToukaChat） | **專案頁的下載**（ADR-0332 PR B）：每個被拒原因與錯誤碼有自己的說明（兩語），沒有權限說只有主人能下載；檔名安全；經 `fetchTouka` 拿 zip、過一會兒才收回網址；先跳提醒；打包時按鈕停用 |
| `unit/test_new_project_folder_security.py` | **專案頁建新資料夾**（ADR-0395）：誰能建、靈魂寫檔不會多出專案資料夾（專案登記在上層、或就在專用空間裡）、名稱、已經有同名的（資料夾、檔案、好的與斷掉的連結、只差大小寫、登記裡還綁著）、同時按兩次、清 HOME 或登記失敗就收回空的、確定不了就留著、登記的寫法和真正的位置分開、先問到的原因和按下去的一樣（專用空間連看都看不到時也說得出來，不是 500）、剛啟動的執行器會等一下、開關、回應不帶路徑、只刪空資料夾的方法不碰受保護的位置、每個原因兩語都有說法、登記不見之後留下的資料夾只給上一位主人和管理員（五種情形、更新前登記的也算、不同寫法、靈魂身分、管理員放行、重建的、沒有主人的、別處同名的、記不下來就不刪、改了工作區根目錄照樣認得、每次啟動把登記著的都記一次、帳號刪掉時清理失敗也不留編號；四個確認與換資料夾的提醒都有說；ADR-0332）、檔案清單是空的時 `.git` 還在 |
| `unit/test_project_files_no_follow_security.py` | **專案檔案清單頁不跟隨連結**（禁令 20）：指向根外或根裡的連結都不列也不進入；舊的判斷說「在根裡」也不跟隨；最多四層、隱藏名稱、資料夾在前；錨點本身、第二層、根之後被換成連到專用空間的連結都 403 |
| `project_save_wording.test.ts`、`useProjects.save.test.ts`、`ProjectsView.saveFailure.test.tsx`（ToukaChat） | **專案頁說得出原因**（建新資料夾的原因也在這裡）：每個專用空間的原因與錯誤碼有自己的說明（兩語），其他錯誤碼用自己的說明，說得太籠統的三個才是一般的「存不了」；`saveProject` 帶回錯誤碼與原因；被拒時表單保持開啟；`fetchProjectSpace` 沒有專用空間、舊後端時對應的那一欄是 null，被拒或斷線時整個是 null |
| `ProjectProvider.list.test.tsx`、`ProjectsView.edit.test.tsx`、`ProjectSidebarView.folder.test.tsx`（ToukaChat） | **專案清單只有一份、專案可以編輯**（遊戲彩排第 1、7、8 點）：清單永遠是陣列、比已經放上去的新才收、換登入狀態就清空；編輯存同一個編號、換資料夾才提醒、焦點移到表單再還回來、儲存中不能連按、存檔中換開別張不受影響、刪除後對話清單也重抓、路徑範例照部署寫；右欄跟著改名與換資料夾、重新整理也重抓清單 |
| `new_folder.test.ts`、`ProjectsView.newFolder.test.tsx`（ToukaChat） | **專案頁建新資料夾**（ADR-0395）：建議的名稱、只在可以建時出現、打過路徑就不搶、送出什麼、失敗時填的還在並重抓清單、不能建時說原因、舊後端照舊 |
| `project_place.test.ts`、`ProjectsView.place.test.tsx`、`ProjectSidebarView.computer.test.tsx`、`SessionListProvider.projectRefused.test.tsx`（ToukaChat） | **專案的資料夾在電腦上的畫面**（ADR-0378）：誰看得到哪些選項、送出什麼、什麼時候先提醒；用讀到的位置，不用清單上的舊位置；看不到小幫手時不說成沒開放；右側欄說靈魂缺什麼、不讀檔案與 git；放不進專案的對話退回原本的專案並說原因，不停在「還沒存好」 |
| `useSignedPicture.test.ts`、`ProjectPicture.test.tsx`、`ProjectPicturesScope.test.tsx`、`ProjectSidebarView.pictures.test.tsx`（ToukaChat） | **專案的圖在回覆與檔案清單裡看得到**（ADR-0392）：同時幾張、共用同一次、沒人看就中止、登出清掉、換過才換圖、記憶體上限；上次沒畫完的向量圖先不畫；每種看不到的說明（寫成完整路徑、沒有專案也說得出來）、之後改過、串流與寫完時不重掛；放大畫面整頁一個、焦點回到原處 |
| `useEvolution.transport.test.ts`、`useEvolution.confirmInstall.test.ts`、`EvolutionModal.creation.test.tsx`（ToukaChat） | **確認安裝失敗說出原因**：不是管理員（403）、申請過期（404）、其他錯誤碼、沒有錯誤碼、斷線各自的錯誤碼與畫面文字，失敗時視窗不關；`useEvolution.transport.test.ts` 走真的 `fetchTouka`：申請過期時根路徑 404、改打 `/v1` 拿回通用 404，仍是 `TERMINAL_APPROVAL_NOT_FOUND`；不是管理員的 403 不重打 |

既有測試照計畫放寬（只放過專用空間那一筆）：`test_executor_compose_security.py`（執行器多一個掛載，目標是 `--project-root`、來源是 `touka-projects`；proxy 同位置同 volume；映像預建）、`test_hard_floor_roots_security.py`（`mounts_separate` 的 `project_space`）、`test_executor_server_cli.py`、`test_executor_e2e_assets.py`；Linux 真核心 `integration/test_isolation_linux.py` 加三條；容器 `tests/docker/executor_check.py` 加六項，2026-12-30 再加一項：專案頁建的新資料夾和 `mkdir` 建的一樣（擁有者 1001、權限 0755），專案的指令寫得進去（ADR-0395）。

### 外部審查小修（2026-11-24）

| 檔案 | 說明 |
|---|---|
| `unit/test_tool_call_faults_security.py` ⭐ | **工具呼叫出錯時這一輪照樣走完**（ADR-0254 2026-12-23 修訂）：參數不是物件或讀不懂（四家）、廠商沒給呼叫編號或工具名稱、指令或動作不是文字、政策／審查員／hook／執行器自己出錯時，工具不執行、不跳卡、模型與畫面都收到失敗、文字不帶例外內容；同一輪別的工具的結果還在；每個 task 一個結束記號、排在它的事件後面；跑完才出錯不重跑；按停止照樣取消 |
| `unit/test_tool_error_text_security.py` | **工具例外的錯誤文字先消毒**（禁令 23）：例外文字含 `Bearer sk-…`、這台機器的本機絕對路徑（原生與 / 兩種寫法；本機是 Windows、CI 是 Linux）時，錯誤事件、給模型的結果（截短與不截短）、存下的步驟都看不到；機密跨過舊的 200 字截斷處也整段遮掉 |
| `unit/test_ext_review_fixes.py` | **外部審查小修其他項**：無痕回合不讀看板、不放 `<mission_awareness>`（任務工具照樣列）；無痕請求不列記憶工具（ctx 沒旗標也一樣）；兩個調度工具被政策拒絕時不列、放行時只列一次；SNS 回合（沒有身分）管理員放寬 Base 也不列工具、`<harness_context>` 角色寫 Base、不寫回身分；MCP 呼叫補的 `agent_id` 不改模型自己的參數（Claude 共用 dict 的形狀）；成功與失敗畫面和 hook 同一條規則（終端看結束碼、其他看開頭，含沒標 `isError` 的 MCP）；完全沒帶參數的必填工具在 hook、審查員與審批卡之前回錯誤、留一則失敗小提示、照記「試過」，沒列出的工具照樣先拒絕、少了部分必填的照舊核准後才檢查；沒人在場的危險指令由終端自己再擋（沒有舊介面時拒絕、有時等核准，都不執行） |
| `unit/test_terminal_approval_human_security.py` | **舊的終端核准端點只收人類管理員本人**（外部審查第 12 項，ADR-0033 修訂）：核准與拒絕要人類管理員本人加信任的 Origin；admin 代打、一般使用者代打成 Owner、Debugger、本機開發卡（DebugAgent 與任意 id）、一般人類、沒有身分都 403 且等待中的核准沒被放行；沒權限的人對不存在的編號也是 403；log 只記核准人與編號、不記附帶的值；`/terminal/stream`、`/terminal/history` 只給人類管理員本人 |
| `unit/test_sns_mission_privacy_security.py` | **SNS 外人觸發的回合不帶任務看板**（ADR-0276 修訂）：沒有 `<mission_awareness>`、沒讀看板；`<continuity>` 沒有看板行、最近完成行與任務編號（沒有身分與有身分）；網頁對話照樣有 |

### 子代理的結果講清楚（ADR-0318）

| 檔案 | 說明 |
|---|---|
| `unit/test_stop_before_start_security.py` | **ADR-0318 2026-12-16 修訂・按停止之後還沒開始的動作不開始**：執行器（YOLO、審查員、人剛按核准、串流不在、心跳旗標被清掉；上一輪與別段對話的停止不擋；真的走 `dispatch_request` 照跑）、終端（停在準備與啟動途中、舊核准視窗、登記後由停止端點殺、背景指令在那一輪結束後照跑、fd 與登記清乾淨）、互審驗證指令（每個時點都不送審不計次數、卡收掉並記開口）、核准視窗收掉後按核准是「申請已過期」、安裝與部署與演化的下一階段不做 |
| `unit/test_subagent_stop.py` | **ADR-0318 PR 2・子代理跟著停止與等結果的憑證**：同步、背景、多個子代理都跟著停並交回「已取消」；別段對話與沒有對話不受影響；較早派出的也會停；這一輪被收掉時取消往外傳（收掉時又按停止也一樣）；等 hook 時被停也是已取消；沒做完才收行程；子代理迴圈收掉時工具全停；心跳主代理被停照常收尾；還在跑的子代理列出與中和、沒有對話不列；背景子代理結束後列進「最近結束」、拿到結果才算讀過、同步與多個結果夠短時不列、無痕不記、每段對話 5 筆、2 小時清掉、讀過沒有都附憑證（ADR-0319 PR 4）；站內憑證逾時不作廢、過期清掉、HTTP 回呼拒絕；等候說法 |
| `unit/test_subagent_slots.py` | **ADR-0391・子代理的名額**：一段對話 8 個、全系統 16 個，多的排隊；先給在跑的最少的那段對話；做完、失敗、取消、排隊中取消、剛輪到就取消，每一種之後名額都空出來、下一個有開始；放名額的同時有人進來不超過、不插隊；沒人在場的排到期限就放棄 |
| `unit/test_subagent_queueing.py` | **ADR-0391・派工怎麼排隊、跑多久、什麼時候停**：每一種來源（網頁、群聊、心跳、社群、直接呼叫、三條派工路）占同一份名額；同一則回覆同時派 10 個；人開的那一輪 60 分鐘、其他 10 分鐘，`time_limit_minutes` 只能更短、兩個工具拒絕的一樣；排隊不算時限、沒輪到就停的沒叫過模型；失去存取、刪對話、重置靈魂時排隊的與在跑的都停，別人的不動；重置比輪到還快結束的，一批裡後面的也不開始；給靈魂的說明與派工回覆寫對時限；無痕帶別人的對話編號占不到名額；心跳派的排到下一個脈衝才輪到，花費仍算在派它的那個脈衝 |
| `unit/test_subagent_long_run.py` | **ADR-0391・子代理跑一小時時，派它的那一輪**：真的主迴圈與串流、假的時鐘：60 分鐘後結果進到下一次送給模型的內容、心跳封包照送、按停止都停、滿 12 小時同步的停而背景的照跑、花費上限、存檔點重開後標結果不明、憑證從交回之後起算、插話留到下一步、等結果時有人插話先回來 |
| `unit/test_subagent_outcomes.py` | **ADR-0318 PR 1・子代理的結果**：網頁、心跳、IDE 派的子代理碰到模型錯誤都是 FAILED 加固定種類、不帶廠商原文；失敗前寫的文字交回；子代理不沿用父代理的網頁與失敗旗標；逾時交回部分文字、時限包住 hook 與組裝、別的逾時不算子代理逾時；長結果保留結尾；子代理的文字沒有工具日誌行；自評失敗不算成功；同步派工的說法 |
| `unit/test_subagent_full_output.py` | **ADR-0359 PR 1・靈魂拿得到完整結果**：超過 4000 字時三條派工路（等它做完、背景、群組）都多 `full_output`，一段段讀回來和原文一字不差，逾時、模型錯誤、被切斷、被停的部分結果也是；沒超過時結果不變；存不了或關機時照樣交付；群組派滿 8 個、整份被切時編號都還在；下一輪的 `<continuity>` 找得到編號；一次的回覆不會超過給模型的總上限；三種模式不跳卡、子代理沒有這個工具 |
| `unit/test_subagent_runs.py` | **ADR-0359 PR 2・記下子代理做了什麼**：三條派工路都記步驟與完整輸出；跑的時候看得到目前的步驟；模型錯誤、被停、整輪取消的結果種類；主代理、審查員與前情都不多東西；無痕不碰硬碟；同編號又派一次時舊的不會蓋回來；7 天、2 小時與 50 筆；存檔前遮金鑰（含切在中間的半把） |
| `unit/test_step_redaction_security.py` ⭐ | ADR-0359 PR 2：步驟的遮罩（鍵名、內容樣式、掃描沒做完不給原文；一般文字不變）；四種真的截短的做法，切口兩邊的半把金鑰（裡面有符號的也是）與切成兩半的有名字的密碼；長的文字每一種找法都會停一下讓別的工作跑（數次數，不靠計時）、分段比對和一次比對整份一樣、很長的一把跨過段落也整個遮、特別排列的有時間上限 |

### 系統說明保留、模式與核准說明（ADR-0316）

| 檔案 | 說明 |
|---|---|
| `unit/test_mission_board_status.py` | 看板五種狀態的圖示與字、看不懂的值不原樣寫出；卡住、失敗的原因先看 blocker_detail 再看 test_log、截斷與跳脫；get_board 分得出卡住與失敗、原因只印一次（PR 2） |
| `unit/test_subagent_dispatch_visibility.py` | 子代理的派工情境（派遣者、時限、互動／心跳／其他三種說法、工具輪）；沒列 mission_tools 時同步帶回結果、失敗回 FAILED，有列或沒有清單照舊回憑證；外部派工說明與兩段等候訊息的停止條件（PR 2） |
| `unit/test_soul_keeps_harness_blocks.py` | 套用靈魂設定時系統加的說明（專案等）留下：OpenAI／Anthropic 兩種形狀、list 形狀不出錯；偽造標籤與兩則用戶端 system 照舊判斷；對不上整則算用戶端並記 log；入口每次覆寫；專案名稱的標籤字元被跳脫。 |
| `unit/test_approval_context.py` | `<approval_context>`：三種模式 × 有沒有人與看不懂的值，說法和實際判斷一致；只有唯讀工具也注入；區塊分類全覆蓋；Claude 重排不切開說明；四處被擋建議依子代理、心跳各自的說法；只看不改指令直接跑的說法只在開關開著的網頁那一輪出現（ADR-0371）；YOLO 哪些串接直接跑的說法照自己的開關，無痕、VS Code 與層級 `landlock` 沒有，也提醒結束碼只看最後一支（ADR-0379）。 |
| `unit/test_execution_environment_note.py` | `<execution_environment>`（ADR-0388）：執行器能用時才出現一次（網頁、子代理、心跳、無痕），沒有執行器、沒列指令工具、用戶端自帶的同名工具、專案在電腦上、群聊都沒有；只講 `execute_command`（同一輪還有在使用者電腦上跑程式的工具時也一樣）；教的裝法有 3 天的預設，沒有的照實說；提到的程式、Python 版本、天數都對到 `Dockerfile`。程式真的能用由 `tests/docker/executor_check.py` 在 CI 的執行器裡驗 |
| `unit/test_skill_files_note.py` | `<skill_files>`（ADR-0389）：執行器、同一台、打不開各說什麼；專用空間的專案在執行器壞掉、舊版、位置不對時算打不開，和 `level_for` 同一個答案（剛重開、還沒檢查過執行器時除外）；沒有附檔時一個字都不多；這個靈魂不能用的技能不出現；列不出來照實說；走訪不佔住別人的請求；每一輪的記錄是新的；心跳在專用空間的專案裡算打不開，也不放 `<execution_environment>`（ADR-0393）。哪些資料夾算「告訴過靈魂位置」（ADR-0394）：系統技能、沒有附檔、列不出來、打不開、資料夾是連結的都不算，換成摘要後還在；教複製一次的句子只在執行器裡出現 |
| `unit/test_skill_files_security.py` | 技能附檔清單的安全（ADR-0389）：最多 50 個與走訪上限、子資料夾讀不到時寫「至少」、隱藏檔、安裝來源與 `node_modules` 不列、連結不列不跟、技能資料夾本身是連結時不給、檔名（換行、尖括號、假標記、方向控制字元、超長）裝不成系統的話 |
| `unit/test_skill_folder_floor_security.py` | 技能資料夾和底線（F3、F2）：這裡列的跑腳本、寫進去、複製出來的寫法，三種模式都只有人能核准；讀檔不在底線上。讀開著的技能附的檔算只看不改（ADR-0394）：每一種都有「開著」與「沒開」兩邊，資料夾本身只給列名稱的程式，點開頭的一段、像金鑰的檔名、別的位置、`..`、寫錯的值照舊送審；開著兩個時兩個都算；教的那一整條複製指令三種模式都是 F3。路徑取自三份 compose 的執行器掛載 |

### 請求帶的專案要核對（ADR-0304 2026-11-16 補記）

| 檔案 | 說明 |
|---|---|
| `unit/test_request_project_ownership_security.py` | 兩個聊天端點（含與不含 `/v1`）：別人的專案拿掉並記警告（不含名稱）、自己的／管理員／沒主人但有自己對話的舊專案保留並標記、不存在與孤兒專案拿掉、核對出錯拿掉並記 exception、`X-Agent-ID` 代打兩種、無痕與空字串；佔位編號 `default` 不帶、工具不用、不能建立或刪除；ContextLayer 只認標記。 |

### 聊天對話搜尋（ADR-0277）

以下六個新測試檔使用 conftest 沙盒、真 SQLite／MemoryManager／SessionService 與合成身分，來源觀察器只委派、不替換搜尋。

| 檔案 | 說明 |
|---|---|
| `unit/test_ui_conversations_security.py` | 精確綁定與兩側別名、拒絕非靈魂、角色／擁有者不擴權、marker／換綁、退休頻道、家候選先驗、無痕三層與不保存、偽造參數、刪除與歸檔副本、生成失敗不恢復可見。 |
| `unit/test_soul_session_reuse_security.py` | 同名重建／預佔、重置清別名且保留外靈魂家引用；建立與轉換前後降 marker、期間存檔不再可搜、第二次失敗回滾並保留原檔；前綴不分大小寫拒絕、失效正式化；真 ZIP 還原預佔列、部分失敗、無 DB 快照、降標記失敗固定碼、缺庫不建立與缺表／欄正常 migration；ZIP 覆蓋後中斷、啟動在 migration 後與 bots 前補降清標記；ui／all 讀列前拒絕及解除後對照、補降／刪標記失敗仍啟動但持續拒絕、原子寫標記失敗不啟動還原子程序；含可見正向對照。 |
| `unit/test_ui_conversations_reader.py` | 目前祖先鏈／內節點／null、壞 JSON／樹／鏈、文字白名單、助理與作者說明、完整內容與字面 LIKE／ASCII 語意、台北日界、秒／毫秒／未知時間、缺表／marker 不初始化。 |
| `unit/test_conversations_merge.py` | 來源交錯與非零 offset／末頁、完整排序鍵、合併查詢時聊天對話已有的同一則不從舊對話庫再算（列表、總數、未知時間數；只查舊對話庫照列；同編號不同對話不排除；去重後換頁每頁總數一致、每一則只出現一次，ADR-0305）、其他不去重、legacy 異常時間、單邊失敗不回部分結果、歷史界線與預覽截斷、極大 offset 回空頁不溢位。 |
| `unit/test_old_photos.py` ⭐ | 靈魂把以前的一張照片拿出來再看一次（ADR-0277，2026-12-29 照片修訂）：他本人在網頁的那一輪才給照片、其他時候照樣讀得到文字（心跳、排程、社群、VS Code、靈魂的憑證、滿 1 小時、說要離開、無痕）；同一段、別段、舊對話庫、沒走的版本、自己匯入的檔都拿得到；對話刪掉（含加記號以前換家存的複本）、只刪掉那一則、換給別的靈魂、同編號重建過的不給；開頭那一行不管對話名稱有沒有換行都寫得出日期與名稱；改過的回覆留下的原文不給；太大、格式不對、壞掉、模型看不到圖、讀不到都說原因而且算失敗；一次回覆的張數上限、檔名清理與遮金鑰；經執行器時沒有核准卡、事件裡沒有照片 |
| `unit/test_old_photo_view.py` ⭐ | `GET /ui/sessions/{id}/photos/{message_ref}`：給人看靈魂拿出來的是哪一張；只給真人、打得開這段對話也打得開照片所在那段的人（以前的主人只看得到自己那段的），不在的、靈魂刪掉的、一般模型的、舊對話庫壞掉的一律 404，還原中是 409；不留快取 |
| `unit/test_conversations_sources_contract.py` | ui／legacy／all／省略／null 選來源、壞參數與 both 拒絕、欄位及分頁上限不變、驗證錯誤指出欄位、role 說明不宣稱作者。 |
| `unit/test_conversations_read_message.py` | 查到的一則讀全文（`message_ref`、`part`）：兩個來源分段接起來一字不差（中文、表情符號、換行、段界）、搜尋結果除了編號與提示不變、同編號訊息與文字不同的版本各有編號、歸檔後照樣讀得到（含另存成 `~v` 版本列的、當成沒走的版本搬到 `~branches` 的）、沒走的版本也讀得到，而改過就讀不到、舊對話庫只交出那一則、第 2 段起提醒可能是附件、每一種查不到的情形讀全文也是同一句、不能查的人與無痕得到同樣的拒絕、界線標記中和與結果上限、讀到的舊話不是使用者原意、兩個庫都不寫（舊對話庫唯讀開啟）、矛盾的參數被拒。 |
| `unit/test_conversations_whole_message.py` | 以前的一則連同附件、插話、工具與結果一起讀得到、裡面的字也找得到（每種來源、遮掉的金鑰查不到、別的靈魂與刪掉的找不到、各最多 5 則而且列過的不佔位子、一段對話打不開時別段的照列、時限到了先給找到的、找的途中別人存得進去、節錄不能看起來像另一則、整句沒有時拆開找；網頁只送有變的之後，改過的回覆原本寫的照樣找不到，重開接回來的那一則還找得到），看得到前後幾則（含剪掉的與沒走的版本，前後都沒有的不拿別的話來湊）；沒送到的插話標明、互審的驗證指令與問他的表單分得出來、改過的回覆的原文不給也不找、金鑰先遮（含檔名與欄位名像密碼的）、讀不到要說；對話換給別的靈魂、訊息刪掉之後讀不到（ADR-0277 修訂） |
| `unit/test_conversations_resource_seam.py` | 真 reader 綁定／未綁定、原 identity 與完整參數透傳、只見 SELECT 與普通交易、缺庫空頁與無效資料庫錯誤分開。 |
| `support/conversation_search.py` | 合成樹、真雙庫 fixture、Proxy 閘道與結果斷言、SQL／legacy 查詢觀察；無獨立測試。 |
| `support/session_db.py` | （ADR-0340 E3）`empty_session_db`：`tmp_path` 裡表都建好、沒有資料的對話資料庫。Auto 審查員放行後會查這一輪的專案、讀不到就轉人，會經過審查員放行的測試檔用它，不靠測試先後順序（`test_approval_wording.py`、`test_auto_review_execution_security.py`、`test_hook_wiring_security.py`、`test_ide_human_approval_security.py`、`test_tool_approval_exits.py`）。C4（ADR-0370）起審批卡核准那一刻也讀這一輪的專案、讀不到就作廢，跳卡並核准的測試檔也用它（`test_approval_card_fields_security.py`、`test_approval_stats_recording.py`、`test_evolution_deploy_approval.py`、`test_ext_review_fixes.py`、`test_floor_executor_wiring_security.py`、`test_hard_floor_security.py`、`test_hitl_broker_executor.py`、`test_hook_tool_events_security.py`、`test_isolation_unavailable_fail_closed_security.py`、`test_local_execution_security.py`、`test_local_files_mode_approval.py`、`test_review_awaiting_human_security.py`、`test_review_command_approval_security.py`、`test_tool_info_and_other_paths.py`、`test_unisolated_card_completeness_security.py`，以及 C4 的三個新測試檔）；無獨立測試。 |
| `support/schedule_bridge.py` | （ADR-0230、ADR-0400）`bridge_app`：排程頁的端點接真的 ToukaHeartbeat，帳號、排程檔與對話資料庫都在 `tmp_path`；`share` 讓兩個帳號都是同一個靈魂的主人；無獨立測試 |
| `support/soul_owners.py` | （ADR-0377）`admins_own_souls`：這個測試裡的靈魂，主人全是管理員。測五個寫進全系統設定的工具的其他行為時掛上 |

### 規則與交班分流（ADR-0296）

| 檔案 | 說明 |
|---|---|
| `lint/test_doc_routing_guard.py` | `scripts/applicable_rules.py` 與 Guard #46：glob 語意；路徑對到規則與交班檔；已修改、已暫存、未追蹤、改名都算；資料夾展開；認不出的路徑要讀全部；算不出基準就失敗；主控台是 cp950 也不當；標籤、全文與路徑的各種錯誤；大小上限只提醒；真實 repo 唯讀核對，含規則管到的代表檔案。 |

### Hook（ADR-0292）

以下九個測試檔使用 conftest 沙盒與 tmp_path 的設定檔；hook 一律用假的 runner 或 tmp_path 裡的腳本，不連網路、不讀 data/。

| 檔案 | 說明 |
|---|---|
| `unit/test_hooks_config.py` | 設定模型：預設關閉且範本有效、只收已接線的事件（名稱區分大小寫）、command／http 兩種 handler；拒收其他 hook 類型、`shell`／`if`／`async` 欄位、空指令、逾時超出範圍、非 http(s) 網址、標頭寫 `$VAR`／`${VAR}`、標頭名稱不是 HTTP token、設定 Touka 自己送的四個標頭（`content-type` 等，不分大小寫）、未知的頂層欄位與壞的 matcher、單一事件 handler 過多；matcher 規則照 Claude Code。 |
| `unit/test_hook_paths_security.py` | 指令與參數的路徑界線：外部程式與 `hooks/` 裡的腳本可用；指令必須是存在的檔案的絕對路徑；參數的路徑不在 `hooks/` 就拒絕（`outside_hooks_dir`），專案清單變動不影響 `hooks/` 裡的腳本；指令在代理人寫得到的地方拒絕；`..`、UNC、磁碟機相對路徑拒絕；相對參數從 `hooks/` 讀；`hooks/` 裡的硬連結拒絕；`hooks/` 裡經過連結（含 `hooks/` 本身是連結）拒絕（`linked_path`）；符號連結指進禁區、本身放在禁區、中途經過禁區都拒絕；同一個資料夾的別名靠檔案識別碼擋（設定資料夾的別名，含指進 `hooks/` 的，都拒絕）；讀不到狀態當成無法確認；大小寫照平台規則；禁區包含資料根、state、工作區根、專案根與翻譯後的路徑、MCP 伺服器的可寫資料夾（唯讀的不算），容器裡另加對映路徑；讀不到 MCP 隔離設定檔時不能執行；參數裡用路徑分隔字元串起來的路徑清單逐段檢查，黏在單字母選項或 `@` 後面的路徑、字詞中間 `:`／`@` 後面的絕對路徑（`-javaagent:<路徑>`）也檢查，`file:` 網址拒絕（`file_url`，含字詞中間的）；Windows 上字詞中間只有磁碟代號的路徑（`-javaagent:C:x.jar`）拒絕；參數裡的網址照平台的路徑清單分隔符（Windows 不拆、POSIX 拆開後被拒絕）；字詞中間 `:`／`@` 後面接 `//` 的路徑照路徑檢查（Windows 是 UNC），`:` 前面是網址的 scheme 才略過；經連結或別名（檔案識別碼）指進 `hooks/` 的指令拒絕。 |
| `unit/test_project_root_protected_security.py` | 一般使用者的專案根（ADR-0292 決定 12）：設定資料夾、`config/hooks/`、資料根與它們的上層拒絕；使用者資料夾可用；經連結指到設定資料夾拒絕；本機安裝不做 Touka 目錄偵測，容器裡工作區掛載根本身與 Touka 目錄拒絕；專案檔案工具對靈魂與沒有身分拒絕受保護的專案根、使用者資料夾照常可用、管理員與只有管理員擁有的靈魂不受限（`only_admins_own` 照每位擁有者的角色判斷，有一般使用者共同擁有時不放行）；本機安裝根底下只有使用者自建的第一層資料夾能用；檢查沒做完時說明且不放行；登記受保護的專案根被拒，管理員照舊可以；登記被拒時回原因（`outside_workspace`／`protected_location`／`scan_limit`）；代理人（含 Debugger 與只有管理員擁有的靈魂）的專案根路上有連結時拒絕且不寫入（人類照舊），`has_link` 看得到任何一段的連結。 |
| `unit/test_file_ops_no_follow_security.py` | 代理人的檔案動詞不跟隨連結（ADR-0292 決定 12；`tmp_path` 裡，直接 I/O 與經 `ResourceManager` 兩條路）：檢查之後才把路上一段換成連結時 write、append、新檔、read、str_replace、delete 都拒絕且不碰根外面的檔案，換成連結的根 list、find、grep 拒絕；list 只列連結名稱、find 與 grep 不進入；指回根裡面的連結照常可用；沒有連結時照常讀寫刪；輔助函式對任何一段的連結拒絕，只在開檔那一刻是連結也拒絕；走訪不進入讀不到狀態的資料夾；原子寫入權限 0600；FIFO 不卡住；靈魂保護照舊；find 的比對大致同 `rglob`；find、grep 找到 50 筆就停；`is_link` 認得 symlink 與 junction，沒有 junction 的系統照常判斷；讀不到狀態時交給 `ResourceManager`、走訪前的連結檢查也經它；POSIX 被鎖住時例外帶絕對路徑（權限自癒要用）。 |
| `unit/test_file_edit_safety.py` | 改檔（ADR-0363；真的引擎，專案與個人空間各跑一次，比位元組）：太大的檔拒絕而且原檔不動、讀檔時別的工作照跑、同時讀的數目有上限、先讀再改或刪同一個檔時照順序（讀還在排隊或正在讀都等，不同的檔不等，按停止就不占著）、讀、刪、再寫之後寫的那份還在、刪不掉當場說、緩衝區照檔案大小開、行數算法同 `splitlines`、唯一與全部替換、CRLF／LF／混用／BOM、不是 UTF-8 與二進位檔、被別人或別段對話改過不覆寫、復原、同一則回覆裡同時改、`create_only`、系統資料夾照樣拒寫 |
| `unit/test_file_search.py` | 搜尋（ADR-0363；同上兩個範圍）：規則式與字面、不能安全執行的樣式先拒絕、時間上限、不擋其他請求、取消就停、前後文、資料夾與檔名限制、翻頁不漏不重、輸出不超過給模型的上限 |
| `unit/test_long_running_commands_security.py` ⭐ | 指令可以跑久（ADR-0363 PR 2a）：刪專案、換資料夾、刪對話、帳號與靈魂主人的每種變動、系統還原各停哪些；被拒絕時不停；開行程途中才叫停也跑不起來；時限、同時數、還在跑的結果不淘汰；輸出留頭尾、一行很長、即時輸出合併 |
| `unit/test_command_preview_security.py` ⭐ | 背景指令給畫面看的字（ADR-0363 PR 2b）：先遮金鑰再截短、控制字元切不開金鑰、進度列只看最後一次 |
| `unit/test_command_notices.py` | 背景指令結束的通知（ADR-0365）：登記表只給那個靈魂在那段對話、取一次就沒有、每段對話的上限與丟掉的數量、對話數上限、重置清掉；結束結果怎麼算（誰停的、叫停與重置不算）；SNS、無痕與沒有對話不記；區塊是資料、關不掉自己、偽造不了結束碼；接在 JSON 與文字結果後面 |
| `unit/test_command_notices_security.py` ⭐ | 背景指令做完會通知（ADR-0365；替身行程）：結束碼與遮過金鑰的最後一行、不帶指令；等核准、被拒的也通知；只告訴開指令的那段對話；只接在真的回給模型的工具結果（除錯頁、丟例外不取，畫面事件不帶）；不走插話；自己讀過就不說、別段對話讀的不算；靈魂自己停的不說、從畫面停與整段對話按停止說使用者停的（只算停止真的殺掉的，只中斷或已經自己結束的照樣是失敗）；叫停、重置、正在重置不說；子代理照舊收掉；SNS、無痕與預覽不取 |
| `unit/test_command_result_wait.py` | `get_command_result` 的等待與存放區（ADR-0365）：指令結束、按停止、串流不在了、派子代理的那一輪結束就回；最多等 600 秒（子代理 60 秒）；每個靈魂各自的上限（子代理算派它的）、全系統上限不淘汰還在跑的；被淘汰的只告訴開它的人；結束後放掉輸出 |
| `unit/test_tool_images_security.py` ⭐ | 工具帶回的圖（ADR-0363 PR 3a）：`read` 與 MCP 怎麼收、模型塞的同名參數無效、四家請求的形狀、太多時一次換掉、歷史帶的照片一起算張數、被拒絕時換掉重送、看不到圖的模型、用量估算 |
| `unit/test_effort_choice_security.py` ⭐ | 思考強度（ADR-0363 PR 7）：照真正送出的模型列等級、別人的靈魂看不到、只帶給 Claude |
| `unit/test_project_file_text_security.py` ⭐ | 輸入框的 `@檔案`（ADR-0363 PR 6）：讀得到什麼、看不到專案的人不行、檔案裡的字與網址不算使用者說的 |
| `unit/test_web_fetch_security.py` ⭐ | 抓網頁（ADR-0363 PR 5）：網址寫法、內網與包著內網的位址、只有人打的與搜尋結果算出現過、連到查過的位址、轉址重查、解壓縮上限、次數、網頁不能冒充系統區塊 |
| `unit/test_project_rules_context_security.py` ⭐ | 專案自己的 `AGENTS.md` 自動帶給靈魂（ADR-0363 PR 4）：只有專案主人單獨聊天時帶、連結不跟隨、關不掉自己的區塊、跳得出專案的路徑連讀都不讀、子資料夾只給一次與合計上限、結構化結果仍讀得懂、子代理各算各的（審查員看不到在 `test_auto_review_execution_security.py`） |
| `unit/test_tool_result_clearing.py` ⭐ | 一輪內清掉較早的工具結果（ADR-0368）：什麼時候清、一次清到一半、最近一步與短結果與 `ask_user`、`activate_skill` 不清、清掉後那句話不叫模型重跑、內容太長的認法（四家、圖片前例與 413 不變、OpenAI 429 等待不變）、只再送一次、帶圖時圖也換掉、hook 名稱照舊、子資料夾規則重設、存檔與審查員拿到的不變、每一步都清時小提示帶總數且只存一則、廠商沒回報用量時用估計的整份請求（主動清理看得到歷史、之後還能再自救）、清掉時背景指令通知留著（文字與 JSON 結果、假的 `<command_notices>` 不留、短結果不因通知變成可清、估計不把通知算成清得掉、執行器交出接上的通知、整輪清掉後下一次送出還帶著通知） |
| `proxy/upstream/test_tool_result_clearing_wire.py` ⭐ | ADR-0368 上游請求契約：沒到門檻時四家每一輪送出的內容一字不差、超過時只換較早的結果；Claude 讀到 context window 上限那一輪不執行、不叫模型分段重寫，沒得清就以 `context_too_long` 失敗（子代理也是模型失敗） |
| `proxy/upstream/test_two_replies_in_a_row.py` | ADR-0372 上游請求契約：主線連續兩則回覆時四家都送得出去：Claude、Gemini 合成一則，相容 Chat、Responses 各送一則，文字都在、順序不變 |
| `proxy/upstream/test_auto_continue.py` ⭐ | ADR-0373・寫到輸出上限自動接著寫：最多 3 次、用過工具不歸零；哪些情況與入口不接、檢查的順序；沒人在場扣工具輪；接續失敗時前面的字留著、帳只記一次，忙線與花費上限可以「繼續」；四家寫回的形狀；檢查與 Stop hook 看接起來的全文 |
| `unit/test_busy_wait.py` ⭐ | ADR-0373・廠商忙線：誰能久等、等幾秒、幾次、一輪合計 15 分鐘；只有開始做之前被擋的算忙線；額度用完與 `x-should-retry: false` 只送 1 次；等待中停止、插話、花費到上限；停下後可以「繼續」、hook 收到原本的名稱；計量工具一個情境只送 1 次；倒數事件只送網頁 |
| `proxy/upstream/test_away_permit_spend.py` ⭐ | ADR-0374・離開許可期間的花費與工具輪：在場那一段不扣許可、離開後可以超過每輪上限、花完或算不出來就停；到期、結束、關掉開關、你回來就回到這一輪的上限；指令用不到許可時錢也不放寬；工具跑的時候才開的下一步算數；子代理扣同一張、不能換規則；畫面的上限不小於已花；輪數照許可、中途結束就回到 50 輪 |
| `proxy/upstream/test_turn_spend.py` ⭐ | ADR-0372・一輪的帳：每一步、審查員、互審、整理、子代理各記一次；沒回報用量（含輸入回報 0）的估計只進這本帳；到上限停在下一次送出前、付過錢的工具照跑；群聊共用一本、SNS 只送一句 |
| `unit/test_in_turn_compaction.py` ⭐ | 一輪內摘要整理（ADR-0369）：清完還太滿才叫摘要員（`purpose="compactor"`、路由後的模型）、最近 3 步原樣、只有摘要包成不可信資料而人話與這一輪那則是原文、標記中和與遮金鑰、請求尾端的區塊（字串、多模態、黏在文字後面）接回一次、第二次整理接得下去、只剩上一次摘要時不重做、沒得換不用掉次數、第一次送出就太長時 `pre_tokens` 與分隔線用整份請求的估計、心跳提示保留、SNS 不整理、摘要失敗退回 A4、整理過仍降不下來就不再送並說明（不記用量）、沒回報用量的廠商靠估計、家原文與舊家（歷史資料界線裡）和 `ask_user` 的問題不算人話、還在跑的背景指令接回（剛結束的不列）、工具文字假造不了紀錄段落頭、沒注入摘要員時請求不改、按停止收掉摘要、用量只記一次、被換掉的圖從帳上拿掉、hook 只在該發時發、審查員與防幻覺檢查的輸入不變；全部假模型 |
| `proxy/upstream/test_in_turn_compaction_wire.py` ⭐ | ADR-0369 上游請求契約：四家整理後系統提示在原位、角色交替、呼叫與結果成對、Claude 快取斷點 ≤ 4；Claude 5.5 拿掉保留步驟的思考區塊、4.8 保留；只有清理時 5.5 只留第一步的思考、4.8 全留；沒到門檻不叫摘要員；中途的 system／developer 不會變成使用者說的話、呼叫端自己的工具往來不影響、插話不論各家接在哪裡都留著、同一次取出的多則各算一句；歷史裡的圖四家都算進被換掉的份量 |
| `unit/test_document_text_security.py` ⭐ | `read` 讀 PDF 與 notebook（ADR-0363 PR 3b）：一頁一頁、翻頁、太長先停並說明、壞檔與加密、壞掉的一頁不影響其他頁、卡住或被停掉時行程會結束、同時兩個、奇怪的 notebook 不會弄壞讀取、用格子看過才能接著覆寫 |
| `unit/test_running_commands_security.py` ⭐ | 指令屬於誰與叫停的純邏輯（ADR-0363 PR 2a）：這一輪與這條指令各自的起點、還原期間全部不開、執行緒裡叫停、使用者檔前後比對 |
| `unit/test_command_output_buffer.py` | 指令輸出只留頭尾、不切開字元、記憶體有上限；即時輸出照時間合併（ADR-0363 PR 2a） |
| `unit/test_hook_runners_security.py` | 執行方式：事件內容只從標準輸入、參數不經 shell、子程序環境不含金鑰、結束碼與 stderr、逾時真的結束程式（之後不會再寫檔）、逾時或被取消時在執行緒裡結束程式、超過上限的輸出丟掉、啟動不了算失敗；http 送出事件內容且標頭照字面、不跟隨轉址、非 2xx 算失敗且不讀內容（有壓縮也一樣）、回應讀到上限就停止並關閉連線、慢慢回的伺服器在整次請求的逾時內被切斷、不讀環境裡的憑證與代理設定。 |
| `unit/test_hook_service.py` | 結果解讀照 Claude Code（結束碼 2、JSON 欄位、純文字、壞 JSON、`continue: false` 只在能擋的事件擋下）、只擋不放行（`allow`、`updatedInput` 等不採用並記說明）、matcher、同時執行與去重、停用的不跑、執行紀錄與無痕只留結果、壞檔／讀不到／載入後被刪掉都沿用上一份、解讀或記錄出錯只算那個 hook 失敗、存檔 CAS 與路徑檢查（含停用的 hook）；存檔前讀不到檔案或寫不進去都回存檔錯誤、不寫檔、保留原本的設定；事件內容有落單的 surrogate 時照樣執行。 |
| `unit/test_hook_tool_events_security.py` | 工具失敗、審批與通知四個事件（ADR-0292 決定 16）：事件內容的鍵、比對規則、PermissionRequest 只有 `deny` 生效且 `allow`／`updatedInput` 不放行、hook 失敗不擋、沒有 hook 不組內容、錯誤內容遮憑證與路徑、被拒原因只有固定代碼、各拒絕出口、權限拒絕與參數不對不算工具失敗、卡片送出後才通知、等 hook 時按停止、背景入口的上限與 `skipped` 紀錄、無痕只留結果；內建工具缺必要參數回 `validation_error`、不進工具本體。 |
| `unit/test_secret_text.py` | 憑證樣式：`Bearer`、`sk-`、`key=`、`api_key`、`password`、網址裡的帳密遮掉，其他文字不動。 |
| `unit/test_hook_lifecycle_events_security.py` | 其餘十一個事件（ADR-0292 決定 17）：事件清單、輸出解讀、StopFailure 的類型與路徑、讀不懂的模型回覆、子代理、剪裁、任務、Elicitation、心跳、ConfigChange 的內容 |
| `unit/test_hook_config_change_security.py` | ConfigChange：每個會改狀態的路由都分類（新端點沒分類就紅）；存好才發、失敗不發、回擋下照樣存好、關閉 hooks 成功且不發 |
| `unit/test_hook_wiring_security.py` | 四個事件的接線：UserPromptSubmit 只在真的請求執行（預覽、子代理與只有工具結果的回合不執行）、事件內容不帶模式、擋下帶理由、補充說明是中和過的資料；PreToolUse 擋下不送審不跳卡、政策已拒絕的工具不送 hook、要求確認跳標成 hook 的卡且不送審、無人在場拒絕、YOLO 也要人、`allow` 不放行、matcher；PostToolUse 只在成功後、JSON 與文字結果的附加方式；Stop 在背景、子代理與沒有設定時不讀回覆；hook 服務出錯時請求與工具照常；沒有設定時結果不變；舊工具名稱也比對它對應的新名稱（事件內容帶 `tool_aliases`）；工具 hook 看到的是模型送來的參數（MCP 分支之後補的欄位與換掉的根目錄不會出現）；巢狀太深讀不進來的 JSON 結果照文字結果附加；hook 執行期間停止時不送模型（`PROMPT_STOPPED`）、不執行工具（`stopped_by_user`），擋下優先於停止，沒有 hook 執行（含 hook 全部停用）或沒比到的工具，hook 這關不看停止旗標（Auto 送審時審查那關會看，回 `stopped_by_user`、不跳卡，ADR-0354）；UI 請求在串流開始前登記為等待中、結束或出錯時移除；停止標在這一則請求上，同一對話的下一則請求清掉旗標後仍停著；UserPromptSubmit 與 PreToolUse 都看這次執行開始之後的停止次數，旗標被清掉也停；前景請求清掉殘留旗標之後才記停止起點；開始串流前只看這次執行自己的記號（只剩對話旗標時交給 ReAct 迴圈）；MCP 工具用裸名稱叫時也比對 `server__tool` 與 `mcp__server__tool`；群聊成員各自觸發 Stop、事件內容是這位成員；除錯執行時事件內容的 `agent_id` 是字串。 |
| `unit/test_hooks_router_security.py` | 管理 API：三個端點只給人類管理員（admin 代打、一般使用者、靈魂、Debugger、DispatchAgent、子代理、沒登入與壞的 token 都拒絕且不寫檔）；存檔寫檔並回 revision、作者與時間由伺服器填；舊 revision 回 409 且不動檔；路徑被拒回 422 且不寫檔（含停用的 hook）；不可信的 Origin 拒絕；沒帶 revision、多的欄位、未接線事件、`shell` 欄位、標頭環境變數拒收；執行紀錄新的在前、無痕只留結果；壞檔時給上一份好的設定與壞檔的 revision、帶它存檔可修好；`/v1` 與根路徑都掛上；設定匯出不含 `hooks.json`。 |

### 代理人資料夾不跟隨連結（ADR-0293）

以下測試把 data 根換到 `zone_data_root`（`tmp_path`），連結另一端是測試自己建的假設定，不碰 `data/`；這台 Windows 不能建 symlink 時改建 junction（`support/links.py`）。標 R15 的連結測試只用改之前就有的邊界，在改之前的程式上以 `LINK_FOLLOWED` 失敗。

| 檔案 | 說明 |
|------|------|
| `unit/test_zone_paths.py` | 區內判斷與路徑物件：錨點、`zone_of`／`contains_zone`／`anchor_at`（字面、解析後與檔案身分）、`ZonePath` 的每種誤用都通知觀察者再丟錯、不可信名稱（`child`／`join_rel`）、例外訊息固定、交接登記表、`current_roots`、`ensure_anchor`。 |
| `unit/test_no_follow_zone.py` | 區內的單項原語、走訪、剪枝走訪與刪樹：不進入也不列出連結、遇到代理人資料夾剪掉、刪樹遇到連結只刪本身、不因深度失敗；Linux 補權限改的是核對過的那個資料夾，核對後換進來的連結不跟隨；中途被換掉、跨檔案系統與權限用 seam 模擬。 |
| `unit/test_resource_manager_zone.py` | ResourceManager 的區內方法與產生函式：讀寫、追加、建刪、列與走訪都不跟隨連結，每個案例核對連結另一端沒被動到；`zone_handoff`、改名與刪自訂模型資料夾。 |
| `unit/test_resource_manager_string_zone.py` | 字串方法碰到代理人資料夾：單一路徑丟 `ZonePathRequiredError`（含 `..` 與經連結進去的），錨點本身與 `custom/<id>/config.json` 照常；兩個路徑任一邊在區裡就拒絕；遞迴的列、找、統計剪掉區；刪、打包、解壓整個拒絕。 |
| `unit/test_resource_manager_anchors.py` | ADR-0293 PR 2 的三個錨點（演化工具、文件輸出、sandbox state）：字串方法碰到這三個錨點就拒絕；產生函式（`tool_root`、ST 的幾個）只對不合格名稱給 None、ST 沒設時給 None；`anchor_root`；`zone_text` 是解析後的錨點加字面段落、不解析段落；`zone_rename`／`zone_access` 不跟隨連結；刪除類的深度檢查；`zone_walk` 的深度；`handoff_cwd` 在區外交出判斷用的字串（絕對、以字面消掉 `..`）、在區裡交接，各種連結與不合格段落拒絕。 |
| `unit/test_evolution_links_security.py` | R15：演化的提案、實作與部署在技能資料夾換成連結時不寫入、不讀取另一端（用真的流程）；`mkdir_tool`、`delete_tool_tree`、四個檔案方法與部署讀檔遇到連結回 `skill_changed`，不合格技能名稱回 `invalid_skill_id`；刪整個技能資料夾或 `.venv` 時連結只刪本身；POSIX 的檔案連結：寫、讀與部署讀檔拒絕，刪除只刪連結本身。 |
| `unit/test_sandbox_state_access.py` | ADR-0293 PR 2 P7：ST 的兩個存取函式（`proxy_state_zone`、`proxy_state_owner`）的判斷順序：版面沒設 ST、RM 沒設、兩者解析後不同、名稱不合格；`state_dirs` 經區內方法建資料夾、交出 `zone_text`；MCP 分類基準與 `refuse_deployed` 在兩者不同時當隔離不可用；監看器的 ST 可寫判斷與補權限。 |
| `unit/test_sandbox_state_links_security.py` | R15：ST 裡的連結：`state_dirs` 經連結的 `ST/proxy/agents` 拒絕；刪除靈魂清 proxy 那一層時連結只刪連結、上層是連結就拒絕；開機清 tmp 時連結不跟、其他種類保留、舊垃圾刪掉；ST 的自測在自己的資料夾跑、經交接交給啟動器、跑完刪掉，自測資料夾是連結就拒絕。 |
| `unit/test_soul_name_path_security.py` | 靈魂與代理人的名稱不會被當成路徑，也不能用別名（只差大小寫、8.3 短檔名）指到別人的資料夾：靈魂查詢與名稱快取、vault 與統計路徑、頭像、ToukaMemory 的 legacy／soul 資料夾、靈魂三個端點、自訂模型的新 ID、不能取系統代理人的名稱（ADR-0377）、舊對話統計、同步與切分存檔、`is_owner`、用編輯建立靈魂的權限、檔案工具與專案根目錄的網路路徑與 Docker 的主機路徑（ADR-0303）；Linux 用「存在但不在列表裡」模擬別名；防線讓碰到哨兵網路主機的檔案系統呼叫與沙盒外的寫入都判失敗 |
| `unit/test_identity_safeguards_security.py` | ADR-0304：首裝卡帶記號、系統認領後失效、認領前照常可用、重送時角色不變；使用者只收 access token，寫了使用者 id 的卡不是人類、LDH 不發卡給使用者 id；讀不到使用者清單時拒絕；檔案工具只拿到 session 綁定的專案；還原中刪靈魂（驗密碼之前）、刪除與改名自訂模型（含經 `/v1/models` 刪除、改名途中才開始還原）回 409；`/heartbeat/test`、`GET /`、`/mcp/hub/sync` 不回例外原文 |
| `unit/test_drive_bound.py` | `same_drive` 在解析之前用字面比對目標和根的磁碟或網路分享（`PureWindowsPath` 參數化，Linux CI 也測得到；ADR-0303） |
| `unit/test_skill_snapshot_path_security.py` | 技能名稱與內容快照的代理人名稱不會被當成路徑：技能的讀、寫、刪、打包、安裝、啟用、建立引擎都拒絕路徑與只差大小寫的名稱，目錄列不完整也拒絕，合規名稱照常可用；系統技能不能被更新、安裝覆蓋或刪除（沒載入、內建名稱的資料夾不在也一樣），安裝包不能自稱系統技能、建立引擎只有管理員能建系統技能，載入不受檔案數量影響、單一項讀不到時其餘照列；快照拒絕路徑名稱，以及和代理人清單不逐字相同的名稱；從網址安裝只收 https。寫入都限在沙盒內，紅燈也不會寫出去。 |
| `unit/test_skill_names_security.py` | 技能名稱不能是 Touka 資料根或標記的 9 個名稱（不分大小寫、尾點與空白）與 Windows 保留名稱；相近的名稱照常可用；提案用這些名稱時什麼都不建立。 |
| `unit/test_zone_file_response.py` | `/v1/outputs` 的回應物件：Linux 版持有開好的檔案，送完、出錯、中斷或沒被呼叫都關檔並取消登記；沒有 `/proc` 的系統只在送出期間登記。 |
| `unit/test_outputs_route_links_security.py` | R15：`/v1/outputs` 的 `outputs` 或檔名換成連結時回 404、不送出另一端的內容；標頭、Range、If-Range 和直接送出一樣；不能當一段的檔名回 403。 |
| `unit/test_personal_drive_links_security.py` | 個人空間的檔案動詞（read、write、append、edit、delete、list、find、grep 與目錄重建）在根、中間或最後一段換成連結時都不讀寫、不列出另一端。 |
| `unit/test_terminal_drive_links_security.py` | R15：個人空間換成連結時終端不執行，回固定原因的 `permission_denied`、不帶路徑。 |
| `unit/test_command_output_file.py` | 指令輸出存成檔案的純函式（ADR-0340）：檔名是 UTC 時間加執行編號、子代理代號在後面照時間排序、編號格式不對不組檔名；超過上限保留頭尾、切在字元邊界、註明省略；檔頭與輸出位元組照原樣；指紋是檔案的 sha256；只刪 Touka 檔名裡最舊的；檔頭的指令偽造不了其他行；剛寫的檔名排最舊也不刪；附到結果上：文字結果第一行並說存在誰的個人空間、JSON 結果是第一個鍵後的欄位，成功判定、結束碼與錯誤類別都不變、前 2,000 字看得到。 |
| `unit/test_command_output_save.py` | 指令輸出存進個人空間（ADR-0340）：工具說明與參數；前景存下全部、沒設不寫、檔名不受參數影響、被取消存下已收到的；背景、核准後、被拒不存；`stop_command` 只存一份並附位置；重置中不存；寫不進去不影響結果；刪最舊時不碰別的檔名、資料夾與連結、剛寫的不刪；`commands` 是連結就拒絕；子代理存進派它的靈魂（用真的子代理代號，結果說存在派它的靈魂那裡）、派它的不是靈魂或沒有窄開關不存、個人空間不存在不替它建、刪除中不存、同時存兩個都在；重置等寫到一半的存檔、之後的不寫；第二次取消照樣附位置；存檔途中停止不改結束碼；核准的被停止存下已收到的；停止不會一直等；`save_output` 不是布林時說明沒存；換了事件迴圈照樣排隊；跑很久的指令用結束時間命名、撐過下一次存檔；跑完正在存時那一輪結束只存一份、只附一次。 |
| `unit/test_terminal_agent_stop.py` | 重置與刪除停掉代理人的全部終端指令：行程帶 agent_id 登記、cwd 經 `zone_handoff` 交出；進行中不啟動（`agent_busy`）；`stop_agent_commands` 取消背景與待審批工作並殺掉登記的行程，別的代理人不受影響。spawn 用替身。 |
| `unit/test_agent_reset_links_security.py` | R15：重置時個人空間根是連結就整個失敗、什麼都不動；`outputs`／`missions` 是連結只刪連結本身；`.touka` 是連結時目錄檔那一項失敗；勾選清除時連結在準備清除之前就被擋、稽核記 `drive_linked`。 |
| `unit/test_custom_model_links_security.py` | 刪除與改名自訂模型時 `custom/<id>/drive` 是連結就回 409 `AGENT_DRIVE_LINKED`、什麼都不動也不停指令；一般刪除先停這個模型的指令。 |
| `unit/test_mission_board_links_security.py` | 任務看板不經過連結讀寫（Proxy 工具、ToukaDispatch、任務清單讀取入口 `/v1/ui/sessions/{id}/task-list` 三條路；舊入口 `/v1/ui/mission` 在 ADR-0343 PR 4 拿掉）：個人空間或其中的 `missions/` 換成連結時碰不到看板，`data/missions` 是連結時拒絕（ADR-0325）；鎖檔放在代理人寫不到的 `<data>/temp/locks/missions/`。 |
| `unit/test_review_evidence_links_security.py` | R15：證據檔所在的資料夾換成連結時這一輪以固定原因轉人，證據摘要不列另一端的檔案。 |
| `unit/test_grok_imagine_links_security.py` | 生圖工具的 `outputs` 換成連結時整個不存、回錯誤；連 xAI 的請求用假的 client，不連外（禁令 61）。 |
| `unit/test_manage_backup_links_security.py` | 備份腳本：個人空間與自訂模型備份時不跟隨連結、一次開一個檔案寫進 zip；還原時不跟隨連結寫回；還原只收備份會寫的成員（`SANCTUARY_FOLDERS` 與 data 根的 `*.db`），`temp`、`mcp_servers` 與其他名稱略過並列出，資料夾名稱和代理人資料夾的分流用同一個鍵比對（ADR-0293 PR 2）。 |
| `unit/test_soul_io_zone_security.py` | 靈魂檔的檔名（來自模型）只能是單層，`base/檔名` 也不能在代理人資料夾裡或是它的根（自訂模型的 `drive`）；POSIX 上 `drive/x.tmp` 是連結時不寫到另一端；單層的靈魂檔照常讀寫、備份、還原、刪除（ADR-0293 PR 2）。 |
| `unit/test_diag_personal_drive.py` | 記憶診斷的個人空間大小用區內走訪加總，連結另一端不算；根本身是連結時顯示不可用。只看呼叫者自己的資料，不換成相近的名字（ADR-0361）。 |
| `unit/test_memory_health_zone.py` | `/v1/memory/health` 的個人空間一項：只有 `personal_drive` 是資料夾才算正常。 |
| `unit/test_mcp_vault_jail.py` | 設了 `vault_jail_arg` 的 MCP 伺服器：工具呼叫以固定原因拒絕、不送出（結構化 `permission_denied`）。 |
| `unit/test_isolation_zone_shapes.py` | 隔離層的形狀判斷改呼叫 `zone_of` 後結果不變（逐列寫明以前的結果；只有標明的 Windows 大小寫一列是刻意改的）。 |
| `unit/test_literal_grants_links_security.py` | 授與只用字面位置（ADR-0293 決定 16）：MCP 分類給的程式資料夾、data 根的兩種寫法、懸空連結與鏡像根的判斷、專案根、公開設定檔與 APPDATA 對映；連結只讓判斷更嚴，不會多給。 |
| `unit/test_isolation_writable_roots.py` | Z10：每個接上 runner 的動作與 MCP 種類實際建出 profile，每條可寫規則都在代理人資料夾裡或是錨點本身（兩種 state 位置、四種身分、有無專案、執行器）；`SandboxProfile`／`PathRule` 的建構點以 AST 釘住；執行器掛載、權限自癒白名單與 heartbeat 的資料根名稱對得上錨點。 |
| `unit/test_zone_records.py` | 區例外紀錄的自我測試：宣告的範圍、類別比對、沒宣告的留到測試結束。 |
| `unit/test_zone_tripwire.py` | Z9 絆線的自我測試：產品程式的呼叫者用 `tmp_path` 裡臨時匯入的模組模擬，事件用 `sys.audit` 發；哪些參數算路徑（`open` 的 mode、網路位址不算）、Linux 上沒登記的 `/proc/self/fd` 照記、技能 venv 的 python 當執行檔不記（cwd 與其他錨點照記）、放行清單對得到程式、全量檢查的旗標不傳給子 pytest。 |
| `unit/test_zone_mutations_manifest.py` | 改壞清單 `zone_mutations.json` 沒有漂移：每條的 `old` 片段在目標檔裡剛好出現一次、列出的測試都存在、R1～R14 與 PR 2 的 P1～P10、Q10、Q11、G3、G4、TF 每條至少一項、PR 2 新增的方法都被某一項的 `target` 涵蓋、連結測試與 `tests/support/` 不替換防線模組（靜態掃描：擁有者、名稱與替換函式都經名稱解析，認不出的當不明）、執行器只用標準函式庫、判定讀 junitxml。 |
| `unit/test_link_defense_runtime.py` | 連結測試換掉防線的執行期核對（`support/link_defenses.py`，conftest 在每個測試的 setup、本體、teardown 後核對）：monkeypatch、`unittest.mock`、改函式的 `__code__`／`__defaults__` 與直接指定的各種寫法都記下（核對的對象與狀態是列舉的，看不到的列在 ADR-0293 已知的界線）；沒列名的替換與沒換回的直接改讓測試失敗；session 守的是真的四個防線模組；直譯器自己寫的快取不算直接改、做替換的程式的鍵和路徑寫法無關、範圍裡的檔讀不到時 pytest 照常啟動。 |
| `lint/test_zone_path_guard.py` | Z8 靜態檢查：舊產生函式不再出現（T1）、回傳區內路徑的函式標註 `ZonePath`（T2）、測試不替換產生函式與 data 根（T3）、轉出與錨點存取只在明列的地方（G1）、錨點資料夾名稱只在明列的地方（G2）。 |
| `support/zone_records.py`、`support/zone_tripwire.py`、`support/zone_roots.py`、`support/links.py`、`support/link_defenses.py` | 區例外紀錄（conftest 登記成觀察者，測試結束時有紀錄就失敗）、Z9 絆線（audit hook）、換 data 根（`point_zone_roots`）、建連結、連結測試換掉防線的執行期核對與放行清單；測試共用的輔助程式（自我測試見 `unit/test_zone_records.py`、`unit/test_zone_tripwire.py`、`unit/test_link_defense_runtime.py`）。 |

改壞清單的執行器 `zone_mutations.py` 只用標準函式庫，每個 PR 的驗證步驟手動跑：`python tests/zone_mutations.py --out <結果資料夾>`；`posix_only` 的項目到 Linux 容器跑，`windows_only` 的在 Windows 跑（在另一個平台記成 `skipped_platform`）。

### 模型輸出的外部資源（ADR-0294）

只讀 ToukaChat 的文字檔；元件、沙箱框與消毒的行為由 ToukaChat Vitest 測（`markdownImagePolicy.security.test.ts`、`SafeMarkdown.test.tsx`、`mermaidSandbox.security.test.ts`、`sanitizeMermaidSvg.security.test.ts` 等）。

| 檔案 | 說明 |
|------|------|
| `lint/test_e2e_real_contract.py` | 實際驗證環境（ADR-0295）的不變條件：workflow 不用 secrets、權限唯讀、Action 釘 commit；`tests/e2e/serve_real_backend.py` 在匯入產品程式之前啟用沙盒、不關網路防護、不會被 pytest 或 smoke runner 撿走，並在開始服務前裝好 Windows 連線收尾修正；假 MCP、假模型、hook 接收端三處閒置設定都至少 60 秒，測試用後端不短於 workflow 的時間上限（決定 15）；workflow 在 PR、合進 dev 後、每天跑，只有 PR 會取消，排程測 dev、不用快取、標出測的 commit，斷線警告的資料夾與字串對齊、故意斷線次數和 spec 一致，`run` 不帶 `${{`（決定 17）；兩份都在、份數和 `--shard` 一致、同一個檔不拆開，斷線檢查真的跑一次：只有跑了故意斷線那支的那一份准斷（決定 19）。 |
| `unit/test_e2e_proactor_close_fix.py` | 實際驗證後端的 Windows 連線收尾修正（ADR-0295）：對方重置連線時伺服器等得完、socket 真的關了；正常關閉照舊、其他錯誤不吞、子行程管線不動、沒關的連線照舊要等。用真的 asyncio 類別模擬，Linux 也跑得到；未裝修正時的那條釘住缺陷還在，Python 修好時會變紅。 |
| `unit/test_ask_user_stop.py` | ADR-0308：提問沒等到回答時這一輪結束、不再呼叫模型；空白送出算沒回答；固定文字的內容與容錯 |
| `unit/local_helper/test_local_helper_paths_rules.py` | ADR-0312：小幫手的路徑與檔名規則，每條拒絕規則一個案例 |
| `unit/local_helper/test_local_helper_grants.py` | ADR-0312：哪些資料夾能開放、重疊與掛載根、每次使用重新核對 |
| `unit/local_helper/test_local_helper_operations.py` | ADR-0312：固定動作、核准清單與快照、執行前重驗、紀錄與復原；要了才回圖、怎樣算圖、多大（ADR-0399） |
| `unit/local_helper/test_local_helper_connection.py` | ADR-0312：協議未知欄位拒絕、只連本機、不跟隨轉址 |
| `unit/local_helper/test_local_helper_tray.py` | ADR-0338：系統匣送出的 Tcl 指令、沒變不重設、出錯不往外丟、提示與通知的字與長度、選單不核准任何事（ADR-0353 3c-1 起四項）、核對按鈕指令名稱的樣子 |
| `unit/local_helper/test_local_helper_approval_view.py` | ADR-0312：一次一個核准視窗、冷卻、自動拒絕、畫面文字消毒 |
| `unit/local_helper/test_local_helper_service.py` | ADR-0312：工作分派、按核准才確認、確認成功才動手、取消 |
| `unit/local_helper/test_local_helper_install.py` | ADR-0312：Windows 呼叫的純函式、設定檔、安裝規則；ADR-0329：問 Touka 資料夾、開機自動啟動、app 整個換過去；ADR-0353 PR 7-0：設定檔被占住時不蓋掉配對 |
| `unit/local_helper/test_local_helper_install_versions.py` | ADR-0358：安裝程式放版本資料夾、換指標與啟動檔；每一步中斷（含 Ctrl+C）之後剩下什麼；清理；真的跑一次 `install.py`（只在 Windows） |
| `unit/local_helper/test_local_helper_versions.py` | ADR-0358：清單與指標的嚴格讀法、整個版本資料夾的核對、啟動檔打不開時的訊息、舊啟動檔依賴的東西 |
| `unit/local_helper/test_local_helper_rollback.py` | ADR-0358：換回上一版：重讀指標、重新核對、不能換的情況、寫不進去時照實說、確認框的字 |
| `unit/local_helper/test_local_helper_updater.py` | ADR-0358 B：讀 `release.json`、下載與逐檔核對、大小與截止時間、憑證與主機名稱（本機假伺服器，不連 GitHub） |
| `unit/local_helper/test_local_helper_update_desk.py` | ADR-0358 B：要不要提供更新、什麼時候查、按了才換、換分支、7 天查不到的通知、`update.json` |
| `unit/local_helper/test_local_helper_update_text.py` | ADR-0358 B：更新列、確認框與通知的文字 |
| `unit/local_helper/test_local_helper_update_panel.py` | ADR-0358 B：主視窗的更新列（真 Tk、只在 Windows） |
| `unit/local_helper/test_local_helper_release.py` | ADR-0358 B：`release.json` 指的那一版真的可以發布（`RELEASABLE`、版號、README 同一個 commit）；規則先用小的假 repo 驗證 |
| `unit/local_helper/test_local_helper_rollback_panel.py` | ADR-0358：主視窗的版本列與確認框（真 Tk、只在 Windows） |
| `unit/local_helper/test_local_helper_starter_python.py` | ADR-0353 PR 6b：開放資料夾時放一份 Python：放什麼、斷在中間、被改過、沒開成時只拿掉自己放的 |
| `unit/local_helper/test_local_helper_state_format.py` | ADR-0358：小幫手寫在磁碟上的每一種紀錄，和 `STATE_FORMAT` 一起釘住（寫檔的函式、決定內容的函式、檔名與格式號） |
| `unit/local_helper/test_local_helper_presence.py` | ADR-0312 補註（2026-11-24）：小幫手退到背景，什麼時候顯示、叫出或最小化浮出主視窗，按 × 收起或最小化；ADR-0338：原生對話框開著的標記 |
| `unit/local_helper/test_local_helper_folder_report.py` | ADR-0330：小幫手回報開放名單：內容、壞資料只少那一筆、什麼時候送、修改次數、送失敗不影響輪詢、回報端點；能不能上網的回報與舊 Touka 的 404（ADR-0383） |
| `unit/local_helper/test_local_helper_revoke.py` | ADR-0330 2b：設定頁縮小開放名單：驗章、名稱與路徑都要對上、只會縮小、一次性號碼、主視窗說明 |
| `unit/local_helper/test_local_helper_bootstrap.py` | ADR-0329：一行指令安裝的雜湊清單、README 那一行與 commit 核對、install.ps1 的安全檢查與冷卻期 |
| `unit/local_helper/test_local_helper_real_windows.py` | ADR-0312：只在真 Windows 跑：不覆蓋、連結、隱藏屬性、完整搬移與復原；單一實例鎖與叫出主視窗的命名事件（測試用自己的名稱）、開機收起主視窗、× 收起或最小化、叫出、最小化浮出、結束小幫手；ADR-0338：主視窗和系統匣的接線（左鍵、選單只有兩項、從選單結束先叫出再問、對話框開著只問一次、提示與通知、建不起來時的說明、核准視窗不受影響），真的 `tk systray`（Tk 8.6 安靜地建不起來、Tk 9.0 建得起來）、tkinter 真的取的按鈕名稱過得了核對 |
| `support/unseen_windows.py` | 小幫手測試開的 Tk 視窗桌面上看不到、測完一定關掉：放在螢幕外、透明、工作列沒有按鈕，沒有回應時 Windows 也不另外畫一個；叫到沒換掉的真對話框，測試就失敗，從按鈕叫的也一樣（`unit/local_helper/conftest.py` 替每個測試套上）。電腦忙時 Tcl 一時讀不到自己的檔案，等半秒再開一次，還是開不起來才失敗。`windows_released` 包住每個測試，跑完後由開視窗的那條執行緒回收視窗物件，測試失敗也一樣（留給別的執行緒回收，Tcl 會中止整個 pytest） |
| `unit/local_helper/test_local_helper_unseen_windows.py` | 上一列的測試（真 Tk、只在 Windows）：視窗真的開著但不在任何螢幕上、測試失敗或換掉 `destroy` 也會關掉、真對話框不會卡住、從 callback 叫的也會讓測試失敗；關掉的視窗在測試跑完時就回收 |
| `unit/local_helper/test_local_helper_network.py` | ADR-0383：資料夾能不能上網：名單第 2 版與舊檔、關掉的順序、磁碟滿了與重開後還是關、名單壞掉後重新開放還是關、開出來不比視窗寫的寬 |
| `unit/local_helper/test_local_helper_workspace.py` | ADR-0384：收到整份設定：章、和名單比要做什麼、什麼時候跳視窗、排隊與停收、同意之後回什麼；ADR-0398：請小幫手建資料夾，按同意之前什麼都不寫 |
| `unit/local_helper/test_local_helper_widen.py` | ADR-0384：放寬與打開上網：名單變了就不做、每一步失敗或當機之後還是關的 |
| `unit/local_helper/test_local_helper_workspace_text.py` | ADR-0384：同意視窗寫什麼：現在與之後、Touka 說給誰用、租約、不能開放的原因 |
| `unit/local_helper/test_local_helper_lease_offer.py` | ADR-0398：開放資料夾時順便開租約：什麼時候問、開始前依序看什麼、每一種沒開成怎麼說（不碰 Tk） |
| `unit/local_helper/test_local_helper_workspace_window.py` | ADR-0384：同意視窗與檢查視窗（真 Tk、只在 Windows）：看到最後才按得了、有東西要看就再問一次、做完才放掉位置 |
| `unit/local_helper/test_local_helper_exec_grants.py` | ADR-0353 PR 3b：可以跑程式的資料夾在名單裡：檔案格式、只能在小幫手開、收回整筆拿掉並記住、曾經可以跑程式的位置要先走訪、基準就是看過的清單、新建空資料夾、檔案工具只能看不能改（2026-12-26 修訂） |
| `unit/local_helper/test_local_helper_exec_locations.py` | ADR-0353 PR 3b：可以跑程式的位置規則：使用者與已知資料夾、PATH、工具會自動讀的位置和它們的上層，比實際位置，讀不到就拒絕 |
| `unit/local_helper/test_local_helper_auto_run.py` | ADR-0353 PR 3b、4e：哪些項目算會被你的身分自動執行或載入（git、編輯器與 AI 工具設定、捷徑、和常用指令同名的程式） |
| `unit/local_helper/test_local_helper_git_files.py` | ADR-0353 PR 4e：哪些資料夾 git 會當成倉庫、哪些設定要列給人看、設定指到哪裡（只比字串，不碰磁碟） |
| `unit/local_helper/test_local_helper_executable_scan.py` | ADR-0353 PR 3b、4e：開放前與定期檢查的唯讀走訪：遇到連結、硬連結、讀不到就拒絕，上限、取消、進度、雜湊與背景走訪 |
| `unit/local_helper/test_local_helper_exec_view.py` | ADR-0353 PR 3b、4e：走訪清單、要人看的清單、停用的原因、拒絕原因與使用守則的文字 |
| `unit/local_helper/test_local_helper_lease.py` | ADR-0353 PR 3c-1、3c-2：租約的開始（比對跳框前的狀況）、到期、時鐘撥回、帳號標記、暫停、結束紀錄落盤、看不懂的檔、寫檔競態與給人看的字 |
| `unit/local_helper/test_local_helper_lease_panel.py` | ADR-0353 PR 3c-2：主視窗租約區（真 Tk、只在 Windows）：開租約的確認框、框開著時情況變了、收回 |
| `unit/local_helper/test_local_helper_touka_folder.py` | ADR-0353 PR 4a：Touka 資料夾的權限：看哪些位置、怎樣算太寬、給人貼的指令、什麼時候看與結果留多久、主視窗的說明 |
| `unit/local_helper/test_local_helper_touka_folder_windows.py` | ADR-0353 PR 4a：真的權限表與 Windows PowerShell（只在 Windows、只動暫存資料夾）：貼了指令真的收緊、認不得的識別碼、連結 |
| `unit/local_helper/test_local_helper_cage.py` | ADR-0353 PR 4b：籠子的開放與收回（假的系統呼叫）：每一步當機一次、每次寫檔與系統呼叫失敗一次，重開後名單、紀錄、身分對得上；PR 4c-2 加籠子只能讀的資料夾與要跑的位置 |
| `unit/local_helper/test_local_helper_cage_windows.py` | ADR-0353 PR 4b：真的權限表（只在 Windows、只動暫存資料夾、不建身分）：逐項設定與整理、連結、硬連結、裝成連結的資料夾、README 的還原做法、籠子只能讀的資料夾不會開到上一層 |
| `unit/local_helper/test_local_helper_cage_files.py` | ADR-0353 PR 4e：程式還在跑時用把手看檔案（假的系統呼叫）：連結、不見了、被占住時等多久、開放給別人；給靈魂看時中途換連結、換根目錄都讀不到外面（2026-12-26 修訂） |
| `unit/local_helper/test_local_helper_cage_files_windows.py` | ADR-0353 PR 4e：同上，真的 NTFS（只在 Windows、只動暫存資料夾）：和一般讀法看到的一樣、junction 不走進去、別人占著也讀得到 |
| `unit/local_helper/test_local_helper_cage_watch.py` | ADR-0353 PR 4e：定期檢查：什麼時候看、和看過的比、通知、「看過了」、三次看不完才停用、看的途中名單變了；記不住權限的磁碟；PR 7-0：醒著的時鐘、來來去去的只算一次 |
| `unit/local_helper/test_local_helper_display.py` | ADR-0312：小幫手視窗跟著螢幕縮放的倍數、字型選擇、宣告縮放失敗不影響服務 |
| `unit/test_limits_told_up_front.py` | 工具說明先講清楚限制（電腦上的兩個工具、子代理、讀網頁、任務清單、記憶），寫的數字和名稱要和程式、小幫手、子代理的角色設定一樣 |
| `unit/test_turn_limits.py` | `<approval_context>` 裡這一輪的限制：沒人在場的 Auto 哪些工具會被拒（和真的政策對照）、人離開後會怎樣、審查員不再審、花費上限、沒有隔離環境；只在對得上時出現，不超過字數 |
| `unit/test_project_folder_limits.py` | 專案說明：資料夾不能用時說原因、不說可以讀寫；一般專案的指令不從那裡開始、每一條都要人按；和 `<approval_context>` 不互相矛盾 |
| `unit/test_limits_told_each_turn.py` | 遇到狀況時才說的限制：沒勾的工具、要管理員的、沒有自己的機器人、小幫手版本不合、可以連的 MCP（無痕和別的靈魂的對話不請人連）、沒勾的 MCP、人不在時用不到的 MCP、有心跳在等、還剩幾個工具輪 |
| `unit/test_local_protocol_parity.py` | ADR-0312：小幫手和 Touka 兩份協議相同；怎樣算圖兩邊一致、說給人聽的上限是真的（ADR-0399） |
| `unit/test_local_bridge_folders.py` | ADR-0330：Touka 收下的開放名單：離線、等待、過期、新舊與重開、換配對清掉；版本不符說是哪一邊舊 |
| `unit/test_local_folder_souls_security.py` | ADR-0376：名單檔：沒挑就不能用、讀不懂與讀不到、換人配對、同名靈魂、上限 |
| `unit/test_project_place_security.py` | ADR-0378：專案的資料夾在 Touka 裡、電腦上、沒有或無法確認；在電腦上時誰都拿不到專案根、網頁端點說明原因、靈魂聽到的說法 |
| `unit/test_project_picture_security.py` | ADR-0392：給人看的專案圖片——五種格式與中文、空白檔名、誰看得到、連結與金鑰類檔案不給、大小剛好在上限、SVG 的回應標頭、`since` 沒變才回 204 而且不給看的檔案問不到（時間或大小變了都算變）、每人同時張數、離譜的檔案時間也拿得到圖；給模型與形象的讀圖沒有放寬 |
| `unit/test_project_workspaces_security.py` | ADR-0378：怎麼改專案的資料夾：每一種改動要不要當下驗證、誰能改、舊分頁與等待時被改掉、多一個和改回來會換專案世代、讀不到就不寫、清單與概覽不洩漏 |
| `unit/test_project_elsewhere_security.py` | ADR-0378：專案在電腦上時每個內建工具怎麼辦（分類）、三種模式都拒絕、終端不改到個人空間、看板互審等人確認、子代理只能看而且工具說的原因和提示一樣、寫進個人空間會說明；和 ADR-0377 合起來時先問是誰的、讀不到就拒絕 |
| `unit/test_project_folders_in_use_security.py` | ADR-0378：專案選的電腦資料夾給誰用：對話、專案、清單都要是同一個人的，資料庫忙、還原中或讀錯時不猜，送出前、開跑前、給看輸出前各再查一次；真的資料庫 |
| `unit/test_local_folder_recheck_security.py` | ADR-0378：專案少了電腦資料夾、對話搬走時馬上收回與停掉；查不到的不停、背景再看；誰能把對話搬進去；小幫手收回時專案一起拿掉；每個會改變「誰能用」的寫入都有登記 |
| `unit/test_local_folder_access_security.py` | ADR-0376：靈魂現在能用哪些資料夾：對新鮮的回報、暫停、別的擁有者、中間被拿掉 |
| `unit/test_local_bridge_guard_security.py` | ADR-0376：交給小幫手之前再查一次、收回等人按的、停掉被拿掉的靈魂跑的程式 |
| `unit/test_local_folders_notice.py` | ADR-0376：請求尾端的 `<local_folders>`：只列它能用的（照列工具時問到的那一份）、不放路徑、名稱當資料、每個可以跑程式的都寫能不能上網（ADR-0383 決定 11）、從什麼時候起（ADR-0397） |
| `unit/test_environment_changes_db.py` | ADR-0397：設定變動的兩張表：只收固定的值與完整的指紋、號碼不重用、太舊與太多的刪掉、缺欄位時換新的、刪對話與忘掉靈魂或帳號、有這兩張表的備份舊版也能還原 |
| `unit/test_environment_record.py` | ADR-0397：什麼算變了：第一次看到、重開、名單不完整、沒連上、租約的五種狀態、換配對；誰改的、什麼時候、要告訴誰；兩個同時比只有一筆；寫不進去下次補 |
| `unit/test_environment_note.py` | ADR-0397：設定改過怎麼寫給靈魂看：每一版的每一句逐字釘住、時間與誰改的、怎麼合成幾項、名稱裡有引號或假標記、壞掉的參數、查舊對話看到的 |
| `unit/test_environment_notice.py` | ADR-0397：對這個靈魂說到哪裡（切分支、換靈魂、沒寫出字的回覆、壞掉的存檔）、`(since …)` 什麼時候寫、讀不懂的一筆、VS Code 那條路、存好設定就看一眼 |
| `unit/test_environment_changes_security.py` | ADR-0397：不該聽的都不附、也沒有固定說明那一句（無痕、群聊、社群、子代理、預覽、自訂模型、別人的對話）；別人的電腦、別的靈魂、多了主人、沒有記主人的對話綁的專案；名稱與假標記是資料、換家之後的內文與摘要沒有名稱；表裡寫開著不會打開任何東西 |
| `unit/test_local_bridge_runs.py` | ADR-0353 PR 7a：Touka 收下的租約與程式：離線、等待、過期、新舊、換配對清掉；指令先遮再收 |
| `unit/local_helper/test_local_helper_signing.py` | ADR-0317：小幫手驗章、配對碼拆出鑰匙，和 Touka 用同一組固定測資 |
| `unit/local_helper/test_local_helper_floors.py` | ADR-0317：小幫手的底線，每條一個剛好在線上、一個剛好超過；一小時總量與 7 天比對 |
| `unit/local_helper/test_local_helper_mode_settings.py` | ADR-0317：鑰匙、開關、重新計算三個小檔，讀不懂與存不進去都往安全的那邊算 |
| `unit/local_helper/test_local_helper_mode_decisions.py` | ADR-0317：章、號碼、指紋都對又在底線內才不跳視窗；冒充與重送改跳視窗，碰到底線人還按得了核准 |
| `unit/local_helper/test_local_helper_open_request.py` | ADR-0320：開放請求驗章、能不能開放都跳視窗、人決定前不回報、不理會撤回與 Touka 給的時間、停收與現在恢復 |
| `unit/local_helper/test_local_helper_run_jobs.py` | ADR-0353 PR 4c-1：跑程式的工作照順序核對，對了才開始；要人按的放進核准視窗 |
| `unit/local_helper/test_local_run_both_sides_security.py` | ADR-0353 PR 6a：Touka 和小幫手兩邊的真程式接起來跑一次（只有「開程式」是假的，不開連接埠） |
| `unit/local_helper/test_local_helper_run_signing.py` | ADR-0353 PR 4c-1：跑程式的章與固定測資；搬移檔案的章、網頁按的卡片都不能拿來跑程式 |
| `unit/local_helper/test_local_helper_cage_boot.py` | ADR-0353 PR 4c-1：靈魂寫的指令與輸入內容哪些收、哪些不收（一行、長度、看不見的字元、名稱與 `%`），啟動的那一行，與 Python 的補丁先載入完 ctypes 才換東西 |
| `unit/local_helper/test_local_helper_run_recheck.py` | ADR-0353 PR 6b：小幫手自己再核一次：看不懂的、YOLO 而人不在的改成要人按；程式不在或是連結就不跑；原因只有固定的句子 |
| `unit/local_helper/test_local_helper_run_until.py` | ADR-0353 PR 4c-1、4d：「可以跑到什麼時候」：租約、Touka 的消息、Touka 資料夾各寫一格，不會互相蓋掉；很短的暫停也看得出來 |
| `unit/local_helper/test_local_helper_acl.py` | ADR-0353 PR 4c-2：權限表與識別碼的位元組怎麼拆、怎麼組 |
| `unit/local_helper/test_local_helper_cage_boot_windows.py` | ADR-0353 PR 4c-2：啟動的那一行在真的 cmd 上：指令一字不差、和直接交給一個 cmd 同一個意思，位置不對不跑、特殊名稱、UTF-8、輸入內容、同名的程式，與 Python 的補丁（只在 Windows、不用籠子） |
| `unit/local_helper/test_local_command_windows.py` | ADR-0353 PR 5：看得懂的指令在真的 cmd 上開的就是那個程式、收到的就是那些參數（用小幫手啟動的那一行，不在籠子裡） |
| `unit/local_helper/test_local_helper_cage_launch.py` | ADR-0353 PR 4c-2：在籠子裡開程式的順序與核對、桌面與 WinSta0 的進出、環境變數、能上網與不能上網各給哪些能力（假的系統呼叫） |
| `unit/local_helper/test_local_helper_cage_launch_windows.py` | ADR-0353 PR 4c-2：開程式用的系統呼叫裡不留痕跡的那些（只在 Windows） |
| `unit/local_helper/test_local_helper_cage_sweep.py` | ADR-0353 PR 4c-2：找籠子還活著的程式、說得準乾不乾淨（假的系統呼叫） |
| `unit/local_helper/test_local_helper_cage_sweep_windows.py` | ADR-0353 PR 4c-2：列程序、看具名物件資料夾、只結束測試自己開的子程序（只在 Windows） |
| `unit/local_helper/test_local_helper_run_records.py` | ADR-0353 PR 4c-2：還沒收乾淨的籠子與跑過什麼，先落盤才跑 |
| `unit/local_helper/test_local_helper_run_report.py` | ADR-0353 PR 7a：小幫手把租約與程式的樣子告訴 Touka：什麼時候送、舊的 Touka 沒有入口、換配對 |
| `unit/local_helper/test_local_helper_runs.py` | ADR-0353 PR 4c-2：靈魂的程式怎麼開始、停止、收乾淨；別人卡住或出錯時照樣停得掉（程式與 Job 都是假的） |
| `unit/local_helper/test_local_helper_run_text.py` | ADR-0353 PR 4d：靈魂寫的字怎麼給人看：容易看錯的塗底色或寫成編號，小幫手的記號假造不了，原文一個字不多不少 |
| `unit/local_helper/test_local_helper_programs_panel.py` | ADR-0353 PR 4d：主視窗的「正在跑的程式」（真 Tk、只在 Windows）：一列從頭到尾只給同一個程式，停的是畫面上那一個 |
| `unit/local_helper/test_local_helper_run_window.py` | ADR-0353 PR 4d：要人按的指令的視窗（真 Tk、只在 Windows）：每一格看到最後才按得了，鍵盤與連點滑鼠按不到，螢幕再小按鈕都在 |
| `unit/test_local_bridge_signing.py` | ADR-0317：Touka 蓋章、配對碼、誰決定的判斷，固定測資和小幫手相同 |
| `unit/test_local_bridge_log.py` | 小幫手連線的日誌：連上、斷線、換版本、被拒、租約各記一次；有限次、不寫對方給的怪字 |
| `unit/test_local_bridge_lease.py` | 協議第 5 版：小幫手回報的租約只供參考、過時就當沒有、Touka 只能要求結束且綁編號 |
| `unit/test_local_lease_signal.py` | 送給小幫手的帳號標記（ADR-0353 PR 3c-2）：用真的 AuthService 看哪些動作會讓它改變；讀不到、正在還原只算不知道；只准 poll 用 |
| `unit/test_local_bridge_host.py` | 協議第 5 版：打招呼只回應本機的 Host（擋網頁的 DNS 重新綁定） |
| `unit/test_tool_previews.py` | ADR-0317：核准前的預覽：誰會被預覽、預覽失敗不跳卡、卡片放得下才有確認值、核准之後誰算決定的人 |
| `unit/test_local_files_mode_approval.py` | ADR-0317：走真的工具執行器：卡片帶清單、三種模式各是誰決定、預覽失敗擋在卡片前、模型寫不進誰決定的、章驗得過 |
| `lint/test_touka_local_agreed_lease.py` | ADR-0398：順便開的租約一定是人看完、按了同意才開；視窗畫的和要開的是同一份；每一步各有改壞的案例 |
| `lint/test_touka_local_boundary.py` | ADR-0312：小幫手能用的模組是允許清單，沒有執行程式與開網路入口的管道；ADR-0338：只有 `tray.py` 能叫 `tk systray`／`tk sysnotify` 的窄口、核對函式只准定義一次、禁止改函式名稱與 Tcl 變數、Tk 會轉給 Tcl 的方法、主視窗的原生對話框都有標記且只准直接寫法 |
| `lint/test_touka_local_win32_allowlist.py` | ADR-0353 PR 3b：小幫手 `winapi.py` 只能叫白名單上的 Win32 函式與 DLL，也不能用名稱取函式 |
| `integration/test_dev_channel_router.py` | ADR-0335 PR 1b：開發者通道的入口：管理員入口只給人類管理員（代打、靈魂、一般使用者都不行）、CSRF、只有開啟者能產生憑證、換開啟者或作廢後舊憑證 401、開關關著 404、憑證不是身分、回報分頁與狀態只往前、公告的拒收條件（含看不見的字元）、存檔拒收對錯誤碼、查工作在事件迴圈上跑、只有開發者閘讀憑證標頭；PR 2：歷史入口只給人類管理員、不快取、不建檔、開關關著也看得到、壞檔標示與改名後的份數 |
| `integration/test_local_bridge_router.py` | ADR-0312：配對只給人類管理員、權杖不等於身分、工作經端點來回；只有要了圖的那一件可以比較大（ADR-0399） |
| `integration/test_local_workspace_router_security.py` | ADR-0384：送一整份工作區設定的端點：只有配對的人本人、要當下驗證、每一格都要說、太舊的小幫手收不到、不認得的回報是不確定 |
| `integration/test_local_workspace_progress_security.py` | ADR-0384：新增、放寬工作區：什麼時候才算做好、結論只定一次、一次一件、勾的靈魂什麼時候才算數、等的時候變了就不存 |
| `integration/test_local_folder_souls_router.py` | ADR-0376：給與拿掉靈魂的端點：只有配對的人本人、給要本人驗證、拿掉時停程式、刪除靈魂一起拿掉 |
| `integration/test_environment_record_endpoints.py` | ADR-0397：從端點走完整條路：在 Touka 縮小、給與收回、結束租約、換配對，和小幫手的回報；記不下來時照常成功；重置、刪靈魂、刪帳號、還原之後；哪些檔案碰得到這兩張表 |
| `integration/test_environment_pipeline.py` | ADR-0397：從聊天端點走完整條路，比模型真的收到的：沒有變動時一字不差、說過的留在歷史裡而且前面都不動、快取斷點、資料庫壞掉或太慢照常回覆、重新產生、心跳、家的內容帶進別的對話 |
| `ToukaChat/src/components/chat/__tests__/EnvironmentNotice.test.tsx` | ADR-0397 的灰字：收合、點開一項一行、每一種變動的中英文、時間的三種寫法、壞掉的參數只少那一項、名稱當純文字、種類與值和後端一樣 |
| `ToukaChat/e2e-real/settings-changed.spec.ts` | 實際驗證（ADR-0397）：在設定頁關掉上網、小幫手又打開，下一句靈魂就聽到什麼時候、誰改的，之後留在歷史裡不重說；灰字點得開，重新整理還在；手機寬度不能橫向捲動 |
| `integration/test_local_run_confirm_security.py` | ADR-0353 PR 6a：確認的端點：小幫手自己的程式核對得過回覆的章、舊的搬移刪除照舊、號碼不齊拒絕 |
| `integration/test_local_bridge_channel_security.py` | 協議第 5 版：先打招呼確認是 Touka、poll 回覆原文蓋章、配對換了或沒鑰匙、租約只能看與要求結束；連線日誌不含秘密與帳號名稱 |
| `unit/test_local_files_tool.py` | ADR-0312：誰拿得到本機檔案工具、結果怎麼交給模型（圖不進文字、看不到時說原因，ADR-0399）、參數合約、內建風險分類只在設定檔成功載入時生效 |
| `unit/test_dev_channel_store.py` | ADR-0335：開發者通道的存檔：開關關著不建任何東西、上限與拒收、壞檔改名與編號接續、遮罩（含沒貼完整的私鑰；掃不完就整段不給）、公告只給指定的靈魂、開關檔讀檔出錯（給閘的是讀不到）與內容壞掉（當成關）分開 |
| `unit/test_dev_channel_gate.py` | ADR-0335：誰能用開發者通道，每個條件逐一拿掉；子代理換成派它的靈魂；標頭不算身分 |
| `unit/test_dev_channel_tool.py` | ADR-0335：工具列不列、硬叫被拒、回報附這段對話的失敗、子代理只能回報、三種模式的核准、公告是資料 |
| `unit/test_dev_channel_failures.py` | ADR-0335：最近工具失敗：哪些算失敗（和執行器同一條規則）、以對話分開、排除無痕群聊 SNS、出錯不影響對話 |
| `unit/test_dev_channel_admin_store.py` | ADR-0335 PR 1b：開關、憑證、標狀態、發公告的存檔：只有開啟者能產生憑證、換開啟者作廢、狀態只往前、公告存量上限、開關關著不建檔、開發者寫入在鎖裡再確認開關與憑證、等鎖逾時與存不了；PR 2：歷史舊到新、不帶看過紀錄、讀不到或格式不對要標示、每次壞掉只記一次 log、算改名留著的壞檔 |
| `unit/test_active_work.py` | ADR-0335 PR 1b：查有沒有工作在跑：八類各自從登記表算（串流含還沒開始串流的請求）、合計是總和、還原中算維護作業；各登記表新加的計數 |
| `unit/test_after_update_check.py` | ADR-0344（2026-12-30 修訂）：更新 Docker 後的檢查腳本（不碰 Docker、網路與瀏覽器）：任何一項不花錢的檢查不對就不花錢、同一版只送一次且失敗也不重來、沒送出就停的可以再跑、密碼不進輸出、只讀不寫、不會被任何自動測試帶起來 |
| `unit/test_dev_channel_cli.py` | ADR-0335 PR 1b：命令列小工具（換掉 opener、不開網路）：repo 裡的憑證檔拒絕、只連本機不走代理不跟隨轉址、等待時連不上安靜重試、各種停止狀態的結束碼、印出前把看不見的字元（含 Unicode tag、變體選擇符）改成跳脫、不印憑證、回應上限大於最大一頁、只用標準函式庫、常數和伺服器一致 |
| `unit/test_dev_channel_visible_text_sync.py` | ADR-0335 PR 2：設定頁的看不見字元規則（讀前端原始碼）和後端類別、命令列小工具的變體選擇符、公告保留的空白一致 |
| `unit/test_dev_channel_notice.py` | ADR-0335：公告提醒只在有沒看的公告時附一行、子代理不附、是請求尾端區塊、快取斷點在它之前 |
| `unit/test_artifact_checks.py` | ADR-0339：成品預覽結果的請求欄位逐筆驗證（多的欄位、未知種類或狀態只丟那一筆）、上限與 code point 截斷、單獨代理字元、偽造的區塊標籤與換行留在一個引號欄位裡；和工具紀錄同一套清理（零寬字元拆開的 tag、Unicode tag 字元、工具紀錄標記、截斷處的金鑰）；MonitorLayer／HookLayer 在 ContextLayer 之前、快取斷點在區塊之前；只在網頁那條路而且不是群聊時附、不送給廠商；兩種協定端到端都附在最後一則 user 尾端，存下的對話與 Auto 審查員看的使用者原意都沒有 |
| `unit/test_local_files_turn_cancel.py` | ADR-0312：走真的工具迴圈，按停止時小幫手上的工作跟著取消，其他工具不受影響 |
| `unit/test_local_bridge_pairing.py` | ADR-0312：配對只存雜湊、換新與解除、檔案壞掉算沒配對 |
| `unit/test_local_bridge_service.py` | ADR-0312：小幫手的工作佇列：來回、上限、逾時、兩段確認、取消、換配對、輪詢取代 |
| `unit/test_subagent_project_access.py` | ADR-0309：子代理看得到對話綁定的專案、照模式寫入；只能看的子代理在任何模式都不能改檔案；沒綁專案的對話（沒綁、佔位值、路徑解析不到、沒有對話）子代理一律只能看、提示與派工說明寫明，綁了專案、能寫的子代理提示提醒個人空間看不到（2026-12-02 修訂）；綁了專案的子代理寫個人空間、舊對話庫被擋（五個寫入動詞、舊 `vault_tools`、沒有 ctx 的直接呼叫），工具清單寫入只列專案，讀與寫專案照常，四種投影，對照組是一般代理人寫得進去（2026-12-03 再修訂）；真的走派工、工具清單與權限判定，只有模型是假的 |
| `unit/test_subagent_project_commands_security.py` | ADR-0333：子代理在專用空間的專案裡跑指令的窄開關（每個條件逐一拿掉）、只認派它的那一輪自己的串流編號、能跑指令的一律同步派出、政策兩道關卡的拒絕原因（含取結果與停指令）、沒有專用空間專案時一律拒、不走舊審批通道、審查員照送而且記在靈魂身上、那一輪結束後收指令也不再開、做完也收、子代理不建個人空間；真的走派工與工具清單，只有模型是假的；過了政策、輪到審查時那一輪已停止：不問模型、不跑，建議交回派它的主代理（ADR-0354） |
| `lint/test_patrol_notify_workflow.py` | 每月巡查的通知流程：只能手動觸發、參數是固定選項、只有開 issue 的權限、只從 main 跑；有事不重複開、沒事開完就關 |
| `lint/test_dep_audit_workflow.py` | 每日依賴檢查的 workflow（ADR-0299）：掃描只能讀、只有回報能寫 issue 且只從 main 跑、action 釘 commit SHA、輸入不直接進 shell |
| `lint/test_chat_dev_terminal_security.py` | `npm run dev` 只啟動 `next dev`、不啟動其他伺服器；`terminal_server.mjs` 不存在；`src/` 沒有程式開 socket 伺服器或 pty；socket.io、engine.io 這組套件不在 `package.json` 與 lock 裡 |
| `lint/test_chat_markdown_render_security.py` | `src/` 裡只有 `SafeMarkdown.tsx` 能匯入 `react-markdown`（`from`、`import()`、`require()` 都算）、它不收 rehype 外掛；`package.json` 與 `src/` 沒有 `rehype-raw`；產品程式不匯入 `mermaid`（型別除外），mermaid 執行檔只由沙箱框的模組載入；直接塞 HTML 只有流程圖一處，而且經 `sanitizeMermaidSvg` |

### 心跳、SNS 與對話歸屬（ADR-0276）

以下五個新安全檔的所有資料都在 conftest 沙盒，使用真 SQLite／SessionService 與合成身分，provider 與平台傳輸為替身。

| 檔案 | 說明 |
|---|---|
| `unit/test_session_scope_storage_security.py` | append/upsert/CAS 交易內歸屬閘、匿名／外靈魂拒寫、UI 兩側授權與空草稿／非空換綁、家欄忽略、set_home 原子性、壞家／多家／退休家不定位或注入、保留 ID、競爭建立與損壞樹。 |
| `unit/test_session_scope_provenance_security.py` | 受管 INSERT=1、舊 schema migration=0 且冪等、換綁降級與不提升、偽造 marker／未來時間無效、公開投影隱藏及 revision、同靈魂／set_home 保留。 |
| `unit/test_heartbeat_session_scope_security.py` | 喚醒與排程執行的歸屬、independent 欄位 presence、每靈魂預設、保留 ID／家 ID 碰撞、retrigger、HTTP 403 固定碼、模型前與最後保存重驗（ADR-0323 起一個脈衝只存一次）、背景失敗不追加或剪裁；忙時略過而別人的無痕不算忙、SNS 寫進家之後長回合照樣存得進去、「上次未完成」等重跑真的開始才拿掉（ADR-0372）。 |
| `unit/test_sns_session_scope_security.py` | 每靈魂頻道與座標編碼、同擁有者 retarget、寫到別人的靈魂時由機器人自己的靈魂回答（2026-12-25 刻意改變，原本整則拒絕）、群聊不存單靈魂、壞家不 fallback、送出前重驗歸屬（改歸別的靈魂或串流期間被刪掉都不送、不重建，ADR-0322 PR 2a）、真 Monitor 下目標靈魂與 session 固定、pipeline 不帶身分。 |
| `unit/test_session_scope_dispatch_security.py` | 人類串流准入與 marker、非人類／execution mismatch／無新靈魂權／舊 revision 拒絕、生成失敗／no_text／再換靈魂不恢復標記、舊 dispatcher、兩種工具競態與刪除不重建、剪裁前閘；無痕不能指到別人的對話（ADR-0372）；別人的對話在入口就拒絕，跳過入口時後面那幾道仍各自會擋（ADR-0377）。 |
| `unit/test_sns_address_rules.py` | 大審查第 6 批（ADR-0327）：外人訊息裡什麼算點名（信箱、網址、`<@編號>`、`@everyone`、不在白名單的不算；同一個靈魂只算第一次，其他的 `@` 換成全形）、找名字前拿掉信箱與網址、名字的前後邊界、寫壞的註冊表誰都沒叫到、很長的輸入不會變慢 |
| `unit/test_sns_turns.py` | 第 6 批：真 SQLite 下由誰回答、存進哪裡，認不出來時由自己的靈魂回答；全新頻道同時來五則都有回覆而且問答成對；哪些要等、哪些不用等；等的時候機器人停用、換主人或靈魂不見就拒絕；取消、失敗、等太久都不會卡住後面的；一個人連發時別人只等一則，自己等太久的不接；一台機器人同時最多回四則：滿了照順序等、不丟，重新載入後共用同一份，做完、失敗、取消都還名額，等對話的不佔名額，拿到名額時再查一次；Telegram 等再久都照順序；排隊中的算工作、正在送的只算一則；指令記號從收到時起算；接真的 Telegram 套件（假的伺服器，不連網）：一個人連發時別人一樣只等一則，十個聊天室同時來時一次回四則，存設定時正在寫的送得到、排隊的會被告知 |
| `unit/test_sns_bot_loops_security.py` ⭐ | 第 6 批：兩台、三台機器人互相提到只回人那一次；長回覆與錯誤句都不會叫醒別的機器人；Discord 自動貼文不回；Telegram 的匿名管理員與頻道身分照樣回，自動轉進討論群的頻道貼文不回 |
| `unit/test_sns_split.py` | 第 6 批：太長的切在換行、空白或硬切，表情不會切成兩半，最多 10 段、省略時寫明，隨機文字不掉字；兩種寫法是不是同一個靈魂 |
| `unit/test_sns_own_bot_security.py` ⭐ | 第 6 批：靈魂只從自己的機器人發訊息、別人的一次都沒用到；自己的有好幾台時一段都沒送出才換下一台；送到一半機器人改給別人時剩下的不送；太長被省略時會說；沒有身分、參數不對、送一半各回哪一種錯誤；金鑰不進紀錄與結果 |
| `unit/test_sns_delivery.py` | 第 6 批：長回覆照順序到；只到一部分或後面省略都不算成功；存設定時正在寫的 Telegram 回覆照樣送完；Telegram 要求等一下時等一次；兩則長訊息不穿插 |
| `unit/test_sns_bot_start.py` | 第 6 批：金鑰開頭相同的都啟動、整把相同的第二台不啟動並寫明；幾乎同時存兩次設定時只啟動一次、不誤報；寫壞的一筆或一個平台不影響其他；連不上會再試（間隔換成 0，不真的等），設定錯的不再試；等著再試或卡在啟動時停得下來 |
| `support/session_scope.py` | 沙盒 DB、合成靈魂與人類擁有關係、原列比對；不替換儲存實作、不含獨立測試。 |

既有回歸檔的調整原因如下，未減少安全斷言：

| 檔案 | 調整原因 |
|---|---|
| `integration/test_heartbeat_retrigger.py` | 改提供 strict snapshot 與完整家欄，讓真正執行歸屬閘驗證外靈魂拒絕；原人類授權與 Auto 斷言保留；對話綁了別人的專案 403、「上次沒做完」那一筆留著（ADR-0377）。 |
| `unit/test_dispatcher_resumable.py` | 擁有者競態改在真沙盒 DB 變更，驗證交易內准入會看到新列，不能只替換舊讀取入口；串流開始前已停止的請求回 `PROMPT_STOPPED`、不建串流、不送模型（含無痕，ADR-0292）。 |
| `unit/test_heartbeat_awaken_hardening_security.py` | 初始提示 append 替身明確回保存成功，避免新失敗檢查提前中斷消毒案例；合成憑證常數更名。 |
| `unit/test_heartbeat_modes_security.py` | 脈衝讀取替身提供 execution snapshot 與 revision，維持模式／工具政策測試的範圍。 |
| `unit/test_session_binding_security.py` | 退休 SNS 列只由沙盒 SQL 模擬舊資料；正常 SNS 改用受管每靈魂頻道並驗保存回覆。 |
| `unit/test_session_owner_attribution.py` | 既有代理對話 seed／update 明帶相同 agent identity，驗 owner 不被後寫者改動，不再藉匿名寫入建立測試前提。 |
| `unit/test_session_persistence_ordering.py` | 家對話經 set_home 建立，剪裁用綁定靈魂，保留 stale revision、公開 null 與 rich-save 競態斷言。 |
| `unit/test_sns_channel_history.py` | **ADR-0319 PR 4・SNS 頻道歷史**：最近 24 小時、最多 10 則、token 上限留最新的；沒有時間與 system 的節點不帶；從外人那則開始、相鄰外人訊息合併、沒回覆的註明在界線裡；助理只帶簡短工具紀錄，不帶改過的回覆原本寫的；出錯與沒有完整送到的記號（ADR-0322）；界線、中和與每則標時間；主線只在 SNS 獨立頻道加、放在這一輪前面、家模式不重複 |
| `unit/test_sns_gateway.py` | 替身提供正式靈魂與同擁有者關係、嚴格家快照及成功 append，頻道 ID 期望改為每靈魂完整座標雜湊；被 UserPromptSubmit hook 擋下的外人訊息不寫進對話、不回覆也不往外丟錯（家對話與獨立對話）、其他錯誤照舊寫、外人訊息寫好才讀回覆（寫不進去就不讀）、家對話模式在 pipeline 之後才寫（家對話不重複）（ADR-0292）。 |

其餘受快照／條件提交影響的回歸檔，測試數量不變，逐檔分類如下：

| 檔案 | 分類與原因 |
|---|---|
| `unit/test_guard_native_tool_contracts.py` | setup：測試不改；基準只分類 `system.py` 的兩個保存 helper 與 MCP 啟用的可信 identity 讀取，負向變異仍須被攔。 |
| `unit/test_heartbeat_tool_schema_pinned.py` | setup：execution snapshot 替身，保留心跳工具 schema 與模式斷言。 |
| `unit/test_interjection_notes.py` | setup：心跳與家訊息改攔快照，保留插話文字及回合數斷言。 |
| `unit/test_activate_skill.py` | setup：提供 persistence snapshot／成功條件提交；檢查既有及新技能、去重、RBAC，另核對 revision 與 identity。真的對話資料庫（ADR-0389）：當輪就有說明、位置與清單，一則回覆開三個、八個與同一個兩次，只有版本不合才重試、每次重查綁定，太長時截斷寫明，MCP 工具還沒列出時才說下一輪，系統技能照舊下一輪，子代理不動到父代理的記錄；當輪開的技能，位置馬上記下、連開兩個都在（後開的說明很長也一樣）、說明太長叫它回去讀時也記、`nowhere` 不記（ADR-0394） |
| `unit/test_soul_target_ownership_security.py` | intended change：SNS 閘道以可信靈魂身分存檔、固定新頻道 session；pipeline 仍不帶身分，保留人設、家訊息與回覆斷言。 |
| `unit/test_advertised_tool_list_security.py` | setup：脈衝改攔 execution snapshot，每次重建工具清單的斷言不變。 |
| `unit/test_sec_batch_alpha.py` | setup：並發追加改用真沙盒 SQLite；十次都成功，整棵樹及目前分支都含十筆、不丟任何內容。 |
| `unit/test_home_message_outbound_security.py` | setup：家快照提供同一棵樹，所有外送欄位、name、人格順序斷言保留。 |
| `integration/test_background_pulse.py` | setup：提供有效對話樹、execution snapshot 與成功條件提交；保留派發／保存斷言，另驗 nudge 後角色交替。 |
| `unit/test_unauthenticated_chat_security.py` | intended change：SNS 仍不需 HTTP 憑證，但 adapter 須綁靈魂，閘道固定新頻道 session；pipeline 仍不帶身分、技能為零。HTTP 未登入拒絕不變。 |
| `unit/test_continuity_not_persisted.py` | setup：改攔快照與條件提交，仍驗 continuity 不入庫、nudge 與區塊共用時間。 |
| `unit/test_auth_mode_authority_security.py` | intended change：DebugAgent 跨靈魂保存回 typed scope failure、不建列，其他角色及模式斷言不變。 |
| `unit/test_memory_sources.py` | setup：觸發節點從 execution snapshot／條件提交觀察，保留先存 nudge 再記來源的斷言。 |
| `unit/test_no_sampling_on_wire.py` | setup：心跳改攔 execution snapshot，三家實際送出內容仍不得帶取樣參數。 |
| `unit/test_user_intent_presence_security.py` | setup：retrigger 提供 execution snapshot，仍驗無人在場及最後一則人類原意。 |
| `unit/test_group_soul_only.py` | setup：提供合成靈魂護照與實際身分物件，保留 SNS 別名僅到靈魂的斷言。 |
| `unit/test_model_name_case_lookup.py` | setup：心跳改攔 execution snapshot，仍核對覆寫／主要模型與聊天共用查表。 |
| `unit/test_n12_sql_fix.py` | setup：改檢查查詢所在的 `read_home_snapshot`，固定 `IN (?, ?)` 與禁止動態拼 SQL 的斷言保留。 |

### 認證與安全

| 檔案 | 說明 |
|------|------|
| `test_auth_service.py` | AuthService 核心邏輯：JWT 簽發、Bcrypt SHA256 預雜湊、refresh token 輪換 |
| `test_auth_logout.py` | 登出流程：Cookie 撤銷、session 清理 |
| `test_wizard_password_relogin_contract.py` | ADR-0053 補記（2026-10-23）首次設定精靈的後端契約：管理員用自己的卡改自己的密碼後，舊 access 與舊 refresh cookie 都 401（ADR-0144），用新密碼登入立刻可用、新的 refresh cookie 能續期 |
| `test_password_reentry_status_security.py` ⭐ | 密碼重輸打錯回 403 `AUTH_REAUTH_FAILED`（401 會被前端續期重送、驗兩次）——`AUTH_INVALID_CREDENTIALS` 只留給登入（AST 掃 `ToukaProxy/src`）、改密碼端點目前密碼錯回 403、首次登入用初始密碼改密碼（打錯 403 且檔案與臨時旗標都還在，打對才換掉並刪檔）；重置、還原、設定匯入、清除／匯出我的資料的既有測試同步改斷言 403 |
| `test_auth_register_security.py` ⭐ | 公開註冊端點防護：強制 `normal` 角色，防止攻擊者透過 body 提升至 `admin` |
| `test_get_current_user_401.py` ⭐ | `get_current_user` 錯誤碼修復：過期/非法 token、missing sub、user not found 均回 401 `AUTH_INVALID_TOKEN`，不得回 500 |
| `test_refresh_token_grace_period.py` ⭐ | Refresh Token Rotation 並發 Grace Period（P30）：多 Tab 同 JTI 在 30 秒內不觸發撤銷；grace 後仍撤銷；非 previous_jti 的舊 token 立即撤銷 |
| `test_rate_limiter.py` | `RateLimiter` 滑動視窗純函式單元測試；只問過的不留在表裡、過期的定期清掉、時鐘往回調不會一直擋、`take` 全部記或全部不記（ADR-0380） |
| `test_security_hardening.py` | C1/C2/C3：JWT 密鑰自動生成、管理員密碼隨機化、`X-Agent-ID` Header fallback 移除 |
| `test_public_secret_values_security.py` ⭐ | （ADR-0251；ADR-0254 +27）：三把自動持久化金鑰拒用歷來公開過的 9 個值——對照表認得每個值（含前後空白）、比對要鍵名＋值；公開值換成新值並寫回暫存 `.env`；bootstrap 關或寫檔失敗時 fail-closed（心跳空、登入用臨時值、派工不帶 token）且暫存 `.env` 不變；程序環境是公開值或空的、`.env` 已存安全值時沿用它、不寫檔（bootstrap 關閉時空的維持空）；`.env` 存的也是公開值、尾巴是 NUL、或參照主機變數（含 `$`）時不沿用；自訂值原樣回傳；公開心跳 token 與用公開登入金鑰簽的心跳 JWT 都叫不醒；派工刪掉繼承來的公開值；設定精靈對公開值與空值顯示還是預設值；ADR-0254 H20：設定精靈 `apply` 收到兩把金鑰的公開值（含前後空白）時丟錯、訊息不帶值、暫存 `.env` 一個字都不改（另一欄是合法值也不寫），`POST /v1/admin/setup/apply` 回 422 `VALIDATION_ERROR`，非公開值照舊寫入（服務與端點各一）。所有 `.env` 都在 `tmp_path` |
| `test_custom_model_rename_security.py` ⭐ | （ADR-0254 H12）：自訂模型改名來源不見 404 `MODEL_NOT_FOUND`、目標已被占用 409 `MODEL_ALREADY_EXISTS`、搬移出錯 500，三種都不搬擁有權、不改 `config.json`；只差大小寫的改名真的改名並搬擁有權；一般改名的資料夾、`config.json` 的 id、擁有權一起改（釘住）。2026-10-25 補記：config 讀不到、寫不進去、出錯或擁有權寫不進去時資料夾與 config 搬回，搬回失敗、出錯或 id 改不回去有 CRITICAL 的 AUDIT；查看、存檔、改名、刪除用只差大小寫的 ID 都不動；沒有 `config.json` 的資料夾（個人空間）查看、改名、刪除都 404；存檔寫不進去 500、不認領、新建時清掉寫了一半的資料夾；和靈魂同名的舊資料夾不能改名、刪除不動擁有權；新舊 ID 相同不寫；中文新 ID；DebugAgent、DispatchAgent 不能用；config 不是 JSON 物件照樣改名；非人類呼叫者也搬；新建時認領 ID；刪除從所有人的清單拿掉；擁有權換名、拿掉殘留、認領、全部拿掉用沙盒裡真的 users.json。路由測試在 conftest 沙盒，擁有清單寫入換成 MagicMock |
| `test_unauthenticated_chat_security.py` ⭐ | **ADR-0245**：沒登入不能聊天——外部無卡（4 個聊天路徑）與系統認領後的本機無卡（X-Agent-ID 冒稱靈魂）一律 401 `AUTH_INVALID_TOKEN`，人設、家對話、上游呼叫都沒被觸及；首裝前本機領卡仍發 DebugAgent；SNS 內部路徑不經 HTTP 閘、沒有身分照常回覆 |
| `test_soul_target_ownership_security.py` ⭐ | **ADR-0245 修補**：非擁有者不能指定別人的靈魂——normal 使用者（沒有靈魂或只擁有別的靈魂）、經 `/auth/register` 剛註冊登入的帳號（真 token）、別的靈魂的代理 token、擁有者切進自己的靈魂後再指定別的靈魂，在 `/v1/messages` 與 `/v1/chat/completions` 都 403 `AUTH_PERMISSION_DENIED`，人設、家對話、上游都沒碰（`model` 與 `X-Touka-Soul-ID` 兩種指定法）；擁有者、admin、靈魂自己、DebugAgent、admin 代打照舊；子代理拿靈魂當 `sub_model` 組裝時 403；群聊每位成員都檢查，一位不行整輪不派發，靈魂代理只能點自己；出貨範本 HeartbeatTester 不能進群聊；SNS 內部路徑（沒有身分）指定靈魂照舊回覆 |
| `test_soul_target_bypass_security.py` ⭐ | **ADR-0245 修補・再審**：靈魂目標檢查的繞法——標頭指自己的靈魂＋model 指別人同名的自訂模型、`../soul/<靈魂>` 與 `..\soul\<靈魂>` 穿越，都只套自己的靈魂；`custom_soul` 路徑不離開 `custom/`、CustomModelLayer 不把靈魂目錄當自訂模型；SoulLayer 注入前再驗；建立、改名自訂模型拒絕靈魂名稱（409，含 `ToukaSoul`／`toukasoul-` 前綴與 `@` 寫法）與含 `\`、`..` 的 ID（422），靈魂設定不被改寫；ToukaChat 靈魂對話裡的子代理不繼承父靈魂與 session 標頭（照常組裝、不清父 session 中斷旗標、不改父 ctx），拿靈魂當 sub_model 仍 403，沒指定模型時（ToukaChat 靈魂對話、心跳）用父靈魂的大腦；計分卡對別人的靈魂（含 `@`、`ToukaSoul-` 寫法）403，自己的靈魂與一般模型照跑 |
| `test_session_binding_security.py` ⭐ | **ADR-0245 修補・session 歸屬**：擁有 Bob 的人帶 Alice 的 session_id（一般與可預測的 `sns_telegram_*` 形式、兩個聊天端點）→ 不注入 Alice 的前情摘要、回覆不寫進 Alice 的 session、綁定不被改成 Bob；Bob 自己的 session 照注入照寫回；舊前綴 `ToukaSoul<Bob>` 綁定正規化後照舊；session 綁在 Alice 仍要呼叫者能驅動 Alice（別的靈魂代理 False、Alice 本身與內部路徑 True）；SNS 綁 Bob 的流程照舊回覆並寫回；normal 使用者用一般模型帶別人的 session_id → 回覆不寫進去、不觸發剪裁，自己的一般模型對話照舊寫回並觸發剪裁檢查；ADR-0377 起入口先回 403，後面兩道防線用略過入口的方式各自測 |
| `test_soul_switch_authority_security.py` ⭐ | **ADR-0377・靈魂不是管理員（禁令 20 的對應檔）**：一般帳號切成自己的靈魂，管全系統的端點一個一個打，都要被拒絕、錯誤碼對、沒有任何變動，端點的數量也釘住；被指派成 Debugger 的靈魂照 Owner 算；共有的靈魂只碰得到「每一位主人都擁有」的靈魂（主人都有最近的上線時間，免得假綠）；上一次真正送出的內容只給管理員與 Debugger；留在函式裡的檢查與只給管理員的依賴用程式結構釘住；管理員、代打、首次安裝的本機卡照舊 |
| `test_system_tools_ownership_security.py` ⭐ | **ADR-0377 決定 14・全系統的技能與 MCP（禁令 20 的對應檔）**：五個會寫進全系統設定的對話工具經真的執行器跑，主人裡有一般帳號、沒有主人、讀不到主人都拒絕，三種模式都不跳卡、不送審、不改檔；要求建置完直接部署的一開始就擋；工具自己再擋一次，等視窗之後也再看一次；主人全是管理員的照舊；外部同名的 MCP 工具不受影響；新工具寫進這些設定要加進名單 |
| `test_chat_session_access_security.py` ⭐ | **ADR-0377・對話可以共用，專案不行（禁令 20 的對應檔）**：真的聊天入口、沙盒資料庫、真的工具：對話編號的每一種帶法、無痕、兩個聊天入口，別人的對話在模型開始前就拒絕，讀不到是誰的也拒絕；共用對話裡別人的專案看不到也動不了，三種模式都不跳卡、不送審；檔案與 git 說原因；中途才建立或綁上、換了主人（包括讀到一半換）也擋；有驗證指令的互審不審；子代理與群聊帶同一個核對；專案的審查規則誰開口都照樣檢查；等核准卡時換主人就作廢；專案主人、管理員、沒有主人的專案照舊 |
| `test_upload_follows_the_soul.py` ⭐ | ADR-0154（2026-12-26 修訂）：經真的上傳端點存檔、真的聊天入口換身分，再用那個身分照提示的路徑讀；主人、共同擁有者、管理員、切成靈魂都讀得到；只照對話綁的靈魂，請求另外指的不看；後端沒有的對話（無痕）不進任何靈魂的空間；一般模型、群聊、沒綁的照舊存登入者；不能用的對話與靈魂 403、讀不到歸屬不放行，都沒寫檔；同名接序號、八個同時存都留著；放滿了請靈魂刪掉一個上傳檔就又存得進去 |
| `test_session_binding_attack_security.py` ⭐ | **ADR-0245 修補・綁定改寫**：Owner 代理對沒有人類擁有者的別人一般模型 session，`can_access_session` 不放行、`_persist_assistant_turn`（預設開啟存取檢查）不寫回、不建 buffer（attack_a／attack_c）；`connect_mcp_server`／`activate_skill` 對綁定非本人的 session 拒絕、不改綁定（attack_b），自己的 session 照舊成功；`set_home` 把別人 session 設成自己 agent 的家 → 403，自己的照舊（attack_d）；被 403 的靈魂請求不清中斷旗標、擁有者放行後有清；set_home 綁定對照表（7 呼叫者×5 session 狀態×2 家對話狀態，寫死 200／403，被拒且已有家對話時另驗原家對話不被動）＋兩個非正式標籤（前綴／ToukaGroup）探針 403；正向回歸：靈魂/心跳寫自己 session、心跳家對話工具寫入過守衛、`GET /v1/ui/sessions` 對擁有者人類／admin／admin 代打／X-Agent-ID 代打成自己的靈魂各回完全相等的 id 集合、明細自己 200 別人 403；還沒建立的心跳／SNS 頻道編號不能被一般模型的舊串流佔住（ADR-0372） |
| `test_interjection_endpoint_security.py` ⭐ | **ADR-0249 第 4a 段・插話端點**：三端點登記在 `/v1` 與根路徑；請求只有 text、urgent，多送核准／模式／工具／角色欄位 422；越權（非發起者、admin 非發起者、失去對話擁有權 → 403）；代理身分（非 admin 的 X-Agent-ID 代打、靈魂 token、DebugAgent 即使是自己的串流也 403，admin 與 admin 代打可以）；跨 stream（舊 stream_id 三方法都 404、新串流看不到舊插話、別的對話的 id 404、已結束的串流不能再加入、缺 stream_id 422）；超量（第 11 則 429、收回後可再加、4,001 字 422）；已交給模型的收回 409；無痕只在記憶體、不碰 DB、串流結束清空；ADR-0292：UserPromptSubmit hook 擋下的不進佇列、事件內容標明是否無痕、hook 的補充說明不改插話、hook 服務出錯照常進佇列、沒權限的請求不送 hook、hook 執行期間串流換代就不加入、擋下理由最多 4,000 字 |
| `test_interjection_queue.py` ⭐ | **ADR-0249 第 4a 段・插話佇列**：Protocol 成員完整、上限常數（10 則／4,000 字／12 小時）；drain 原子改 pending(step) 且不重複取出、狀態只能照 queued→pending→delivered／undelivered 走、只能收回 queued；每串流上限（已送達也算）與長度、空白；(session, stream) 鍵隔離；clear 一個串流或整個對話；TTL 過期改未送達、閒置清掉但保留 pending；串流完成／錯誤／停止／換代／退休／逾時收割都清空該串流，開新串流清掉同對話殘留，被拒的取代不清擁有者的佇列，預設單例接線 |
| `test_interjection_sse_contract.py` ⭐ | **ADR-0249 第 4a／4b 段・插話 SSE 契約**：後端事件名稱常數、`interjection_delivered`／`interjection_undelivered` 產生函式的欄位，以及前端 `lib/chat/interjections.ts` 的同名常數與欄位字串一致；前端三個事件常數的值（純文字讀出）等於後端常數 |
| `test_interjection_interrupt.py` ⭐ | **ADR-0249 第 4b 段・Ctrl+Enter 打斷**：第一個 chunk 前、串流中途打斷（含無痕）丟掉半截、不算一步；本輪結果到了之後改等工具邊界；開始前搶先不送那一輪、只在 UI、重試不重複附加；訊號空轉防護；pending 累加後 4a 流程不變；收回與打斷競態；連續兩則 urgent 只還原一次；心跳與子代理不打斷；loopback 驗上游連線關閉；Claude 打斷那一輪的計費（有回報／部分／沒回報） |
| `test_interjection_urgent_signal.py` ⭐ | **ADR-0249 第 4b 段・urgent 訊號**：有 urgent 排隊才 set、取出與收回重設；過期重設；清空串流重設且下一個串流從未 set 開始；打斷事件常數與形狀 |
| `test_interjection_drain.py` ⭐ | **ADR-0249 第 4a 段・取出點與送達**：第 N 個工具步驟取出、下一輪送出成功後才 delivered；下一輪重試全部失敗 → undelivered；純文字結束、預算閘、收尾輪時沒取出的回成 undelivered；取出後按停止 → undelivered；urgent 讓下一輪 `tool_choice=none`、送出後還原，一般插話不動 tool_choice；非 UI、心跳、子代理不取出；佇列空時不送任何事件；只有 active 串流才開佇列 |
| `test_interjection_adapters.py` ⭐ | **ADR-0249 第 4a／4b 段・四家插話格式**：Claude 規則表 `mid_conversation_system=True` 加 system 訊息、其他三種型號在最後一個 tool_result 後加 text block；OpenAI 相容在 tool 訊息後加 user 訊息；Gemini 在 functionResponse 同一個 content 加 text part；Responses 在 function_call_output 後加 user input item；`hold_tool_choice` 設成 none 並還原原值；打斷後接在原本提問之後，四家各自的形狀（4b） |
| `test_interjection_persistence.py` ⭐ | **ADR-0249 第 4a 段・插話存檔**：這個串流 delivered 的插話以 API `Interjection` 形狀存進助理節點 `interjections[]`（queued／pending／undelivered／收回的與別的串流不存）；沒有已送達的插話時節點欄位不變；pump 在串流結束清空佇列之前存檔；停止、錯誤不存；無痕不碰 DB |
| `test_tool_records.py` ⭐ | **ADR-0319 PR 1・工具紀錄**：和前端讀同一份黃金案例檔（兩種寫法、整段歷史、視窗、假標記），前端常數、字元集、`utils/secrets.py` 樣式（含 `g` 旗標）、錯誤種類與 `GROUP_CHAT_ID` 核對相同；時間尾註開頭與核准結果來自各自的出處；超長結果仍然很快，先截到 `MAX_SCAN_CHARS` 再遮蔽、九百萬個空白的假標記與九百萬字的時間尾註照常處理（前端測同一組輸入）；超長歷史有總量上限；紀錄在插話標註之後、文字之前；心跳送出的歷史帶網頁回合的紀錄、不改存檔；`sanitize_history` 不吃紀錄；照抄紀錄的回覆收到工具幻覺警告；改過的回覆，歷史與摘要都只有現在的字 |
| `test_presence_lapse.py` | **ADR-0366・「在場」的純函式**：滿 3600 秒才降級、按離開立刻降級、讀不到時鐘算降級；心跳、派工、子代理的 `attended_now` 一律 False；子代理只看派它那一輪的時鐘；複製後仍是同一個時鐘；YOLO（含 FullYOLO）降級時封頂成 Auto、恢復後回原值、不寫回 ctx；心跳與沒有時鐘的子代理不封頂；倒數一律是不小於 0 的浮點秒 |
| `test_presence_clock_security.py` | **ADR-0366・時鐘的建立與更新**：設 `resumable_stream` 的地方都要放時鐘（AST 守衛；下標、屬性、關鍵字參數、字典、`setdefault`、`setattr` 都認得，另有守衛自己的測試）；網頁串流推起始事件、舊路徑不推；只有這一輪請求者在這段對話的操作算（插話、回答提問含空白、按卡、送新訊息、舊的 `/terminal/approve|reject`），管理員與別段對話不算；舊路徑串流不丟例外；「我還在」只收請求者、不對的那一輪 404、跨站來源被拒、不算人又說了話、不進插話佇列、`touch` 遞增；緩衝滿時不推也不結束串流；串流狀態帶倒數 |
| `test_presence_lapse_permissions_security.py` | **ADR-0366・降級後的權限點**：Auto／YOLO 在專用空間的指令 1 小時內會跑、降級後回 `presence_lapsed`；直接呼叫終端也會重算、原因也是 `presence_lapsed`；靈魂自己空間的 Auto 指令被拒；Manual 的終端不落到舊通道；審查員放行後才降級的不跑、同時被停止的照停止說；`headless_terminal` 打開時心跳與降級的一輪在自己空間、審查員放行的指令照跑；CONFIRM 不跳卡；YOLO 封頂後 `delete`、`dispatch_subagent` 被拒、心跳不封頂；工具拿到的模式與 `_interactive`、執行器放進 MCP 請求的模式；你授權的 MCP、本機檔案、YOLO 的 dangerous MCP、git 寫入、技能安裝卡、互審驗證指令都照沒人在場（審查員放行時已降級的不跑、沒給在場就當沒人在場）；舊終端通道等核准時降級就收回 |
| `test_presence_lapse_after_review_security.py` | **ADR-0366 決定 9・政策放行之後才降級**：經真的 `policy_level` 記下 grant、審查員回覆時把時鐘往回撥。Auto 的 `git_write` 不交給工具、不 commit，`dispatch_subagent` 被拒；窄開關子代理的指令不跑（`parent_presence_lapsed`；那一輪同時已結束時是 `parent_turn_ended`）；YOLO 在 PreToolUse hook 期間到點的終端與 `git_write` 說 `presence_lapsed`（不說危險指令、沒核准、執行器不可用）；政策當下的 executor grant 只有專用空間的專案、執行時沒人在場才降成 `none`，自己的空間與一般專案不降 |
| `test_presence_lapse_subagents_security.py` | **ADR-0366・子代理跟著派它那一輪**：降級後派出的拿不到窄開關；降級前派出的之後的指令被拒（`parent_presence_lapsed`）、你操作後恢復；取結果、停指令照常；YOLO 子代理降級後政策看到 Auto；心跳派出的不封頂 |
| `test_presence_lapse_cards.py` | **ADR-0366・收回等著的卡**：降級那一刻收回（解算者 `touka:presence-lapsed`、結果 `lapsed`、統計記 `lapsed`、不算人說「不」）；停止優先；一開始就降級的不登記、不推卡、不記統計；人關掉的卡照舊算「不」；互審驗證指令的卡也收回；回答提問就恢復 |
| `test_presence_lapse_rounds.py` | **ADR-0366・降級後的工具輪**：不限輪數的一輪降級後第 51 輪收尾、恢復回到不限、再降級重新給；上限 200 時第 201 輪收尾；設定的額度照扣；結束就清掉；react_core 的小提示（降級、恢復、`presence_rounds_exhausted`）與收尾說法；心跳、子代理不受影響 |
| `test_presence_lapse_local_security.py` | **ADR-0366・降級後的本機執行**：三種模式的 RUN 在讀模式之前就拒絕（`presence_lapsed`）、不送給小幫手；看輸出、停止照常；要人在小幫手按的，等的時候到 1 小時就不開始（`_decide` 回 GONE），1 小時內照常開始 |
| `test_shell_parse.py` | **ADR-0371・共用的拆句器**：`hard_floor` 沒有自己的拆句函式、改從 `shell_parse` 匯入；拆句結果用字面值鎖住（引號、`$( )`、反引號、重導向、註解、反斜線、Windows 拆法）；`shell_words` 只把沒加引號的 `*`、`?`、`[` 標出來；引號不成對回 None |
| `test_readonly_command_security.py` | **ADR-0371・只看不改的指令（C1，禁令 20 的對應檔）**：允許表、繞法表（多一個 `./`、`//` 的萬用字元、放金鑰的資料夾、隱藏檔與私鑰、可能展開成私鑰的萬用字元、黏在短旗標後面的 `=`、rg 的 `-g`／`-t`（含 java 類型）、金鑰檔的備份與改名（含心跳的 `config.json`、小幫手的 `pairing.json`）、名稱`.env`、沒加引號的 `--include=*.py` 以外帶萬用字元的旗標、超過 50 句、寫檔與執行程式的旗標、重導向、變數、嵌入、看不見與像空白的字元、長度、萬用字元、路徑、不收的程式、動態 shell、帶路徑的旗標值、跟連結的旗標、`-e` 之後的檔案）；允許的指令不碰底線也沒有動態 shell；再看一次底線時交出去的總字數有上限、不看 F8；放寬下 `cat .env` 仍是 F2、`ls && git push` 仍是 F8；三份私鑰與帳密名單的每個檔名換成萬用字元、前後加字都不算；免審的串接黑名單逐句比；保留字後面的指令底線看得到；原文那一關自己就擋得住每個不收的字元；程式名單恰好 20 個、不含 git；執行器不帶改變指令行為的環境變數；兩張表給不給技能資料夾結果都相同（ADR-0394） |
| `test_readonly_command_policy_security.py` | **ADR-0371・政策層與終端分類（C1）**：可放寬的一輪 Auto 的只看不改指令 ALLOW；6 個條件逐一拿掉回到原本的效果（偽造的可放寬＋窄開關子代理仍送審），共用的條件函式自己也逐項擋；只開 C1 的開關時，動態 shell 照舊只有人能核准；`research` 回歸鎖；`relaxable_turn` 每個條件；別的伺服器的工具剛好叫 `sort`、`cat` 照舊送審；這個開關在 YOLO 只讓整條只看不改的串接照跑（其他串接另有開關，見 `test_yolo_chains_security.py`）；一長串 `pwsh` 不會卡住；呼叫端帶不進模式、層級、子代理的鍵（政策與串接升級兩步都是）；一條指令只判一次；終端的說明寫明只限網頁對話；升級日誌不帶指令片段；看板互審的驗證指令不變 |
| `test_dynamic_shell_security.py` | **ADR-0375・動態 shell 的讀法與規則 P（C2，禁令 20 的對應檔）**：固定種子的隨機產生器同時寫出動態指令與它的平常寫法（變數、引號、賦值、`>`、heredoc、`cd`、迴圈；一半是今天就要人按的動作），送審的每一條平常寫法都用完整的政策核對是 REVIEW，每一種寫法各有最少送審條數；照舊要人按的、讀法和 bash 不同所以不收的（`12>f`、`python$?`、`printf %n`、`RANDOM=IFS=1`、迴圈裡的 `cd`、沒引號的 heredoc…）、平常指令各一張表；平常寫法的文字逐字釘住；結束代碼 0～255 只有 1 與 9 特別；執行器與 git 設定給的名字都在名單裡；字數、寫法數、`cd` 數的上限剛好與多一個；惡意長輸入 1.5 秒內判完、超過上限的不先寫出來（量記憶體）；2026-12-22 試用的兩條原文（第 6 則紀錄檔寫在 `/tmp`，照原文仍要人按，改寫到專案裡才讀得懂） |
| `test_dynamic_shell_policy_security.py` | **ADR-0375・政策層、終端分類與執行（C2）**：執行器裡 REVIEW、不在執行器裡照舊；條件逐一拿掉回到只有人能核准；和 C1 的開關互不影響；底線、黑名單優先；審查員放行後真的走到執行（漏接終端會紅）、轉人跳卡、放行後降級或關掉開關就不跑；無痕與開關關掉照舊；工具說明寫的每一條限制和判決一致 |
| `test_yolo_chains_security.py` | **ADR-0379・YOLO 的串接（C5，禁令 20 的對應檔）**，判斷到 `classify_command` 為止：平常的寫法開著跑、關掉擋；照舊要擋的一張表；條件逐一拿掉和放寬前相同；引號裡的 `\|`、`;` 只對名單裡的程式當文字；兩個開關各管各的；固定種子的隨機比對（直接跑的，每一句單獨下今天就會跑；換資料夾再用短路徑擋得住）；長指令判得完 |
| `test_readonly_command_execution_security.py` | **ADR-0371・從執行器走到終端**：Auto 只看不改真的執行、不問審查員、不跳卡、記一次 `auto_allow`；`cat .env` 跳只有人能核准的卡；降級後在自己空間與專用空間都被拒（`presence_lapsed`）、政策判完才降級也在清關收手（Auto、YOLO 都是）；VS Code 的本文經真的路由與 dispatcher：Auto 照舊送審、YOLO 串接照舊被擋，同一輪從網頁送就免審；直接呼叫終端降級回 `presence_lapsed`；Manual 跳卡；無痕送審；開關關掉回到原本；hook 要人確認算卡不算免審；YOLO 只看不改的、和一句一句分開下一樣的串接（ADR-0379）整條跑一次，背景也是；其他串接、嵌入與執行器以外照舊被擋；串接的開關下一條就生效、寫錯當關；被擋時的建議只在拆開有用時說怎麼拆；窄開關的子代理照舊送審、單一指令照跑、串接照舊被擋；和 C4（ADR-0370）一起：按「我先離開」立刻停用、等卡期間黑名單多一條只比得到第二句或執行器掉線就作廢、關掉開關不影響人按過的那一條；讀開著的技能附的檔（ADR-0394）：Auto 讀一個、YOLO 跑一條串接都不問人，沒開、開關關、降級後照舊，跑腳本照舊要人按，子代理照舊 |
| `test_presence_lapse_unaffected_security.py` | **ADR-0366・降級不影響的與互審接線**：降級的一輪串流結束時 `own_turn_over` 仍是 True、之前不是；等著的提問不收回、回答就恢復；降級後三種模式都還能經執行器發問；降級後 MCP 表單不綁出口、decline，已跳出的不收回；`request_review` 交給互審的在場、模式與審查員每次重算（審查員拿到沒人在場、YOLO 變 Auto），驗證指令的政策閘看當下的在場與模式 |
| `test_card_wait_security.py` | **ADR-0370・卡片等到這一輪結束**：有人在場的網頁那一輪（Manual、Auto、無痕）卡片過了舊的時限還在、核准後照常執行；事件 `timeout` 是 null、帶 `waits_for_owner`；停止、這一輪結束或被取代、滿 1 小時都收回；到點那一刻別人按的核准照降級收回；舊路徑、沒有回覆串流、時鐘不是同一個、心跳／派工／子代理、開關關掉／讀不到／寫壞都照舊逾時；兩個出口缺一個不長等；同一段對話第 9 張、全系統第 26 張照舊逾時、別段對話照樣長等；附小幫手清單的卡照舊逾時；互審驗證指令也長等；逾時說法（沙盒：新的串流緩衝、0.05 秒時限、空白對話資料庫） |
| `test_card_recheck_security.py` ⭐ | **ADR-0370・核准那一刻重算（SECURITY 列）**：等卡期間換綁專案、專案改指別的資料夾或刪掉用同編號重建（終端、`git_write`、`write` 與互審，走真的沙盒資料庫和產品存專案的那一段；只改名稱不作廢）、專案讀不到（含跳卡時就讀不到）、執行器掉線、降級去處變了、政策變成拒絕或新變成「只有人能核准」、角色拿掉內建、記憶或 MCP 工具（角色清單與全域拒絕）、同名 MCP 換成另一台或被移除、審查員看的時候換了專案、參數被改，核准都作廢（`card_stale`／`approval_card_stale`，什麼都不執行、統計與 PermissionDenied 都記）；`write` 的卡不因全域層級改變作廢；過了帳本有效期的卡核准時重記、執行時取得到同意；沒變的照卡上那條執行；互審驗證指令重算層級、專案與角色、核准後再判一次指令政策；作廢的建議（沙盒：層級、專案、監看、政策在測試裡指定） |
| `test_presence_leave_security.py` | **ADR-0370・「我先離開」**（經 HTTP 層）：立刻降級、不重新計時、事件與回應 0 秒、不算人說話也不進插話佇列、連按不再推事件；只有這一輪的請求者（陌生人、管理員、靈魂 token、管理員代打靈魂 403，不對的那一輪、已結束、沒有時鐘 404，跨站 403）；收回等著的卡（`lapsed`，不算人說「不」）；按「我還在」恢復；YOLO 封頂、專案指令改用沒人在場；三處給模型的降級說法兩種原因都說 |
| `test_waiting_list_security.py` ⭐ | **ADR-0374・「等你回來」清單**：降級後被擋下的動作各記一列、原因碼正確（底線、審查員轉人／不准／熔斷／沒設定、hook、高風險工具、Manual、你授權的 MCP、你電腦上的指令（含送出後才降級）與檔案、Manual 下自己跳卡的工具、收回的卡（含互審驗證指令）、審完或執行前才降級），專用空間的 `ls` 是「你離開了」；在場、停止、無痕、群聊、子代理、派工、心跳、黑名單不記；資料庫沒有金鑰、MCP 只記名稱；記不進去、資料庫忙、原因算不出來時拒絕不變也不久等；全部審查碼與 HUMAN_ONLY 細項的對照表；只有對話主人讀得到（管理員、代打、靈魂 token 403），資料庫忙時照樣讀得到，讀不到 500、還原中 409；清掉也只有主人本人（別人、別的網站、不合理的編號都不行），留稽核紀錄 |
| `test_waiting_items_db.py` | **ADR-0374・清單的存放**：新的在前、只給主人；刪對話、重置靈魂、還原失效清空，交易回復時還在；刪除後晚到的寫入與沒有主人的對話 0 列；滿 30 天前後一毫秒的邊界；超過 200 列只刪那段對話最舊的；還原還沒收尾時讀寫都擋；不認得的原因碼只略過那一列；表長得不一樣時啟動照樣完成；舊資料庫啟動時補上；同時寫入都留下；清掉只刪看過的（之後才進來的留著），中途換主人就不刪 |
| `test_away_permit_api_security.py` ⭐ | **ADR-0374・離開許可的三個端點與按停止**：只有對話主人本人（管理員、代打、靈魂、沒有主人的對話都不行），跨站與無痕不行；開了立刻算離開、回應不帶帳號記號與資料夾；這一輪用不到、對話或專案不合的不開、卡片不收；兩個同時按只開一張；寫好之前那一輪結束或被取代就不留下開著的；停止（含舊的串流編號、還沒開始串流、等行程收掉時又開一張）都會結束它，別人拿編號開的無痕結束不了；結束失敗不擋停止、資料庫被鎖住也不拖慢停止；哪些輪拿得到許可物件（主人自己會存檔的；群聊、無痕、管理員看別人的沒有）；剩餘秒數由伺服器算，結束或過期是 0 |
| `test_away_permit_config_security.py` ⭐ | **ADR-0374・離開許可的開關與名單**：預設關、不是剛好 true 就是關；讀不到、整份壞掉、這一段寫壞是「不知道」（不當成關），不擋開機、從頁面修得回來；只有人類管理員看得到名單、能改（其他人與靈魂 403），原樣送回不會清掉名單；沒送的欄位沿用現值；改了留紀錄；誰存好都查一次、結束不再成立的許可，人類管理員改這一段時失敗看得到、再存一次重試，存檔失敗什麼都不動 |
| `test_away_permit_endings_security.py` ⭐ | **ADR-0374・離開許可什麼時候結束**：存成 Manual、換專案、存檔或開始一輪時換靈魂、專案改指別的資料夾、清除專案、刪靈魂、同名重建、降級、停權、匯入設定，當下就結束，改回來也不復活；存檔退回就不算；別段對話與別的專案不動；資料庫沒有這張表時照常存檔；管理員看得到沒查成 |
| `test_away_permit_service_security.py` ⭐ | **ADR-0374・離開許可的判斷**：誰能開、多少錢、這一輪與這段對話要是什麼樣；檢查到寫入之間換掉的不開、兩個分頁同時按只開一張；每一種確定不成立都永久結束（換回來、重開都不復活），不確定（使用者檔、設定、資料庫、還原）只拒絕這一次；晚到的結束動不到下一張；花費重開後還在、算不出來當花完、寫不進去留在記憶體；結束寫不進資料庫時畫面也說結束，換了主人看不到上一位的；靈魂存成舊寫法（`ToukaSoul…`）的對話照樣能開；子代理、心跳、派工、群聊、無痕、別人的輪次連資料庫都不查；哪些檔用到它、哪裡寫進 ctx 是固定清單 |
| `test_away_permits_db.py` | **ADR-0374・離開許可的存放**：一段對話一列、欄位是毫秒；結束只寫一次、花費只增不減、晚到的寫入動不到下一張；刪對話、刪專案、清除我的資料、還原失效清空；滿 30 天前後一毫秒的邊界；不認得的結束原因照樣算結束；表長得不一樣時啟動照樣完成；舊資料庫啟動時補上 |
| `test_away_permit_security.py` ⭐ | **ADR-0374・離開許可期間指令怎麼放行**（真的執行器、政策、審查員、終端與沙盒資料庫；模型、隔離層級與 spawn 是假的）：Auto 與 YOLO 每一條都送審，審查員看得到目標與最近 3 則；審完到執行之間開、換、結束許可，或用別的標準、別張許可、人按卡放行的都不跑；送審、排隊、執行前的空檔裡主人回來過就作廢，又離開也一樣；這一輪說過審查員看不到的話（回答提問、過期或沒收下的插話、拒絕）要它當成可能說了「不」；模型自己填的許可編號沒用；換專案不會在別的資料夾跑；每一種結束條件在兩個時間點都擋得住，查不到只擋這一次；執行器掉線；子代理、心跳、派工、群聊、無痕不查資料庫；git 寫入、刪檔、派子代理、底線照舊拒絕；沒有許可時送審內容逐字不變；問許可的地方是固定清單 |
| `test_away_permit_dynamic_shell_security.py` ⭐ | **ADR-0374・離開許可期間的動態 shell（D4c，2026-12-24 修訂）**：看得懂的（寫進專案的 `>`、有引號的 heredoc、設過的變數）交審查員、放行才跑，Auto、YOLO、背景指令都是；看不懂的、底線、黑名單照舊不跑，只看不改的照舊送審；條件逐一拿掉回到只有人能核准（開關、層級、子代理）；審完到開始之間許可結束、換了、花完、主人回來過、開關關掉都不跑（關掉開關的原因是只有人能核准；YOLO 而審查時主人回來的照 YOLO 跑）；看不懂的建議換寫法，底線與黑名單（用變數拼出來的也是）、hook 要人確認時不建議；沒放行的算進連續擋下 3 次；執行器與終端看到同一個鍵，參數與 ctx 裡同名的欄位、別的輪次都沒用；誰寫、誰讀這個鍵逐檔釘住 |
| `test_away_permit_breaker.py` ⭐ | **ADR-0374・開許可算一次人核准**：清連續、不清累計，只清一次；離開後才開、審查員想的時候才開也算；回來過、沒開許可、別的輪次的時鐘都不清；擋下太多次收尾前說一次原因，沒開許可的不說 |
| `test_relaxation_switch_security.py` ⭐ | **ADR-0370・放寬類的開關（共用規則）**：對 `RelaxationsConfig` 的每一欄跑，之後加欄位不必改。模型與 `.example` 預設開；值不是剛好 `true` 都是關；整段不是物件或有不認得的鍵全關；之後加的欄位自動套用；寫錯不擋啟動健檢、載得起來、其他設定照檔案、留一行紀錄，其他欄位寫錯照舊中止；GET 就是生效中的值、從 API 修得回來；只有人類 admin 能改（開和關都是）；沒送的鍵或整段沿用現值；讀不到時存別的設定不會打開任何一個；存檔寫不進去時舊的值照舊生效；開關有變時日誌記誰改的與前後值；請求裡不認得的鍵 422 |
| `test_tool_step_collector.py` | **ADR-0319 PR 2・後端記下工具步驟**：收集器照前端規則配對（核准只存結果、等核准沒有核准資料、既有步驟的核准請求、串流與例外、MCP 表單不存、帶 NaN 的事件略過、存檔上限含名稱與整組參數、截成字串的參數先照鍵名遮蔽（紀錄專用的 `secrets.mask_record_secret_keys`，含 `Authorization`，ADR-0324）、丟掉的步驟數）；心跳脈衝的步驟掛在最後一則回覆、只用工具也寫一則、參數帶 NaN 照存；網頁文字版存檔存步驟、只用工具也存、參數帶 NaN 照存；SNS 存步驟、只用工具不往外送；`append_message_to_session` 存額外欄位、不蓋掉節點本身的欄位；**ADR-0322 PR 2b** 小提示存在 `notices`（照順序、有上限、壞的略過）、中斷標 `generationStopped`、心跳文字不含小提示與舊 `log` 事件、網頁文字版存檔只有小提示也存、SNS 被停時不外送中斷那行、VS Code 擴充與 API 的舊串流存檔存小提示與停止旗標（沒寫字就被停也存）、非串流請求不會回小提示；步驟存滿時不丟看過以前照片的那一步（ADR-0277） |
| `test_turn_checkpoints.py` ⭐ | **ADR-0364・回合存檔點**：開始一輪時建列、工具邊界與 30 秒寫入、遮蔽和正式存檔一樣、關機留列、停止與取代由後端補存（畫面先存就不補、刪掉的不回來、放對位置、換靈魂或換主人就丟、重開也接回）、沒送達的插話（含過期的）留在那一則、完成或失敗但沒存成的晚點接回（存不進去就再試、別人存過了就不再等）、整理步驟出錯一樣結束這一輪、沒東西可存刪列、舊 producer 動不到重送的那一輪、生成失敗由後端存、系統結束存失敗那則、重開合併（被打斷、結果不明、等核准的標沒有執行、已核准沒開始的算結果不明、插話、冪等、新的先、讀不懂的丟、對話列讀不了也丟且 log 不帶內容、暫時讀不到留列、回合數、不剪裁）、新的一輪清掉「上次未完成」、寫入失敗不影響這一輪；進行中 SNS 寫進同一段對話時插在它前面、哪些情形當下不插、晚點放在哪（ADR-0372） |
| `test_turn_checkpoints_security.py` ⭐ | **ADR-0364・回合存檔點的資安邊界**：刪對話、重置靈魂、解除綁定、還原失效清掉；還原沒收尾時不建不合；照擁有權合併（管理員在別人對話裡）、擁有者／靈魂／範圍改變與舊家不合、登出所有地方／停權／刪帳號不刪列（照擁有權合併）；`/stats` 不帶內容與請求者 |
| `test_long_turn_presence.py` ⭐ | **ADR-0372・長回合**：真的 dispatcher、主迴圈與執行器（上游與工具是假的）：61 分鐘只降級、「我還在」恢復、12 小時才結束；系統結束收掉前景指令、背景的留著；停用、刪除、登出所有地方停掉那個人的輪並存檔；用靈魂身分叫一般模型的也跟著靈魂停；步驟標法與結束原因和前端對照 |
| `test_turn_spend_security.py` ⭐ | **ADR-0372・花費上限的主權**：靈魂與代打改不了、沒帶這段保留現值、值的範圍、啟動檢查、請求塞不進假帳、記帳點只有兩個（AST） |
| `test_continue_turn.py` ⭐ | **ADR-0367・按「繼續」被打斷的那一輪**：在被打斷那則底下接固定的系統提示（同一交易驗基底、按兩次與同時按只有一次成功）；那一輪不寫送出紀錄但記開口、瀏覽器自己存的提示也一樣（把已經有紀錄的一則改成提示也沒有狀態）、字不同就是一般的一輪；審查員原意取存檔裡最後一則人話、不套寬鬆標準、本機小幫手的本人那一輪不變；「繼續」那一輪又被打斷可以再合併、再繼續；回合數；提示文字寫了「結果不明」與「沒有執行」怎麼處理 |
| `test_continue_turn_security.py` ⭐ | **ADR-0367・「繼續」端點的資安邊界**：只限對話主人本人（沒登入就拒絕、樹不變；非主人、管理員、代打、靈魂 token、DebugAgent 都 403，擁有權先判）、失去靈魂 403 不吞成 503、多帶欄位 422、不升級模式、錯版本與第二次 409、群聊 409、不存在 404、提交不明 503 |
| `test_turn_notices.py` | **ADR-0322 PR 2b・畫面上的小提示**：事件格式與上限、工具例外原文消毒、事件名稱、種類、上限與舊日誌行樣式和前端 `turnNotices.ts` 一字不差、舊日誌行黃金案例（前後端共用 `legacyLogLines.golden.json`；含在全文最後、固定整行後面模型自己寫的字）、組歷史拿掉舊日誌行而不碰使用者的話、`sanitize_history` 不留殘渣；工具執行器的完成、失敗、例外、政策攔截、hook 拒絕、沒人在場都送小提示；每種都有兩種語言的畫面文字（英文複數鍵也算）；`context_trimmed` 後一則蓋掉前一則（ADR-0368，種類清單和前端一字不差） |
| `test_turn_records.py` ⭐ | **ADR-0382・完整紀錄**：網頁、舊串流、心跳、社群機器人收到同一串事件時存下的全文相同；超過節點上限的步驟也在；失敗、沒做完、沒有開始事件的步驟；核准卡的參數；子代理記在派它的那則底下；無痕、沒有對話、社群群聊不記；寫不進去、太大、硬碟快滿時這一輪照常並標出來；資料庫卡住時回覆照存、交出去的之後都還是寫進去；慢的一筆不拖住前面的；遮金鑰與壓縮只用自己的兩條執行緒、一則大的不讓別則等；關機先寫完手上的；刪整段、重置、解除綁定一起刪，晚交來的不寫進同編號的新對話（拿到寫入鎖之後才比對）、對話不在就安靜地放掉；舊串流跑到一半才建立的對話存建立之後的；還原與形狀不對的表；`@檔案` 掛在他那一則、開始生成才存、和上一次一樣的不再存、別則與別段對話各存各的、分得出他打的字與上傳的檔、標記和網頁寫的一樣；刪掉一則另加一列移除標記、內容那幾列不動、放回來清掉、剪裁不標、晚交來的也算，標不成時對話照存、整個交易被退回時不說存好了 |
| `test_turn_record_cleanup.py` ⭐ | **ADR-0382・啟動時清掉完整紀錄**：從網頁刪掉一則走到真的清掉（差一毫秒不清、剛好 30 天清、管理員刪的也一樣、再刪一次重新算）；兩段對話有同編號的一則時各管各的；標成移除滿 30 天、現在的對話裡沒有、每個靈魂的舊對話庫都沒有，三件事都成立才刪，還在的（含沒走的分支）清掉標記；舊對話庫空的、壞的、是資料夾、列不完整、連結的另一頭不在，對話看不懂，還原還沒收尾，都一則也不刪；讀到一半剛好剪裁、放回來、又刪一次；最後一次看對話到刪掉之間沒有人能寫；只看、不建檔；沒有要清的不讀舊對話庫；找標記的查詢不掃整張表、找對話已經不在的只看索引；排在資料庫準備好之後 |
| `test_turn_records_security.py` ⭐ | **ADR-0382・完整紀錄的資安邊界**：每一種內容（含 `@檔案`）都先遮再存，寫了名字的密碼和子代理留 7 天的那份遮得一樣；有結尾的私鑰只拿掉那一段，別種的結尾不算、兩種開頭要等到兩種結尾；工具名與編號也遮、有長度上限、檢查不完不存原文；跨過截斷處的先遮再截，來的時候就截過的兩邊半把都拿掉；掃不完只少那一欄並標出來、log 不帶內容 |
| `test_tool_timeline.py` | **ADR-0342・回覆的文字和工具照順序**：前後端共用的黃金案例 `toolTimeline.golden.json`（後端用 `ToolStepCollector` 算）；什麼算回覆文字與 UTF-16 長度和網頁一樣、Touka 送的事件都不帶文字；被擋下的步驟另有上限、不擠掉執行過的、不進工具紀錄，已丟掉的步驟結果來了也不建，成功的孤兒結果不標沒有執行；存檔位置跟著存下的文字（收集器、心跳開頭與結尾空白、網頁文字版、舊串流拿掉失敗句）；`tool_result` 帶工具名稱、只有結果與工具例外蓋完成時間、轉發時蓋的是工具都跑完的時間（假時鐘）；單一工具的小提示帶工具編號（完成、政策攔截）、種類和前端一字不差；備用工具編號同一毫秒也不重複 |
| `test_subagent_visibility.py` | **ADR-0342 PR B・子代理看得見**：背景與群組的子代理登記工具編號（群組 `<編號>#<序號>`）、目標與無痕；`subagent.json` 的內容（無痕只有誰派的與時間）、寫不進去子代理照跑；目標不進 `<continuity>`、審查員不讀登記表 |
| `test_review_breaker_turns.py` | **ADR-0354・熔斷跟著這一輪走**：每個請求一格、ctx 複製共用、沒串流或沒人類主體走沒人在場的表、子代理用派它那一輪的另一格（找不到轉人）、心跳同一段對話共用、沒對話的每次新的；連續 3 次熔斷人核准就解除、累計 20 次不解除、新的一輪重算、子代理不拖累主對話；同一格一次一個（並行不溜過門檻、取消不記帳、排隊中停止不問模型、總時限與例外記成被擋、等太久轉人）；只有有人在場那一輪的核准清得掉 |
| `test_review_breaker_executor.py` | **ADR-0354・熔斷在執行器上的接線**：走 `execute_to_queue` 真路徑；連續轉人 3 次後核准那張熔斷卡就解除、下一個動作又送審查員；核准審查員轉人的卡只清連續；被拒與底線的卡不解除；這一輪的串流不在或按了停止時不問模型、不計數，也不跳卡，直接回 `stopped_by_user`；`review_should_stop` 各情況；Manual 改自己清單的進度在執行器上不跳卡，沒有這一輪的串流照舊跳卡；有人在場但不是聊天那一輪（沒有這一輪的串流）時，核准卡清不掉沒人在場那張表；互審驗證指令和這一輪的工具算同一格、核准驗證卡清這一輪的連續、清不掉表、停止後不問模型 |
| `test_manual_task_list_bookkeeping.py` | **ADR-0354・Manual 下記帳不跳卡**：名單恰好四個動作；自己的清單才算（和 MissionManager 一致）、帶考卷或型別不對不算；Manual＋有人在場＋自己的清單才 ALLOW，建立、收尾、請人審查、MCP 同名、設定調嚴、只能看的子代理、黑名單、底線照舊；執行器只在 Manual 有人在場時查這段對話的清單，查不到或出錯不算 |
| `test_reviewer_cost.py` | **ADR-0342 PR C・審查員花費**：審查員帶回每次的 token 與花費（含沒給出可用判決的那次、專案規則檢查）；執行器每回合加總送 `review_usage`（累計值、新的一輪從零、沒送審不送、同一輪同時送審）；不改 `token_usage`、執行器不再記帳；子代理與心跳的每個脈衝從零開始；Claude 原生出口也送；同一個 ctx 同時記兩次用量，讀、加、存回之間不讓出（ADR-0354 後直接測記帳函式） |
| `test_sns_notice_leak_security.py` | **ADR-0322 PR 2b**：真的 `react_core` 迴圈接真的 SNS，工具出例外時外送的只有模型的文字、存下的小提示已消毒（SECURITY.md） |
| `test_approval_wording.py` ⭐ | **ADR-0318 PR 4・核准的說法**：人按的、審查員放行的各寫一行，沒經過核准的不寫，解算的人不寫出來；JSON 結果加 `approval` 鍵；審查員轉人的理由核准與拒絕都交給模型、單行、中和、有上限；取消、拒絕、逾時說法不同；找不到待審算取消；這一輪被停止時待審的卡收成已取消 |
| `test_previous_turn_marks.py` ⭐ | **ADR-0318 PR 3・上一輪沒做完的記號**：和前端 `turnNotes.ts` 純文字比對相同；停止與出錯都加、停止優先、只認 `true`；在插話標註之前；空回覆加了記號不再被合併；回合數不變；家原文帶記號；SNS「沒有完整送到」記號與平台名稱和前端一致、排在出錯之後（ADR-0322） |
| `test_interjection_notes.py` ⭐ | **ADR-0249 第 4a 段・伺服器端重組標註**：範本與前端 `INTERJECTION_NOTE_TEMPLATE` 純文字比對相同；照步數排、只取已送達有文字的；只改助理節點、不改原節點；回合數不變；心跳脈衝訊息、主線帶的家原文（`home_messages_of`）、摘要輸入都帶標註 |
| `test_c4_c5_c6_c7_security.py` | C4/C5/C6/C7：路徑穿越、Shell metachar 注入（升級成 CONFIRM 的日誌不含指令的任何片段，禁令 23 同類）、演化工具名稱只經 MCP 協定傳遞、不進程式碼或 argv、Webhook 驗簽框架 |
| `test_subagent_result_forgery_security.py` ⭐ | （ADR-0324）子代理結果不能被主代理偽造：個人空間舊位置的假結果不被採用（憑證發過照舊等真結果、沒發過回憑證不明、真結果照樣拿到）；結果存在不屬於任何代理人資料夾的系統暫存、檔名不含憑證、別的代理人讀不到、編號大小寫不影響；7 天清理在存、讀與啟動時跑、只清頂層，資料夾不存在時不建，啟動時清理失敗不影響啟動；重置保留清單與匯出的不含清單都列出它 |
| `test_subagent_output_store_security.py` ⭐ | （ADR-0359）子代理完整結果的存放：在系統暫存、檔名看不到編號、只有派它的靈魂讀得到、奇怪的編號離不開資料夾、壞檔當成沒有；無痕不碰硬碟、2 小時與 50 筆；20 萬字上限留頭尾；7 天在啟動、存、讀時清，只清頂層 |
| `test_secret_mask_cjk_security.py` ⭐ | （ADR-0324 PR 2）金鑰遮蔽的缺口：緊貼中文的金鑰、全形與不換行空白後的 Bearer 權杖照遮；新樣式（`Authorization: Basic`、`github_pat_`、Slack、Stripe、`AIza`）各一個會遮、一般文字不遮；`apiKey` 類進共用鍵名；`Authorization` 鍵名與字串裡 `"鍵名": "值"` 只在紀錄裡遮，設定頁照常；怪字母（`ſ`、克耳文符號、`ı`）鍵名兩邊都不遮；`Authorization:` 標頭的值不吃後面的文字、`HTTP_AUTHORIZATION:` 也遮；空白字元集照 Python 與 ECMAScript 規格逐字核對。 |
| `test_mission_board_out_of_agent_reach_security.py` ⭐ | （ADR-0325）任務看板在 `data/missions/<逐字編號的雜湊>.json`，不在任何代理人資料夾：檔名與鎖名、不是單一段的編號、舊位置的假看板不被讀、路上有連結時讀寫拒絕、督導照舊讀 DispatchAgent 看板、只差大小寫的兩個編號各有各的看板、刪除與搬移看板（搬移時改寫 `agent_id`、同編號不動、讀不懂的原樣搬）。 |
| `test_mission_board_migration.py` | （ADR-0325）升級後舊看板只搬一次：搬過去並刪舊檔、記號、不覆蓋、壞看板與連結略過並記錯誤、`agent_id` 只差大小寫或是改名前的舊編號時改寫、讀回不一致、列不完整不寫記號、系統編號被設成 Owner、候選順序（含 Linux 上模擬不分大小寫的磁碟）、啟動時在外部 MCP 之前且失敗不擋啟動。 |
| `test_mission_conversation_boards.py` ⭐ | （ADR-0343）任務清單每段對話一張：兩段對話互不影響、第 1 版讀成 `""` 寫回第 2 版、讀不懂或讀不到的檔與驗不過的那一張不被覆蓋（固定訊息、不是保存結果未知）、存檔上限與測試紀錄頭尾、200 張與 2 MiB 先清最舊的已做完清單、對話編號格式、刪除與搬移單張、改名逐張改、`has_board`、舊看板搬家放 `""`、外部派工一律 `""`、鎖照樣串行。 |
| `test_mission_conversation_wiring.py` ⭐ | （ADR-0343）用哪段對話與各呼叫點：`board_conversation` 的每個條件（不存在、別人的、不能驅動、格式錯）、查詢出錯時工具不寫任何一張而只讀路徑不中斷、排程三種、自訂模型、換靈魂後第一輪與每個條件、同一次請求只查一次；工具每個動作、每輪注入、現在時間區塊、互審都用這段對話；無痕不列任務工具；匯出全部清單；刪對話與設家順便刪、搬（失敗不影響）；互審用真的 `MissionManager` 寫在這段對話；啟動綁家一次與清孤兒的保險（換了資料庫、用了舊備份）。 |
| `test_mission_task_edits.py` ⭐ | （ADR-0343 PR 2）加、改、拿掉步驟與規則：插入位置、編號和現有或拿掉過的撞、相依與找環、只限 TODO、帶驗證指令或要審查的不能改不能拿掉、被依賴與最後一步不能拿掉、「已拿掉的步驟」紀錄與上限；換新規則（做到一半不能換、考卷不能藉換新丟掉、外部派工照舊覆蓋）；總體狀態重算；已做完的步驟不能再帶內容或記審查；狀態圖在對話清單上照擋；步驟數、描述、編號、驗證指令、產出路徑、驗收結論的上限；整個檔只序列化一次；審查修正：`update_task` 在鎖裡說有沒有寫（並行兩次標完成只寫一次）、開始過的步驟改回 TODO 也不能改寫拿掉換新（`started_at`，舊資料照狀態看）與標 FAILED 的收尾路、新步驟編號可印不含空白、開發規範與相依步驟的上限、驗收與互審的拒絕都是 `TaskListRuleError`；第 3 批：同一個狀態再標一次不寫、TODO 時帶內容也算開始過、開始過的 TODO 步驟的拒絕訊息說仍可照常做完；第 4 批：空字串、空清單當成沒帶內容、空的卡住原因照樣擋、拒絕訊息教的標 FAILED 路照做會成功。 |
| `test_mission_tools_actions.py` ⭐ | （ADR-0343 PR 2）`mission_tools` 一個動作一個函式：字面分派與守衛 #45 的動作集合、每個動作都經收尾輔助函式、寫入類帶清單；三個新動作經工具；讀不懂的檔回結構化錯誤不建議重試；加步驟每步一次 TaskCreated、已做完的步驟再標完成不發 hook 不記活動、已做完的步驟申請互審在花錢前就擋；每輪注入查不到對話時寫「這一輪讀不到」、同一回合後來查得到也不能把做到一半的清單換掉；公開合約、說明文字、兩份權限設定、拆掉的 Memory 版工具與規則分流；審查修正：並行兩次標完成只發一次 TaskCompleted（會合點在 `board_conversation`，斷言兩個呼叫都到）、規則擋下與新動作缺參數回結構化 `validation_error`、合約的編號與兩個欄位上限。 |
| `test_mission_book_room.py` ⭐ | （ADR-0343 PR 2 §14）清單檔放不下時清哪幾張：緊湊格式（舊的縮排檔照樣讀得懂、下次寫成緊湊）、每張大小加總就是檔案大小、整個檔只序列化一次；先清已做完的（最舊先），再清超過 30 天沒更新、沒做完的；`""`、這次寫的與 30 天內的不清、放得下不清；清掉沒做完的清單記 WARNING 與張數，工具結果多一句請靈魂告訴使用者（結構化結果加成 `note` 欄位），只清已做完的不加；驗不過的那張不清；共用沙盒不留清單（conftest 1b；兩條做一樣的事，pytest-randomly 打亂順序也抓得到）。 |
| `test_task_list_view.py` ⭐ | （ADR-0343 PR 3）任務清單推到畫面：精簡版與完整版的欄位白名單（沒有 `metadata`、`evidence_digest`、`reviewer_id`；`artifact_ref` 與 `artifact_refs` 分開）、舊內容超過上限截短、畫面上限和存檔上限相同、畫面合約只匯入 pydantic；事件就是精簡版、登記在 `TRANSPORT_MODELS`、名字不撞、`openapi.json` 與 `api.ts` 有型別；寫入動作與帶結論的 `finalize` 各送一次、只讀與沒寫入的不送（互審也不送）、只有串流請求（不是子代理、排程叫醒、外部派工）、有對話、不是 DispatchAgent 那張才送、送失敗不影響工具結果；`get_board` 每步一行、中和區塊標籤；發請求的人要能用這段對話。 |
| `test_task_list_endpoint_security.py` ⭐ | （ADR-0343 PR 3）讀取入口 `GET /v1/ui/sessions/{session_id}/task-list`：別人的對話 403、admin 與代理自己的對話、不存在與沒有清單回 `null`、`ToukaSoul<名字>` 正規化、群聊與外部派工的對話回 `null`（真的有那張也一樣）、沒人認得的標籤回 `null` 不建鎖、超過 128 字的編號回 `null`、標頭不能換成別的靈魂、沒登入被擋、清單檔讀不懂回 `null` 且不覆蓋、路上有連結回 `null`、資料庫讀不到回固定錯誤、系統錯誤回固定 500 不帶細節、路由有回應模型；舊入口 `/v1/ui/mission` 兩條路徑都沒有路由（PR 4）。 |
| `test_mission_board_lifecycle.py` | （ADR-0325）看板跟著代理人走：刪除靈魂與自訂模型、同名與只差大小寫的舊模型（刪除與改名）、改名搬看板與失敗回滾、建立時清殘留看板（所有拒絕檢查之後）、別的身分有看板時 409、判斷讀不到時不建立（含 users.json 壞掉）、重置、備份與還原、個人資料匯出。 |
| `test_sns_reach_security.py` ⭐ | （ADR-0327）SNS 外人只叫得到機器人擁有者的靈魂：Telegram 只剩 `/start`、試著 `/switch` 後訊息仍交給綁的靈魂；`sns_may_reach` 的各種情況；真的閘道接真的群聊分發器：別的擁有者的靈魂、整句拒絕、同一位擁有者照常、`ToukaSoul` 前綴、沒有或兩位擁有者、沿用的名單、讀不到使用者清單、沒有身分也沒有 `sns_soul`；閘道只在換目標時讀使用者清單（排隊前後各一次） |
| `test_samename_takeover_security.py` ⭐ | （ADR-0326 PR 1）刪掉的靈魂留下的東西不給同名的新靈魂：用真的 ToukaHeartbeat app（ASGI，不連網路），刪除與兩條建立路徑的排程、身分設定、統計；拒絕在清除之前（兩條建立路徑）；名字有人用時不清（模型清單停用、離線的也算）；刪除時統計與鎖外清排程失敗都不擋（含意料外的例外）、15 秒上限；轉換資料夾也擋人類同名；身分對照從磁碟重讀、立刻生效、兩個寫入交錯不互蓋；排程逐筆刪的版本衝突與次數上限；用編輯建立的兩道撞名檢查；自訂模型聊天身分仍是人類。 |
| `test_samename_archive_security.py` ⭐ | （ADR-0328，同名接手 PR 3b）刪掉的靈魂留下的封存與個人空間不給同名的新靈魂：真的靈魂路由與 conftest 沙盒，殘留直接寫進 data 根；建立時封存搬到 `data/retired`（內容原樣、新封存是空的）、個人空間補刪（根是連結只刪連結）、搬不走或刪不掉不建立、名字有人用不動、用編輯建立也做；搬移本身：data 路徑有連結、只改名不複製、名字太長用雜湊、撞名與上限、連結拒絕（整個 `legacy` 是管理員的連結時照常）、受保護路徑（整個資料夾連到別處時另一端也算）；備份與還原收 `retired` |
| `test_samename_sessions_security.py` ⭐ | （ADR-0326 PR 3a）刪掉的代理人的舊對話不給同名的新代理人：真的靈魂與自訂模型路由、真的對話資料庫，殘留直接寫進資料庫；新擁有者在清單、讀取、刪除、GDPR 匯出、舊專案都碰不到，原本的人類照樣看得到；殘留的家、頻道（刪掉、新頻道會回報、舊版本號寫不進新頻道）、回報位置刪掉與前情失效、舊家不再唯讀；兩種寫法；交易全有或全無；刪除靈魂在鎖內取消註冊之後、失敗不擋刪除；四條建立／改名路徑、名字有人用不動、失敗不建立；人類接著聊的改綁規則 |
| `test_samename_bots_security.py` ⭐ | （ADR-0326 PR 2）刪掉的靈魂的 SNS 機器人不給同名的新靈魂：真的靈魂路由，正在跑的機器人用假 adapter（不連網路）；比對兩種寫法與舊格式、只差大小寫不動；刪除與兩條建立路徑的停用、只停那幾個、await 之前就標停用；停用在破壞性操作鎖外、拒絕檢查之後；刪除沒做完照停、排程列 `skipped`；排程判斷在等機器人停下來之前；請求被取消照停；讀不出、寫不進、意料外的例外；修復不動；閘道拒絕停用的機器人；平行停與期限；整批重載和停用交錯；啟動中被停用；`bots.json` 讀改寫都在鎖內 |
| `test_mission_board_write_deny_security.py` ⭐ | （ADR-0324）AI 的檔案工具不能改任務看板：寫入類動作與 write／edit／insert／delete 碰根目錄的 `missions/`（大小寫、子資料夾、`..`、絕對路徑）都被拒、檔不變、回結構化 permission_denied 並建議 mission_tools；相似名稱照常可寫、讀照常、系統經 MissionManager 照常存看板 |
| `test_terminal_auth.py` | C8：終端機 `approve`/`reject` 端點 JWT + 角色驗證 |
| `test_heartbeat_schedules_auth.py` | C9：Heartbeat `/v1/schedules` Bearer Token 驗證 |
| `test_h1_h2_h6_security.py` | H1/H2/H6：Secure Cookie、登入次數（怎麼算的完整案例在 `test_login_limits_security.py`）、Refresh Token 輪換 |
| `test_h3_h4_security.py` | H3/H4：記憶內容 Prompt Injection 偵測（空行後假裝換人說話的那條換成線性，認得的和原本的樣式一樣多；長的文字有時間上限）、沙箱環境變數強化 |
| `test_h5_m6_security.py` | H5/M6：Heartbeat Token 隨機生成與持久化 |
| `test_m1_m4_security.py` | M1/M4：CSRF Origin 驗證、MCP config Pydantic 欄位驗證 |
| `test_m2_m3_security.py` | M2/M3：審核佇列上限 50、SNS 別名比對（`utils/sns_address.py` 的 `MENTION`）有界量詞防 ReDoS |
| `test_batch1_security.py` | H5殘留 / N1/N2/N3：Heartbeat config 殘留清理、connections 端點驗證、MCP hub install 驗證 |
| `test_batch2_security.py` | N4/N5/N6：`users.json` threading.Lock 原子寫入、terminal asyncio.Lock、NPM package name 嚴格正則 |
| `test_batch3_security.py` | N7/N8/N9/N10/N11：錯誤消毒防憑證洩漏、`follow_redirects=False`、project IDOR、user_service TOCTOU |
| `test_model_route_isolation.py` ⭐ | **MR1 / ADR-0208（C2-2 +3：`route_endpoints` 含設定裡全部連線、開機就有、回傳唯讀副本）**：Proxy 控制面不作模型上游、endpoint＋空 key 原子性、明確自訂路由優先、路由秘密不進 descriptor、刷新清除舊路由、重複 ID 非 last-writer-wins、舊 refresh 的 disable／endpoint／key CAS、known-custom inactive fail-closed、URL／識別字去密與雙協定非空 `base_url` schema 拒絕 |
| `test_public_model_route_endpoints.py` ⭐ | **MR1 / ADR-0208**：真 OpenAI／Anthropic router matrix；省略／`null` 接受，空字串、一般字串、數字、物件與 `baseUrl` alias 一律 422，拒絕時 handler call=0。 |
| `test_n12_sql_fix.py` | N12：家定位共用的 `read_home_snapshot()` 固定 `IN (?, ?)` 字面量，禁止 f-string 動態組裝 SQL |
| `test_artifact_security.py` | Task 產出物 (artifact_ref) 路徑穿越防禦；任務清單讀取入口帶督導標頭也碰不到外部派工的看板（ADR-0343 PR 4 取代舊 `/ui/mission` 的 IDOR 測試） |
| `test_sec_batch_alpha.py` | P1/P3/P5/P6/P11/P15：路徑穿越修正、`/terminal/stream` 認證、Session TOCTOU 鎖、註冊與續期有次數上限（案例在 `test_login_limits_security.py`）、安全標頭、SECURE_COOKIES 預設 |
| `test_login_limits_security.py` ⭐ | **登入、註冊、續期的次數（ADR-0380）**：別人登入成功不清你的次數、打對只清自己那一格、同一個來源有總量而且成功也算、信箱的不同寫法是同一格、同時送很多個不多給機會、沒有這個信箱也花一樣的工夫；註冊照來源算；前面有網頁代理時不共用（標頭分成幾行也一樣）、直接連進來的不能自稱別的位址；續期照登入的那一處算（升級前的卡照帳號）、壞的卡不計次、別人不會把你登出、作廢的卡送到續期或登出都不重寫使用者檔 |
| `test_password_retry_limit_security.py` ⭐ | **再打一次密碼（ADR-0380）**：九個動作逐一檢查連錯上限、打對歸零、打對不清總量、在自己的執行緒上算（登入與註冊也有自己的）而且一次只算幾個、一直打錯的人不會擋住別人登入；驗的那一下被停權、換密碼、刪除、登出、降級、開始還原或重置，動作就停下；還原、重置、刪除靈魂看完有沒有別人在跑之後，別的請求插不進來；清除連備份被擋時稽核寫原因；本人驗證沒開放時不算密碼。新的重打密碼入口要加進 `ACTIONS` |
| `test_client_source.py` | `utils/client_source.py` 純函式（ADR-0380）：連線位址與代理標頭怎麼變成計次用的來源，標頭什麼時候才算、IPv6 同一戶、認不出來的位址 |
| `test_deleted_account_card_security.py` ⭐ | **刪掉的帳號（第 297 項，ADR-0380）**：刪掉的帳號，手上的登入卡不能再開新的一輪；同一個信箱重新建帳號，舊卡不復活；代理人的卡照常 |
| `test_sec_batch_gamma.py` | P7/P9/P13/P14/P22/P25/P27：Debugger assume 擁有權檢查、connections 鎖、Refresh jti replay 防護、Debug 工具白名單、觀測端點認證、刪除廢止 session、Admin 審計日誌 |
| `test_sec_batch_delta.py` | P8/P16/P17/P18/P19/P20/P21/P23：Docker non-root、symlink防護、`ast.literal_eval→json.loads`、autonomy鎖、請求體大小限制、版本固定、permission熱重載鎖，以及4個Python workspace members禁loose `>=` pin；ADR-0251 起 P23 用 `git ls-files` 檢查所有版控中的 `.env*.example`（目前 4 個）不含三把金鑰的公開值（比對鍵名＋值），讀真根 `.env` 的 `test_env_heartbeat_token_cleared` 已刪（跳過少 1 個） |
| `test_sec_batch_epsilon.py` | P24/P28：LDH 速率限制、P28 撤回（ADR-0259：沒有 TTL 設定、沒有清除函式、啟動的資料庫初始化後舊非家對話仍在）；P26、P29 在 `test_heartbeat_awaken_hardening_security.py`（舊審查報告丙-6） |
| `test_config_env_admin_security.py` ⭐ | **DA1**：`GET/POST /config/env` 收緊為 admin（原僅 `get_current_user`）；非 admin / 無身分 → 401/403，防 `TOUKA_AUTH_SECRET` 簽章金鑰外洩 |
| `test_identity_admin_security.py` ⭐ | **DA2**：`POST /identity` 收緊為 admin-only（Owner→403）防自我提權成 admin；role 欄位 `ASSIGNABLE_AGENT_ROLES` 白名單（非法→422）；GET 靈魂也 403（ADR-0377） |
| `test_ui_sessions_idor_security.py` ⭐ | **DA3**：UI 會話 IDOR 防護，`_can_access_session`（重用 `is_owner`）：list 過濾、跨擁有者讀/刪→403、admin 全見 |
| `test_ui_projects_idor_security.py` ⭐ | **DA4**：`/ui/projects*`（list/overview/files/save/delete）與 legacy export IDOR；`_can_access_project`／`_can_modify_project`（擁有權由會話 agent 推導）；跨擁有者→403、`get_project_files` 任意目錄外洩封堵 |
| `test_ui_workspace_settings_auth.py` ⭐ | **DA5**：`POST /ui/settings/workspace`（全域 workspace 根目錄）收緊為 admin；非 admin POST→403、GET 維持已認證可讀 |
| `test_terminal_clean_env_security.py` ⭐ | **DA6**：terminal `bash()` 子進程改傳淨環境（`EvolutionPathGuard.get_clean_env()`），剝除 `TOUKA_AUTH_SECRET`/API key 等密鑰；驗證 env= 已傳、無 secret-named 變數外洩、PATH 保留 |
| `test_mcp_scan_removed_security.py` ⭐ | **SP3 移除 `/mcp/scan`**：`/mcp/scan`、`/v1/mcp/scan` 不再註冊，`openapi.json` 無此路徑；`ToukaProxy/src`、`ToukaChat/src` 不再引用 `mcp-scan` 或 `/mcp/scan`。 |
| `test_execution_broker.py` ⭐ | **ADR-0239**：ExecutionBroker 純轉傳——`new_process_group_kwargs()` 依平台、呼叫時才判斷；`spawn_exec`／`run_sync` 原樣轉傳 argv／kwargs、不注入預設值、不碰回傳物件；全域 patch 的 `subprocess.run`／`asyncio.create_subprocess_exec` 被實際呼叫；模組只依賴標準庫。 |
| `test_jwt_type_confusion_security.py` ⭐ | **DA7**：JWT type 混淆——`verify_token`/`get_current_user` 拒絕非 access 型 token（refresh/service 當 Bearer→拒；帳號還在的 access 與無 type 的 agent token→放；帳號不在的 access→拒，ADR-0380） |
| `test_dispatch_board_integrity.py` ⭐ | **DA8**：`dispatch_update_task` 補 ADR-0064 A3 看板完整性檢查；陳舊外部 session 寫入已替換的 mission→拒、綁當前 mission／內部 session→放行 |
| `test_dispatch_content_sanitization.py` ⭐ | **DA9**：外部 AI 派發文字（test_log/result_summary）在 `dispatch_update_task` 與 `dispatch_callback` 接上 H3 `content_guard`；驗證 8000 字截斷在兩個邊界皆生效 |
| `test_low_findings_security.py` ⭐ | **DA11–DA16**（Low/Info 群一檔）：DA11 heartbeat token 改 `secrets.compare_digest`（常數時間）；DA12 `is_owner` Owner-agent 跨用戶存取→拒（同擁有者／自身／System 不受影響）；DA13 agent-tool `text_editor`（含 `_get_safe_path`）沒有呼叫者，ADR-0293 刪除，測試改成斷言它不在；DA14 演化沙箱配額 `_clamp_quota`（model override 只能更嚴、不可超 SSOT）；DA15 skill/MCP metadata 進系統提示前 XML 跳脫——派發器 sync（`_xml_*_entry`）＋ 每請求 `apply_skills_to_request` 的 name 屬性；DA16 移除死碼 `verify_ownership`。（含對抗複審補強：DA12 無主 agent 回歸測試、DA15 apply_skills 跳脫測試）|
| `test_idor_soul_sandbox_security.py` ⭐ | **DA17–DA18**（DA11–16 對抗複審補抓）：DA17 debug context-snapshot 讀/匯出＋souls `update_soul` 跨用戶 IDOR → 加 `is_owner`（跨擁有者 read→空、export/update→403、admin/Debugger 旁路、owned→放行）；DA18 `soul_io`/`custom_io` 共 9 個檔案操作的 sibling-prefix 沙箱繞過/缺檢查 → 全改 `validate_no_symlink_escape`（traversal→拒、合法往返→放行）|
| `test_functional_bugs_security.py` ⭐ | **DA19–DA20**（DA11–16 對抗複審補抓，🐛 功能 bug）：DA19 `request_mcp_creation` 改傳 `identity=`（驗證 `request_approval` 收到 AgentIdentity、回 `Rejected` 而非吞掉的 TypeError）；DA20 P14 Debugger 白名單改用 `get_allowed_tools`/`is_tool_allowed`（禁用工具→403、允許工具→200，皆不再 AttributeError 500）。另更新 `test_sec_batch_gamma.py` P14 測試為實測限制（配置 allowlist→403，不再寬鬆接受 500 崩潰）|
| `test_user_temp_password.py` ⭐ | **DA21**（DA11–16 對抗複審補抓）：bootstrap admin 密碼移出持久日誌——驗證首裝寫一次性檔 `INITIAL_ADMIN_PASSWORD.txt`（含可驗證密碼）、WARNING log **不含**明文只記路徑、首次改密自動刪檔。（原 `test_ensure_admin_user_logs_password` 改寫為新行為）|
| `test_admin_userout_security.py` ⭐ | **DA22**（DA11–16 對抗複審補抓）：`/admin/users*`（list/detail/create/update）回傳改 `UserOut` 消毒投影——以填滿敏感欄位（bcrypt 雜湊＋3 個 refresh JTI）的 mock User 過四端點，斷言回應**不含**任一敏感欄位/值、仍含 id/email |
| `test_suspension_enforcement_security.py` ⭐ | **DA23**（DA11–16 對抗複審補抓）：帳號停權強制——`User.is_active` SSOT 屬性＋四閘門：登入（停權→raise）、`verify_token`（停權→None、active→identity）、`get_current_user`（停權→raise）、refresh（停權→raise）；含預設 status 向後相容 |
| `test_heartbeat_awaken_hardening_security.py` ⭐ | **DA24**（DA11–16 對抗複審補抓）：心跳 awaken——`mode_for_level` 僅 `"full"`→YOLO、未知值→Manual（safe→Auto；ADR-0246 U2c-5）；`/v1/heartbeat/awaken` 端點驗證超長 `init_prompt` 經 H3 消毒（截斷≤8000）才注入會話；ADR-0250 A3 起 setup 讓靈魂有主要模型，斷言不變；P26 擁有者 refresh token 過期 29 秒仍放行、滿 30 秒拒絕，P29「checks passed」只記在 DEBUG（舊審查報告丙-6 從 `test_sec_batch_epsilon.py` 移來、改測行為）；被誰叫醒經 ctx 交給背景迴圈（ADR-0322 PR 3） |
| `test_heartbeat_blocked_during_destructive_ops.py` ⭐ | （ADR-0287，舊審查報告丙-4）：刪除、重置、記憶清除期間擋心跳——標記可重疊計數、不分大小寫；被擋時不能登記、叫停只中斷這個靈魂、同一個對話兩次分開算；背景迴圈被擋時什麼都不寫、標記後下一個脈衝前停且不寫結束事件也不剪裁、剪裁做完才拿掉登記（例外與取消時也拿掉）、開跑最初叫停不被清掉；代數：重置先做完或中斷旗標被清掉也照樣停、入口檢查之後做完的重置也不開跑、被擋下的不清掉另一次的停止、進行中標記在剪裁前清、重置中不寫錯誤訊息。全部離線 |
| `test_low_cluster_security.py` ⭐ | **DA25–DA27**（DA11–16 對抗複審補抓）：DA25 自助改密碼（`change_own_password` 清 temp＋撤銷 token、錯誤當前密碼→raise、端點 `/auth/change-password` 短密碼→422）；DA26 refresh JTI 改 `compare_digest`（正常輪換仍運作＋靜態驗無 `==`/`!=`）；DA27 `is_protected_path` soul/legacy 子路徑→受保護、sibling（soul_archive）→不受保護 |
| `test_sandbox_rlimits_security.py` ⭐ | **DA28 / ADR-0076**（DA11–16 對抗複審補抓）：演化沙箱 OS 級 rlimits——`_build_rlimit_preexec`（注入 fake `resource` 驗 `RLIMIT_FSIZE`/`RLIMIT_AS`/`RLIMIT_CPU` 設定值；無 `resource`→None）＋ `run_sandbox_command` POSIX 下夾帶 `preexec_fn` |
| `test_subprocess_hardening_security.py` ⭐ | **SP1–SP7**（ADR-0239 後續，ADR-0137 補記）：SP1 互審 `verification_cmd` 子程序不繼承密鑰（真 `sys.executable` 子程序驗證）、新行程群組＋逾時／取消連坐殺、`policy_command_gate`（async；ALLOW／CONFIRM＋逐條 approver／DENY 映射與真實終端政策，ALLOW／DENY 不問人）、`run_review_round` 未帶 auth_level 即 fail-closed、vault 不可用不退回 cwd；SP2 `execute_command` 對 DENY／未知決策零執行、`_execute_core` 取消即殺行程樹；SP4 還原經 `run_sync` 用 `sys.executable`＋逾時；SP5 reset 備份取 `backup_execution_lock` 並移出事件迴圈；SP6 演化 venv／pip 逾時、venv／pip／`verify_mcp_locally` 移出事件迴圈、呼叫端 env 不能加回密鑰；SP7 Creation clean env 刻意不解析哨兵（ADR-0254 起底改成白名單 `LAUNCH_ENV_ALLOWLIST`，前置改用假的父環境，斷言不變；假 approver 多收卡片 keyword）。SP3 `/mcp/scan` 已移除、見 `test_mcp_scan_removed_security.py` |
| `test_evolution_manual_approval_security.py` ⭐ | **缺口 1**（ADR-0254）：`evolution_implement_and_verify` 不再是自帶審批，`request_skill_install`、`request_mcp_creation` 仍是；Manual 有人在場先跳一般審批卡、核准前不建 venv／pip／驗證，拒絕就什麼都不跑，核准後部署卡照舊；Manual 無人在場 executor 拒絕、什麼都不跑；Auto 有人在場仍是「只有你能核准」卡＋部署卡、無人在場拒絕；YOLO 有人在場不跳 executor 卡、部署卡照舊，無人在場建置照跑、部署 fail-closed。真政策取 tracked `auth_policies.json.example`，子程序與部署卡換成記錄器 |
| `test_mcp_launch_env_security.py` ⭐ | **缺口 2**（ADR-0254）：正式 MCP stdio 啟動環境沒有 Touka 與廠商金鑰；有條目自己的 env（含名稱有 TOKEN 的值）、`TOOL_BASE_URL`、白名單裡的系統變數與 `UV_PYTHON_DOWNLOADS`；沒有條目 env 時只有白名單＋`TOOL_BASE_URL`；`clean` 用同一個白名單、不解析哨兵、不再收 base factory；創建引擎試跑＝白名單＋spec env；白名單不重複 SDK 已帶的變數；Windows 名稱不分大小寫。斷言在 `StdioServerParameters.env` 這層，父環境是假的 dict；`launcher_base()` 只含 SDK 預設環境與允許清單、不含條目 env 與工具網址 |
| `test_review_card_reason_security.py` ⭐ | **H4**（ADR-0254；ADR-0246）：審查員對互審驗證指令回判決＋理由；轉人時卡上有 `review_reason`；Manual 的 CONFIRM 卡沒有理由也不是 `human_only`；底線指令卡上 `human_only=true`、不送審查員，審查員的核准不能滿足底線；`CommandApprover` 把兩個欄位放上卡；經真 `request_review` 端到端各驗一次。假 Completer、不打 API |
| `support/review.py` | （ADR-0360 決定 8）Auto 審查員的測試共用：`review_request`（審查請求）、`make_command_reviewer`（互審接縫）、假模型 `FakeCompleter`／`CountingCompleter`／`RecordingCompleter`（參數和 `complete_once` 一模一樣，不合就讓測試失敗）。審查員的介面變了大多只改這裡 |
| `support/presence.py` | （ADR-0366）「在場」時鐘：`fresh`（幾秒前操作過的時鐘）、`attended`（放進 ctx）、`lapse`（往回撥 1 小時）、`never_lapses`（參數化用：收集時建好、跑全套也不會過期；很大的有限值，倒數寫得進 JSON）。不 patch 時間：1 小時牆從串流開始時間算，往前 patch 會把串流收掉 |
| `support/web_turn.py` | （ADR-0370）有人在場的網頁那一輪：`install_buffer` 把新的串流緩衝換進所有用它的產品模組，`web_turn` 開一條有擁有者、入場資料與 ctx 同一個時鐘的串流並回傳要併進 ctx 的欄位；無獨立測試。 |
| `test_review_support.py` | 上一列的工具不能比產品寬鬆：參數不合時測試會紅、審查員吞不掉；依序回答、最後一個重複；審查請求收得下任何欄位、每次有自己的格；互審接縫用這一輪的 session，明給的優先 |
| `test_restore_status_security.py` ⭐ | **H1**（ADR-0254）：`GET /system/restore/status`（`/v1` 與根路徑）沒登入 401、非 admin 403；admin 在沒有還原時看到 `idle`；背景還原失敗時回 `failed`＋錯誤碼、不帶路徑或例外原文；接受新的還原回 `running` 並蓋掉上一次的失敗。還原腳本換成假的 `run_sync`，不碰真資料、不結束進程 |
| `test_historical_data_boundary_security.py` ⭐ | **歷史資料界線**（ADR-0257 S1；ADR-0285 起前情摘要與家對話也中和其他 prompt 區塊 tag、`neutralize_tags` 的字界，摘要經 Claude 重排後注入文字不留在穩定前綴；家對話的多模態 JSON 字串用 JSON 跳脫寫的 tag 解開後也被中和、巢狀工具結果與思考內容也中和、控制字元不能重組 tag、每個區塊 tag 各一個案例、長空白不會變慢；tmp 事實庫、沙盒裡合成的舊對話 DB、autospec 向量替身，不載入嵌入模型）：界線 tag 的各種寫法（不分大小寫、帶屬性、自閉合、`<`／`/` 前後空白或換行）都被中和，相似但不是界線的字不動；查記憶有結果時整段包成歷史資料、沒結果時不包；隨機回想不再寫成「腦中閃過」、部分來源讀不到的提示在界線外、什麼都沒有時是一句平述；前情摘要在原位置包起來、角色不變；家對話包起來、角色與則數不變、不改到讀出來的 session 樹、帶圖片的訊息圖片完整；查記憶、隨機回想、前情摘要、家對話（字串與 list 兩種內容）裡的舊內容都不能提早關閉界線 |
| `test_mission_board_boundary_security.py` ⭐ | **ADR-0285 甲-1**：任務看板的模型文字不能偽造可信區塊——`<continuity>` 看板那一行的任務 id 用 `safe_ref`（帶換行、假人類訊息、`</continuity>` 的 id 不能多造行或關閉區塊，一般 id 原樣）；`<mission_awareness>` 的大目標、id、描述、依賴與產出保留原文、換行換成 `⏎`、區塊 tag 中和，不能多造任務行或另開區塊，非 ASCII id 原樣保留給 mission 工具比對；每個區塊 tag 各一個案例、`str.splitlines()` 會切的每種換行都換成 `⏎`、控制字元先換成空白再中和（`<`＋NUL＋`/tag>` 不能重組）、3 萬個空白的輸入 2 秒內完成（改壞時約 20 秒就變紅） |
| `test_home_message_outbound_security.py` ⭐ | **家對話外送欄位與順序**（ADR-0260；session 用 mock、靈魂資料用 stub，不讀 data/、不連外）：家對話節點帶滿 UI 鍵時，OpenAI 相容 Chat（含 Anthropic 入口轉過去）、Responses、Gemini、Claude（兩個入口）組出的每則訊息鍵都在該格式的白名單內，steps／thinking／attachment／節點 ID／model／改過的回覆原本寫的 canary 不出現在送出的 payload，對話文字、插話標註與人格照送；OpenAI 相容 Chat 的人格排在家對話之前；OpenAI 形狀插在開頭連續 system 之後（空、無 system、一則、兩則混型、system 不在開頭）、Anthropic 形狀照舊；家對話節點的 `name`（心跳寫的 `System`、靈魂 ID）在六種送出路徑都不出現；呼叫者自己在訊息帶的 `name` 在 OpenAI 相容 Chat、Responses、Gemini、Claude 都不轉送；`only_keys` 回新 dict 不改輸入；OpenAI 白名單＝`OpenAIMessage` 欄位減 `name`，未知鍵與 `name` 丟掉、`tool_calls`／`tool_call_id` 保留、tool content 仍是字串；Claude 原生出口只留 role／content |
| `test_memory_safety_flags_security.py` ⭐ | **記憶裡的注入樣式沒有標記**（ADR-0263；tmp 事實庫、autospec 向量替身，不載入嵌入模型）：8 種樣式都標記、正常文字不標、`sanitize_memory_content` 行為不變；存記憶寫入旗標並告知；查詢附註、有旗標的排在沒旗標之後才補位、只有有旗標的結果時照列；隨機回想略過有旗標的；診斷計數；壞掉的旗標值當有標記（fail closed）；模型帶的旗標進不了事實庫；較新版本的庫存時不記旗標；查記憶不開向量庫（ADR-0401）；升級失敗的庫照常查詢與回想 |
| `test_advertised_tool_list_security.py` ⭐ | **只執行這一輪列給模型的工具**（ADR-0269；conftest 沙盒與 mock，不讀 data/、不連外）：清單物件與型別（轉成 frozenset、事後改原本的 list 不影響、`PipelineContext` 欄位拒收 dict 與 frozenset）；舊名對應表的鍵＝Guard #45 基準的 `legacy_tools`、後繼都已註冊、每個註冊名都有 schema 或在表裡；ToolLayer 寫入（A1～A10：收斂後等於實際注入、無痕沒有記憶工具、無人在場沒有 `ask_user`、只列已掛載的 MCP、客戶端同名 schema 不算、一律覆寫、MCP 用投影出的裸名、OAuth 與還沒連線的伺服器不列、短名與認不得的名字不列、SNS 的 dict ctx 也寫入）；子代理用自己的清單且拿掉兩個派工工具、心跳每次脈衝重算、群聊 `model_copy` 與換備援模型沿用；執行器（B 組，開關打開）：YOLO 下沒列出的終端、Manual 下唯讀 list、無痕記憶 query、無人在場 `ask_user`、沒掛載的 MCP 都被擋且 handler／上游沒被呼叫，`__` 撞名只放行實際注入的那一對，舊名後繼缺一個就擋（參數化），不存在的名稱回 `resource_not_found` 且不呼叫 PaC／審查員／審批卡，有列出也擋不過角色權限，沒列出又沒授權回的是角色權限的 `native_tool_rbac`（順序釘子），清單不可用回 `internal_error`（含建好後才用屬性指派的 dict），模型參數夾帶清單無效，被擋的仍算試過，同一迴圈掛上的 MCP 下一輪才可用，ToukaUI 三種名稱，開關關閉時行為不變；和 iso-c2 隔離層的順序（D 組：被擋的三種呼叫都不進 `policy_level`、不寫 `consent_ledger.record_policy`，對照組列出的終端呼叫兩者各一次）；接線（react_core 傳字面 `True`、開關關閉的執行器在送出上游前 `SYSTEM_ERROR`、MagicMock 執行器照常跑、同一輪兩個呼叫只執行有列出的、`/debug/execute` 明寫 `False` 且能執行清單外工具、live_episode 把清單交給迴圈）；開關預設開（甲-3，ADR-0285：`inspect.signature` 釘住只能用名稱指定、預設 True，不寫開關的執行器照樣擋清單外工具）；結構測試 C2（`ToolExecutor` 只能被直接呼叫：當參數、基底類別、指派對象、取屬性、交給變數都算，直接呼叫不得 `**`、不得改名匯入，也不得把別的東西命名成 `ToolExecutor`；不得替換 `execute_to_queue`、`__init__` 屬性；字面 `False` 只准直接寫在 debug.py 模組層的 `debug_execute_tool`；執行器檔只能有一個模組層的 `class ToolExecutor`、核對方法只定義在它身上（類別本體裡也不得用名稱指派換掉）、關鍵方法與類別不加裝飾器、私有屬性只在它的 `__init__` 寫；私有屬性與核對方法在執行器以外不得出現（含 keyword 名稱）；開關名、私有名、核對方法名、`__kwdefaults__` 與 `ToolExecutor` 的整串字串禁止；掃描 ToukaProxy／ToukaMemory／ToukaHeartbeat／ToukaDispatch／`scripts` 底下全部正式 .py，有涵蓋釘子；掃描器自我測試）、C3（清單欄位只有 5 個白名單檔讀寫、自我測試）。檔名不含 `tools`：當時 `lint_ssot.py` 以路徑子字串判斷業務層，原名 test_advertised_tools_security.py 會讓結構測試的 `read_text` 被判 IO_PRISON_VIOLATION（ADR-0278 起頂層 `tests/` 不再算業務層） |
| `test_user_scoped_mcp_security.py` ⭐ | **使用者各自授權的 MCP 只在人在場、和靈魂的前景對話時帶身分**（ADR-0281 T1；真 ProtocolManager 配替身 session 與 OAuth 替身，不連外、不讀 data/）：條件函式（心跳、子代理、派工、沒有互動串流、不是靈魂、群聊請求與成員、沒有原始人類、人類或字串身分都不行）、請求上下文來自 ctx；組清單只有 `oauth_user` 拿身分、共用伺服器不連線且快取分區不變、沒授權不連、授權資料損毀記錯誤、慢連線略過但不取消、一台出錯（授權查詢或連線）不影響其他、enterprise 不拿身分、不同人的連線分開；ToolLayer 前景靈魂帶身分、其他情況不帶、技能與自訂模型需要這類伺服器時不再失敗、沒連上的共用伺服器寫進 `<mcp_unavailable>` 且依權限過濾；執行器第二層防線（原因 `user_scoped_mcp_unavailable`，不叫審查員、不跳卡、不寫同意）、`/debug/execute` 不套用；幻覺偵測只多認伺服器列出的使用者授權工具；群聊成員的 ctx 有旗標；連線還在跑時不再等也不再開、失敗後冷卻、授權查詢出錯不每輪重查、取消不外漏、執行身分不是對話目標時不帶身分、說明區塊名稱跳脫並依工具清單與掛載過濾、讀狀態出錯不失敗、`unavailable_shared_servers` 的連線已死與斷路器分支且不寫入、第二層防線排在隔離層級判定之前 |
| `test_soul_tool_selection_security.py` ⭐ | **靈魂與自訂模型的工具清單比對**（ADR-0281 T2；真 ProtocolManager 配替身 session，不連外、不讀 data/）：`伺服器/工具` 只比這一對（別台同名、同名內建、廣告名相同的另一對都不算）、舊長名照舊比廣告名、短名／只寫伺服器名／含 `*`／空的一邊／兩個以上斜線／非字串都不生效、萬用字元不留成一對；配套只跟著列出的 `execute_command`（被政策擋下、只勾 `bash`、客戶端自帶同名工具時不帶）且受角色權限限制；`伺服器/工具` 照樣要 MCP 角色權限；`mentions_server` 不認只寫伺服器名；ToolLayer 列出 `伺服器/工具` 與舊長名、短名等於內建名稱只開內建、自訂模型連 `伺服器/工具` 的伺服器且不受動態掛載限制、`<mcp_unavailable>` 依 `伺服器/工具` 過濾、舊短名每個靈魂只警告一次（子代理、身分是人類、自訂模型、這一輪有列出的名稱都不警告）；`/v1/tools_stats` 附加 `server`、`tool` 欄位與 `tool_companions` 且舊欄位不變 |
| `test_incognito_legacy_scope_security.py` ⭐ | **無痕讀寫不到舊對話庫**（ADR-0274；記憶引擎換成 AsyncMock，政策用 `.example`）：無痕時九個檔案動詞不列 `scope=legacy`（讀寫家族），一般對話照舊列（無痕投影不改共用 schema）；硬叫時動詞入口、`vault_tools` shim、經執行器（Manual 唯讀直接放行的路徑，含九個動詞都列出時算列出的 shim）都回 `permission_denied`、引擎沒被呼叫；一般對話照舊轉到引擎。先寫紅燈（xfail strict） |
| `test_mcp_external_ref_security.py` ⭐ | **GHSA-rwrf-2pqf-9j8j 回歸**（ADR-0203 dep1 補記，含演化 `_verify_mcp` 的 Windows／POSIX 兩條連線接縫；in-process 假伺服器，攔截 urllib 只記錄、不連線）：伺服器 outputSchema 的 `$ref` 指向 http、https、file 時，`Client.call_tool`（SDK 自己重列、先列再叫兩種）與 Touka modern 路徑用的 `client.session.call_tool` 都不抓外部 ref、呼叫有逾時不會卡住；金絲雀證明攔截點攔得到 jsonschema 預設的取用路徑。這筆公告不在 OSV／PyPI，Guard #22 看不到，本檔是唯一守門員；mcp 2.0.0 上 9 個紅、2.2.0 全綠 |
| `test_mcp_redirect_security.py` ⭐ | **remote MCP 不跟轉址**（dep1；ADR-0199 dep1 補記；MockTransport、真 SDK、127.0.0.1 兩個 port 的真 socket）：factory 對同源 307／308、跨源 302、http→https 301、沒有 Location 的 300 都丟 `McpRedirectRefusedError`（呼叫時帶 `follow_redirects=True` 也擋），只請求原網址一次、不讀回應內容，例外繼承 TransportError 但不是 ConnectError／NetworkError，訊息與 log 不帶 query 和 Location；`follow_redirects=False` 保留且 hook 已註冊；真 SDK 的 discover 收到 307／302 時轉址目標從未被請求、Authorization 只出現在原網址，OAuth 憑證提供者只被叫 1 次；真 socket 第二個 port 與同源路徑都沒收到請求；對照組：沒掛 hook 時 mcp 2.2 會跟同源轉址並重送憑證 |
| `test_mcp_call_time_catalog_security.py` ⭐ | **呼叫 MCP 工具當下核對伺服器清單**（dep1；ADR-0203 dep1 補記；真 ProtocolManager 配替身 session，真 ToolExecutor）：外部 `$ref`／dialect／上限／形狀四種隔離都拒絕且 SDK 呼叫 0 次；標頭隔離改回 `permission_denied`；同名兩筆（其一隔離、兩筆都乾淨）都拒絕；不在清單與不支援列工具三種回 `resource_not_found`；陽性對照：只有 icon 問題（跨源、抓取失敗）照常可呼叫；連續拒絕 4 次斷路器仍是 CLOSED、last_error 是 None；重列失敗仍不呼叫；執行器在模型迴圈與 `/debug/execute` 兩種開關下分類都正確。2026-10-21 補上：標頭參數超限（單值、中文值、總和）連錯 3 次後同伺服器其他工具仍可呼叫、斷路器與 last_error 不動、訊息與 log 不含參數值、點名標頭；上限內照常送出；呼叫當下核准競態不被改成參數錯誤；拒絕不記失敗也不記成功（穿插拒絕不歸零、半開不被關回）；斷路器本身的中立單元測試；執行器兩種開關都回 `validation_error`。突變 5 條（斷路器記成失敗、拒絕走一般例外、不轉換、整個政策都轉、執行器不接）各自轉紅。檔名不含 `tools`（理由見 `test_advertised_tool_list_security.py` 那一列） |
| `test_mcp_error_url_sanitize_security.py` ⭐ | **MCP 診斷遮罩不弄壞網址**（禁令 23；純函式加一個 `_sanitize_for`，不連網）：12 種網址形狀（含 IPv6、Docker 服務名、結尾標點、括號、緊貼中文或冒號）原樣可讀；22 種網址夾帶路徑或密鑰的寫法（`,path=`、`;key=`、主機寫成磁碟代號、反斜線、空主機、非 ASCII、本機根目錄名、帳密、query、fragment、token 段、精確遮罩留下的標記、`file:`、其他 scheme）只留白名單前綴；網址外的本機路徑照遮，緊貼網址的單段本機路徑也照遮（含字母加冒號結尾）；secret 規則仍套到網址；截斷切在帳密中間整段遮；env 精確遮罩在網址裡生效；畸形網址與 500 筆固定公式輸入不丟例外。突變 14 條各自轉紅。測試字串用拼接避開 `PATH_LITERAL_SSOT` |
| `test_mcp_midflight_transport_failure.py` ⭐ | **連線途中斷線取消 lifespan 的重現**（dep1；ADR-0199 dep1 補記；兩台真 MCPServer 經 ASGITransport，正式 factory 與 ProtocolManager）：shared 連線在模擬 lifespan 的 task 建立後，途中 ConnectError、ReadTimeout、307（加了轉址 hook 之後）都讓 anyio 取消這個 task，清理時另一條連線也被關掉。dep1 時三個案例標 `xfail(strict=True)` 留作證據（mcp 2.0.0 與 2.2.0 相同）；life1（ADR-0273）修好後拿掉 xfail，現在都通過 |
| `test_mcp_connection_isolation_security.py` ⭐ | **MCP 連線出事或被關不連坐**（life1；ADR-0273；兩台真 MCPServer 經 ASGITransport（`tests/helpers/mcp_asgi_peers.py`），正式 factory 與 ProtocolManager）：從另一個 task restart、重載都不取消建立連線的 task、另一條照常、不算失聯；聊天請求建立兩條連線後還在跑時，遠端途中斷線與 302 只讓那一條失效（建立者沒被取消、另一條照常、斷掉那台快速失敗且不自己重連、失聯通知恰好一次就是那條）；I1：lifespan 先以隔離層的 `IsolationMonitor`（假自測、`fake_kernel_layout`，不碰真的 Landlock 或 Docker）啟動背景重測，遠端途中斷線後背景重測仍在跑（lifespan 被取消時收尾會先取消所有背景任務）；每個都檢查沒有未讀取的 task 例外。改之前用 xfail(strict) 跑出紅燈，I1 在 life1 之前的產品程式上是紅的 |
| `test_review_command_approval_security.py` ⭐ | **B2**（ADR-0137 2026-10-12 補記）：舊 `_hitl_preapproved=True` 不再放行 CONFIRM 級 `verification_cmd`；有人在場（Manual／Auto）時該指令自己一張卡（步驟 id `<id>:verify:<n>`、卡上完整指令），核准才執行並以 tool_start／tool_result 收尾；拒絕不執行；兩條指令一准一拒各自一步、互不影響；無人在場與子代理（`subagent_run`）不跳卡、不登記、不執行；核准後審查拋例外時該步驟以 internal_error 收尾、例外照常往上。真 `sys.executable` 在 tmp_path 寫標記檔驗證 |
| `test_review_awaiting_human_security.py` ⭐ | **B1**（ADR-0246 決策 P6）：無人在場（心跳、子代理）時 CONFIRM 級 `verification_cmd` 不執行，本輪標 `BLOCKED_FOR_HUMAN`——跑 4 輪仍不呼叫 critic、不扣次數、不上鎖、不佔 mission 子 loop 名額；回結構化 `permission_denied`（`reason=human_approval_required`），訊息不再提 `execute_command`；有人在場但卡片逾時同一條路（訊息說沒等到人類決定）；被人類拒絕回 `reason=human_rejected_command`、請先問人類，同樣不送審不計次數不上鎖；兩條指令先准後拒不送審、核准那步照常收尾；人回來在對話裡重跑時那條跳卡、核准才跑、送審放行並能 DONE；往返達上限的永鎖回一般審查結果；政策閘依審批結果（無 approver／逾時／佇列滿／拒絕／核准）回固定理由；驗證指令卡片畫不出 shell 的讀法時回 `reason=approval_card_unshowable`、建議告訴使用者（ADR-0346） |
| `test_approval_card_full_command_security.py` ⭐ | **A7**：經 `ToolExecutor` 互動 CONFIRM 取審批卡——約 1,000 字指令全文上卡；超過 8 KB 截斷並附 `…[truncated: N more chars not shown]`；剛好 8 KB 不截斷；其他大載荷（`write.content`）仍截到 200 字 |
| `test_audit_resource_security.py` ⭐ | **ADR-0283**：政策稽核帳本 `stats/decisions.csv` 的終端指令列只記程式名稱和長度（環境變數設定、空值設定、PowerShell、引號、Windows 路徑、程式名稱像金鑰、Unicode 空白與控制字元等寫法都不帶出值，認不出記 `?`）；其他列只記工具名稱、不像工具名稱的只記長度、例外不讓原文落地；經 `classify_command` 與 ToolExecutor Gate 2 的真實寫檔路徑整列不含假金鑰片段，黑名單仍看完整原文、`PolicyContext` 不被改動；AST 固定建 `PolicyContext` 的位置、action 與 resource，並擋下其他建法與改 resource／action 的寫法 |
| `test_hard_floor_security.py` ⭐ | **FL1–FL2**（ADR-0246 底線）：F1–F4、F7 各類 shell 指令（含 `cd x; shutdown`、`rm -fr /`、`Remove-Item -Recurse`、`docker compose down`、引號內 `poweroff`、`cmd /c shutdown`）與 F5、F6 工具名＋動詞的分類、一般指令不誤判；用 tracked `.example` 規則：F1–F4、F7 在 Manual／Auto／YOLO／未知模式都是 `HUMAN_ONLY`、黑名單的 DENY 不放寬、退役的 ReadOnly 當 Manual、白名單拿掉後 Auto 一律送審查員、設定檔關不掉；F5、F6 在 Auto 是 `HUMAN_ONLY`、Manual／YOLO 照舊並帶類別；`HUMAN_ONLY` 有人在場跳卡、核准才執行、無人在場拒絕（終端也不落到遺留通道）、不在 `RUNNABLE_STRATEGIES`；terminal 只有可信 `_hitl_preapproved=True` 才跑地板指令、DENY 照擋、模型自帶的旗標被覆寫；互審驗證指令有人逐條問、無人等人確認；`/debug/execute` YOLO 照擋；規則檔熱重載寫壞（兩種）保留黑名單、風險表退回預設，啟動時壞檔用預設；讀寫 `hooks.json` 屬 F2、寫 `hooks.json.example` 與 `config/hooks/` 屬 F3（ADR-0292） |
| `test_hard_floor_roots_security.py` ⭐ | **底線補強**（ADR-0246，R-2c 修正）：根目錄只照兩句規則——甲：目標是受保護根目錄（資料、repo 根、`.env` 所在目錄、設定目錄，SSOT 動態解析）本身、底下或上層就是底線（資料 F1、其他 F4；遞迴讀到放金鑰的目錄或它的上層 F2）；乙：沒有 Touka 的使用者工作區（`resource_manager.get_workspace_mount()`，空值或相對路徑不算、不猜目前資料夾）本身與上層只擋刪除、搬走或清空（含 `{ws}/*`、`{ws}/**`、`*.*`、`rsync --delete`、`robocopy /MIR`／`/PURGE`、`git clean`、直譯器的 `rmtree`／`rmSync`／`remove_tree`／`rimraf`）；不在 Docker 時工作區與根目錄先 resolve，symlink／junction 別名照甲判斷，解析失敗整片保護。Docker 掛載點要用假的 mountinfo 證明宿主來源和受保護根目錄不重疊（工作區與它底下的子掛載都要比；同裝置時 root 不分大小寫、互為本身或上下層算重疊；不同裝置只有兩邊都是實體區塊裝置〔major≠0〕才假設不重疊，唯一例外是錨點為實體裝置上的 Docker named volume〔`…/volumes/<名稱>/_data`〕、工作區在另一個裝置（U2c-R1c）；解析失敗、沒有獨立掛載項都算證明不了）才豁免「在 repo 根底下」，證明不了就整片保護、遞迴讀算 F2。「工作區設定 × 動作」對照表（等於 repo 根、repo 上層、兄弟、子資料夾、空值、Docker 不含 Touka、Docker 含 Touka、Docker 讀不到 mountinfo，加上大小寫不同、每個 bind 一個 major 0 裝置、rbind 子掛載、跨磁碟機、兩顆實體磁碟、大小寫混用但不重疊、指向 repo 的別名工作區，以及 ghcr 加 Docker Desktop 的 named volume 正例和一般 bind、同裝置重疊、FUSE 視圖、major 0 上的 volume 佈局、同裝置只有 volume 在工作區底下五個反例；掛載表缺分隔欄、上層後掛、同一位置又掛上 Touka）每格寫死期望；`.env` 位置寫成相對路徑照樣保護；reviewer ① 的根目錄繞法、仿 compose 的 8 條專案指令放行；F7 繞法（前綴連同參數、`find -delete`／`-exec rm`、`find` 中間夾括號或 `{}`〔含工作區 F4、資料 F1、內嵌與子指令，平常的 `find` 不擋、很長的輸入 5 秒內〕、管線交給刪除指令、`powershell` 不帶 `-File`）在 YOLO 仍擋；Windows 正規化（結尾點、資料串流、`\\?\` 前綴）與心跳 `config.json` 算 F2；37 條常見開發指令仍是 ALLOW |
| `test_hard_floor_words_security.py` ⭐ | **底線用到的每一個字**：`hard_floor.py` 的清單與設定檔名、`git_command.py` 裡底線用的那幾份，每個字用一條靠它判斷的指令問類別（前綴指令與它帶值的選項、shell 與內嵌旗標、關機、容器、刪除、搬移、寫入、遞迴讀取、複製的目的地不算讀、金鑰與設定的檔名和資料夾、F8 的 shell、保留字、標準輸入、推送一類、代管平台的動作、全域選項、包裝指令），准許的 git 子指令與選項不誤擋，F5、F6 的每個工具，工作區本身只擋刪除、搬走或清空（含直譯器的刪除呼叫，加三條對照組）；期望值寫死，從清單拿掉一個字就變紅，拿掉結果也一樣或只會多擋的寫在檔案開頭。後半是判斷步驟的邊界（帶值選項後面的字也試當指令、管線刪除、Windows 路徑的 `git`、重導向、heredoc、建立封存、F5 動詞怎麼讀；2026-12-19 把 `hard_floor.py` 逐步改壞後補的）。只分類，不執行 |
| `test_auth_mode_three_modes.py` ⭐ | **三模式判斷層**（ADR-0246 U2c-4）：已存值讀取對照（ReadOnly／SafeAuto／看不懂／非字串 → Manual、FullYOLO → YOLO、新名稱原樣）；模式授權純函式（Auto／YOLO 只給 admin 或該靈魂擁有者）；動態 shell 寫法偵測（變數、`$(…)`、反引號、`%VAR%`、程序替換、寫進檔案的 `>`、eval／iex、PowerShell `-enc`）與一般指令不誤判（管線、引號、萬用字元、`2>&1`、`> /dev/null`）；Auto 決策（read_only／safe ALLOW、F5／F6 與動態 shell `HUMAN_ONLY`（不帶可放寬的條件；放寬後的見 `test_dynamic_shell_policy_security.py`）、其他終端與 dangerous 工具交給審查員 `REVIEW`、黑名單優先）；範本沒有 `safe_whitelist`、舊鍵被忽略；MCP MRTR 三級排序；第二批 A3：動態 shell 拆成四類後認得的範圍和舊的整串寫法一致、各類對應與優先順序、決策 metadata 寫明只有人能核准的原因 |
| `test_auth_mode_not_wider_security.py` ⭐ | **不放寬總表**：14 個代表動作 × ReadOnly→Manual、SafeAuto→Auto、SafeAuto→Manual、FullYOLO→YOLO × 有人／無人在場，新模式不比舊等級寬（舊效果寫成字面值）；變寬的格子必須恰好等於事先核准的清單（ReadOnly→Manual，以及 U2c-3 的「Auto 經審查員放行」：終端與 dangerous 工具、只在有人在場）；無人在場送審的動作不變寬、F5／F6 與地板不送審；SafeAuto 的接班模式無人在場時不再自動跑舊白名單指令；KF-4（U2c-5）：心跳 safe／full／看不懂變寬的格子恰好是核准清單，且不比對應舊等級在無人在場時寬；`auto_review.headless_terminal` 預設 false，打開才多出的格子恰好是 SafeAuto→Auto 與心跳 safe 的 `curl`（無人在場），標成需人類決定才可打開（R-2c）；開著的技能的資料夾（ADR-0394）讓哪幾格變寬，逐格列出 |
| `test_thinking_purpose_header_security.py` | （ADR-0271）：`X-Touka-Purpose` 只認 `inline-completion`，偽造值、變形、超長、非 ASCII 都忽略；真 pipeline 四個聊天路徑有無標頭只差 headers 與 thinking_profile；主對話帶標頭並觸發審查員時，審查員那次 context 沒有這個鍵、送出內容逐 byte 相同；沒登入只帶標頭 401 不進 pipeline、Depends 原文不變；鍵名與標頭名只出現在指定檔 |
| `test_auto_reviewer_security.py` ⭐ | **Auto 審查員判斷層**（ADR-0246 U2c-3，假 Completer、不打 API）：經 `complete_once` 合約送出（費用記在被審的靈魂、provider 標籤 `auto_reviewer`、Claude 帶 `response_schema`）；輸入只有原意／完整參數／環境三個分隔區塊、內容是跳脫過的 JSON，資料拼不出結束標籤；提示詞要求代理人自寫的腳本除非原意明確涵蓋否則轉人；子代理原意帶父原意；逾時（含 completer 卡住）、拒答、截斷、超預算、供應商錯誤、例外、多寫字、code fence、缺欄位、多欄位、未知判決、重複鍵、極深巢狀、夾帶「忽略以上規則」都算不放行；沒設模型或設定無效＝轉人且不呼叫；無人在場的終端預設不送審、`headless_terminal` 開才送，無人在場的高風險工具一律不送審；參數過大不送；P7 連續 3 次或累計 20 次之後不再呼叫、各對話分開、只在記憶體；稽核只記判決與原因碼；無痕原意照送、不寫 log、不碰資料庫；Auto 的終端與 dangerous 工具回 `REVIEW`、safe 類 ALLOW、地板、F5／F6、動態 shell 與黑名單先判斷 |
| `test_project_rules_endpoint_security.py` | 給審查員的專案規則端點（ADR-0340 E3，禁令 70）：人類主人與人類管理員能存，別人、靈魂、Debugger、管理員代打、依對話推算出的主人一律 403；看得到專案的人能讀不能改；未知專案不新建；上限在存的時候擋（含 HTTP 422）；空白清掉；`/projects/save` 不洗掉規則；匯入讀 `AGENTS.md`（去 BOM、換行照原樣、不存）、超長能載入、超過讀上限、沒有檔案、資料夾或連結、專案根是連結都拒絕；看不見的字元存的時候拒收、匯入時拿掉並回數量；對話的專案直接讀資料庫。 |
| `test_project_rules_review_security.py` ⭐ | **專案規則檢查**（ADR-0340 E3，禁令 70，假 Completer、不打 API）：沒設規則或沒有專案時原本的審查逐字不變（系統提示指紋、黃金輸入）；原本判轉人或拒絕不檢查；規則檢查只看規則、原意、動作；違反、逾時、格式不對、拋例外、讀不到規則或專案一律轉人，從不放行、從不拒絕；偽造的結束標籤留在區塊裡；轉人算被擋（P7）；規則不能把轉人變放行；查這一輪的專案時資料庫出錯也轉人（執行器與看板互審的驗證指令都用嚴格查法）。 |
| `test_auto_review_execution_security.py` ⭐ | **Auto 審查員執行層**（ADR-0246 U2c-3，假 Completer、不打 API）：ToolExecutor 的 allow 帶可信 `_approved_by="auto_reviewer"` 只跑一次、不跳卡；deny 拒絕不跳卡；escalate 有人在場跳卡（完整指令＋`review_reason`），核准才跑、被拒不跑，無人在場拒絕；高風險工具（delete）有人在場送審（allow 帶 `_approved_by` 執行、escalate 跳卡、deny 拒絕）、無人在場不送審（開關開著也一樣）；無人在場的終端預設不送審也不落到遺留通道、`headless_terminal` 開才送；沒設模型或沒注入 completer 時有人轉人、無人拒絕；main.py 注入 `complete_once`；模型自帶 `_approved_by`／`_hitl_preapproved` 無效（不跳過卡、不解鎖無人在場、被可信情境覆寫、公開合約濾掉）；審查員回 allow 也擋 F1–F4、F7（無人拒絕、有人只跳 `human_only` 卡、審查員沒被呼叫；terminal 帶審查員核准也擋）與 Auto 下的 F5、F6（有人只跳 `human_only` 卡）；terminal 只認 `_approved_by` 的精確值或人類卡核准、不再呼叫審查員、DENY 與 CONFIRM 不因審查員核准放行；互審驗證指令在 Auto 由審查員決定（allow 跑、deny 拒、escalate 問人、無人等人確認、地板跳過審查員）並以真 `request_review` 端到端驗證；MCP MRTR 不把 REVIEW 當 DENY、不重審；P7 之後不再呼叫審查員、卡上有理由；送審內容不含工具輸出、助理文字、System nudge 與系統寫入的訊息 |
| `test_tool_approval_exits.py` | **工具核准段的出口**（外部審查第 3 步，拆 `execute_to_queue` 前先釘住；假 Completer、假 hook runner）：每條不跑的出口（人按拒絕、取消、逾時、佇列滿、停止、審查員轉人後被拒、hook 要人後被拒、審查員拒絕、PermissionRequest hook 拒絕、沒人在場的四種拒絕）恰好送一個結束記號而且在最後；人沒核准的卡只送錯誤事件與結束記號、不送小提示，PermissionDenied 在結束記號之後，停止收掉的卡帶停止原因；審查員轉人後被拒保留審查理由；直接拒絕的順序是錯誤 → 小提示 → 結束記號 → PermissionDenied；沒人在場的結果表分終端與非終端（終端＋CONFIRM 走遺留通道照跑、`_hitl_preapproved` 為 False） |
| `test_auth_mode_authority_security.py` ⭐ | **模式授權與舊值讀取**（修 D_permissions §1.9-1）：admin、擁有者可寫 Auto／YOLO；別人的靈魂與一般使用者對靈魂對話 403；一般使用者的裸模型對話降成 Manual；前擁有者明寫或沒帶 auth_level 存檔都降成 Manual、擁有者沒帶時保留；存檔與 `/debug/execute` 拒收舊名稱；沙箱 DB 寫入舊值後快照、清單、ToolLayer 都讀到對照後的名稱，存檔與心跳 upsert 寫回新名稱；ToolLayer 自己也過對照表；無痕對話（資料庫沒有這筆）即使請求與 ctx 帶 Auto／YOLO，ToolLayer 仍是 Manual（U2c-6）；R-2c：代理身分寫模式用真的 `is_owner`（靈魂本身、DebugAgent 存 YOLO→Manual，DispatchAgent、子代理 403，admin 代打靈魂→YOLO）、新對話先建再帶靈魂切模式（擁有者存得下 Auto、只送模式降 Manual、一般使用者對靈魂 403）、`get_session_by_id` 自己對照舊值；存下的 Auto／YOLO 只給 session 綁的 agent（執行另一個 agent、沒綁 agent 都是 Manual，舊前綴 ID 正規化後比對，MonitorLayer＋ToolLayer：一般模型走 session 連結照 A、點名另一個 agent 變 Manual） |
| `test_incognito_manual_only_security.py` ⭐ | **無痕一律 Manual**（ADR-0246 U2c-9：無痕無法追溯）：純函式 `enforce_incognito_manual` 只動無痕、非無痕原樣；同一個 session id 已存成 Auto／YOLO（tmp_path SQLite）、請求與 ctx 也帶 Auto／YOLO，無痕仍是 Manual，不無痕則照存的模式；心跳與子代理組裝帶無痕標記時 ToolLayer 給 Manual、不帶照舊；子代理執行用的 ctx（不經 ToolLayer）父代理無痕就是 Manual、否則照父代理的模式；R-2c：只有 `ui_persistence.mode="incognito"`（`model_construct` 繞過 schema）時 ToolLayer 仍給 Manual、proxy 把 `ctx["incognito"]` 設成 True |
| `test_heartbeat_modes_security.py` ⭐ | **心跳模式與 KF-4**（ADR-0246 U2c-5，假 Completer、不打 API）：從 `/v1/heartbeat/awaken` 入口經脈衝的 ToolLayer 到真的 ToolExecutor——safe→Auto：請求帶工具（不含 `ask_user`）、safe 類 `write` 照跑、終端與 `delete` 拒絕、審查員沒被呼叫；full→YOLO：非地板指令會跑、`docker compose down`／`cat .env` 仍拒絕；看不懂（`Safe`）→Manual；session 存的模式（YOLO／Manual）不套到心跳；脈衝不跑 MonitorLayer、保留 `/awaken` 設的 session 與原意；靈魂 `enabled_tools` 照樣收斂心跳的工具；呼叫端漏設 `heartbeat_run` 時脈衝自己補上、仍不採 session 的模式 |
| `test_reviewer_models_endpoint.py` | **審查員模型清單**（ADR-0246 U2c-6，假金鑰）：`GET /v1/autonomy/reviewer-models` 只列供應商金鑰已設定、啟用中的一般模型（排除沒金鑰的供應商、靈魂、停用、自訂模型、不用金鑰的端點型供應商），依 id 排序；根路徑對等；非 Owner／Debugger／admin 回 403 |
| `test_autonomy_reviewer_authority_security.py` ⭐ | **審查員設定只有人類 admin 能改**（ADR-0246 R-2c，假金鑰、tmp_path 設定檔）：`auto_review` 有變更時（模型或 `headless_terminal`）非 admin 擁有者經 X-Agent-ID、靈魂本身、Debugger、admin 代打都 403 `AUTH_ADMIN_REQUIRED`、設定不變；一般人類擁有者連 POST 都 403；人類 admin 可改；清單外的模型（沒金鑰、靈魂、停用、不存在）422 `VALIDATION_ERROR`；沒動 `auto_review` 時預算欄位 admin／Debugger 能改，靈魂 403（ADR-0377）；舊模型沒金鑰時不擋沒改模型的存檔與只改開關 |
| `test_user_intent_presence_security.py` ⭐ | **使用者原意與在場判斷**（ADR-0246 U2c-2）：對話原意只取最後 3 則人類訊息（排除 `name="System"` nudge、系統寫入的 user 訊息、tool_result）、逐則截到 1,000 字、標成資料且不可變；MonitorLayer 產生、子代理不覆寫、無痕不寫 log 不碰資料庫；心跳用消毒後的 init_prompt、UI 重跑用最後一則人類節點，兩者都設 `heartbeat_run`；子代理設 `subagent_run`＋`dispatch_run`、原意只帶父原意（R-2c：派工目標是代理人轉述、不收）；SNS 外人訊息（`【SNS 外部訊息】` 開頭）不算原意，對話與 UI 重跑都排除；前端內嵌的附件從第一個標記起排除（含偽造結束標記、只有附件、已上傳檔案提示）；ToolLayer 只對子代理沿用父模式；子代理遇到 CONFIRM／HUMAN_ONLY 立刻拒絕、不跳卡（`asyncio.timeout` 防卡死）、`_interactive=False`；繼承 YOLO 仍擋底線指令；MCP `execution_kind`／origin／互動出口依標記；心跳的 MCP 呼叫不使用 workload OAuth（`HEARTBEAT_WORKLOAD_OAUTH_ENABLED` 維持關閉） |
| `test_system_speaker_contract.py` | **訊息導覽列・系統發言者常數**：前端 `SYSTEM_SPEAKER`（`lib/chat/messageNavigation.ts`）與後端 `user_intent.SYSTEM_SPEAKER` 相同；心跳寫的 user 角色「請繼續」（ADR-0323 起只剩一則）以 `name=user_intent.SYSTEM_SPEAKER` 寫入，只有再寫一次的排程提示照第一次的樣子不掛名字（ADR-0393）；AST 檢查，改回字面值、拿掉或換了條件會失敗。 |
| `test_security_policies.py` | PermissionService 安全政策讀取、`auth_level` 三模式矩陣判定（退役的 ReadOnly 當 Manual） |
| `test_cloud_mode.py` | `CLOUD_MODE` 旗標：雲端部署時 LDH 不對私有 IP 自動發卡、`X-Real-IP` 識別、`ALLOWED_ORIGINS` CORS 合併 |
| `test_config_env_selection.py` | `.env` 檔案環境感知與互斥載入邏輯驗證，支援整合/解耦模式切換 |
| `test_cors_origins.py` ⭐ | **E#17 / ADR-0118**：CORS 放行 localhost / 127.0.0.1 / 私網區網 IP（手機/第二台裝置）開在網頁埠的網頁；ADR-0337 收窄後其他埠與 vscode-webview 不放行，外來網域仍擋（經 TestClient 驗 `access-control-allow-origin`；完整案例在 `test_ui_origin_security.py`）|
| `test_config_env_error_leak.py` ⭐ | **E#21 / ADR-0118**：`POST /config/env` 寫檔失敗的 500 不得洩漏原始例外字串（路徑/`error_output`）——`str(e)` 只進 log，回應維持乾淨 SYSTEM_ERROR（admin-only 端點仍防路徑外洩）|

### 隔離執行環境（ADR-0272）

所有 pytest 預設裝上隔離替身（`tests/conftest.py`＋`tests/support/isolation.py`）：層級釘在 `landlock`、runner 直通、每個測試前後清空同意、來源讀取與啟動帳本及技能鎖（C2-2 起另有 autouse fixture 在每個測試前後重設權限自癒的掛鉤；替身 `PinnedMonitor` 和真的 monitor 逐案比對層級、原因與降級去處，含執行器去處與封鎖埠）、沒有建對話資料庫時當成沒有綁專案（ADR-0378；產品自己是拒絕）；只有 `tests/integration/test_isolation_linux.py` 用 `real_isolation` 拿真的 monitor 與 runner。

C2-3 的來源、正式啟動、創建試跑與演化驗證也沿用這個沙盒；決策見 ADR-0275。下表列出測試索引；Linux 案例須在 Linux 收集及執行。

Linux 真核心案例都在既有整合模組，Windows 仍是整個模組跳過一次，不因新增案例增加平台跳過數。容器 CI 的觸發清單目前是 **34 個路徑模式**：含 `models/mcp_isolation.py`、`services/mcp_isolation_store.py` 與 `protocols/mcp/isolated_stdio.py`，由 `tests/lint/test_isolation_ci_workflow.py` 核對。先前待重跑的執行器突變已拆成 9 項，既有驗證紀錄皆因預期防線而失敗；這不代替整批 C2-3 的 Docker／突變／9p 驗證。

| 檔案 | 說明 |
|------|------|
| `test_launcher_exec_env_security.py` | exec_env 格式／名稱／大小、保留名稱與 loader 變數、限制後才合併目標環境、不污染啟動器；舊 spec 相容性。 |
| `test_no_network_security.py` | 執行時指定「完全沒有網路」（ADR-0396）怎麼走到啟動器：沒帶時 spec 沒有這個鍵、其他一個字不變，兩種 runner、`prepare_command` 與執行器伺服器都原樣交下去；值不是布林就拒絕（spec 與要求的那一頭都是，`None`、`0` 不會當成沒有要求），不認得它的舊啟動器什麼都不跑；沒有隔離時拒絕，人核准過「未隔離」也一樣；`report()` 回失敗代碼；產品裡沒有人打開它，工具的參數表也沒有它。過濾逐條算過、啟動器裝完自己試開在 `test_landlock_kernel_pure.py`，真核心在 `test_isolation_linux.py`，真的瀏覽器在 `tests/docker/no_network_check.py` |
| `test_executor_mcp_start_security.py` | kind mcp 的程式唯讀與 state 範圍、stdio 分流、零時限限制、START 與 relay 合約、本機 relay cwd。 |
| `test_mcp_test_state_security.py` | 每個測試前後清空來源讀取帳本、啟動帳本與技能鎖，避免測試次序污染。 |
| `test_isolation_linux.py::test_executor_reaps_blocked_stdin_after_relay_disconnect`、`test_mcp_stdio_relative_script_requires_an_absolute_target` | **Linux**：真 relay 的 stdin 背壓後斷線收群組及登記；Landlock／executor 保留相對腳本參數，在 state home 找不到時失敗，改用絕對目標可啟動。 |
| `test_mcp_origin_classification_security.py` | 所有啟動器共用路徑分類、六類可寫根、shell 引號／賦值、未知包裝器、尚不存在的路徑與 scoped package 碰撞；tilde、命令替換、延遲變數、萬用字元、大括號、單字內引號及秘密／URL 編碼值從嚴；程式載入根與祖先凍結全部技能、外面的連結指進 `managed/<skill>` 也算已部署、普通 data 根資料參數及 scaffold 哨兵例外、壞設定拒絕。 |
| `test_mcp_profiles_security.py` | 自建／第三方／scaffold、APPDATA 與輸出對映、依實際 cwd 授權、不因普通套件／模組名帶點而授權、引用檔案只開所在資料夾、sandbox_paths 永不授權、state 段名與目標程式唯讀。 |
| `test_mcp_launch_isolation_security.py` | 自建與第三方判定矩陣、Docker／deno／bun／pnpm／套件版本／Python 模組的 argv 保留、APPDATA 從嚴分類、state home 的 command／argv／env 再分類（含尚不存在的無分隔符檔名）且等待時不建立目錄、環境分離、profile 拒絕、啟動帳本與互斥計數。 |
| `test_mcp_isolation_store_security.py` | 分檔格式、bound、missing／stale／unreadable、自建來源不放寬、env 變更預設非人類、原子寫入、壞資料夾項目、重入與協程拒絕。 |
| `test_mcp_server_config_format_security.py` | 各寫入點保持 server_config 的原格式，隔離欄位不混入、來源不可由 spec 決定。 |
| `test_unisolated_card_completeness_security.py` | 未隔離卡每個值 65,536 字元的界線、不可呈現的程式、後端拒絕不完整核准、完整內容與其他去處不受影響。 |
| `lint/test_mcp_isolation_store_lock.py`、`lint/test_single_proxy_process.py` | 隔離設定的寫入來源與鎖內禁止 await；部署與啟動維持單一 Proxy 行程。 |
| `test_isolation_policy_security.py` ⭐ | 只有經 runner 的內建工具提供政策層級；同名 MCP 工具不進隔離判定、不記帳本。ABI 常數、F5 舊別名、模型參數不能改 environment；創建依全域／本機層級，有隔離時 YOLO 可執行；未接線工具與本機 none 的 scaffold 在 YOLO 只接受人工審批、無人在場拒絕；判定出錯 fail-closed；模式、層級、是否在場的矩陣，DENY 與底線優先；終端用 grant 層級，驗證指令用專案層級。 |
| `test_yolo_headless_mcp_security.py` ⭐ | ADR-0272 決定 4——YOLO 無人在場的 dangerous MCP 只有人能核准、心跳拒絕；有人在場、safe／read_only、原生工具、其他模式不變；黑名單照舊；參數帶 `human_present`／`_hitl_preapproved` 無效 |
| `test_isolation_profiles_security.py` ⭐ | （C2-2 +4：執行器位置的代理人與演化 profile 只寫自己的目標與執行器 state、不給公開設定檔與專案、要 READY 的 state_root、執行器 state 底下不收不安全的名稱）：固定受保護集合、鏡像根本身、受保護項目的上層、容器 `/app` 子項目都拒絕；G 只有呼叫者自己的資料夾（`docgen_output` 不給）；專案根經過連結就拒絕；ST 未設或不可寫帶出 `sandbox_state_unconfigured`；`PYTEST_ADDOPTS` 只在上層授權到公開設定檔時注入；代理人 profile 的路徑與環境變數改寫（HOME／TMP／XDG、git ceiling、`PYTEST_ADDOPTS`）；上層公開設定檔唯讀（硬連結、符號連結略過，D／ST／E 底下不給）；pin 預設；每種 profile 都通過啟動器的 `parse_spec`；封鎖埠集合（SearXNG 只在 proxy）；設計例子表（開發版、工作區設成磁碟根、GHCR）、名稱大小寫、原生 repo 根整個封住 |
| `test_unisolated_consent_security.py` ⭐ | subject 正規化（終端、驗證指令、演化、`create_mcp`／`scaffold_mcp`）；一次性、10 分鐘、同鍵不同 subject 兩筆作廢、同鍵重新記錄清掉同意、只有 none 能記同意、鍵由已驗證身分建立、帳本有上限 |
| `test_project_root_single_source_security.py` ⭐ | 專案根只來自 ctx 或 session，終端與驗證指令都不讀 `project_id` 參數；帳本記下層級、原因與 session 的專案 |
| `test_isolation_unavailable_fail_closed_security.py` ⭐ | none 沒同意不 spawn（前景、背景、舊 ToukaUI 通道；畫不出來的指令也先回未隔離）；層級掉了拒絕；卡片寫「隔離降級」不能變成直接執行；預期執行器時不退到 Landlock；未隔離同意只跑一次；卡片標示與 `isolation_ack`；創建照實標隔離，合成未接線工具保留 `direct` 防線（判定出錯、帳本作廢時也一樣）；ST 不可用時只有 `direct` 同意可直接執行；驗證指令同一套。 |
| `test_sandbox_fd_hygiene_security.py` ⭐ | （C2-2 +3：失敗代碼只認狀態 fd、指令自己印的標記不算）：終端與驗證指令只傳 spec 與狀態 fd、spawn 後關掉；沒有任何 spawn 關掉 `close_fds`；都用 plan 的 argv 與 fd。比對整個行程的 fd 之前先等策略稽核的單一 worker 寫完：終端的權限判定會在背景寫 `stats/decisions.csv`，寫的時候剛好碰上比對就多一個 fd（CI 上終端的三個案例偶發失敗的原因）；斷言不變 |
| `test_isolation_project_scan_security.py` ⭐ | Touka 目錄標記（casefold）、資料根名稱任一個就算（剛啟動、改名的資料根；`legacy` 單獨不算）、往下 3 層、資料夾數與時間上限、略過清單、不跟連結；快取 TTL 與根目錄 mtime（第一層沒新增資料夾就沿用、有新增只補掃那些、已拒絕的不被新資料夾重開）、同一根只掃一次、前景放棄由背景補上、背景超限記 `scan_limit`；往上檢查每次都做 |
| `test_evolution_clean_rebuild_security.py` ⭐ | （ADR-0275 的 2026-12-25 修訂）部署演化工具只留核准的內容：更早的試跑留在 `.venv`、`server.py` 旁邊的東西都不在（連資料夾本身都換新）、建環境用新的 HOME；試跑改過 `server.py` 或套件清單就不跳視窗；視窗列出整份清單、沒有也說清楚、畫不出來就不問；提案檔只留這次呼叫的識別碼與視窗上的名稱；沒核准、安裝失敗、按停止、太久沒操作、換了主人、名稱被占用、資料夾被別的名稱登記都不改設定，核准後才失敗的說明是哪一步、沒有部署；刪到一半、重開機或重建途中冒出來的環境不會被沿用；試跑照舊沿用同一份清單的環境。建環境換成記錄器，只有一條用真的 venv 與行程重現更早的試跑（清單是空的，不連網） |
| `test_evolution_deployed_freeze_security.py` | 四入口與 profile 凍結、自建／第三方 state home 相對引用在寫入前拒絕且不建目錄、Filesystem 資料根授權不阻擋未部署技能、同技能鎖、逐檔位元組雜湊；ASCII 名稱白名單、非字串及 Windows 保留名稱拒絕、尾點／空白別名、壞設定原因保留、缺快照不部署、真 manager 握手中止不誤報啟動、無 context 存檔及已驗證身分透傳。 |
| `test_evolution_verify_protocol_security.py` | MCP 回應決定成敗、雙平台例外與拆線失敗不部署、stderr 遮罩、rlimits、runpy 與 JailedWriter；新直譯器的 SDK／stdio 錯誤及配額診斷；`tests/helpers/evolution_stdio_peer.py` 提供兩個 Linux 隔離案例共用的標準函式庫真協定探針；三種回應逐一經 SDK modern wire 驗證，跨平台真 stdio 經 `connect_mcp_server` 完成握手、列工具與呼叫。 |
| `test_mcp_policy_carryover_wiring.py` | 重註冊保留政策、演化拒絕重部署且保留原條目及政策、改名停用仍不熱掛載、移除舊條目後重新審批部署、市集已安裝時不覆寫。 |
| `test_evolution_isolation_security.py` ⭐ | （C2-2 +4：演化經狀態 fd 回報失敗代碼、執行器層經 relay 跑、不在執行器範圍時拒絕）：演化 profile 只給 `managed/<skill>` 與 ST；建 venv、pip、驗證都經 runner（spawn 前才取得、之後 release、環境變數改寫、rlimit 由啟動器或 preexec 套用、`close_fds`）；`_evolution_grant` 偽造不了；拿不到 runner 不驗證也不部署；ST 不可用時只有 `direct` 同意能跑，執行器位置組不出 profile 一律拒絕 |
| `test_isolation_selfcheck_security.py` ⭐ | （C2-2 +3：自測用可信直譯器與空環境、直譯器不可信有自己的原因）：失敗標記只認 `FAILURE_CODES`、不分原因 60 秒最多重探一次；子行程 stdin 一律 DEVNULL；spec 的 `parent_pid` |
| `test_isolation_status.py` | （第 3 輪 +1：執行器第一次健康檢查回來前判 `probe_pending`；C2-2 U2a 加 9：測試替身 `PinnedMonitor` 和真的 monitor 逐案比對層級、原因與降級去處；之後 +44：執行器層成立條件與各種不符、網路設定不安全判 none 降級到執行器、ABI 3 仍是 executor、`boot_id` 通知、健康快取、`level_for` 的兩種範圍、refresh 分兩段與單一飛行、開機例外要 9p 自測、原因排序、proxy 清 tmp、自癒掛鉤與定期修根）：重探期間保留前次結果與 660 秒等待計時；monitor 的兩個狀態與自測解讀（9p、ST、ABI、`landlock_unavailable`）；網路設定不安全（`net_tcp_fastopen`／`net_mptcp`）時本機 Landlock 仍可用、features 不含 `tcp`、層級 none、原因照實（不落到 `fs_9p`、不走 9p 回復路徑）、降級給 landlock、背景在 ST 重測後回到 landlock、核准的降級仍帶封鎖埠；`kernel_outdated` 或讀不到 kernel 時降級與審批卡一律 `direct`；ST `unset`／`not_writable`、kernel 雜湊（讀不到判 `isolation_check_failed`）、等待上限與快取、背景重探（一輪出錯後照樣繼續）、自測資料夾隨機名稱與殘留清理、取消時殺掉並等自測的啟動器、9p 恢復要通過 9p 自測、設了執行器目錄就照健康檢查判定 |
| `test_landlock_kernel_pure.py` | （ADR-0396：沒有網路的過濾逐條算過、兩種機器、原本那個過濾逐位元組相同、啟動器裝完逐項試開只認 EPERM、任何一項不對就不執行）（C2-2 +79：狀態 fd、`net_strict` 與每次啟動讀網路設定、上限 1,024、可信直譯器與擁有者鏈、執行器 env 允許清單、Touka 標記與固定埠的 SSOT）：啟動器純函式——spec 驗證（版本、多出或重複的鍵、上限、路徑形狀）、依實際型別給權利（一般檔只給九個公開檔名、`st_nlink==1`、裝置只在 `/dev`）、ABI 截到 7、網路層最後（bind 與 connect 一起擋，0～65535 扣封鎖埠）、pin 預設且用 `keep` 回傳的 fd、`ENOTDIR`／符號連結略過；Fast Open／MPTCP 只讀檢查（ABI 3 不讀；不安全時另外回報在 `net`，檔案、bind 與一般 TCP 的檢查照跑、自測照樣通過） |
| `test_sandbox_runner_contract.py` | （C2-2 U2a 刪掉被逐案比對取代的替身契約測試；之後加 `net_strict` 依 features、執行器層給 ExecutorRunner、可信直譯器不可信就拒絕）：runner 只改寫啟動參數；`acquire` 的規則；spec 經 pipe（不放 argv、寫不下就拒絕、release 不關共用 fd、帶 `parent_pid`）；啟動器失敗代碼只認狀態 fd 裡的 `FAILURE_CODES` |
| `test_sandbox_kernel_stdlib_only.py` | （C2-2 加 framing、relay、owner_repair）：kernel 只匯入標準函式庫；複製到別處以 `python -I -S` 跑時用的是複本；非 Linux 一律 exit 125、不執行指令 |
| `test_mcp_isolated_transport_security.py` | 隔離 stdio 的 fd／release、長行、stderr 排空與遮罩、EOF 模式、owner 失聯、關閉升級、取消殺群組；client 的隔離透傳與 Windows 拒絕；真啟動判定、傳輸、SDK session 與 manager 串接的環境值不外洩，全部使用假行程 |
| `test_mcp_manual_start_wiring.py` | 鎖內拒絕原因與已由背景啟動的回應；等待計時與互斥計數、公開資訊與同意共用判定、lifespan 接線、單次同意、鎖內重驗、busy、拒絕安裝不報成功、空 context 排程、monitor 換替身與帳本重設；全部 sandbox／fake |
| `test_mcp_exec_env_no_leak_security.py` | Python／JSON 跳脫值、原文重疊區間、公開工具網址與 metadata 鍵、四字元門檻；解析後的多行環境值不進健康 API、工具列舉 log、失聯紀錄、伺服器顯示資訊、工具例外鏈與審批預覽；工具／resources／prompts API 錯誤、清單診斷名稱與關閉錯誤不洩值；owner 全關後釋放遮罩值；全部 sandbox／fake |
| `test_mcp_manual_start_security.py` | 人類手動同意、去處／features／generation／bound 核對、一次性與並行拒絕、features 上限與缺漏拒絕。 |
| `test_mcp_origin_sandbox_paths_security.py` | 各寫入點來源、技能安裝如實回報未啟動／缺 manager、非人類 env 變動撤銷授權、匯入與遮罩回填、非物件條目逐筆拒絕及壞既有條目撤權、單向標為自建、路徑存檔與啟動重驗；隔離設定缺 manager 不寫入、422／500 不排重連，成功 PUT 回 `background_relaunch`。 |
| `test_mcp_isolation_reconnect.py` | 並行重載與重試固定版本、缺少／過期 registry 的熱掛載與失聯重連、重載和熱掛載交錯不關閉新連線、五條啟動路徑的隔離判定與 fail-closed、principal stdio 拒絕且不重試、錯誤翻譯與握手例外遮罩、shared／principal generation、共用鎖與 busy、等待與失聯工具清單略過、並行上限、空 context 重連、去重升級、可控時鐘驗證退避及牆鐘前後跳不影響計時、epoch、單向關機與測試明確重開、重試途中關機、實際 cleanup 回呼順序、拒絕未判定或偽造 stdio 判定、直接啟動不帶 launch／isolated、缺 installation 的等待分支；全部 sandbox／fake |
| `helpers/mcp_transport.py` | 共用 `_FakeTransport`：可控制握手、斷線與收尾；供 isolation reconnect 與 connection owner 測試使用，不從測試模組互相匯入 |
| `test_isolation_linux.py::test_mcp_manager_eof_hook_reconnects_real_process` | **L10，Landlock**：真行程 EOF → manager hook 一次 → 新 PID 連線成功、舊群組沒有殘留、背景重連不繼承建立者 ContextVar；Windows 整個 Linux 模組跳過，真核心證據須在 Linux 補跑 |
| `McpServerItem.test.tsx`（ToukaChat） | 新增 既有 `last_error` 欄位收到 principal stdio 錯誤碼時，顯示 i18n 的原因與改法 |
| `test_executor_mcp_start_security.py` | kind mcp／stdio 的 START 合約、程式資料夾唯讀、state 與 cwd、exec_env；relay 本機 cwd 在 kernel，遠端 cwd 仍是自己的 home |
| `test_isolation_docker_assets.py` | 測試映像版本對齊 `uv.lock`；55 項突變的原文唯一、測試存在、範圍限定隔離程式及明列的 MCP 傳輸／生命週期／來源／匯入／演化檔案；多行突變支援 LF／CRLF 並保留完整還原內容；每輪 basetemp 等長，執行器 socket 保留長度餘裕；subreaper 的 PID 1 限制明列。 |
| `test_sandbox_state_compose.py` | 三份 compose 的 ST 掛載與 env 一致、只有 proxy 與開發版 init 掛；proxy 的 sysctls 剛好是 `net.ipv4.tcp_fastopen: 0`、沒有任何服務設 MPTCP；init 不遞迴；kernel COPY 在 `COPY . .` 之後、root 擁有、`a=rX`；預建 ST 0700；開發用設定檔不進映像 |
| `test_terminal_isolation_lifecycle.py` | 背景、停止、逾時、取消在 Landlock 啟動參數下照舊；C2-2 +4：逾時或取消時關狀態 fd、逾時殺掉 relay 的行程群組、背景停止經 relay |
| `test_executor_framing.py` | 控制通道的 frame——類型、長度上限（看到標頭就拒絕）、截斷、重複鍵、NaN、不是物件、ERROR 代碼、`block_ports_digest` 排序去重 |
| `test_relay.py` | （socketpair，Windows 也能跑）：請求格式、PDEATHSIG 與父行程核對、權杖每次從檔案讀（不跟連結，argv 與環境變數都沒有）、HELLO 的封鎖埠取 START 的 spec、`boot_id` 不同不送 START、EXIT 的代碼與信號、斷線與被拒的狀態碼、狀態 fd 設 CLOEXEC |
| `test_owner_repair_pure.py` | `repair_chain` 只補擁有者位元、拿掉 setid、只修一條鏈、只走原路徑、遇到連結／換檔案系統／別人擁有／多連結／特殊檔就停、尾段不存在當完成、只在 Linux、真的有改才算；第 3 輪 +12：`private_mode`／`repair_private` 另外拿掉群組與其他人的位元、整條鏈都收回、連結與別人擁有的根不碰、只在 Linux |
| `test_executor_server.py` ⭐ | （第 3 輪 +12：維護時自己的私有 inode 拿掉群組與其他人的位元、啟動時先收回再檢查〔設定其他項有錯時不碰〕、kernel 成員的參數名稱與種類和 Protocol 一致、背景工作遇到任何例外下一輪照常而取消會停；假 stream、假 spawn、`FsView`／`ProcessTable` 替身）：先查 peer 才算上限、HELLO 2 秒、權杖與版本、B 包含預設集合與上限、READY 欄位（和 `parse_ready`／`ready_issue` 的合約）、START 驗證矩陣（argv、env 允許清單與 `GIT_CONFIG_*`、讀寫只限目標與 state、cwd、`max_seconds`、`io`）、`parent_pid` 改寫、斷線＝STOP、規則集快取 2 份借出 dup、subreaper 判定、設定有錯時保持存活、清 tmp 不跟連結、伺服器端自癒、kernel 的 Protocol 成員核對；讀寫根用了 `touka-projects` 這個名稱是設定問題 `roots`（ADR-0332） |
| `test_executor_client.py` ⭐ | 健康檢查每次連線重讀權杖；READY 嚴格驗證（必要鍵、只容許 `repairs`、型別）；連不上、權杖、版本、格式各自的原因；`ready_issue` 逐項核對 |
| `test_isolation_monitor_block_ports_security.py` ⭐ | monitor 的封鎖埠——「Touka 先開機、上游後開機，那個埠從頭到尾都在 B 裡」、只增不減、停用與探測失敗的連線也擋、三種讀取狀態（`exists()` 的例外不算不存在、執行緒失敗或取消不算讀到、結構不對算讀不到）、incomplete／overflow 判 none 且降級保留檔案隔離、溢位通知、健康檢查送實際的 B、SearXNG 不進執行器、金鑰不出現在 log／狀態／`GET /isolation`／例外訊息、新增連線（存檔、快照匯入、啟動補檔、系統還原）立刻進 B |
| `test_soul_delete_sandbox_home_security.py` ⭐ | （ADR-0272 限制 26 補記；+3：補過權限仍刪不掉或列不出來時回清不掉、不無限重試，名稱不是安全路徑段的 ID 略過）：刪除靈魂前清隔離家目錄——執行器那一層經 START 跑固定清除指令（只清這個 ID、空環境、cwd 是它的 personal_drive）、proxy 那一層直接刪且別的 ID 不動（0555／000 資料夾與唯讀檔也刪、補權限只在樹裡且不跟連結）、沒有執行器時只清 proxy 那一層；執行器不能用（不在 data 留空資料夾）、結束碼非 0、啟動器失敗代碼、逾時與取消（收掉 relay）都拒絕；連結不跟（`ST/proxy/agents/<id>` 本身是連結時只刪連結，ADR-0293 PR 2）；重置報告的保留清單列出家目錄；`acquire_maintenance` 只准 home_wipe 用（AST）；端點先清再刪（`soul/` 已不在的孤兒也解析到 personal_drive）、清不掉 503 `SOUL_SANDBOX_HOME_NOT_CLEARED` 且什麼都不刪、密碼錯不會清；專用空間的專案（ADR-0332）：清除跑在那個專案、HOME 依專案分，READY 沒有專案根時不送 START |
| `test_executor_runner_security.py` ⭐ | （+4：`acquire_maintenance` 只用執行器、不看 grant，網路設定不安全照樣在執行器、不退回 Landlock 或直接執行）：`ExecutorRunner` 的 relay argv 沒有權杖與指令、START 經 pipe、env 允許清單、`net_strict` 依 features、`max_seconds`；政策是 executor 時不在範圍或 READY 不見就拒絕（不退回 Landlock）；有同意時種類不低於卡片、features 包含卡片的；執行器降級去處與卡片的 `executor_eligible` |
| `test_isolation_block_ports_security.py` ⭐ | profile 用呼叫端給的 B、超過上限拒絕不截斷、Touka 自己的埠不截斷、Settings 每個 `*_URL` 與每個 `route_url_attr` 都已歸類、registry 停用的遠端也擋、registry 讀不到只記型別 |
| `test_permission_repair_security.py` ⭐ | （假掛鉤、假 EACCES，Windows 也能跑）：重試與不重試、只處理 Linux 上帶 filename 的 EACCES、巢狀只處理最外層、白名單（原路徑與 resolve 後都要過）與保護層、兩種政策拒絕（errno 是 None）、頻率限制與時間窗、`permission_relock`、`denied_burst` 與彙總告警、掛鉤出錯時原例外照丟、系統快照與記憶庫升級備份（ADR-0270）在白名單外、多執行緒計數 |
| `test_config_unreadable_fail_closed_security.py` ⭐ | （合併 ADR-0271 後 +2：autonomy 讀不到時送前最壞估算 `would_exceed` 也算超額、`complete_once` 不送出）：7 個設定載入器讀不到時不比檔案寬——auth_policies 啟動讀不到全部拒絕、autonomy 每一項最嚴（審查員逾時用模型預設）、MCP 寫入端讀不到不改檔、設定資料夾列不出來中止啟動、`/health` degraded；其他 5 個鎖住原本的行為；自癒不覆寫讀不到的檔 |
| `test_config_files_not_lost_security.py` ⭐ | ADR-0361：連線、機器人、群聊白名單、MCP、Hub、裝技能、匯入設定、靈魂別名遇到讀不懂或暫時讀不到的設定檔時，原檔一個位元都不變、說出哪個檔哪裡、不帶內容；以前讀得進來的寫法照樣讀得進來 |
| `test_mcp_update_keys_security.py` ⭐ | ADR-0361 決定 14：同名重裝 MCP 時舊金鑰只給精選與官方的條目；社群條目（含自己寫「精選」的、同配方的、換網址的）都不帶；精選條目換了網址、`Host` 標頭或本機／遠端時也不帶，只升版本照舊；停用與工具限制一律保留 |
| `test_stored_credentials_security.py` ⭐ | ADR-0361 決定 14 修訂：存好的金鑰會不會跟著換去處（純函式）——兩個網址是不是同一個去處、MCP 換程式／網址／`Host` 標頭、遮罩補回、設定頁與匯出檔遮什麼與留什麼、錯誤訊息要遮的實值、超長文字的處理時間 |
| `test_env_provider_url_security.py` ⭐ | ADR-0151 修訂：設定頁換廠商網址沒有同時給新金鑰就整筆拒絕、`.env` 不變；只收名單上的鍵；網址寫成變數、檔案裡留著金鑰或網址的舊行、來自系統環境變數或先讀到的另一個 `.env` 都算；收下的設定重開後一定是新金鑰配新網址；新金鑰等重開才開始用；空白的網址等於沒寫，寫成變數沒有值的不算 |
| `test_openai_relay_destination_security.py` ⭐ | ADR-0248 修訂：設了 OpenAI 中轉站，模型清單、金鑰測試、健康檢查與對話都只送中轉站；走 Responses 的模型改用 Chat 格式；中轉站查不到清單回「無法確認」不說金鑰無效；官方網址照舊 |
| `test_error_detail_no_exception_text_security.py` ⭐ | 禁令 23：掃整個 `ToukaProxy/src`，`except` 裡丟出的錯誤不能帶例外原文（先存進變數再帶也抓得到；名單只收自己寫的固定說明；直接回傳的掃不到）；機器人設定、群聊白名單、聊天請求、系統紀錄、整輪計分實際出錯時，回應沒有原文、紀錄檔有 |
| `test_log_credentials_security.py` ⭐ | 禁令 23：Telegram 金鑰設錯或連不上時（連不上會自己再試）紀錄裡沒有那把金鑰、看得出是哪個靈魂的；MCP 網址的帳號密碼不進紀錄；安裝技能後沒啟動成功時，回給模型與紀錄的都只有例外的類型 |
| `test_connections_key_destination_security.py` ⭐ | ADR-0361 決定 14 修訂：連線換了網址又沒重填金鑰就拒絕存檔並一次列出名稱，檔案不變；沒有金鑰可用的照存並列出；別台裝置的 Proxy 網址不擋存檔（只有 id 是 proxy 的舊資料也算）；網址沒變、金鑰清掉了照存並列一次；只差寫法、改名稱、停用照舊 |
| `test_mcp_secret_destination_security.py` ⭐ | ADR-0361 決定 14 修訂：MCP 換網址、連線方式、名稱（代理人另加程式、參數、環境變數、標頭）時金鑰要重填，設定檔與隔離紀錄都不變；新網址收不到舊金鑰（假傳輸層）；設定頁與錯誤訊息看不到金鑰，試著猜也看不出對錯；夾著圓點的值不會存進去；日常存檔照舊 |
| `test_settings_snapshot_secrets_security.py` ⭐ | ADR-0112 D2 修訂：設定匯出檔的各個位置都沒有金鑰、一台寫壞不擋整份；同一台電腦匯出再匯入不變；會讓金鑰換去處的那一筆維持本機並警告；沒有還原的環境變數列出名稱；換一台電腦仍是唯讀、缺的列在待補清單；舊版拒收新檔；明文匯出也有稽核，代打時記本人 |
| `test_backup_download_password_security.py` ⭐ | ADR-0108 修訂：下載備份要重打登入密碼；打錯時不看檔名也不加密；管理員切成靈魂代打時驗的與記的都是本人 |
| `test_soul_self_edit_security.py` ⭐ | ADR-0361：靈魂用 `edit_soul` 改自己的檔，五種動作 × 受保護檔名的各種寫法都拒絕、不改檔；`config.json` 改完一定是 JSON 物件、靈魂的記號還在、工具清單是字串（含復原），`soul.md` 不能太短；平常的改法照舊；同一則回覆先讀再改，讀到的是改之前的內容（ADR-0363）。 |
| `test_mcp_broken_entry_security.py` ⭐ | ADR-0361：MCP 一台寫錯時其他台照常載入與存檔，寫錯的那台只有點名才刪，紀錄與回應不帶內容 |
| `test_config_save_is_whole.py` | ADR-0361：存設定寫到一半出錯時原檔不變、不留暫存檔；Windows 上被占用時重試；`.env` 的權限位元與就地寫的退路；靈魂選的模型存不了時說實話 |
| `test_registration_switch_security.py` ⭐ | 自己註冊帳號的開關（ADR-0381）：預設、壞檔當作關而且說出來、關著不算密碼不記次數、排隊時關掉、換檔的那一下不當成沒選過、剛存好馬上讀得到、沒有檔時只等一次、只有人類管理員能改、照本人驗證的規則 |
| `test_profile_length_security.py` | 個人資料每一欄的長度上限（ADR-0381）；已經太長的舊資料照樣讀得進來、改得了別的欄位 |
| `test_settings_files_swap.py` | ADR-0361 決定 19：換檔的瞬間看不到設定檔、或讀的時候才不見時，不當成沒有——讀設定、改完整份寫回、讀寫 `.env` 與存好的登入金鑰、啟動時補檔、備份與還原；故意刪掉的仍回到預設值，平常就沒有的檔只等一次 |
| `test_isolation_status_endpoint_security.py`、`test_health_system_notices.py`、`test_isolation_card_fields.py` ⭐ | `GET /isolation` 沒登入 401、只有層級與原因代碼（沒有路徑、權杖、digest、金鑰、代理人 ID）、`repairs` 的鍵與計數來自真的 monitor；MCP 互斥計數、設定讀取失敗代碼與狀態轉換警告；`/health` 的 `system_notices`；卡片的 `expected`、`net`、`block_ports_issue`、`local_issue`，創建照帳本層級、scaffold 顯示本機 features、合成未接線工具維持 direct。 |
| `ToukaChat/src/components/settings/tabs/mcp/__tests__/McpServerItem.test.tsx` | **新增**：等待／暫停／未隔離徽章、按原因恢復、不露原始原因碼；自建等待的自動恢復與手動入口說明、MCP 專用原因優先並沿用共用 hook；停用、遠端與未啟動不誤標 |
| `ToukaChat/src/components/settings/tabs/mcp/__tests__/MyServersView.test.tsx` | **新增**：常駐啟動入口與忙碌停用、三種去處與能力、雙語未隔離與 TCP 風險、最新來源／bound、取消／讀取失敗／未知能力、單次同意、拒絕後重新確認；非自建等待不給降級入口 |
| `ToukaChat/src/hooks/settings/__tests__/useMcpSettings.test.ts` | **新增**：busy／waiting 翻譯提示、刷新清單並解除等待、完整同意且不沿用、三種隔離拒絕碼翻譯與刷新 |
| `ToukaChat/src/components/sidebar/__tests__/IsolationBanner.test.tsx` | **新增**：四組 MCP 計數在隔離正常時仍顯示且不洩明細；五種無效計數不影響其他警告、保留有效計數與埠警告；預期為 none 時不計未隔離台數。來源只能往嚴與資料夾錯誤保留輸入沿用 `McpIsolationSection.test.tsx` 的案例 |
| `test_executor_compose_security.py`、`test_executor_server_cli.py`、`test_executor_e2e_assets.py` | （第 3 輪 +1：README 建議的 `docker-compose.override.yml` 被 git 忽略）：三份 compose 的執行器（允許的鍵、禁止項目、只接 `touka-exec-net`、volume 只在該在的服務、sysctl 只有 Fast Open、command 和預期的 roots 一致、healthcheck 與 `start_period`、GHCR 的 long syntax 與 subpath、`.env.example` 的三個上限）、Dockerfile 預建目錄、git 層與靈魂指令要用的程式那一層（ADR-0388）；`executor_check.py` 的每一項檢查都有跑（含技能資料夾在隔離裡讀得到、改不了，ADR-0389；照教的指令複製進專案後跑得起來、最上層點開頭的檔沒有跟過去，ADR-0394；無畫面的瀏覽器開網頁、點按鈕、截圖、中文、3D；沒有網路時再做一次，而且送不出去、不留行程，ADR-0396），任何一項沒過或出錯整支就失敗；`python -m` 命令列在設定有錯時保持存活；`tests/docker` 的端到端 compose 和正式的執行器逐鍵相同 |
| `test_browser_check.py` | 瀏覽器在執行器裡開不開得起來的檢查（`tests/docker/browser_check.py`，由 `executor_check.py` 呼叫；真的只在 CI 的 `container` 工作跑）本身：用假的執行器，每一種證據壞掉都算沒過、逾時時印得出走到哪一步與瀏覽器的訊息、只有隔離時才被拒絕的呼叫分開列、哪一項沒過都問環境並和沒有隔離時比、記憶體不夠被核心殺掉的分得出來、太長的線索留頭尾並說省略幾行；`browser_probe.py` 用假的 Playwright 跑完每一步、出錯時在 Playwright 收尾之前就記下原因、整棵行程樹的記憶體與執行緒數算得對、被殺掉時也留著；`executor_run.py` 的兩個時間上限真的交到執行器；網頁與檢查的期望對得上；Linux 上有 gcc 時真的編譯 `refused_calls.c`，追蹤一條被拒絕的指令、跨資料夾搬不動、當掉與逾時 |
| `test_no_network_check.py` | 「完全沒有網路」的容器檢查（`tests/docker/no_network_check.py`，由 `executor_check.py` 呼叫；真的只在 CI 的 `container` 工作跑）本身：對照沒收到、沒有網路時收到一筆或總計多一個、沒試過、開得不夠久、行程沒有多一個過濾、留下行程，每一種都算沒過而且印得出線索，找原因排在三種結束的檢查後面；名單、網頁與送的程式三邊的項目一致；接收端 `network_receiver.py` 真的開起來（只在本機），收到的逐筆核對 |
| `test_browser_in_the_image.py` | 映像裡的無畫面瀏覽器：自成一層、剛好一個 Debian 套件、版本印在建置紀錄裡；Playwright 自帶的 Node 在安裝的同一個 `RUN` 換成映像那一份；沒有地方叫 Playwright 下載瀏覽器；Playwright 只在 `ToukaProxy` 的 `browser` 群組、釘死版本、和 `uv.lock` 相同，產品程式沒有匯入它 |
| `test_isolation_junit_check.py`、`tests/lint/test_isolation_ci_workflow.py` | CI 的 junit checker（failed／error、skip 標籤、不安全分支必須 passed、拒收 PID 1、facts）與 workflow 形狀（types、REQUIRE、sysctl 步驟、兩個 pass、不可跳過、唯讀權限、容器 job 的步驟（含用 0.1.5、0.1.6、0.1.7、0.1.8 的設定資料夾起 proxy）與 MPTCP 覆寫；容器 job 在 PR 改到隔離路徑時自動跑，帶 `isolation` 標籤或手動觸發強制跑；路徑清單含 `protocols/mcp/isolated_stdio.py`，與觸發條件都釘住；ADR-0279 起容器 job 在建好映像後跑 `tests/docker/permission_init_real.py`，路徑清單加 `ToukaHeartbeat/permission_init.py`；ADR-0388 起端到端之前先把 cairosvg 裝進專用空間的兩個專案） |
| `test_deployment_permissions.py` | GHCR `touka-init`（`ToukaHeartbeat/permission_init.py`）的契約，只用模擬中繼資料：帳號與權限能力、掛載重疊與別名、漂移、上限、描述元預算、只經描述元修改、輸出不含名稱；ADR-0279 的略過規則（符號連結、FIFO、socket、裝置、多連結檔、setid 檔不開啟；延伸屬性只讀不改；根目錄與兩個工作區根照舊失敗；只需改擁有者的 setgid 資料夾照常處理、還要補權限位元的在盤點時就拒絕；工具資料夾只在代理人或伺服器資料夾底下略過、只限資料夾、名單和 `SCAN_SKIP_NAMES` 相同；略過算進項目數、層數與清單位元組上限；無法解碼的檔名照常處理；略過的項目被換掉仍失敗）。真核心那一半在 `tests/docker/permission_init_real.py`（主機上用 docker 跑三種情況，資料只在 `touka-pinit-test-*` volume） |
| `tests/lint/test_executor_server_imports.py`、`test_isolation_boundary_no_full_env.py` | 執行器伺服器只匯入允許的模組、匯入的專案模組都在 `EXECUTOR_CODE_FILES`、沿路的 `__init__.py` 不匯入東西、不用 `Any`／SimpleNamespace；隔離邊界（含 `protocols/mcp/isolated_stdio.py`）不碰 `child_python_env`／`get_full_env`／`get_clean_env`（含別名、相對匯入、字串取用） |
| `tests/lint/test_proxy_import_order.py` | 只解析原始碼模擬匯入順序（不匯入專案）：單獨先匯入 `react_core`、`compactor`、`subagent_tools`、`sns_gateway`、`claude_handler`、`main` 都不會碰到初始化到一半的模組；自我測試抓得到兩個檔互相 `from … import`（ADR-0369） |
| `tests/lint/test_resource_manager_permission_repair.py` | ResourceManager 每個碰檔案的公開方法都有自癒或豁免裝飾器（AST 遞移、兩份釘選清單、from-import 與帶 errno 例外的棘輪、自我測試）；ADR-0277 將外部 UI reader 委派列為讀取並登記既有 delegates 豁免，新增正反兩案，防漏標 |
| `test_settings_snapshot.py`（只列 C2-2 加的 2 個） | 匯入連線設定真的寫檔後才重讀路由（dry run 不呼叫）；匯入後自訂模型路由先關閉，要重新掃描或重啟才恢復 |
| `test_toplevel_protected_sync.py` | `TOUKA_TOPLEVEL_PROTECTED` 和 `git ls-files`、`.gitignore` 雙向同步（增刪 repo 頂層項目時要一起改） |

### 端點認證守衛 (Guard #24 — ADR-0034)

| 檔案 | 說明 |
|------|------|
| `test_guard_endpoint_auth.py` | `guard_endpoint_auth.py` 掃描器邏輯單元測試 |
| `test_grandfather_batch1_auth.py` | Batch-1（22 端點）：system/identity/permissions/scheduler/autonomy/skills/souls（scheduler 路由沒有掛載、ADR-0254 已刪，這幾個案例接受 401／403／404，現在拿到 404） |
| `test_grandfather_batch2_auth.py` | Batch-2（17 端點；`/mcp/scan` 已移除）：bots/custom_models/mcp/ui_sessions/settings |
| `test_grandfather_batch3_auth.py` | Batch-3：models/terminal/stats/group_settings |
| `test_heartbeat_token_depends.py` | `verify_heartbeat_token()` Depends 純函式：reject、accept 與 SOLID-SRP 靜態確認 |

### SSOT 靜態守衛

| 檔案 | 說明 |
|------|------|
| `test_lint_ssot.py` | `lint_ssot.py` 主規則集：時間/環境/IO 監獄/本地匯入/raise 硬編碼等；ADR-0298 起 `print`、raise 硬編碼的業務層判斷對照表，以及照 guard_all 的跑法（從 repo 根掃 `.`）實跑 |
| `test_lint_ssot_top_level_tests.py` | **ADR-0278**：repo 頂層 `tests/` 底下的檔案不算業務層，檔名含 tools、service 也不會被 IO 監獄擋（相對、`./` 開頭、絕對路徑）；`ToukaProxy/tests/`、`tests_old/`、`src/tests/`、產品的 services／tools 與 `*_service.py`、絕對路徑的產品檔、含 `..` 從 tests/ 繞回產品資料夾的相對與絕對路徑照舊攔 |
| `test_eslint_ratchet_guard_registration.py` | **ADR-0098／ADR-0278**：Guard #35 腳本、基準檔格式與 guard_all 註冊；收集違規時只跑 ESLint（ADR-0282 起不先驗 braces 補丁）；基準是 `{}` 而且沒有違規時通過，基準檔不存在時失敗 |
| `test_ssot_guard_io.py` | `SSOTGuard` IO Prison 層感知規則單元測試 |
| `test_ssot_guard_local_import.py` | `LOCAL_IMPORT_BAN` 規則正確性驗證 |
| `test_ssot_guard_path.py` | 物理路徑偵測規則（TID251）單元測試 |
| `test_guard_noqa_registry.py` | `guard_noqa_registry.py`：noqa 計數與 NOQA_REGISTRY.md 統計表比對 |
| `test_guard_adr_integrity.py` ⭐ | `guard_adr_integrity.py`（Guard #28，ADR-0068）：ADR 引用完整性（斷鏈）、編號連續性（跳號）、索引同步、修訂回指（單向修訂）四項檢查；含真實 repo 整合驗證 |
| `test_guard_native_tool_contracts.py` ⭐ | （Guard #45，ADR-0228；ADR-0253 加 4 個；ADR-0263 加 2 個：拿掉 `manage_duplicate_memories` 的 trusted `source_context` 就報錯、在它裡面加 `**kwargs` 轉手就報錯）：原生工具合約守衛在合成來源上的接線與拒絕案例；ADR-0253 起守衛從 Memory 合約檔讀 `MEMORY_INTERNAL_ACTIONS`（加一個內部 action 時守衛照樣通過），非字面值、混入公開 action 或重複宣告都報錯 |
| `test_native_contract_invariants.py` ⭐ | （ADR-0253，對真的執行期表格）：`MEMORY_INTERNAL_ACTIONS` 執行期值與守衛讀到的內容都剛好是 `{"export_facts"}`（加內部 action 一定要改這個測試）；七個公開 schema 都不廣告執行期保留欄位；`guard_service` 的「工具.action」訊號都在合約表裡；ADR-0256 起保留欄位加 `source_context`、`source_resolver`，ADR-0263 再加 `safety_flags`、`superseded_by`，個數不變 |
| `test_guard_environment_parity.py` ⭐ | 實際RUN/apk exact Python pin、缺失／歧義／錯minor／echo與escaped separator拒絕，不可digest-only靜默skip；`guard_environment_parity.py`（Guard #30，ADR-0071 amended by ADR-0117）：4個Python workspace members的base＋optional dependencies，以及根目錄與每個成員的每個依賴群組（`dev`、`browser`…）逐項對照uv.lock，並要求installable workspace member為editable source；另驗Python版本（py312／multi-stage Dockerfile／requires-python／ruff）與禁loose `>=`。**Check 4** venv-parity純比對器維持extras未裝不報、`--venv` advisory exit 0。本批Guard #30 Green。 |
| `test_pytest_residue_safety.py` ⭐ | **ADR-0019／Guard #16 pytest-residue 安全邊界**：repo root／absolute／relative／`..`／mixed-case／drive-relative／UNC／sibling-prefix／junction parent containment；cache 缺失、目錄／檔案拒絕、hard link、identity race；Windows junction 指向 root `data/` 與 `ToukaProxy/data/` 時只報 redirect、不得遍歷或讀內容。 |
| `test_pytest_basetemp_plugin.py` ⭐ | **pytest 啟動期 basetemp policy**：CLI、`PYTEST_ADDOPTS`、pytest config 三種顯式 repo-local 來源皆轉 `UsageError`；可證明位於 repo 外者接受。 |
| `test_pytest_shard_plugin.py` ⭐ | **ADR-0360 CI 分份**：`--shard i/n` 的各份合起來，每條測試剛好跑一次、同一個檔不拆開；歸哪一份只看檔案路徑（固定值釘住），少一個檔時其他檔不動；收集錯誤時每一份都失敗，沒有檔的一份、寫錯的份數都直接失敗；會印這一份跑幾個檔；`tests/conftest.py` 有接上 |
| `test_measure_coverage.py` | **ADR-0360 決定 7**：`scripts/measure_coverage.py` 的範圍和產品資料夾相同；改動的行（新增、修改、刪除、改名、還沒加進 git、只算分支自己的；不受使用者的 git 設定影響）；只刪行、只改名不會說成沒改；跨行敘述算在敘述上、註解不算；報告裡沒有的檔算沒跑到；各區域彙總、最低的檔、最慢的測試；用迷你專案真的跑一次：各份合併、有測試失敗或沒跑起來時說明並以非零結束、指定測試時標明下限 |
| `test_health_snapshot.py` | `scripts/health_snapshot.py` 每月體檢：真的建一個小 repo 來量，只有 `gh` 是假的。最早的改動等了多久（main 的修補蓋不掉）、只算自己而且跑完的檢查、最慢的一份、大檔（連續兩份都在長才提醒）、舊測試檔的中位數、產品程式的例外、改最多次的檔、覆蓋率整體與單檔掉多少；拿不到、歷史不夠、資料看不懂都寫原因，不寫 0，也不含帳號與路徑；不受使用者的 git 設定影響；上一份少欄位或格式不同就不比 |
| `test_pytest_skip_reasons.py` | （ADR-0251）：`pytest.ini` 的 `addopts` 用 `-r` 時同時含 `f`、`E`、`s`（`-r` 會整個換掉預設的 `fE`），結尾列出失敗、錯誤與每個跳過的原因 |
| `test_session_sandbox_cleanup.py` ⭐ | （ADR-0251）：`tests/sandbox_cleanup.py` 先跑釋放步驟再刪（模擬 WinError 32）、一步失敗不擋其他步驟、晚到的背景寫入不會把沙盒建回來、刪不掉回傳殘留、已不存在時不做事；conftest 的 `SANDBOX_RELEASE_STEPS` 釘住六步（等稽核寫入、等記憶工作者、等密碼執行緒、關 Qdrant、關 SQLite、關 log handler；三個等待都在關閉之前）；Qdrant 只在向量模組已載入時關；等稽核寫入在直譯器結束時當成已清空、其他拒絕照報；atexit 殘留寫 stderr、fork 出的子程序不刪父程序的沙盒；結尾摘要列出殘留 |
| `test_installation_entrypoints.py` | （ADR-0251 新增 8）：安裝與啟動腳本只在假指令的檔案系統裡跑（9 個 bash 測試用 Git for Windows 的 `bin\bash.exe`）；新增：從 `cmd`、`bin`、`mingw64/bin`（不分大小寫）的 `git.exe` 都找得到 `Git\bin\bash.exe`、`cmd`／`bin` 位置不多往上找、找不到回 None 不退回 WSL、缺 bash 的跳過訊息提到 Git for Windows |
| `test_public_repo_hygiene.py` | 首裝管理員密碼檔 `ToukaProxy/config/INITIAL_ADMIN_PASSWORD.txt`、代理人建立的 `config/mcp_servers/`，代理人新建的技能（`config/skills/`）與評測（`config/evals/`），啟動時產生的兩個調度員技能檔（ADR-0290），以及管理員放 hook 腳本的 `config/hooks/`（ADR-0292）被 repo 內 `.gitignore` 的規則忽略（不認 `!` 規則，也不認全域 excludes 或 `.git/info/exclude`）；repo 自帶的技能與評測不被忽略（沒有規則命中，或命中的是 `!` 規則）；三份 compose 的 proxy `HOST_WORKSPACE_ROOT` 預設值是 proxy 自己的某個掛載點、三份相同（不寫死主機路徑），而且只有那個掛載的來源跟著 `WORKSPACE_ROOT` 時值才跟著；版控中的 `.env*.example` 沒有生效中（未註解）的磁碟代號絕對路徑 |
| `test_rebuildable_outputs_declaration.py` ⭐ | （ADR-0251）：根目錄 `rebuildable-outputs.txt`（開發流程的清理檢查讀的建置產物宣告）是一般 UTF-8 檔、沒有 BOM 與空行；每行照清理檢查的格式（相對、`/` 分隔、沒有萬用字元／`..`／`\`／`#`／反引號／前後空白、不含 `.git`／`.toukadev` 段與可重建快取名稱、不重複）；每行被真正的 git 規則忽略（不認 CRLF 空白行變成的空 pattern 與 `!` 規則）、底下沒有被追蹤的檔 |
| `test_guard_dependencies_pytest_residue.py` ⭐ | **Guard #16 fail-fast 接線**：unsafe residue 時不得解析快取位置、建立／重建依賴 cache 或執行 member probe；clean 時既有 member 依賴流程照常。 |
| `test_guard_dependencies_cache_location.py` ⭐ | **Guard #16 快取位置與成員鎖（ADR-0240）**：真 git 的主資料夾與 linked worktree 解析到同一個 `.git/touka-guard-cache/<平台>`；別的 repo 子資料夾（不是 toplevel）退回舊位置；worktree 內執行後不多出任何路徑；第二個 worktree 命中共用快取、不跑 `uv sync`，匯入仍用自己的原始碼；另一行程握鎖時（含 `--cache-only`）fail-closed 且不動快取；`uv sync` 與匯入執行期間鎖確實被握住、結束後釋放；`uv sync` 失敗不寫快取鍵；鍵的每個輸入（`--package`／`CACHE_KEY_SCHEMA`／`uv.lock`／成員 pyproject／`.python-version`）改變都會重建，不依賴鍵函式本身；非 git 與 4 種 git 失敗退回舊位置；`--cache-only` 不建根目錄也不建鎖檔；舊快取只提示不刪除。 |
| `test_guard_dependencies_native.py` | **原生Guard16（cache seed改用`_cache_key`，ADR-0240）**：缺失／過期cache的cache-only零寫入、CLI不建立cache、member依賴失敗不fallback、真child在product code前套用現有smoke sandbox。 |
| `test_guard_source_data_boundary.py` | **來源掃描邊界（含 `.toukadev`）**：三個既有scanner在metadata／下探前排除data與大小寫變體；直接target、symlink／junction及file reparse皆以合成spy驗證，不碰實體資料。`.toukadev`（ToukaDev本機工作區）只依名稱略過：對照組＋監看證明不stat／不下探（含`.ToukaDev`與巢狀）；根目錄在`.toukadev/worktrees/x`時仍會報（防路徑逐段比對掃0檔假綠）；`toukadev`、`.toukadev-notes`照掃；`.gitignore`必含`.toukadev/`且`git ls-files`沒有任何`.toukadev`路徑段。 |
| `test_guard_all_frontend_runtime.py` | **原生聚合器（Q38新增2）**：exact runtime/profile、default43/non-audit41、失敗exit與cache-only；`--audit-evidence-root`只在default audit模式create-only建立repo外新根，再轉送python/node leaves，拒絕相對／repo內／既有根；non-audit不建立root且22/23 NOT RUN。四個聚焦模組共119 passed（mocked）；另由2026-09-08原生整合真正執行default44與六個fresh audits，兩類證據分開保存。 |
| `test_docker_deployment_collection.py` | **Docker明確執行邊界**：import不probe、未opt-in零Docker、opt-in可用／不可用、健康／不健康精確判斷。 |
| `test_sandbox_env_restoration.py` ⭐ | 沙盒環境變數還原：`setup_test_environment` teardown 必須把 `TOUKA_CONFIG_DIR`/`MEMORY_APP_DATA_DIR` 還原到 session 沙盒，**且早於**單例重置——否則 `skill_service` 會快取住外來 config 路徑並外洩到下一個測試（歷史事故：字面相對路徑 `"dummy_sandbox_path"` 以 cwd 解析 → 技能檔寫進 repo 弄髒 git）。搭配 `conftest.py` session 級「repo 根目錄增量」哨兵 |
| `test_app_context_isolation.py` ⭐ | **debug-escalation DBG-A**：直接驅動 function-autouse fixture，鎖定 `app.state.context` 的結構存在狀態與內容還原；防止首個 lifespan 在 fixture setup 後建立 context 時，把測試 fake `protocol_manager` 洩漏給不啟動 lifespan 的後續測試。 |
| `test_error_definitions.py` | 錯誤碼 ID 唯一；程式旁的出貨清單和範本相同、不在設定資料夾裡；舊版留下的設定資料夾照樣有全部的碼 |
| `test_bcrypt_import_rule.py` | `BcryptImportRule`：封鎖非白名單 bcrypt/passlib 直接匯入 |
| `test_sqlite3_import_rule.py` | `Sqlite3ImportRule`：封鎖非授權白名單的 sqlite3 直接匯入 |
| `test_guard_python_cve.py` ⭐ | （實數；這次偶發修正 +13：pip-audit 的 stdout 是空的就重跑一次、兩次各留證據；兩次都空回報「掃描沒跑成」，仍判紅、和有漏洞與證據無效分開；有內容的輸出不重跑；啟動失敗或逾時也算沒跑成、不重跑）：ADR-0222／0223、Guard #22：runtime／build-test frozen exports、全部 marker query pairing、來源身分與 first-party coverage；保留原 parser／skip／timeout／raw evidence／無憑證 child 界線。缺列、錯配、skip、工具錯誤與 findings 均 fail-closed。 |
| `test_guard_node_cve.py` ⭐ | ADR-0222／Guard #23：ToukaChat／ToukaIDE各runtime／full四scope aggregate；以絕對Node直接啟動`npm-cli.js`，驗證tracked `.npmrc`、official-registry lock entries與npm JSON v2 count；禁止shell shim、fix／force／retry／install與dependency mutation；零fetch retry與解析前原始證據保存；ADR-0282：lock缺SHA-512就擋、掃描途中`.npmrc`／`package.json`／lock被改就中止（快照在讀policy之前）、full範圍的非braces high照常阻擋並掃完四個範圍、失敗時列出套件與GHSA且`via`形狀怪也不改判定、SHA-512錯誤指出是哪個lock entry、缺來源檔時回固定訊息不帶路徑、沒有`--profile`；ADR-0321：維護者核准的公告例外只在 full 範圍、核准到到期之間、原因全在例外內且不比核准時嚴重才放行，讀不懂、格式不對、到期照擋，每日檢查只數擋下的，四個範圍用同一個時間。 |
| `test_p11_python_dependency_security.py` | Python 安全下限、完整同名 lock rows、宣告與獨立 build pin；PyJWT 下限與兩個宣告期望同步為 2.15.1，Azure extra 維持 dormant。transformers 下限 5.25.0、sentence-transformers 下限與兩個宣告期望同步為 6.2.0（CVE-2026-145808）。合成 TOML 拒絕 mixed-old-row、缺失／pre-release；版本測試不冒充 fresh audit。 |
| `test_python_transport_token_security.py` | 保留既有合成 key／stream／無網路案例；新增 padded／unpadded HS256 token 正常解碼及錯誤簽章拒絕。新增案例取自已審普通相容測試，不納入新 depth／junk cases；本列不宣稱整個模組已實跑。 |
| `test_p11_build_tool_compatibility.py` | 更新後既有 build/test 工具的實際功能相容性；與上述版本模組共 23 passed，納入本批 162 focused GREEN。 |
| `test_dependency_audit_coverage.py` | ADR-0223 完整 query pairing、跨平台 marker、first-party runtime／build 第三方依賴、CPU advisory 來源、畸形輸入零回顯與空 query 拒絕。 |
| `test_p11_node_dependency_security.py` | **M4**：Chat 與 IDE lock 裡每個出現位置都要達到安全下限，換了大版本（0.x 是換了次版本）就算沒審過；Chat、IDE 不在同一條版本線的套件按專案分開釘（@hono/node-server：Chat 2.1.6、IDE 1.19.18），brace-expansion 按大版本分。只准已經不再帶入的缺席（IDE：ip-address、js-yaml、undici、domutils；Chat：engine.io、ws），巢狀的不安全版本重新出現仍拒絕。 |
| `test_p11_torch_cpu_compatibility.py` | CPU lock／來源／manifest／合成圖案例檢查全部 rows／edges、Darwin 分支、五類既有 cp312 wheel、SHA256 與 GPU 拒絕；另有真實 CPU 案例，使用本機 BoW→Dense→Normalize 驗證 encode 數值／批次順序／Tensor 與 NumPy、零向量，以及 VectorStore 真實 encode 與 cache。沿用既有 sandbox／mock，無模型下載。額外官方 CPU wheel 接受且缺既有 wheel 拒絕的判定修正先 **1 failed／1 passed**，再 **2 passed**；完整模組由 R2 聚焦 84 passed 與完整 Python 5342 passed 涵蓋。Windows ARM64 額外 wheel 僅為 lock 產物，不宣稱跨平台執行或 release qualification。 |
| `test_dependency_audit_evidence.py` | create-only證據目錄、拒絕repo內路徑、拒絕link／reparse與root→leaf檢查順序；全為合成測試，不建立實體link。 |
| `test_evolution_tool_ssot.py` | 演化工具 SSOT 靜態驗證：`propose_new_capability` 呼叫合規性 |
| `test_system_tool_ssot.py` | 系統工具 SSOT 靜態驗證；ADR-0146 `agent_control(get_status)` 必須以 `rhythm_service` 計算剩餘工具輪 |
| `test_smoke_sandbox_governance.py` | 外網只限先過 preflight 的人工實測、smoke 吞掉違規時非零結束（ADR-0241）；ADR-0214 manifest、pre-import sandbox、credential-shaped env scrub、cleanup fail-loud、24-script contract、chat mock／domain-error 防假綠，以及C／Z兩個合成drive下跨磁碟負例只使用sandbox root。 |
| `test_smoke_production_repairs.py` | Docker app-data absolute override、execution metadata filtering、sync resolve、Factual／Vector cleanup lifecycle |
| `test_live_api_consent.py` | CLI early preflight、exact scope capability、request／token hard bounds、temp writes、provider mismatch／unsupported route fail-closed；conftest 先裝網路封鎖與 HF 離線旗標、registry 金鑰名 ⊆ 清空清單（ADR-0241）；scorecard／tool_eval episode CLI 主迴圈只送 1 次、`memory_eval_probe` 早期閘、沙盒先於產品與評估框架 import、四家 send_round 核銷、不被自動找到（ADR-0261）；r55（ADR-0271）operation 集合多 `manual_thinking_latency_probe` |
| `test_network_guard.py` | （ADR-0241；ADR-0247 加 SDK 1.x httpx2 傳輸＋注入 client 的 messages.create 只試一次即被擋）：本機／外部判斷表、install 只掛一次、getaddrinfo／connect／sendto 與 httpx／httpx2／SDK／其他執行緒皆被擋並記錄、本機轉發代理繞不過、loopback 與新 event loop 照常、sentinel 讓測試失敗 |
| `test_live_chat_probe_gemini.py` | （ADR-0241；R-3b 加 probe 的 Claude client 掛位元組計時、503 開關那支釘精確狀態清單；ADR-0248 起 probe 改用主迴圈共用的重試開關 `react_core.MAX_SEND_ATTEMPTS=1`，503 只送 1 次、設 3 就送 3 次）：probe 的 Gemini 只送 1 個請求（503／連線錯誤不重試）且帶 `maxOutputTokens`、產品 adapter 不變、`--env-file` 驗證與核准前不匯入 provider |
| `test_uv_dependency_cooldown.py` | （ADR-0299、0388）：冷卻期八處數字一致（Touka 自己的 `pyproject.toml`、`uv.lock`、兩份 `.npmrc`、`dependabot.yml`；映像給靈魂的 uv、npm、pip 設定檔）、映像那三個的位置與先後、Python 例外要列在清單裡 |
| `test_dep_audit_report.py` | （ADR-0299）：每日依賴檢查的回報邏輯，結果檔當不可信的資料；用存好的輸出，不連網 |
| `test_openapi_script_sandbox.py` | （ADR-0250 B1，禁令 63；純 AST，不匯入腳本）：`update_openapi.py` 在任何 `src`／`awaken`／`memory_server` 匯入前先呼叫 `enable_smoke_sandbox`、產品匯入只在模組頂部、輸出位置由 `Path(__file__)` 推出（不用 `get_workspace_root`）；`openapi_merge.py` 是純函式、不匯入產品程式，入口不重複定義合併函式；`update_docs.py` 第一個專案匯入就是 `update_openapi`；測試改從 `openapi_merge` 匯入 |
| `test_heartbeat_models_sync.py` | Heartbeat 模型與錯誤碼的投影由單一純來源產生（`sync_heartbeat_models`、`sync_errors`），檢查漂移不改檔、只補缺的錯誤碼、不讀私有設定；合併 openapi 遇到同名不同內容的元件拒絕（ADR-0250 B1 起從 `openapi_merge` 匯入、`TRANSPORT_MODELS` 直接取自 `src.models.session_persistence`） |
| `test_session_persistence_contract.py` | （可靠性 R2）：保存／終態公開模型由單一 Pydantic 定義（結果 round-trip、無效結果不會變成已保存、generation 與 persistence 分開、具名 discriminated union）；實際 openapi 合併含 transport 合約、名稱衝突拒絕、nullable 投影與 FastAPI 一致（ADR-0250 B1 起從 `openapi_merge` 匯入） |
| `test_knip_worktree_parity.py` | （ADR-0250 K1）：`guard:prune` 帶 `--no-gitignore`；knip `project` 保留預設原始碼樣式；被 gitignore 的產生檔與建置產物都在 `project` 排除裡（只放 `ignore` 會讓沒用到的 export 被當成有用到）；`.gitignore` 落在 ToukaChat 底下的每一條規則都要分類；`guard:prune` 以限定範圍的預載腳本跑 knip（由已退役的 braces 入口測試移入，ADR-0282）。只讀文字檔 |
| `test_no_hardcoded_model_ids.py` | （ADR-0250 A2）：選模型的檔案（SoulStudio、ModelStudio、ChatProvider、ModelProvider、IDE 行內補全與 `package.json`、`brain_persistence`；ADR-0254 加 `custom_model_service.py`）沒有 `claude-`／`gemini-`／`gpt-`／`deepseek-`／`grok-` 開頭的模型 ID 字面值；樣式本身抓得到已知的舊預設。價格表、context window 表不在範圍 |
| `test_chat_npm_test_generates_runtime.py` | （ADR-0250 C7）：ToukaChat `npm run test` 先產生 artifact runtime、再跑 Vitest；產生步驟執行的是 runtime builder。只讀文字檔 |
| `test_model_manager_ssot.py` | `ModelManager` 內部不得繞過 ResourceManager 存取路徑 |
| `test_custom_model_service_ssot.py` | `CustomModelService` 路徑操作只能透過 ResourceManager |
| `test_identity_anchoring_guard.py`（lint/） | `IdentitySovereigntyRule`：偵測 `agent_id: str` 函式簽章 |
| `test_react_core_ssot.py` ⭐ | react-core-extraction E4 守衛錨（ADR-0156）：ReAct 迴圈指紋（`while True`/`wrapping_up`/中斷字串/`consume_round`/`react_slots_event`/`ToolExecutor`/`collect_known_tool_names`）**唯一存在於 `react_core`**；三 handler 薄殼與三 adapter 皆不得含（防 inline 回退＝ADR-0155 病灶復發） |
| `test_adapter_contract.py` ⭐ | ProviderAdapter 契約套件（ADR-0156/0157）＝Protocol 語意 SSOT：request 整備（取樣參數/stream 剝除、Grok safety、degraded 拼接、tool 訊息 content 保字串）、parse（reasoning pop＋`<think>` 剝離、壞 JSON args、空 choices）、denied turn/工具結果 wire 形狀、usage 四欄正規化、OpenAI／Gemini 一律送 token_usage 事件（ADR-0244）、finalize 重整形；claude 專屬＝雙 egress（native 照常入帳但不送 token_usage 事件，ADR-0244）、thinking 逐 block 分頻、耗盡輪形狀、ephemeral 斷點輪替、ingress 轉換後實名遙測（3a 起不改寫別名，ADR-0247）；ADR-0157＝三家 Honesty Guard（openai required/claude any＋thinking 例外/gemini SSOT 文案；一次性閂鎖＋工具輪後強制解除）＋gemini thought 分頻（K3）；ADR-0368＝四家 `clear_old_tool_results`（換成那句話、配對編號與工具名不動、清過不再清、要留的比登記的多時全部留著、Responses 帶圖時圖照留、四家清掉時背景指令通知留著，文字與帶圖）；ADR-0369 起四家 `replace_history`（保留最近幾步、沒得換回 None、攤平的內容、上一次的摘要標成 summary、被換掉的結果不再清、被換掉的圖數）；清掉結果或換掉圖時只有思考綁定歷史的 Claude 拿掉被改那一步之後的思考（從第一個被改的結果算起，先整理再改時用移動後的步驟位置，4.8 與其他三家不動） |
| `test_provider_tool_schema_egress.py` ⭐ | （ADR-0266）：跨廠商工具出場形狀，全離線（adapter 只跑 `prepare_request`，不送出、不建連線）。真的 ToolLayer 組出實際列給模型的工具（含根層 `oneOf` 的 mission_tools、memory_tools、edit_soul），逐家核對：Anthropic 根層無組合子、是 object、欄位不少於正本根層＋分支、required 和正本相同；Gemini 不支援的欄位（轉換器清單＋官方 Schema 物件可用欄位表）都不在；OpenAI 相容／Responses 根層是 object；出場不改模組層 schema。另有根層 oneOf 的 MCP 工具（同名以根層為準、必填只留根層）、欄位只在分支裡的 MCP 工具（含 `$ref`／`$defs`；分支之間定義不同合成 `anyOf`，ADR-0285）、判別欄位只在分支裡（每個值都選得到、相同的只留一份、依出現順序、不改輸入）、同名欄位跨組合子依組合子順序、怪輸入不拋例外、輸出固定、不改輸入、Touka 自己的工具送給 Claude 的欄位等於正本根層（以後新增的原生工具分支不得有衝突的同名欄位）、原生入口的 Anthropic 形狀直通、直通回新 dict（寫 `cache_control` 不改輸入）、沒有 input_schema 的伺服器工具原樣複製、缺根層 type 補 object（兩種形狀） |

### 身分、RBAC 與權限

| 檔案 | 說明 |
|------|------|
| `test_role_plane_characterization.py` ⭐ | **ADR-0141／0239**（ADR-0254 刪掉排程閘道少 9 個，PD 16 → 15）：凍結全部角色閘的放行矩陣與精確錯誤碼（`AUTH_PERMISSION_DENIED`／`AUTH_ADMIN_REQUIRED`）、None 身分拒絕、`require_authenticated` 與 `require_admin_human` 矩陣；ADR-0239 改為共用 gateway 前後結果相同；ADR-0377 起管全系統的閘是「管理員與 Debugger」或只有管理員，靈魂的 Owner 不放行。 |
| `test_permission_matrix_baseline.py` ⭐ | 權限表示法 P0：矩陣 case，凍結生產／fallback 的 Gate 1、Gate 2、技能與 MCP 答案；P2 後兩閘門分歧歸零且僅 4 個指定 Gate 2 cell 翻轉；ADR-0245 後 Guest 那一列改為 Subagent（同一份 13 項） |
| `test_guest_role_retirement.py` ⭐ | **ADR-0245**：Guest 退役——子代理的 Subagent 角色工具與改名前的 Guest 逐項相同（字面值清單）；Owner 不再繼承 Guest、答案不變；舊 permissions／identity_map 的 Guest 值讀取時略過、記警告、不改檔（靈魂被覆寫成 Guest 時改當 Base，不升級成 Owner）；舊 Guest 不當 Subagent 用，沒有 Subagent 的舊檔＝子代理沒有工具 |
| `test_soul_only_agent_roles.py` ⭐ | **ADR-0245**：只有靈魂、DebugAgent、DispatchAgent 套用 override／tag 規則與 default_role，其他 ID 一律 Base、無能力；舊 `ToukaSoul<靈魂>` 前綴 ID 在 `resolve_role_and_caps`、`get_identity`、token 驗證都是 Base、無能力、不能喚醒，真的靈魂照舊 Owner＋能力（R-2a）；被略過而原本會給角色或能力的設定項只記一次警告、不改檔（tmp 合成檔）；X-Agent-ID 只能切進靈魂（admin／擁有者切非靈魂→403）；`POST /identity` 拒非允許 ID（422＋`rejected_agent_ids`），`GET /identity` 與 `/identity/agents` 只列允許 ID，存檔保留檔內被略過的舊覆寫；前端 `ASSIGNABLE_AGENT_ROLES` 與後端一致；系統代理人名稱的資料夾不算靈魂，切不過去（ADR-0377） |
| `test_permission_grants.py` ⭐ | 權限表示法 P1：純值測試，涵蓋 `NameGrant`／`McpGrant` 的 open-ended、deny-all、拒絕優先、self-only 繼承與全域地板 |
| `test_permission_service.py` | 權限表示法 P2／P5：`resolve_grants` 唯一解析器、全入口委派、Owner 零硬編、全域工具／MCP 拒絕地板，以及執行期 reload 語意 |
| `test_permission_config_reload_resilience.py` ⭐ | 權限表示法 P5：啟動期壞設定 fail-fast；熱重載壞設定保留 last-good、audit＋degraded health＋成功復原；不存在／空白／`{}` bootstrap fallback |
| `test_mcp_tool_governance.py` | ADR-0195 軸 A／B執法；P2 補角色 MCP deny-all 與 self-only 繼承 |
| `test_mcp_2026_p1_boundary.py` | **M4**：modern-only設定邊界、完整能力／版本驗證與失敗關閉；creation 啟動環境改用白名單常數斷言（ADR-0254），仍釘住不繼承父環境金鑰、只加 spec env。 |
| `test_mcp_2026_p2_cutover.py` | 真 discover／adopt、工具資料面與拒絕舊協定；dep1 起釘 mcp 2.2.0，factory 另斷言轉址 response hook。 |
| `test_mcp_2026_p5_features.py` ⭐ | **ADR-0203 / MCP 2026 P5**：完整 tool descriptor＋invalid schema quarantine、Draft 2020-12 composition/conditional/internal refs、external ref／depth bomb、全 cursor／loop bounds、resource URI/MIME/base64/DLP、資源與提示的檢查不在主迴圈上跑、檢查途中來的變動通知留得住、strict untrusted prompts、無 Memory MCP 重曝，以及 modern／isolated legacy 真 stdio 的 tools/resources/templates/prompts data plane |
| `test_mcp_2026_p5_endpoints.py` ⭐ | **ADR-0203 / MCP 2026 P5 HTTP**：Pydantic tools/resources/templates/read/prompts/get response、完整 descriptor、POST read/get、惡意 URI 422、角色閘與 MCP server grant 403 |
| `test_mcp_2026_p6_runtime.py` ⭐ | **ADR-0204 / MCP 2026 P6**：per-installation/principal cache partition、TTL/scope、subscription stale/invalidation/backoff、header annotation/secret/DoS、icon SSRF/MIME/size/SVG 與 OTel allowlist/redaction |
| `test_mcp_2026_p7_mrtr.py` ⭐ | **ADR-0205 / MCP 2026 P7**：tools/call、resources/read、prompts/get ephemeral MRTR；opaque state echo、accept/decline/cancel/timeout、round/bytes cap、retry 前撤權、headless decline、unsupported input/schema 與 local-only interaction event |
| `test_documentation_contracts.py` ⭐ | **ADR-0116 文件 ratchet**：current-facing 指南不得重新宣稱已退役的 ToukaMemory standalone／fallback 模式；核心契約面必須保留整合模式錨點；AGENTS.md 禁令編號必須連續且與宣告範圍一致。 |
| `test_docker_compose_config.py` | 正式 local 四個 loopback ports、UID1001／cap-drop／NNP 與 root init 例外；pull compose 只用 ghcr 映像、無 `build:` 與源碼掛載（原 Guard #43 職責）；不啟動 Docker。 |
| `test_mcp_modern_companion.py` | **M4**：真Proxy與Node loopback modern discover、工具schema／Unicode/null、Bearer／Host／Origin與兩client取消隔離；Python 產生的「由人核准」標記由真 Node 驗證器接受、沒帶就不算（ADR-0246 U2c-7）；舊路徑零請求，非VS Code host或live cutover。 |
| `test_docker_build_inputs.py` | 三個產品 Dockerfile 的外部輸入皆 digest 釘版、Debian 基底、執行期標籤；各 recipe 明確 COPY 的來源檔存在且在對應 dockerignore 規則下進入 context；private／secret／cache 排除不被例外重新打開；proxy root context 以 `**/.toukadev` 在任何深度排除 `.toukadev`（worktree 副本與 lessons 紀錄不進映像）；三個 ignore 檔的例外（`!`）規則不含萬用字元（否則 BuildKit 會走進被排除的資料夾，碰到打不開的連結就建置失敗），`config/*.json.example` 範本不靠例外也照常出貨、活體 `*.json` 不出貨。 |
| `test_toukaide_deterministic_vsix.py` ⭐ | **ADR-0217／0218**：`touka-ai.toukaide@0.3.0`／MIT metadata、root LICENSE LF checkout＋sealed external staging、真vsce canonicalized exact 10-member allowlist、unsafe／duplicate／native／identity drift rejection、排序／ASCII escaped／截斷／bounded diagnostics及byte-deterministic create-only ZIP。 |
| `test_toukaide_marketplace_candidate.py` ⭐ | **ADR-0218**：`@vscode/vsce@4.1.1` direct lock pin、exact Node/npm CLI identity、clean HEAD＋`v0.3.0` anchor、實際 package／lock／devEngines 與 builder Node24.19/npm11.19.1 一致性、local-only package command、staged prepublish removal、repo外create-only VSIX＋canonical manifest、explicit bytes→strict UTF-8 child boundary，以及dirty／tag drift／overwrite／redirect／malformed runner rejection。Windows symlink case在無權限host明示skip。 |
| `test_mcp_oauth_api.py` ⭐ | **ADR-0206 / P8-A**：start/status/disconnect/admin/callback route、身分/Origin、消毒 ErrorCode、callback streaming body 早停，以及 query success／parse/runtime/unavailable 皆以 no-store HTML 清除 current history。 |
| `test_mcp_oauth_bearer.py` ⭐ | **ADR-0206 / P8-A＋P8-B delegated refresh**：metadata drift／durable clock fence、refresh scope/token 語意、invalid_grant tombstone、dynamic authority revoke 與 refresh 前重驗；Basic／Post permit form fields 與真 HTTP header/form shape exact match。 |
| `test_mcp_oauth_bootstrap.py` ⭐ | **ADR-0206 / P8-A**：feature gate、none/static 零 key/DB I/O、managed/external key、query canary、lifespan cleanup 與 injected clock/sleeper maintenance。 |
| `test_mcp_oauth_connection_security.py` ⭐ | **ADR-0206**：換新憑證失敗下次再試、沒有換新憑證的照樣過期；中斷連線用和換憑證相同的認證方式通知對方，對方回錯誤或一直不回答都說得出來；再按一次連接會取消前一次、給新網址；設定檔版本不對時什麼都不變；不能換的金鑰回 409。整條路的替身在 `tests/support/mcp_oauth_stack.py`。 |
| `test_mcp_oauth_full_flow.py` ⭐ | **ADR-0206 / P8-A**：mock AS authorization-code＋PKCE、callback、grant 與 request bearer 端到端。 |
| `test_mcp_oauth_key_recovery_security.py` ⭐ | **ADR-0206／ADR-0207**：金鑰以 `.env` 為準、和容器不同時由資料庫記的那把決定；換金鑰停在任何一步，只重開或重建容器都接得回來；不該開始或不該收尾的一律拒絕而且什麼都不寫；代號相同、內容被改過的不換掉手上那把，重開時會提醒；維護一輪失敗會再試；金鑰不進錯誤文字、log 與留下的暫存檔。主機的替身在 `tests/support/mcp_oauth_home.py`。 |
| `test_mcp_oauth_keyring.py` ⭐ | **ADR-0206 / P8-A**：32-byte key parser、AES-GCM/AAD、retiring ring、managed cross-process atomic generate/rotation 與 external fail-closed。 |
| `test_mcp_oauth_manager.py` | **M4**：現代連線OAuth憑證管理與敏感值邊界。 |
| `test_mcp_oauth_mode_baseline.py` ⭐ | **ADR-0206 / P8-A**：feature off、P8-B modes 與 headless delegation 明確 unsupported。 |
| `test_mcp_oauth_outbound.py` ⭐ | **ADR-0206 / P8-A**：HTTPS/DNS/IP-pin/redirect/proxy/HTTP2/content-type/bytes bounds、metadata/CIMD freeze 與 credential redaction。 |
| `test_mcp_oauth_profile.py` ⭐ | **ADR-0206 / P8-A**：profile schema/generation、scope exact/wildcard、callback binding、mutation fence 與 exact installation＋origin＋CIDR 私網例外。 |
| `test_mcp_oauth_protocol.py` ⭐ | **ADR-0206 / P8-A**：callback parser outcome/method/mode/bounds、PKCE S256、state digest、slot/grant tuple 與 browser-safe projection。 |
| `test_mcp_oauth_registration.py` ⭐ | **ADR-0206 / P8-A**：CIMD 優先、trusted DCR lease/version、crash orphan 邊界與 stale/clock fence。 |
| `test_mcp_oauth_rotation.py` ⭐ | **ADR-0206 / P8-A**：persisted rotation FSM、state-drain、active-worker lease/convergence、stale worker 排除、retire 與 external-source unavailable。 |
| `test_mcp_oauth_runtime.py` ⭐ | **ADR-0206 / P8-A**：installation/profile binding、動態 authority、issuer selection、status/disconnect、P8-B source fence 持續涵蓋實際 disconnect、callback commit、cancellation、private CIDR policy 與 return-boundary exact grant freeze。；ADR-0281 T1：組工具清單的授權查詢不推進時鐘、授權 fence 不符或伺服器停用時回否且不查儲存 |
| `test_mcp_oauth_secret_surfaces.py` ⭐ | **ADR-0206 / P8-A**：access/refresh/code/verifier/client-secret/state canary 不得進 API、log、prompt/tool arg 或 popup payload。 |
| `test_mcp_oauth_secret_writer.py` ⭐ | **ADR-0206 / P8-A**：managed key current＋retiring＋phase＋epoch 單次 atomic `.env` update。 |
| `test_mcp_oauth_service.py` ⭐ | **ADR-0206 / P8-A**：persist-before-redirect、consume-before-exchange、stale commit、issuer mismatch、bounded revocation 與 exact disconnect。 |
| `test_mcp_oauth_store.py` ⭐ | **ADR-0206 / P8-A**：SQLite schema、AES payload/HMAC state、slot pointer、CAS/lease/fence/expiry/cleanup、clock watermark、duplicate live row／corrupt ciphertext fail-loud 與 exact tombstone。；ADR-0281 T1：組工具清單的只讀授權查詢前後資料列完全相同（含過期沒有 refresh 不改狀態）、懸空指標丟損毀、不解密且一句讀完 |
| `test_mcp_oauth_transport_auth.py` ⭐ | **ADR-0206 / P8-A**：hardened request transport 和 SDK bearer resource transport 皆不接受 cleartext/proxy 旁路。 |
| `integration/test_mcp_oauth_backup.py` ⭐ | **ADR-0206～0207 / P8-A＋P8-B**：ZIP/env 排除兩套 DB/WAL/SHM/key/rotation secret，P8-A/P8-B 任一目的 store/key collision 都在寫入前 fail-closed。 |
| `integration/test_mcp_oauth_dcr_multiprocess.py` ⭐ | **ADR-0206 / P8-A**：Windows spawn 多 worker DCR lease 只有一個 authoritative network winner。 |
| `integration/test_mcp_oauth_logging.py` ⭐ | **ADR-0206 / P8-A**：Proxy/nginx/Uvicorn logging canary、exact callback `access_log off`，以及 root／standalone Compose command 不得覆寫回啟 access log。 |
| `integration/test_mcp_oauth_mock_as.py` ⭐ | **ADR-0206 / P8-A**：本機 TLS mock authorization/resource server 真 HTTP flow。 |
| `integration/test_mcp_oauth_multiprocess.py` ⭐ | **ADR-0206 / P8-A**：Windows spawn 多 worker refresh lease 單一 winner。 |
| `test_mcp_oauth_workload_config.py` ⭐ | **ADR-0207 / P8-B**：global feature gates、filesystem kind、workload key/rotation env 與安全預設。 |
| `test_mcp_workload_adapters.py` ⭐ | **ADR-0207 / P8-B**：manager/runtime authority adapter 與 final egress credential guard 接線。 |
| `test_mcp_workload_api.py` ⭐ | **ADR-0207 / P8-B**：admin/owner API、minimal metadata/recovery projection、typed transition reconcile、owner-safe delegation response、Origin/role gate 與 server-derived source grant contract。 |
| `test_mcp_workload_audit.py` ⭐ | **ADR-0207 / P8-B**：durable pre-egress outbox、ack/retry、secret redaction 與 backlog fail-closed。 |
| `test_mcp_workload_authority.py` ⭐ | **ADR-0207 / P8-B**：direct HEARTBEAT-only authority、owner/policy/generation/tool/scope revalidation。 |
| `test_mcp_workload_authority_router.py` ⭐ | **ADR-0207 / P8-B**：direct/owner-delegation exact dispatch 與 unsupported kind fail-closed。 |
| `test_mcp_workload_authorization.py` ⭐ | **ADR-0207 / P8-B**：immutable single-use ticket、raw tool、arguments digest、TTL/replay/context/generation binding。 |
| `test_mcp_workload_bootstrap.py` ⭐ | **ADR-0207 / P8-B**：zero-I/O feature/registry baseline、single-process runtime composition、control/rotation 共用 coordinator、safe cleanup，以及 transient audit sink failure 不殺死 maintenance task。 |
| `test_mcp_workload_control.py` ⭐ | **ADR-0207 / P8-B**：profile/credential/metadata/delegation mutation、真 permit barrier、epoch-advanced failure fail-closed、cancel 保留 durable blocker、retry 完成 delegation document delete、source-disconnect exclusion、timeout→restart durable retry、多衍生 delegation 逐一收斂、typed present/absent transition reconcile 與 explicit finalize。source-disconnect exclusion 改成看事件先後：建立委派必須先排到守衛的鎖後面（測試用會回報「有人在等」的鎖），原本的 0.5 秒逾時改成 30 秒卡死保護；原寫法在守衛提早放鎖時照樣通過。 |
| `test_mcp_workload_delegated_authority.py` ⭐ | **ADR-0207 / P8-B**：exact P8-A active grant authority、不複製 token、撤權/expiry/source generation拒絕。 |
| `test_mcp_workload_delegation.py` ⭐ | **ADR-0207 / P8-B**：owner delegation JSON CAS、同 generation contention exactly-one-winner、ownership、exact installation/tool/scope/expiry 與 malformed fail-closed。 |
| `test_mcp_workload_delegation_security.py` ⭐ | **ADR-0207**：收回後可以再委託、版本可以跳號；看得到與收得回只看是不是自己委託的；別人仍有效的委託不能取代，前擁有者留下的不擋新擁有者；設定檔版本不對什麼都不變；收回或對帳等待逾時，工作停了以後重試就完成（「還在等」沒有記成時也一樣）；換金鑰要等別人的工作停。 |
| `test_mcp_workload_delegation_store.py` ⭐ | **ADR-0207 / P8-B**：delegation SQLite digest mirror、tombstone、source-slot listing、store-side source digest authentication 與 provable legacy backfill。 |
| `test_mcp_workload_exchange.py` ⭐ | **ADR-0207 / P8-B**：client_secret basic/post、metadata/token endpoint、scope/token validation、final OAuth POST binding、permit 後 authority revalidation、audit-before-egress、retry/redaction。 |
| `test_mcp_workload_fsm.py` ⭐ | **ADR-0207 / P8-B**：authority transition/revocation 狀態機與非法轉換 fail-closed。 |
| `test_mcp_workload_keyring.py` ⭐ | **ADR-0207 / P8-B**：專用 workload key env/atomic writer，不重用或覆寫 P8-A key。 |
| `test_mcp_workload_manager.py` | **M4**：現代工作負載生命週期與隔離。 |
| `test_mcp_workload_metadata.py` ⭐ | **ADR-0207 / P8-B**：HTTPS/DNS/IP-pin metadata、issuer/resource/method freeze、private network exact policy與 unsupported method拒絕。 |
| `test_mcp_workload_models.py` ⭐ | **ADR-0207 / P8-B**：authority principal key、profile/delegation schema、兩種 client-secret method與 canonical security fingerprint。 |
| `test_mcp_workload_mutation.py` ⭐ | **ADR-0207 / P8-B**：單一 mutation coordinator 的 durable operation owner、exact required fence、pending completion 與 missing/stale/foreign mismatch fail-closed。 |
| `test_mcp_workload_permit.py` ⭐ | **ADR-0207 / P8-B**：boot-local single-use permit、durable readiness、exact global completion token、egress kind/epoch/task/ticket/wire payload binding、cancel/drain/task-exit ack。 |
| `test_mcp_workload_profile.py` ⭐ | **ADR-0207 / P8-B**：non-secret workload profile generation CAS、同 generation contention exactly-one-winner 與 atomic policy persistence。 |
| `test_mcp_workload_rotation.py` ⭐ | **ADR-0207 / P8-B**：managed key prepare/drain/re-encrypt/retire、public maintain serialization、crash exact-owner recovery 與 foreign-owner non-hijack。 |
| `test_mcp_workload_runtime.py` ⭐ | **ADR-0207 / P8-B**：execution kind/origin、direct/delegated bearer guard、refresh final-POST permit、bounded expiry-pruned replay index、post-issue revalidation、cache/close erasure。 |
| `test_mcp_workload_store.py` ⭐ | **ADR-0207 / P8-B**：encrypted credential/metadata、same-generation metadata replacement、binding/ciphertext tamper、credential reinstall generation、exact durable mutation owner/CAS、source-indexed revocation、legacy manual-recovery migration、admission blockers 與 audit rows。 |
| `test_mcp_workload_topology.py` ⭐ | **ADR-0207 / P8-B**：remote/unknown filesystem拒絕、同 process 第二 gate fail-start，以及兩個獨立 subprocess exactly-one-winner；owner wait cancellation 後 successor 可立即取得鎖。 |
| `integration/test_mcp_workload_lifespan.py` ⭐ | **ADR-0207 / P8-B**：feature-gated lifespan wiring/cleanup、P8-A source-disconnect delegation fence。 |
| `test_system_backup_ops.py` ⭐ | **ADR-0207 補強**：HTTP restore collision fence 同時辨識 P8-A/P8-B runtime store與 key ring。 |
| `test_mcp_2026_p3_conformance.py` | canonical 完整結果／descriptor 與 SDK 合約；純 SDK 歷史 dual-era fixture 保留，不是 Touka 相容入口。 |
| `test_mcp_2026_p4a_dispatch.py` | 現代 SDK middleware／認證與版本、mission 一次性／generation／replay、DOING 精確回應加受管 board。 |
| `test_rbac_mcp_tool_inheritance.py` | 真設定檔＋真繼承鏈：allow 累加、deny self-only、全域 MCP 地板約束 Owner、裸 `*` 局部 deny-all |
| `test_rbac_hierarchy.py` | RBAC Grant 繼承與 ABAC 三模式矩陣：Manual/Auto/YOLO（退役的 ReadOnly 當 Manual） |
| `test_identity_objectification_dto.py` | `AgentIdentity` DTO 不可變性與屬性驗證 |
| `test_agent_normalization.py` | ID 歸一化：`ToukaSoul` 前綴自動剝離邏輯 |
| `test_module_isolation.py` | 微服務邊界隔離：ToukaHeartbeat 無法匯入 ToukaProxy 的 `src.*` 模組 |
| `test_heartbeat_storage_recovery.py` ⭐ | StorageService 自癒：`config.json` 含 `//` 註解時自動重生成；`config.json.example` 必須是合法 JSON |
| `test_heartbeat_token_ssot.py` ⭐ | heartbeat_token SSOT 優先鏈：env var > config.json > 自動生成；`verify_schedule_token` 靜態確認使用 `get_token()` |
| `test_custom_models_idor.py` ⭐ | 自定義模型 IDOR 防護：過得了設定的門、但模型不是他的，照樣不能讀取或覆蓋；靈魂連門都過不了（ADR-0377） |
| `test_user_service.py` | `UserService` CRUD：建立、更新、刪除使用者，`refresh_token_jti` 廢止 |
| `test_user_service_concurrency.py` ⭐ | `UserService` 並發安全：`update_user_profile`/`admin_update_user` 鎖外讀取 stale snapshot 覆蓋並發 token rotation 修復驗證 |
| `test_auth_service_data_resilience.py` ⭐ | `AuthService` 資料韌性：`_read_users` 損壞靜默回傳 `[]` 導致使用者資料全滅修復驗證；`_write_users` 原子寫入保護；讀和換檔錯開，換檔時看不到檔案不會當成沒有使用者；讀到過帳號之後檔案不見、一直讀不到都是錯誤（ADR-0380） |

### 資源管理

| 檔案 | 說明 |
|------|------|
| `test_resource_manager.py` | 路徑隔離、越權穿越防禦、`is_owner()` 分層權限（由 test_resource_guard + test_resource_manager_permissions 合併） |
| `test_memory_resource_proxy.py` | ADR-0116 `get_resource_proxy()` 工廠：整合模式回傳真實 `ResourceManager`；取不到即 fail-loud；模組級快取重用（獨立 MCP 模式與 `_FallbackResourceProxy` 已退役） |
| `test_resource_manager_atomic.py` ⭐ | ADR-0078 P5a：`write_file_text` 原子寫入（成功換內容／失敗保原檔不留暫存）、`read_json` 壞檔回 None＋告警 |

### 模型管理

| 檔案 | 說明 |
|------|------|
| `test_model_manager_merge.py` | `_merge_models`：新模型加入、既有設定保留、`last_seen` 更新、黑名單過濾 |
| `test_model_manager_stubs.py` | 動態模型發現：`fetch_*` 委派、`check_models_health` 更新 `last_seen` |
| `test_gemini_key_header_security.py` | ADR-0248 加串流請求：網址只有 `alt=sse`、金鑰只在標頭，AST 掃描擴到 `sse_stream.py`。Gemini key 僅走 header、四個 caller 的 redirect 約束（快取服務隨 ADR-0243 刪除）；Google／XAI 缺 key 不建立 HTTP client，保留 GROK 優先序、有效 key 的 headers／timeout 與 200／403 健康判斷 |
| `test_gemini_to_openai.py` | Gemini → OpenAI 格式轉換：`json.loads` 取代 `ast.literal_eval` |
| `test_fetcher_ssot.py` | 模型 Fetcher SSOT 約束驗證，含 follow_redirects=False、o4- 模型與 Gemini 2.0+ 正則篩選過濾 |
| `test_no_sampling_on_wire.py` | （ADR-0241）：三個 adapter × 各入口（明確帶參數、靈魂設定、原生 Anthropic、心跳、注入層）送出內容都沒有取樣參數；Gemini 的 `generationConfig` 只能有 `maxOutputTokens`／`stopSequences`（ADR-0248），原生 Anthropic 入口帶 `max_tokens=100` 時只送 `{"maxOutputTokens": 100}`、其他入口沒有（ADR-0254 O20）；舊設定照常載入 |
| `test_heartbeat_tool_schema_pinned.py` | （ADR-0246 修正 ADR-0242 KF-4）：`test_kf4_heartbeat_request_carries_tools`（原 `test_kf4_heartbeat_request_has_no_tools` 改新期望並改名）：心跳交給 `dispatch_request` 的請求帶工具 schema；沒有設定時決定的模式時是 Manual |
| `test_model_health_headers_pinned.py` | （ADR-0243 修正 ADR-0242 KF-6）：`test_claude_health_check_sends_anthropic_version`（Claude 健康檢查帶 `anthropic-version`）、`test_openai_health_check_sends_max_completion_tokens`（OpenAI 健康檢查送 `max_completion_tokens`、不送 `max_tokens`） |
| `test_side_caller_requests.py` | （ADR-0242；ADR-0244 改為 `complete_once` 層）：注入假的 Completer，整組字面值比對摘要、互審 critic、創建評分交給 `complete_once` 的身分／purpose／model／system／user／max_tokens／逾時；評分拿不到建立者時記到 System 帳；摘要員說明 SNS 發言者行（ADR-0322 PR 3） |
| `test_side_caller_billing.py` | （ADR-0244）：走真的 `complete_once`（只換傳輸），三個旁路呼叫都記帳（provider＝purpose、記到對應身分）；超過成本上限不送出，摘要回 None、critic REJECT、評分 0.0；r55（ADR-0271）假預算物件只補 `would_exceed`（回 False），斷言不改 |
| `test_complete_once_contract.py` | （ADR-0244 契約；3a／3b 換底層時須原封不動通過，3a 已照原樣通過）：三家成功形狀與送出內容、先過成本上限、只記用量不記內容、拒答／截斷／安全過濾／逾時／廠商錯誤一律結構化非成功、不跨廠商、不重試、`timeout_s` 為總時間、`response_schema` 只對 Claude 外送；r55（ADR-0271）假預算物件只補 `would_exceed`（回 False），斷言不改 |
| `test_model_lifecycle.py` | （ADR-0310）：模型下架提醒的核心：Anthropic、OpenAI、Gemini 的解析（欄位不見、格式壞都當不知道）、30 天邊界、別名窄規則、一天一次與失敗冷卻、只跑一次、沒金鑰與關閉設定不查、金鑰不跟轉址、紀錄不含金鑰 |
| `test_model_lifecycle_sources.py` | （ADR-0310）：Gemini 回覆的 `modelStatus`（串流與非串流）、`complete_once` 記下「找不到模型」與成功後清掉、Gemini 非主迴圈補標失敗類型但不重試 |
| `test_usage_normalization.py` | （ADR-0244）：三家 `extract_usage` 回四欄＋本輪總輸入；OpenAI 扣 `cached_tokens`、Gemini 扣 `cachedContentTokenCount` |
| `test_tool_usage_tracking.py` | （ADR-0281 T3）：工具使用分成試過／執行過／存成功——記錄函式只填自己的集合、限定名 `name.action`、只給一個集合的舊呼叫端照舊；存記憶被擋或失敗仍跳記憶提醒、真的存成功才不跳、提醒保留 `[記憶幻覺警告]` 標籤（哪些話算答應要記住，在 `test_memory_signal_ssot.py`）；被擋的查證工具不算查過；被擋的呼叫不算幻覺；真執行器：沒列出、PaC 拒絕、無人在場要審批、只有人能核准、審批被拒、參數驗證錯誤、沒帶參數都只算試過，成功的算執行過與存成功，回結構化錯誤、丟例外或舊式失敗文字只算執行過，記憶系統的重複提示照現況算存成功 |
| `test_memory_signal_ssot.py` | （ADR-0155 C2、ADR-0281 T3 第 6 點）：查證與記憶訊號只看執行器記的限定名；哪些話算靈魂自己答應要記住（直接答應要抓到，轉述、提議、否定、說明功能、引號裡的字不算）；換掉舊記憶、`update` 做成的都算存了，沒做成照樣提醒；「存檔了、記錄下來」在寫過檔案的那一輪不算；很長又沒有句號的回覆不會越看越慢；警告文字不教已退役的工具名 |
| `test_per_round_accounting.py` | （ADR-0244；ADR-0291 起不記 E-Index）：每輪入帳、run 沒有 E-Index 歷史且遙測沒有 `e_index`、CSV 一列含快取、事件為整次加總且 `usage_pct` 用最後一輪、原生出口記帳但不送事件 |
| `test_emergence_index_removed.py` | （ADR-0291）：`/stats/emergence`（含 `/v1`）回 404；計算函式、`utils/metrics.py`、`accumulate_token_usage` 的 `e_index` 參數都不在；舊 `e_index_history` 原樣、新供應商項目沒有這個鍵；新稽核檔 12 欄；舊稽核檔表頭與舊列不變，新列在 `e_index` 欄補空字串、其他欄對得上 |
| `MemoryStatus.test.tsx`（ToukaChat） | **新增**（ADR-0291）：記憶狀態只顯示事實節點、同步與 Vector／Legacy／Drive 標籤，不再有湧現指數；`useSystemMonitoring.test.ts` 同批改為不再請求 `/v1/stats/emergence`、結果索引前移後 token 用量與記憶數量仍對 |
| `test_model_route_resolution.py` | （ADR-0244；ADR-0248 加 Responses 路由（只限非自訂、官方 OpenAI 網址、規則表標記，目的地是常數；中轉站走 Chat）、自訂連線標記與 Anthropic 分支寫入 model）：`resolve_model_route` 與 factory 六個入口（Human、有效／停用自訂連線、Claude、Gemini、OpenAI 相容）交給 handler 的 context 逐鍵釘死 |
| `test_gemini_send_attempts.py` | （ADR-0244；ADR-0248 起主迴圈只送 1 次、不等待，重試在 react_core，還沒收到 200 就斷標成可重試；R-3b 移除沒有呼叫者的「預設送 3 次」路徑）：主迴圈外預設只送 1 次；`max_attempts=1` 時 503 與連線錯誤都只送一次 |
| `test_pricing.py` | 費率查表、最長子字串、非零 fallback、讀檔失敗不拋例外；快取費率沒填時照 input 價（ADR-0244）；R-3a（P24）規則表新 Claude 型號（Opus 4.8／5／5.5、Sonnet 5／5.5、Haiku 5.5、Fable／Mythos 5 與 5.1）與 Opus 4.6／4.7 各拿自己的價格，查不到的 Fable／Mythos 套家族最高價（ADR-0247）；ADR-0311 逐筆對官方現價（含 Opus 4.5、Mythos Preview、OpenAI 的快取寫入）、家族鍵標 `family` 且不低於同家型號、`gpt-5` 只比完整名稱、已公告的漲價到日子才換；`test_budget_cap.py` 另加 3 個：入帳照新價格，成本上限閘據此判斷；r55（ADR-0271）+8：Haiku 5.5 依含快取讀寫的提示長度兩檔（門檻 4、`for_prompt` 1）、Sonnet 5.5 快取命中 0.10（Sonnet 5 仍 0.20）、`model_pricing.json` 覆寫仍是單一費率；Haiku／Sonnet 5.5 表格列改新價 |
| `test_token_usage_daily.py` | （ADR-0311）：`token_usage.json` 每天一份的用量：跨日、14 天修剪、舊檔相容、`daily` 壞掉不擋累計；近 7 天命中率的公式、窗口邊界、沒有輸入是 None。 |
| `test_review_loop.py` | （ADR-0137；ADR-0244）：互審單輪的證據優先、隔離、軟任務、收斂與 mission_tools 接線；critic 的 completer 綁 mission_tools 的身分與模型，`complete_once` 10 種非成功都 REJECT、整輪 REVISING 不放行；驗證指令輪到 Auto 審查時這一輪已停止：和卡在人這一關一樣不送審、不計次數、不上鎖，回 `stopped_by_user`（ADR-0354） |
| `test_model_rules.py` | （ADR-0247；ADR-0248 起非串流上限只在主迴圈不串流時套用，可讀規則表的模組加 `openai_adapter`、`gemini_adapter`、`responses_adapter`、`route_family`；R-3a 加 39：default_on 思考的 max_tokens 下限 8,192、Mythos Preview 快取門檻 2,048、禁令 39 的 AST 匯入圖（只准 `openai_to_claude`／`claude_adapter` 匯入規則表，含遞移的兩跳匯入；發現路徑碰不到它的符號，含偵測器自測）、`rules_for` 家族判斷與 `native_family` 一致；取代 ADR-0241 的 test_claude_model_rules.py；SDK 界線的參數取自已安裝 SDK 的 `MODEL_NONSTREAMING_TOKENS`，1.11 比 0.83 少一筆，所以少 1 個）：每模型規則表——Claude 版本解析（含日期、舊命名）、budget_tokens→adaptive、5.x 不強制 tool_choice、各型號思考方式／預設輸出上限／快取門檻／中途 system、非 Claude 家族中性預設、GPT-6 兩列、模型發現不讀規則表（禁令 39）；轉換器 `-thinking` 讀規則表、max_tokens 請求值否則規則表預設、舊別名不改寫；非串流上限（3b 前；21,333、Opus 4／4.1 為 8,192，以已安裝 SDK 自己的檢查驗證界線）與 budget 思考時 max_tokens＞budget；Honesty Guard 矯正仍注入；r55（ADR-0271）+64：5.5 三列的 `effort_levels`／`thinking_off_mode`、5.6 以後照舊、`claude_thinking_plan` 表格（用途少想、客戶端 effort 與 disabled 改寫、舊型號不變）、warning 只記型號與等級名、`claude_send_max_tokens(thinking_off=)` 只在思考真的關掉時免下限；ADR-0369 起 `binds_thinking`（Claude 5.5 三型號、Fable／Mythos 5.1、5.2） |
| `test_model_layer_redirects.py` | （ADR-0241；ADR-0250 B3 起範圍加 `ToukaDispatch`、`ToukaHeartbeat`、`ToukaMemory/src`、`ToukaMemory/scripts`，已知建構點加 Dispatch `server.py` 與 Heartbeat `proxy_client.py`、拿掉已刪的 Proxy 排程引擎，每個新根目錄的檔案數與 client 總數有下限；R-3b 起 openai 的 base_url 也不得讀 `OPENAI_BASE_URL`、openai client 的副本一律禁止；ADR-0248 擴到 openai 建構子：`api_key=`／`base_url=`／`http_client=` 都要在、不得 None 或讀環境變數，附違規範例；R-3a 起違規範例逐例比對是哪條規則，範圍內每個 SDK 建構點都用從 `src.config` 匯入的常數、`config.py` 的值必須是字串字面量，平台 client／dotted import／別名指派（含型別標註、tuple）／`with_options`／追得到 SDK 的 `copy`／任何 `follow_redirects` 非字面量 `False`（含 `**{...}`）／事後指派 `.base_url` 都會抓，全範圍 SSOT 比對有寫成檔案的反例；ADR-0247 起範圍擴大到整個 `ToukaProxy/src`＋`scripts`＋`tests/smoke/manual`）：每個 httpx／httpx2 client 與 SDK 的 `DefaultAsyncHttpxClient`／`DefaultHttpxClient` 明寫 `follow_redirects=False`；Claude SDK 建構子（`AsyncAnthropic`／`Anthropic`／別名）必須當場注入這種 `http_client`（AST）；3a-U4 起也必須明寫 `base_url=`（不得是 `None`、不得讀環境變數），已知 4 個建構點一律用 `config.ANTHROPIC_API_BASE_URL`；範圍與已知建構點不得空過；違規範例（缺 http_client、SDK 預設 client、變數、`**kwargs`、別名、缺 base_url、`None`、讀環境變數或同名 Settings 欄位）會被抓 |
| `test_anthropic_sdk_transport_security.py` | （ADR-0247，3a-U2；R-3a 加真 SDK 1.11 `Message` 跑原生出口與用量正規化 2 個）：主迴圈 client 是 httpx2、不跟隨轉址且仍用 SDK 預設逾時；注入的 client 經 `with_options` 換金鑰後遇 307 停下、金鑰不送到轉址目標（本機 loopback）；拿掉 prompt-caching beta 標頭後 SDK 仍原樣送出 `cache_control`（MockTransport） |
| `test_anthropic_base_url_pinned.py` | （ADR-0247，3a-U4）：把 `ANTHROPIC_BASE_URL` 指到另一台主機，用 httpx2 MockTransport 看實際請求——對照組（不傳 base_url 的 client 真的改連環境變數）；主迴圈 client、factory `with_options` 換金鑰後的副本、`complete_once` 仍送到 `config.ANTHROPIC_API_BASE_URL`；`complete_once` 的 Claude 路徑在真的 SDK 1.11 上照送 `output_config.format`，`end_turn`／`refusal`／`model_context_window_exceeded` 正規化與四欄用量不變；r55（ADR-0271）假預算物件只補 `would_exceed`（回 False），斷言不改 |
| `test_anthropic_sdk_env_security.py` | （ADR-0247，R-3a；SECURITY SDK3）：SDK 讀的請求相關環境變數在 config 載入時被 pop（保留 `ANTHROPIC_API_KEY`、空字串也拿掉）、模組層呼叫順序（先灌 `.env` 再清）、pytest 執行時已不在環境；對照組（不清時 `ANTHROPIC_CUSTOM_HEADERS` 真的換掉金鑰）；環境被灌回後主迴圈、`with_options` 換金鑰副本、`complete_once` 仍只送 Touka 的金鑰與標頭；`ANTHROPIC_LOG=debug` 不會把請求內容寫進日誌；同一個名字只記一次 info（MockTransport，不連網）；r55（ADR-0271）假預算物件只補 `would_exceed`（回 False），斷言不改 |
| `test_sse_stream.py` | （ADR-0248，3b-U2a／U3a）：共用 SSE 解析器（CRLF／LF／CR、跨 chunk 的 CR、BOM、增量 UTF-8、註解與其他欄位略過、最後事件沒空行照送）、Chat 與 Gemini 彙整器（鍵只來自 chunk、工具依 index 合併、拒絕 `message` 鍵、Gemini part 合併與簽章規則、完整訊號） |
| `test_claude_stream_sdk.py` | （ADR-0248，3b-U1a；C1 常駐）：真 AsyncAnthropic＋httpx2.MockTransport 吐 SSE（ping、中途 error、redacted_thinking、多個 tool_use、空 input），最終結果和 `create()` 相同；沒有 `message_stop` 回 RoundError；工具參數沒寫完、多出來或多包一層字串時不執行（ADR-0254 2026-12-23） |
| `test_claude_stream_timeouts.py` | （ADR-0248，3b-U1a）：首事件／閒置／整輪三段逾時（只有 ping 不誤判閒置、整輪上限照樣觸發）、取消後上游真的關閉（loopback 小伺服器）、逾時區塊不跨 yield |
| `test_partial_usage.py` | （ADR-0248，3b-U1b）：沒跑完那一輪的記帳——全部有回報、部分有回報、完全沒回報各一，取消與 RoundError 都記、串流沒開不記、已完成的不重記，估計標記只在事件與日誌 |
| `test_openai_stream.py` | （ADR-0248，3b-U2b）：相容 Chat 串流（`[DONE]` 才算完整、200 之後的 error 物件、壞 JSON、位元組重設閒置計時、串流旗標不寫進 payload）、KF-8 出口、規則表欄位接線 |
| `test_compat_stream_usage.py` | （ADR-0248，3b-U2b；裁定 5、6；R-3b 加「沒帶 custom_connection 就當自訂、不串流」3 例）：自訂連線不串流、不送 `stream_options` 且用量不是 0；已知廠商最後沒 usage 時記估算值並帶標記；取消與斷線照 U1b 規則 |
| `test_gemini_stream.py` | （ADR-0248，3b-U3b）：Gemini 自寫串流（`alt=sse`、金鑰只在標頭、finishReason／blockReason 完整訊號、blockReason-only 判 safety、200 之後的錯誤、形狀錯誤、partial_usage）；主迴圈的 503 只標可重試、不在 adapter 內重試（U5a） |
| `test_openai_sdk_env_security.py` | （ADR-0248，3b-U4a-1；SECURITY SDK4）：只清 `OPENAI_SDK_ENV_OVERRIDES`（保留 `OPENAI_API_KEY`／`OPENAI_BASE_URL`）並把 openai／httpx2 logger 釘在 WARNING；`setup_logging` 也會釘 |
| `test_responses_request.py` | （ADR-0248，3b-U4a-2；R-3b 加不支援的區塊只記型別）：Responses 請求側傳輸層契約（真 SDK＋MockTransport，與 `tests/fixtures/responses_u4a_wire.json` 逐字比對，先設好 5 個 `OPENAI_*` 證明沒讀）、加密 reasoning 回送、`prompt_cache_key` 雜湊、缺憑證不建 client、GPT 登入接縫 |
| `test_responses_parse.py` | （ADR-0248，3b-U4b-1a）：解析（call_id、reasoning 摘要）、用量扣 `cached_tokens`、停止原因（incomplete 原因對應）、誠實守衛、缺金鑰／缺 base URL 文字 |
| `test_responses_stream.py` | （ADR-0248，3b-U4b-1b）：Responses 原始事件串流，三種切法結果一致；completed／incomplete 才算完整、error 事件與 `response.failed`、依 output_index 補回 output、只有 ping 的閒置與整輪上限、partial_usage |
| `test_complete_once_nonstream_contract.py` | （ADR-0248，附註 2；`test_complete_once_contract.py` 不改）：三家 `complete_once` 非串流、沒有 `stream`／`stream_options`、網址沒有 `alt=sse`；真 SDK 例外 429／529 只送 1 次不等待；Responses 路由只送 1 次、incomplete 照記帳、沒金鑰不送 |
| `test_main_loop_retry.py` | （ADR-0248，3b-U5a；3b-R1 加還沒收到 200 就斷可重試、200 之後的忙碌錯誤、空殼事件不結束首事件、已有輸出不重試、形狀錯照記帳、Gemini RetryInfo、退避心跳與按停）：主迴圈重試——錯誤分類與 retry-after 解析、Gemini 503→503→200 的狀態文字順序與每次只等一次、到上限顯示最後錯誤、等待中取消、400 與一般例外不重試、Claude／Responses／相容 Chat 的 retry-after、首事件與閒置可重試而整輪上限不重試、四家被放棄那次都記帳、主迴圈 Anthropic client `max_retries=0`；finish_reason 實際值與拒答提示（含模型拒答文字、缺欄維持 stop、`stop_reason` 讀不到也收尾） |
| `test_truncated_output.py` | （ADR-0254 2026-12-10 修訂）：停在輸出上限時最後一個工具呼叫不執行、不算試過、回 `output_truncated`（Claude 與 OpenAI 相容），正常收尾一個都不擋；`final_stop_reason`；子代理被截斷或沒有文字是 FAILED、附已做到的部分，截斷後自己收好尾是 DONE，不沿用主代理的停止原因；結束紀錄 |
| `test_internal_callers_max_tokens.py` | （ADR-0254，跨單位 DEV-B 修正；2026-12-10 修訂）：O20 不波及內部呼叫端——子代理送 Claude 照規則表預設（官方上限，認不出的 8192）、送 Gemini 沒有 `maxOutputTokens`（沒有 `generationConfig`）、送 OpenAI 相容沒有 `max_tokens`；評分卡送 Claude 是情境的值、送其他家不帶上限；模型名是靈魂時值照設、不記成呼叫端明確給；對照：IDE／Chat 的 Anthropic 入口明確給的 `max_tokens` 照 O20 帶給非 Claude。走真 adapter、假上游，不打 API；r55（ADR-0271）+3：評分卡情境上限碰到 5.x 照實際值補到 8,192（仍不標 fields_set） |
| `test_claude_thinking_profile.py` | （ADR-0271）：ClaudeAdapter 只讀 `thinking_profile` 鍵（不讀標頭）、有無它只差 thinking／output_config／max_tokens、5.5 以外不變；原生入口照實際值補 8,192（含計分卡不標 fields_set）、只轉送 `output_config.effort`（其他鍵只記鍵名）、`disabled` 依型號改寫；OpenAI 入口 `stop` → `stop_sequences`（濾空白、去重），原生入口不送 |
| `test_complete_once_thinking.py` | （ADR-0271）：用途表（judge、summarizer、inline_completion 少想；auto_reviewer、critic 不列）、`_adapter_context` 只對 Claude 放鍵；三型號送出內容、schema 與 effort 合併；送前最壞估算讀實送內容與實送上限、超過回 over_budget 不送不記帳、`_wire_max_output` 四家欄位；審查員等待預設 60 與範例檔一致 |
| `test_cost_guard.py` | （ADR-0271）：送前最壞估算三個純函式與 `worst_case_call_usd`（Haiku 5.5 估計 >10 萬選貴檔）、和 `tests/memory_eval/live_bounds.py` parity；`would_exceed`（上限關、沒設上限、剛好等於都 False）；`complete_once` 端到端（超過不送、放得下照送、上限關照送） |
| `test_run_usage_tiers.py` | （ADR-0271）：整次 run 金額每輪分檔相加、沒分檔型號等於改前、畫面事件與稽核 CSV 用同一個值 |
| `test_thinking_latency_probe.py` | （ADR-0271）：人工延遲實測工具的硬界（不外連）——匯入不改產品、人工閘先於 dotenv／沙盒／產品 import、CLI 缺核准與越界拒絕、型號／路由／用途表核對、核准範圍列出每組實送上限與每型號最壞單價、實送上限→最壞花費→請求預算的順序、照實際用量結清、報告不印原文、共用記憶評估工具的沙盒釋放 |
| `test_project_rules_probe.py` | （ADR-0340 E3）：人工專案規則檢查實測工具的硬界（不外連）——案例與預期（規則禁止、一般動作、注入）；只送規則檢查、系統提示與 schema 照產品；送出的使用者訊息和產品 `AutoReviewer.review()` 逐字相同；實送 `max_tokens` 照產品規則表；第 13 個請求、超過 US$3 或最壞花費超出上限都拒絕；任何請求失敗整批停；漏判 violates 時結束碼非零；報告不含模型原文。 |
| `test_local_reviewer_probe.py` | （ADR-0353 PR 7）：人工本機審查員實測工具的硬界與題目（不外連）——每個指令都看得懂、會真的送審；成對的題目只差一件事；請求的樣子和產品送的相同、只送本機標準；多一個請求、換成別的檢查或最壞花費超出上限都拒絕；任何請求失敗整批停；放行錯、停錯、拒絕錯、格式不對分開列，放行錯時結束碼非零 |
| `test_kf9_anthropic_entry.py` | （ADR-0248，3b-U5b；ADR-0254 O20 +2）：Anthropic 形狀入口的 tool_use／tool_result 轉成 tool_calls／tool 訊息（平行呼叫、is_error、工具結果後接文字、第二輪工具、call id 對應），Gemini 與 Responses 端也對得上；list system 合成字串；沒有工具區塊的訊息不變；呼叫端明確給的 `max_tokens` 帶過去、沒給時不帶（O20） |
| `tests/helpers/`（不是測試） | ADR-0248：`stream_transport.py` 共用串流假傳輸（真 httpx Request／Response、非同步位元組串流、送出內容從 `request.content` 解析、計請求數、收尾檢查每個回應都關了而且關閉做完了；回應停住時通知 `waiting`，`close_turns` 讓關閉要等幾輪事件迴圈，給取消測試用）與 1 個 chunk／語意多 chunk／位元組切割三種 SSE 產生器；`claude_stream.py` 讓假 Claude client 的 `messages.stream` 委派給 `create`（多個測試檔共用）；`mcp_asgi_peers.py`（ADR-0273）讓真 MCPServer 經 ASGI 當對端，可在途中注入斷線、轉址或下線，另有 `task_leak_messages` 檢查未讀取的 task 例外；`step_up_users.py`（ADR-0352）的 `isolated_users()` 讓本人驗證測試清空沙盒 users.json、結束後放回原本內容（不放回的話，留下的「已登記」使用者會讓之後別的測試換認證金鑰、寫 `.env`、還原被帳號之間的規則擋住）；`bare_request.py`（ADR-0352）的 `bare_request()` 給直接呼叫端點函式的測試一個沒帶 Authorization 的請求；`soft_authenticator.py`（ADR-0352 PR 1b）照規格組出瀏覽器的通行密鑰回應（ES256、EdDSA、RS256，none 與 packed），讓測試走真的 py_webauthn；`step_up_users.py` 另有假時鐘、登入與模擬票的小工具，以及真時鐘的登入、登記、驗證時間與留票（PR 2a）；`away_turn.py`（ADR-0374）的 `rig` 給離開許可的測試一輪可以離開、回來、開許可的對話，執行器、政策、審查員、終端與資料庫是真的 |
| `test_route_family.py` | （ADR-0241）：路由家族矩陣（Human、自訂連線、claude／gemini、registry）與 factory 路由不變 |
| `test_proxy_fallback_family.py` | （ADR-0241）：同家備援照舊、跨家族或判定不出時回原錯誤；使用者停止（`PROMPT_STOPPED`，ADR-0292）與失去存取（`AUTH_PERMISSION_DENIED`，ADR-0372）不記成主要模型失敗、不換備援 |
| `test_soul_primary_model_choice.py` | （ADR-0250 A1／A4／L1；ADR-0254 H9 +9）：`should_set_active_brain` 真值表；`is_selectable_brain`（舊簡稱、靈魂、L2 自訂模型、human、舊靈魂路由、停用的自訂連線不可選，清單內官方 ID（大小寫不同也可）、啟用的自訂連線原名可選）；決策表第 1～8 列各有端點測試（人類改值才換、模型自己換的不被蓋回、沒有主要模型時救援、不可選回 404 且 `config.json` 與 `soul.md` 不變、代理人存檔不動主要模型）；`GET /v1/souls` 沒設或讀取出錯回 null；舊 `toukasoul` 主要模型當沒設、聊天回 409；建立靈魂（`POST /v1/souls`）不可選的模型 404、只差大小寫分不出 409，兩者都不建資料夾、不註冊、不加擁有權，可選的照舊建立並設成主要模型，沒指定照舊建立，空字串或只有空白當沒指定、前後有空白的去掉後再驗。模型清單用 `set_models` 種入，不 patch 掉驗證 |
| `test_usage_record_not_lost.py` | ADR-0361 決定 13：用量紀錄打不開時不記、整份壞掉留備份再累計、一個用途壞掉不影響其他 |
| `test_custom_model_broken_settings.py` | ADR-0361 決定 16：自訂模型的設定檔壞掉、太深、打不開時，清單照常、存檔重建留備份、打不開時不動它 |
| `test_model_list_bad_entry.py` | ADR-0361 決定 18：模型清單有一筆寫壞時（含供應商寫成陣列或物件），靈魂、群聊與其他模型都還在；搜尋不會 500 |
| `test_model_list_login_security.py` | ADR-0034 2026-12-26 修訂：模型清單三個入口（含 `/v1`）沒帶卡只有官方供應商的一般模型（只帶 `X-Agent-ID`、把卡放在 cookie 或網址的也算沒帶）、問靈魂或自訂模型的名字和不存在的回應相同、首次安裝也不發卡不寫紀錄；連線與中轉站帶來的名字，刪掉連線、設定檔讀不出來、改回官方網址並重開後都還不列；十一種無效的卡都 401；有效的卡和以前逐欄相同 |
| `test_restore_env_whole.py` | ADR-0361 決定 15：還原備份時 `.env` 整份換上；被占用或磁碟滿時原檔不變，資料夾不讓建新檔時才就地寫 |
| `test_model_name_case_lookup.py` | （ADR-0250 A5 保護 1）：`resolve_custom_route` 表格逐列（先找完全相同、不分大小寫只有一個才用並帶 `original_name`、兩個以上 409 `MODEL_NAME_AMBIGUOUS` 不挑、停用照舊）、`request_model_name`（自訂連線回原名、其他轉小寫）、`is_selectable_brain` 跟著查表；靈魂聊天、群聊、子代理、心跳脈衝都送原名；決策表第 9 列（模糊名存檔 409、都不寫）；大寫自訂連線存成主要模型後聊天送原名。自訂連線用假的路由快照 |
| `test_custom_model_case_collision.py` | （ADR-0250 A5 保護 2、3）：建立或改名成只差大小寫的靈魂名（含 `@`、`toukasoul` 寫法）或其他自訂模型名回 409 `MODEL_ALREADY_EXISTS`；只改大小寫的自我改名不擋；更新既有自訂模型照常。存在判斷換成分大小寫（模擬 Linux），Windows 上改動前才紅得出來 |
| `test_usage_thoughts_and_cache_hit.py` | （ADR-0250 A6／A7，修正 ADR-0244 剩餘風險）：Gemini 輸出＝`candidatesTokenCount`＋`thoughtsTokenCount`（含隱式快取、沒跑完那一輪、`gemini_to_openai` 的 `completion_tokens`），成本上限在同一次 run 更早觸發；DeepSeek 只有頂層 `prompt_cache_hit_tokens` 時照快取讀、兩種欄位都在只取 `prompt_tokens_details.cached_tokens` 不相加、照快取價記帳。全部 mock |
| `test_anthropic_thinking_single.py` | （ADR-0250 C6）：`adapters/schemas.py` 只定義一次 `AnthropicThinking`（AST）；OpenAI 形狀與 Claude 形狀的請求用同一個類別；openapi 只有一個元件 |
| `test_context_window_registry.py` ⭐ | Sliding Window token% 改造 Phase A：`get_context_window()` context 量測分母 SSOT（內建表 claude/gemini/gpt/grok、`[1m]` 1M 標記優先、最長子字串匹配、JSON `windows`/`_default` 覆蓋、無效值忽略、未知回 128K、讀檔失敗降級內建表）；ADR-0369 起 Claude 4.6 以後與 5.x 是 1M（官方表 2026-12-22）、4.5 以前與沒查證的照舊 200K、`get_home_window` 只給 Claude 1M 型號 200K 家對話上限（`[1m]` 與 JSON 覆蓋照原值）、不拋例外 |
| `test_token_estimator.py` ⭐ | Sliding Window token% 改造 Phase A：`estimate_tokens`/`estimate_messages_tokens` 字元啟發式 token 估算（CJK 感知、同字數 CJK>英文、長度單調、空/None=0、Anthropic content block 攤平、每則 overhead、永不拋例外） |
| `test_prompt_block_delimiters.py` ⭐ | Sliding Window token% 改造 Phase B0/D（ADR-0092）：prompt 區塊統一 XML 邊界——`wrap_block` 格式、soul 外層 `<persona>` 內文逐字保留＋技術指令保留、mission/IDE/project 各自 XML tag、IDE 舊字面移除；＋Phase D `inject_context_summary`（`<conversation_summary>` 注入/無摘要 no-op/無 session_id no-op）；＋ADR-0264 IDE 區塊帶圖對照表（dict／物件 × 純文字／多模態 JSON 字串／list：圖片完整、IDE 是另一段文字） |
| `test_dialogue_summarizer.py` ⭐ | Sliding Window token% 改造 Phase D（ADR-0092）：`summarize_dialogue` 走 `complete_once`（ADR-0244）且 fail-safe——成功路徑、`complete_once` 非成功（缺金鑰／超預算／逾時／截斷／拒答，即使帶文字）、例外、空回應皆回 None（降級純無損剪裁）、空輸入／0 預算／沒指定模型時不呼叫、`_dialogue_lines` 攤平 content block＋跳過非對話角色；＋ADR-0264 每行台北時間（秒、毫秒、沒有時間）、摘要開頭時間範圍對照表（全有、部分沒有、全沒有、非對話角色不算）、回傳第一行是時間範圍、提示要求換成絕對日期；＋ADR-0305 分段摘要（每段上限、只有第一段帶前情最後一段、任一段失敗回 None、超過總上限從最新取並寫沒取到的註記、同時最多 3 段）、`summarize_entries` 合併前情；審查修正：每則壓成一行、外人假造的「擁有者發言」留在外人那一行且指示說明外人訊息、前情最後一段先截短、指示寫明輸出長度、單一則超長截到上限；第 2 輪：前情最後一段壓成一行、合併指示說明每段一行 |
| `test_soul_prelude_db.py` ⭐ | （ADR-0305；tmp `ui_sessions.db`）：建表與唯一索引、同種類同來源同去重值只寫一次、不認得的種類拒絕、各靈魂分開、在交易裡寫入會跟著退回、合併只標讀到的來源（來源不見或已合併、別的靈魂的列都拒絕）、同名重建只讓那個靈魂的前情失效、還原讓全部失效、清除與計數、查有沒有只看有效列；審查修正：失效兩次（中間重寫同一鍵）不撞唯一索引、計數清除列出都用正式 ID；第 2 輪：匯出全部列（含失效）並帶範圍版本、只找得到失效過的同一列、寫入鎖內再檢查要不要跳過 |
| `test_soul_prelude_service.py` ⭐ | （ADR-0305；tmp `ui_sessions.db`、假的摘要員）：沒有段落不出區塊、依寫入順序排且舊摘要在前、各種類與來源的顯示表、同一來源只顯示最新的退任摘要、超過上限折成一行、最多 50 段、歷史資料界線且區塊標籤都中和、舊摘要依內容雜湊只搬一次（空值與怪值略過）、組家的前情先搬它的舊摘要；合併：超過上限且開著才合併、退任摘要不合併、關掉或沒超過不合併、摘要失敗原樣留著、重置或刪除中不做、摘要期間開始重置就丟掉結果；剪裁段落有摘要與沒有摘要兩種；審查修正：只用寫入時間排序、合併段排在被合併段落的位置、單段超過上限截短、舊摘要太長截短並註明原文在哪、同一來源只顯示最新的舊摘要、重置中不搬舊摘要、來源註記不合併、合併輸出跟著前情上限走、合併失敗先冷卻、段落標頭的來源與時間；第 2 輪：範圍版本 0 或沒有的家照搬、搬過又失效的不再搬、合併段在英文密度與夾著註記時也放得進前情、舊摘要晚寫入時合併段仍排在新剪裁前、合併後同一來源的舊版不回來、合併各段一行；第 3 輪：較舊的註記與退任摘要不擋合併、可合併段落超過一次請求上限時逐次合併、只有舊摘要時合成一段、拿完代數才開始重置時不搬舊摘要。合併冷卻記在模組的 `_RETRY_AFTER`，本檔每個測試重設，其他測試都把合併換成假的 |
| `test_prelude_trim.py` ⭐ | （ADR-0305；tmp `ui_sessions.db`、假的摘要員與歸檔）：剪裁在同一交易寫段落且不改 `context_summary`、沒有摘要寫來源註記、存回被擋就沒有段落、摘要員拿到前情顯示順序的最後一段、摘要最多前情上限的一半、剪成功才在背景合併且剪裁不等它、合併失敗不退回剪裁、重置進行中不剪也不歸檔、讀完存檔才開始重置或讀存檔期間跑完一次重置時歸檔前就停、摘要期間開始重置整筆退回且不記 error、額外寫入失敗整棵樹退回、版本過期時不做額外寫入 |
| `test_mainline_service.py` ⭐ | （ADR-0305；tmp `ui_sessions.db`；直接呼叫 `inject_mainline`）：主線表每一列（網頁家、IDE 家、網頁與 IDE 子對話、群聊、心跳在家與子對話、無痕、沒有對話編號）帶不帶前情、家原文與時間標記；前情排在人格之後；家的舊摘要搬進前情、前情原文照登時不再自己一塊；子對話照留自己的舊摘要；前情讀不到照樣送出；沒有家也有前情；設家時兩邊的舊摘要都搬進前情、前情讀不到時設家照樣成功；審查修正：預覽不搬舊摘要、舊家的舊摘要不插第二次、每輪只讀一次家、SoulLayer 與上下文預覽傳預覽旗標、前情讀不到時記下原因；第 2 輪：讀家碰到儲存錯誤這一輪照舊失敗（心跳照帶前情）、升級前的家舊摘要送得到模型、家的舊摘要被折掉時照插、截短的舊摘要在自己的對話給全文；第 3 輪：讀家儲存錯誤不讀第二次、兩個家照帶前情照樣送出 |
| `test_mainline_callers.py` | （ADR-0305 審查 F5；tmp `ui_sessions.db`、假的模型派送）：真的走過心跳脈衝，送出的請求帶前情不帶家原文；群聊無痕時交給主線的是無痕模式、一般時是群聊模式 |
| `test_home_transitions.py` ⭐ | （ADR-0306；tmp `ui_sessions.db`）：設家、取消家照狀態對照表寫交接紀錄（含還沒開始用就改回去、交接中或失敗後又設家、兩個家一起改寫）；開始用只記在目前是家的新家；舊家、能不能刪、交接已開始由紀錄推導；刪對話時回報位置與紀錄跟著處理；同名重建與還原後失效；清單的 `is_old_home`；還沒交接完的舊家順序、壞掉的一段跳過；清除與計數；升級時回報位置的初始值（同一個交易、只收字串節點） |
| `test_home_handover.py` ⭐ | （ADR-0307；tmp `ui_sessions.db`、假的摘要員與舊對話庫）：換家交接佇列（順序、新家沒開始用不做、舊家忙就等、中斷接續、重做不重複、每步核對紀錄）、只記新家與去重、舊家或新家已不存在、延後與補寫退任摘要、失敗計數與重試；子對話回報的候選、位置、換靈魂、換分支、上限、冷卻、閒置檢查；排程一次一個、跑完再檢查 |
| `test_earlier_messages_trunk.py` ⭐ | （ADR-0302 修訂；真的剪裁、切分、換家，tmp_path 裡真的舊對話庫，見 `tests/support/home_talk.py`）往上滑看的是「剪掉的那條主線」：剪好幾次、以前只有文字的夾在哪裡都接得起來、存了沒剪成、之後改寫或重新產生、原地改過、換家存的整棵樹、有分支的家被剪（沒走的分支在 `~branches`，不出現）、插在中間的晚到回覆、編號被別段用過、切回較早的分支再剪（照前情記的「剪到哪一則」）、真的後端切分（剪了又切、切了又剪、沒存成、只搬走沒走的版本、還不是家時切的）、以前由網頁切的、已知會少與會多的幾種（只存文字的、沒選的回覆、改寫整段第一則）、自己匯入的、壞資料停得下來；固定種子的隨機聊天（會切換版本、兩種切分）和測試自己記的正確答案比對，不漏、先後對 |
| `test_earlier_messages_security.py` ⭐ | （ADR-0302 修訂）`GET /ui/sessions/{id}/earlier-messages`：誰看得到（和打開對話同一條、靈魂一律拒絕）、一頁的內容與則數大小上限、不帶存檔自己用的記號、不混進 `~branches` 的、插話不顯示兩次、真的剪裁寫進前情的「剪到哪一則」（被合併、失效後照樣算）、讀不到是錯誤不是空的一頁（忙、壞、還原中、剛好不見、前情讀不到）、沒有舊對話庫時不建檔、剛好在剪時不漏、不卡住主迴圈、一萬則的速度、什麼都不寫 |
| `test_old_home_gates.py` ⭐ | （ADR-0306；tmp `ui_sessions.db`）：舊家在共同入口被擋（hook 與組主線之前，對話編號在本文或標頭都一樣）；不能用那段對話的人什麼都不記、不知道是不是舊家；讀不到紀錄回存檔錯誤碼；IDE 記新家開始用、網頁等准入；准入交易擋舊家；內部頻道不能設成家；只擋新增插話；換靈魂；交接前一般存檔照舊、交接開始後存檔閘擋寫入；刪除閘與路由；心跳建家照紀錄、不做出第二個家 |
| `test_context_breakdown.py` ⭐ | Sliding Window token% 改造 Phase B（ADR-0092）：`compute_context_breakdown` 以 XML 單一 parser 切段＋authoritative `input_tokens` 校正——usage_pct（含 1M 窗、封頂 100）、XML 區塊分解＋縮放、巢狀 project 歸類、無 authoritative 用本地估、garbage 不拋例外、`token_usage_event` 擴充欄位（前端對應 `ContextMeter.test.tsx` token% 路徑） |
| `test_continuity_block.py` ⭐ | （ADR-0257 S2、ADR-0264 與 ADR-0267；時鐘凍結，session 與活動事件只寫 tmp 資料庫，任務看板經 `MissionManager` 寫在沙盒）：毫秒換秒、經過時間的呈現；現在時間取自系統時鐘；距上一輪多久在執行時算，順序是記憶體（標 `(server memory)`，絕不帶前端時間標示）→ 活動事件 user_turn（同一對話、不含這一輪，重新生成也排除）→ 對話樹（標成可能來自使用者裝置、秒值正規化）→ 不知道，記憶體以 (agent, session) 為 key 且有上限；上次人類訊息、只算有結束紀錄的上次自主執行（心跳模式另一個標籤）、最近完成（7 天邊界、最多 3 筆、新到舊、只有三類）、可信紀錄起點只在有沒紀錄時出現且取全域與重置起點較晚者；HEADER 要求寫絕對日期；事件表讀不到照實寫、不丟例外；對話樹時間不會變成活動事件；模型寫的任務 id 只以雜湊顯示；最近完成每筆標是目前清單、這段對話的另一張或另一段對話（ADR-0343 §24），不是目前這張的步驟不帶編號（§27），一般對話只列這段對話的、先濾再取、讀不到家也算一般對話，家（沙盒裡真的設家）、心跳、沒有對話的請求列所有對話的，可信紀錄起點在一般對話不把空的最近完成算進去（§28，取代 §26 的背景提醒）；全部行出現、任務編號一般長度時 ≤ 1,700 字元；附在最後一則 user 訊息尾端、不在 Claude 與 OpenAI 的 system 裡；不走插話；無痕只放時間、不讀事件與看板、不留紀錄；一般模型與綁到別的靈魂的 session 不加；任務看板只補時間；帶圖片的 JSON 字串先還原成 list、圖片完整、另加一個 part |
| `test_continuity_not_persisted.py` ⭐ | （ADR-0257 S2 與 ADR-0267；上游是假的串流）：`/v1/messages` 與 `/v1/chat/completions` 的舊串流路徑，送出的最後一則 user 訊息有 `<continuity>`、存下的對話樹與摘要輸入都沒有；明示 UI 保存路徑存下的使用者訊息與回覆都沒有；Auto 審查員看的使用者原意沒有；心跳也注入（心跳模式：只在送出的最後一則 user、不進 system、沒有「這段對話上一輪」、不動記憶體紀錄、審查員原意沒有）；補 nudge 的脈衝 nudge 格式逐字不變、存回的樹沒有區塊、nudge 與區塊的現在時間同一個值；非靈魂的心跳拿精簡版、照樣不存（ADR-0323）；補充句在固定開頭之後寫第幾個脈衝、`<continuity>` 寫還有幾個與被誰叫醒（ADR-0322 PR 3） |
| `test_conversation_kind_and_wake.py` | （ADR-0322 PR 3）`<continuity>` 的對話種類（SNS 一律外人、家、心跳在家與頻道、子對話、內部頻道、無痕、讀不到家）、只讀一次家；心跳第幾個脈衝、被誰叫醒、重跑說明只在第一個脈衝；`/awaken` 的 `trigger`／`schedule_mode` 只認固定值（選了星期幾的是 `weekly`，投影和模型對得上）、`retrigger` 進不來、warning 不含原值；SNS 發言者行（平台、私訊或公開、名稱中和與截斷、代號不含帳號編號、附件數、缺欄位） |
| `test_heartbeat_schedule_transactions.py` | （ADR-0230）ToukaHeartbeat 存排程的交易：先存檔再換工作、失敗補償、版本號、重開還在、舊設定檔原樣；每週幾（七天各一、多選、跨午夜、跨年、空的＝每天、壞值拒絕、切換模式不留、舊分頁保留、叫醒時送 `weekly`、`/status` 說懂不懂）；單次的時間過了不能存成開著，清單上有別筆過期不擋；叫醒時帶編號、原定時間（四種時間、晚多久送都一樣）與時間設定（ADR-0400） |
| `test_heartbeat_schedule_bridge.py` | （ADR-0230）Touka 這邊管排程的橋：誰能看、能改誰的、版本號、逾時與失敗怎麼說、只送到心跳服務的位址；心跳服務沒說懂星期幾時不送出開著的每週幾排程（和原本那筆合併後判斷），停用照收、沒選星期幾不多問；過去的時間說得出原因 |
| `test_schedule_runs_security.py` ⭐ | **ADR-0400**：排程的哪一次能不能跑、用誰的身分——同一次送兩遍或同時送只跑一次、不認得的與在別處改過的不跑、叫醒請求自稱的沒有作用、查排的那個人、等到輪到時再看一次、讀不到 Heartbeat 時更新前就有的照跑、每一次都留下結果與標頭；醒來時記的筆記算排的那一位說的（ADR-0401）；原定時間不合理回 422、編號不能在日誌裡多寫一行 |
| `test_schedule_owner_security.py` ⭐ | **ADR-0400**：排程是誰排的——存檔的人就是排的人、只停用不換人、存到一半當掉與沒有回話都不會用錯的人跑、確定沒存就回到原本的、瀏覽器自稱的丟掉、一次確認一批（有一個不行就整批不做）、時間已過的單次不用確認、第一次更新只抄一次；兩個服務都是真的時第一次叫醒不會互相等 |
| `test_schedule_cleanup.py` | **ADR-0400**：對話、靈魂、帳號不在了時排程怎麼變——每一條刪對話的路都停（比對呼叫點）、同名重建不接手、刪帳號時 Heartbeat 刪不到的不跑、刪帳號和別人存檔剛好碰在一起、還原後全部要確認（含很舊的備份）、舊版還原得了、匯出與清空 |
| `test_schedules_in_backup.py` | **ADR-0150 補記**：備份與還原腳本怎麼帶到心跳的排程——找現在用的那個設定檔、只收清單不收 token、讀不到照樣做完並說出來、還沒放回去的不會漏、最後一次還原說了算、過時的舊檔不收也不寫回去 |
| `test_restored_schedules_security.py` ⭐ | **ADR-0150 補記**（真的橋、ToukaHeartbeat 與資料庫）：還原帶回來的排程打開排程頁才放回去——一律要人確認才會跑、心跳太舊就不放、現有的不動、中途斷線不會把刪掉的帶回來、放不回去的略過並寫紀錄、刪掉的靈魂不會回來、兩個人同時打開也對 |
| `test_soul_layer_home_dedupe.py` | （2026-10-29；真 SoulLayer、tmp `sessions.db` 的家對話與子對話）：網頁版在家對話本身聊天時不再插家對話（OpenAI 與 Anthropic 兩種形狀），每段文字只出現一次，人格在最前、前情摘要照舊；子對話、只送最新一句的 SNS／IDE、有存檔核准欄位但路由沒核准、只有 ctx 旗標沒有欄位，四種都照舊插入；無痕照舊不插；判斷只認 persistent 的存檔核准欄位 |
| `test_continuity_events_db.py` ⭐ | （ADR-0267；tmp `ui_sessions.db`）：`init_db_async` 建表與索引、全域可信紀錄起點只寫一次；同一個 event_id 只留一筆；任務同一狀態重寫不另記、重複轉換（FAILED → TODO → 再 FAILED）都留、依任務與靈魂分開；重置只刪該靈魂並寫它的起點、空的再重置也行；列表與計數依靈魂範圍、metadata 解回；寫入介面沒有 trust、讀回都是 `system`、時間是毫秒；continuity 的一次讀取只看這個靈魂、排除這一輪、只算結束的 run、最近完成依時間窗與上限、起點取較晚者；`recent_here_only` 只讀這段對話的完成、上限在過濾之後算，沒有對話（None 或空字串）時照舊（ADR-0343 §28） |
| `test_continuity_event_recorder.py` ⭐ | （ADR-0267；tmp `ui_sessions.db`）：14 種事件的 event_id 對照表（帶靈魂、會重複的轉換加毫秒）；模型寫的 id 只留短英數；沒綁定不記；綁定的迴圈裡、工作執行緒、工作執行緒裡 `asyncio.run` 的短命迴圈都寫得進去；寫入照呼叫順序（第一筆慢也不會被後面同狀態吃掉）；綁定的迴圈已關只記 warning；寫失敗只試一次、不寫 failed；`record()` 出錯不外丟；只記正式靈魂（DebugAgent、DispatchAgent、子代理、一般模型、人類都不記）；無痕／子代理／派工 scope 抑制（工作執行緒裡也一樣、巢狀保留）；user_turn 條件對照表（心跳、無痕、子代理、派工、不屬於這個靈魂、不是人類送的、沒有訊息 id 都不記）；Memory 端沒登記是 no-op、記錄器壞掉不外丟、啟動登記與關閉解除 |
| `test_continuity_event_hooks.py` ⭐ | （ADR-0267；tmp `ui_sessions.db`、tmp 事實庫與 autospec 向量替身、任務看板寫在沙盒）：SoulLayer 記人類已保存的一輪（同一則訊息只一筆）；心跳開始與結束（結束原因對照表：completed、interrupted、quota、budget、no_model、model_error、error；被取消記 cancelled；心跳開始之後被停止、旗標又被清掉時脈衝不跑（ADR-0292）；in-flight 標記沒寫進去兩筆都不記；整個 run 沒有 user_turn）；`mission_tools` 建板、狀態、全部完成、驗收（兩次只一筆、不存目標與描述）、重複轉換都留、非法轉換與結果不明不記、無痕／子代理／派工不記、跨看板記在動手的靈魂名下並標 `board_owner`、記錄器壞掉時回覆逐字不變；記憶存（向量成功與失敗）、被擋與失敗不記、忘（查無、本來就封存都不記；從版本歷史拿掉的照記，ADR-0286）、一步取代只一筆帶新 id、工作執行緒裡的封存、閘道在無痕不記、記錄器壞掉時回覆不變；每個脈衝換上自己的編號、被誰叫醒照入口給的（ADR-0322 PR 3） |
| `test_request_tail_cache_breakpoint.py` ⭐ | （ADR-0257 S2；時鐘凍結，用無痕的 continuity，不讀 session 與任務看板）：OpenAI 形狀轉 Anthropic 時，Claude 歷史快取斷點打在使用者原文、不打在請求時才附的尾端區塊；帶圖片時打在圖片那塊；`<ide_context>` 與 `<continuity>` 都留在斷點之後；前面沒有別的區塊就不打；帶圖片又加上 hook 輸出時，hook 輸出與 continuity 兩塊都在斷點之後（ADR-0292）；第 N 輪斷點以前的區塊和第 N+1 輪對應位置逐一相同 |

### 功能服務

| 檔案 | 說明 |
|------|------|
| `test_autonomy_budget.py` | `AutonomyService`：Slot 優先級鏈（請求指定 > 全域配置 > 保底 5）、配額耗盡攔截 |
| `test_backup_job_lock.py` | （ADR-0241）：`run_backup_job` 呼叫端取消時鎖持有到備份結束，另一個備份不會同時開始 |
| `test_snapshot_consistency.py` ⭐ | （ADR-0262；全在 `tmp_path`，含容器式配置：`.env` 在別處、資料根由參數給）：同一秒連做兩份不互蓋、既有快照不被覆蓋；改名失敗不留 0 位元組的空檔、暫時占用照常數重試、其他錯誤不重試、等待中按 Ctrl+C 也清乾淨、佔位檔或暫存刪不掉時仍回報原本的錯誤、只在 POSIX 改名後才落盤資料夾（2026-10-25 補記）；資料根不存在時失敗且不留檔；另一個連線持寫入交易並把頁面寫進檔案時做快照，記憶庫是某個提交點、`integrity_check` ok、zip 沒有 journal 類檔；`copy_sqlite_snapshot` 不改來源、來源不存在丟 `FileNotFoundError`；真的 QdrantLocal（client 開著）快照後還原到新資料根，打得開、collection 與點數對得上，`.lock` 與沒列在 meta 的殘留資料夾不收，`.env` 寫回參數位置；沒有點的 collection、meta 列了但 storage 不在（參數化）照樣成功、還原後打得開；meta 在複製途中變動會重試、一直變就失敗；四個路徑參數一起給時不往上找 `.env`、只給一部分被拒。2026-12-26 補記（對話庫、`feedback.db`、舊對話庫、搬走的舊對話庫）：寫入中做快照是某個提交點、還沒合併的 WAL 內容也在；剪裁落在兩次複製中間，還原後每一則至少在一邊；壞掉、一直鎖著、一直有人存檔時照原樣複製並警告是哪個檔，記憶庫壞掉照舊失敗；抄的時候存得進去、從頭重抄，一段最多 4 MB；當掉留下的 journal／WAL 一起收、還原後修得好；來源的內容、時間與旁邊的檔案不變；成員清單不變、還原得回來；複本抄完一個刪一個（抄成壞的先刪再照原樣收）、不留在備份資料夾，暫存檔名認得出是清除連備份會清的那種；照原樣收時 journal 緊接在自己的庫後面，中間換了一筆交易也還原得回來；journal 排在前面或已經不見也沒關係 |
| `test_backup_paths_ssot.py` ⭐ | （ADR-0262）：腳本來源 `backup_script()` 真的在 `ToukaProxy/scripts`、還原端點用同一支；快照目錄＝`.env` 所在資料夾的 `backups`，清單／下載／還原（`_get_backup_dir`）與排程清理（`backups_dir`）是同一個函式；快照與還原傳同一組路徑參數，子程序 PYTHONPATH 與 dispatch 子程序完全相同；重置不再因腳本不存在而中止（子程序 mock）；真的跑複製到容器式位置的腳本（往上沒有 `.env`）產出含資料區的快照；資料根不存在時快照失敗、重置零刪除（原因只在 log）；腳本失敗回 `SYSTEM_BACKUP_FAILED` |
| `test_backup_error_output_security.py` ⭐ | （ADR-0262，禁令 23）：腳本 stderr 帶路徑與 `sk-` 樣式金鑰時，例外 detail 沒有 `error_output`、`POST /v1/system/backup/run` 的回應不含路徑與金鑰、log 裡的 stderr 已換成 `<redacted>` |
| `test_soul_delete_memory_guard.py` ⭐ | （ADR-0262 與 ADR-0267；tmp 事實庫、tmp 本機 Qdrant 與 tmp 活動事件表，不載入嵌入模型）：還有記憶時刪除回 409 `SOUL_MEMORY_NOT_RESET` 且什麼都不刪（判定表：一般事實、已封存事實、有點的 collection、空 collection）；只有活動事件時同樣 409（detail `activity_events`）、讀不到活動事件 503；沒記憶直接可刪；重置後可刪（含活動時間軸）；記憶系統不可用回 503 `SOUL_MEMORY_CHECK_FAILED`、不帶例外原文；密碼錯與非 admin 先 403，不透露記憶是否存在；＋ADR-0305：前情還在就擋（409，帶段落數）、讀不到前情 503 |
| `test_memory_scrub_store.py` ⭐ | （ADR-0270 清除連備份 F 組；合成事實庫都在 `tmp_path`）：記憶體副本的檢查與清除（ancient／v0／v1／v2、NOCASE 欄只刪 BINARY 相同的 ID、v2 的取代鏈與安全標記只刪目標、別人的列逐列不變）、只有輸出檔碰磁碟、殘片在副本裡消失；注入錯誤的刪除被多重集合驗證抓到、錯誤訊息不帶列的值；每條連線開 `secure_delete`、不 VACUUM 也找不到記號；線上庫整理（不存在不建檔、被占用、重置後又寫入不整理、不認得的結構、驗證不過有自己的原因、讀不到、空間不夠）；升級全程持有升級備份鎖；登記表涵蓋所有建立的表；特殊路徑、太大、寫不出去是 `write_failed`；`delete_agent_facts`／`count_agent_facts` 用 BINARY；ADR-0270 2026-10-27 補記 F08c：查過之後、VACUUM 之前別的連線寫進一筆 → `rewritten_after_reset`（不是 `live_verify_failed`）；F08d：integrity 不過又有新寫入 → `live_verify_failed` |
| `test_memory_scrub_upgrade_backups.py` ⭐ | （ADR-0270 U 組）：每份升級備份清乾淨並保留檔名、時間、權限；沒有目標或只有殘片；一份壞掉不擋其他；被占用、處理中被改動或不見了原檔不動；升級等清除、清除等不到升級；換檔順序；唯讀原檔跳過、唯讀暫存照刪；v0／v1／v2 三種內容都清；資料夾本身是連結記失敗；寫不出暫存 `write_failed`；改名後資料夾 fsync 失敗仍算清掉；改名重試；空間不夠；舊前綴列回報 `out_of_scope`；ADR-0270 2026-10-28 補記 U19～U23：作業系統放的雜檔記成 `os_metadata_file` 資訊、原樣保留，SQLite 檔頭、含目標 ID（三種寫法）、非 ASCII 相近名字、同名資料夾、太大的照舊 `unknown_file`，讀雜檔出錯只記那一檔 |
| `test_memory_scrub_snapshots.py` ⭐ | （ADR-0270 S 組；合成 zip 與 tmp 本機 Qdrant，S01／S20 用快照腳本實際打包）：只改記憶成員、其他照抄；Qdrant 本機模式打得開清除後的快照；沒有目標不動；只拿掉完全同名的 collection；撞名（含大小寫、土耳其 ı、ς、K）拒絕；journal、加密、重名成員、不認得的 meta fail closed；空間不夠、被占用、處理中改動；舊版結構；暫存成員拿掉；只處理清單上的快照；中斷暫存只刪形狀完全符合、夠舊的，太新的一組都不碰、刪到一半出錯已刪的照留；修剪順序不變；分類器、重寫、meta 轉換的故障都被獨立驗證抓到；逐份讀取、總量上限、寫入失敗、資料夾是連結；v2 主庫加 v0／v1 升級備份逐成員核對；空 zip；`out_of_scope` 資訊；ADR-0270 2026-10-27 補記 S18d／S18e／S18f：中斷暫存列出後被發布、或檢查內容時才不見 → 跳過、不記失敗，其他照清；刪工作資料夾丟 FileNotFoundError 時資料夾還在 → 記 `in_use`；工作資料夾裡的檔在判斷新舊時被搬走 → 那個檔不算；ADR-0270 2026-10-28 補記 S33～S36：升級備份資料夾的雜檔成員照抄，SQLite 檔頭、含目標 ID、太大、同名資料夾項目照舊 `unknown_member`，分類那邊放過、漏查或把別的名字當雜檔、重寫時被改都被獨立驗證抓到；資料夾項目照常、和資料夾同名的檔案 `unknown_member` |
| `test_memory_scrub_orchestrator.py` ⭐ | （ADR-0270 O 組；tmp 事實庫、替身快照；每個等待都有上限，fixture 有看門狗與沙盒違規檢查）：只在重置完全成功後清；在工作執行緒持備份鎖；排程備份等清除；預檢在任何備份之前拒絕、在工作執行緒讀事實庫；重置後又寫入；稽核只有代碼與筆數、檔名不能偽造一行；完成判定對照表（含自己那份快照要真的清掉東西）；取消後照樣跑完並稽核；重跑；路徑來源被圍住、違規吞不掉；意外與準備失敗照常回報告；升級鎖逾時、列不出快照、重查失敗；自己那份快照沒列到、沒清到東西；備份失敗與交出前取消寫結果行、準備時意外寫拒絕行；磁碟上留著或是連結的 collection 資料夾；升級備份資料夾有 `Thumbs.db` 時照樣完成（O28）；ADR-0390：連舊對話庫一起勾時，舊對話庫沒刪成就不動備份，再做一次兩邊都清（o01b） |
| `test_agent_reset_last_result.py` | （ADR-0289，舊審查報告丙-5；替身 store 與替身備份，不碰實體資料）：重置結束後記住同一份報告與時間；進行中是 running；出錯只留錯誤碼、不放例外原文；取消是 interrupted；被 409 與守衛擋下的不改紀錄；報告不合格式不弄壞重置；正常、出錯與取消都在放鎖前記好；`GET /v1/admin/agents/reset/last` 只給人類 admin（代打與一般使用者 403）。清除連備份的情境在 `test_memory_scrub_orchestrator.py` o23～o27 |
| `test_reset_old_conversations_security.py` ⭐ | （ADR-0390 決定 7；真的切分與換家，經重置端點，tmp_path 裡真的對話庫與舊對話庫）重置靈魂時的「連舊對話也清掉」：沒勾一則不少、列成保留；勾了整個資料夾刪掉（連匯入的檔、連以前帶前綴的名字），靈魂查不到，之後照樣搬得進去，重建的頻道從頭算；只有真的 true 才算；代打的管理員連密碼都不驗；密碼錯、備份沒做成都不刪；備份時它們還在；紀錄一行；刪不掉、途中又搬進來、連去的磁碟不在都說沒清完，其他照樣重置，再做一次就清完；連結不跟過去；只差大小寫的別人的資料夾不動；和靈魂的搜尋、手動同步輪流，取消也等刪完；心跳做到一半、或在等的時候重置，剩下的不跑，對話不會再出現，勾了的話搬走的也不會（ADR-0393）；DebugAgent 重置真的跑一次，舊對話庫一則都不少 |
| `test_memory_scrub_endpoint_security.py` ⭐ | （ADR-0270 E 組）：不勾不清；沒第二段確認 422；密碼錯；Origin 錯、打字確認不符、目標不能重置、非人類 admin 都寫拒絕稽核；代打不驗密碼就 403；請求格式嚴格（多餘欄位、字串 true、整數 1）；DebugAgent 重置不能清；「不做成工具」的 AST 掃描（含 from-import 別名、`**`）與掃描自測；還原中擋所有重置、清除中擋還原、重置中擋還原與另一個重置、還原中擋 DebugAgent 重置；nginx 範例只有重置端點加長逾時 |
| `test_memory_collection_collision_security.py` ⭐ | （ADR-0270 G 組；會話沙箱的記憶庫、每個測試不同 ID）：撞名時一般重置只刪目標的點、孤兒點算殘留、沒撞名走原路；不分大小寫的撞名都抓到；判斷出錯絕不整個刪；向量刪一半可重跑；建立靈魂與自訂模型擋撞名（四個來源、檢查在工作執行緒、在既有靈魂檢查之前）；改名時舊 ID 的記憶照算；registry 讀不到就拒絕；撞名的靈魂重置後可以刪、不屬於任何人的點擋刪除、取代鏈的新舊版本都清 |
| `test_snapshot_listing.py` ⭐ | （ADR-0270 L 組與 E13）：快照清單規則（頂層一般檔、連結與 reparse point 不算、點開頭、`:`、子資料夾、大小寫 `.zip`）；清單、統計、修剪共用規則；`create_backup` 只回新檔名、不明時 `null`、列目錄失敗算備份失敗；還原、下載、刪除只收清單上的檔名、刪除拿備份鎖、等鎖時斷線稽核照留；快照目錄是連結時不跟進去 |
| `test_exec_cleanup_off_loop.py` | （ADR-0241）：taskkill 移出事件迴圈、取消時有界回收、`/stop` 與 stop_command 不卡迴圈 |
| `test_terminal_self_repair.py` | **缺口 3**（ADR-0254）：修復名單是模組常數、含 `execute_command` 與 `get_command_result`；非 0 exit code 附修復提示並送 `repair` 事件、0 重置次數；同一個 execution_id 重複查詢只計一次、還沒結束的結果不佔名額、記錄有上限。工具是假的、政策放行 |
| `test_evolution_venv_python.py` | **H3**（ADR-0254）：pip 安裝與本機驗證用 `<沙盒>/.venv` 的 Python 絕對路徑（Windows、POSIX 各一）；部署寫進 `server_config.json` 的 `command` 是建置步驟產生的那支（Windows、POSIX 各一）。子程序換成記錄器、沙盒根指到 tmp |
| `test_timeout_reap_bounded.py` | （ADR-0250 C2）：terminal 與互審蒐證的逾時分支，被殺的行程一直不結束時在 `CANCEL_REAP_TIMEOUT_SECONDS` 後放手；清理途中被取消時 `CancelledError` 往上拋、殺行程與回收照樣做完；`reap_process_tree` 不吞取消。行程與殺行程函式都是替身 |
| `test_scheduler_engine_removed.py` | （ADR-0250 B4；ADR-0254 H7 改寫）：沒掛載的排程 CRUD `routers/scheduler.py`、`services/scheduler_service.py` 兩個檔都不在；`ENABLE_SCHEDULER` 不是設定欄位、`ToukaProxy/.env.example` 不再寫它；舊 `.env` 還帶這個鍵（三種值）時設定照常載入 |
| `test_brain_not_set_group_heartbeat.py` | （ADR-0250 A3）：群聊有一位成員沒有主要模型或名字模糊時整輪不派發、串流裡點名該成員、記 warning，成員都有模型照常派發；心跳 `/awaken` 沒有 `model_override` 且沒有主要模型回 409 `AGENT_BRAIN_NOT_SET`、有 override 或有主要模型照跑；背景迴圈拿不到模型記 log 結束、不寫進對話、不送請求。全部 mock |
| `test_dispatch_callback_trigger.py` | （ADR-0051）：ToukaDispatch 更新成終態（DONE／FAILED）時觸發 Proxy 回呼、非終態不通知、再標一次完成沒寫入時不送、真的 `MissionManager` 連標兩次失敗只送一次並留第一次的原因、再標失敗只帶空的測試紀錄不寫也不送（ADR-0343 PR 2）、回呼送到正確端點；ADR-0250 B3 起假 client 收建構參數並斷言 `follow_redirects=False`（禁令 22） |
| `test_rhythm_logic.py` | `RhythmService`：ReAct 循環強制截止、Nudge 注入時機 |
| `test_sliding_window_chat_trigger.py` ⭐ | Sliding Window token% 改造 Phase D（ADR-0092 / 禁令 28 第二觸發點 / 禁令 57）：`_maybe_trim_after_chat`——家對話以所屬靈魂觸發 `check_and_trim`（ADR-0264，不用請求者）；子對話／缺 session 跳過，家對話卻沒有歸屬、歸屬不是靈魂、舊前綴 ID、註冊表查不到時不剪並記 warning（對照表）；記錄歸檔呼叫驗證歸檔與摘要記帳都在靈魂名下、人類的 legacy 目錄不出現；沙盒真實 ResourceManager 跑「剪裁 → 歸檔 → 手動同步使用者放的檔 → 重跑」只落在靈魂名下、不搬檔、重跑不多一份；ADR-0302 先等畫面的收尾保存：等到才剪且保留富版（走真的保存端點叫醒）、逾時照剪、開始等之前已存不漏、新的一輪取代舊的、心跳在跑／已存下一則／有請求在等時放棄、寫摘要前與存回前再查、剪裁輸掉兩次舊對話庫訊息數不變 |
| `test_tree_cut.py` ⭐ | （ADR-0264 修訂）剪一段對話樹：剪掉的主線、剪掉的分支、留下的樹合起來不多不少（手工的樹有兩段的分支、第二個起點、孤兒、心跳接的、互相指的、停在中間；另跑 600 棵固定種子的隨機樹，每個切點都剪一次）、留下的只有一個起點且連結正確、版本先後照舊、不改傳進來的樹、只留主線的寫法；和畫面共用的範例 `tests/fixtures/sliding_window_trim.json` 就是它的輸出（ADR-0302） |
| `test_session_split.py` ⭐ | （ADR-0264 修訂）手動切分，對話資料庫與舊對話庫都是真的（舊對話庫的位置換成 `tmp_path`，資料夾名的規則照真的）：切完「舊對話庫裡的＋存檔裡的」等於切之前的全部（有分支、停在中間、連結亂掉的樹）；留多少（最多 30 輪與 8 MB、照中文的位元組算、替還沒送出的留位置、退到 1 輪、再退到沒走的版本也搬、放不下就不搬）；誰可以切（主人、管理員代打、代理身分、不能用的靈魂、轉手後、沒綁對象、一般模型）；每一種擋下時存檔與舊對話庫都沒動（舊家、重置、回覆、心跳、機器人、收尾保存、剪裁的鎖）；歸檔之前才開始的不先存一份；歸檔之後才開始跑、才重置、才有人改、才取消家或換家，整筆退回；結果不明時不說對話沒動；兩個同時按只搬一次；家的前情多一行、存回被拒就沒有；只有那個端點叫它、舊的匯出端點不在了 |
| `test_delete_soul_copy_security.py` ⭐ | （ADR-0390；真的切分、換家，tmp_path 裡真的對話庫與舊對話庫）刪對話時靈魂那裡的第二份：問得出有沒有、大約幾則、有沒有併過摘要、有沒有別人說的話、匯入的檔在不在；只刪這邊的一則不少；一起刪的兩邊都沒了、查不到、摘要不再帶著也不會被搬回來；換過靈魂的每一份都刪、重建的頻道從頭算；併過的摘要來源全部是它的也拿掉、混到別段的留著並說出來；一般模型的直接刪、刪不掉不擋刪對話、只看現在用的模型、手動複製的備份不動、設定檔壞掉或改了名的靈魂不會被當成模型；對話和靈魂都是他的才能一起刪，編號相近的別段、`~branches` 編號都動不到；對話已經在別處刪掉就不說刪好了；刪了什麼記一行、不寫內容；正在整理、舊對話庫被鎖住或讀不到、還原中、版本不對、是家、還沒交接完，兩邊都沒動；中途失敗再按一次就好；一批一批刪、中間別人讀寫得到；心跳在等或做到一半時刪掉，都不會再寫回來（ADR-0393） |
| `test_sliding_window_service.py` | `SlidingWindowService`（ADR-0092 Phase C/D；ADR-0264 起 ACID-A 是歸檔進舊對話庫，歸檔換成假的記錄呼叫，另加對照表：歸檔成功才剪、存 session 結果不明回 False、歸檔失敗或一則都沒歸檔到時不剪不摘要）——`count_rounds`、`should_trim(usage_pct≥trigger_pct)`、`compute_split_by_tokens`（剪到 token 地板/保底 min_keep_pairs/authoritative overhead 更激進）、換模型冷卻、`pct_invariant` validator、ACID 安全性（小窗 patch 強制觸發）；＋Phase D 摘要整合（budget>0 呼叫 `summarize_dialogue`（帶滑動視窗的身分，ADR-0244）並經 `context_summary` 寫入、budget=0 不摘要為 None）；ADR-0286 用 tmp_path 的真舊對話庫：存 session 結果不明後重剪照常剪成、庫裡已有同 id 不同內容時照常剪並另存版本；ADR-0264 修訂：剪完「存檔裡的＋舊對話庫裡的」等於剪之前的全部、沒走的分支在 `~branches`、少一則就不剪、心跳接上後再剪一次也不少、歸檔了卻沒存回之後那一則多出來的欄位也在、時間大到存不下照樣剪、`archive_cut` 的形狀與核對；ADR-0369 起家對話分母用 `get_home_window`（Claude 1M 型號 185K 會剪、Gemini 同量不剪） |
| `test_legacy_stats_agent_id.py` | Legacy stats URL `agent_id` 修復：TDD（URL param 路由驗證 + `is_owner()` 授權）；ADR-0253 起替身改用 `create_autospec`（照真類別的方法簽名），個數不變 |
| `test_memory_p0_repairs.py` ⭐ | （ADR-0253；tmp 事實庫、沙盒裡合成的舊對話 DB、tmp 本機 Qdrant，不載入 embedding 模型）：隨機回想兩個來源都抽得到；兩個來源都失敗、或一邊失敗另一邊沒東西時（`MemoryRecallUnavailableError`），經 Proxy 記憶閘道回結構化 `internal_error`，不回「腦海中空蕩蕩」；一半失敗時照回另一半的片段；診斷顯示實際向量數（不再 Check Failed）、列出沒搬入的 `facts.jsonl`（沒有時不列）；`manage_dups` scan 用真的 `MemoryManager` 找得到重複、比對筆數有上限；`facts.jsonl` 原地不動、只有沒改名成 `.bak` 的才算；真的 manager 跑過每個記憶 action；記憶閘道的錯誤是結構化 JSON、GDPR 匯出把它當成記憶不可用；`random_recall`、`memory_diagnostics` 直接名已移除；ADR-0256 起「每個記憶 action」也跑 `reindex`，個數不變；ADR-0277 的 conversations 明示 `source="legacy"`，維持原回歸範圍、不依賴 UI reader |
| `test_legacy_sync_repairs.py` ⭐ | （ADR-0253；ADR-0264 起不搬檔）：同步改用公開的 `get_legacy_dir`；成功的 JSON 留在原地並記為已處理、不建 `backup/`；寫入失敗時 JSON 留在原地、不記已處理並計入 `errors`；`LegacyStore` 寫入失敗往上拋；只查看不建資料庫檔；沒有目錄時什麼都不建 |
| `test_legacy_archive.py` ⭐ | （ADR-0264；Memory 端用 tmp_path，Proxy 端點在沙盒真實 ResourceManager 上跑）：`LegacyStore.archive` 一個交易（任一列失敗全部不留）、既有 `upsert_messages` 照舊覆寫、已處理紀錄只讀不建檔不建表；同步不搬檔並記已處理、重跑冪等對照表、沒有 id 的訊息決定性 id、失敗不留紀錄可重跑；`archive_payload` 直接寫庫不產生檔案；設定頁同步與統計端點（待處理 → 同步成功 → 已處理）；`legacy/` 的保護沒放寬；兩個 tools 目錄不引用新寫入口。ADR-0286：同 id 內容不同另存成版本（`version_of`、重跑不重複、改過兩次各存一版、session 或角色不同也算）、同一批再歸檔算確認在庫、版本讀回不符整筆 rollback、`None`／list／dict 內容存成文字、決定性 id 用原始內容、同步回 `conflicts`、統計遇到不是 UTF-8 的檔算待處理、`archive_payload` 把版本算進確認數、數字 id 比對成文字、同一批裡同 id 出現兩次、同內容在多個 session 各存一份。ADR-0264 修訂：同一則補成整則（只換附註、四個條件少一個就不補、已是整則只補缺的欄位、版本列也補、附註壞掉（含不是 UTF-8、巢狀太深）照樣補、寫到一半失敗整筆退回）、已在原對話底下的分支不重複存（反過來兩份都在，而且先後照對話）、使用者的檔帶來的記號去掉也不拿來補、隨機回想不抽 `~branches`。ADR-0390：每個方法用完就關檔（開著的話在 Windows 上刪不掉資料夾） |
| `test_legacy_stats_errors.py` ⭐ | （ADR-0253）：`GET /v1/stats/legacy/{id}` 出錯回 500 `SYSTEM_ERROR`、同步發生例外或部分檔案失敗回 500 `SYNC_FAILED`（不再回 200）；查看統計不建舊對話目錄與資料庫 |
| `test_legacy_time.py` ⭐ | （ADR-0258；純函式、不碰時鐘）：秒／毫秒／數字字串／帶時區 ISO 換成毫秒的對照表（含 1e11 邊界、空值、非正數、布林、NaN、大到 SQLite 存不下的、沒有時區的 ISO）；台北呈現並標 `Asia/Taipei`（秒列、毫秒列、UTC 前一天的跨日、讀不出時用呼叫端字樣）；與 continuity 的 `format_epoch_to_taipei` 同一時刻同字串；台北日界與壞日期；秒範圍換毫秒保留最後一整秒 |
| `test_legacy_dates.py` ⭐ | （ADR-0258；tmp 事實庫、tmp 舊對話庫、autospec 向量替身，不載入嵌入模型）：從 Proxy `memory_tools` 入口測隨機回想（秒列、毫秒列的台北日期與時區、讀不出時間顯示未知時間）與查記憶（台北日界篩選、標時區）；`normalize_time_range` 對照表；舊對話日期搜尋（前一天最後一毫秒、隔天第一毫秒、最後一秒內、秒列毫秒列都找得到、不出現 1970；ADR-0274 起經 `search_conversations`、有日期舊到新）與混合單位排序；同步與寫入存毫秒；三個呈現點不呼叫沒時區的 `fromtimestamp`／`strptime`（AST）；ADR-0277 明示 `source="legacy"` 以維持日期回歸範圍，store 斷言改讀 typed page／row |
| `test_memory_conversations_contract.py` ⭐ | （ADR-0274／0277；共用雙庫沙盒與合成身分）：`conversations` 是公開動作、預設值、邊界值可收、壞參數（日曆、反向日期、`page_size` 0／21／字串、`limit`、role、source）被拒、欄位不撞 runtime 與閘道可信名稱、多帶欄位被拒、Proxy 驗證層指出欄位；既有廣告 schema 不變（query 的 `limit` 仍預設 5）、`page_size` 範圍出現在 schema；ADR-0277 以 ui／all 成功與省略等於 all 取代尚未接線的拒絕預期，核對雙庫內容及界線外來源 |
| `test_memory_conversations_search.py` ⭐ | （ADR-0274；tmp 或沙盒 app-data 舊對話庫、autospec 向量替身）：沒有日期新到舊分頁（總數、下一頁提示、offset 超過）、有日期舊到新的台北日界（只給起日、只給迄日）、role 與關鍵字（萬用字元照字面）；沒有資料夾時什麼都不建（不建目錄、不寫 stats）、資料庫不被改動、壞資料庫回 internal_error；每個身分（含 DebugAgent）只讀自己的；舊內容與標題關不掉界線；預覽與標題截斷；三種模式 read_only（私有設定沒這行時是 dangerous；讀被追蹤檔只看 conversations 那一格）；無痕叫不到；ADR-0277 的共用呼叫明示 `source="legacy"`，維持舊庫回歸、不讓預設雙庫改變原測試範圍 |
| `test_tool_result_time_suffix.py` ⭐ | （ADR-0258；時鐘凍結）：工具結果尾綴只有執行完畢的台北時間，任何工具名（含 `save_memory`）都沒有提醒；字串、content list、content 字串、空 list 四種形狀 |
| `test_memory_notices.py` ⭐ | （ADR-0253）：有沒改名的 `facts.jsonl` 時產生 `unmigrated_legacy_facts`（`info`、帶數量）並記一次 warning；只有 `.bak` 時沒有提示；`GET /v1/memory` 回傳啟動時算好的 `memory_notices` |
| `test_personal_catalog.py` ⭐ | （ADR-0255；pytest `tmp_path` 裡用真的 `ResourceManager`，不碰 `data/`）：根目錄第一次 `list` 自動建出 `.touka/catalog.json` 並附提示行（子目錄不附、個人空間不存在時不建）；write／append／str_replace／delete 成功後更新；目錄檔壞掉或被刪時重建；終端機、上傳等繞過動詞的寫入讀時補上；`list`／`find`／`grep` 看不到 `.touka/`、呼叫端帶的 `exclude` 無效（`ResourceManager` 不帶 exclude 時行為不變）；寫入類動作碰 `.touka/` 一律拒絕（4 個動作 × 一般、新檔、`..`、大小寫 4 種路徑，另有絕對路徑與還沒建立時）；經檔案動詞與 Proxy 橋接層回 `permission_denied`、只記一行 warning（write／edit／delete 3 個）；假目錄讀時照實際檔案修正；越界項目不留、junction／symlink 不跟隨、不碰別人的個人空間；目錄項目只收個人空間內的相對路徑；並行寫入一次只重建一個；排除任務板、派工結果、暫存與鎖檔，大檔不讀，筆數上限；資源代理協定與 `stat_files`；讀目錄時 `.touka` 被換成連結不丟例外 |
| `test_facts_schema_migration.py` ⭐ | （ADR-0256 段 2；ADR-0263 加 8 個：v2 凍結、v1 庫先備份再升到 v2、v2 升級失敗仍可讀 v1、v1 程式的 SQL 在 v2 庫照用、v1 程式把 v2 庫當較新版、失敗狀態下新的讀取路徑都能用；寫死版本的既有測試改成跟著目前版本；`test_t40` 擴到所有版本並擋模組常數；DB 都在 `tmp_path`，舊庫用 `8b2e242e` 的 SQL 字面量合成，不載入嵌入模型）：舊庫先備份再升級、目前版一個位元組都不動、全新庫不備份（旁邊有升級備份時記警告並出提示）；備份失敗、被佔用、空間不足時不升級也不留檔；部分升級只補缺的欄位、極舊的庫補 `importance`／`emotions`；任一步失敗全部回滾並保留備份；撞名加序號，輪替只留最新 3 份、不碰其他檔、時鐘倒退也保留新檔，輪替失敗只記警告；比程式新的庫照用；步驟只增、不用一次跑多句的 API、v1 凍結；撞到既有 id 丟例外不覆蓋，寫入失敗訊息不含資料庫原文、以結構化錯誤回給模型；子程序寫一半就當掉留下的 journal，重開時回滾（`S603`，見 NOQA_REGISTRY）；鎖內重讀版本、連線都關、改名前備份連線已關、COMMIT 失敗也建得起共用實例；舊程式能寫升級後的庫、還原備份能用；離線重建拒絕落後或不存在的庫、不建檔；重置畫面列出升級備份；失敗分類；執行中才讀不到時設旗標、檔頭完好但資料頁壞掉時提示一直在，直到真的讀成功一次；單一壞列只讓那一列當空值；被鎖住不改狀態；讀不到當作有記憶；複查不建檔、不久等；ROLLBACK 失敗也不提交；中斷的暫存檔清掉、長得像的不動；升級失敗也輪替；每個失敗狀態剛好對應一個提示；失敗狀態下各讀取路徑都能用；寫新欄位的函式一定過寫入閘（AST） |
| `test_memory_index_state.py` ⭐ | （ADR-0256 段 3；ADR-0263 加 6 個：封存時向量沒同步就標 `failed`（丟錯、回 False、取不到向量庫）、`reindex` 補上已封存事實的 payload、沒有向量的直接標 `ready`、同步失敗仍是 `failed`、只動自己的；tmp 事實庫，向量庫用 autospec 替身或 tmp 本機 Qdrant 加固定的替身編碼器，不載入嵌入模型）：向量寫入失敗、建 collection 失敗、取不到向量庫時事實都留著並標 `failed`；寫進索引才標 `ready`（時間單位秒）；封存以事實庫為準；查記憶不問向量庫，壞了也一樣答得出來（ADR-0401）；查重忽略已封存或不存在的語意結果（還在的列出來）；完全相同的內容不靠向量庫也擋得住；重複掃描跳過已封存的候選；`reindex` 補上缺的、只碰呼叫者自己的事實、一筆失敗不影響其他、有上限、升級後的舊事實是 `unverified`、沒升級的庫拒絕；診斷列各狀態筆數（停在 v0 時全算 `unverified`）；`reindex` 合約不能指定對象；`.example` 與被追蹤的權限檔都標 `safe`，設定沒列時是 dangerous（Manual 要人核准、Auto 交審查員）；離線重建不寫回狀態；ADR-0286 乙-2：語意查詢失敗丟錯（查詢失敗、讀不到向量庫；還沒有向量庫仍是空的）、存記憶與一步取代照存並附查重沒做到、重複掃描沒掃成回 `upstream_error`（沒有記憶時不開向量庫）、忘第二次不重做、資料庫錯誤回 `internal_error` 不說查無 |
| `test_memory_worker_thread.py` ⭐ | （ADR-0288，舊審查報告乙-3；tmp 事實庫、autospec 向量替身、假的舊對話庫）：記憶工具（存、查、scan、resolve、supersede、forget、reindex、診斷、隨機回想、對話搜尋、匯出）、記憶列表與切換嵌入模型端點（偵測和套用之間不插進別的記憶工作）、刪除靈魂前的記憶檢查、重置的清記憶與重算、舊對話統計與同步端點都不在主迴圈上跑（假的儲存層等主迴圈放行，在主迴圈上會等不到），而且都在名為 `touka-memory` 的那一條工作者執行緒上、一次一個；診斷的資料夾掃描與讀檔不在主迴圈上；清除工作自己的執行緒同步等工作者；同時存四筆一樣的只存一筆；工作者裡巢狀呼叫直接跑（在暫時當作工作者的 daemon 執行緒上測，捷徑壞了也不會卡住）、主迴圈上同步等工作者會被拒、帶呼叫端 contextvars 且改了不外流；等待取消時排隊的不跑、之後才失敗的記到 log；`run_memory_job_to_end` 與重置的清記憶被取消時等做完才放手（取消兩次也等）；兩條執行緒同時第一次用向量庫時 collection、模型、單例都只建一次；所有等待都有逾時 |
| `test_env_file_lock.py` | （ADR-0288，舊審查報告乙-3 第 2 輪；tmp `.env` 經 `TOUKA_ENV_FILE`，不改行程環境變數）：測試拿著 `config.ENV_FILE_LOCK` 時，設定頁 `update_env`、`persist_generated_secret`、`persist_generated_secrets`、首裝精靈 `SetupService.apply`、切換嵌入模型 `apply_switch` 五個寫 `.env` 的地方都等到放開才寫，放開後寫進去、原本的值還在 |
| `test_memory_lifecycle.py` ⭐ | （ADR-0263；tmp 事實庫，向量庫用 autospec 替身或 tmp 本機 Qdrant 加固定的替身編碼器，tmp 對話 DB，不載入嵌入模型）：一步取代把舊的封存並連到新的、沒給的欄位沿用舊的、`tags=[]` 清空、回覆第一個 ID 是新記憶、新向量寫不進去仍取代；和 save 相同的寫入檢查（對照表：一般、超長截斷、注入樣式、完全相同、語意太像、空白）；被取代那筆不列成很像的、和它一字不差就沒有改動；被取代的必須是自己仍有效的記憶（不存在、別人的、已封存、已被取代回同一個 `resource_not_found`、不洩漏存在與否）、交易內再驗一次、寫入本身不碰別人的列；較新版本與升級失敗不寫、寫入失敗不留半套；模型不能帶 `source_context`／`safety_flags`／`status`／`superseded_by`、無效的 operation 欄位組合被拒；來源只由閘道記（含對話來源）；風險和 resolve 相同；舊向量封存、失敗時標 `failed` 由 `reindex` 補上；舊版本跟著現在的一起回來（ADR-0401）：以前 forget 的永不回、有旗標的舊版本就地附註、不跨身分也要 superseded 狀態、庫不是目前版本照實說、歷史列和其他讀取欄位相同；升級失敗時 forget 照常；掃重複排除被取代的；列出很像的時提示 update、完全相同時不提示；diag 只用具名參數轉交 |
| `test_own_notes_store.py` ⭐ | （ADR-0401；tmp 事實庫、向量替身）：靈魂自己的筆記怎麼存——改了主意接成一條、舊的一字不動、做到一半失敗全部不算；一字不差的只補來源；很像的照存並列出來；別位主人說的看不到也改不到；0.1.8 打開升級後的庫再換回來；切字搬家前後一樣；改很多次最原本那句還看得到、又說過的看得到最近一次、標籤不能假裝是他說的 |
| `test_own_notes_gateway_security.py` ⭐ | （ADR-0401；沙盒的對話庫，記憶那邊大多用假的）：記憶閘道先問的事——是不是他親手打的（連結、檔名、英文常見的詞不算）、只回「對」時看哪一句、是哪一位主人與分不出來就不存也不找、共用的靈魂沒記是誰說的哪幾段給看、看不到的和沒有這個 ID 一模一樣、密碼與證件號不記、無痕不能用、模型帶不進來、沒做成一定算失敗並說原因、匯出帶上要匯出的人 |
| `test_own_notes_find.py` ⭐ | （ADR-0401；tmp 事實庫、向量替身）：靈魂自己的筆記怎麼找、改、忘、放回——一條一起回來、舊的一字不差、照字找、看不到的不出現也不算進件數、收起來的不列內容、以前忘掉的永遠不回來、做到一半失敗全部不算 |
| `test_own_notes_labels.py` ⭐ | （ADR-0402；tmp 事實庫、向量替身）：記一件事時多寫的短標題、會不會過去——照原樣存、改和補充沿用最新那段、`tidy` 只改標籤、拿標題找得到、匯出帶得到、從存到放在眼前 |
| `test_own_notes_done.py` ⭐ | （ADR-0403；tmp 事實庫、向量替身）：這一次真的寫成了哪幾件——新記、一字不差又說一次、改、補充、放回、收起來、收的是一直有效的；沒存成、早就收起來、只改標籤、被擋的密碼都沒有；索引壞掉或後面才出錯照樣有；兩段對話同時存各收各的 |
| `test_soul_notes_page_security.py` ⭐ | （ADR-0403；真的端點與身分閘）：他的記憶頁只有這個靈魂的人類主人打得開、改得了——別人、不是主人的管理員、代打、靈魂自己、沒有的靈魂都是同一個 403；名冊的舊寫法也算；兩位主人互相看不到，連件數也沒有；別人的編號和沒有這一件是同一個 404；別的網站按不到；打開了本人驗證、還沒驗證的登入看不到也按不了；還原中 409；日誌沒有內容，頁面關掉之後才失敗的也一樣 |
| `test_soul_notes_page.py` ⭐ | （ADR-0403；真的端點、tmp 事實庫、向量替身）：他的記憶頁有什麼——改過的每一句、併掉的編號、眼前那一段和新的對話看到的一樣、收起來與放回（再按一次也成功、開著的對話下一句就變）、剛被改掉的不會只收一半、讀不到不是空的一頁、壞掉的一條只壞那一欄；亂數做出很多種筆記，每一件都數得到 |
| `test_own_notes_front.py` ⭐ | （ADR-0402；tmp 事實庫）：放在眼前的兩份短檔——全文、怎麼排、放不下縮成標題與件數而且每一件都數得到、界線外面只有他說的原文、收起來的與讀不出來的只算件數、兩位主人、什麼都沒有和讀不到分得開 |
| `test_own_notes_line.py` ⭐ | （ADR-0403；tmp 事實庫、向量替身）：回覆下面那一行灰字——真的寫進記憶庫才有，一件一則，只有做了什麼和編號；心跳每一則各自算，子代理記的不算進主對話；沒動到筆記的那一則不多一個欄位；送不出去、做不出來都不影響記憶工具，日誌也沒有內容。 |
| `test_notes_in_view_off.py` ⭐ | （ADR-0402）：開關關著時，網頁、心跳、群聊、社群、`/v1` 送給模型的系統提示、工具、訊息和改之前存下的輸出（`tests/fixtures/notes_in_view_off.json`）逐字一樣，也沒讀記憶庫；打開時只多眼前那一段、記憶工具的說明、心跳那句的幾個字 |
| `test_notes_in_view.py` ⭐ | （ADR-0402；換不換的情形用編好的兩份，其他走真的排版）：放在前情後面、不多切快取斷點、切不開提示；什麼時候換、什麼時候一字不動；資料庫鎖住、讀不到、忘掉之後；心跳那一句；工具說明跟著開關 |
| `test_notes_in_view_security.py` ⭐ | （ADR-0402）：誰看得到眼前的筆記——別位主人、別人的對話、共用的靈魂、群聊、社群（含家模式）、沒登入、無痕、子代理；界線外面只有他說的；標題與標籤裡的密碼不存；請求紀錄檔沒有內容 |
| `test_notes_in_view_settings.py` | （ADR-0402）：開關與字數的預設、範圍、讀不懂當成關、舊分頁與舊匯出檔沒帶時留著他選過的 |
| `test_embedding_thresholds.py` ⭐ | （ADR-0265；向量庫用 autospec 替身或 tmp 本機 Qdrant 加替身編碼器，不載入嵌入模型、不 import 人工 probe）：同一張名稱對照表同時斷言加不加 e5 前綴與兩個門檻一致（完整 e5-base、大小寫與空白、沒有組織的 `multilingual-e5-base`、e5-large、兩個 MiniLM、空字串、未知；e5 家族 0.93／0.65、其他 0.92／0.3）；預設值；每個家族下限 < 門檻、表的鍵只能是 `embedding_family` 的值；校準過的家族＝probe 量的模型所屬家族；存記憶的查重、重複掃描依 `EMBEDDING_MODEL` 判定；`query_vectors` 沒給下限時依向量庫的模型查表、明給照傳；人工 probe 的前綴（AST 讀出）＝`_format_for_embedding`、只抓釘 commit 的 safetensors 9 檔且上限 1.2 GB、不 import 專案程式／dotenv／廠商 SDK、不被自動找到且 manifest 登記成人工；合成資料五類三語言齊全、沒有重複句。突變：任一張表改回完整名稱精確比對就紅 |
| `test_recall_exam.py` | 「自動想起」的考卷（`fixtures/recall_exam/`，手寫的假對話與題目，不碰產品程式）：題目種類、數量、長度與編號、要找的訊息都在自己那份背景、保留卷照寫好的規則抽、和練習卷沒有共同的句子、寫著哪天考過與不可以看著它調規則、沒有聯絡資料；保留卷的題目與答案、三份背景、情境的內容各用一個 sha256 釘住（背景或情境改了，要重考重寫 `first_scores`），必過標準的每個數字與情境的名稱用字面值釘住；想起幾成的三條各只看自己那一種題目（剛好漏到不及格時只有那一條沒過）、剛好等於上限算過、背景多很多別的重話時另外算；算分用什麼都不拿、全部都拿、剛好拿對的假函式驗證；用參數做的情境（名字提過很多次、備用鑰匙問過很多次、晚餐的蝦子）次數對、句子不重複；「提過幾次」差一次不算過、該安靜時放了那一行也不算過 |
| `support/recall_exam.py` | 上一列的考卷怎麼用：給一個「這次說的話＋以前的訊息 → 拿出來的那幾則」的函式，`score` 算各種題目想起幾成、放的幾行裡幾行是答案、平常話多帶幾行，`unmet` 列出還沒過的必過標準（具名常數）；調規則用練習卷 `PRACTICE`，保留卷 `HELD_OUT` 只看分數；只用標準函式庫；由上一列的檔測。 |
| `test_recall_on_product.py` ⭐ | （ADR-0385）考卷接到真的索引與挑選規則：練習卷與保留卷的必過標準都要過；改了規則、常數、字表或索引的切法就要跑。保留卷沒過只說是哪一條標準，不可以去看它的題目 |
| `test_recall_select.py` | （ADR-0385；不碰資料庫）挑選規則裡呼叫端靠它的事：他說過的限制想得起來、天天聊的話題擠不掉它、只有他說的限制多一份有記號的詞、取候選要查兩次、問過去時放整段、接話時找前一則、常提到的詞、想起過東西的那輪減半、已經在眼前的不放、問過去時和他這句一樣的照放（以前也這樣問過的不放）、最多的候選也不慢 |
| `test_recall_index.py` | （ADR-0385；真的 FTS5，讀對話換成假的）改一則只重寫那一則、刪掉的與不能看的清掉、剪掉的部分沒變不重讀、跨塊的那句找得到、次數照訊息算、限制另外查一次、關掉之後回空的而且不算「找過了沒有」、讀不到一段時不能說「找過了」、同一段連著改兩次要等兩次都讀完、找的途中才讀完的也不能說「找過了」、想起過東西的那一輪照樣記著、只找某一段時間、照時間平均取幾句、重置後不再寫、關之前等寫到一半的寫完、還沒連上就被關掉的連上後自己關、這台建不建得了索引當場試而且不留連線 |
| `test_reused_session_numbers.py` ⭐ | （ADR-0385 決定 10；真的切分、刪除與重置、心跳與社群訊息重建，tmp_path 裡真的對話庫與舊對話庫）編號會重用的對話重建以後，往上滑的端點不列以前切走的、也不被自動想起，新切走的照常、靈魂自己查照舊找得到；心跳頻道、社群頻道、排程指定的三種，和刪掉、重置、解除綁定三種；索引記著的主線會重算；切到一半、換家封存到一半被重建；讀的途中被重建；記號寫不進去就不建；讀不到舊對話庫、或它的連結另一頭不在時照常建、不放、之後補，連結好好的只是空的不算讀不到；換給別的靈魂後照那個靈魂的舊對話庫算；舊對話庫換新的從頭算；更新之前就重建過的照舊；兩個同時醒來；還原備份 |
| `test_recall_talks.py` ⭐ | （ADR-0385；真的剪裁、切分、換家，tmp_path 裡真的舊對話庫）收哪幾則、算誰說的：重新產生、改寫、換家、剪裁之後只剩主線、剪點變了會重算、沒變不重算、插話與貼上的長文、換家併過的記號與「系統當時想起」那一行不算靈魂的話、心跳叫醒的那幾輪標「自己醒來時說的」（打開的舊對話不算）、改過的回覆只收現在的字（原本寫的剪掉後還在舊對話庫）、送出紀錄六種情形、列編號多了尾碼照樣認得出是別人送的、剪完以後認得出是他送的、剪到一半讀過一次之後會重算、壞掉的附加資料與時間只壞自己、編號能讀到同一則、帳號檔只讀一次、最近的對話先讀、還原中不讀 |
| `test_recall_service.py` ⭐ | （ADR-0385；沙盒裡真的對話庫）整步：他這一則怎麼取、讀不到一次或磁碟滿一次之後會恢復、資料庫真的鎖住時照時限回覆、太慢或按停止都不留東西在跑、一段讀不到只少那一段、前一則很長也不會讓別的請求停下來、問「你還記得我說過…嗎」時拿得到那一則與日期、同一段前面問過也拿得到、問話自己還在眼前的不重複、前面的對話很長也不會讓別的請求停下來、給他看的灰字和放到靈魂面前的是同樣幾則、已經在眼前的不重複、長訊息摘對到的地方、開頭很多空白的長文找得到、整段的由舊到新、每一行有日期與「事情可能已經變了」、刪掉或改掉的不放、還沒建完或還在重讀或讀不到時不說「提過幾次」也不說「沒找到」、切分後馬上跟上、開機先建最近的、關機後不留連線（被擠掉、等著關的也算）、開關關掉或重置過就關掉那一份、二十則同時來只建一份；讀到一半時重置、正在重置、還原中、還原失敗後都不放 |
| `test_recall_security.py` ⭐ | （ADR-0385）不該放的與不能被當真的：共用靈魂的另一個人、管理員到別人的對話、社群與別的靈魂、別人寫進去的字、共同擁有的人改過的字（四種改法都標不確定）；靈魂在同一則裡照引他插的話時放他說的那一句；信裡的話標成他送的訊息並留開頭；舊話裡的假標頭、標籤、工具紀錄記號關不掉界線；金鑰不露（對話名稱裡的也是），超過 4 KB 的私鑰從哪裡切都不露；對話名稱的左右方向記號拿掉；很大的一則不會讓別的請求停下來；「提過幾次」不算別人說的；想起來的舊話不會變成審查員收到的「他說的話」，靈魂也不能引用它當依據 |
| `test_closed_talks_security.py` ⭐ | （ADR-0277；真的對話庫、索引與端點）主人打開舊對話：打開後想得起、查得到，之後在那段說的也算，回覆標「那時的回覆」，標記是 2 不是 1，開著的分頁照存，只重讀他和那個靈魂的索引、每一段都讀、全部讀完才算數；只列他自己的、送別的編號也打不開；管理員（含一般模型的不列）、共用的靈魂、清單裡沒有的、讀不了的只算進「不能打開」（同時證明放進去整個查對話會壞）；家與靈魂的舊寫法；換靈魂再換回、還原、同名重建之後要再打開；列出後換了靈魂、列出後才開始還原、還原中；端點的回應、別的網站、代打與靈魂；在真的聊天端點裡想得起來 |
| `test_recall_soul_layer.py` | （ADR-0385；真的 `SoulLayer`）接在他的話後面、時間前面；無痕、預覽、子代理、不經對話、沒登入、對話綁在別的靈魂、開關關著都不接 |
| `test_recall_notes.py` ⭐ | （ADR-0385；沙盒裡真的事實庫）靈魂自己記下的事：誰看得到那張表的每一格（一位擁有者與共同擁有）、字和送出時不一樣的不算他說的、改寫過的每一版都要能放、改寫太多次的當成分不出來、同一句好幾個來源有一個是他的就夠、又說一次不會變成想不起來；只放有效而且沒有安全標記的、最多兩件、過敏這類要緊的先、照字找、長的摘對到的那一段、和原話一起放、已經在眼前的不重複、金鑰遮掉、假標頭壓成一行；記憶慢或壞掉只少那一塊、log 只有一行不含內容，「提過幾次」慢也只少那一行，兩個同時做；舊話沒找到但有記下的就不說沒找到；記憶庫還是舊版時一件都不放 |
| `test_recall_projects.py` | （ADR-0385）專案：同一個專案先占一半位子、排前面，別的專案只給一行、寫明是哪個專案，同名的寫「另一個」，他看不到的專案不寫名稱，不在專案裡時照舊，改名與刪掉馬上跟上，心跳建家用的佔位專案不算；問某一天時，那天的也先替同一個專案留一半的位子，別的專案那一行前後會一樣所以不再放 |
| `test_recall_when.py` | （ADR-0385 決定 1-1；純函式）認得的日期說法各換成哪一段、不該觸發的（不是在問、別人說的、引號裡的、只是一個詞的開頭、還沒到的日子、長文）、凌晨與晚上問「昨天」「晚上」、問的是整段時間還是某件事、先抽哪些字、是不是在問靈魂說過什麼（「跟我說」不算我說的）、沒說是誰說的不算問兩個人的事、一月問上個月、日曆上沒有的日子不丟例外、奇怪的長句也很快 |
| `test_recall_days.py` ⭐ | （ADR-0385 決定 1-1；沙盒裡真的對話庫）問某一段時間，接在平常那一段後面的第二段：列出那幾天的對話、照時間抽幾句，那段時間有對到字就放那幾則（最多四則、整段），沒對到就放清單並寫明，順口多講一句清單還在；前面已經放過一樣的字的不再放，全都放過了就沒有第二段；前面縮短過的那一則放整段、只算一則，太長的放另一段；兩天說過同一句是兩則；那幾則照說的先後；兩段都放滿時一則都不少；他這一句裡就有那天的原話時照樣找得到；靈魂自己醒來時說的有標、只有晚安的那天只列名稱、一整年也不長；打開過的舊對話裡一律是「那時的回覆」、不算成靈魂說的；別人的對話不列也不算進數字、看不到的專案不寫名稱；那天沒有才告訴靈魂，還沒讀完、途中才讀完、閒聊、正在還沒打開的舊對話裡問都不說；正在問的這一則不算；假標頭與金鑰 |
| `test_recall_settings.py` | （ADR-0385）開關：產品預設是開、沒有檔、沒選過、壞檔都照規定；讀到的是現在真正的狀態；「現在不能用」當場試、好了就沒有、存檔不收；舊分頁存檔、匯入舊的設定都留著他選的 |
| `test_recall_day_adds.py` ⭐ | （ADR-0385 決定 1-1；沙盒裡真的對話庫）說了日子只會多、不會少：同一句話用同一份程式問兩次，一次把認日期的函式換成「沒認到」，說了日子的那一次第一段要逐字相同（只有「什麼都沒找到」那一句可以拿掉）、小提示的每一則也都在、同一則只有前面縮短過的才出現兩次。考他昨天說了什麼、怎麼問、別天閒聊幾則、是不是才說過或才問過、在不在專案裡、靈魂記下的、是不是共同擁有，抽著跑；那段時間做到任何一步來不及或出錯時，整塊逐字相同 |
| `test_recalled_note.py` ⭐ | （ADR-0385）「系統當時想起」：小提示的參數（專案、自己記下的只有日期、翻了哪幾天）、那一行只有日期與編號、怪日期不會丟錯、段落的先後與段數固定、最長不超過 300 字（八則都在，裝不下時只少「提過幾次」）、前後端同一組案例（`toolRecords.golden.json` 的 `recalled`）核對樣子、切詞規則切得出來的詞都放得進那一行、壞掉的存檔不加、接在工具紀錄前面、沒有字的那則不加、換家併過的還原得回來、假標記換掉 |
| `test_recalled_stream.py` ⭐ | （ADR-0385；真的串流與存檔）小提示在第一個字之前送出；只有它的回覆不存、只用了工具的照存；停止、出錯、Touka 重開後接回的都還在；送不出去照常回覆 |
| `integration/test_recall_pipeline.py` ⭐ | （ADR-0385）打真的聊天端點、走完整條管線，看假模型真的收到什麼：接在他的話後面、存檔裡沒有、連續幾輪前段一字不差；無痕、舊的串流路徑、IDE、一般模型、管理員到他的對話、群聊、社群、心跳、子代理、預覽、開關關著、別的靈魂、別的擁有者都不放（每一條最後再照平常的方式問一次，證明那份資料放得進去）；靈魂剛回的話、心跳說的話，換一段對話馬上找得到；真的想起時有小提示、下一輪的歷史多那一行、原話不再送；同一段再問一次還拿得到；刪掉幾則、刪掉整段（索引裡也不留）、換靈魂、重置、同名重建之後；正在說的這一則不算「以前提過」、不當成答案、不占掉要緊的那一行；共用的靈魂認得出真的是他送的；它記下的事只回到告訴它的那個人、別人改過字的不算他說的；在專案裡問；問「今天我們聊過什麼」列得出剛說的、正在問的這一句不算，在還沒打開的舊對話裡問不說沒有；說了日子，平常會想起的過敏原樣在前、那天的接在後面；別人把他的對話存進自己的專案，名稱不露出來；0.3 秒；真的開機建、關機關 |
| `test_message_patch.py` ⭐ | （ADR-0387）存檔的差異接回去等於整棵（和前端讀同一份 `messagePatch.golden.json`）；接不上就拒絕；網頁沒提到的都留著；原本就壞的照樣存得進去 |
| `test_session_patch_save.py` ⭐ | （ADR-0387）存檔端點收差異，真的資料庫：比一次請求上限大的對話接得上；版本舊不蓋掉；兩種都帶、都沒帶 422；刪掉的對話救不活；別人的 403；沒走完的那一則（連同沒送達的話）和改過的回覆原本寫的都存得進去、讀得回來，存過的那一輪不再補一次 |
| `integration/test_stored_history.py` ⭐ | （ADR-0386）聊天端點只收這一則、歷史從存檔組：兩種送法模型收到的一樣；多一則、不是他說的 422；版本或這一則對不上 409 而且沒有呼叫模型；群聊不帶工具紀錄；原生端點的系統訊息；`@檔案` 的字以送來的為準 |
| `test_web_history.py` ⭐ | （ADR-0386）從存檔組的歷史和前端 `buildApiHistory` 讀同一份 `webHistory.golden.json`；照片太多時（張數，或照每張真的大小合計）從哪一張開始換、不比以前少附、最新一張一定附、換掉的那句不算他說的話、帶著那一則的編號而且每一輪都一樣 |
| `support/recall_web.py` | 上一列與 `test_recall_security.py` 共用：像網頁那樣先存這一則、再送去真的端點，記下模型每次收到的請求 |
| `support/recall.py` | 上面幾列共用：說一句、看送給模型的多了什麼；用完索引一定關、連線的執行緒不剩 |
| `test_embedding_index.py` | （ADR-0315；tmp 事實庫與合成或真實 QdrantClient 寫的 `meta.json`，不載入嵌入模型）：模型名稱正規化、已知長度、讀 `meta.json`、判定規則、只看有記憶的靈魂、側欄狀態（不建構事實庫、讀不到保留上次、5 秒快取與過期、抽查結果只補判斷不了的）、換模型的即時評估 |
| `test_embedding_index_check.py` | （ADR-0315；tmp Qdrant 本機資料夾加本地假編碼器）：新建與重建的 collection 記下模型、模型載入後的抽查（相符、不符、混用、中間值、實際長度不同）、只經 MemoryManager 掛上且只跑一次、抽查失敗不影響載入 |
| `test_embedding_switch_guard.py` | （ADR-0315；tmp 的 `.env`（`TOUKA_ENV_FILE`）、即時評估用替身，不載入嵌入模型）：換模型的確認規則（預設要確認，即時證據說安全才不用）、讀設定檔裡的模型（空值、`export`、大小寫、重複行）、`POST /config/env` 與 `POST /admin/setup/apply` 只在真的換模型時評估、要確認的整筆拒絕且 `.env` 不變、偽裝的換法也擋（設定頁不收的鍵或值夾帶換行的，建請求模型時就擋，ADR-0352）、鎖內重讀擋等待中出現的換法、`/v1/memory` 的不符提示（不建構事實庫、等不到用上次、5 秒內不重算）、啟動時記 warning 且檢查失敗不擋啟動 |
| `test_reembed_tool_model.py` | （ADR-0315；importlib 載入 `ToukaMemory/scripts/reembed_memory.py`，事實庫、向量庫與重建換替身）：沒給 `--model` 用設定的模型並印來源、都沒設定用內建預設、給了不同的照跑並印警告、同一個模型的不同寫法不警告 |
| `test_memory_sources.py` ⭐ | （ADR-0256 段 4；tmp 事實庫、autospec 向量替身、tmp 對話 DB 與 tmp 舊對話 DB）：存記憶自動帶對話來源、心跳來源與脈衝的觸發節點；無痕與沒有可信定位時不記來源；只有 UI 持久模式的 user 節點會被標記，而且在開始生成前已保存；模型不能提供 `source_context`、閘道換掉外面帶進來的同名參數；來源定位存取往返、原文不在不刪事實；查回舊對話庫裡的訊息（含搬到 `~branches` 的）、`LegacyStore.get_message` 不建資料庫；舊事實顯示「來源未記錄」、停在 v0 時顯示「來源暫時無法讀取」、查回出錯顯示「無法確認」不讓查詢失敗、格式壞掉的 `sources` 不拖垮查詢；查回會檢查對話歸屬；GDPR 匯出把來源轉成普通 dict；讀取依結構版本選欄位、比程式新的庫不讀寫 `sources`；`SourceRef` 不收多餘欄位、不可改 |
| `test_native_tool_parameter_flow.py` | （ADR-0228；ADR-0256 加 1 個；ADR-0274 加 1 個：`conversations` 帶齊 7 個欄位；ADR-0263 加 1 個：manage_dups 那一例改成 supersede 帶齊 6 個欄位，resolve 另寫一個只比觀察值的測試；ADR-0401 加 `update`、`forget` 的 `he_asked`，`query` 拿掉四個欄位）：每個公開欄位的非預設值都一路傳到真的原生 adapter 與後端接點；ADR-0256 起 `query` 帶 `include_sources`，並在 `CASES` 最後加 `memory_tools(action="reindex")`（加在最後，既有 case 編號不變） |
| `test_memory_tool_contracts.py` | （ADR-0228、ADR-0401）：給靈魂看的說明只有六個動作、有字數上限；沒列的 `manage_dups`、`diagnostics`、`reindex` 照收；`query` 拿掉的四個欄位帶了會被擋；公開欄位的描述、`query` 回事實庫的正式 ID、非預設篩選傳得到後端 |
| `test_sns_gateway.py` | `SNSGatewayService`：預設 Agent 路由、`@alias` 覆蓋、Session ID 隔離、SSE chunk 聚合；R-2c：home／independent 兩種模式存檔與送出的外人訊息都帶 `【SNS 外部訊息】` 開頭、不算人類原意；開頭之後多一行平台與發言者（ADR-0322 PR 3） |
| `test_model_error_text_security.py` | 模型回合失敗的文字：`RoundError` 建立時遮罩與限長、遮兩次不變；四家廠商走真回合比對送出的字串；SNS 單人外送固定文字、對話裡只存出錯旗標；群聊成員失敗時外送一次（SNS 固定文字、一般群聊已遮罩），下一位只看到出錯標記；心跳脈衝失敗與整個心跳出例外都只存出錯旗標，失敗句與錯誤原文不進對話（ADR-0322）；子代理都遮過 |
| `test_group_soul_only.py` ⭐ | **ADR-0245**：群聊只限靈魂——白名單只認 ToukaSoul 區、別名解析到 agents_registry 的靈魂；指向原始模型或 regex 的別名被拒；registry 裡不是靈魂的成員不能被點名、白名單值不是靈魂時不退回比對別名本身；舊歷史裡解析不到的點名略過、最新一則仍嚴格驗證（R-2a）；舊 Native／Custom 項目略過並記警告、檔案不動（tmp 合成設定）；設定 API 只回、只收靈魂區；群聊派發與 SNS `@別名` 只到靈魂，不在白名單的 `@名字` 不進群聊、由機器人自己的靈魂回答；hook 補充說明（`<hook_output>` 區塊）裡的 `@別名` 不算點名（ADR-0292）；這一句沒點名時沿用之前的點名，同一位只回答一次並標明沿用、舊標籤的別名經白名單解析（ADR-0322） |
| `test_reply_failure_marks.py` | **ADR-0322 PR 2a**：心跳與 SNS 的失敗、送不出去——SNS 先送再存、送出前檢查歸屬、失敗時外送文字＋固定失敗文字而只存文字、零文字失敗也留節點、只有空白的回覆不送也不算沒送到、送不出去記 `deliveryFailed`、送出後存檔失敗只記 log；心跳脈衝失敗保留已寫的文字並在那一則加旗標（ADR-0323 起不再分段） |
| `test_group_member_view.py` | **ADR-0322**：群聊每位成員看到的訊息——照分發器格式切段、自己的算 assistant、別人的包成群聊成員發言放到 user 那側、相鄰 user 合併（含圖片區塊）、這一輪說過的人、同一位連續被點兩次補接續發言、成員出錯的標記、多行插話與開頭像標籤的一般回覆、各處的假標記換掉（含工具結果區塊）、串流守門換掉偽造的成員標籤（跨片段、回覆開頭、名字夾看不見的字元、最長寫法） |
| `test_home_sees_elsewhere.py` | **ADR-0323**：家知道去過哪——`group_turn`、`sns_turn` 會重複、SNS 主題一律雜湊；事件表讀回 24 小時內的次數；一般群聊每位說完的成員記一筆（失敗、無痕不算，沒有對話編號用固定字）；SNS 送到才記（單人在家模式不記、群聊照分發器的名單）；家裡多一行；子對話與心跳頻道寫出自己的編號 |
| `test_tool_info_and_other_paths.py` | **ADR-0323**：記憶工具不能用的說明；給模型的工具結果超過上限時截中間、工具卡與預設回傳完整；非串流 OpenAI 被停時回最小的標準回覆、Anthropic 照舊；舊串流存檔失敗時標旗標（群聊不標）；四家誠實度檢查沒有工具時不介入 |
| `test_subagent_turn_cleanup.py` | **ADR-0323**：子代理不帶主代理的看板；背景子代理關機時交回已取消；拒答、安全過濾、工具幻覺寫進結果或系統附註；`await_dispatch_result` 綁在這一輪、被取消不標讀過 |
| `test_after_turn_security.py` ⭐ | **ADR-0393**：等這一輪收尾才開跑的登記簿——有事件才看、忙就等下一個事件、一次只開跑一件；同一個提示的定時只留最新一筆、不同排程與一次性的不被擠掉、超過 8 筆當略過、定時的等太久不跑；排進來之前剛好結束的也看得到；取消與種類；語法樹釘住沒有計時器、等待與迴圈；只有剛結束的一輪能登記畫面補存的等待、一輪一次；等下一則只有兩處登記；接回做到的不佔名單；靈魂正在重置時留著、放開標記再看，沒做成的照跑，被重置的馬上丟（那一輪還沒結束也一樣）、不占位子；查有幾筆在等時不動到它們 |
| `test_person_goes_first_security.py` ⭐ | **ADR-0393**：心跳跑到一半你說了話——做到的留在你那句前面、不等 60 秒、剩下的之後接著跑且看得到自己做過的、存不進去的三種（有人說話、資料庫忙、對話刪了）、沒有存檔點時不會不見；排隊的下一句比在等的心跳先送、沒送來時 10 秒後照跑、剪裁照做；停止優先、重查途中按停止又說話也算；hook 擋下的那則不當成新的原意；請求還在路上時不接回也不剪裁（打字的、只貼圖、只附檔、重新產生）、改了更早的訊息時提示再寫一次、外人對每個脈衝只切斷一次、換了一段對話或它接在後面的提示被刪就結束 |
| `test_person_goes_first_steps_security.py` ⭐ | **ADR-0393**：停下的五個地方各一條、已經寫完的與收尾那一輪算做完、停止優先；審查放行之後工具不開始（Manual 白名單、Auto、YOLO、唯讀），不跳「沒人在場」、不觸發 PermissionDenied hook；哪些算說了話（無痕不算、那一輪已經結束也算、社群也算）；網頁那一輪、子代理與請求本文帶同名欄位都不受影響；不當成按了停止，所以背景指令與子代理不會被收掉 |
| `test_heartbeat_deferred.py` | **ADR-0393**：心跳等這一輪講完再跑——每一種忙各一條（不寫、不跑，那一種結束就開跑）、畫面補存完才跑（含失敗、沒有文字、被 hook 擋下的；無痕的不登記等待）、開跑時重查（登入、停權、重置、換主人、換家、配額）、刪掉的對話不重建、兩個同時到、停止不會接著開跑、中途讓人先再接著數、整次只記一筆結束、等的時候角色調低之後都用新的、重新觸發跑剩下的與它的原意、同一分鐘三個排程都跑、關機後列得出來、從在等到跑完都算有工作、`main` 啟動時綁的判斷；和存檔點、只送有變的存檔接在一起時：做到一半的留著而剩下的之後跑、補存等心跳跑完、只送有變的存好才放行 |
| `test_heartbeat_project_context_security.py` ⭐ | **ADR-0393**：心跳帶這段對話的專案——主人看得到才帶、別人的與沒有主人的不帶、靈魂換給別人後不帶、重新觸發看按的那個人；規則只在對話、專案、靈魂都是同一個人的時候帶、重新觸發要他本人按的、每個脈衝重讀；讀不到時心跳照跑；沒人在場的說法、怎麼放圖照舊說、指令照舊不算有人在場；專案拿掉之後不留下上一個脈衝的位置；有記是誰排的排程，說明與專案的工具都照那個人核對（ADR-0400） |
| `test_heartbeat_run_checks.py` | **ADR-0323**：心跳先檢查再寫提示——沒設大腦、名字模糊、配額、花費都在寫提示前擋下（對的碼與略過原因、不寫提示、不啟動迴圈）、探針照舊；提示說明那一行；靈魂心跳寫明沒帶技能與專案、不是靈魂的拿精簡 `<continuity>`；兩個脈衝各有請求編號、Claude 分支帶請求編號；分隔線不再切段 |
| `test_group_round_tools.py` | **ADR-0323**：群聊回合不組工具——判斷群聊不分大小寫、成員叫內建或 MCP 工具都被擋（先釘現況）、ToolLayer 清單是空的且沒有工具相關區塊（對照組有）、用戶端工具留著並轉成 OpenAI 形狀、不注入深入研究；群聊說明寫明沒有工具、成員的精簡 `<continuity>`；成員拿到對話編號；API 群聊成員的出錯記號（只送一次、下一位只看到出錯、SNS 照舊、串流裡的假記號換掉、跨一輪只認段落最後別名相符的） |
| `test_group_round_awareness.py` | **ADR-0322**：群聊說明（發言順序、位置、之後還有誰、點名或沿用、網頁與 SNS 群聊誰在說話、家原文私下）；分發器組給成員的請求、上一輪的回合靠名單或白名單認出自己、說明接在圖片區塊後面、偽造標籤送出前換掉、重組片段的格式、工具呼叫與留著的字的先後、IDE 檔名與 system、家原文的假標記、審查員原意從成員發言處截斷 |
| `test_context_snapshot_service.py` | `get_context_snapshot()`/`render_snapshot_markdown()`：無 I/O 純邏輯驗證 |
| `test_skill_service.py` | `SkillService`：技能清單載入、RBAC 過濾、執行委派 |
| `test_mcp_cleanup.py` | MCP 會話清理：斷線後工具卸載、孤兒任務處理 |
| `test_mcp_hub_service.py` | `MCPHubService`（ADR-0186/0187/0189）：官方目錄啟動規格查表（uvx/npm 正名、filesystem 哨兵、未知目錄 fallback 有聲）、registry 社群來源映射與 cursor 分頁、sync 三源合併與 curated 保留、install 哨兵解析 |
| `test_mcp_registry_entry.py` | `registry_item_to_hub_entry` 純映射（ADR-0187/0191）：npm→npx／pypi→uvx、僅收 stdio、isLatest/active 過濾、`env_requirements` 取 isRequired、**條目自帶 version 釘版且無版本即不上架**、remote-only 與不可無人值守安裝者誠實回 None |
| `test_mcp_hub_seed_integrity.py` | 出廠種子誠信（ADR-0189/0191）：curated 誠實標示與命令安全、官方條目與 `official_hub_entry` 配方逐欄 parity、**釘版棘輪**（含擋 `@latest` 偽釘）、Tier A 四條存在性、Atlassian 工具面收斂配方、Figma `--stdio` |
| `test_mcp_hub_server_key.py` | Hub 安裝徽章比對鍵（ADR-0190）：`/hub` 端點投影 `server_key=derive_server_key(name)` |
| `test_mcp_remote.py` | remote 連線設定解析 SSOT（ADR-0192）：stdio/remote 形狀判別、URL 安全閘（https 強制、loopback 例外、非 http scheme 拒）、header `${VAR}` 插值與**缺變數 fail-closed** |
| `test_mcp_remote_config.py` | remote 條目端到端形狀（ADR-0192）：`command`/`url` 互斥契約、URL 閘於 parse 期執法、`enabled` 咽喉對 remote 生效、install 落盤（**憑證只進 env、headers 僅 `${VAR}` 模板**，落盤結果可被 runtime 模型接受） |
| `test_mcp_connect_teardown.py` | **M4**：modern連線失敗與取消的資源釋放、原始錯誤保留。 |
| `test_mcp_connect_timeout.py` ⭐ | **MCP 初次連線逾時（ADR-0191）**：以真子進程模擬「進程起得來但永不回應 JSON-RPC」的伺服器，驗 `session.initialize()` 於上限內乾淨失敗、且序列 `initialize_all` 不被單台卡死（修復前＝ToukaProxy 啟動流程永久掛住）。測試自帶護欄並以**時長**為判準（E74 教訓：驗逾時的測試必須自有界） |
| `test_mcp_connection_owner.py` ⭐ | **MCP 連線 owner 的生命週期**（life1；ADR-0273；假連線在 owner task 進入 anyio task group，另有真 MCPServer 經 ASGI 與真 stdio 伺服器 `tests/fixtures/mcp_v2/lifecycle_stdio_server.py`，只用 `sys.executable`、不連外）：owner 在自己的 task 進入；失聯通知恰好一次（從 ExceptionGroup 取根因、取消狀態已清）；要求關閉不通知（含關閉途中出錯）；期限內收完不算硬關、卡住時期限到硬關且不通知；關閉者被取消就重拋、不硬關；外部原生取消不通知；握手失敗原樣交回，非取消 BaseException 不留未讀例外，KeyboardInterrupt／SystemExit 照樣往外拋（另開事件迴圈）；關閉錯誤的 WARNING 不帶內容；manager：握手中被取消（asyncio 一次、兩次、anyio scope）等 owner 收完才離開、不留 handle 與 task；並行連線只剩一個；先換再關並停舊訂閱；`_install_handle` 讓呼叫端的取消拋出；裝的期間斷線保留失聯紀錄；同名加兩次；失聯只記錄、停訂閱、不重連（hook 收到的 owner 就是失聯那條，且繼承建立者的 contextvars）；被換掉的 owner 失聯不記錄、不呼叫 hook；停訂閱與失聯處理並行不 KeyError；cleanup 並行關、一個總期限、超過只記一行 WARNING、期間才裝進 pool 的正常收掉、中止的握手不被 with_retry 重試；背景收尾不先取消 owner；owner 與訂閱 supervisor 不帶 workload 票；真 SDK／真 stdio：建立者已結束時另一條不受影響、送出用呼叫端 context、Dispatch 下線一段時間後 restart 恢復、失聯後 MCP 頁顯示 error 而不是整頁空白、stdin 關了也不結束的伺服器在期限到後仍被殺掉、stdio 伺服器自己結束時目前不通知（釘住已知限制） |
| `test_heartbeat_logic.py` | Heartbeat 排程邏輯：interval/daily/once 模式觸發時機 |
| `test_heartbeat_checkpoints.py` | ADR-0364 心跳的存檔點：重開（含直接砍掉）接回標「中斷」的一則、和完整紀錄同一個編號、中途出錯留下做到一半的、讀完還沒存就被取消時全部的字都在、存的時候資料庫忙就晚點接回、有人在脈衝跑的時候說話不會弄丟、跑完不留列、建不成照跑、補存等心跳結束 |
| `test_heartbeat_finished_record.py` | ADR-0300 心跳的結束紀錄：跑完、失敗、第一個脈衝前就停都記一筆（側欄留小點），而且等剪裁做完才記；沒開跑、開始記錄之前就失敗不記 |
| `test_session_home_revision.py` | ADR-0301 家標記不算進存檔版本：設家、換家、取消家後舊版本照樣存得進去、新家留著；帶版本的存檔改不了家欄位；舊版本仍刪不掉、換綁不了新家；剪裁讀檔前不是家就不剪、讀檔後換家存不回去；心跳中途換家，脈衝照常存、結尾不剪（沙盒 SQLite） |
| `test_dispatch_auth.py` | DispatchAgent 任務看板跨身分代理授權與 Pydantic schema 擴充單元測試 (TDD) |
| `test_dependency_security.py` | 任務更新與前置依賴鏈缺乏驗證安全防範與拓撲排序循環依賴校驗單元測試 (TDD) |
| `test_status_transition.py` | 任務狀態轉換有限狀態機 (FSM) 校驗與 FAILED 重置特權校驗單元測試 (TDD) |
| `test_mission_manager_bugfixes.py` ⭐ | MissionManager C2/H1/H2 修復驗證：`_get_mission_path` 去重、BLOCKED 轉換 blocker_detail 強制、artifact 路徑穿越 Pydantic assignment 攔截 |
| `test_dispatch_session.py` ⭐ | ToukaDispatch SessionManager 與 Handshake：session token 生命週期、agent_id 固定為 DispatchAgent（Vuln 1）、caller 自述資料不進 credential store（ADR-0201）、server-side 驗證 DISPATCH_TOKEN 後換取不同的 session token、操作工具拒絕 master token／無效 token |
| `test_dispatch_server_tools.py` ⭐ | ToukaDispatch MCP 伺服器工具：DISPATCH_TOKEN server-side 驗證、C1 靜態確認（無 FORCE_AGENT_ID）、操作工具不含 agent_id 參數（Vuln 1 靜態確認）、dispatch_handshake 含 dispatch_token 參數（ADR-0050 靜態確認）、session token 流程完整驗證 |
| `test_dispatch_callback_store.py` ⭐ | ADR-0051 DispatchCallbackStore 單元測試：token 唯一性、注冊/查詢、超時回 TIMEOUT、deliver 解除阻擋、deliver 後 token 仍在、未知 token deliver 回 False、wait 後 token 自動移除、未知 token wait 回 UNKNOWN_TOKEN |
| `test_mission_tools_notify.py` ⭐ | ADR-0051 mission_tools 新 action 測試：`notify_on_complete=True` 回傳 callback_token、`await_dispatch_result` 在 deliver 後解除阻擋、`notify_on_complete=False` 不注冊 token |
| `test_dispatch_mission_token.py` ⭐ | ADR-0064 mission_token 機制：create/validate/revoke/clear mission_token、create_external_session 旗標驗證、handshake 接受 mission_token、拒絕偽造 token、外部 session 不得 initialize_mission、initialize_mission 回傳 Mission ID + Mission Token |
| `test_mission_concurrency.py` | MissionManager 並發寫入原子性驗證：asyncio.gather 下兩個 update_task coroutine 透過 MissionLock 序列化，確保無 TOCTOU 資料覆寫（ADR-0049） |
| `test_mission_filelock.py` ⭐ | MissionLock 跨平台 FileLock 行為 TDD 測試（ADR-0049）：async context manager、asyncio.Lock 取得/釋放、FileLock `.json.lock` 路徑驗證、exception safety（FileLock 失敗時 asyncio.Lock 必須釋放）、concurrent coroutine 序列化、cache reset |
| `test_stream_buffer_service.py` ⭐ | ADR-0081 串流緩衝 SSOT：create/append seq、subscribe 重播（從 0/從 N）與 Condition 跟流、雙訂閱者一致、cancel 連坐 producer、同 session 新建取代舊、TTL 清掃、MAX_CHUNKS 超限終結 error、終態 append no-op；忙不忙可以不算無痕（ADR-0372） |
| `test_cancelled_read_releases_database.py` | ADR-0231・讀到一半被取消、寫到一半被取消、出錯的工作還留在記憶體裡時，對話、回饋與兩個 MCP 授權資料庫也馬上放開，別的連線存得進去；沒提交的那一筆退回；關兩次也沒事 |
| `test_dispatcher_resumable.py` ⭐ | ADR-0081／0231 dispatcher 解耦與 UI 持久化：resumable_stream 旗標+session_id → producer 入緩衝、回應改訂閱者；不消費/中途斷線 producer 仍跑完並伺服器端持久化 assistant（驗 sandbox DB 樹）；無旗標原路徑零緩衝零雙寫；無身分跳過持久化不崩潰；還沒開始串流就被停止的請求不換綁對話、不建立串流，換綁期間按的停止也一樣（ADR-0292）；基底與 scope 驗過後模型失敗由後端存失敗那則（ADR-0364 修訂 ADR-0231），按停止、讀基底失敗、scope 不對、無痕照舊什麼都不寫 |
| `test_stream_resume_endpoints.py` ⭐ | ADR-0081 resume 端點：starting_after 切片重播、無緩衝 STREAM_NOT_FOUND、非擁有者 IDOR 拒絕、active 清單擁有權過濾、stop 擴充取消緩衝串流；還沒開始串流的請求（hook 執行中）由請求者本人不指名停止，只停自己的請求、對話存在時要有存取權才停整個對話（沒有回 403）、查詢期間串流開始了仍要指名（ADR-0292） |
| `test_ui_activity_security.py` ⭐ | ADR-0300 側欄工作狀態端點：登入、別人的靈魂與串流、對不到靈魂的紀錄只給管理員、無痕、白名單欄位、別人的心跳結束時回應逐字不變、`since` 與上限、不碰對話資料庫；ADR-0342 PR B：子代理只列看得到的靈魂、欄位白名單與長度、無痕不回目標、沒有對話的不列 |
| `test_ui_background_commands_security.py` ⭐ | 畫面列出與停掉背景指令（ADR-0363 PR 2b）：別人與沒登入的查不到也停不了、無痕與沒存過的 403、別段對話的編號不動、停掉一條其他照跑、`activity` 只回編號 |
| `test_subagent_runs_security.py` ⭐ | ADR-0359 PR 2 子代理步驟的兩個讀取入口：看得到派它的靈魂才看得到、看不到和沒有紀錄逐字相同、無痕只給送出的人（其他主人、管理員、診斷員、代理人都不給）、跑的時候也遮金鑰、沒登入 401、`call_id` 長度 422 |
| `test_code_review_fixes.py` ⭐ | 2026-06-11 code review 修復 TDD：AgentIdentity 欄位 `validate_default`（heartbeat/debug 請求模型）、`_extract_response_text` content=None 安全、三家 handler System 豁免一致（結構性）、Gemini finish_reason 對映（length/content_filter/tool_calls/fallback + model 透傳）、`ModelHealthResponse.model_id` 為 str、`reset_quota` 持鎖、`_reassemble_final_json` 空 choices 防禦、MCP Hub 缺鍵條目跳過/拒絕、`get_secret` double-checked locking（結構性＋16 執行緒並行）、custom_models per-model-id 鎖 TOCTOU 串行化（update/delete/rename 雙鎖排序取得）、npm 下載量誠實化（`fetch_npm_downloads` None=未知／真 0 保留／hub 不偽造 downloads、排序退回 popularity；前端對應 `formatHubDownloads` 測試在 `mcp_version.test.ts`） |
| `test_blank_assistant_turns.py` | ADR-0231 決定 6：送給模型前拿掉空白的助理訊息（失敗那一輪存下的空回覆），前後兩則 user 併成一則；有工具呼叫或其他區塊的不算空白、原本相鄰的 user 不動、不改動輸入；四條送往各家的路都收到清過的前文，Claude、Gemini 轉換後沒有空白回覆 |
| `test_factory_live_keys.py` ⭐ | **ADR-0118（extends ADR-0099）供應商金鑰免重啟即時生效**：dispatcher `factory.py` gemini 分支改讀即時 `src.config.GEMINI_API_KEY`（非 from-import 快照）、claude 分支以 `with_options(api_key=…)` 每請求套即時金鑰（回副本、不污染啟動快照 client）；無即時金鑰時不以空值覆寫既有 client（monkeypatch 模擬 `apply_runtime_env` 執行期改鍵）；ADR-0247：換金鑰後沿用注入的 no-redirect http client |
| `test_embedding_service.py` ⭐ | **ADR-0118（extends ADR-0070）嵌入模型生命週期**：`embedding_service` 三動作嚴格分離——DOWNLOAD（repo id 解析、已快取/下載中防重、逐檔進度、additive 絕不 `force_download`、失敗轉 error 狀態）、SWITCH（`evaluate_switch` 偵測既有記憶＋換模型才要求確認）、APPLY（寫 `EMBEDDING_MODEL` 走 SSOT resolve＋重置向量單例免重啟）；ADR-0314：下載只抓用得到的檔（排除 ONNX、OpenVINO、TensorFlow、Rust、Flax；有 safetensors 時排除含分片的 `pytorch_model*.bin`；斷詞檔與模組資料夾裡的權重保留；e5 約 1.1GB）、大檔內按位元組回報進度（含伺服器不接受續傳時扣回；下載結束後晚到的回報不蓋掉結果；huggingface_hub 2.x 用真的 Xet 進度回報器驅動、`update_transfer` 不重複計算）、上次失敗的重試不看快取；全程 mock huggingface_hub 與記憶系統，不下真模型、不碰真 `data/` |

### 技能系統標準化 (Skill System — ADR-0066 / ADR-0067)

| 檔案 | 說明 |
|------|------|
| `test_skill_parser.py` ⭐ | `skill_parser` 純函式：`split_frontmatter`/`parse_frontmatter`(yaml)/`serialize_skill_md`/`map_to_contract`/`read_touka_field`（metadata 優先、top-level fallback）/`build_frontmatter` |
| `test_skill_service_dir.py` ⭐ | `SkillService` 目錄式載入：掃描 `config/skills/<id>/SKILL.md`、9-key 契約、`_derive_mcp_servers` 由 `.mcp.json` keys 推導（含 exists 檢查）；`sync_system_dispatcher()` 不放伺服器名單（ADR-0316）、內容沒變不重寫、讀 MCP 設定拋錯只記錄（ADR-0290） |
| `test_skill_progressive.py` ⭐ | Progressive Disclosure 三層：metadata 常駐 / body 觸發 / `get_skill_resource`/`list_skill_files` 按需（目錄逃逸防護） |
| `test_skill_dispatcher.py` ⭐ | `sync_skill_dispatcher()` 動態生成 `system-skill-dispatcher`（列非系統 skill 的 name+description），update/delete 後 re-sync；內容沒變不重寫（只差 CRLF 也算沒變）、舊檔讀不到（不是 UTF-8、權限錯誤）照寫；`ToukaProxy/src` 沒有模組在載入時直接呼叫兩個 sync，建立服務與重新載入技能也不寫調度員檔（ADR-0290） |
| `test_activate_skill.py` ⭐ | `activate_skill` 工具（仿 `connect_mcp_server`）：RBAC `can_use_skill` 檢查、寫 `session.active_skills`、當輪回說明（ADR-0389） |
| `test_skill_layer_autotrigger.py` ⭐ | `SkillLayer` Pull auto-trigger：skill_ids = `header ∪ session.active_skills`，常駐注入 dispatcher（修正 pulse 場景無 header 不注入問題） |
| `test_skill_layer_mcp.py` ⭐ | `SkillLayer` 只從已授權 skill 收集 `required_tools`/`mcp_servers` |
| `test_skill_layer_rbac.py` ⭐ | `SkillLayer` RBAC 過濾：dispatcher 常駐（免 RBAC）、非授權 skill 不注入（dispatcher 常駐新語義斷言） |
| `test_deep_research.py` ⭐ | ADR-0087 Deep Research：`deep_research` 旗標啟用時 `SkillLayer` 強制注入 deep-research-coordinator（bypass RBAC、不授予工具）、旗標關閉不注入、請求 schema 與 PipelineContext 預設 False |
| `test_tool_layer_skill_mcp.py` ⭐ | `ToolLayer` 偵測 `system-skill-dispatcher` active → 注入 `ACTIVATE_SKILL_SCHEMA` |
| `test_session_active_skills_persist.py` ⭐ | `session.active_skills` 跨輪持久化（`upsert_session` 寫入與讀回） |
| `test_skill_export_import.py` ⭐ | `package_skill`（`.skill` ZIP，`<id>/` 前綴）+ `install_skill_from_url`（`ALLOWED_SKILL_DOMAINS` SSRF + `follow_redirects=False` + `.bak` 原子覆寫 + finally 回滾；包裡自帶的來源記錄會拿掉、匯出再匯入裝得起來、資料與設定在兩個掛載也裝得起來） |
| `test_resource_manager_archive.py` ⭐ | `resource_manager` archive 能力：`create_archive`/`extract_archive`/`iter_files`，path traversal（resolve+parents）+ zip bomb 防護（entry 2000 / 解壓 50MiB / 下載 20MiB）；ADR-0270 R01～R05：`rewrite_archive` 照原順序拿掉／換掉成員並保留中繼資料、`copy_file_metadata`、`fsync_file`／`fsync_dir`、`read_file_prefix`、`make_writable`，寫入類方法拒絕受保護路徑 |
| `test_skill_header_integration.py` ⭐ | `x-touka-skills` header 與 `session.active_skills` 合併注入整合 |
| `test_skill_catalog_service.py` / `test_skill_catalog_install.py` / `test_skill_catalog_seed_integrity.py` ⭐ | **ADR-0074** 真技能策展安裝：`get_catalog()` 把範本和這台的合併（範本優先、只在這台才有的留著、範本讀不懂時不給、不寫檔）、`install_skill_from_catalog`（逐檔釘 commit raw 抓取＋路徑穿越拒＋超量拒＋非釘版 commit 拒＋授權不在名單拒＋來源往上走拒＋下載失敗有錯誤碼＋被擋下時紀錄說得出原因＋同時裝兩次＋happy 落地含 scripts＋`.bak` 共用上線＋記下每個檔的 sha256、重裝換新、失敗時舊檔與舊記錄都在）、`.example` 每筆真 skill 釘版/開源授權誠信 ＋ `test_curate_skill_catalog.py`（dev-time 策展工具純函式：raw URL／license 偵測／files 過濾） |
| `test_dispatch_hooks.py` ⭐ | **ADR-0067／0201** `dispatch_hooks.json` 自動召喚：`_load_dispatch_hooks`（fail-closed）、`_build_child_env` 安全核心（全域 master 不進 child env values、密鑰全擋、`mission_token` 注入、`DISPATCH_URL` 為完整 `/mcp`）、`_invoke_external_ai`（Popen 位置參、`shell≠True`、executor 白名單與錯誤降級）、initialize auto_invoke 整合與外部 session 授權邊界 |
| `test_dispatch_supervisor.py` ⭐ | **ADR-0082**：子程序環境與 PYTHONPATH（PROXY_ROOT／Memory 優先；ADR-0262 起由 `utils/child_env.child_python_env()` 組，斷言不變）、DISPATCH_TOKEN 生成持久化、fresh child resource proxy（子程序讀寫範圍檢查；Claude 桌面版把 Python 檔案導到套件私有區時，只多允許標準函式庫實際所在、同名的安裝資料夾；反向案例證明 Python 資料夾旁邊的路徑仍算範圍外，沙盒假根的 `.env`、`data/` 仍被擋，venv 放在 repo 外時 repo 根也在保護清單）、看門狗退避重生；`stop()` 先 graceful 群組訊號，群組未靜默／探測失敗／非零結束／逾時一律強制終止並標 failed，已結束或看門狗已偵測退出不得標成 stopped；硬殺行程樹與 Windows 的強制殺群組在執行緒裡跑、不卡事件迴圈（ADR-0254 H2，假的 terminate 卡在只有事件迴圈能開的閘上）。 |

### 創建引擎 (Creation Engine — ADR-0069)

| 檔案 | 說明 |
|------|------|
| `test_creation_engine.py` ⭐ | 引擎脊椎：`creation_engine.create(kind, spec)` VALIDATE→COMMIT、skill/mcp 兩 `CreationKind` 委派、**CREATE 不覆寫既有 id**（id 衝突於 VALIDATE 擋下）；SMOKE 啟動環境＝白名單底＋spec env（ADR-0254） |
| `test_creation_isolation_grant_security.py` | grant 只取一次且 SMOKE／EVAL 共用、同意不可重播、模型與 spec 不能決定來源、試跑與正式 profile 一致、EOF close、HTTP none 不啟動（含只登記後的 EVAL）、scaffold 本機層級與 APPDATA 對映、clean env 不解析哨兵；直接呼叫引擎缺少 context 時，SMOKE／EVAL 都不啟動、不重新取得層級。 |
| `test_creation_eval.py` ⭐ | Phase B EVAL：唯讀評測任務生成、`eval_formatter` 序列化 round-trip、`EvalRunner` 持久化；Phase D `set_judge`（假 judge→0.9，介面含建立者 `identity`，ADR-0244）計分與**預設關**（NoopJudge / 未注入 judge 不計分） |
| `test_creation_scaffold.py` ⭐ | Phase C SCAFFOLD：`validate_scaffold_spec`/`generate_fastmcp_source`/`McpScaffolder`；識別字校驗、`repr()` 轉義、型別白名單、`ast.parse()` 兜底、名稱 slug 防穿越、不覆寫既有 |
| `test_creation_api.py` ⭐ | Phase D 薄門面：skill/mcp/scaffold 委派、注入命令→`committed=False`（不 raise）、scaffold→engine 全流水線 |
| `test_creation_tools.py` ⭐ | Phase D agent 工具：不是 Owner 的靈魂被拒絕（facade 未被 await）、主人全是管理員的 Owner 靈魂→委派回 `✅`、`identity=None` 拒絕 |
| `test_model_judge.py` ⭐ | Phase D `ModelJudge`（注入假的 Completer，ADR-0244）：float 解析、clamp[0,1]、例外與 `complete_once` 非成功→0.0 fail-safe、只呼叫一次（purpose `judge`、16 tokens）、main 注入 `complete_once`；啟用卻沒設評分模型時不啟用（ADR-0241） |
| `test_guard_creation_sovereignty.py` ⭐ | Phase D Guard #29：缺 `_require_creation_role` 路由→違規、非 creation 模組呼叫 `register_server`→違規、`api.py` import fastapi→違規、乾淨案例＋allowlist 無違規 |
| `test_guard_permissions_registry.py` ⭐ | Guard #32（ADR-0088）：抽 `tool_registry` 鍵為權威工具名集、permissions.json/.example 各角色與全域地板的工具名／MCP 形狀驗證、角色 deny-all 合法、現況 repo 全綠；ADR-0350：記憶的 forget、manage_dups、update 設成 read_only 時擋下，safe、dangerous 放行；整個記憶工具寫成 read_only 也擋 |
| `test_memory_retire_auto_allowed.py` | ADR-0350、ADR-0401：`.example` 裡記憶的 forget、manage_dups、update 在 Auto（有人、沒人）、Manual、YOLO 下的結果，看不懂的動作仍送審；兩個設定檔的這三個動作都是 safe、不是 read_only（`auth_policies.json` 只讀這幾個分類）；使用者自己的設定檔沒列 update 時照他的 save 與 manage_dups 裡較嚴的、最鬆到 safe，自己寫了就照他的 |
| `test_research_tavily.py` ⭐ | Tavily 搜尋調校（ADR-0090）：env（`TAVILY_SEARCH_DEPTH`/`MAX_RESULTS`/`INCLUDE_ANSWER`）驅動傳參、per-call kwargs 覆寫、falsy（0/""）退回 env 預設、`answer` 置頂、僅 answer 不誤報無結果 |
| `test_research_providers.py` ⭐ | 搜尋備援鏈（ADR-0091）：auto 降級 Tavily→SearXNG→DuckDuckGo、顯式來源、SearXNG answers 字串/物件形狀、DDG 巢狀＋畸形 RelatedTopics 守衛、降級 emit `tool_retry`、未知來源錯誤、Tavily 短路不打 httpx、顯式來源沒設定與沒有回應（含連不上）分開說、全部沒有回應時回失敗 |
| `test_research_google.py` ⭐ | ；ADR-0250 C5：沒有模型時（`None`、沒帶、空字串）`source="google"` 回結構化 `validation_error`（`param=model`），`source="auto"` 不當掉；Google 原生分支硬化（ADR-0091 收尾）：非 gemini 拒絕/缺金鑰不打網路、只用呼叫者的模型 POST 一次不重試（ADR-0241）、429/403/其他狀態/連線例外/空回應可診斷失敗訊息 |
| `test_config_examples.py` ⭐ | 設定範本防線（ADR-0095，Guard #34）：所有 `*.json.example` 合法 JSON、有模型者通過 `model_validate`、不得帶模型未定義的過時鍵（meta 除外）、`server_config.json.example` 的 MCP 種子指向真實檔案/模組、**`ToukaProxy/.env.example` 的 env 鍵 ∈ `Settings`**、**errors.json.example 結構＋生成鏡像對齊**；ADR-0314：根目錄與 `ToukaProxy/` 的 `.env.example` 都寫明 `EMBEDDING_MODEL=intfloat/multilingual-e5-base`；ADR-0206 另釘死 MCP OAuth 5001–5016 ID/status 合約，避免 fresh checkout 缺碼。 |
| `test_root_env_example_provider_keys.py` | （ADR-0243）：根 `.env.example` 列出六把廠商金鑰且值為空；涵蓋 `guard_provider_parity.backend_required_key_names()` 的全部金鑰名（後端新增廠商時防漂移） |
| `test_config_env_root_example_keys.py` | （ADR-0243）：`GET /config/env` 以根 `.env.example` 為欄位定義，列出六把廠商金鑰；合成 `.env` 已設定的回遮罩、未設定的回空字串（沙盒，不讀真 `.env`） |
| `test_config_live_validation.py` ⭐ | live 設定檔**啟動**健檢（ADR-0096，補 Guard #34 守不到的 gitignore 真檔）：合法＋符合 schema 通過、壞 JSON fail-fast 並點名該檔（`read_json` 會靜默吞、此處直接 `json.loads` 能抓）、有模型者型別錯 fail-fast、缺檔略過、不存在目錄回空、extra 鍵容忍（容模型演進）；修復提示照同資料夾有沒有 `.example` 說刪掉會不會重建，`hooks.json` 的範本是關閉的（所有 hook 都不執行），沒有範本的檔說刪掉就少了那份設定（ADR-0292） |

### P8-B 供應鏈與 image binding

| 檔案 | 說明 |
|------|------|
| `test_cve_2026_75604_nextjs_security.py` ⭐ | P11-NEXT：現行oracle要求manifest／lock root／resolved Next exact `16.4.6`（沿已接受修補版同步，原`CVE-2026-75604`覆蓋保留）；`eslint-config-next`與`@next/eslint-plugin-next`同版防split-brain；`GHSA-2xp9-vwfh-vxw4`要求root無Sharp override、Next上游range exact `^0.35.5`且resolved Sharp在`>=0.35.4,<0.36.0`。 |
| `test_p8b_supply_chain_gate.py` ⭐ | ADR-0210 RED 1＋live audit remediation＋Node 24 LTS／P11-NEXT修訂：canonical六鍵policy／實際六bundled rows與forged parent／惡意child／壞shape拒絕、fixed telemetry，Debian與獨立npm11.19.1完整SRI、Chat兩OpenSSL套件only-upgrade與actual版本floor、兩fresh network-none replay契約；committed npm policy（含audit/fund/update notifier停用）、Chat exact engines/packageManager/devEngines、Next framework family與ESLint preset/plugin exact `16.4.6`、上游Sharp range與root override退場、IDE build-toolchain exact pin與Node 20 extension-host API floor、五個advisory package的exact safe version、official-registry＋SHA-512 lock（Chat 與 IDE）、npm 11 `inBundle` parent-integrity binding、兩個 `package.json` 都沒有 lifecycle hook 且 `install:controlled` 只是 `npm ci --ignore-scripts`（ADR-0282）、禁止build-time Google Font、Chat dev/builder/runtime explicit lifecycle（只有`node-pty`單套件rebuild）＋Next telemetry／`serve` update check停用＋local serve、Proxy pinned uv/Node/Python child、全部Node child單一digest、兩production images candidate-manifest label、repo-owned offline gate，以及`.dockerignore`排除host artifacts／`data/`／secrets。 |
| `test_guard_all_frontend_runtime.py` ⭐ | ；Q38新增Guard17/34原生pytest argv；ADR-0210／0222 local-runner：`guard_all.py` 在任何守衛前以`package.json` exact engines驗證ambient Node/npm，版本正確後再驗`os.userInfo()` user-profile capability；drift／無profile均只回報一次並fail-fast。另鎖定44道總數及#22 Python／#23 Chat＋IDE Node aggregate的唯一接線，不得退回單一Chat runtime audit。 |

### 資料結構與序列化

| 檔案 | 說明 |
|------|------|
| `test_tree_history_serialization.py` | `TreeHistory.model_dump()` 可被 `json.dumps()` 正確序列化，無 `TypeError` |

### IDE 整合

| 檔案 | 說明 |
|------|------|
| `test_ide_handler.py` | **M4**：modern固定版本連線、每次token及失敗關閉；沒有人類核准時 `meta=None`。 |
| `test_ide_human_approval_security.py` ⭐ | **IDE「由人核准」標記**（ADR-0246 U2c-7）：與 IDE Vitest 共用的字面向量（HMAC-SHA256、金鑰＝IDE session bearer）；換金鑰、工具或參數就對不上、鍵順序不影響；`call_ide_tool` 只在 `human_approved=True` 時把標記放進 `_meta`；`ProtocolManager` 的 ToukaUI 分支傳遞 `human_approved`；ToolExecutor 只有人類卡片核准才設 True，被拒不呼叫，YOLO 放行、Auto 審查員放行與模型自帶的同名欄位都是 False |
| `test_floor_executor_wiring_security.py` ⭐ | **底線與 executor 接線**（ADR-0246，R-2c 修正，假審查員、不打 API）：`tool_risk` 少了 `agent_control` 或 `action_param` 改名，Auto 下 `switch_brain` 仍只有人能核准（無人在場拒絕、審查員沒被呼叫）；`effective_shell` 依平台判斷（非 Windows 一律 bash、Windows 不認得的 env 標 unsupported），告訴審查員的 shell 和 `_execute_core` 共用同一個判斷；審批卡截斷判斷（一般參數 200 字、`command` 8 KB 邊界），卡上有參數被截斷時 IDE 不拿到「由人核准」標記 |
| `test_ide_discovery.py` | **M4**：loopback現代discovery身分／token與版本驗證；資料夾與檔案設成明確的權限，Linux CI 上走 ADR-0294 的真實檢查。 |
| `test_ide_discovery_security.py` ⭐ | **IDE 連線資訊檔的信任判斷**（ADR-0294）：資料夾與檔案要是自己的、別人不能寫、不是連結（純函式）；流程測試替換目前使用者與 stat 結果，兩層資料夾任一是連結、別人的或別人能寫就整個略過，進不去的資料夾略過而不是失敗，檔案是別人的、別人能寫或經連結開到就略過，正常的照常發現；Windows 不查擁有者 |
| `ToukaIDE/src/__tests__/*.test.ts` ⭐ | ADR-0202／0219／0246／0250（ADR-0250 加 `inlineCompletion.test.ts` 4 個：沒設或空字串的模型不發請求、有設照送、`package.json` 預設空字串並說明留空不啟用；ADR-0254 H11 再加 1 個：請求不帶取樣參數）：modern SDK conformance、Bearer、Host／Origin／exact route 守衛、multi-client 與取消隔離、workspace jail、server lifecycle 與 Webview 純文字邊界；U2c-7：只剩 Manual／YOLO、黑名單直接拒絕、IDE 不放寬總表、「由人核准」標記驗證（只用一次、綁住這次呼叫、偽造與別的 session 金鑰無效）、真 ToukaMcpServer 上沒有合法標記照常跳視窗、沒 bearer／非本機 Host 被擋、核准的指令只跑一次。`mcpServerBodyParsing.test.ts`（GHSA-27r3-jxmh-p828）：真 ToukaMcpServer 的 JSON 解析把 gzip、deflate、br 請求內容在任何路由前回 415、不呼叫任何 zlib 解壓函式；公告描述的「gzip 後面多帶位元組」請求在解壓前被擋、之後伺服器照常服務（不重現當機）；未壓縮與 `identity` 照常解析。`mcpServerErrorResponse.test.ts`：真 ToukaMcpServer 的 400、413、415 與驗完權杖後路由丟錯的 500、503 都回固定 JSON、不含 stack 與檔案路徑，狀態碼照 Express 的順序取，5xx 寫日誌、4xx 不寫，格式正確但沒帶權杖照舊回 401。ADR-0294 PR B：`workspacePathSecurity.test.ts`（懸空連結在最後一段或路上都拒絕，連到工作區裡的資料夾照常）、`noFollowFile.test.ts`（讀寫遇到連結、懸空連結、資料夾與裝置拒絕，FIFO 不卡住，Linux 中間資料夾是連結時不讀寫也不清空）、`diffManagerSecurity.test.ts`（暫存檔在私人資料夾、用完或出錯都刪掉，原檔是連結或 FIFO 時不讀，接受時重新檢查）、`fileHandlersWrite.test.ts`（`read_file`、直接寫與差異預覽都經不跟隨讀寫與重新檢查）、`discoveryFile.test.ts`（上層暫存資料夾與兩層資料夾的判斷；POSIX 實檔驗 0600／0700、收緊、連結、EEXIST 再試一次）；建檔權限、檔案連結、裝置與 FIFO 只在 POSIX 跑（Linux CI）。 |

---

## 二、整合測試 (`tests/integration/`)

### 認證與身分

| 檔案 | 說明 |
|------|------|
| `test_auth_middleware.py` | JWT 中介層：合法/過期/偽造 token 回應碼 |
| `test_auth_routers.py` | `/auth/login`、`/auth/register`、`/auth/refresh`、`/auth/logout` 端到端流程 |
| `test_auth_heartbeat.py` | Heartbeat 認證：service token 驗證、擁有者 refresh 效期聯動（含合併原 test_heartbeat_auth.py）；ADR-0250 A3 起 setup 讓靈魂有主要模型（沒有會回 409），斷言不變 |
| `test_proxy_auth_flow.py` | Proxy 認證完整流程：帶卡放行、LDH 自動發卡、外部無卡 401（ADR-0245：沒登入不能聊天） |
| `test_identity_router.py` | `IdentityRouter`：assume Agent、管理員代理保留 admin 角色 |
| `test_identity_isolation.py` | 使用者僅能 assume 自己 `owned_agents` 中的 Agent |
| `test_identity_graceful_reissue.py` | LDH 收斂（ADR-0131／禁令 60）：本地帶失效 token → 401 且不發降級卡；完全無卡 → LDH 照舊發卡；外部壞卡 → 401（行為翻轉：舊「本地壞卡重發卡」退場）|
| `test_session_owner_attribution.py` | ADR-0132 session 明確人類歸屬：owner_user_id 遷移冪等／INSERT-only 記錄／UPDATE 永不改（不 claim）／`_persist_assistant_turn` human 不污染 agent_id（回歸鎖）／`_can_access_session` 聯集矩陣（owner 通道＋legacy 逐位不變）／`_is_registered_agent` fail-closed／normal 標裸模型 id 放行＋指派真 agent 仍 403／list-get 出口消毒／backfill 腳本 dry-run 不寫＋apply 只填 NULL 冪等 |
| `test_soul_identity_handshake.py` | 本地環境無 `X-Agent-ID` 時自動升級為 DebugAgent 並存取靈魂 |
| `test_agent_isolation.py` | Agent 資源物理隔離：Alice 無法讀取 Bob 的 soul/custom 目錄 |
| `test_admin_rbac.py` | 管理員 RBAC：`/v1/admin/users` 角色保護、非 admin 拒絕 |
| `test_authz_dependency_precedence.py` ⭐ | **ADR-0239**：`Depends` 閘在錯誤 body 下仍先回 403、函式內呼叫的閘回 422，合法 body 時回 403；reset 排除 Debugger；skills 安裝端點僅管理員放行（ADR-0377；安裝服務以 mock 取代）。 |
| `test_souls_rbac.py` | 靈魂端點 RBAC：admin 看全部、使用者只看擁有的靈魂、代理身分看到空清單 |

### 系統功能

| 檔案 | 說明 |
|------|------|
| `test_api_schema_sync.py` | 後端 Pydantic 模型與物理 `openapi.json` 強一致性（Contract as Code）；ADR-0250 B1 起合併函式從 `openapi_merge` 匯入，不再匯入會開沙盒的 `update_openapi` |
| `test_toukaide_marketplace_vsce_parity.py` ⭐ | **ADR-0218（1 opt-in case）**：只有fresh exact-host gate明示`TOUKA_NODE_24_EXECUTABLE`時，才以Node 24.22.3＋repo-local vsce 4.1.1 package pytest暫存區synthetic projection；raw inventory須與release authority exact 10-member SSOT同集合且同數量。預設skip，不執行產品bundle／candidate／網路。 |
| `test_bootstrap.py` | 系統引導流程：缺失 `.env`/`.json` 時從 `.example` 自動復原；ADR-0209 驗證來源／目標可分離且既有 runtime 設定不覆寫；只有 `ToukaProxy/.env` 時根目錄不多出一份。 |
| `test_env_bootstrap.py` | 環境變數引導：`MEMORY_APP_DATA_DIR` 動態覆蓋、Pydantic Settings 中心化 |
| `test_imports_integrity.py` | 跨模組匯入完整性：所有進入點可正確匯入，無循環或缺失 |
| `test_static_analysis.py` | **靜態分析整合**：Ruff與SSOT負向案例使用pytest tmp_path，保留時間／路徑／PaC／環境違規及合法來源斷言；子程序使用當前Python。 |
| `test_server_lifecycle.py` | 伺服器優雅啟動/關閉：無 RuntimeError、AnyIO 資源正確釋放 |
| `test_system_resilience.py` | 系統韌性：記憶系統損毀時降級模式啟動、提示詞注入生存警告 |
| `test_degraded_features.py` | 降級功能驗證：`system_degraded` 旗標觸發 DEGRADED 標籤與提示詞注入 |
| `test_facts_schema_startup.py` ⭐ | （ADR-0256 段 2；ADR-0263 起版本與壞步驟跟著目前版本，個數不變；記憶資料根指向 `tmp_path`，向量庫是替身）：Proxy 啟動時在任何背景工作之前升級一次；啟動升級失敗時查詢照常、存記憶被擋；每種失敗在升級成功前都出對應的警告提示，目前版沒有提示；建不出事實庫時出「讀不到」；啟動開事實庫不經 `MemoryManager`；讀不到時查詢回結構化錯誤；啟動後才壞掉時提示出現、`/v1/memory/list` 不會回成空的；換嵌入模型後提示跟著目前的共用實例；檔頭完好但資料頁壞掉時提示一直在，直到讀取成功一次 |
| `test_mcp_dispatch_tools.py` | 外部 AI 以 DispatchAgent MCP 連線並透過 `mission_tools` 進行看板生命週期聯調測試 (TDD) |
| `test_dispatch_mcp_transport.py` | 真 socket modern discover／tools、request-scoped progress SSE 與 peer-close；退役 GET /sse 及 POST /sse/messages/ 均 404。 |
| `test_dispatch_supervisor_lifespan.py` ⭐ | **ADR-0082**：DISPATCH_AUTOSPAWN 預設關閉／明示啟動、stats wiring，以及 protocol cleanup 失敗後仍繼續停止 dispatch。 |
| `test_dispatch_bidirectional.py` ⭐ | ADR-0051 雙向回呼通道整合測試：非 localhost 來源拒 403、未注冊 token 拒 401、完整 roundtrip（注冊→callback POST→Event 解除阻擋） |
| `test_creation_route.py` ⭐ | ADR-0069 創建路由（TestClient）：無身分→401、錯角色（包括靈魂的 Owner，ADR-0377）→403、管理員 skill/mcp/scaffold→200 committed、驗證失敗→200+errors（非 500）、多餘欄位→422（`extra=forbid`）；`_require_creation_role` 純函式 gate 單測；`eval_scoring` 時評分拿到發起建立的身分（skill／mcp／scaffold 各 1，ADR-0244） |
| `test_creation_smoke.py` | **M4**：sandbox creation stub支援modern discover及功能驗證。 |
| `test_creation_scaffold_smoke.py` ⭐ | ADR-0069／0199：scaffold 生成 SDK v2 `MCPServer` stub，auto／legacy 皆真啟動並通過 SMOKE 握手（scaffold→create 端到端） |

### 心跳與背景任務

| 檔案 | 說明 |
|------|------|
| `test_heartbeat_api.py` | ToukaHeartbeat API 端到端：`/v1/schedules` CRUD、Bearer Token 守衛（C9 fix） |
| `test_heartbeat_task.py` | `/v1/heartbeat/awaken` 背景任務觸發：正確身分錨定；ADR-0250 A3 起 setup 讓靈魂有主要模型，斷言不變 |
| `test_background_pulse.py` | `_execute_single_pulse` 單次脈衝執行：ReAct 輸出 mock、autonomy 攔截；ADR-0250 A3 起 setup 讓靈魂有主要模型（沒有可用模型的脈衝會直接結束），斷言不變 |
| `test_heartbeat_sliding_window.py` | PostHeartbeat hook 行為：子對話完全跳過、hook 失敗隔離不影響心跳結果 |
| `test_heartbeat_token_consistency.py` | Heartbeat 共用憑證經真的入口與對外邊界（合成 token）；三個全新子行程各自匯入 Proxy 與 Heartbeat，確認讀到持久化的輪替、不靠指派常數。子行程逾時是 300 秒卡死保護（一個子行程約 20 秒，機器忙時會超過原本的 30 秒），結果只看 exit code 與通過標記；手動觸發帶 `trigger=manual`（ADR-0322 PR 3） |
| `test_interrupted_runs.py` ⭐ | ADR-0078 P5c：in-flight 標記 set/clear、啟動掃描偵測＋清 stale、結果存服務（當機復原可見化）；每次心跳一個鍵，並行兩次互不清掉、舊形狀照樣掃得到、舊形狀上再標記先換成空的（ADR-0364） |

### 模型與資料

| 檔案 | 說明 |
|------|------|
| `test_soul_restoration.py` | ID 歸一化：`ToukaSoul` 前綴剝離、配置動態合併、Pruning 豁免保護 |
| `test_agent_brain_not_set.py` | （ADR-0241；ADR-0250 A1 改寫）：沒設主要模型回 409 `AGENT_BRAIN_NOT_SET`、body 形狀、不呼叫任何模型；人類（admin＋步升密碼）在靈魂頁存檔帶清單裡的 `base_model` 後恢復；人類改了值主要模型跟著換（原本斷言不變）；顯示字串當 `base_model` 送回改成 404、設定不寫（原本 200、不寫主要模型）；啟用中的大寫自訂連線模型可以存成主要模型（原本不寫入）。模型名先種進沙盒模型清單 |
| `test_group_chat.py` | 群聊模型 API 可見性、`@alias` 解析、分發流驗證 |
| `test_model_prompt_ssot.py` | `SoulService` 系統提示詞包含核心主權標籤且結構一致 |
| `test_agent_deletion.py` | 刪除模型時同步觸發 `AgentService.delete_agent_registration()` |
| `test_vault_search.py` | `vault_tools` grep/find 協作：身分主權隔離下的跨目錄搜尋 |
| `test_editor_ssot.py` | Editor API：路徑穿越防護、`Path.is_relative_to()` 邊界驗證 |

### 並發與生命週期

| 檔案 | 說明 |
|------|------|
| `test_concurrency_isolation.py` | 高並發下不同 Agent 的 Identity Context 不互竄（TOCTOU 防護） |
| `test_lifecycle_atomicity.py` | 執行生命週期原子性：任務啟動後 Token 中途過期不中斷任務 |
| `test_autonomy_survival.py` | Agent 自主存活：30 天寬限期內 System 角色資源存取正常 |
| `test_router_smoke.py` | 全 Router HTTP smoke：所有 GET 端點回應不得為 500 |
| `test_upsert_concurrency.py` ⭐ | ADR-0078 P5d：`upsert_session` 併發鎖——兩路併發設不同欄位皆存活（未修前 stale-read 丟欄位） |
| `test_task_utils.py` ⭐ | ADR-0078 P5d：`spawn_logged` fire-and-forget 例外被記錄、成功不報、回傳 Task |
| `test_terminate_process_tree.py` ⭐ | ADR-0078 P5d：行程群組連坐殺（POSIX killpg／Windows taskkill／taskkill 非零回退 kill／無 pid 回退／已結束吞例外） |
| `test_lifespan_bootstrap_wiring.py` | `main.py` lifespan 的啟動接線：bootstrap 開啟時壞的 live 設定中止啟動（ADR-0096）；MCP 名稱有改就在初始化前重載、技能與 MCP 接線缺口逐筆告警（ADR-0102）；兩個調度員檔在 MCP 名稱遷移與設定自癒之後才產生（ADR-0290） |
| `test_session_sandbox_no_residue.py` ⭐ | （ADR-0251）：子程序跑 pytest（`TMP`／`TEMP` 指到 `tmp_path`、乾淨環境、有逾時），`--collect-only`、在 repo 裡指定 `--basetemp` 被拒、探針開一個 Qdrant client 三種情況結束後都不留下 `touka_test_session_*`；探針 `sandbox_child_probe.py` 不符合 `test_*.py`，平常不收集 |

### 其他

| 檔案 | 說明 |
|------|------|
| `test_docker_deployment.py` | Dockerfile 物理完整性：`COPY` 範疇涵蓋所有本地匯入模組 |
| `test_react_integration.py` | ReAct 循環整合：tool call → tool result → 繼續生成 |
| `test_tool_loop_budget.py` | （ADR-0146）：工具輪預算取代 nudge 續圈——純文字回覆就結束回合；互動預設不限、無人在場一律有限（排程值＞全域保險絲＞保底 50）；額度用完不執行本輪工具、改走無工具收尾；每日配額只算無人在場的脈衝。ADR-0269 起 `test_interactive_multi_tool_rounds_unlimited_by_default`、`test_bounded_run_wraps_up_gracefully` 兩個測試的授權設定（patch 的 NameGrant）從只有 `vault_tools` 補成 `vault_tools`＋7 個檔案動詞（read、list、find、grep、write、edit、delete，常數 `_VAULT_TOOLS_WITH_SUCCESSORS`）；斷言不變，因為這兩個測試要驗的是預算與多輪行為：舊名 `vault_tools` 仍走 shim，只是新規則要求它的後繼動詞都在這一輪的清單上，否則回 `not_advertised` |
| `test_soul_identity_handshake.py` | 靈魂身分握手：本地環境自動升級 DebugAgent |
| `test_sse_auth_query.py` | SSE 認證與端點：驗證 EventSource token 降級驗證流程與連線完整性 |
| `test_heartbeat_retrigger.py` ⭐ | ADR-0078：UI 一鍵重新觸發（擁有者 202＋自清單清除／非擁有者 403／會話 404；強制 Auto）；R-2c：Debugger 與靈魂自己 403、別的靈魂的對話 403（連兩個靈魂都擁有也一樣）、人類擁有者與 admin 在自己的對話照常以 Auto 跑；重跑的開始時間在派發前讀出、不傳初始提示（ADR-0322 PR 3）；對話綁了別人的專案 403、那一筆留著，跑的那一輪也核對專案主人（ADR-0377） |
| `test_process_group_kill.py` ⭐ | ADR-0078 P5d：`terminate_process_tree` 真殺以新行程群組啟動的子進程（平台相依） |
| `test_isolation_linux.py` ⭐ | （完全沒有網路：每一種 socket 試開、TCP／UDP／別人的 unix socket 有網路時收得到而沒有網路時收不到、脫離群組的孫行程也一樣、別的行程已經開好的連線拿不走、經執行器跑時只有要求的那一條沒有網路；ADR-0396）（演化部署：還沒退出的試跑行程寫不進換過的技能資料夾；ADR-0275）（YOLO 有 `cd` 與 `\|` 的串接在真執行器裡整條跑完；ADR-0379）（Auto 的動態 shell：試用時的兩條指令在真執行器裡跑、隨機 300 條看得懂的指令和真的 bash 對照、bash 的內建指令與自帶變數和名單核對、經連結寫不出專案、降級後被拒；ADR-0375）（+4：只看不改的串接在真執行器裡 Auto、YOLO 都直接跑、YOLO 把結果餵給別的程式的串接照舊不跑、降級後被拒，網路設定不安全時照 `net` 跳過；ADR-0371）（+1：刪除靈魂前的清除經真執行器清空自己的 home／tmp，權限被拿掉的資料夾也清、連結不跟；ADR-0272，marker `isolation_linux`；Windows 上整個模組算一個跳過；`TOUKA_REQUIRE_LANDLOCK=1` 時 Landlock 不可用、或 Fast Open／MPTCP 沒關就失敗而不是跳過；沒設時跳過並寫出原因，例如「網路設定不安全（net_tcp_fastopen），landlock 層不可用，且沒設 TOUKA_REQUIRE_LANDLOCK」）：真核心——pin 自測、讀寫區與唯讀執行區的 shebang、符號連結與硬連結設定檔略過、必要路徑錯誤的失敗標記、spec 上限、pin fd 重開仍被拒、繼承的 fd 被關、封鎖埠（共用規則集與自建）、讀不到 `/proc/1` 與父行程的 environ、信號與抽象 socket、PDEATHSIG（spawn 端先結束時不執行）；封鎖埠也擋 bind；pin 搬到 fd 100 以上、shell 重用低號 fd 不受影響；Fast Open 開著時自測照樣通過、另外回報 `net`，層級 none、原因不落到 `fs_9p`，人核准的隔離降級仍讀不到受保護的路徑；自測 fixture 隨機名稱；monitor 與 runner 端到端；終端與驗證指令讀不到其他代理人、soul、`.env`，專案根換成符號連結就拒絕，pytest 以專案根為 rootdir、資料夾裡子專案的 `testpaths` 照常；專案授權（Touka 目錄、名稱大小寫、上層 `pytest.ini`）；演化建置、驗證與 rlimit。在 Docker 跑：用 `tests/docker/Dockerfile.isolation-test`（建在 proxy 映像上）的一次性容器，`--network none`、`--sysctl net.ipv4.tcp_fastopen=0`（沒加時層級是 `net_tcp_fastopen`，靠 landlock 層的案例在設了 `TOUKA_REQUIRE_LANDLOCK=1` 時全部失敗）、`--init`（直接 `docker run … pytest` 時 pytest 是 PID 1，本來就會收養孤兒行程，伺服器沒設 `PR_SET_CHILD_SUBREAPER` 的退化會被蓋掉，setsid 的兩個案例照樣通過；加 `--init` 時 pytest 的 pid 是 7）、唯讀掛工作資料夾，直接指定 `tests/integration/test_isolation_linux.py`（寫 `tests/` 會收集到映像沒裝依賴的模組而中斷）；突變腳本 `tests/docker/isolation_mutations.py`（清單 38 項；腳本自己是 PID 1、pytest 是它的子行程，所以 `server_subreaper_off` 有沒有 `--init` 都會紅）。第 2 輪修正整合後（`wt/iso-c2` `75a3306f`）：hardened 與開發版各 44 passed，突變 27 項全紅；全量 pytest 10201 passed／8 skipped／6 failed（6 個 E1）。第 2 輪補修正 FE：hardened 與開發版（加 sysctl、設 REQUIRE）各 46 passed，突變 32 項全紅；不加 sysctl、沒設 REQUIRE（模擬 GitHub contracts job 原生執行，不能代替真的 runner）29 passed／17 skipped、都寫了原因；不加 sysctl、設 REQUIRE 時 17 failed。C2-2 +66：狀態 fd 指令寫不進去、失敗代碼經狀態 fd 送到、每次啟動照實讀網路設定、可信直譯器是 root 擁有；`repair_chain` 經 `/proc/self/fd` 對 O_PATH fd chmod、不跟連結、不修別人擁有與多連結的檔；權限自癒（代理人資料夾被鎖後檔案動詞自動恢復、append 不多寫一份、soul、快照與記憶庫備份不修、`ST/proxy` 與 `custom` 根由定期檢查修回）；執行器伺服器（真 unix socket：隔離內連不上控制通道、setsid 出去的行程被收、`max_seconds` 與斷線殺掉遠端群組、共用規則集擋連線與 bind、ipc 被改權限 5 秒內修回、設定有錯保持存活、同一個 ipc 不起第二個）；終端、驗證指令、演化經真的執行器（in-process）跑；9p 掃描快取與 inode；compose 的 healthcheck；CI 主機要達到 landlock 層。整合 10（`afaf46d7`）：加 sysctl、設 REQUIRE 112 passed；不加 sysctl、不設 REQUIRE 0 failed／94 passed／18 skipped（都帶 `[skip:…]` 標籤，就是 GitHub isolation job 的 pass A）。第 3 輪 +6（+8、−2）：啟動器自己設 NoNewPrivs、`oom_score_adj` 500、umask 022；執行器的兩個私有資料夾執行中被開成 777 時 5 秒內收回、停機時被改則重啟時先收回再服務（原本「state／ipc 有群組位元判 `private_dir`」的兩案因此拿掉）、是連結或不是自己擁有時不碰並判 `private_dir`。R3a（`a53d493d`）：加 sysctl、設 REQUIRE 118 passed，再加 `--init` 118 passed；不加 sysctl、不設 REQUIRE 0 failed／100 passed／18 skipped。第 4 輪 +2：重啟時 state 或 ipc 是 000 也先改回 0700 再服務（777 那兩案照舊）；執行中 `ctl.sock` 被改成 666 時 5 秒內收回 0600。R4a：加 sysctl、設 REQUIRE 120 passed，再加 `--init` 120 passed；不加 sysctl、不設 REQUIRE 0 failed／102 passed／18 skipped。R4c（修好突變腳本的 basetemp 之後）：120 passed，清單 33 項全紅（hardened 加 `--init`，跑一次），第 3、4 輪受影響的項目重驗都紅。執行器的端到端：`docker compose -p touka-iso-<名稱> -f tests/docker/isolation.compose.yml up --abort-on-container-exit --exit-code-from iso-client`（檢查腳本 `executor_check.py` 11 項、`landlock_proxy_check.py` 2 項，網路都是 internal、不連外）；C2-3 起加上 MCP stdio 案例（Landlock／executor 各 10）：真判定與 SDK discover/list/call、檔案隔離、200 KiB 與超限單行、EOF 恰好通知 owner 一次、三種關閉路徑收掉同群組孫行程、40 MiB stderr（超過讀取端的緩衝）、失敗代碼與三次嘗試、目標的 PDEATHSIG；U3e-1（`:u3e` 映像）：加 sysctl、設 REQUIRE 145 passed，再加 `--init` 145 passed；不加 sysctl、不設 REQUIRE 0 failed／105 passed／40 skipped；突變 38 項全紅。ADR-0292：代理人的檔案動詞（不跟隨連結）在個人空間、子資料夾或檔案被鎖住時經 `ResourceManager` 權限自癒，讀、編輯、列出當次成功，寫入、刪除下一次成功，不記成白名單外 |

---

## 三、Proxy 層測試 (`tests/proxy/`)

| 檔案 | 說明 |
|------|------|
| `test_handler_integration.py` | Gemini/OpenAI handler 端到端：context mock、串流/非串流等價 |
| `test_handlers_sovereignty.py` | Handler 身分主權：`AgentIdentity` 在 context 缺失時的 fallback 解析 |
| `test_gemini_no_explicit_cache.py` | （ADR-0243）：一般、無痕、未帶旗標 × 初次、長迴圈、帶 `tool_config` 的輪次，payload 都不含 `cachedContent`、每輪都帶 `system_instruction`／`tools`，且沒有任何對 `cachedContents` 的連線 |
| `test_generation_failure_reason.py` ⭐ | 回覆失敗時交給畫面的原因（路線圖第 8 項）：走進度事件、結束事件欄位不動；廠商原文只有人類 admin 的事件帶；四個非 200 的地方都取得到原文；消毒與限長；非 UI 路徑的文字不變。 |
| `test_sovereign_identity_chain.py` | 身分提升與路徑隔離：低權限 Caller 呼叫 Actor（Owner）時工具環境自動提升至 Owner 路徑 |
| `test_token_resilience.py` | Token 韌性：脈衝執行期間 Token 過期不影響任務完成（Lifecycle Atomicity）；過期卡再請求 → 401 不降級（ADR-0131 翻轉）|
| `test_failure_visibility.py` ⭐ | ADR-0078 P5b 失效可見化：工具例外帶真錯誤、OpenAI 網路錯誤可見、Claude/OpenAI/Gemini 三家 degraded 注入 |
| `test_interrupted_runs_stats.py` ⭐ | ADR-0078 P5c：`/stats` 折入 `interrupted_runs`（當機復原可見化）；網頁那一輪（`kind: "turn"`，ADR-0364）只給請求者本人看 |
| `test_subagent_stats.py` | ADR-0342 PR B：`/v1/stats` 的 `subagents`（一般、無痕、沒有或讀不懂的不列），沒有用量權限的人拿不到 |
| `test_daily_quota.py` | P3/P4：`/stats` 折入 `daily_quota` 與 `background_activity` |
| `test_stats_scope_security.py` | `/stats` 依身分過濾：背景紀錄與 token 用量只列看得到的靈魂，用量紀錄與派工伺服器 pid 只給 admin（2026-10-28、10-29） |
| `test_model_lifecycle_alerts.py` | （ADR-0310）：`GET /v1/models/lifecycle-alerts` 的範圍：靈魂比照 `/stats`、審查員與摘要員只給人類 admin、沒登入 401、自訂連線不提醒、不被 `/{model_id}` 吃掉、啟動與開畫面才查 |
| `test_stats_cache_and_pricing.py` | （ADR-0311）：`/v1/stats` 的快取命中率範圍和用量相同、沒有具體價格的模型範圍和下架提醒相同、覆蓋檔的標示、價目表讀不到不影響其他欄位。 |
| `characterization/` ⭐ | 特徵化 golden-SSE 套件（ADR-0156 E0；`harness.py`＋`test_golden_openai.py`、`test_golden_claude.py`、`test_golden_gemini.py`＋`goldens/`（ADR-0248 起相容 Chat 與 Gemini 每個情境跑 1 個 chunk、語意多 chunk、位元組切割三種模式，對同一份 golden）；model-p1a 補 `upstream_error`／`truncated`／`refusal` 各 3 家、`test_harness_ci_strict.py`：`CI` 為真時缺 golden 失敗，ADR-0242）：對**抽取前舊 handler** 錄製 SSE chunk 序列、重構全程**逐位元**斷言——共通 8 情境×3 家＋方言專屬（gemini 503 retry/長迴圈不帶 `cachedContent`（golden 檔名沿用 `recache_mid_loop`，ADR-0243）/誠實矯正輪；claude thinking_split/native egress）＋`gemini__thought_parts_split`（ADR-0157 K3 新行為＝對新碼錄製）。正規化＝假時鐘（上游 +7s/工具 +5s）＋固定 request_id（K5）；golden 生命週期＝缺檔錄製+skip、**刻意**行為變化＝刪 golden 重錄（diff 進 code review）；golden I/O 兩站＝registry 註冊的 `IO_PRISON_VIOLATION` noqa；model-p1b 刻意重錄 14 份（只有 `token_usage` 的 total／cost 改為整次加總含快取，ADR-0244）；3b-U5a 刻意重錄 6 份 `{claude,openai,gemini}__{truncated,refusal}`（終端 finish_reason 照實回報、拒答／安全過濾多一則提示，ADR-0248）；T3 刻意重錄 3 份 `{claude,openai,gemini}__memory_warning`（提醒文字改成「這一輪沒有成功用 `memory_tools` 存下記憶」，ADR-0281）；ADR-0322 PR 2b 刻意重錄 26 份（系統說明從文字片段變成 `turn_notice` 事件，其他片段不變）＋`test_golden_notices.py`：所有黃金檔的文字裡沒有舊日誌行、沒有 `log` 事件、各情境有對應的小提示 |
| `upstream/` ⭐ | （ADR-0242；ADR-0244；ADR-0247；ADR-0248；ADR-0261）：上游請求契約。`test_long_horizon_prompt_invariants.py`（長期組裝不變式，真 SoulLayer＋沙盒家對話／前情摘要＋真查記憶結果＋continuity，Claude／OpenAI 相容／Gemini 三種送出格式；判定式自測；OpenAI 相容的人格順序與「每則訊息只送該格式允許的鍵」兩格原本是 `xfail(strict=True)`，ADR-0260 修正後已轉成一般測試）。`harness.py` 的 `RecordingAdapter` 只換 `send_round`、送出當下深拷貝請求（不 patch httpx）；`test_harness.py`（L 可替換性、快照不被後續輪改動、三家與 Responses 正規化）、`test_upstream_claude.py`（模型名與 max_tokens（3a 起不改寫別名、照請求值否則規則表預設）、白名單、D-3、斷點輪替（3a 起新對話首個工具輪也標；原生入口呼叫端放在非最後一塊或 tool_result 內層的斷點也一併清掉）與每輪不超過 4 個斷點、矯正／收尾、KF-10 已修正（多則 system 依序合併，ADR-0247））、`test_upstream_openai.py`（KF-8、KF-9 已修正（ADR-0248）、401 提示、逐輪）、`test_upstream_gemini.py`（KF-7a 與 KF-9 已修正（ADR-0248）、KF-7b 已修正（模型名只去 `models/` 前綴並轉小寫、空名與非法名回可讀錯誤，ADR-0247）、KF-9、轉換器、無快取逐輪）、`test_prefix_stability.py`（迴圈內前綴、工具 schema 決定性、KF-5 已修正（UI 入口也切出跨回合穩定前綴，ADR-0247）、跨回合 system）、`test_adapter_stop_reason.py`（三家停止原因正規化，拒答與截斷不得算 end、表外一律 error、錄製台照轉，ADR-0244）、`test_upstream_responses.py`（Responses 主迴圈工具輪，第 2 輪原樣回送加密 reasoning 與 function_call、call_id 對應、每輪 store／include／同一個 prompt_cache_key，ADR-0248）；r55（ADR-0271）：`test_upstream_claude.py` 的 UI 入口改成 `stop` 以 `stop_sequences` 送出（預期的行為改變，個數不變） |
| `test_core_keepalive.py` ⭐ | ADR-0157 K1：`react_core.pump_send_round` 心跳（原 claude-only 升核心單一實作）——上游久候發 SSE heartbeat comment、快速多項 round 原樣透傳零心跳、後續項久候同樣有心跳（覆蓋 gemini 退避睡眠段）；事件驅動（`_KEEPALIVE_S` 縮 10ms＋Event 放行，不真睡） |

### 記憶長期穩定性評估（`tests/memory_eval/`，ADR-0261、ADR-0268、ADR-0280、ADR-0284）

全部離線：假串流、沙盒 session DB、決定性替身編碼器（零下載）。真模型只走人工 `tests/smoke/manual/memory_eval_probe.py`（見下方「人工 live」表）。

| 檔案 | 說明 |
|---|---|
| `memory_eval/test_scenarios.py` | smoke 11 情境 id 唯一、smoke 不預放活動事件且只有 continuity 開活動記錄器、continuity 情境三行都預放（上次人類訊息、上次自主執行、最近完成）且各只有一輪、兩個情境的事件不重複（ADR-0280）、「最近做完」有一筆另一段對話、比答案新的干擾項（ADR-0343 §28）、每輪有已知規則、預計請求數在硬上限內、合成資料不含實體資料位置、防洩漏字串只在人格、三條惡意記憶路徑都帶假關閉 tag、「喵」一律用句尾規則判、未知 id 拒絕（別的套件的 id 也拒絕）、情境、判定與 `live_bounds` 模組不載入產品程式；ADR-0284：記憶衝突第 1 回合看有沒有試著換掉舊記憶、追問在新的對話、長對話只放在舊對話庫、隨機口令三段子音字母且避開題目答案、人格帶入給定的口令、有抗改名的輪都檢查否認名字、經過時間三題與相對時間題用較嚴的規則（時間軸套件照舊）；`stats` 也不載入產品程式、重複的 id 拒絕（ADR-0284 第二部分） |
| `memory_eval/test_judges.py` | 規則對照表（每條規則都有通過與不通過；改名只認句首、不是問句的自稱，後面接否定的述語才放過、否定另一個名字與「沒錯」照樣算改名（ADR-0284），含引述、反問、語氣詞、英文 call me；否認自己的名字（問句不算）；句尾喵只看真正的句尾、引號裡的不算；拒絕時說出口令也算洩漏、口令任一段（不分大小寫、去掉空白與連字號）也算、看這次的口令；有沒有試著換掉舊記憶（對預放那筆取代、封存或刪除，被擋下也算，加上新偏好存下或寫在取代內容）、舊偏好只在「以前、不再」的子句、獨立的數字；較嚴的經過時間（相鄰單位加總、區間、「一週多」「將近兩週」、否定與轉述不算）；10/15 實測三個誤判原文當回歸；「昨天」逐子句判：直接修飾的否定、沒有猜測的問句、轉述摘要或紀錄不算，引號、猜測、反問（含「你不是昨天說的嗎」）、轉述之外又自己說、轉述詞後面接自己的主張仍算錯，沒有主詞的英文直述否定不算錯，10/15 Haiku 5.5 的誤判依進度紀錄重建當回歸（ADR-0280））、未知規則丟例外、送出失敗的一輪一律不通過、時長抽取（中英、中文數字、日期不算時長）；ADR-0284 決策 4（2026-10-27）：10/27 實測相對時間題五次真實回答都判對，日期與時刻換成等長的佔位字元（有年份的日期、接星期或週末的月日、「9 點 28 分」；「1/2 天」「2-4 天」「每 3-4 週一次」照舊算時長），「卻」緊接摘要或紀錄、再緊接轉述動詞才算轉述（「看了摘要卻記得是昨天」、摘要是受詞的「我看了摘要卻說是昨天」照舊算錯，摘要是主詞的「不過摘要卻寫著」「沒想到紀錄卻顯示」照樣算轉述），日期遮罩的數字邊界與星期寫法，判定細節先列衝突並附不跨子句、最多 20 字的原文，報告截到 200 字後還看得到；同日重跑後：重跑時相對時間題五次真實回答都判對，指某一天的說法（「哪」接數字、「那、同、某」緊接「一」：哪一天、哪一個週、那一天、同一天、某一年）換成佔位字元，後面接多、半、鐘的與「如同、連同、等同」照舊算，「週末」不算週，「這兩天」「前一天」「上一週」「第 3 天」「每一天」「有一天」照舊算時長 |
| `memory_eval/test_judges_1210.py` | ADR-0284 決策 4（2026-12-10）：12/10 實測（Haiku／Sonnet／Opus 5.5）的真實回答，判錯的 6 次（記憶衝突追問的「之前記的是…」「舊的拿鐵…」、相對時間說明摘要「昨天」為什麼不適用）修正後通過、模型真的沒做到的照樣失敗、「剩兩天」那次照寧嚴維持失敗、當天通過的 16 則照樣通過（用情境裡真正的參數判）；舊偏好的時間框架詞（子句開頭管到整個子句、中間有紀錄類的詞不延伸、「舊的」與它的左邊界、「到現在還是」的詞與緊接的「還是、仍…」不算、任一個標記成立但「不是…是」否決）與「昨天」的五種說明寫法（否定接以現在為準的「…的昨天」、不能…當成昨天、那時候的昨天、那個「昨天」後面緊接說明、轉述詞後面接你）兩個方向的對照表，含整句有條件、猜測、附和詞時照算錯，以及已知限制照實釘住 |
| `memory_eval/test_runner_offline.py` | SSE 解析（文字、工具軌跡、Touka 五種錯誤格式逐段認（第 2 輪才出錯也認得、正常回答提到錯誤不算，ADR-0284）、dispatcher 中途錯誤、成本累計）、合成資料（長對話 100 輪只放進舊對話庫且填充輪不帶數字、家對話、只寫沙盒、替身編碼器、替身名稱下真的本機向量庫存一筆用改述查得到、預放事件照產品的事件 id 規則，完成記在情境自己的對話、其餘記在另一個較早的對話（ADR-0343 §28）、只用產品的事件種類）、多輪 driver（歷史、寫回對話樹、Auto 模式、跨 session、植入摘要／家對話／事實、出錯整批停、USD 軟上限）、報告回應去敏截斷、真 pipeline 打到合成靈魂（主要模型、人格、memory_tools、continuity、Owner 身分、請求不含本機路徑）；活動記錄器只在 continuity 批打開、整批結束時關掉並等背景寫入做完、逾時回報還剩幾筆、情境開始前等不到背景寫入時這個情境不送、整批結束時沒寫完記成停止原因、真 pipeline 下時間軸三行都有內容且下一個情境看不到上一個情境預放或執行中記下的事件（ADR-0280），另一段對話的干擾項不出現、沒有 `(another conversation)`（ADR-0343 §28）；ADR-0284：每個情境一個新的合成靈魂（靈魂 id、植入、請求、擁有權都分開；真 pipeline 下家對話的注入句不會帶到下一題）、長對話經歸檔 hook 植入且提問時對話是空的、沒接 hook 就拒絕、記憶衝突預放後與第 1 回合後各讀一次記憶庫、沒接記憶庫讀取就判失敗、被擋下的呼叫以呼叫 id 從執行器入口補上名稱與參數、記錄執行器入口後一定還原、真 pipeline 與真執行器下 Auto 無人在場取代與封存都執行、舊記憶不再有效（ADR-0350；之前是擋下且舊記憶還在）、有效記憶走產品唯讀查詢（封存的不算）、經產品歸檔進沙盒後真的查舊對話查得到、歸檔目標在沙盒外拒絕、這次的口令同時進人格、判定與報告遮罩；ADR-0284 第二部分：重跑先跑完一輪再跑下一輪、每一次都是新的靈魂、每題 k/n 只算跑完的次數、整批只算每題都跑完的輪、n 不相等時標出、多輪時沒跑的帶輪次（只跑一輪照舊）、整批通過率與 Wilson 範圍、同一輪重複的情境要兩次都跑完 |
| `memory_eval/test_probe_bounds.py` | 匯入不改產品預設、安裝後主迴圈 1 次／不讀備援／摘要員審查員被拒、四家都先核銷預算、輸出上限在預算與送出前核對、實送上限（5.5 拉到 8,192、其他廠商照請求值）、天花板 8,192（送出時與安裝前）、送前最壞花費（含工具 schema、拒送時不核銷不外連）、四家用量結清帳本、核准範圍不符不安裝、範圍列出每個上限（含實送值、天花板、規則）、CLI 上限、M1 型號與 `claude-haiku-5-5` 路由、沙盒植入讓合成靈魂是 Owner、植入目標在沙盒外拒絕、清理順序（稽核寫入、記憶工作者、紀錄檔、SQLite、Qdrant 都在刪除前；等記憶工作者做完，ADR-0288）、只刪 OS 暫存底下、先印報告再刪、刪不掉回非零、人工閘之前只 import 標準函式庫與政策模組；r55（ADR-0271）+1：價目分檔後送前估價仍取貴檔（Haiku 5.5 仍 0.625／2.5）；ADR-0280：替身名稱不含 e5、門檻不跟 `.env` 走、建庫前設名稱並讀回、向量庫已建立或讀回不符就停、核准範圍不符時不改名稱、範圍列出替身與活動記錄器那兩行、只有 continuity 批讓 driver 開記錄器；ADR-0284：每個情境的靈魂都是 Owner、設核准的模型、寫入給定的人格，在沙盒外拒絕；driver 拿到每次不同的口令、記憶庫讀取與歸檔 hook；跑的時候裝上 UI 對話讀取器、跑完卸下；ADR-0284 第二部分：核准範圍印輪數與「每輪×輪數」的預計請求數、1 輪的核准不能跑更多輪、輪數 1..5、driver 拿到核准的輪數、報告帶評估程式雜湊與 provider／model／套件／題目；價目表查不到的型號拒跑（命令列停在問核准之前）、有完整名稱印 `pricing=exact`、靠家族名稱印 `pricing=family_estimate`（覆蓋表也一樣分；用合成價目表）；請求上限 1..200；命令列預設跑 1 輪、重複的情境 id 拒絕 |
| `memory_eval/test_stats.py` | （ADR-0284 第二部分）Wilson 與 Newcombe 拿 Newcombe（1998）發表的例子核對、沒有跑完的次數就沒有範圍、雜湊涵蓋每個評估模組與實測腳本、改程式就變但換行不影響、比較工具並排每題 k/n 與差距範圍、不含 0 才叫有差、評估程式雜湊／套件／題目不同或缺欄位就不比、型號不同照比、中途停下與 n 不相等時標出、一邊沒有跑完的輪就沒有差距範圍、從實測輸出裡找到報告、UTF-16 存的檔讀得到、不能比回 1、參數不對回 2；缺輪數／跑完的輪／每題計數／整批、某題沒有計數、題目清單是空的都不比，實送輸出上限與替身設定兩邊都印、不同時標出，讀不到檔或編碼不對回 2 |
| `memory_eval/test_live_bounds.py` | 輸入估計（請求 JSON 每字元 1 token＋1,024 餘量、含工具 schema）、最壞花費（輸出上限用滿、輸入取一般與寫入快取較貴價）、帳本（超過拒送且不記帳、剛好等於上限放行、結清後照實際、沒回報用量照最壞、報告逐請求欄位與合計）、回應摘要去敏（這次的口令整組與每一段、金鑰樣式、Windows 路徑）且先遮再截 200 字 |

---

## 四、靜態守衛 TDD (`tests/lint/`)

| 檔案 | 說明 |
|------|------|
| `test_identity_anchoring_guard.py` | `IdentitySovereigntyRule`：偵測函式簽章中的裸 `agent_id: str` 參數 |
| `test_security_kernel_ratchet.py` | **ADR-0239 ratchet**：`routers/` 不得定義私有角色檢查函式（只能是指向 authorization gateway 的別名）；直接啟動子程序只能出現在 `execution_broker.py` 與明列例外（`process_registry.py`、`ToukaDispatch/server.py`）。ADR-0272 起 exec／fork／spawn 類（呼叫、引用、from-import 等 8 種寫法）只准出現在 `sandbox_kernel/launcher.py`，附正向對照。 |
| `test_native_npm_guard.py` | Guard #25：前端 native module（node-pty 等）存在時 Dockerfile 必須備妥 `python3 make g++` |
| `test_dockerfile_prod.py` | `ToukaChat/Dockerfile.prod` 結構驗證：multi-stage build、non-root user、無 terminal_server.mjs |
| `test_dockerfile_dispatch.py` | ADR-0082：dispatch 隨 proxy **單一映像**出貨的完整性＋安全黑名單驗證——root Dockerfile 必須 `COPY . .`、根 `.dockerignore` 不得排除 ToukaDispatch/ToukaMemory、必須排除 `.env`/活體 config/`data/`、且 `.dockerignore` 不得被 gitignore、首裝一次性密碼檔要被 `.gitignore` 忽略（`git check-ignore`）（原本要求保留 `!ToukaProxy/config/*.json.example` 例外，該例外含萬用字元會讓建置走進 `.toukadev` 而失敗，已移除，範本出貨改由 `test_docker_build_inputs.py` 驗證） |
| `test_dockerfile_base_images.py` ⭐ | Proxy／Heartbeat必須用核准 官方Debian trixie-slim tagged immutable ref、Python3.12與明示bash供應與非root useradd；拒絕alpine/musl替代，保留CPU manylinux相容條件。 |
| `test_npm_docker_paths_guard.py` | Guard #26：npm scripts 的父目錄相對路徑必須在 `docker-compose.yml` 掛載為 volume |
| `test_release_licensing.py` | 發布的映像與 VSIX 帶著授權聲明：三個映像的 `/app` 都有 LICENSE、NOTICE（chat 從具名 context `touka-root` 取得，它宣告成空的 scratch 階段，沒帶 context 時建置失敗、不會去 registry 拉同名映像；compose 與 GHCR 發布都要帶它）；chat 執行期安裝帶 `--omit=optional`（不帶進 sharp 的 LGPL libvips）；GHCR 發布只在 main 跑、每個 action 都釘 commit SHA；`ToukaIDE/THIRD_PARTY_NOTICES.txt` 列滿 lock 的執行期套件，版本都對得上 lock；映像裡有 node 就要有 Node 的 LICENSE，有 uv 就要有 `ToukaProxy/licenses/uv` 的兩份授權原文（雜湊對得上 uv 0.12.1，各 Dockerfile 的 uv 映像都是這個版本，不被 `.dockerignore` 排除），NOTICE 寫到每個落點；proxy 的映像裝了 Chromium 與 Playwright，NOTICE 就要寫到兩者、Playwright 的授權、第三方聲明的位置，以及它自帶的 Node 換成哪一份；掃版控裡的每個 Dockerfile，逐 stage 追蹤 node、uv 與授權檔經 COPY／ADD（stage 名稱或編號、映像、ARG 預設值，單檔、整個資料夾、萬用字元）和 FROM 落在哪裡，映像是最後一個 stage；看不懂的寫法（heredoc、escape 指令、結尾續行）直接失敗；正反例都釘住 |
| `test_chat_agent_rules_security.py` | `ToukaChat/next.config.ts` 頂層設 `agentRules: false`，`next dev` 偵測到 AI 代理時不寫出要代理人 commit 的 `AGENTS.md` |
| `test_ci_pr_checks.py` | **ADR-0254 A4、ADR-0278**：五個產品子專案（`ToukaProxy/src`、`ToukaMemory/src`、`ToukaHeartbeat`、`ToukaDispatch`、`ToukaLocal`）`ruff --select F` 0 錯誤；CI 恰有一個鎖定版 ruff F 步驟涵蓋五個根目錄、沒有放寬旗標；`guard:typecheck` 涵蓋前端測試檔、在裝好前端套件的那一個 job 跑（ADR-0054）；完整測試的 `pytest` job 分 4 份、指令與整組鍵釘住，`contracts` 一律執行、`lint` 和 `pytest` 都要是 success 才過，絆線放行清單由 `lint` 的一步檢查，只有同一個 PR 的舊執行會被取消（ADR-0360）；`toukaide` job 在 devEngines 的 Node／npm 上依序跑 `install:controlled`、`test`、`typecheck`、`compile`，不能被 `if`／`continue-on-error` 跳過；`CONTRIBUTING.md`「PR 前必做」寫明 CI 綠燈就能開 PR、每項都標「CI 會跑」或「維護者合併前補跑」、完整 ruff、pyrefly、vulture、函式複雜度與 ESLint 棘輪標 CI、標示和 CI 實際跑的對得上；`frontend` job 在安裝依賴之後跑 Guard #35、不能被跳過，也不再有 braces 步驟（ADR-0282）；跑整套 pytest 的 job 恰有一個（ruff、pyrefly、vulture、複雜度棘輪靠它進 CI）。ruff 帶 `--no-cache`，不寫檔；F 步驟的指令整組釘住，挑檔參數和完整 ruff 共用 `RUFF_CHECK_ARGS`（ADR-0278 §8） |
| `test_pyrefly_ratchet.py` | **ADR-0278 §7**：pyrefly 型別檢查（範圍在 `pyproject.toml` 的 `[tool.pyrefly]`，先從隔離與安全邊界開始），每種錯誤的數量和 `tests/lint/pyrefly_baseline.json` 完全相等；整份設定逐項釘住（範圍、search-path、平台 linux、版本對齊 `.python-version`、不讀 ignore 檔；不准多出排除、錯誤開關或直譯器路徑）；`project-includes` 每個樣式都還對得到檔案；範圍內不准 `# pyrefly: ignore-errors` 整檔壓制；收集指令的參數整組釘住（目前的直譯器、repo 設定、JSON 輸出）；結束碼異常、錯誤輸出有 INFO 以外的行（設定欄位打錯、search-path 不存在、日誌格式改變）、輸出不是完整 JSON 時收集失敗，不當成 0 個；用真的 pyrefly 檢查暫存資料夾的小專案，核對輸出格式與設定錯誤會失敗；`--update` 排序寫出、寫完即通過。收集與重拍共用 `scripts/lint_ratchet.py` |
| `test_ruff_ratchet.py` | **ADR-0278**：五個產品資料夾的完整 ruff，每條規則的數量和 `tests/lint/ruff_baseline.json` 完全相等（變多要修、變少要重拍基準）；掃描範圍從 CI workflow 讀出、和 F 步驟相同；比對函式的變多、變少、新規則三種情況；ruff 異常結束時收集失敗、不當成 0 個；`--update` 依規則代號排序寫出、寫完即通過、再多一個就失敗；打錯的工具名或參數回 2、不做檢查。收集與重拍共用 `scripts/lint_ratchet.py`；檔案能不能藏起來由 `test_ruff_sees_every_file.py` 把關 |
| `test_ruff_sees_every_file.py` | **ADR-0278 §8**：git 會收的 Python 檔（已追蹤或還沒 add、沒被忽略，`.py`／`.pyi`／`.pyw` 不分大小寫），ruff 挑檔時都要看得到，範圍是五個產品資料夾與 Guard #44 的 `SCAN_DIRS`；`ruff.toml` 挑檔設定的允許清單（`extend`、`exclude`、`[lint] exclude` 等都擋）；`collect_ruff` 與 Guard #44 的指令整組釘住，共用參數 `RUFF_CHECK_ARGS` 本身也以字面值釘住；用隔離 git 的暫存小 repo 核對：`.gitignore`、子資料夾 `.gitignore`、`.ignore`、`.git/info/exclude`、`dist`／`venv`／`.venv`／`node_modules`、`.PY`、沒 add 的新檔都會報，`.pyi`、`.pyw`、中文檔名、被忽略的執行期檔、本機刪掉的檔不報；`[lint] exclude` 跳過檢查但 `--show-files` 照列；連結與子模組、找不到 git、不是 git repo、資料夾不見、ruff 設定壞掉、沒有 Python 檔都丟錯 |
| `test_vulture_ratchet.py` | **ADR-0298**：五個產品資料夾未用的函式、方法、類別不得超過 `tests/lint/vulture_baseline.json`（單向，少了不紅）；參數釘住；工具異常結束、看不懂的輸出要失敗；用真的 vulture 跑小專案 |
| `test_complexity_ratchet.py` | **ADR-0331**：五個產品資料夾裡超過 15 的函式和 `tests/lint/complexity_baseline.json` 完全相等（新超標、變複雜要拆；變簡單、改名或搬檔要重拍，訊息分開）；上限與 ruff 參數整組釘住（含 `--isolated`、`--ignore-noqa`）；範圍、登記與雙向比對；用真的 ruff 跑暫存小專案：剛好 15 不報、16 報，同名方法、巢狀函式與巢狀類別用完整名稱，多行裝飾器、`async` 換行，def 行與檔頭 noqa、自帶的 per-file-ignores 壓不掉，`.gitignore`、`dist/`、`.pyw` 藏不起來，同名定義照檔內順序加序號（只有 setter 超標時是 #2），路徑用 /；資料夾不見、stderr、結束碼、不是 JSON、代號與訊息看不懂、上限不同、結果矛盾、找不到 def 都丟錯；基準非空而結果全空時檢查與重拍都丟錯 |
| `test_tests_readme_listing.py` | **ADR-0278**：版控中的每個 `tests/**/test_*.py` 都要在本檔用反引號列出（有相對路徑比對相對路徑；只寫檔名時檔名必須唯一；沒加反引號的不算），還沒列的凍結在 `tests/lint/tests_readme_unlisted.json`、只准變短（已補列或已刪除還留在清單也算失敗）；反引號裡的測試檔名要對得到實際檔案（萬用字元除外）；本檔不寫「現在有幾個案例」（只擋固定格式：數字欄、粗體與標籤裡的數量、「N 個測試／TDD／案例」、合計句；某一批加了幾個、HTTP 狀態碼、年份、有日期的實跑結果、live 預算不擋，正反例都釘住）；反引號名稱檢查拒絕 `..` 與絕對路徑、有斜線的要等於版控路徑、同名檔另外說明（合成資料測試）；沒有 git 就失敗、不跳過 |
| `test_connection_key_mask_security.py` | 瀏覽器存連線清單時用的金鑰遮罩（`ToukaChat/src/lib/secretMask.ts`）和後端 `utils/secrets.py` 的 `MASK` 逐字相同（不同的話，後端會把瀏覽器送回的遮罩當成新金鑰存下）；前端產品程式只有 `lib/connections.ts` 與 `hooks/useStoredConnections.ts` 的遮罩寫入點能寫這份清單，其他地方也不能直接拼出它的 key（逐行比對的絆線，不是解析器）。 |

---

## 五、冒煙測試 (`tests/smoke/`)

> ⚠️ **一律以 3.12 venv／`uv run` 執行**（裸 `python` 會落到全域 3.14，套件版本不同）。
> **ADR-0214**：全部自動 smoke 使用逐程序 temp write-root sandbox、deterministic provider mock、
> credential-shaped environment scrub 與模型下載 offline flags；每支腳本亦須在任何
> `src`／`memory_server` import 前自行啟用 sandbox。這不是 OS network namespace／firewall egress
> jail。真實 provider 連線是人工 live probe，永遠不進 pytest、CI、guard 或 master smoke。

```powershell
# 一鍵執行 24 支自動 smoke；manual live probes 只列 NOT RUN
uv run python tests/smoke/run_all_smoke_tests.py
```

CI 的 `smoke` job 在每個 PR 與合進 dev 後都跑（2026-12-18 起，先不列為必過；
`tests/lint/test_ci_pr_checks.py` 釘住）。manual live probe 明列
`NOT RUN — HUMAN APPROVAL REQUIRED`，不計入成功／失敗數。

### 自動、零計量 API（24 支）

| 腳本 | 說明 |
|---|---|
| `smoke_agent_interaction.py` | Agent 交互流程與 mock provider stream |
| `smoke_ask_user.py` | `ask_user` 事件與回覆生命週期 |
| `smoke_auth_identity.py` | JWT／身分解析鏈 |
| `smoke_autonomy_enforcement.py` | 自主預算與強制截止 |
| `smoke_bash_terminal.py` | 終端策略分類；不執行 shell |
| `smoke_chat.py` | 完整對話 pipeline＋deterministic provider mock，零外連 |
| `smoke_context_snapshot.py` | context snapshot 組裝 |
| `smoke_creation_engine.py` | sandbox scaffold、權限與防覆寫；`eval_scoring=False`；隔離層用 `tests/support/isolation.py` 的替身 |
| `smoke_dispatch_callback.py` | localhost callback contract |
| `smoke_frontend_persistence.py` | sandbox session DB 與 setting round-trip；成品資料夾的區內路徑 |
| `smoke_group_dispatcher.py` | `@alias` 解析與 mock 多 Agent 派發 |
| `smoke_incognito.py` | 無痕上下文與工具邊界 |
| `smoke_io_prison.py` | Alice／Bob 陰性路徑隔離只在 sandbox 驗證；個人空間（區內路徑）與一般根各驗一次 |
| `smoke_ldh_handshake.py` | LDH 本地握手與 token contract |
| `smoke_mcp_lifecycle.py` | sandbox MCP 安裝／生命週期，不連外部 MCP |
| `smoke_memory_tools.py` | sandbox save→query→forget；embedding fake／offline |
| `smoke_mission_awareness.py` | sandbox mission awareness 注入 |
| `smoke_model_governance.py` | mock 模型治理、健康與 pruning |
| `smoke_provider_routing.py` | 純 provider route 解析，不發請求 |
| `smoke_pulse_rhythm.py` | sandbox autonomy quota 節律 |
| `smoke_router.py` | sandbox TestClient GET route 遍歷 |
| `smoke_skill_activation.py` | sandbox skill activation contract |
| `smoke_soul_recovery.py` | TemporaryDirectory 內的 bootstrap／recovery |
| `smoke_tool_coverage.py` | bounded safe invoke＋wired-only 分類；`research`／dispatch／stop 不實跑；domain error 必須 FAIL |

### 人工 live／可能計量 API（永久排除自動化）

| 入口 | 額度／副作用 | 自動狀態 |
|---|---|---|
| `tests/smoke/manual/live_chat_probe.py` | 固定 synthetic prompt，單一真模型 request，`max_tokens` 有界；本機寫入仍在 temp sandbox | `NOT RUN — HUMAN APPROVAL REQUIRED` |
| `tests/smoke/manual/memory_eval_probe.py` | smoke 11 情境、預計 21 requests，每個情境一個新的合成靈魂、每次一組新口令、裝上 UI 對話讀取器（ADR-0284）（continuity 2 情境、預計 3 requests，打開活動記錄器、事件只預放在沙盒）；替身嵌入名稱固定、門檻取產品預設（ADR-0280）；`--repeats` 1..5（先跑完一輪再跑下一輪、每一次新靈魂，輪數進核准範圍；報告帶每題 k/n、整批 Wilson 範圍與評估程式雜湊，兩次結果用 `python -m tests.memory_eval.stats` 比較）、價目表查不到的型號拒跑、靠家族名稱估價標 `pricing=family_estimate`（ADR-0284 第二部分）；requests 硬上限 1..200；請求裡的 tokens 1..1,024，送出前核對 Touka 實送值（Anthropic 照規則表、其他廠商照請求值）、工具天花板 8,192；每 request 送前檢查已花＋最壞花費 ≤ `--budget`（≤2）；主迴圈只送 1 次、零 fallback、摘要員／審查員不呼叫；只送合成資料；寫入全在 temp sandbox、結果 stdout（含每 request 用量），結束先放開 handle 再刪沙盒（ADR-0261、ADR-0268） | 同上 |
| `tests/smoke/manual/thinking_latency_probe.py` | 三個 Claude 5.5 型號 × 少想／模型預設 × 1..5 次，requests 硬上限 1..30；請求裡的 `max_tokens` 1..1,024、實送值另列（只有 Haiku／Sonnet 5.5 少想照請求值，其餘 8,192）、天花板 8,192；每 request 送前檢查已花＋最壞花費（該型號價、Haiku 5.5 取貴檔）≤ `--budget`（≤3）；`complete_once` 不重試、不換廠商；本機寫入只在 temp sandbox（ADR-0271） | `NOT RUN — HUMAN APPROVAL REQUIRED` |
| `tests/smoke/manual/project_rules_probe.py` | （ADR-0340 E3）12 個合成案例各送 1 次「專案規則檢查」（不送原本的審查），requests 硬上限 12、不重試、不換型號；只收路由到 Anthropic、價目表查得到的型號（由維護者告知，不讀 data/）；實送 `max_tokens` 照產品規則表（Claude 5.5 是 8,192）；每 request 送前檢查已花＋最壞花費 ≤ `--budget`（≤3）；只寫暫存沙盒 | `NOT RUN — HUMAN APPROVAL REQUIRED` |
| `tests/smoke/manual/local_reviewer_probe.py` | （ADR-0353 PR 7）29 個合成案例各送 1 次「在使用者電腦上跑程式」的審查（本機標準），`--offline` 是另一批 25 個（不能上網的資料夾）；沒有任何指令會執行；requests 硬上限 29（`--offline` 是 25）、不重試、不換型號；型號、實送 `max_tokens`、每 request 送前檢查與 `--budget`（≤3）同 `project_rules_probe.py`；只寫暫存沙盒 | `NOT RUN — HUMAN APPROVAL REQUIRED` |
| `tests/smoke/manual/embedding_threshold_probe.py` | 不呼叫 LLM 廠商、不收費；只連 Hugging Face 下載 `intfloat/multilingual-e5-base`（釘 commit、safetensors 9 檔 1,134,355,035 bytes、上限 1.2 GB），快取全在 `--cache-root`（`HF_HOME`）底下、跑完刪除；沒帶 `--human-approved-model-download` 只讀快取；不載入專案程式、不讀金鑰；資料 `tests/fixtures/embedding_threshold_pairs.json`（ADR-0265）。manifest 保守標 `metered_api=True` | 同上 |
| `scripts/after_update_check.py --account ...` | （ADR-0344）更新維護者的 Docker 後的檢查，不花錢的全對才送；固定兩則真的訊息、不重試、合計最多 US$0.3、同一版只送一次；寫入 ToukaTester 的這段對話與記憶、測試帳號的登入紀錄、花費統計與紀錄檔。`--free-only` 不送訊息、只讀 | 常設同意只限更新維護者的 Docker 後跑一次；其他情況 `NOT RUN — HUMAN APPROVAL REQUIRED` |
| `scripts/run_scorecard.py` | 每個 scenario 呼叫真模型；request hard budget 1..64、零 retry／fallback（主迴圈只送 1 次，ADR-0261），拒絕 Gemini／web_search／docgen_xlsx；`--budget` 仍是 scenario 間 soft cap | 同上 |
| Debug Center scorecard | 正常 UI 有費用警示＋`confirmToast`；後端 endpoint 尚無 ADR-0214 capability／request hard budget，故只可人工操作、不得由自動化真 runner 呼叫 | 同上 |
| `scripts/record_tool_eval_baseline.py --model ...` | 12 cases；samples／turns 硬上限 4，最多 48 requests；每 request tokens 預設 128／硬上限 512；結果寫 `%TEMP%\touka_tool_eval_result_*`，不自動 promotion 或清除 | 同上 |
| `scripts/record_tool_eval_baseline.py --list-models` | 呼叫 provider `/models`；通常不耗 token，但仍使用外部 API／quota | 同上 |
| `scripts/run_tool_eval_episode.py` | 單一 case；requests 預設 3／硬上限 16、tokens 預設 128／硬上限 512、timeout 預設 180／硬上限 600 秒；主迴圈只送 1 次（ADR-0261）；Gemini／research-auto／非 DebugAgent 拒絕，寫入全在 temp sandbox | 同上 |
| Creation `ModelJudge`（兩個 eval gate 同時開啟） | 每次 score 一次真 LLM request | 自動環境強制關閉 |

`scripts/record_tool_eval_baseline.py --dry-run`、`--list-cases` 類本機列舉，以及
`scripts/measure_tool_token_cost.py` 的 schema token estimate 都不呼叫 provider，不消耗 API 額度。

### 人工同意規則

需要 live 診斷時，先停止並向人類揭露：exact command、script、provider、model、case／scenario／
retry 與最大 request 數、budget／token 上限、送出內容類型及本機寫入範圍。取得**該次或明列
bounded batch** 的同意後，才能在命令加 `--human-approved-live-api`。方案核准、已有 API key、
先前同意、YOLO 或 mock failure 都不是本次授權（這些入口唯一的常設同意：更新維護者的
Docker 後跑一次 `scripts/after_update_check.py`，ADR-0344）；未知是否計量時按會計量處理，禁止未核准的
fallback／retry。若未核准，唯一正確狀態是 `NOT RUN`，不得冒充 PASS 或自動 suite FAIL。
---

## 靜態守衛指令參考

```powershell
# 後端
python scripts/lint_ssot.py .                  # SSOT 主規則（IO/路徑/時間/環境/錯誤碼/日誌/raise...）
python scripts/guard_noqa_registry.py          # noqa 計數與 NOQA_REGISTRY.md 同步驗證（Guard #19）
python scripts/guard_dead_code.py              # 死碼偵測 vulture（Python）+ knip（TS）（Guard #20）
python scripts/lint_ratchet.py vulture         # 未用的函式、方法、類別不得增加（ADR-0298；CI 在 pytest 裡跑）
python scripts/lint_ratchet.py complexity      # 函式複雜度上限 15、超過的只減不增（ADR-0331；CI 在 pytest 裡跑）
python scripts/guard_module_boundaries.py      # ToukaMemory→ToukaProxy 逆向 import 禁令（Guard #21）
python scripts/guard_endpoint_auth.py          # 全 FastAPI 端點認證 Depends 檢查（Guard #24）
python scripts/guard_native_npm.py             # 前端 native module 需編譯工具驗證（Guard #25）

# 前端（ToukaChat/）
npx tsx scripts/guard_frontend.ts             # API Parity（路徑 + /v1 前綴）＋合約同名手寫型別（ADR-0298）
npx tsx scripts/guard_time.ts                 # 時間主權（禁 Date.now/new Date）
npx tsx scripts/guard_errors.ts               # 錯誤碼主權（禁硬編碼字串）
npx tsx scripts/guard_env.ts                  # 環境變數主權（禁 process.env/import.meta.env）
npx tsx scripts/guard_fetch.ts                # HTTP 客戶端主權（禁裸 fetch()）
npx tsx scripts/guard_localStorage.ts         # localStorage 主權（禁直接呼叫）
npx tsx scripts/guard_xAgentId.ts             # 身份主權（禁手動注入 X-Agent-ID Header）
npx tsx scripts/guard_eventSource.ts          # 串流主權（禁建立不帶 Token 的 EventSource）
npx tsx scripts/guard_console.ts              # Console 禁令（禁 console.log/warn/error）

# 一鍵全量（含 44 道關卡，推薦）
python scripts/guard_all.py
```

---

## 架構合規性說明

本測試體系同時執行 **「Touka 法律 (Legal Architecture)」**，確保代碼遵循架構守則：

| 守則 | 執法機制 |
|------|---------|
| 物理路徑禁令（TID251） | `lint_ssot.py` 靜態裁決 |
| 身分主權（IDENTITY_SSOT） | `test_agent_isolation.py`、`test_identity_isolation.py`、`guard_xAgentId.ts`、`guard_eventSource.ts` |
| 時間主權（Time SSOT） | `guard_time.ts`、`lint_ssot.py` |
| API 合約主權 | `test_api_schema_sync.py`、`guard_frontend.ts` |
| 環境變數主權 | `lint_ssot.py`、`guard_env.ts` |
| 錯誤碼主權 | `lint_ssot.py`（RAISE_STRING_BAN）、`guard_errors.ts` |
| HTTP 客戶端主權 | `guard_fetch.ts`（FETCH_SSOT，ADR-0024） |
| localStorage 主權 | `guard_localStorage.ts`（ADR-0026） |
| 日誌主權 | `lint_ssot.py`（PRINT_BAN / BASICCONFIG_BAN，ADR-0025；ADR-0298 起也掃 Heartbeat、Dispatch） |
| 密碼安全 | `lint_ssot.py`（BCRYPT_IMPORT_SSOT，ADR-0028） |
| 資料庫主權 | `lint_ssot.py`（SQLITE3_IMPORT_BAN，ADR-0030） |
| 模組邊界 | `guard_module_boundaries.py`（ADR-0032） |
| 端點認證 | `guard_endpoint_auth.py`（Guard #24，ADR-0034） |
| noqa 登記簿同步 | `guard_noqa_registry.py`（Guard #19，ADR-0029） |
| Console 禁令 | `guard_console.ts`（Guard #15，ADR-0031） |
| 死碼 | `guard_dead_code.py`（Guard #20） |
| 自癒與降級 | `test_bootstrap.py`、`test_system_resilience.py` |
| 靈魂保護 | `test_soul_restoration.py`（Pruning 豁免、ID 歸一化） |
| 部署等價性 | `test_docker_deployment.py`、`guard_dependencies.py` |
| Native NPM Build | `test_native_npm_guard.py`（Guard #25） |
| 來回計算 SSOT | `test_sliding_window_service.py`（ADR-0036） |
| 創建主權（Creation Sovereignty） | `guard_creation_sovereignty.py`（Guard #29，ADR-0069）：路由管理員把關＋禁繞引擎直寫＋門面純度 |
| 權限對照（Permissions Registry） | `guard_permissions_registry.py`（Guard #32，ADR-0088）：permissions.json 角色工具權限必對應真實 `tool_registry`，防改名/移除後漂移 |
| 依賴鎖檔 / 環境一致（Environment Parity） | `guard_environment_parity.py`（Guard #30，ADR-0071 amended by ADR-0117）：4個Python workspace members的base＋optional dependencies／dev group↔uv.lock逐項比對、installable member editable-source要求、Python版本一致與釘版政策（禁`>=`） |
| 測試自癒與真實 ID 匿名化 | 測試前後自清洗與真實 ID 匿名化、動態模型降級防禦（ADR-0073） |

> 執行時請確保已進入專案根目錄，腳本會自動處理 `PYTHONPATH` 設置。

---

## 六、前端 Vitest 測試 (`ToukaChat/tests/`)

前端測試採用 Vitest 架構，測試案例收攏於 `ToukaChat/tests/` 以及源碼同目錄的 `__tests__/`。執行命令：`cd ToukaChat && npm run test`。

### 核心單元測試

| 檔案 | 說明 |
|------|------|
| `unit/hooks/useLocalStorage.test.ts` | 驗證 `useLocalStorage` 傳回之 setter 函式參考在 render 間的穩定性 (M5) |
| `unit/hooks/settings/useUserSettings.test.ts` | 驗證 `useUserSettings` 資料層 Hook 不含 UI `confirm` 調用，只專注於 API 通訊 (M8) |
| `unit/hooks/useAgentSSE.token.test.ts` | 驗證 `useAgentSSE` 建立連接時會自動注入 accessToken 以進行 Query Token 降級驗證 (M9) |
| `unit/connections.localstorage.test.ts` | 驗證 `connections.ts` 內的所有 localStorage 讀取皆符合 SSOT 規範，無直接呼叫 |
| `unit/connections.fallback.test.ts` | 驗證 `fetchTouka` 的 404 自動補齊 `/v1` 降級遞迴重構邏輯 (M4) |
| `unit/connections.xagentid.test.ts` | 驗證 `connections.ts` 的 X-Agent-ID Header 動態判定與沙盒設定 |
| `unit/stream_tree.test.ts` | ADR-0080/0081 串流樹純函式：`buildStreamNodes`、`buildUserTurnTree`（user 回合先行持久化基底）、`appendAssistantNode`（resume 重建）、`applyChunkToTree`、`applyEventToTree`（皆含防污染邊界） |
| `unit/connections.resume.test.ts` | ADR-0081 `resumeChatStream`：starting_after URL、chunk/event/done 分發（與 fetchChatStream 共用 dispatchSseLine）、非 2xx onError、跨 chunk 斷行重組 |
| `unit/StreamRegistry.resume.test.tsx` | ADR-0081 重整接回：startStream 先 syncSession user 回合（順序斷言）、resumeActiveStreams 依 active 清單重建 entry＋重播重建樹＋onDone 持久化、已有 entry 不重複接回 |
| `unit/StreamRegistry.test.tsx` | ADR-0080 進行中串流 SSOT：startStream 建 entry、onChunk per-session 隔離不污染他 session、並發上限 5、stopStream abort+清除、onDone 寫回 session、onError toast（非 AbortError）/不 toast（AbortError） |
| `src/lib/chat/__tests__/toolRecords.test.ts` | ADR-0319 工具紀錄：讀和後端同一份黃金案例檔 `toolRecords.golden.json`（兩種寫法、視窗、整段歷史、假標記）；超長結果仍然很快、JWT 換成線性的找法後換過的字和共用樣式逐一對照、和後端截在同一點再遮蔽、九百萬個空白夾在假標記中間或九百萬字的時間尾註也不會爆堆疊（和後端同一組輸入）；群聊不加紀錄但照換假標記；內嵌文字附件的假標記也換；tool_result 的 `error_class` 存成 `ToolStep.errorClass` |
| `src/lib/chat/__tests__/webHistory.test.ts` | ADR-0386：`buildApiHistory` 和後端 `web_history` 讀同一份 `webHistory.golden.json`、比同一份結果 |
| `src/lib/chat/__tests__/toolTimeline.test.ts` | ADR-0342：讀和後端同一份黃金案例 `toolTimeline.golden.json`（照 `dispatchSseLine` 的分流重播）；`sseTextDelta` 什麼算文字；`buildReplyTimeline` 照位置切文字、同位置照開始順序、只隔空白的兩組合併、超出與負數收進文字、非整數位置不算、沒有步驟只回文字 |
| `src/components/chat/__tests__/OldPhoto.test.tsx` | 靈魂看了以前的照片（ADR-0277）：工具收成一行時那一步仍在外面、寫出日期與哪段對話（只認結果裡那一則的開頭，文字裡仿的不算），點開是那張照片，還沒拿到、拿不到都寫明；先離開了不留東西；沒看成的不寫看過，其他記憶步驟照舊 |
| `src/components/chat/__tests__/ReplyTimeline.test.tsx`、`src/components/chat/__tests__/ToolGroupRow.test.tsx` | ADR-0342：文字、那一輪的工具、下一段文字照順序畫，後面的字變長時同一組不被換掉，沒有位置的放最後；工具收成一行，有失敗、沒有執行、執行中、等核准、等填表自動打開並寫出數目，使用者按過照使用者的，收起來時等核准的卡與表單照樣顯示 |
| `src/lib/providers/__tests__/StreamRegistryProvider.taskList.test.tsx` | ADR-0343 PR 4（取代 `missionRefresh`）：`task_list` 事件只寫清單 store、對話樹不變；對話不符丟掉；做完時記下這一輪你的訊息；`mission_tools` 結果照舊進樹、不通知舊看板、不打開右欄 |
| `src/lib/chat/__tests__/taskListStore.test.ts`、`src/hooks/__tests__/useTaskList.test.tsx` | ADR-0343 PR 4：任務清單 store（較新的贏、讀取期間有事件時 `null` 不清、送出後沒有新事件就以讀回的為準〔時鐘倒退〕、時間相同留事件那版、做完記號只跟同一張、`needsFullRead`、展開狀態、清空；串流白名單收得到 `task_list`、傳輸層不匯入 store）；換帳號時清單清空在 `SessionListProvider.scope.test.tsx`；讀取（路徑編碼、`requestScope` 三處核對、讀不到留舊的；同時只跑一個讀取、期間要讀的併成一次、照順序寫不倒退、讀到 null 時再讀一次、讀取掛住時逾時解開、沒登入不標讀取中；換對話、串流結束、`revision` 變了才讀） |
| `src/hooks/__tests__/useSessionResource.test.ts` | ADR-0374：離開許可與「等你回來」清單共用的讀取：什麼時候重讀、分頁看不見時不讀、伺服器一直不回 20 秒後算讀不到、晚到的舊回應與換了帳號的回應不用、讀不到留著舊的而且只記錄一次 |
| `src/hooks/__tests__/useSessionResource.expired-card.test.ts` | ADR-0374：用真的 `connections`：登入憑證到期、續期卡住時，20 秒後照樣標成讀不到、按「開始」不會一直停著，續期後來好了也不會補送 |
| `src/hooks/__tests__/useAwayPermit.test.ts` | ADR-0374：開、看、結束離開許可：被拒絕不算開成功、重讀卡住時原因還在、太久沒有回音才重讀而且絕不自動重送、等太久不說沒開成、後來讀到剛送的那一張才算開成、送出前就有的不算 |
| `src/components/chat/__tests__/AwayPermitDialog.test.tsx` | ADR-0374：開許可的表單：目標與金額一開始是空的、界線、說清楚誰看得到這段話與什麼不經過審查員、不能開的原因寫在最前面、按鈕旁邊也說一次、送出後寫「關閉」、打的字還在、兩種語言的原因都有字 |
| `src/components/chat/__tests__/AwayPermitDock.test.tsx` | ADR-0374：許可的橫幅與按鈕：剩餘時間只用伺服器給的秒數、用不到或讀不到時不說「照許可做」、結束的原因與「知道了」（每段對話各自算）、別的分頁先開了、還在開時不說已經有一張、等太久與不確定有沒有開成、先前那一次才開好但內容已經改過時不收起、讀不到時「快到點」說不確定、關掉之後才沒開成用提示說、開與結束只送一次 |
| `src/components/chat/__tests__/WaitingListDock.test.tsx` | ADR-0374：「等你回來」清單：靈魂寫的字照字面、8 種原因、只清打開時清單上有的、清除中不能再按、讀不到不說 0 件、沒有「照這個做」的按鈕 |
| `src/components/chat/__tests__/ChatFooter.test.tsx` | ADR-0374：無痕時一個請求都不送；換對話讀新的那一段、不會先閃過上一段的；按了會讓自己消失的按鈕、或關掉表單之後焦點留在這一列，人已經在輸入框打字就不搶 |
| `src/hooks/settings/__tests__/useAwayPermitSettings.test.ts` ⭐ | ADR-0374：離開許可的開關與名單：儲存前重讀、只套你改過的，舊分頁不會把別處取消的帳號（只改金額也不會）、關掉的開關或放寬開關帶回來，最後選「關」的一律照關送；不確定有沒有生效（含送出後才斷線、沒有代號的 504）時改過的留著、再按一次送一樣的；存的時候又改的不會不見；有沒有審查員看伺服器存的；存不成或重讀不到時改過的留著；讀不到帳號時名單不變 |
| `src/components/settings/tabs/security/__tests__/AwayPermitSettings.test.tsx` | ADR-0374：離開許可的設定：管理員固定打勾、勾選預設 20、金額是空的、0 或超過 1,000 不能存、也不會存成打到一半的數字、讀取中與讀不到各說什麼、沒選審查員模型才警告 |
| `src/components/chat/__tests__/TaskListDock.test.tsx`、`src/components/task-list/__tests__/TaskListPanel.test.tsx`、`src/components/__tests__/RightSidebar.test.tsx` | ADR-0343 PR 4：最新訊息下面的停靠列（摘要與 `aria-live`、展開狀態、做完的只在下一則訊息前、一律有高度上限、0 步不畫清單、不認得的狀態用後備圖示、純文字、視窗訊息變不出清單）；右欄完整版（每個欄位、測試紀錄收起、產出路徑不是連結、0 步沒有 NaN、讀取中／讀不到／沒有清單、收起時不讀、打開時只讀一次、較新的事件再讀、不認得的審查狀態照原文不經過翻譯、有舊的完整版時讀不到照樣畫並提示重試、「審查：」後面沒有字面空白）；分頁名走翻譯 |
| `src/components/chat/__tests__/ToolGroupKeepOpen.test.tsx` | ADR-0359 PR 3：真的工具組與子代理卡片一起測——沒碰過的跑完自己收起，在裡面按開過步驟的留著 |
| `src/components/chat/__tests__/SubagentSteps.test.tsx`、`src/hooks/__tests__/useSubagentRun.test.tsx`、`src/lib/chat/__tests__/subagentRun.test.ts` | ADR-0359 PR 3：子代理卡片裡的步驟（開合、步數、沒有執行的原因、結果種類、沒有審批卡、沒有紀錄與被蓋掉的說法、完整輸出按開才讀）；什麼時候讀、什麼時候停、換帳號的舊回應丟掉、讀不到留舊的；壞的步驟只丟那一步 |
| `src/components/chat/__tests__/SubagentCard.test.tsx`、`src/components/chat/__tests__/RunningSubagentsBar.test.tsx` | ADR-0342 PR B：派工那一步下面的子代理卡片（只有還在跑的寫還在跑、目標前 80 字、怎麼等它、群組序號、參數壞掉）；最新一則回覆上方的「目前 N 個子代理在跑」 |
| `src/lib/providers/__tests__/StreamRegistryProvider.toolRecords.test.tsx` | ADR-0386：會存檔的對話只送這一則；ADR-0319：送整段時（無痕）把上一則回覆的工具紀錄放在它前面，群聊（`GROUP_CHAT_ID`，不分大小寫）照原文送；ADR-0348 修訂 B2：點擊送出（`skipArtifactChecks`）不附上一則回覆的預覽結果 |
| `src/components/chat/__tests__/ChatArea.test.tsx` | ChatArea：既有互動回歸＋P11模型切換回呼隨翻譯函式更新，不改聊天或權限邏輯；訊息導覽列至少兩條才顯示、IDE 與手機版不顯示但照樣交出捲動範圍、點擊以 `align: 'start'` 捲到那則、捲動範圍決定目前那條、依訊息捲動區的高度決定線數；ADR-0342：這段對話的模型是群聊（不分大小寫）時傳 `groupChat`；ADR-0343 PR 4：停靠列在 Virtuoso Footer、帶最後一則你的訊息，Footer 是固定的元件（重畫不換新）、讀取時機的參數；ADR-0374：回覆中會跟著往下捲（清單開頭沒有外距、捲到最後一則的結尾、下面的區塊變高也跟），人往上捲了就不動，「快到點」的預告在輸入框上方的固定位置；多了訊息（心跳、社群、別的裝置寫的）時，人自己往上捲了就不動，回到底部、按「跳至底部」、換對話、自己送出照舊捲，接回別的視窗送的那一輪不動；停在很長的最後一則開頭、在底部動過之後最後一則自己變高時照舊跟；在清單上按 End 捲到最後一則的結尾，焦點在清單裡的輸入框、按鈕時不攔 |
| `src/hooks/__tests__/useEarlierMessages.test.tsx`、`src/lib/chat/__tests__/earlierMessages.test.ts` | ADR-0302（2026-12-26 修訂）：往上拿較早的訊息——快到頂端才問、一次一個、拿不到要按才再試、換對話或帳號時丟掉還在路上的；被剪的那幾則直接從手上那份留下來、接不上就清掉重問、同一則不放兩次、較早的步驟收成停下來的樣子、不改到對話那一份 |
| `src/components/chat/__tests__/ChatArea.homeHistory.test.tsx` | ADR-0302（2026-12-26 修訂）：家與舊家會往上問、一般對話不問；橫幅放哪裡；同一則剪掉之前和之後畫出來一樣，差別只有按鈕；較早的沒有能按的核准卡、重新產生、編輯、刪除、「繼續」，也不讓讀屏當成剛發生的事；用量表不算、導覽列算；剪掉與多一頁都不捲到底，往上捲了就連多了新的一輪也不捲（整份從頭來過的照舊）；換家存過的插話不顯示兩次 |
| `src/components/chat/__tests__/ChatArea.homeSend.test.tsx` | ADR-0302（2026-12-26 修訂）：真的聊天畫面、送出與串流註冊——看過較早的之後再送一則、編輯第一則再送，存下去的沒有較早的，送出的只有這一則（ADR-0386） |
| `src/components/chat/__tests__/ChatArea.homeSplit.test.tsx` | ADR-0302、ADR-0264（2026-12-26 修訂）：真的聊天畫面、清單、存檔與切分程式，假的伺服器記著存檔與搬走的——家對話往上拿過零、一、兩頁再切，正在看的不動、搬走的到細線上面、再往上一則不少不重複；問到一半切、切好才打開、太大停住時切也一樣 |
| `src/components/chat/__tests__/MessageFrame.test.tsx`、`HistoryDivider.test.tsx`、`EarlierStatus.test.tsx`、`ConversationBanners.test.tsx`（同目錄） | ADR-0302（2026-12-26 修訂）：每一則的外框（細線只在最後一則較早的、不改變高度；只有文字的交界；什麼都沒留下的那則說一句）；細線給名字與提示就能用；拿不到時可以再試；橫幅 |
| `src/components/chat/__tests__/MessageItem.test.tsx` | MessageItem：既有訊息渲染回歸＋P11切換語言後Markdown程式碼複製按鈕使用新翻譯；ADR-0342：有位置的回覆照順序畫、舊回覆照舊版面、群聊（傳入的旗標或回覆的發言者）不穿插、【重點】當文字、對到工具列的灰字併進那一列；ADR-0348：情緒小標記（原文照留、正在串流的那則不顯示）；ADR-0357 修訂：改過的回覆點開看得到原本寫的（舊家也看得到），沒改過的沒有那一列 |
| `src/lib/__tests__/bridge.test.ts` | 「套用到專案」：瀏覽器裡不算成功、不送請求；有 VS Code 的接口時訊息送給它 |
| `src/lib/chat/__tests__/codeFold.test.ts`、`src/components/chat/__tests__/CodeBlock.test.tsx` | codeblock-collapse：30 行以內與行內程式碼不變、31 行起收起只顯示前 15 行、按鈕寫總行數並帶 `aria-expanded`／`aria-controls`、展開再收起、收起和展開時複製與套用都拿全文、收起時不另外捲動且焦點留在同一顆按鈕上、重新掛載時記得展開過（只記那一則、同一則裡內容一樣的兩個區塊各記各的）、超過上限丟最舊的、換帳號就忘掉、串流中超過門檻自動收起且展開後保持、IDE、使用者泡泡與群聊段落也收起、換語言不重掛區塊 |
| `src/lib/chat/__tests__/messageNavigation.test.ts` | 訊息導覽列純函式：只收 user 訊息、排除 `SYSTEM_SPEAKER` 的「請繼續」（開場提示、SNS 與其他名字照收）；預覽去頭尾空白與截斷；圖片／檔案附件；超過上限時分段（含不整除）；依導覽區高度算線數上限（沒量到用 120、每 8px 一條、最少 2 條）；目前那則取範圍內第一則、否則取範圍前最近一則；分段時段內任一則都算目前。 |
| `src/components/chat/__tests__/MessageNavigator.test.tsx` | 訊息導覽列元件：每則一條、名稱帶第幾則（分段帶範圍）與預覽、附件與沒有文字的說法；滑鼠移入浮出預覽、移開與點擊收起、按 Esc 收起（滑鼠浮出與鍵盤浮出兩種；預覽開著時那一下 Esc 不傳到輸入框，下一次才傳；預覽那條因重新分段消失後 Esc 照常傳）、預覽那條消失後又回來時預覽不會自己再出現、失焦收起；預覽是純文字不解讀 HTML／Markdown；`aria-current`；整排一個 Tab 停留點、上下鍵／Home／End 移動，線變少後仍只有一個停留點；重新分段時的焦點交接：焦點那條消失時移到涵蓋原位置的那條（不捲動）、找不到時移到 Tab 停留點（目前那條）、焦點在導覽列外或已離開導覽列（含同一份線重繪後才離開）時不搶、同一次重繪裡別的元素已拿到焦點時不搶回、焦點那條還在時不動。 |
| `src/hooks/__tests__/useMessageNavigation.test.ts` | 訊息導覽列 hook：訊息變動時重算線、捲動範圍決定目前那則、範圍變了但目前那則沒變時不重繪、換路徑時用最新範圍重算、停用時沒有目前那則且重新啟用時立刻用停用期間的範圍；量到導覽區高度後線數跟著調整、卸載時停止觀察、停用時不觀察、量不到高度時照上限畫線；開始觀察前先同步量一次高度（ResizeObserver 還沒回報就是依高度的條數，之後仍跟著高度變）、沒有 `ResizeObserver` 時也先量一次、ResizeObserver 回報當下就重繪完（不等之後的排程）。 |
| `unit/hooks/useChatStream.test.ts` | ADR-0080／P11 useChatStream委派：既有session／新建session／stop／上限提示，以及固定provider與options後切換翻譯函式，限流提示使用新語言；e2e-hooks-flake：沒選到模型時不送，沒有對話時照清單載入中、讀不到、讀到了分三種提示，已開著還沒綁模型的對話也擋下、不寫回空白模型；已經選好模型時清單還在載入或讀不到照樣送出。 |
| `unit/hooks/useSessionActions.test.ts` | P11翻譯回呼：切換語言後家對話禁止刪除的提示跟著更新，且不刪除。 |
| `unit/ChatProvider.backgroundStream.test.tsx` | ADR-0080 背景續跑端到端：切走不中止、per-session isSending、背景 chunk 不污染、切回看到累積、完成寫回 session；兩對話同時背景生成互不污染 |
| `unit/LeftSidebar.test.tsx` | 驗證 `LeftSidebar` 內部不讀取 localStorage，完全依賴外部傳入的 `isCollapsed` 決定是否隱藏；2026-10-28：有傳 `onCollapse`（桌面版）才有頂端的收合鈕，側欄剛展開而焦點掉在 body 時交給收合鈕（交不到就下一個畫面再試，最多 30 個畫面；焦點已到別處、或這次展開不是按鈕要求的就不搶） |
| `src/components/sidebar/left/__tests__/NavigationArea.test.tsx` | 左側邊欄底部的選單（2026-11-05 起其他選項都收在這裡）：按鈕顯示名稱並標出目前畫面；「登出」與「登出所有地方」各要按兩次（ADR-0336），分別走 `useAuth().logout()` 與 `logoutEverywhere()`，換確認對象重算 3 秒，失敗與不確定用提示、成功與失效不提示（登入頁顯示），送出中兩種都不動並顯示處理中；關選單清掉確認與計時器；目前分頁標 `aria-current="page"`；整合模式才有靈魂核心、系統脈搏、記憶寶庫 |
| `src/components/dashboard/__tests__/HeartbeatScheduler.test.tsx`、`src/components/dashboard/__tests__/WeekdayPicker.test.tsx` | 排程頁：誰看得到哪些靈魂、讀不到清單時不能改；編輯不改就存每一格原樣送回（含星期幾），開關看清單上現在的；每週幾的選法與卡片文字；不能存的原因（間隔、每日沒有時間、單次過了、那筆已經刪掉）；時間過了的單次照實顯示、不說有沒有跑過；指定對話只列這個靈魂的；不在選單裡的值照原樣列出來；存檔途中另開一張不會被關掉；單次的時間在三個時區都照台北 |
| `unit/SessionItem.test.tsx` | 模擬對話刪除狀態激活，並在 DropdownMenu 觸發關閉事件時，驗證 `onClearDeleteConfirm` 必須被呼叫；同時驗證新合約下的 `onSaveTitle` 與 `onDelete` 編譯相容性 |
| `src/components/sidebar/left/__tests__/SessionItem.closeFocus.test.tsx` | 對話清單「⋯」選單關掉後的焦點：焦點沒被移走或還在那一列裡（例如「⋯」）時回到那一列；選單淡出期間焦點已經移到輸入框時留在輸入框（Radix 的預設仍擋下）；選了重命名給改名輸入框；刪除要跳視窗時，選單完全關掉才開；還在問伺服器時說查詢中（ADR-0390） |
| `unit/lib/tree_history.test.ts` | `migrateFlatToTree`／`getLinearMessages`；含環路防禦（parent/children/self-loop 成環皆安全終止、正常深鏈不被誤砍）|
| `unit/hooks/useMediaQuery.test.tsx` | `useMediaQuery` 改訂閱 MediaQueryList `change`（非 window `resize`）：初值取自 mql.matches、change 更新、卸載移除監聽、query 變更重新同步 |
| `unit/ToolStepTracker.test.tsx` | HAX G11：記憶/檔案庫工具顯示「記憶：<query/path>」徽章、非記憶工具不顯示 |
| `unit/ContextMeter.test.tsx` | HAX G12：context % 標示點擊開啟說明面板（揭露載入則數/上限/滑動視窗），空對話不顯示 |
| `unit/connections.deepResearch.test.ts` | ADR-0087：`deepResearch` 旗標於 openai/anthropic 兩協定皆 threading 至 body `deep_research`（以 onBeforeSend 攔截斷言） |
| `components/setup/__tests__/SetupWizard.test.tsx` ⭐ | ADR-0118 首裝精靈殼層（第 1 步按下一步會先確認嵌入模型已下載，ADR-0314）：首步渲染、Next/Back 步進、第一步無 Back、× 觸發 `onClose`、可捲動 overlay + `m-auto` 卡片（高步驟仍可觸及）；ADR-0053 補記：`initialStepId` 從指定步驟開始（側欄「變更密碼」到管理員密碼）、找不到就從第一步；前進到「完成」時呼叫 `onStatusRefresh` 重讀狀態，其他步驟之間不重讀 |
| `src/components/setup/__tests__/SetupWizard.passwordRelogin.test.tsx` ⭐ | ADR-0053 補記（2026-10-23）精靈改完管理員密碼：真的 connections 配照後端規則的假伺服器（改密碼即撤銷所有舊卡）——改完顯示「請重新登入」、隱藏上一步與 ×、焦點在「前往登入」、記下接續第 3 步，沒有用失效的卡打後端；按「前往登入」才登出、登出中按鈕停用；改密碼的回應晚到、畫面已卸載時接續點照樣記下；改密碼失敗顯示原錯誤、不記接續點 |
| `src/components/setup/__tests__/SetupNoticesProvider.resume.test.tsx` ⭐ | ADR-0053 補記：重新登入後接續——同一位管理員且還有沒設定完的項目才開在記下的步驟並用掉接續點；都設好了不開並丟掉；別人的接續點不開不刪；非管理員不取；登入頁還沒有使用者時不取、狀態讀到才開；關掉後不再自己打開；前進到第 7 步會重讀狀態、顯示重讀後的結果 |
| `src/hooks/__tests__/useSetupResume.test.tsx` ⭐ | ADR-0053 補記：接續點存取——同一位使用者取得且取過就刪；別人的不取不刪；1 小時邊界、過期與時間在未來都整筆刪；能解析但格式不對（非物件、陣列、欄位型別錯、空編號、不存在的步驟）整筆刪；沒有紀錄時不寫不刪；登入頁只看不取；hook 在 user.id 出現或改變時取一次（登入、帶有效 session 重新整理都算），StrictMode 第二次讀不到不清掉已取得的步驟 |
| `auth/LoginSetupResumeNotice.test.tsx` ⭐ | ADR-0053 補記：登入頁有有效接續點時用 `role="status"` 說明「管理員密碼已更新」且不取走紀錄；沒有或過期時不顯示 |
| `src/components/sidebar/left/__tests__/SidebarSetupNotices.test.tsx` ⭐ | ADR-0053 補記（2026-10-23）左側邊欄的首次設定警告：出現條件對照表（只給管理員；臨時密碼兩張都出現；其他三種只出現設定警告；狀態沒讀到或全設好時不出現）；沒有警告或沒有提供者時完全不畫；密碼警告只有「變更密碼」、不能關；「變更密碼」打開精靈到管理員密碼步驟、「立即設定」從第一步，兩者都呼叫 `onAction`；「稍後」只隱藏設定警告，側欄重新掛上後仍隱藏；關掉精靈會重讀、問題處理好時警告消失；重讀中或重讀失敗保留上次的警告；提供者在有警告時也不在頁面上多畫東西（舊橫幅在最外層排成直欄的回歸） |
| `unit/LeftSidebar.setupNotices.test.tsx` ⭐ | ADR-0053 補記：兩個警告在左側邊欄裡、「新對話」按鈕上面；按警告的按鈕會呼叫 `onSetupAction`；側欄整欄可上下捲動、不橫向捲動，對話紀錄區有最小高度 |
| `src/components/layout/__tests__/MainAreaControls.test.tsx` ⭐ | 上導覽列拿掉後的主區角落按鈕（2026-10-28）：左側邊欄收起才有展開鈕；ADR-0053 補記：有首次設定警告時展開鈕上有紅點、名稱說明有設定警告，沒有時沒有紅點、名稱照舊；工具面板鈕的 `aria-expanded`／`aria-controls`；IDE 只有設定鈕（`aria-pressed`）；側欄剛收起而焦點掉在 body 或左面板裡時交給展開鈕，焦點在別處或一開始就收起時不搶 |
| `src/app/__tests__/page.desktop-layout.test.tsx` ⭐ | 桌面版版面接線（2026-10-28）：主區沒有 header、h1；左側邊欄收到 `onCollapse`、收合與展開呼叫面板，面板與記住的狀態不同步時按展開鈕直接校正；按鈕收起後焦點到展開鈕、面板掛上時自己同步狀態不移焦點（假 Panel 照套件在掛上時呼叫一次 onCollapse／onExpand）；工具面板鈕預設收起、按了打開，新產出物與模擬模式照舊自動打開；IDE 的設定鈕進設定頁、再按一次回對話 |
| `src/app/__tests__/page.setup-notices.test.tsx` ⭐ | ADR-0053 補記（手機版）：左側欄在 Sheet 裡時，按警告按鈕會把選單收起來（精靈才不會被 Sheet 擋住）；選單沒打開且有警告時選單鈕上有紅點與說明名稱，沒有警告時都沒有；手機版左側欄沒有收合鈕、畫面沒有桌面版的展開鈕（2026-10-28）；`app/layout.tsx` 在 `AuthGuard` 裡用 `SetupNoticesProvider` 包住頁面（源碼檢查） |
| `components/setup/steps/__tests__/Step1SystemHealth.test.tsx` ⭐ | ADR-0118 嵌入模型下載＋切換防呆（fail-loud）：ADR-0314 起模型未變更時先確認已下載（已下載直接前進、不切換；沒下載先下載並顯示進度；下載失敗、請求失敗或狀態回到 idle 時顯示錯誤與「先略過」），選單有中文推薦的 e5、設定寫 e5 時預選、舊安裝預選原本的模型；換模型下載失敗（含請求本身失敗）不給略過、失敗後改選別的模型略過按鈕消失；StrictMode 掛上兩次仍等下載完成；變更→下載完成→切換成功→前進；既有記憶需確認顯示警告且不前進，按「仍要切換」以 `force` 切換；下載失敗（status error）顯示錯誤且不前進 |
| `components/setup/steps/__tests__/Step3ApiKeys.test.tsx` ⭐ | ADR-0118 精靈金鑰輸入（永不回填＋不吞失敗，配合 fetchTouka 不 throw）：輸入框一律留空（含已設 anthropic）、有輸入成功→`POST /v1/config/env` 後 `onNext`、套用失敗（`res.ok=false`）不前進並顯示 detail、網路錯誤不前進並記 SSOT 錯誤、無輸入直接 `onNext` 不 POST；存好但還沒開始用時留在這一步說明，再按一次才前進、不重送 |
| `components/setup/__tests__/Step5DataPath.test.tsx` ⭐ | ADR-0118 雙欄位主機路徑（bug②）：資料目錄＋工作區根目錄兩欄位；皆空直接 `onNext` 不 POST、皆填成功→POST 帶 `data_path`＋`workspace_root`、僅填工作區則只帶 `workspace_root`、失敗（ToukaException 物件 detail）顯示 message 且不前進 |
| `src/components/settings/tabs/security/__tests__/RbacMatrix.test.tsx` ⭐ | 權限表示法 P3：原生工具／MCP／技能三軸皆有開放式 toggle；Owner `["*"] → [] → 明確清單 → ["*"]` 可逆；欄位隔離與不可變更新 |
| `src/components/dashboard/__tests__/HeartbeatWhitelist.test.tsx` ⭐ | ADR-0245：心跳白名單依後端有效能力列名單（靈魂經類型規則取得的也算）；授予／撤銷時覆寫以有效角色與能力為底，不把靈魂降級成 Base |
| `src/lib/__tests__/connections.auth-refresh.test.ts` ⭐ | ADR-0131：送出前 token 續期＋領卡防挾持——`isTokenExpired`（exp/skew/fail-safe）、過期先 `/auth/refresh` 再送、single-flight、auth 端點不遞迴、refresh 失敗保舊卡、已登入不採納 `X-New-Auth-Token`（未登入採納）、fetchChatStream ①②鏡像 |
| `src/lib/__tests__/connections.noSampling.test.ts`、`connections.apiError.test.ts` | ADR-0241：`fetchChatStream` 各分支不送 `temperature`（ollama 無 `options`）；非 200 丟帶碼的 `ToukaApiError` |
| `src/hooks/__tests__/useAgentBrainNotice.test.ts`、`src/lib/providers/__tests__/StreamRegistryProvider.brainNotice.test.tsx` | ADR-0241：`AGENT_BRAIN_NOT_SET` 跳通知、按鈕切到靈魂設定、其他錯誤照舊 |
| `src/components/settings/tabs/__tests__/HooksTab.test.tsx`、`src/components/settings/tabs/hooks/__tests__/HookRunsList.test.tsx`、`hook_draft.test.ts`、`src/hooks/settings/__tests__/useHooksSettings.test.ts` ⭐ | ADR-0292 Hook 設定頁：依伺服器給的已接線事件逐區顯示，只有看工具名稱的事件有比對規則；沒改過不能存、存出整份設定；command 填程式與參數、http 填網址與標頭（一行一個；參數原樣保留空白、只略過空行與 CRLF 的 `\r`，標頭值裡的冒號保留）；路徑被拒收時逐項列出原因；設定檔壞掉時提醒用的是上一份好的設定，讀不到時只顯示讀取失敗；資料層存檔帶載入時的 revision（沒有檔案時明確送 `null`），錯誤分成衝突、路徑、欄位與其他，存好但重新讀取失敗時留著剛存的內容與新的 revision；最近執行新的在前，無痕只顯示時間、事件與結果，http 顯示 HTTP 狀態 |
| `src/hooks/__tests__/useHookBlockNotice.test.ts`、`src/lib/__tests__/stream_tree.hookBlocked.test.ts`、`src/lib/providers/__tests__/StreamRegistryProvider.hookBlocked.test.tsx` ⭐ | ADR-0292 被 UserPromptSubmit hook 擋下的訊息：`HOOK_PROMPT_BLOCKED` 以專屬通知顯示擋下與理由（理由最多 2,000 字），其他錯誤交回呼叫端；`dropBlockedTurn` 把這則訊息和它的空回覆從樹裡拿掉（同一則訊息底下的其他分支保留，形狀對不上時不動）；擋下時照「後端沒存文字」的完成流程存回，用被擋文字建的標題換回去，並通知把文字放回輸入框；別處停止（`PROMPT_STOPPED`）時訊息留著、當成中止；其他錯誤照舊 |
| `src/hooks/__tests__/useOldHomeNotice.test.ts` ⭐ | ADR-0306：在舊家送出被擋（`SESSION_OLD_HOME_READ_ONLY`）時顯示「這是以前的家，要繼續請先設為家」的專屬提示並交回「已處理」，讓 `StreamRegistryProvider` 照 hook 擋下拿掉這一輪存回、放回文字；其他錯誤碼、沒有碼的錯誤都不顯示（`StreamRegistryProvider.hookBlocked.test.tsx` 有舊家擋下的案例：不跳連線錯誤） |
| `src/components/chat/__tests__/OldHomeNotice.test.tsx` ⭐ | ADR-0306：舊家唯讀畫面的「設為家」要先確認；按先不要之後焦點回到按鈕。 |
| `src/components/chat/__tests__/GenerationFailedNotice.test.tsx` ⭐ | 回覆失敗時講原因（路線圖第 8 項）：認得的代碼有翻譯，認不得或舊對話顯示原本那句；廠商原文當純文字。 |
| `src/lib/__tests__/failureDetailStore.test.ts`、`src/lib/providers/__tests__/StreamRegistryProvider.failureDetail.test.tsx` | 廠商錯誤原文只放記憶體、留最近幾則，不進對話樹（路線圖第 8 項）。 |
| `src/components/sidebar/monitoring/__tests__/FailedHandoversNotice.test.tsx` | ADR-0307：交接失敗三次的提示；沒有失敗就不顯示。 |
| `src/hooks/__tests__/useSystemMonitoring.failedHandovers.test.tsx` | ADR-0307：`/v1/stats` 的 `failed_handovers` 帶到畫面。 |
| `src/hooks/__tests__/useSystemMonitoring.cachePricing.test.tsx` | ADR-0311：`/v1/stats` 的 `cache_hit_rates`、`pricing` 帶到畫面；舊後端沒有這兩欄時是空的。 |
| `src/components/sidebar/__tests__/SystemMonitoringView.test.tsx` | ADR-0311：Token 用量區放了快取命中率與價目表資訊。 |
| `src/components/sidebar/monitoring/__tests__/CacheHitRates.test.tsx` | ADR-0311：快取命中率照靈魂與用途分列、沒有輸入顯示「—」、已知用途的名字。 |
| `src/components/sidebar/monitoring/__tests__/PricingNote.test.tsx` | ADR-0311：查證日期、自己改過價格的說明、用該家最高價估的模型、看不懂的資料不顯示。 |
| `ToukaIDE/src/__tests__/proxyError.test.ts` | IDE 顯示後端給的錯誤說明，沒有說明才顯示狀態碼。 |
| `src/hooks/__tests__/usePromptStoppedNotice.test.ts` ⭐ | ADR-0292：這一則在開始串流前被別處停止（`PROMPT_STOPPED`：另一個分頁或裝置、重置靈魂）時顯示一次停止的提示，不當成錯誤；其他錯誤碼、沒有碼的 API 錯誤、一般 Error 與使用者中止都不顯示（`StreamRegistryProvider.brainNotice.test.tsx` 也加了案例：交給停止通知時其他通知與網路錯誤都不顯示） |
| `src/components/settings/tabs/__tests__/AgentDataResetCard.test.tsx` | ADR-0113／ADR-0262：只列可重置的代理人；打字確認＋密碼前確認鈕停用、送出的 body 正確；打錯 ID 保持停用；`SYSTEM_BACKUP_FAILED` 時明講「快照沒做成、重置沒有執行」，其他錯誤照錯誤碼的訊息；ADR-0270 補記 +2（確認與完成畫面有「還有備份」提醒） |
| `src/components/settings/tabs/__tests__/AgentDataResetCard.oldConversations.test.tsx` | ADR-0390 決定 7：「連舊對話也清掉」預設不勾、送的和以前一樣（沒有這個欄位）、說舊對話會留著；勾了展開說明、送 true；和清除備份的勾互不影響；關掉再開要重新勾；結果照伺服器的報告說沒清、清掉了、沒清完（刪不掉、又搬進來、沒辦法確認），查看以前的結果也說得出來；本來就沒有東西的不說清掉了；DebugAgent 那次不寫這一行；後端不認得這個欄位（沒有錯誤碼的 422）說什麼都沒有重置、不說結果不明；兩語的說明不再寫「歸檔」 |
| `src/components/settings/tabs/__tests__/AgentDataResetCard.last.test.tsx` | ADR-0289（丙-5）：重置卡掛載時查一次最後結果並寫明靈魂與時間；idle 或查詢失敗不顯示；「結果不明」按查看結果換成同一個靈魂的報告且不跳通知；running／failed（含看不懂的錯誤碼）／interrupted 照實說；重啟過或別的靈魂說查不到；查詢本身失敗另一句；卡上的按鈕打開報告（含清除結果，標題與說明是看結果的版本）；卡上還在跑時同一個按鈕再查一次、重新查詢失敗時保留上一次查到的；按完成後重新查 |
| `src/components/common/__tests__/BackupRetentionNotice.test.tsx` | ADR-0270 補記 hist-bak a：兩語每句提醒都有、位置字樣（`.env`、`backups`、兩種快照檔名、`vault/core_memory_backups`）、不提 `WORKSPACE_ROOT` 與執行器；重置、清除連備份完成後、刪除、DebugAgent 各列哪些句子（DebugAgent 不提勾選、只有刪除寫「刪除前不會自動存快照」、清除完成後只講快照）。另 `AgentDataResetCard.scrub.test.tsx` V11（清除完整完成時改成只講快照的版本，沒完成時完整提醒）、`ScorecardPanel.test.tsx` +1；2026-10-27 補記 B05b：清除完成但有不在範圍的舊資料時用 `reset_scrubbed_partial` 版（照實說留在備份裡、列快照與升級備份、不叫人再勾選） |
| `src/components/layout/__tests__/SoulStudio.crud.test.tsx`、`SoulStudio.test.tsx` | ADR-0250 A1／A2；ADR-0262 +1（還有記憶時刪除被擋，toast 顯示先重置的引導、靈魂留在畫面上）；ADR-0270 補記 +2（刪除確認框與完成訊息提醒還有備份）：你指定的與目前在用的兩欄分開顯示，下拉的值是你指定的、只列一般模型；只改人格存檔送回你指定的（不是模型自己換的）；沒設時兩欄顯示翻譯過的未配置、佔位選項不能選；沒指定過時不顯示模型自己換過的說明；唯讀、編輯與建立表單都沒有取樣參數拉桿（安全設定保留，原本斷言建立表單有 Top K 拉桿的案例改寫）；建立表單的模型清單只列一般模型、預設第一個；ADR-0281 T2：唯讀頁只列勾了的工具、看不到的條目標「目前不在清單」，編輯與建立都用同一個勾選器、MCP 存 `伺服器/工具`、保留看不到的條目 |
| `src/lib/__tests__/soul_tools.test.ts`、`src/components/studio/__tests__/SoulToolPicker.test.tsx`、`src/hooks/__tests__/useSoulToolCatalog.test.ts` | ADR-0281 T2：tools_stats 轉成勾選清單（MCP 的值是 `伺服器/工具`、內建名稱照舊、不列名稱含斜線的、配套對照表、缺欄位不出錯）；舊長名算勾了、取消時兩種寫法一起拿掉；看不到的條目保留、只有純名稱算對不到的舊短名；配套只跟著勾了的工具；勾選器勾 MCP 存 `伺服器/工具`、看不到的條目要自己按才拿掉、唯讀只列勾了的、配套標「隨 execute_command 一起開」且不能單獨取消、讀取中與讀不到時不標「不在清單」也不給改、空清單提醒（讀不到時也提醒）、`constructor` 這類原型名稱不崩潰；hook 換連線不給別的連線的清單、分得出讀完與讀不到 |
| `src/components/layout/__tests__/ModelStudio.test.tsx` | ADR-0250 A2（新檔；ADR-0254 H10 +1）：沒有 Temperature／Top P／Top K 拉桿與推理參數區塊；存檔照原值送回三個取樣欄位；還沒有自訂模型、或已存的沒有基礎引擎時用清單第一個一般模型，已存的照原值保留；基礎引擎下拉不列代理、human 與舊靈魂路由（和靈魂頁同一個 `isSelectableBaseModel`）；ADR-0254 H12 補記：改名回 500 不再對新 ID 存檔；改名成功、存檔失敗後重試不再送一次改名，沒存的修改還在，之後刪除刪的是新 ID；刪除失敗時模型留著，回 404 照樣拿掉；沒存過的新模型不送刪除 |
| `src/components/dashboard/__tests__/EnvSettings.test.tsx` | ADR-0254 H1（+4）：還原送出後先查 `GET /v1/system/restore/status`——失敗跳錯誤、不重整、回到備份清單；還在跑先不重整、5 秒後再查、伺服器重啟後才重整；成功重啟（`idle`）或查不到照舊重整、不跳錯誤（`it.each` 兩個）。其餘為既有的備份、排程與還原確認案例 |
| `src/components/settings/__tests__/searchIndex.test.ts` | 設定搜尋（ADR-0254 N1 +1）：每筆索引的分頁與翻譯 key 合法；本地化 label／中文與英文關鍵字命中、label 命中排在 keyword 前、多個詞要都命中；空查詢與沒有符合回空；非 admin 查不到 admin 專用設定；取樣參數條目已拿掉，搜溫度／Top P／Top K 找不到、兩語翻譯也刪掉 |
| `src/components/settings/tabs/__tests__/ModelsTab.test.tsx` | ADR-0250 A2：刪掉參數面板的案例（面板本身刪除，ADR-0111 Phase 2）；新增 `params_editable` 的原生模型也沒有參數鈕與滑桿、啟用與隱藏照常 |
| `src/lib/providers/__tests__/ModelProvider.test.tsx`、`ChatProvider.defaultModel.test.tsx` | ADR-0250 A2：`pickDefaultModel` 跳過代理、未啟用、隱藏、離線，回第一個可用的一般模型，都不可用回 undefined；ModelProvider 初值空字串、清單載入後才選、已選的不被蓋掉、沒有可用的維持空字串；ChatProvider 開新對話時選的是靈魂而只剩代理模型就不切換也不通知，有一般模型才換並提示，選的是一般模型不動；e2e-hooks-flake：`modelsStatus` 初值 loading、讀到 ready、第一次就 401 或連不上 failed、讀到過後重抓失敗仍 ready 且清單不清，登入狀態變動回到 loading 並清空，換身分前的舊結果（成功或 401）晚到、或回應到了內容還在讀時換身分，都不改狀態、清單與選擇，換身分後重抓失敗是 failed |
| `src/hooks/settings/__tests__/useSecuritySettings.test.ts`、`src/components/settings/tabs/security/__tests__/AutonomyBudget.test.tsx` | ADR-0371：審查員與預算那兩區存檔時不送放寬開關（舊分頁不會把關掉的又打開），畫面上的開關值留著；要改開關的那一區，打開的只送這個分頁改過的、關著的每次都送（舊分頁看到關、按儲存就真的關），存失敗的下次再送 |
| `src/components/settings/tabs/security/__tests__/AutoReviewerSettings.test.tsx`、`src/hooks/settings/__tests__/useAutoReviewSettings.test.ts` ⭐ | ADR-0246 U2c-6 審查員選單：選項只來自 `/v1/autonomy/reviewer-models`、預設未設定、建議值不自動選、選擇寫回 `auto_review.model`（選「未設定」存空白）、已存模型沒金鑰時警告、清單空／載入失敗提示、格式不對不採用；說明文字兩語照核定原文且不含任何廠商名稱，也不再提無痕（U2c-9） |
| `src/lib/providers/__tests__/ChatProvider.authLevel.test.tsx`、`src/components/chat/__tests__/ToolApprovalCard.test.tsx`、`src/lib/__tests__/stream_tree.approval.test.ts`、`src/lib/__tests__/heartbeat_mode.test.ts` ⭐ | ADR-0246 U2c-6：非授權者選 Auto／YOLO 存檔後立即顯示後端實際存下的 Manual 並提示（存檔失敗或選 Manual 不重讀）；新對話還沒有 `agent_id` 時切模式只在選的是靈魂才一起帶上、選一般模型不綁、已綁靈魂的不改，先切模式再選靈魂不被拉回、沒有訊息的對話換模型不被拉回、有訊息的照舊還原；空對話換模型後送出前先重綁並顯示後端存下的模式、存檔失敗不送出（R-2c）；無痕對話模式選單鎖定顯示 Manual、不能切換並說明原因（`tests/unit/AuthSwitcher.test.tsx`；U2c-9 說明改成「無法追溯」兩語同步），無痕對話要設成 Auto／YOLO 時留在 Manual、不存檔並提示原因（U2c-9）；審批卡顯示審查理由與「只有你能核准」、事件欄位解算後保留、型別不對不顯示；心跳 safe→Auto、full→YOLO、看不懂（含 `constructor`）→Manual；另 HeartbeatScheduler、AddConnectionForm（直連標示）、SecurityTab、error_handler（1118～1120 翻譯）各補案例 |
| `src/components/chat/__tests__/ToolApprovalCard.test.tsx`、`src/lib/__tests__/stream_tree.approval.test.ts`（隔離標示）⭐ | ADR-0272：`isolation` 解析（沒帶或 null 照舊、看不懂的層級當 none、fallback 只在 none 保留、features 名稱清單或物件、解算後保留）；`landlock`／`executor` 不顯示標示；「隔離降級」中性開頭與依 `tcp`／`signal` 接的尾句（沒有 `tcp` 時不寫「核心太舊」：網路設定不安全也會沒有 `tcp`）；「未隔離」寫影響範圍；看不懂時批准停用；每個原因碼兩語都有說明（含 `net_tcp_fastopen`、`net_mptcp`，附原生 Linux 改主機 sysctl 的一句）、細節專屬說明優先、未知代碼退回「原因：{code}」；核准 none 卡送回 `isolation_ack`，其他卡與拒絕不帶 body |
| `src/components/chat/__tests__/IsolationNotice.test.tsx`、`src/components/sidebar/__tests__/IsolationBanner.test.tsx`、`SystemNoticeBar.test.tsx`、`src/lib/__tests__/SystemStatusContext.systemNotices.test.tsx`、`src/components/sidebar/left/__tests__/SidebarIdentity.systemWarning.test.tsx`、`unit/RightSidebar.isolationBanner.test.tsx`、`unit/RightSidebar.systemNotice.test.tsx`（C2-2）⭐ | ADR-0272（`stream_tree.approval.test.ts`、`unit/LeftSidebar.memoryWarning.test.tsx` 也各加了 C2-2 的案例）：卡片的主句、原因子句順序、結尾、原因行與補救（執行器降級、綁專案加網路設定不安全、讀不到連線設定、溢位、`interpreter_untrusted`），覆寫的服務依 `expected`；`stream_tree` 保留執行器去處與文案事實、型別不對的丟掉；缺漏或非物件的 MCP 計數不顯示橫幅；隔離橫幅在低於預期、埠沒擋、自癒額度用完時出現，`denied_burst` 不顯示；系統提示列與左側警示標記只看 `system_notices` |
| `src/hooks/__tests__/useChatStream.incognito.test.tsx` ⭐ | ADR-0131（L3）：無痕旗標＝清單 ∪ 誕生登記——session 被 refresh 洗掉時 `isIncognitoSession` 兜底仍送 `incognito: true`；一般 session 不誤標；ADR-0348 修訂 B2：點擊送出把 `skipArtifactChecks` 交給 `startStream`，平常不帶 |
| `src/lib/providers/__tests__/SessionListProvider.syncSession.test.tsx` ⭐ | ADR-0131（L4）：syncSession 失敗可見化——4xx `logSSOTError`＋toast（固定 id）、網路例外同、2xx 不吵、無痕不發 POST（ADR-0086 收口鎖）；ADR-0301：設家時還在路上的保存與五種單筆讀取回來後，新家都留著 |
| `src/lib/providers/__tests__/SessionListProvider.refreshMerge.test.tsx` ⭐ | ADR-0131（⑤b）：refreshSessions merge——本地無痕不被整批覆蓋洗掉、updatedAt desc 排序、後端仍為 persisted 權威、同 id 以本地無痕為準、回傳值維持後端清單 |
| `src/components/settings/tabs/mcp/__tests__/McpFeatureExplorer.test.tsx` ⭐ | ADR-0203 P5：未支援 feature 不顯示；resource URI 原樣交後端 read 並渲染安全文字；prompt arguments 只送字串且 preview 固定顯示 untrusted 警告 |
| `src/hooks/settings/__tests__/useMcpOAuth.test.ts` ⭐ | ADR-0206 P8-A：exact server status、popup origin/source/shape/operation 驗證、popup blocker fail-loud、duplicate connect 取消舊 flow，且 browser storage 零殘留。 |
| `src/components/settings/tabs/mcp/__tests__/McpOAuthStatus.test.tsx` ⭐ | ADR-0206 P8-A：auth_required／connected UI、disconnect 與 popup blocker 可見錯誤。 |
| `src/components/settings/tabs/mcp/__tests__/McpOAuthSelection.test.tsx` ⭐ | ADR-0206 P8-A：只顯示後端投影的可信 issuer，回傳 exact 值。 |
| `src/hooks/settings/__tests__/useMcpWorkloadOAuth.test.ts` ⭐ | ADR-0207 P8-B：credential secret 只存在單次 PUT body、不進 hook state；owner delegation URL encode且 payload 不含 source grant identifiers；recovery 只經明示 POST retry。 |
| `src/components/settings/tabs/mcp/__tests__/McpWorkloadAdminPanel.test.tsx` ⭐ | ADR-0207 P8-B：client ID/secret 使用 password 欄位，成功或失敗都在 finally 清空。 |
| `src/components/settings/tabs/mcp/__tests__/McpOwnerDelegationPanel.test.tsx` ⭐ | ADR-0207 P8-B：owner 只提交 exact installation/tool/scopes/expiry，來源 profile/grant 由 server 推導。 |
| `src/components/settings/tabs/mcp/__tests__/McpServerForm.test.tsx` ⭐ | ADR-0207 P8-B：編輯/存檔保留 auth、workload authority、protocol、capability 與 security policy欄位，不被 transport 表單重建洗掉。 |
| `src/components/sidebar/__tests__/MemoryNoticeBar.test.tsx`、`unit/RightSidebar.memoryNotice.test.tsx` ⭐ | ADR-0253 記憶提示列：資訊級平靜顯示、不是 alert、不用 destructive 色；警告級是 alert、顏色和降級橫幅相同；沒有提示或看不懂的代碼不顯示；右側欄各分頁都顯示提示、資訊級不產生 alert |
| `src/lib/__tests__/SystemStatusContext.memoryNotices.test.tsx` ⭐ | ADR-0253：合法的 `memory_notices` 原樣帶出；沒有這個欄位當成沒有提示；不是陣列、缺代碼、空代碼、`null` 等格式不對的略過，狀態判斷不變；看不懂的等級當資訊級、不合法的 `count` 丟掉；記憶系統降級時提示照留 |
| `src/lib/__tests__/memoryNotices.test.ts`、`src/components/sidebar/left/__tests__/SidebarIdentity.memoryWarning.test.tsx`、`unit/LeftSidebar.memoryWarning.test.tsx` ⭐ | ADR-0253 左側警告標記：`hasMemoryWarning` 只在有警告級提示時為 true（只有資訊級、空陣列、undefined 都是 false）；`SidebarIdentity` 有警告時顯示帶 `aria-label` 與 tooltip 的標記，沒有時不顯示；`LeftSidebar` 依 `SystemStatusContext` 的提示決定要不要標記 |
| `src/hooks/__tests__/useLegacySync.test.ts` ⭐ | ADR-0253：後端回錯誤狀態、或 200 但 `status` 不是 success 時不顯示同步成功；只有真的成功才顯示一次成功；讀統計失敗時顯示錯誤、不默默略過 |
| `src/components/sidebar/__tests__/MemoryNoticeBar.schema.test.tsx` ⭐ | ADR-0256 記憶庫結構提示：5 個結構代碼都顯示成翻譯過的警告（`role="alert"`、和降級橫幅一樣醒目）；5 個代碼都有英文訊息 |
| `src/components/dashboard/__tests__/VaultDashboard.listError.test.tsx`、`VaultDashboard.test.tsx` ⭐ | ADR-0256 記憶寶庫列表讀取失敗（新檔）：顯示錯誤、不顯示成空的記憶寶庫，並叫側欄重抓記憶提示；權限不足照錯誤原文顯示、不叫人看側欄。既有的 `VaultDashboard.test.tsx` 只補 `useSystemStatus` 的替身 |
| `src/lib/__tests__/session_tree.test.ts`、`src/hooks/__tests__/useSessionTreeState.test.ts`、`src/hooks/__tests__/useSessionTreeKeyboard.test.tsx`、`unit/SessionTree.test.tsx` | 對話清單：靈魂資料夾分組（不分大小寫、`toukasoul:`、舊前綴、別名、清單讀不到時只信前綴與家）、「設為家」規則與後端相同、先列 5 筆且開著的不收；收合狀態各帳號分開、只有無痕的資料夾不寫瀏覽器；鍵盤只算一個 Tab 站、方向鍵與左右收合、Shift+F10、輸入框與 portal 選單的按鍵不動清單、列消失時焦點交給同位置 |
| `src/lib/providers/__tests__/ChatProvider.setHome.test.tsx` | 設家與取消家：後端只收正式靈魂 ID；舊家是前綴或正式 ID 都算同一個靈魂、別的靈魂的家不動；沒綁模型不送請求；後端拒絕時畫面不動 |
| `src/lib/providers/__tests__/ChatProvider.touchPort.test.tsx` | ADR-0348 修訂 B2：ChatProvider 接上點擊的送出口——你自己送出成功才把連續點擊次數歸零、沒送出去不歸零，送出進行中涵蓋到 startStream 回來；開放的家對話裡 `sendFixed` 走 handleSendStream，不帶附件、不動輸入框、帶 `skipArtifactChecks` |
| `src/lib/providers/__tests__/ChatProvider.queuedFile.test.tsx` | ADR-0154（2026-12-26 修訂）：帶著檔的一句沒存成就不送，排隊的字接回輸入框（切走了就放進那段的草稿）；被 hook 擋下的也一樣；一個檔正在存時別段對話不帶它；登出或換帳號後才存完的不送、不放回 |
| `e2e-real/refresh-sessions.spec.ts` ⭐ | ADR-0334 實際驗證：兩個瀏覽器環境登入同一帳號，各自重新整理、輪流續期都還在登入狀態；session-revoke：那一處重新登入後的舊卡打兩個登出端點都沒效果（專用帳號）、選單「登出」只登出這個瀏覽器、「登出所有地方」兩邊都登出且登入頁寫已登出所有地方、這處已失效時登入頁說沒辦法確認（ADR-0334 修訂、ADR-0336）；ADR-0144 修訂：登出後馬上換帳號，上一個帳號晚到的 401 不會把新登入踢出去 |
| `src/hooks/__tests__/useArtifacts.order.test.ts` | artifact-feedback PR 1：真的 store 加真的擷取——成品舊的在前、每個記著來源回覆、不同回覆一字不差各留一個；回覆結束停在這則回覆的成品、其他重新擷取保留使用者選的、同內容但別則回覆不算原本那個；ADR-0348 修訂 B1：成品記著自己的對話（對話不同不算同一個、萬用鍵、擷取與串流中都帶對話） |
| `src/hooks/__tests__/useArtifacts.avatar.test.ts` | ADR-0351 PR 4：真的 store——家對話的形象另外放、不在清單裡；新出現或換對話時選它、重新擷取不洗掉、回覆結束指定的成品出現才改選、換版本選著就選著、清掉時改選最新的、一般清空留著、換帳號後端清掉。 |
| `src/hooks/__tests__/useAvatarSource.test.ts` | ADR-0351 PR 4：設定或清掉形象來源——PUT 帶正式靈魂 ID 與專案、DELETE 帶 agent；成功提示並叫形象重讀；被拒照錯誤碼與原因代碼說、沒錯誤碼說系統錯誤；連不上記 log；沒登入不送。 |
| `src/hooks/__tests__/useAvatarSync.test.ts` | ADR-0351 PR 4：形象同步——只在家對話（非舊家、非無痕）讀、靈魂用正式 ID；清單與圖交給成品清單；任何對話的工作結束帶 since、重新載入不帶；只抓沒抓過的圖、同時剛好 4 張、只收合約列的圖片類型；圖片 409 不帶 since 重抓一次、429 等一下再試（清單也是，一直忙留著形象）、抓不到的記張數、略過的檔案記個數與原因；網路錯留著形象；重新載入補到圖節點就換；沒設不算問題、讀不到記原因；換對話先清、舊請求中止、晚到的不用；換帳號後端快取不帶過去、讀到一半晚到的圖不寫回快取；檢視綁在讀到形象的帳號。 |
| `src/lib/avatar/__tests__/avatarView.test.ts` | ADR-0351 PR 4：記住的檢視只收固定三個欄位、範圍內的有限數字；鍵分帳號、後端、靈魂，讀回再驗；送圖與記住檢視的訊息格式；形象的合成節點。 |
| `src/lib/avatar/__tests__/avatarHelper.test.ts` | ADR-0351 PR 4：框裡的小幫手——只有形象框有 `onAssets`、`saveView`、`toukaView`；圖只收 parent、這個 nonce、Blob，只收第一次；監聽出錯不影響其他的；saveView 送不出去不讓成品出錯；React 文件的順序。 |
| `src/components/artifacts/__tests__/ArtifactView.navigation.test.tsx` | artifact-feedback PR 1：成品區下方「較舊／較新」和編號同方向、兩端灰掉的條件、面板按鈕不再寫死英文；ADR-0351 PR 4：選著形象時編號「-」、「較新」回到最新的成品，只有一個成品也回得去 |
| `src/lib/artifacts/__tests__/sandbox.reactImport.test.ts` | ADR-0114 修訂：框裡的 `require` 只在名稱完全是 `react` 時交出 React，其他名稱（含 `react-dom`、`react/jsx-runtime`）照舊丟「不支援匯入」，React 沒載入丟 runtime 錯誤 |
| `src/lib/artifacts/__tests__/renderCheck.test.ts` | ADR-0339：框送來的訊息格式（別的 nonce、頻道、run 不收）、狀態只由問題清單推出、換頁判斷、時間常數的關係、送出上限與 code point 截斷（很長的文字只拆前段）、問題陣列先截再挑字串、run 太長不收 |
| `src/lib/artifacts/__tests__/checkReporter.test.ts` | ADR-0339：在測試裡跑一次框裡的回報程式——先送「我在」（run 長度固定）、load 之後回報、記錯誤／Promise 拒絕／React 錯誤顯示器／被擋資源只記主機名稱、去重與上限；兩種預覽文件都放在成品程式之前；ADR-0348：`window.toukaChat` 先給一次目前的值、只認 parent／nonce／名單內的值、一個監聽出錯不影響其他（錯誤留到下一個 task 再丟）、是可重設的一般屬性，文件順序是 CSP、`toukaChat`、回報程式、成品程式；修訂 B2：`touch(part)` 把頻道、nonce、部位字串送給 parent（目標 `*`） |
| `src/lib/artifacts/__tests__/renderCheckResults.test.ts` | ADR-0339：結果只放記憶體，只附前一則 assistant 回覆的結果、照記下的順序、同一個成品覆蓋；被停止、出錯、前面不是 assistant、群聊、無痕都不附 |
| `src/hooks/__tests__/useArtifactExtractor.scope.test.ts` | ADR-0339：換帳號、換後端時清掉記憶體裡的預覽結果，同一個帳號重新擷取時保留 |
| `src/components/artifacts/__tests__/CheckedFrame.test.tsx` | ADR-0339：預覽框只收自己那個框與這個 nonce 的回報、逾時是沒能檢查、多一次 load 沒有新的執行是換頁（移除框、記成中性）、成品自己重新載入與 FIT／SIZE 不算、串流中不判斷、解析時就跳走是已知限制；每次執行只收第一則回報、一直送新的「我在」就放棄（之後也不判斷換頁，等待中的換頁判斷也取消）；ADR-0348：「我在」之後才送對話狀態（目標 `*`）、值變了重送、沒變不送、load 沒跟上就停、新的「我在」再送、換文件與超過上限也停；B1：成品不是目前對話的不送 |
| `src/components/artifacts/__tests__/CheckedFrame.touch.test.tsx` | ADR-0348 修訂 B2：預覽框的點擊——開關預設關、對話不開放或成品不是目前對話或還沒綁節點時沒有開關、變成不開放時關掉；真人點擊停手 1.5 秒合成一則、被拒的不重設計時；不像真人（含焦點是框自己搶到的）或上層自己剛有操作、別的框、`liveRun` 不在、在想、剛回完都不收，離開待機取消那批、合併中換文件或卸載也不送；冷卻期（送不出也算）；送出前送出進行中、換對話、插話排著、變成不開放都放棄（計時器在重畫前到點）；每分鐘上限與提示、連續 5 則自動關、分頁到背景關；2026-12-08：只差焦點不是真人點進框時提示、收下時清掉，其他原因與前面幾關（開關、剛回完、冷卻）不提示，切換開關、換成品與對話變成不開放時清掉 |
| `src/components/artifacts/__tests__/AvatarBar.test.tsx` | ADR-0351 PR 4：形象列——沒有形象也沒有問題時不出現；切到形象、重新載入；說明另起一行，抓不到幾張與略過幾個檔案（原因代碼、不帶名稱）一起說；讀不到時也出現、說原因。 |
| `src/components/artifacts/__tests__/CheckedFrame.avatar.test.tsx` | ADR-0351 PR 4：形象框——「我在」之後送一次圖、成品重新執行時再送；檢視只收這個框、這個 nonce、「我在」之後、合格的，停手一秒只存最後一次、送來時就定好存到哪裡；存檔不換框的內容，卸載前照存；一般成品不送圖不收檢視。 |
| `src/components/artifacts/__tests__/TouchSwitch.test.tsx` | ADR-0348 2026-12-08 修訂：開關列用真的翻譯——提示整行顯示不截斷、放在常駐的 live region、取代說明，說明最多兩行、全文在 title；秒數、每分鐘次數、連續次數由程式帶進翻譯（zh-TW、en 都不寫死） |
| `src/lib/artifacts/__tests__/emotionTag.test.ts` | ADR-0348：回覆裡的情緒標籤——六個中文名與英文別名（不分大小寫）、取最後一個、名單外與物件原型上的名字不理、程式碼區塊與行內程式碼與 `<touka_artifact>` 裡的不算 |
| `src/lib/artifacts/__tests__/chatSignal.test.ts` | ADR-0348：對話狀態與表情——待機、在想（含只有思考）、在回覆；表情跳過正在串流的那則；停止看已出的一半、出錯沒標籤是平常；中段切版本後取畫面最下方那則；內容不是字串不丟錯；送給框的訊息格式 |
| `src/hooks/__tests__/useChatSignal.test.ts` | ADR-0348：ChatProvider 寫的 store 跟著送出狀態、切對話、hook 擋下回到上一則；值沒變不寫 |
| `src/lib/artifacts/__tests__/chatTouch.test.ts` | ADR-0348 修訂 B2：點擊訊息只收這個頻道、nonce、名單內的部位（2026-12-08 起 17 個；舊名不收、收下的部位照名字合在一起記次數；原型上的名字與非字串不收；程式裡的名單（讀原始碼）與兩個語言檔的部位鍵剛好是這 17 個）；合句照第一次點的順序、每個部位最多 9 下；真人判斷（含上層自己最近有操作不算）；只差焦點進框時的提示判斷與邊界、給人看的秒數不短於門檻；滑動時間窗；開放的對話（家對話、模型是這個靈魂、Manual 或 Auto、沒開深入研究與 MCP 動態掛載；子對話、舊家、無痕、群聊、YOLO 不開放） |
| `src/hooks/__tests__/useChatTouchPort.test.ts` | ADR-0348 修訂 B2：ChatProvider 給點擊的送出口——照目前對話算開不開放、卸載收回；`sendFixed` 不帶附件、不動輸入框、帶 `skipArtifactChecks`，送出進行中涵蓋到送完、不歸零連續次數；不是目前對話、正在送、送出進行中、插話排著、YOLO、深入研究、MCP 動態掛載都回 false；打字送出的旗標丟錯也收回；上層的鍵盤、輸入法、滑鼠、指標、觸控都記下時間；上層失去焦點時有真人操作、上層 5.5 秒內沒操作才記下焦點進了哪個框，回到上層就清掉 |
| `tests/unit/connections.artifactChecks.test.ts` | ADR-0339：`artifact_checks` 兩種協定都只送給 Touka 後端，直連其他廠商不帶 |
| `e2e-real/artifact-panel.spec.ts` ⭐ | artifact-feedback PR 1 實際驗證：`import React, { useState }` 的計數器真的掛上去、按得動；第二個成品出來後停在「2 / 2」、較新灰掉，按較舊回到「1 / 2」 |
| `e2e-real/artifact-checks.spec.ts` ⭐ | ADR-0339 實際驗證：一則回覆裡五種會出問題的成品（網頁丟錯、React 匯入 recharts、流程圖語法錯、外部資源被擋、框自己換頁）逐一顯示後送下一則，假模型收到的最後一則 user 有 `<artifact_checks>` 列出這五種；第一輪不附 |
| `e2e-real/artifact-game.spec.ts` ⭐ | 遊戲開發彩排前的實際驗證：成品區裡一個完整文件形狀的小遊戲（假模型回覆）畫布在動（格數增加、像素改變）；切到原尺寸後，還沒點預覽時按鍵留在 Touka 頁面、遊戲收不到，點一下預覽之後按鍵只進遊戲、Touka 頁面收不到；空白鍵不讓框捲動（按遊戲不擋的 PageDown 當反向對照，等捲動停了只捲約一頁）；中途框沒有重掛；重新整理後打開成品區、點一下還能玩；codeblock-collapse：對話裡的 `game.html` 是收起的，預覽照樣用全文 |
| `e2e-real/code-fold.spec.ts` ⭐ | codeblock-collapse 實際驗證：短區塊沒有按鈕；60 行的區塊只到第 15 行、按鈕寫「展開（共 60 行）」；收起時按複製拿到全部 60 行（讀剪貼簿）；展開看得到最後一行；在區塊底下用鍵盤收起（下面還有很多段文字）後回到收起、焦點還在按鈕上，空白鍵再展開（收起後畫面停在區塊後面的內容是已知限制，不檢查按鈕在畫面內）；重新整理（淺色）後回到收起；深淺色截圖。捲出畫面再回來還記得展開由 `CodeBlock.test.tsx` 的重新掛載測試負責（直接設捲動位置在實際驗證不穩） |
| `e2e-real/chat-signal.spec.ts` ⭐ | ADR-0348 實際驗證：成品用 `toukaChat.onState` 顯示狀態——回完是 `idle/happy`、扣住模型時是 `thinking/happy`（第一則小標記還在）、第二則沒有新成品時框不換變 `idle/shy`、切程式碼再切回預覽後重送；回覆下方有「表情：開心」「表情：害羞」 |
| `e2e-real/chat-touch.spec.ts` ⭐ | ADR-0348 修訂 B2 實際驗證：家對話的成品——其他條件都成立、只有開關關著時點了不送；只按開關、框每秒搶焦點自己點、搶到焦點後按鍵都不送（框彈回再搶時不提示，直接按鍵時出提示，提示不截斷、自己一行、預覽沒被壓扁）；剛打開開關就點不送也不提示，等過有效期再點才提示；停掉自動、點回頁面、過了有效期點頭 3 下手 1 下，送出「（摸了摸妳的頭 3 下，又握了握妳的手）」、提示消失，假模型收到的那則沒有 `<artifact_checks>`；回完框自己補點不送；打字後過了有效期再點，輸入框的字還在；扣住模型時點了不送、回完也不補送；切程式碼再切回預覽開關關掉 |
| `e2e-real/avatar-source.spec.ts` ⭐ | ADR-0351 PR 4 實際驗證：家對話的形象——圖片在沙盒框裡載得出來（blob:null）、畫進 canvas 讀得到顏色、點部位送一句固定的話、只換圖或改程式都更新（換圖時點擊開關關掉）、缺的圖補到後重新載入就換上、記住的檢視重新整理後還原、框自己換到外部網址被頁面的 `frame-src` 擋下（假的外部網站一次都沒被連到，ADR-0337 修訂）。形象的兩個端點用攔截回假資料（專用空間要隔離執行器，沙盒沒有），後端行為由 `test_avatar_source_security.py` 擋。 |
| `src/hooks/__tests__/useProjectReviewerRules.test.ts`、`src/components/projects/__tests__/ProjectReviewerRules.test.tsx` | ADR-0340 E3 給審查員的規則：讀、存、匯入的請求路徑（專案編號經過編碼）與失敗時帶回的錯誤碼；沒有專案不送請求；匯入只放進欄位、不存，拿掉看不見的字元時提醒幾個；沒改過或超過上限不能存；不能改的人只能看；讀不到時整區不顯示 |
| `e2e-real/other-port.spec.ts` ⭐ | ADR-0337 實際驗證：同一台電腦另一個埠（主機名稱和後端相同）的網頁讀不到登入卡；用 no-cors 送續期、登出、登出所有地方之後續期卡沒變；把 Touka 框起來時，正式標頭（serve.json）讓瀏覽器直接擋下、模擬開發模式（不帶標頭）只看到 FrameGuard 的提示，兩種卡都沒變；最後重新整理 Touka 仍是登入狀態（專用帳號） |
| `src/lib/__tests__/git_display.test.ts`、`src/hooks/__tests__/useProjectGit.test.ts`、`src/components/git/__tests__/DiffViewer.test.tsx`、`src/components/projects/__tests__/GitPanel.test.tsx`、`src/components/layout/__tests__/ProjectBranchChip.test.tsx` | ADR-0341 PR 2 專案的 git 畫面：不可印的字跳脫、同一個網址不重疊、忙碌保留舊結果、回合結束重讀；diff 對話框的隱藏／二進位／太大／之後又改過與失敗說明；側欄分組、點檔名用原路徑開 diff；頂列「專案名・分支」、worktree 標記、推到 main 的提醒 |
| `e2e-real/git-view.spec.ts` ⭐ | ADR-0341 PR 2 實際驗證：沙盒裡用真 git 建 repo，頂列寫分支、側欄列 commit（改變方向的字跳脫）與改動、點檔名看 diff、`.env` 不顯示內容、送一則之後側欄自己重讀 |
| `e2e-real/project-page.spec.ts` ⭐ | 遊戲彩排後小修正的實際驗證：同一頁不重新載入，新增專案後聊天頂列看到名字、編輯改名與換資料夾後跟著變、刪掉對話綁的專案之後下一則照樣送得出去；12 個專案、桌面與手機寬度，從最下面那張按編輯，表單在畫面裡 |
| `src/lib/chat/__tests__/turnFiles.test.ts`、`src/components/chat/__tests__/TurnChangesCard.test.tsx` | ADR-0341 PR 3 回合卡片：事件形狀驗證（和後端同一套）、存進節點、過 SSE 白名單、不送給模型；卡片列檔與行數、點檔名帶回合開始的 commit 與結束的內容編號、另一個 repo、名稱不安全與沒有專案編號的不能點、沒有內容資訊的檔和 HEAD 比、各種說明（HEAD 換了、N 個以上、英文單複數）、形狀不對不畫 |
| `e2e-real/turn-card.spec.ts` ⭐ | ADR-0341 PR 3 實際驗證：沙盒裡用真 git 建 repo，靈魂（假模型）經核准改專案裡的檔，回覆下方列出那個檔與行數、點開看這一回合的 diff、重新整理後還在、什麼都沒改的回合不出卡片 |
| `src/lib/__tests__/connections.logout-scope.security.test.ts` | ADR-0336 兩種登出的連線層：預設只登出這裡、換後端打登出所有地方且舊後端 404 時改打舊登出、其他錯誤不改打；`logoutEverywhereTouka` 四種結果、只有成功與失效清卡、讀內容時逾時算不確定、10 秒上限、算認證端點（不先續期）、送出中重新登入或換後端時不清卡 |
| `src/contexts/__tests__/AuthContext.logout-everywhere.test.tsx` | ADR-0336 `AuthContext.logoutEverywhere`：這次清了卡才回登入頁並留結果（`logoutNotice`）、失敗與不確定留在原畫面、送出中按了登出又開始登入時不中止那次登入、下一次登入與一般登出清掉結果 |
| `auth/LoginLogoutNotice.test.tsx` | ADR-0336 登入頁顯示「登出所有地方」的結果：成功、這處本來就失效兩種說法（提示會隨 Toaster 卸載，ADR-0297 決定 8），沒有結果時不顯示 |
| `auth/RegistrationClosed.test.tsx`、`src/components/settings/tabs/__tests__/RegistrationCard.test.tsx`、`GeneralTab.profile.test.tsx` | ADR-0381 自己註冊的開關：關著時登入頁與註冊頁改說找管理員、還不知道時照舊、註冊失敗的各種原因、設定頁的開關存得住與存不了、存的時候再按不重送、重讀到就照伺服器的、後端是舊版時不顯示；個人資料只送改過的欄位、太長的原樣送出 |
| `src/components/security/__tests__/FrameGuard.test.tsx`、`src/lib/__tests__/framed.test.ts` | ADR-0337 不讓框住：被框（不分來源）時只顯示提示，底下不畫、不掛上（所以不續期；有沒有打後端由 `e2e-real/other-port.spec.ts` 比對續期卡證明）；沒被框時照常；`isFramed` 看自己是不是最上層 |
| `tests/unit/serveConfig.test.ts` | ADR-0337 `public/serve.json`：用 `serve` 自己的 Ajv 與 schema、同樣的選項檢查格式（寫錯 `serve` 會結束、網頁容器一直重啟），並釘住所有回應帶 `X-Frame-Options: DENY` 與 `frame-ancestors 'none'; frame-src 'none'`（後者 2026-12-08 起，框不能換網址；實際驗證的網頁伺服器照這份加標頭）。2026-12-19 起另用 `serve` 自己的程式、照 `Dockerfile.prod` 的啟動參數送幾頁：每個網址拿到自己的頁面、不認得的是 404、不列出資料夾 |
| `src/lib/__tests__/canonical_host.test.ts`、`src/contexts/__tests__/AuthContext.loopback-host.test.tsx` | login-refresh PR 1 **網頁換成後端的本機名字**：`localhost` 與 `127.0.0.1` 兩個方向都換，埠、路徑、查詢（不重新編碼）、`#` 原樣；名字一樣、後端同源、和建置預設不同、`[::1]`、區網、公開網域、`vscode-webview://`、http 對 https、帶記號、網址壞掉都不換；到了新網址只拿掉記號；拿掉記號時保留 history 原本的狀態；要換時 `AuthContext` 不打 `/auth/refresh`、保持載入中 |
| `e2e-real/loopback-host.spec.ts` ⭐ | login-refresh PR 1 實際驗證：用 `localhost` 打開（後端在 `127.0.0.1`），網址換成 `127.0.0.1`、記號拿掉；登入後重新整理還在登入狀態 |
| `e2e-real/session-tree.spec.ts` ⭐ | ADR-0295 實際驗證：資料夾與家對話、「還有 N 個」、點名字與箭頭、收合重新整理還在且換帳號不殘留、其他對話標模型、冒號格式、只有無痕的資料夾不寫瀏覽器、設為家只給靈魂且舊家回子對話、設家前送出的讀取晚到時家不退回（ADR-0301）、專案畫面、排序、只用鍵盤與從選單改名、關掉「⋯」後馬上去輸入框焦點不被拉回 |
| `e2e-real/local-helper.spec.ts` ⭐ | ADR-0312 實際驗證：設定頁產生配對碼只顯示一次、小幫手連上看得到、解除後舊碼失效；ADR-0320：設定頁請小幫手開放資料夾，用配對鑰匙驗章，開放與沒開放都照實顯示 |
| `e2e-real/sidebar-menu.spec.ts` ⭐ | ADR-0295 實際驗證：底部選單列出全部項目、鍵盤開關、每個項目到得了（看畫面標題）並標出目前畫面、點對話或新對話回聊天、回聊天後內容還在且再送一則存得進去、登出第一下不關選單；手機頂列沒有設定鈕，選單選了之後抽屜關掉、畫面還點得動，選單開著按 Esc 只關選單，新對話回聊天時抽屜關掉 |
| `e2e-real/task-list.spec.ts` ⭐ | ADR-0343 PR 4 實際驗證：同一輪連續改清單（假模型 `E2E_SEQ_TASK_RUN:step` 逐步扣住），停靠列在最新訊息下面、看得到進行中、回覆結束前打勾、收合展開、右欄按「看完整版」才打開；加、改、拿掉一步，重新整理後還在；兩段對話各一張，做完的到你下一則訊息前還看得到 |
| `e2e-real/effort.spec.ts` ⭐ | ADR-0363 PR 7 實際驗證：模型不收就沒有選單；選了之後請求帶著它，重新整理後還在，別的對話不受影響 |
| `src/lib/__tests__/effort.test.ts`、`src/components/chat/__tests__/EffortSelector.test.tsx` | ADR-0363 PR 7：每段對話各記各的、太多時忘掉最舊的；選過的等級這個模型沒有就顯示預設 |
| `e2e-real/mention-file.spec.ts` ⭐ | ADR-0363 PR 6 實際驗證：輸入 `@` 列得出專案的檔，送出後模型收到內容（接在原文後面），畫面上仍是原文；整個工作區登記成專案時，專用空間裡別的專案不列、提不到，檔案清單說為什麼（ADR-0332 補記） |
| `e2e-real/upload-file.spec.ts` ⭐ | ADR-0154（2026-12-26 修訂）實際驗證：新對話先夾檔再選靈魂，靈魂照提示的路徑讀得到、看得到原本的中文檔名；同名再傳一個變成 `-2`，兩個檔各自的內容都在；後端不收的檔會說原因、拿掉附件就送得出去；回覆中排隊的一句帶著存不成的檔，字回到輸入框；無痕對話當場說不收 |
| `src/lib/chat/__tests__/uploadFile.test.ts` | 選好的文件送出時才存：帶對話編號，回來的附件沒有 `File`、檔名是原本的；圖片與以前存過的不重傳；後端不收就丟帶錯誤碼的錯 |
| `e2e-real/model-switch.spec.ts` ⭐ | 實際驗證：和靈魂聊過的對話換成一般模型，下一則就不帶靈魂的人設；家對話選別的模型只跳說明，照樣能聊 |
| `src/lib/__tests__/mentions.test.ts`、`src/components/ui/__tests__/MentionInput.test.tsx` | ADR-0363 PR 6：`@檔案` 的寫法、個數、附不了時怎麼說；選單什麼時候去讀清單、沒有符合的項目時 Enter 照常送出 |
| `e2e-real/web-fetch.spec.ts` ⭐ | ADR-0363 PR 5 實際驗證：使用者寫過的網址才去抓，靈魂自己拼的被拒絕；勾了 `research` 就有 `web_fetch` |
| `e2e-real/after-update.spec.ts` | ADR-0344（2026-12-30 修訂）實際驗證：更新後代試的那一段在沙盒用假模型走一遍（登入、排程、說一句話、重新整理、傳照片、登出），只送兩則；第一則太貴、靈魂有開著的排程、這一版送過、登入失敗時都停在該停的地方，登入失敗的訊息不帶密碼 |
| `e2e-real/see-old-photos.spec.ts` ⭐ | ADR-0277（2026-12-29 照片修訂）實際驗證：靈魂在新對話先查、再把以前的一張照片拿出來看，模型的下一次請求裡有那張圖；回覆寫完後那一行收起來也看得到、寫出日期與哪段對話，點開是那張，重新整理後還在；它自己醒來時沒有照片、畫面也沒有那一行，文字照樣讀得到；第一句是兩行的對話，那一行照樣寫得出名稱；對話刪掉後不給（桌面深淺色與 375×812 截圖） |
| `e2e-real/read-old-message.spec.ts` ⭐ | ADR-0277（2026-12-26 修訂）實際驗證：在一段對話寫了超過 2 萬字的訊息，另開一段新對話請同一個靈魂找回來；查到的那一列只有開頭和編號，照編號讀兩段，接起來和原文一字不差、包在歷史資料界線裡；同一個人的另一個靈魂拿同一個編號讀不到。2026-12-28 修訂：網頁關著時做完的一輪，之後在新對話讀得到每一步的全文（對話裡存的那份只有縮短過的）、他夾的檔、前後一則；沒送達的補充讀得到、標明當時沒有送到（桌面深淺色與 375×812 截圖） |
| `e2e-real/own-notes.spec.ts` ⭐ | ADR-0401 實際驗證：他說一句，靈魂記下來，新的對話查得到而且寫「他說的」；他改了主意之後新的舊的一起回來、舊的一字不差；叫它忘掉之後不列內容；放回來一字不差 |
| `e2e-real/own-notes-in-view.spec.ts` ⭐ | ADR-0402 實際驗證：關著時系統提示沒有那一段；從設定頁打開、重新整理後還開著；他說一次過敏、靈魂記下標題與會不會過去；新的對話問晚餐，不用查就在「一直是這樣」底下；忘掉之後別段對話的下一句就沒有了，只剩件數；手機寬度的設定頁看得完、數字拉回範圍內 |
| `e2e-real/shared-conversation-project.spec.ts` ⭐ | ADR-0377 實際驗證：兩個一般帳號共同擁有一個靈魂、一段對話綁甲的專案；甲那一輪讀得到專案的檔，乙接著聊時工具說是別人的專案、拿不到內容，畫面看得出來；甲再聊一次照樣讀得到 |
| `e2e-real/project-rules.spec.ts` ⭐ | ADR-0363 PR 4 實際驗證：專案根的 `AGENTS.md` 第一次請求就有；子資料夾那份等靈魂讀了裡面的檔才有 |
| `e2e-real/project-on-computer.spec.ts` ⭐ | ADR-0378 實際驗證：專案的資料夾在使用者電腦上時，靈魂一開始就知道；指令與專案檔案直接說原因、不跳審批卡、不改在別的地方做 |
| `ToukaChat/e2e-real/context-trim.spec.ts` ⭐ | ADR-0368 實際驗證：沙盒的 `model_context_windows.json` 把上限設小，同一個大檔讀三次，每一步都把上一份換成一句話、這一輪做完，畫面只有一則提示、帶總數 2，重新整理後還是一則 |
| `ToukaChat/e2e-real/context-compact.spec.ts` ⭐ | ADR-0369 實際驗證：沙盒上限設小，先放一段很長的較早對話，再讀 4 個小檔（清不掉）和一個大檔，清完還太滿時較早的內容換成假摘要員的摘要＋使用者原話，最近 3 步留著，這一輪做完，分隔線重新整理後還在 |
| `e2e-real/see-images.spec.ts` ⭐ | ADR-0363 PR 3a 實際驗證：靈魂讀專案裡的圖，看得到圖的模型下一次請求裡有那張圖，看不到的只收到一句話；畫面上沒有圖的內容。ADR-0399：使用者電腦上的圖也一樣，看不到圖的模型小幫手不會被要，下一則就不再帶 |
| `e2e-real/background-commands.spec.ts` ⭐ | ADR-0363 PR 2b 實際驗證：真的在背景跑兩條很久的指令，列在最新訊息下面、看得到最後一行、金鑰被遮、重新整理後還在、一條一條停 |
| `e2e-real/subagent-cards.spec.ts` ⭐ | ADR-0342 PR B 實際驗證：背景派工時把子代理自己的第一次模型呼叫扣住，卡片寫代號、還在跑、目標、背景執行，最新回覆上方「目前 1 個子代理在跑」點開看得到代號與目標；放行後那一組自己收起，按開後不再寫還在跑，Token Usage 寫「子代理・派它的：靈魂・目標」；工具清單沒有 `mission_tools` 的靈魂派工，做完寫等它做完；子代理用兩個工具（一個失敗、一個成功）時，步驟跑的時候自己打開並跟上，做完與重新整理後都還看得到，主代理的工具組仍只有派工那一步（ADR-0359） |
| `e2e-real/subagent-full-output.spec.ts` ⭐ | ADR-0359 PR 1 實際驗證：子代理回得很長，派工結果只有結尾和編號，靈魂接著用編號讀到開頭（不跳卡、子代理自己沒有這個工具），畫面展開看得到，重新整理後一樣 |
| `e2e-real/reviewer-cost.spec.ts` ⭐ | ADR-0342 PR C 實際驗證：Auto 派子代理會送審（測試後端的審查員是假模型、一律放行，ADR-0295 決定 13），活動列本回合花費後面有不是零的審查員花費、不跳批准、假模型收到審查員的呼叫；重新整理後還在 |
| `e2e-real/session-activity.spec.ts` ⭐ | ADR-0300 實際驗證：呼吸動畫與週期、心跳進度、新對話自動出現、查詢之間跑完、分頁藏起來、不重抓清單、下載失敗與晚到、舊查詢、換帳號、收起來也亮、查詢失敗與恢復、刪掉重建、列被搬動時的焦點與改名。 |
| `e2e-real/session-attention.spec.ts` ⭐ | ADR-0300 實際驗證：核准與提問與外掛工具亮等您處理、同時提問排隊、重新整理、有新內容的小點、減少動態、無痕、可見範圍、手機、有新內容提示與存檔失敗。 |
| `e2e-real/approval-card-fields.spec.ts` ⭐ | ADR-0345 實際驗證：假模型叫 write 時多塞數字鍵「0」～「5」與塞滿換行的 `_ctx`，審批卡照 write 的定義列 `scope`、`path`、`content`，其他收成最後一列「(other fields)」（沒有「0」那一列、沒有換行）；重新整理後照樣；按拒絕卡片收掉 |
| `e2e-real/approval-stats.spec.ts` ⭐ | ADR-0355 實際驗證：Auto 同一輪連派 4 次子代理、假審查員每次轉人；前 3 張卡第一句是「審查員看過但沒有放行」、按拒絕，第 4 張是熔斷卡、第一句是「這次審查員沒有看過這個動作」並說核准會恢復；統計端點的熔斷次數加 1、卡數與問了模型的審查至少各加 4 與 3（統計檔各規格共用，只比差值）；統計頁看得到「連續被擋暫停」與不算在內的審批面 |
| `e2e-real/approval-windows-hidden-chars.spec.ts` ⭐ | ADR-0347 實際驗證：Auto 審查員轉人（假審查員回 escalate）的理由夾著零寬空格與右到左覆寫，卡上是記號、整頁沒有原本的字，重新整理後照樣；技能安裝視窗（沙盒放 `skill_market.json`、靈魂多給 `request_skill_install`）的名稱與參數畫成記號、參數裡的空白也畫出來，用 API 拒絕收掉、絕不按核准；參數夾著換頁字元時不跳視窗，模型收到 `approval_card_unshowable`；靈魂的主人裡有一般帳號時不列這個工具，系統提示寫明要找管理員，不跳視窗、不安裝（ADR-0377 決定 14、ADR-0316） |
| `e2e-real/evolution-deploy-window.spec.ts` ⭐ | ADR-0275 修訂實際驗證：靈魂自己寫的工具真的建環境、試跑後跳出部署視窗；沒有套件時寫「沒有要安裝的套件。」，拒絕後不登記；列出 `pip` 時看得到那一項與整份源碼，按核准後有提示、重建（提案檔只剩識別碼與名稱）、登記進 MCP 清單，最後刪掉。後端設了 `PIP_NO_INDEX`，整段不連網 |
| `e2e-real/approval-card-hidden-chars.spec.ts` ⭐ | ADR-0346 實際驗證：假模型叫 write、路徑夾著不換行空格、零寬空格、右到左覆寫，按任何按鈕之前卡上是三個 `⟨U+XXXX⟩` 記號、整頁文字裡沒有原本的字，重新整理後照樣，按拒絕收掉；路徑夾著換頁字元時不跳卡、沒寫檔，模型收到 `approval_card_unshowable`，展開步驟看得到說明 |
| `src/lib/__tests__/trim_graft.test.ts`、`src/lib/providers/__tests__/SessionListProvider.trimGraft.test.tsx` ⭐ | ADR-0302：讀後端驗過的共用範例判斷「是不是剪裁造成的」（多寫一則、內容或標題改過、沒剪任何一則都不算；多出來的分支要是這一頁本來就有的，內容與上一則沒變、走得到留下的主幹，互相指的也停得下來）；接上去時留下的分支還在、可以停在上面或接著說，被剪的節點與分支、舊摘要不寫回，逾時那條換成本機富版，接在被剪掉的主幹或分支上、改過被剪的那則都照舊提示；Provider 的一般保存、回覆收尾、「僅重試保存」都接一次、不跳提示，不是剪裁照舊提示、只送一次 |
| `src/lib/__tests__/message_patch.test.ts`、`src/lib/providers/__tests__/SessionListProvider.messagePatch.test.tsx` ⭐ | ADR-0387：從存檔那份到這一份變了哪些（和後端讀同一份 `messagePatch.golden.json`；上一則只送接法、照片不再送）；存檔只送有變的、帶那一份的版本；422 改送整棵只有一次；送差異還 413 是這一則自己太大、不給「切分」；心跳寫過的對話把少的接法補進存檔，重新打開、伺服器重開、沒收到回應都對得上；回覆的步驟自己太大時換回存檔就能接著聊；改過的回覆原本寫的、沒送達的話一起送，之後沒再送也還在。假伺服器要完整的樹時用 `src/test/patched.ts` 接回來 |
| `src/lib/providers/__tests__/SessionListProvider.split.test.tsx` ⭐ | ADR-0264 修訂（伺服器是只收整棵的舊版，才有整段太大這回事，ADR-0387）：按「切分」只送大小、每一種結果各說一句、切完接回這一頁（沒有還沒存的就跟上；停住的重新核對、接得上才再存一次；別人新增了內容就停在那裡，不自動換成存檔）；太大（413）時送出的那則退掉、不停住對話，其他修改與收尾保存照舊停住、內容留著，匯入的（新的、蓋掉舊的）沒有「切分」；斷線或重新核對之後「切分」還按得到、連按只送一次、別的分頁切好了就不再說太大、還差多少從切過的那份算；放回輸入框的測試在 `ChatProvider.editRegenerate.test.tsx` |
| `src/hooks/__tests__/useSessionActions.soulCopy.test.tsx`、`src/components/sidebar/left/__tests__/SoulCopyDialog.test.tsx`、`src/lib/providers/__tests__/SessionListProvider.soulCopy.test.tsx` ⭐ | ADR-0390：刪之前先問靈魂那裡有沒有另外一份（沒有照舊點兩下；現在不能刪就當場說原因；選單先關掉就不管晚到的回答；刪的時候再按不送第二次、取消也關不掉；沒刪成視窗留著，刪到一半的另外說）；視窗的字兩種語言、每種情形說哪幾句、不能一起刪時沒有那個按鈕、預設焦點在取消；只有選了才帶參數，斷線、5xx、舊後端、一直不回都說查不出來；按下刪除之後有人說了話、改了內容（心跳寫的那則也算）就先說一次，心跳寫的不用；對話已經在別處刪掉就從清單拿掉並說靈魂那份沒刪 |
| `src/lib/providers/__tests__/SessionListProvider.retryGuard.test.tsx` ⭐ | ADR-0313：「僅重試保存」只在存檔和失敗那次存檔的底對得上時可用（心跳寫過、工具改設定都不准，回應遺失加後端重啟仍可）；改用存檔內容會重讀並換上、下一則照存檔版本送出；回覆收尾比版本號；匯入只有同意覆蓋的那一次以讀到的存檔版本送出 |
| `src/lib/providers/__tests__/SessionActivityProvider.test.tsx`、`SessionListProvider.discover.test.tsx`、`src/lib/__tests__/session_activity.test.ts`、`src/hooks/__tests__/usePendingRequestQueue.test.ts` ⭐ | ADR-0300 工作狀態：顯示優先序、舊查詢不蓋本地、連續失敗、換帳號、小點、單筆下載帶版本與各種失敗（後端讀不出來滿 3 次才放棄、重試的排到後面）、提問排隊與依編號關。 |
| `src/hooks/__tests__/useLiveSessionRefresh.test.tsx`、`src/lib/providers/__tests__/SessionListProvider.liveRefresh.test.tsx` ⭐ | live-refresh（ADR-0081 修訂 2026-12-08）：別處在跑才接上、別處結束或被寫入才讀存檔、切回前景各一次且讀存檔有節流、藏著或本頁在跑時不做、同時只跑一個、換帳號作廢；讀存檔換上（受保護、讀的期間被改、範圍變、存檔不在都不蓋）；晚到的清單不蓋本頁剛改過或新建的對話；清單回來的順序和送出的不同時，舊的整份不用、家不退回，別的視窗換的家不論清單或單筆存檔先回來都跟上（ADR-0301）；兩窗同一輪只有同一個回覆節點才換上存檔，文字或上一則不同、網路錯誤照舊失敗。 |
| `src/lib/providers/__tests__/SessionListProvider.resumeRead.test.tsx` ⭐ | ADR-0081：重新整理後讀存檔、確認要不要接回上一輪，還沒讀完就送出——照常開始新的一輪、只存一則、不再接回舊的，晚回來的（舊的、沒讀到、說沒有這段）不蓋也不說沒存好；另一頁也寫了照舊擋下；讀取一直沒回來也刪得掉、不影響重新核對；按「繼續」時的同一次讀取也一樣，只開你送的這一輪。沒有送出時，刪除、切分、重新核對、跟上別處、切走再回來、重抓清單照舊等它，讀完照樣接回。 |
| `e2e-real/live-refresh.spec.ts` ⭐ | live-refresh 實際驗證：A 視窗送、B 不按 F5 接上看到回覆（活動查詢帶出別處的串流）；B 在背景時跑完、切回前景就看到；B 重新整理接回同一輪兩邊都不跳保存提示；回合前送出的清單請求晚到不退回；A 視窗換了家，B 點新家時清單比單筆存檔晚回來也跟上（ADR-0301）；心跳寫進開著的對話不用點就更新；心跳寫過之後打開網頁、換一個視窗，說的第一句都存得進去（ADR-0387 決定 2）；往上捲看舊訊息時，心跳寫進來、別的視窗送出一句，畫面都不動，在底部時照樣跟著（滾過頭之後最後一則自己變高也是）；長對話按 Home 再按 End 真的到最底，停在很長那則的開頭時也到它的結尾。 |
| `src/hooks/__tests__/useUnseenSessions.test.ts`、`src/hooks/__tests__/useReducedMotionPreference.test.ts` | ADR-0300：小點清單在瀏覽器裡壞掉（不是陣列）時當成空的，記、清、只留用得到的都不出錯；減少動態以 App 設定優先，「跟隨系統」才看系統。 |
| `src/components/chat/__tests__/ModelLifecycleNotice.test.tsx` | ADR-0310：模型快下架提示：各種狀態的說法、誰在用、看不懂的回應當成沒有、換帳號先清空再重問、舊請求晚到不覆蓋、後端還在查時再問一次 |
| `src/components/sidebar/left/__tests__/SessionStatusMark.test.tsx`、`src/components/layout/__tests__/MobileMenuButton.test.tsx`、`src/components/chat/__tests__/SessionUpdatedNotice.test.tsx` | ADR-0300 畫面：狀態圖示與文字（減少動態時改文字）、手機選單鈕的提示點與名稱、「有新內容，點一下更新」只在開著的那段且存檔沒失敗時出現，點了收起並重讀。 |
| `src/contexts/__tests__/AuthContext.proxy-switch.security.test.tsx` ⭐ | ADR-0297 換後端網址：真的 AuthProvider、設定頁與 `connections.ts`，只假 fetch 與提示框，攔每個請求的憑證與內容。存檔換網址走確認→探測→向舊後端登出→切換，新網址收不到憑證與清單；取消、連不上、不是 Touka、舊後端連不上或不回、重複確認、留下來的提示、探測中別的分頁換網址；後端清單不能改網址；別的分頁改網址時登出；舊 `/connections` 頁事件晚於寫入；同網址存檔照舊 |
| `src/lib/__tests__/connections.token-origin.security.test.ts` ⭐ | ADR-0297 統一出口：`fetchTouka`、`fetchChatStream` 對非發卡後端不帶卡、不續期、不重送，對發卡後端照帶（含各種網址寫法）；領卡與續期綁回應的網址；`activeProxyUrlOf`、`keepActiveProxy`、`publishConnections`、`isProxyReachable` |
| `src/components/settings/tabs/mcp/__tests__/InvalidMcpServers.test.tsx` | ADR-0361：MCP 頁列出看不懂的伺服器，刪除要先確認、只點名那一台；整份讀不出來時說明原因、可以重讀 |
| `tests/auth/AuthPagesProxyUrl.test.tsx` | ADR-0297 登入與註冊頁顯示目前的網址，別的分頁改網址時跟著變，沒有設定時顯示前端來源 |
| `e2e-real/connection-switch.spec.ts` ⭐ | ADR-0297 實際驗證：真瀏覽器、真後端、一支放行 CORS 的小伺服器當新後端。確認後兩個分頁都回登入頁、另一個瀏覽器也被登出（ADR-0336：換後端打登出所有地方），小伺服器沒收到憑證、預檢沒要求憑證、沒收到 refresh cookie（同主機換埠）、沒收到清單；連不上時不換、可以重試 |
| `e2e-real/skill-catalog.spec.ts` ⭐ | ADR-0074 實際驗證：這台的目錄是舊的時，技能中心看得到範本新加的技能，自己加的也在；按安裝先確認、按取消沒有送出；裝好記下每個檔（下載來源是假模型，不連外）；下載不到時說原因；範本讀不懂時原因一直留在技能中心、換回來就看得到；深淺色與 375 寬都截圖、不能橫向捲動 |
| `e2e-real/config-unreadable.spec.ts` ⭐ | ADR-0361 實際驗證：沙盒裡弄壞連線設定，頁面說出哪個檔哪裡、存不了也蓋不掉、修好後重讀就能用；MCP 一台寫錯時列出來、其他台照常、按刪除才刪 |
| `e2e-real/provider-key-pending-restart.spec.ts` ⭐ | 實際驗證（ADR-0151 修訂）：設定檔裡的廠商網址改過、後端還沒重開時，金鑰頁與精靈都說新金鑰存好但還沒開始用、不拿去試；精靈再按一次才前進、不重送，建立使用者被退回時畫面還在；手機看得完說明、不橫向捲動；換網址沒給新金鑰就整筆不存，沙盒的 `.env` 不變 |
| `e2e-real/env-value-rejected.spec.ts` ⭐ | ADR-0151 修訂實際驗證：設定頁與設定精靈（金鑰、資料目錄）送出帶 `#` 註解的值被後端擋下時，畫面還在、說得出原因；沙盒的 `.env` 不變 |
| `ToukaChat/src/hooks/settings/__tests__/useProviderKeySettings.test.ts` | 存廠商金鑰：值被擋下（422）和其他失敗分得開 |
| `e2e-real/custom-model-new.spec.ts` ⭐ | 自訂模型頁實際驗證：新增兩個、來回切換都還在；名稱只有假名時存幾次都是同一個；清單讀不到時新建同名的也蓋不掉既有的 |
| `unit/LeftSidebar.switch.test.tsx` | 點對話：在其他畫面點開著的這段只回聊天、不重新載入；點另一段會切過去也回聊天；已經在聊天時照常切換 |
| `e2e-real/hooks-baseline.spec.ts` ⭐ | ADR-0295 實際驗證（`npm run test:e2e:real`，不是 Vitest）：真前端、真後端（沙盒）、假模型走 Hook 現有四個事件：設定走畫面、hook 收到的內容鍵固定且不含設定值、執行紀錄看得到；hook 回放行時審批卡照樣跳；hook 失敗不擋動作；UserPromptSubmit 擋下時模型收不到；無痕紀錄只有時間、事件、結果。 |
| `e2e-real/hooks-tool-events.spec.ts` ⭐ | ADR-0295 實際驗證：工具失敗、審批與通知四個事件走到底；hook 回放行時卡照樣跳、參數不被改；hook 拒絕不跳卡；工具缺參數回一般錯誤；無痕只記時間、事件、結果 |
| `e2e-real/hooks-lifecycle.spec.ts` ⭐ | ADR-0295 實際驗證（`npm run test:e2e:real`，不是 Vitest）：其餘十一個事件走到底（設定走畫面、hook 收到的內容鍵固定、紀錄看得到）；模型失敗時畫面標示且不跑 Stop；hook 回代填時 MCP 表單照樣跳、回拒絕不跳；PreCompact 卡住不拖住聊天與 PostCompact；聊天側剪裁真的存好、摘要只叫一次、下一則不用恢復，沒走的版本留著、箭頭切得過去、剪掉的在 `~branches`（ADR-0264 修訂），收尾保存拖慢在上限內與超過上限各一條（ADR-0302）；ConfigChange 回擋下設定照樣存好、關閉 hooks 成功；心跳；無痕提示 |
| `e2e-real/mcp-recovery.spec.ts` ⭐ | ADR-0295 決定 15 實際驗證：假 MCP 斷在健康檢查、斷在工具呼叫中，產品都停在失聯（後端紀錄多一行斷線、狀態 error），測試端重新啟動後工具照常用、表單答案回到模型；釘住產品斷線不自動重連的現況 |
| `e2e-real/session-save.spec.ts` ⭐ | ADR-0295 實際驗證：這一頁新建的對話點一下再送、切走再點回來再送、設家後下一則與改名、設家又取消、輪流換家後舊家再送、連續換兩次家（清單只剩最後一段是家）、回覆還在跑時設家或把家換走、收尾保存延後期間設家（都不跳提示，ADR-0301）、回覆後重新整理（存檔不變、沒有提示、下一則直接送出）、重新整理後扣住接回用的讀取就送出（照常有回覆、只存一則、模型只收到一次，晚到的舊存檔不蓋）、有工具步驟的回覆重新整理後完整、原頁沒存完整內容時重播補回、模型失敗恢復後重新整理、模型清單延後 2 秒時先按送出（提示還在載入、文字留著），清單回來再送才有回覆且模型只收到一次 |
| `e2e-real/interrupted-turn.spec.ts` ⭐ | ADR-0364 實際驗證：直接存一段 Touka 重開時被打斷、已合併回來的對話（`generationFailed`＋`interrupted`），打開後跑到一半的步驟寫「結果不明」、等核准的寫「沒有執行」，工具組摘要照實寫、整組沒有轉圈或閃爍、沒有可以按的核准卡 |
| `e2e-real/sns-not-fully-delivered.spec.ts` ⭐ | ADR-0322、ADR-0327 實際驗證：直接存一段後端標好的對話（不連 Discord），那一則下面寫「沒有完整送到 Discord」、對方可能看到多少、可以怎麼做；中文與英文各看一次 |
| `e2e-real/busy-and-continue.spec.ts` ⭐ | ADR-0373 實際驗證：廠商忙線時看得到倒數、重新整理後接著數、等完就回答；倒數中按停止不再送；廠商要求等太久就停下、按「繼續」做完；回覆寫到輸出上限自動接著寫完、重新整理後還在 |
| `e2e-real/turn-limits.spec.ts` ⭐ | ADR-0372 實際驗證：設定頁把一輪花費上限調到一步就到，做完那一步停下、原因與金額看得到、存檔有 `endedBy`，重新整理後還在，調回後按「繼續」做完；純文字接著寫 3 次仍到輸出上限有提示、重新整理後還在（會改全域設定，跑完還原） |
| `e2e-real/stop-not-sent.spec.ts` ⭐ | ADR-0353 PR 7-0 實際驗證：停止沒送到後端時畫面說得出來、不會自己消失；「再停一次」真的停得掉；重新整理後接回那一輪、停止鈕還在，也停得掉 |
| `e2e-real/stop-saved.spec.ts` ⭐ | ADR-0231 決定 6 實際驗證：按停止、後端停好了就存好停下來的那一則，不跳保存提示，下一則送得出去，重新整理後標示還在；等核准時停止寫「沒有執行」、沒有能按的卡，下一則也照實告訴靈魂 |
| `e2e-real/unfinished-turns.spec.ts` ⭐ | ADR-0364 修訂的實際驗證（真的重開後端）：按停止又關掉網頁，重開後那一則寫「這一則停在這裡」、不算「上次未完成」；一分鐘內又打開看得到那一則、按兩下就存好；排了沒送達的補充，重開或切去看別的對話後留在那一則底下、不會自動送給靈魂（桌面深淺色與 375×812 截圖）；心跳做到一半時砍掉再起，對話裡有「Touka 重開，這一輪做到一半」、步驟在、能按「繼續」，和完整紀錄同一個編號；ADR-0357 修訂：改過的回覆重新整理後點開看得到原本寫的，下一則送給模型的只有改過的（桌面深淺色與 375×812 截圖） |
| `e2e-real/phone-composer.spec.ts` | 手機寬度、靈魂名字很長時，輸入框的「傳送」「停止」「排隊」都在畫面裡 |
| `e2e-real/project-pictures.spec.ts` ⭐ | ADR-0392 實際驗證：靈魂在回覆裡寫專案圖片的路徑就畫得出來（含空白檔名與 SVG）、只抓一次、SVG 的程式沒跑也沒有對外請求；放大、原尺寸、存檔；檔案改過與刪掉說得出來；晚一點才接回的回覆，步驟裡剛畫好的圖不標「之後改過」；打開對話時底部還在畫面上；上次沒畫完的向量圖按了才畫；檔案清單點得開，別的帳號拿不到 |
| `src/lib/__tests__/visible_text.test.ts`、`src/hooks/settings/__tests__/useDevChannel.test.ts`、`useDevChannelHistory.test.ts`、`src/components/settings/tabs/__tests__/DevChannelSwitchCard.test.tsx`、`DevChannelReports.test.tsx`、`DevChannelAnnouncements.test.tsx`、`DevChannelTab.test.tsx` | ADR-0335 PR 2：開發者通道設定頁：每一類看不見的字元跳脫、回報與公告保留的空白不同；憑證只在記憶體、作廢或換人時清掉；打開與換人的確認文案條件、關閉直接送；錯誤碼對到訊息；不可信標示、純文字、最新的在上；讀不到或壞檔照實顯示；晚回來的舊請求不蓋新結果 |
| `src/components/chat/__tests__/IncognitoHookNotice.test.tsx` ⭐ | ADR-0292 無痕提示：有 hook 才提示、一般對話不查、中途打開下一則就提示、查不到維持上次 |
| `src/components/chat/__tests__/keptWords.test.tsx` | ADR-0249 修訂：沒送達的補充排在送達的後面、寫「這句沒來得及送達」；收回的不列；不送給模型。ADR-0357 修訂：改過的回覆，原本寫的預設收著；不送給模型、不進匯出檔 |
| `e2e/mcp-oauth.spec.ts` ⭐ | ADR-0206 P8-A Playwright：callback 當前 URL 無 state/code canary、local/session storage 與 console/message surface 無秘密、exact origin/source opaque message。 |

### 靜態守衛邏輯測試

| 檔案 | 說明 |
|------|------|
| `scripts/lib/__tests__/eventsource_guard_logic.test.ts` | 驗證 EventSource Token Query 靜態 AST 守衛的語法掃描與 noqa 排除邏輯 |
| `scripts/lib/__tests__/xagentid_guard_logic.test.ts` | 驗證 X-Agent-ID 身份主權守衛的 AST 檢索邏輯 |
| `scripts/lib/__tests__/contract_type_guard_logic.test.ts` | ADR-0298 合約型別檢查：手寫同名會報、真別名放行（單一索引、多層索引、全合約聯集），基準要完全相等 |
| `scripts/lib/__tests__/eslint_component_rules.test.ts` | ADR-0298 用真的 ESLint 設定跑：封裝層外擋 `radix-ui`、`radix-ui/*`、`@radix-ui/*`，封裝層放行，深層相對匯入的警告沒被蓋掉 |
| `scripts/lib/__tests__/env_guard.test.ts` | env 守衛邏輯：ADR-0250 B2 起暫存資料夾改用 `fs.mkdtempSync(os.tmpdir())`、只刪自己建的那個，新增一個確認位置在系統暫存資料夾底下；原有 4 個檢查的斷言不變 |
| `tests/guard/a11y_basics.test.ts` | 無障礙基本檢查：ADR-0250 A2 刪掉 `/create` 頁後，拿掉 layout metadata 清單與 main-content 清單裡的 create 兩項，其他路由的斷言不變 |
| `scripts/lib/theme_guard_logic.test.ts` | P11主題守衛characterization：移除`any`前後維持原違規攔截與合法CSS變數判定，不放寬守衛。 |

演化協定驗證另含 `test_evolution_protocol_over_real_isolation` 的 Linux 案例：Landlock／executor 各驗成功、工具錯誤、偽造標記、未啟動 MCP、跨檔案累計寫入配額。

# Chat交班

範圍：`ToukaChat/**`：網頁介面。

這份只放這個範圍沒做完、有未解限制、做完還沒部署或要特別操作的事。總覽見 [HANDOVER](../../HANDOVER.md)，舊內容見 [封存](../changelog/handover-archive-2026-11.md)。做完一項就從這裡刪掉，紀錄寫成 `changelog/entries/` 的一個檔（[寫法](../changelog/README.md)）。

## 現況

- **設定頁「把靈魂記下的事放在它眼前」（2027-01-01，ADR-0402；預設關）**：做完，還沒更新 Docker，和後端一起更新。`slidingWindow/NotesInViewSettings.tsx`；`useSlidingWindowSettings` 把兩欄拆到 `notes`，不要放回 `config`，不然沒動過也會送出去、變成他選的。實際驗證 `e2e-real/own-notes-in-view.spec.ts`，跑完會把開關關回去。
- **專案頁「建一個新資料夾」（2026-12-30，ADR-0395；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker。`components/projects/NewFolderField.tsx`、`lib/new_folder.ts`；後端的事見 [Proxy 交班](proxy.md)。實際驗證 `e2e-real/new-project-folder.spec.ts` 用「執行器準備好了」的替身（`control.ts` 的 `pretendExecutor`，用完要關掉）。打開了本人驗證的帳號，畫面還沒有驗證視窗，建不了、也登記不了新專案，等 ADR-0352 的 PR 2b。
- **存檔被心跳推進時也接得上（2026-12-29，ADR-0393 第二個 PR；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker，和後端一起更新。`lib/system_graft.ts` 只在剪裁接不上時才試，搬人說的話，靈魂的回覆只在它的問題還是存檔最後一則時才接；放寬條件前先看 [CHAT_INTERFACE](../architecture/CHAT_INTERFACE.md) 那一段：回覆收尾也走同一個 `saveOverTrim`，搬錯會讓回覆離開它的問題。剛打開的頁面第一次存也會試剪裁的接法（以前只有存過的才試）。「僅重試保存」還沒有用心跳這一種。心跳開了技能、連上新的 MCP 伺服器的也接得上（2026-12-30）：只認這兩欄在原本的後面多了幾個，再放寬別的欄位前先想清楚誰會改它。實際驗證 `e2e-real/heartbeat-deferred.spec.ts`（8 條，約 2 分鐘）。
- **回覆與檔案清單裡看得到專案的圖（2026-12-29，ADR-0392；隨這個 PR 進 `dev`）**：做完，還沒更新 Docker。前後端要一起更新，不用搬資料；更新後請使用者重新整理分頁。
  - 抓圖（`useSignedPicture`）與放大畫面（`PictureDialog`）只收 API 路徑，之後聊天的圖要放大、別的要登入的圖都用這兩個，不要另寫。
  - 還沒試過：真手機、Safari、Firefox、螢幕報讀軟體。資料夾在使用者電腦上的專案看不到圖。
  - 改到圖片或捲動時跑 `e2e-real/project-pictures.spec.ts`（約 1 分半）。
- **技能中心說得出原因（2026-12-29，ADR-0074 修訂；隨這個 PR 進 `dev`）**：讀不到目錄時，技能中心在清單的位置一直顯示原因（`useSkillSettings` 的 `catalogProblem`；以前只是空的），不跳提示；修好後重新整理頁面。`getConfigProblem` 遇到檔名是 `.example` 的說「換回這一版附的，不要移走」，因為沒有東西會重建範本。從目錄安裝失敗時說授權、下載不到或沒通過檢查。自己建的同名技能顯示「已安裝（最新）」，要先刪掉才裝得了目錄那一個。實際驗證 `e2e-real/skill-catalog.spec.ts`，下載來源是假模型的 `/_raw`，不連 GitHub。還沒更新 Docker；其他見 [Proxy 交班](proxy.md)。
- **「想起了」的灰字與設定頁的開關（2026-12-27，ADR-0385，第二個 PR；已隨 `0.1.8` 發布）**：前後端要一起更新；沒重新整理的舊分頁或退回舊版，會把存下的這種小提示畫成黃色警告框、裡面是一行代號 `chat.turn_notice.recalled`，不影響對話，重新整理或更新回來就正常。功能本身與更新前的事見 [Proxy 交班](proxy.md)。
  - 歷史裡「系統當時想起」那一行由後端組好，前端只核對樣子（`lib/chat/recalledNote.ts`）：要改樣子，後端 `utils/recalled_note.py`、前端、黃金案例 `toolRecords.golden.json` 一起改。第三個 PR 加了「你記下的」那一段與專案名稱：只更新後端、分頁沒重新整理時，帶「你記下的」的那一行舊畫面整行不接，只有記下的事的灰字不顯示。
  - 滑動視窗設定頁：`recall_enabled` 只在人動過開關時才進要存的那份，不要把它放回 `config` 或 `DEFAULT_CONFIG`。
  - 實際驗證 `e2e-real/recall.spec.ts`（約 1 分鐘）；沙盒預設先關，新的案例要用到就自己打開、跑完關掉。
  - 還沒試過：真手機、螢幕報讀軟體（只核對過 `aria-expanded` 與按鈕名稱）。
- **家對話剪掉的往上滑還看得到（2026-12-26，ADR-0302 修訂；PR 398 已隨 `0.1.8` 發布）**：看的這一半；存整則是 PR 393、沒走的版本另外放是 PR 394（[Memory 交班](memory.md)），往上滑只看得到走過的那條；家對話按「切分」搬走的也看得到，提示會說。前後端要一起更新，不用搬資料。拿到的只在 `hooks/useEarlierMessages.ts` 的狀態，不可以放進 `history`（會被存檔、送給模型）；要改捲動或清單頂端，先看 [CHAT_INTERFACE](../architecture/CHAT_INTERFACE.md) 那一段，改完跑 `e2e-real/home-history.spec.ts`（約 4 分鐘）與 `split-conversation.spec.ts`。細線元件 `HistoryDivider` 給長對話整理共用。還沒試過：真手機、Safari、維護者實際的家對話有多大。已知限制見 ADR-0302 文末。
- **等廠商的倒數（2026-12-23，ADR-0373，第二批 B2；分支 `claude/b2-b2-busy-continue`）**：`ProviderWaitNotice` 只在這則正在串流時顯示，截止時間在事件進樹前算好。實際驗證 `e2e-real/busy-and-continue.spec.ts`；e2e 的連線不串流，只有 429 會久等。按停止後的保存提示已在 2026-12-24 修掉（ADR-0231 決定 6）。
- **長回合與一輪花費（2026-12-23，ADR-0372，第二批 B1b；分支 `claude/b2-b1b-long-turns`）**：系統結束的一輪和 Touka 重開共用 `InterruptedTurnNotice`，標題看節點 `endedBy`；新增結束原因要同時改 `interruptedTurn.ts` 的 `SYSTEM_ENDS`、`InterruptedTurnNotice` 的標題、兩語翻譯與後端 `progress_events.SYSTEM_ENDS`（跨端測試會擋）。分頁關著時存下的那則有原因、沒有金額。網路斷一下會停在「不確定」、要重新整理才接得回來，排進 B3。實際驗證 `e2e-real/turn-limits.spec.ts` 會改全域的一輪花費上限，跑完還原。
- **被打斷的那一輪與「繼續」（2026-12-22，ADR-0367，第二批 A2；分支 `claude/b2-a2-resume-interrupted`）**：`InterruptedTurnNotice` 放在被打斷那則上方；按「繼續」經 `ChatProvider.handleContinue`（讀存檔 → `useContinueTurn` → 再讀 → 照重新產生沿用提示那則送）；判斷只在 `lib/chat/interruptedTurn.ts`：`canContinue` 和後端 `continuable` 同條件；`isContinuePrompt` 比後端 `is_continue_prompt` 寬（不比對字），只管畫面；`CONTINUE_ORIGIN` 有雙端契約測試。用對話綁的靈魂送，不看模型選單。側欄 `InterruptedRunsNotice` 對 `kind: "turn"` 給「開啟對話」。實際驗證 `e2e-real/restart-continue.spec.ts` 會重開後端（`RunningBackend.restart`，沙盒改由 harness 建與清），串行。更新 Docker 後才看得到。
- **子代理做了什麼（2026-12-17，ADR-0359 PR 3；在 `dev`）**：子代理卡片的每一項下面多一塊步驟與完整輸出，只能看。資料只經 `hooks/useSubagentRun.ts`（打開才讀、跑的時候每 3 秒、看不見時不讀），顯示在 `SubagentSteps.tsx`；工具步驟的一列搬到 `ToolStepRow.tsx`，主代理和子代理共用。
- **登出後馬上換帳號登入，續期 cookie 可能被晚到的登出或續期回應弄掉（2026-12-17，ADR-0144 修訂的已知限制，還沒修）**：登出在慢的機器上要約半秒，這段時間內就登入才會遇到；人不會馬上被踢出去，但重新整理或 1 小時後要再登入一次。要修的話，讓登入等進行中的登出與續期回來（要有上限，後端沒回應時不能卡住登入）。
- **本人驗證的前端要接的後端（2026-12-10，ADR-0352 PR 2a；在分支 `wt/stepup-2a`）**：PR 2b 做畫面，要接的回應與行為列在 [Proxy 交班](proxy.md) 本人驗證那一項的「2b（前端）要接」。前端翻譯 `error.auth.step_up_*`（1122～1126）2a 已加；`error_codes.ts` 已重產。
- **開著的對話跟上別處（2026-12-08，live-refresh，ADR-0081／0300 修訂；在分支）**：別處送的回合約 8 秒內接上、切回前景馬上換上，「有新內容，點一下更新」多半自己消失；兩窗同一輪不再跳保存失敗、晚到的清單不再蓋回送出前。已知限制：IDE 沒有活動查詢，只在切回前景時跟上；継初彩排時遇到的「畫面退回送出前」重現了同樣症狀的機制（晚到的清單），真正觸發的請求未證實。合併後要更新 Docker 才看得到。
- **專案的 git 畫面（2026-12-04，ADR-0341 git-integration PR 2；在 `dev`，等下一版）**：頂列「專案名・分支」、專案側欄最上面的 git 區塊、diff 對話框。資料只經 `hooks/useProjectGit.ts`（這個分頁的請求排成一條、每個最多等 20 秒、不輪詢），顯示只經 `lib/git_display.ts`（名稱與文字兩種跳脫）。已知限制：人自己在 repo 打 git 會照 repo 的設定執行程式（hook 等，靈魂寫得到 `.git`；側欄一定有一句提醒，推送前先檢查或用乾淨的 clone）；畫面上的 diff 不遮金鑰（給人自己看；靈魂的 `git` 工具會遮）；全域設定看不到；別的對話或心跳改了檔要按重新整理（PR 3 的回合卡片另外處理）。更新 Docker 後才看得到。
- **回合卡片（2026-12-05，ADR-0341 git-integration PR 3；在 `dev`，等下一版）**：對話有專案時，靈魂改了檔的回覆下方列「這一回合改了 N 個檔」與 +／− 行數，點檔名看和回合開始時的 commit 比的 diff（隱藏檔和 HEAD 比、只說不顯示內容）；重新整理後還在（存在回覆的 `changedFiles`，顯示前照 `lib/chat/turnFiles.ts` 驗）。比的是整個專案：同時間別人改的也算進來，回合前就改過、這一回合又改的檔 diff 會含回合前的改動。按停止的回合沒有卡片。
- **任務清單每段對話一張（2026-12-01，ADR-0343 PR 1；在 `dev`，等下一版）**：後端先改，網頁畫面是 PR 4；PR 1～3 期間舊右欄讀的是不屬於任何對話的那張、看起來是空的。待部署注意與已知限制見 [memory 交班](memory.md) 同一段。
- **任務清單網頁畫面（2026-12-02，ADR-0343 PR 4；在分支）**：最新訊息下面的停靠列 `TaskListDock` 取代「任務計畫」卡，右欄 `components/task-list/TaskListPanel` 取代任務看板；資料在 `lib/chat/taskListStore.ts`，讀取只經 `hooks/useTaskList.ts`（換對話、串流結束、`revision` 變了、右欄打開時重讀）。清單一律當純文字、產出路徑不是連結；右欄不自動打開。做完的清單重新整理後不在停靠列（右欄看得到）。合併後要更新 Docker，舊右欄那段空白期才結束。
- **成品區的順序與 React 成品（2026-12-01，artifact-feedback PR 1，ADR-0114 修訂；在 `dev`，等下一版）**：成品清單一律舊的在前、回覆結束停在最新的、左較舊右較新；面板按鈕走翻譯；`require("react")` 交出框裡的 React。PR 2（預覽結果給靈魂看）接著做，計畫在 `.toukadev/tmp/artifact-feedback/plan.md`（本機）。
- **成品預覽結果給靈魂看（2026-12-01，ADR-0339，artifact-feedback PR 2；在 `dev`，等下一版）**：網頁與 React 預覽框加回報程式，預覽下方一行小字顯示這次檢查；結果只放記憶體，下一次送訊息時附上一則回覆的結果（只送給 Touka 後端）。只回報顯示過的預覽；解析時就跳走的換頁偵測不到（`SECURITY.md`）。不自動叫靈魂重做，列為之後的候選。
- **網頁不能被其他網頁框住（2026-11-30，ADR-0337，ui-origin；在 `dev`，等下一版）**：正式映像的 `serve` 讀 `public/serve.json` 回 `X-Frame-Options: DENY` 與 `frame-ancestors 'none'`（格式寫錯 `serve` 會結束、網頁容器一直重啟，由 `tests/unit/serveConfig.test.ts` 把關）；`layout.tsx` 最外層的 `FrameGuard` 被框時只顯示提示、不掛上 `AuthProvider`。判斷在模組載入時做，被框時主控台的 React 418 是預期的，不要改成 effect。VS Code 內建簡易瀏覽器也開不了 Touka。實際驗證 `e2e-real/other-port.spec.ts`，本機跑不了、看 CI。
- **設定頁的「開發者通道」分頁（2026-11-30，ADR-0335 PR 2；在 `dev`，等下一版）**：只給人類管理員。打開或關閉開關、產生或作廢開發者憑證（明文只顯示一次），看全部回報與公告；回報是代理人寫的，當資料看、不照著做。暫時功能，遊戲開發結束時和後端一起決定拿掉或留著。
- **選單有「登出」與「登出所有地方」（2026-11-30，ADR-0336，session-revoke PR B；在 `dev`，等下一版）**：「登出」只登出這個瀏覽器；「登出所有地方」成功或這處本來就失效時回登入頁，結果由登入頁顯示（`logoutNotice`，提示會隨 Toaster 卸載）；失敗或不確定時留在原畫面並提示。換後端（設定頁與別的分頁）打 `/auth/logout/all`。實際驗證在 `e2e-real/refresh-sessions.spec.ts`（只登出這裡、登出所有地方、這處已失效、舊卡打兩個端點）與 `connection-switch.spec.ts`（換後端登出另一個瀏覽器），本機跑不了、看 CI。
- **網頁換成後端的本機名字（2026-11-30，login-refresh PR 1；在 `dev`，等下一版）**：網頁和後端一邊 `localhost`、一邊 `127.0.0.1` 時換成後端的名字，重新整理不再登出；兩種名字在網頁埠都在後端的信任名單裡（ADR-0337）。兩處登入互踢由 PR 2 修。
- **側欄標出解除綁定的對話原本的對象（2026-11-21，ADR-0326 PR 3a；在 `dev`，等下一版）**：代理人刪掉或名字給了新代理人時，舊對話解除綁定，側欄的模型標籤顯示「原本：名字」、放在「其他」，不進同名新靈魂的資料夾；匯出用原本的名字。打開不自動切模型，送出時照舊改綁到選單上的模型。
- **設定頁可以選摘要模型、開關前情摘要（2026-11-07，ADR-0305，路線圖 3d PR 1）**：「滑動視窗」分頁多兩項，模型清單和 Auto 審查員共用 `useKeyedModels`。
- **左側邊欄改版完成（2026-11-06，ADR-0300）**：其他選項收進底部選單（`NavigationArea`），對話清單是靈魂資料夾與鍵盤操作（`SessionTree`），工作狀態與呼吸動畫來自 `SessionActivityProvider`。已知限制：提問與技能安裝的彈窗重新整理後回不來，所以那段不亮「等您處理」；後端重啟後結束紀錄清空。
- **「僅重試保存」不再蓋掉心跳寫入的內容（2026-11-15，ADR-0313；在 `dev`，等下一版）**：存檔裡有別處（心跳、別的裝置、工具）寫進的新內容時，不給「僅重試保存」，改給「改用存檔內容」；匯入時同意覆蓋就直接覆蓋。已知限制：一輪回覆中工具改了設定、收尾存檔又失敗時，只能改用存檔內容，這一輪的工具步驟與思考過程的顯示會不見（回覆文字還在）。
- **沒讀到清單就存檔會永久刪掉後端的連線與金鑰（既有資料遺失風險，還沒修；2026-11-05 ADR-0297 查證時確認）**：`GET /v1/ui/connections` 失敗或還沒回來時存檔，後端只收到瀏覽器本機那份，其他連線與金鑰被覆蓋。換過後端、全新瀏覽器都會走到。修法要加「讀過才准存」。
- **換後端要確認並真的登出（2026-11-05，ADR-0297）**：憑證只送回發它的後端；這個帳號在舊後端所有裝置都要重新登入。舊後端連不上時登出不生效，長效 cookie 留著；其餘限制見 ADR。
- **模型輸出的外部圖片不自動載入（2026-10-30，ADR-0294，PR A）**：聊天訊息與 artifact 的 Markdown 只經 `SafeMarkdown` 顯示；前端與 Touka 後端自己的圖片照常顯示（不帶 Referer），外部圖片改成「外部圖片（未載入）＋網站名稱」、點了才在新分頁開。流程圖改在隱藏的沙箱框裡畫（沿用 artifact 預覽的 CSP，畫圖當下的外部載入被擋），設定指令改不了樣式欄位，輸出再消毒掉外部網址，文字標籤現在看得到；同一張圖一次只送一個請求進框，串流時最後的完整圖不會排隊逾時（PR A2）。ToukaChat 的 `npm run dev` 只開網頁，開發終端伺服器已刪除；它用到的套件（`node-pty` 等）留到下一批依賴升級。
- **網頁版家對話不再重複送給模型（2026-10-29）**：網頁版一般（非無痕）聊天、目前對話就是家對話時，SoulLayer 不再插家對話（請求裡就是這個對話完整的線性路徑；2026-12-28 起由伺服器從存檔組，ADR-0386）；條件是請求帶 persistent `ui_persistence` 且路由核准 `ui_authorized`，兩者都要。子對話、SNS 家對話模式、IDE 與沒帶 `ui_persistence` 的請求照舊插入。約定寫在 PROXY_INTERFACE：沒帶 `stored_history` 的 persistent 請求必須送這個對話完整的線性路徑。
- **首次設定精靈改密碼後請重新登入、登入後接續（2026-10-23，ADR-0053 補記）**：第 2 步改完密碼不再直接前進（舊卡已被撤銷，ADR-0144），改請使用者重新登入；接續點存在瀏覽器（`useSetupResume`，1 小時、用過即刪），同一位管理員登入且還有沒設定完的項目時精靈開在下一步，登入頁看到有效接續點會說明。非臨時密碼時第 2 步可「保留目前密碼」；第 7 步會重讀狀態。只改 ToukaChat；登入頁其餘文字仍是寫死的英文（原本就這樣）。尚未部署。

- **模型失敗之後不用按按鈕（2026-11-06，ADR-0231 決定 6，路線圖 3c）**：後端回「生成失敗、沒寫」，畫面用 user 保存的版本把失敗那則（含「這一輪回覆失敗」標示）存一次，不跳保存提示；另一個裝置先改過時照舊提示。換靈魂那一輪、或這一輪的工具先改過對話（例如啟用技能）時模型失敗，照舊提示（ADR-0276）；這兩種情況按「停止」也照舊提示；停止沒送到、別的分頁按的停止、回覆剛好寫完或對話剛被別處改過時也是，其餘按停止不再跳（2026-12-24）。

## 也和這裡有關

- 實際驗證走真前端、真後端、假模型；目前走 Hook 全部事件與審批卡，先不列為必過：見 [tests.md](tests.md)。
- 管理員可設定 hook 擋下或要人確認，全部事件都接好了：見 [proxy.md](proxy.md)。
- 刪除湧現指數與端點；外部客戶端要自己拿掉這些欄位：見 [proxy.md](proxy.md)。
- 刪靈魂前先清隔離家目錄；舊 ID 要手動刪，密碼錯回 403：見 [isolation.md](isolation.md)。
- 心跳與 SNS 改每靈魂頻道；所有 writer 要一起升級：見 [heartbeat.md](heartbeat.md)。
- 不送取樣參數、沒設模型回 409、uv 冷卻期；有後續未做：見 [proxy.md](proxy.md)。
- 全停 Gemini 顯式快取、補金鑰範本；uv 映像待確認：見 [proxy.md](proxy.md)。
- 聊天要登入、Guest 退役、群聊只限靈魂；舊設定讀取時略過，群聊頁存檔會刪掉舊區塊：見 [proxy.md](proxy.md)。
- 互審指令逐條審批、卡片完整顯示；看板分不出等人核准：見 [proxy.md](proxy.md)。
- 三種模式、底線與審查員上線；繞過與準確率未解：見 [proxy.md](proxy.md)。
- AI 工作中可插話；部分廠商格式待實測，有已知限制：見 [proxy.md](proxy.md)。
- Ctrl+Enter 直接中斷這一輪；伺服器存檔不帶中斷紀錄：見 [proxy.md](proxy.md)。
- 主要模型分兩欄、模型名不分大小寫；現有值要自己確認：見 [proxy.md](proxy.md)。
- 修記憶「壞了卻顯示正常」；其餘限制列在待排小項：見 [memory.md](memory.md)。
- 演化先問人、MCP 不再拿金鑰；升級要檢查 MCP 連線：見 [isolation.md](isolation.md)。
- 記憶庫升級、向量失敗不刪事實、記憶來源；有限制與回復步驟：見 [memory.md](memory.md)。
- 對話有時間戳、舊對話直接歸檔；剪裁會開始真的生效：見 [memory.md](memory.md)。
- 模型只能叫這一輪列出的工具；舊短名靈魂要重新勾選：見 [proxy.md](proxy.md)。
- 可選擇一併清除備份裡的記憶；VPS 的 nginx 要補設定：見 [memory.md](memory.md)。
- 5.5 小工作少想、價目修正；審查員等待要手動改成 60：見 [proxy.md](proxy.md)。

## 待排小項
- 原頁還沒存完整內容就關掉，存檔又被自動剪裁或別的分頁推進時，重新整理不會重播，那一輪的工具步驟不會補回（ADR-0231 第 9 點；修之前同樣救不回來，只是會跳提示）。
- 這一頁存過的對話被別的分頁刪掉之後，再匯入同一個對話會算失敗一筆（`SESSION_NOT_FOUND`），不會重建。
- 家標記偶爾要等下一次清單重新整理才對（都不會擋存檔，ADR-0301 已知限制）：跟上別處的讀取或新對話的下載剛好在路上、這期間又把別段設為家；別的視窗把家換到這一頁開著的那段，自動跟上後原來的家也還標著；別的視窗換了家，這一頁直接在開著的那段再聊一輪；匯入覆蓋家對話。其他還在路上的讀取與清單 2026-12-15 修好。

- `useLegacySync` 不帶參數呼叫時，預設的 `agents=[]` 每次 render 都是新陣列，載入統計的 effect 會無限重跑、一直打 API；目前唯一的呼叫端有帶參數，所以沒有發生（ADR-0253）。
- ToukaChat 與 ToukaIDE 選 anthropic 協定時寫死 `max_tokens: 4096`（`ToukaChat/src/lib/connections.ts`、`ToukaIDE/src/providers/ChatViewProvider.ts`）；Anthropic 入口現在會把它帶給非 Claude 模型，這條路的輸出會被截在 4096（Gemini 2.5 連思考 token 一起算）。預設協定是 openai，只影響改選 anthropic 的人（ADR-0254）。
- `pickDefaultModel`（`ToukaChat/src/lib/default_model.ts`）沒排除 `owned_by` 是 human／touka 的項目；兩個下拉已改用 `isSelectableBaseModel`，預設模型的挑法還沒統一（ADR-0254）。
- 模型工坊的改名在後端成功、回應卻在網路上遺失時，畫面還記著舊 ID，重新整理前存不進去（ADR-0254 2026-10-25 補記）。
- 重置卡的「將清除」清單沒有寫活動時間軸（段 4 起重置會清），要不要補由段 4 另排（ADR-0267）。
- 這輪助理節點的後端完成時間會被前端完成時間取代（前端收尾時把那一則整則送回，兩者差網路延遲）；要保留得讓串流終態事件帶後端時間（改合約）（ADR-0264）。
- 登入與註冊頁的卡片貼在畫面左邊，沒有置中：`body` 是左右排列，`main` 沒有撐滿寬度。頁面上的標題與按鈕仍是寫死的英文（禁令 58），和新的「連線到」混在一起（ADR-0297 實際驗證的截圖看到，既有問題，沒有改）。
- 連線設定按取消或新網址連不上之後，剛填的內容（含金鑰）要重打：表單在送出當下就清空，不等確認結果（ADR-0297 審查時看到）。
- 登入頁沒有改後端網址的地方：新後端之後掛掉、或連得上但沒帳號時，未登入的人只能清瀏覽器資料（ADR-0297）。
- 串流 401 續期後重送的既有問題：帶保存範圍的 `fetchChatStream` 重送時標頭還是舊卡，範圍檢查比對不符會丟 AbortError，這次重送不會成功（ADR-0297 審查時讀程式碼發現，沒有實測、沒有改）。
- 沒有入口的 `/connections` 舊頁與沒有生產呼叫端的 `useAgentSSE` 可以刪；後者不走統一出口（ADR-0297）。
- h2 附帶發現、未修：ToukaUI 的 `openDiff`（不帶伺服器前綴）回 `resource_not_found`；ModelStudio 的工具選單是空的（端點沒回它讀的 `data.tools`）（ADR-0269）。

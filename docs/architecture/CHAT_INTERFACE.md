# ToukaChat 對話介面文件 (Standardized Chat Interface)

> **TL;DR** — 所有 HTTP 請求走 `fetchTouka()`（FETCH_SSOT）；`localStorage.*` 必須用 `useLocalStorage` hook（LOCALSTORAGE_SSOT）；`console.*` 禁止，`error_handler.ts` 靠行內 noqa（CONSOLE_BAN）；來回計算 SSOT：`countRounds()` in `export-utils.ts`；模型輸出的 Markdown 只經 `SafeMarkdown` 顯示（外部圖片不自動載入，ADR-0294）；ToukaChat 跑在 port 3001（`npm run dev` 只開網頁）。

## 家對話的形象（ADR-0351 PR 4）

- 資料層 `hooks/useAvatarSync.ts`（ChatProvider 掛一行）：家對話（非舊家、非無痕）才讀 `GET /v1/ui/avatar`；換對話或靈魂時上一個形象先清掉、舊請求中止，換帳號後端重來；任何一段對話的工作結束（`SessionActivityProvider` 經 `hooks/useWorkEnded.ts` 通知）、回到分頁帶 `since`，形象列的「重新載入形象」不帶；圖片 `GET /v1/ui/avatar/image` 只抓快取沒有的、同時最多 4 張、只收合約列的圖片類型，409 不帶 `since` 重抓清單一次、429 等一下再試（清單也是）。狀態在 `useAvatarStatus`（圖、讀不到的原因、抓不到幾張、略過的檔案、`saveView`／`loadView`（綁在讀到形象的帳號後端與靈魂）、`reload`）。
- 成品清單 `useArtifacts` 多 `avatar` 欄位與 `setAvatar`：不在 `artifacts` 裡、不參與編號、重新擷取不洗掉；新出現或換對話時選它，回覆結束指定的成品出現才改選。形象成品是 React 成品，節點是合成的 `touka-avatar:<版本>.<第幾次換上>`（`lib/avatar/avatarFrame.ts`）：換上的圖組合變了就換、放進框的鍵，只換圖或補到缺的圖都重新掛載；預覽結果不記給靈魂。是不是形象框由 `ArtifactView` 明確告訴 `ReactRenderer`（`isAvatar`），不看節點前綴；選著形象時下方導覽編號是「-」、「較新」回到最新的成品。
- 形象框：`buildChatSignalHelper(nonce, {view})` 只在形象框多 `window.toukaView`（每次建框時讀的記住的檢視）、`toukaChat.onAssets(fn)`（框說「我在」之後頁面送一次 `{名稱: Blob}`，框裡轉成 blob 網址）、`toukaChat.saveView(v)`；頁面端 `hooks/useAvatarFrame.ts` 只收這個框、這個 nonce、「我在」之後的，照 `lib/avatar/avatarView.ts` 驗（`scale`、`x`、`y` 三個數字、範圍常數），框送來時就定好存到哪裡，停手一秒存進本機儲存（鍵＝帳號＋後端＋靈魂；帳號或後端不算數了就不存），不重新掛載。
- 面板底下 `components/artifacts/AvatarBar.tsx`：切到形象、重新載入、讀不到的原因（含忙、連不上）、抓不到幾張、略過幾個檔案與原因代碼；不顯示圖片名稱。對話列選單（家對話）多「形象來源」子選單，經 `hooks/useAvatarSource.ts` 設定或清掉（`PUT`／`DELETE /v1/ui/avatar-source`），被拒照錯誤碼與原因提示。
- 點擊照 ADR-0348 B2：形象成品的對話是家對話、可以開點擊開關；版本換時開關關掉。

## 專案的 git：頂列分支、側欄 git 區塊、diff 對話框（ADR-0341 PR 2）

- 資料層 `hooks/useProjectGit.ts`：`useProjectGitHead(projectId, key)`、`useProjectGitStatus(projectId, key)`（`{status, loading, busy, failed, refresh}`）、`fetchGitDiff(projectId, path, {base, expect})`、`useTurnEndKey()`（這段對話送出中 → 沒在送時加一）。這個分頁的請求排成一條、一次一個（和後端每人一個一致，換專案也排），每個最多等 20 秒（`GIT_REQUEST_TIMEOUT_MS`，含送出前續期 token 的等待）；頂列讀不了，或第一次讀就忙碌時回 `state: "unreadable"`（只記最後一個專案的結果）；還沒開始的同一個網址共用，已經開始的不共用（排一個新的，結果才看得到剛改的檔）；429 `PROJECT_GIT_BUSY` 時 `busy`，保留上一次的結果、說明用 `errorMsg`；不輪詢。型別是 `lib/types.ts` 的 `GitHeadView`、`GitStatusView`、`GitFileView`、`GitCommitView`、`GitDiffView`。
- 頂列：`MainAreaControls` 多一個插槽 `projectSlot`，對話畫面放 `layout/ProjectBranchChip`（「專案名・分支」，沒綁專案不顯示；worktree 小標記；`push_to_main` 提醒；讀不了〔`no_git` 以外〕時的問號；報讀器標籤含 worktree 數量與這兩種提醒）；手機版放在頂列標題旁。
- 專案側欄（`ProjectSidebarView`）最上面多 `projects/GitPanel`（`key=projectId`）：分支、最近的 commit、衝突／已暫存／已修改／新檔，最下面一律有一句提醒（自己在資料夾打 git 會照 repo 的設定執行程式；沒有 git、讀不到、忙碌時也有）；點檔名開 `git/DiffViewer`（對話框最高 85% 畫面高、超過在裡面捲，標題與 diff 區不被壓縮；和上次 commit 比；PR 3 的回合卡片也會用 `base`、`expect`）。
- 顯示規則 `lib/git_display.ts`：一律純文字。`shownGitName`（檔名、分支、worktree、專案名）把控制、格式、私用、未指定、行段分隔、孤立代理字元、預設可忽略的字元、點字空白與一般空白以外的空白寫成跳脫碼（反斜線寫兩個）；`shownGitText`（commit 訊息、作者）另外留下 tab、全形空白與表情符號的選擇符；`shownDiffLine` 再拿掉行尾一個 CR（CRLF 的檔整份說一次）。後端 `git` 工具（PR 4b，`utils/hidden_text.escape_hidden`）跳脫同一組字元，寫成 `\u{XXXX}`（給模型看：後面的字才算新的字，遮金鑰的樣式比得到），`test_git_tool.py` 對照。`gitStateKey` 是讀不了時的說明，`gitPushUnknown` 決定要不要另外說「看不出不帶參數的 git push 會推到哪裡」。diff 的行和最長那行一樣寬、可以橫向捲到行尾（不裁長行）。
- 回合卡片（PR 3）：`turn_files` 事件過 `connections.ts` 的白名單，`stream_tree` 照 `lib/chat/turnFiles.ts` 的 `parseTurnFiles` 驗過後存進助理節點的 `changedFiles`（整份換掉；型別是 `unknown`，存下的也照同一個函式讀）；`MessageItem` 在回覆下方放 `chat/TurnChangesCard`。點檔名開 `git/DiffViewer`（`base` 是回合開始的 HEAD、`expect` 是回合結束的內容編號；沒有內容編號也沒有行數的檔〔隱藏、太大〕不帶 `base`，和 HEAD 比；`project` 是 `null` 時不能點）；`buildApiHistory` 只送內容，卡片不送給模型。

## 網頁換成後端的本機名字（login-refresh PR 1）

- `lib/canonical_host.ts` 的 `settleLoopbackHost(activeProxyUrl, defaultProxyUrl)` 在 `AuthContext` 登入啟動、打 `/auth/refresh` 之前呼叫。網頁與生效的後端（`getActiveProxyUrl()`）都是 `localhost` 或 `127.0.0.1`、名字不同、協定相同，而且生效的後端網址經 `normalizeProxyUrl` 等於 `CONFIG.PROXY_URL` 時，`location.replace` 到後端的名字（埠、路徑、查詢、`#` 原樣），加一次性記號 `touka_loopback=1`，這次不續期、保持載入中。到了新網址看到記號只用 `history.replaceState` 拿掉，不再換，所以最多換一次。
- 原因：兩個名字在瀏覽器是不同網站，refresh cookie（SameSite=Lax）在跨網站的回應裡存不下，重新整理就登出。`[::1]`、區網、公開網域、`vscode-webview://`、使用者在設定頁改過的後端網址都不換。本機名字清單在 `lib/loopback.ts`（`markdownImagePolicy` 共用）。實際驗證：`e2e-real/loopback-host.spec.ts`。
- 已知限制：後端只信任開在 Touka 網頁埠（`CHAT_PORT`，沒設就是 3001）的本機與私網網頁，加上明列網址（ADR-0337）；兩種本機名字在網頁埠都算，所以換名字不會讓設定頁被拒。網頁開在別的埠又沒設 `CHAT_PORT` 時，連後端都會被拒。舊名字底下存在瀏覽器的東西（主題、草稿）不會跟過去；新名字底下另外存過的後端設定照那邊的生效（例如那邊存的是另一種名字，換過去之後名字又不一致，重新整理照樣登出、也不再換）。

## 成品區的順序與 React 成品（artifact-feedback PR 1）

- 順序：成品清單（`hooks/useArtifacts.ts`）一律舊的在前，編號 1～N 由舊到新；下方左邊「較舊」、右邊「較新」，按鈕與面板上的 FIT／SIZE／PREVIEW／CODE／套用到專案都走翻譯（`artifacts.artifact_view.*`）。「套用到專案」（含程式碼區塊的 APPLY）瀏覽器裡不顯示：後端沒有這個功能。程式只留著送給 VS Code 的那一條，但擴充功能用自己的畫面、不載入這個前端，所以目前沒有地方用得到。串流中的新成品加在最後。
- 來源：重新擷取（`hooks/useArtifactExtractor.ts`）時每個成品記著來源回覆的節點 id（`nodeId`）。去重只在同一則回覆裡（`extractArtifacts` 做），不同回覆一字不差的成品各留一個。
- 編號：重新擷取時節點 id、種類、內容（B1 起也比對話）都相同的成品沿用原本的 id，預覽框（`key` 是 id）不重掛，React 成品的狀態不會因為打字等重畫而歸零；什麼都沒變時 `loadArtifacts` 回傳原本的 state，不通知畫面。串流中加的成品沒有節點 id，回覆結束後的第一次重新擷取會換成帶節點 id 的新編號（預覽框重掛一次）。
- 選取只有一條規則（store 的 `loadArtifacts`）：回覆結束時 `finalizeStream(文字, 節點 id)` 用 `selectWhenLoaded` 指定這則回覆的最後一個成品（連節點 id 一起比），之後的重新擷取出現它就選它，換對話時作廢；沒有指定時，原本選的還在（節點 id、種類、內容都相同，B1 起也比對話）就保留，不在就選最新的。回覆裡沒有成品時不指定，保留原本選的。
- 串流中記的成品 id 只在送出中使用：`ChatProvider` 只在 `isSending` 時餵 `processStreamChunk`，記著的 id 不在清單了（已被重新擷取換掉）就不重加、不選，換對話時清掉；`finalizeStream` 不再用這些 id 加、改或選，免得選到失效的 id 讓預覽變空白。
- React 成品：框裡的 `require` 只在名稱完全是 `react` 時交出已載入的 React，所以照一般寫法開頭 `import React from 'react'` 的元件能預覽；其他匯入（圖表庫、圖示庫、`react-dom`）照舊顯示「不支援匯入」（ADR-0114 修訂）。實際驗證：`e2e-real/artifact-panel.spec.ts`。

## 成品預覽結果給靈魂看（ADR-0339，artifact-feedback PR 2）

- 成品名稱（`lib/parsers/artifact-extractor.ts`）：`<touka_artifact title=…>` 寫明的最優先；網頁成品再來用它自己的第一個 `<title>`（壓成一行、還原 entity，串流中還沒寫完就先不用；在 SVG 裡的不算，那是圖形的說明）；都沒有才從程式碼區塊上面 3 行的文字找，找不到用預設名稱。這個名稱會顯示在成品區，也是靈魂收到的預覽結果裡的名稱。
- 網頁、React 預覽用 `components/artifacts/CheckedFrame.tsx`（`hooks/useArtifactRenderReport.ts`）：框的文件用 `srcDoc` 在掛上前設好，CSP 之後依序是對話狀態的 `window.toukaChat`（ADR-0348）與 `sandbox.ts` 的回報程式（`buildCheckReporter`），再來才是成品程式。只收 `event.source` 是這個框的訊息（監聽在 commit 時註冊）；nonce 每次換，只分辨同一個框的不同次渲染。同一份文件最多認 `MAX_FRAME_RUNS` 次執行（超過就不理、也不判斷換頁）、每次執行只收第一則回報。React 成品的結果記在產生那個框的內容名下。
- 狀態：有問題是出錯、`REPORT_TIMEOUT_MS` 內沒回報是沒能檢查；框 load 的次數比執行次數多、`RELOAD_HELLO_WAIT_MS` 內沒有新的執行就算換頁，移除框並說明（成品還沒綁到回覆節點時不判斷）。流程圖的語法錯是 `MermaidSyntaxError`，其他失敗算沒能檢查；React 轉譯失敗算出錯。預覽下方一行小字（`PreviewCheckStatus`，`artifacts.check.*`）。
- 結果只放記憶體（`lib/artifacts/renderCheckResults.ts`），換帳號、換後端時清掉。`StreamRegistryProvider` 送新訊息時，用 `renderChecksBefore` 帶它前面那一則 assistant 回覆的結果（最多 5 筆，其餘算 `more`），群聊、無痕、被停止或出錯的回覆不帶；`fetchChatStream` 只在送給 Touka 後端時放進 `artifact_checks`。前端型別 `ArtifactRenderReport` 寫在 `lib/artifacts/renderCheck.ts`（欄位寬鬆接收，合約裡沒有 schema）。實際驗證：`e2e-real/artifact-checks.spec.ts`。

## 成品框收得到對話狀態與情緒標籤（ADR-0348，Touka 娘前置 PR A）

- 框裡：`window.toukaChat.onState(fn)` 註冊時先給一次目前的值（預設 `{state:"idle", emotion:"neutral"}`），之後每次變化都給，回傳取消函式。`state` 是 `idle`／`thinking`／`replying`，`emotion` 是 `neutral`／`happy`／`shy`／`angry`／`sad`／`surprised`。只認 parent、這個 nonce、名單內的值（`sandbox.ts` 的 `buildChatSignalHelper`，放在回報程式前面）。
- 算法：`lib/artifacts/chatSignal.ts` 的 `chatSignalOf(getLinearMessages(history), isSending)`。照畫面上的那條路；送出中最後一則助理節點有正文是在回覆、否則在想；表情跳過正在串流的那則往前取，沒有標籤是平常。ChatProvider 用 `useChatSignalSync` 寫 zustand store（`hooks/useChatSignal.ts`，值沒變不寫）。
- 送的時機：`hooks/useChatSignalRelay.ts`，在 `CheckedFrame` 裡。`useArtifactRenderReport` 的 `liveRun` 不是 null（這次執行說了「我在」、之後的 load 都跟上了）才 `postMessage(…, "*")`；值或執行換了才重送。不是防線：成品可以先送假的「我在」再跳走（見 ADR-0348「修不到的」）。
- 情緒標籤：`lib/artifacts/emotionTag.ts` 的 `readEmotionTag`。回覆裡的【開心】這類，六個中文名或英文別名（不分大小寫），取最後一個；程式碼區塊、行內程式碼、`<touka_artifact>` 裡的不算。回覆下方的小字 `components/chat/EmotionMarker.tsx`（`chat.emotion_marker.*`），`ChatArea` 傳 `streamingReply` 讓正在串流的那則不顯示；回覆原文照留。
- 成品記著自己的對話（`Artifact.sessionId`，B1）：擷取時帶上目前的對話，比對同一個成品時也比它；`useChatSignalRelay` 只送給目前這段對話的成品。切到正在送的對話時清單照舊不換：舊成品收不到新對話的狀態，停在最後一次收到的值（例如回到一半切走就一直是在回覆）；那則還在回的回覆裡的成品當下就記成新對話、收得到。跨對話這段只有單元測試；`e2e-real/chat-signal.spec.ts` 驗單一對話的狀態。
- 點擊送回對話（B2）：框裡 `window.toukaChat.touch(part)`，部位有 17 個、不分左右（2026-12-08）：`hair`（含額頭，就是摸頭）、`cheek`、`eye`、`nose`、`mouth`、`neck`、`shoulder`、`upper_arm`、`forearm`、`hand`、`upper_chest`、`chest`、`belly`、`crotch`、`thigh`、`calf`、`foot`；之前的舊名（`head`、`head_pat`、`face`、`body`）不收（維護者 12/08 決定，還沒有照舊名寫的成品）。開放的對話（`lib/artifacts/chatTouch.ts` 的 `touchAllowedFor`：靈魂的家對話、模型是這個靈魂、Manual 或 Auto、沒開深入研究與 MCP 動態掛載）裡，預覽下方有「讓點擊送進對話」開關（`components/artifacts/TouchSwitch.tsx`，`artifacts.touch.*`），預設關、跟著預覽框。`hooks/useChatTouch.ts` 收點擊：像真人（含焦點是真人點進框的，框自己 `focus()` 搶的不算）、待機滿 5.5 秒、過了冷卻期才收，停手 1.5 秒合成一句（`chat.touch.*`），送出前再檢查一次。送出口在 `hooks/useChatTouchPort.ts`：ChatProvider 的 `useChatTouchPortSync` 提供 `sendFixed`（走 `handleSendStream`，不帶附件、不動輸入框，`skipArtifactChecks` 不附預覽結果）與送出進行中旗標，並記上層自己的操作時間與焦點怎麼進框的（`focusEntry`）；每分鐘最多 3 則，連續 5 則沒自己送出就關開關。只差焦點不是真人點進框時，開關下方說明怎麼解開（`stuckOnFocusEntry`、`artifacts.touch.refocus`，2026-12-08）。實際驗證：`e2e-real/chat-touch.spec.ts`。

## 網頁不能被其他網頁框住（ADR-0337）

- 兩層：正式映像（`serve out`；不帶 `-s`，每個網址送自己的頁面，不認得的一層網址由 `src/app/not-found.tsx` 帶回首頁）由 `public/serve.json` 讓每個回應帶 `X-Frame-Options: DENY` 與 `Content-Security-Policy: frame-ancestors 'none'; frame-src 'none'`（後者 2026-12-08 起：頁面裡的框不能載入或換到任何網址，框不能靠換頁帶走資料；WebRTC 仍擋不住，見 ADR-0337 修訂；Touka 自己的框都是 `srcdoc`，不受影響；實際驗證的網頁伺服器 `e2e-real/lib/static_web.ts` 照這份加同樣的標頭）；`npm run dev` 等不經過 serve 的情況由網頁最外層（`AuthProvider` 外面）的 `components/security/FrameGuard.tsx` 擋。
- `FrameGuard` 在模組載入時同步判斷（`lib/framed.ts` 的 `isFramed()`：`window.top !== window.self`，不分來源）。被框時只顯示一行提示（`app.frame_guard.open_directly`），`AuthProvider` 那一層從來不掛上、不續期、不打 API。主控台會出現一次 React 418（和預先產生的 HTML 不同），是預期的；**不能**把判斷移到 `useEffect` 或 `useSyncExternalStore`，那樣第一輪會照預先產生的 HTML 掛上 `AuthProvider`，被框的那份就會去續期換卡。
- `serve` 啟動時用 Ajv 檢查 `serve.json`，格式不對網頁容器會一直重啟：`tests/unit/serveConfig.test.ts` 用 serve 自己的 schema 把關。Touka 自己的框（成品預覽、流程圖）用 `srcdoc`，不受影響。VS Code 內建的簡易瀏覽器把網頁放在框裡，開不了 Touka。實際驗證：`e2e-real/other-port.spec.ts`（正式標頭下被瀏覽器擋下；`serve-headers=off` 模擬開發模式時驗 `FrameGuard`）。

## 專案側欄的檔案樹（ADR-0332，2026-12-30 補記）

- 右側「專案」分頁的檔案樹：節點有 `other_projects` 時，資料夾名稱下面寫「裡面是其他專案的資料夾，這裡不列」（`projects.project_sidebar_view.other_projects`），展開也是空的；`@` 的清單同一份資料，所以也列不到。

## 專案側欄的「給審查員的規則」（ADR-0340 E3）

- 右側「專案」分頁（`ProjectSidebarView`）在最近檔案變更下面多一區 `ProjectReviewerRules`（`key=projectId`，換專案就重來）：顯示目前的規則與字數（超過上限標紅、說明）；`can_edit` 時有「從 AGENTS.md 匯入」（只放進欄位，不存）與「儲存」（沒改過、超過上限時不能按）；不能改的人欄位唯讀、沒有按鈕。讀不到規則時整區不顯示。說明寫明規則會送給審查員用的模型廠商。
- 資料層 `useProjectReviewerRules(projectId)` 回 `{view, isLoading, save, importFromAgentsFile}`，經 `fetchTouka` 打 `GET`／`PUT /v1/ui/projects/{id}/reviewer-rules` 與 `GET .../reviewer-rules/import`（id 經 `encodeURIComponent`）；失敗回 `{ok: false, code?}`，畫面用 `errorMsg(code)` 說原因。匯入時伺服器拿掉看不見的字元，`hidden_removed > 0` 時畫面另外提醒拿掉幾個。型別 `ReviewerRulesView`、`ReviewerRulesImport` 由 `api.ts` 產生（`lib/types.ts` 別名）。字串在 `projects.reviewer_rules.*`。

## 專案側欄的「不用再問的事」（授權清單，ADR-0357）

- 右側「專案」分頁在「給審查員的規則」上面多一區 `ProjectReviewGrants`：逐筆顯示完整原話、標明「審查員的理解」的範圍、整個專案或只限那段對話、日期，以及出處（還在清單裡的對話可以點過去）。一筆都沒有時整區不顯示；讀不到時說讀不到與原因。刪除先用 `Dialog` 確認，裡面再寫一次原話與範圍。
- 原話與範圍經 `lib/visible_text.showWords` 把看不見的、看起來是空白的字元標成跳脫碼（換行、tab、表情符號的樣式字元照留），連續的空行縮成一行。
- 資料層 `useProjectReviewGrants(projectId, refresh)` 回 `{grants, ready, failed, code?, remove}`（`ready` 是讀過了沒），經 `fetchTouka` 打 `GET`／`DELETE /v1/ui/projects/{id}/review-grants`。`AUTH_PERMISSION_DENIED` 當成沒有這一區、不算錯誤（`denied`），其他失敗（含要先完成本人驗證的 403）`failed`；刪除遇到 404 算刪掉了；側欄的重新整理鈕讓 `refresh` 加一就重讀；只收最後一次讀取的結果，晚到的舊回應不會把刪掉的放回來。
- 聊天裡的提示 `ReviewGrantNotice`（PR-B2a）：審查員記下或取消一筆時，`TurnNoticeList` 在回覆下方另外顯示（不是警告，也不收合），寫範圍與原話的前 300 字；記下的可以展開，用同一個資料層從清單讀完整原話，共用 `GrantItem` 的刪除。清單裡沒有那一筆就說已經刪除或不再有效，沒有權限看、讀不到各自照實說。側欄的清單要按重新整理才會更新。

## 專案頁的下載按鈕（ADR-0332 PR B）

- 每張專案卡片都有一直看得到的「下載」按鈕（`projects.projects_view.download_aria` 帶專案名稱）；資料夾在電腦上的專案沒有，檔案本來就在那裡（ADR-0378）。按下先跳 `confirmToast`：zip 裡是代理人寫的程式，用 VS Code 開時選「不信任」（`download_confirm_message`）；確認後才下載；打包時按鈕停用並顯示 `download_in_progress`。
- `useProjects.downloadProject(project)` 回 `ProjectDownloadResult`：經 `fetchTouka` 打 `GET /v1/ui/projects/{id}/download`（id 經 `encodeURIComponent`），成功時把 blob 交給暫時的 `<a download>` 存檔、40 秒後收回網址，回 `{ok: true}`；被拒絕是 `{ok: false, code?, reason?}`；斷線只有 `{ok: false}`。不做帶 token 的下載連結。
- `lib/project_download.ts`：`projectDownloadFileName(name, now)` 是專案名稱（Windows 保留字元、控制字元、雙向控制字元換成 `_`，去掉頭尾空白與點，最多 60 字，空的用 `project`）加 `-YYYY-MM-DD.zip`；`projectDownloadFailureText` 選一句：`VALIDATION_ERROR` 加下載的原因 → `download_reasons.<原因>`，加專用空間的形狀 → 和登記同一句 `space_reasons.<原因>`；`REQUEST_TOO_LARGE` 加超過上限的原因 → `download_reasons.<原因>`；`PROJECT_DOWNLOAD_BUSY`、`PROJECT_FOLDER_TAKEN` → 錯誤碼的說明；`PROJECT_FOLDER_MISSING` → `download_folder_missing`；`AUTH_PERMISSION_DENIED` → `download_not_allowed`（只有主人能下載）；其他 → `download_failed`。

## 專案頁的清單與編輯（2026-12-17）

- 專案清單只有 `ProjectProvider` 這一份（專案頁、側欄分組、頂列、右欄專案分頁都讀它）。專案頁新增、編輯、刪除成功後呼叫 `refreshProjects()`；刪除另外重抓對話清單（後端會清掉對話的專案欄，對話版本跟著變）。只收比已經放上去的新的那次；登入狀態翻轉時清空重讀，還在路上的不收。右欄的重新整理也會重抓。
- 表單是 `components/projects/ProjectForm.tsx`，新增與編輯共用，在清單上方；按編輯或新增時焦點移到名稱欄（畫面跟著捲上去）。編輯帶原本的編號打 `POST /v1/ui/projects/save`。換資料夾時先提醒後果（檔案不搬、授權不再算、專用空間清 HOME）；右欄發現資料夾換了會重讀檔案樹、git 與授權。路徑範例取自 `GET /v1/ui/settings/workspace` 的 `project_space`，沒有就用本機寫法。
- 新增專案時可以「建一個新資料夾」（`NewFolderField.tsx`，ADR-0395）：回應的 `new_folder.available` 是真的才有這兩個選項，預設選它；人已經打了路徑、位置是「我的電腦上」、編輯現有專案時都不出現或不搶。資料夾名稱從專案名稱建議（`lib/new_folder.ts` 的 `suggestFolder`；有英文以外的字就留空），人改過就不再跟。儲存打 `POST /v1/ui/projects/new-folder`，成功後重抓清單。不能建時只剩路徑欄，照 `new_folder.reason` 說為什麼；舊後端沒有這一欄，畫面和以前一樣。
- 側欄的專案分組用名稱記收合狀態，改名後那一組會重新展開。

## 專案的資料夾在電腦上（ADR-0378）

- 表單的規則只在 `lib/project_place.ts`（看得到什麼、缺什麼、存下去會怎樣、送什麼出去），`ProjectForm`、`ProjectPlaceField` 只負責畫。打開編輯先讀 `GET /v1/ui/projects/{id}/place`，讀到之前不能存；同時重抓專案清單；填的路徑與資料夾用讀到的，不用清單上的，因為清單可能是別的分頁改之前的；名稱和說明沒打過的跟著重抓的清單。回應的比對碼原樣送回。「我的電腦上」只有管理員看得到，另外就是專案已經在自己電腦上的主人（被降級的還收得回來：可以拿掉資料夾、改回 Touka 裡）。只有管理員、而且用得到時才問小幫手（`useLocalHelperFolders`）；一般使用者不送請求。
- 主人自己選的才送資料夾清單；不是主人的只送名稱和說明（換 Touka 裡的路徑照舊）。存的時候回 `PROJECT_PLACE_CHANGED` 或 `folder_required`：重抓清單、重讀位置，打好的名稱和說明留著，不自己重送。
- 資料夾現在能做什麼由 `components/projects/computer_folders.ts` 一處說，專案卡片、表單、右側欄都用它。小幫手離線、太久沒回報、配對的是別人時只說一次原因，資料夾只寫名稱，不說成沒有開放；名單沒列完（`omitted`）時找不到的也不說，表單說還有幾個沒列出來。
- 存好或刪除之後，回應的 `still_stopping` 不是零或 `unseen` 是真的，就說處理了哪個專案、電腦上還有幾個程式沒確認停下來（數的是那個人全部還在停的，不只這個專案的）、去哪裡看（刪的是別人的專案時，請專案主人在他的電腦上看）。下一次存檔回零個不收掉這句話：那只是那一次沒有要停的。
- 右側欄：這種專案不讀檔案樹、git、授權、最近的變更；多一塊 `ProjectComputerPanel`，說這段對話的靈魂還缺哪個工具、要不要開租約；靈魂還有別的擁有者、群聊、無痕對話只說那一句，因為勾什麼都用不到。右側欄收起來就不問小幫手。換到讀不到的專案時說讀不到，不留著上一個專案的內容。頂列的分支不問 git，寫「在電腦上」；沒有主人的不寫，因為不知道在哪裡。
- 對話選單：別人的、沒有主人的停用並說為什麼；群聊和無痕對話放得進自己的，但說用不到電腦上的資料夾；形象來源不能選電腦上的專案。移出自己電腦上的專案，存好之後說哪些程式會停。
- 改到電腦上之前（`placeNotices`）：照讀位置時的 `leaving` 說，能下載的放下載按鈕（和卡片同一個流程，同時只做一個），不能的說原因和怎麼留一份（`keepACopy`：不在專用空間的自己複製，在專用空間的照 README_QUICKSTART 從 Docker 拿，資料夾不見了的不提）；有靈魂的形象放在裡面時說是誰的；`SYSTEM_ERROR` 說查不出來。
- 到設定的「本機小幫手」一律用 `HelperSettingsLink`：只有管理員看得到，開新分頁（`?view=settings&tab=local_helper`），填到一半的表單才不會不見。
- 這種專案的對話打 `@`（`MentionInput` 的 `noFiles`，那句話由 `lib/mentions.ts` 的 `noFilesText` 給）：不讀檔案清單，說檔案帶不了，讀螢幕的人也聽得到。`@codebase` 還能選，列著時 Enter 是選它；只有說明時 Enter 照樣送出，Esc 先收起說明。送出時後端回 `PROJECT_ON_COMPUTER` 也說是這個原因。群聊和無痕對話不叫人請靈魂去看。
- 放不進專案（403 加 `project_has_no_owner`、`not_your_project`、`conversation_has_no_owner`、`not_your_conversation`）永遠存不進去，`SessionListProvider` 不停在「還沒存好」：原本就有的對話退掉這個修改、留著排在後面的；全新的對話改成一般對話（畫面先改）再存一次；按「僅重試保存」時遇到，放回存檔的專案，其他修改照樣存。送訊息時帶的 `project_id` 取存好之後的。`place_unknown`（500）照舊當成沒確認。

## 專案頁登記失敗的原因（ADR-0332、ADR-0378）

- `useProjects.saveProject`、`deleteProject` 回 `ProjectSaveResult`：成功是 `{ok: true, left}`（`left` 是還沒確認停下來的程式）；被拒絕是 `{ok: false, code?, reason?}`（`getResponseErrorCode`、`getResponseDetailString(res, "reason")`；斷線時兩個都沒有）。
- `lib/project_save_wording.ts` 的 `projectSaveFailureText` 選一句：`VALIDATION_ERROR` 加專用空間的原因 → `projects.projects_view.space_reasons.<原因>`；`PROJECT_HOME_NOT_CLEARED` 加不會自己好的原因（`protected_location`、`scan_limit`、`executor_no_project_root`、`executor_project_root_mismatch`）→ `projects.projects_view.home_reasons.<原因>`；資料夾在哪裡、上一位主人是別人（`left_by_someone_else`）的原因（`PLACE_REASONS`）→ `projects.place.reasons.<原因>`；在專案頁要說得更清楚的錯誤碼（`PLACE_CODES`）→ `projects.place.codes.<錯誤碼>`；建新資料夾時另外有 `PROJECT_FOLDER_NOT_CREATED` 的原因、`new_folder_name`、名稱還登記著（`PROJECT_FOLDER_TAKEN`，不管原因都請人換一個名稱）與執行器沒好的說法（`projects.new_folder.*`），連不上或說明太籠統時說「沒有建好，或還不知道結果。先看下面的清單…」（`projects.projects_view.new_folder_failed`）；建新資料夾沒成功時，不管原因都重抓清單；其他錯誤碼 → 它自己的說明；沒有錯誤碼，或說明太籠統的三個（`AUTH_PERMISSION_DENIED`、`SYSTEM_ERROR`、`VALIDATION_ERROR`）→ `projects.projects_view.save_failed`（刪除是 `delete_failed`）。表單保持開啟。
- 審批卡的 `project_not_in_executor` 改說專案不在專用空間（`touka-projects`）與怎麼放進去；`contains_project_space` 說專案的資料夾包住專用空間、為什麼每條都要核准、核准的那一條碰得到裡面的專案。

## 刪掉的代理人的舊對話（ADR-0326 PR 3a）

- `Session.former_agent_id`：解除綁定時綁的是誰（代理人刪掉、名字給了新代理人）。只能看，存檔不收。
- 側欄（`SessionTree`）：沒有 `agent_id`、有 `former_agent_id` 的對話，模型標籤顯示「原本：名字」（`session_tree.formerAgentName`，去掉 `ToukaSoul` 前綴；用中性的「原本」，名字也可能是一般模型）；這種對話落到「其他」，不進同名新靈魂的資料夾。
- 匯出（`formatToOpenWebUI`）的模型名依序 `agent_id`、`home_for_agent`、`former_agent_id`、目前選擇。
- 打開這種對話不自動切模型；送出前照舊先把 `agent_id` 存成目前選的模型（`useChatStream`），等於改綁。

## 開發者通道設定頁（ADR-0335 PR 2，暫時功能）

- 分頁 `dev_channel`，只有 admin 看得到。資料層 `useDevChannel`（開關、憑證）與 `useDevChannelHistory`（`GET /v1/dev-channel/admin/history`，手動重新整理，只採用最後一次請求的結果）。
- 憑證明文只在 hook 的記憶體，不寫瀏覽器儲存；可複製、可隱藏，離開頁面或狀態顯示沒有憑證時就清掉。打開、重新產生、作廢先確認；關閉直接送。失敗時照錯誤碼顯示原因。
- 回報與公告只當純文字（`whitespace-pre-wrap`），看不見的字元用 `lib/visible_text.ts` 換成跳脫碼；回報上方固定標示是代理人寫的資料。讀不到或檔案壞掉時照實顯示，不當成沒有回報。

## 本機小幫手設定頁（ADR-0312）

- 分頁 `local_helper`，只有 admin 看得到。資料層是 `useLocalHelper`，每 10 秒更新狀態。
- 配對碼只放在 hook 的記憶體，不寫瀏覽器儲存，離開頁面就沒了。換新和解除都要先確認。
- 讀不到狀態時照實顯示，不當成沒配對。搬移與刪除照 Touka 的模式核准（見下一點），碰到小幫手的底線才在小幫手視窗按。
- 請小幫手開放資料夾（ADR-0320）：只給收不下整份設定的小幫手（0.18.0 以前；`sets_workspaces` 是 `false`），新的用「新增工作區」（見下面）。配對而且小幫手開著時，這一頁多一個 `LocalHelperOpenFolder` 區塊（小幫手離線時按鈕停用）（狀態由 `LocalHelperTab` 用 props 傳下去，不另開計時器）。資料層是 `useLocalOpenRequest`：去掉前後空白與一組引號後 POST，自帶中止訊號（離開頁面就中止、最多等 170 秒）。小幫手一定跳視窗，結果要等人在小幫手決定或 2 分鐘到；關掉頁面不會撤回。先看 HTTP 狀態：403、409 才用 `getResponseErrorCode` 查代碼，422 是路徑不合格式，401、5xx、網路錯誤說沒有收到結果（請求可能已經交給小幫手）；等待中或已有結果時，小幫手斷線也繼續顯示這個區塊；每個小幫手代碼都有一句話，舊版小幫手的 `bad_request`、`not_supported` 說要更新。也可以照舊在小幫手主視窗加。
- 開放中的資料夾（ADR-0330）：配對而且小幫手開著時，`LocalHelperFolders` 區塊列出名稱、完整路徑、只能看或可以改、暫停中；被看見時警告；寫明以小幫手主視窗為準與怎麼叫出主視窗。資料層 `useLocalHelperFolders` 每 10 秒讀 `GET /v1/local-bridge/folders`（送出去的工作區設定還沒有結論時 2 秒，ADR-0398），403（不是配對的人）就停止讀取；清單只放在記憶體。`/status` 的 `version_problem` 讓 `LocalHelperTab` 說要重裝小幫手或更新 Touka，不再說「小幫手沒有連上」。
- 拿掉、改成只能讀、關掉上網（ADR-0330 2b、ADR-0383）：`LocalHelperFolders` 的每一列（`LocalHelperFolderRow`）有「拿掉」，可以改的另有「改成只能看」，可以跑程式的改寫能不能上網（小幫手沒說時寫「現在看不到」），可以上網的有「關掉上網」；按了先確認，問題開著時清單變了就照最新的問或收起來，被看見時沒有按鈕，送出中寫「正在請小幫手改」，送出中或已有結果時小幫手斷線也照樣顯示結果；資料層 `useLocalFolderRevoke` 呼叫 `POST /v1/local-bridge/folders/revoke`，成功後馬上重讀清單（`useLocalHelperFolders` 的第二個參數）。結果用 `revoke_result.*` 說成「已拿掉／已改成只能看／已關掉上網」「沒有改（原因）」「停了但沒存成」（拿掉的另說靈魂還記著）或「不確定有沒有改」；關掉上網之後又重新開放成可以上網，就不再顯示「已關掉」。`LocalHelperOpenFolder` 對 `already_open` 說「已經在開放的『X』裡面」並提醒裡面的 Git 專案、連結與受保護的名稱仍然用不了，對帶 `contains` 的回答說包住了哪些。
- 選靈魂（ADR-0376）：每一列的 `LocalFolderSouls` 列出靈魂與勾選框（別的擁有者的勾不起來、能力沒勾工具的說去哪裡勾、已經不在的只能拿掉），改了就送、送完重讀。`LocalRememberedFolders` 列出沒有開放或沒有回報、但還記得給誰的，小幫手沒連上時也看得到、清得掉（所以開放名單改成配對了就讀）。資料層 `useLocalFolderSouls`：最近一次的結果顯示在改的那一列，那一列不在了就放在下面。四個步驟的第二步要開放好、也選了靈魂（或有專案在用）才算做完。
- 新增與放寬工作區（ADR-0384，小幫手 0.19.0 起）：設定頁下方與專案表單都有「新增工作區」（`LocalWorkspaceAdd`），每一列有「放寬設定」或「重新開放」（只給停用的可以跑程式資料夾；一般的暫停中再送一次小幫手也不會跳視窗）。表單是同一個 `LocalWorkspaceDialog`，只能放寬；它不放在那一列裡，斷線、讀不到名單時表單、選好的和沒有送出的原因都還在，送出中關不掉。
  - 資料層 `useLocalWorkspace(folders, onSent)` 不另開計時器，看的是那一頁本來就在讀的 `GET /folders`。`available`：小幫手收不收，離線時留著上次的，沒看過是 `null`。`progress`：Touka 現在記得的那一件，可能是別的分頁送的，設定頁顯示它；`own`：這一頁送的那一件，專案表單只看它，看不到結論就被換掉的算不確定。別人送的、做好了又沒有問題的不說。
  - 「哪個資料夾」由 `LocalWorkspacePlace` 畫（ADR-0398）：`creates` 是真（小幫手 0.20.0 起；連著時照這一次讀到的，離線照上次的）才有「建一個新的」，權限固定是可以跑程式，送出時多一格 `create: true`；要送的路徑只由 `placeOf` 組。`places` 是已開放資料夾的旁邊，只是建議，不存。人動過路徑格就記成「用已經有的」，小幫手剛好更新也不會換掉。
  - 「順便開始租約」（ADR-0398）：這次才變成可以跑程式、而且 `creates` 是真（同一版小幫手）才問。表單一打開就用 `useLocalLease` 讀；`local_lease_words.leaseHold` 說能不能勾：`null` 不出現（已經有租約、不能看），空的可以勾而且先勾好，其他是灰掉時寫的原因，資料夾照樣可以送。還沒讀到時先不能送。沒有要開就**不帶** `start_lease`，不是帶 `false`。做完之後怎麼說只看 `progress.lease`，不看租約那一塊；`unsure` 不能說成有或沒有。
  - 送出前就被擋下的（`not_done`）留在表單裡；送出去之後由 `LocalWorkspaceStatus` 說。代碼對到哪一句在 `local_workspace_words.REASONS`，後端多一個確定沒做的代碼時要補（`test_local_protocol_parity.py` 會擋）；不認得的一律說不確定。
  - 專案表單：`own` 做好了、名單上也有它，就自動勾一次（存檔中不勾，滿 8 個不勾，人取消了不勾回去），按「儲存專案」才算。
  - 能力少勾工具的靈魂用 `local_folder_words.lackOf` 說：小幫手 0.19.0 起，可以跑程式的資料夾只勾 `local_files` 的靈魂「只能看」，不再說用不到（ADR-0353）。
- 專案也在用的（ADR-0378）：誰能用由 `local_folder_words.whoMayUse` 一處說（挑好的靈魂、用它的專案、哪一樣讀不到）；`projects_unread`、`souls_unreadable` 時不能說誰都不能用。拿掉資料夾前列出專案，拿掉後照回應的 `projects`、`projects_kept` 說；拿掉靈魂後它從專案還用得到時也說。
- 租約與在跑的程式（ADR-0353 PR 7b）：`LocalLeasePanel`、`LocalRunsPanel` 只有連著又不能跑（`runs_programs` 是假）時不顯示，改說一句；沒連上時留著，說「看不到」；換配對碼時用 `key` 重新掛上，403 之後才會再讀。資料層 `useLocalLease`、`useLocalRuns` 和開放名單共用 `useLocalBridgeRead`（每 10 秒讀，送出去的工作區設定還沒有結論時開放名單改成 2 秒、讀不到就回到 10 秒；30 秒沒回來算讀不到、舊回應不蓋新的、403 就停、送出後馬上重讀、只放記憶體）。原因代碼在 `lease.why`、`lease.end_by`、`runs.why`，不認得的用 `other`；小幫手給的指令、名稱都過 `showWords`。靈魂名稱與對話標題先用頁面上的，Touka 不知道時用小幫手給的。可以跑程式的資料夾（`executable`）沒有「改成只能看」。開放名單由 `LocalHelperTab` 讀好傳下去，四個步驟也要用。
- 對話裡在使用者電腦上跑的那一列（ADR-0353 PR 7b）：`tool_waiting` 事件在步驟上記 `waitingAtHelper`（`stream_tree`；不存檔，不等了就拿掉整個欄位，串流結束時由 `StreamRegistryProvider` 呼叫 `stopWaiting`），列上寫「等你到小幫手按」，側欄用「等您處理」，收起來的工具組也露在外面。資料夾、沒有跑的原因在 `lib/chat/localProgram.ts`。新的串流事件要加進 `connections.ts` 的白名單，不然會被默默丟掉。
- 審批卡的「小幫手掃描到的清單」（ADR-0317）：`HelperPreview` 元件，等寬字、可以捲動。解析在 `stream_tree`（`ToolStepPreview`，型別在 `tree_history.ts` 手寫，同 `review_reason`）；卡片完整顯示時核准請求帶 `payload.preview_ack`，卡片答完就把 ack 丟掉，不留在對話紀錄。清單放在參數之後、緊接著按鈕，代理人寫的理由假造不了它下面的位置。

## 換後端網址與登入憑證（ADR-0297）

- 憑證綁發它的後端：`fetchTouka`、`fetchChatStream` 對別的網址不帶卡、不先續期、401 也不續期重送。`setAccessToken(token, origin)` 不傳 origin 時綁目前網址；測試設卡後打另一個網址會收不到卡。
- 一個請求只屬於送出它的那次登入（ADR-0144 2026-12-17 修訂）：送出後登出或換了帳號（別的分頁換的也算），`fetchTouka`、`fetchChatStream` 不續期、不用新帳號的卡送出或重送，原樣回傳 401／404。呼叫端要在登入狀態改變時（`touka_auth_changed`）重新讀。
- 會換網址的寫入一律走 `publishConnections`（先寫 localStorage 再發 `touka_connections_updated`）。`useStoredConnections` 的 setter 與清理舊版真值的 `scrubStoredConnectionKeys` 也會寫，但只寫遮罩、不發事件。元件讀目前網址用 `useActiveProxyUrl`，它同時聽事件與別的分頁的 `storage`。
- 瀏覽器裡的連線清單不留第三方金鑰：`publishConnections` 與 `useStoredConnections` 寫進去的、事件帶的、讀進記憶體的，金鑰都是遮罩（`maskConnectionKeys`；遮罩是後端 `utils/secrets.py` 的 `MASK`，前端鏡像在 `lib/secretMask.ts`）。這次輸入的真值只在記憶體裡，隨 `POST /v1/ui/connections` 送出，後端收下後記憶體裡也換成遮罩；後端收到遮罩就保留它存的真值，沒有就存成沒有金鑰；網址換了去處時不保留，回 409 請使用者重填（ADR-0361 決定 14 修訂）。`StoredConnectionKeyCleanup`（掛在 `layout.tsx`，和 `RetiredSnsStorageCleanup` 並列）載入時把舊版存的真值換成遮罩，寫不回去顯示 `settings.connections_tab.storage_cleanup_failed`。舊的 `/connections` 頁只寫本機，沒有金鑰欄位。
- 設定頁存檔算出的網址和目前不同時（改網址、新增、勾選、停用、刪除），`saveConnections` 回 `false` 並跳確認，確認後才走 `switchProxy`：探測新網址（`isProxyReachable`，不帶憑證，要符合 `validHealth`）→ 向舊後端登出所有地方（`logoutTouka(舊網址, signal, 'everywhere')`）→ `publishConnections` → AuthGuard 回登入頁。切換時不呼叫 `POST /v1/ui/connections`。探測失敗只顯示錯誤，清單與登入都不變。
- 存好的金鑰只跟著原本的去處（ADR-0361 決定 14 修訂，2026-12-24）：畫面用 `lib/connectionEdit.ts` 的 `sameDestination` 先提醒（連線表單的金鑰欄自己打開、市集更新說明「連線位置換了」），真正擋下的是後端。409 `SECRET_REENTRY_REQUIRED` 經 `error_handler.getConfigProblem` 說出是哪幾個名稱。`updateConnection` 回傳有沒有存好，表單有結果才關；寫檔成功之後重新整理模型失敗不算存檔失敗。`keys_missing` 有名稱時跳提醒。`keepActiveProxy` 讓 Proxy 那一筆帶著這個瀏覽器的網址送出去，後端沒收到新金鑰時不改它存的網址，所以從別的網址開 Touka 照樣存得了別的連線。MCP 表單的名稱已經有別台在用時不給存。
- 編輯連線時「這樣存會不會換後端」（2026-12-25）：`ConnectionsTab` 用 `editInList` 把草稿套進清單，比 `activeProxyUrlOf` 和目前網址，經 `switchesBackend` 給表單；`updateConnection` 存檔也用 `editInList`，所以說明和實際會做的事一致。會換時只顯示 `connections.edit.proxy_switch_hint`，不看原本有沒有金鑰；表單不要自己比網址或供應商。
- 廠商金鑰存檔後的說明（ADR-0151 修訂，2026-12-25）：`POST /v1/config/env` 的 `key_probe` 除了 `valid`、`invalid:*`、`cleared`，還有 `pending_restart`（已存、還沒開始用）與 `unverified`（沒辦法確認）；金鑰頁各有一句話，不認得的值顯示「已存檔」。精靈第 3 步有 `pending_restart` 時留在這一步說明，再按一次「繼續」才前進、不重送。精靈第 2、3、5、6 步的錯誤都經 `envSaveError`，後端退回格式錯誤時畫面還在。
- 下載備份的視窗要填密碼短語（至少 12 字）與登入密碼：打錯時視窗留著、只清登入密碼；核對與加密時不能關、不能再按（備份很大時要等），開始傳就關，檔案在背景收（ADR-0108 修訂）。設定快照卡的警告用 `text-status-warning`，沒有照檔案匯入的那幾筆會列在這裡（ADR-0112 D2 修訂）。
- 同網址存檔照舊 `POST /v1/ui/connections`；網址比對經 `normalizeProxyUrl`，尾斜線與 `/v1` 不算換網址，`localhost` 換 `127.0.0.1` 算。
- `GET /v1/ui/connections` 的回應經 `keepActiveProxy`：算出的網址和目前不同時，Proxy 項目留本機的，其他連線用後端的。回應到達時網址已換就丟棄。
- 設定檔讀不出來（ADR-0361）：連線、MCP、機器人三個設定 hook 最近一次讀取失敗時給 `loadProblem`（MCP 是 `mcpLoadProblem`），頁面用 `ConfigProblemNotice` 說明並可重讀，讀到之前不送存檔；換網址照常。群聊白名單頁（`useGroupSettings`）用提示說明，讀到之前同樣不送。訊息經 `error_handler.getConfigProblem`。靈魂頁看 `config_problem`，用自己的文字：`broken`、`missing` 提醒存檔會重建，仍然可以存；`locked` 不給存。模型工坊（`ModelStudio`）對自訂模型用同一套，工具勾選也改用 `useSoulToolCatalog` 與 `SoulToolPicker`。MCP 市集更新時，`mcp_version.ts` 只在 `keeps_credentials` 為真而且連線位置沒換時沿用舊金鑰，否則安裝視窗提示重填並說明原因。MCP 看不懂的幾台由 `InvalidMcpServers` 列出，按刪除才放進 `remove_invalid`。
- `AuthContext` 在網址移動時（這個分頁的事件，或別的分頁改了清單、清掉 storage）向舊後端登出並清卡。
- 換網址是真的登出：這個帳號在舊後端所有裝置都要重新登入（打 `/auth/logout/all`，舊版後端回 404 時改打 `/auth/logout`；ADR-0336）。成功時沒有提示（Toaster 隨登出卸載），登入與註冊頁顯示目前的網址（`app.login_page.connected_to`）。

## 模型輸出的 Markdown 與流程圖（ADR-0294）

- 聊天訊息（`MessageItem` 兩處）與 artifact 的 Markdown（`ArtifactView` 的 `MarkdownRenderer`）一律用 `components/markdown/SafeMarkdown.tsx`；呼叫端可以加自己的元件，`img` 換不掉；不收 rehype 外掛，原始 HTML 不顯示。新的顯示處也要用它（`src/` 裡只有它能匯入 `react-markdown`）。
- 聊天回覆的排版（路線圖第 19 項 A1）：專案沒有裝 typography 外掛，`prose` 沒有作用，清單、標題、引用、表格的樣式由 `components/markdown/markdownBlockComponents.tsx` 的 `MARKDOWN_BLOCK_COMPONENTS` 給（`MessageItem` 放在自己的 `pre`、`code` 前面）。回覆框 `space-y-3` 給區塊之間的距離、`wrap-anywhere` 只在一個字放不下時才斷開；回覆框本身不設 `whitespace-pre-wrap`（否則 Markdown 夾在區塊之間的換行字元會變成空白行），改由段落與清單項目自己設，裡面換的行照舊保留。清單、清單項目、引用拿掉緊鄰區塊（前面或後面是區塊）的空白字串（保留換行的清單項目裡，巢狀清單與引用會繼承）；引用左線、分隔線、表格框線用字色加透明度（`border-current/30`），引用不變灰也不降透明度，彩色的使用者泡泡上才看得到；段落與清單項目拿掉硬換行 `<br>` 後面的換行字元。元件不把 react-markdown 的 `node` 傳到頁面。
- 程式碼區塊（codeblock-collapse）：對話裡的區塊（使用者泡泡、群聊分段也一樣）由 `components/chat/CodeBlock.tsx` 畫，超過 30 行（`lib/chat/codeFold.ts` 的 `CODE_FOLD_MAX_LINES`）時預設只放前 15 行的文字（`CODE_FOLD_PREVIEW_LINES`），下面的按鈕寫「展開（共 N 行）」、帶 `aria-expanded`／`aria-controls`；複製、套用一律用全文，成品擷取、送給模型與匯出讀的是原文，不受影響。收起時不另外捲動（自己捲會和 Virtuoso 量高度後的修正互相拉扯）；收合按鈕是同一顆，焦點留在它身上。展開過的區塊記在這個分頁的記憶體（Virtuoso 捲出畫面再回來會重新掛載）：鍵是訊息 id 加區塊在 Markdown 裡的起點，不含程式碼內容；最多 200 個，換帳號、換後端、登出時清掉，重新整理就回到收起。已知限制：從很長的展開區塊底下收起時，畫面會停在區塊後面的內容，往上捲就回到收起的區塊，焦點留在按鈕上（對話清單的虛擬捲動 react-virtuoso 把捲動容器設成 `overflow-anchor: none`，關掉了瀏覽器的捲動錨定）；收起的部分在頁面上搜尋不到、手動選取不到；同一則回覆被工具步驟分成幾段時，不同段裡起點相同的區塊共用狀態。實際驗證：`e2e-real/code-fold.spec.ts`。
- 圖片：`lib/markdownImagePolicy.ts` 解析網址後比來源。前端頁面同來源、目前連線的後端同來源、後端是本機時同協定同埠號的另一種本機寫法照常顯示，加 `referrerPolicy="no-referrer"`；其他顯示「外部圖片（未載入）＋網站名稱」（`markdown.external_image_blocked`），是在新分頁開的連結（`noopener noreferrer`）；帶帳號密碼的網址與其他協定只有文字、沒有連結。
- 專案的圖（ADR-0392）：對話有專案時（`ProjectPicturesScope` 經 `lib/projectPictures.ts` 的 context 給），不帶協定的相對路徑是專案裡的檔案，由 `components/markdown/ProjectPicture.tsx` 顯示；有協定、以 `/` 開頭或含反斜線的照上一點的規則判斷，外部網址的結果不變；這種圖載入失敗時不說檔案壞了，只提醒「專案裡的圖，路徑要從專案資料夾寫起」（`not_here`）或「要在有專案的對話才看得到」（`no_project`）。檔名有空白的要用 `<>` 包住（專案說明有教靈魂），沒包的 Markdown 不當成圖片，照原樣是文字。
  - 要登入才拿得到的圖一律用 `hooks/useSignedPicture.ts` 抓（給 API 路徑，不限專案）：捲到才抓、同時 3 張、共用同一次、工作結束後才問有沒有換過、登出或換帳號清掉；圖只用 `data:` 網址，不用 `blob:`。例外是靈魂拿出來的舊照片（ADR-0277）：走 `hooks/useOldPhoto.ts`，自己抓、用 `blob:`，因為伺服器只給一般圖片（沒有 SVG）。看不到的原因由 `PictureNote` 說，新原因要補 `pictures.problem.<原因>` 翻譯。403、409 現在的說法是給專案的圖用的，別的圖要用這個 hook 時，先補自己的說法。
  - SVG 開始畫之前在本機儲存記 `touka_picture_drawing:<API 路徑>`，瀏覽器說畫到螢幕上了、打不開、捲走或離開這一頁時拿掉（載入事件不算）；記號還在就是 `stalled`，按「再試一次」才畫。用 `useSignedPicture` 的元件一定要把 `paintMark` 展開在 `<img>` 上，`loaded`、`broken` 接到 `onLoad`、`onError`，不然記號要等離開這一頁才拿掉。
  - 放大一律用 `components/ui/PictureDialog.tsx`（給 API 路徑與檔名）；專案的圖整頁只有一個，由 `openPicture(路徑)` 開。
  - 訊息寫完的時間經 `WrittenAt` context 給圖片，不要改成 props 或 `components` 的閉包：寫完那一刻圖會重掛、閃一下。
  - 實際驗證：`e2e-real/project-pictures.spec.ts`。
- 流程圖：`lib/artifacts/mermaidSandbox.ts` 的 `renderMermaidInSandbox(id, text)` 在一個隱藏的沙箱框裡畫（`ARTIFACT_SANDBOX`＋`ARTIFACT_CSP`，畫圖當下載不到任何外部資源），回傳 SVG 字串；框只建一次、各圖共用（載入失敗或某張圖逾時就重建，其他在等的圖改在新框重送一次）；同一個 `id` 一次只送一個請求，新內容取代還在等的舊內容，被取代的呼叫拿到最新那份的結果，每張圖的 15 秒從送進框才算；第一次畫圖時才載入 mermaid（產品程式不要匯入 `mermaid`，型別除外）。框裡套用 `MERMAID_CONFIG`（`lib/artifacts/mermaidConfig.ts`，圖裡的設定指令改不了 `secure` 列的欄位，含三個樣式欄位）。回傳的 SVG 經 `lib/artifacts/sanitizeMermaidSvg.ts` 再放進頁面：外部網址的屬性與樣式片段移除，文字標籤（`foreignObject`）與 `click` 連結保留，連結在新分頁開。

## Hook 設定頁、hook 的審批卡與被擋的訊息（ADR-0292）

- 設定畫面「系統」組新增「Hooks」分頁（`config.ts` 的 `hooks`，`adminOnly`；搜尋索引一筆）。不加左側欄入口。
  - 資料層 `hooks/settings/useHooksSettings.ts`：經 `fetchTouka` 讀 `GET /v1/hooks` 與 `GET /v1/hooks/runs`；存檔 `PUT /v1/hooks` 送整份設定和載入時的 `health.revision`（沒有檔案時送 `null`）。存檔結果分成 `saved`、`conflict`（409）、`path_rejected`（422，帶 `problems`）、`invalid`（422 欄位驗證，取第一個錯誤的位置與訊息）、`failed`。讀不到（含 403）當讀取失敗。
  - `components/settings/tabs/HooksTab.tsx` 與 `tabs/hooks/`：依伺服器回的 `wired_events` 逐區顯示（目前十九個事件，新事件要補 `settings.hooks_tab.events.<事件>` 翻譯），比對規則只在 `matcher_events` 出現，提示依事件不同（`settings.hooks_tab.matcher_placeholders.<事件>`，沒有就用工具名稱的提示）；command 填程式與參數（一行一個），http 填網址與標頭（一行一個「名稱: 值」）。草稿未存時受設定頁的未存變更守衛保護；重新讀到設定（載入、存檔、重新載入）就換掉草稿。`health.status` 是 `error` 時顯示「目前用上一份好的設定」。
  - 型別從 `api.ts` 經 `lib/types.ts` 取（`HooksConfig`、`HookMatcherGroup`、`CommandHook`、`HttpHook`、`HookRun` 等）。
- 無痕提示：`hooks/useHooksActive.ts` 只在無痕對話查 `GET /v1/hooks/active`，送出訊息後（`isSending` 變了）再查一次，查不到維持上次結果；`components/chat/IncognitoHookNotice.tsx` 在 `active` 時顯示（`role="status"`）。
- 回覆失敗：串流結尾的 `generation` 是 `error` 時，`stream_tree.markGenerationFailed` 在助理節點記 `generationFailed: true`（在畫面的對話樹裡；模型失敗時後端先存失敗那則的文字版，終態是 `saved`＋`text`，畫面照完成那條路在那個版本補存富版（帶前端才有的失敗原因），ADR-0364；後端版本已對不上時回 `skipped`／`generation_failed`，畫面用 user 保存的版本把這一則存一次，不跳保存提示，版本對不上才照舊提示；無痕也有標示），`MessageItem` 顯示「這一輪回覆失敗」（`role="alert"`）。保存狀態照 ADR-0231，不因此改變。
- SNS 回覆沒有完整送到（ADR-0322 PR 2a、ADR-0327 的 2026-12-25 修訂；一則都沒到、只到一部分、太長被省略都算）：後端在助理節點寫 `deliveryFailed: true` 與 `deliveryPlatform`（平台代號）；`MessageItem` 顯示一行「這則回覆沒有完整送到 Discord。對方可能只看到一部分，或完全沒看到；需要的話，請自己把內容傳給對方。」（`DeliveryFailedNotice`，i18n `chat.message_item.delivery_failed`／`delivery_failed_other`，認不得的平台寫外部平台）。組歷史時 `turnNotes.withTurnEndNote` 在停止／出錯記號之後加「〔這則回覆沒有完整送到 {平台}〕」，和後端 `interjection_notes.py` 同名常數一字不差。心跳與 SNS 失敗的節點也帶 `generationFailed`（content 只有已寫出的文字，可能是空的），畫面照舊顯示「這一輪回覆失敗」。
- 小提示（ADR-0322 PR 2b）：工具計時、攔截、工具輪額度、中斷、拒答、各種警告由 `turn_notice` 事件送來（`connections.ts` 白名單；欄位 `kind`、`params`、`text`），不在回覆文字裡。`stream_tree.applyEventToTree` 存進助理節點的 `notices`（`{kind, params}`，每個節點最多 50 則，滿了整回合的種類還進得去（`PER_TOOL_NOTICE_KINDS` 以外；ADR-0372）、擠掉最舊的單一工具小提示，沒有的話擠最舊的 `own_notes`（`away_always` 除外，ADR-0403）；種類不認得的略過），`TurnNoticeList` 照 `chat.turn_notice.<kind>` 顯示在回覆下方（灰字、可收合；授權清單的兩種另外顯示，見「不用再問的事」；全是工具計時時預設收合，串流中後來出現警告或中斷就打開，使用者按過就照使用者的）。`notices` 不送給模型（只有 `recalled` 帶的那一行會，見「自動想起以前的對話」；`environment_changed` 的那一行由後端照參數組）；`buildApiHistory` 組歷史時先用 `turnNotices.stripLegacyLogLines` 拿掉舊回覆裡混進來的日誌行。種類 `context_trimmed`（參數 `count`＝這一輪到目前為止清掉的總數，英文照 i18next 分單複數）：一輪內清掉較早的工具結果（ADR-0368），整回合的提示；`addNotice` 用後一則蓋掉同種類的前一則（`REPLACED_NOTICE_KINDS`），一輪只留一則。種類 `context_compacted`（參數 `before_k`、`after_k`）：一輪內把較早的內容換成摘要（ADR-0369），`splitNotices` 分到 `dividers`，`TurnNoticeList` 畫成分隔線（`role="separator"`），不進警告區；`context_compaction_stuck` 是警告。種類 `output_truncated`（沒有參數）：純文字寫到輸出上限，是警告（ADR-0372）。種類 `reviewer_stopped`（沒有參數）：照離開許可做事時審查員擋下太多次，這一輪先收尾，是警告（ADR-0374）。種類 `record_not_kept`（沒有參數）：這一輪的完整紀錄可能沒有存齊，是警告，一輪最多一則（ADR-0382）。種類 `recalled`：這一輪想起了以前的話，`splitNotices` 分到 `recalled`，由 `RecalledNotice` 顯示成灰字，不進警告區（ADR-0385）。種類 `person_first`（沒有參數）：心跳做到一半這段對話有人要回覆（你、共同主人、社群、重新產生），先回那一則，畫成分隔線（ADR-0393）。種類 `environment_changed`：這一輪告訴了靈魂哪些設定改過，`splitNotices` 分到 `environment`，由 `EnvironmentNotice` 顯示成灰字，不進警告區（ADR-0397，見「設定改過告訴了靈魂」）。種類 `own_notes`：靈魂真的記下、改了、收起一件自己的筆記，`splitNotices` 分到 `ownNotes`，由 `OwnNotesLine` 合成一行灰字（ADR-0403，見「靈魂記了什麼」）。
- 回覆照順序（ADR-0342）：`ToolStep` 多了 `textAt`（步驟建立時回覆已接進的字數，UTF-16；`stream_tree.applyEventToTree` 照節點目前的 `content` 長度記，之後同一步不改）、`finishedAt`（`tool_result`／工具例外 `error` 的 `finished_at`，epoch 毫秒整數）、`durationMs`（`duration_ms`）、`blocked`（沒有對應步驟的失敗結果，畫面寫「沒有執行」）。什麼算回覆文字由 `lib/chat/streamText.ts` 的 `sseTextDelta` 決定，`dispatchSseLine` 用它接文字；後端存檔用同一規則（黃金案例 `lib/chat/__tests__/toolTimeline.golden.json` 前後端共用）。沒有對應步驟的 `tool_result` 建一步（編號空字串略過），失敗的標 `blocked`。`MessageItem` 在任何一步帶整數 `textAt`、而且不是群聊（`ChatArea` 傳的 `groupChat`：這段對話的模型是 `GROUP_CHAT_ID`；或回覆的 `name` 是它，不分大小寫）時改用 `ReplyTimeline`：`lib/chat/replyTimeline.ts` 的 `buildReplyTimeline` 照位置切文字（收在 `[0, 長度]`，同位置照開始順序，只隔空白的兩組合併，沒有位置的放最後），兩段文字之間交給 `ToolGroupRow` 收成一行（有失敗、沒有執行、執行中、等核准、等填表就自動打開並寫出數目，使用者按過照使用者的，收起來時還在等人的卡片與表單照樣顯示），展開是原本的 `ToolStepTracker`（每列右邊寫完成時間與耗時）。沒有位置的回覆照舊版面。`TurnNoticeList` 把整回合的警告（`turnNotices.splitNotices`：不在 `PER_TOOL_NOTICE_KINDS` 裡的）用醒目框一律顯示；單一工具的灰字，`params.call_id` 已經有一列的併進那一列（`MessageItem` 用 `splitNotices` 的 `byStep`，照順序畫時經 `ReplyTimeline`／`ToolGroupRow`、舊版面與群聊直接交給 `ToolStepTracker` 的 `notes`；翻譯後寫在列下面，列上有完成時間時工具計時那句不重複），其餘列在下面（全是例行計時就收合，有失敗或攔截就打開）。同一個編號先被擋下、後來又有 `tool_start` 或核准卡時，那一步讓給後來的（拿掉 `blocked`、換工具名稱與位置）。新種類 `review_denied`（審查員不准）。給 AI 的工具紀錄（`toolRecords.ts` 的 `listable`）跳過 `blocked`。任務清單改走 `task_list` 事件（見「任務清單畫面」一節），`mission_tools` 的工具結果不再通知看板、不打開側欄。
- 輸入框的 `@檔案`（ADR-0363 PR 6）：`lib/mentions.ts` 認寫法、讀內容（`resolveMentions`）與決定哪些名稱能列（`canMention`）；`hooks/useProjectFilePaths.ts` 每次打 `@` 讀一次專案的檔案樹。內容接在送給模型的文字後面，存檔的訊息仍是原文。
- 靈魂看了以前的照片（ADR-0277，2026-12-29 照片修訂）：`components/chat/OldPhoto.tsx` 的 `oldPhotoRef` 認出 `memory_tools` 帶 `photo: true` 的步驟，`describeOldPhoto` 從結果裡歷史區塊的第一行寫出日期與對話標題（那一則的文字裡長得一樣的不算）；看成了的那一步在 `ToolGroupRow` 收起來時也留在外面（和等核准的一樣），沒看成的照一般失敗的步驟。點開才由 `hooks/useOldPhoto.ts` 拿 `GET /v1/ui/sessions/{id}/photos/{message_ref}`，還沒拿到寫「正在拿這張照片…」、拿不到寫「這張照片現在讀不到。」；照片不進步驟、不進瀏覽器快取。實際驗證 `e2e-real/see-old-photos.spec.ts`。
- 子代理看得見（ADR-0342 PR B）：`SessionActivityProvider` 多回 `subagentsOf(sessionId)`（工作狀態的 `subagents`，依對話分開，內容沒變沿用同一個陣列；`parseSessionActivity` 另外驗這一欄，壞了或舊後端沒給當成沒有）。`ChatArea` 用 `RunningSubagentsScope` 包住訊息列表，把開著的這段對話的那份放進 `RunningSubagentsContext`（工作狀態更新時只有這一層重畫），最新一則回覆上方 `RunningSubagentsBar` 寫「目前 N 個子代理在跑」（有人排隊時多寫「、M 個排隊中」，都在排時寫「M 個子代理排隊中」；`SubagentCard` 上排隊的寫「排隊中」、步驟先收著，輪到才打開。`waiting` 沒有列進 `parseSessionActivity` 的必要欄位，讀的地方寫 `row.waiting === true`，舊後端沒給就當成在跑，ADR-0391）；`ToolStepTracker` 在 `dispatch_subagent`／`dispatch_subagent_group` 那一步下面畫 `SubagentCard`（代號、目標前 80 字、怎麼等它、還在跑用工具編號對上，群組是 `<編號>#<序號>`；沒派出去的不畫），`ToolGroupRow` 有子代理還在跑時算執行中並自己打開。統計頁 `TokenUsage` 讀 `/v1/stats` 的 `subagents` 寫出派它的靈魂與目標。
- 子代理做了什麼（ADR-0359）：`SubagentCard` 的每個子代理下面一塊 `SubagentSteps`（對話編號由 `RunningSubagentsScope` 的 `SubagentSessionContext` 給，不在訊息列表裡就不畫）。`hooks/useSubagentRun.ts` 讀 `GET /v1/ui/sessions/{id}/subagent-run`：打開時讀一次，還在跑或派工那一步還沒結束時每 `SUBAGENT_RUN_POLL_MS`（3 秒）讀一次、分頁看不見時不讀，工作狀態說停了但紀錄還寫著 `running` 就讀到它寫完，讀不到時每 `SUBAGENT_RUN_RETRY_MS`（10 秒）再試；完整輸出（`…/subagent-run/output`）按開才讀。讀的期間換了帳號或後端，結果不用。`lib/chat/subagentRun.ts` 把回應轉成 `ToolStep`（壞的步驟只丟那一步、整份看不懂當讀不到、不帶審批與表單）。步驟列用 `ToolStepRow`（從 `ToolStepTracker` 拆出，`readOnly` 不畫審批卡與表單；派工那一步的卡片由 `ToolStepTracker` 從外面傳進去）。`state: "none"` 在跑或派工那一步還沒結束（群組排隊中）時寫輪到它才開始記，其他寫沒有紀錄；派工還在等核准時不畫。在區塊裡按開任何東西，就當成使用者選了打開，並經 `KeepToolGroupOpenContext` 叫外面的 `ToolGroupRow` 別自己收起來。紀錄的 `started_at` 比派工那一步的 `finishedAt` 晚超過 60 秒，寫被同編號的新派工蓋掉。
- 被停止：串流結尾的 `generation` 是 `cancelled`，或自己中止（含 `PROMPT_STOPPED`）時，`stream_tree.markGenerationStopped` 在助理節點記 `generationStopped: true`；那一則寫「這一則停在這裡」（心跳、SNS 已經有「已由使用者中斷」小提示的不重複寫），網路錯誤不標。`buildApiHistory` 組下一輪時，被停止或失敗的助理節點 content 最前面加 `lib/chat/turnNotes.ts` 的固定記號（給模型看、不走 `t()`；後端 `annotate_node` 同一份文字），回合數不變（ADR-0318）。
- 工具紀錄（ADR-0319）：會存檔的對話，下面這些由後端 `utils/web_history.py` 從存檔組（ADR-0386）；`buildApiHistory` 用在無痕與舊版伺服器的補送，兩邊逐字相同，改字要一起改並在 `webHistory.golden.json` 加案例。`buildApiHistory(linear, userMsgId, resolvedInput, { toolRecords })` 開著時（`StreamRegistryProvider` 在群聊 `GROUP_CHAT_ID` 以外都開），助理節點存下的 `steps` 由 `lib/chat/toolRecords.ts` 寫成紀錄，放在插話標註之後、原本文字之前；視窗照 `countRounds`：最近 10～19 輪詳細（工具名、最多 3 個參數開頭、結果、結果開頭 80 字；每則 900 字）、再往前 50 輪簡短（名稱與結果，200 字）、更早不帶。沒做完就停下的那則（節點 `interrupted` 或 `generationStopped`，ADR-0372）詳寫最後 6 步，900 字放不下就從最舊的開始少寫（最後一步一定在），較早的併成一行、步數含 `stepsDropped`；其他回覆的寫法不變。每一則送出的內容（含這一輪輸入、插話文字、內嵌文字附件）裡的「〔工具紀錄」都換成「［工具紀錄」。只改送出的副本，存檔與畫面不變。`stream_tree` 把 tool_result 事件的 `error_class` 存成 `ToolStep.errorClass`。後端 `utils/tool_records.py` 同一套規則，黃金案例檔 `lib/chat/__tests__/toolRecords.golden.json` 鎖住兩邊輸出。紀錄另外遮 `Authorization` 鍵名與字串裡的 `"鍵名": "值"`（兩邊都有）；後端另外換多段與 JSON 字串形式的多模態內容裡的假標記（ADR-0324）。
- 回覆失敗的原因：模型失敗時後端在結束前多送一則 `touka_progress`（`kind: generation_failure`，帶 `error_type`；發請求的人是人類 admin 才另帶廠商原文 `detail`，已遮憑證與路徑、限長）。串流結束事件不動（前端逐欄比對，多一欄整個不採用）。`GenerationFailedNotice` 依代碼翻譯，認不得或舊對話沒有原因就顯示原本那句；`detail` 只當純文字。活動列濾掉這個 kind。`detail` 不進對話樹（樹會存檔、會和存檔比對，靈魂和擁有者也讀得到存檔）：`reduceProgress` 拿掉它，`lib/chat/failureDetailStore.ts` 只放記憶體，重新整理後只剩分類，換帳號或換後端時和對話清單一起清空（`SessionListProvider.ensureScope`）。分類照 HTTP 狀態碼（200 之後的錯誤看本文的型別），各家用法不同（額度用完可能回 429），要看原文才準。`context_too_long`（內容超過模型能讀的範圍，ADR-0368）有自己的一句。
- 審查員花費（ADR-0342 PR C）：`touka_progress` 的 `kind: review_usage`（`total`、`cost`，每次送審後的累計值）照一般進度存進回覆的 `progress`；`describeProgress` 寫「審查員 $y」，`AgentActivityStrip` 把它排在本回合花費（`token_usage`）後面。本回合的數字不含這份。
- 一輪的花費（ADR-0372）：`kind: turn_spend`（`cost`、`cap`、`estimated`，累計值，主代理、子代理、審查員、整理都算）存進 `progress.turn_spend`；`describeProgress` 寫「本輪合計 $x／$上限」（`cap` 是 null 只寫金額；`formatUsd` 不到一分錢留兩位有效數字），排最後。上限在安全設定的 `TurnCapCard`（`AutonomyBudget` 裡），隨 `POST /v1/autonomy` 寫 `turn_cap`；空的、0、超過 1000 不寫進設定；誰能改由後端擋。
- 系統結束的一輪（ADR-0372）：`generation_failure` 的 `error_type` 在 `lib/chat/interruptedTurn.ts` 的 `SYSTEM_ENDS`（`turn_time_limit`、`turn_spend_cap`、`turn_buffer_full`、`turn_signed_out`，後端 `progress_events.SYSTEM_ENDS`）裡時，`stream_tree` 用 `markTurnEnded` 把那則標 `interrupted`＋`endedBy`，步驟標法和後端 `interrupted_turn._marked_step` 相同（共用黃金案例 `turnEndedSteps.golden.json`）：這份之後會整份蓋掉後端存的。`InterruptedTurnNotice` 依 `endedBy` 換標題，沒有就是「Touka 重開」；花費上限另寫金額，`estimated` 時說明價格是估的。無痕不提供「繼續」（`ChatProvider` 不給 `handleContinue`）。進行中在別處改過標題或模式時，正常完成的終態也是 `failed`：`completeProducer` 用 `adoptSameTurn` 換上存檔。
- 等廠商的倒數（ADR-0373）：`kind: provider_wait` 在 `createStreamCallbacks` 進樹之前由 `lib/chat/providerWait.stampWaitDeadline` 算好 `deadline`（這台電腦的時鐘；接回串流時用 `/stream/state` 的 `server_now_ms` 換算時鐘差）。`ProviderWaitNotice` 每秒重畫，只有這則正在串流、`state` 是 `waiting` 時由 `MessageItem` 顯示，數字不給螢幕閱讀器逐秒唸；`AgentActivityStrip` 濾掉這個 kind。停下的原因 `turn_provider_busy`、`turn_provider_quota` 在 `TURN_LIMIT_ENDS`，標題在 `InterruptedTurnNotice`。
- 自動接著寫（ADR-0373）：小提示 `auto_continued` 畫成分隔線（`DIVIDER_NOTICE_KINDS`），只留最新一則（`REPLACED_NOTICE_KINDS`）。
- 一輪內整理（ADR-0369）：`touka_progress` 的 `kind: compaction`（`state`＝`running`／`done`／`failed`），`describeProgress` 寫「正在整理較早的對話…」「已整理較早的對話」「沒能整理較早的對話，這一輪照常繼續」。
- 模型快下架（ADR-0310）：`hooks/useModelLifecycleAlerts.ts` 問 `GET /v1/models/lifecycle-alerts`（登入後問一次、每小時一次；後端回 `checking: true` 時 5 秒後再問；憑證換了先清空再重問），`components/chat/ModelLifecycleNotice.tsx` 顯示在聊天區上方，沒有提醒就不顯示。形狀不對的回應當成沒有，看不懂的一筆只略過那一筆，暫時失敗（HTTP 錯誤、連不上、回應不是 JSON）保留上一次的結果。只提醒，不換模型。
- 系統監控的快取命中率與價目表（ADR-0311）：`useSystemMonitoring` 帶 `/v1/stats` 的 `cache_hit_rates`、`pricing`，`CacheHitRates` 照「靈魂 · 用途」分列（比例由後端算好，沒有輸入顯示「—」；已知的用途給好懂的名字，廠商和自訂連線照鍵名），`PricingNote` 顯示查證日期、自己改過價格的說明、用該家最高價估的模型。
- 審批卡：`tool_approval_request` 有 `hook_reason` 時（`stream_tree.ts` 存成 `hookReason`），`ToolApprovalCard` 顯示「管理員設定的 hook 要你確認」與理由，和審查員的理由分開。理由是後端畫好的字（ADR-0347），照原樣顯示；理由那格不得加 `dir=auto` 或 `unicode-bidi: plaintext`。
- EvolutionModal（技能安裝與演化部署的視窗）：事件裡的字串是後端畫好的字（ADR-0347），照原樣顯示；`env_requirements` 是原值（當 `envVars` 的鍵）。演化部署另有 `dependencies`（整份套件清單，折行顯示；空字串顯示「沒有要安裝的套件」，沒有這一欄就不顯示這一段）；按下確認時環境還在重新安裝，提示只說已核准，結果寫在對話裡。不得加 `dir=auto` 或 `unicode-bidi: plaintext`。
- 聊天送出被 UserPromptSubmit hook 擋下（403 `HOOK_PROMPT_BLOCKED`）：`ToukaApiError` 多 `reason`（取自 `detail.reason`），`useHookBlockNotice` 以專屬通知顯示擋下與理由（理由最多 2,000 字），不再顯示成網路錯誤。
- 核准卡的結果多「已取消」（`decision: 'cancelled'`）：這一輪被停止或卡片被關，沒有人決定；徽章顯示「已取消，沒有人決定」（ADR-0318）。
- 被擋下的這一輪：`StreamRegistryProvider` 用 `stream_tree.dropBlockedTurn` 把這則 user 訊息和它的空回覆從樹裡拿掉（上一則訊息的其他分支保留；這則訊息底下還有別的分支、或形狀對不上時不動），再照「後端沒有存文字」的完成流程存回（`completeProducer` 的 `generation: 'completed'`＋`{status: 'skipped', reason: 'no_text'}`，以 revision 比對；後端在送模型前就拒絕，什麼都沒寫）。對話標題若是用被擋文字的前 20 字建的，換回第一則 user 訊息（沒有就「新對話」）。`StartStreamParams.onHookBlocked` 通知 `useChatStream`，`ChatProvider` 把文字放回輸入框：打字送出的在輸入框還空著時放回，回合結束自動送出的排隊文字接在現有的字後面；已經切走就放進那段對話的草稿。只有 hook 擋下才拿掉這一輪；模型失敗（`generation: 'error'`＋`saved`，或版本對不上時的 `generation_failed`）時保留這一輪、照同一條路存一次（見上面「回覆失敗」）；其他錯誤照舊不存，按停止見下一條（ADR-0231）。
- 停止：`StreamRegistryProvider.stopStream` 查 `/stream/state` 沒有進行中的串流時（`state: null`、讀不到（例如無痕還沒有串流時回 403），或只剩上一則已結束的登記；例如 UserPromptSubmit hook 還在跑），改送不帶 `stream_id` 的 `POST /v1/ui/sessions/{id}/stop`，讓後端在 hook 跑完後不送模型（409 `PROMPT_STOPPED`；後端停的是這個人還在等的請求，對話已存在時也停整個對話）。這次停止回 404 表示兩次呼叫之間串流開始了：再讀一次，是這一輪的串流才帶 `stream_id` 停止。有進行中的串流但不是這一輪時什麼都不送。沒有送到、15 秒沒回應、後端沒有答應或不知道該停哪一輪時，跳一則要人關掉的提示（`stop_not_sent`，ADR-0353 PR 7-0），旁邊有「再停一次」（先讀 `/stream/state`：是這一輪而且在跑才帶 `stream_id` 停止，不送不指名的；開始過、現在沒在跑算停好了，無痕讀到沒有權限也算沒有登記）；看得到這一輪已經結束（指名停止回 `STREAM_NOT_FOUND`，或登記是這一輪而且結束了）不說。停好了就由按的這一頁把停下來的那一則（畫面上已收到的字；這時才把還沒做完的步驟標 `resultUnknown` 或 `notRun`）存一次（ADR-0231 決定 6），不跳保存提示，存好（當下存好，或之後核對、換上存檔）就從登記裡拿掉；答應之前或沒送到時步驟不動、核准卡還能按，`getStream` 照樣回那一則、`startStream` 不收下一則（答應之前提示 `still_stopping`；沒送到時由上方的保存提示說明，無痕照收）。「再停一次」停成了，就把登記與還沒存的草稿補標（`lostTrackStep`：沒做完的一律 `resultUnknown`，因為斷線後批准過沒有看不到；登記已拿掉或換了一條就不動，無痕沒有登記、直接標對話），存檔照舊等人核對。`resumeStream` 接回時清掉 `generationStopped`。後端其實已經寫完、存好那一則時不蓋掉：文字和畫面上的一樣就安靜換上存檔，不一樣照舊提示。請求還沒在後端登記成等待中（剛按送出就按停止）時，這個不指名的停止照原本的路停整個對話（對話正在跑的心跳也會停下）；沒有 hook 的使用者也一樣。
- 別處停止：聊天送出收到 409 `PROMPT_STOPPED`（這一則在開始串流前被另一個分頁或裝置、或重置靈魂停止）時，`usePromptStoppedNotice` 顯示一次「這次回覆在開始前就被停止了」，`StreamRegistryProvider` 當成中止（generation 存成 `cancelled`、訊息留著），不顯示網路錯誤。自己按停止時前端先當成中止，不會走到這裡。
- 插話被擋：`useInterjectionQueue.enqueue` 收到 403 `HOOK_PROMPT_BLOCKED` 時以 `useHookBlockNotice` 顯示理由並回 `null`（不進佇列）；`useInterjectionComposer` 在還是同一個對話時把文字接回輸入框。
- Hook 設定頁的「最近執行」另顯示 hook 類型、結束碼與 HTTP 狀態（無痕的紀錄不顯示）；存好後重新讀取失敗時保留剛存的內容與新的 revision。

## 重置卡查最後一次重置的結果（ADR-0289）

- `hooks/useAgentDataReset.ts` 多 `last` 與 `refreshLast()`：經 `fetchTouka` 讀 `GET /v1/admin/agents/reset/last`；掛載時查一次，按「完成」後再查；查詢本身失敗（連不上、403）時回 `null`、卡上保留上一次查到的，伺服器沒有紀錄時是 `idle`。
- `components/settings/tabs/AgentResetLastResult.tsx`：卡上方寫明是哪個靈魂、什麼時候（還在跑寫開始時間，其餘寫結束時間，經 `formatToTaipeiTime`）和結果一句話；結束的那次可以按「查看結果」打開報告，還在跑時按同一個按鈕再查一次。`idle` 與看不懂的狀態不顯示。
- 「結果不明」畫面多「查看結果」：同一個靈魂已結束就換成那份報告（上面寫明靈魂與結束時間，不跳通知）；還在跑、沒有完成（錯誤碼經 `errorMsg`，看不懂的當 `SYSTEM_ERROR`）、中途中斷照實說；沒有紀錄或是別的靈魂的，說查不到這次的結果；查詢本身失敗另說「現在查不到」。不輪詢。
- 對話框顯示結果時，標題與說明換成 `settings.agent_reset.result_title`／`result_body`（只看結果、不叫人輸入密碼）。
- 「連舊對話也清掉」（ADR-0390 決定 7）：`components/settings/tabs/AgentResetOldConversations.tsx` 的 `AgentResetOldConversationsOption`，預設不勾、每次打開都重新勾；勾了展開說明，並送 `clear_old_conversations: true`；沒勾就不送這個欄位（舊的後端不認得，會整個拒絕）。結果那一行（`AgentResetOldConversationsResult`）只看報告的 `stores` 有沒有 `legacy`：沒有＝沒清，有而且 `error` 空、`remaining` 0＝清掉了（`purged` 是 0 時說本來就沒有東西），其餘＝沒清完；查看以前的結果時也用它，DebugAgent 的報告不寫這一行。
- 沒有錯誤碼的 422 是請求格式沒過，`useAgentDataReset` 當成拒絕（`code` 留空），畫面用 `settings.agent_reset.not_accepted`；其他沒有錯誤碼的失敗照舊是「結果不明」。
- 重置的對話框比畫面高時在裡面捲，手機上用到畫面寬度的 11/12。

## 靈魂的工具清單（ADR-0281 T2）

- SoulStudio 建立與編輯共用 `components/studio/SoulToolPicker.tsx`；清單由 `hooks/useSoulToolCatalog.ts` 讀 `/v1/tools_stats`，回讀取中／讀完／讀不到三種狀態（換連線就重讀，別的連線讀到的清單不給）。沒讀完時照原樣列出存的條目、不判斷「不在清單」、不給改。
- 存檔格式與「勾了沒」由 `lib/soul_tools.ts` 決定：內建與記憶工具存名稱，MCP 存 `伺服器/工具`（用 tools_stats 的 `server`、`tool` 欄位）；舊長名 `伺服器__工具` 照舊算勾了，取消勾選時兩種寫法一起拿掉。比對規則以後端 `utils/soul_tool_selection.py` 為準。
- 清單裡找不到的條目（斷線伺服器的工具、使用者個人授權的工具、舊短名）存檔時保留，標「目前不在清單」，要拿掉得自己按；對不到任何工具的純名稱另外提示可以移除或重新勾選。勾了 `execute_command` 或派工工具時，tools_stats 的 `tool_companions` 列的配套標「隨 X 一起開」、不能單獨取消。名稱含斜線的 MCP 工具不在清單裡。不勾任何工具代表全部可用（唯讀頁也寫明，編輯時用警告色）。

## 對話換靈魂與家欄位（ADR-0276）

- 後端允許真正人類在有權存取的非家對話換靈魂；舊、新靈魂都須有驅動權。非空換綁保留原樹，內部建立標記永久降為 0；只有原列與待存列整棵樹無節點、摘要為 NULL、無家欄位且非保留／退休 ID 的嚴格空草稿可保留原標記。一般模型對話轉靈魂也照此規則，不必另建 ID。
- 家對話先透過 `POST /v1/ui/sessions/set_home` 取消家，再換靈魂。一般 save 的 `is_home`／`home_for_agent` 一律忽略，false／null 也不能清家；舊公開欄位仍相容。
- **舊家（ADR-0306）**：換家或取消家之後，原來的家（用過的，或升級前就是家）是舊家（`GET /v1/ui/sessions` 每段的 `is_old_home`；從沒用過的家，也就是設成家之後沒聊過、以前也不是用過的家，換走回到普通對話；設回本來用過的家，沒聊過就換走照樣是舊家）：送出、新增插話、換靈魂回 409 `SESSION_OLD_HOME_READ_ONLY`（1223）。送出時有兩種形狀：大多是共同入口在送模型之前回的一般錯誤（錯誤碼在一般錯誤格式裡，前端 `getErrorCode` 讀得到）；只有准入那一刻才剛換家的競態，才在 `detail.persistence.error_code` 裡帶。前端收到一般錯誤時照 hook 擋下的做法（`useOldHomeNotice`，`StreamRegistryProvider`）：顯示專屬訊息、把這一輪從樹裡拿掉再存回、文字放回輸入框，不顯示成連線錯誤。交接完成前刪除回 409 `SESSION_OLD_HOME_NOT_DELETABLE`（1224）。要繼續那段就把它設回家。交接開始前改名、收尾保存照舊；交接開始後（這段舊家最新一筆紀錄交接中、完成、失敗或做到某一步）存檔也擋：`SESSION_OLD_HOME_READ_ONLY`（1223）的存檔失敗跳舊家提示、內容退回已存的樣子，不留等人核對的保存失敗，送出時文字放回輸入框（ADR-0307）。插話的列出與收回照常。內部頻道不能設成家（`canSetHome` 不給選，規則同後端 `can_be_home`）。兩個錯誤碼已有 zh-TW／en 翻譯。畫面：`is_old_home` 的對話輸入框換成 `OldHomeNotice`（還有回覆在跑時留著輸入框），`MessageItem` 的 `readOnly` 拿掉編輯、重新生成、刪除、切分支；側欄標「舊家」、不給切分存入舊對話庫；設家、取消家都經 `useHomeConfirm`＋`HomeConfirmDialog` 確認，成功後 `refreshSessions` 重讀清單（正在存檔的對話也更新這個標記，`mergeSessionRefresh`）。交接失敗顯示在系統監控（`FailedHandoversNotice`）。
- `touka.` 是內部頻道保留空間，UI 不能冒名建立或換綁；舊 `pulse_channel_default`／`sns_*` 保留可讀、不續寫、不遷移。心跳與 SNS 使用每靈魂的新頻道，不把舊共享內容當成新歷史。
- `SESSION_SCOPE_MISMATCH`（1221）已有 zh-TW／en 翻譯。一般 HTTP 歸屬錯誤回 403；條件存檔仍看 `persistence.status="failed"` 與 `error_code=1221`，不能只看 HTTP 成功。stale／unknown／saved 與串流生成終態維持原型別合約。
- 持久串流在生成前完成人類准入與換綁，buffer／producer 採提交後的新 revision；最後保存不能再換綁。`persistDone` 仍用本輪模型存富樹，`completeProducer` 採終態 revision。前端在送出前先存新的綁定，見「換模型」。
- `session_scope_version` 不在 list／GET／snapshot 的公開內容中。部署加欄及重啟會讓舊 revision 失效一次，應重讀 snapshot；生成失敗、取消或 no_text 不回滾已提交的換綁，舊畫面保存可能衝突，不能自動重送模型。家候選矛盾時不注入歷史；這次沒有新增修復舊資料的 UI（後來有了：一般設定的「想不起來的舊對話」，ADR-0277）。

## MCP 隔離設定與啟動（C2-3）

決策見 ADR-0275。`useMcpIsolation` 封裝來源與額外資料夾的 GET／PUT；`McpIsolationSection`、`McpSandboxPathsEditor` 與 `McpManualStartDialog` 各管自己的畫面。來源只可依 `can_mark_agent` 單向改成代理人建立；第三方／scaffold 可編輯最多 16 筆唯讀或讀寫資料夾。存檔帶 `bound`，成功後背景重連，變動衝突須刷新後重新確認；一般設定存檔的 `isolation_cleared` 提示哪些資料夾授權已清除。

MCP 設定的重啟回應為 `busy`／`waiting` 時，`useMcpSettings` 刷新清單並顯示對應翻譯提示；解除重啟中狀態。隔離徽章區分執行器、Landlock、未隔離、等待與暫停，並呈現原因與恢復方式；只有自測失敗類原因說明約每十分鐘重試。第三方暫時故障等滿 660 秒才標暫停，初次檢查 `probe_pending` 不計時。

側欄只呈現未隔離／等待／暫停的 MCP 台數，不列名稱或路徑；預期為 `none` 時不計未隔離台數。因此原生 Windows 只有未隔離第三方時沒有 MCP 橫幅那一行；有自建等待或暫停仍會顯示。無效計數各自歸零，不影響其他警告；設定讀不到的 `store_issue` 走通用提示。
自建伺服器等待隔離時說明恢復後自動啟動；有 `manual_start` 時徽章旁常駐「啟動…」。按下或重啟先開確認框並重新讀取來源與 `bound`，與清單中的啟動方案相符才可確認；送出畫面上的 `isolation_ack`、`features`、`generation` 與最新 `bound`。確認框明示代理人程式的未隔離風險，缺 `tcp` 時另列埠未封鎖警告。拒絕碼經共用隔離錯誤翻譯，刷新清單；確認框送出後關閉，同意不沿用。

層級 `none` 時每次重啟都要重新確認；降級 Landlock 的自建伺服器失聯後會回到等隔離。只有隔離連線自動退避重試三次（5／10／20 秒），direct 與遠端要人按重啟。

創建工具已接 runner：有隔離時 YOLO 依實際層級執行，scaffold 看本機層級；`none` 的卡仍須人核准且回送卡上的去處。未隔離卡若執行內容不完整（包括任一參數超過 65,536 字元或看不到實作程式）不可核准。已部署自建 MCP 不能再演化更新，須用新名稱或由人移除舊伺服器。

## 送出內容與沒設主要模型（ADR-0241）

`fetchChatStream` 所有分支（proxy 兩種協定、瀏覽器直連 openai／openrouter／litellm／ollama、預設）都不送 `temperature`，ollama 不送 `options`。非 200 時丟 `ToukaApiError`（`Error` 子類別，帶 `status`／`code`）；`StreamRegistryProvider` 的 onError 先交給 `useAgentBrainNotice`：`AGENT_BRAIN_NOT_SET` 跳 toast，按鈕送 `touka_switch_view`（`'soul'`）切到靈魂設定頁，其他錯誤照舊；在那裡由人類存檔時，代理人若還沒有主要模型，選定的模型會成為主要模型（ADR-0250 起的兩欄與救援規則見下方 Touka 待排小任務一節）。只涵蓋聊天畫面。

## 模型溝通層第 2c 段：三種模式的前端（ADR-0246）

- 換模型：對話綁的和選的不一樣時，`ChatProvider` 先存 `agent_id` 再送（打字、改訊息重送、重新產生都一樣），那一則就由新選的回，畫面顯示後端照新綁定重驗後存下的模式（不是管理員的人換到一般模型或別人的靈魂會變回 Manual）。綁定存好之後那一則才沒送成（例如背景生成滿了），綁定不退回。選好還沒送的模型一直留著，到送出、換對話或這段的綁定變了為止。家和內部頻道（心跳、通知）綁著它的靈魂、後端不准換綁，選別的模型只跳說明、不換。實際驗證：`e2e-real/model-switch.spec.ts`。
- `AuthSwitcher` 只剩 Manual／Auto／YOLO，選 YOLO 仍二次確認；看不懂的值顯示 Manual。存檔後 `ChatProvider` 重讀對話清單、顯示後端實際存下的模式，被降成 Manual 時 toast 說明只有管理員或這個靈魂的擁有者能開；較舊的回應晚到時忽略。新對話還沒有 `agent_id`、目前選的是靈魂時，切模式一起帶上它存檔；選一般模型不綁，還沒有訊息的對話換模型也不被拉回；這時送出第一句會先把對話重綁到選的模型、顯示後端存下的模式再送（R-2c）。無痕對話鎖定顯示 Manual 並說明「無痕對話無法追溯，只能用 Manual」；在無痕對話要求 Auto／YOLO 時維持 Manual、不呼叫存檔，toast 說明原因。
- `ToolApprovalCard`：`tool_approval_request` 的選用欄位 `review_code`（ADR-0355；`stream_tree` 只收 `lib/review_codes.ts` 認得的碼）決定卡上第一句，第一句一律是固定文字：審查員沒看過的碼寫「這次審查員沒有看過這個動作」再說原因，`model` 與專案規則寫明「以下是…（模型）寫的話，可能引用代理人的說法」再附 `review_reason` 原文（放在有左邊框的引用區塊）；不認得的碼、`other`、只有 `review_reason` 沒有碼時寫中性的「審查員沒有放行這個動作」，再附原文並註明「可能是模型寫的」；要附原文但理由是空的時寫「審查員沒有寫理由」；`interjected`（審查期間你又傳了訊息或拒絕了別的卡，ADR-0356）與 `scope_changed`（審查期間這段對話的專案或它的資料夾換了，ADR-0357）只寫固定一句，不附也不提審查員原本怎麼判。`human_only` 顯示「只有你能核准」；欄位在解算事件後保留（`stream_tree`、`tree_history`），型別不對不顯示。沒有新事件種類。
- 統計頁「核准卡統計」（`monitoring/ApprovalStats.tsx`，資料在 `useApprovalStats`；ADR-0355）：只在登入者是管理員（`useAuth().user.role === "admin"`）時掛上，第一次讀到結果前不畫；讀 `GET /v1/stats/approvals`，7／30 天切換（新數字回來前留著舊的並說明）；收到 401、或「不是管理員」的 403（`AUTH_ADMIN_REQUIRED`、`AUTH_PERMISSION_DENIED`，例如管理員代打）時整塊（含標題）不顯示，其他 403（例如要先完成本人驗證）顯示那個錯誤；各分類用 `Record<碼, 翻譯鍵>` 窮舉對照表。第二批 A3 多兩份清單：只有人能核准的原因（`approval-stats-human-only-detail`）、沒有跳卡就被擋（`approval-stats-blocks`）；卡數、審查次數都是 0 而且沒有授權清單或被擋的資料時才說「還沒有資料」。（ADR-0371）多一段「不用問就跑」（`auto_allows_by_code`，`data-testid="approval-stats-auto-allows"`）：只看不改的指令沒問審查員就跑的次數；只有這段有資料時也不說「還沒有資料」。
- 設定頁「滑動視窗」多了摘要模型選單與前情摘要開關（`slidingWindow/SummarySettings`，ADR-0305）：選項和 Auto 審查員同一份（`useKeyedModels`，`GET /v1/autonomy/reviewer-models`）；目前的模型不在清單裡時照樣列出並提醒；兩個控制項不受滑動視窗開關影響；仍經 `POST /v1/system/sliding_window` 存檔（admin）。設定型別改用生成合約的 `SlidingWindowConfig`（`lib/types.ts`）。
- 設定頁「滑動視窗」多了「把靈魂記下的事放在它眼前」與字數（`slidingWindow/NotesInViewSettings`，ADR-0402），在自動想起那一格下面、不受滑動視窗開關影響。`useSlidingWindowSettings` 把 `notes_in_view_enabled`、`notes_in_view_chars` 拆到 `notes`，`config` 裡沒有，**人這次動過的那一欄才送**；讀不到設定時兩個都停用。關著時數字不能改；離開數字框時四捨五入並拉回 2,000～10,000，空的回到現在在用的值。用量圖（`ContextMeter`）的分類多 `own_notes`「眼前的筆記」。
- 安全設定的「Auto 審查員」（`AutoReviewerSettings`，資料存取在 `useAutoReviewSettings`，模型清單在 `useKeyedModels`）：選項只來自 `GET /v1/autonomy/reviewer-models`，預設未設定，建議值只是提示；存檔沿用 `POST /v1/autonomy` 寫 `auto_review.model`（只有人類 admin 能改，R-2c）。說明不寫廠商名稱，也不再寫「無痕對話也一樣」（無痕一律 Manual，不會送審）；寫明平常送最近 3 則、在專用空間的專案裡工作時最多 20 則與專案位置（ADR-0356）。
- 這一輪那則怎麼來的（`TurnSource`，ADR-0357）由 `ChatProvider` 標、原樣傳到 `startStream`：`handleSend`（輸入框送出、沒送達的插話在回合結束後自動送出）標 `typed`；改自己那則重送標 `editedFrom`；重新產生標 `reuseUserId`，前兩個都不標；點成品框標 `origin: 'touch'`。`typed`、`edited_from` 放進 persistent 的 `ui_persistence`，後端據此記下是不是你說的；無痕不帶。新的送出路徑預設什麼都不標，不會被當成你打的字。
- 重新產生（`handleRegenerate`）：上一則是你的訊息時沿用那一則——不建新節點、附件照那則的、不動輸入框，新舊回覆在同一則底下並列（用分支箭頭切換）；被 hook 擋下時 `dropBlockedReply` 只拿掉新的空回覆、回到原本停的那一則。沒有指定接點的送出接在畫面上的最後一則（`lastVisibleId`），不接在 `currentId`，而且以清單裡最新的存檔為準（心跳或別的視窗寫進來的也算）；刪掉訊息、切換分支後 `currentId` 也停在那裡。上一則不是你的訊息（靈魂連續說了兩則）時照舊複製成新的一則。
- 改 AI 的回覆（`handleEditMessage`，`editNodeContent`）：就地改存檔裡那一則，不送出、不開串流，存完關掉編輯框；工具步驟留著，但改用舊版面排在文字之後（原本的位置是照舊文字算的）。回覆進行中、改成空白時儲存鈕不能按。靈魂原本寫的留在那一則的 `replacedContent`（ADR-0357 的 2026-12-28 修訂）：只留第一次改之前的，改回一模一樣就拿掉；`MessageItem` 在文字下面放一個收著的 `ThinkingFold`（`title`：「這則改過，點開看原本寫的」，純文字）。只給人看：`buildApiHistory`、匯出檔都不帶，後端給靈魂、審查員、摘要、自動想起、搜尋的也都不讀它；新增讀整則的地方時不要把它帶進去。
- 點成品框送出的訊息在 user 節點存 `origin: 'touch'`（`useChatTouchPort` → `handleSendStream` 的 `source.origin` → `startStream` → `buildUserTurnTree`）；重新產生沿用原本那則、編輯重送照抄那則的 `origin`，打字送出的沒有這個欄位。後端只用它決定那一輪不用預設放行的審查標準（ADR-0356）。
- 心跳排程（`HeartbeatScheduler`、`heartbeat_mode`）：safe／full 顯示成 Auto／YOLO，看不懂顯示 Manual。新增連線表單的直連標示（`DirectConnectionNotice`）：直連沒有工具、不受權限模式管、不記帳。
- 錯誤碼 1118～1120（審查員拒絕、無人在場不跑終端、需要人但沒人在場）兩語翻譯。

## 模型溝通層第 4a 段：生成中插話的前端（ADR-0249）

- 按鍵（DB-20，`composerKeyAction`）：AI 工作中 Enter＝排隊、Ctrl／Cmd+Enter＝優先排隊（urgent：立即中斷正在寫的回答，見第 4b 段）、Esc＝停止；@ 選單開著時 Esc 由 `MentionInput` 先關選單；訊息導覽列的預覽開著時，那一下 Esc 只收預覽（見「對話左側的訊息導覽列」）；兩者同時開著時先收預覽。沒在生成時 Enter 照舊送出、Shift+Enter 換行。生成中送出鈕變成「排隊」，placeholder 提示三個按鍵。
- 資料層 `useInterjectionQueue`：經 `fetchTouka` 打 `POST`／`DELETE /v1/ui/sessions/{id}/interjections[/{iid}]?stream_id=…`，`stream_id` 取自 `touka_stream_started`。還沒拿到 `stream_id`、被拒（錯誤用 `errorMsg` 顯示）或連不上時，文字留在前端（`local`），不遺失。佇列在 `lib/chat/interjectionStore.ts`（每個對話一份，只在記憶體）。
- `QueuedMessageList`：輸入框上方的灰色清單，標示「下一個工具步驟交給 AI」或「回合結束後送出」與「優先」；可收回，或修改（＝收回後把文字放回輸入框，再按 Enter 重新加入）。
- SSE 契約（雙端常數：前端 `lib/chat/interjections.ts`、後端 `services/interjection_queue.py`）：
  - `{"type":"interjection_delivered","interjection_id","step","urgent","text"}`：取出後的下一輪送出成功才送，位置在那一輪送出之後、該輪文字之前；`text` 是使用者自己寫的原文。前端從佇列移除，並寫進該助理節點的 `interjections[]`（文字優先用事件的 `text`，沒帶才退回本地佇列的原文）（欄位同 API `Interjection`：`id`、`text`、`urgent`、`status:"delivered"`、`step`、`created_at`）；`InterjectionMarker` 在工具時間軸下標出「你的補充在第 N 步送達」。
  - `{"type":"interjection_undelivered","interjection_ids":[…],"interjections":[…]}`：回合結束時（[DONE] 或停止之前）送一次，列出還沒送達的（含下一輪重試全部失敗退回的）；`interjections` 是同一批的原文（形狀同 API `Interjection`，`status` 一律 `undelivered`；舊後端沒有）。前端把手上有的標成未送達，手上沒有的（重整過、別台裝置送的）寫進該助理節點的 `interjections[]`。按停止、被取代時由串流緩衝補送（ADR-0364）。
  - 兩個事件都在 `connections.ts` 的自訂事件白名單；重整後從頭重播時，送達事件的 `text` 讓節點與下一輪標註仍有原文。
- 回合結束（`useInterjectionComposer`，同一對話 isSending 由真轉假）：正常完成 → 佇列裡未送達的（含 local、還在排的）用空行合成下一則自動送出，父節點是剛答完的 assistant 節點（`handleSend(text, assistantId)`），附件區暫存的附件會一起送出；按停止、出錯或被系統停下（主線最後一則 `lastMessage` 有 `generationFailed`；存好之後那筆串流已經刪掉），或最後一則不是這一輪的回覆（後面已經有外人的訊息，ADR-0372：掛在回覆下面會把它們岔到別的分支）→ 不自動送出，放回輸入框（接在原本的草稿後面）。串流剛結束時插話被拒（404）同樣放回輸入框。切到別的對話不算回合結束（停止旗標歸零）；背景對話的項目留在佇列，回來時可收回或修改，回合結束時也以 `undelivered` 寫進那則回覆（`unclaimedInterjections`；看的是輸入框開著哪一段 `composing`；對話裡已經有同一個編號的不再記），關掉網頁也不會不見。`InterjectionMarker` 把它們排在已送達的後面，寫「這句沒來得及送達」。
- 歷史重組（裁定 7，後端 `web_history`、前端 `buildApiHistory` 同一種寫法）：組下一輪 API 訊息時，帶 `interjections[]` 的助理節點在 content 前面加固定標註 `〔本回合中使用者補充（第 N 步）：…〕`（只取已送達、有文字的，照步數排、每則一行，與原文以空行分隔），角色仍是 assistant。回合數不變（`countRounds` 兩處都只看角色）。
- 錯誤碼 1216～1219 的畫面文字在 `error.session.interjection_*`。不做心跳插話與 /btw（DB-22）。伺服器存檔時也在助理節點存同一形狀的 `interjections[]`（已送達的，與沒來得及送達的 `undelivered`），伺服器組給模型的歷史用同一個標註、只取已送達的（ADR-0249）。

## 模型溝通層第 4b 段：Ctrl+Enter 中斷（ADR-0249）

- 事件 `{"type":"round_interrupted_by_user","step":N}`：Ctrl+Enter 打斷正在接收的那一輪時，在那一輪收掉之後、下一輪的 `interjection_delivered` 之前送，兩者 step 相同；一輪開始前就有 urgent 排隊時不送（那一輪直接不送）。step＝已完成的工具步數，第一輪被打斷是 0（標註與標記會顯示「第 0 步」）。常數 `ROUND_INTERRUPTED_EVENT`（`lib/chat/interjections.ts`），在 `connections.ts` 的白名單。
- 前端在同一個助理節點的 `interruptions[]` 加一筆 `{step}`（同一步被打斷兩次記兩筆；重整後重播時重建，伺服器存檔不帶這個欄位，只靠 full 存檔）；`InterjectionMarker` 標「第 N 步：這一輪被你打斷」，和送達的補充照步數排、同一步先列打斷。Enter、Esc、收回與修改、回合結束的處理照第 4a 段。

## Touka 待排小任務：靈魂頁兩欄、預設模型、拉桿移除（ADR-0250）

- 靈魂頁（`SoulStudio`）主要模型分兩欄：可編輯的你指定的模型（下拉，值是 `config.base_model`；空值時第一個選項是停用的未配置佔位、已存的值不在清單時也以停用選項顯示；選項只列一般模型，不列 `is_agent`、`owned_by` 是 human 或 touka 的項目），與唯讀的目前在用的模型（`GET /v1/souls` 的 `active_brain`，`null` 時顯示翻譯過的未配置）。兩者都有值又不同時加一句說明模型自己換過。存檔照舊送 `base_model`；只改人格時送回原本你指定的，不會把模型自己換的蓋回去。
- 救援：`AGENT_BRAIN_NOT_SET` 通知帶到靈魂頁後，人類存檔時若還沒有主要模型，你指定的模型（必須在模型清單裡）會成為主要模型；名字不在清單時後端回 404 `MODEL_NOT_FOUND`，畫面照既有的保存錯誤流程顯示它的翻譯訊息，設定與人格都沒寫入。只差大小寫無法判斷時回 409 `MODEL_NAME_AMBIGUOUS`（1220，兩語翻譯 `error.model.name_ambiguous`）。
- 預設模型不寫死：`ModelProvider` 的 `selectedModel` 初值是空字串，模型清單載入後若還沒選，選 `pickDefaultModel`（`src/lib/default_model.ts`：第一個啟用、沒隱藏、非代理、不離線的模型）；已選的不被蓋掉，找不到就維持空字串。`ChatProvider` 開新對話時目前選的是靈魂，就換成 `pickDefaultModel` 的結果並提示；找不到就不切換、不提示。SoulStudio 建立表單與 `ModelStudio` 的基礎引擎同樣在清單載入後選第一個一般模型。
- 模型清單的載入狀態（e2e-hooks-flake）：`ModelProvider` 另有 `modelsStatus`（`loading`／`ready`／`failed`），初值 `loading`；`GET /v1/models` 回 `ok` 才算讀到（`ready`），401、5xx、連不上都不覆寫清單，這個登入狀態下讀到過就留 `ready`，沒讀到過才 `failed`。`touka_auth_changed` 時照 `AgentProvider` 作廢：世代加一、清空清單、回到 `loading` 再重抓；換身分前發出、之後才回來的結果（成功或失敗）不改清單、狀態，也不選預設模型；卸載時世代也加一。沒有登入卡（登入頁、註冊頁）時不讀，狀態留在 `loading`：後端這時只給一般模型（ADR-0034 2026-12-26 修訂），先讀會從少的清單選好預設模型。
- 送出前先確認知道要用哪個模型（`useChatStream`，有沒有開著對話都一樣）：`selectedModel` 是空字串就不送、不建對話、不把空白模型寫進對話、不清輸入框，提示照 `modelsStatus` 分三種：`loading` 是「模型清單還在載入」（`hooks.use_chat_stream.models_loading`），`failed` 是「讀不到模型清單」（`models_unavailable`），其他是「請先選擇一個代理人（模型）」（`select_agent_first`）。輸入框比模型清單先出現，剛載入就按送出、或剛開新對話／無痕對話就送，都會碰到。實際驗證要等模型選單選好才送（`e2e-real/lib/ui.ts` 的 `waitForModelPicker`，`openChat` 已內含）。
- 已知限制：重新整理時同一世代會打兩次清單請求（登入事件與掛載各一次），先回來的那次失敗、另一次還在路上時，送出會短暫跳「讀不到」，清單隨即到。`touka_auth_changed` 不清 `selectedModel`（`prev || 預設`），但登出時 `AuthGuard` 會卸下整個聊天畫面，所以在畫面上再登入時是重新選預設模型，不是登出前選的；清單讀到之前送出會提示還在載入，打好的字留著。
- 取樣參數 UI 移除：SoulStudio（唯讀、編輯與建立）、`ModelStudio` 的推理參數欄、設定頁 `ModelsTab` 的參數面板都拿掉了；`/create` 頁（沒有任何入口）整頁刪除。`temperature`／`top_p`／`top_k` 的 API 欄位與存放值保留，存檔照原值送回（ADR-0241 起本來就不送給廠商）。
- ToukaIDE 行內補全：`touka.inlineCompletionModel` 預設留空，留空表示不啟用、不發任何請求；有設才用設定的模型送出。
- 開發：`npm run test` 先產生 artifact runtime（`gen:artifact-runtime`）才跑 Vitest；`guard:prune`（knip）帶 `--no-gitignore`，產生檔與建置產物由 `knip.config.ts` 的 `project` 排除。

## 隔離第一批（iso-c1）：還原結果、模型下拉、設定搜尋（ADR-0254）

- 還原（`EnvSettings` 的系統快照分頁）：送出還原、後端回 accepted 後顯示「系統還原中」對話框；計時器與查詢在領域 hook `useRestoreWatch`（經 `fetchTouka` 打 `GET /v1/system/restore/status`，型別 `RestoreStatus` 從生成的合約取別名）。15 秒後第一次查：
  - `failed`：關掉還原中對話框、回到備份清單，跳常駐錯誤 toast（要手動關，翻譯 `dashboard.env_settings.restore_failed`：還原沒有完成、服務沒有重啟、部分檔案可能已被覆寫，請查看伺服器日誌後再試一次），不重整。用專用翻譯、不用 `errorMsg(SYSTEM_BACKUP_FAILED)`（「系統備份失敗」用在還原會誤導）。
  - `running`：先不重整，5 秒後再查，直到不是 `running`；還原卡住時畫面停在「還原中」。
  - 成功（伺服器重啟後回 `idle`）、查不到（重啟中連不上、未授權或其他非 2xx）：照舊重整頁面，不跳錯誤。
  - 對話框關掉或元件卸載時計時器清掉。
- `ModelStudio` 的基礎引擎下拉和 `SoulStudio` 的主要模型下拉用同一個規則 `isSelectableBaseModel`（`src/lib/default_model.ts`）：不列 `is_agent`、`owned_by` 是 human 或 touka 的項目；預設仍是清單載入後第一個一般模型。`pickDefaultModel` 本身沒改（還沒排除 human／touka，列待排）。
- `ModelStudio` 改名與刪除（ADR-0254 H12 補記，2026-10-25）：改名回任何非 2xx 都顯示錯誤並停下，不再對新 ID 存檔；改名成功就記下新 ID（`originalId`），接下來的存檔失敗時重試直接存到新 ID、不再送一次改名，表單上沒存的修改留著。改名可以用中文名字（後端 `new_id` 規則和建立時一致）。刪除送 `originalId`（後端記著的 ID），後端沒刪成就顯示錯誤、不從畫面拿掉，回 404（已經被刪掉了）照樣拿掉；還沒存過的新模型只在畫面上拿掉、不送請求。清單只在打開頁面時讀一次，按「＋」、切換模型與存檔都不重讀，沒存的修改才不會不見；名稱沒改、或改成沒有能用的字（只有假名、符號）時沿用原本的 ID；新模型存檔帶 `create_only`，和既有的同名由後端擋下，不看頁面上的清單（可能是舊的）。
- 設定頁搜尋拿掉已不存在的「取樣參數（溫度／Top P／Top K）」條目，搜「溫度」「Top P」找不到；兩語翻譯 `settings.search.entries.model_params` 一起刪。
- ToukaIDE 行內補全的請求不再帶 `temperature`（後端本來就不送取樣參數，ADR-0241）。
- 已知限制：ToukaChat 與 ToukaIDE 選 anthropic 協定時自己寫死 `max_tokens: 4096`；後端的 Anthropic 形狀入口現在會把它帶給非 Claude 模型（ADR-0254 O20），所以這條路接非 Claude 模型時輸出上限是 4096（預設協定是 openai，不受影響；列待排）。

## 審查員等待秒數、IDE 行內補全（ADR-0271）

- 安全設定「Auto 審查員」卡片多一欄「審查員等待秒數」（數字輸入 1～120、步進 1），寫進 `auto_review.timeout_s`，其他欄位原樣；仍經 `POST /v1/autonomy` 存檔，權限不變（`auto_review` 有變更走人類 admin）。空白、0 以下或超過 120 時顯示提示、存檔鈕停用（對齊後端 `gt=0, le=120`）。上限常數 `REVIEWER_TIMEOUT_MAX_S` 在 `useAutoReviewSettings`，元件經 hook 回傳的 `timeoutMaxS` 取用。新翻譯 key `settings.auto_reviewer.timeout_label`／`timeout_help`／`timeout_invalid`。新安裝預設 60；live 設定若已存 20 會照顯示 20，要自己改成 60。
- 安全設定的「少按卡」（放寬類的開關；`RelaxationSwitches`，資料存取在 `useRelaxationSettings`，ADR-0370）：清單常數一列一個開關（OCP，之後的放寬加列），現在五列：「核准卡等你回來」`card_waits_for_owner`（ADR-0370）、「只看不改的指令直接跑」`readonly_commands`（ADR-0371）、「寫進專案的 > 與變數改交審查員」`dynamic_shell_review`（ADR-0375）、「YOLO 可以把指令串在一起跑」`yolo_chains`（ADR-0379；它和「只看不改的指令直接跑」的說明互相指到對方，因為兩個都關 YOLO 才完全不跑串接）、「專案頁可以建新資料夾」`new_project_folder`（ADR-0395；不是少按卡，這一區的說明另外講），每列一句說明寫關掉之後會怎樣，用 `@/components/ui/switch`；只改 `relaxations` 的那一欄、其他設定原樣，經 `saveAutonomy`（`POST /v1/autonomy`）存。審查員與預算那兩區存檔時不送 `relaxations`（後端沿用現值，畫面上的值留著）；這一區打開的開關只送和載入時或上次存成功時不同的，關著的每次都送（`useSecuritySettings.saveAutonomy`）：早先開著的分頁不會把別處關掉的開關又打開，畫面上關著的按儲存就真的關掉。顯示的是後端給的實際生效值；整個安全設定分頁是 `adminOnly`，不是管理員的人看不到；後端另外擋：不是人類管理員改了開關回 403。設定沒有這一段時不能改。
- ToukaIDE 行內補全送 `X-Touka-Purpose: inline-completion`（Proxy 只拿來讓 Claude 5.5 少想），10 秒逾時與 VS Code 取消合成同一個 signal，取消時回 null，逾時與取消不印錯誤。IDE 中止後 Proxy 端的非串流請求不會跟著停（已知限制）。

## 隔離第二批（iso-c2）第一段：審批卡的隔離標示（ADR-0272）

- `stream_tree` 解析 `tool_approval_request` 的選用欄位 `isolation`（格式見 `PROXY_INTERFACE.md`「隔離第二批（iso-c2）第一段」一節），解算事件與 `tool_start` 之後仍留在步驟上（`tree_history` 同步）。沒帶或是 null 時卡片和以前一樣；看不懂的層級當 `none`；`fallback` 只在 `none` 時保留，只認 `executor`（第二段起）、`landlock`、`direct`。
- `ToolApprovalCard`：層級 `landlock`／`executor` 不顯示標示。`none` 加 `fallback: landlock` 顯示「隔離降級」（中性開頭；有 `tcp` 接「連不到 Touka 內部服務」，沒有接「但擋不住它連到 Touka 內部服務」，沒有 `signal` 再加「可能讓 Touka 重啟」；沒有 `tcp` 可能是核心太舊〔ABI 3〕或網路設定不安全〔`net_tcp_fastopen`、`net_mptcp`〕，所以這句不寫原因，原因那行另外說明）；`fallback: direct` 顯示「未隔離」並寫清楚影響範圍（目前沒有未接 runner 的工具；創建卡依實際層級，`scaffold_mcp` 看本機層級）；`none` 卻沒有合法 `fallback` 時顯示「看不懂這次的隔離狀態」、批准按鈕停用（拒絕仍可按）。
- 原因說明先找細節專屬的（例如 `sandbox_state_unconfigured` 的 `not_writable` 給三個補救步驟），再找原因的，都沒有才顯示「原因：{code}」；每個原因碼兩語各有一行說明（`chat.tool_approval_card.isolation.*`；`net_tcp_fastopen`、`net_mptcp` 附 compose 的 `sysctls` 寫法與 `docker compose up -d`〔提醒帶平常用的 `-f` 檔〕，再加一句不用 Docker、直接在 Linux 主機上跑時改設主機的 sysctl），重建指令與補救步驟各自一行、保留換行。
- 核准 `none` 卡時 `resolve()` 經 `fetchTouka` 送 `{"payload": {"isolation_ack": <卡上的 fallback>}}`；其他卡與所有拒絕照舊只送 `POST`。舊版頁面沒送 ack 時後端回 422、不算核准。

## 隔離第二批（iso-c2）第二段：執行器的卡片文案、隔離橫幅與通用提示（ADR-0272）

- 卡片：隔離標示拆成 `IsolationNotice`，用哪幾句由純函式 `lib/isolation_wording.ts` 決定（卡片與橫幅共用）。主句看 `fallback`：`executor`「會在執行器裡執行」、`landlock`「會在 Touka 主容器內以檔案隔離執行」、`direct`「未隔離」；開頭的原因子句（`isolationClause`）依序是不在執行器範圍、執行器不能用（預期執行器時其他非埠原因也算）、網路設定（去處是執行器時）、讀不到連線設定、要封鎖的埠太多；結尾（`isolationTcpTails`）有 `tcp` 寫擋得住，沒有時分別寫擋不住內部服務與本機上游埠、自訂連線與 MCP 的上游埠可能沒擋，執行器另接「和 Touka 在不同容器、共用同一個核心」；原因那幾行（`isolationReasonCodes`）在去處是 `direct` 時把本機原因放最前，再補網路設定與封鎖埠、去重，每行都附補救方式；網路設定的覆寫要加在 `touka-proxy`，預期執行器時加在 `touka-proxy` 與 `touka-executor`。新原因碼兩語都有說明（`chat.tool_approval_card.isolation.*`，`interpreter_untrusted` 照實際檢查寫）。`stream_tree`／`tree_history` 解析並保留 `expected`、`net`、`blockPortsIssue`、`localIssue`；型別不對的事實丟掉，看不懂的 `expected` 不保留。
- 隔離橫幅：`useIsolationStatus`（登入後經 `fetchTouka` 打 `GET /v1/isolation`，憑證換了或每 30 秒重問，沒有結果回 null）＋`IsolationBanner`（右側欄、`role="alert"`、和降級橫幅同樣式）：層級低於預期時寫「隔離比預期弱」與原因（含補救；預期執行器而原因是連不上或權杖不對時，補一句控制通道的權限可能被改），層級照預期但沒有 `tcp` 時寫埠沒擋（核心不夠新），`repairs.permission_relock` 時寫自癒額度用完；`denied_burst` 不顯示；原因文字共用 `useIsolationReasonText`。原生 Windows 不會出現（預期就是 `none`）。
- 通用提示：`SystemStatusContext` 讀 `/health` 的 `system_notices`（格式不對的略過，未登入也看得到）；`NoticeBar` 成為共用元件，`MemoryNoticeBar` 與新的 `SystemNoticeBar`（右側欄）都用它；左側身分列的 `systemWarning` 標記只反映系統提示（記憶提示照舊用 `hasMemoryWarning`）。翻譯 `sidebar.system_notice.*`（自主設定、安全規則讀不到，附恢復指令；註冊開關讀不懂，附怎麼修）、`sidebar.isolation_banner.*`。

## 模式與登入結果（ADR-0232）

SystemStatus 與登入共用 `getActiveProxyUrl()`，支援預設／同源且未保存 connection 的情形。認證尚未就緒不送 Memory probe；通過 health／Memory 必要欄位驗證、非降級且工具數大於零才為 hybrid；明確降級才為 standalone。401、403、網路／5xx／malformed／零工具維持未知或錯誤，徽章不能以二分法假稱可用。

檢查只在掛載、既有事件與手動操作觸發；origin／scope／generation 撤銷舊回覆，JSON body await 後亦核對。登入 initial refresh／login／logout／profile 同樣錨定操作與 credential epoch；相同 origin 設定更新不登出，正常同 principal refresh 由 module token SSOT 送卡。這只保護 client state／scope，不宣稱取消可回滾 server 或 cookie。

實際登入鏈 `/login → AuthContext → authService`：錯誤只接受既有 known auth id/code（與 HTTP status 一致），未知內容固定 fallback；token/profile 合法且同 principal 才完成登入。登入 pending 只提交一次，安全錯誤無原 body／token／密碼。既有一般帳號的 Soul/Pulse/Vault 導航沿確證 hybrid 顯示，RBAC 不變；source 測試／consumer 審查與人工 GUI 見證分開。

## 記憶提示與舊對話同步（ADR-0253）

- `SystemStatusContext` 把 `/v1/memory` 的 `memory_notices` 當選填欄位解析成 `memoryNotices`：不是陣列、項目格式不對就略過，看不懂的等級當資訊級，`count` 不合法就丟掉。不改變上一節的 hybrid／standalone／degraded 判斷，降級時提示照留。型別 `MemoryNotice` 在前端自己宣告（端點沒有 openapi 回應模型）。
- `MemoryNoticeBar`（右側欄降級橫幅下方）依代碼查翻譯 key，看不懂的代碼不顯示；`info` 平靜顯示（`role="status"`），`warning` 和降級橫幅同色（`role="alert"`）。有警告級提示時，左側 `SidebarIdentity` 顯示帶 `aria-label` 與 tooltip 的警告標記，讓右側欄收起時也看得到；判斷只在 `lib/memoryNotices.ts` 的 `hasMemoryWarning()`。
- 設定頁舊對話同步（`useLegacySync`）只在 HTTP 成功且 `status == "success"` 時顯示同步成功；失敗顯示錯誤並重抓統計，讀統計失敗也顯示錯誤。統計的 Arch 是已處理紀錄數、Pending 是還沒處理的 JSON 數（ADR-0264：同步不搬檔）。
- 刪除對話（ADR-0390）：側欄選單按下去，`useSessionActions.handleDelete` 先經 `SessionListProvider.findSoulCopy` 問靈魂那裡有沒有另外一份。沒有就照舊，3 秒內再按一次才刪；有或查不出來，回傳一個函式，`SessionItem` 等選單完全關掉才叫它打開 `SoulCopyDialog`（選單和視窗同時卸載時 `body` 會卡在點不動）。`findSoulCopy` 斷線、5xx、舊後端的 404、15 秒沒回都回 `unknown`，不當成沒有；403、409 當場說原因、回 `null`，不進入「再按一次」。視窗的按鈕與「不能說滿」的句子只看伺服器回的欄位。`deleteSession` 刪之前先 `pullStoredSession`：這一頁沒有還沒存好的內容時換成存檔現在的版本再刪，有的話照舊擋下（一般的刪除也一樣）；和按下刪除那一刻的內容（`findSoulCopy` 被叫時記下的，或上次回 `changed` 時的）比，多出來的不只是心跳寫的（`lib/system_graft.ts` 的 `someoneSpoke`：有人說話、改了原本就有的、換了靈魂、讀不懂；心跳寫的那則有 `replacedContent`、`interjections`、`ask_user` 或填表單（`interaction`）的步驟，或同一處有兩則提示＝改過重送；這一頁看過的一則都不剩）就不送出，回 `changed`；清單自己重抓、開著的對話自己跟上的也算。回 `DeleteOutcome`：`true` 拿掉了、`false` 沒刪、`changed` 剛有新內容，再按一次就好（上面那種，或讀完之後剛好又有新的：伺服器回保存失敗，而存檔的內容也變了；只有版本變不算，那是最後一步沒存成）、`half` 選了一起刪但不知道停在哪；刪不成時視窗留著、對話還在；`changed` 會再問一次 `findSoulCopy`，換上現在的說明（回 `none`、`null` 不換）。刪的時候按鈕標成不能按、視窗關不掉（`cancelSoulCopy` 不理會）。回 404 `SESSION_NOT_FOUND`（別處先刪了對話、靈魂那份還在）時從清單拿掉，並說靈魂那份沒有刪。
- 「切分（較早的搬進舊對話庫）」（`SessionListProvider.splitSession`；側欄選單、太大的提示與聊天區上方的狀態列共用）：由後端做，網頁只送對話編號與還沒存進去的有多大（`pending_bytes`，見下一節「太大」）；切完接回這一頁，結果自己出提示（ADR-0264，2026-12-26 修訂）。「匯出對話」照舊是 Open WebUI 格式。
- 端點行為見 [PROXY_INTERFACE](PROXY_INTERFACE.md) §1.10b 與「Legacy 統計端點」一節。

## 首次設定警告（ADR-0053，2026-10-23 補記）

- 管理員密碼還是臨時的、初次設定還沒完成這兩個警告，畫在左側邊欄最上面（`SidebarSetupNotices`）。狀態、「稍後」與設定精靈都在 `app/layout.tsx` 的 `SetupNoticesProvider`（在 `AuthGuard` 裡，只呼叫一次 `useSetupStatus`）；這個提供者不能畫任何佔版面的元素，因為 body 是左右排列。
- 有警告時，桌面版左側邊欄收起後主區左上角的展開鈕與手機選單鈕顯示紅點（`SetupNoticeDot`），按鈕名稱改成說明有設定警告（2026-10-28 起；以前在上導覽列的收合鈕）。手機版的 `LeftSidebar` 收到 `onSetupAction`，按警告按鈕會先關掉 Sheet，精靈才不會被擋住。
- 左側邊欄內層整欄可上下捲動，對話紀錄區有最小高度，警告佔位置時底部選單仍點得到。
- 精靈第 2 步改完密碼（後端撤銷所有舊卡，ADR-0144）後不前進：`SetupWizard` 改畫 `ReloginNotice`（隱藏上一步與 ×，焦點移到「前往登入」，按下呼叫 `useAuth().logout()`），並由提供者經 `useSetupResume.saveSetupResume` 記下接續點（localStorage `touka_setup_resume`：`{ userId, stepId, savedAt }`，`SETUP_RESUME_TTL_MS`＝1 小時；三欄型別、步驟名稱、時間不在未來都驗過才算有效，能解析但格式不對或過期的整筆刪；`me.id` 由第 2 步傳上來，畫面已卸載也照寫）。登出時 `AuthGuard` 先卸載整棵樹（含 Toaster），到 `/login` 重新掛上；登入後到首頁不重掛，所以 `useSetupResumeAfterLogin` 在管理員的 user.id 出現或改變時取一次（登入、帶有效 session 重新整理都算；別人的不取不刪），提供者等狀態讀到、`hasSetupIssues` 為真才打開精靈。登入頁用 `peekSetupResume`（只看不取）顯示說明。管理員密碼已不是臨時密碼時第 2 步有「保留目前密碼」；前進到第 7 步時呼叫 `onStatusRefresh` 重讀狀態（在 `next()` 裡觸發，不用 effect）。

## 訊息時間戳（ADR-0264）

- `MessageNode.timestamp`（毫秒，經 `time_utils.getSystemEpoch`）：使用者訊息在送出時蓋（`buildUserTurnTree`，同一次送出只取一次，保存重試時重算的樹相同）；助理回覆在 `persistDone` 蓋完成時間（`stampNodeTime`）。節點已有時間（含後端寫的心跳節點、重整後接回的節點）一律不動；寫回整棵樹時照原樣帶回。伺服器不補時間（會和讀回核對衝突）。
- 匯入的舊檔可能是秒：`time_utils.toEpochMs` 統一成毫秒（小於 1e11 視為秒，和後端 `legacy_time` 同一條規則）。
- `formatToOpenWebUI` 的 `timestamp`／`created_at` 是訊息實際時間（秒）；節點沒有時間才照舊用 `createdAt` 或匯出當下。
- 這些時間來自使用者裝置的時鐘；後端給模型看時標明「來自對話紀錄」，不當可信事件。

### 記憶庫結構提示與記憶寶庫讀取失敗（ADR-0256）

- `memory_notices` 另有 5 個警告級的結構提示代碼（升級空間不足、被佔用、記憶庫讀不到、升級沒有完成、全新記憶庫但旁邊有升級前的備份），由後端每次請求即時算；`MemoryNoticeBar` 的代碼對應表與兩語系文字必須涵蓋全部代碼（Vitest 釘住），看不懂的代碼仍不顯示，但左側警告標記照亮。
- 前端不輪詢 `/v1/memory`：記憶寶庫頁（`VaultDashboard`）讀 `/v1/memory/list` 失敗（不是權限不足）時，顯示錯誤框（`role="alert"`）、記憶筆數顯示「—」、不顯示空狀態，並呼叫 `useSystemStatus().checkStatus()` 讓側欄重抓提示；權限不足時只在錯誤框顯示錯誤原文，不叫側欄重抓。


## 上傳的文件送出時才存（2026-12-26，ADR-0154 修訂）

- 選了 PDF、Office 檔或超過 64 KB 的文字檔時，附件只在瀏覽器裡拿著（`ChatAttachment.file`）；按送出、對話綁好這一輪的靈魂之後，`useChatStream` 才經 `storeAttachment`（`lib/chat/uploadFile.ts`）存到後端，附件換成後端給的路徑，檔名留著使用者原本的（存下的名稱會把中文換成底線、同名的接序號）。先夾檔再選靈魂也會存對地方。
- 沒存成就不送：照後端的錯誤碼說原因（`error.upload.*`；沒有錯誤碼當 `UPLOAD_FAILED`），字和附件都留著。不收的檔與放滿了再按也不會好，訊息裡請人先拿掉附件；放滿了可以請靈魂用 `delete` 刪掉不要的上傳檔。
- 沒存成、無痕不收時，`useChatStream` 和 hook 擋下走同一條路（`onHookBlocked`）通知 `ChatProvider`：打的字還在輸入框，不動它；生成中排隊、回合結束自動送出的那句（ADR-0249）已經不在輸入框裡，整段接回現有的字後面（一次送出好幾句也是一段），已經切走就放進那段對話的草稿。改自己那則重送的不放回。
- 存檔期間 `isUploading` 為真：傳送鈕、「移除附件」與 Enter（送出和排隊）都停用，切到別段對話也一樣；Esc 照樣停止。這時別段對話自動送出的那句不帶這個檔，同一個檔不會存兩次。
- 無痕對話不收要存檔的文件（ADR-0086 的 2026-12-26 修訂）：選檔時就說，不夾上；在別的對話夾好再切過來的，送出時擋下。
- 存給誰由後端照對話綁的靈魂決定，網頁只送對話編號。圖片、小文字檔與貼上的長文字照舊直接放進訊息，不經上傳。
- `ChatAttachment.file` 不能進對話紀錄：`storeAttachment` 回的附件沒有它。

## 對話保存、終態與恢復（可靠性 R2，來源候選）

`SaveResult`／snapshot／started／terminal 以 Pydantic→OpenAPI→api.ts→types.ts alias 為唯一型別。
`syncSession`／`updateSession` 回 typed 結果；只有 saved(full) 或無痕 skipped(incognito) 完成前端保存屏障。
text／no_text／generation_failed 不是 full；completed no_text 與 error generation_failed 的富內容由畫面以 user 保存的版本存一次；error＋saved（後端已存失敗那則，ADR-0364）和 completed＋saved 一樣在那個文字版的版本上補存富版，存失敗時「僅重試保存」比版本；其他 error／cancelled 不自動保存部分結果，自己按停止、後端答應停好了的除外（ADR-0231 決定 6）；都沒有人存的，一分鐘後由後端補存（ADR-0364）。Touka 重開時被打斷的那一輪（含心跳）由後端合併回來（節點 `generationFailed`＋`interrupted`，步驟 `resultUnknown` 或 `notRun`；`tree_history.ts` 有欄位；`ToolStepRow` 把 `resultUnknown` 的步驟標「結果不明」（警告色、不轉圈）、`notRun`（重開時還在等核准）標「沒有執行」（不閃、沒有核准卡），`ToolGroupRow` 摘要多「N 個結果不明」、算進「N 個沒有執行」；`SubagentCard` 不把 `resultUnknown` 的派工當成還在派出、`notRun` 的不畫卡片）。那則上方 `InterruptedTurnNotice` 標「Touka 重開，這一輪做到一半」、列結果不明的步驟、能繼續時有「繼續」（不是群聊、不是舊家、沒在送出；`lib/chat/interruptedTurn.ts` 的 `canContinue`），不再另標回覆失敗。按「繼續」（`ChatProvider.handleContinue`，ADR-0367）：先 `prepareResume` 讀存檔拿版本（清單沒有版本）、`useContinueTurn` 打 `POST /v1/ui/sessions/{id}/continue`、再讀一次，照重新產生沿用提示那則送出（`reuseUserId`＋`origin: "continue"`，不讀 `@檔案`、hook 擋下不倒回輸入框）；用這段對話綁的靈魂（`handleSendStream` 的 `source.model`），不看模型選單、不換綁。提示那則（接在被打斷的回覆底下、`origin: "continue"` 且 `name: "System"`；`isContinuePrompt`，比後端 `is_continue_prompt` 寬，不比對字，只管畫面）畫成一行小字「已按『繼續』」、不給編輯，被打斷那則底下有好幾支時旁邊有分支切換（`BranchSwitcher`，和一般泡泡共用）；那一輪沒開始時旁邊有「繼續」再按：別處有正在跑的一輪就接上、不送（`checkSessionStream(recheck)`），沒有就再讀一次存檔，目前位置要還是這則、底下沒有東西（`danglingContinue`）才送；直接打字接在被打斷那則底下（`typedParentOf`）。`/stats` 的 `interrupted_runs` 不再過濾 `kind: "turn"`，`InterruptedRunsNotice` 對它給「開啟對話」（`handleSwitchSession`）。
同 scope/session writer 按已確認樹套用純語意命令，logical operation 去重；React updater 不做 HTTP。
純轉換例外回 failed、釋放 pending／producer 並保留草稿，不讓 rejected promise 永久阻斷後續操作。

列表沒有 revision；首次 strict snapshot 必核對內容或綁定明確缺席，不能替舊樹配上最新 token。
POST 送 confirmed revision；DELETE 送 If-Match，缺席仍等待明確 DELETE 200 才移除。
**存檔只送有變的（ADR-0387）**：`save()` 用 `lib/message_patch.ts` 的 `diffTree(底, 這次的)` 算差異、送 `message_patch`；底就是 `writer.confirmed`，和送出的 revision 是同一份，不另外記狀態；**不可以就地改它**（`migrateFlatToTree` 補接法是補在複本上），改了差異就看不出存檔少了什麼。新的、改過的送整則（`put`），只有 `parentId`／`childrenIds` 變的送接法（`links`），刪掉的送編號（`removed`）。
- 一開始就送整棵（`messages`）的：這一頁新建的對話、匯入同意蓋掉既有的（底是 `null`）、樹讀不懂的。
- 送差異得到 422（接不上，或伺服器是不認得它的舊版）：同一個 revision 改送整棵，只補一次。
- 攔請求的測試別只看 `body.messages`：一般存檔沒有這一欄；要完整的樹時用 `src/test/patched.ts`。
`setSessions`／ref 共用 transition，外部 ingress 不視為保存證據；pending／failed／unknown／unconfirmed
草稿在 state、refresh returned list 與 resume 都受到保護；`set_home` 成功後只有家欄位跟著存檔改（`applySavedHome`）；家標記由設家和清單決定，讀單筆存檔不換（`withSavedHome`，例外是 `pullStoredSession`、`discoverSession`），設家後才送出的清單對受保護的草稿也更新這三個欄位（ADR-0301）。
省略保留，取消 project 綁定送 explicit null。

scope 綁 proxy origin、實際 credential principal／epoch；明確登入／clear 退休舊操作，同 principal
內部 refresh 可維持 epoch。wire、refresh、body await 後重驗並 best-effort abort；清除 registry、
history、input、attachment、Debug payload 與 artifacts，舊 callback 不得回填。這不取代 server auth。

user full 成功才送模型。只有同 generation typed terminal 能證生成結果；EOF／DONE不是保存成功。
一般聊天（persistent）只送這一則：`messages` 是 `[{ role: 'user', content: resolvedInput }]`，`ui_persistence` 帶 `stored_history: true`，前面的歷史由伺服器從 `revision` 那份存檔組（ADR-0386）。所以送模型之前一定要先存成功，畫面上有、存檔裡沒有的東西模型看不到。
無痕沒有存檔，照舊送完整的線性路徑（`buildApiHistory(getLinearMessages(tree).slice(0, -1), userMsgId, resolvedInput)`）。舊版伺服器不認得 `stored_history` 會回 422、什麼都還沒開始：`StreamRegistryProvider` 把同一則改送整段，只補一次。
照片合計超過 15 MB 或 20 張時，伺服器把較早的換成一句話（數字在後端 `web_history`；那句帶著編號，靈魂可以自己再看一次），畫面與存檔不變；除錯面板的「送出的請求」只有這一則。實際驗證 `e2e-real/long-history.spec.ts`。
full 補存未確認保留非 active registry 富樹。Notice 提供唯讀核對；同內容才 saved，不同保留 conflict。
確認 failed 且取得新 revision、而且存檔和失敗那次存檔的底對得上（沒人寫過）時，才可按「僅重試保存」單送一次 POST，不重送模型／工具。底：一般保存與沒寫進後端的回覆比最後確認的內容（只比重試會送出的欄位）；後端已存回覆文字版的比版本號；判斷不了一律不准（ADR-0313）。對不上時改給「改用存檔內容」：確認後重讀存檔換上，捨棄這一頁沒存進去的修改，再重新載入這段對話。
保存因版本舊被擋時讀一次存檔：形狀是剪裁造成的（`trim_graft.ts` 的 `graftOntoTrim`），以剪過的存檔為底接上這一頁的改動、存一次，不跳提示；剪掉的前段與分支、摘要以存檔為準，這一頁刪掉或切分掉的不寫回去。剪裁會留下掛在保留範圍底下的分支（ADR-0264 修訂）：這一頁本來就有、內容與上一則都沒變、往上走得到留下的主幹，才算剪裁留下的。一般保存、回覆收尾、「僅重試保存」都這樣接；只接一次，接不上照舊提示（ADR-0302）。
存檔是被心跳推進的，也接得上（ADR-0393 決定 24，`lib/system_graft.ts` 的 `graftOverSystem`，剪裁接不上時才試）：存檔多出來的每一則都是系統提示（`name` 是 `SYSTEM_SPEAKER`、或內容開頭是心跳提示那幾個字；「繼續」的提示不算）或對系統提示的回覆，原本的每一則內容與上一則都沒變（中間插進來的那幾則不算）、標題、模式等其他欄位沒變，而且這一頁只多了你新說的話、或重新產生某一則。`active_skills`、`active_mcp_servers` 是例外：原本的都在、只在後面多了幾個的算心跳開的，多的留著照樣接（一則都沒多、只多了這兩欄的也接）；少了、換掉的不接。接法：你那句原本接在最後一則下面的，改接到存檔的最後；改較早的訊息留在原來的地方。回覆收尾只有它的問題還是存檔最後一則時才接（做到的插在問題前面）；改內容、刪訊息、切換版本不接；「僅重試保存」不用這一種。剛打開的頁面第一次存（清單給的對話沒有版本）對不上時，也試這兩種接法；匯入的不試。
**自動想起以前的對話（ADR-0385，2026-12-27）**：後端把想起的幾則只接在送給模型的那一次請求裡，不存進對話樹，所以 `history` 裡沒有原話。前端要做三件事：
- 灰字：小提示 `recalled` 在第一個字之前到，存在那則助理節點的 `notices`。參數是平的：`count`；每則 `session_n`、`title_n`、`at_n`（毫秒）、`ref_n`、`project_n`（專案當時的名稱，改名或刪掉以後不會跟著變；不在專案裡、或那個專案他看不到，是空字串；n＝1～8）；靈魂自己記下的 `noted`（幾件）、`noted_1`、`noted_2`（哪天記的，毫秒；不帶內容）；他問某一段時間、列了那幾天的對話時 `day_from`、`day_to`（第一天與最後一天，毫秒）；提過幾次 `word`、`times`、`first`、`last`；`note`。`components/chat/RecalledNotice.tsx` 收合成一行，只寫一件，先後是幾則舊話、自己記下的幾件、常提到的；翻了哪幾天的，加寫在前兩件後面（「想起了 2 則以前說過的話 · 翻了 2026/12/26 的對話」），沒有前兩件就只寫這個；點開列日期、對話名稱與專案，記下的一件一行只有日期（對話名稱是那段現在的名稱，清單裡沒有才用存下的），按名稱用 `handleSwitchSession` 打開那段；清單讀好了還找不到才說已刪除；就是現在開著的這一段時不寫名稱、沒有按鈕，只寫「這段對話較早的部分」。參數壞掉的只少那一點（日期讀不懂就不寫），一則都讀不懂就不顯示。
- 歷史那一行：後端 `annotate_node` 與前端 `buildApiHistory` 把 `note` 原樣接在工具紀錄前面（`lib/chat/recalledNote.ts` 只核對樣子，不組字；段落的先後與段數固定：最多一段「哪幾天 的對話」、最多八段「日期 #編號」、最多兩段「你記下的 日期」、最多一段「提過…」；和後端 `annotate_node` 同一組黃金案例 `toolRecords.golden.json`）。沒有文字也沒有工具紀錄的那則不加；群聊也照加。`neutralizeRecordMarkers` 多換一種假標記「〔系統當時想起」。
- 開關：設定頁「滑動視窗」。`useSlidingWindowSettings` 把端點回的 `recall_enabled`、`recall_unavailable` 拆到 `recall`，`config` 裡沒有；**人這次動過開關，要存的那份才有 `recall_enabled`**，所以舊分頁存別的設定不會把舊的選擇存回去。讀不到設定時 `recall.enabled` 沒有值，開關停用。
實際驗證 `e2e-real/recall.spec.ts`；沙盒預設先關（`global-setup.ts`），別的案例才能逐字核對送出去的內容。

**靈魂記了什麼（ADR-0403，2027-01-01）**：
- 灰字：小提示 `own_notes` 一件一則，參數只有 `soul`、`done`（`saved`、`changed`、`away`、`away_always`、`known`）、`id`（那一段的編號），沒有標題和內容。`components/chat/OwnNotesLine.tsx` 把同一則回覆的合成一行，同一種裡同一個編號算一次；看不懂的、缺參數的略過，一件都認不出來就不畫。不組進歷史。子代理自己記下的不顯示（`lib/chat/subagentRun.ts`）。
- 記憶頁：`components/modals/SoulNotesDialog.tsx`（一件一格在 `SoulNoteCard.tsx`），從灰字或對話的「⋯ → 它記得的事」打開；給 `ids` 就只列那一則動到的。沒有 Trigger，關掉時由呼叫端的 `returnFocus` 把焦點放回去；從灰字打開的由 `OwnNotesScope` 畫（`ChatArea` 用它包住訊息清單），那一則捲出畫面、被清單拿掉時視窗還在，焦點改給訊息清單；從側欄打開的由 `SessionTree` 畫，不放在那一列裡面，視窗裡的按鍵才不會傳到清單。
- 資料：`hooks/useSoulNotes.ts` 讀 `GET /v1/ui/soul-notes/{靈魂}`、送 `POST /v1/ui/soul-notes/{靈魂}/{編號}`，做完換成回來的整頁；只收最後一次讀的。`failed` 是讀不到，`page.notes` 是空的才是沒有記，兩種畫面不同。送出去沒收到回應時重讀一次再決定說不說沒做成。
- 實際驗證 `e2e-real/own-notes-page.spec.ts`。

**設定改過告訴了靈魂（ADR-0397，2026-12-31）**：後端把這段對話還沒說過的變動附在送給模型的那一次請求最後面，另外存成那則回覆的小提示 `environment_changed`；下一輪起留在歷史裡的那一行也由後端照參數組。前端只顯示，不組歷史（無痕不會有這一種）。
- 參數是平的，只有字串與整數：`v`（句子表的版本，現在只認 1）、`count`（1～5 項）、`more`（還有幾項沒列）；每一項 `kind_n`、`before_n`、`value_n`、`by_n`、`at_n`（毫秒），可以沒有的 `after_n`（沒有＝時間是準的；比 `at_n` 小＝在兩個時間之間；不然是不知道隔了多久）、`names_n`（資料夾名稱，一到五個，換行分開）、`more_names_n`（名稱沒列出來的資料夾）、`times_n` 與 `first_n`（改過兩次以上、從什麼時候起）。`more`、`times_n` 超過 9,999 不算（前後端一樣）。`soul`、`upto_own` 是後端用的，不顯示。
- `components/chat/EnvironmentNotice.tsx`：排在「想起了」前面，收合一行「已告訴靈魂：有 N 項設定改過」（N 含沒列出來的），點開一項一行「什麼時候、改成什麼（誰改的）」；沒有按鈕連到設定頁，不跳通知。文案在 `chat.turn_notice.environment`，和給模型的英文句子分開。
- 參數來自存檔，每一格再驗一次：某一項有一格不對只少那一項；版本不認得、`count` 不對、一項都讀不懂就整個不顯示，不變成警告、也不留空的外框。種類、值、來源和後端 `models/environment.py` 一樣，`EnvironmentNotice.test.tsx` 讀那個檔比對。
- 資料夾名稱是使用者取的：當純文字，看不見的字元標成跳脫碼（`showWords`），等整句翻譯好才放進去，名稱裡的 `{{…}}`、`$t(…)` 才不會被當成要填的格子。
- `neutralizeRecordMarkers` 多換一種假標記「〔系統當時告知」（和後端 `tool_record_marks.py` 同一組黃金案例）。
實際驗證 `e2e-real/settings-changed.spec.ts`。

**家對話剪掉的往上滑還看得到（ADR-0302，2026-12-26 修訂）**：只有 `is_home`、`is_old_home` 的對話會問，其他對話不多一個請求、畫面不變。
- 資料：`hooks/useEarlierMessages.ts`，離清單頂端 `LOAD_WITHIN`（5）則以內拿一頁（端點見 [PROXY_INTERFACE](PROXY_INTERFACE.md)），失敗後要按「再試一次」或離開頂端再回來才會再問；換對話、帳號、後端後才回來的丟掉。怎麼接是純函式 `lib/chat/earlierMessages.ts`：`followTree`（開著的對話剛好被剪或被切分：新的第一則在畫面目前那條線上，就把它前面那幾則從手上這一份留下來；只看那條線，不看樹裡有沒有，剪裁留下的分支也在樹裡；中間剪了不只一次、接不上就清掉重拿）、`addPage`（同一則只留一份）、`displayTree`（只給顯示的樹，把較早的接在對話的根上面）。
- 界線：拿到的只在這個 hook 的狀態，**不可以放進 `history`**：存檔、送出、用量表（`ContextMeter`）、`countRounds`、成品區、`lastMessage` 一律照舊看 `history`／`linearMessages`。清單、訊息導覽列、捲動用 `earlier.items`，畫訊息用 `earlier.tree`。
- 捲動：家對話的清單 `Header` 要是空的（`NoHeader`，模組層級的固定元件），橫幅 `ConversationBanners` 放在清單上方；頂端有東西時，往上載入正在看的那則會跳開。`firstItemIndex` 從 1,000,000 往下減、換對話不歸零（歸零時清單會整片空白）；`rangeChanged` 與 `itemContent` 給的索引要扣掉它，`scrollToIndex` 用從 0 開始的索引。`skipAnimationFrameInResizeObserver` 不可以拿掉。自動捲到底看 `earlier.scrollKey`：一般對話是則數，家對話是則數和最後一則都換了才變；變了但人往上捲了就不捲（見「跟著新內容往下捲」後面那一點）。
- 畫法：每一則包在 `MessageFrame`。較早的一律 `readOnly`，步驟先過 `endedStep`；會讓讀屏馬上唸的標示用 `useLiveRole('alert'|'status')` 給 `role`（`PastMessageContext`），新加這類提示也要用它。細線 `HistoryDivider` 只吃 `name`、`hint`，畫在最後一則較早的下緣、原有的留白裡，不可以讓那一列變高；`whole: false` 的在交界寫「只留下文字」，什麼都沒留下的寫一行說明。`EarlierStatus` 說拿到幾則、拿不到時在清單下緣給「再試一次」。
- 已知限制：VS Code 外掛（`ToukaIDE/src/webview/main.js`）自己畫訊息，看不到較早的；手機上細線太長會截短、提示那句不顯示（`aria-label` 有整句）。
匯入時確認視窗算進「會覆蓋」的編號，使用者同意後那一次存檔讀存檔、帶它的版本送出（`syncSession` 的 `overwrite`，只對那一次有效；ADR-0313）。
**太大（413，ADR-0264 修訂）**：`save()` 先看 HTTP 狀態碼（反向代理擋下的內容不是 JSON），回 `REQUEST_TOO_LARGE`；判斷用 `isTooLarge`，不當成保存失敗。送整棵太大（送差異得到 422 之後，或這一頁新建的對話第一則）才多帶 `overflow`＝比最後確認的存檔多出多少位元組，有它才給「切分」。送差異還太大是**這一則自己太大**：沒有 `overflow`，提示與聊天區上方的狀態列都說 `chat.too_large.import`（這次要存的內容太大，照片請縮小），不給「切分」；停住的那種（修改、收尾保存）核對之後給「改用存檔內容」，不給「僅重試保存」，再存一樣太大（ADR-0387）。
- 送出一則（`updateSession` 的 `backOut`，`startStream` 與送出前的換綁用）：拿掉這一則、畫面退回，不停住整段對話；已經因為太大停住時，這一則也不進清單。`onHookBlocked(sessionId, tooLarge)` 讓 `ChatProvider` 把打的、改過重送的、排隊的字放回輸入框或那段對話的草稿；重新產生、「繼續」不用放。附件不動。
- 其他修改與收尾保存：照舊停住、內容留在畫面。匯入的（新的、或同意整份蓋掉舊的）沒有 `overflow`，不給「切分」：切的會是伺服器上原本那段。
- 提示（編號 `tooLargeToast(id)`）不會自己消失，切分有用時帶「切分」，放在畫面上方，右下角會蓋住「傳送」。不再太大、或離開這段對話時由 `SessionPersistenceNotice` 收掉；關掉之後狀態列還有同一顆。
- 太大是確定沒存進去：按「重新核對」、或切分時斷線，都照舊說太大，「切分」一直按得到；存檔已經換成接不上的內容才改說保存失敗。

切分進行中說「正在切分」，再按不會多送一次。切分之後：這一頁沒有還沒存的就 `pullStoredSession`；停住的先 `recheckSession`，存檔是接得上的形狀才 `retrySaveSession` 一次。**不自動 `adoptStoredSession`**。`SESSION_SAVE_FAILED` 與斷線都當成「沒有確認切了沒有」，一樣重新讀過。
切好的提示：家對話搬走至少一輪用 `chat.split.done_home`（多說往上滑還看得到，ADR-0302），其他靈魂的對話與只搬走沒在用的版本用 `done`／`done_zero`，一般模型的用 `done_model`。家對話換上切好的內容時，往上拿過的幾頁留著（`followTree`）。
恢復成功後同 session 可開下一回合；無痕所有終態只留 memory，不要求持久核對或 retry。

匯入部分失敗不報全部成功。無痕對話不能切分（沒有存檔）。提示具 en／zh-TW 資源，不能由 fallback 假通過。
詳 [ADR-0231](adr/0231-session-persistence-outcomes-and-revisions.md)；完整來源驗收當時記在 HANDOVER，現在只留在開源前的私人歷史。

## 對話刪除結果（可靠性 R2／B2，來源候選）

`SessionListProvider.deleteSession(id): Promise<boolean>` 只在 HTTP200、JSON `status=success` 與本筆 `session_id` 一致後回 true 並移除本地項目；無痕只在本地移除，HTTP為零。
403／404／500、畸形內容或網路失敗回 false，保留項目與其他 session 的並行變更，提示使用既有固定 `DB_DELETE_FAILED`。false 包含結果未知，不證明遠端未提交，也不自動重送。
既有後端「已不存在亦200成功」契約維持，404不得類推成成功。home／所有權保護不變。
`useSessionActions` 第二次確認 await 結果，同步 ref 防連按；pending取消原確認timer，失敗保留確認。
`SessionItem` 的兩次選取皆阻止 Radix 自動關閉，成功移除項目；使用者按Escape或主動關閉仍清確認。
跨 scope、保存順序與 revision 屏障依上節；來源候選尚未發布。

## Heartbeat 排程管理（ADR-0230，來源候選）

`useHeartbeatSchedules` 透過 `fetchTouka` 呼叫 Proxy 真人橋接，使用生成型別、裸 list 與 ETag。
POST upsert／DELETE 必帶 If-Match；mutation mutex 防重送，stale generation 不能覆蓋新資料。
載入失敗保留舊列表並停用無可靠revision的修改，UI可重新讀取；一般user只選owned agents，admin可全域。

修改成功才清除編輯內容；daily_times 先複製再排序，失敗不改 React state array。
已儲存／刪除但刷新失敗顯示獨立警告，不當作未寫入、不自動重送mutation。
已知錯誤沿生成ERRORS訊息，未知detail或Error.message用固定安全fallback，不能把後端原文反射到alert／toast。

排程頁（2026-12-30）：`HeartbeatScheduler` 是外框（開哪一張表單、刪除確認），表單在 `ScheduleForm`、卡片在 `ScheduleList`、選星期幾在 `WeekdayPicker`。

- 表單每打開一次就重新掛載，每一格從那一筆或預設值開始；存好只關掉按存檔的那一張。開關不在表單裡，存的時候看清單上現在的那一筆。
- 不能存時送出鍵變灰、上面寫原因：編輯中那筆已經從清單刪掉、間隔／脈衝次數／工具輪上限的數字不對、每日沒有時間、單次沒選時間、年份超過四位數或時間已經過了（停用的不擋）。
- 編輯中那筆在打開之後改過了（拿清單上現在的比，開關不算），送出鍵上面另外寫一句：現在存會整個蓋掉，安全等級也一樣。只提醒，不擋。
- 存、開關、刪除被拒絕（4xx，一定沒有生效）：原因留在頁面上，自動重讀一次清單，改好就能直接再送。結果不明（5xx、連不上）不自動重讀，要按「重新載入」。人按重新載入、讀到了，原因才收掉。存檔途中按下早就開著的刪除確認，不會送出，會說沒有刪除。
- 下拉選單現在的值不在選項裡（靈魂、對話、模型、安全等級）就照原值列出來，不換成第一個。指定對話只列這個靈魂的，不列無痕、舊家與內部頻道；換靈魂就改回預設獨立通道。沒動過的 `session_mode`、`session_id` 原樣送回；是不是回家跑看 `wakesAtHome()`，和後端 `_wants_home` 同一個判斷。
- `weekdays` 每次都送：七天全選與不是每日的都送空的，才不會合併後留著舊的星期幾。重複的先去掉再算。
- 單次的時間過了寫「時間已過」、不亮；這裡不知道有沒有跑過，清單下方照實說。畫面重畫才更新，沒有計時器。

`sync_to_clock`／`max_runs` 本次沒有新增功能，也不顯示成功生效的承諾。

`guard:typecheck` 先檢查 tsconfig.guard 的 app source（含未使用的匯入），再用 `tsconfig.json`
檢查完整的 app 與測試（2026-12-24，ADR-0054 修訂）；CI 的 frontend 工作與 Guard #27 都跑這兩段。詳 [ADR-0230](adr/0230-heartbeat-transaction-and-credential-contracts.md)。

本文件定義了 ToukaChat 前端對話系統的核心介面、佈局規範以及單一事實來源 (SSOT)。

## Soul Studio 保存與回饋契約

`useSoulSave` 經原 `fetchTouka` 單一 POST 同送密碼與修改；輸入及回應 alias 引用生成 API 契約。只有 HTTP 成功、合法 string-map 且 `status=success`、`soul_id` 等於目標，才顯示「密碼驗證通過，修改已儲存」。關閉密碼框後回到同一靈魂的唯讀詳細頁，保留選取與捲動、焦點回編輯入口；成功／同步警告在捲動區外持續可見，不依賴 toast。

canonical `AUTH_REAUTH_FAILED` 以視窗內 alert 呈現並清密碼；其他權限、欄位驗證或保存錯誤保留正確分類。只有 code/id/status 一致的既有錯誤碼與合法 422 欄位 detail 才是已知拒絕；畸形／衝突回應、網路失敗或逾時顯示結果未知，不展示原始後端文字，不推定密碼正確或尚未寫入。失敗保留草稿；取消清已知錯誤，但保留未知結果與重送鎖。

保存使用 Time SSOT 的 epoch、局部 30 秒 UI 等待上限（有效連線期限更短時取較短者），涵蓋認證前置 refresh、POST 與 body 解析；瀏覽器暫停不是硬即時期限。AbortSignal 使過期傳送失效，不代表伺服器取消寫入；共用 refresh 可自行完成。同步 ref 防雙擊／Enter 重送。換魂、換 Proxy、unmount 與保存起點使舊讀寫回應失效；沿既有 `touka_connections_updated`／storage 通知訂閱 Proxy，舊 Proxy 的清單不能作新編輯來源，必須先載入新 Proxy。

已確認保存先呈現本次提交值；背景讀回成功才更新為服務端值，不以全頁 loading 掩蓋成功區。`AgentProvider.refreshAgents(): Promise<boolean>` 回報原刷新成功與否，原初始化、authSelfHeal、create/delete 可繼續忽略結果；保存流程消費 boolean。`loadSouls` 的所有普通／背景讀取均受 generation 約束，保存前未完成的 GET 不得覆蓋新值。後續讀回失敗只顯示「已儲存，但重新整理未完成」，按鈕只重新讀取，不重送 POST。

未知結果須由使用者手動讀回同一 Proxy／唯一同魂目標，唯讀比較草稿與服務端值的一致性／差異欄位；不覆蓋草稿或把一致性當作密碼驗證證據。有效核對後仍須使用者再次明確提交。密碼只留記憶體並於終態／取消／離開清除；不落 storage、URL、log。測試僅用 mock/sandbox，沒有新端點、認證 authority、資料 schema 或 ADR。實作範圍見[核准計畫](proposals/soul-studio-save-feedback-plan.md)。

## SNS 憑證表單與退役儲存（ADR-0224）

SNS 設定由單一 `useSnsBotSettings` 實例管理純記憶體表單。只有成功載入目前 Proxy 的 canonical 設定後才能儲存；載入失敗／未知狀態、跨 Proxy 舊設定、重複送出與送出中的編輯均不得提交。成功 POST 後重新載入伺服器遮罩值；失敗清除 token 編輯並保留非秘密欄位，離開表單則使舊請求失效並釋放 draft。既有 bot CRUD、穩定 ID 與後端 write-only placeholder 語意保留。

`RetiredSnsStorageCleanup` 在 I18nProvider 內、AuthGuard 外呼叫 `useLocalStorage.ts` 的精確退役 key 清除接縫；只移除 `touka_sns_bots`，不讀回秘密、不清除無關 storage，跨 tab 重寫時再次移除。Storage 無法存取時顯示翻譯 alert，不記錄 raw 例外。關閉／離線的舊 client 須載入新版才能清除；React state 釋放不等於 OS／瀏覽器 secure erase。契約與實測見 [ADR-0224](adr/0224-sns-secret-memory-and-retired-storage.md)。

---
## 🛡️ 認證導航與路由守衛 (Auth Navigation) ⭐

前端實施了全域的身分驗證攔截機制：

### 1. AuthProvider (狀態中樞)
- 負責管理 `accessToken`、`isAuthenticated` 與 `isLoading` 狀態。
- **靜默刷新**: 頁面重新整理或初始載入時，自動呼叫 `/auth/refresh` 嘗試從 Cookie 恢復會話（網頁和後端的本機名字不一致時先換名字，見「網頁換成後端的本機名字」）。
- **Credentials**: 所有的 `authService` 調用均強制帶入 `{ credentials: 'include' }`。

### 2. AuthGuard (組件級攔截)
- 包裹於 `RootLayout`。
- **路由導向**: 
    - 未登入時：除了 `/login` 與 `/register`，其餘路徑自動跳轉至登入頁。
    - 已登入時：訪問 `/login` 或 `/register` 自動跳轉至首頁。
    - 自己註冊關著時（ADR-0381；`SystemStatusContext` 的 `status.registrationOpen` 是 `false`，值來自 `/health`）：登入頁的「Register」與註冊頁的表單換成 `error.auth.registration_closed`。還不知道、連不上或後端是舊版時是 `undefined`，畫面照舊、由後端擋；重查時保留上一次的值，不閃回「Register」。
    - 註冊失敗的原因和登入一樣經 `safeAuthError`；422 說信箱可能用過或格式不對（`app.register_page.check_email`）；`AUTH_REGISTRATION_CLOSED` 會重查一次 `/health`，回登入頁看到的才對。
- **載入過度**: 使用 `Skeleton` 或 `Loader2` 元件覆蓋載入中的空白期，確保 UX 韌性。

---
## 🎨 UI 規範與設計即代碼 (Design as Code) ⭐

系統導入了 **Shadcn UI** 並建立了統一的展示頁面：
*   **展示位址**: `/design-system`
*   **原則 (Legal Architecture)**: 嚴禁使用硬編碼數值 (如 `text-[9px]`)。代碼品質由 **ESLint 法律** 強制執行偵測 `no-arbitrary-value`，確保視覺樣式 100% 來自 `tokens.ts` 或 Tailwind 定義。
*   **雙欄預覽 (WYSIWYG)**: 在「主題設定」分頁中實作了即時預覽 Showcase，實體渲染當前主題的所有設計 Token（背景色、邊框、圖示色），達成所見即所得的配置體驗。
*   **AGENT_TOKENS 鍵值設計 (匿名化)** ⭐：`src/lib/design-system/tokens.ts` 的 `AGENT_TOKENS` 物件不使用真實 Agent 名稱作為鍵值。主題名稱以顏色命名（`Amber`、`Rose`、`Emerald`）而非具體 Agent ID，確保設計系統對外不洩露系統內部人格識別資訊。
*   **Storybook 已移除（2026-05-22）**：Storybook 相關套件與 story 檔案已完整移除。視覺元件文件由 `/design-system` 頁面（`ThemeShowcase.tsx`）替代。`knip.config.ts` 已更新，移除 Storybook entry 條目。
*   **換行保留 (Newline Consistency)** ⭐: 聊天訊息渲染必須使用 `whitespace-pre-wrap` 類名，確保系統中的換行、縮進在前端與後端保持視覺一致性 (SSOT)。
*   **時間主權 (Time SSOT)** ⭐: 所有的時間處理必須透過 `src/lib/time_utils.ts`。嚴禁使用原生 `Date.now()` 或 `new Date()`。由 `guard_time.ts` 進行強制稽核。所有時間戳記以 UNIX Epoch 為基準，顯示時統一轉換為台北時間。
*   **錯誤碼主權 (Error Code SSOT)** ⭐: 嚴禁在 UI 中寫死提示字串。必須引用 `lib/error_codes.ts` 中的 `ERRORS` 常數。由 `guard_errors.ts` 進行強制稽核。
*   **記憶系統相容性 (Memory System Compatibility)** ⭐：前端通過 Proxy API 調用記憶系統工具。ToukaMemory 依 ADR-0116 僅以同行程函式庫整合於 Proxy，不再以獨立 MCP server 對外；前端無需感知底層實作。

---

## 🔀 聊天串流背景續跑 (Background Session Streaming) ⭐（ADR-0080）

對話串流以 **per-session 登錄表（`StreamRegistryProvider`）** 為進行中串流的唯一事實來源，使「切走後背景續跑、切回看到結果」成為可能：

*   **進行中串流 SSOT**：`StreamRegistry`（`Record<sessionId, StreamState>`），每個進行中對話各自持有 `AbortController` + 累積樹 + status。串流回調以函數式更新「對應 sid」的 entry，與「前端顯示哪個對話」無關。
*   **顯示衍生（不另存）**：ChatProvider 的 `history` = `activeStream?.tree ?? storedSession.messages ?? staticHistory`；`isSending`/`isWaiting` 衍生自 `activeStream.status`；`streamingSessionIds` 供側欄工作狀態的本地來源（ADR-0300）。
*   **防污染＝per-session 隔離**：chunk 只寫進自己 sid 的累積樹，碰不到別的對話（取代早期「切換即 abort」的防污染）。切換對話**不再中止**串流。
*   **完成寫回**：typed terminal 後經 writer conditional 補存完整樹，saved(full)才清 registry；failed／unknown 保留富樹及恢復入口。
*   **並發上限**：`MAX_CONCURRENT_STREAMS = 5`（模組級 SSOT）；超過時 `startStream` 回 `false`，呼叫端 toast 提示先停其一。
*   **重整後恢復（ADR-0081 游標續傳）** ⭐：後端 `StreamBufferService` 為進行中串流維護伺服器端緩衝（生成與連線解耦——重整/斷線後生成續跑）。前端：
    - `startStream` **先以 `buildUserTurnTree` 從受控 current 樹追加 user 回合**，await writer saved(full) 才開串流——重整後 user 訊息不丟、resume 有重建基底。
    - 掛載時 `resumeActiveStreams()`：`GET /v1/ui/streams/active` → 對每條進行中串流以 `resumeChatStream`（走 `fetchTouka`，FETCH_SSOT 合規）從 `starting_after=-1` 重播重建（共用真 UTF-8 decoder／typed terminal 驗證）→ 側欄 spinner 隨之恢復。
    - 持久化所有權：後端 conditional 保存 text → terminal revision → 前端 conditional 補存 full；trim使用自己的基底CAS，不覆蓋新富樹。前端未接回時僅有已確認的後端保存。
*   **選定對話續接**：URL 選定 session 等清單載入後查一次 `/stream/state`，可接回 TTL 內已完成項目；不 fan-out／poll。
*   **開著的對話跟上別處（2026-12-08，live-refresh，ADR-0081 修訂）**：`hooks/useLiveSessionRefresh.ts`，由 `SessionActivityProvider` 呼叫，不另開計時器，訊號都來自活動查詢（ADR-0300）：`remoteStreams` 出現開著的這段 → `checkSessionStream(id, { recheck: true })`（跳過只查一次的記號、只接 `active`，回傳有沒有接上）；開著的這段被標 stale、或開始有背景活動（`inBackground`，心跳剛寫了提示；ADR-0393）→ `pullStoredSession(id)`；切回前景（`visibilitychange`、`focus`）→ 兩件各一次，讀存檔在 `LIVE_PULL_THROTTLE_MS`（`lib/session_activity.ts`）內只一次。分頁藏著、對話畫面沒開、本頁有這段的串流時不做；同時只跑一個；換帳號或後端時作廢。`pullStoredSession`（`SessionListProvider`）讀單筆存檔，這段沒受保護（`writerBusy`：未確認、停住、正在寫、自己在跑、核對中）而且讀的期間本頁沒動它才換上，不設 `recoveryBusy`（不擋送出）；回 `replaced`／`current`／`skipped`，提示之後才發出的讀取是 `current` 時清提示。IDE 沒有活動查詢，只剩切回前景。
*   **清單重抓與兩窗同一輪（2026-12-08，live-refresh）**：`refreshSessions` 送出後本頁自己改過或新建的那段，晚到的清單不蓋（另一次重抓換上的物件記在 `WeakSet`，重疊的重抓照常生效；2026-12-15 起比較晚送出的已經換上時，先送出的整份不用；2026-12-31 起剛刪掉的對話，刪掉以前送出的清單也不放回來，ADR-0301）。兩個視窗接著同一輪時，`completeProducer` 的富版存檔被版本衝突擋下（`failed`＋`SESSION_SAVE_FAILED`，存檔版本已不是送出的那個），存檔已有同一個回覆節點（同 id、同上一則 id 與內容、同文字）就換上存檔、當作已保存，還沒送出的本頁變更照 preview 重播；其他衝突照舊提示。
*   **已知限制**：server 重啟＝進行中生成與緩衝俱滅（in-memory）；完成後緩衝保留 10 分鐘，過期靠已持久化歷史（不重播）；直連供應商串流與 DebugAgent 模擬不在恢復範圍。
*   **職責切分（SOLID-SRP）**：`stream_tree.ts`（樹變更純函式）→ `StreamRegistry`（生命週期+累積+寫回+resume 接回）→ `useChatStream`（發送前準備+委派）→ ChatProvider（顯示綁定 active）。

---

## 🏗️ 響應式佈局架構 (Responsive Layout)

系統針對不同螢幕尺寸採用了不同的渲染策略，確保無巢狀結構衝突：

### 1. 手機版 (Mobile < 768px)
*   **模式**: **Drawer-First**。
*   **導航**: 左右側邊欄統一採用 Shadcn UI `Sheet` (抽屜) 元件。
*   **觸發**: 點擊頂欄 Menu 圖示開啟。切換視圖後自動收合。

### 2. 桌面版 (Desktop)
*   **模式**: **Flattened PanelGroup**。
*   **結構**: `[Left Panel] | [Center Panel] | [Right Panel]` 處於同一層級。
*   **優點**: 調整左側寬度時不會影響右側寬度，徹底解決巢狀連動問題。
*   **沒有上導覽列（2026-10-28）**: 分頁切換、設定與登出都收在左側邊欄底部的選單（`NavigationArea`，2026-11-05 起；手機同一個側欄）。按鈕顯示使用者名稱，不在聊天時標出目前畫面；沒有「聊天大廳」，回聊天靠點對話或新對話（點開著的這段只換畫面、不重新載入，和以前的聊天大廳一樣）；「登出」（只登出這個瀏覽器）與「登出所有地方」各要按兩下，第一下不關選單，按另一種就改等那一種；「登出」（確認「確認登出這個瀏覽器？」）一律清卡回登入頁；「登出所有地方」（`useAuth().logoutEverywhere()`，最多等 10 秒，送出中顯示「正在登出所有地方…」、兩種登出都不動）成功或這處本來就失效時回登入頁，結果放 `useAuth().logoutNotice` 由登入頁顯示（提示會隨 Toaster 卸載），失敗或不確定時留在原畫面、提示可以再按或改密碼（ADR-0336）；`modal={false}` 是防禦寫法：選項會同時關掉手機抽屜，強制對話模式可能把整頁的點擊留在關閉狀態（實際驗證沒有重現，由單元測試釘住）。主區最上面是 `components/layout/MainAreaControls.tsx` 的一條 `h-10` 細列（沒有框線、沒有標題），只放角落按鈕：
    *   左側邊欄頂端（`SidebarIdentity` 那一列）有收合鈕，桌面版才傳 `onCollapse`；收起後主區左上角出現展開鈕。兩者都經 `page.tsx` 的 `setLeftSidebarOpen()`：以面板實際狀態為準呼叫 `expand()`／`collapse()`，面板已是目標狀態時只校正 `isSidebarCollapsed`。按這兩顆鈕收起或展開後焦點掉了，就交給另一顆鈕（`setLeftSidebarOpen()` 記下這次是按鈕要求的，兩邊在狀態改變後各問一次 `takeFocusRequest`；面板掛上時依版面記錄自己同步狀態的那一次不移焦點，載入時才不搶焦點）；展開時側欄的 visibility 有過場，剛開始那一刻瀏覽器仍當它看不見，所以每個畫面試一次、最多 30 個畫面，焦點已被移到別處就不搶。側欄拖到最窄、收合鈕和身分擺不下時，收合鈕換到下一行靠右，不蓋住模式文字與警告標記。左側邊欄底部的選單是唯一的分頁入口，目前分頁標 `aria-current="page"`。
    *   右上角「工具面板」鈕切換右側邊欄（`aria-expanded`、`aria-controls="right-sidebar-panel"`）；開關仍只在 `useArtifacts().isOpen`，預設收起、不保存，新產出物與模擬模式照舊自動打開。
    *   IDE 沒有左側邊欄：右上角只有設定鈕（`aria-pressed`），在設定頁再按一次回對話。手機版維持 `page.tsx` 裡自己的頂列，只放開側欄與工具面板兩顆鈕，設定從選單進（`isMobile` 分支不看 `isIDE()`，窄 IDE 面板也走這裡）。
*   **工作狀態與動畫（2026-11-06，ADR-0300）**: `lib/providers/SessionActivityProvider.tsx` 是工作狀態的唯一來源，掛在 `page.tsx`，`useSessionActivity()` 回 `statusOf`、`activityTimeOf`、`attention`、`staleSessionId`。
    *   查詢：`useActivityPoll` 每 8 秒查 `GET /v1/ui/activity`，只在分頁顯示中查，回到分頁馬上查，同時只跑一個請求；IDE 不查。**不呼叫 `refreshSessions()`**：清單裡沒有的對話走 `useSessionDiscovery` → `SessionListProvider.discoverSession(id)` 下載單筆（帶版本）；已知的只記活動時間，不動內容。
    *   本分頁的串流以 `StreamRegistryProvider` 為準；查詢失敗不轉換，連續 3 次清掉心跳活動、不留小點，不跳錯誤視窗。
    *   顯示優先序：等您處理（不動的圖示）＞ 工作中（桌面版名稱呼吸、手機版名稱前的小點呼吸，`animate-breathe`）＞ 有新內容（小點，`useUnseenSessions`，無痕只放記憶體）。第 6 筆以後在工作的不收進「還有 N 個」，資料夾與側欄收起來時亮在資料夾列與開關鈕上。
    *   減少動態看 `useReducedMotionPreference`：App 設定優先，「跟隨系統」才看系統；停掉動畫時顯示文字。
    *   提問與技能安裝改排隊（`usePendingRequestQueue`）：對外仍是目前那一筆，答完或關掉時依編號移除（`dismiss(id)`）、跳下一筆，串流結束的那筆移除。
    *   新對話下載：後端讀不出來（`SESSION_SAVE_FAILED`，可能只是資料庫暫時忙）滿 3 次才放棄（`MAX_UNREADABLE_ATTEMPTS`，中間讀到就不算）；403 與看不懂的回應直接放棄；重試的排到佇列最後。
    *   開著的對話被別處寫入：`SessionUpdatedNotice` 顯示「有新內容，點一下更新」；存檔已失敗時不顯示，改由 `SessionPersistenceNotice` 在存檔有別人的內容時提供「改用存檔內容」（ADR-0313）。
*   **對話清單（2026-11-05）**: 左側邊欄的清單是 `sidebar/left/SessionTree.tsx`，分組邏輯是純函式 `lib/session_tree.ts`。
    *   每個靈魂一個資料夾，只由對話產生（不列空資料夾），依底下最新的 `updatedAt` 排序；家對話就是資料夾那一列（名稱用靈魂名稱，對話標題放 `title`，「⋯」是家對話的選單），其他對話縮排在底下，先列 5 筆，其餘收在「還有 N 個」，開著的不收。手動收合照舊收合，開著的對話在裡面時資料夾那一列標 `aria-current`、名稱加「開著的對話在裡面」並亮起來，Tab 站也在那裡。只有家、底下沒有子對話的資料夾沒有箭頭。沒有靈魂的對話放「其他對話」並標模型。有靈魂的無痕放資料夾，不當家。專案畫面維持依專案分組（`useSessionGroups`）。
    *   分組比對從寬（比照 `agent_detector`：不分大小寫、`toukasoul:`、舊前綴）。靈魂清單的狀態在 `AgentProvider` 的 `agentsStatus`：載入中畫骨架，不畫樹；讀不到時只信前綴與家對話，其餘放其他對話。`touka_auth_changed`（登入狀態翻轉）先清空清單、回到載入中再重抓，還在路上的舊請求作廢。`touka_connections_updated`（存任何連線都會發）只重抓，不清清單，讀到過的不閃；重抓失敗留舊清單。登出或換網址時（`AuthContext` 清掉登入狀態）`AuthGuard` 會卸載整個 Provider，舊清單不會留下。
    *   「設為家」嚴格（`canSetHome`）：只給 `type === 'soul'`，正式 ID 規則和後端 `identify_agent` 相同（`canonicalSoulId`，只去掉大小寫完全相符的 `ToukaSoul`）；設家、取消家都送正式 ID。
    *   收合狀態在 `useSessionTreeState`：`localStorage` 鍵名含使用者 ID，`SessionTree` 用身分當 React key 重掛（`useLocalStorage` 換鍵不重讀）；只有無痕對話的資料夾與專案分組只記在記憶體（ADR-0086）；「還有 N 個」不保存。
    *   鍵盤（`useSessionTreeKeyboard`，WAI-ARIA APG Tree View）：清單只算一個 Tab 站（roving tabindex），上下鍵移動，右鍵展開或進第一個子對話，左鍵收合或回資料夾，Home／End，Enter 或空白開啟，Shift+F10 或選單鍵打開「⋯」，關閉後焦點回該列；選單淡出期間焦點已被移到別處（例如輸入框）時不搶回。列是 `role="treeitem"`、平鋪（`aria-level`、`aria-setsize`、`aria-posinset`）；「⋯」在列裡但 `tabIndex={-1}`；輸入框內的按鍵不動清單；經 portal 畫的選單事件會冒泡，根節點要擋。
*   **折疊狀態提升 (State Lifting)**: 側邊欄的折疊狀態 `isSidebarCollapsed` 統一提升至 `page.tsx` 層級以 `useLocalStorage` 管理，使 page 為唯一折疊事實來源，並透過 `isCollapsed` 屬性單向向下傳遞給 `LeftSidebar`，消除雙重 State 的 SSOT 違規。
*   **手機版判斷**: `hooks/useIsMobile.ts`（`(max-width: 768px)`），`page.tsx` 的版面切換與 ChatArea 的訊息導覽列共用。

### 3. 對話左側的訊息導覽列（2026-10-29）
*   **畫線規則**（`lib/chat/messageNavigation.ts`，純函式）：ChatArea 的清單（`earlier.items`：一般對話就是 `linearMessages`，家對話再加上往上滑拿到的，ADR-0302 修訂）裡，`role === 'user'` 且 `name` 不是 `SYSTEM_SPEAKER` 的節點一則一條；index 是從 0 開始的 data index，`rangeChanged` 給的要先扣掉 `firstItemIndex`。心跳補的「請繼續」以 `name=SYSTEM_SPEAKER` 寫入，不畫；心跳初始提示、SNS 外人訊息照畫。`SYSTEM_SPEAKER` 是雙端常數（後端 `utils/user_intent.py`，`test_system_speaker_contract.py` 核對）。
*   **顯示條件**: 桌面網頁版、至少 `MIN_NAV_TICKS`（2）條線；手機版與 IDE 不顯示；`rangeChanged` 照樣交給 Virtuoso、只記範圍不重繪（防禦用：同一個 ChatArea 停用再啟用時標亮立刻正確；目前手機與桌面切換時 `page.tsx` 會重新掛載 ChatArea）。線數不是對話回合數（回合數見 `countRounds`）。
*   **版面**: Virtuoso 包在 `relative flex-1 min-h-0` 的容器裡，導覽列（`components/chat/MessageNavigator.tsx`）以它定位在左側 `w-6` 留白、垂直置中，不壓到輸入區；「回到最底」按鈕在容器外。每條固定 `h-4`、排不下時等比例壓縮。線數上限依容器高度（`ResizeObserver`，每 8px 高度一條、工具列內距沒扣所以實際略小於 8px，最少 2 條、最多 120 條，`maxTicksFor`）；則數超過上限時平均分段，一條代表一段、點擊跳到段內第一則。容器高度在 `useLayoutEffect` 裡先同步量一次（`clientHeight`），再交給 `ResizeObserver`；`ResizeObserver` 的回呼用 `flushSync` 當場重繪，在同一次繪製前換成正確條數（量的那一刻下方輸入區可能還沒定下來，首次打開長對話時量到的高度會和最後不同），所以第一個畫面就是依高度的條數。量不到高度（0）時用 120 條；沒有 `ResizeObserver` 時只在掛上或啟用時量一次，之後不跟著變。
*   **互動**: 滑鼠移上去浮出預覽（純文字、最多 3 行，不經 Markdown），移開或點擊後收起；點擊呼叫 `scrollToIndex({ index, align: 'start', behavior: 'smooth' })`。鍵盤用 roving tabindex：整排一個 Tab 停留點（記住的那條不在了就退回目前那條、再退回第一條），上下鍵、Home、End 換條並浮出預覽，Enter／Space 是原生 button。焦點那條因重新分段被移除時（拉動視窗高度、則數變多），焦點交給新分段裡涵蓋原位置的那條，找不到就交給 Tab 停留點，`focus({ preventScroll: true })` 不捲動（WCAG 2.4.3）：按鈕解除 ref 時若它是焦點就記下元素與位置（React 先解除 ref 再移出 DOM），每次畫完的 `useLayoutEffect` 在「那個元素已不在文件裡、焦點掉到 body（或沒有焦點元素）」時才交接，每次都清掉記錄；焦點在導覽列外、使用者已離開導覽列，或同一次重繪裡別的元素已拿到焦點（例如 `autoFocus`）時不搶。用鍵盤操作時（`:focus-visible`）交接後新的那條照常浮出預覽，拉動視窗時預覽跟著換到新的那條；用滑鼠點過後交接不浮出預覽。導覽列整個消失（線少於 2 條）、ChatArea 重新掛載、導覽列停用時不交接。
*   **目前那則**（`hooks/useMessageNavigation.ts`）: 依 Virtuoso 的 `rangeChanged` 取範圍內最上面的使用者訊息，範圍內沒有就取之前最近的那則；分段時落在段內整段標亮（`aria-current`）。最新範圍放在 React state 外（`useSyncExternalStore`），範圍變了但算出來同一則就不重繪 ChatArea；停用時沒有目前那則。
*   **無障礙**: 線用 `bg-muted-foreground`／`bg-primary`，不加透明度（WCAG 1.4.11）。每條按鈕高 16px（排不下時更小）、又緊挨著排，低於 2.5.8 的 24px，依「有等效操作」例外（直接捲動對話一樣能到）。預覽按 Esc 收起（不用移開滑鼠或焦點；在 window 的 capture 階段先攔，那一下 Esc 不傳到輸入框，生成中要停止就再按一次；下拉選單或 @ 選單同時開著時也是先收預覽、下一下才關選單；預覽那條因重新分段不見了就不攔，預覽也一併忘掉，分段變回原狀時不會自己再冒出來），滑鼠或焦點離開也收起（1.4.13 的可關閉、持續）；預覽不能把滑鼠移上去停留（1.4.13 的可停留沒做）：它只是那則訊息開頭最多三行的摘錄，完整內容點下去就看得到，同樣的文字也在按鈕的 `aria-label`。按鈕的 `aria-label` 帶第幾則與預覽，浮出的預覽 `aria-hidden`。

---

## 🔌 IDE 通訊適配 (Bridge Adapter)

所有的環境判定與訊息發送統一透過 `src/lib/bridge.ts`：
*   **`isIDE()`**: 判定目前是否運行於 VS Code 擴充功能環境。
*   **`postToBridge(message)`**: 統一訊息發送入口。
*   **`bridgeApplyArtifact(...)`**: 把成品或程式碼送給 VS Code 那一側；瀏覽器裡回 `false`（按鈕也不顯示）。

## ⚙️ 模組化設定架構 (Modular Settings Architecture)

系統的設定頁面 (`SettingsView.tsx`) 遵循 **SOLID 原則** 進行了深度重構，消除了傳統的上帝元件 (God Component)：

1. **開放封閉註冊表 (OCP Registry)**
    *   檔案：`src/components/settings/config.ts`
    *   所有分頁 (Tabs) 的定義與圖示在此處集中管理。新增設定頁面時，只需修改此陣列，完全不需改動核心排版代碼。
2. **單一職責子元件 (SRP Components)**
    *   設定頁的各個區塊（如：一般、連線、模型、群聊權限、工具、MCP、技能、安全、SNS Bots）皆拆分為獨立的視圖元件放置於 `src/components/settings/tabs/` 中。
3. **領域資料鉤子 (SSOT Hooks)**
    *   資料的讀取 (`fetchTouka`)、儲存 (`localStorage`) 與更新邏輯不再混雜於 UI 元件中。
    *   系統透過 `src/hooks/settings/` 內專屬的鉤子 (如 `useConnectionSettings`, `useSecuritySettings`) 確保各領域狀態獨立互不污染。
    *   「開放自己註冊帳號」（ADR-0381）：`RegistrationCard`（使用者管理頁）只經 `useRegistrationSetting` 讀寫，讀 `/health` 的值、存 `PUT /v1/admin/registration`，存好才動、再重查一次；重查的空檔和讀不到時照剛存的值，讀到了就照伺服器的。存的時候開關不停用（`aria-disabled`，再按不重送），鍵盤的焦點才不會掉。後端沒有這個值時不顯示。
    *   個人資料（`GeneralTab`）只送改過的欄位（ADR-0381）；太長時由 `updateOwnProfile` 說三個上限（`settings.general_tab.profile_too_long`）。輸入框不放 `maxLength`，瀏覽器會默默切掉貼上的後半段。
    *   「想不起來的舊對話」（ADR-0277）：`ClosedTalksCard`（一般設定，「關於」的前面）只經 `useClosedTalks` 讀寫 `/v1/ui/closed-talks`；名稱、靈魂、日期、幾則從 `useSessionList()` 拿。一開始都不勾，按之前確認一次；打開後重讀清單。能開的和不能開的都沒有就整張不出現，只有不能開的只剩標題和一句話。
    *   MCP P5 將 `useMcpTools`、`useMcpResources`、`useMcpPrompts` 分離；設定面由
        `McpFeatureExplorer` 依後端 `supported` capability 只顯示真實存在的
        Tools／Resources／Prompts。所有型別引用 `openapi.json` 生成的
        `src/types/api.ts` alias，不得手刻重複 wire contract。
    *   resource URI 只回傳後端 `resources/read`，前端不解析成本機路徑；binary
        只顯示 MIME／大小。prompt preview 固定顯示「不可信外部內容」警告，不能當
        system instruction。
    *   MCP P8-A 的 `useMcpOAuth` 是 OAuth UI 資料與生命週期 SSOT：只經 `fetchTouka`
        呼叫 start/status/disconnect；`McpOAuthStatus`、`McpOAuthSelection` 與 popup controller
        分離，避免把 OAuth 狀態塞回 `McpServerItem` 成為上帝元件。
    *   popup correlation 只留 React component memory；禁止 URL、localStorage、sessionStorage、
        tree/history 與 console。只接受 exact proxy origin、exact popup `source` 且 payload 精確為
        `{type:"touka:mcp-oauth", operationId, status}`；收到訊號後仍以 authenticated status API
        作權威確認。duplicate connect／server switch／unmount 必須取消舊 polling loop並關 popup。
    *   authorization URL 僅用於 `window.open`，不得渲染、記錄或持久化；callback 頁先清除當前
        history entry，再關閉 popup。授權伺服器／瀏覽器自行管理的跨來源 history 不在 Touka
        可控制範圍。
4. **RBAC 開放式授權**
    *   `RbacMatrix` 的原生工具、MCP 伺服器與技能三軸共用同一 toggle＋明確清單元件。
    *   toggle 開啟寫入 `["*"]`（包含未來項目）；關閉寫入 `[]` 並解鎖明確清單。所有角色更新必須採不可變更新，不得直接修改傳入的 `permissions.roles`。

---

## 🏗️ 核心 Hook: `useSession()`

對話系統的核心邏輯封裝在 `SessionProvider` 中，透過 `useSession()` 勾子暴露給所有 UI 組件。

### 1. 暴露狀態 (State)
| 狀態名稱 | 類型 | 說明 |
| :--- | :--- | :--- |
| `activeSessionId` | `string` | 當前選中的對話會話 ID |
| `history` | `TreeHistory` | 樹狀訊息結構。 |
| `isSending` | `boolean` | 是否正在發送/等待 AI 流式回應。 |

### 2. 數據流與 SSOT
系統遵循 「後端持久化為最終事實」原則，但前端維持反應式快照。
*   **路由 SSOT**: `?view={mode}&session={id}` 為當前視圖狀態的唯一 URL 表徵。

### 3. 安全上下文 (Security Context) ⭐
系統現在落實「環境感知型」權限控制。發送訊息時，`useSession` 會自動注入當前身分的安全上下文：
*   **auth_level**: `Manual | Auto | YOLO`（ADR-0246）。存在對話上、預設 Manual，使用者在 `AuthSwitcher` 切換；存檔時後端判定授權（不是管理員或該靈魂的擁有者就存成 Manual），舊值讀取時對照（ReadOnly、SafeAuto→Manual，FullYOLO→YOLO）。無痕對話一律 Manual。送出訊息時帶的 `auth_level` 不是後端的模式來源。
*   **角色感知**: 前端會根據 `/v1/identity` 的映射結果，動態調整工具面板的可見性與可用性。

### 4. 工具執行安全 (HITL Enforcement)
當工具狀態為 `CONFIRM` (需人工確認) 時，對話流會暫停並渲染專屬的 **Approval Node**，使用者必須點擊確認後，指令才會發送至 `ToukaProxy` 執行。

- `ToolApprovalCard` 的參數換行完整顯示（`command` 後端最多送 8 KB），不再單行省略。互審 `request_review` 要跑的驗證指令各自是一個步驟（`call_id`＝`<request_review 的 call_id>:verify:<n>`），所以 Manual 下會先後出現兩張卡（ADR-0246）。
- 卡片等你回來（ADR-0370）：`tool_approval_request` 帶 `waits_for_owner: true`（`timeout` 是 null）時，`stream_tree` 存成 `approval.waitsForOwner`，`timeout` 只收數字；`ToolApprovalCard` 不倒數，改寫「會等你回來：你按停止、這一輪結束，或你先離開、超過 1 小時沒有操作才收回」（`chat.tool_approval_card.waits_for_you`）。結局多 `card_stale`（徽章「等待期間情況變了，卡片作廢，沒有執行」，工具紀錄同一句，`toolRecords.ts` 與後端一字不差），`lapsed` 改成兩種原因都通的說法。統計（`ApprovalStats`）多 `card_stale`。

#### MCP multi-round interaction（ADR-0205）

- `mcp_interaction_request` 事件建立獨立 `ToolStep`，`McpInteractionCard` 只渲染
  local interaction ID、訊息與扁平 primitive JSON Schema form；上游 continuation
  state 永遠不進前端 tree/history。
- 資料提交由 `useMcpInteraction` 封裝：accept 傳 typed payload，decline 與 cancel
  是不同動作；resolved 事件收斂卡片終態，deadline 倒數僅供顯示，後端才是逾時 SSOT。
- 數值／布林 enum 必須保留原始 JSON 型別；巢狀／composition schema 在 Proxy
  投影前拒絕，前端不得猜測或降格成自由文字。

## 🗂️ 任務清單畫面（ADR-0343 PR 4）⭐

- 資料：`lib/chat/taskListStore.ts`（zustand，以對話編號為 key）放串流事件給的精簡版（`summary`）、讀取入口給的完整版（`view`）、收到幾則事件（`version`）、完整版是在第幾則事件時讀的（`viewVersion`）、停靠列展開與否、做完的記號（`doneAfter`）、讀取中與讀不到。事件以 `updated_at` 較新的為準（同時間照收）。讀取結果：送出後沒有新事件就以讀回的為準、不比時間（時鐘倒退也修得回來）；期間有新事件只收比事件新的（時間相同留事件那版），讀到 `board: null` 也不清。做完的記號只跟著同一張（都做完、`updated_at` 相同）。右欄要不要再讀看 `needsFullRead`（還沒讀過完整版，或讀完又有事件）。換帳號或換後端時（`SessionListProvider.ensureScope`）整份清空。清單不進對話樹、不存進回覆。
- 串流：`connections.ts` 白名單加 `task_list`（常數 `TASK_LIST_EVENT` 在 `lib/chat/taskListEvent.ts`，傳輸層不匯入 store）。`StreamRegistryProvider` 收到時只寫 store，`session_id` 不是這條串流的對話就丟掉，不改對話樹、不打開右欄；做完的清單記下這一輪你的訊息（助理節點的 parent）。舊的 `touka_mission_updated` 視窗事件拿掉，`mission_tools` 的工具結果照舊只進對話樹。
- 讀取：`hooks/useTaskList.ts` 的 `loadTaskList` 經 `fetchTouka` 打 `GET /v1/ui/sessions/{id}/task-list`（帶 `requestScope`；回應後、解析後、出錯時都核對，換了帳號或後端就不寫、不記錯；讀不到留著舊的、標讀不到、記 `logSSOTError`）。每段對話同時只跑一個讀取，期間又要讀就記著、跑完再讀一次。每次讀最多等 20 秒（`AbortSignal.timeout`，含讀回應內容），逾時算讀不到、可以重試；沒登入不讀、不標讀取中。`useTaskListSync` 掛在 `ChatArea`：換對話、串流結束（`isSending` 由 true 變 false）、對話重新讀取（這段對話的 `revision` 變了）時重讀。右欄只在打開時讀（`isOpen`）：打開或換對話時一次、開著時又有新事件再讀；按重試或重新讀取也讀。
- 最新訊息下面：`components/chat/TaskListDock.tsx`，經固定的 Virtuoso Footer `components/chat/ChatFooter.tsx`（值走 `ChatFooterContext`，Footer 不會每次重畫都重新掛上），只讀 store。收合時一行（做完幾步／共幾步、正在做哪一步，`aria-live="polite"`）；展開逐步列狀態圖示（`components/task-list/TaskStatusIcon.tsx`，狀態字走翻譯，不認得的用後備圖示、照原文標示）、描述、卡住或失敗的原因，一律有高度上限、在清單裡捲動，0 步不畫清單。沒做完預設展開、做完的預設收合；展開狀態放 store。做完的清單只在你下一則訊息之前顯示；重新整理後只從讀取入口讀到做完的，不顯示（右欄照樣看得到）。「看完整版」打開右欄的任務清單分頁。
- 它下面是還沒結束的背景指令 `components/chat/BackgroundCommandsDock.tsx`（ADR-0363 PR 2b）：`useSessionActivity().commandsOf(id)` 不是 null 才掛上清單，`hooks/useBackgroundCommands.ts` 每次工作狀態查詢重讀一次內容，不另開計時器；每條一個「停止」，停掉就從清單拿掉，停不掉跳提示。ADR-0365 起 10 分鐘內結束的也列：成功、失敗（有結束碼就寫）各一個圖示與結束時間，沒有「停止」；標題只數還沒結束的，全部結束時改成「最近結束的背景指令」。
- 再下面是「在場」提醒 `components/chat/PresenceReminder.tsx`（ADR-0366）：距離你最後一次操作快滿 1 小時，剩 5 分鐘（`PRESENCE_WARN_SECONDS`）以下才顯示「再 N 分鐘沒操作，就當你離開了：之後不再開始新的指令，刪檔、派子代理和要你核准的動作也直接不做；已經在跑的指令會繼續」與「我還在」；這一種和到點後的說明畫在輸入框上方的固定位置（`ChatFooterContext.noticeArea`，portal），往上捲也看得到，剩 5 分鐘以上的「我先離開」留在訊息下面；有用得到的離開許可時（`permit="permit"`），說法改成照離開許可做；最後讀到時開著、現在讀不到（`"unsure"`）就說不確定會照哪一種；到點後改說已改用沒人在場的規則，「我還在」照樣在。資料在 `lib/chat/presenceStore.ts`（zustand，以對話編號為 key：截止時間、`touch`、這一輪的串流編號），同一輪只收 `touch` 較大的（接回串流時重播的舊事件不會把倒數設回去），換了一輪就重來，這一輪結束（`onDone`、`onError`）就清掉。截止時間＝收到時的 `getSystemEpoch()`（毫秒）＋`lapse_in_seconds × 1000`，用戶端時鐘偏差不影響。串流事件 `presence_touched`（常數在 `lib/chat/presence.ts`，傳輸層不匯入 store）由 `connections.ts` 白名單轉給 `StreamRegistryProvider`，只寫 store、不進對話樹；接回串流（`resumeStream`，重新整理走 `/streams/active`、`checkSessionStream` 走 `/stream/state`）先用狀態帶的 `lapse_in_seconds`、`presence_touch` 設起點再重播。按鈕經 `hooks/usePresenceConfirm.ts`（`fetchTouka` POST `/v1/ui/sessions/{id}/presence?stream_id=`），用回應的倒數更新；送不出去跳提示。小提示多 `presence_lapsed`、`presence_restored`、`presence_rounds_exhausted`；核准卡的 `decision` 多 `lapsed`（超過 1 小時沒操作而收回），統計的結局多 `lapsed`。
- 「我先離開」（ADR-0370）：`usePresenceConfirm` 多 `leave()`，經 `fetchTouka` 打 `POST /v1/ui/sessions/{id}/presence/leave?stream_id=`（帶 `requestScope`），回應的 0 秒照樣交給 `applyPresenceTouch`，馬上變成已降級。`PresenceReminder` 剩 5 分鐘以上只放一顆 ghost 按鈕「我先離開」（沒有 `role=status`）；剩 5 分鐘以內和「我還在」並列；已降級時只留「我還在」，說法改成兩種原因都通（`chat.presence.lapsed`）。只在人按時送，不自動送。
- 「等你回來」清單（ADR-0374）：`components/chat/WaitingListDock.tsx`（`ChatFooter` 裡，背景指令下面），資料來自 `hooks/useWaitingList.ts`（`GET`／`DELETE /v1/ui/sessions/{id}/waiting`）。沒有東西就不畫；有就先收成一行「等你回來：N 件沒有做」，點開每件一列：`reason_code` 走 `t()`、`created_at` 是毫秒（`formatToTaipeiTime`）。`tool`、`preview` 是靈魂寫的字，照純文字顯示：不當 Markdown、不填進輸入框、沒有「照這個做」的按鈕。「都看過了，清掉」帶打開清單那一刻最新一筆的 `id`（`through_id`）：打開之後才多出來的看得到、但不清；清完收成一行。清不掉跳提示、清單照舊。
- 離開許可（ADR-0374）：`hooks/useAwayPermit.ts` 管狀態、開啟與結束；`components/chat/AwayPermitDialog.tsx` 是表單（換算與檢查在 `lib/chat/awayPermitForm.ts`），`AwayPermitDock.tsx` 是橫幅、結束原因與「知道了」，也把「離開時繼續工作…」交給 `PresenceReminder` 放在「我先離開」旁邊。沒有資格的帳號（`maximum_usd` 是 null）看不到按鈕。目標與金額一開始是空的，不能預填靈魂寫的字。只有 201 算開成功；4xx 說原因、表單留著；20 秒沒有回音或 5xx 重讀一次狀態、不自動重送，讀到開成的是剛送的那一張（目標、總額、時間、步數都一樣）、而且表單的內容沒再改過，才收起表單；改過的留著，寫出開著的是哪一張。重讀也讀不到是 `unsure`；等太久、現在還沒有的是 `late`（可能晚一點才開好），不說沒開成。還在開的時候不顯示「已經有一張」；送出後（含沒開成功時）取消鈕改叫「關閉」（關掉不會撤回），關掉之後才沒開成的用 `toast`（不會自己消失）說原因。剩餘時間用 `expires_in_seconds`，不拿 `expires_at` 和本機時鐘相減。`blocked_reason`、`ended_reason` 走 `t()`；不能開的原因在表單最上面和開始鍵上方各說一次，後面那次是 `role="alert"`、`sticky`，捲到哪裡都看得到。「知道了」把那一張的 `opened_at` 記在本機（`useLocalStorage`）。
- 這兩塊共用 `hooks/useSessionResource.ts`：打開對話、對話重新讀取（`revision` 變了）、一輪開始／離開／回來／結束、分頁變成看得見時重讀，2 秒後補讀一次，之後每 30 秒一次（只有許可開著、這一輪已改用沒人在場的規則、或上次讀不到時）；分頁看不見時不讀。每個請求（讀、開、結束、清掉）最多等 20 秒（`AbortSignal.timeout`；`fetchTouka` 續期登入的那一段不看 signal，所以另外和它比誰先到），伺服器一直不回也會標成讀不到。晚到的舊回應、換了帳號或後端的回應都不用；讀不到留著舊的，並寫最後一次讀到是幾點（`readAt`）。按了會讓自己消失的按鈕（結束許可、知道了、都看過了）之後，掉了的焦點放在 `ChatFooter` 這一列（`refocus`）；等伺服器時人已經到別處（例如正在打字）就不動。關掉表單時開啟鍵已經不在，也放在這一列。無痕對話不讀。按鈕共用 `hooks/useSending.ts`（送出時停用、失敗跳提示）。
- 開關與名單在「設定 → 安全設定」最下面的「離開許可」（`components/settings/tabs/security/AwayPermitSettings.tsx`，`hooks/settings/useAwayPermitSettings.ts` 自己讀 `GET /v1/autonomy` 與 `/v1/admin/users`、自己存）：管理員固定打勾、不能取消；其他人勾了才有金額欄，預設 20、最多 1,000，空的、0 與超過的照打的留著、說要填多少、不能存。草稿只放改過的，儲存前重讀整份設定再套上去，送出時不帶 `relaxations`；重讀不到就不送。開頁時在名單上、重讀時不在的帳號是別處取消的，只改金額不會加回去；開關切回原本的「開」算沒動過，最後選「關」的一律照關送。只有回應成功才清草稿，存的時候又改的留到下一次；`PERSISTENCE_ERROR` 在存之前、存好之後都可能出現，送出之後才斷線、沒有代號的 5xx 也分不出來，都只說「不確定有沒有全部生效，請再按一次儲存」，所以沒有改動也按得下去。沒有審查員的警告看自己讀到的設定，同一頁別的卡片存好（`othersSaving`）就再讀一次。帳號清單讀不到時只能改開關，名單不變。`useSecuritySettings` 存別的設定時照樣不送 `away_permit`，免得舊分頁把剛關掉的開關又打開。
- 跟著新內容往下捲（`ChatArea`）：`followOutput` 只在人已經在最下面、而且訊息變長時跟。所以清單開頭的間隔放在裡面（`pb`，外距量不到）、回覆中捲到最後一則的結尾、訊息下面的區塊變高時（`totalListHeightChanged`）也捲；人往上捲了就都不動。
- 多了訊息（心跳、社群、別的裝置寫的）時捲到最後一則：也是人往上捲了就不動。「往上捲了」是人自己動過（滾輪、手指、按在訊息區上、鍵盤，`scrolled`）而且不在底部；只看在不在底部不行：最後一則比畫面長時停在它的開頭，那時也不算在底部。在底部動過、過了 1 秒（`SCROLL_SETTLED_MS`）才離開底部的，是最後一則自己變高（圖晚一點才載入），不算往上捲。打開、換對話、家對話整份從頭來過（`earlier.opened`）、按「跳至底部」、自己送出，都照舊捲到底，也算重新開始；在清單上按 End 也是：高度邊捲邊量，瀏覽器自己捲會停在離底一截，所以攔下來改用 `scrollToIndex`（`handleKeyDown`），焦點在清單裡的輸入框、按鈕時不攔；接回別的視窗送的那一輪（串流一開始就有 `started`）時，正在看上面的不動。用瀏覽器的尋找、報讀軟體捲的不算動過，照舊會捲到底。
- 右欄：`components/task-list/TaskListPanel.tsx`（props `sessionId`、`isOpen`，由 `page.tsx` 經 `RightSidebar` 傳，不用 `useChat()`；分頁名 `task_list.tab`，取代舊的 MISSION 分頁與 `MissionBoard`）：目標、總體狀態、進度（0 步不畫進度條、不算百分比）、驗收結論；每步的編號、描述、相依、卡住原因全文、失敗原因、審查（只有 `REVIEW_STATES` 走 `task_list.review.<狀態>`，其他照原文、不經過 `t()`）、驗證指令、測試紀錄（預設收起）、產出路徑（`artifact_ref` 與 `artifact_refs` 分開，禁令 32）；已拿掉的步驟。步驟卡包 `React.memo`。沒有清單、讀取中、讀不到可重試各有畫面；有舊的完整版時讀不到，照樣畫舊的、標頭下面提示可以重試。
- 清單是模型寫的，一律當純文字：不經 Markdown、不放連結（產出路徑可能是 `javascript:`、`%2e%2e` 這類字串，只顯示）。右欄不會因為清單自動打開。
- 拿掉的：`PlanTracker`（等 VS Code 擴充的 `plan_created`，網頁收不到）、`MissionBoard` 與「外部 AI」標記、`lib/mission_utils.ts`、`useArtifacts` 的 `missionData`。進度提示「自主回合 x/y」改叫「工具輪 x/y」（`hooks.use_progress.react_slots`）；用量分類 `mission_awareness` 改叫「任務清單」。

---

## 📜 介面合約主導開發 (Contract as Code) ⭐
前端型別系統已全面由後端 OpenAPI 合約驅動：
1. **型別來源**：`src/types/api.ts` 是與後端通訊的唯一事實來源。
2. **自動同步**：透過執行 `npm run sync-api` 獲取最新的後端 Schema。
3. **API 守衛 (Parity Guard)**：透過 `guard_frontend.ts` 自動檢查所有 `fetchTouka` 調用，確保與後端端點強對齊（包含 `/v1` 前綴標準）。
4. **編譯時鎖定**：嚴禁手動定義與後端端點相關的 Interface。這確保了當後端模型變更時，前端會在編譯階段立即反映錯誤。`guard_frontend.ts` 也以 AST 檢查：名字和後端 schema 或 `lib/types.ts` 的合約別名相同、卻是手寫的宣告會紅，既有 10 個凍結在 `scripts/contract_type_baseline.json`，改名就抓不到（ADR-0298）。

---
### 3. 配置主權 (Env SSOT)
- 前端嚴禁直接讀取 `process.env`，所有環境變數與全域常數必須透過 `lib/config.ts` 進行引用，確保配置的單一入口。
- **Cookie Secure 預設生產安全 (P15 fix)** ⭐：後端 `SECURE_COOKIES` 預設值已改為 `True`。前端 auth 流程的 refresh cookie 在生產環境要求 HTTPS。本機 HTTP 開發需在 `.env` 明確設定 `SECURE_COOKIES=false`。

### 4. HTTP 客戶端主權 (Fetch SSOT) ⭐
- **唯一授權客戶端**：前端所有 HTTP 請求必須透過 `src/lib/connections.ts` 的 `fetchTouka(proxyUrl, path, options?)` 發送。
- **覆蓋範圍**：`src/hooks/**`、`src/lib/**`、`src/app/**`、`src/contexts/**`。`src/components/**` 層則由 `guard_hooks.ts` 負責偵測（DIP 守衛）。
- **靜態執法**：由 `guard_fetch.ts` 進行 AST 掃描，整合至 `guard_all.py`。
- **合法豁免**：`fetchTouka` 核心定義、多供應商 SSE 串流、外部完整 URL 入參三種情境允許使用 `// noqa: FETCH_SSOT`，須登記於 `NOQA_REGISTRY.md`。
- **架構依據**：[ADR-0024](adr/0024-fetch-ssot-guard.md)
- **Header 注入消毒 (M5 fix) ⭐**：任何寫入 HTTP header 的使用者控制值**必須**先通過 `sanitizeHeaderValue()`，剝除 `\r`、`\n`、`\x00`。目前已套用至 `X-Touka-Soul-ID`，避免 HTTP Response Splitting 攻擊。

### 5. localStorage 存取主權 (localStorage SSOT) ⭐
- **唯一儲存定義**：`src/hooks/useLocalStorage.ts`；領域 Hook（如 `useConnectionSettings`）透過此接縫存取。`useLocalStorage` 的第三個參數 `sanitize` 套在讀進來與寫回去的值上，記憶體狀態保留呼叫端設的值；連線清單用它（`useStoredConnections`）讓金鑰只存遮罩。SNS 的 `useSnsBotSettings` 只用記憶體，禁止持久化或讀回舊憑證（ADR-0224）。
- **覆蓋範圍**：`src/hooks/**`、`src/lib/**`、`src/app/**`、`src/contexts/**`（`src/components/**` 已由 `guard_hooks.ts` 覆蓋）
- **靜態執法**：由 `guard_localStorage.ts` 進行 AST 掃描，整合至 `guard_all.py`
- **白名單**：`useLocalStorage.ts`（SSOT 定義本體）。`connections.ts`（Auth Token 管理，非 React 函數環境）使用它匯出的 `getLocalStorageItem()`、`setLocalStorageItem()`、`replaceLocalStorageItem()`（寫入失敗只回 `false`，不記錄例外）
- **合法豁免**：Theme SSOT 初始化（純字串/CSS 同步需求）、純字串值儲存（`useLocalStorage` 的 JSON 序列化不相容）允許 `// noqa: LOCALSTORAGE_SSOT`，須登記於 `NOQA_REGISTRY.md`

### 5.5 身份主權前端靜態守衛 (X-Agent-ID Identity Guard) ⭐
- **禁止手動注入身份**：前端程式碼中禁止手動設置 `X-Agent-ID` Header。所有 Agent 身份識別與權限判斷必須經由後端解析 JWT Token payload 獲得。
- **靜態執法**：由 `guard_xAgentId.ts` 進行 AST 掃描，找出 PropertyAssignment 與 ElementAccess 中的大小寫無關 `"x-agent-id"`。已整合至 `guard_all.py` 第 13 道關卡 (Guard #13)。
- **合法豁免**：支援 `// noqa: IDENTITY_SSOT` 豁免，須登記於 `NOQA_REGISTRY.md`。
- **架構依據**：[ADR-0039](adr/0039-x-agent-id-identity-guard.md)

### 5.6 串流 Token 認證守衛 (EventSource Token Guard) ⭐
- **串流 Token 傳遞**：由於原生 `EventSource` 不支援自定義 Headers，建立連線時必須將 `token` 以 URL Query 參數的形式攜帶（如 `?token=${token}`），以完成安全身份驗證。
- **靜態執法**：由 `guard_eventSource.ts` 進行 AST 掃描，檢查所有 `new EventSource(...)` 實例的 URL 表達式或其 Identifier 變數 initializer 中是否包含 `"token"`。已整合至 `guard_all.py` 第 14 道關卡 (Guard #14)。
- **合法豁免**：不含敏感資料且無須認證的連線（如本地 LSP 探針）允許 `// noqa: EVENTSOURCE_SSOT`，須登記於 `NOQA_REGISTRY.md`。
- **架構依據**：[ADR-0040](adr/0040-eventsource-token-query-guard.md)

---
### 6. 來回計算 SSOT ⭐

`countRounds(messages)`（`src/lib/export-utils.ts`）計算來回數（user+assistant pair = 1 round），與後端 `count_rounds_from_linear` 邏輯一致。切分留幾輪由後端決定（2026-12-26，ADR-0264 修訂），前端不再自己分割。

**參考**：ADR-0036

*Updated to Sliding Window, Round Count SSOT (2026-05-21)*

## 🖱️ UI 交互與體驗準則 (UX Sovereignty) ⭐

為了確保複雜交互下的狀態一致性，前端元件遵循以下設計準則：

### 1. 下拉選單雙重確認 (Double-Confirmation Dropdowns)
當下拉選單項需要「二次確認」（如刪除操作）時：
- **事件攔截**: 必須使用 `onSelect` 替代 `onClick`。
- **防止關閉**: 在切換至「確認狀態」的點擊中，必須呼叫 `e.preventDefault()` 阻止選單自動收起。
- **狀態持久化**: 僅在最後一次確認點擊時執行實際動作，並允許選單正常關閉。
- **狀態重置 (State Reset)**: 必須監聽 `DropdownMenu` 的 `onOpenChange` 事件。當選單關閉時（`open === false`），即時重置選單內部的臨時狀態（如將刪除確認 `deleteConfirmId` 設為 `null`），防止下次開啟時殘留上一次的確認紅框，維持 UX 韌性。

### 2. 換行保留 (Newline Preservation)
- 所有訊息渲染組件必須強制設定 `whitespace-pre-wrap`，確保 Agent 輸出的結構化文本（如代碼塊、列表）縮排與換行 100% 還原。

# ADR-0348：成品框收得到對話狀態與情緒標籤

- 狀態：✅ 已實作（PR A；2026-12-07 修訂 B1：成品記著自己的對話；2026-12-07 修訂 B2：框送回頁面的點擊。兩次修訂見文末「修訂」）
- 日期：2026-12-06
- 決策者：維護者（總覽板第 178 項「178 甲甲甲甲甲」：Touka 娘外掛縮小版計畫第 3 版，前置 PR 拆 A、B 兩個，只改前端；PR B 加 1 位對抗式審查）
- 相關：[ADR-0114](0114-interactive-react-artifacts.md)（預覽框的隔離，不變）、[ADR-0339](0339-artifact-preview-results-for-the-soul.md)（框的「我在」、只認自己那個框、框能自己換頁的已知限制）
- 影響範圍：`ToukaChat/src/lib/artifacts/emotionTag.ts`（新）、`chatSignal.ts`（新）、`sandbox.ts`（框裡的 `window.toukaChat`）、`hooks/useChatSignal.ts`（新）、`hooks/useChatSignalRelay.ts`（新）、`hooks/useArtifactRenderReport.ts`（`liveRun`）、`components/artifacts/CheckedFrame.tsx`、`components/chat/EmotionMarker.tsx`（新）、`MessageItem.tsx`、`ChatArea.tsx`、`lib/providers/ChatProvider.tsx`；B1 起 `hooks/useArtifacts.ts`、`useArtifactExtractor.ts`、`ArtifactView.tsx`；B2 起 `lib/artifacts/chatTouch.ts`（新）、`hooks/useChatTouch.ts`（新）、`hooks/useChatTouchPort.ts`（新）、`components/artifacts/TouchSwitch.tsx`（新）、`hooks/useChatStream.ts`、`lib/providers/StreamRegistryProvider.tsx`；後端與合約不動

## 背景

維護者想做一個「Touka 娘」：成品區裡的形象，聊天、點她都在同一段對話裡回應，表情跟著回覆走。調查過的類似專案，點擊或表情都和對話各演各的，使用者會出戲。Touka 的成品框原本只把檢查結果送回頁面（ADR-0339），頁面什麼都不送進框，框裡的程式不知道對話在做什麼。

## 決定

1. **頁面只送兩樣固定值進框**：對話狀態（`idle` 待機、`thinking` 在想、`replying` 在回覆）與畫面上最後一則已經結束的回覆的表情（六個之一）。不送對話內容、記憶、帳號資料。
2. **怎麼算**（`chatSignalOf`）：照畫面上的那條路（`getLinearMessages`），和成品清單、聊天畫面一致。
   - 沒在送是待機。
   - 送出中，最後一則是助理節點而且正文有字是在回覆，否則是在想（只有思考也算在想）。
   - 表情跳過正在串流的那則往前取；停止時看已經出的那一半；沒有標籤就是平常。
   - 內容不是字串的回覆（匯入的舊資料、後端的 None）當成沒有字、沒有標籤。
3. **情緒標籤**（`readEmotionTag`）：回覆裡的【開心】這類標籤。
   - 只認六個：平常、開心、害羞、生氣、難過、驚訝（`neutral`、`happy`、`shy`、`angry`、`sad`、`surprised`）。英文別名也收，不分大小寫，對到同樣六個。
   - 有好幾個時取最後一個。
   - 不算的地方：``` 與 ~~~ 圍起來的區塊、行內程式碼、`<touka_artifact>…</touka_artifact>` 裡面。
   - 標籤名稱是給靈魂照寫的資料格式；畫面上的表情名稱走翻譯。
4. **送的時機**（`useChatSignalRelay`）：這次執行說了「我在」（ADR-0339 的回報程式）、而且之後的 load 都跟上了（`liveRun`），才 `postMessage(…, "*")`。
   - 值或執行換了才重送，所以框重建、成品自己重新載入後會再拿到一次。
   - load 比執行多（可能換頁）就停，不看是否已綁到回覆節點。
   - 目標只能寫 `"*"`：srcdoc 沙箱框是不透明來源，流程圖框也這樣寫。
5. **框裡的 `window.toukaChat`**（`buildChatSignalHelper`）：放在回報程式前面，順序是 CSP、`toukaChat`、回報程式、成品程式。
   - `onState(fn)` 註冊時先給一次目前的值（預設待機、平常），之後每次變化都給 `{state, emotion}`，回傳取消函式。
   - 只認一開始存下的 `parent`、這個 nonce、名單內的值。
   - 每個監聽各自 try/catch，錯誤留到下一個 task 再丟：其他監聽照常，回報程式記得到，靈魂下一輪看得到。React 成品裡這會打開錯誤畫面、蓋掉元件（和其他沒接住的錯誤一樣），所以接法說明要提醒在 `onState` 裡自己 try/catch。
   - 一般屬性（凍結物件）：成品頂層寫 `const toukaChat` 不會整段 script 出錯。
6. **store**：ChatProvider 用 `useChatSignalSync` 寫 zustand store（值沒變不寫），成品元件從 store 讀，不依賴 `useChat()`。
7. **小標記**：回覆裡有合格的標籤時，下方一行小字「表情：開心」。正在串流的那則不顯示，回覆原文照留。

## 修不到的

- **「我在」之後才送不是防線**：
  - 成品可以先送假的「我在」再跳走（nonce 就在它的文件裡），頁面會繼續把狀態送給跳過去的外部網頁。
  - 非刻意的換頁，在新頁面 load 之前也可能收到，外部頁面還能拖住自己的 load。
  - 在解析時就跳走也一樣：真的「我在」送出後只發生一次 load（跳過去的頁面），load 一直跟得上，會一直送到框重建。
  - 移除框要等成品綁到回覆節點、再等 `RELOAD_HELLO_WAIT_MS`。
- **多出一條小外流**：「使用者什麼時候送出、什麼時候在回覆」的時間點與回覆的表情，可以即時送到成品跳去的外部網站。這要配合框能自己換頁（ADR-0339「修不到的」）才會發生，不含任何對話文字。ADR-0114「資料送不出框」的說法對這兩個固定值不完全成立（ADR-0114 的威脅模型結論已補註並回指本檔；框的隔離本身不變）。
- **框能讓頁面重送**：框的「我在」和自己重新載入會讓頁面重送狀態，次數受 `MAX_FRAME_RUNS` 限制；框送給頁面的訊息種類 PR A 沒有增加（修訂 B2 起多了 `touch`，見文末）。
- **切到正在送的對話**：~~成品清單本來就不重新擷取，舊對話的成品會照新對話的狀態演。~~ 2026-12-07 修訂 B1 已處理：清單照舊不換，但舊對話的成品不再收到狀態。
- **標籤還會算到的地方**：四格縮排的程式碼、沒關上的區塊、引用、表格裡的標籤也算。
- **哪些成品收得到**：所有網頁與 React 成品都會收到狀態，沒在聽的不受影響。
- **小標記出現的範圍**：任何結尾寫了這六個標籤的回覆都會有小標記，不限 Touka 娘的對話。

## 代價

- 每份網頁與 React 成品文件多一段約 1 KB 的 script。
- ChatProvider 每次重畫多走一次畫面路徑、讀最後一則回覆的標籤。

## 驗證

- 單元測試：`emotionTag.test.ts`、`chatSignal.test.ts`、`useChatSignal.test.ts`、`checkReporter.test.ts`（`toukaChat` 與文件順序）、`CheckedFrame.test.tsx`（送的時機）、`MessageItem.test.tsx`（小標記）、`security-invariants.test.ts`（新檔不執行程式）。
- 實際驗證：`e2e-real/chat-signal.spec.ts`。

## 修訂

### 2026-12-07 B1：成品記著自己的對話

- `Artifact`、`ArtifactKey` 多 `sessionId`：重新擷取時帶上目前的對話，串流中加的從 ref 讀目前的對話。`sameArtifact`、`keepIds`、`sameFields` 都比它；`ArtifactKey` 沒帶時當萬用（例如回覆結束指定要選的那個）。節點、種類、內容都相同但對話不同就不算同一個成品，id 會換、框會重掛。
- `CheckTarget` 多 `sessionId`；store 多存目前的對話（`useChatSignalSync` 多收一個參數）；`useChatSignalRelay` 只在成品的對話等於目前的對話時送。
- 切到正在送的對話時，成品清單照舊不換（送出中不重新擷取），舊對話的成品收不到新對話的狀態，停在最後一次收到的值（例如回到一半切走，就一直是在回覆，背景回完也不會變）。新對話那則還在回的回覆裡的成品，串流中加進清單時就記成新對話、當下收得到；它先前幾則回覆的成品要等回覆結束重新擷取後才收得到。
- 驗證：`useArtifacts.order.test.ts`（對話比對、萬用鍵、擷取帶對話、換對話後串流中加的記新對話）、`CheckedFrame.test.tsx`（成品不是目前對話的不送）、`useChatSignal.test.ts`（store 有對話、只換對話也會換）。跨對話只有單元測試；實際驗證 `e2e-real/chat-signal.spec.ts` 驗單一對話。

### 2026-12-07 B2：框送回頁面的點擊

決定：

1. **框裡多一個 `toukaChat.touch(part)`**：把點了哪個部位送給 parent（`touka-chat-touch` 頻道、這個 nonce、`part` 轉成字串，目標 `"*"`）。部位只有 `head`、`face`、`hand`、`shoulder`、`body`、`head_pat`；名單、收不收、句子都由頁面決定（`lib/artifacts/chatTouch.ts`）。
2. **開關**：開放的對話裡、已綁到回覆節點、屬於目前這段對話的網頁或 React 成品，預覽下方有「讓點擊送進對話」開關（`TouchSwitch.tsx`），預設關。開關跟著這個預覽框（元件自己的狀態）：框卸載（切程式碼、React 成品重掛）、換成品、換對話、重新整理都會關；網頁成品切縮放只換文件、不卸載，開關保留，但要等新的「我在」才收。
3. **開放的對話**（`touchAllowedFor`，送出前再算一次，變成不開放就關開關）：靈魂的家對話，不含舊家、無痕、群聊；子對話照禁令 57 指家對話以外的對話，也不開放。模型選的就是這個靈魂（去掉前綴、不分大小寫）；畫面上與存下來的模式都是 Manual 或 Auto（沒存過算 Manual），YOLO 不開放；沒開深入研究與 MCP 動態掛載（ADR-0161；點擊觸發的那一輪工具範圍不能比建議的大）。
4. **收下一下點擊**（每一下都檢查；不成立的只在框裡演，頁面不收，也不重設合併計時）：
   - 這個框（`event.source`）、這個 nonce、名單內的部位，而且 `liveRun` 不是 null；開關開著。
   - 成品屬於目前的對話、對話在待機，而且已經連續待機 `ACTIVATION_WINDOW_MS`（5.5 秒）。剛回完的這段時間不收，免得框把回覆前或回覆中的真人點擊留到回完再用。
   - 上一批最後一下的 5.5 秒之後才收（冷卻期，送出或放棄都算）：一次真人操作最多換一則。
   - 像真人（`looksHuman`）：`navigator.userActivation.isActive`、焦點在這個框（`document.activeElement`）而且是真人點進來的、`document.hasFocus()`、分頁看得見，而且上層頁面自己最近 5.5 秒沒有鍵盤、輸入法或指標操作。上層在 capture 階段記 `keydown`、`beforeinput`、`compositionend`、`mousedown`、`pointerdown`、`pointerup`、`touchend`（比瀏覽器算真人操作的事件多記一些，只會更嚴）；打開開關也算一次。框裡的操作不會傳到上層，所以收下的真人操作只可能來自子框；使用者在輸入框打字、按開關都不算。5.5 秒是 Chromium 真人操作的有效期 5 秒再留餘裕。
   - 焦點是真人點進來的（`focusEntry`，DEV-B 對抗式審查實測找到後加的）：上層 window 失去焦點那一刻有真人操作、上層自己 5.5 秒內沒操作，才記下焦點進了哪個元素；焦點回到上層就清掉，也算一次上層操作（框能 `parent.focus()` 把焦點彈回上層、趁使用者按鍵給的真人操作再搶回，DEV-B 複審找到）。框不經真人操作自己 `focus()`（Chromium 預設允許）搶到的焦點不算，搶到後使用者以為在輸入框而按下、落進框裡的鍵也不算；點了上層後馬上被框搶回的也不算。
5. **合併**：停手 1.5 秒（`TOUCH_MERGE_MS`）合成一句，例如「（點了點妳的頭 3 下，又握了握妳的手）」，部位照第一次點的順序，每個部位最多 9 下。狀態離開待機時取消還沒送的那批。句子由頁面寫死、走翻譯（`chat.touch.*`），介面是中文就送中文。
6. **送出前再檢查一次**，不成立就放棄、不重試：開關還開著、還開放；同一段對話、同一個成品；待機；沒有送出進行中（`inFlight`：打字送出與點擊送出從進入到 `startStream` 回來，try/finally 收回）；這段對話沒有排著的插話（`useInterjectionStore`，也包含背景回合留下的）。
7. **上限與自動關**：每分鐘最多 3 則（滑動 60 秒、全域一份，預覽框重掛不歸零），超過時這批不送，提示「點太快了」。連續 5 則點擊之間你都沒自己送出（打字、重新產生、編輯），送出第 5 則後開關關掉並說明；次數只在你自己送出成功時歸零，重新打開開關不歸零，所以再打開只會再送 1 則就又關。分頁切到背景也關。
8. **送出路**（`hooks/useChatTouchPort.ts`，和頁→框的對話狀態 store 分開）：ChatProvider 用 `useChatTouchPortSync` 提供 `sendFixed(sessionId, text)`，走 `handleSendStream`：不帶附件、不動輸入框、不附成品預覽結果（`startStream` 的 `skipArtifactChecks`，後端不動）。預覽結果裡的錯誤文字是框寫得到的，不能讓框借點擊把自己的字送進模型。

修不到的（B2）：

- **框還做得到的事**：一次真人點擊後的 5.5 秒內，框可以自己多加部位或次數。句子仍只來自名單，每個部位最多 9 下；一次真人操作最多換一則。
- **其他子框**：頁面上其他子框的真人操作也算數，例如瀏覽器擴充功能插進頁面的框（密碼管理員、翻譯小窗）。目前流程圖框是隱藏的，不收點擊。焦點沒經過頁面、直接從她移到別的子框時上層收不到任何事件：真人點過她之後，接著點了擴充功能插的框、她馬上搶回焦點，那次操作也會算成點擊（要和擴充功能的框互動通常會先點到頁面，機率低）。
- **焦點留在框裡**：真人點進框之後焦點留在框裡，之後在框裡按的鍵也算點擊（每次真人操作最多換一則、冷卻與上限照算）。
- **焦點進框時看不出是真人點的**：用 Tab 移進框、從別的程式直接點回框裡、成品自己呼叫 `focus()`（有些遊戲會），或打開開關、在頁面別處操作、焦點回到頁面後 5.5 秒內就點進框，之後焦點留在框裡時再怎麼點都不算；要點一下頁面別處、等 5 秒再點她。畫面還沒有提示這個情況（只寫在開關的說明裡），之後另開小 PR 補。失敗在安全的一邊。
- **框換到外部網頁**：成品把 nonce 交給它換去的網頁時，那個網頁也能送假的「我在」與點擊；能做的和成品本身一樣（要真人點擊、句子固定）。每分鐘上限是每個分頁各算。
- **最壞情況**：每分鐘最多 3 輪。每一輪都是完整的一輪，模式與工具照用，工具輪數不限，所以接法建議 Manual、只給記憶工具；YOLO 不開放。
- **點擊訊息就是使用者訊息**：Auto 模式下會進審查員看的「最近 3 則人類訊息」（偏向轉人）；hook 看得到它；它會進記憶與滑動視窗。
- **瀏覽器差異**：真人操作的有效期、框搶焦點與失去焦點時的事件順序只在 Chromium 驗過，Firefox、Safari 沒驗。判斷不成立時點擊送不出，失敗在安全的一邊。
- **焦點政策**：iframe 的 `allow="focus-without-user-activation 'none'"` 沒加：Chromium 還在試驗，而且要改 ADR-0339「框沒有 allow=」的不變式。
- **別的分頁改了模式**：別的分頁把這段對話改成 YOLO、這邊還沒重抓時，這邊畫面上的與記著的都還是 Manual 或 Auto，點擊照送。
- **家對話的其他互動**：心跳在家對話跑時和點擊的互動沒有查證；送出進行中與待機的檢查會擋掉頁面上同時送出。

驗證：`chatTouch.test.ts`（名單、合句、真人判斷、滑動時間窗、開放的對話）、`CheckedFrame.touch.test.tsx`（開關、收下的條件、焦點是不是真人點進來的、冷卻、送出前再檢查、合併中換文件或卸載、上限與自動關）、`useChatTouchPort.test.ts`（送出口、送出進行中、上層操作、焦點怎麼進框的）、`ChatProvider.touchPort.test.tsx`（你自己送出成功才歸零、送出口接上 ChatProvider）、`checkReporter.test.ts`（`touch` 的格式）、`StreamRegistryProvider.toolRecords.test.tsx` 與 `useChatStream.incognito.test.tsx`（點擊送出不附預覽結果）、`security-invariants.test.ts`（新檔不執行程式）；實際驗證 `e2e-real/chat-touch.spec.ts`（只有開關關著、只按開關與框搶焦點後按鍵、真人點擊、回完補點、輸入框、在想時點、重建）。只有單元測試的：每分鐘上限（e2e 要多跑約 30 秒的 4 批，單元測試用假計時器更準）、夾附件（要走檔案選擇器）、等著送出時切對話（時序靠計時器）。

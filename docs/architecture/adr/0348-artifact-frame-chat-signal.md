# ADR-0348：成品框收得到對話狀態與情緒標籤

- 狀態：✅ 已實作（PR A；2026-12-07 修訂 B1：成品記著自己的對話，見文末「修訂」；B2 會再修訂本檔，加上框送回頁面的點擊）
- 日期：2026-12-06
- 決策者：維護者（總覽板第 178 項「178 甲甲甲甲甲」：Touka 娘外掛縮小版計畫第 3 版，前置 PR 拆 A、B 兩個，只改前端；PR B 加 1 位對抗式審查）
- 相關：[ADR-0114](0114-interactive-react-artifacts.md)（預覽框的隔離，不變）、[ADR-0339](0339-artifact-preview-results-for-the-soul.md)（框的「我在」、只認自己那個框、框能自己換頁的已知限制）
- 影響範圍：`ToukaChat/src/lib/artifacts/emotionTag.ts`（新）、`chatSignal.ts`（新）、`sandbox.ts`（框裡的 `window.toukaChat`）、`hooks/useChatSignal.ts`（新）、`hooks/useChatSignalRelay.ts`（新）、`hooks/useArtifactRenderReport.ts`（`liveRun`）、`components/artifacts/CheckedFrame.tsx`、`components/chat/EmotionMarker.tsx`（新）、`MessageItem.tsx`、`ChatArea.tsx`、`lib/providers/ChatProvider.tsx`；後端與合約不動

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
- **框能讓頁面重送**：框的「我在」和自己重新載入會讓頁面重送狀態，次數受 `MAX_FRAME_RUNS` 限制；框送給頁面的訊息種類沒有增加。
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

# ADR-0231：任務與對話持久化結果、條件提交及恢復

> ADR-0276 修訂對話條件提交：儲存交易內增加精確歸屬檢查，UI 串流准入可由授權人類換綁並傳遞提交後 revision；assistant 最後保存無換綁權。內部 marker 納入 revision，部署後須重讀 snapshot；原保存結果型別沿用。
>
> ADR-0301 修訂（2026-11-06）：家的兩欄（`is_home`、`home_for_agent`）不算進 revision，設家不再作廢版本；剪裁在讀檔時與存回時各查一次還是家。改第 3、8 點。
>
> ADR-0313 修訂（2026-11-15）：「僅重試保存」還要存檔和失敗那次存檔的底對得上；存檔有別人的新內容時改給「改用存檔內容」。匯入時使用者同意覆蓋的那一次存檔，以讀到的存檔版本送出，是第 8 點的刻意例外（第 8 點本文不變，例外寫在 ADR-0313）。改第 10 點。
>
> ADR-0318 修訂（2026-11-17）：被停止或出錯的那則回覆送給模型時前面加一行記號，一個字都沒回的也不再是空白，不再被拿掉、前後兩則 user 不再合併。改第 6 點。
>
> ADR-0319 修訂（2026-11-17）：存了工具步驟的那則回覆送給模型時前面加工具紀錄（在視窗內時），只用了工具、一個字都沒回的也不再是空白，不再被拿掉、前後兩則 user 不再合併。改第 6 點。PR 2 起後端文字版存檔也存工具步驟，只用了工具的一輪後端照存、不再回 `no_text`，畫面照樣補存富版。

> 路線圖 3c PR 2 修訂（2026-11-06）：模型失敗時後端回「生成失敗、沒寫」（`SkippedResult` 的 `generation_failed`），畫面用 user 保存的版本把失敗那則存一次，不再跳保存提示；送給模型前拿掉空白的助理訊息。改第 2、6 點。

> ADR-0302 修訂（2026-11-06）：網頁版聊天側剪裁先等畫面的收尾保存、有放棄條件；畫面因版本舊被擋而存檔是剪裁造成的，接在剪過的存檔上再存一次。改第 6、8、10 點。

> [ADR-0364](0364-turn-checkpoints.md) 修訂（2026-12-22，第二批 A1）：開始生成之後模型失敗，改由後端把失敗那則存成文字版（同一個交易刪存檔點），畫面在那個版本上補存富版；`generation_failed` 改成只表示「後端想存，但版本已經對不上」，提交結果不明回 unknown。網頁持久對話的一輪另有存檔點，Touka 重開時做到一半的內容合併回對話、標成被打斷。改第 2、6、7 點（本文下面的舊說法以此為準）。

> 按停止修訂（2026-12-24）：後端照舊不存被停止的那一則；按停止的那一頁等後端答應停好了，就把停下來的那一則存一次，不再跳保存提示。沒送到、沒答應的照舊提示。改第 6 點。
>
> [ADR-0364](0364-turn-checkpoints.md) 2026-12-28 修訂：按停止、做完或失敗但沒存進對話的那一則，後端先把內容定稿；一分鐘後（或 Touka 重開時）還沒有人存，就由後端接回去。網頁先存好的照網頁那份。改第 6 點。
>
> 資料庫連線修訂（2026-12-25）：對話、回饋與兩個 MCP 授權資料庫的連線關閉時，先收掉還沒讀完的查詢（`utils/async_db.py` 的 `ReleasingConnection`）。讀到一半（或寫入途中）被取消的那一輪，它的例外抓著查詢，SQLite 等查詢不見才真的關閉，這段時間那個資料庫可能什麼都存不進去。那一輪先在串流紀錄裡留約十分鐘，拿掉之後物件還互相指著，要等 Python 的記憶體回收，沒有固定上限（實際看到一次約 16 分鐘）。新的 aiosqlite 連線要用同一個類別。

- 日期：2026-09-21
- 狀態：維護者核准計畫（委託審查）；來源實作與完整Python R4完成，最終審查以本輪審查原件為準（未入版控）。
- 2026-12-23 [ADR-0372](0372-turn-limits-and-spend-cap.md) 修訂：對話在別處被改過（標題、模式）而這一輪的基底還在時，後端接在最新的存檔上再存一次，仍回被拒；系統結束（12 小時、緩衝滿、花費上限）存好才送終態。
- 範圍：Memory 任務保存、Proxy 明示 UI session 契約、Chat writer／串流／恢復。未發布、未部署。
- 計畫：[可靠性 R2](../proposals/reliability-persistence-plan.md)。既有 T1 Heartbeat 保持 ADR-0230，不重做。

## 問題與取捨

舊任務寫入例外只記錄後仍回成功；對話 EOF 與資料保存沒有獨立結果，前端直接送全樹可能覆蓋較新資料。
React updater 的 HTTP 副作用可在重播時重送，刪除與匯入也可能在保存未確認時宣告成功。
只加 FIFO 或只檢查 DB 鎖，無法判定來自舊畫面的全樹是否仍有效。

## 決定

1. Memory 的 `MissionPersistenceError` 保持固定安全文字，由既有工具橋接自然傳播；Proxy 才映射
   既有 1302／`outcome=unknown`。受管寫入完成後才更新呼叫端時間戳；任務 review、identity、鎖及
   Dispatch token／invoke 順序不變。不把一般 I/O 例外當作確定未提交，也不全面重構 Memory 讀取。
2. 純 `src/models/session_persistence.py` 定義 SaveResult、snapshot、started／terminal；沿共同
   OpenAPI merge → api.ts → types.ts alias。saved 必須含 revision／representation；failed、unknown
   不附舊 token／原輸入。snapshot 的 exists 是必要 boolean，present／absent 內容互斥。
   skipped 的原因有三種：無痕（incognito）、沒有文字（no_text；ADR-0319 PR 2 起是沒有文字也沒有工具步驟，只用了工具的一輪後端照存 text）、生成失敗（generation_failed）。
   generation_failed 只用在基底與 scope 都驗過、開始生成之後的失敗：後端沒寫這一輪的回覆（2026-11-06）。生成中工具改過這段對話（例如啟用技能）時版本已不同，畫面那次保存會被擋下並照舊提示；不能據此放寬版本比對。
   讀基底失敗、scope 不對、按停止照舊回 unknown。
3. `async_db.py` 對選定 session 路徑 strict 讀取原 row，將 14 欄原始 readset（家的兩欄除外，ADR-0301）、presence、owner、
   requester、process epoch 與 session generation 綁到不透明 revision。同一 SQLite transaction
   使用 BEGIN IMMEDIATE 完成 read／compare／write；舊 token、重啟、刪除重建或其他 writer 變更皆拒絕。
   不新增 DB migration，不將 Python FIFO 宣稱為 CAS。其他非 conditional writer 不獲得本次完整保證。
4. 正常 GET 保留形狀與 derived round_count；明示 `snapshot=true` 才提供 typed 存在／缺席。
   POST 必帶 expected revision，既存 DELETE 必帶 If-Match；strict 確認已缺席的 DELETE 仍 200。
   省略欄位保留、合法 null／空列表明確清除；auth_level:null 仍是不變更／新建 Manual。
   owner、agent、project 與安全級原授權不變；token 不是認證。讀取毀損／提交不明為 unknown。
5. 只有明示 `ui_persistence` 且已授權的 UI request 使用新 producer 契約。pipeline 前以同一
   snapshot 綁 owner＋revision，dispatcher admission 再檢查 user 節點與基底；不一致時 model0。
   admission requester 與後續 soul 執行身分分開。內部 revision／UI envelope 不送外部 provider。
   `_pump_ui_stream`／`_persist_ui_assistant_turn` 負責新契約；未明示的既有外部路徑不擴承諾。
6. buffer 在單一 event loop 以無 await 原子 transition 同時記 terminal／status 並通知 waiter；
   append／attach／finish／replace／stop 帶 stream fence。generation 與 persistence 分開：fatal
   RoundError 是 error、rhythm interruption 是 cancelled；後端不自動保存部分內容或 trim。
   完成保存 text 後才允許富樹補存；no_text 且有 steps／tools／attachments 仍需 full 保存。
   生成失敗（generation_failed）時畫面用 user 保存拿到的版本，把畫面上那一則（已出的文字、工具步驟、
   失敗標示）存一次，和 no_text 同一條路；版本對不上照舊提示（2026-11-06）。換綁靈魂那一輪版本已變，照舊提示（ADR-0276）。
   按停止也走這條路（2026-12-24）：後端答應停好了，按的那一頁就用同一個版本把畫面上已收到的文字、工具步驟與停止標示存一次；
   還沒做完的步驟標法和系統結束的一輪相同（ADR-0364、0372）：在跑的「結果不明」，等人的「沒有執行」。
   答應之前照樣顯示那一則、不收下一則（最多等 15 秒），步驟先不標、核准卡還能按。停止沒送到或沒答應時不存也不標，因為靈魂可能還在做、之後會自己存，照舊提示；
   之後按「再停一次」停成了，畫面和還沒存的草稿補標，存不存仍由人核對後決定。這一頁第一次按停止時就斷線了，中間批准過沒有、做完沒有都不知道，
   所以沒做完的一律寫「結果不明」。已經存好、換上存檔或接回去的那一則不動：先存了半截、又沒有接回去時，存檔裡的步驟照舊沒有標示。
   接回還在跑的那一輪時，先前的停止標示拿掉。
   已知限制：等後端回答停止的那一段（最多 15 秒）按了批准，這一頁看不到結果，停好後仍寫「沒有執行」。
   回覆其實剛好寫完、後端已經存好全文，或對話在這一輪中被別處改過時，版本對不上：不蓋掉存檔。存檔那一則的文字和畫面上的一樣就安靜換上存檔，不一樣照舊提示。
   別的分頁或裝置按的停止、無痕對話不變。
   網頁沒存成的（關掉了、版本對不上、別處按的停止），一分鐘後由後端補存（2026-12-28，ADR-0364）；無痕照舊不存。
   存下的失敗回覆會變成下一輪的前文：送給模型前在分流到各家之前（`dispatchers/factory.py`）拿掉
   空白的助理訊息，前後兩則 user 用空行併成一則（`content_normalize.drop_blank_assistant_turns`；
   有工具呼叫或其他區塊的不算空白）。completed＋no_text、只有工具步驟的回覆也存成空白（工具步驟不送給模型），一樣會被拿掉。2026-11-06 查各家官方文件：Anthropic 文字區塊至少 1 個字、
   連續同角色會自動合併（platform.claude.com/docs/en/api/messages）；Gemini、DeepSeek、xAI 沒寫；
   OpenAI 頁面打不開，沒查到。
   trim 保持非阻塞，以讀到的 snapshot conditional commit，不能用舊整樹蓋掉 UI 新內容。網頁版先在鎖外等畫面的收尾保存（存好時叫醒，上限 10 秒），
   心跳在跑、有回覆在跑或在等、存檔最後一則已不是這一輪時放棄（ADR-0302）。
7. 持久串流 state／resume／stop／active 同時核 requester、fresh DB 存在與原 ownership；無痕只用
   經認證的 memory owner，DB0。受控刪除退休精確舊 stream，晚到 producer 不可寫入重建的新代。
   完成 buffer TTL 600 秒、上限與 orphan 保護維持；server 重啟會失去 memory buffer，未保存草稿
   關閉頁面可能遺失，不能承諾持久恢復。
8. Chat 每 scope／session 以一個有限 writer 保存語意命令，operation 去重。state/ref 使用同一純
   transition；public ingress 不是保存證據，變更持久欄位須重新核對內容，不能借 fresh token 背書
   舊樹。pending／failed／unknown／unconfirmed 草稿不被列表、refresh return 或 resume 蓋掉。
   例外只有 `set_home` 成功（2026-11-05）：家欄位只由它改，存檔已經變了，本機草稿的這兩個欄位跟著改，
   其他內容照留。家欄位不算進版本、存檔不送也不比（ADR-0301，2026-11-06），所以版本與待恢復的版本都照用；
   設家前送出、還在路上的保存回來時保留設家的結果。回覆還在跑時設家或換家不再跳保存提示（`session-save.spec.ts`）。
   另一個例外是聊天側剪裁（ADR-0302）：版本舊被擋而存檔是剪裁造成的，以剪過的存檔為底，接上這一頁新增或改過、接得上的部分再存一次；
   剪掉的前段與分支、摘要以存檔為準（剪裁留下的分支以這一頁為準，ADR-0264 2026-12-26 修訂）。只接一次，接不上照舊提示。
   user full 保存後才送模型；React updater 不做 HTTP。純轉換拋錯回 typed failed，釋放 pending／
   producer，保留可核對草稿；無痕錯誤不永久鎖住下一回合。
9. scope 綁 proxy＋credential principal／epoch，wire／refresh／body await 後再驗；scope 失效
   best-effort abort，清除 writer、history、輸入、attachment、Debug payload 與 artifacts。
   JWT subject 只作 client 排隊錨點，不替代 server auth。selected URL session 清單載入後才消耗
   一次 state 核對；已完成 TTL stream 亦可接回，但存檔已比那一輪新（有文字版本時版本不同；沒有時存檔已有那則回覆）就不重播，否則舊版本存不回去（2026-11-05）；不 fan-out 或 poll。真 UTF-8 decoder 以同 generation
   started／terminal 判斷，DONE／EOF 不證保存，游標重播可用已授權 started 座標。
10. unknown 只提供唯讀「重新核對保存結果」，相同內容才確認 full；不同保留草稿及 conflict。
    取得有效 revision 且明確 failed 後，存檔和失敗那次存檔的底對得上（沒人寫過），使用者才可「僅重試保存」單送一次 POST，model／tools0；存檔是剪裁造成的、接得上就接在剪過的存檔上，不把剪掉的寫回去（ADR-0302）。對不上時不准重試，改給「改用存檔內容」（ADR-0313）。
    recheck／retry 不競逐，慢回應不能覆蓋較新 intent。刪除 await 合法 200 才移除；無痕零 HTTP。
    split 綁 export 前依賴內容，等待期間 drift 拒絕縮減；無痕拒絕 split 縮減、改用本機匯出。

## 驗證與限制

shared `tests/fixtures/reliability_session_stream.json` 穿過真 Python producer／buffer、真 TS decoder／
registry／writer與 owned SQLite，保留 extension、null、owner／agent及完整富樹；只 alias 不穩定的
stream_id／revision，破壞 terminal／富欄位的反例必失敗。故障、並行、scope、無痕與人工恢復另有 focused 測試。
完整Python R4為10048P／9個既有條件skip／5warnings，凍結來源／runtime零漂移。Chat1409P／243檔、typecheck／ESLint／smoke24/24按最終適用性重用，43非audit與兩audit原查詢回讀分列，詳細材料記錄在未入版控的收據檔；最終審查另存原件裁決，不宣稱嚴格獨立。
歷史R3失敗、incognito背景trim fixture修訂、Windows cleanup兩次FAIL及其後NOT_REPRODUCED全部保留。ReadFile109的EOF契約缺漏已決定性RED→GREEN後修正、整檔與完整R4通過；歷史兩FAIL原因仍UNKNOWN，原Thread938唯一來源仍NOT_PROVEN。
原中斷收據（未入版控）只識別修訂前101檔中斷材料，不包含新的EOF修復，不可用作目前來源驗收或回復入口。

9/16 的暫存原件已遺失；歷史 RED／批准副本不得重建冒充。9/21 resume baseline 保存當前 60 檔
（原件未入版控）；先前核准的計畫仍有效。
AnyIO 官方 patch 4.14.2 為本輪 audit 發現的有限依賴修正；原 FAIL 保留，不做漏洞重現。
來源驗證不是 live／發布／維護者 GUI 見證。回復只審閱精確來源 patch後普通 revert；不回復或管理真資料。

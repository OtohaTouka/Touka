# ADR-0373：廠商忙線時耐心等、等不到就停下可以「繼續」；寫到輸出上限自動接著寫

- 狀態：✅ 已實作（第二批 B2；接在 B1b〔ADR-0372〕之後）
- 日期：2026-12-23
- 決策者：維護者（總覽板第 290 項「全部照建議」核准第二批計畫第 6 版的 5c、5d）；適用範圍與做法由主代理定案
- 修訂：[ADR-0248](0248-model-layer-stage-3b.md)（重試：忙線另外算、廠商要求等多久用原值、額度用完與 `x-should-retry: false` 不重試）；[ADR-0146](0146-tool-round-budget.md)（部分恢復純文字續圈：只限真的寫到輸出上限、一次執行最多 3 次、沒人在場扣工具輪）；[ADR-0254](0254-iso-c1-small-fixes-and-execution-gaps.md)（純文字截斷先自動接著寫，接不完才提示）；[ADR-0249](0249-model-layer-stage-4a-4b.md)（等重試時 Ctrl+Enter 立刻結束等待）；[ADR-0372](0372-turn-limits-and-spend-cap.md)（多兩種停下的原因、`TurnSpend` 多記等了幾秒）
- 影響範圍：ToukaProxy `handlers/react_core.py`、`handlers/adapters/`（`base`、`retry`、四家）、`services/{turn_spend,context_room,stream_buffer_service}.py`、`models/session_persistence.py`、`routers/heartbeat.py`、`utils/{progress_events,turn_notices}.py`；ToukaChat 新 `ProviderWaitNotice.tsx`、`lib/chat/providerWait.ts`，`MessageItem`、`AgentActivityStrip`、`InterruptedTurnNotice`、`StreamRegistryProvider`、`tree_history`、`turnNotices`、`interruptedTurn`、翻譯

## 背景

- 廠商忙線時以前只重試 2 次、各等幾秒，做了半小時的一輪就這樣失敗，而且不能按「繼續」。
- 回覆寫到輸出上限就停，只提示「後面沒有寫完」，要自己打字叫它接。

## 決定

1. **只有真人在網頁上開的那一輪會久等**（`_web_turn`：`ui_authorized`、請求者是人類、不是子代理；含群聊、無痕）。倒數和停止鍵都在畫面上。自動接著寫與「停下、可以繼續」另外含心跳（`_long_turn`）。

   | 入口 | 忙線久等 | 自動接著寫 | 停下、可以「繼續」 |
   |---|---|---|---|
   | 網頁對話、群聊（真人） | 有 | 有 | 有（群聊沒有「繼續」鍵） |
   | 心跳 | 沒有（同一段對話的心跳會疊起來） | 有，扣工具輪 | 有 |
   | 子代理、派工、SNS、IDE、直接打 API、計分卡 | 沒有 | 沒有 | 沒有 |

   要看是不是人類：無痕那條路沒檢查 `ui_persistence` 是誰帶的，靈魂的憑證不能因此換到 15 分鐘等待與 4 倍輸出。真人自己帶 `ui_persistence` 打 API 視同網頁。
2. **忙線＝廠商在開始做之前就擋下、不計費**（`RoundError.busy`，只有 `retry.on_status` 標）：429；503、529 只有串流時才算（非串流的可能是上游做完、中轉站才回錯）。回 200 之後才說忙的不算，照舊最多送 3 次：每次都可能把整份輸入記進帳。
3. **等多久。** 同一步最多重試 8 次，等 2、4、8…256 秒；廠商要求更久就照它的。單次最多 5 分鐘、同一輪累計最多 15 分鐘（`TurnSpend.waited_s`，工具步驟、接續、群聊成員共用；按「繼續」重算），超過就直接停下、不先白等。提早結束的等待（Ctrl+Enter）整段照算、不退。一般失敗仍總共送 3 次、最多等 30 秒，和忙線分開數。
4. **等的時候。** 每半秒看一次有沒有人按停止、Ctrl+Enter 或花費到上限，有就結束等待，走原本的路。停止旗標立刻有效，不等這次倒數完；網頁的停止照舊直接取消。
5. **額度用完不重試。** OpenAI 的五種額度代碼與 `insufficient_quota`、Anthropic 的 `enforced_spend_limit_reached`，和 Anthropic 自己設的花費上限（回 400，只認官方文件的兩個開頭）都標成 `billing_error`、只送 1 次。所有入口都一樣。廠商回 `x-should-retry: false` 也只送 1 次。
6. **停下。** 等不到是 `turn_provider_busy`，額度用完是 `turn_provider_quota`，都在 `TURN_LIMIT_ENDS`：存檔、步驟、「繼續」照 ADR-0372。`StopFailure` hook 仍收到原本的 `rate_limit`、`overloaded`、`billing_error`。不會自己再開始。
7. **倒數**（`touka_progress{kind:"provider_wait"}`，只在網頁送，每次等待開始與結束各一則，不每秒送）。畫面只用自己這台電腦的時鐘算還有幾秒；接回串流時事件從頭重播，用 `/stream/state` 的 `server_now_ms` 換算兩邊時鐘差多少，所以不從頭數、時鐘不準也不會錯。
8. **自動接著寫。** 停止原因是 `max_tokens`、沒叫工具、最後一塊是文字時，把寫好的原樣放回去、請模型接著寫，最多 3 次。不成立的任何一項都照舊以截斷提示正常結束：
   - 收尾輪、呼叫端自己給了上限（含自訂模型設的）、只有思考或思考寫到一半、成本閘關著。
   - 放不下：只清較早的工具結果（免費），仍放不下就不接，不為了它花錢整理。
   - 次數**用過工具也不歸零**，不然「截斷 3 次、用工具、再截斷 3 次」可以一直下去。
   - 沒人在場或已降級時每次扣一個工具輪；有人在場不扣。
   - 每次送出前照樣看花費上限。
   - 送給模型的那則提示不進對話、不算使用者的話；送回前先標成一步，整理時不會把剛寫的半篇換掉。
9. **接續那次失敗不連累寫好的。** 忙線、額度、花費上限照決定 6 停下；其他失敗（400、內容太長、沒回內容…）退回前一段、正常結束、給截斷提示，那次的花費只記一次，失敗的種類寫進日誌（不含廠商原文）；退回時不再另外送誠實矯正，因為再送多半也失敗，防幻覺提示與 Stop hook 照跑。中途 Ctrl+Enter 插話之後不退回：使用者的話還沒回答。
10. **檢查看接起來的全文。** 誠實矯正、防幻覺、Stop hook 在寫完之後才跑，看的是各段接起來的文字；用過工具、矯正或插話之後照舊只看最後一段。
11. **計量用的手動工具**把 `MAX_SEND_ATTEMPTS` 設成 1 時，重試、久等、自動接續、停下全部不做：一個情境就是一次送出。

## 已知限制

- 用 Anthropic 協議連線的網頁固定送 `max_tokens: 4096`（`ToukaChat/src/lib/connections.ts`），算呼叫端自己給的上限，不接續。
- 自訂連線（不串流）的 503、529，和 200 之後才說忙的（不分連線），照舊最多送 3 次、標失敗。
- 心跳忙線不久等，等下一次排程。同一段對話的心跳可能重疊、脈衝途中有人送訊息時存檔只留一個，都是既有限制；自動接續會讓脈衝多跑最多 3 次送出。
- 一般插話（不是 Ctrl+Enter）照舊等到工具邊界，接續期間不會先看。
- 摘要、審查員（`complete_once`）照舊只送 1 次。
- 停下的提示不顯示廠商原文。群聊停下時有原因，沒有「繼續」。
- Gemini 每日額度用完的錯誤格式官方沒寫，會先等到上限才停下（登記在 [live-check-backlog](../../proxy/live-check-backlog.md)）。
- 429 只要不是認得的額度代碼就當忙線：等多久都不會過的（例如單一請求就超過每分鐘的 token 上限），也會等到上限才停下。被拒的請求不計費，隨時可以按停止。
- 接續的那條分隔線在回覆下方，不在斷掉的地方。
- 同一個分頁斷線後自動接回（沒有重新整理）時，倒數最多會晚斷線那段時間。
- 各相容廠商（DeepSeek、xAI 等）收不收「半截回覆＋一則 user」沒有實測；誠實矯正已經在送同一種形狀，被拒時照決定 9 退回。

## 驗證

- `tests/unit/test_busy_wait.py`、`tests/proxy/upstream/test_auto_continue.py`；四家既有的黃金檔一字不變。
- `ToukaChat` 的 `ProviderWaitNotice.test.tsx`、`TurnNoticeList.test.tsx`。
- 實際驗證 `ToukaChat/e2e-real/busy-and-continue.spec.ts`（倒數、重新整理、倒數中停止、等太久就停下再「繼續」、接著寫完）與 `turn-limits.spec.ts`（接 3 次仍沒寫完）。e2e 的連線不串流，503、529 的久等只用 pytest 驗。
- 廠商文件（2026-12-23）：Anthropic 的 stop reasons、errors、rate limits 三頁，OpenAI 的 error codes 與 Responses 參考。沒有打過真廠商。

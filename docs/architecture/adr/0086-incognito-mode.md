# ADR-0086: 無痕模式（Incognito，零殘留對話）

**狀態 (Status):** ✅ 已接受（2026-11-24 修訂：無痕回合不自動帶任務看板；2026-12-26 修訂：不收要存檔的文件，見文末）
**日期 (Date):** 2026-06-13
**決策者 (Deciders):** 維護者

## 上下文 (Context)

Microsoft HAX 走查的 **G17（提供全域控制）**：Touka 以持久記憶為招牌，卻缺一個「這次對話不留痕」
的選項。本 ADR 新增**無痕模式**——被標記無痕的對話**任何持久化都不發生**：不存 session、AI
**完全失憶**（既不讀既有記憶/家對話、也不寫新記憶）、不寫 payload 日誌；前端只存記憶體、不寫
localStorage、關閉即丟、視覺明顯標示。維護者決定：**完全失憶**（讀寫記憶皆關）。

**核心原則**：「零殘留」是全有全無——漏一個寫入點承諾即破。故採**雙層防禦**（前端不送＋後端不寫）。

## 決策方案 (Decision)

### 旗標傳遞（單一事實：request body → ctx）
- `adapters/schemas.py` 的 `OpenAIChatRequest`/`AnthropicRequest` 加 `incognito: bool = False`（走 body）。
- `models/context.py` 的 `PipelineContext` 加 `incognito: bool = False`。
- `routers/proxy.py`：兩對話端點在 `if identity:` 區塊（resumable_stream 設定處）加 `ctx["incognito"] = request.incognito`。
- 前端：`Session.incognito` → `StartStreamParams.incognito` → `connections.ts` body `incognito`。

### 後端四閘門（皆 ctx/incognito 早退）
| 寫入點 | 位置 | 閘門 |
|---|---|---|
| Session 落盤 | `dispatcher._pump_stream_to_buffer`（spawn 處有 context） | 傳入 `incognito`，跳過 `_persist_assistant_turn` |
| 記憶寫入 | `middleware/layers/tool.py`（memory schema 注入） | 無痕時不注入 memory_tools（AI 無從讀寫記憶） |
| 記憶讀取/家對話 | `middleware/layers/soul.py`（呼叫 `inject_home_messages` 處） | 無痕時跳過 `inject_home_messages`（保留人格、只失憶） |
| Payload 日誌 | `proxy_service.process_proxy_request`（`log_payload` 呼叫） | 無痕時跳過 `log_payload` |

### 前端雙層防禦＋UX
- **單一收口防線**：`SessionListProvider.syncSession` 頂部 `if (sess.incognito) return;`——所有持久化
  呼叫點 funnel 此處，一閘擋盡。旗標經 `StreamRegistry`（`persistDone`/user 回合先行 sync 皆跳過）、
  `ChatProvider.handleNewSession`、`useChatStream`、`connections.ts`（body 帶 incognito 觸發後端閘門）。
- UI：`LeftSidebar` 加「無痕對話」入口；`SessionItem` 無痕標籤；全域匯出（`useSessionEvents`）過濾無痕。

### 邊界
- **N/A（不適用無痕）**：SNS gateway、heartbeat 自主迴圈（無真人、無前端，本就全程持久化）。
- **可接受殘留（記錄不關）**：stream_buffer（in-memory TTL 600s，server 重啟即滅）；system_status.log
  錯誤訊息可能含片段（營運日誌不全關；payload 日誌才是內容承載者，已關）。
- **不在範圍**：停用工具副作用（bash/檔案）——無痕只管「對話/記憶」持久化，工具照常（那是使用者的行動）。

## 後果與影響 (Consequences)

- 新增 `incognito` 旗標貫穿 schema/context/proxy；四個後端閘門＋前端 syncSession 收口；
  `openapi.json`＋`api.ts` 重生（Guard #17）。端點 auth 不變（Guard #24）。
- 完全失憶：無痕對話中 AI 不引用既有記憶/家對話、不寫新記憶——可見行為變化（維護者已知）。
- 以 integration 守衛證明「無痕請求 → `log_payload` 未呼叫」＋ dispatcher 落盤閘門單元測試證明零落盤。

## Action Items
1. [x] 旗標貫穿（schema/context/proxy）＋四後端閘門＋ TDD（dispatcher 落盤、tool memory、log、零殘留 integration）。
2. [x] 前端 syncSession 收口防線＋旗標流＋connections body＋匯出過濾。
3. [x] UI：LeftSidebar 無痕入口＋SessionItem 標籤。
4. [x] 契約同步（openapi/api.ts）＋ `hax_basics` 守衛擴充＋全量驗證。

## 修訂（2026-11-24，外部審查小修第 1、10 項）

- **任務看板不自動放進提示**：`<continuity>` 在無痕時本來就只放時間（ADR-0257、0267），但 ToolLayer 照樣讀任務看板、注入 `<mission_awareness>`，兩邊不一致。改成無痕時不讀看板、不注入。無痕不停用工具（見上面「不在範圍」），AI 自己用 `mission_tools` 查看仍然可以。
- **記憶工具的無痕判斷看同一個變數**：ToolLayer 判斷無痕一律看 ctx 旗標或請求本身（`incognito`、`ui_persistence.mode`），記憶工具不再只看 ctx。所有入口本來都會把旗標帶進 ctx，行為不變，只是避免以後漏掉。
- 測試：`tests/unit/test_ext_review_fixes.py`。

## 修訂（2026-12-26，上傳的檔存進靈魂的空間）

- **無痕對話不收要存檔的文件**（PDF、Office 檔、超過 64 KB 的文字檔）：這類檔要先存在磁碟、靈魂再用工具讀。以前存在人的空間，靈魂本來就讀不到；上傳改存靈魂的空間之後（ADR-0154 同日修訂），如果照存，無痕傳的檔會永久留在靈魂那裡，之後在一般對話列得到、搜得到，和「不留痕跡：不存檔」不一致。
- 前端：選檔時說明、不夾上；在別的對話夾好再切過來的，送出時擋下。後端：沒有存檔的對話一律不進任何靈魂的空間。圖片、小文字檔與貼上的長文字直接放在訊息裡，不存檔，照舊。
- 沒有採用「照存，但提醒會留下」（違反這份 ADR 的零殘留）與「關掉對話時刪」（分頁關掉、當機時刪不到）。
- 測試：`tests/unit/test_upload_follows_the_soul.py`、`ToukaChat/src/hooks/__tests__/useChatStream.incognito.test.tsx`、`ToukaChat/e2e-real/upload-file.spec.ts`。

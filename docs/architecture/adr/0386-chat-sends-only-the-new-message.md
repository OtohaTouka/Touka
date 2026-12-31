# ADR-0386：聊天只送這一則，歷史由伺服器從存檔組

- 狀態：✅ 已實作（聊天這一半；存檔也只送有變的那一半是 [ADR-0387](0387-save-only-what-changed.md)）
- 日期：2026-12-28
- 決策者：維護者（2026-12-26 核准「靈魂不要忘記任何事」的四段計畫，照片合計 15 MB 在那一份裡同意；一段對話最多附幾張照片見決定 5）
- 相關：[ADR-0387](0387-save-only-what-changed.md)（存檔只送有變的；兩個要一起在，見「退回」）、[ADR-0231](0231-session-persistence-outcomes-and-revisions.md)（版本與 409）、[ADR-0357](0357-sent-message-records.md)（送出紀錄不看請求）、[ADR-0382](0382-full-record-of-every-reply.md)（完整紀錄看這一則附過的檔案）、[ADR-0385](0385-recall-past-talks.md)（想起的幾則接在這一則後面）
- 修訂：[ADR-0319](0319-tool-records-carried-into-next-turn.md)（決定 1、6：網頁一般對話的歷史改由後端組，`annotate_history` 多一個 `tool_records`）、[ADR-0367](0367-continue-interrupted-turn.md)（決定 1：「歷史由前端組」改成由伺服器從存檔組，其他仍由前端帶）
- 影響範圍：Proxy 新 `utils/web_history.py`；`routers/proxy.py`（`_fill_stored_history`）、`adapters/schemas.py`、`models/session_persistence.py`（`PersistedStreamAdmission.stored_history`）、`utils/tool_records.py`；ToukaChat `lib/providers/StreamRegistryProvider.tsx`、`lib/chat/uploadClassify.ts`；共用案例 `lib/chat/__tests__/webHistory.golden.json`

## 背景

網頁每說一句，都把整段對話（文字、照片、做過的步驟）從頭送三次給伺服器：說話前存一次、給模型一次、回覆完成後再存一次。給模型的那一次，伺服器剛存好同一段對話，不用再送。一個請求最多 10 MB，照片多的對話很快就到頂。

伺服器也沒有核對送來的歷史和存檔是不是同一份。

## 決定

### 1. 會存檔的對話只送這一則

一般送出、重新產生、修改重送、切到另一條分支再說、排隊的話、按「繼續」、子對話、專案、群聊、自訂模型都一樣：`messages` 只有他這一則的字，`ui_persistence` 帶 `stored_history: true`。

- 無痕照舊送整段：伺服器沒有存檔可以組。
- VS Code 擴充與直接打 API 的客戶端不變：沒帶這一欄就和以前一樣。舊分頁送整段歷史，伺服器照收。
- 帶了這一欄，`messages` 就必須剛好一則、`role` 是 `user`、內容是字串，不然 422。
- 這一則的字以送來的為準：他用 `@檔案` 時，送出的比存下的多了檔案內容。

### 2. 伺服器從同一個版本的存檔組

`_authorize_ui_persistence` 先看他能不能用這段對話、再比版本，然後才組。組之前多核對一次：這一則真的是存檔裡目前這條分支的最後一則、是他說的；不成立和版本不符回同一個 409，不呼叫模型。開始生成前的交易（`admit_ui_stream`）照舊再比一次，所以組歷史用的就是這一輪真的接上去的那份。

組完放回 `request.messages`，那時管線還沒開始。後面每一層看到的和網頁自己送整段時一樣，都不用改。

### 3. 和前端組的逐字相同

`utils/web_history.py` 照 `lib/chat/buildApiMessage.ts` 的 `buildApiHistory` 寫，字一樣，提示快取才留得住，模型看到的也不會因為換人組就變。

- 兩邊讀同一份案例檔 `webHistory.golden.json`、比同一份結果。改了哪一邊，那一邊的測試就紅。`buildApiHistory` 留著：無痕和決定 4 的補送還在用。
- 檔名太長時的截法改成兩邊都照 code point（以前前端照 UTF-16，會把一個表情符號切成一半）。
- 刻意不同的只有決定 5 的照片。另外，工具參數裡像 `1e-7` 的數字兩邊寫法不同（ADR-0319 已記的限制）；假的紀錄標記，後端換得比前端多（ADR-0324）。

### 4. 舊版伺服器

不認得 `stored_history` 的伺服器會整個請求回 422，不會把一則當成整段歷史。那時什麼都還沒開始，網頁把同一則改成送整段，再送一次；只補一次。串流開始之前的 422 只有「請求格式不對」這一種（模型公司回的 422 在串流裡），所以不會讓一輪跑兩次。

### 5. 照片太多時，較早的換成一句話

照片合計超過 15 MB（base64 之後）或超過 20 張時，從最早的開始換掉，一次換到剩 10 MB 以下、14 張以下。最新的一張一定附。他那一則的字還在，後面接一句說明：這裡原本有照片，因為後面有更新的所以不再附，要看就再要一次。存檔與畫面不變。（2026-12-29 起那句話帶著這一則的編號，靈魂可以自己再看一次：[ADR-0277](0277-chat-conversation-search.md) 的照片修訂。）

- 一次換一批，不是多一張換一張：每改一次前面的訊息，提示快取就要重算一次。換的那一刻只會發生在他又傳照片的那一輪。
- 位置每一輪從頭算、只看每張多大，不存任何狀態：同一段歷史永遠算出同一個位置。編號照存檔裡那一則算，每一輪也都一樣，不會讓提示快取失效。
- 剩 10 MB 是以前整個請求的上限：以前送得出去的對話，不會因為大小而少附。
- 那句話開頭是 `[Attached file: `，和其他系統加的附件說明一樣，審查員不會把它當成他說的話。改字時開頭不能改，有測試釘住。
- 張數寫在 `web_history.MAX_IMAGES`，剩幾張照它的七成算。要改成 14 張（和工具帶回來的圖一樣），程式只改這一個數字，會變成剩 9 張；寫到 20、14 張的文件要跟著改。

各家的上限（官方說明，2026-12-28 查）：

| 廠商 | 一次請求最多幾張 | 幾張以上變嚴 | 單張 | 整個請求 |
|---|---|---|---|---|
| Anthropic | 100（20 萬 token 視窗的型號），其他 600 | **超過 20 張**時每張的尺寸變嚴，官方建議長寬都不超過 3,000 px；平常 8,000×8,000 | base64 後 10 MB（Bedrock 5 MB） | 128 MB（Bedrock 20 MB、Google 代管 30 MB） |
| Google Gemini | 3,600 | 沒寫 | 沒寫 | 內嵌圖片時 **20 MB**，文字與系統提示一起算 |
| OpenAI | 1,500 | 沒寫成張數；每張 30,000 patches 是硬上限 | 沒寫 | 512 MB |
| xAI | 不限 | 沒寫 | 25 MiB | 沒寫 |
| DeepSeek（只有 `deepseek-flash` 看得懂圖） | 600 | **15 張起**每邊從 8,192 px 降到 4,096 px | base64 後 32 MiB | 48 MiB，base64 算在內 |

來源：Anthropic `platform.claude.com/docs/en/build-with-claude/vision`、`/docs/en/api/errors`、`/docs/en/api/overview`；Google `ai.google.dev/gemini-api/docs/image-understanding`；OpenAI `developers.openai.com/api/docs/guides/images-vision`；xAI `docs.x.ai/docs/guides/image-understanding`；DeepSeek `api-docs.deepseek.com/guides/vision/`、`/quick_start/pricing/`。

15 MB 在 Gemini 的 20 MB 以下，留約 5 MB 給文字；20 張是 Anthropic 還沒變嚴的最多張數。

## 沒選的做法

- **網頁照送整段，伺服器只核對**：核對要送整段才能做，10 MB 的上限也還在。
- **每一輪都比兩邊組的一不一樣**：要比就得再送一次整段，正好是這次要拿掉的。改用共用的案例檔。
- **照片記住從哪一張開始**：只看大小就算得出來，不用多存一個會不同步的東西。

## 後果與限制

- 一般對話的聊天請求只有這一則，每說一句少上傳一整份歷史。瀏覽器除錯面板的「送出的請求」也只剩這一則。
- 存檔（說話前、回覆完成後各一次）由 [ADR-0387](0387-save-only-what-changed.md) 改成只送有變的，對話可以長過 10 MB。所以照片合計超過 15 MB 是常見的事：照片檔加起來大約 11 MB 就到，較早的照決定 5 換成一句話。
- 照片很小、超過 20 張的對話，靈魂看得到的會比以前少。（2026-12-29 起，他在的時候它可以一張一張拿回來看，[ADR-0277](0277-chat-conversation-search.md)；沒有記憶工具的模型與群聊仍要請他再傳一次。）
- DeepSeek 15 張起每張的尺寸變嚴：附 15～20 張、又有邊長超過 4,096 px 的照片時，那一輪可能被退回。
- 工具帶回來的圖另有自己的上限（14 張、12 MB），兩邊加起來可能超過某一家；廠商拒絕時照舊拿掉工具的圖再送一次。（2026-12-29 起張數合計盡量不超過 20，至少留一張的位置給工具；大小仍各算各的。）
- 照片接近 15 MB 又有很長的文字時，可能超過 Gemini 的 20 MB，那一輪會出錯。
- 無痕照舊送整段：照片多一樣會到 10 MB，也不換掉較早的照片。
- 補註（2026-12-31，[ADR-0397](0397-tell-souls-what-changed.md)）：小提示 `environment_changed` 只由後端組進歷史；無痕不會有它。

## 退回

沒有搬資料，直接退這個 PR 就好。退回之後還開著的分頁會拿到 422、自動改送整段，不用重新整理。存檔那一半（[ADR-0387](0387-save-only-what-changed.md)）要先退、或兩個一起退：只退這一半的話，存得進去的大對話會送不出去。退回更早的版本之前要先切分，也寫在那一份。

## 驗證

- 共用案例檔 `webHistory.golden.json` 由 `tests/unit/test_web_history.py` 與 `lib/chat/__tests__/webHistory.test.ts` 各讀一次。
- `tests/integration/test_stored_history.py`：真的端點與管線，同一則用兩種送法，比模型收到的一不一樣（附過照片、用過工具的對話）；422、409、群聊、原生端點、`@檔案`。
- `e2e-real/long-history.spec.ts`：真的瀏覽器。再說一句、重新產生、修改重送、切回另一條分支再說，每次只送這一則，模型看得到那條分支的每一則、照片、做過的步驟和插話；24 張照片的對話；無痕。

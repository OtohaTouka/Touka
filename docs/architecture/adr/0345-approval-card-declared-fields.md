# ADR-0345：審批卡只逐一列出工具宣告的欄位

- 狀態：✅ 已實作（approval-args；修訂 ADR-0137 補記第 3 點、ADR-0246 決定 3〔A7〕與 U2c-7 `human_approved` 的來源、ADR-0275 §11、ADR-0341 的審批卡預覽與已知限制；補註 ADR-0266 影響範圍；五份均已回指）
- 日期：2026-12-04
- 決策者：維護者（12/04 22:05 對彩排前的工作回「1、2、4 都做」，這是第 1 件；來源是 git 4a 第 3 輪對抗式審查 M1）。一頁計畫第 3.1 版經 DEV-A 三輪
- 相關：[ADR-0137](0137-adversarial-review-subsystem.md)（command 完整上卡）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（截斷時人按的核准不帶 IDE 標記）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md)（未隔離卡的完整性）、[ADR-0341](0341-git-visible-and-usable.md)（`paths`／`message` 的位置）、[ADR-0266](0266-claude-tool-schema-root-combinators.md)（根層組合子的欄位）、[ADR-0331](0331-complexity-ratchet.md)（`execute_to_queue` 的複雜度基準不變）
- 影響範圍：`ToukaProxy/src/services/approval_flow.py`（`CardArguments`、`card_arguments`、`CARD_OTHER_FIELDS_KEY`、`CARD_CONTENT_FIELDS`、`NATIVE_CARD_RESERVED`、`MCP_CARD_RESERVED`；`APPROVAL_FULL_PREVIEW_ARGS` 多兩項；`approval_preview_truncated` 改成包裝、拿掉 `approval_args_preview`；`await_human_approval` 多 `card_fields`、`card_reserved`、`on_card_truncated`；拿掉 `_unisolated_card_complete`）、`services/tool_executor.py`（`_LEGACY_CARD_FIELDS`、`_card_fields`、`_card_reserved`；清單在 `execute_to_queue` 讀一次再交給 `_offer_denial`；`_ApprovalCall.card_fields`、`card_reserved`）、`models/advertised_tools.py`（`native_fields`、`mcp_fields`、`fields_of`）、新 `utils/schema_fields.py`（`ROOT_COMBINATORS`、`branch_property_variants`、`declared_fields`）、`adapters/tool_schema.py`（改用共用函式，行為不變）；測試 `tests/unit/test_approval_card_fields_security.py`（新）、`ToukaChat/e2e-real/approval-card-fields.spec.ts`（新）、`e2e-real/lib/constants.ts`（`E2E_CALL_PADDED_WRITE`）；前端程式不動

## 背景

靈魂要做需要人核准的事時，聊天畫面跳一張審批卡，逐一列出參數。卡片照模型原樣送來的參數列，所以模型可以多塞這幾種欄位，再在裡面塞滿換行，把真正要做的參數（指令、分支、依賴清單）擠到要捲動才看得到的地方：

- 執行前會被系統蓋掉的鍵（`_ctx`、`session_id`、`identity`；MCP 是 `agent_id`）；
- 名稱是數字的鍵：前端用 `Object.entries` 畫，數字鍵一定排最前；
- 工具沒宣告、但舊工具用 `**kwargs` 照收的鍵。

選填欄位本身塞換行也一樣。另外，卡片顯示與「有沒有截斷」各算各的：卡上被截了，伺服器端仍可能當成完整（MCP 的 `human_approved`、未隔離卡能不能核准）。

## 決定

只改「卡片怎麼畫」。執行時拿到的參數、合約驗證的位置、hook 的 `tool_input`、Auto 審查員的輸入都不變。

1. **欄位清單從哪來**（依序找到就用）：
   - 這一輪送給模型的定義：`AdvertisedTools.from_schemas` 多記每個工具的欄位名稱與順序（原生工具以名稱為鍵，MCP 以（伺服器, 裸工具名）為鍵）。新欄位不參與相等比較，型別寫成執行時就有的 `MappingProxyType`（`PipelineContext` 建 schema 時要解析得到）。MCP 的欄位合併根層 `oneOf`／`anyOf`／`allOf` 各分支的 `properties`：根層的照順序在前，只出現在分支的補在後面（`utils/schema_fields.declared_fields`；收集分支欄位那段和 `_anthropic_input_schema` 共用，送給 Claude 的 schema 不變）。
   - 舊名：內建工具的名稱只要在 `LEGACY_SHIM_SCHEMAS` 裡，一律用舊工具自己的欄位（靜態 SSOT），清單裡就算有同名的定義也不用。`LEGACY_ADVERTISED_SUCCESSORS` 的名稱和 shim 的名稱有測試釘住一致。
   - 都拿不到、或拿到的是空的：走第 4 點的保守規則。模型迴圈沒有清單時本來就一律擋下，所以實際只有 `/debug/execute` 與 `git_write` 自己的檢查會走到。
   - 執行器只讀一次 `ctx["advertised_tools"]`（C3 規則照舊）：從只在開關打開時才跑的 `_offer_denial` 移到 `execute_to_queue`，交給 `_offer_denial` 核對，也查審批卡的欄位；往下只傳查好的欄位清單。
2. **順序**：`paths` 最前；一般欄位照定義的順序；內容欄位（`command`、`code`，以及 `APPROVAL_FULL_PREVIEW_ARGS` 列的）；`message`；最後才是「其他欄位」那一列。內容欄位最長 8 KB、保留換行，所以排在一般欄位後面，擠不掉依賴清單、部署開關這類短欄位。
3. **「其他欄位」那一列**：鍵是固定、不是數字的 `(other fields)`（`CARD_OTHER_FIELDS_KEY`）。收進來的有：系統會蓋掉的鍵（原生與外掛是 `EXECUTION_CONTEXT_KWARG_NAMES` 加 `identity`，MCP 是 `agent_id`）、ASCII 數字名稱的鍵（不論長度與前導零，宣告過的也收）、有清單時沒宣告的鍵、剛好叫 `(other fields)` 的鍵。每一項各自寫成 `"鍵": 值` 的 JSON，**依長度由短到長**接成一串，換行轉 `⏎`，截到 200 字（未隔離卡 64 KiB）。沒宣告、但執行時真的會用到的短參數（舊別名）因此排在前面。
4. **保守規則**（拿不到清單時）：其他欄位照原順序列，系統鍵、數字鍵與 `(other fields)` 一律收起來；鍵數不設限；任何工具的 `command` 照舊保留到 8 KB。
5. **換行**：內容欄位（`command` 與 `APPROVAL_FULL_PREVIEW_ARGS` 列的；這次加上 `evolution_implement_and_verify` 與舊名 `write_mcp_implementation` 的 `code`）保留換行，其他任何值的換行都轉成 `⏎`，一般卡與未隔離卡都一樣。用既有的 `utils/model_text.single_line`。截斷看的是轉換後的字串。
6. **預覽與「有沒有截斷」一次算出**（`card_arguments` 回 `CardArguments`）：`await_human_approval` 用同一次的結果畫卡、判斷未隔離卡完不完整，並用回呼 `on_card_truncated` 把預設上限下有沒有截斷交給執行器。「其他欄位」那一列被截也算截斷：人按的核准時 MCP 不帶 `human_approved`（ADR-0246 說的「IDE 標記」就是這個，`card_complete` 只有 MCP 那支在用）；未隔離卡不能核准（ADR-0275 §11）。執行器自己不再另算。沒有收到回呼（例如測試把整個審批換掉）時當成截斷。
7. **記錄被收起的系統鍵**：`logger.warning` 只記鍵名、不記值；鍵名轉成單行、每個限 40 字、最多 10 個。

## 和計畫不同的地方

- 計畫寫在 ADR-0272 補〔修訂〕；未隔離卡的完整性實際寫在 ADR-0275 §11，改在那裡回指。ADR-0137 補記第 3 點與 ADR-0246 決定 3、U2c-7 也回指。
- 換行用既有的 `single_line`（SSOT）：除了計畫列的八種換行，`\x1c`～`\x1e` 也轉成 `⏎`，其他控制字元轉成空白（只影響卡片顯示）。
- `tests/lint/test_zone_path_guard.py` 釘的 `AdvertisedTools.__post_init__` 寫入次數不用改：新欄位不在 `__post_init__` 裡設。
- 多兩個測試，讓改壞驗證第 17、23 項有測試會紅：清單裡有同名但欄位不同的舊名定義；MCP 多塞幾個各自很短、收起來才超過 200 字的沒宣告鍵。
- 拿掉 `approval_args_preview`：正式程式改用 `card_arguments`，留著只剩測試在用（死碼守衛會擋），既有測試改呼叫 `card_arguments(...).preview`。`approval_preview_truncated` 留給 `git_write` 自己的檢查。
- 既有測試照新行為更新兩處：`test_git_write_security.py` 的多塞鍵改成收進「其他欄位」；`test_unisolated_card_completeness_security.py` 的「隔離卡截斷照樣能核准」把 `code` 加長到超過 8 KB（`code` 現在是演化工具的內容欄位）。

## 已知限制

- 宣告欄位本身的內容照樣顯示：選填欄位最多 200 字、換行轉 `⏎`；`command` 這類內容欄位最多 8 KB。
- 未隔離卡每個值最多 64 KiB，不換行的長字串仍會折成很多行。根本解法是前端每個值限高，列為之後的畫面工作。
- Auto 審查員與 hook 拿到的仍是模型原樣送來的參數。
- 保守規則下鍵數不設限。
- 很多個很小的鍵（例如 100 個 `"0":""`）仍能把沒宣告、但執行時會用到的舊別名（`memory_tools` 的 `importance_min`、`mission_tools` 的 `artifact_ref`）推出「其他欄位」那一列的 200 字；正式欄位都會逐一列出。
- MCP 開放 schema（沒宣告任何欄位）的參數都在「其他欄位」那一列裡。
- Unicode 雙向控制字元與堆疊組合符號沒處理。

## 驗證

- `tests/unit/test_approval_card_fields_security.py`（純函式、欄位來源、執行器的終端／合約工具／外掛／舊名／MCP 卡、log）；相關既有測試全綠。
- 改壞驗證 23 項，每項都有對應測試變紅（結果記在任務紀錄）。
- 實際驗證 `ToukaChat/e2e-real/approval-card-fields.spec.ts`（ADR-0295 決定 14、17）：假模型叫 `write` 時多塞數字鍵與 `_ctx`，卡上照 `write` 的定義列、其他收成最後一列，重新整理後照樣，按拒絕收掉。

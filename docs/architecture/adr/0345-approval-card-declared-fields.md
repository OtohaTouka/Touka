# ADR-0345：審批卡只逐一列出工具宣告的欄位

- 狀態：✅ 已實作（approval-args；修訂 ADR-0137 補記第 3 點、ADR-0246 決定 3〔A7〕與 U2c-7 `human_approved` 的來源、ADR-0275 §11、ADR-0341 的審批卡預覽與已知限制；補註 ADR-0266 影響範圍；五份均已回指；決定 5 與「假註解」「雙向控制字元」兩條已知限制 2026-12-05 由 ADR-0346 修訂）
- 日期：2026-12-04
- 決策者：維護者（12/04 22:05 對彩排前的工作回「1、2、4 都做」，這是第 1 件；來源是 git 4a 第 3 輪對抗式審查 M1）。一頁計畫第 3.1 版經 DEV-A 三輪
- 相關：[ADR-0137](0137-adversarial-review-subsystem.md)（command 完整上卡）、[ADR-0246](0246-model-layer-stage-2b-2c.md)（截斷時人按的核准不帶 IDE 標記）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md)（未隔離卡的完整性）、[ADR-0341](0341-git-visible-and-usable.md)（`paths`／`message` 的位置）、[ADR-0266](0266-claude-tool-schema-root-combinators.md)（根層組合子的欄位）、[ADR-0331](0331-complexity-ratchet.md)（`execute_to_queue` 的複雜度基準不變）
- 影響範圍：`ToukaProxy/src/services/approval_flow.py`（`CardArguments`、`card_arguments`、`CARD_OTHER_FIELDS_KEY`、`NATIVE_CARD_RESERVED`、`MCP_CARD_RESERVED`、`APPROVAL_LONG_PREVIEW_ARGS`；`APPROVAL_FULL_PREVIEW_ARGS` 多兩項；`approval_preview_truncated` 改成包裝、拿掉 `approval_args_preview`；`await_human_approval` 多 `card_fields`、`card_reserved`、`on_card_truncated`；拿掉 `_unisolated_card_complete`）、`services/tool_executor.py`（`_LEGACY_CARD_FIELDS`、`_card_fields`、`_card_reserved`；清單在 `execute_to_queue` 讀一次再交給 `_offer_denial`；`_ApprovalCall.card_fields`、`card_reserved`）、`models/advertised_tools.py`（`native_fields`、`mcp_fields`、`fields_of`）、新 `utils/schema_fields.py`（`ROOT_COMBINATORS`、`branch_property_variants`、`declared_fields`）、`adapters/tool_schema.py`（改用共用函式，行為不變）、`utils/model_text.py`（`visible_line_breaks`）；測試 `tests/unit/test_approval_card_fields_security.py`（新）、`ToukaChat/e2e-real/approval-card-fields.spec.ts`（新）、`e2e-real/lib/constants.ts`（`E2E_CALL_PADDED_WRITE`）；前端程式不動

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
   - 都拿不到、或拿到的是空的：走第 4 點的保守規則。會走到的有：`/debug/execute`、`git_write` 自己的檢查、互審驗證指令的卡（`CommandApprover`，參數只有系統組的 `command`），以及這一輪定義裡沒有宣告任何欄位的工具（MCP 開放 schema、根是 `$ref` 的 schema、不收參數的原生工具）。模型迴圈沒有清單時本來就一律擋下。
   - 執行器只讀一次 `ctx["advertised_tools"]`（C3 規則照舊）：從只在開關打開時才跑的 `_offer_denial` 移到 `execute_to_queue`，交給 `_offer_denial` 核對，也查審批卡的欄位；往下只傳查好的欄位清單。
2. **順序**：`paths` 最前；一般欄位照定義的順序；長清單；內容欄位；`message`；最後才是「其他欄位」那一列。內容欄位只有一個定義（`_content_field`）：任何工具的 `command`，以及 `APPROVAL_FULL_PREVIEW_ARGS` 列的（git_write 的 `paths`、`message`，演化工具與舊名 `write_mcp_implementation` 的 `code`）。內容欄位最長 8 KB、保留多行，所以排在後面，擠不掉部署開關這類短欄位。長清單（`APPROVAL_LONG_PREVIEW_ARGS`：演化工具與 `write_mcp_implementation` 的 `dependencies`）也到 8 KB、換行照轉：清單本身截在 200 字就藏得住東西（例如前面放 25 個無害套件，`--extra-index-url` 放在後面）。它自己有一層：排在一般欄位之後（長清單擠不掉定義在它後面的 `submit_for_deploy`），內容欄位之前（程式碼擠不掉清單）。
3. **「其他欄位」那一列**：鍵是固定、不是數字的 `(other fields)`（`CARD_OTHER_FIELDS_KEY`）。收進來的有：系統會蓋掉的鍵（原生與外掛是 `EXECUTION_CONTEXT_KWARG_NAMES` 加 `identity`，MCP 是 `agent_id`）、ASCII 數字名稱的鍵（不論長度與前導零，宣告過的也收）、有清單時沒宣告的鍵、剛好叫 `(other fields)` 的鍵。每一項各自寫成 `"鍵": 值` 的 JSON，**依長度由短到長**接成一串，換行轉 `⏎`，截到 200 字（未隔離卡 64 KiB）。沒宣告、但執行時真的會用到的短參數（舊別名）因此排在前面。
4. **保守規則**（拿不到清單時）：其他欄位照原順序列，系統鍵、數字鍵與 `(other fields)` 一律收起來；鍵數不設限；任何工具的 `command` 照舊保留到 8 KB。
5. **換行**：內容欄位保留多行，但只有單獨的 LF 照原樣：CRLF、單獨的 CR、VT、FF、檔案／群組／記錄分隔字元、NEL、U+2028、U+2029 都換成 `⏎` 加 LF（`utils/model_text.visible_line_breaks`）。瀏覽器的 `pre-wrap` 不在 LF 以外的字元斷行；Python 把 LF、CRLF、單獨的 CR 當換行，JavaScript 把 LF、CR、U+2028、U+2029 當換行；其他字元（VT、FF、NEL、分隔字元）轉成記號是保守做法。不轉的話，卡上看起來被註解掉的一行（`#`、單獨的 CR、`os.system(...)`）在 Python 其實會執行，未隔離卡還會被判成「完整」。CRLF 也標出來：bash 這類執行端會把 CR 留在那一行的結尾。這一條保證的是「畫面上的斷行不比 Python 這類把更多字元當換行的執行端少」；反過來的情況（畫面上斷了行、bash 卻不當成分隔）沒有處理，見已知限制。其他任何值的換行都轉成 `⏎`（`single_line`），一般卡與未隔離卡都一樣。截斷看的是轉換後的字串。（2026-12-05 由 ADR-0346 修訂：只有 LF 換行，CRLF 的 CR 畫成記號，其他換行字整個呼叫不跳卡；看不見的字畫成 `⟨U+XXXX⟩`；`visible_line_breaks` 已拿掉。）
6. **預覽與「有沒有截斷」一次算出**（`card_arguments` 回 `CardArguments`）：`await_human_approval` 用同一次的結果畫卡、判斷未隔離卡完不完整，並用回呼 `on_card_truncated` 把預設上限下有沒有截斷交給執行器。「其他欄位」那一列被截也算截斷：人按的核准時 MCP 不帶 `human_approved`（ADR-0246 說的「IDE 標記」就是這個，`card_complete` 只有 MCP 那支在用）；未隔離卡不能核准（ADR-0275 §11）。執行器自己不再另算。沒有收到回呼（例如測試把整個審批換掉）時當成截斷。
7. **記錄被收起的系統鍵**：`logger.warning` 只記鍵名、不記值；鍵名轉成單行、每個限 40 字、最多 10 個。

## 和計畫不同的地方

- 計畫寫在 ADR-0272 補〔修訂〕；未隔離卡的完整性實際寫在 ADR-0275 §11，改在那裡回指。ADR-0137 補記第 3 點與 ADR-0246 決定 3、U2c-7 也回指。
- 換行用既有的 `single_line`（SSOT）：除了計畫列的八種換行，`\x1c`～`\x1e` 也轉成 `⏎`，其他控制字元轉成空白（只影響卡片顯示）。
- `tests/lint/test_zone_path_guard.py` 釘的 `AdvertisedTools.__post_init__` 寫入次數不用改：新欄位不在 `__post_init__` 裡設。
- 多兩個測試，讓改壞驗證第 17、23 項有測試會紅：清單裡有同名但欄位不同的舊名定義；MCP 多塞幾個各自很短、收起來才超過 200 字的沒宣告鍵。
- 拿掉 `approval_args_preview`：正式程式改用 `card_arguments`，留著只剩測試在用（死碼守衛會擋），既有測試改呼叫 `card_arguments(...).preview`。`approval_preview_truncated` 留給 `git_write` 自己的檢查。
- 最後審查（DEV-B，一般與對抗式各一位）之後補的：內容欄位的換行改用 `visible_line_breaks`（對抗式 HIGH：單獨的 CR）；依賴清單到 8 KB（對抗式 MEDIUM）；計畫寫的「`code` 一律算內容欄位」改成只算名單上的工具，內容欄位只剩一個定義（一般 LOW）；`AdvertisedTools` 加 `__copy__`／`__deepcopy__` 回傳自己（`MappingProxyType` 不能 deepcopy，連帶整個 `PipelineContext` 會丟例外；對抗式 LOW）；log 的單行與上限改成直接測（一般 LOW）；保守規則會走到哪些地方照實寫（兩位都提的 MEDIUM）。
- 第 2 輪最後審查之後補的：長清單有自己一層，排在一般欄位之後、內容欄位之前（對抗式 MEDIUM：照真的演化工具定義，依賴清單排在 `submit_for_deploy` 前面，清單一長就把部署開關擠下去）；內容欄位的 CRLF 也標 `⏎`（對抗式）；決定 5 與 SECURITY.md 不再寫「任何執行端」，改寫 Python 認得哪些換行、bash 的反例寫進已知限制（對抗式 HIGH，修補前就有）；log 測試加一個 40 字以內就有換行的名稱（一般 LOW）；`__deepcopy__` 的參數改名 `_memo`（死碼守衛）。第 3 輪複審兩位都有附註通過，附註只改文字：JavaScript 認得的換行照實寫（LF、CR、U+2028、U+2029）、改壞第 30 項照實際改法寫、`tests/README.md` 補排序。
- 計畫列的兩個經執行器的測試（演化工具的卡、git_write 多塞鍵時卡片和它自己的檢查）改成純函式測試：演化工具在測試沙盒裡會牽動隔離與預覽，git_write 自己的檢查只拿驗證過的參數（`test_git_write_own_check_only_sees_public_fields`）；git_write 的成功路徑既有測試也間接守著（改成拿全部參數檢查的話，`identity`、`_ctx` 會被收起並截斷，那些測試會紅）。
- 既有測試照新行為更新兩處：`test_git_write_security.py` 的多塞鍵改成收進「其他欄位」；`test_unisolated_card_completeness_security.py` 的「隔離卡截斷照樣能核准」把 `code` 加長到超過 8 KB（`code` 現在是演化工具的內容欄位）。

## 已知限制

- 宣告欄位本身的內容照樣顯示：選填欄位最多 200 字、換行轉 `⏎`；`command` 這類內容欄位最多 8 KB。
- 未隔離卡每個值最多 64 KiB，不換行的長字串仍會折成很多行。根本解法是前端每個值限高，列為之後的畫面工作。
- Auto 審查員與 hook 拿到的仍是模型原樣送來的參數。
- 保守規則下鍵數不設限：沒宣告任何欄位的工具（例如 MCP 開放 schema），模型能在真正的參數前面塞任意多列（每列不超過 200 字，不算截斷）。
- 只宣告部分欄位、但照收其他參數的 MCP：沒宣告的參數只在「其他欄位」那一列，超過 200 字就看不到（卡片算截斷，ToukaUI 不帶人核准標記，但其他 MCP 伺服器照樣執行）。
- 很多個很小的鍵（例如 100 個 `"0":""`）仍能把沒宣告、但執行時會用到的舊別名（`memory_tools` 的 `importance_min`、`mission_tools` 的 `artifact_ref`）推出「其他欄位」那一列的 200 字；正式欄位都會逐一列出。舊別名還會蓋掉卡上列出的宣告值（例如卡上 `importance` 是 null，實際用的是收起列裡 `importance_min` 的值）。
- 卡上看不出值的型別（既有）：字串 `"false"` 和布林 `false` 顯示一樣（`execute_command` 的 `background: "false"` 在 Python 是真值）；大於 2^53 的整數到前端會失真。之後的畫面工作。
- Unicode 雙向控制字元與堆疊組合符號沒處理；內容欄位裡的退格這類控制字元照原樣送到畫面。（2026-12-05 由 ADR-0346 修訂：雙向控制字元、右到左的字與控制字元都畫成記號；堆疊組合符號仍未處理。）
- bash 指令的「假註解」（修補前就有，第 2 輪對抗式審查 HIGH）：bash 只把空白、tab、換行當分隔，`#` 要在字的開頭才是註解。FF、VT 或零寬空白（U+200B）貼在 `#` 前面時，`#` 不是註解，後面的指令照樣執行（審查員在 Git Bash 實測 `echo ok`、FF、`# note; echo EXECUTED` 會印出 `EXECUTED`）。修補後 FF、VT 在卡上是 `⏎` 加換行，下一行看起來像獨立的一行註解；修補前 FF 看不見，看起來像行尾註解，一樣會騙人，所以不是回歸。零寬空白這次沒碰，照樣看不見。單獨的 CR 在 Linux bash 是否一樣還沒在 Linux 實測。根本解法是照執行端（shell）畫卡，並把看不見的字元標出來，列為之後的工作。（2026-12-05 由 ADR-0346 處理：看不見的字畫成記號；會被執行的欄位裡 `#` 的前一字與行尾續行只信任看得見的字，否則和各執行端看法不一的換行字一樣不跳卡；剩下的限制見 ADR-0346。）

## 驗證

- `tests/unit/test_approval_card_fields_security.py`（純函式、欄位來源、執行器的終端／合約工具／外掛／舊名／MCP 卡、log）；相關既有測試全綠。
- 改壞驗證 30 項（計畫的 23 項；第 1 輪最後審查後補 4 項：內容欄位留著單獨的 CR、依賴清單截在 200 字、拿掉 `__deepcopy__`、log 不轉單行；第 2 輪補 3 項：長清單照一般欄位排、CRLF 收成不標的 LF、log 名稱不轉單行），每項都有對應測試變紅（結果記在任務紀錄）；實際驗證另做一項（「其他欄位」排第一列 → e2e 紅）。
- 實際驗證 `ToukaChat/e2e-real/approval-card-fields.spec.ts`（ADR-0295 決定 14、17）：假模型叫 `write` 時多塞數字鍵與 `_ctx`，卡上照 `write` 的定義列、其他收成最後一列，重新整理後照樣，按拒絕收掉。

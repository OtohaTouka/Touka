# ADR-0228：原生工具公開輸入合約與執行 grant

- 日期：2026-09-15
- 狀態：維護者核准計畫；R2／R3 經審查接受；P1–P6來源計畫完成；**最終審查已接受**（審查原件未入版控）；2026-12-05 修訂：舊名 `write_mcp_implementation` 照後繼工具的共同欄位驗證（見文末「修訂」）
- 2026-12-08 由 [ADR-0350](0350-memory-retire-auto-allowed.md) 修訂：`memory_tools` 的 `forget`、`manage_dups` 改成 safe（Auto 直接執行、Manual 仍要人按），Guard #32 改成只擋 read_only。
- 2027-01-01 由 [ADR-0401](0401-souls-own-notes-store.md) 修訂：`memory_tools` 的 `query` 拿掉 `tags`、`emotions`、`is_recent`、`include_history`（找的時候本來就看標籤與感情、整條一起回來）；工具說明只列六個動作，沒列的照樣驗證、照樣能用。
- 影響：ToukaMemory／ToukaProxy native tools、Guard #45、PR source checks
- 前置：[ADR-0119](0119-unified-tool-interface-redesign.md)、[完整計畫](../proposals/native-tool-contract-completeness-plan.md)

## 問題

既有實作的 8 組／12 個非 alias 欄位與 manage_dups action 未完整廣告；部分條件描述不符實作。
手寫 schema、kwargs 讀取及 provider 轉換分離，新增選填或 nested 欄位可能無聲消失。
另在三 provider 共用的 ToolExecutor 發現原生執行只評估 PaC，未驗 RoleGrants；模型猜名稱可繞過廣告面。

## 決策

1. Memory 公開輸入 SSOT 留在 `memory_server/tools/contracts.py`；Proxy 其他六工具在 `src/tools/contracts.py`。
   使用既有 Pydantic，不引入框架或 lock 依賴。七工具共用模型生成 schema 及 public 入口驗證。
   typed 範圍：memory_tools、mission_tools、evolution_implement_and_verify、create_skill、ide_open_diff、edit_soul、dispatch_subagent_group。
2. Memory integration `**kwargs` 橋接維持；domain fields／legacy inputs／internal fields／trusted runtime 分類分離。
   runtime 欄位 SSOT 仍是 `EXECUTION_CONTEXT_KWARG_NAMES`。模型 reserved 值在 project fallback 前移除，trusted context 蓋過模型。
   不套用外部 MCP、GDPR export_facts 或任意 internal 入口。research 三欄位與 handler/schema 不改。
3. 公開輸入拒絕未知欄、錯型別、非法 canonical 日期、必要 action 缺參；這是明示行為變更。
   ValidationError 只回既有 build_tool_error 的安全 field/reason，不含原 input、secret、未知 key 或 traceback。
   Mission 單複數 artifact 欄位各自保真，公開 plural 與 legacy singular 都沿原 Task 路徑 validator。
4. memory emotions 是自由 `list[str]`，不加情緒 enum。date_start/end 沿日期界線；is_recent 最近七天，
   與 start 同給取較晚值；end 含當日末。「最近」query 只切檢索策略，不等於七天。
   query 顯示 exact `id`／semantic `fact_id` 的 canonical factual ID，forget使用同ID與既有identity predicate。
5. manage_dups 外 action 不動，內操作用 `operation=scan|resolve`，resolve 必填 target_id。
   保守以外 action 全體 dangerous 分類，沿既有 ReadOnly／Manual／SafeAuto／FullYOLO，無新 ABAC。
6. quota 原樣傳到既有 verifier **只 clamp 一次**：只能縮小 SSOT 上限，bool／無效值 fallback；
   0.5 沿既有 int 轉換為 0。不涵蓋 venv/install/deploy。author 只metadata，空值沿agentID。
   ide diff session由系統注入；soul 0-based/min50/protected delete語意不改；group最多8，同時4。
7. R2 原生執行閘依實際 builtin 優先、其次 Memory 分支，使用 verified identity 的 RoleGrants native name grant；
   在 PaC/HITL 前拒絕無權限名稱。別名各自核對自身 grant，沒有 role/grant 不放行，schema 可見不等於授權。
   此通用安全變更包含 research 既有角色授權執法；不改 research 參數／handler、MCP/plugin授權模型或private角色設定。

8. R3 修正既有Memory bootstrap忽略顯式env來源：非空TOUKA_ENV_FILE只載入該Path，缺席也不fallback；未指定/空字串保留既有搜尋。
   原Q48 audit/source-origin/缺Proxy負例保持；4F/3P→105P focused。舊full父程序dotenv I/O NOT_PROVEN，不能假稱沒有host探測；新驗證使用owned明示來源。

## 守衛與證據分工

Guard #45 `scripts/guard_native_tool_contracts.py` 純 AST讀來源，不 import Memory（父 package可能 bootstrap）。
`native_tool_contract_baseline.json` 僅記既有工具分類、handler/import binding及有限consumer形狀，**不複製公開 schema**。
目前有限 29 modules／149 函式（含私有helper）可能因合法重構紅；須審查更新該 metadata，不能盲目重新拍照消紅。
只接受單一 literal registry；module-level update／subscript與無法分類動態形狀拒絕。
有限手動action selectors與Memory dispatch/action/risk對齊；不聲稱可推導任意動態Python。

runtime pytest 在 conftest sandbox 讀真 registry、重複名稱優先handler、ToolLayer 最終 schema、OpenAI/Anthropic/Gemini converter。
local refs先展開再投影；核nested properties、items型別與required，不要求Gemini不支援的combinators。
每個 public field path 必有非預設值 case 到實際adapter/backend觀察；新增optional/nested但無案例會FAIL。
query→forget與Mission保存回讀使用真sandbox儲存；危險工具的smoke維持WIRED_ONLY。
full-source變異fixture覆蓋newtool／kwargs／action／nested／dynamic／binding／legacy回流；provider掉欄與backend丟值亦必紅。

PR source workflow 最小 contents:read、immutable actions pin、固定uv0.12.1＋Python3.12、locked workspace CPUindex；
沒有 secrets、pull_request_target、token寫權或新套件。CI來源驗證不等於 hosted 執行；required checks是否啟用 NOT_VERIFIED。
依賴audit仍由既有全guard流程；此次可引用本輪相同inputs的既有稽核結果（REUSED_NOT_FRESH），不宣稱新來源已遠端發行。

## 風險、相容與回復

風險 HIGH：新揭露記憶寫入／任務證據與身份授權執行面。既有使用者無需legacy產品相容，不代表可無聲破壞既有internal橋接。
來源回復以本候選精確path patch／正常revert進行；沒有live切換、沒有data回復或清理步驟。
本機自動測試只sandbox/mock；此ADR不授權Git、release、image、live或真data操作。
完成需來源精確manifest、完整pytest／standalone smoke／Ruff／SSOT／全部45guard覆蓋與docs接受。
本候選full R3為9604P／11skip／5warnings；兩個HB條件skip另synthetic原模組11P補驗。44候選／2422inputs無漂移；fresh非audit43/43、smoke24/24。
文件結果closure以doc-only差異＋MkDocs補驗，既有測試結果對最終文件快照標REUSED_NOT_FRESH；不稱全測後又改產品。
不保證模型會理解每個描述，也不以歷史 P11／IDE PASS 套用本候選。

## 修訂（2026-12-05，mcp-shim-contract）

- **問題**：舊名 `write_mcp_implementation`（演化寫程式、裝依賴的舊名，後繼是 `evolution_implement_and_verify`）不在 typed 範圍，執行器只核對廣告 schema 的必要參數，而舊名不在廣告清單，等於完全沒檢查。它用 `"\n".join(dependencies)` 寫 `requirements.txt`：依賴是字串時變成每字一行、dict 只留鍵，審批卡與同意帳本看到的卻是原值（PR #232 DEV-B 對抗式審查 M2）。
- **決策**：
  - 共同欄位抽成 `EvolutionImplementInput`（`skill_id`、`code`、`dependencies`），`EvolutionVerifyInput` 繼承它、只加驗證與部署欄位；子類別不得重新宣告這三欄、另加檢查、改 `model_config` 或建構方法（測試釘住），新規則加在父類別，所以兩個名字的規則只有一份。
  - `src/tools/contracts.py` 的 `LEGACY_TOOL_CONTRACTS` 列出照後繼工具共同欄位驗證的舊名，目前只有 `write_mcp_implementation`。名單只收「執行時會把參數改寫成卡上看不出來的形狀」的舊名，內容由測試精確釘住，新增要經審查。
  - 舊名合約會驗證，但不是 typed：不廣告、不產生 schema（`native_parameters` 只查 `PUBLIC_TOOL_CONTRACTS`），也不在 Guard #45 的 typed 集合；Guard #45 基準不變。
  - 執行器在原本驗證 typed 工具的同一處（政策與審批之後、注入可信參數之前）驗證；決策 3 的拒絕規則（未知欄、錯型別、缺必要參數）與不回顯原值的錯誤格式照用，提示改寫出合約要的形狀（舊名沒有廣告欄位可查）。模型自己帶的執行中繼參數照決策 2 先移除、再注入可信值，不算多塞的欄位。
- **後果**：依賴寫成字串、dict、空字串、空 dict，或多塞沒宣告的欄位、漏給 `code`，原本會照跑或在工具裡出 Python 錯誤，現在回結構化的 `validation_error`、不執行。人在卡上核准後才驗證，所以仍可能先看到卡、核准後才回錯誤。`evolution_implement_and_verify` 廣告 schema 裡 `dependencies` 的位置往前移，內容與 `required` 不變；驗證後的參數鍵順序跟著變，只影響工具開始事件裡的顯示順序（審批卡依層級排、不受影響）。依賴項目裡有 `str.splitlines()` 會切開的字仍會通過這份合約（有跳卡時由審批卡處理，相關 ADR-0346）。
- 驗證：`tests/unit/test_legacy_tool_contract_security.py`；`tests/unit/test_advertised_tool_list_security.py` 的舊名放行案例改給合約收的參數。相關 ADR-0269（舊名要後繼工具都列出才放行）、ADR-0345（舊名的卡片欄位取自舊工具自己的 schema，測試釘住和合約相同）。

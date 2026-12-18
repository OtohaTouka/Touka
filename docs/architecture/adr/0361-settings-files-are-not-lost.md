# ADR-0361：設定檔讀不出來時不當成空的寫回；存設定先寫好新檔再換過去

- 狀態：✅ 已實作
- 日期：2026-12-19
- 決策者：維護者（總覽板第 253、256 項）
- 相關：[ADR-0096](0096-live-config-boot-validation.md)（啟動健檢）、[ADR-0326](0326-deleted-soul-leftovers-not-inherited.md)（停用機器人）、[ADR-0352](0352-step-up-verification.md)（`.env` 的寫入）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md)（隔離紀錄）。
- 影響範圍：新 `utils/config_document.py`、`utils/atomic_file.py`；連線、機器人、MCP、MCP Hub、靈魂裝技能、設定匯入、靈魂別名、靈魂選的模型與 `.env` 的讀寫；三個設定頁。

## 背景

`read_json` 讀不出來時回 `None`，很多地方接著 `or {}` 再整份寫回：檔案只是壞了一個字，或當下被別的程式開著，原本的金鑰、伺服器與停用清單就沒了。沙盒重現：靈魂裝一個技能，會把壞掉的 `server_config.json` 換成只有那個技能。`save_config_json` 等幾處又是先清空再寫，寫到一半出錯就留下半截的檔，下次啟動開不起來。

## 決定

1. **會再寫回的讀取都走 `config_document.read_for_update`**，分三種結果：沒有檔＝空的；內容讀不懂（不是 JSON、最外層不是物件、主要欄位形狀不對）＝409 `CONFIG_UNREADABLE`，要人修；暫時讀不到（`OSError`）＝`PERSISTENCE_ERROR`，稍後再試。後兩種都不寫。GET 和 POST 用同一個判斷，頁面不會顯示空的、存檔才被擋。
2. **形狀只擋現在就會出錯，或存檔會蓋掉資料的情況**，以前讀得進來的照樣讀得進來。有內容卻沒有主要欄位（多半是打錯字）也擋，不然照空的存回就蓋掉它。只加一台就寫回的（Hub、創建、裝技能、合併匯入）只要求 `mcpServers` 是物件，其他內容照原樣帶著。
3. **錯誤只說哪個檔、哪個位置**（`connections[1].url`、行與欄），不帶內容：Pydantic 的訊息含原值，裡面有金鑰，紀錄檔也不寫。
4. **MCP 一台寫錯只影響那一台**：載入時跳過它並記警告；設定頁列出名稱、位置與錯誤類型；存別台時照原樣留著，請求的 `remove_invalid` 點名才刪，送來同名的算修好（看得懂的工具限制與隔離欄位帶過去）。看不看得懂由後端用磁碟上的內容判斷。設定頁看不懂不代表沒在執行（例如多了 `"type": "stdio"`），所以畫面不說它停了。
5. **設定匯入**：合併時略過讀不出來的那一區並警告。整份取代是壞檔的救回路：照樣寫，用讀得懂的舊條目補回金鑰，並警告帶不回來的東西；暫時讀不到時兩種都不寫。
6. **存檔先寫暫存檔再換過去**（`resource_manager.write_json`／`write_file_text`）。換檔那一步只在 Windows 遇到「被占用」時短暫重試；Linux 上那就是沒有權限。`.env` 另走 `atomic_file.replace_env_text`：保留原檔的權限位元（compose 用主機的使用者讀它），資料夾不讓人建新檔時就地寫並警告。
7. **例外：`brain_settings.json` 壞掉時照舊從空的開始**，不然永遠選不了模型、靈魂不能聊天；暫時讀不到仍然不寫。`set_active_brain` 失敗會讓呼叫端知道；`record_working_brain` 只記錄、不丟錯，它在回覆成功後才呼叫，丟錯會被當成模型失敗而改用備援。
8. **不再長出新的**：同一個函式裡用 `read_json`／`read_config_json` 讀、又整份寫回 JSON 的，只准名單上的 5 處，各寫了不會蓋掉的理由；名單在 `test_config_files_not_lost_security.py`。分在兩個函式裡的抓不到。
9. **頁面**：讀取失敗時說明原因、可以重讀，讀到之前不能存檔；換 Touka 網址照常。

## 沒選的做法

- **「把壞檔收起來」按鈕**：要處理權限、畫面舊清單、執行中的狀態、金鑰檔保護與忽略清單。寫入改成原子之後，整個檔壞掉幾乎只剩手動改壞；修檔，或把它移走再重開（會從範本重建）就夠了。
- **自動修復、備份輪替、跨行程鎖**：Proxy 只跑一個行程；猜內容比停下來危險。

## 後果與限制

- 啟動健檢照舊：重開時 `config/*.json` 讀不懂就不啟動，所以要在重開前修好或移走。訊息不建議還原備份：還原會連對話與記憶一起退回。
- `.env` 的擁有者會變成容器的使用者，和 `set_key` 一直以來相同。
- `models.json` 載入失敗後的行為沒有改。
- 不是設定的檔不在這次範圍：用量統計 `token_usage.json` 讀不到時仍會從零開始累計。

## 驗證

`tests/unit/test_config_files_not_lost_security.py`、`test_mcp_broken_entry_security.py`、`test_config_save_is_whole.py`；改壞驗證後端 32 種全部變紅。`ToukaChat/e2e-real/config-unreadable.spec.ts`。

## 回復

還原程式即可，檔案格式沒有變；本 ADR 改標「⛔ 已撤回」，不刪檔。

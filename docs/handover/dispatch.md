# Dispatch交班

範圍：`ToukaDispatch/**`：對外派工。

這份只放這個範圍沒做完、有未解限制、做完還沒部署或要特別操作的事。總覽見 [HANDOVER](../../HANDOVER.md)，舊內容見 [封存](../changelog/handover-archive-2026-11.md)。做完一項就從這裡刪掉，紀錄寫進 [CHANGELOG](../CHANGELOG.md)。

## 現況

- **外部派工的程式沒改、看板規則跟著變（2026-12-02，ADR-0340 PR 2；在分支，等 PR 3～4）**：ToukaDispatch 用的是同一套任務清單規則，所以也套到每張 50 步、步驟描述 500 字、步驟編號 64 字、驗證指令 2,000 字、產出檔案路徑 512 字（超過就拒絕）、測試紀錄截斷、已做完的步驟不能再帶產出或原因（不能改完成後的內容）。外部派工的看板（DispatchAgent）照舊每次整張覆蓋、不套換新規則。外部 session 的完整性檢查遇到讀不懂的看板檔，改回固定錯誤文字（`BOARD_UNREADABLE`），不再漏出例外。外部派工目前沒接通，影響小。

## 也和這裡有關

- 主要模型分兩欄、模型名不分大小寫；現有值要自己確認：見 [proxy.md](proxy.md)。
- 本機測試前置、建置產物宣告、擋公開金鑰；升級要 compose up：見 [proxy.md](proxy.md)。
- 演化先問人、MCP 不再拿金鑰；升級要檢查 MCP 連線：見 [isolation.md](isolation.md)。

## 待排小項

目前沒有。

# CI 會檢查前端測試檔的型別

- 前端測試檔和瀏覽器測試的型別，現在每個 PR 都會檢查。以前那條檢查在 CI 上找不到前端套件，沒有真的跑也算過。
- 修掉既有的 26 個型別錯，都是測試程式自己的，多半是假資料少了欄位；產品沒有改。

參考：[ADR-0054](../../architecture/adr/0054-typescript-typecheck-guard.md)、[ADR-0056](../../architecture/adr/0056-test-mock-type-alignment.md)

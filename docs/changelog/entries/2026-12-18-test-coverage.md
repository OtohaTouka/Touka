# 可以量測試跑到了哪些程式

- **新指令**：`python scripts/measure_coverage.py` 跑後端測試，列出每個區域有幾成程式被跑到、最低的檔，以及最慢的測試。加 `--changed origin/dev` 會列出這次改的哪幾行沒有被跑到。
- **只供參考**：不設門檻，也不擋合併。之後要合併或刪掉重複的測試，才有根據。
- **限制**：在 Windows 上量，只有 Linux 才執行的隔離程式會偏低。

開發環境多一個套件 coverage，不會進到 Docker 映像。對使用 Touka 的人沒有影響。

參考：[ADR-0360](../../architecture/adr/0360-ci-test-shards.md)

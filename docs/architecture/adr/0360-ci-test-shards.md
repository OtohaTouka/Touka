# ADR-0360：CI 的完整後端測試分成 4 份同時跑

- 狀態：✅ 已實作
- 日期：2026-12-18
- 決策者：維護者（總覽板第 246 項選甲、第 248 項核准一頁計畫）
- 相關：[ADR-0254](0254-iso-c1-small-fixes-and-execution-gaps.md)（CI 跑什麼）、[ADR-0293](0293-agent-folders-no-follow.md)（Z9 絆線的放行清單檢查，本 ADR 換了它在 CI 的位置）、[ADR-0329](0329-one-line-install-for-the-local-helper.md)（完整測試要有完整 git 歷史）。
- 影響範圍：`.github/workflows/native-tool-contracts.yml`、`scripts/pytest_shard_plugin.py`（新）、`tests/conftest.py`、`tests/lint/test_ci_pr_checks.py`。產品程式不動，守衛數量不變。

## 背景

完整後端測試原本在 `contracts` 一個 job 裡跑。2026-12-18 查最近 20 次成功的執行：46～89 分鐘，差別主要在分到的機器快慢；上限 90 分鐘。#294 的測試步驟跑了 5,306 秒，再慢一點就會被取消，看起來像測試失敗。上限在 11/04 從 40 放寬到 60、12/03 再放寬到 90，只加上限撐不久，每個 PR 也都要等這麼久。

## 決定

1. **分 4 份，各用一台機器**：job `pytest` 用 matrix 開 4 個，各跑 `pytest tests/ -q --shard i/4`。`fail-fast: false`，一份失敗時其他份照跑完，一次看到全部失敗。
2. **哪個檔歸哪一份，只看它自己的路徑**：路徑的 CRC32 除以份數取餘數。不能「排序後輪流分」：某台機器少收集到一個檔，後面的位置全部移動，會有檔沒有任何一份跑到，而四份都是綠的。檔案由 pytest 照常收集，分份只在收集之後挑，不另外維護清單；同一個檔的測試不拆開。份數寫錯、分到的一份沒有檔，都直接失敗。不給 `--shard` 就和以前一樣全部跑。
3. **`contracts` 只把關**：名稱是 dev、main 規則集的必過檢查，不改名就不用改設定。它等 `lint` 與 `pytest`，一律執行（`always()`），兩個結果都要等於 `success`。GitHub 把跳過的 job 當成通過，所以不能只靠 `needs`；也不能只找 `failure`，會放過取消與跳過。
4. **`lint` 另成一個 job**：ruff F、`lint_ssot`、兩道守衛，幾分鐘內就有結果，不必等完整測試。
5. **絆線的放行清單改由少數測試檢查**：ADR-0293 Z9 要求放行清單每項都有用到，用不到的要刪。分份後沒有一份看得到全部，所以 `lint` 用一步帶 `TOUKA_Z9_FULL_RUN=1`，只跑會用到它們的測試（目前兩項由同一條用到）。少數測試就全部用到，全量必然也用到，只會更嚴。加放行項目時，把用到它的測試加進這一步與 `ZONE_ALLOWANCE_TESTS`。
6. **同一個 PR 的舊執行會取消**：一次推送約 12 個 job，免費方案同時最多 20 個。dev 與 main 的推送各自跑完，不互相取消（同 `e2e-real.yml`）。

## 沒選的做法

- **pytest-xdist**：在同一台機器開多個行程。會搶 CPU，離逾時很近的測試更容易偶發失敗，而且要多兩個套件。
- **pytest-split**：照每條測試的時間分，比較平均，但會拆開同一個檔共用的準備，還要維護一份時間紀錄檔。
- **各份上傳絆線命中紀錄、最後聯集**：比決定 5 多一段上傳、下載與判讀，重跑失敗的 job 時也要另外處理。

## 後果與限制

- 一個檔留下的狀態害另一個檔失敗，如果兩個檔在不同份，CI 就看不到。每份仍有約 280 個檔、隨機順序；本機不加 `--shard` 跑整套還是看得到。
- 份與份的時間差多少看運氣，新增很慢的檔時可能集中在一份。要重新平均就改份數：workflow 的 `matrix` 與指令、測試裡的 `SHARDS` 一起改。
- 機器用量（分鐘數）比原本多，每份各自要安裝環境與收集測試；公開 repo 不計費。
- 看失敗要看 `pytest (1)`～`pytest (4)` 或 `lint`，`contracts` 只寫兩個結果。

## 驗證

- `tests/unit/test_pytest_shard_plugin.py`：各份合起來每條測試剛好跑一次、拿掉一個檔其他檔不動、收集錯誤時每一份都失敗、沒有檔的一份失敗、寫錯的份數失敗。
- `tests/lint/test_ci_pr_checks.py`：三個 job 的形狀、每個指令步驟與觸發條件整組釘住。
- 2026-12-18 在拋棄式分支實際跑過（只跑少數測試）：[第 3 份故意失敗](https://github.com/OtohaTouka/Touka/actions/runs/50286695302)，`contracts` 紅；兩份失敗時只重跑另一份，還是紅；[跑到一半取消](https://github.com/OtohaTouka/Touka/actions/runs/50286710717)，`contracts` 照樣執行並且紅。絆線那一步在 Linux 通過，`lint` 整個 52 秒。

## 回復

workflow 改回一個 job 跑 `pytest tests/ -q` 並帶 `TOUKA_Z9_FULL_RUN=1`，外掛可以留著不用。不要整個 revert（之後的 ADR 會讓 Guard #28 變紅），本 ADR 改標「⛔ 已撤回」。

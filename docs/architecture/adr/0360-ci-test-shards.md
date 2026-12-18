# ADR-0360：CI 的完整後端測試分成 4 份同時跑；覆蓋率只量不擋；審查員的測試工具共用一份

- 狀態：✅ 已實作
- 日期：2026-12-18（PR 1 分份；PR 2 覆蓋率，決定 7；PR 3 審查員的測試工具，決定 8）
- 決策者：維護者（總覽板第 246 項選甲、第 248 項核准一頁計畫）
- 相關：[ADR-0254](0254-iso-c1-small-fixes-and-execution-gaps.md)（CI 跑什麼）、[ADR-0293](0293-agent-folders-no-follow.md)（Z9 絆線的放行清單檢查，本 ADR 換了它在 CI 的位置）、[ADR-0329](0329-one-line-install-for-the-local-helper.md)（完整測試要有完整 git 歷史）。
- 影響範圍：`.github/workflows/native-tool-contracts.yml`、`scripts/pytest_shard_plugin.py`（新）、`tests/conftest.py`、`tests/lint/test_ci_pr_checks.py`；`scripts/measure_coverage.py`（新）、`pyproject.toml` 的 `[tool.coverage]` 與 dev 依賴 coverage；`tests/support/review.py`（新）與用到它的測試。產品程式不動，守衛數量不變。

## 背景

完整後端測試原本在 `contracts` 一個 job 裡跑。2026-12-18 查最近 20 次成功的執行：46～89 分鐘，差別主要在分到的機器快慢；上限 90 分鐘。#294 的測試步驟跑了 5,306 秒，再慢一點就會被取消，看起來像測試失敗。上限在 11/04 從 40 放寬到 60、12/03 再放寬到 90，只加上限撐不久，每個 PR 也都要等這麼久。

## 決定

1. **分 4 份，各用一台機器**：job `pytest` 用 matrix 開 4 個，各跑 `pytest tests/ -q --shard i/4`。`fail-fast: false`，一份失敗時其他份照跑完，一次看到全部失敗。
2. **哪個檔歸哪一份，只看它自己的路徑**：路徑的 CRC32 除以份數取餘數。不能「排序後輪流分」：某台機器少收集到一個檔，後面的位置全部移動，會有檔沒有任何一份跑到，而四份都是綠的。檔案由 pytest 照常收集，分份只在收集之後挑，不另外維護清單；同一個檔的測試不拆開。份數寫錯、分到的一份沒有檔，都直接失敗。不給 `--shard` 就和以前一樣全部跑。
3. **`contracts` 只把關**：名稱是 dev、main 規則集的必過檢查，不改名就不用改設定。它等 `lint` 與 `pytest`，一律執行（`always()`），兩個結果都要等於 `success`。GitHub 把跳過的 job 當成通過，所以不能只靠 `needs`；也不能只找 `failure`，會放過取消與跳過。
4. **`lint` 另成一個 job**：ruff F、`lint_ssot`、兩道守衛，幾分鐘內就有結果，不必等完整測試。
5. **絆線的放行清單改由少數測試檢查**：ADR-0293 Z9 要求放行清單每項都有用到，用不到的要刪。分份後沒有一份看得到全部，所以 `lint` 用一步帶 `TOUKA_Z9_FULL_RUN=1`，只跑會用到它們的測試（目前兩項由同一條用到）。少數測試就全部用到，全量必然也用到，只會更嚴。加放行項目時，把用到它的測試加進這一步與 `ZONE_ALLOWANCE_TESTS`。
6. **同一個 PR 的舊執行會取消**：一次推送約 12 個 job，免費方案同時最多 20 個。dev 與 main 的推送各自跑完，不互相取消（同 `e2e-real.yml`）。
7. **覆蓋率只在本機量，不擋、CI 不跑**：`scripts/measure_coverage.py` 用同樣的分份跑測試，列出每個區域與最低的檔、這次改的哪些行沒跑到、最慢的測試。用途是「要合併或刪掉重複測試時有根據」，不設門檻：門檻會讓人為了數字寫測試，而跑到不等於有驗到。
   - 量「行」，用 coverage 的 `sysmon` 核心：2026-12-18 在維護者的 Windows 電腦上，同一份測試（`--shard 3/40`，32 個檔）五種設定同時跑：不量 301 秒、`sysmon` 270 秒、`ctrace` 347 秒、加分支 360 秒、加子行程 364 秒（從啟動到結束），差距含雜訊；`ctrace` 量到 48,430 行，`sysmon` 和它只差 11 行。3.12 的 `sysmon` 不支援分支，所以不量分支。
   - 沒被任何測試匯入的檔也要列出來：很多產品資料夾沒有 `__init__.py`，不開 `include_namespace_packages` 會從報告裡消失，比例變好看。
   - 標了 `pragma: no cover` 的程式照樣算：預設會把它從報告拿掉，沒測到也看不出來。
   - 改到的行算在它所屬的敘述上，用 coverage 自己的解析器（`coverage.parser`，版本釘死）：它只記敘述的第一行，自己重寫對應會把註解或 `case` 算錯（審查抓到）。
   - 刪掉的程式沒有行可以對，另外印出行數；只刪行、只改名也算有改到。
   - 指定測試時是下限；測試沒全過照樣印，但標明並以非零結束。
8. **審查員的測試工具共用一份**：`tests/support/review.py` 有審查請求、互審接縫與假模型，審查員的介面變了只改這裡。2026-12-10 審查員換一個參數，各檔自己組的請求讓 53 個測試一起壞，要逐檔修。
   - 假模型的參數直接取自產品的 `complete_once`，不合就 `pytest.fail`。原本有幾份什麼參數都收；另外審查員把模型的任何例外當成「審查失敗、轉人」，所以產品少傳一個參數時，部分測試照樣是綠的。
   - 只收審查員這一組。工具執行器的小工具名字相同、內容不同，也沒有一起壞過的紀錄，不合併。要數同時進行數的假模型（`test_review_breaker_turns.py`）留在原檔。

## 沒選的做法

- **pytest-xdist**：在同一台機器開多個行程。會搶 CPU，離逾時很近的測試更容易偶發失敗，而且要多兩個套件。
- **pytest-split**：照每條測試的時間分，比較平均，但會拆開同一個檔共用的準備，還要維護一份時間紀錄檔。
- **各份上傳絆線命中紀錄、最後聯集**：比決定 5 多一段上傳、下載與判讀，重跑失敗的 job 時也要另外處理。
- **pytest-cov、diff-cover**：能做的用 coverage 的 JSON 報告加 `git diff` 就夠，不多加套件。
- **SonarCloud 之類的服務、覆蓋率門檻**：要把結果送出去，或變成擋人的數字，現在都不需要。

## 後果與限制

- 一個檔留下的狀態害另一個檔失敗，如果兩個檔在不同份，CI 就看不到。每份仍有約 280 個檔、隨機順序；本機不加 `--shard` 跑整套還是看得到。
- 份與份的時間差多少看運氣，新增很慢的檔時可能集中在一份。要重新平均就改份數：workflow 的 `matrix` 與指令、測試裡的 `SHARDS` 一起改。
- 機器用量（分鐘數）比原本多，每份各自要安裝環境與收集測試；公開 repo 不計費。
- 看失敗要看 `pytest (1)`～`pytest (4)` 或 `lint`，`contracts` 只寫兩個結果。
- 覆蓋率在 Windows 上跑時，只有 Linux 才執行的隔離與沙盒核心量不到；測試另開的程式也不算。測試順序是隨機的，所以每次會有小差異：同一份 32 個檔的測試，上面幾種設定之間最多差 111 行。有兩條測試只要在量就會出錯（名單在 `docs/handover/tests.md`）。
- coverage 會在開發環境放一個 `.pth`，每次啟動 Python 都會經過；它只看兩個環境變數，沒設就不做事。產品映像用 `--no-dev`，不會有它。

## 驗證

- `tests/unit/test_pytest_shard_plugin.py`：各份合起來每條測試剛好跑一次、拿掉一個檔其他檔不動、收集錯誤時每一份都失敗、沒有檔的一份失敗、寫錯的份數失敗。
- `tests/lint/test_ci_pr_checks.py`：三個 job 的形狀、每個指令步驟與觸發條件整組釘住。
- 2026-12-18 進 dev 的 PR（#296）：四份 12.9～18.7 分鐘，`lint` 0.8 分鐘，`contracts` 綠。
- `tests/unit/test_measure_coverage.py`：改動的行（新增、修改、刪除、改名、還沒加進 git）、跨行敘述、沒被匯入的檔、各份合併、失敗與沒跑起來時的結果。
- `tests/unit/test_review_support.py`：共用的審查員工具不比產品寬鬆。搬移前後的測試清單完全相同；同一份 21 種改壞前後各跑一次，原本會紅的照樣紅。
- 2026-12-18 在拋棄式分支實際跑過（只跑少數測試）：[第 3 份故意失敗](https://github.com/OtohaTouka/Touka/actions/runs/50286695302)，`contracts` 紅；兩份失敗時只重跑另一份，還是紅；[跑到一半取消](https://github.com/OtohaTouka/Touka/actions/runs/50286710717)，`contracts` 照樣執行並且紅。絆線那一步在 Linux 通過，`lint` 整個 52 秒。

## 回復

workflow 改回一個 job 跑 `pytest tests/ -q` 並帶 `TOUKA_Z9_FULL_RUN=1`，外掛可以留著不用。不要整個 revert（之後的 ADR 會讓 Guard #28 變紅），本 ADR 改標「⛔ 已撤回」。

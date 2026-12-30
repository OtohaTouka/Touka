# ADR-0388：靈魂的指令有哪些程式可用，自己裝的套件預設等 3 天

- 狀態：✅ 已實作（映像大小待確認，見「還沒確認的」）
- 日期：2026-12-29
- 決策者：維護者（核准第三批計畫：畫圖、拆影片、中文字型、編譯工具都裝進現在的映像；靈魂自己裝的套件預設也等上架滿 3 天，是預設，不是鎖）
- 相關：[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)、[ADR-0332](0332-dedicated-project-space.md)（執行器與專用空間；決策不變）、[ADR-0316](0316-keep-harness-blocks-and-state-approval-mode.md)（系統加的區塊）、[ADR-0378](0378-project-folder-on-the-users-computer.md)（專案在使用者電腦上）、[ADR-0117](0117-uv-workspace-single-lock-migration.md)（映像大小的基準）
- 之後：[ADR-0389](0389-skill-files-and-scripts.md)（技能帶的檔在哪裡；「這一輪的指令在哪裡跑」搬到 `services/command_place.py` 共用，這一段出現的條件不變）；[ADR-0396](0396-look-at-web-pages.md)（同一個映像再多一層：無畫面的瀏覽器）
- 修訂：[ADR-0299](0299-dependency-cooldown-and-emergency-patches.md)（同一個 3 天多三個地方：映像給靈魂的預設值）
- 影響範圍：`ToukaProxy/Dockerfile`；Proxy `services/prompt_blocks.py`、`middleware/layers/tool.py`、`services/context_snapshot_service.py`；`.env.example`、`NOTICE`；`.github/workflows/isolation.yml`、`tests/docker/executor_check.py`；`docs/rules/deploy.md` 禁令 69

## 背景

靈魂的指令在執行器的容器裡跑，但映像裡只有 Python、Node、uv 和 git。它畫的 SVG 轉不成圖，影片拆不開，要現場編譯的套件裝不起來，中文字變成方框。它也不知道自己有什麼可用、套件要怎麼裝，只能試。

Touka 自己的依賴要等上架滿 3 天（ADR-0299），靈魂在專案裡裝的卻沒有這一層。

## 決定

1. **系統套件裝進現在的映像，自成一層**，放在 git 那一層之後：`libcairo2`、`fontconfig`、`fonts-noto-cjk`、`ffmpeg`、`gcc`、`g++`、`make`、`libc6-dev`，加八個給 3D 用的畫面程式庫（`libx11-6`、`libxrender1`、`libxfixes3`、`libxi6`、`libxkbcommon0`、`libsm6`、`libice6`、`libgl1`）。
   - 從 Debian 官方來源、`--no-install-recommends`、裝完清掉清單，和現有寫法相同。
   - `libc6-dev`、`libcairo2`、`fontconfig` 明寫，不靠 `g++`、`ffmpeg` 順便帶進來。**不裝 Ghostscript**：這些用途都不需要它，少一個會去解外來檔案的程式。
   - 不另外做執行器的映像：兩份共用底層，磁碟用量一樣，卻多一個要發布、會對不上的東西。
2. **三個設定檔給同一個 3 天**，寫在映像裡，在安裝 Touka 自己的依賴之後：

   | 工具 | 位置 | 內容 |
   |---|---|---|
   | uv | `/etc/uv/uv.toml` | `exclude-newer = "3 days"` |
   | npm | npm 自己的內建設定檔 `/usr/local/lib/node_modules/npm/npmrc` | `min-release-age=3` |
   | pip | `/etc/pip.conf` | `[install]` 的 `uploaded-prior-to = P3D` |

   - 用檔案，不用環境變數：交給指令的環境變數先濾掉名稱含 `PYTHON`、`NODE_`、`KEY`、`TOKEN` 的，再照固定名單留，這三個都帶不過去。
   - npm 不用全域設定檔：它的位置跟著 prefix 走，一改 prefix 就靜靜失效。
   - 專案自己的設定優先。只有一條命令要放寬時：`UV_EXCLUDE_NEWER=false`（或 `--exclude-newer false`，`"0 days"` 不行）、`NPM_CONFIG_MIN_RELEASE_AGE=0`。
3. **靈魂讀到一段 `<execution_environment>`**：有哪些程式、怎麼建自己的環境裝套件、有 3 天的預設、別人的 `uv.lock` 要加 `--frozen`、影片先拼成一張 `.jpg` 再看。內容固定，歸「不變」的區塊。
   - 寫明只講 `execute_command`：同一輪可能還有在使用者電腦上跑程式的工具，那邊沒有這些程式，也沒有 3 天的預設。
   - 全部成立才出現：伺服器這一輪列出 `execute_command`（用戶端自帶的同名工具不算）、隔離層級是 `executor`、專案不在使用者的電腦上。子代理、無痕同一套條件；心跳在專用空間的專案裡一條指令都不能跑，所以也不出現（2026-12-30，[ADR-0393](0393-heartbeat-waits-its-turn.md) 決定 15），其他的心跳照舊；群聊沒有工具，不會有。
   - 不塞進 `<harness_context>`：那一段只給靈魂，能跑專案指令的子代理也需要這些。
4. **記憶體上限預設不變**（2 GB，全部代理人共用）。`.env.example` 與安裝說明寫明：3D 或瀏覽器建議 8 GB。

## 靈魂改到別人的 `uv.lock` 時

別人的 repo 有 `uv.lock`、沒寫天數時（uv 0.12.1 實測）：

| 指令 | 結果 |
|---|---|
| `uv sync --frozen`、`uv run --frozen` | 照鎖檔裝，鎖檔不變；**裡面有不到 3 天的版本也照裝** |
| `uv sync`、`uv run`（沒加旗標） | **改寫鎖檔**；裡面有不到 3 天的版本時換成舊一點的，畫面上只有一行提示 |
| `uv sync --locked`、`uv lock --check` | 失敗，說鎖檔要更新 |

在這裡產生或改過的鎖檔帶著 3 天的記號，拿到沒有這個設定的電腦或 CI，`--locked` 會失敗。`pyproject.toml` 的 `[tool.uv]` 寫同一個 `exclude-newer = "3 days"` 就兩邊都過；那邊的 uv 太舊、看不懂這種寫法時會讀不了設定（推論）。說明教靈魂這兩件事，並要它告訴使用者；也寫明 `--frozen` 照鎖檔裝，再新的版本都裝。

只設在 uv 的 `[pip]` 段可以避開這些，但 `uv add`、`uv sync`、`uvx` 就沒有預設，所以不用。

npm 沒有這個問題：有鎖檔的 `npm ci`、`npm install` 照鎖檔裝，不到 3 天的也裝得起來，鎖檔不變（npm 11.19.1 實測）。

## 限制

- **不是每一條路都有 3 天**。沒有的：照現成的鎖檔裝（`uv sync --frozen`、`npm ci`）、直接給套件網址、`python -m venv` 帶的 pip（25.0.1 靜靜略過這一行，26.1 起才認得）、演化功能自己裝的套件（走同一個舊 pip）、靈魂另外裝的 npm／pnpm／yarn、uv 自動下載的 Python 本身。說明引導靈魂用 uv。
- **pip 26.0.x 會直接失敗**：它認得這個設定，但只收日期，看不懂 `P3D`（pip 的更新紀錄與 26.0.1 的原始碼）。映像裡沒有這一版；專案另外裝的 Python 剛好帶著它時才會碰到。升級 pip，或改用 uv。
- **MCP 伺服器也會套用**：同一個映像，用 `uvx`、`npx` 啟動的也讀這些設定。指定的版本上架不到 3 天時，更新映像前跑得好好的、快取裡也有，更新後照樣起不來，滿 3 天就好；`uvx` 用的套件站不提供上架時間時會一直起不來。要讓某一台例外，在它自己的環境變數加 `UV_EXCLUDE_NEWER=false` 或 `NPM_CONFIG_MIN_RELEASE_AGE=0`。
- 套件站不提供上架時間時，uv 當成沒有可用的版本，錯誤會寫是 `exclude-newer` 擋的。專案可以在 `[tool.uv]` 寫 `exclude-newer = false`。
- 第一次畫中文會慢一點：系統的字型快取在 `/var`，隔離裡讀不到，會在專案自己的 HOME 建一份。
- SVG 指定了沒有中文的字型時，中文仍可能是方框（推論）。
- ffmpeg 的解碼器常有安全更新。GHCR 每次發布都重新建映像；自己建的人那一層有快取，要 `docker compose build --no-cache` 才會更新。影片平常在執行器裡解；專案不在專用空間、或執行器不能用時，指令照當時的核准規則在 proxy 容器裡跑，`ffmpeg` 也就在那裡解。Touka 自己的程式不解影片。
- **從原始碼跑、更新時沒重建映像**：程式是新的、映像是舊的，說明會說有這些程式，實際上沒有。更新要帶 `--build`（安裝說明本來就這樣寫）。
- Touka 剛啟動、還沒確認執行器能用的那一輪沒有這段說明，下一輪就有。

## 還沒確認的

- **映像大小**：CI 建映像時，套件管理員報要多用 827 MB（下載 259 MB）；從 2.66 GB 算約 3.5 GB。整個映像的實際大小，更新之後量了再補。

## 3D 真的跑過（2026-12-29）

在一個用完就刪的執行器裡，隔離設定和正式的相同、CPU 2 顆，由程式自己裝 Python 3.13 與 `bpy` 5.2.6，再算圖。用的是這一層的程式庫，加上 [PR 423](https://github.com/OtohaTouka/Touka/pull/423) 的修正（沒有它，uv 裝 Python 時搬不動資料夾）。

- 原本估的五個不夠：缺 `libSM.so.6`、`libICE.so.6`。`libGL.so.1` 也要，那次是 ffmpeg 順便帶進來的，所以明寫。
- 記憶體上限 2 GB 就過，最高約 1.6 GB；給到 4、8 GB 沒有更快。約 50 萬個面的場景，990×960 的圖六張共約 167 秒。存 `.blend` 與匯出 `.glb` 再讀回都一樣。
- EEVEE 用不了（沒有顯示卡，也沒有 `libEGL`）；上面的圖都是用 CPU 算的 Cycles。
- Python、Blender 與它的套件約 1.1 GB，裝在專案自己的 HOME，不在映像裡。

## 驗證

- `tests/unit/test_execution_environment_note.py`：什麼時候出現、什麼時候不出現；只講 `execute_command`；教的裝法有 3 天的預設，沒有的照實說；提到的程式、Python 版本、天數都對到 `Dockerfile`。
- `tests/unit/test_uv_dependency_cooldown.py`：八處的數字一致，三個設定檔的位置，寫在安裝 Touka 自己的依賴之後。
- `tests/unit/test_executor_compose_security.py`：新的一層剛好裝這些、排在哪裡、沒有 Ghostscript。
- `tests/unit/test_executor_e2e_assets.py`：執行器檢查任何一項沒過，整支就失敗。
- **真的執行器**：`.github/workflows/isolation.yml` 的 `container` 工作（改到 `ToukaProxy/Dockerfile` 會自己跑）。先由「Install the drawing projects」在同一個映像、能上網的容器裡把 cairosvg 裝進專用空間：一份照 SVG 技能的安裝說明，一份照說明教的 uv 做法。再由「End-to-end against the executor」在隔離裡跑：SVG 畫成 PNG、中文字型、拆影片、編譯、X11 程式庫、三個設定檔、沒有 Ghostscript。這一步要連 PyPI，PyPI 出問題時重跑。少裝 `libc6-dev`、`gcc`、`libcairo2`、`fontconfig` 時這裡多半照樣綠（別的套件會順便帶進來，照 Debian 的相依關係推論），那幾個靠單元測試的清單。
- `ToukaChat/e2e-real/yolo-chains.spec.ts`：沒有執行器時，靈魂讀到的內容沒有這一段。

## 回復

換回舊映像即可，沒有資料格式、設定檔或 compose 的改動。專案裡裝好的 `.venv`、`node_modules` 留著；要系統 cairo 的（cairosvg）在舊映像載不起來。在新映像產生的 `uv.lock` 在舊映像 `--locked` 會失敗，`--frozen` 正常。

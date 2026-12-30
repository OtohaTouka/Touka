# ADR-0394：看網頁——執行器裡的瀏覽器，與「完全沒有網路」的執行

- 狀態：🚧 實作中（第一段：映像裡的瀏覽器、執行時的選項。還沒有工具用它們；「沒有網路時」的真容器檢查等 CI 回答，見「還沒確認的」）
- 日期：2026-12-30
- 決策者：維護者（核准第三批計畫：瀏覽器裝進現在的映像；靈魂看自己做的網頁時，完全沒有網路的那一種之後可以免審查）
- 相關：[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md)（執行器與啟動器）、[ADR-0332](0332-dedicated-project-space.md)（專用空間）、[ADR-0275](0275-mcp-server-and-creation-trial-isolation.md)（MCP 與演化的隔離）、[ADR-0299](0299-dependency-cooldown-and-emergency-patches.md)（上架滿 3 天）；決策都不變
- 補記：[ADR-0272](0272-iso-c2-agent-command-isolation-and-executor.md) 的 AF_SMC、[ADR-0363](0363-soul-basic-tools.md) 決定 21（多一個過濾）、[ADR-0388](0388-programs-for-souls-commands.md)（映像多一層）
- 影響範圍：`ToukaProxy/src/sandbox_kernel/`（`landlock.py`、`spec.py`、`launcher.py`）、Proxy `services/isolation/`（`runners.py`、`agent_command.py`）；`ToukaProxy/Dockerfile`、`ToukaProxy/pyproject.toml`、`uv.lock`、`NOTICE`；`scripts/guard_environment_parity.py`；`tests/docker/`

## 背景

靈魂寫得出網頁，卻看不到自己做的樣子。讓它打開來看，要先有一個瀏覽器，還要先回答一件事：打開網頁就是執行網頁裡的程式，那些程式能不能把東西送出去。

執行器裡的指令平常有網路。隔離只扣掉 Touka 自己的幾個 TCP 埠，不管 UDP 與 DNS。所以要有一種「這一次完全沒有網路」的跑法，由系統擋住，不靠瀏覽器自己守規矩。

這份決定分幾段做：V1（這一段）是映像與執行選項；V2a 是看網頁的工具；V2b 才談免審查。

## 決定

### 完全沒有網路

1. **啟動器多裝第二個系統呼叫過濾**（seccomp），和 ADR-0363 決定 21 的那一個疊在一起，核心取最嚴的結果；原本那個一個字不動。裝上就拿不掉，指令開出來的每一個行程都帶著。

   | 呼叫 | 判定 |
   |---|---|
   | `socket`、`socketpair` | 只放行 unix 的 stream 與 seqpacket 兩種 |
   | `connect` | 一律拒絕 |
   | `io_uring` 的三個、核心金鑰的三個 | 一律拒絕 |
   | 別種架構的呼叫、x32 | 一律拒絕 |
   | 其他 | 照舊 |

   **別的行程已經開好的連線，不是這個過濾擋的，靠 Landlock**：一條指令只碰得到自己開出來的行程，拿不走別的指令的連線，也讀不到它的記憶體。所以「完全沒有網路」要兩層都在，改 Landlock 那一層時也要看這裡（真核心測試直接試）。

2. **寫成「只放行」，不寫成「擋哪些」**。一次涵蓋 IPv4、IPv6、netlink、封包、SMC 與以後新增的種類；列黑名單漏一個就是洞。連 unix 的 datagram 也不放行，因為它送的時候可以直接指定對象，不經過 `connect`。
3. **連 unix 的 `connect` 也拒絕**：執行器裡全部指令是同一個帳號，用檔案路徑開的 unix socket，Landlock 要到 ABI 9 才管得到，我們最高用到 7。沒有網路的執行沒有正當的連線對象。
4. **裝完自己試開**五項：IPv4、IPv6、netlink、unix datagram、`connect`。每一項都要被我們的規則拒絕（`EPERM`）才往下走。主機沒有 IPv6 時也開不了，但那是別的錯誤，不能當成已經套用。五項都會試，沒過的全部寫在錯誤訊息裡。
5. **做不到就不執行，絕不改成有網路地跑**：

   | 情形 | 結果 |
   |---|---|
   | 過濾裝不上、試開沒被擋、不認得的機器 | `process_setup`，指令沒有跑 |
   | 舊的啟動器（本機 Landlock） | 不認得這個鍵就拒絕：`spec_invalid`，指令沒有跑。平常更早就停在 `kernel_outdated` |
   | 舊的執行器 | 同樣拒絕、沒有跑，但呼叫的人拿到的是 `executor_rejected`；`spec_invalid` 只寫在執行器自己的紀錄裡。平常更早就停在 `kernel_outdated` |
   | 要求的值不是布林（例如 `None`、`0`） | 拒絕，不會當成「沒有要求」 |
   | 沒有隔離（含原生 Windows），人按過「未隔離」也一樣 | 拒絕 |

6. **只有 Touka 自己的程式能要求，而且只能收緊**。`prepare_command(..., no_network=True)` → `ExecRequest.no_network` → spec 的 `no_network` → 啟動器。不接任何模型給的參數，沒有工具的參數表有它。沒帶時 spec 沒有這個鍵，一般指令和以前一模一樣。這一段合併時，產品裡還沒有人要求它。規則寫在禁令 66 ⑫（`docs/rules/isolation.md`）。
   - 放在 `ExecRequest`，不放在 `SandboxProfile`：人核准「未隔離」時 profile 會整份換掉，放在那裡的要求會不見。
   - 名稱不用 `offline`：本機小幫手已經有別的意思。
   - **MCP 伺服器、演化、清理隔離家目錄都不支援**，也不會帶到。
7. **`PreparedCommand.report()` 回傳失敗代碼**（以前讀完就丟），呼叫的人才說得出為什麼沒跑。**沒有代碼不等於已經套用**：讀不到狀態、啟動器被殺掉時也沒有代碼，那時指令沒有跑，不會有網路，但不能當成「看過了」。要怎麼確定，見「V2a 一定要接著做的」第 1 點。

### 瀏覽器

8. **Debian 的 `chromium-headless-shell`，裝進現在的映像，自成一層**，放在 ADR-0388 那一層之後。由 Playwright 操作，直接開 `/usr/lib/chromium/chromium-headless-shell`；絕不跑 `playwright install`，那會另外下載一份瀏覽器。
9. **Playwright 放 `ToukaProxy/pyproject.toml` 的 `browser` 群組，只有映像裝**，開發者的電腦不會下載。它自帶的 Node 換成映像裡那一份：我們的漏洞檢查看不到自帶的，換掉之後映像的 Node 升級時它一起升。
10. **不釘 Debian 的瀏覽器版本**：安全更新庫只留最新的一份，而且瀏覽器的安全更新比「版本剛好對上」重要。Playwright 用 `==` 釘死，選「配的主版號不超過 Debian、又最接近」的；現在是 1.64.1 配 156。主版號對不上只印出來，開不開得起來由真容器檢查決定。
11. **瀏覽器自己的沙盒關著**：容器裡開不了。網頁攻破瀏覽器，等於得到這條指令的權限：這個專案的檔與隔離家目錄。

沒有選的做法：

- 另開網路命名空間：要特權，執行器全部丟掉了。
- 另一個沒有網路的容器：瀏覽器在這種隔離裡開不起來時的備案。
- Landlock 的 UDP 規則：要 ABI 10，也管不到其他種類。
- 瀏覽器的旗標，或 Playwright 的離線模式：被攻破的網頁不受它管，不能算防線。

## 量到的數字（2026-12-30，有網路，GitHub 的 `container` 工作，run 52672104558）

瀏覽器在執行器的隔離裡開得起來：

| 項目 | 結果 |
|---|---|
| 版本 | Chromium 156.0.8078.159、Playwright 1.64.1；Node 只有一份 |
| 第一張圖 | 約 1.0 秒（從那支程式開始算） |
| 按按鈕、中文、3D | 都過；3D 由 SwiftShader 用 CPU 畫 |
| 記憶體 | 整棵行程樹最多 375 MB；沒有因為記憶體不夠被殺 |
| 行程 | 8 個，81 條執行緒（整個容器 84 條；上限 512 由全部靈魂共用） |
| 映像 | 整個 3,035 MB；其中瀏覽器 290 MB、Playwright 19 MB |

## 還沒確認的

- **沒有網路時開不開得起來、有沒有東西送得出去、結束後有沒有留下行程**：檢查寫好了（見「驗證」），真的容器只有 CI 有，跑過再補。沒有網路時開不起來的話，先停下來看是哪個行程的哪個呼叫被拒絕，**不放行它再試**；備案是另一個沒有網路的容器。

## V2a 一定要接著做的

1. 帶進去的程式**第一步自己試開網路**（IPv4 與 `connect`，只認 `EPERM`），再交回這一次的隨機記號。沒看到記號一律當成「沒看成」；原因用 `report()` 的代碼。
2. **不給真正的隔離家目錄**：`HOME` 與 `XDG_*` 指到這次用完就丟的暫存子資料夾，規則裡拿掉家目錄那一條。開始前清掉上次留下的 `playwright_chromiumdev_profile-*`。專案要不要改成唯讀，V2b 之前定。
3. **證明看網頁那條路一定帶 `no_network=True`**：忘了帶或帶成 `False` 就是有網路，也不會有錯誤。測試要從工具入口走到 spec，不能只查「沒有別人帶」。
4. 把工具的檔加進 `isolation.yml` 的路徑清單與 `tests/lint/test_isolation_ci_workflow.py` 的 `ISOLATION_PATHS`，不然改了不會跑真容器檢查。
5. 呼叫方式：`prepare_command(scope, ["/app/.venv/bin/python", "-I", "-c", 程式, …], env, cwd, max_seconds=…, no_network=True)`。單一參數上限 128 KiB。自己先看瀏覽器在不在（kernel 的雜湊相同不代表映像裡有瀏覽器）；開不起來要照實說，不能掛住；限制同時開幾個。

## 限制：這一段擋不到的

談免審查（V2b）時，要照這張清單逐條看過。

1. **留在專案、隔離家目錄或暫存資料夾的東西，之後會被正常的、有網路的指令讀到或執行**，不需要誰存心配合：家目錄與暫存都會留給同專案的下一條指令，有些工具會照專案裡的設定跑程式（ADR-0341 已承認），開著的開發伺服器看到設定檔變了會自己重新載入。一般網頁寫不到檔，要先攻破瀏覽器。
2. 同一個執行器裡，**有網路的指令配合時擋不住**：它可以來拿資料，也可以把已經連好的連線交過來，那時這一次執行就等於有網路（過濾管的是自己開、自己連，不管別人交來的）。共享記憶體與訊息佇列不限同一個專案，也不必等對方來接（推論）。
3. 畫面與文字會交回靈魂，之後做什麼照原本的審查；靈魂也可能被網頁上的文字誤導。這不是隔離擋得到的。
4. 別的指令的指令列看得到（ADR-0272 的既有限制）。瀏覽器有漏洞時，網頁拿得到這個專案的檔。
5. 主機若設定成把當掉的程式交給別的程式處理，那個程式在主機上執行，不在隔離裡。全部指令本來就這樣。原生 Linux 的主機開了自動掛載時，查路徑也可能讓主機代為連線（推論）；執行器容器裡沒有自動掛載。
6. Playwright 裡打包的 npm 程式，我們的漏洞檢查看不到；靠版本更新與 GitHub 的公告。

另外：

- 沒有彩色表情字型，會畫成方框（推論）。第一次畫中文會慢一點（同 ADR-0388）。
- 發布的映像由 `ghcr-publish.yml` 另外建一次。Debian 剛好在中間換版，就會發出沒測過的組合：發布前後要做的事寫在 [部署交班](../../handover/deploy.md)。
- `<execution_environment>` 沒有提到瀏覽器。靈魂自己發現、用 `execute_command` 開它時，和現在用 `curl` 一樣：有網路，也照舊要審。

## 驗證

- `tests/unit/test_landlock_kernel_pure.py`：過濾逐條算過（兩種機器、每一種家族與類型、前後各一個號碼）；原本那個過濾逐位元組相同；啟動器裝完才試開、試開完才套 Landlock，任何一項沒被擋或錯誤碼不對就不執行。
- `tests/unit/test_no_network_security.py`：選項怎麼走到啟動器、值不是布林時拒絕、舊的啟動器拒絕、沒有隔離時拒絕、產品裡沒有人打開它。
- `tests/integration/test_isolation_linux.py`（真核心，GitHub 的 `landlock` 工作）：每一種家族試開；TCP、UDP、別人的 unix socket 真的送，有網路時收得到、沒有網路時收不到；自己脫離群組的孫行程也一樣；別的行程（沒有隔離的、另一條隔離中的指令）已經開好的連線拿不走；經執行器跑時，只有要求的那一條沒有網路。
- **真容器**（`isolation.yml` 的 `container` 工作）：`tests/docker/browser_check.py` 看瀏覽器開不開得起來；`tests/docker/no_network_check.py` 在沒有網路時重做一次，再照「有網路 → 沒有網路 → 有網路」比同一個接收端：一般連線、圖片、`sendBeacon`、WebSocket、WebRTC、用名稱連、自己做的 DNS 封包、UDP、換網址、送表單、別人開的兩種 unix socket。有網路時沒收到的那一項算沒過，不略過；另外看整個容器送出的封包總數，沒有網路時一個都不能增加。接著看三種結束（自己結束、時間到、被停掉）都不留下行程；有哪一項沒過，最後才找原因。
- `tests/unit/test_browser_check.py`、`test_no_network_check.py`：上面兩份檢查本身，每一種證據壞掉都算沒過。

## 回復

映像換回舊的、程式退回那個 commit，一起換。沒有資料格式、設定檔、compose 或 volume 的改動。只退一邊時代理人指令會停在 `kernel_outdated`，每一條都要人核准；要求沒有網路的一律不執行。

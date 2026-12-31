# Touka 本機安裝指南

本指南供部署者手動安裝整合產品；開發者依賴佈建見 [CONTRIBUTING](CONTRIBUTING.md)。支援範圍是 **Linux amd64 容器、本機 loopback 存取**，已使用過的主機是 Windows Docker Desktop 的 Linux containers；ARM64、macOS、公網及其他主機組合尚未驗證。

本指南的 docker 指令在 PowerShell 與 bash 寫法相同；只有第 2 節複製 `.env` 那一步分成兩種寫法。

## 快速開始（最短路徑）

1. 確認 Docker Engine 26.0 以上、Docker Compose 2.26 以上能執行 Linux amd64 容器，本機 8000、8082、8083、3001 沒被其他服務占用。
2. 從要安裝的版本取得 `docker-compose.ghcr.yml` 與 `.env.example`，放進一個全新的安裝目錄。
3. 在安裝目錄建立 `data`、`data/personal_drive`、`data/mcp_servers`、`data/mcp_servers/managed`、`heartbeat-config` 五個資料夾，把 `.env.example` 複製成 `.env`，設定 `TOUKA_VERSION`（第 2 節）。
4. 分三段啟動：先 `touka-proxy`，等它 healthy 後再 `touka-heartbeat touka-chat`，最後 `touka-executor`（第 3 節）。
5. 讀出初始管理員密碼，開 <http://localhost:3001> 登入並變更密碼（第 3 節）。

代理人指令能隔離到什麼程度，取決於 Linux 核心版本與網路設定；正式使用前請讀第 1 節的隔離說明。

## 1. 取得映像與前置條件

- 三個映像由 [GHCR 發布 workflow](.github/workflows/ghcr-publish.yml) 建置：`ghcr.io/otohatouka/touka-proxy`、`touka-heartbeat`、`touka-chat`。手動觸發（`workflow_dispatch`）：一律發布 `sha-<commit>`，填入 `version` 時另發布該版號與 `latest`。不用 tag 觸發，因為 ToukaIDE 的 Marketplace 發行使用 `v*` tag。建議在 `.env` 以 `TOUKA_VERSION` 釘固定 tag，避免 `latest` 更新後意外換版。
- 目前最新是哪一版，寫在 [HANDOVER](HANDOVER.md) 的「產品版本」；`latest` 一律指最新發布的那一版，從哪個 commit 建置看同一份映像的 `sha-` 標籤。公開 repo 沒有用 git tag 或 release 標版本。也可以直接用 `sha-<commit>` 釘版，但只用這個公開 repo 裡找得到的 commit。無論選哪個，都從同一個 commit 取 `docker-compose.ghcr.yml` 與 `.env.example`。GHCR 上 `modern-*`、`rollback-*` 開頭的 tag 是開源前的舊發行，不要使用。
- 已安裝 Git；原始碼可直接取得：`git clone https://github.com/OtohaTouka/Touka.git`，不需要登入。
- Docker Engine 能執行 Linux amd64 容器，Docker Compose **2.26 以上**（使用 `env_file.required: false`；執行器掛 skills 用的 volume `subpath` 要 2.26，Docker Engine 也要 26.0 以上：Engine 26.0.0 的 release notes 寫「Add `Subpath` field to the `VolumeOptions`」，2026-10-16 查 <https://docs.docker.com/engine/release-notes/26.0/>）。由部署者確認自己的磁碟與掛載符合 local filesystem 政策；未知、遠端或不符合權限的儲存不可假填 local。
- 使用全新的安裝目錄，確認本機 8000、8083、8082、3001 未被其他服務占用。
- 代理人指令（終端、互審驗證指令、演化）在執行器容器 `touka-executor` 裡以 Landlock 隔離執行，要 Linux 核心開 Landlock（ADR-0272）。先用 `docker run --rm alpine:3.20 uname -r` 看核心版本（Docker Desktop for Windows 用的是 WSL 的核心）：

  | 核心 | 代理人指令 |
  |---|---|
  | 6.12 以上 | 完整隔離：看不到金鑰、設定、原始碼與其他代理人的資料（但看得到別的指令的指令列、改得到同帳號檔案的權限位元，見 `SECURITY.md`），連不到也搶不到 Touka 內部埠、Docker 遠端控制埠與從設定推得的本機與區網上游埠（80／443 除外；上游網址的主機要寫成 IP、`localhost`、沒有點的名稱，或 `.local`、`.internal`、`.localhost`、`.home.arpa` 結尾才算，`nas.lan` 這類區網網域名的埠不擋），信號也隔開。前提是下面的網路設定已關；主機能載入 AF_SMC（`smc` 模組）時，SMC 連線可能不經過埠的封鎖【推測】，見下方「SMC」 |
  | 6.7～6.11 | 同上，但信號沒隔開 |
  | 6.2～6.6（例如 WSL 預設核心 6.6） | 執行器只隔離檔案（埠沒擋、信號沒隔開，側欄會標示）；沒有執行器的跑法（例如原生 Linux）不算隔離：Auto／YOLO 每條都要人核准，核准後只隔離檔案 |
  | 更舊或沒開 Landlock | 不算隔離：核准後未隔離執行 |

  Docker Desktop 的「Expose daemon on tcp://localhost:2375 without TLS」保持關閉（預設關）。Podman 不在支援範圍（認不出是容器，會當成原生執行）。舊版 Docker Engine 的預設 seccomp 設定可能擋掉 landlock 的系統呼叫【推測】，這時一律是 `landlock_unavailable`（未隔離），請先更新 Docker。

  **網路設定（TCP Fast Open 與 MPTCP）**：隔離擋不住用這兩種方式送出的連線，所以它們開著時代理人指令不算隔離（審批卡原因 `net_tcp_fastopen` 或 `net_mptcp`）：Auto／YOLO 每條都要人核准，核准後仍在執行器（或 Touka 主容器的「隔離降級」）裡跑：看不到金鑰與別人的資料，一般連線仍會擋 Touka 的埠，但擋不住這兩種連線；設定改好後 Touka 會自己回到完整隔離（容器要重建，原生 Linux 最多等 10 分鐘）。

  - 出貨的 compose 已替 proxy 與執行器關掉 TCP Fast Open（`sysctls:` 的 `net.ipv4.tcp_fastopen: 0`）。不經出貨的 compose、直接 `docker run` 這個映像時 Fast Open 是開的。
  - 看核心有沒有 MPTCP：`docker run --rm alpine:3.20 sh -c 'if [ -e /proc/sys/net/mptcp/enabled ]; then echo MPTCP=yes; else echo MPTCP=no; fi'`，印出 `MPTCP=yes` 是有、`MPTCP=no` 是沒有。Docker Desktop 更新核心後可能會變，之後審批卡如果寫 `net_mptcp`，照卡片加那一行。
  - 有 MPTCP 時，在安裝目錄另建一個覆寫檔（例如 `touka-mptcp.override.yml`），`touka-proxy` 與 `touka-executor` **兩個服務都**加兩個 sysctl（兩個都寫，避免合併時漏掉 Fast Open）：

    ```yaml
    services:
      touka-proxy:
        sysctls:
          net.ipv4.tcp_fastopen: 0
          net.mptcp.enabled: 0
      touka-executor:
        sysctls:
          net.ipv4.tcp_fastopen: 0
          net.mptcp.enabled: 0
    ```

    沒有 MPTCP 的核心（例如 WSL 6.18）加了 `net.mptcp.enabled` 容器會起不來，所以出貨的 compose 不預設加。從原始碼跑、指令不帶 `-f` 時，把這個檔命名為 `docker-compose.override.yml` 放在 repo 根目錄，`docker compose` 會自動讀；有帶 `-f`（GHCR 跑法一定帶）時自動讀取不生效，**第 3 節的每一段指令（三段 `up`、`ps`、`exec`）都要在 `-f docker-compose.ghcr.yml` 後面再加 `-f touka-mptcp.override.yml`**，例如 `docker compose -f docker-compose.ghcr.yml -f touka-mptcp.override.yml up -d touka-proxy`；漏加的那一段會用沒有這兩行的設定重建 proxy 或執行器。
  - 不用 Docker、直接在 Linux 主機上跑時，要改的是主機的 sysctl，不是 compose：`sudo sysctl -w net.ipv4.tcp_fastopen=0`，有 MPTCP（`/proc/sys/net/mptcp/enabled` 存在）時再 `sudo sysctl -w net.mptcp.enabled=0`；要重開機後仍有效，把這兩行（`net.ipv4.tcp_fastopen = 0`、`net.mptcp.enabled = 0`）寫進 `/etc/sysctl.d/90-touka.conf`。這會影響整台主機（其他程式也不能用 Fast Open、MPTCP）。
  - compose 的 proxy 帶 `sysctls` 之後，有兩種部署會**起不來**：把 proxy 改成 `network_mode: host`（Docker 不准在主機的網路命名空間設網路 sysctl），以及 `tcp_fastopen` 還沒分網路命名空間的舊核心（4.12 以前）。要用這兩種部署就得自己拿掉 `sysctls`，代理人指令會照上面的「不算隔離」處理。
  - **SMC**：Touka 沒處理 AF_SMC。【推測】SMC 連線退回 TCP 時，核心內部的 socket 可能不經過 Landlock 的埠檢查；Docker 預設的 seccomp 不擋 AF_SMC，而 `smc` 模組在一般 Linux 發行版上通常是可載入的模組，容器裡的程式建 AF_SMC socket 就可能讓主機自動載入它。Docker Desktop（WSL 核心）沒有 SMC，不受影響。一般 Linux 主機（Ubuntu、Debian、Fedora 等）建議封鎖這個模組：建立 `/etc/modprobe.d/touka-no-smc.conf`，內容 `install smc /bin/false`，再用 `lsmod | grep smc` 確認沒有載入（已載入時重開機或 `sudo modprobe -r smc`）。

  合併隔離後，代理人指令只看得到自己的資料夾、隔離暫存區與對話綁定的專案：沒綁專案的對話（心跳的家對話、IDE、SNS、`/debug/execute`）看不到工作區裡其他資料夾，要碰某個專案就在對話裡綁定它。綁了專用空間以外專案的對話、DebugAgent 等自訂模型不在執行器裡跑（專用空間見下方「專用空間」一節）：每條代理人指令都要人核准，核准後在 Touka 主容器內以檔案隔離執行。專案往下 3 層內有叫 `soul`、`personal_drive` 的資料夾，或叫 `ui_sessions.db` 的檔案（不分大小寫）時，那個專案會被當成 Touka 的資料，不能隔離：每條代理人指令都要人核准，核准後是未隔離。

從與映像相同的 source commit 取得 `docker-compose.ghcr.yml` 與 `.env.example`，放進安裝目錄；不要混用其他版本的 Compose。

## 2. 準備持久化位置

由使用者手動建立安裝目錄內的 `data`、`data/personal_drive`、`data/mcp_servers`、`data/mcp_servers/managed` 與 `heartbeat-config` **目錄**（執行器只掛 `data/personal_drive` 與 `data/mcp_servers/managed`；擁有者與 `data` 相同），不要建成檔案或連結。Compose 的 `create_host_path: false` 會拒絕缺席目錄；`touka-init` 只做權限初始化，不替你建立、搬移或覆寫資料。

只在 `.env` 不存在時複製範本。PowerShell：

```powershell
if (Test-Path ./.env) { throw '.env 已存在，請手動核對，不可覆寫' }
Copy-Item -LiteralPath ./.env.example -Destination ./.env
```

bash（Linux、macOS）：

```bash
if [ -e .env ]; then echo '.env 已存在，請手動核對，不可覆寫' >&2; else cp .env.example .env; fi
```

使用者編輯這份 `.env`：

```dotenv
TOUKA_VERSION=<選定的映像 tag>
SANCTUARY_DATA_PATH=./data
HEARTBEAT_CONFIG_DIR=./heartbeat-config
# 僅在已確認實際掛載符合 local policy 時設定：
TOUKA_MCP_OAUTH_WORKLOAD_FILESYSTEM_KIND=local
```

範本寫的嵌入模型是中英都好的 `intfloat/multilingual-e5-base`（ADR-0314）：第一次打開設定精靈、在第 1 步按下一步時會先下載，約 1.1GB，存在 `hf-cache`；離線時可以先略過，第一次用記憶時再下載。主機記憶體只有 2GB 時，複製後把 `EMBEDDING_MODEL` 改成 `all-MiniLM-L6-v2`。升級時沿用原本的 `.env`，模型不會變；已經有記憶的安裝不要直接改這一行，換模型後舊記憶要離線重新嵌入才搜得到（見 `ToukaMemory/README.md`）。不用本指南的 compose、自己 `docker run` 或寫部署檔時，要把 `.env` 存在容器外並設 `TOUKA_ENV_FILE`，或用環境變數明寫 `EMBEDDING_MODEL`：否則每次建新容器都會照範本重建設定，升級後模型會換掉。自己把設定檔掛到 `/app/ToukaProxy/.env`、沒設 `TOUKA_ENV_FILE` 的，也要在裡面明寫 `EMBEDDING_MODEL`，沒寫就用內建的英文模型；用 http 開 localhost 以外的網址時，還要寫 `SECURE_COOKIES=false`，否則每次重新整理都會登出。

`WORKSPACE_ROOT` 未設定時使用 Compose 預設工作區。不要把 token 或 API key 貼在命令列、Issue 或終端輸出；範本的空 secret 留給產品 bootstrap 產生並持久化。

Proxy 的活體設定使用 `proxy-config` named volume，模型使用 `hf-cache`；兩者都需保留（`docker compose down -v` 會一起刪除）。

代理人的 HOME、暫存與快取放在 named volume `touka-sandbox-state`（不在 `data`、不進備份、沒有大小上限；`docker compose down -v` 也會刪掉它，快取要重新下載）。要清快取時先確定沒有代理人指令在跑，用 `docker volume ls` 確認實際名稱（以 compose 專案名開頭，例如資料夾叫 `Touka` 時是 `touka_touka-sandbox-state`；名稱打錯時 Docker 會另建一個空的 volume，什麼都不會清到），再執行：

```shell
docker run --rm -v touka_touka-sandbox-state:/s alpine:3.20 sh -c 'rm -rf /s/*/*/*/tmp/* /s/*/*/*/tmp/.[!.]* /s/*/*/*/home/.cache'
```

萬用字元的層級是 `/s/proxy/<agents|evolution>/<id>/{tmp,home}`；`.[!.]*` 是 tmp 裡以 `.` 開頭的檔（`*` 刪不到）。Docker Desktop 的虛擬磁碟（VHDX）清掉之後不會自己縮小。

執行器另有兩個 named volume：`touka-exec-ipc`（proxy 和執行器之間的控制通道）與 `touka-executor-state`（代理人指令在執行器裡的 HOME、暫存與快取，層級是 `/s/<agents|evolution>/<id>/{tmp,home}`，清法同上、萬用字元少一層 `*`）；`docker compose down -v` 也會刪掉它們。執行器的資源上限是全部代理人共用的 2g 記憶體、512 個行程、2 顆 CPU，要調就取消 `.env` 裡 `TOUKA_EXECUTOR_MEM_LIMIT`、`TOUKA_EXECUTOR_PIDS_LIMIT`、`TOUKA_EXECUTOR_CPUS` 的註解，再重新 `up`；要算 3D 圖或跑瀏覽器，記憶體建議 8g（主機要有這麼多）。主機（或 Docker 分到的）CPU 少於 2 顆時，取消 `TOUKA_EXECUTOR_CPUS` 的註解並調低（例如 1），否則執行器可能建不起來【推測：沒實測】。

刪除靈魂時 Touka 會自動清掉它在 `touka-executor-state` 與 `touka-sandbox-state` 裡的家目錄；執行器沒在服務時刪不了靈魂，等它恢復再刪。這個功能之前就刪掉的靈魂，先確認沒有現存的靈魂或自訂模型用同一個 ID，再整個刪掉 `/s/agents/<id>`（`touka-executor-state`）與 `/s/proxy/agents/<id>`（`touka-sandbox-state`），例如 `docker run --rm -v touka_touka-executor-state:/s alpine:3.20 rm -rf /s/agents/<id>`。

刪除靈魂也會刪掉它的心跳排程、統計和身分對照裡的設定，同名的新靈魂不會接手舊的。所以建立靈魂時，心跳位址設定了卻連不上（`touka-heartbeat` 沒在服務），就建不起來，等它恢復再建。

## 3. 分階段啟動

核心有 MPTCP、建了第 1 節的覆寫檔時，本節**每一行**指令都要在 `-f docker-compose.ghcr.yml` 後面再加 `-f touka-mptcp.override.yml`。

先建立 Proxy 及其 init 相依服務：

```shell
docker compose -f docker-compose.ghcr.yml up -d touka-proxy
docker compose -f docker-compose.ghcr.yml ps -a
```

確認 `touka-init` 成功退出（0），`touka-proxy` 變成 healthy；有任何失敗就先處理原因，不繼續建立其他服務、不反覆重啟。Proxy bootstrap 會把產生的 `HEARTBEAT_TOKEN` 持久化到同一安裝目錄的 `.env`。

**之後用另一個 Compose invocation** 讀取已更新的 `.env`，建立 Heartbeat 與 Chat：

```shell
docker compose -f docker-compose.ghcr.yml up -d --no-deps touka-heartbeat touka-chat
docker compose -f docker-compose.ghcr.yml ps -a
```

不要把這兩階段合併成一次 `up`：`depends_on` 只約束啟動順序，不能保證同一次已解析的 `env_file` 會讀到 Proxy 稍後寫入的 token。

最後一段建立執行器（它的 skills 取自 Proxy 已播種好的 `proxy-config`）：

```shell
docker compose -f docker-compose.ghcr.yml up -d --no-deps touka-executor
docker compose -f docker-compose.ghcr.yml ps -a
```

`touka-executor` 剛起來的一分多鐘是 starting（要先做兩次自我檢查），之後要變成 healthy。一直不是 healthy 時，`docker compose -f docker-compose.ghcr.yml logs touka-executor` 會有一行 `Executor is not serving: <原因>`：`root_path` 是 `data/personal_drive` 或 `data/mcp_servers/managed` 不存在；`data_root` 是 compose 還是舊版（掛的是整個 `data/mcp_servers`，換成和映像同一個 commit 的 compose 檔）；`touka_root` 是掛進去的資料夾第一層有 Touka 資料根或標記的名稱（例如 `soul`、`ui_sessions.db`；演化的技能名稱從 ADR-0293 PR 2 起不能再用這些名字），或那個資料夾本身讀不到（權限被改掉也算）：名稱衝突就把那一項改名或移走；讀不到時，`data/personal_drive`、`data/mcp_servers/managed` 只是權限位元被改的話 Touka 約 60 秒內會修好，其他情況（技能資料夾、擁有者不對）照第 4 節「權限被改壞時」跑 `touka-init`；修好後執行 `docker compose -f docker-compose.ghcr.yml restart touka-executor`（執行器啟動檢查沒過就一直不服務，不會自己重試）；`private_dir` 是執行器自己的兩個 volume（`touka-executor-state`、`touka-exec-ipc`）的根不是 uid 1001 擁有（例如舊映像先建過的 `0:0 755`、有人用 root 容器 chown 過）、是連結或不存在——只是權限位元被改（例如 777、000）時，執行器每 5 秒與重啟時都會自己收回，不會停。擁有者不對時先用 `docker volume ls` 確認名稱（例如 `touka_touka-executor-state`；名稱打錯時 Docker 會另建一個空的 volume，什麼都沒改），對有問題的那個執行 `docker run --rm -v <volume 名稱>:/s alpine:3.20 chown 1001:1001 /s`，再 `docker compose -f docker-compose.ghcr.yml restart touka-executor`（權限位元由執行器自己收回）；ipc 那個 volume 擁有者不對時，`docker compose ps` 可能先顯示 healthy 約一分鐘（舊的 socket 還在），要以這行 log 或 Touka 側欄的橫幅為準；`interpreter_untrusted` 是映像裡的 Python 被改過（重新拉映像）。執行器沒起來時 Touka 照常運作，只是 Auto／YOLO 的代理人指令每條都要人核准，也不能刪除靈魂。

在本機讀取初始管理員憑證（不要把輸出分享出去）：

```shell
docker compose -f docker-compose.ghcr.yml exec touka-proxy cat /app/ToukaProxy/config/INITIAL_ADMIN_PASSWORD.txt
```

開啟 <http://localhost:3001>，依初始憑證登入、變更密碼，透過產品 UI 完成連線／API key／模型設定。MCP 客戶端使用 <http://localhost:8083/mcp>；舊 `/sse` 已退役。四個 host ports 都只綁 `127.0.0.1`。

### 改了 `.env` 之後：重開和重建不同

- 重開（`restart`、重開機）：容器還是用建立當時的環境變數。Touka 只會另外從 `.env` 讀回容器裡沒有或是空的設定、金鑰（`TOUKA_AUTH_SECRET`、`DISPATCH_TOKEN`、各廠商與 Tavily）和 `EMBEDDING_MODEL`。
- 重建（`docker compose -f docker-compose.ghcr.yml up -d`）：全部照 `.env` 現在的內容。改了容器裡已經有的網址、埠、路徑或其他設定，要重建才生效。換過 `HEARTBEAT_TOKEN` 時，Proxy 和 Heartbeat 要一起重建。
- `.env` 裡的金鑰或 `EMBEDDING_MODEL` 有 `$` 時（例如 `TOUKA_AUTH_SECRET=$MY_SECRET`，值放在主機的環境變數），重開仍用容器建立時的值，改了要重建。沒用 compose 的 `env_file` 或 `docker run --env-file` 載入 `.env` 的部署，金鑰請直接寫值，不要寫 `$名稱`。
- 在畫面清掉廠商金鑰後，也要重建才算真的清掉；只重開，容器裡的舊金鑰會再回來。
- 有設 `TOUKA_ENV_FILE` 時（內附的 compose 都有），OpenAI、LiteLLM、DeepSeek 的金鑰和網址一定用同一處的。容器裡已經有網址、而且和 `.env` 的不同時，重開後先照容器的那一組，log 會提醒。容器裡還沒有網址時（範本沒有這一行），重開就會用 `.env` 的新網址和 `.env` 的金鑰：請把兩個一起改好再重開，不然舊金鑰會送到新網址。
- 有設 `TOUKA_ENV_FILE` 時，這三家的金鑰和網址要寫在同一個地方。網址用 `environment:` 或 `-e` 給、金鑰只在 `.env`（例如在設定頁存的），那家會沒有金鑰；反過來，會改用官方的預設網址。把兩個都寫進 `.env`、另外給的拿掉就好。
- 自己用 `environment:`、`-e` 或 shell 變數給上面那些金鑰或 `EMBEDDING_MODEL` 的部署：有設 `TOUKA_ENV_FILE` 時，現在是 `.env` 裡的值優先。請把新值寫進 `.env`，或把 `.env` 裡那一行刪掉。嵌入模型換掉後，舊記憶會搜不到，側欄的警告會寫怎麼恢復。

### 從原始碼建置

在 repo 根目錄使用開發版 `docker-compose.yml`，同樣分段啟動：

```shell
docker compose up -d --build touka-proxy
docker compose up -d --build --no-deps touka-heartbeat touka-chat
docker compose up -d --no-deps touka-executor
```

開發版的 Proxy 映像叫 `touka-proxy:local`，執行器用同一個映像（不另外建、也不拉）。之後 `.env` 已經有 token 時，`docker compose up -d --build` 一次就好。以後每次更新程式也一律帶 `--build`：開發版的 Proxy 直接讀資料夾裡的程式，執行器跑的是映像裡的程式，只重啟或沒加 `--build` 時，更新若改到隔離或執行器的程式，兩邊就不一致（`kernel_outdated` 或 `executor_version_mismatch`）：代理人指令全部要人核准、心跳裡的指令被拒，卡片可能寫「未隔離」。

### MCP 隔離更新後要注意的事

C2-3 已把 MCP 伺服器與創建試跑接上隔離；決策見 ADR-0275。從原始碼升級須在 repo 根執行一次 `docker compose up -d --build`，重建 Proxy 與執行器共用的映像；GHCR 安裝照第 4 節更新同版映像與 compose，再依第 3 節分段啟動。不要只 restart：舊啟動器不能提供新隔離，自建會等隔離，第三方可能未隔離啟動並提示。

- Hub、技能市集及自己在設定頁新增的第三方 MCP，在本機 Landlock 可用時只取得允許的資料夾；Filesystem 與文件產生器取得各代理人的 personal_drive，並非每位呼叫者各自隔開。網路照常，封鎖埠是否有效以保護能力為準；核心太舊或網路設定不安全時不保證擋得住。
- 每台 MCP 有自己的 HOME、暫存與 npx／uvx 快取，第一次啟動要重新下載，可能比以前慢甚至超過連線期限；快取沒有大小上限。Proxy 暫存位置新增 `mcp_self`／`mcp_third` 類別，執行器新增 `mcp`，與原有 state volume 共用。
- 第三方讀不到需要的檔案時，到 MCP 設定的「額外允許的資料夾」加入精確資料夾，選唯讀或讀寫；最多 16 筆。Touka 的資料根、設定、原始碼、金鑰位置不能加入。**Git 伺服器要另外加入想讀的專案**；引用單一檔案只開它所在的資料夾，不會自動開整個專案。
- 代理人建立的 MCP 在可用的執行器或本機 Landlock 裡跑；隔離層級為 `none` 時不自動啟動。設定頁有常駐「啟動…」，確認框會寫這次的去處；「未隔離」代表用 Touka 的全部權限執行。每次開機或重啟都要重新同意，不能核准一次永久放行。
- 第三方還在檢查隔離或遇到暫時故障時會等待，故障等滿 660 秒才標暫停；初次檢查不計時。自測失敗約每十分鐘重試，其他原因照設定頁的恢復說明處理；確認為穩定的不可用原因時才未隔離啟動。
- 隔離連線失聯（包括記憶體不足被收掉、自己結束）會在 5／10／20 秒重試三次，之後要人按重啟；未隔離與遠端連線不自動重試。人同意降級 Landlock 的自建 MCP 若再次失聯、層級仍是 `none`，會回到等隔離。
- **代理人不能再更新已部署的自建 MCP**。請使用新名稱，或由你在設定頁移除舊伺服器後重新部署；停用或改顯示名稱不會解除凍結。驗證要真的啟動 MCP（有 `mcp.run()`）並成功回應工具呼叫，印出成功字樣不算。
- `create_mcp` 隔離下看不到建立者自己的資料夾，適合套件指令；要執行代理人寫的腳本請走演化。兩個創建工具有隔離時，YOLO 會依層級執行；`scaffold_mcp` 看本機層級。沒有隔離時仍只有人能核准，Auto 仍須人核准。HTTP 創建入口不能同意降級，只能等隔離或選擇不試跑。
- 未隔離審批卡的任一參數超過 65,536 字元，或無法完整顯示實作程式時，不能核准。部署只綁定 `server.py` 與 `requirements.txt`，不是整份目錄的人工審查保證。
- 設定頁來源只能從第三方或未標示改成「代理人建立」，不能反向放寬。匯入設定不帶來源與額外允許資料夾；更改 command／args／url 會讓原資料夾授權失效，改 env 不會。
- 包住的 MCP 若回 `spec_invalid`，檢查環境變數名稱：只用英數與底線、首字不能是數字、最多 128 字元；例如含連字號的名稱不能用。token 請放條目 env，不要放會被其他行程看見的 args。
- 隔離啟動會先移除部分條目 env，只在 log 警告被移除的名稱、不記值。保留名稱不分大小寫：`HOME`、`TMPDIR`、`TMP`、`TEMP`、`GIT_CEILING_DIRECTORIES`、`PYTEST_ADDOPTS`、`TOUKA_EXEC_ID`、`HF_HOME`、`HF_HUB_CACHE`、`TRANSFORMERS_CACHE`、`TORCH_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`UV_TOOL_DIR`、`UV_PYTHON_INSTALL_DIR`、`NPM_CONFIG_CACHE`、`NPM_CONFIG_PREFIX`，以及所有以 `XDG_`、`GIT_CONFIG_` 開頭的名稱；不是所有 `TMP*`、`UV_*` 或 `NPM_CONFIG_*` 都會移除。
- 名稱任何位置含 `PYTHON`、`NODE_`、`JAVA_`、`GEM_`、`PERL`、`LD_`、`DYLD_` 也會移除，不分大小寫；例如 `NODE_ENV`、`MY_PYTHON_TOKEN`、`NODE_EXTRA_CA_CERTS` 都不會傳給目標。若伺服器支援，改用不衝突的名稱；若一定要用這些名稱，只能在原本規則允許的直接啟動路徑使用，填入 env 不會讓隔離自動降級。
- **原生 Windows 開發模式**：第三方照舊未隔離啟動，設定頁會標示；只有這種未隔離台數時，側欄沒有 MCP 橫幅那一行。自建不自動啟動，有等待／暫停仍會提示。遠端 URL MCP 與 IDE 的 MCP 連線不受這套子程序隔離影響。

### 專用空間：讓專案在執行器裡跑（ADR-0332）

compose 多一個 named volume `touka-projects`，proxy 與執行器都掛在 `/app/workspace/touka-projects`。放在這裡第一層的專案，代理人指令在執行器裡跑：有人在場時不用每條核准，看不到 Touka 的金鑰、設定、其他專案與個人空間；每個專案有自己的 HOME。

下面的指令是從原始碼跑的寫法；GHCR 安裝每一段都要加 `-f docker-compose.ghcr.yml`（例如 `docker compose -f docker-compose.ghcr.yml exec touka-proxy ...`）。

- **建資料夾**：到「專案管理 → 新增專案」，選「建一個新資料夾」、填名稱、按「儲存專案」，Touka 會建好並登記，下面「登記」那一條就不用做了。名稱只收英文字母、數字、`-` 和 `_`，已經有同名的會請你換一個。代理人不能自己建，要由你來。想自己建時用 `docker compose exec touka-proxy mkdir /app/workspace/touka-projects/myapp`（以 Touka 的身分建，擁有者就對了），再到專案頁選「用現成的資料夾」登記。管理員可以在「設定 → 安全設定 → 少按卡」關掉這個按鈕。
- **放內容**：建好、登記之後請代理人在裡面 `git clone <網址> .`；或從電腦複製：`docker compose cp ./myapp/. touka-proxy:/app/workspace/touka-projects/myapp`。複製進去的檔案是 root 的，代理人改不了，要照下一條改回來。
- **修擁有者與權限**（複製之後，或權限被改壞時）：
  - 從原始碼跑：`docker compose exec -u 0 touka-proxy sh -c 'chown -R 1001:1001 /app/workspace/touka-projects/myapp && chmod -R u+rwX /app/workspace/touka-projects/myapp'`
  - GHCR：proxy 拿掉了所有特權（`cap_drop`），`exec -u 0` 也改不了，要用同一個映像另開一個暫時容器：先 `docker volume ls` 找名稱結尾是 `touka-projects` 的 volume（例如 `touka_touka-projects`），再 `docker run --rm -u 0 --entrypoint sh -v <那個 volume>:/p <proxy 的映像> -c 'chown -R 1001:1001 /p/myapp && chmod -R u+rwX /p/myapp'`（映像名稱與版本用 `docker compose -f docker-compose.ghcr.yml images touka-proxy` 查，就是正在跑的那個，不用另外下載）。
  - 整個專用空間都打不開時，把路徑換成專用空間本身（`/app/workspace/touka-projects`；GHCR 是 `/p`）。
- **登記**自己建的資料夾：專案頁選「用現成的資料夾」，根目錄填 `/app/workspace/touka-projects/<資料夾>`。`.env` 有設 `WORKSPACE_ROOT` 時要用工作區根的寫法（例如工作區根是 `D:/Projects` 就填 `D:/Projects/touka-projects/myapp`），靈魂與子代理才過得了工作區檢查。只能是第一層的資料夾，資料夾要先存在，一個資料夾只能登記成一個專案（只差大小寫也算同一個）。登記時 Touka 會先清掉這個資料夾上次留下的 HOME；被拒絕時專案頁會說原因，只有執行器暫時不能用時才是「稍後再試」。
- **登記更上層的資料夾**（例如整個工作區）照舊可以：那個專案的檔案清單和檔案工具只用得到專用空間以外的檔案，指令每條都要你核准（沒人在場就拒絕），而且**你核准的那一條碰得到裡面的專案**；審批卡寫「未隔離」時（登記整個工作區就是這樣），那一條也讀得到 Touka 的金鑰與設定。核准前先看清楚指令；裡面的每個專案要各自登記，在各自的對話裡用。
- **擋不住改權限位元**：一個專案裡的指令可以改掉別的專案（或專用空間本身）的權限位元，讓它打不開（讀不到、也改不了內容）。代理人說專案「檢查不完」、或指令一直被拒時，照上面的修法改回來；專用空間本身執行器每分鐘會修一次。
- **專案之間共用執行器的網路**：一個專案開在 `127.0.0.1` 的服務（開發伺服器、Jupyter 這類），別的專案的指令連得到。不要在專案裡開不設密碼的服務。
- **名稱**：專用空間第一層不要有叫 `soul`、`personal_drive`、`ui_sessions.db`、`toukaproxy`、`toukamemory`、`toukaheartbeat`、`toukadispatch`、`heartbeat-config`、`docker-compose.ghcr.yml` 的資料夾或檔案（不分大小寫；專案頁的按鈕不會讓你建這些），否則所有專案都被拒；專案裡有 Touka 的標記（例如把 Touka 自己的 repo 放進來）時，那個專案被拒。
- **沒人在場**（心跳、SNS）時，這些專案的指令照舊不跑。用你的帳號權杖打聊天端點的腳本算有人在場。
- **子代理也能跑指令**（ADR-0333）：對話是 Auto 或 YOLO、靈魂正在回覆時，靈魂派出的子代理（不是只能看的）能在這個專案裡跑指令，例如自己跑測試；靈魂會等它做完。只在那一輪回覆還沒結束時能跑，按停止或回覆結束就收掉。Auto 每條都先給審查員看（設定的安全分頁「Auto 審查員」要先選好審查員模型），審查員只看你自己說的話，而且跑代理人自己寫的程式預設會被擋：要子代理跑測試，請在訊息裡寫明（例如「讓子代理寫完自己跑測試」）。被擋 3 次後，這段對話裡靈魂的指令也要你按卡，重開 Touka 或換一段對話才恢復。不想讓子代理跑指令時把對話切成 Manual；不要在設定頁的權限表拿掉子代理的指令工具（那個檔被 git 追蹤，改了下次更新會卡住）。
- **刪除或改指專案**：還在跑的指令（背景最長可以到 8 小時）會先停掉，確定停好才清 HOME；改指時停不乾淨會請你稍後再試，刪除時會等下次有人用這個資料夾再清。改密碼、登出所有地方、停權、刪對話也會停掉相關的指令。**資料夾和裡面的檔案會留著**，之後只有專案主人自己和管理員能再登記它；改用另一個資料夾、清空自己的資料、帳號刪掉（之後只有管理員能登記）、把專案改到電腦上之後再刪也一樣。要交給別人，請管理員編輯那個人的專案，把資料夾改成這個。不擋的（其他使用者照舊登記得到）：更新到這個功能之前就刪掉專案或改用別的資料夾的，留下的那個；在容器裡改過名稱或搬過的；放在專用空間以外的。前兩種要留著的，請管理員登記一次再刪掉，之後就只有管理員登記得到。不想給人看，先把裡面的東西全部刪掉，包括 `.git`（裡面有以前的版本）和其他點開頭的檔案：專案頁的檔案清單不列這些，可以請靈魂刪。
- **不在備份裡**：`docker compose down -v` 會連同裡面所有專案一起刪掉，不要把唯一的一份放在這裡；要拿回來用 `docker compose cp touka-proxy:/app/workspace/touka-projects/myapp ./myapp`。
- **從網頁下載**：專案頁每張卡片有「下載」，只有登記這個專案的人（本人）能用。zip 只放 git 追蹤的檔案（`git add` 過的，內容是現在磁碟上的，含還沒 commit 的修改）；專案裡還沒有 `git init`，或還沒 `git add` 任何檔案時不能下載。`.git` 本身、`.env`、連結、子模組、硬連結、Windows 不能用的名稱與檔案總管會自動處理的捷徑類檔案不放，放不進去的列在 zip 裡的 `TOUKA_DOWNLOAD_REPORT.txt`。上限是 5 萬個檔案、512 MB，同時只能有一個人在下載。**zip 裡是代理人寫的程式**：用 VS Code 開時選「不信任」（受限模式），看過再信任，不要直接執行裡面的程式。
- 工作區掛載點的來源裡會多一個空的 `touka-projects` 資料夾（Docker 建的掛載點）。**放在這裡的東西容器裡看不到**（被 volume 蓋住），專案要照上面放進 volume。
- 沒有執行器的部署（原生 Windows 開發模式）：路徑用了 `touka-projects` 的專案一律拒絕，不會改用別的方式跑。
- 你在 Touka 裝了會讀專案內容的 lint 類 hook 時，那個 hook 以 Touka 的權限跑，不受隔離。
- 升級：從原始碼在 repo 根執行 `docker compose up -d --build`；GHCR 照一般升級。

## 4. 升級與備份

**更新前先看「更新之前請看」：從 0.1.7 來的看[這一份](docs/changelog/entries/2026-12-30-before-updating-from-017.md)，從 0.1.6 來的先看[這一份](docs/changelog/entries/2026-12-25-before-updating-from-016.md)、再看前一份；從 0.1.5 或更早來的也先看完這兩份，更新時 compose 檔一定要換（見下一段），也先看下面「用什麼網址開網頁」那一段，新版起來後再補其他寫給 0.1.5 的幾項**：怎麼備份、改過 `.env` 的人要先看什麼、更新後要做哪些事。

升級前先備份 `data`、`.env`、`heartbeat-config` 與 `proxy-config` volume。從 ADR-0293 PR 2 之前的版本升級時，先建好 `data/mcp_servers/managed`（擁有者與 `data` 相同；沒用過演化的安裝沒有這個資料夾，`up` 會報 bind 來源不存在、執行器不會建立；從原始碼用 `ToukaProxy/docker-compose.yml` 在 Linux 上跑的，同樣先建好，擁有者 1001；這份 compose 的資料夾是 `${MEMORY_APP_DATA_DIR:-./data}`，相對於 `ToukaProxy/`）；技能名稱是 `soul`、`personal_drive`、`toukaproxy`、`toukamemory`、`toukaheartbeat`、`toukadispatch`、`heartbeat-config`（不分大小寫）的，執行器會以 `touka_root` 整個不服務（所有代理人指令與自建 MCP 都受影響），先在 MCP 設定頁移除引用它的伺服器，再改名或移走 `data/mcp_servers/managed/<那個名字>`；舊版留下的 `.touka-selftest-*`（sandbox state 的 `proxy/` 底下）與 `data/mcp_servers/.touka-executor-selftest-*` 可以手動刪除。之後在 `.env` 改 `TOUKA_VERSION`，**同時換成和映像同一個 commit 的 `docker-compose.ghcr.yml`**，依第 3 節分段重新 `up`（執行器最後）。只改版本號、沿用舊 compose 時，新映像找不到隔離暫存區與執行器、Fast Open 也沒關（原因 `sandbox_state_unconfigured` 或 `net_tcp_fastopen`）：卡片寫「未隔離」，Manual 與人核准後照常執行，Auto／YOLO 每條都要人核准，心跳裡的指令被拒（從原始碼跑、沒有 `--build` 時也一樣；那時聊天頁還是舊版，核准任何有隔離標示的卡〔「未隔離」或「隔離降級」〕都會回 422、不執行）。審批卡寫「暫存區權限不對」時照卡上的步驟處理；之後卡片如果寫 `net_mptcp`（Docker Desktop 更新核心後可能會變），照卡片在覆寫檔的兩個服務都加那一行（見第 1 節「網路設定」，GHCR 每段指令都要帶那個 `-f`）。升級後先重新整理聊天分頁，再請代理人跑 `id -u; echo $HOME`：看到 `1001` 和 `/app/executor_state/agents/…` 才算在執行器裡（卡上沒有標示不能當證據）。不要用 `down -v` 來「重裝」，那會刪掉設定與模型快取。回復時先 `docker rm -f touka-executor`（不要用 `--remove-orphans`），再把 `TOUKA_VERSION` 與 compose 檔一起換回舊版、還原備份；留下的 `touka-exec-ipc`、`touka-executor-state`、`touka-sandbox-state` volume 與 `touka-exec-net` 網路由你決定要不要刪（先用 `docker volume ls`、`docker network ls` 確認名稱）。從原始碼跑時升級是 `docker compose up -d --build`，回復同樣先 `docker rm -f touka-executor`。從 0.1.8 退回 0.1.7 的，兩版的 compose 設定一樣：不用先刪 `touka-executor`，也不用換 compose 檔，照[更新說明](docs/changelog/entries/2026-12-30-before-updating-from-017.md)最後那一段做。

GHCR 安裝升級時，`proxy-config` volume 裡的設定檔不會跟著映像更新。從 0.1.5 或更早升上來，新版起來之後要改兩個檔（從原始碼跑的不用改，repo 的設定檔已經更新）：

1. `auth_policies.json`：讓靈魂加、改、拿掉任務清單的步驟時不用每次核准。在 compose 檔的資料夾執行下面這一行，幾秒後生效，不用重啟。沒改時這三個動作被當成 `dangerous`：Manual 每次要你核准，Auto 每次送審查員、多花額度。

   ```powershell
   docker compose -f docker-compose.ghcr.yml exec touka-proxy python -c "import json; p='config/auth_policies.json'; d=json.load(open(p,encoding='utf-8')); d['tool_risk']['tools']['mission_tools']['actions'].update(add_tasks='safe',edit_task='safe',remove_task='safe'); json.dump(d,open(p,'w',encoding='utf-8'),ensure_ascii=False,indent=2)"
   ```

   想讓 Auto 直接封存與整理記憶（ADR-0350），把指令裡的 `mission_tools` 換成 `memory_tools`、`add_tasks='safe',edit_task='safe',remove_task='safe'` 換成 `forget='safe',manage_dups='safe'`，再執行一次。
2. `permissions.json`：讓子代理在專用空間的專案跑指令、看 git。到設定頁的「角色權限矩陣」幫 `Subagent` 勾 `execute_command`、`get_command_result`、`stop_command`、`git` 再存檔，馬上生效。沒勾時子代理照舊沒有這些工具。

從 0.1.5 或更早升上來，還要看你**用什麼網址開網頁**（從原始碼跑的也一樣）。0.1.6 起，後端只信任 Touka 自己的網頁，沒設好會連不上或登入不了：

- 直接開 `http://localhost:3001`（或這台電腦的 IP 加 `:3001`）的：不用改。
- 直接開、但不是開在 3001 的（前面沒有網頁代理或轉埠）：在 `.env` 的 `CHAT_PORT` 寫那個埠。以前是自己改 compose 檔的埠的，換了新的 compose 檔會變回 3001，也要靠這一行。
- 用網域開，或前面有網頁代理、轉埠的（包括網頁和後端放在同一個網址的）：不要動 `CHAT_PORT`，把每個開網頁用的網址寫進 `ALLOWED_ORIGINS`，用逗號隔開。要從 `https://` 或 `http://` 寫起，少了就不算；含 `www` 的另外寫一個；埠不是 80、443 的也要寫。例如 `ALLOWED_ORIGINS=https://chat.example.com,https://www.example.com`。

請在更新前先寫好；更新後才改的，重新 `up` 才會生效。

從 0.1.6 升級（更早的版本做完上面幾項後也一樣），要讓子代理讀網頁，到「角色權限矩陣」幫 `Subagent` 勾 `web_fetch` 再存檔。靈魂自己不用設定：勾了 `research` 的就能讀。`auth_policies.json` 這次不用改。「深入研究協調員」技能的說明也不會更新（新版多一句「關鍵來源讀原文」），舊的照樣能用。

從 0.1.7 升級，`auth_policies.json` 和 `permissions.json` 都不用改。以前升級時沒做上面那幾項的，現在照樣要補做。

從 0.1.8 升級，這兩個檔也都不用改。

技能中心的目錄範本也在這個 volume 裡：想看到新版加的技能（例如「SVG 角色重繪」），更新後換一次範本，之後目錄每次有新技能都要再做一次。先用 `docker volume ls` 找到名稱結尾是 `_proxy-config` 的那一個，換掉下面的 `<專案名稱>` 與 `<版本>` 再執行，做好後重新整理頁面，不用重啟。你自己加的條目和已經裝好的技能都不受影響；不做的話只是看不到新技能。這一步還沒在 Docker 裡實際試過。

```powershell
docker run --rm --entrypoint cp -v <專案名稱>_proxy-config:/to ghcr.io/otohatouka/touka-proxy:<版本> /app/ToukaProxy/config/skill_catalog.json.example /to/
```

更新到含 ADR-0388 的版本時（GHCR 與從原始碼跑的都一樣）：

- 從原始碼跑的人要重建映像（`docker compose up -d --build`）。只重啟的話，靈魂會以為有畫圖、拆影片、編譯的程式，實際上映像裡還沒有。
- 映像約多 0.8 GB（建映像時套件管理員報的安裝大小是 827 MB）：多了畫圖、拆影片、中文字型與編譯工具。從原始碼建的人，這一層有快取，要拿 `ffmpeg` 等的新修補就用 `docker compose build --no-cache`。
- 用 `uvx`、`npx` 啟動的 MCP 伺服器，指定的版本上架不到 3 天時會起不來，滿 3 天就好；`uvx` 用的套件站不提供上架時間時會一直起不來。要讓某一台例外，在設定頁那台伺服器的環境變數加 `UV_EXCLUDE_NEWER=false`（uvx）或 `NPM_CONFIG_MIN_RELEASE_AGE=0`（npx）。

更新到含 ADR-0396 的版本時（GHCR 與從原始碼跑的都一樣）：

- 從原始碼跑的人要重建映像（`docker compose up -d --build`）。只重啟的話，Proxy 與執行器的隔離程式對不上（審批卡原因 `kernel_outdated`），代理人的每一條指令都要人核准，直到重建。
- 映像約多 0.33 GB：多了無畫面的瀏覽器（Chromium）與操作它的 Playwright。這次後面每一層都會重做，第一次重建比較久。那一層有快取，要拿瀏覽器的新修補就用 `docker compose build --no-cache`。

從原始碼跑、用 git 更新到含 ADR-0290 的版本時，先執行 `git restore -- ToukaProxy/config/skills/system-mcp-dispatcher/SKILL.md ToukaProxy/config/skills/system-skill-dispatcher/SKILL.md` 再更新。這兩個檔改成 Proxy 啟動時產生、不進版控（ADR-0290）；本機內容和版控不同時（加過 MCP 伺服器、裝過技能），不先還原 git 會拒絕更新。更新後重啟一次，兩個檔會依本機設定產生回來。已經更新過的資料夾不用再跑；跑了只會顯示 `pathspec ... did not match`，沒有影響。

權限被改壞時（只有人核准、卡片寫「在 Touka 主容器內以檔案隔離執行」的指令做得到）：data、設定、`hf_cache` 讀不到時，先 `docker compose -f docker-compose.ghcr.yml stop touka-executor touka-heartbeat touka-proxy`（`touka-init` 執行時不能有人在寫資料），執行 `docker compose -f docker-compose.ghcr.yml run --rm touka-init`，再 `docker compose -f docker-compose.ghcr.yml start touka-proxy touka-heartbeat touka-executor`（容器自動重啟不會跑 `touka-init`。`touka-init` 不碰也不跟進：符號連結、FIFO、socket、多連結檔、setuid／setgid 的一般檔、帶延伸屬性的項目，以及 `data/personal_drive`、`data/mcp_servers` 裡各代理人或伺服器資料夾底下名稱是 `node_modules`、`.venv`、`venv`、`__pycache__`、`.git`、`dist`、`build`、`.tox`、`.mypy_cache`、`.next`、`target`、`vendor`、`.cache`、`coverage`、`out`、`.gradle`、`.terraform` 的資料夾（演化伺服器在 `data/mcp_servers/managed/<id>`，id 剛好是這些名稱時整個伺服器資料夾都不檢查）；結果的 `skipped` 會寫出各類件數。這些項目擁有者不對時（例如從主機複製進去的 `.git`、`vendor`）要自己改，Linux 主機上是 `sudo chown -R 1001:1001 <那個資料夾>`。照舊拒絕：四個掛載的根目錄、`data/personal_drive`、`data/mcp_servers` 本身是連結、不是資料夾、帶延伸屬性（例如 SELinux 標籤）或 setuid／setgid；還要補擁有者權限位元的 setgid 資料夾；檔名含反斜線；檔案總數超過 10 萬項或 64 層。根目錄本身的問題要改掛載或主機設定，其他要把那個項目刪掉或改名再重跑。見 ADR-0279）；`/app` 被鎖時 `docker compose -f docker-compose.ghcr.yml up -d --force-recreate touka-proxy`。`connections.json` 讀不到時修好之後約半分鐘自動恢復（有任何一條連線的網址是空的也算讀不到：在連線頁補上網址或刪掉那條再存檔；連線頁從 2026-06-18 起不收空網址，只有更早的檔、手改或匯入的設定快照會有）；`auth_policies.json` 或 `autonomy.json` 讀不到時修好再重啟 `touka-proxy`。`autonomy.json` 讀不到時，安全設定頁顯示的是暫代的最嚴值（每日 0 次、工具 1 輪、總量上限 0 元），這時**不要按存檔**：會用這些值蓋掉原檔（原本的審查員設定等也一起不見）、提示消失，之後代理人一直「已達總量上限」卻看不到原因；已經存了就從備份還原這個檔，或在安全設定頁逐項改回再存。

## 5. 子系統與開發入口

- [ToukaProxy](ToukaProxy/README.md)：核心映像，包含 Memory 與 Dispatch。
- [ToukaMemory](ToukaMemory/README.md)：同行程函式庫；沒有獨立安裝或 MCP server。
- [ToukaDispatch](ToukaDispatch/README.md)：由 Proxy supervisor 啟動；不新增獨立容器。
- [ToukaHeartbeat](ToukaHeartbeat/README.md)：排程服務。
- [ToukaChat](ToukaChat/README.md)：Web UI。
- [ToukaIDE](ToukaIDE/README.md)：VS Code 擴充，不是 runtime image。
- [ToukaLocal](ToukaLocal/README.md)：裝在使用者電腦上的小幫手，讓靈魂經固定動作碰你開放的資料夾（只有 Windows）；0.18.0 起，你開了租約之後，也能在你指定的資料夾裡跑程式（在隔離環境裡）。安裝用一行指令，只從 GitHub 官方頁面複製：<https://github.com/OtohaTouka/Touka/blob/main/ToukaLocal/README.md>（本機的副本代理人改得到）；以後要更新時，先更新 Touka，再到小幫手主視窗按「檢查更新」；0.9.0 和更早的沒有這個按鈕，照同一頁重新安裝。2026-11-16 起搬移與刪除可以照 Touka 的模式核准：要重新產生配對碼，並在小幫手勾「照 Touka 的模式核准」。

參考：[Compose up](https://docs.docker.com/reference/cli/docker/compose/up/)、[env_file 與版本前提](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/)。

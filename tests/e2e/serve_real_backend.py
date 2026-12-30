"""實際驗證用的後端：在 smoke 沙盒裡跑真的 Proxy，模型只連本機的假模型（ADR-0295）.

由 ``ToukaChat/e2e-real/global-setup.ts`` 啟動；檔名不符合 smoke 的自動 discovery。

- 沙盒與外連封鎖由 ``enable_smoke_sandbox`` 負責，必須在匯入任何 ``src`` 之前。
- 標準輸入關閉就正常結束：atexit 清沙盒、把外連違規變成非 0 結束碼，所以測試要看結束碼。
  帶 ``--sandbox-root`` 時沙盒由 harness 建、harness 清（可以帶 ``--resume`` 在同一個沙盒重開）。
"""

from __future__ import annotations

import argparse
import gc
import importlib
import json
import logging
import os
import socket
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "smoke"))

from lib.sandbox_env import enable_smoke_sandbox  # noqa: E402

HOST = "127.0.0.1"
# 每個頁面載入都會換一次 refresh token，預設上限（15 分鐘 30 次）不夠跑完整套；只放寬這個沙盒。
AUTH_RATE_LIMIT_MAX_FOR_E2E = "1000"
EXECUTOR_READY_FLAG = "executor-ready.flag"  # 由 ``e2e-real/lib/control.ts`` 放

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--api-port", type=int, required=True)
parser.add_argument("--fake-model-url", required=True)
parser.add_argument("--fake-model-api-key", required=True)
parser.add_argument("--web-origin", required=True)
parser.add_argument("--fake-mcp-port", type=int, required=True)
parser.add_argument("--heartbeat-token", required=True)
parser.add_argument("--reviewer-model", required=True)
# 重開後端（A2）：harness 建好、自己清的沙盒；第二次起帶 --resume，沙盒的設定不再洗，
# 但下面這幾個 e2e 自己的設定檔（連線、精選 MCP、MCP 伺服器、審查員模型）每次起都照樣重寫
parser.add_argument("--sandbox-root")
parser.add_argument("--resume", action="store_true")
args = parser.parse_args()

sandbox_root = Path(enable_smoke_sandbox("e2e_real", root=args.sandbox_root, resume=args.resume))
# 專用空間（ADR-0332）：放在這裡的專案才走得到審查員的新標準；沒有執行器，指令照樣跑不了
projects_dir = sandbox_root.resolve() / "workspace" / "touka-projects"
projects_dir.mkdir(parents=True, exist_ok=True)
# 排程服務的埠由系統給：不佔那五個固定的埠，重開時可以換（ADR-0295 決定 20）
heartbeat_socket = socket.create_server((HOST, 0))
os.environ.update(  # noqa: ENV_SSOT_VIOLATION - 沙盒建好之後、載入產品之前
    {
        # 沙盒預設關掉模型探索；假模型要靠它進選單，連線又只有本機假模型（ADR-0295）
        "ENABLE_DYNAMIC_MODELS": "true",
        "SECURE_COOKIES": "false",
        "UI_DEFAULT_URL": args.web_origin,
        # 後端只信任開在網頁埠的本機網頁（ADR-0337）；localhost 與 127.0.0.1 兩種名字都要能用
        "CHAT_PORT": str(urlsplit(args.web_origin).port),
        "AUTH_RATE_LIMIT_MAX": AUTH_RATE_LIMIT_MAX_FOR_E2E,
        # 排程服務和 Touka 共用這個權杖；要馬上叫醒靈魂時，測試自己帶它打喚醒端點
        "HEARTBEAT_TOKEN": args.heartbeat_token,
        "HEARTBEAT_EXTERNAL_URL": f"http://{HOST}:{heartbeat_socket.getsockname()[1]}",
        "API_BASE_URL": f"http://{HOST}:{args.api_port}",
        "TOUKA_PROJECTS_DIR": str(projects_dir),
    }
)
(sandbox_root / "config" / "connections.json").write_text(
    json.dumps(
        {
            "connections": [
                {
                    "id": "fake",
                    "name": "Fake",
                    "url": args.fake_model_url,
                    "apiKey": args.fake_model_api_key,
                    "provider": "custom",
                    "protocol": "openai",
                    "enabled": True,
                }
            ]
        }
    ),
    encoding="utf-8",
)
# 設定頁一打開就會讀精選 MCP 清單，清單不是空的就會去 npm 查下載量；沙盒裡不能連外。
(sandbox_root / "config" / "mcp_hub.json").write_text(json.dumps({"hub": []}), encoding="utf-8")
(sandbox_root / "config" / "server_config.json").write_text(
    json.dumps({"mcpServers": {"e2e": {"url": f"http://{HOST}:{args.fake_mcp_port}/mcp"}}}),
    encoding="utf-8",
)
# Auto 的審查員也用假模型（一律放行，ADR-0295 決定 13）：設定頁的審查員選單只收原生供應商的模型，
# 只能在載入產品之前改沙盒裡的設定。只有切到 Auto 的對話會送審。
autonomy_file = sandbox_root / "config" / "autonomy.json"
autonomy = json.loads(autonomy_file.read_text(encoding="utf-8"))
autonomy["auto_review"]["model"] = args.reviewer_model
autonomy_file.write_text(json.dumps(autonomy), encoding="utf-8")
sys.stdout.write(f"SANDBOX_ROOT={sandbox_root}\n")
sys.stdout.flush()

sys.path[:0] = [str(REPO_ROOT / "ToukaProxy"), str(REPO_ROOT / "ToukaMemory" / "src")]
sys.path.append(str(REPO_ROOT))

import fake_mcp_server  # noqa: E402
import proactor_close_fix  # noqa: E402
import uvicorn  # noqa: E402
from src.config import get_app_data_dir, get_config_dir  # noqa: E402
from src.main import app  # noqa: E402
from src.services.approval_stats import approval_stats  # noqa: E402
from src.services.isolation import project_binding  # noqa: E402
from src.services.isolation.status import isolation_monitor  # noqa: E402

for resolved in (Path(get_app_data_dir()), get_config_dir()):
    if not resolved.resolve().is_relative_to(sandbox_root):
        sys.exit(f"Refusing to serve: {resolved} is outside the sandbox {sandbox_root}")

# 從技能目錄安裝時不連 GitHub：下載來源換成假模型的 ``/_raw``（ADR-0074）。
# ``src.services.skill_service`` 裡還有一個同名的服務物件，要拿的是模組
fake_model_origin = "{0.scheme}://{0.netloc}".format(urlsplit(args.fake_model_url))
importlib.import_module("src.services.skill_service").RAW_GITHUB_BASE = f"{fake_model_origin}/_raw"

# 只看不改的指令免審（ADR-0371）只在執行器裡、有人在場時發生，這個沙盒沒有執行器，真的走不到：
# 先在沙盒的統計檔記一列，統計頁那一段才有東西可看（判斷本身由 pytest 與 Linux 整合測試驗）
approval_stats.record_auto_allow("execute_command", "readonly_command", skip=False)


# 這個沙盒沒有執行器，建新的專案資料夾要它（ADR-0395）：測試放了旗標檔才把「執行器準備好了」與
# 「清掉舊 HOME」當成功，平常照舊失敗。指令能不能跑不看這兩個，照樣跑不了；它們自己由單元測試與
# 容器檢查驗。
executor_flag = sandbox_root / EXECUTOR_READY_FLAG
real_issue = isolation_monitor.dedicated_executor_issue
real_wipe = project_binding.wipe_project_home


async def _wipe_or_pretend(name: str, project: Path) -> None:
    if not executor_flag.exists():
        await real_wipe(name, project)


isolation_monitor.dedicated_executor_issue = lambda: (
    None if executor_flag.exists() else real_issue()
)
project_binding.wipe_project_home = _wipe_or_pretend


# uvicorn 預設閒置 5 秒就關連線；測試兩次請求剛好隔 5 秒時，會拿正在關的連線送出
# （socket hang up）。Playwright 的連線整趟共用，所以要比整趟執行長（ADR-0295 決定 15）。
KEEP_ALIVE_S = 3600


# harness 的管線只留給這個行程。子行程（系統備份的腳本）也拿到同一條的話，Windows 上它一啟動就會等
# 下面那個執行緒讀完，備份永遠做不完。
stop_pipe = os.dup(sys.stdin.fileno())
os.dup2(os.open(os.devnull, os.O_RDONLY), sys.stdin.fileno())


def _stop_when_stdin_closes(server: uvicorn.Server) -> None:
    while os.read(stop_pipe, 1024):
        pass
    server.should_exit = True


proactor_close_fix.install()
fake_mcp_server.start_in_background(args.fake_mcp_port)

log_to_stderr = logging.StreamHandler(sys.stderr)
log_to_stderr.setLevel(logging.WARNING)
log_to_stderr.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
logging.getLogger().addHandler(log_to_stderr)

# 真的排程服務，設定檔在沙盒裡。紀錄的去處設好才匯入：它匯入時會設定自己的記錄檔（在 repo 裡），
# 已經有去處就不會。建立靈魂時 Touka 會先問它，所以要比 Touka 早起來
heartbeat = importlib.import_module("ToukaHeartbeat.awaken")
if not heartbeat.CONFIG_FILE.resolve().is_relative_to(sandbox_root):
    sys.exit(f"Refusing to serve: {heartbeat.CONFIG_FILE} is outside the sandbox {sandbox_root}")
fake_mcp_server.run_in_background(
    uvicorn.Server(uvicorn.Config(heartbeat.app, access_log=False, log_level="warning")),
    "Heartbeat",
    [heartbeat_socket],
)

uvicorn_server = uvicorn.Server(
    uvicorn.Config(
        app,
        host=HOST,
        port=args.api_port,
        access_log=False,
        timeout_keep_alive=KEEP_ALIVE_S,
    )
)
threading.Thread(target=_stop_when_stdin_closes, args=(uvicorn_server,), daemon=True).start()
uvicorn_server.run()
# 沙盒由 harness 清（帶 --sandbox-root 時；沒帶時由 atexit 清）；Windows 上開著的記錄檔與還沒回收的
# 資料庫連線會讓清除失敗，所以先關掉。
logging.shutdown()
gc.collect()
if not uvicorn_server.started:
    sys.exit("uvicorn did not start")

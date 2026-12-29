import { execFileSync, spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import {
  API_ORIGIN,
  API_PORT,
  BACKEND_LOG,
  CANARY_API_KEY,
  LOOPBACK,
  FAKE_MCP_PORT,
  FAKE_MODEL_ID,
  FAKE_MODEL_ORIGIN,
  REPO_ROOT,
  WEB_ORIGIN,
} from "./constants";

const START_TIMEOUT_MS = 240_000;
const STOP_TIMEOUT_MS = 60_000;
const FORCE_KILL_WAIT_MS = 10_000;
const POLL_MS = 500;
const PORT_FREE_TIMEOUT_MS = 30_000;
const IS_WINDOWS = process.platform === "win32";
const SANDBOX_MARKER = "SANDBOX_ROOT=";
const SANDBOX_PREFIX = "touka_smoke_e2e_real_";
// tests/network_guard.py 的 format_violations 開頭
const NETWORK_VIOLATION_MARK = "自動化測試企圖連到外部網路";

export interface RunningBackend {
  sandboxRoot: string;
  stop: () => Promise<void>;
  /** 同一個沙盒、同一組埠關掉再起（A2：Touka 中途重開）；記憶體裡的狀態都會不見。`kill`：不等它收尾。 */
  restart: (kill?: boolean) => Promise<void>;
}

function venvPython(): string {
  return path.join(REPO_ROOT, ".venv", ...(IS_WINDOWS ? ["Scripts", "python.exe"] : ["bin", "python"]));
}

/** 只接受系統暫存裡、這個環境自己建的資料夾；其他值一律不用，更不會刪。 */
function checkedSandboxRoot(raw: string): string {
  const root = fs.realpathSync(raw);
  const inTemp = path.dirname(root) === fs.realpathSync(os.tmpdir());
  if (!inTemp || !path.basename(root).startsWith(SANDBOX_PREFIX)) {
    throw new Error(`Backend reported an unexpected sandbox root: ${root}`);
  }
  return root;
}

function forceKill(child: ChildProcessWithoutNullStreams): void {
  if (child.pid === undefined) return;
  try {
    if (IS_WINDOWS) execFileSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    else process.kill(-child.pid, "SIGKILL");
  } catch {
    // 已經結束了
  }
}

async function closedWithin(closed: Promise<number | null>, timeoutMs: number): Promise<number | null | "timeout"> {
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<"timeout">((resolve) => {
    timer = setTimeout(() => resolve("timeout"), timeoutMs);
  });
  try {
    return await Promise.race([closed, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

function endLog(log: fs.WriteStream): Promise<void> {
  return new Promise((resolve) => log.end(resolve));
}

function removeSandbox(sandboxRoot: string): void {
  fs.rmSync(sandboxRoot, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 });
}

/** 結束碼不是 0 時帶出原因：網路防護在結束前才印這段，有這段才算證明是外連。 */
function nonZeroExitReason(): string {
  const log = fs.readFileSync(BACKEND_LOG, "utf8");
  const start = log.indexOf(NETWORK_VIOLATION_MARK);
  return start >= 0 ? log.slice(start).trim() : `no external network attempt in the log; see ${BACKEND_LOG}`;
}

async function waitForHealth(child: ChildProcessWithoutNullStreams): Promise<void> {
  const deadline = Date.now() + START_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`Backend exited with ${child.exitCode}; see ${BACKEND_LOG}`);
    try {
      // eslint-disable-next-line no-restricted-globals -- 測試直接打後端，沒有前端的 fetchTouka
      if ((await fetch(`${API_ORIGIN}/health`)).ok) return;
    } catch {
      // 還沒起來
    }
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
  throw new Error(`Backend did not become healthy; see ${BACKEND_LOG}`);
}
/** 埠空出來才重開（Windows 上關掉的埠可能要一下子才放）。 */
async function waitPortFree(port: number): Promise<void> {
  const deadline = Date.now() + PORT_FREE_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const free = await new Promise<boolean>((resolve) => {
      const probe = net.createServer();
      probe.once("error", () => resolve(false));
      probe.listen(port, LOOPBACK, () => probe.close(() => resolve(true)));
    });
    if (free) return;
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
  throw new Error(`Port ${port} was not freed after the backend stopped`);
}

/** 跑著的一個後端行程：子行程、它結束的 promise、記錄檔、它印出的沙盒路徑。 */
interface Process {
  child: ChildProcessWithoutNullStreams;
  closed: Promise<number | null>;
  log: fs.WriteStream;
  sandboxLine: Promise<string>;
}

/**
 * 沙盒由這裡建、這裡清（A2：重開後端要沿用同一個沙盒），後端只在裡面寫。
 * 第一次起截斷記錄檔；重開帶 `--resume`、記錄檔接著寫（本機重跑時上一輪的紀錄才不會混進來）。
 */
function launch(heartbeatToken: string, sandboxRoot: string, resume: boolean): Process {
  const script = path.join(REPO_ROOT, "tests", "e2e", "serve_real_backend.py");
  const child = spawn(
    venvPython(),
    [
      script,
      "--api-port", String(API_PORT),
      "--fake-model-url", `${FAKE_MODEL_ORIGIN}/v1`,
      "--fake-model-api-key", CANARY_API_KEY,
      "--web-origin", WEB_ORIGIN,
      "--fake-mcp-port", String(FAKE_MCP_PORT),
      "--heartbeat-token", heartbeatToken,
      "--reviewer-model", FAKE_MODEL_ID,
      "--sandbox-root", sandboxRoot,
      ...(resume ? ["--resume"] : []),
    ],
    {
      cwd: path.join(REPO_ROOT, "ToukaProxy"),
      detached: !IS_WINDOWS,
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        PYTHONUNBUFFERED: "1",
        // 靈魂自己寫的工具會真的跑 pip。網路防護管不到子行程，而 pip 就算沒東西要裝也會去 PyPI
        // 查自己有沒有新版；設了這個就完全不連，要下載的套件直接失敗
        PIP_NO_INDEX: "1",
      },
    },
  );
  const closed = new Promise<number | null>((resolve) => child.once("close", resolve));
  const log = fs.createWriteStream(BACKEND_LOG, { flags: resume ? "a" : "w" });
  // 記錄檔出問題不蓋掉測試結果，但要看得到；強制結束後才到的輸出直接丟掉
  log.on("error", (error) => console.error(`Cannot write ${BACKEND_LOG}: ${error.message}`));
  const writeLog = (data: Buffer) => {
    if (!log.writableEnded) log.write(data);
  };
  child.stderr.on("data", writeLog);
  const sandboxLine = new Promise<string>((resolve, reject) => {
    let seen = "";
    void closed.then((code) => reject(new Error(`Backend exited with ${code}; see ${BACKEND_LOG}`)));
    child.stdout.on("data", (data: Buffer) => {
      writeLog(data);
      seen += data.toString("utf8");
      const line = seen.split(/\r?\n/).find((text) => text.startsWith(SANDBOX_MARKER));
      if (line) resolve(line.slice(SANDBOX_MARKER.length));
    });
  });
  return { child, closed, log, sandboxLine };
}

/** 等它印出沙盒路徑（要是給它的那個）、health 通過；失敗就強制結束、關記錄檔，丟出原因。 */
async function ready(running: Process, sandboxRoot: string): Promise<void> {
  try {
    if (checkedSandboxRoot(await running.sandboxLine) !== sandboxRoot) {
      throw new Error(`Backend used a different sandbox than ${sandboxRoot}`);
    }
    await waitForHealth(running.child);
  } catch (error) {
    forceKill(running.child);
    await closedWithin(running.closed, FORCE_KILL_WAIT_MS);
    await endLog(running.log);
    throw error;
  }
}

/**
 * 正常結束靠關掉標準輸入：後端把外連違規變成非 0 結束碼，所以這裡看結束碼。
 * 等 close 不是 exit：輸出讀完才關記錄檔，違規訊息才不會漏掉。逾時才強制結束，此時算失敗。
 * 沙盒不在這裡刪：重開要沿用；整個結束時由 `stop` 刪。
 */
async function stopProcess(running: Process): Promise<void> {
  running.child.stdin.end();
  const code = await closedWithin(running.closed, STOP_TIMEOUT_MS);
  if (code === "timeout") {
    forceKill(running.child);
    await closedWithin(running.closed, FORCE_KILL_WAIT_MS);
    await endLog(running.log);
    throw new Error(`Backend did not stop in time; see ${BACKEND_LOG}`);
  }
  await endLog(running.log);
  if (code !== 0) throw new Error(`Backend exited with ${code}: ${nonZeroExitReason()}`);
}

/**
 * 直接砍掉：心跳在跑時正常結束會一直等它做完，真的 Docker 等 10 秒就是這樣砍。
 * 外連違規在正常結束前才印，砍掉的這一段看不到（還是連不出去）。
 */
async function killProcess(running: Process): Promise<void> {
  forceKill(running.child);
  const code = await closedWithin(running.closed, FORCE_KILL_WAIT_MS);
  await endLog(running.log);
  if (code === "timeout") throw new Error(`Backend could not be killed; see ${BACKEND_LOG}`);
}

export async function startBackend(heartbeatToken: string): Promise<RunningBackend> {
  const sandboxRoot = checkedSandboxRoot(fs.mkdtempSync(path.join(os.tmpdir(), SANDBOX_PREFIX)));
  let current = launch(heartbeatToken, sandboxRoot, false);
  try {
    await ready(current, sandboxRoot);
  } catch (error) {
    try {
      removeSandbox(sandboxRoot);
    } catch (cleanupError) {
      throw new AggregateError([error, cleanupError], "Backend failed to start and its sandbox was not removed");
    }
    throw error;
  }
  const restart = async (kill = false) => {
    await (kill ? killProcess(current) : stopProcess(current));
    await waitPortFree(API_PORT);
    await waitPortFree(FAKE_MCP_PORT);
    current = launch(heartbeatToken, sandboxRoot, true);
    await ready(current, sandboxRoot);
  };
  const stop = async () => {
    try {
      if (current.child.exitCode === null && current.child.signalCode === null) await stopProcess(current);
    } finally {
      removeSandbox(sandboxRoot);
    }
  };
  return { sandboxRoot, stop, restart };
}

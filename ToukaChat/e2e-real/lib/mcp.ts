import { expect, type TestInfo } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import type { McpServerStatus } from "@/lib/types";
import { mcpServers, restartMcp } from "./api";
import { BACKEND_LOG, FAKE_MCP_ORIGIN, MCP_LOST_LOG_LINE, MCP_RECONNECTS_LOG, MCP_SERVER } from "./constants";

// MCP 連線斷了，產品不會自己重連（ADR-0295 決定 15）：一次斷線會讓之後所有用 MCP 的測試一起紅。
// 用 MCP 的測試開頭先確認連線；只有「確實是連線斷了」才重連並留紀錄，其他狀態一律讓測試失敗。

const SWITCH_URL = `${FAKE_MCP_ORIGIN}/control/abort-next`;
const LOST_WAIT_MS = 15_000;
const LOG_POLL_MS = 200;
const LOG_POLL_ATTEMPTS = 25;

type ReconnectKind = "reconnect" | "cleanup";

interface ReconnectRecord {
  kind: ReconnectKind;
  /** 重連時 backend.log 已有幾行斷線紀錄：之後再多出來的才是新的斷線。 */
  lostLinesSeen: number;
  file: string;
  test: string;
  status: string;
  lastError: string | null;
  /** 重啟端點回的結果（restarted 才算成功）。 */
  restart: string;
}

async function switchCall(method: "GET" | "POST" | "DELETE", query = ""): Promise<{ armed: boolean }> {
  // eslint-disable-next-line no-restricted-globals -- 問的是測試自己的假 MCP 伺服器
  const response = await fetch(SWITCH_URL + query, { method });
  if (!response.ok) throw new Error(`${method} ${SWITCH_URL} returned ${response.status}`);
  return (await response.json()) as { armed: boolean };
}

/** 斷線開關：下一個帶 id 的 MCP 請求在回應前硬斷；給 `rpcMethod` 時只斷那一種。 */
export async function armMcpAbort(rpcMethod?: string): Promise<void> {
  await switchCall("POST", rpcMethod ? `?method=${encodeURIComponent(rpcMethod)}` : "");
}

export async function mcpAbortArmed(): Promise<boolean> {
  return (await switchCall("GET")).armed;
}

async function disarmMcpAbort(): Promise<void> {
  await switchCall("DELETE");
}

/** 產品在 backend.log 記了幾次這台 MCP 斷線。 */
export function mcpLostLines(): number {
  return fs.readFileSync(BACKEND_LOG, "utf8").split(MCP_LOST_LOG_LINE).length - 1;
}

function reconnectRecords(): ReconnectRecord[] {
  if (!fs.existsSync(MCP_RECONNECTS_LOG)) return [];
  return fs
    .readFileSync(MCP_RECONNECTS_LOG, "utf8")
    .split("\n")
    .filter(Boolean)
    .map((line) => JSON.parse(line) as ReconnectRecord);
}

/** 已經處理過的斷線行數（上一次重連時看到的）。 */
function lostLinesHandled(): number {
  return Math.max(0, ...reconnectRecords().map((record) => record.lostLinesSeen));
}

async function e2eStatus(token: string): Promise<McpServerStatus> {
  const servers = await mcpServers(token);
  const found = servers.find((server) => server.name === MCP_SERVER);
  // 端點出錯時回空清單：不能當成「狀態不對」去重連
  if (!found) throw new Error(`MCP server ${MCP_SERVER} is not listed: ${JSON.stringify(servers)}`);
  return found;
}

/** 單次健康檢查可能剛好出錯（例如逾時）：error 先重查一次再判斷。 */
async function settledStatus(token: string): Promise<McpServerStatus> {
  const first = await e2eStatus(token);
  return first.status === "error" ? e2eStatus(token) : first;
}

/** 有沒有還沒處理的斷線紀錄（紀錄寫進 backend.log 要一點時間，等一下再判斷）。 */
async function hasUnhandledLoss(): Promise<boolean> {
  const handled = lostLinesHandled();
  for (let attempt = 0; attempt < LOG_POLL_ATTEMPTS; attempt++) {
    if (mcpLostLines() > handled) return true;
    await new Promise((resolve) => setTimeout(resolve, LOG_POLL_MS));
  }
  return false;
}

async function restartAndRecord(
  token: string,
  testInfo: TestInfo,
  before: McpServerStatus,
  kind: ReconnectKind,
): Promise<void> {
  const lostLinesSeen = mcpLostLines();
  const result = await restartMcp(token, MCP_SERVER);
  const record: ReconnectRecord = {
    kind,
    lostLinesSeen,
    file: path.basename(testInfo.file),
    test: testInfo.titlePath.join(" › "),
    status: before.status,
    lastError: before.last_error ?? null,
    restart: result.status,
  };
  fs.appendFileSync(MCP_RECONNECTS_LOG, `${JSON.stringify(record)}\n`);
  process.stderr.write(`[e2e-real] MCP ${kind}: ${JSON.stringify(record)}\n`);
  testInfo.annotations.push({ type: "mcp-reconnected", description: `${kind}: ${before.last_error ?? before.status}` });
  if (result.status !== "restarted") throw new Error(`MCP restart returned ${JSON.stringify(result)}`);
  const after = await settledStatus(token);
  if (after.status !== "connected") throw new Error(`MCP ${MCP_SERVER} is still ${JSON.stringify(after)} after restart`);
}

/**
 * 用 MCP 的測試開頭呼叫。連著就不做事；確實是連線斷了（backend.log 多了斷線紀錄而且狀態是 error）才重連並留紀錄；
 * 開機就沒連上、斷路器開著、其他錯誤，一律讓測試失敗，不蓋掉產品真的出問題。需要管理員權杖。
 */
export async function ensureMcpConnected(token: string, testInfo: TestInfo): Promise<void> {
  const before = await settledStatus(token);
  if (before.status === "connected") return;
  if (before.status !== "error" || !(await hasUnhandledLoss())) {
    const failedRestart = reconnectRecords().findLast((record) => record.restart !== "restarted");
    const hint = failedRestart ? `; an earlier restart failed: ${JSON.stringify(failedRestart)}` : "";
    throw new Error(`MCP ${MCP_SERVER} is not usable and did not lose its connection: ${JSON.stringify(before)}${hint}`);
  }
  await restartAndRecord(token, testInfo, before, "reconnect");
}

/** 等產品確實判定失聯：backend.log 比 `linesBefore` 多一行斷線紀錄，而且再查兩次都是 error。 */
export async function waitForMcpLost(token: string, linesBefore: number): Promise<void> {
  await expect.poll(mcpLostLines, { timeout: LOST_WAIT_MS }).toBeGreaterThan(linesBefore);
  expect((await e2eStatus(token)).status).toBe("error");
  expect((await e2eStatus(token)).status).toBe("error");
}

/** 斷在健康檢查：設開關、打一次健康檢查（list_tools），確認開關用掉了、產品判定失聯。失敗時先解除開關再報錯。 */
export async function breakMcpViaHealthCheck(token: string): Promise<void> {
  const linesBefore = mcpLostLines();
  await armMcpAbort();
  try {
    await mcpServers(token);
    expect(await mcpAbortArmed()).toBe(false);
    await waitForMcpLost(token, linesBefore);
  } catch (error) {
    await disarmMcpAbort();
    throw error;
  }
}

/** 收尾：解除開關；還沒連上就盡力重啟一次。失敗只記錄、不丟錯，不蓋掉測試原本的失敗原因。 */
export async function cleanUpMcp(token: string, testInfo: TestInfo): Promise<void> {
  try {
    await disarmMcpAbort();
    const status = await e2eStatus(token);
    if (status.status === "connected") return;
    // 先等斷線紀錄寫進 backend.log，記下的行數才不會少算（少算時之後別的錯誤會被當成斷線）
    if (status.status === "error") await hasUnhandledLoss();
    await restartAndRecord(token, testInfo, status, "cleanup");
  } catch (error) {
    process.stderr.write(`[e2e-real] MCP cleanup failed: ${String(error)}\n`);
  }
}

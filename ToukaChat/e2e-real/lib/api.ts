import path from "node:path";
import type {
  ApprovalStatsResponse, AutonomyConfig, AwayPermitStatus, HeartbeatSchedule, LocalFolderPage, McpServerStatus, ScheduleView, SessionActivity,
  WaitingListResponse,
} from "@/lib/types";
import type { components } from "@/types/api";
import {
  API_ORIGIN,
  ENV_EMAIL,
  ENV_HEARTBEAT_TOKEN,
  ENV_PASSWORD,
  ENV_SANDBOX_ROOT,
  FAKE_MODEL_ID,
  MCP_TOOL,
  SOUL_ID,
  WEB_ORIGIN,
} from "./constants";

type ProjectPlaceView = components["schemas"]["ProjectPlaceView"];

export interface HookRunRow {
  at: number;
  event: string;
  hook: string;
  hook_type: string;
  outcome: string;
  detail: string | null;
  incognito: boolean;
}

async function send(
  method: string, url: string, token: string | null, body?: unknown, headers: Record<string, string> = {},
): Promise<{ text: string; headers: Headers }> {
  // eslint-disable-next-line no-restricted-globals -- 測試直接打後端，沒有前端的 fetchTouka
  const response = await fetch(API_ORIGIN + url, {
    method,
    headers: {
      "content-type": "application/json",
      // 寫入端點查 CSRF Origin；前端來源是後端信任的 UI_DEFAULT_URL
      origin: WEB_ORIGIN,
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) throw new Error(`${method} ${url} returned ${response.status}: ${text.slice(0, 300)}`);
  return { text, headers: response.headers };
}

async function call<T>(method: string, url: string, token: string | null, body?: unknown): Promise<T> {
  const { text } = await send(method, url, token, body);
  return (text ? JSON.parse(text) : {}) as T;
}

export async function login(email: string, password: string): Promise<string> {
  const body = await call<{ access_token: string }>("POST", "/v1/auth/login", null, { email, password });
  return body.access_token;
}

/** 這個帳號在 global-setup 準備好。每次登入都算一處裝置（ADR-0334，每帳號最多 10 處，超過時最久沒用的那處要重新登入）。 */
export function adminLogin(): Promise<string> {
  return login(process.env[ENV_EMAIL] ?? "", process.env[ENV_PASSWORD] ?? "");
}

/** 把沙盒的一次性管理員密碼換成這次產生的密碼。 */
export async function replaceInitialPassword(email: string, current: string, next: string): Promise<void> {
  const token = await login(email, current);
  await call("POST", "/v1/auth/change-password", token, { current_password: current, new_password: next });
}

export const SOUL_TOOLS = ["read", "write", "list", "ask_user", "dispatch_subagent", "mission_tools", MCP_TOOL];

/**
 * 新靈魂預設 Base 沒有工具，要指定 Owner 才看得到工具。工具清單有 `mission_tools` 時派子代理走背景，
 * 沒有就等它做完。
 */
export async function createSoul(
  token: string, soulId: string = SOUL_ID, tools: readonly string[] = SOUL_TOOLS, model: string = FAKE_MODEL_ID,
): Promise<void> {
  await call("POST", "/v1/souls", token, {
    agent_id: soulId,
    name: soulId,
    persona: "實際驗證用",
    config: { base_model: model, enabled_tools: tools },
  });
  const identity = await call<{ agent_overrides?: Record<string, unknown> }>("GET", "/v1/identity", token);
  await call("POST", "/v1/identity", token, {
    ...identity,
    agent_overrides: {
      ...identity.agent_overrides,
      [soulId]: { role: "Owner", capabilities: ["heartbeat_awakening"] },
    },
  });
}

/** 建一個只有說明的技能；附檔用 `writeSkillFile` 放。 */
export async function saveSkill(adminToken: string, id: string, description: string, instructions: string): Promise<void> {
  await call("POST", "/v1/skills", adminToken, { id, name: id, description, system_prompt: instructions });
}

/** 刪掉技能；沒有這個技能也不會出錯。 */
export async function removeSkill(adminToken: string, id: string): Promise<void> {
  await call("DELETE", `/v1/skills/${id}`, adminToken);
}

/** 新帳號（沒說就是一般帳號），擁有這些靈魂。回傳帳號 ID。 */
export async function createUser(
  adminToken: string, email: string, password: string, ownedAgents: string[], role: "normal" | "admin" = "normal",
): Promise<string> {
  const user = await call<{ id: string }>("POST", "/v1/admin/users", adminToken, { email, password, role });
  await call("PATCH", `/v1/admin/users/${user.id}`, adminToken, { owned_agents: ownedAgents });
  return user.id;
}

export interface ChatSeed {
  id: string;
  title: string;
  agentId?: string;
  updatedAt?: number;
  projectId?: string;
  /** 對話樹；不給就是空的。 */
  messages?: { messages: Record<string, unknown>; currentId: string | null };
}

/** 直接建好一段對話，不經畫面：要先拿到「還不存在」的版本才存得進去。 */
export async function createChat(token: string, chat: ChatSeed): Promise<void> {
  const snapshot = await call<{ revision: string }>("GET", `/v1/ui/sessions/${chat.id}?snapshot=true`, token);
  await call("POST", `/v1/ui/sessions/${chat.id}`, token, {
    id: chat.id,
    title: chat.title,
    messages: chat.messages ?? { messages: {}, currentId: null },
    updatedAt: chat.updatedAt ?? 1,
    agent_id: chat.agentId,
    project_id: chat.projectId,
    revision: snapshot.revision,
  });
}

export async function setChatHome(token: string, sessionId: string, agentId: string): Promise<void> {
  await call("POST", "/v1/ui/sessions/set_home", token, { session_id: sessionId, agent_id: agentId, is_home: true });
}

/** 換工作區的位置（只有管理員），回傳原本的；用完要換回去，後端是整批案例共用的。 */
export async function switchWorkspace(adminToken: string, root: string): Promise<string> {
  const before = await call<{ workspace_root: string }>("GET", "/v1/ui/settings/workspace", adminToken);
  await call("POST", "/v1/ui/settings/workspace", adminToken, { workspace_root: root });
  return before.workspace_root;
}

/** 根目錄放沙盒裡（`folder` 是沙盒裡的資料夾名，或另外建的暫存資料夾的完整路徑）：相對路徑會落到後端的工作目錄。 */
export async function createProject(token: string, id: string, name: string, folder = "e2e-real-project"): Promise<void> {
  const sandboxRoot = process.env[ENV_SANDBOX_ROOT];
  if (!sandboxRoot) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  await call("POST", "/v1/ui/projects/save", token, {
    id,
    name,
    root_path: path.resolve(sandboxRoot, folder),
    description: "實際驗證用",
  });
}

/** 只刪登記，資料夾不動。 */
export async function deleteProject(token: string, id: string): Promise<void> {
  await call("DELETE", `/v1/ui/projects/${encodeURIComponent(id)}`, token);
}

/** 設定頁看到的：小幫手開放了哪些資料夾、這一版做得到什麼。 */
export function localFolders(token: string): Promise<LocalFolderPage> {
  return call("GET", "/v1/local-bridge/folders", token);
}

/** 改既有專案的資料夾在哪裡（ADR-0378）：你電腦上開放中的這幾個（第一個是主要的），或沙盒裡的 `touka`。 */
export async function placeProject(
  token: string, id: string, name: string, to: { computer: string[] } | { touka: string },
): Promise<{ still_stopping: number; unseen: boolean }> {
  const { seen } = await call<ProjectPlaceView>("GET", `/v1/ui/projects/${id}/place`, token);
  if ("touka" in to) {
    const root = path.resolve(process.env[ENV_SANDBOX_ROOT] ?? "", to.touka);
    return call("POST", "/v1/ui/projects/save", token, { id, name, root_path: root, place: { seen, to: "touka" } });
  }
  const { folders } = await localFolders(token);
  const chosen = to.computer.map((folder) => folders?.find((one) => one.name === folder)?.id ?? `${folder} is not open`);
  return call("POST", "/v1/ui/projects/save", token, {
    id, name, root_path: "", place: { seen, to: "computer", folders: chosen, main: chosen[0] },
  });
}

/** 產品看到的 MCP 伺服器狀態；每次會對連著的伺服器做一次健康檢查（list_tools）。 */
export async function mcpServers(token: string): Promise<McpServerStatus[]> {
  return (await call<{ servers: McpServerStatus[] }>("GET", "/v1/mcp/list", token)).servers;
}

/** 設定頁的「重新啟動」；`status` 是 restarted、failed、busy 或 waiting。 */
export function restartMcp(token: string, name: string): Promise<{ status: string; server: McpServerStatus | null }> {
  return call("POST", `/v1/mcp/${name}/restart`, token);
}

/** 照現在的連線設定重讀模型清單：直接改過沙盒的 ``connections.json`` 之後用。 */
export async function refreshModels(token: string): Promise<void> {
  await call("POST", "/v1/models/refresh", token);
}

/** 刪掉一台 MCP 伺服器，和設定頁一樣整份存回去；後端會把其他的重新連上。沒有這台就不動。 */
export async function removeMcpServer(token: string, name: string): Promise<void> {
  const { mcpServers: servers } = await call<{ mcpServers: Record<string, unknown> }>("GET", "/v1/mcp/ui/config", token);
  if (!(name in servers)) return;
  const kept = Object.fromEntries(Object.entries(servers).filter(([each]) => each !== name));
  await call("POST", "/v1/mcp/ui/config", token, { mcpServers: kept });
}

export async function disableHooks(token: string): Promise<void> {
  const current = await call<{ health: { revision: string | null } }>("GET", "/v1/hooks", token);
  await call("PUT", "/v1/hooks", token, {
    config: { enabled: false, hooks: {} },
    revision: current.health.revision,
  });
}

export async function hooksEnabled(token: string): Promise<boolean> {
  const body = await call<{ config: { enabled: boolean } }>("GET", "/v1/hooks", token);
  return body.config.enabled;
}

/** 一輪的花費上限（ADR-0372）：整份設定讀回來只換這一段。 */
export async function setTurnCap(token: string, cap: { enabled: boolean; max_cost_usd: number }): Promise<void> {
  const current = await call<object>("GET", "/v1/autonomy", token);
  await call("POST", "/v1/autonomy", token, { ...current, turn_cap: cap });
}

/** 「少按卡」的一個開關（ADR-0370）；整份設定讀回來只換這一欄。 */
export async function setRelaxation(token: string, key: keyof NonNullable<AutonomyConfig["relaxations"]>, on: boolean): Promise<void> {
  const current = await autonomyConfig(token);
  await call("POST", "/v1/autonomy", token, { ...current, relaxations: { ...current.relaxations, [key]: on } });
}

/** 離開許可的開關與名單（ADR-0374）；整份設定讀回來只換這一段。 */
export async function setAwayPermit(token: string, config: NonNullable<AutonomyConfig["away_permit"]>): Promise<void> {
  const current = await call<object>("GET", "/v1/autonomy", token);
  await call("POST", "/v1/autonomy", token, { ...current, away_permit: config });
}

/** 這段對話能不能開離開許可，和目前或上一張（ADR-0374）。 */
export function awayPermit(token: string, sessionId: string): Promise<AwayPermitStatus> {
  return call("GET", `/v1/ui/sessions/${encodeURIComponent(sessionId)}/away-permit`, token);
}

export async function waitingItems(token: string, sessionId: string): Promise<WaitingListResponse["items"]> {
  return (await call<WaitingListResponse>("GET", `/v1/ui/sessions/${encodeURIComponent(sessionId)}/waiting`, token)).items;
}

export async function setSlidingWindow(token: string, config: object): Promise<void> {
  await call("POST", "/v1/system/sliding_window", token, config);
}

const SCHEDULES = "/v1/heartbeat/schedules";

/** 排程服務裡現在的清單，和存、刪都要帶的版本號。 */
export async function readSchedules(token: string): Promise<{ rows: ScheduleView[]; revision: string }> {
  const { text, headers } = await send("GET", SCHEDULES, token);
  return { rows: JSON.parse(text) as ScheduleView[], revision: headers.get("etag") ?? "" };
}

/** 把清單換成這幾筆。排程服務是真的，到點會叫醒靈魂：測試完用空的清掉。 */
export async function setSchedules(token: string, rows: HeartbeatSchedule[]): Promise<void> {
  let now = await readSchedules(token);
  while (now.rows.length > 0) {
    await send("DELETE", `${SCHEDULES}/${encodeURIComponent(now.rows[0].id ?? "")}`, token, undefined, { "if-match": now.revision });
    now = await readSchedules(token);
  }
  for (const row of rows) {
    await send("POST", SCHEDULES, token, row, { "if-match": (await readSchedules(token)).revision });
  }
}

/** 排程服務喚醒靈魂時打的端點；要馬上叫醒時測試自己打，不等到點。權杖由 global-setup 產生。 */
export async function awakenSoul(initPrompt: string, sessionMode: "independent" | "home" = "independent", pulseCount = 1): Promise<void> {
  await call("POST", "/v1/heartbeat/awaken", null, {
    token: process.env[ENV_HEARTBEAT_TOKEN] ?? "",
    agent_id: SOUL_ID,
    pulse_count: pulseCount,
    session_mode: sessionMode,
    init_prompt: initPrompt,
  });
}

/** 喚醒指定的靈魂；要等它跑完用 waitForFinished。回傳不等背景工作結束：`deferred` 是等那段對話的一輪收尾再跑（ADR-0393）。 */
export async function awakenSoulOf(agentId: string, options: { pulseCount?: number; sessionId?: string; initPrompt?: string } = {}): Promise<{ status: string; session_id: string }> {
  return call("POST", "/v1/heartbeat/awaken", null, {
    token: process.env[ENV_HEARTBEAT_TOKEN] ?? "",
    agent_id: agentId,
    pulse_count: options.pulseCount ?? 1,
    session_mode: "independent",
    init_prompt: options.initPrompt ?? "實際驗證：心跳",
    ...(options.sessionId ? { session_id: options.sessionId } : {}),
  });
}

/**
 * 排程到點時排程服務送的那一份（ADR-0398）；`dueAt` 是原定時間（毫秒），同一次再送就給一樣的。
 * `noted` 是「記下了這一次」的標頭。
 */
export async function fireSchedule(one: HeartbeatSchedule, dueAt: number): Promise<{ status: string; noted: string | null }> {
  const { mode, interval_minutes, daily_times, weekdays, once_datetime } = one;
  const when = { interval: { interval_minutes, mode }, daily: { daily_times, mode, weekdays }, once: { mode, once_datetime } }[mode];
  const { text, headers } = await send("POST", "/v1/heartbeat/awaken", null, {
    token: process.env[ENV_HEARTBEAT_TOKEN] ?? "",
    agent_id: one.agent_id,
    pulse_count: one.pulse_count,
    init_prompt: one.init_prompt,
    security_level: one.security_level,
    session_mode: one.session_mode,
    session_id: one.session_id,
    trigger: "schedule",
    schedule_mode: mode,
    schedule_id: one.id,
    due_at: dueAt,
    when: JSON.stringify(when),
  });
  return { status: (JSON.parse(text) as { status: string }).status, noted: headers.get("x-touka-schedule-run") };
}

/** 自主行為設定（生效中的值，ADR-0370）。 */
export function autonomyConfig(token: string): Promise<AutonomyConfig> {
  return call("GET", "/v1/autonomy", token);
}

/** 核准卡統計（ADR-0355，只給人類管理員）。 */
export function approvalStats(token: string): Promise<ApprovalStatsResponse> {
  return call("GET", "/v1/stats/approvals?days=7", token);
}

/** 某個分類碼的次數；沒有這一列算 0。 */
export function countOf(rows: { code: string; count: number }[], code: string): number {
  return rows.find((row) => row.code === code)?.count ?? 0;
}

export function sessionActivity(token: string, since?: number): Promise<SessionActivity> {
  return call("GET", `/v1/ui/activity${since === undefined ? "" : `?since=${since}`}`, token);
}

/** 等這段對話的心跳結束（查結束紀錄，不靠畫面）。`since`：只看這之後結束的。 */
export async function waitForFinished(token: string, sessionId?: string, since = 0): Promise<SessionActivity["finished"][number]> {
  for (let attempt = 0; attempt < 120; attempt++) {
    const { finished } = await sessionActivity(token, since);
    const match = finished.find((row) => !sessionId || row.session_id === sessionId);
    if (match) return match;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`heartbeat did not finish: ${sessionId ?? "any"}`);
}

/** 另一個裝置改了標題。 */
export async function retitleChat(token: string, sessionId: string, title: string): Promise<void> {
  const snapshot = await call<{ revision: string; session: { messages: unknown; updatedAt: number; agent_id: string } }>(
    "GET",
    `/v1/ui/sessions/${sessionId}?snapshot=true`,
    token,
  );
  await call("POST", `/v1/ui/sessions/${sessionId}`, token, {
    id: sessionId,
    title,
    messages: snapshot.session.messages,
    updatedAt: snapshot.session.updatedAt,
    agent_id: snapshot.session.agent_id,
    revision: snapshot.revision,
  });
}

/** 中途換靈魂：和畫面上換一樣，存整段、只改綁的靈魂。 */
export async function changeSoul(token: string, sessionId: string, agentId: string): Promise<void> {
  const { revision, session } = await savedSnapshot(token, sessionId);
  await call("POST", `/v1/ui/sessions/${sessionId}`, token, { ...session, agent_id: agentId, revision });
}

/** 舊終端通道的紀錄（技能安裝、演化部署的視窗也記在這裡）；只收人類管理員，只掛在根路徑。 */
export async function terminalHistory(adminToken: string): Promise<Record<string, unknown>[]> {
  return (await call<{ history: Record<string, unknown>[] }>("GET", "/terminal/history", adminToken)).history;
}

/** 替技能安裝視窗按拒絕：視窗的「下次再說」只關視窗，後端會照舊等到逾時。 */
export async function rejectTerminalApproval(adminToken: string, execId: string): Promise<void> {
  await call("POST", `/terminal/reject/${execId}`, adminToken);
}

/** 另一個裝置按了停止。 */
export async function stopChat(token: string, sessionId: string): Promise<void> {
  const { state } = await call<{ state: { stream_id: string } | null }>("GET", `/v1/ui/sessions/${sessionId}/stream/state`, token);
  await call("POST", `/v1/ui/sessions/${sessionId}/stop${state ? `?stream_id=${state.stream_id}` : ""}`, token);
}

export interface SavedMessage {
  id: string;
  parentId?: string | null;
  childrenIds?: string[];
  role: string;
  content?: string;
  steps?: unknown[];
  timestamp?: number;
  generationFailed?: boolean;
  origin?: string;
  name?: string;
  interrupted?: boolean;
  endedBy?: string;
}

/** 存檔裡這段對話的訊息節點（不是畫面上的）。 */
export async function savedMessages(token: string, sessionId: string): Promise<SavedMessage[]> {
  const session = await call<{ messages: { messages: Record<string, SavedMessage> } }>(
    "GET",
    `/v1/ui/sessions/${sessionId}`,
    token,
  );
  return Object.values(session.messages.messages);
}

export interface SavedSnapshot {
  revision: string;
  session: { title: string; is_home: boolean; home_for_agent: string | null; auth_level?: string };
}

/** 存檔裡這段對話的版本與欄位；畫面重新核對時讀的就是這個。 */
export function savedSnapshot(token: string, sessionId: string): Promise<SavedSnapshot> {
  return call("GET", `/v1/ui/sessions/${sessionId}?snapshot=true`, token);
}

/** 這個帳號最近更新的對話；清單照 updatedAt 排序，剛送過訊息的就是它。 */
export async function latestSessionId(token: string): Promise<string> {
  const sessions = await call<{ id: string }[]>("GET", "/v1/ui/sessions", token);
  return sessions[0].id;
}

/** 用標題找對話編號：畫面上看不到編號。 */
export async function sessionIdByTitle(token: string, title: string): Promise<string> {
  const sessions = await call<{ id: string; title: string }[]>("GET", "/v1/ui/sessions", token);
  const match = sessions.find((session) => session.title === title);
  if (!match) throw new Error(`no session titled ${title}`);
  return match.id;
}

export async function hookRuns(token: string): Promise<HookRunRow[]> {
  const body = await call<{ runs: HookRunRow[] }>("GET", "/v1/hooks/runs", token);
  return body.runs;
}

import { expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { inflateSync } from "node:zlib";
import { ENV_SANDBOX_ROOT, FAKE_MODEL_ORIGIN, HOOK_SINK_ORIGIN, REPO_ROOT } from "./constants";
import type { BackendRestartState, ModelCall } from "./fake_model";
import type { ReceivedHook } from "./hook_sink";

// 假模型與 hook 接收端跑在 global-setup 的行程裡，測試行程經 HTTP 問它們。

/** 重開後端最久要等多久：關 60 秒＋強殺 10 秒＋兩個埠各 30 秒＋起 240 秒（`backend.ts`），再多留一點。 */
export const BACKEND_RESTART_TIMEOUT_MS = 390_000;

async function getJson<T>(url: string): Promise<T> {
  // eslint-disable-next-line no-restricted-globals -- 問的是測試自己的小伺服器
  return (await (await fetch(url)).json()) as T;
}

/** 這個檔名有沒有真的出現在沙盒裡（核對工具有沒有真的執行）。 */
export function sandboxHasFile(fileName: string): boolean {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const entries = fs.readdirSync(root, { recursive: true, encoding: "utf8" });
  return entries.some((entry) => path.basename(entry) === fileName);
}

/** 在沙盒的 config 資料夾放一份 JSON 設定（例如技能市場；後端每次用到才讀）。 */
export function writeSandboxConfig(fileName: string, data: unknown): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  fs.writeFileSync(path.join(root, "config", fileName), JSON.stringify(data), "utf8");
}

/** 在沙盒的技能資料夾放一個附檔（技能要先用 `saveSkill` 建好）。 */
export function writeSkillFile(skillId: string, name: string, text: string): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const file = path.join(root, "config", "skills", skillId, name);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text, "utf8");
}

/** 沙盒裡某個檔現在的內容；``text`` 有給就先換成它（可以不是 JSON，用來弄壞設定）。 */
function sandboxText(parts: string[], text?: string): string {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const file = path.join(root, ...parts);
  if (text !== undefined) fs.writeFileSync(file, text, "utf8");
  return fs.readFileSync(file, "utf8");
}

export function sandboxConfigText(fileName: string, text?: string): string {
  return sandboxText(["config", fileName], text);
}

/** 沙盒只放複製好的設定，沒有範本：要測範本時把 repo 的那一份放進去。回傳的函式拿掉它。 */
export function placeConfigTemplate(fileName: string): () => void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const file = path.join(root, "config", `${fileName}.example`);
  fs.copyFileSync(path.join(REPO_ROOT, "ToukaProxy", "config", `${fileName}.example`), file);
  return () => fs.rmSync(file);
}

/** 沙盒的 ``.env``（後端的 ``TOUKA_ENV_FILE`` 指到這裡；存設定時才讀）。後端在 Windows 上寫的換行不一樣。 */
export function sandboxEnvText(text?: string): string {
  return sandboxText([".env"], text).replaceAll("\r\n", "\n");
}

/** 沙盒裡的專用空間（``serve_real_backend.py`` 設的 ``TOUKA_PROJECTS_DIR``）。 */
export function projectSpace(): string {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  return path.join(root, "workspace", "touka-projects");
}

/** 建新的專案資料夾時當作執行器準備好了（``serve_real_backend.py`` 的 ``EXECUTOR_READY_FLAG``）。回傳的函式收回。 */
export function pretendExecutor(): () => void {
  const flag = path.join(projectSpace(), "..", "..", "executor-ready.flag");
  fs.writeFileSync(flag, "", "utf8");
  return () => fs.rmSync(flag);
}

/** 把 repo 的 ``.env.example`` 放到沙盒的 ``.env`` 旁邊：金鑰頁照它的欄位顯示「已設定」。回傳的函式拿掉它。 */
export function placeEnvExample(): () => void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const file = path.join(root, ".env.example");
  fs.copyFileSync(path.join(REPO_ROOT, ".env.example"), file);
  return () => fs.rmSync(file);
}

/** 靈魂資料夾裡的檔（例如它的 ``config.json``）。 */
export function sandboxSoulText(soulId: string, fileName: string, text?: string): string {
  return sandboxText(["soul", soulId, fileName], text);
}

/** 自訂模型資料夾裡的檔（例如它的 ``config.json``）。 */
export function sandboxCustomModelText(modelId: string, fileName: string, text?: string): string {
  return sandboxText(["custom", modelId, fileName], text);
}

/** 靈魂自己寫的 MCP 工具資料夾裡的檔（例如提案 ``spec.json``）。 */
export function sandboxToolText(skillId: string, fileName: string): string {
  return sandboxText(["mcp_servers", "managed", skillId, fileName]);
}

export function removeSandboxSoulFile(soulId: string, fileName: string): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  fs.rmSync(path.join(root, "soul", soulId, fileName));
}

export function removeSandboxConfig(fileName: string): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  fs.rmSync(path.join(root, "config", fileName), { force: true });
}

function sandboxDatabase(name: string): string {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const found = fs.readdirSync(root, { recursive: true, encoding: "utf8" }).filter((entry) => path.basename(entry) === name);
  if (found.length !== 1) throw new Error(`expected one ${name}, found ${found.length}`);
  return path.join(root, found[0]);
}

const sessionDatabase = () => sandboxDatabase("ui_sessions.db");

export interface SentRecord {
  node_id: string;
  kind: string;
  edit_root_node_id: string;
}

/** 這段對話的送出紀錄（ADR-0357）：沒有端點會回，直接唯讀打開沙盒的資料庫看。 */
export function sentRecords(sessionId: string): SentRecord[] {
  const db = new DatabaseSync(sessionDatabase(), { readOnly: true, timeout: 5_000 });
  try {
    return db
      .prepare("SELECT node_id, kind, edit_root_node_id FROM human_sent_messages WHERE session_id = ? ORDER BY seq")
      .all(sessionId)
      .map((row) => ({ node_id: String(row.node_id), kind: String(row.kind), edit_root_node_id: String(row.edit_root_node_id) }));
  } finally {
    db.close();
  }
}

export interface KeptRecord {
  nodeId: string;
  kind: string;
  text: string;
}

/** 這段對話的完整紀錄（ADR-0382），內容解開成 JSON 文字：還沒有端點會回，直接唯讀打開沙盒的資料庫看。刪掉的標記沒有內容，不列。 */
export function turnRecords(sessionId: string): KeptRecord[] {
  const db = new DatabaseSync(sessionDatabase(), { readOnly: true, timeout: 5_000 });
  try {
    return db
      .prepare("SELECT node_id, kind, body FROM turn_records WHERE session_id = ? AND kind <> 'removed' ORDER BY id")
      .all(sessionId)
      .map((row) => ({ nodeId: String(row.node_id), kind: String(row.kind), text: inflateSync(row.body as Uint8Array).toString("utf8") }));
  } finally {
    db.close();
  }
}

/** 讓完整紀錄寫不進去（其他的表照常），用完一定要放回來：後端是整批案例共用的。 */
export function refuseTurnRecords(refuse: boolean): void {
  const db = new DatabaseSync(sessionDatabase(), { timeout: 5_000 });
  try {
    db.exec("DROP TRIGGER IF EXISTS e2e_refuse_turn_records");
    if (refuse) {
      db.exec("CREATE TRIGGER e2e_refuse_turn_records BEFORE INSERT ON turn_records BEGIN SELECT RAISE(ABORT, 'e2e'); END");
    }
  } finally {
    db.close();
  }
}

/**
 * 把沙盒裡的專案放進專用空間（`tests/e2e/serve_real_backend.py` 的 `TOUKA_PROJECTS_DIR`），審查員才用新標準。
 * 登記端點要執行器先清資料夾，沙盒沒有執行器，所以直接寫沙盒的資料庫；指令照樣跑不了。
 * `ownerId`：沙盒不在一般帳號能登記的位置，要一般帳號自己的專案時，由管理員建好再改成他的。
 */
export function moveToProjectSpace(projectId: string, ownerId?: string): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const folder = path.join(root, "workspace", "touka-projects", projectId);
  fs.mkdirSync(folder);
  const db = new DatabaseSync(sessionDatabase(), { timeout: 5_000 });
  try {
    const moved = db
      .prepare("UPDATE projects SET root_path = ?, scope_root = ?, owner_user_id = COALESCE(?, owner_user_id) WHERE id = ?")
      .run(folder, folder, ownerId ?? null, projectId);
    expect(moved.changes).toBe(1);
  } finally {
    db.close();
  }
}

/**
 * 把沙盒裡的專案指到使用者電腦上的資料夾（ADR-0378）：還沒有端點能設，所以直接寫沙盒的資料庫。
 * 配對的人是專案的主人；`main` 是主要的那個。
 */
export function moveToComputer(projectId: string, folders: string[], main: string): void {
  const listed = folders.map((name, i) => ({ key: String(i).repeat(64), name }));
  const db = new DatabaseSync(sessionDatabase(), { timeout: 5_000 });
  try {
    const added = db
      .prepare(
        "INSERT INTO project_local_folders (project_id, person, folders, main, touka_root, updated_at) " +
          "SELECT id, owner_user_id, ?, ?, root_path, 1790000000000 FROM projects WHERE id = ?",
      )
      .run(JSON.stringify(listed), listed.find((one) => one.name === main)?.key ?? null, projectId);
    expect(added.changes).toBe(1);
    expect(db.prepare("UPDATE projects SET root_path = '' WHERE id = ?").run(projectId).changes).toBe(1);
  } finally {
    db.close();
  }
}

/** 放一筆授權（ADR-0357）：只有審查員能新增、沒有端點，所以直接寫沙盒的資料庫。 */
export function addReviewGrant(grant: { id: string; projectId: string; sessionId: string; quote: string; scope: string }): void {
  const db = new DatabaseSync(sessionDatabase(), { timeout: 5_000 });
  try {
    const added = db
      .prepare(
        "INSERT INTO project_review_grants (id, project_id, scope_token, seq, created_at, created_by, source_session_id, " +
          "source_node_id, source_root_node_id, quote, scope_text, review_model, reason) " +
          "SELECT ?, id, scope_token, 1, 1790000000000, owner_user_id, ?, ?, ?, ?, ?, 'fake', 'fake' FROM projects WHERE id = ?",
      )
      .run(grant.id, grant.sessionId, grant.id, grant.id, grant.quote, grant.scope, grant.projectId);
    expect(added.changes).toBe(1);
  } finally {
    db.close();
  }
}

/** 靈魂在那段對話、那一則之後記下的一件事：真的存要載入嵌入模型（會下載），所以直接寫沙盒的記憶庫。 */
export function addMemory(soulId: string, text: string, sessionId: string, messageId: string, at: number): void {
  const source = { kind: "conversation", session_id: sessionId, message_id: messageId, request_id: null, captured_at: 1, content_sha256: "0".repeat(64) };
  const db = new DatabaseSync(sandboxDatabase("core_memory.db"), { timeout: 5_000 });
  try {
    const added = db
      .prepare("INSERT INTO facts (id, agent_id, content, tags, created_at, updated_at, sources) VALUES (?, ?, ?, '[]', ?, ?, ?)")
      .run(`fact_e2e_${messageId}`, soulId, text, at / 1000, at / 1000, JSON.stringify([source]));
    expect(added.changes).toBe(1);
  } finally {
    db.close();
  }
}

/** 這個靈魂的舊對話庫：沒有端點會回，直接唯讀打開沙盒的資料庫看。 */
function legacyRows(soulId: string, sql: string) {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const db = new DatabaseSync(path.join(root, "legacy", soulId, "legacy_history.db"), { readOnly: true, timeout: 5_000 });
  try {
    return db.prepare(sql).all();
  } finally {
    db.close();
  }
}

/** 舊對話庫的每一列還原成一則（訊息編號 → 那一則）。 */
export function archivedMessages(soulId: string): Record<string, Record<string, unknown>> {
  const rows = legacyRows(soulId, "SELECT id, parent_id AS parentId, role, content, timestamp, metadata FROM messages");
  return Object.fromEntries(rows.map(({ metadata, ...row }) => [String(row.id), { ...row, ...JSON.parse(String(metadata)) }]));
}

/** 舊對話庫裡每一則放在哪段對話底下：沒走的版本在 `<對話編號>~branches`（ADR-0264）。 */
export function archivedUnder(soulId: string): Record<string, string> {
  const rows = legacyRows(soulId, "SELECT id, session_id FROM messages");
  return Object.fromEntries(rows.map((row) => [String(row.id), String(row.session_id)]));
}

/** 這個靈魂的舊對話庫資料夾還在不在（連放進去匯入的檔案一起算）。 */
export function hasOldTalksFolder(soulId: string): boolean {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  return fs.existsSync(path.join(root, "legacy", soulId));
}

/** 沙盒的系統快照裡，有幾份帶著這個靈魂的舊對話庫：壓縮檔的目錄沒有壓縮，直接找檔名。 */
export function backupsWithOldTalks(soulId: string): number {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const folder = path.join(root, "backups");
  if (!fs.existsSync(folder)) return 0;
  return fs.readdirSync(folder).filter((name) => name.endsWith(".zip") &&
    fs.readFileSync(path.join(folder, name)).includes(`legacy/${soulId}/legacy_history.db`)).length;
}

/** 靈魂每次說話都會帶著的，以前的家的摘要還有哪幾段：沒有端點會回，直接唯讀打開沙盒的資料庫看。 */
export function carriedSummaries(soulId: string): string[] {
  const db = new DatabaseSync(sessionDatabase(), { readOnly: true, timeout: 5_000 });
  try {
    return db
      .prepare("SELECT source_session FROM soul_prelude_segments WHERE agent_id = ? AND kind = 'home_retired' AND scope_version = 1 AND content <> '' ORDER BY id")
      .all(soulId)
      .map((row) => String(row.source_session));
  } finally {
    db.close();
  }
}

export interface ScheduleRun {
  due_at: number;
  state: string;
  reason: string | null;
  person_id: string | null;
}

/** 這個排程每一次走到哪、為什麼、用誰的身分（ADR-0400）：還沒有端點會回，直接唯讀打開沙盒的資料庫看。 */
export function scheduleRuns(scheduleId: string): ScheduleRun[] {
  const db = new DatabaseSync(sessionDatabase(), { readOnly: true, timeout: 5_000 });
  try {
    return db
      .prepare("SELECT due_at, state, reason, person_id FROM schedule_runs WHERE schedule_id = ? ORDER BY due_at")
      .all(scheduleId)
      .map((row) => ({ ...row }) as unknown as ScheduleRun);
  } finally {
    db.close();
  }
}

/** 不經排程頁，直接在排程服務的設定檔加一筆（像是手動改檔、別的程式寫的）。 */
export function writeScheduleByHand(one: object): void {
  const config = JSON.parse(sandboxText(["heartbeat.json"])) as { schedules: object[] };
  sandboxText(["heartbeat.json"], JSON.stringify({ ...config, schedules: [...config.schedules, one] }));
}

const WAITING_SCHEDULES = ["config", "restored_schedules.json"];

/** 還原剛做完的樣子：備份帶回來的排程在資料根等著，打開排程頁才放回排程服務（ADR-0150 補記）。 */
export function leaveSchedulesWaiting(schedules: object[]): void {
  sandboxText(WAITING_SCHEDULES, JSON.stringify({ schedules }));
}

export function schedulesWaiting(): boolean {
  return fs.existsSync(path.join(process.env[ENV_SANDBOX_ROOT] ?? "", ...WAITING_SCHEDULES));
}

/** 把排程服務現在的設定放到備份會找的位置（沙盒裡它在別處，備份找不到）。回傳的函式收回。 */
export function placeHeartbeatSettings(): () => void {
  const folder = path.join(process.env[ENV_SANDBOX_ROOT] ?? "", "heartbeat-config");
  fs.mkdirSync(folder);
  fs.writeFileSync(path.join(folder, "config.json"), sandboxText(["heartbeat.json"]));
  return () => fs.rmSync(folder, { recursive: true });
}

/** 最新那一份系統快照裡有沒有這個檔：壓縮檔的目錄沒有壓縮，直接找檔名。 */
export function newestBackupHas(member: string): boolean {
  const folder = path.join(process.env[ENV_SANDBOX_ROOT] ?? "", "backups");
  const made = (name: string) => fs.statSync(path.join(folder, name)).mtimeMs;
  const [newest] = fs.readdirSync(folder).filter((name) => name.endsWith(".zip")).sort((a, b) => made(b) - made(a));
  return fs.readFileSync(path.join(folder, newest)).includes(member);
}

export async function resetRecorders(): Promise<void> {
  await getJson(`${FAKE_MODEL_ORIGIN}/_reset`);
  await getJson(`${HOOK_SINK_ORIGIN}/_reset`);
}

/**
 * 從現在算起第 n 次呼叫模型時先不回，等 releaseModel。Auto 對話裡審查員的呼叫也算一次，而且不會被扣：
 * 第 n 次剛好是審查員時，這次扣住就不見了。
 */
export async function holdModelCall(n: number): Promise<void> {
  await getJson(`${FAKE_MODEL_ORIGIN}/_hold/${n}`);
}

/** 假模型現在扣住幾個回覆。 */
export async function modelHeldCount(): Promise<number> {
  return (await getJson<{ count: number }>(`${FAKE_MODEL_ORIGIN}/_held`)).count;
}

/** 等到假模型真的扣住 n 個回覆：畫面比請求快，太早放行會放個空，之後到的就一直等。 */
export async function modelHolding(count = 1): Promise<void> {
  await expect.poll(modelHeldCount).toBe(count);
}

export async function releaseModel(): Promise<void> {
  await getJson(`${FAKE_MODEL_ORIGIN}/_release`);
}

export function modelCalls(): Promise<ModelCall[]> {
  return getJson<ModelCall[]>(`${FAKE_MODEL_ORIGIN}/_calls`);
}

export function receivedHooks(): Promise<ReceivedHook[]> {
  return getJson<ReceivedHook[]>(`${HOOK_SINK_ORIGIN}/_received`);
}

export async function receivedFor(event: string): Promise<ReceivedHook[]> {
  return (await receivedHooks()).filter((hook) => hook.payload.hook_event_name === event);
}

/**
 * 同一個沙盒重開後端（A2，Touka 中途重開）：先讓頁面離開對話（開著的串流會讓後端關不掉）。
 * 沙盒裡的登入密鑰每個行程不同，重開後要重新登入。
 * 請假模型開始重開、再輪詢做完沒有：重開最久要好幾分鐘，一個請求等下去會先碰到 fetch 等回應標頭的上限。
 * 心跳還在跑時用 `kill`：正常結束會等它做完（真的 Docker 等 10 秒就砍掉）。
 */
export async function restartBackend(how: "restart" | "kill" = "restart"): Promise<void> {
  const started = await getJson<{ ok: boolean; error?: string }>(`${FAKE_MODEL_ORIGIN}/_backend/${how}`);
  if (!started.ok) throw new Error(`Backend restart did not start: ${started.error}`);
  const state = () => getJson<BackendRestartState>(`${FAKE_MODEL_ORIGIN}/_backend/restart/state`);
  await expect.poll(async () => (await state()).state, { timeout: BACKEND_RESTART_TIMEOUT_MS, intervals: [1_000] })
    .not.toBe("running");
  const finished = await state();
  if (finished.state !== "done") throw new Error(`Backend restart failed: ${finished.error}`);
}

/** 這段對話每一列存檔點的節點欄位（ADR-0364）：沒有端點會回，直接唯讀打開沙盒的資料庫看。 */
function turnCheckpointFields(sessionId: string): { settled?: boolean; steps?: { tool: string; status: string }[] }[] {
  const db = new DatabaseSync(sessionDatabase(), { readOnly: true, timeout: 5_000 });
  try {
    return db
      .prepare("SELECT node_fields FROM turn_checkpoints WHERE session_id = ?")
      .all(sessionId)
      .map((row) => JSON.parse(String(row.node_fields)) as { settled?: boolean });
  } finally {
    db.close();
  }
}

/** 這段對話存檔點裡的步驟。 */
export function turnCheckpointSteps(sessionId: string): { tool: string; status: string }[] {
  return turnCheckpointFields(sessionId).flatMap((fields) => fields.steps ?? []);
}

/** 那一輪結束了、內容定稿，在等有沒有人存。 */
export function turnCheckpointSettled(sessionId: string): boolean {
  return turnCheckpointFields(sessionId).some((fields) => fields.settled === true);
}

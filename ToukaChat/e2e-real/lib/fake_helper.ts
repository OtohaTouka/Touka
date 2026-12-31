import { createHash, createHmac, randomBytes } from "node:crypto";
import { expect, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";
import { API_ORIGIN } from "./constants";
import { loginInBrowser, openSideMenu } from "./ui";

// 扮小幫手：配對、打招呼、輪詢、回報、回答工作。章的算法和 Touka、小幫手相同，兩邊的 pytest 核對同一份固定測資。
const BRIDGE = `${API_ORIGIN}/v1/local-bridge`;
// 協議第 5 版：小幫手送權杖之前先打招呼，Touka 用配對鑰匙推導的鑰匙蓋章；poll 回覆原文也蓋章。
// 配對碼是「權杖.鑰匙」，小幫手只拿權杖輪詢，鑰匙留著驗章。
export const PROTOCOL = 5;
/** 能跑程式、也會回報的版本。 */
export const HELPER_VERSION = "0.18.0";
const SIGNATURE_HEADER = "x-touka-local-signature";

export function sha256(data: string | Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}

export function newNonce(): string {
  return randomBytes(16).toString("base64url");
}

/** 和 Python 的 `json.dumps(sort_keys=True, separators=(",", ":"))` 一樣；只收一層。 */
function canonical(fields: Record<string, unknown>): string {
  const sorted = Object.fromEntries(Object.entries(fields).sort(([a], [b]) => (a < b ? -1 : 1)));
  return JSON.stringify(sorted).replace(/[\u007f-\uffff]/g, (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
}

/** 排序後的 JSON 做 HMAC-SHA256。 */
export function stamp(key: Buffer, fields: Record<string, unknown>): string {
  return createHmac("sha256", key).update(canonical({ ...fields, v: 2 }), "ascii").digest("hex");
}

/** 通道鑰匙：配對鑰匙推導出來的，打招呼與回覆的章都用它（標籤永久不改）。 */
function channelKey(key: Buffer): Buffer {
  return createHmac("sha256", key).update("touka-local/v5/channel", "ascii").digest();
}

export function keyId(key: Buffer): string {
  return createHmac("sha256", key).update("touka-local/key-id", "ascii").digest("hex").slice(0, 16);
}

export function helloProof(key: Buffer, nonce: string, protocol: number): string {
  return stamp(channelKey(key), { act: "hello", hn: nonce, protocol });
}

/** 回覆的章：蓋的是送出的位元組，不必重新序列化（中文、浮點數都不會對不上）。 */
export function replyStamp(key: Buffer, act: "poll" | "run_confirm", nonce: string, body: Buffer): string {
  return stamp(channelKey(key), { act, body: sha256(body), hn: nonce });
}

/** 跑程式的章：指令、資料夾、租約、靈魂、對話都在 `digest` 裡。 */
export function runStamp(key: Buffer, { id, args, decision }: Pick<HelperJob, "id" | "args" | "decision">): string {
  return stamp(key, { act: "run", by: decision.decided_by, digest: sha256(canonical(args)), job: id, nonce: decision.nonce });
}

/** 工作區設定的章：路徑、每一格設定、視窗上的靈魂都在 `digest` 裡，看到的就是蓋章的（ADR-0384）。 */
export function workspaceStamp(key: Buffer, { id, args, decision }: Pick<HelperJob, "id" | "args" | "decision">): string {
  const digest = sha256(canonical(args));
  return stamp(key, { act: "request_workspace", by: "owner_request", digest, job: id, nonce: decision.nonce, shown: digest });
}

export interface HelperJob {
  id: string;
  action: string;
  args: Record<string, unknown>;
  decide_within: number;
  decision: { nonce: string; digest: string; shown: string; decided_by: string; signature: string };
}

export function tellTouka(request: APIRequestContext, token: string, path: string, data: object): Promise<APIResponse> {
  return request.post(`${BRIDGE}/${path}`, { headers: { "X-Touka-Local-Token": token }, data });
}

export async function helloAsHelper(request: APIRequestContext, key: Buffer): Promise<void> {
  const nonce = newNonce();
  const response = await request.post(`${BRIDGE}/hello`, {
    data: { protocol: PROTOCOL, helper_nonce: nonce, key_id: keyId(key) },
  });
  expect(response.status()).toBe(200);
  const body = await response.json();
  expect(body.protocol).toBe(PROTOCOL);
  expect(body.proof).toBe(helloProof(key, nonce, PROTOCOL));
}

export async function openLocalHelperTab(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("代理人能力", { exact: true }).first().click();
  await page.getByText("本機小幫手", { exact: true }).first().click();
  await page.getByRole("heading", { name: "本機小幫手" }).first().waitFor();
}

/** 輪詢一次。給了鑰匙就核對回覆原文的章（小幫手核對過才照做）。 */
export async function pollAsHelper(
  request: APIRequestContext,
  token: string,
  key?: Buffer,
  { protocol = PROTOCOL, version = HELPER_VERSION, lease = null as object | null } = {},
): Promise<APIResponse> {
  const nonce = newNonce();
  const response = await tellTouka(request, token, "poll", { protocol, helper_version: version, helper_nonce: nonce, lease });
  if (key !== undefined && response.status() === 200) {
    expect(response.headers()[SIGNATURE_HEADER]).toBe(replyStamp(key, "poll", nonce, await response.body()));
  }
  return response;
}

export function connectedText(version = HELPER_VERSION): string {
  return `已連線（小幫手版本 ${version}）`;
}

export async function pairAndConnect(page: Page, request: APIRequestContext): Promise<{ token: string; key: Buffer }> {
  await loginInBrowser(page);
  await openLocalHelperTab(page);
  const pair = page.getByRole("button", { name: "產生配對碼" });
  const replace = page.getByRole("button", { name: "換一組配對碼" });
  await expect(pair.or(replace)).toBeVisible(); // 還沒載入完就判斷會走錯邊
  if (await pair.isVisible()) {
    await pair.click();
  } else {
    await replace.click();
    await page.getByRole("button", { name: "確定", exact: true }).click();
  }
  const title = page.getByText("配對碼（只顯示這一次）");
  await expect(title).toBeVisible();
  const code = (await title.locator("..").locator("code").textContent()) ?? "";
  const [token, keyText] = code.split(".");
  const key = Buffer.from(keyText, "base64url");
  await helloAsHelper(request, key);
  expect((await pollAsHelper(request, token, key)).status()).toBe(200);
  await expect(page.getByText(connectedText())).toBeVisible({ timeout: 15_000 });
  return { token, key };
}

export async function nextJob(request: APIRequestContext, token: string, key: Buffer): Promise<HelperJob> {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const body = await (await pollAsHelper(request, token, key)).json();
    if (body.job) return body.job as HelperJob;
  }
  throw new Error("no job reached the helper");
}

/** 小幫手回報裡的一個程式；跑完的另外寫 code、why、ended_seconds_ago。 */
export function program(changes: object = {}): object {
  return {
    job: "job-1", run: "run-1", soul: "LocalRunSoul", conversation: "小幫手看到的標題", decided_by: "yolo",
    folder: "Games", subfolder: "", command: "a.exe", seconds: 65, ...changes,
  };
}

const LEASE_SECONDS = 3600;

/**
 * 一直開著的假小幫手：只有它在輪詢（別的地方再輪詢會讓上一次空手回來，也會把租約清掉）。
 * `answers` 是每種工作怎麼回；測試最後一定要 `stop()`，背景裡的錯誤在那時丟出來。
 */
export class FakeHelper {
  version = HELPER_VERSION;
  lease: string | null = null;
  /** 設定頁要求結束的租約。 */
  endAsked: string | null = null;
  readonly jobs: HelperJob[] = [];
  answers: Record<string, (job: HelperJob) => object | Promise<object>> = {};
  private readonly instance = newNonce();
  private revision = 0;
  private gone = false;
  /** 掛著的那一次輪詢帶著哪個租約。 */
  private carried: string | null = null;
  private readonly failures: unknown[] = [];
  private readonly loop: Promise<void>;

  constructor(private readonly request: APIRequestContext, readonly token: string, readonly key: Buffer) {
    this.loop = this.serve().catch((error: unknown) => void this.failures.push(error));
  }

  async stop(): Promise<void> {
    this.gone = true;
    await this.loop;
    if (this.failures.length) throw this.failures[0];
  }

  /** 回報租約與程式；沒寫的就是「租約照輪詢帶的、什麼都沒在跑」。 */
  async report({ lease = {}, ...parts }: { lease?: object; blocked?: string[]; waiting?: string; running?: object[]; recent?: object[] } = {}): Promise<void> {
    const now = this.lease
      ? { state: "active", id: this.lease, remaining_seconds: LEASE_SECONDS }
      : { state: "none", id: null, remaining_seconds: null };
    await this.told("run-report", {
      blocked: [], waiting: null, running: [], recent: [], ...parts, lease: { ...now, paused: [], last_end: null, ...lease },
    });
  }

  /**
   * 開放名單。`seen` 是 0.19.0 起另外回報的：哪些能上網、最後一份有人按了同意的設定還在不在做
   * （0.20.0 起，做完時還有順便開的租約怎樣了）；和小幫手一樣先送它，兩份同一個次數。
   */
  async open(folders: { path: string; executable?: boolean }[], seen?: { online?: string[]; workspace?: { job: string; working: boolean; lease?: string } }): Promise<void> {
    if (seen) {
      const networks = folders.filter((one) => one.executable).map(({ path }) => ({ path, network: !!seen.online?.includes(path) }));
      await this.told("network-report", { folders: networks, workspace: seen.workspace ?? null });
      this.revision -= 1;
    }
    await this.told("folder-report", { exposed: false, folders, omitted: 0 });
  }

  /**
   * 等 Touka 從輪詢聽到現在的租約，結果才不會看時間碰運氣。真的小幫手多半反過來：先回報「租約開始了」，
   * 下一次輪詢才帶著它；畫面在那之間會再讀一次，由 `useLocalRuns.test.ts` 測。
   */
  async leaseTold(): Promise<void> {
    await expect.poll(() => this.carried === this.lease, { timeout: 15_000 }).toBe(true);
  }

  /** 設定頁請它縮小一個資料夾，做好了怎麼回。 */
  shrunk(what: object): object {
    return { status: "ok", data: { ...what, instance: this.instance, revision: this.revision + 1 } };
  }

  /** 問 Touka 可不可以開始：核對章，而且只有第一次問是可以。 */
  async confirm({ id, decision }: HelperJob): Promise<void> {
    const nonce = newNonce();
    const response = await tellTouka(this.request, this.token, `jobs/${id}/confirm`, { nonce: decision.nonce, helper_nonce: nonce });
    expect(response.status()).toBe(200);
    expect(response.headers()[SIGNATURE_HEADER]).toBe(replyStamp(this.key, "run_confirm", nonce, await response.body()));
    expect(await response.json()).toMatchObject({ act: "run_confirm", job: id, start: true });
  }

  private async told(path: string, data: object): Promise<void> {
    const body = { protocol: PROTOCOL, instance: this.instance, revision: (this.revision += 1), ...data };
    const response = await tellTouka(this.request, this.token, path, body);
    expect(response.status(), await response.text()).toBe(200);
  }

  private async serve(): Promise<void> {
    while (!this.gone) {
      const lease = this.lease && { id: this.lease, remaining_seconds: LEASE_SECONDS };
      this.carried = this.lease;
      const response = await pollAsHelper(this.request, this.token, this.key, { version: this.version, lease: lease || null });
      expect(response.status()).toBe(200);
      const { job, end_lease: end } = await response.json();
      if (end) {
        this.endAsked = end.lease_id;
        this.lease = null;
      }
      // 不等它：一個在等人按的時候，別的工作還是會來
      if (job) void this.answer(job).catch((error: unknown) => this.failures.push(error));
    }
  }

  private async answer(job: HelperJob): Promise<void> {
    this.jobs.push(job);
    const reply = await this.answers[job.action]?.(job);
    if (reply === undefined) throw new Error(`the fake helper has no answer for ${job.action}`);
    expect((await tellTouka(this.request, this.token, `jobs/${job.id}/result`, reply)).status()).toBe(200);
  }
}

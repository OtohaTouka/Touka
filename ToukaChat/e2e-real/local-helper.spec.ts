import { createHash, createHmac, randomBytes } from "node:crypto";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { API_ORIGIN } from "./lib/constants";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

const POLL_URL = `${API_ORIGIN}/v1/local-bridge/poll`;
const HELLO_URL = `${API_ORIGIN}/v1/local-bridge/hello`;
const WRONG_TOKEN = "e2e-not-the-real-pairing-code";
// 協議第 5 版：小幫手送權杖之前先打招呼，Touka 用配對鑰匙推導的鑰匙蓋章；poll 回覆原文也蓋章。
// 配對碼是「權杖.鑰匙」，小幫手只拿權杖輪詢，鑰匙留著驗章。
const PROTOCOL = 5;
const SIGNATURE_HEADER = "x-touka-local-signature";

function sha256(data: string | Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}

function newNonce(): string {
  return randomBytes(16).toString("base64url");
}

/** 通道鑰匙：配對鑰匙推導出來的，打招呼與 poll 回覆的章都用它（標籤永久不改）。 */
function channelKey(key: Buffer): Buffer {
  return createHmac("sha256", key).update("touka-local/v5/channel", "ascii").digest();
}

function keyId(key: Buffer): string {
  return createHmac("sha256", key).update("touka-local/key-id", "ascii").digest("hex").slice(0, 16);
}

/** 和 Touka、小幫手相同：欄位照字母排、沒有空白的 JSON（欄位都是 ASCII）做 HMAC-SHA256。 */
function helloProof(key: Buffer, nonce: string, protocol: number): string {
  const message = JSON.stringify({ act: "hello", hn: nonce, protocol, v: 2 });
  return createHmac("sha256", channelKey(key)).update(message, "ascii").digest("hex");
}

/** poll 回覆的章：蓋的是送出的位元組，不必重新序列化（中文、浮點數都不會對不上）。 */
function pollStamp(key: Buffer, nonce: string, body: Buffer): string {
  const message = JSON.stringify({ act: "poll", body: sha256(body), hn: nonce, v: 2 });
  return createHmac("sha256", channelKey(key)).update(message, "ascii").digest("hex");
}

async function helloAsHelper(request: APIRequestContext, key: Buffer): Promise<void> {
  const nonce = newNonce();
  const response = await request.post(HELLO_URL, {
    data: { protocol: PROTOCOL, helper_nonce: nonce, key_id: keyId(key) },
  });
  expect(response.status()).toBe(200);
  const body = await response.json();
  expect(body.protocol).toBe(PROTOCOL);
  expect(body.proof).toBe(helloProof(key, nonce, PROTOCOL));
}

async function openLocalHelperTab(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("代理人能力", { exact: true }).first().click();
  await page.getByText("本機小幫手", { exact: true }).first().click();
  await page.getByRole("heading", { name: "本機小幫手" }).first().waitFor();
}

/** 扮小幫手輪詢。給了鑰匙就核對回覆原文的章（小幫手核對過才照做）。 */
async function pollAsHelper(
  request: APIRequestContext,
  token: string,
  key?: Buffer,
  protocol: number = PROTOCOL,
) {
  const nonce = newNonce();
  const response = await request.post(POLL_URL, {
    headers: { "X-Touka-Local-Token": token },
    data: { protocol, helper_version: "e2e", helper_nonce: nonce, lease: null },
  });
  if (key !== undefined && response.status() === 200) {
    expect(response.headers()[SIGNATURE_HEADER]).toBe(pollStamp(key, nonce, await response.body()));
  }
  return response;
}

test("協議第 5 版的章和 Touka、小幫手的固定測資相同", () => {
  const fixedKey = Buffer.from(Array.from({ length: 32 }, (_, index) => index));
  expect(keyId(fixedKey)).toBe("5249803156ce5cac");
  expect(helloProof(fixedKey, "H".repeat(22), 5)).toBe(
    "0773313f7cf72ff59138563bfe9b7999ee5b93094dd58aaadc3f6e46b4535464",
  );
  const body = Buffer.from(
    '{"cancelled":[],"end_lease":null,"host_mount_roots":[],"job":{"args":{"path":"E2E/相片"},"decide_within":120.0}}',
    "utf8",
  );
  expect(pollStamp(fixedKey, "P".repeat(22), body)).toBe(
    "294ba69e53af98dd4354eaa2d4875db5b155738a04370e8821470da6f34c7216",
  );
});

test("設定頁配對：碼只顯示一次、小幫手連上看得到、解除後舊碼失效", async ({ page, request }, info) => {
  await loginInBrowser(page);
  await openLocalHelperTab(page);
  await expect(page.getByText("還沒有配對")).toBeVisible();
  await shot(page, info, "unpaired");

  await page.getByRole("button", { name: "產生配對碼" }).click();
  const title = page.getByText("配對碼（只顯示這一次）");
  await expect(title).toBeVisible();
  const code = (await title.locator("..").locator("code").textContent()) ?? "";
  const [token, keyText] = code.split(".");
  expect(token.length).toBeGreaterThan(20);
  expect(keyText).toHaveLength(43);
  const key = Buffer.from(keyText, "base64url");
  await expect(page.getByText("已配對，小幫手沒有開著")).toBeVisible();
  await shot(page, info, "paired");

  // 舊版小幫手連上：設定頁教人按小幫手的「檢查更新」（ADR-0358）。
  // 放在正常連線之前：連上之後 20 秒內一律算已連線，看不到這句
  expect((await pollAsHelper(request, token, undefined, PROTOCOL - 1)).status()).toBe(409);
  await expect(page.getByText(/小幫手版本太舊：請在小幫手主視窗按「檢查更新」/)).toBeVisible({
    timeout: 15_000,
  });
  await shot(page, info, "older-helper");

  await helloAsHelper(request, key);
  expect((await pollAsHelper(request, WRONG_TOKEN)).status()).toBe(401);
  expect((await pollAsHelper(request, code)).status()).toBe(401);
  expect((await pollAsHelper(request, token, key)).status()).toBe(200);
  await expect(page.getByText("已連線（小幫手版本 e2e）")).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "online");

  await page.reload();
  await openLocalHelperTab(page);
  await expect(page.getByText("已連線（小幫手版本 e2e）")).toBeVisible();
  await expect(page.getByText("配對碼（只顯示這一次）")).toHaveCount(0);

  await page.getByRole("button", { name: "解除配對" }).click();
  await page.getByRole("button", { name: "確定", exact: true }).click();
  await expect(page.getByText("還沒有配對")).toBeVisible();
  expect((await pollAsHelper(request, token)).status()).toBe(401);
});

// ADR-0320：從設定頁請小幫手開放資料夾。測試扮小幫手，用配對碼裡的鑰匙驗 Touka 蓋的章。
const RESULT_URL = (jobId: string) => `${API_ORIGIN}/v1/local-bridge/jobs/${jobId}/result`;
// 路徑不以磁碟代號開頭：Touka 不判斷路徑，規則都在小幫手
const OPEN_PATH = "E2E/相片";

interface OpenJob {
  id: string;
  action: string;
  args: Record<string, unknown>;
  decide_within: number;
  decision: { nonce: string; digest: string; shown: string; decided_by: string; signature: string };
}

function fingerprint(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

/** 和 Touka、小幫手相同的蓋章算法：排序後的 JSON（欄位都是 ASCII）做 HMAC-SHA256。 */
function openStamp(key: Buffer, jobId: string, nonce: string, path: string): string {
  const print = fingerprint(path);
  const message = JSON.stringify({
    act: "request_open",
    by: "owner_request",
    digest: print,
    job: jobId,
    nonce,
    shown: print,
    v: 2,
  });
  return createHmac("sha256", key).update(message, "ascii").digest("hex");
}

async function pairAndConnect(page: Page, request: APIRequestContext): Promise<{ token: string; key: Buffer }> {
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
  await expect(page.getByText("已連線（小幫手版本 e2e）")).toBeVisible({ timeout: 15_000 });
  return { token, key };
}

async function nextJob(request: APIRequestContext, token: string, key: Buffer): Promise<OpenJob> {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const body = await (await pollAsHelper(request, token, key)).json();
    if (body.job) return body.job as OpenJob;
  }
  throw new Error("no job reached the helper");
}

async function askToOpen(page: Page): Promise<void> {
  await page.getByLabel("資料夾路徑").fill(`"${OPEN_PATH}"`);
  await page.getByRole("button", { name: "請小幫手開放" }).click();
  await expect(page.getByText("請到小幫手的視窗查看並決定（2 分鐘內）。")).toBeVisible();
}

test("設定頁請小幫手開放資料夾：帶配對鑰匙的章，核准後顯示已開放", async ({ page, request }, info) => {
  const { token, key } = await pairAndConnect(page, request);
  await expect(page.getByText("請小幫手開放資料夾")).toBeVisible();
  await askToOpen(page);
  await shot(page, info, "open-waiting");

  const job = await nextJob(request, token, key);
  expect(job.action).toBe("request_open");
  expect(job.args).toEqual({ path: OPEN_PATH });
  expect(job.decide_within).toBe(120);
  expect(job.decision.decided_by).toBe("owner_request");
  expect(job.decision.digest).toBe(fingerprint(OPEN_PATH));
  expect(job.decision.shown).toBe(fingerprint(OPEN_PATH));
  expect(job.decision.signature).toBe(openStamp(key, job.id, job.decision.nonce, OPEN_PATH));

  const answer = await request.post(RESULT_URL(job.id), {
    headers: { "X-Touka-Local-Token": token },
    data: { status: "ok", data: { name: "相片", writable: false } },
  });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("已開放「相片」（只能看）。")).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "open-done");
});

test("設定頁請小幫手開放資料夾：小幫手沒有開放時照實顯示", async ({ page, request }, info) => {
  const { token, key } = await pairAndConnect(page, request);
  await askToOpen(page);
  const job = await nextJob(request, token, key);
  const answer = await request.post(RESULT_URL(job.id), {
    headers: { "X-Touka-Local-Token": token },
    data: { status: "refused", code: "not_opened", message: "The user did not open that folder." },
  });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("小幫手沒有開放這個資料夾：可能是你按了拒絕、這個位置不能開放，或它和已經開放的資料夾重疊。原因寫在小幫手的視窗。")).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "open-refused");
});

// ADR-0330：小幫手回報開放名單，配對的人在設定頁看得到完整路徑。路徑是假的，不是任何人電腦上的位置。
const REPORT_URL = `${API_ORIGIN}/v1/local-bridge/folder-report`;
const REPORTED_PATH = "Z:\\E2E\\範例\\筆記";

test("設定頁看到小幫手開放的資料夾（完整路徑、權限、暫停中）", async ({ page, request }, info) => {
  const { token } = await pairAndConnect(page, request);
  await expect(page.getByText("正在等小幫手回報開放中的資料夾。")).toBeVisible({ timeout: 15_000 });

  const report = await request.post(REPORT_URL, {
    headers: { "X-Touka-Local-Token": token },
    data: {
      protocol: PROTOCOL,
      instance: "e2e-".padEnd(22, "a"),
      revision: 0,
      exposed: false,
      folders: [
        { name: "筆記", path: REPORTED_PATH, writable: false, usable: true },
        { name: "草稿", path: "Z:\\E2E\\草稿", writable: true, usable: false },
      ],
      omitted: 0,
    },
  });
  expect(report.status()).toBe(200);
  // 小幫手要一直輪詢才算開著
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText(REPORTED_PATH)).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("只能看", { exact: true })).toBeVisible();
  await expect(page.getByText("可以改", { exact: true })).toBeVisible();
  await expect(page.getByText("暫停中", { exact: true })).toBeVisible();
  await shot(page, info, "folders");
});

// ADR-0330 2b：設定頁把開放的資料夾改成只能看。測試扮小幫手，用配對碼裡的鑰匙驗 Touka 蓋的章。
const DRAFTS_PATH = "Z:\\E2E\\草稿";
// 三方共用的固定測資（Touka、小幫手的 pytest 也核對同一個值）
const REVOKE_VECTOR = "b38e5a7a63d367c30c4232b0da227b7e2c8c0abf28a687e8f297619b96ac9c59";

/** 縮小名單的章：和 Touka、小幫手相同；路徑與名稱的指紋、改法都綁進去。 */
function revokeStamp(key: Buffer, jobId: string, nonce: string, name: string, path: string, change: string): string {
  const message = JSON.stringify({
    act: "revoke",
    by: "owner_request",
    change,
    digest: fingerprint(path),
    job: jobId,
    nonce,
    shown: fingerprint(name),
    v: 2,
  });
  return createHmac("sha256", key).update(message, "ascii").digest("hex");
}

test("設定頁把開放的資料夾改成只能看：帶配對鑰匙的章，清單跟著改", async ({ page, request }, info) => {
  const fixedKey = Buffer.from(Array.from({ length: 32 }, (_, index) => index));
  expect(revokeStamp(fixedKey, "job-1", "A".repeat(22), "家 2026", "相片/家 2026", "read_only")).toBe(REVOKE_VECTOR);

  const { token, key } = await pairAndConnect(page, request);
  const instance = "e2e-".padEnd(22, "b");
  const report = await request.post(REPORT_URL, {
    headers: { "X-Touka-Local-Token": token },
    data: {
      protocol: PROTOCOL,
      instance,
      revision: 0,
      exposed: false,
      folders: [{ name: "草稿", path: DRAFTS_PATH, writable: true, usable: true }],
      omitted: 0,
    },
  });
  expect(report.status()).toBe(200);
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText(DRAFTS_PATH)).toBeVisible({ timeout: 15_000 });

  await page.getByRole("button", { name: "把「草稿」改成只能看" }).click();
  await expect(page.getByText(/確定把「草稿」改成只能看/)).toBeVisible();
  await shot(page, info, "revoke-confirm");
  await page.getByRole("button", { name: "確定", exact: true }).click();

  const job = await nextJob(request, token, key);
  expect(job.action).toBe("revoke");
  expect(job.args).toEqual({ name: "草稿", path: DRAFTS_PATH, change: "read_only" });
  expect(job.decision.decided_by).toBe("owner_request");
  expect(job.decision.digest).toBe(fingerprint(DRAFTS_PATH));
  expect(job.decision.shown).toBe(fingerprint("草稿"));
  expect(job.decision.signature).toBe(revokeStamp(key, job.id, job.decision.nonce, "草稿", DRAFTS_PATH, "read_only"));

  const answer = await request.post(RESULT_URL(job.id), {
    headers: { "X-Touka-Local-Token": token },
    data: { status: "ok", data: { name: "草稿", writable: false, instance, revision: 1 } },
  });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("已把「草稿」改成只能看。")).toBeVisible({ timeout: 15_000 });
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText("只能看", { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("可以改", { exact: true })).toHaveCount(0);
  await shot(page, info, "revoke-done");
});

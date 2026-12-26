import { expect, test, type Page } from "@playwright/test";
import {
  connectedText, helloAsHelper, helloProof, keyId, nextJob, openLocalHelperTab, pairAndConnect, pollAsHelper, PROTOCOL,
  replyStamp, runStamp, sha256, stamp, tellTouka,
} from "./lib/fake_helper";
import { loginInBrowser, shot } from "./lib/ui";

const WRONG_TOKEN = "e2e-not-the-real-pairing-code";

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
  expect(replyStamp(fixedKey, "poll", "P".repeat(22), body)).toBe(
    "294ba69e53af98dd4354eaa2d4875db5b155738a04370e8821470da6f34c7216",
  );
  // 跑程式與「可以開始嗎」（ADR-0353）
  const args = {
    command: "python -", input: 'print("完成")\n', folder: "ComfyUI", path: "相片/家 2026", subfolder: "",
    lease: "L".repeat(22), account: "a".repeat(64), soul: "soul", conversation: "c-1", reasons: "",
  };
  const decision = { nonce: "n".repeat(22), decided_by: "auto_review", digest: "", shown: "", signature: "" };
  expect(runStamp(fixedKey, { id: "job-1", args, decision })).toBe(
    "81e71841abb423a35a224b82e67f81957ca91f1e73d40de56c38ea201e9a752d",
  );
  const start = `{"act":"run_confirm","helper_nonce":"${"H".repeat(22)}","job":"job-1","nonce":"${"n".repeat(22)}","start":true}`;
  expect(replyStamp(fixedKey, "run_confirm", "H".repeat(22), Buffer.from(start))).toBe(
    "482704a5cdaa900821bf60fe1ab96fa9441d4646911a9733a7c991898522bbc8",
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
  await expect(page.getByText(/^已配對，但小幫手沒有連上/)).toBeVisible();
  await shot(page, info, "paired");

  // 舊版小幫手連上：設定頁教人按小幫手的「檢查更新」（ADR-0358）。
  // 放在正常連線之前：連上之後 20 秒內一律算已連線，看不到這句
  expect((await pollAsHelper(request, token, undefined, { protocol: PROTOCOL - 1 })).status()).toBe(409);
  await expect(page.getByText(/小幫手版本太舊：請在小幫手主視窗按「檢查更新」/)).toBeVisible({
    timeout: 15_000,
  });
  await shot(page, info, "older-helper");

  await helloAsHelper(request, key);
  expect((await pollAsHelper(request, WRONG_TOKEN)).status()).toBe(401);
  expect((await pollAsHelper(request, code)).status()).toBe(401);
  expect((await pollAsHelper(request, token, key)).status()).toBe(200);
  await expect(page.getByText(connectedText())).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "online");

  await page.reload();
  await openLocalHelperTab(page);
  await expect(page.getByText(connectedText())).toBeVisible();
  await expect(page.getByText("配對碼（只顯示這一次）")).toHaveCount(0);

  await page.getByRole("button", { name: "解除配對" }).click();
  await page.getByRole("button", { name: "確定", exact: true }).click();
  await expect(page.getByText("還沒有配對")).toBeVisible();
  expect((await pollAsHelper(request, token)).status()).toBe(401);
});

// ADR-0320：從設定頁請小幫手開放資料夾。測試扮小幫手，用配對碼裡的鑰匙驗 Touka 蓋的章。
// 路徑不以磁碟代號開頭：Touka 不判斷路徑，規則都在小幫手
const OPEN_PATH = "E2E/相片";

function openStamp(key: Buffer, jobId: string, nonce: string, path: string): string {
  return stamp(key, { act: "request_open", by: "owner_request", digest: sha256(path), job: jobId, nonce, shown: sha256(path) });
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
  expect(job.decision.digest).toBe(sha256(OPEN_PATH));
  expect(job.decision.shown).toBe(sha256(OPEN_PATH));
  expect(job.decision.signature).toBe(openStamp(key, job.id, job.decision.nonce, OPEN_PATH));

  const answer = await tellTouka(request, token, `jobs/${job.id}/result`, { status: "ok", data: { name: "相片", writable: false } });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("已開放「相片」（只能看）。")).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "open-done");
});

test("設定頁請小幫手開放資料夾：小幫手沒有開放時照實顯示", async ({ page, request }, info) => {
  const { token, key } = await pairAndConnect(page, request);
  await askToOpen(page);
  const job = await nextJob(request, token, key);
  const answer = await tellTouka(request, token, `jobs/${job.id}/result`, { status: "refused", code: "not_opened", message: "The user did not open that folder." });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("小幫手沒有開放這個資料夾：可能是你按了拒絕、這個位置不能開放，或它和已經開放的資料夾重疊。原因寫在小幫手的視窗。")).toBeVisible({ timeout: 15_000 });
  await shot(page, info, "open-refused");
});

// ADR-0330：小幫手回報開放名單，配對的人在設定頁看得到完整路徑。路徑是假的，不是任何人電腦上的位置。
const REPORTED_PATH = "Z:\\E2E\\範例\\筆記";

test("設定頁看到小幫手開放的資料夾（完整路徑、權限、暫停中）", async ({ page, request }, info) => {
  const { token } = await pairAndConnect(page, request);
  await expect(page.getByText("正在等小幫手回報開放中的資料夾。")).toBeVisible({ timeout: 15_000 });

  const report = await tellTouka(request, token, "folder-report", {
    protocol: PROTOCOL,
    instance: "e2e-".padEnd(22, "a"),
    revision: 0,
    exposed: false,
    folders: [
      { name: "筆記", path: REPORTED_PATH, writable: false, usable: true },
      { name: "草稿", path: "Z:\\E2E\\草稿", writable: true, usable: false },
    ],
    omitted: 0,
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
  return stamp(key, {
    act: "revoke", by: "owner_request", change, digest: sha256(path), job: jobId, nonce, shown: sha256(name),
  });
}

test("設定頁把開放的資料夾改成只能看：帶配對鑰匙的章，清單跟著改", async ({ page, request }, info) => {
  const fixedKey = Buffer.from(Array.from({ length: 32 }, (_, index) => index));
  expect(revokeStamp(fixedKey, "job-1", "A".repeat(22), "家 2026", "相片/家 2026", "read_only")).toBe(REVOKE_VECTOR);

  const { token, key } = await pairAndConnect(page, request);
  const instance = "e2e-".padEnd(22, "b");
  const report = await tellTouka(request, token, "folder-report", {
    protocol: PROTOCOL,
    instance,
    revision: 0,
    exposed: false,
    folders: [{ name: "草稿", path: DRAFTS_PATH, writable: true, usable: true }],
    omitted: 0,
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
  expect(job.decision.digest).toBe(sha256(DRAFTS_PATH));
  expect(job.decision.shown).toBe(sha256("草稿"));
  expect(job.decision.signature).toBe(revokeStamp(key, job.id, job.decision.nonce, "草稿", DRAFTS_PATH, "read_only"));

  const answer = await tellTouka(request, token, `jobs/${job.id}/result`, { status: "ok", data: { name: "草稿", writable: false, instance, revision: 1 } });
  expect(answer.status()).toBe(200);
  await expect(page.getByText("已把「草稿」改成只能看。")).toBeVisible({ timeout: 15_000 });
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText("只能看", { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("可以改", { exact: true })).toHaveCount(0);
  await shot(page, info, "revoke-done");
});

// ADR-0382：設定頁關掉一個資料夾上網。能不能上網另外回報；沒回報（舊版小幫手）就沒有這個按鈕。
test("設定頁關掉可以跑程式的資料夾上網：帶章送出，照小幫手說的顯示", async ({ page, request }, info) => {
  const { token, key } = await pairAndConnect(page, request);
  const instance = "e2e-".padEnd(22, "c");
  const [name, path] = ["遊戲", "Z:\\E2E\\遊戲"];
  const head = { protocol: PROTOCOL, instance, revision: 0 };
  const folders = [{ name, path, writable: true, usable: true, executable: true }];
  expect((await tellTouka(request, token, "folder-report", { ...head, exposed: false, folders, omitted: 0 })).status()).toBe(200);
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText(path)).toBeVisible({ timeout: 15_000 });
  const close = page.getByRole("button", { name: `關掉「${name}」上網` });
  await expect(close).toHaveCount(0);

  expect((await tellTouka(request, token, "network-report", { ...head, folders: [{ path, network: true }], workspace: null })).status()).toBe(200);
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(close).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(/可以上網$/)).toBeVisible();
  await close.click();
  await expect(page.getByText(/確定關掉「遊戲」上網/)).toBeVisible();
  await shot(page, info, "network-confirm");
  await page.getByRole("button", { name: "確定", exact: true }).click();

  const job = await nextJob(request, token, key);
  expect(job.args).toEqual({ name, path, change: "no_network" });
  expect(job.decision.signature).toBe(revokeStamp(key, job.id, job.decision.nonce, name, path, "no_network"));
  await expect(page.getByText(/已關掉/)).toHaveCount(0); // 小幫手還沒說好，不先說關掉了
  const answer = { status: "ok", data: { name, network: false, instance, revision: 1 } };
  expect((await tellTouka(request, token, `jobs/${job.id}/result`, answer)).status()).toBe(200);
  await expect(page.getByText(`已關掉「${name}」上網：關掉之前開始的程式會停下，之後在裡面跑的都連不出去。`)).toBeVisible({ timeout: 15_000 });
  expect((await pollAsHelper(request, token)).status()).toBe(200);
  await expect(page.getByText(/不能上網$/)).toBeVisible({ timeout: 15_000 });
  await expect(close).toHaveCount(0);
  await shot(page, info, "network-closed");
});

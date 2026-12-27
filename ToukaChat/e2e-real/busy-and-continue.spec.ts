import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createChat, createSoul, disableHooks, savedMessages } from "./lib/api";
import {
  busyRequest, FAKE_CUT_REPLY, FAKE_REST_REPLY, FAKE_TEXT_REPLY, MODEL_LENGTH_ONCE_REQUEST,
} from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0373：廠商忙線時等它、看得到倒數，等不到就停下、可以按「繼續」；寫到輸出上限自動接著寫。
// e2e 的連線是自訂連線（不串流），只有 429 會久等；串流的 503、529 用 pytest 驗。

const PAUSED = "廠商一直忙線，先停在這裡";
const GOING_ON = "寫到輸出上限，自動接著寫（1/3）";

let admin = "";

test.beforeEach(async ({ page }) => {
  admin = await adminLogin();
  await disableHooks(admin);
  await resetRecorders();
  await loginInBrowser(page);
});

/** 每段對話用自己的靈魂：失敗後這個檔會在新的行程重跑，共用的靈魂會撞名。 */
async function openNewChat(page: Page, id: string, title: string): Promise<void> {
  const soul = `${id}-soul`;
  await createSoul(admin, soul);
  await createChat(admin, { id, title, agentId: soul });
  await page.reload();
  await clickChatInList(page, title);
}

/** 倒數還有幾秒。 */
async function secondsLeft(page: Page): Promise<number> {
  const [, minutes, seconds] = (await page.getByRole("timer").innerText()).match(/約 (\d+):(\d\d) 後/) ?? [];
  return Number(minutes) * 60 + Number(seconds);
}

test("廠商忙線：看得到倒數，重新整理後接著數，等完就回答", async ({ page }, info) => {
  await openNewChat(page, "busy-chat", "忙線的對話");
  await sendMessage(page, busyRequest(25));
  const timer = page.getByRole("timer");
  await expect(timer).toContainText("第 1／8 次");
  expect(await secondsLeft(page)).toBeLessThanOrEqual(25);
  await expect.poll(() => secondsLeft(page)).toBeLessThanOrEqual(20);
  await shot(page, info, "countdown", timer);

  await page.reload(); // 不用 reloadAndSettle：接回串流後要等到回答完才算沒有請求在跑
  await clickChatInList(page, "忙線的對話");
  await expect(timer).toBeVisible();
  expect(await secondsLeft(page)).toBeLessThanOrEqual(20); // 不從 25 重數
  await shot(page, info, "countdown-after-reload", timer);

  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible({ timeout: 40_000 });
  await expect(timer).toHaveCount(0);
  expect((await modelCalls()).filter((call) => call.turnText.includes("E2E_MODEL_BUSY"))).toHaveLength(2);
});

test("倒數中按停止：倒數消失，不再送", async ({ page }) => {
  await openNewChat(page, "busy-stop-chat", "倒數中停止");
  await sendMessage(page, busyRequest(8));
  await expect(page.getByRole("timer")).toBeVisible();
  await page.getByTitle("停止").click();
  await expect(page.getByRole("timer")).toHaveCount(0);
  await expect(page.getByTitle("停止")).toHaveCount(0);

  await page.waitForTimeout(10_000); // 過了本來要再送的時間
  expect(await modelCalls()).toHaveLength(1);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(0);
});

test("廠商要等太久：馬上停下、寫明原因，按「繼續」做完", async ({ page }, info) => {
  await openNewChat(page, "busy-pause-chat", "要等一小時");
  await sendMessage(page, busyRequest(3600));
  const notice = page.getByText(PAUSED);
  await expect(notice).toBeVisible();
  await expect(page.getByRole("timer")).toHaveCount(0);
  await shot(page, info, "paused", notice);
  expect((await savedMessages(admin, "busy-pause-chat")).at(-1)).toMatchObject({ endedBy: "turn_provider_busy" });

  await page.getByRole("button", { name: "繼續", exact: true }).click();
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByRole("button", { name: "繼續", exact: true })).toHaveCount(0);
});

test("回覆寫到輸出上限：自動接著寫完，重新整理後還在", async ({ page }, info) => {
  await openNewChat(page, "auto-continue-chat", "寫長文");
  await sendMessage(page, MODEL_LENGTH_ONCE_REQUEST);
  const whole = page.getByText(`${FAKE_CUT_REPLY}${FAKE_REST_REPLY}`);
  const divider = page.getByRole("separator").filter({ hasText: GOING_ON });
  await expect(whole).toBeVisible();
  await expect(divider).toHaveCount(1);
  await expect(page.getByTestId("turn-warning-list")).toHaveCount(0);
  await expect(page.getByTitle("停止")).toHaveCount(0);
  await shot(page, info, "continued", divider);

  await page.reload();
  await clickChatInList(page, "寫長文");
  await expect(whole).toBeVisible();
  await expect(divider).toHaveCount(1);
  expect(await modelCalls()).toHaveLength(2);
});

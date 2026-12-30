import { expect, test, type Locator, type Page, type Request, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats, sendHeld } from "./lib/activity";
import { adminLogin, awakenSoulOf, login, savedMessages, type SavedMessage } from "./lib/api";
import { FAKE_BEFORE_TOOL_TEXT, FAKE_TEXT_REPLY } from "./lib/constants";
import {
  BACKEND_RESTART_TIMEOUT_MS, modelCalls, modelHolding, releaseModel, resetRecorders, restartBackend, turnCheckpointSettled,
  turnCheckpointSteps, turnRecords,
} from "./lib/control";
import { clickChatInList, composer, expectNoSaveNotice, loginInBrowser, openSystemPanel, sendMessage, shot } from "./lib/ui";

// 沒走完的也留下（ADR-0364 修訂）：按停止又關掉網頁、排了沒送達的補充、靈魂自己醒來做到一半，Touka 重開後
// 都還在那段對話裡。停止那則平常等一分鐘才由後端接回；這裡用重開代替等，走的是同一支接回。
// 改過的回覆，原本寫的也留著（ADR-0357 修訂），不用重開。
test.describe.configure({ mode: "serial" });

const REQUEST = "E2E_SEQ_RESTART:step 請先看一下檔案再回答"; // 讀完一個檔、下一次問模型時扣住
const STOPPED = "這一則停在這裡。";
const CUT = "Touka 重開，這一輪做到一半";
const TOO_LATE = "這句沒來得及送達";
const SAID = "對了，順便看一下第二章";

const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });
const replyIn = async (token: string, id: string) =>
  (await savedMessages(token, id)).find(({ role }) => role === "assistant") as SavedMessage & Record<string, unknown>;

test.beforeEach(async () => { await resetRecorders(); });
test.afterEach(async () => { await releaseModel(); });

/** 自己的靈魂與帳號、幾段空的對話，登入後打開第一段；回傳 email。 */
async function open(page: Page, name: string, soul: string, titles: string[]): Promise<string> {
  const { email, token } = await newSoulAccount(await adminLogin(), name, [soul]);
  await seedChats(token, titles.map((title, index) => ({ id: `${name}-${index}`, title, agentId: soul, updatedAt: 9 - index })));
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, titles[0]);
  return email;
}

/** 頁面離開（開著的串流會讓後端關不掉）、重開、再登入打開那段；回傳新的登入（密鑰每個行程不同）。 */
async function reopenAfterRestart(
  page: Page, email: string, title: string, how: "restart" | "kill" = "restart",
): Promise<string> {
  await page.goto("about:blank");
  await restartBackend(how);
  await resetRecorders();
  const token = await login(email, PASSWORD);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, title);
  return token;
}

/** AI 還在回的時候補一句：排在輸入框上面。 */
async function queueWords(page: Page): Promise<void> {
  const box = page.locator("textarea"); // 回覆中的提示字和平常不一樣，所以不用提示字找
  await box.fill(SAID);
  await box.press("Enter");
  await expect(page.getByRole("list", { name: "排隊中的補充" })).toContainText(SAID);
}

/** 淺色、深色、手機 375 寬各一張，手機上不能撐出橫向捲軸。換成手機版面整頁重畫，`fold` 裡的要再點開一次。 */
async function lookAt(page: Page, info: TestInfo, step: string, mark: Locator, fold?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, mark);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await fold?.click();
  await expect(mark).toBeVisible();
  expect(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll("[data-virtuoso-scroller]")]
    .filter((element) => element.scrollWidth > element.clientWidth + 1).length)).toBe(0);
  await shot(page, info, `${step}-dark-phone-375`, mark);
  await page.setViewportSize({ width: 1280, height: 720 });
}

/** 送出、扣住、按停止，而網頁來不及存：停止照常送到，其他寫入都送不出去。 */
async function stopWithoutSaving(page: Page, id: string): Promise<void> {
  await sendMessage(page, REQUEST);
  await modelHolding();
  const chat = new RegExp(`/v1/ui/sessions/${id}`);
  const isSave = (request: Request) =>
    chat.test(request.url()) && request.method() !== "GET" && !/\/stop(\?|$)/.test(request.url());
  await page.route(chat, (route) => isSave(route.request()) ? route.abort() : route.continue());
  // 要等到網頁自己那次存檔被擋下：後端先定稿、網頁慢一點才存的話，太早解除就真的存進去了
  const refused = page.waitForEvent("requestfailed", isSave);
  await stopButton(page).click();
  await refused;
  await expect.poll(() => turnCheckpointSettled(id)).toBe(true);
  await page.unrouteAll({ behavior: "ignoreErrors" });
}

/** 那則底下寫著沒送達；接著說的那句，不會自動帶上它。 */
async function markedButNotSent(page: Page, token: string, id: string): Promise<void> {
  await expect(page.getByRole("list", { name: "本回合中的補充" })).toHaveText(`${TOO_LATE}${SAID}`);
  await expect(composer(page)).toHaveValue("");
  expect((await replyIn(token, id)).interjections).toEqual([expect.objectContaining({ text: SAID, status: "undelivered" })]);
  await sendMessage(page, "接著說");
  await expect.poll(async () => (await modelCalls()).filter((call) => call.lastText.includes("接著說")).length).toBe(1);
  expect((await modelCalls()).filter((call) => call.allText.includes(SAID))).toEqual([]);
}

test("按停止就關掉網頁：重開後那一則還在，寫停在這裡，不算上次未完成", async ({ page }, info) => {
  test.setTimeout(BACKEND_RESTART_TIMEOUT_MS + 120_000); // 重開最久的時間，加上前後的步驟
  const id = "unfinished-stop-0";
  const email = await open(page, "unfinished-stop", "UnfinishedStop", ["停了就關掉"]);
  await stopWithoutSaving(page, id);

  const token = await reopenAfterRestart(page, email, "停了就關掉");
  await expect(page.getByText(STOPPED)).toBeVisible();
  await expect(page.getByText(FAKE_BEFORE_TOOL_TEXT)).toBeVisible();
  await expect(page.getByText(CUT)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "繼續", exact: true })).toHaveCount(0);
  await expectNoSaveNotice(page);
  const reply = await replyIn(token, id);
  expect(reply).toMatchObject({ generationStopped: true, steps: [{ tool: "read" }] });
  expect(["interrupted", "generationFailed", "settled"].filter((key) => key in reply)).toEqual([]);
  // 系統分頁查過一次才看：還沒查就沒有，不算
  const polled = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/stats"));
  await openSystemPanel(page);
  await polled;
  await expect(page.getByTestId("interrupted-runs-notice")).toHaveCount(0);
  await shot(page, info, "stopped");
});

test("按停止就關掉網頁、一分鐘內又打開：看得到那一則，要自己按才存", async ({ page }, info) => {
  const id = "unfinished-soon-0";
  const email = await open(page, "unfinished-soon", "UnfinishedSoon", ["停了又馬上打開"]);
  const token = await login(email, PASSWORD);
  await stopWithoutSaving(page, id);
  await page.reload();
  await composer(page).waitFor();
  await clickChatInList(page, "停了又馬上打開");
  await expect(page.getByText(FAKE_BEFORE_TOOL_TEXT)).toBeVisible();
  await expect(page.getByText("尚無法確認對話是否已保存。草稿仍保留，請先重新核對。")).toBeVisible();
  await shot(page, info, "soon");
  await page.getByRole("button", { name: "重新核對保存結果" }).click();
  await page.getByRole("button", { name: "僅重試保存" }).click();
  await expectNoSaveNotice(page);
  expect(await replyIn(token, id)).toMatchObject({ generationStopped: true, steps: [{ tool: "read" }] });
});

test("沒送達的補充：重開後留在那一則底下，不會自動送給靈魂", async ({ page }, info) => {
  test.setTimeout(BACKEND_RESTART_TIMEOUT_MS + 120_000);
  const email = await open(page, "unfinished-late", "UnfinishedLate", ["補充之後重開"]);
  await sendHeld(page);
  await queueWords(page);
  const token = await reopenAfterRestart(page, email, "補充之後重開");
  await expect(page.getByText(CUT)).toBeVisible();
  await lookAt(page, info, "restart", page.getByText(TOO_LATE));
  await markedButNotSent(page, token, "unfinished-late-0");
});

test("沒送達的補充：切去看別的對話、那一輪在背景做完，重新整理後留在那一則底下", async ({ page }, info) => {
  const email = await open(page, "unfinished-away", "UnfinishedAway", ["補充之後切走", "切過去看的"]);
  const token = await login(email, PASSWORD);
  await sendHeld(page);
  await queueWords(page);
  await clickChatInList(page, "切過去看的");
  await expect(page.getByRole("list", { name: "排隊中的補充" })).toHaveCount(0);
  await releaseModel();
  await expect.poll(async () => (await replyIn(token, "unfinished-away-0"))?.interjections).toHaveLength(1);

  await page.reload();
  await composer(page).waitFor();
  await clickChatInList(page, "補充之後切走");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByText(CUT)).toHaveCount(0);
  await expectNoSaveNotice(page);
  await shot(page, info, "away", page.getByText(TOO_LATE));
  await markedButNotSent(page, token, "unfinished-away-0");
});

test("靈魂自己醒來做到一半，Touka 重開：對話裡有做到一半的那則，和完整紀錄同一個編號", async ({ page }, info) => {
  test.setTimeout(BACKEND_RESTART_TIMEOUT_MS + 120_000);
  const id = "unfinished-pulse-0";
  const email = await open(page, "unfinished-pulse", "UnfinishedPulse", ["心跳做到一半"]);
  await awakenSoulOf("UnfinishedPulse", { sessionId: id, initPrompt: REQUEST });
  await modelHolding();
  await expect.poll(() => turnCheckpointSteps(id).length).toBeGreaterThan(0);

  const token = await reopenAfterRestart(page, email, "心跳做到一半", "kill");
  await expect(page.getByText(CUT)).toBeVisible();
  await expect(page.getByText(FAKE_BEFORE_TOOL_TEXT)).toBeVisible();
  await expect(page.getByRole("button", { name: "繼續", exact: true })).toBeVisible();
  const reply = await replyIn(token, id);
  expect(reply).toMatchObject({ interrupted: true, name: "UnfinishedPulse", steps: [{ tool: "read" }] });
  expect(new Set(turnRecords(id).map(({ nodeId }) => nodeId))).toEqual(new Set([reply.id]));
  await shot(page, info, "pulse");
});

test("改過的回覆：重新整理後點開看得到原本寫的，靈魂只看得到改過的", async ({ page }, info) => {
  const id = "unfinished-edited-0";
  const changed = "改過的回覆：請用藍色。";
  const email = await open(page, "unfinished-edited", "UnfinishedEdited", ["改了它的回覆"]);
  const token = await login(email, PASSWORD);
  await sendMessage(page, "先說一句");
  const reply = page.locator(".group\\/msg").filter({ hasText: FAKE_TEXT_REPLY });
  await expect(reply).toBeVisible();
  await expect(stopButton(page)).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  await reply.hover();
  await reply.getByTitle("編輯").click();
  await page.locator("textarea").first().fill(changed);
  await page.getByRole("button", { name: "儲存修改" }).click();
  await expect.poll(async () => (await replyIn(token, id)).content).toBe(changed);
  const fold = page.getByRole("button", { name: "這則改過，點開看原本寫的" });
  await expect(fold).toBeVisible(); // 改完當下就有

  await page.reload();
  await composer(page).waitFor();
  await clickChatInList(page, "改了它的回覆");
  await expect(page.getByText(changed)).toBeVisible();
  const original = page.getByText(FAKE_TEXT_REPLY);
  await expect(original).toHaveCount(0); // 收著
  await shot(page, info, "folded");
  await fold.click();
  await expect(original).toBeVisible();
  await lookAt(page, info, "open", original, fold);

  await sendMessage(page, "接著說");
  await expect.poll(async () => (await savedMessages(token, id)).length).toBe(4);
  const calls = (await modelCalls()).filter((call) => call.lastText.includes("接著說"));
  expect(calls).toHaveLength(1);
  expect(calls[0].allText).toContain(changed);
  expect(calls[0].allText).not.toContain(FAKE_TEXT_REPLY);
  expect(await replyIn(token, id)).toMatchObject({ content: changed, replacedContent: FAKE_TEXT_REPLY });
});

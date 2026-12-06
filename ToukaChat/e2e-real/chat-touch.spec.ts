import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, setChatHome } from "./lib/api";
import { holdModelCall, modelCalls, modelHolding, releaseModel } from "./lib/control";
import { CHAT_TOUCH_HAND, CHAT_TOUCH_HEAD, CHAT_TOUCH_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0348 修訂 B2（Touka 娘前置 PR B2）：家對話裡的成品，打開開關後，真人點框會送一句固定的話。
// 框自己呼叫、框搶焦點、剛回完補點、在想時點，都不送；送出的那一則不附預覽結果，也不動輸入框。
// 每分鐘上限、夾附件、等著送出時切對話只用單元測試（要等一分鐘、要走檔案選擇器、時序靠計時器）。

const FRAME = 'iframe[title="Web Artifact"]';
/** 頁面的 ACTIVATION_WINDOW_MS（5.5 秒）再留一點。 */
const ACTIVATION_WAIT_MS = 6_500;
/** 等這麼久都沒送出，才算「不送」：比合併時間（1.5 秒）與冷卻期都長。 */
const QUIET_MS = 7_000;

async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

const touchSwitch = (page: Page) => page.getByRole("switch", { name: "讓點擊送進對話" });
const inFrame = (page: Page, id: string) => page.frameLocator(FRAME).locator(`#${id}`);

/** 模型收到的點擊句子（使用者那一輪的最後一則）。 */
async function touchTurns(): Promise<string[]> {
  return (await modelCalls()).filter((call) => call.lastRole === "user" && !call.reviewer && call.lastText.includes("妳"))
    .map((call) => call.lastText);
}

test("點擊成品送回一句固定的話：開關、真人判斷、冷卻、在想時不收、重建後關掉", async ({ browser }, info) => {
  const soul = "ChatTouchSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "chat-touch", [soul]);
  await seedChats(token, [{ id: "chat-touch", title: "點擊", agentId: soul, updatedAt: 1 }]);
  await setChatHome(token, "chat-touch", soul);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await row(page, `${soul}，家對話：點擊`).getByText(soul).click();
    await sendMessage(page, CHAT_TOUCH_REQUEST);
    await replyDone(page);
    await expect(inFrame(page, CHAT_TOUCH_HEAD)).toBeVisible();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "false");

    // 1. 開關關著：點頭不送（框自己每秒也在點）
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await page.waitForTimeout(3_000);
    expect(await touchTurns()).toEqual([]);

    // 2. 只按開關、不點框：框每秒搶焦點再自己點，按開關得來的真人操作不算點框
    await touchSwitch(page).click();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "true");
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toEqual([]);
    await shot(page, info, "switch-on");

    // 3. 真人點擊：停掉框的自動點（evaluate 不算真人操作），等過有效期，點頭 3 下、手 1 下
    const frame = await (await page.locator(FRAME).elementHandle())?.contentFrame();
    await frame?.evaluate(() => (window as unknown as { stopAuto: () => void }).stopAuto());
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    for (let i = 0; i < 3; i += 1) await inFrame(page, CHAT_TOUCH_HEAD).click();
    await inFrame(page, CHAT_TOUCH_HAND).click();
    const sentence = "（點了點妳的頭 3 下，又握了握妳的手）";
    await expect(page.getByText(sentence, { exact: true })).toBeVisible();
    await replyDone(page);
    await expect.poll(touchTurns).toHaveLength(1);
    const [turn] = await touchTurns();
    expect(turn).toContain(sentence);
    expect(turn).not.toContain("<artifact_checks>"); // 上一則回覆的成品有預覽結果，點擊送出不附
    await shot(page, info, "touch-sent");

    // 4. 回完補點：框在回到待機時自己點，剛回完與冷卻期都擋下
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toHaveLength(1);

    // 5. 輸入框：打字（上層的操作）後過了有效期才點；送出後輸入框的字還在
    await composer(page).click();
    await page.keyboard.type("草稿");
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await expect(page.getByText("（點了點妳的頭）", { exact: true })).toBeVisible();
    await replyDone(page);
    expect(await touchTurns()).toHaveLength(2);
    await expect(composer(page)).toHaveValue("草稿");

    // 6. 在想時點擊：扣住模型時點頭不送；放行回完後也不補送
    await holdModelCall(1);
    await sendMessage(page, "E2E 點擊：扣住這一輪");
    await modelHolding();
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await page.waitForTimeout(2_000);
    await releaseModel();
    await replyDone(page);
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toHaveLength(2);

    // 7. 重建：切程式碼再切回預覽，開關關掉
    await page.getByRole("button", { name: "程式碼", exact: true }).click();
    await expect(page.locator(FRAME)).toHaveCount(0);
    await page.getByRole("button", { name: "預覽", exact: true }).click();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "false");
    await shot(page, info, "after-remount");
  } finally {
    await context.close();
  }
});

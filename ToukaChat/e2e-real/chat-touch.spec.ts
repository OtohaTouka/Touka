import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, savedMessages, setChatHome } from "./lib/api";
import { holdModelCall, modelCalls, modelHolding, releaseModel } from "./lib/control";
import { CHAT_TOUCH_BOUNCED, CHAT_TOUCH_HAND, CHAT_TOUCH_HEAD, CHAT_TOUCH_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0348 修訂 B2（Touka 娘前置 PR B2）：家對話裡的成品，打開開關後，真人點框會送一句固定的話。
// 框自己呼叫、框搶焦點（含之後的按鍵）、剛回完補點、在想時點，都不送；送出的那一則不附預覽結果，也不動輸入框。
// 焦點不是真人點進框的而被拒時，開關下方整行說明怎麼解開，不截斷、不把預覽壓扁（2026-12-08）。
// 只用單元測試的：每分鐘上限（e2e 要多跑約 30 秒的 4 批，假計時器更準）、夾附件（要走檔案選擇器）、等著送出時切對話（時序靠計時器）。

const FRAME = 'iframe[title="Web Artifact"]';
/** 頁面的 ACTIVATION_WINDOW_MS（5.5 秒）再留一點。 */
const ACTIVATION_WAIT_MS = 6_500;
/** 等這麼久都沒送出，才算「不送」：比合併時間（1.5 秒）與冷卻期都長。 */
const QUIET_MS = 7_000;
/** 提示出現時預覽框最多少多高：4 行 12 px 字（zh-TW 提示在最窄的預覽約 3 行）。 */
const MAX_FRAME_SHRINK_PX = 64;

async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

const touchSwitch = (page: Page) => page.getByRole("switch", { name: "讓點擊送進對話" });
const refocusNotice = (page: Page) => page.getByText("剛才那下沒算", { exact: false });
const inFrame = (page: Page, id: string) => page.frameLocator(FRAME).locator(`#${id}`);
/** 呼叫框裡的 stopAuto／startAuto（evaluate 不算真人操作）。 */
async function auto(page: Page, name: "stopAuto" | "startAuto"): Promise<void> {
  const frame = await (await page.locator(FRAME).elementHandle())?.contentFrame();
  await frame?.evaluate((fn) => (window as unknown as Record<string, () => void>)[fn](), name);
}

/** 這個測試開始前假模型已經收過幾次（同一個假模型，別的測試的點擊句子不算；ADR-0351 PR 4 加了形象的點擊）。 */
let callsBefore = 0;

/** 模型收到的點擊句子（使用者那一輪的最後一則）。 */
async function touchTurns(): Promise<string[]> {
  return (await modelCalls()).slice(callsBefore)
    .filter((call) => call.lastRole === "user" && !call.reviewer && call.lastText.includes("妳"))
    .map((call) => call.lastText);
}

test("點擊成品送回一句固定的話：開關、真人判斷、冷卻、在想時不收、重建後關掉", async ({ browser }, info) => {
  callsBefore = (await modelCalls()).length;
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

    // 1. 開關關著：停掉框的自動點、先點回頁面、等過有效期再真的點框，其他條件都成立，只有開關關著
    await auto(page, "stopAuto");
    await composer(page).click();
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toEqual([]);

    // 2. 只按開關、不點框：框每秒搶焦點再自己點，按開關得來的真人操作不算；搶到焦點後你按的鍵也不算。
    //    b：框把焦點彈回頁面再搶回（記成頁面剛有操作，那時的真人操作可能是頁面本身的，不出提示）；
    //    等過有效期再按 a（直接 touch）：只差焦點，出提示
    await auto(page, "startAuto");
    const frameHeightBefore = (await page.locator(FRAME).boundingBox())!.height;
    await touchSwitch(page).click();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "true");
    await page.waitForTimeout(QUIET_MS);
    await expect.poll(() => page.evaluate(() => document.activeElement?.tagName)).toBe("IFRAME"); // 真的搶到了
    await page.keyboard.press("b");
    await expect(inFrame(page, CHAT_TOUCH_BOUNCED)).toHaveText("false"); // 前提：焦點真的彈回頁面了
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await expect(refocusNotice(page)).toHaveCount(0); // 等完才驗：提示出現後會留著，等於驗了整段
    await page.keyboard.press("a");
    await expect(refocusNotice(page)).toBeVisible();
    const layout = await refocusNotice(page).evaluate((el) => ({
      clipped: el.scrollWidth > el.clientWidth,
      share: el.getBoundingClientRect().width / (el.parentElement as HTMLElement).getBoundingClientRect().width,
    }));
    expect(layout.clipped).toBe(false); // 不截斷
    expect(layout.share).toBeGreaterThanOrEqual(0.8); // 自己一行，不擠成直欄
    const frameHeightAfter = (await page.locator(FRAME).boundingBox())!.height;
    expect(frameHeightBefore - frameHeightAfter).toBeLessThanOrEqual(MAX_FRAME_SHRINK_PX); // 預覽沒被壓扁
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toEqual([]);
    await shot(page, info, "switch-on");

    // 2b. 真人的卡住路徑：停掉自動點、關掉再打開開關（清提示），馬上點頭（剛打開開關：被拒、不出提示，焦點也不算
    //     乾淨地進了框）；等過有效期再點頭：只差焦點，出提示。這兩下不送，由第 3 段的累計驗
    await auto(page, "stopAuto");
    await touchSwitch(page).click();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "false");
    await touchSwitch(page).click();
    await expect(refocusNotice(page)).toHaveCount(0);
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await expect(refocusNotice(page)).toHaveCount(0);
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await expect(refocusNotice(page)).toBeVisible();
    await shot(page, info, "refocus-notice");

    // 3. 真人點擊（照提示做）：點回頁面（焦點離開框），等過有效期，點頭 3 下、手 1 下；收下時提示消失
    await composer(page).click();
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    for (let i = 0; i < 3; i += 1) await inFrame(page, CHAT_TOUCH_HEAD).click();
    await inFrame(page, CHAT_TOUCH_HAND).click();
    const sentence = "（摸了摸妳的頭 3 下，又握了握妳的手）";
    await expect(page.getByText(sentence, { exact: true })).toBeVisible();
    await expect(refocusNotice(page)).toHaveCount(0);
    await replyDone(page);
    await expect.poll(touchTurns).toHaveLength(1); // 第 2、2b 段的點擊都沒送
    const [turn] = await touchTurns();
    expect(turn).toContain(sentence);
    expect(turn).not.toContain("<artifact_checks>"); // 上一則回覆的成品有預覽結果，點擊送出不附
    // 存下的那則標成點擊送出，打字送出的沒有（ADR-0356：那一輪的審查不放寬）
    const sentOrigins = (await savedMessages(token, "chat-touch"))
      .filter((message) => message.role === "user").map((message) => message.origin);
    expect(sentOrigins).toEqual([undefined, "touch"]);
    await shot(page, info, "touch-sent");

    // 4. 回完補點：框在回到待機時自己點，剛回完與冷卻期都擋下
    await page.waitForTimeout(QUIET_MS);
    expect(await touchTurns()).toHaveLength(1);

    // 5. 輸入框：打字（上層的操作）後過了有效期才點；送出後輸入框的字還在
    await composer(page).click();
    await page.keyboard.type("草稿");
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await inFrame(page, CHAT_TOUCH_HEAD).click();
    await expect(page.getByText("（摸了摸妳的頭）", { exact: true })).toBeVisible();
    await replyDone(page);
    expect(await touchTurns()).toHaveLength(2);
    await expect(composer(page)).toHaveValue("草稿");

    // 6. 在想時點擊：扣住模型時點頭不送；放行回完後也不補送
    await holdModelCall(1);
    await sendMessage(page, "E2E 點擊：扣住這一輪");
    await modelHolding();
    await page.waitForTimeout(ACTIVATION_WAIT_MS); // 按 Enter 的上層操作過期：擋下這一下的只剩「在想」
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

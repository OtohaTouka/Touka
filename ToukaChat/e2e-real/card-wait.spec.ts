import { expect, type Page, test } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, autonomyConfig, sessionActivity, stopChat } from "./lib/api";
import { paddedWriteRequest } from "./lib/constants";
import { holdModelCall, modelHolding, releaseModel } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, openChat, openSideMenu, sendMessage, shot } from "./lib/ui";

// ADR-0370（第二批 C4）：你在場的網頁那一輪，審批卡不倒數，寫「會等你回來」；重新整理後一樣。
// 按「我先離開」卡片收回（顯示收回的徽章），提醒列改說已降級、只留「我還在」；按「我還在」就收起，
// 只剩「我先離開」。

const WAITS = "會等你回來";
const LEAVE = "我先離開";
const STILL_HERE = "我還在";

test("審批卡等你回來；按「我先離開」收回，按「我還在」恢復", async ({ page }, info) => {
  const soul = "CardWaitSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "card-wait", [soul]);
  await seedChats(token, [{ id: "card-wait", title: "卡片等你", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  const leave = page.getByRole("button", { name: LEAVE, exact: true });
  const stillHere = page.getByRole("button", { name: STILL_HERE, exact: true });
  try {
    await clickChatInList(page, "卡片等你");
    await sendMessage(page, paddedWriteRequest("card-wait.txt"));
    await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(WAITS)).toBeVisible();
    await expect(page.getByText(/秒後自動拒絕/)).toHaveCount(0);
    await expect(leave).toBeVisible();
    await expect(stillHere).toHaveCount(0);
    await shot(page, info, "card-waits");

    await page.reload();
    await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(WAITS)).toBeVisible();
    await expect(page.getByText(/秒後自動拒絕/)).toHaveCount(0);

    // 卡片收回之後模型會再被叫一次：先扣住，這一輪才會停在「已降級」讓我們看提醒列
    await holdModelCall(1);
    const left = page.waitForResponse(
      (response) => /\/presence\/leave\?/.test(response.url()) && response.request().method() === "POST",
    );
    await leave.click();
    expect((await left).status()).toBe(200);
    await expect(approveButton(page)).toHaveCount(0, { timeout: 10_000 });
    await expect(page.getByText("改用沒人在場的規則，已收回，沒有執行")).toBeVisible();
    await modelHolding();
    await expect(page.getByText("已改用沒人在場的規則（你先離開了，或超過 1 小時沒有操作）。")).toBeVisible();
    await expect(stillHere).toBeVisible();
    await expect(leave).toHaveCount(0);
    await shot(page, info, "after-leave");

    await stillHere.click();
    await expect(stillHere).toHaveCount(0);
    await expect(leave).toBeVisible();
    await shot(page, info, "after-still-here");
    await releaseModel();
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(token, "card-wait")]);
  }
  await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
});

/** 重新開頁再走到安全設定的「少按卡」，回傳每一個開關（之後加的也算）。 */
async function relaxationSwitches(page: Page) {
  await openChat(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("系統管理", { exact: true }).first().click();
  await page.getByText("安全設定", { exact: true }).first().click();
  await expect(page.getByRole("heading", { name: "少按卡", exact: true })).toBeVisible();
  const switches = page.locator('[role="switch"][id^="relaxation-"]');
  await expect(switches.first()).toBeVisible();
  return switches.all();
}

test("少按卡：全部關掉存檔，重新開頁還是關、其他設定不變；再打開也一樣", async ({ page }, info) => {
  const token = await adminLogin();
  const before = await autonomyConfig(token);
  await loginInBrowser(page);
  await relaxationSwitches(page);
  await expect(page.getByRole("switch", { name: "寫進專案的 > 與變數改交審查員", exact: true })).toBeVisible();
  for (const on of [false, true]) {
    for (const toggle of await relaxationSwitches(page)) {
      await expect(toggle).toBeChecked({ checked: !on });
      await toggle.click();
    }
    const saved = page.waitForResponse(
      (response) => /\/autonomy$/.test(response.url()) && response.request().method() === "POST",
    );
    await page.getByRole("button", { name: "儲存開關", exact: true }).click();
    expect((await saved).status()).toBe(200);
    const [first, ...rest] = await relaxationSwitches(page);
    for (const toggle of [first, ...rest]) await expect(toggle).toBeChecked({ checked: on });
    const after = await autonomyConfig(token);
    expect(Object.values(after.relaxations ?? {})).toEqual([first, ...rest].map(() => on));
    expect({ ...after, relaxations: before.relaxations }).toEqual(before);
    await shot(page, info, on ? "switches-on" : "switches-off", first);
  }
});

test("少按卡：說明寫到開著的技能附的檔，淺色、深色、手機寬都看得完整", async ({ page }, info) => {
  await loginInBrowser(page);
  await relaxationSwitches(page);
  const help = page.getByText("讀開著的技能附的檔也一樣"); // ADR-0388：和「只看不改」同一個開關
  await expect(help).toHaveCount(1);
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `help-${theme}`, help);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 縮成手機寬度會整頁重新掛上，對話清單的抽屜也會打開
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(help).toBeVisible();
  expect(await help.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await shot(page, info, "help-dark-phone-375", help);
});

test("一般使用者的設定裡沒有安全設定，看不到「少按卡」", async ({ page }) => {
  const { email } = await newSoulAccount(await adminLogin(), "card-wait-member", ["CardWaitMemberSoul"]);
  await loginInBrowser(page, email, PASSWORD);
  await openChat(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await expect(page.getByText("主題設定", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("系統管理", { exact: true })).toHaveCount(0);
  await expect(page.getByText("安全設定", { exact: true })).toHaveCount(0);
  await expect(page.locator('[role="switch"][id^="relaxation-"]')).toHaveCount(0);
});

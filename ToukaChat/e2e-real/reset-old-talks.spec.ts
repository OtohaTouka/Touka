import { randomBytes } from "node:crypto";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, disableHooks } from "./lib/api";
import { ENV_PASSWORD } from "./lib/constants";
import { archivedMessages, backupsWithOldTalks, hasOldTalksFolder } from "./lib/control";
import { longHistory } from "./lib/history";
import { loginInBrowser, shot, splitFromSidebar } from "./lib/ui";

// 重置靈魂時的勾「連舊對話也清掉」（ADR-0390）：預設不勾，搬進舊對話庫的都留著、結果也說沒有清；
// 勾了就整個刪掉，重置前自動做的那份備份裡還有。
const SOUL = "ResetOldTalks";
const OTHER = "BesideOldTalks"; // 沒重置的那個，它的對話要還在
const TICK = "連舊對話也清掉（預設不勾）";
const KEPT = "舊對話庫沒有清：以前搬進去的舊對話（有的話）還在，靈魂還查得到。";
const CLEARED = "舊對話庫清掉了，以前搬進去的舊對話（有的話）靈魂查不到了。";
const UNFINISHED = "舊對話庫沒有清完，或沒辦法確認";
const REFUSED = "伺服器不收這個請求，什麼都沒有重置。";
const PHONE = { width: 375, height: 812 };

const dialog = (page: Page) => page.getByRole("dialog", { name: /^重置代理人/ });

/** 在使用者頁打開這個靈魂的重置視窗。 */
async function openReset(page: Page): Promise<Locator> {
  await page.goto("/?view=settings&tab=users");
  if (page.viewportSize()?.width === PHONE.width) {
    await expect(page.getByRole("dialog").getByRole("tree")).toBeVisible(); // 對話清單的抽屜蓋在上面
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
  }
  await page.getByText(SOUL, { exact: true }).last().locator("xpath=ancestor::div[2]").getByRole("button", { name: "重置資料" }).click();
  await expect(dialog(page)).toBeVisible();
  await expect(dialog(page).getByRole("checkbox", { name: TICK })).not.toBeChecked();
  return dialog(page);
}

async function submit(asked: Locator): Promise<void> {
  await asked.getByPlaceholder(SOUL).fill(SOUL);
  await asked.getByPlaceholder(/你的帳號密碼/).fill(process.env[ENV_PASSWORD] ?? "");
  await asked.getByRole("button", { name: "確認重置" }).click();
}

/** 淺色、深色各一張；視窗整塊在畫面裡（太長就在裡面捲），沒有一塊比視窗寬。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
  const { width, height } = page.viewportSize()!;
  const box = (await dialog(page).boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(width);
  expect(box.y + box.height).toBeLessThanOrEqual(height);
  const tooWide = await dialog(page).evaluate((shown) => [shown, ...shown.querySelectorAll("*")].filter((one) =>
    one.scrollWidth > one.clientWidth + 1 && getComputedStyle(one).display !== "inline").map((one) => one.outerHTML.slice(0, 200)));
  expect(tooWide).toEqual([]);
}

test("重置靈魂：預設留著舊對話庫，勾了才整個刪掉，備份裡還有", async ({ page, browser }, info) => {
  test.setTimeout(300_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  const { email, token } = await newSoulAccount(admin, "reset-old-talks", [SOUL, OTHER]);
  const image = () => `data:image/png;base64,${randomBytes(920_000).toString("base64")}`; // 合起來約 8.6 MB：超過 8 MB 才切
  await seedChats(token, [{
    id: "reset-old-talks-1", title: "重置前的旅行照片", agentId: SOUL, updatedAt: 10,
    messages: longHistory("ResetOldTalks", 10, { withImage: [1, 2, 3, 4, 5, 6, 7], image }),
  }, { id: "reset-old-talks-2", title: "旁邊那個靈魂的閒聊", agentId: OTHER, updatedAt: 5, messages: longHistory("BesideOldTalks", 1) }]);
  const his = await (await browser.newContext()).newPage();
  await loginInBrowser(his, email, PASSWORD);
  await splitFromSidebar(his, "重置前的旅行照片");
  await expect(his.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
  const moved = archivedMessages(SOUL);
  expect(Object.keys(moved).length).toBeGreaterThanOrEqual(2);

  // 不勾：對話清了，舊對話庫一則沒少，畫面說沒有清
  await loginInBrowser(page);
  let asked = await openReset(page);
  await expect(asked).toContainText("搬進舊對話庫的舊對話會留著，靈魂還查得到，但看不到裡面的照片。");
  await lookAt(page, info, "1-not-ticked");
  await submit(asked);
  await expect(asked).toContainText(KEPT, { timeout: 60_000 });
  await lookAt(page, info, "2-kept");
  expect(archivedMessages(SOUL)).toEqual(moved);
  await his.reload();
  await expect(row(his, /旁邊那個靈魂的閒聊/)).toBeVisible();
  await expect(row(his, /重置前的旅行照片/)).toHaveCount(0);

  // 手機寬度，伺服器不認得這個勾、和沒清完的樣子：這兩次不送到伺服器
  await page.setViewportSize(PHONE);
  asked = await openReset(page);
  await asked.getByRole("checkbox", { name: TICK }).click();
  await expect(asked).toContainText("別人和這個靈魂聊過的也在裡面，會一起刪掉。");
  await lookAt(page, info, "3-ticked-phone-375", asked.getByRole("checkbox", { name: TICK }));
  const scrub = asked.getByRole("checkbox", { name: /^一併清除備份/ }); // 兩個都勾最長：裡面要能捲
  await scrub.click();
  await expect(asked.getByRole("button", { name: "我了解，清除備份裡的記憶" })).toBeVisible();
  await lookAt(page, info, "3-both-phone-375");
  await scrub.click();
  await page.route(`**/v1/admin/agents/${SOUL}/reset`, (route) => route.fulfill({ status: 422, json: {
    detail: [{ type: "extra_forbidden", loc: ["body", "clear_old_conversations"], msg: "Extra inputs are not permitted" }],
  } }));
  await submit(asked);
  await expect(page.getByText(REFUSED)).toBeVisible();
  await lookAt(page, info, "4-refused-phone-375");
  await expect(asked.getByRole("checkbox", { name: TICK })).toBeChecked();
  await page.unroute(`**/v1/admin/agents/${SOUL}/reset`);
  await page.route(`**/v1/admin/agents/${SOUL}/reset`, (route) => route.fulfill({ json: {
    agent_id: SOUL, clean: false, backup: null, retained: [], scrub: null,
    stores: [{ name: "legacy", purged: 0, remaining: 1, error: "purge_failed" }],
  } }));
  await submit(asked);
  await expect(asked).toContainText(UNFINISHED);
  await lookAt(page, info, "4-unfinished-phone-375");
  await page.unroute(`**/v1/admin/agents/${SOUL}/reset`);
  await page.setViewportSize({ width: 1280, height: 720 });

  // 勾了：送的是真的，資料夾整個不見；重置前自動做的備份裡還有
  const before = backupsWithOldTalks(SOUL);
  asked = await openReset(page);
  await asked.getByRole("checkbox", { name: TICK }).click();
  await expect(asked).toContainText("搬進舊對話庫的舊對話，靈魂之後查不到。");
  await lookAt(page, info, "5-ticked");
  await submit(asked);
  await expect(asked).toContainText(CLEARED, { timeout: 60_000 });
  await lookAt(page, info, "6-cleared");
  expect(hasOldTalksFolder(SOUL)).toBe(false);
  expect(backupsWithOldTalks(SOUL)).toBe(before + 1);

  // 之後按「查看結果」還看得到
  await asked.getByRole("button", { name: "完成" }).click();
  await page.reload();
  await page.getByRole("button", { name: "查看結果" }).click();
  await expect(dialog(page)).toContainText(CLEARED);
  await his.context().close();
});

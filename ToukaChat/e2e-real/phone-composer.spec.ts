import { expect, test, type Locator, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats, sendHeld } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { releaseModel } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, shot } from "./lib/ui";

// 手機寬度：靈魂名字再長，輸入框右下的「傳送」「停止」「排隊」都要整顆在框裡。
test.use({ viewport: { width: 375, height: 812 } });
test.afterEach(async () => { await releaseModel(); });

async function expectInsideComposer(page: Page, button: Locator): Promise<void> {
  const box = (await page.locator("div.rounded-2xl").filter({ has: composer(page) }).last().boundingBox())!;
  const place = (await button.boundingBox())!;
  expect(place.x).toBeGreaterThanOrEqual(box.x);
  expect(place.x + place.width).toBeLessThanOrEqual(box.x + box.width);
}

test("名字很長的靈魂：平常的傳送、回覆中的停止和排隊都沒有被切掉", async ({ page }, info) => {
  const soul = "AVeryLongSoulNameForThePhone";
  const { email, token } = await newSoulAccount(await adminLogin(), "phone-composer", [soul]);
  await seedChats(token, [{ id: "phone-composer", title: "手機輸入框", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  // 手機第一次進來抽屜是開的
  await clickChatInList(page, "手機輸入框");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("combobox").filter({ hasText: soul })).toBeVisible();
  await expectInsideComposer(page, page.getByRole("button", { name: "傳送", exact: true }));
  await sendHeld(page);
  await expectInsideComposer(page, page.getByTitle("停止", { exact: true }));
  await expectInsideComposer(page, page.getByRole("button", { name: "排隊", exact: true }));
  await shot(page, info, "replying");
});

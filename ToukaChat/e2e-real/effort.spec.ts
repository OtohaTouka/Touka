import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 思考強度選單（ADR-0363 PR 7）：模型不收就沒有這個選單；收的話選了記在這段對話，下一則請求帶著它。
// 測試環境連不到 Claude，所以第二段把等級換成 Claude 的，後端仍是真的：假模型照樣回覆。

const CHAT = "選思考強度的對話";
const OTHER = "另一段對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("思考強度：不收的模型沒有選單；選了之後每則都帶著，別的對話不受影響", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "EffortSoul", []);
  for (const [id, title] of [["effort-chat", CHAT], ["effort-other", OTHER]]) {
    await createChat(admin, { id, title, agentId: "EffortSoul", updatedAt: SEED_EPOCH_MS });
  }
  await loginInBrowser(page);
  const asked = page.waitForResponse("**/v1/ui/effort-levels*");
  await clickChatInList(page, CHAT);
  expect(await (await asked).json()).toEqual({ levels: [] });
  const menu = page.getByRole("combobox", { name: "思考強度" });
  await expect(menu).toHaveCount(0);

  await page.route("**/v1/ui/effort-levels*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { levels: ["low", "medium", "high", "xhigh", "max"] } });
  });
  await clickChatInList(page, OTHER);
  await clickChatInList(page, CHAT);
  await menu.click();
  await shot(page, info, "menu");
  await page.getByRole("option", { name: "思考：高", exact: true }).click();

  // 存對話的請求也有 messages（一棵樹），聊天的是一串
  const sent = page.waitForRequest((one) => one.method() === "POST" && Array.isArray(one.postDataJSON()?.messages));
  await sendMessage(page, "想久一點");
  expect((await sent).postDataJSON()).toMatchObject({ effort: "high" });
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  await page.reload();
  await clickChatInList(page, CHAT);
  await expect(menu).toHaveText("思考：高");
  await clickChatInList(page, OTHER);
  await expect(menu).toHaveText("思考：預設");
  await shot(page, info, "kept");
});

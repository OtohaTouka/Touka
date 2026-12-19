import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, sessionActivity, stopChat } from "./lib/api";
import { CARD_OTHER_FIELDS, paddedWriteRequest } from "./lib/constants";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 審批卡只逐一列出工具宣告的欄位（approval-args，ADR-0345；ADR-0295 實際驗證）。假模型叫 write 時多塞數字鍵
// 「0」～「5」與塞滿換行的 _ctx：卡上照 write 的定義列 scope、path、content，其他收成最後一列，沒有「0」那一列、
// 收起的那一列沒有換行；重新整理後卡片照樣顯示；最後按拒絕，卡片收掉。

const OTHER_LABEL = `${CARD_OTHER_FIELDS}:`;

/** 卡上參數那一格：從「其他欄位」那一列往上兩層。 */
function argsBox(page: Page) {
  return page.getByText(OTHER_LABEL, { exact: true }).locator("xpath=../..");
}

/** 卡上每一列的鍵，照畫面的順序。 */
async function cardKeys(page: Page): Promise<string[]> {
  const labels = await argsBox(page).locator(":scope > div > span:first-child").allTextContents();
  return labels.map((label) => label.replace(/:$/, ""));
}

async function expectCard(page: Page): Promise<void> {
  await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(OTHER_LABEL, { exact: true })).toBeVisible();
  expect(await cardKeys(page)).toEqual(["scope", "path", "content", CARD_OTHER_FIELDS]);
  // 收起的項目短的在前：數字鍵在前，最長的 _ctx 排最後、被 200 字截掉；換行都轉義或轉成 ⏎
  const folded = page.getByText(OTHER_LABEL, { exact: true }).locator("xpath=following-sibling::span[1]");
  const text = (await folded.textContent()) ?? "";
  expect(text).toMatch(/^"0": "/);
  expect(text).toMatch(/…\(\+\d+ chars\)$/);
  expect(text).not.toContain("\n");
}

test("審批卡：多塞的數字鍵與系統鍵收成最後一列，重新整理後照樣，按拒絕收掉", async ({ page }, info) => {
  const soul = "ApprovalCardFieldsSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "card-fields", [soul]);
  await seedChats(token, [{ id: "card-fields", title: "審批卡欄位", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  try {
    await clickChatInList(page, "審批卡欄位");
    await sendMessage(page, paddedWriteRequest("card-fields.txt"));
    await expectCard(page);
    await shot(page, info, "card-folded");

    await page.reload();
    await expectCard(page);

    await page.getByRole("button", { name: "拒絕", exact: true }).click();
    await expect(approveButton(page)).toHaveCount(0);
    await shot(page, info, "card-rejected");
  } finally {
    // 中途失敗時卡片沒人回，逾時後代理人會再呼叫一次模型：一律停下，停不掉的話下面那行會紅
    await Promise.allSettled([stopChat(token, "card-fields")]);
  }
  await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
});

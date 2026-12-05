import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, sessionActivity, stopChat } from "./lib/api";
import {
  HIDDEN_PATH_CODES,
  hiddenCharsPathOnCard,
  hiddenWriteRequest,
  unshowablePath,
  unshowableWriteRequest,
} from "./lib/constants";
import { sandboxHasFile } from "./lib/control";
import { afterToolReply, approveButton, lastToolResultForModel } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 審批卡把看不見的字畫成記號（approval-hidden-chars，ADR-0346；ADR-0295 實際驗證）。
// 一、假模型叫 write，路徑夾著不換行空格、零寬空格、右到左覆寫：按任何按鈕之前，卡上的路徑是三個記號，
//    整頁文字裡沒有原本的字；重新整理後照樣；按拒絕收掉。截圖給人看記號的括號有沒有字形。
// 二、路徑夾著換頁字元：卡片畫不出執行時的讀法，不跳卡、不執行，模型收到「卡片畫不出來」的拒絕。

/** 卡上某一列的值。 */
function cardValue(page: Page, key: string) {
  return page.getByText(`${key}:`, { exact: true }).locator("xpath=following-sibling::span[1]");
}

async function expectMarkedCard(page: Page, name: string): Promise<void> {
  await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
  await expect(cardValue(page, "path")).toHaveText(hiddenCharsPathOnCard(name));
  const pageText = await page.locator("body").innerText();
  for (const code of HIDDEN_PATH_CODES) {
    expect(pageText, `U+${code.toString(16)}`).not.toContain(String.fromCodePoint(code));
  }
}

test("審批卡：路徑裡看不見的字畫成記號，重新整理後照樣，按拒絕收掉", async ({ page }, info) => {
  const soul = "ApprovalHiddenCharsSoul";
  const name = "card-hidden";
  const { email, token } = await newSoulAccount(await adminLogin(), "card-hidden", [soul]);
  await seedChats(token, [{ id: "card-hidden", title: "看不見的字", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  try {
    await clickChatInList(page, "看不見的字");
    await sendMessage(page, hiddenWriteRequest(name));
    await expectMarkedCard(page, name);
    await shot(page, info, "card-marked");

    await page.reload();
    await expectMarkedCard(page, name);

    await page.getByRole("button", { name: "拒絕", exact: true }).click();
    await expect(approveButton(page)).toHaveCount(0);
  } finally {
    // 中途失敗時卡片沒人回，逾時後代理人會再呼叫一次模型：一律停下，停不掉的話下面那行會紅
    await Promise.allSettled([stopChat(token, "card-hidden")]);
  }
  await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
});

test("審批卡：路徑夾著換頁字元時不跳卡、不執行，模型收到畫不出來的拒絕", async ({ page }, info) => {
  const soul = "ApprovalUnshowableSoul";
  const name = "card-unshowable";
  const { email, token } = await newSoulAccount(await adminLogin(), "card-unshowable", [soul]);
  await seedChats(token, [{ id: "card-unshowable", title: "畫不出來", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  try {
    await clickChatInList(page, "畫不出來");
    await sendMessage(page, unshowableWriteRequest(name));
    await expect(afterToolReply(page)).toBeVisible({ timeout: 30_000 });
    await expect(approveButton(page)).toHaveCount(0);
    expect(sandboxHasFile(unshowablePath(name))).toBe(false);
    expect(await lastToolResultForModel()).toContain("approval_card_unshowable");

    // 沒執行的那一步寫「沒有執行：write」、參數是空的（原本的路徑不上畫面）；點開看結果
    await page.getByText("沒有執行：write", { exact: true }).click();
    await expect(page.getByText(/cannot show these arguments/).first()).toBeVisible();
    await shot(page, info, "card-unshowable");
  } finally {
    await Promise.allSettled([stopChat(token, "card-unshowable")]);
  }
  await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
});

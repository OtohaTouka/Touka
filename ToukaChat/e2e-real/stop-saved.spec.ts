import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats, sendHeld } from "./lib/activity";
import { adminLogin, savedSnapshot } from "./lib/api";
import { paddedWriteRequest } from "./lib/constants";
import { modelCalls, releaseModel } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, composer, expectNoSaveNotice, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 按「停止」：後端答應停好了，停下來的那一則就存好，不跳「尚無法確認對話是否已保存」，下一則送得出去。
interface SavedTree { messages: { messages: Record<string, { role: string; generationStopped?: boolean }> } }

const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });

async function savedNodes(token: string, id: string): Promise<string[]> {
  const { messages } = (await savedSnapshot(token, id)).session as unknown as SavedTree;
  return Object.values(messages.messages).map((node) => (node.generationStopped ? `${node.role}（停止）` : node.role));
}

/** 開好一段對話、送出一則（預設扣住模型）、按停止，等到停下來的那一則存好。 */
async function stopOnce(page: Page, id: string, soul: string, send = sendHeld): Promise<string> {
  const { email, token } = await newSoulAccount(await adminLogin(), id, [soul]);
  await seedChats(token, [{ id, title: id, agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, id);
  await send(page);
  await stopButton(page).click();
  await expect.poll(() => savedNodes(token, id)).toEqual(["user", "assistant（停止）"]);
  return token;
}

test.afterEach(async () => { await releaseModel(); });

test("按停止：不跳保存提示，下一則直接送得出去", async ({ page }, info) => {
  const token = await stopOnce(page, "stop-saved-next", "StopSavedNext");
  await expect(stopButton(page)).toHaveCount(0);
  await expect(page.getByText("這一則停在這裡。")).toBeVisible();
  await expectNoSaveNotice(page);
  await shot(page, info, "stopped");
  await releaseModel();
  await sendMessage(page, "下一則");
  await expect.poll(() => savedNodes(token, "stop-saved-next")).toEqual(["user", "assistant（停止）", "user", "assistant"]);
  await expect(composer(page)).toHaveValue("");
  await expectNoSaveNotice(page);
});

test("按停止後重新整理：停止的標示還在，也不跳保存提示", async ({ page }) => {
  const token = await stopOnce(page, "stop-saved-reload", "StopSavedReload");
  await page.reload();
  await composer(page).waitFor();
  await expect(page.locator("[data-index]").last()).toBeVisible();
  await expect(stopButton(page)).toHaveCount(0);
  await expectNoSaveNotice(page);
  expect(await savedNodes(token, "stop-saved-reload")).toEqual(["user", "assistant（停止）"]);
});

test("等核准時按停止：重新整理後寫沒有執行、沒有能按的卡，下一則也照實告訴靈魂", async ({ page }, info) => {
  const token = await stopOnce(page, "stop-saved-card", "StopSavedCard", async (opened) => {
    await sendMessage(opened, paddedWriteRequest("stop-saved-card.txt"));
    await expect(approveButton(opened)).toBeVisible({ timeout: 30_000 });
  });
  await page.reload();
  await composer(page).waitFor();
  await expect(page.getByText("1 個沒有執行")).toBeVisible();
  await expect(approveButton(page)).toHaveCount(0);
  await expectNoSaveNotice(page);
  await shot(page, info, "card-not-run");
  await sendMessage(page, "停下來之後");
  await expect.poll(() => savedNodes(token, "stop-saved-card")).toEqual(["user", "assistant（停止）", "user", "assistant"]);
  const next = (await modelCalls()).map((call) => JSON.stringify(call)).filter((call) => call.includes("停下來之後"));
  expect(next.at(-1)).toContain("沒有執行（這一輪停下時還在等核准）");
});

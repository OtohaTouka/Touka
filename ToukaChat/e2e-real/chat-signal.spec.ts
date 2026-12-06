import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { holdModelCall, modelHolding, releaseModel } from "./lib/control";
import { CHAT_SIGNAL_ELEMENT, CHAT_SIGNAL_REQUEST, CHAT_SIGNAL_SHY_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0348（Touka 娘前置 PR A）：成品框收得到對話狀態（待機／在想）與畫面上最後一則回覆的情緒標籤；
// 回覆下方顯示情緒小標記；之後的回覆沒有新成品時框不換；框重建後頁面重送目前的狀態。

const FRAME = 'iframe[title="Web Artifact"]';

async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

function signal(page: Page) {
  return page.frameLocator(FRAME).locator(`#${CHAT_SIGNAL_ELEMENT}`);
}

test("成品框跟著對話狀態與情緒標籤變，回覆下方有小標記", async ({ browser }, info) => {
  const soul = "ChatSignalSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "chat-signal", [soul]);
  await seedChats(token, [{ id: "chat-signal", title: "對話狀態", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "對話狀態");

    await sendMessage(page, CHAT_SIGNAL_REQUEST);
    await replyDone(page);
    await expect(signal(page)).toHaveText("idle/happy", { timeout: 30_000 });
    await expect(page.getByText("表情：開心")).toBeVisible();

    // 第二輪：扣住模型，框裡是「在想」，表情維持上一則；第一則的小標記還在
    await holdModelCall(1);
    await sendMessage(page, CHAT_SIGNAL_SHY_REQUEST);
    await modelHolding();
    await expect(signal(page)).toHaveText("thinking/happy");
    await expect(page.getByText("表情：開心")).toBeVisible();
    await shot(page, info, "thinking");
    await releaseModel();
    await replyDone(page);
    // 第二則沒有新成品：框還是第一個成品，換成這則的表情
    await expect(signal(page)).toHaveText("idle/shy", { timeout: 30_000 });
    await expect(page.getByText("表情：害羞")).toBeVisible();

    // 切到程式碼再切回預覽：框重建，新的「我在」之後頁面重送目前的狀態
    await page.getByRole("button", { name: "程式碼", exact: true }).click();
    await expect(page.locator(FRAME)).toHaveCount(0);
    await page.getByRole("button", { name: "預覽", exact: true }).click();
    await expect(signal(page)).toHaveText("idle/shy", { timeout: 30_000 });
    await shot(page, info, "after-remount");
  } finally {
    await context.close();
  }
});

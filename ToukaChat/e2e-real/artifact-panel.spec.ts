import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { ARTIFACT_HTML_REQUEST, ARTIFACT_HTML_TEXT, ARTIFACT_REACT_BUTTON, ARTIFACT_REACT_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// artifact-feedback PR 1：React 成品照一般寫法開頭 import React 也能預覽、能按；
// 成品區一律舊的在前，回覆結束停在最新的，左邊較舊、右邊較新和編號同方向。

/** 等這一輪真的結束：停止鈕只在送出中出現。要先看到這輪的內容再等，免得還沒開始就判定結束。 */
async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

test("React 成品 import React 能預覽；成品區由舊到新、停在最新的", async ({ browser }, info) => {
  const soul = "ArtifactPanelSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "artifact-panel", [soul]);
  await seedChats(token, [{ id: "artifact-panel", title: "成品區", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "成品區");

    // 第一則：React 計數器，框裡的 React 真的掛上去、按得動
    await sendMessage(page, ARTIFACT_REACT_REQUEST);
    const react = page.frameLocator('iframe[title="React Artifact"]');
    const counter = react.getByRole("button", { name: new RegExp(ARTIFACT_REACT_BUTTON) });
    await expect(counter).toContainText("0 次", { timeout: 30_000 });
    // 回覆結束時清單會照完整歷史重新擷取一次（串流中加的成品換成帶來源回覆的），預覽框重掛；
    // 等結束後再按，之後重新擷取沿用同一個編號，計數不會歸零
    await replyDone(page);
    await expect(counter).toContainText("0 次");
    await counter.click();
    await expect(counter).toContainText("1 次");
    await shot(page, info, "react-counter");

    // 第二則：HTML 成品；回覆結束停在最新的「2 / 2」，較新灰掉
    await sendMessage(page, ARTIFACT_HTML_REQUEST);
    await expect(page.frameLocator('iframe[title="Web Artifact"]').getByText(ARTIFACT_HTML_TEXT)).toBeVisible({ timeout: 30_000 });
    await replyDone(page);
    await expect(page.getByText("2 / 2")).toBeVisible();
    await expect(page.getByRole("button", { name: /較新/ })).toBeDisabled();
    await shot(page, info, "newest-selected");

    // 按較舊回到第一個（編號變小），再按較新回到最新
    await page.getByRole("button", { name: /較舊/ }).click();
    await expect(page.getByText("1 / 2")).toBeVisible();
    await expect(react.getByRole("button", { name: new RegExp(ARTIFACT_REACT_BUTTON) })).toBeVisible();
    await page.getByRole("button", { name: /較新/ }).click();
    await expect(page.getByText("2 / 2")).toBeVisible();
    await shot(page, info, "back-to-newest");
  } finally {
    await context.close();
  }
});

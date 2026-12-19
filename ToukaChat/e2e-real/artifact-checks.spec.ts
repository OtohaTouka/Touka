import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { modelCalls } from "./lib/control";
import { ARTIFACT_BLOCKED_HOST, ARTIFACT_BOOM, ARTIFACT_CHECKS_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0339：一則回覆裡五種會出問題的成品，逐一顯示預覽後再送下一則；模型在下一輪收到的訊息尾端
// 有 <artifact_checks>，列出網頁丟錯、React 匯入 recharts、流程圖語法錯、外部資源被擋、框自己換頁。

/** 等這一輪真的結束：停止鈕只在送出中出現。 */
async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

/** 這個預覽的檢查有結果了（不是「正在檢查」）。 */
async function checked(page: Page, text: RegExp): Promise<void> {
  await expect(page.getByText(text)).toBeVisible({ timeout: 30_000 });
}

test("預覽結果在下一輪附給靈魂看", async ({ browser }, info) => {
  const soul = "ArtifactChecksSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "artifact-checks", [soul]);
  await seedChats(token, [{ id: "artifact-checks", title: "預覽結果", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "預覽結果");

    await sendMessage(page, ARTIFACT_CHECKS_REQUEST);
    await expect(page.getByText("5 / 5")).toBeVisible({ timeout: 30_000 });
    await replyDone(page);

    // 最新的（第 5 個）載入後自己跳到 about:blank：移除框、說明原因
    await checked(page, /預覽換到了別的網址（可能是點了連結）/);
    await shot(page, info, "navigated");
    const older = page.getByRole("button", { name: /較舊/ });
    // 第 4 個：外部 script 被離線規則擋下
    await older.click();
    await expect(page.getByText("4 / 5")).toBeVisible();
    await checked(page, /這次檢查：出錯/);
    // 第 3 個：流程圖語法錯
    await older.click();
    await expect(page.getByText("3 / 5")).toBeVisible();
    await checked(page, /這次檢查：出錯/);
    // 第 2 個：React 匯入 recharts
    await older.click();
    await expect(page.getByText("2 / 5")).toBeVisible();
    await checked(page, /這次檢查：出錯/);
    // 第 1 個：網頁丟錯
    await older.click();
    await expect(page.getByText("1 / 5")).toBeVisible();
    await checked(page, /這次檢查：出錯/);
    await shot(page, info, "error-status");

    const before = (await modelCalls()).length;
    await sendMessage(page, "E2E 第二輪：看一下剛才的結果");
    await replyDone(page);
    const calls = (await modelCalls()).slice(before).filter((call) => call.lastRole === "user");
    expect(calls.length).toBeGreaterThan(0);
    const sent = calls[0].lastText;
    const block = sent.slice(sent.indexOf("<artifact_checks>"), sent.indexOf("</artifact_checks>"));
    expect(block).toContain("not a message from the user");
    expect(block).toContain(ARTIFACT_BOOM);
    expect(block).toContain("recharts");
    expect(block).toMatch(/- mermaid "[^"]*": error/);
    expect(block).toContain(ARTIFACT_BLOCKED_HOST);
    expect(block).toContain("the preview moved to another address");
    // 第一輪沒有上一則回覆，不附
    const first = (await modelCalls()).find((call) => call.lastText.includes(ARTIFACT_CHECKS_REQUEST));
    expect(first?.lastText).not.toContain("<artifact_checks>");
  } finally {
    await context.close();
  }
});

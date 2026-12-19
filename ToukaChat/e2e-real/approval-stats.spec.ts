import { expect, test } from "@playwright/test";
import { adminLogin, approvalStats, countOf, disableHooks, latestSessionId, savedSnapshot, sessionActivity, stopChat } from "./lib/api";
import { reviewBreakerRequest } from "./lib/constants";
import { releaseModel, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, newChatWith, openChat, openSystemPanel, sendMessage, shot, switchToAuto } from "./lib/ui";

// 核准卡統計與卡上的固定第一句（ADR-0355）：同一輪連派 4 次子代理，審查員每次都轉人；前 3 張按拒絕
// （按核准會把連續次數歸零，就到不了熔斷），第 4 張是熔斷卡，第一句寫「審查員沒有看過」。之後統計頁
// 看得到熔斷的次數增加。統計檔在各規格之間共用，只比差值。

const NOT_SEEN = "這次審查員沒有看過這個動作，請看清內容再決定。";
const MODEL_LEAD = /^審查員看過但沒有放行，要你決定。/;

test.afterEach(async () => {
  await releaseModel();
});

test("連續轉人到熔斷：熔斷卡第一句固定，統計頁看得到增加", async ({ page }, info) => {
  const adminToken = await adminLogin();
  // hook 要人確認時執行器跳過審查員，先關掉 hooks
  await disableHooks(adminToken);
  await resetRecorders();
  const before = await approvalStats(adminToken);
  await loginInBrowser(page);
  await openChat(page);
  await newChatWith(page);
  await switchToAuto(page);
  // 模式存進存檔後才送：執行時看的是存檔裡的模式
  await expect
    .poll(async () => (await savedSnapshot(adminToken, await latestSessionId(adminToken))).session.auth_level)
    .toBe("Auto");
  const sessionId = await latestSessionId(adminToken);
  try {
    await sendMessage(page, reviewBreakerRequest());
    const leads = page.getByTestId("review-code-text");
    const rejected = page.getByText("已拒絕", { exact: true });
    for (let card = 1; card <= 3; card++) {
      await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
      await expect(leads.last().locator("p").first()).toHaveText(MODEL_LEAD);
      await page.getByRole("button", { name: "拒絕", exact: true }).click();
      // 等這一張變成「已拒絕」，不等「批准」消失：下一張卡可能馬上就出來，中間的空檔看不到
      await expect(rejected).toHaveCount(card);
    }
    await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
    await expect(leads.last().locator("p").first()).toHaveText(NOT_SEEN);
    await expect(leads.last()).toContainText("核准這張會讓這一輪恢復自動審查");
    await shot(page, info, "breaker-card", leads.last());
    await page.getByRole("button", { name: "拒絕", exact: true }).click();
    await expect(rejected).toHaveCount(4);
    await expect(approveButton(page)).toHaveCount(0);
  } finally {
    await Promise.allSettled([stopChat(adminToken, sessionId)]);
  }
  await expect.poll(async () => (await sessionActivity(adminToken)).streams).toEqual([]);

  // 背景寫入：等到熔斷、卡數、問了模型的審查都增加（前一條規格的寫入可能晚到，卡數與審查只看「至少」）
  await expect
    .poll(async () => {
      const after = await approvalStats(adminToken);
      return {
        breaker: countOf(after.by_review_code, "p7_breaker") - countOf(before.by_review_code, "p7_breaker"),
        cards: after.cards_total - before.cards_total >= 4,
        model: countOf(after.reviews_by_code, "model") - countOf(before.reviews_by_code, "model") >= 3,
      };
    })
    .toEqual({ breaker: 1, cards: true, model: true });

  await openSystemPanel(page);
  await page.getByRole("button", { name: /核准卡統計/ }).click();
  const panel = page.getByTestId("approval-stats");
  await expect(panel.getByTestId("approval-stats-review-code")).toContainText("連續被擋暫停");
  await expect(panel.getByTestId("approval-stats-not-counted")).toContainText("本機小幫手");
  await shot(page, info, "stats-panel", panel);
});

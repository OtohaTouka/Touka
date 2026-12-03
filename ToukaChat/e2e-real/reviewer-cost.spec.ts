import { expect, test } from "@playwright/test";
import { adminLogin, disableHooks, latestSessionId, savedSnapshot } from "./lib/api";
import { subagentRequest } from "./lib/constants";
import { modelCalls, releaseModel, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, newChatWith, openChat, reloadAndSettle, sendMessage, shot, switchToAuto } from "./lib/ui";

// 審查員花費（ADR-0342 PR C）：Auto 送審的那一輪，活動列在本回合花費後面加「審查員 $…」，存進存檔，
// 重新整理後還在。測試後端把審查員設成假模型、一律放行（ADR-0295 決定 13），派子代理在 Auto 會送審。

let adminToken = "";

// 本回合花費在前、審查員花費在後；審查員的金額不是零（假模型把審查員的用量放大）。本回合的 token 不含
// 審查員那份：主代理每次 2 token，審查員 10,500，加進去就會變成五位數
const COSTS_IN_ORDER = /本回合 \d{1,3} tok · \$\d+\.\d{4}.*審查員 \$(?!0\.0000)\d+\.\d{4}/;

// hook 要人確認時執行器跳過審查員，先關掉 hooks
test.beforeEach(async ({ page }) => {
  adminToken = await adminLogin();
  await disableHooks(adminToken);
  await resetRecorders();
  await loginInBrowser(page);
  await openChat(page);
});

test.afterEach(async () => {
  await releaseModel();
});

test("Auto 送審：本回合花費後面有審查員花費，不跳批准，重新整理後還在", async ({ page }, info) => {
  await newChatWith(page);
  await switchToAuto(page);
  // 模式存進存檔後才送：執行時看的是存檔裡的模式
  await expect
    .poll(async () => (await savedSnapshot(adminToken, await latestSessionId(adminToken))).session.auth_level)
    .toBe("Auto");

  await sendMessage(page, subagentRequest());
  const strip = page.getByTestId("agent-activity-strip").last();
  await expect(strip).toHaveText(COSTS_IN_ORDER);
  await expect(approveButton(page)).toHaveCount(0);
  const reviews = (await modelCalls()).filter((call) => call.reviewer);
  expect(reviews.length).toBeGreaterThan(0);
  expect(reviews.every((call) => call.allText.includes("dispatch_subagent"))).toBe(true);
  await shot(page, info, "reviewed", strip);

  await reloadAndSettle(page);
  await expect(page.getByTestId("agent-activity-strip").last()).toHaveText(COSTS_IN_ORDER);
  await shot(page, info, "reloaded", strip);
});

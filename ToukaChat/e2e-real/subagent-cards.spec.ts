import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, disableHooks, SOUL_TOOLS } from "./lib/api";
import { SOUL_ID, SUBAGENT_HOLD_GOAL, subagentHoldRequest } from "./lib/constants";
import { modelHolding, releaseModel, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, openChat, openSystemPanel, selectSoul, sendMessage, shot } from "./lib/ui";

// 子代理卡片（ADR-0342 PR B）：派工那一步是一張卡片，寫代號、還在不在跑、目標前段，做完後寫派法。
// 每個情境開新對話：假模型的工具編號固定是 call_1，同一段對話派兩次會撞號。

let adminToken = "";

// 工具清單沒有 mission_tools 的靈魂：派子代理時等它做完，不走背景
const SYNC_SOUL = "SubagentSync";

function subagentCard(page: Page) {
  return page.getByRole("group", { name: "子代理" });
}

function toolGroupToggle(page: Page) {
  return page.getByTestId("tool-group-row").getByRole("button").first();
}

/** 派工要批准（Manual），批准後等子代理自己的第一次模型呼叫被扣住。 */
async function dispatchAndHold(page: Page, tag: string): Promise<void> {
  await sendMessage(page, subagentHoldRequest(tag));
  await approveButton(page).click();
  await modelHolding();
}

/**
 * 放行後子代理跑完：那一組工具沒有要人注意的了，自己收起來（沒按過才會自己收），再按開。
 * 不盲按：收起來之前按，會變成把開著的那組關掉。
 */
async function releaseAndReopen(page: Page): Promise<void> {
  await releaseModel();
  await expect(toolGroupToggle(page)).toHaveAttribute("aria-expanded", "false");
  await toolGroupToggle(page).click();
  await expect(toolGroupToggle(page)).toHaveAttribute("aria-expanded", "true");
}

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

test("背景派工：跑的時候卡片和上方都看得到，做完後卡片留下派法，Token Usage 有這一筆", async ({ page }, info) => {
  await selectSoul(page);
  const goal = `${SUBAGENT_HOLD_GOAL}背景`;
  await dispatchAndHold(page, "背景");

  const card = subagentCard(page);
  await expect(card).toContainText("subagent");
  await expect(card).toContainText("還在跑");
  await expect(card).toContainText(goal);
  await expect(card).toContainText("背景執行，之後讀結果");
  // 在跑的子代理列在最新回覆上方（狀態每 8 秒查一次）
  const running = page.getByRole("button", { name: "目前 1 個子代理在跑" });
  await running.click();
  await expect(page.getByRole("listitem").filter({ hasText: `subagent：${goal}` })).toBeVisible();
  await shot(page, info, "running");

  await releaseAndReopen(page);
  await expect(running).toHaveCount(0);
  await expect(card).toContainText("背景執行，之後讀結果");
  await expect(card).not.toContainText("還在跑");
  await shot(page, info, "finished", card);

  // 子代理的花費記在它自己身上，Token Usage 寫是誰派的、做什麼（每 8 秒更新）
  await openSystemPanel(page);
  const usageRow = page.getByText(`子代理・派它的：${SOUL_ID}・${goal}`);
  await expect(usageRow).toBeVisible();
  await shot(page, info, "token-usage", usageRow);
});

test("等結果派工：跑的時候卡片寫還在跑，做完後寫等它做完", async ({ page }, info) => {
  await createSoul(adminToken, SYNC_SOUL, SOUL_TOOLS.filter((tool) => tool !== "mission_tools"));
  await openChat(page);
  await selectSoul(page, SYNC_SOUL);
  await dispatchAndHold(page, "等結果");

  const card = subagentCard(page);
  await expect(card).toContainText("還在跑");
  await expect(card).toContainText(`${SUBAGENT_HOLD_GOAL}等結果`);
  await shot(page, info, "running");

  await releaseAndReopen(page);
  await expect(card).toContainText("等它做完");
  await expect(card).not.toContainText("還在跑");
  await expect(card).not.toContainText("背景執行");
  await shot(page, info, "finished", card);
});

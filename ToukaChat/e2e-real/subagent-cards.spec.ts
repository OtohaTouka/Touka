import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createSoul, disableHooks, latestSessionId, savedSnapshot, SOUL_TOOLS } from "./lib/api";
import {
  FAKE_AFTER_TOOL_REPLY,
  FAKE_TEXT_REPLY,
  MISSING_FILE,
  SOUL_ID,
  SUBAGENT_HOLD_GOAL,
  subagentHoldRequest,
  subagentQueueRequest,
} from "./lib/constants";
import { modelHolding, releaseModel, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import {
  loginInBrowser, newChatWith, openChat, openSystemPanel, reloadAndSettle, selectSoul, sendMessage, shot, switchToAuto,
} from "./lib/ui";

// 子代理卡片（ADR-0342 PR B）：派工那一步是一張卡片，寫代號、還在不在跑、目標前段，做完後寫派法。
// 每個情境開新對話：假模型的工具編號固定是 call_1，同一段對話派兩次會撞號。

let adminToken = "";

// 工具清單沒有 mission_tools 的靈魂：派子代理時等它做完，不走背景
const SYNC_SOUL = "SubagentSync";
// 多一個 find 的靈魂：子代理的工具不會比派它的靈魂多
const STEPS_SOUL = "SubagentSteps";
// 也是等它做完：按停止那一條自己用，和上面那條分開
const STOP_SOUL = "SubagentStop";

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
  // 沒叫工具的子代理：步驟區塊寫沒有用工具，完整輸出照樣看得到（ADR-0359）
  await stepsToggle(page).click();
  await expect(card).toContainText("沒有用工具");
  await expect(card.getByRole("button", { name: /^完整輸出/ })).toBeVisible();
  await shot(page, info, "finished", card);
});

function stepsToggle(page: Page) {
  return subagentCard(page).getByRole("button", { name: /^子代理做了什麼/ });
}

/** 改成手機寬，關掉窄畫面蓋在上面的側欄：它還沒出現就按 Esc 的話關不到。 */
async function goNarrow(page: Page): Promise<void> {
  await page.setViewportSize({ width: 390, height: 800 });
  const drawer = page.getByRole("dialog", { name: "導覽選單" });
  await expect(drawer).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);
}

/** 打開的步驟區塊：失敗的讀檔（有原因）、成功的找檔案、結果種類與完整輸出都在。 */
async function expectFinishedSteps(page: Page): Promise<void> {
  const card = subagentCard(page);
  await expect(stepsToggle(page)).toHaveText("子代理做了什麼（2 步）");
  await expect(card.getByRole("button", { name: /read/ })).toContainText(MISSING_FILE);
  await expect(card.getByText("read 執行失敗")).toBeVisible();
  await expect(card.getByRole("button", { name: /find/ })).toBeVisible();
  await expect(card.getByText("find 執行失敗")).toHaveCount(0);
  await expect(card).toContainText("結果：部分完成或未確認"); // 假模型不附回報塊
  await card.getByRole("button", { name: /^完整輸出/ }).click();
  await expect(card.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
}

// ADR-0359 PR 3：子代理叫了哪些工具、怎麼結束的、寫了什麼，卡片上看得到
test("背景派工：跑的時候步驟自己打開並跟上，做完和重新整理後都還看得到", async ({ page }, info) => {
  await createSoul(adminToken, STEPS_SOUL, [...SOUL_TOOLS, "find"]);
  await openChat(page);
  await selectSoul(page, STEPS_SOUL);
  await sendMessage(page, "E2E_CALL_SUBAGENT_STEPS:go 請派子代理");
  await approveButton(page).click();
  await modelHolding(); // 讀檔失敗的結果回來了，子代理停在下一次模型呼叫

  const card = subagentCard(page);
  await expect(stepsToggle(page)).toHaveText("子代理做了什麼（1 步）");
  await expect(stepsToggle(page)).toHaveAttribute("aria-expanded", "true");
  await expect(card).toContainText("還在跑");
  await card.getByRole("button", { name: /read/ }).click();
  await expect(card).toContainText(/not found|不存在|找不到/i);
  await shot(page, info, "steps-running", card);

  await releaseModel();
  await modelHolding(); // 第二個工具也做完了
  await expect(stepsToggle(page)).toHaveText("子代理做了什麼（2 步）");

  await releaseModel();
  await expect(card).not.toContainText("還在跑");
  // 剛才按開過裡面的步驟：子代理結束時不會自己收起來，正在看的內容還在
  await expect(toolGroupToggle(page)).toHaveAttribute("aria-expanded", "true");
  await expect(card).toContainText(/not found|不存在|找不到/i);
  await expectFinishedSteps(page);
  // 主代理自己的工具還是只有派工那一步
  await expect(toolGroupToggle(page)).toHaveText("已調用 1 個工具：dispatch_subagent");
  await shot(page, info, "steps-finished", card);

  await reloadAndSettle(page);
  await toolGroupToggle(page).click();
  await stepsToggle(page).click();
  await expectFinishedSteps(page);
  await shot(page, info, "steps-reloaded", card);

  // 手機寬度：步驟縮排三層，不能把卡片撐寬
  await goNarrow(page);
  await expect(toolGroupToggle(page)).toHaveAttribute("aria-expanded", "false"); // 換版面後重畫，展開重來
  await toolGroupToggle(page).click();
  await stepsToggle(page).click();
  await expectFinishedSteps(page);
  expect(await card.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
  expect((await card.boundingBox())?.width ?? 999).toBeLessThan(390);
  // 工具名稱要看得到，不能被完成時間擠掉
  const nameWidth = await card.getByText("已調用：read").evaluate((node) => node.scrollWidth - node.clientWidth);
  expect(nameWidth).toBeLessThanOrEqual(0);
  await shot(page, info, "steps-narrow", card);
});

/** 淺色、深色各拍一張，最後停在深色。 */
async function shotBothThemes(page: Page, info: TestInfo, step: string, focus: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
}

// ADR-0386：一段對話同時最多 8 個，多的排隊、不會不見；做完之後對話照常能說
test("連派 9 個：8 個在跑、第 9 個寫排隊中，輪到就跑，做完還能接著說", async ({ page }, info) => {
  await newChatWith(page);
  await switchToAuto(page); // Auto 送審（假審查員一律放行），不用按 9 次批准
  await expect
    .poll(async () => (await savedSnapshot(adminToken, await latestSessionId(adminToken))).session.auth_level)
    .toBe("Auto");
  await sendMessage(page, subagentQueueRequest());

  const cards = subagentCard(page);
  await expect(cards).toHaveCount(9);
  const summary = page.getByRole("button", { name: "目前 8 個子代理在跑、1 個排隊中" });
  await expect(summary).toBeVisible();
  await expect(cards.filter({ hasText: "還在跑" })).toHaveCount(8);
  const waiting = cards.filter({ hasText: "排隊中" });
  await expect(waiting).toHaveCount(1);
  await expect(waiting).toContainText(`${SUBAGENT_HOLD_GOAL}第 9 個`);
  await expect(waiting).not.toContainText("還在跑");
  await stepsToggle(page).last().click();
  await expect(waiting).toContainText("還沒有用到工具");
  await summary.click();
  const listed = page.getByRole("listitem").filter({ hasText: `${SUBAGENT_HOLD_GOAL}第 9 個` });
  await expect(listed).toContainText("排隊中");
  await shotBothThemes(page, info, "queued-card", waiting);
  await shotBothThemes(page, info, "queued-list", listed);

  await goNarrow(page);
  await expect(summary).toBeVisible();
  await shot(page, info, "queued-narrow", summary);
  expect((await summary.boundingBox())?.width ?? 999).toBeLessThan(390);
  await page.setViewportSize({ width: 1280, height: 720 });

  await releaseModel(); // 前 8 個跑完，第 9 個輪到，換它自己的第一次模型呼叫被扣住
  await modelHolding();
  await expect(page.getByRole("button", { name: "目前 1 個子代理在跑" })).toBeVisible();
  await expect(page.getByText("排隊中")).toHaveCount(0);
  await releaseModel();
  await expect(page.getByRole("button", { name: /子代理(在跑|排隊中)/ })).toHaveCount(0);

  await sendMessage(page, "都做完了嗎");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
});

test("等它做完的時候按停止：子代理跟著停、記成已取消，對話還能接著說", async ({ page }, info) => {
  await createSoul(adminToken, STOP_SOUL, SOUL_TOOLS.filter((tool) => tool !== "mission_tools"));
  await openChat(page);
  await selectSoul(page, STOP_SOUL);
  await dispatchAndHold(page, "按停止");
  await expect(subagentCard(page)).toContainText("還在跑");

  // 模型還扣著：子代理不是自己跑完的，是被停的
  await page.getByTitle("停止", { exact: true }).click();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /子代理(在跑|排隊中)/ })).toHaveCount(0);
  const card = subagentCard(page);
  if (!(await card.isVisible())) await toolGroupToggle(page).click();
  await expect(card).not.toContainText("還在跑");
  if ((await stepsToggle(page).getAttribute("aria-expanded")) !== "true") await stepsToggle(page).click();
  await expect(card).toContainText("結果：已取消");
  await shot(page, info, "stopped", card);

  await sendMessage(page, "換一件事");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
});

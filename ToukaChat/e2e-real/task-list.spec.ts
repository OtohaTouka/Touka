import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import {
  missionRequest,
  OTHER_LIST_TASK_DONE,
  PLAIN_PROGRESS_WORDS,
  RECENT_CURRENT_TAG,
  RECENT_ELSEWHERE_TAG,
  RECENT_HERE_NONE,
  TASK_ADDED,
  TASK_EDITED,
  TASK_RUN_GOAL,
  TASK_RUN_STEPS,
  taskEditRequest,
  taskFinishRequest,
  taskRunRequest,
} from "./lib/constants";
import { modelCalls, modelHeldCount, releaseModel, resetRecorders } from "./lib/control";
import type { ModelCall } from "./lib/fake_model";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0343 PR 4：任務清單在最新訊息下面（停靠列）與右欄（完整版）。每個情境用新的靈魂與帳號，
// 清單每段對話一張，不和其他情境的對話混在一起。

let adminToken = "";

const dock = (page: Page) => page.getByRole("region", { name: "任務清單" });
// 登入後的通知也帶 data-index，要排除
const lastMessage = (page: Page) => page.locator("[data-index]:not([data-sonner-toast])").last();
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });

async function openSeededChat(page: Page, name: string, soul: string, titles: string[]): Promise<void> {
  const { email, token } = await newSoulAccount(adminToken, name, [soul]);
  await seedChats(token, titles.map((title, index) => ({ id: `${name}-${index}`, title, agentId: soul, updatedAt: 10 - index })));
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, titles[0]);
}

/** 等假模型扣住下一次呼叫（這一輪的上一個工具已經跑完）；有審批卡就按批准。 */
async function nextHeld(page: Page): Promise<void> {
  await expect
    .poll(async () => {
      if (await approveButton(page).isVisible()) await approveButton(page).click();
      return modelHeldCount();
    })
    .toBe(1);
}

/** 送出並等這一輪結束：模型收到第 n 個工具結果（0 是沒有工具）之後，停止鈕消失。 */
async function sendAndFinish(page: Page, text: string, toolResults: number): Promise<void> {
  await sendMessage(page, text);
  await expect
    .poll(async () => {
      if (await approveButton(page).isVisible()) await approveButton(page).click();
      return (await modelCalls()).some((call) => call.turnText.includes(text) && call.toolResults === toolResults);
    }, { timeout: 30_000 })
    .toBe(true);
  await expect(stopButton(page)).toHaveCount(0, { timeout: 30_000 });
}

/** 這句話那一輪的第一次模型呼叫（還沒有工具結果、不是審查員）。 */
async function firstCallFor(text: string): Promise<ModelCall | undefined> {
  return (await modelCalls()).find((each) => each.turnText.includes(text) && each.toolResults === 0 && !each.reviewer);
}

/** 送給模型的全部文字，含系統備註。 */
async function promptFor(text: string): Promise<string> {
  return (await firstCallFor(text))?.allText ?? "";
}

/** 停靠列在最後一則訊息的下面。 */
async function expectBelowLastMessage(page: Page): Promise<void> {
  const message = await lastMessage(page).boundingBox();
  const list = await dock(page).boundingBox();
  expect(message && list && list.y >= message.y + message.height - 1).toBe(true);
}

test.beforeAll(async () => {
  adminToken = await adminLogin();
});

test.beforeEach(async () => {
  await resetRecorders();
});

/** 等到假模型扣住下一次呼叫；中間跳出審批卡就停下來回 "card"（不按）。 */
async function heldWithoutCard(page: Page): Promise<void> {
  await expect
    .poll(async () => {
      if (await approveButton(page).isVisible()) return "card";
      return (await modelHeldCount()) === 1 ? "held" : "waiting";
    }, { timeout: 30_000 })
    .toBe("held");
}

test("Manual：建清單照舊要按卡，這段對話自己清單的進度更新不跳卡（ADR-0354）", async ({ page }, info) => {
  await openSeededChat(page, "task-manual", "TaskManualSoul", ["清單免卡"]);

  await sendMessage(page, taskRunRequest(true));
  await expect(approveButton(page)).toBeVisible({ timeout: 30_000 }); // initialize 照舊跳卡
  await shot(page, info, "initialize-card");
  await approveButton(page).click();
  await heldWithoutCard(page); // 清單建好了

  await releaseModel();
  await heldWithoutCard(page); // R1 進行中：沒有卡
  await expect(dock(page)).toContainText(`正在：${TASK_RUN_STEPS.R1}`);

  await releaseModel();
  await heldWithoutCard(page); // R1 做完：沒有卡
  await expect(dock(page)).toContainText("任務清單 1／2");
  await shot(page, info, "progress-without-card");

  await releaseModel();
  await expect(stopButton(page)).toHaveCount(0, { timeout: 30_000 });
});

test("同一輪連續改清單：停靠列在最新訊息下面跟著變，回覆結束前看到打勾，右欄按了才打開", async ({ page }, info) => {
  await openSeededChat(page, "task-run", "TaskRunSoul", ["清單一輪"]);

  await sendMessage(page, taskRunRequest(true));
  await nextHeld(page); // 清單建好了
  await expect(dock(page)).toContainText("任務清單 0／2");
  await expect(dock(page)).toContainText(TASK_RUN_STEPS.R2);
  await expectBelowLastMessage(page);
  await shot(page, info, "created");

  await releaseModel();
  await nextHeld(page); // R1 進行中
  await expect(dock(page)).toContainText(`正在：${TASK_RUN_STEPS.R1}`);
  await shot(page, info, "doing");

  await releaseModel();
  await nextHeld(page); // R1 做完，這一輪還沒結束
  await expect(dock(page)).toContainText("任務清單 1／2");
  await expect(dock(page).getByTitle("做完了")).toHaveCount(1);
  await expect(stopButton(page)).toHaveCount(1);
  await shot(page, info, "done-before-reply-ends");

  await releaseModel();
  await expect(stopButton(page)).toHaveCount(0, { timeout: 30_000 });
  await expect(dock(page)).toContainText("任務清單 1／2");
  await expectBelowLastMessage(page);

  await dock(page).getByRole("button", { name: "收合任務清單" }).click();
  await expect(dock(page).getByText(TASK_RUN_STEPS.R2)).toHaveCount(0);
  await shot(page, info, "collapsed");
  await dock(page).getByRole("button", { name: "展開任務清單" }).click();
  await expect(dock(page).getByText(TASK_RUN_STEPS.R2)).toBeVisible();

  // 右欄沒有自己換到任務清單；按「看完整版」才打開
  const goal = page.getByRole("heading", { name: TASK_RUN_GOAL });
  await expect(goal).toHaveCount(0);
  await dock(page).getByRole("button", { name: "看完整版" }).click();
  await expect(goal).toBeVisible();
  await expect(page.getByText("1／2 步完成")).toBeVisible();
  await shot(page, info, "full-list");
});

test("加一步、改一步、拿掉一步：停靠列與右欄跟著變，重新整理後還在", async ({ page }, info) => {
  await openSeededChat(page, "task-edit", "TaskEditSoul", ["清單修改"]);

  await sendAndFinish(page, taskRunRequest(false), 3);
  await expect(dock(page)).toContainText("任務清單 1／2");
  await sendAndFinish(page, taskEditRequest("ADD", "R3"), 1);
  await expect(dock(page)).toContainText("任務清單 1／3");
  await expect(dock(page)).toContainText(TASK_ADDED);
  await sendAndFinish(page, taskEditRequest("EDIT", "R2"), 1);
  await expect(dock(page)).toContainText(TASK_EDITED);
  await expect(dock(page).getByText(TASK_RUN_STEPS.R2)).toHaveCount(0);
  await sendAndFinish(page, taskEditRequest("REMOVE", "R3"), 1);
  await expect(dock(page)).toContainText("任務清單 1／2");
  await expect(dock(page).getByText(TASK_ADDED)).toHaveCount(0);
  await shot(page, info, "edited");

  await dock(page).getByRole("button", { name: "看完整版" }).click();
  await expect(page.getByText("已拿掉的步驟：1")).toBeVisible();
  await expect(page.getByText(TASK_ADDED)).toBeVisible();
  await shot(page, info, "removed-in-full-list");

  await page.reload();
  await composer(page).waitFor();
  await clickChatInList(page, "清單修改");
  await expect(dock(page)).toContainText("任務清單 1／2");
  await expect(dock(page)).toContainText(TASK_EDITED);
  await shot(page, info, "after-reload");
});

test("兩段對話各一張，切回來各自正確；做完的清單到你下一則訊息前還看得到", async ({ page }, info) => {
  await openSeededChat(page, "task-two", "TaskTwoSoul", ["清單甲", "清單乙"]);

  await sendAndFinish(page, taskRunRequest(false), 3);
  await expect(dock(page)).toContainText("任務清單 1／2");
  await shot(page, info, "first-chat");

  await clickChatInList(page, "清單乙");
  await expect(dock(page)).toHaveCount(0);
  await sendAndFinish(page, taskFinishRequest(), 5);
  await expect(dock(page)).toContainText("任務清單 2／2");
  await expect(dock(page).getByText(TASK_RUN_STEPS.R1)).toHaveCount(0); // 做完的預設收合
  await shot(page, info, "second-chat-done");

  await clickChatInList(page, "清單甲");
  await expect(dock(page)).toContainText("任務清單 1／2");
  await clickChatInList(page, "清單乙");
  await expect(dock(page)).toContainText("任務清單 2／2");

  await sendAndFinish(page, "實際驗證：再說一句話", 0);
  await expect(dock(page)).toHaveCount(0);
  await shot(page, info, "done-hidden-after-next-message");
});

test("第二段對話問進度：給模型的備註不放第一段做完的步驟", async ({ page }, info) => {
  // 第 149 項試用（12/03）：第二段對話的靈魂把第一段的步驟當成這段的，修好後又每次主動提起；
  // §26 的背景提醒、§27 拿掉編號都沒擋住（第 153、158 項代試），一般對話只列這段對話的（ADR-0343 §28）
  await openSeededChat(page, "task-scope", "TaskScopeSoul", ["範圍甲", "範圍乙"]);
  const askSecond = "實際驗證：乙現在進度如何";
  const askFirst = "實際驗證：甲現在進度如何";

  await sendAndFinish(page, taskRunRequest(false), 3); // 甲：R1 做完
  await clickChatInList(page, "範圍乙");
  await sendAndFinish(page, missionRequest(), 1); // 乙：另一張清單，還沒做
  // 建清單的那一輪還沒有清單區塊，提醒要在工具說明裡（第 149 項試用）
  const creating = await firstCallFor(missionRequest());
  expect(creating).toBeDefined(); // 找不到那次呼叫時下面的「沒有」會白過
  expect(creating?.toolText).toContain(PLAIN_PROGRESS_WORDS);
  // 第一段的完成那時已記下，但不在這段對話：整行只寫這段對話沒有完成
  expect(creating?.allText.split("\n")).toContain(RECENT_HERE_NONE);
  expect(creating?.allText).not.toContain(OTHER_LIST_TASK_DONE);
  expect(creating?.allText).not.toContain(RECENT_ELSEWHERE_TAG);
  expect(creating?.allText).not.toContain("task R1");
  await sendAndFinish(page, askSecond, 0);
  await expect(dock(page)).toContainText("任務清單 0／2");
  const askingSecond = await firstCallFor(askSecond);
  expect(askingSecond).toBeDefined();
  const second = askingSecond?.allText ?? "";
  expect(second.split("\n")).toContain(RECENT_HERE_NONE);
  expect(second).not.toContain(OTHER_LIST_TASK_DONE);
  expect(second).not.toContain(RECENT_ELSEWHERE_TAG);
  expect(second).not.toContain("task R1");
  expect(second).not.toContain(RECENT_CURRENT_TAG);
  expect(second).toContain(PLAIN_PROGRESS_WORDS); // 這一輪開始時已有清單
  await shot(page, info, "second-chat-asks");

  await clickChatInList(page, "範圍甲");
  await sendAndFinish(page, askFirst, 0);
  const first = await promptFor(askFirst);
  expect(first).toMatch(/task R1 done [^;\n]*\(current task list\)/);
  expect(first).not.toContain(RECENT_ELSEWHERE_TAG); // 只有這段對話做完的
});

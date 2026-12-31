import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import type { HeartbeatSchedule } from "@/lib/types";
import { deleteChatInList, newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, createUser, fireSchedule, login, readSchedules, savedMessages, setSchedules, waitForFinished } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { holdModelCall, modelHolding, releaseModel, resetRecorders, scheduleRuns, writeScheduleByHand } from "./lib/control";
import { backToDesktop, clickChatInList, loginInBrowser, openChat, openSideMenu, sendMessage, shot } from "./lib/ui";

// 排程記得是誰排的，也認得出是哪一次（ADR-0400）：排程頁存的到點真的會跑（排程服務真的送），同一次再送不會多
// 一則；不認得的不跑，確認之後才跑；另一位主人改了就換成他；等的時候停用，輪到它就不跑；指定的對話刪掉就停。
// 除了第一個，都是測試照排程服務的樣子送，不等到點。

const HOUR_MS = 3_600_000;
const REPLIED = ["user", "assistant"];

let adminToken = "";
test.beforeEach(async () => {
  adminToken = await adminLogin();
  await setSchedules(adminToken, []); // 讀過一次清單，之後才出現的就不算「更新前就有」
});
test.afterEach(async () => {
  await releaseModel();
  await setSchedules(adminToken, []);
});

/** 每 10 小時一次：測試中不會自己到點。 */
const plan = (id: string, soul: string, chat: string, words: string): HeartbeatSchedule => ({
  id, agent_id: soul, active: true, mode: "interval", interval_minutes: 600, daily_times: null, weekdays: [], once_datetime: null,
  security_level: "safe", pulse_count: 1, pulse_slots: null, session_mode: "independent", session_id: chat, init_prompt: words,
  model_override: null,
});

async function openSchedules(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "系統脈搏", exact: true }).click();
  await expect(page.getByRole("button", { name: "新增任務" })).toBeEnabled();
}

const press = (page: Page, name: string) => page.getByRole("button", { name, exact: true }).click();
/** 卡片上的那句話；整句一樣才算。 */
const says = (page: Page, text: string) => page.getByText(text, { exact: true });
const faded = (page: Page) => page.locator(".rounded-3xl.opacity-60");
const replies = (page: Page) => page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true });
const roles = async (token: string, chat: string) => (await savedMessages(token, chat)).map((message) => message.role).sort().reverse();
const states = (id: string) => scheduleRuns(id).map(({ state, reason }) => [state, reason]);

/** 電腦、手機寬度各一張，不能橫向捲動；最後換回電腦寬度。 */
async function bothWidths(page: Page, info: TestInfo, step: string, focus: Locator): Promise<void> {
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0); // 右下角的提示會蓋住一部分
  await shot(page, info, `${step}-desktop`, focus);
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(focus).toBeVisible();
  await shot(page, info, `${step}-phone`, focus);
  const bin = (await page.getByRole("button", { name: "刪除排程" }).first().boundingBox())!; // 靈魂名字長的時候也要按得到
  const card = (await page.locator(".rounded-3xl", { has: page.getByRole("button", { name: "刪除排程" }) }).last().boundingBox())!;
  expect(bin.x + bin.width).toBeLessThanOrEqual(card.x + card.width);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await backToDesktop(page);
}

test("自己排的寫著「你排的」，到點真的會跑；同一次再送一遍，對話裡還是只有一則回覆", async ({ page }, info) => {
  const [soul, chat, words] = ["SchedMineSoul", "sched-mine", "實際驗證：我自己排的"];
  const { email, id: me, token } = await newSoulAccount(adminToken, chat, [soul]);
  await seedChats(token, [{ id: chat, title: "自己排的貼到這裡", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await openSchedules(page);
  await press(page, "新增任務");
  await page.getByLabel("間隔 (分鐘)").fill("600");
  await page.getByLabel(/^發送目標/).selectOption("independent");
  await page.getByLabel(/^選擇目標對話/).selectOption(chat);
  await page.getByLabel(/^初始提示詞/).fill(words);
  await press(page, "確認建立排程");
  await expect(says(page, "你排的")).toBeVisible();
  await bothWidths(page, info, "mine", says(page, "你排的"));

  const [made] = (await readSchedules(token)).rows;
  expect(made).toMatchObject({ made_by: "you", needs_confirm: false, session_id: chat, init_prompt: words });
  const at = Date.now() + 5_000;
  const soon: HeartbeatSchedule = { ...made, mode: "once", once_datetime: at };
  await setSchedules(token, [soon]); // 排程服務自己到點、自己送
  await waitForFinished(token, chat);
  await expect.poll(() => scheduleRuns(made.id!)).toEqual([{ due_at: at, state: "done", reason: null, person_id: me }]);

  expect(await fireSchedule(soon, at)).toEqual({ status: "skipped", noted: "skipped" });
  await openChat(page);
  await clickChatInList(page, "自己排的貼到這裡");
  await expect(replies(page)).toHaveCount(1);
  expect(await roles(token, chat)).toEqual(REPLIED);

  const both = await Promise.all([fireSchedule(soon, at + 1), fireSchedule(soon, at + 1)]); // 下一次，同時來兩個
  expect(both.map(({ status }) => status).sort()).toEqual(["accepted", "skipped"]);
  await expect.poll(() => states(made.id!)).toEqual([["done", null], ["done", null]]);
  expect(await roles(token, chat)).toEqual(["user", "user", "assistant", "assistant"]);
  await expect(replies(page)).toHaveCount(2);
  await shot(page, info, "ran");
});

test("不認得的不跑，列在「要你確認」；按了確認，下一次就會跑", async ({ page }, info) => {
  const [soul, chat, words] = ["SchedAskSoul", "sched-ask", "實際驗證：手動加在設定檔裡的"];
  const { email, id: me, token } = await newSoulAccount(adminToken, chat, [soul]);
  await seedChats(token, [{ id: chat, title: "確認之後貼到這裡", agentId: soul, updatedAt: 1 }]);
  const strange = plan("sched-by-hand", soul, chat, words);
  writeScheduleByHand(strange);
  const due = Date.now();
  expect(await fireSchedule(strange, due)).toEqual({ status: "skipped", noted: "skipped" });
  expect(states("sched-by-hand")).toEqual([["refused", "needs_confirm"]]);
  expect(await savedMessages(token, chat)).toEqual([]);

  await loginInBrowser(page, email, PASSWORD);
  await openSchedules(page);
  const asks = page.getByRole("region", { name: "有 1 個排程要你確認" });
  await expect(asks.getByRole("listitem")).toContainText([words]);
  await expect(says(page, "還沒確認，現在不會跑")).toBeVisible();
  await bothWidths(page, info, "asks", asks);
  await asks.getByRole("button", { name: "記到我名下", exact: true }).click();
  await expect(asks).toHaveCount(0);
  await expect(says(page, "你排的")).toBeVisible();

  expect((await fireSchedule(strange, due)).status).toBe("skipped"); // 沒跑成的那一次不會補跑
  expect(await fireSchedule(strange, due + HOUR_MS)).toEqual({ status: "accepted", noted: "accepted" });
  await waitForFinished(token, chat);
  await expect.poll(() => scheduleRuns("sched-by-hand").at(-1)).toEqual({ due_at: due + HOUR_MS, state: "done", reason: null, person_id: me });
  await openChat(page);
  await clickChatInList(page, "確認之後貼到這裡");
  await expect(replies(page)).toHaveCount(1);
  await expect(page.getByRole("main").getByText(words)).toHaveCount(1);
  await shot(page, info, "ran");
});

test("另一位主人改了提示，排的人就換成他；只有停用不會換", async ({ page, browser }, info) => {
  const [soul, chat] = ["SchedSharedSoul", "sched-shared"];
  const first = await newSoulAccount(adminToken, chat, [soul]);
  const secondEmail = "activity-sched-shared-second@touka.io";
  const second = await createUser(adminToken, secondEmail, PASSWORD, [soul]);
  await seedChats(first.token, [{ id: chat, title: "兩位主人的排程", agentId: soul, updatedAt: 1 }]);
  await setSchedules(first.token, [plan("sched-shared-job", soul, chat, "第一位主人寫的")]);
  const [OTHERS, MINE] = ["另一位主人或管理員排的；你改了或打開它，之後就用你的身分跑", "你排的"];

  await loginInBrowser(page, secondEmail, PASSWORD);
  await openSchedules(page);
  await expect(says(page, OTHERS)).toBeVisible();
  await press(page, "停用排程");
  await expect(page.getByRole("button", { name: "打開排程" })).toBeEnabled();
  await expect(says(page, OTHERS)).toBeVisible();
  await expect(faded(page)).toHaveCount(0); // 停用了，那句話仍然看得清楚
  await bothWidths(page, info, "others-off", says(page, OTHERS));
  await press(page, "編輯排程");
  await page.getByLabel(/^初始提示詞/).fill("第二位主人改過的");
  await press(page, "確認修改排程");
  await expect(says(page, MINE)).toBeVisible();
  await press(page, "打開排程");
  await expect(page.getByRole("button", { name: "停用排程" })).toBeEnabled();
  await expect(page.locator("body")).not.toContainText(first.email); // 別人排的只說是別人
  await shot(page, info, "second", says(page, MINE));

  const context = await browser.newContext({ locale: "zh-TW" });
  try {
    const other = await context.newPage();
    await loginInBrowser(other, first.email, PASSWORD);
    await openSchedules(other);
    await expect(says(other, OTHERS)).toBeVisible();
    await expect(other.locator("body")).not.toContainText(secondEmail);
  } finally {
    await context.close();
  }

  const [now] = (await readSchedules(await login(secondEmail, PASSWORD))).rows;
  expect(await fireSchedule(now, Date.now())).toMatchObject({ status: "accepted" });
  await waitForFinished(first.token, chat);
  await expect.poll(() => scheduleRuns("sched-shared-job").map(({ state, person_id }) => [state, person_id])).toEqual([["done", second]]);
});

test("排程在等對話空下來時停用它：輪到了也不跑，另一個字一樣的照跑；對話刪掉，剩下的那個就停", async ({ page, context }, info) => {
  const [soul, chat, words] = ["SchedWaitSoul", "sched-wait", "實際驗證：兩個排程寫一樣的字"];
  const { email, token } = await newSoulAccount(adminToken, chat, [soul]);
  await seedChats(token, [{ id: chat, title: "正在忙的那段", agentId: soul, updatedAt: 1 }]);
  const [stopped, kept] = ["sched-wait-stopped", "sched-wait-kept"].map((id) => plan(id, soul, chat, words));
  await setSchedules(token, [stopped, kept]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "正在忙的那段");
  await resetRecorders();
  await holdModelCall(1);
  await sendMessage(page, "我先說一句");
  await modelHolding();
  for (const one of [stopped, kept]) expect(await fireSchedule(one, Date.now())).toEqual({ status: "deferred", noted: "deferred" });

  const schedules = await context.newPage();
  await schedules.goto("/");
  await openSchedules(schedules);
  await schedules.getByRole("button", { name: "停用排程" }).first().click();
  await expect(schedules.getByRole("button", { name: "打開排程" })).toBeEnabled();
  expect((await readSchedules(token)).rows.map(({ active }) => active)).toEqual([false, true]);

  await releaseModel();
  await waitForFinished(token, chat);
  await expect.poll(() => [states(stopped.id!), states(kept.id!)]).toEqual([[["stopped", "stopped"]], [["done", null]]]);
  expect(await roles(token, chat)).toEqual(["user", "user", "assistant", "assistant"]);
  await expect(page.getByRole("main").getByText(words)).toHaveCount(1);

  await expect(page.getByRole("button", { name: "傳送" })).toBeVisible();
  await deleteChatInList(page, "正在忙的那段");
  await expect(row(page, /正在忙的那段/)).toHaveCount(0);
  await schedules.reload();
  await openSchedules(schedules);
  const gone = says(schedules, "指定的那段對話刪掉了，所以停了。編輯後選另一段對話就能再開。");
  await expect(gone).toBeVisible();
  await expect(faded(schedules).filter({ hasText: "指定的那段對話刪掉了" })).toHaveCount(0); // 停下的原因不跟著卡片變淡
  await shot(schedules, info, "conversation-gone", gone);
  expect(await fireSchedule(kept, Date.now() + HOUR_MS)).toMatchObject({ status: "skipped" });
  expect(states(kept.id!).at(-1)).toEqual(["refused", "conversation_gone"]);
});

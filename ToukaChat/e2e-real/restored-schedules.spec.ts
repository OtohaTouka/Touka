import { expect, test, type Page } from "@playwright/test";
import type { HeartbeatSchedule } from "@/lib/types";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, fireSchedule, setSchedules, waitForFinished } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import {
  leaveSchedulesWaiting, newestBackupHas, placeHeartbeatSettings, resetRecorders, scheduleRuns, schedulesWaiting,
} from "./lib/control";
import { clickChatInList, loginInBrowser, openChat, openSideMenu, shot } from "./lib/ui";

// 系統備份帶到心跳的排程（ADR-0150 補記）：沒帶到要說；還原帶回來的，打開排程頁才放回排程服務，確認過才會跑。
// 真的還原會換掉整個資料庫再重啟，這裡從「還原剛做完、清單在等」開始；還原本身由 pytest 驗。

const IN_BACKUP = "config/heartbeat/schedules.json";
const HOUR_MS = 3_600_000;

let adminToken = "";
test.beforeEach(async () => {
  await resetRecorders();
  adminToken = await adminLogin();
  await setSchedules(adminToken, []); // 讀過一次清單，之後才出現的就不算「更新前就有」
});
test.afterEach(() => setSchedules(adminToken, []));

async function openSettings(page: Page, ...labels: string[]): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of labels) await page.getByText(label, { exact: true }).first().click();
}

test("備份沒帶到心跳排程會提醒，關掉才會不見；帶到了就不提醒", async ({ page }, info) => {
  const missing = page.getByText("備份好了，但沒有帶到心跳服務現有的排程");
  const done = page.getByText("備份成功完成！");
  await loginInBrowser(page);
  await openSettings(page, "系統管理", "系統備份");
  await page.getByRole("button", { name: "立即建立備份" }).click();
  await expect(done).toBeVisible({ timeout: 90_000 });
  await expect(missing).toBeVisible();
  expect(newestBackupHas(IN_BACKUP)).toBe(false);
  await shot(page, info, "not-in-backup");
  await expect(done).toHaveCount(0, { timeout: 15_000 });
  await expect(missing).toBeVisible();
  await page.locator("[data-sonner-toast]", { has: missing }).getByRole("button").click();
  await expect(missing).toHaveCount(0);

  const takeAway = placeHeartbeatSettings();
  try {
    await page.getByRole("button", { name: "立即建立備份" }).click();
    await expect(done).toBeVisible({ timeout: 90_000 });
    await expect(missing).toHaveCount(0);
    expect(newestBackupHas(IN_BACKUP)).toBe(true);
  } finally {
    takeAway();
  }
});

test("還原帶回來的排程列在「要你確認」；確認之後才會跑", async ({ page }, info) => {
  const [soul, chat, words] = ["SchedBackSoul", "sched-back", "實際驗證：從備份回來的"];
  const { email, token } = await newSoulAccount(adminToken, chat, [soul]);
  await seedChats(token, [{ id: chat, title: "還原之後貼到這裡", agentId: soul, updatedAt: 1 }]);
  const back: HeartbeatSchedule = {
    id: "sched-from-backup", agent_id: soul, active: true, mode: "interval", interval_minutes: 600, daily_times: null, weekdays: [],
    once_datetime: null, security_level: "safe", pulse_count: 1, pulse_slots: null, session_mode: "independent", session_id: chat,
    init_prompt: words, model_override: null,
  };
  leaveSchedulesWaiting([back, { ...back, id: "sched-soul-gone", agent_id: "SchedDeletedSoul" }]);

  await loginInBrowser(page, email, PASSWORD);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "系統脈搏", exact: true }).click();
  const asks = page.getByRole("region", { name: "有 1 個排程要你確認" });
  await expect(asks.getByRole("listitem")).toContainText([words]);
  expect(schedulesWaiting()).toBe(false);
  await shot(page, info, "asks", asks);
  const due = Date.now();
  expect(await fireSchedule(back, due)).toEqual({ status: "skipped", noted: "skipped" });

  await asks.getByRole("button", { name: "記到我名下", exact: true }).click(); // 剛放回去，不用重新整理就能按
  await expect(asks).toHaveCount(0);
  expect(await fireSchedule(back, due + HOUR_MS)).toEqual({ status: "accepted", noted: "accepted" });
  await waitForFinished(token, chat);
  await expect.poll(() => scheduleRuns("sched-from-backup").map(({ state }) => state)).toEqual(["refused", "done"]);
  await openChat(page);
  await clickChatInList(page, "還原之後貼到這裡");
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true })).toHaveCount(1);
});

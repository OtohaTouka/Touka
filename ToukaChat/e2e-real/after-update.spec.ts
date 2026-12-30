import { expect, test, type Page } from "@playwright/test";
import type { HeartbeatSchedule } from "@/lib/types";
import { adminLogin, createSoul, createUser, setSchedules } from "./lib/api";
import { FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, subagentRequest } from "./lib/constants";
import { holdModelCall, modelCalls, modelHeldCount, releaseModel, resetRecorders } from "./lib/control";
import real from "./live/after_update.json";
import { afterUpdateCheck, type Plan, type Step } from "./live/after_update";

// 更新後代試的那一段（ADR-0344）在沙盒用假模型走一遍：真的那一次會花錢，步驟壞了要在這裡先知道。

const PASSWORD = "after-update-Passw0rd!";
const IDLE = { picture: async () => {}, claim: () => {} };
const NAMES = ["登入測試帳號", "打開排程", "說一句話", "重新整理還在", "傳一張照片", "登出測試帳號"];

test.afterEach(async () => setSchedules(await adminLogin(), []));

async function prepare(page: Page, soul: string, rows: HeartbeatSchedule[] = [], tools = ["read"]): Promise<{ account: { email: string; password: string }; plan: Plan }> {
  const admin = await adminLogin();
  await createSoul(admin, soul, tools, FAKE_VISION_MODEL_ID);
  const email = `${soul.toLowerCase()}@example.com`;
  await createUser(admin, email, PASSWORD, [soul]);
  await setSchedules(admin, rows);
  await resetRecorders();
  return { account: { email, password: PASSWORD }, plan: { ...real, soul, photo_answer: FAKE_TEXT_REPLY } };
}

test("更新後代試：六步都過，只送兩則，第二則帶著照片", async ({ page }) => {
  const { account, plan } = await prepare(page, "AfterUpdateSoul");
  const steps: Step[] = [];
  const pictures: string[] = [];
  const claims: number[] = [];
  await afterUpdateCheck(page, account, plan, steps, {
    picture: async (name) => void pictures.push(name),
    claim: () => void claims.push(steps.length),
  });
  expect(claims).toEqual([2]);
  expect(steps.map((step) => [step.name, step.ok])).toEqual(NAMES.map((name) => [name, true]));
  expect(pictures).toEqual(["1", "2", "3", "4", "5", "6"]);
  const calls = await modelCalls();
  expect(calls).toHaveLength(2);
  expect(calls[0].allText).toContain(real.greeting);
  expect(calls[0].allText).not.toContain("data:image/png");
  expect(calls[1].allText).toContain(real.photo_question);
  expect(calls[1].allText).toContain("data:image/png;base64,");
});

test("更新後代試：第一則太貴，不送第二則", async ({ page }) => {
  const { account, plan } = await prepare(page, "AfterUpdateDear");
  const steps: Step[] = [];
  await expect(afterUpdateCheck(page, account, { ...plan, max_first_cost_usd: -1 }, steps, IDLE)).rejects.toThrow("不送");
  expect(steps.map((step) => step.ok)).toEqual([true, true, true, true, false]);
  expect(await modelCalls()).toHaveLength(1);
});

test("更新後代試：做到一半就超過上限，馬上按停止，後端也停了", async ({ page }) => {
  const { account, plan } = await prepare(page, "AfterUpdateRunaway");
  const steps: Step[] = [];
  await holdModelCall(2); // 第一次叫工具、第二次扣住：這時畫面上只有「本輪合計」，還沒有「本回合」
  const greeting = "E2E_SEQ_READ_TWICE:go 一直查";
  await expect(afterUpdateCheck(page, account, { ...plan, greeting, max_cost_usd: 0.00001 }, steps, IDLE))
    .rejects.toThrow(/超過.*已按停止/);
  expect(steps.map((step) => step.ok)).toEqual([true, true, false]);
  expect(await modelCalls()).toHaveLength(2);
  await releaseModel();
  await page.waitForTimeout(2_000);
  expect(await modelCalls()).toHaveLength(2); // 停止真的到了後端：放行以後沒有第三次
});

test("更新後代試：跳出要人批准的卡片就按停止，不替人按", async ({ page }) => {
  const { account, plan } = await prepare(page, "AfterUpdateAsks", [], ["dispatch_subagent"]);
  const steps: Step[] = [];
  await expect(afterUpdateCheck(page, account, { ...plan, greeting: subagentRequest() }, steps, IDLE))
    .rejects.toThrow(/要人批准的卡片.*已按停止/);
  expect(steps.map((step) => step.ok)).toEqual([true, true, false]);
  expect(await modelCalls()).toHaveLength(1);
  expect(await modelHeldCount()).toBe(0);
});

for (const [what, soul, leave] of [
  ["頁面沒了", "AfterUpdateClosed", (page: Page) => page.close()],
  ["換到別的畫面", "AfterUpdateElsewhere", (page: Page) => page.goto("about:blank")],
] as const) {
  test(`更新後代試：做到一半${what}，後端還在做，要說不確定有沒有停`, async ({ page }) => {
    const { account, plan } = await prepare(page, soul);
    const steps: Step[] = [];
    await holdModelCall(1);
    const run = afterUpdateCheck(page, account, plan, steps, IDLE).then(() => "", (error: Error) => error.message);
    await expect.poll(modelHeldCount, { timeout: 60_000 }).toBe(1);
    await leave(page);
    expect(await run).toMatch(/.+；不確定有沒有停/);
    expect(steps.at(-1)).toMatchObject({ name: "說一句話", ok: false });
    await releaseModel();
  });
}

test("更新後代試：靈魂有開著的排程，一則都不送", async ({ page }) => {
  const soul = "AfterUpdateAwake";
  // 排程服務是真的，到點會叫醒靈魂：時間選台北六小時後
  const later = `${new Date(Date.now() + 14 * 3_600_000).toISOString().slice(11, 13)}:10`;
  const row: HeartbeatSchedule = {
    id: "nightly", agent_id: soul, active: true, mode: "daily", daily_times: [later], interval_minutes: 60, once_datetime: null,
    security_level: "safe", pulse_count: 1, pulse_slots: null, session_mode: "home", session_id: "home", init_prompt: "晚安",
    model_override: null, weekdays: [],
  };
  const { account, plan } = await prepare(page, soul, [row]);
  const steps: Step[] = [];
  await expect(afterUpdateCheck(page, account, plan, steps, IDLE)).rejects.toThrow("有開著的排程");
  expect(steps.map((step) => step.ok)).toEqual([true, false]);
  expect(await modelCalls()).toHaveLength(0);
});

test("更新後代試：單次排程的時間過了，不會再醒，照常往下做", async ({ page }) => {
  const soul = "AfterUpdatePassed";
  const { account, plan } = await prepare(page, soul, [{
    id: "once-passed", agent_id: soul, active: false, mode: "once", once_datetime: Date.UTC(2026, 0, 5, 0, 15), interval_minutes: 60,
    daily_times: [], security_level: "safe", pulse_count: 1, pulse_slots: null, session_mode: "home", session_id: "home",
    init_prompt: "早安", model_override: null, weekdays: [],
  }]);
  // 真的服務不收「開著、時間卻已經過了」的，要存好以後等它過；這裡只把開關換成開著
  await page.route("**/v1/heartbeat/schedules", async (route) => {
    const response = await route.fetch();
    const rows = (await response.json()) as HeartbeatSchedule[];
    await route.fulfill({ response, json: rows.map((row) => ({ ...row, active: true })) });
  });
  const steps: Step[] = [];
  const claim = () => {
    throw new Error("走到要送的地方了");
  };
  await expect(afterUpdateCheck(page, account, plan, steps, { ...IDLE, claim })).rejects.toThrow("走到要送的地方了");
  expect(steps.map((step) => step.ok)).toEqual([true, true, false]);
  expect(steps[1].note).toBe("讀得到（1 筆）");
});

test("更新後代試：這一版送過了，一則都不送", async ({ page }) => {
  const { account, plan } = await prepare(page, "AfterUpdateAgain");
  const steps: Step[] = [];
  const claim = () => {
    throw new Error("這一版已經送過");
  };
  await expect(afterUpdateCheck(page, account, plan, steps, { ...IDLE, claim })).rejects.toThrow("已經送過");
  expect(steps.map((step) => step.ok)).toEqual([true, true, false]);
  expect(await modelCalls()).toHaveLength(0);
});

test("更新後代試：登入失敗的訊息不帶密碼，頁面也不留", async ({ page }) => {
  const steps: Step[] = [];
  const wrong = { email: "nobody@example.com", password: "do-not-show-this-one" };
  await expect(afterUpdateCheck(page, wrong, real, steps, IDLE)).rejects.toThrow(/^測試帳號登入沒有成功$/);
  expect(steps).toEqual([{ name: "登入測試帳號", ok: false, note: "測試帳號登入沒有成功" }]);
  expect(page.url()).toBe("about:blank");
  expect(await modelCalls()).toHaveLength(0);
});

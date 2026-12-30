import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, createUser } from "./lib/api";
import { API_ORIGIN, FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, subagentRequest, WEB_ORIGIN } from "./lib/constants";
import { holdModelCall, modelCalls, modelHeldCount, releaseModel, resetRecorders } from "./lib/control";
import real from "./live/after_update.json";
import { afterUpdateCheck, type Plan, type Step } from "./live/after_update";

// 更新後代試的那一段（ADR-0344）在沙盒用假模型走一遍：真的那一次會花錢，步驟壞了要在這裡先知道。

const PASSWORD = "after-update-Passw0rd!";
const IDLE = { picture: async () => {}, claim: () => {} };
const NAMES = ["登入測試帳號", "打開排程", "說一句話", "重新整理還在", "傳一張照片", "登出測試帳號"];

/** 沙盒沒有 Heartbeat 服務，排程的讀取在瀏覽器這邊接住。 */
async function answerSchedules(page: Page, rows: object[]): Promise<void> {
  const backend = (await page.request.get(`${API_ORIGIN}/health`, { headers: { Origin: WEB_ORIGIN } })).headers();
  const opened = Object.fromEntries(Object.entries(backend).filter(([name]) => name.startsWith("access-control-")));
  await page.route("**/v1/heartbeat/schedules", (route) => route.fulfill({ headers: { ...opened, etag: '"1"' }, json: rows }));
}

async function prepare(page: Page, soul: string, rows: object[] = [], tools = ["read"]): Promise<{ account: { email: string; password: string }; plan: Plan }> {
  const admin = await adminLogin();
  await createSoul(admin, soul, tools, FAKE_VISION_MODEL_ID);
  const email = `${soul.toLowerCase()}@example.com`;
  await createUser(admin, email, PASSWORD, [soul]);
  await answerSchedules(page, rows);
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
  const row = { id: "nightly", agent_id: soul, active: true, mode: "daily", daily_times: ["22:00"], init_prompt: "晚安" };
  const { account, plan } = await prepare(page, soul, [row]);
  const steps: Step[] = [];
  await expect(afterUpdateCheck(page, account, plan, steps, IDLE)).rejects.toThrow("有開著的排程");
  expect(steps.map((step) => step.ok)).toEqual([true, false]);
  expect(await modelCalls()).toHaveLength(0);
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

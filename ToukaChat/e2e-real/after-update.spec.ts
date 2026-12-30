import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, createUser } from "./lib/api";
import { API_ORIGIN, FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, WEB_ORIGIN } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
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

async function prepare(page: Page, soul: string, rows: object[] = []): Promise<{ account: { email: string; password: string }; plan: Plan }> {
  const admin = await adminLogin();
  await createSoul(admin, soul, ["read"], FAKE_VISION_MODEL_ID);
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
  page.setDefaultTimeout(8_000);
  await expect(afterUpdateCheck(page, wrong, real, steps, IDLE)).rejects.toThrow(/^測試帳號登入沒有成功$/);
  expect(steps).toEqual([{ name: "登入測試帳號", ok: false, note: "測試帳號登入沒有成功" }]);
  expect(page.url()).toBe("about:blank");
  expect(await modelCalls()).toHaveLength(0);
});

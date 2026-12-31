import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import type { HeartbeatSchedule } from "@/lib/types";
import { adminLogin, readSchedules, setSchedules } from "./lib/api";
import { ENV_SANDBOX_ROOT, SOUL_ID } from "./lib/constants";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 心跳排程的表單，接真的排程服務（ADR-0295 決定 20）：每週幾、編輯不動開關、單次的時間和清單上是同一個、
// 時間過了的照實顯示、下一次新增從預設值開始、沒存成之後改好就能直接存、別處改過會先說；不認得的不跑，
// 等人確認（ADR-0398）。
// 網頁和後端不同埠，後端沒開放 ETag 的話，清單就打不開。

const HOUR_MS = 3_600_000;
/** 台北時間幾小時之後的那一刻，照 ISO 的樣子。 */
const taipei = (hours: number) => new Date(Date.now() + (8 + hours) * HOUR_MS).toISOString();
/** 每天的時間要離現在夠遠：到點真的會叫醒靈魂。 */
const clock = (hours: number) => `${taipei(hours).slice(11, 13)}:10`;
const [NIGHT, NOON] = [clock(6), clock(9)];
const IN_TWO_DAYS = taipei(48).slice(0, 10);

const PAST_MS = Date.UTC(2026, 0, 5, 0, 15); // 台北 2026-01-05 08:15
const ON_THE_LIST = /單次觸發: 2026\/1\/5 上午\s?8:15:00/;
const PAUSED_YOLO: HeartbeatSchedule = {
  id: "once-paused", agent_id: SOUL_ID, active: false, mode: "once", once_datetime: PAST_MS, interval_minutes: 60,
  daily_times: [], security_level: "full",
  pulse_count: 4, pulse_slots: 9, session_mode: "independent", session_id: "pulse_channel_default",
  init_prompt: "看一下明天的行程", model_override: null, weekdays: [],
};
const NIGHTLY: HeartbeatSchedule = {
  id: "nightly", agent_id: SOUL_ID, active: true, mode: "daily", daily_times: [NIGHT], interval_minutes: 60,
  once_datetime: null, security_level: "safe",
  pulse_count: 1, pulse_slots: null, session_mode: "home", session_id: "home", init_prompt: "晚安", model_override: null,
  weekdays: [],
};
const DEFAULTS = {
  agent_id: SOUL_ID, active: true, security_level: "safe", pulse_count: 1, pulse_slots: null, session_mode: "home",
  session_id: "home", init_prompt: "妳最近過得好嗎？請檢查一下記憶與進度。", model_override: null,
};

/** 主程式自己記的：都是這個管理員存的（ADR-0398）。 */
const MINE = { made_by: "you", needs_confirm: false, stopped_reason: null };

let token: string;
test.beforeEach(async () => {
  token = await adminLogin();
  await setSchedules(token, [PAUSED_YOLO, NIGHTLY]);
});
test.afterEach(() => setSchedules(token, []));

/** 排程服務真的存下來的那一筆。 */
const stored = async (nth: number) => (await readSchedules(token)).rows[nth];

async function openPage(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "系統脈搏", exact: true }).click();
  await expect(page.getByText(ON_THE_LIST)).toBeVisible();
}
async function openSchedules(page: Page): Promise<void> {
  await loginInBrowser(page);
  await openPage(page);
}

const pencil = (page: Page, nth: number) => page.getByRole("button", { name: "編輯排程", exact: true }).nth(nth);
const press = (page: Page, name: string) => page.getByRole("button", { name, exact: true }).click();
const when = (page: Page) => page.getByLabel("執行時間（台北時間）");
const security = (page: Page) => page.getByLabel("安全等級");
const prompt = (page: Page) => page.getByLabel(/^初始提示詞/);
/** 頁面最上面的紅字，和送出鍵上面的話。 */
const refusal = (page: Page, text: string) => page.getByRole("alert").getByText(text);
const say = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });
const pressedDays = (page: Page) =>
  page.getByRole("group", { name: /^星期幾/ }).getByRole("button", { pressed: true }).allTextContents();

/** 存好了：表單關掉。 */
async function save(page: Page, name: "確認修改排程" | "確認建立排程"): Promise<void> {
  await press(page, name);
  await expect(prompt(page)).toHaveCount(0);
}

/** 深色、淺色各一張，不能橫向捲動。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus = prompt(page)): Promise<void> {
  for (const theme of ["dark", "light"]) {
    await page.evaluate((newValue) => window.dispatchEvent(
      new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  }
}

test("每週一三五：存好、重新整理都還是那三天；取消編輯之後再新增不會是 YOLO", async ({ page }, info) => {
  await openSchedules(page);
  await press(page, "新增任務");
  await page.getByLabel("目標 Agent").selectOption(SOUL_ID); // 預設是清單第一個，別的測試也會建靈魂
  await press(page, "每日固定");
  for (const day of ["週五", "週一", "週三"]) await press(page, day);
  await page.getByLabel("新增時間點").fill(NOON);
  await lookAt(page, info, "weekly", page.getByRole("group", { name: /^星期幾/ }));
  await save(page, "確認建立排程");
  expect(await stored(2)).toMatchObject({ ...DEFAULTS, mode: "daily", daily_times: [NOON], weekdays: [0, 2, 4] });

  await page.reload();
  await openPage(page);
  await expect(page.getByText(`週一 週三 週五: ${NOON}`)).toBeVisible();
  await lookAt(page, info, "list", page.getByText(/有沒有跑過，這裡還看不到/));
  await pencil(page, 2).click();
  expect(await pressedDays(page)).toEqual(["週一", "週三", "週五"]);
  await press(page, "週三");
  await save(page, "確認修改排程");
  await expect(page.getByText(`週一 週五: ${NOON}`)).toBeVisible();
  expect((await stored(2)).weekdays).toEqual([0, 4]);

  await pencil(page, 0).click();
  await expect(security(page)).toHaveValue("full");
  await press(page, "取消編輯");
  await press(page, "新增任務");
  await expect(security(page)).toHaveValue("safe");
  await expect(prompt(page)).toHaveValue(DEFAULTS.init_prompt);
});

test("時間過了的單次：照實顯示，打不開，說得出原因；改好時間就能直接存，不用重新載入", async ({ page }) => {
  await openSchedules(page);
  await expect(page.getByText("時間已過", { exact: true })).toBeVisible();
  await press(page, "打開排程");
  const why = refusal(page, "單次排程的時間已經過了，沒有存；請改成之後的時間");
  await expect(why).toBeVisible();
  expect((await stored(0)).active).toBe(false);

  await pencil(page, 0).click();
  await when(page).fill(`${IN_TWO_DAYS}T09:30`);
  await save(page, "確認修改排程");
  await expect(why).toHaveCount(0);
  await press(page, "打開排程");
  await expect.poll(async () => (await stored(0)).active).toBe(true);
});

test("編輯到一半，別處改過這一筆：第一次存不進去，說得出會蓋掉什麼；重新編輯就是新的", async ({ page }, info) => {
  await openSchedules(page);
  await pencil(page, 0).click();
  await expect(security(page)).toHaveValue("full");
  await setSchedules(token, [{ ...PAUSED_YOLO, security_level: "safe", init_prompt: "別人改的" }, NIGHTLY]);
  await press(page, "確認修改排程");
  await expect(refusal(page, "排程已在別處改過，這次的變更沒有生效")).toBeVisible();
  await expect(say(page, "現在存會整個蓋掉，安全等級也一樣")).toBeVisible();
  expect(await stored(0)).toMatchObject({ security_level: "safe", init_prompt: "別人改的" });
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0); // 右下角的提示會蓋住一部分
  await lookAt(page, info, "newer", say(page, "現在存會整個蓋掉"));

  await press(page, "取消編輯");
  await pencil(page, 0).click();
  await expect(security(page)).toHaveValue("safe");
  await expect(prompt(page)).toHaveValue("別人改的");
  await expect(say(page, "蓋掉")).toHaveCount(0);
  await save(page, "確認修改排程");
  expect(await stored(0)).toMatchObject({ security_level: "safe", init_prompt: "別人改的" });
});

for (const timezoneId of ["Asia/Taipei", "America/New_York"]) {
  test.describe(`瀏覽器在 ${timezoneId}`, () => {
    test.use({ timezoneId });

    test(`編輯停用的 YOLO 單次排程，不改就存什麼都不變；再新增是預設值（${timezoneId}）`, async ({ page }, info) => {
      await openSchedules(page);
      await pencil(page, 0).click();
      await expect(when(page)).toHaveValue("2026-01-05T08:15");
      await lookAt(page, info, "edit-once");
      await save(page, "確認修改排程");
      expect(await stored(0)).toEqual({ ...PAUSED_YOLO, ...MINE });
      await expect(page.getByText(ON_THE_LIST)).toBeVisible();

      await press(page, "新增任務");
      await expect(security(page)).toHaveValue("safe");
      await page.getByLabel("目標 Agent").selectOption(SOUL_ID);
      await press(page, "單次觸發");
      await expect(when(page)).toHaveValue("");
      await when(page).fill("2026-01-05T08:15");
      await expect(page.getByRole("button", { name: "確認建立排程" })).toBeDisabled();
      await shot(page, info, "past", say(page, "已經過了"));
      await when(page).fill(`${IN_TWO_DAYS}T09:30`);
      await save(page, "確認建立排程");
      const [year, month, day] = IN_TWO_DAYS.split("-").map(Number);
      await expect(page.getByText(new RegExp(`單次觸發: ${year}/${month}/${day} 上午\\s?9:30:00`))).toBeVisible();
      expect(await stored(2)).toMatchObject({
        ...DEFAULTS, mode: "once", once_datetime: Date.UTC(year, month - 1, day, 1, 30), weekdays: [],
      });
    });
  });
}

test("每天的排程：打開不改再存，不會多一個 08:00；挑了時間沒按加，會幫忙加", async ({ page }) => {
  await openSchedules(page);
  await pencil(page, 1).click();
  await expect(page.getByLabel("新增時間點")).toHaveValue("08:00");
  await save(page, "確認修改排程");
  expect(await stored(1)).toEqual({ ...NIGHTLY, ...MINE });

  await pencil(page, 1).click();
  await page.getByLabel("新增時間點").fill(NOON);
  await save(page, "確認修改排程");
  await expect(page.getByText(`每日固定時段: ${[NIGHT, NOON].sort().join(", ")}`)).toBeVisible();
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：每一格都夠寬，不橫向捲動", async ({ page }, info) => {
    await openSchedules(page);
    await pencil(page, 0).click();
    await expect(when(page)).toHaveValue("2026-01-05T08:15");
    for (const box of [when(page), security(page), prompt(page)]) {
      expect((await box.boundingBox())?.width).toBeGreaterThan(230);
    }
    await lookAt(page, info, "edit-once", when(page));
    await lookAt(page, info, "edit-security", security(page));
    await press(page, "每日固定");
    await lookAt(page, info, "weekly", page.getByRole("group", { name: /^星期幾/ }));
    await lookAt(page, info, "no-time", say(page, "按右邊的＋加進去"));
    await press(page, "取消編輯");
    await lookAt(page, info, "list", page.getByText("時間已過", { exact: true }));
  });

  test("在別的地方加的、改過的不跑，列在「要你確認」；看過按一次，都變成你排的", async ({ page }, info) => {
    const file = path.join(process.env[ENV_SANDBOX_ROOT] ?? "", "heartbeat.json");
    const config = JSON.parse(fs.readFileSync(file, "utf-8")) as { schedules: HeartbeatSchedule[] };
    const long = `每天看一下 ${"https://example.invalid/".repeat(8)}`;
    config.schedules[1].init_prompt = "改成早安";
    config.schedules.push({ ...NIGHTLY, id: "by-hand", daily_times: [NOON], init_prompt: long });
    fs.writeFileSync(file, JSON.stringify(config));

    await openSchedules(page);
    const asks = page.getByRole("region", { name: "有 2 個排程要你確認" });
    await expect(asks.getByRole("listitem")).toHaveText([/改成早安/, new RegExp(`${NOON}.*每天看一下`)]);
    await expect(page.getByText("還沒確認，現在不會跑")).toHaveCount(2);
    await expect(page.getByText("你排的", { exact: true })).toHaveCount(1); // 停用的那個沒有動過
    await lookAt(page, info, "confirm", asks);

    const button = asks.getByRole("button", { name: "這 2 個都記到我名下", exact: true });
    await button.focus();
    await page.keyboard.press("Enter");
    await expect(asks).toHaveCount(0);
    await expect(page.getByText("你排的", { exact: true })).toHaveCount(3);
    expect(await stored(1)).toEqual({ ...NIGHTLY, ...MINE, init_prompt: "改成早安" });
    await lookAt(page, info, "confirmed", page.getByText("你排的", { exact: true }).last());
  });
});

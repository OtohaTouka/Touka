import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { API_ORIGIN, SOUL_ID, WEB_ORIGIN } from "./lib/constants";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 心跳排程的表單：編輯不動開關、單次的時間和清單上是同一個、下一次新增從預設值開始。
// 沙盒沒有 Heartbeat 服務，所以排程的讀寫在瀏覽器這邊接住，照它的規則回（有這筆就合併）；其他都是真的，
// 包括網頁讀得到哪些標頭：網頁和後端不同埠，後端沒開放 ETag 的話，清單就打不開。

const ONCE_MS = Date.UTC(2026, 11, 31, 0, 15); // 台北 2026-12-31 08:15
const ON_THE_LIST = /單次觸發: 2026\/12\/31 上午\s?8:15:00/;
const PAUSED_YOLO = {
  id: "once-paused", agent_id: SOUL_ID, active: false, mode: "once", once_datetime: ONCE_MS, security_level: "full",
  pulse_count: 4, pulse_slots: 9, session_mode: "independent", session_id: "pulse_channel_default",
  init_prompt: "看一下明天的行程", model_override: null,
};
const NIGHTLY = {
  id: "nightly", agent_id: SOUL_ID, active: true, mode: "daily", daily_times: ["22:00"], security_level: "safe",
  pulse_count: 1, pulse_slots: null, session_mode: "home", session_id: "home", init_prompt: "晚安", model_override: null,
};

type Row = Record<string, unknown>;

/** 接住排程的讀寫；回傳每次存檔送出的內容。 */
async function holdSchedules(page: Page): Promise<Row[]> {
  let rows: Row[] = [PAUSED_YOLO, NIGHTLY];
  const saves: Row[] = [];
  const backend = (await page.request.get(`${API_ORIGIN}/health`, { headers: { Origin: WEB_ORIGIN } })).headers();
  const opened = Object.fromEntries(Object.entries(backend).filter(([name]) => name.startsWith("access-control-")));
  await page.route("**/v1/heartbeat/schedules", async (route) => {
    const headers = { ...opened, etag: `"${saves.length}"` };
    if (route.request().method() !== "POST") return route.fulfill({ headers, json: rows });
    const sent = route.request().postDataJSON() as Row;
    saves.push(sent);
    const known = rows.some((row) => row.id === sent.id);
    rows = known ? rows.map((row) => (row.id === sent.id ? { ...row, ...sent } : row)) : [...rows, { id: "new", ...sent }];
    return route.fulfill({ headers, json: sent });
  });
  return saves;
}

async function openSchedules(page: Page): Promise<void> {
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "系統脈搏", exact: true }).click();
  await expect(page.getByText(ON_THE_LIST)).toBeVisible();
}

const pencil = (page: Page, nth: number) => page.locator("button:has(svg.lucide-pen)").nth(nth);
const when = (page: Page) => page.locator('input[type="datetime-local"]');
const security = (page: Page) => page.locator("select", { has: page.getByRole("option", { name: /^YOLO/ }) });
const soul = (page: Page) => page.locator("select", { has: page.getByRole("option", { name: SOUL_ID, exact: true }) }).first();

/** 深色、淺色各一張，不能橫向捲動。 */
async function lookAt(page: Page, info: TestInfo, step: string): Promise<void> {
  for (const theme of ["dark", "light"]) {
    await page.evaluate((newValue) => window.dispatchEvent(
      new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, when(page));
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  }
}

for (const timezoneId of ["Asia/Taipei", "America/New_York"]) {
  test.describe(`瀏覽器在 ${timezoneId}`, () => {
    test.use({ timezoneId });

    test(`編輯停用的 YOLO 單次排程，不改就存什麼都不變；再新增是預設值（${timezoneId}）`, async ({ page }, info) => {
      const saves = await holdSchedules(page);
      await openSchedules(page);

      await pencil(page, 0).click();
      await expect(when(page)).toHaveValue("2026-12-31T08:15");
      await lookAt(page, info, "edit-once");
      await page.getByRole("button", { name: "確認修改排程" }).click();
      await expect(when(page)).toHaveCount(0);
      expect(saves[0]).toEqual(PAUSED_YOLO);
      await expect(page.getByText(ON_THE_LIST)).toBeVisible();

      await page.getByRole("button", { name: "新增任務" }).click();
      await expect(security(page)).toHaveValue("safe");
      await shot(page, info, "new", security(page));
      await soul(page).selectOption(SOUL_ID); // 預設是清單第一個，別的測試也會建靈魂
      await page.getByRole("button", { name: "單次觸發" }).click();
      await expect(when(page)).toHaveValue("");
      await when(page).fill("2027-01-02T09:30");
      await page.getByRole("button", { name: "確認建立排程" }).click();
      await expect(page.getByText(/單次觸發: 2027\/1\/2 上午\s?9:30:00/)).toBeVisible();
      expect(saves[1]).toEqual({
        agent_id: SOUL_ID, active: true, mode: "once", once_datetime: Date.UTC(2027, 0, 2, 1, 30), security_level: "safe",
        pulse_count: 1, pulse_slots: null, session_mode: "home", session_id: "home",
        init_prompt: "妳最近過得好嗎？請檢查一下記憶與進度。", model_override: null,
      });
    });
  });
}

test("每天的排程：打開不改再存，不會多一個 08:00；挑了時間沒按加，會幫忙加", async ({ page }) => {
  const saves = await holdSchedules(page);
  await openSchedules(page);
  await pencil(page, 1).click();
  await expect(page.getByLabel("新增時間點")).toHaveValue("08:00");
  await page.getByRole("button", { name: "確認修改排程" }).click();
  await expect(page.getByLabel("新增時間點")).toHaveCount(0);
  expect(saves[0]).toEqual(NIGHTLY);

  await pencil(page, 1).click();
  await page.getByLabel("新增時間點").fill("07:30");
  await page.getByRole("button", { name: "確認修改排程" }).click();
  await expect(page.getByText("每日固定時段: 07:30, 22:00")).toBeVisible();
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：編輯單次排程，時間和清單一樣，不橫向捲動", async ({ page }, info) => {
    await holdSchedules(page);
    await openSchedules(page);
    await pencil(page, 0).click();
    await expect(when(page)).toHaveValue("2026-12-31T08:15");
    await lookAt(page, info, "edit-once");
  });
});

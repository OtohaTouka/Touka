import { expect, test, type APIRequestContext, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, disableHooks } from "./lib/api";
import { API_ORIGIN, FAKE_MODEL_ORIGIN, WEB_ORIGIN } from "./lib/constants";
import { placeEnvExample, sandboxEnvText } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 設定檔裡的廠商網址改過、後端還沒重開時，新金鑰只存好、不馬上用，金鑰頁與精靈都說得出原因；
// 換廠商網址沒給新金鑰就整筆不存（ADR-0151 的 2026-12-25 修訂）。
// 後端要是真的拿新金鑰去試，會連到沙盒外面，整趟會失敗。網址是本機的假模型，金鑰都是編的。

const [STORED_KEY, NEW_KEY] = ["stored", "new"].map((name) => `e2e-${name}-made-up-key`);
const [NEW_URL, OTHER_URL] = ["new", "other"].map((name) => `${FAKE_MODEL_ORIGIN}/${name}/v1`);
const WAITING = "已存檔，但還沒開始用：設定檔裡這一家的網址和現在用的不同。";
const HOW = "docker compose up -d";

let before = "";
let token = "";
let removeExample = () => {};

test.beforeEach(async () => {
  removeExample = placeEnvExample();
  before = sandboxEnvText();
  // 後端已經在跑，用的是預設網址；這裡改了檔案，要重開才會用到
  sandboxEnvText(`${before}\nOPENAI_BASE_URL=${NEW_URL}\n`);
  token = await adminLogin();
  await disableHooks(token);
});

test.afterEach(() => {
  sandboxEnvText(before);
  removeExample();
});

/** 深色、淺色各一張；說明整段看得到，頁面不能橫向捲動。 */
async function lookAt(page: Page, info: TestInfo, step: string): Promise<void> {
  const words = page.getByText(WAITING);
  for (const theme of ["dark", "light"]) {
    await page.evaluate((newValue) => window.dispatchEvent(
      new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, words);
    await expect(words).toBeInViewport({ ratio: 1 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  }
}

/** 某一家的卡片：名稱、狀態、輸入框。 */
const card = (page: Page, env: string) =>
  page.locator("div.rounded-lg", { has: page.locator("code", { hasText: env }) }).last();

/** 送出去的存檔請求；用來確認沒有重送。 */
function savesOf(page: Page): string[] {
  const saves: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/config/env")) saves.push(request.url());
  });
  return saves;
}

const save = (request: APIRequestContext, settings: Record<string, string>) =>
  request.post(`${API_ORIGIN}/v1/config/env`, {
    headers: { authorization: `Bearer ${token}`, origin: WEB_ORIGIN },
    data: { settings },
  });

/** 在金鑰頁存一把新的 OpenAI 金鑰；手機上分頁排成一列，沒有分組。 */
async function saveOnKeysPage(page: Page, ...labels: string[]): Promise<void> {
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of labels) await page.getByText(label, { exact: true }).first().click();
  await card(page, "OPENAI_API_KEY").locator("input").fill(NEW_KEY);
  await page.getByRole("button", { name: "儲存金鑰" }).click();
}

/** 走到精靈的金鑰那一步，存一把新的 OpenAI 金鑰。回傳存檔請求的清單。 */
async function saveInWizard(page: Page): Promise<string[]> {
  // 只替掉下載嵌入模型：沙盒不連外
  await page.route(/\/setup\/embedding\/download/, (route) =>
    route.fulfill({ json: { status: "done", state: "done", pct: 100 } }));
  await loginInBrowser(page);
  const saves = savesOf(page);
  await page.getByRole("button", { name: "立即設定" }).click();
  await page.getByRole("button", { name: /下一步|下載並繼續/ }).click();
  await page.getByRole("button", { name: "保留目前密碼" }).click();
  await card(page, "OPENAI_API_KEY").locator("input").fill(NEW_KEY);
  await page.getByRole("button", { name: "儲存並繼續" }).click();
  return saves;
}

test("金鑰頁：網址還沒生效時，新金鑰存好但說明還沒開始用", async ({ page }, info) => {
  await saveOnKeysPage(page, "模型與供應商", "API 金鑰");
  const result = page.getByText(WAITING);
  await expect(result).toContainText("OpenAI");
  await expect(result).toContainText(HOW);
  await expect(card(page, "OPENAI_API_KEY")).toContainText("已設定");
  await expect(page.getByText(/金鑰無效|已清除|金鑰有效/)).toHaveCount(0);
  expect(sandboxEnvText()).toContain(`OPENAI_API_KEY=${NEW_KEY}`);
  await lookAt(page, info, "keys-page");
});

test("設定精靈：留在金鑰這一步說明，再按一次才到下一步、不重送；建立使用者被退回時畫面還在", async ({ page }, info) => {
  const saves = await saveInWizard(page);
  const result = page.getByRole("status").filter({ hasText: WAITING });
  await expect(result).toContainText("OpenAI");
  await expect(result).toContainText(HOW);
  await expect(card(page, "OPENAI_API_KEY")).toContainText("已設定");
  await expect(card(page, "OPENAI_API_KEY").locator("input")).toHaveValue("");
  await lookAt(page, info, "wizard");

  await page.getByRole("button", { name: "繼續", exact: true }).click();
  await page.getByRole("button", { name: "下一步" }).click();
  expect(saves).toHaveLength(1);

  await page.getByRole("button", { name: "略過", exact: true }).click();
  await page.getByLabel("電子郵件").fill("nobody@nowhere"); // 瀏覽器收，後端不收
  await page.getByLabel("密碼", { exact: true }).fill("e2e-made-up-password");
  await page.getByRole("button", { name: "建立使用者" }).click();
  await expect(page.getByText("建立失敗")).toBeVisible();
  await expect(page.getByLabel("電子郵件")).toHaveValue("nobody@nowhere");
  await shot(page, info, "wizard-user-rejected");
});

test("直接呼叫 API：換廠商網址沒給新金鑰就不存，給了才存；別的設定不收", async ({ request }) => {
  const stored = sandboxEnvText(`${sandboxEnvText()}OPENAI_API_KEY=${STORED_KEY}\n`);

  const refused = await save(request, { OPENAI_BASE_URL: OTHER_URL });
  expect(refused.status()).toBe(409);
  expect((await refused.json()).detail).toMatchObject({ code: "SECRET_REENTRY_REQUIRED", names: "OPENAI_API_KEY" });
  expect((await save(request, { OPENAI_BASE_URL: OTHER_URL, TOUKA_AUTH_SECRET: "e2e-made-up" })).status()).toBe(422);
  expect(sandboxEnvText()).toBe(stored);

  const accepted = await save(request, { OPENAI_BASE_URL: OTHER_URL, OPENAI_API_KEY: NEW_KEY });
  expect(accepted.status()).toBe(200);
  expect((await accepted.json()).key_probe).toEqual({ OPENAI_API_KEY: "pending_restart" });
  expect(sandboxEnvText()).toBe(stored.replace(NEW_URL, OTHER_URL).replace(STORED_KEY, NEW_KEY));
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：金鑰頁的說明看得完、不橫向捲動", async ({ page }, info) => {
    await saveOnKeysPage(page, "API 金鑰");
    await expect(page.getByText(WAITING)).toContainText(HOW);
    await lookAt(page, info, "keys-page");
  });

  test("手機：設定精靈的說明看得完、不橫向捲動", async ({ page }, info) => {
    await saveInWizard(page);
    await expect(page.getByText(WAITING)).toContainText(HOW);
    await lookAt(page, info, "wizard");
  });
});

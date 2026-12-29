import { createHash } from "node:crypto";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, deleteSkill, disableHooks } from "./lib/api";
import { RAW_SKILL_BASE, RAW_SKILL_FILES } from "./lib/constants";
import { placeConfigTemplate, sandboxConfigText, writeSandboxConfig } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 更新 Touka 之後，技能中心看得到範本新加的技能，這台自己加的也還在；安裝前有警示與確認，裝好記下每個檔的
// sha256；下載不到、範本讀不懂時說得出原因（ADR-0074）。下載來源是假模型，不連外。

const CATALOG = "skill_catalog.json";
const TEMPLATE = `${CATALOG}.example`;
const SVG = "SVG 角色重繪";
const OWN = "這台自己加的技能";
const OWN_ID = "e2e-own-skill";
const INSTALL = "安裝真技能（含腳本）";
const CONFIRM = "我了解風險，安裝";

const digests = Object.fromEntries(Object.entries(RAW_SKILL_FILES).map(
  ([path, text]) => [path, createHash("sha256").update(text).digest("hex")]));
const ownEntry = {
  id: OWN_ID, name: OWN, category: "Dev", description: "只在這台的目錄裡", repo: "e2e/skill", commit: "e".repeat(40),
  base_path: RAW_SKILL_BASE, files: Object.entries(digests).map(([path, sha256]) => ({ path, sha256 })), author: "e2e", license: "MIT",
};

let localBefore = "";
let removeTemplate = () => {};

// 更新前就裝好的 Touka：範本是新的；這台的目錄是第一次啟動時複製的舊清單（沒有 SVG），加上自己加的一筆
test.beforeEach(async ({ page }) => {
  localBefore = sandboxConfigText(CATALOG);
  removeTemplate = placeConfigTemplate(CATALOG);
  const { catalog } = JSON.parse(sandboxConfigText(TEMPLATE)) as { catalog: { id: string }[] };
  writeSandboxConfig(CATALOG, { catalog: [...catalog.filter((entry) => entry.id !== "svg-character-redraw"), ownEntry] });
  await disableHooks(await adminLogin());
  await loginInBrowser(page);
});

test.afterEach(async () => {
  await deleteSkill(await adminLogin(), OWN_ID);
  removeTemplate();
  sandboxConfigText(CATALOG, localBefore);
});

/** 手機上分頁排成一列，沒有分組要先打開。 */
async function openSkillCenter(page: Page, phone = false): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  if (!phone) await page.getByText("代理人能力", { exact: true }).first().click();
  await page.getByText("Skill 列表", { exact: true }).first().click();
  await page.getByRole("tab", { name: "技能中心" }).click();
}

function card(page: Page, name: string): Locator {
  return page.getByRole("heading", { name, exact: true }).locator("xpath=ancestor::div[contains(@class, 'group')][1]");
}

/** 範本寫成 ``{"catalog": [`` 時，技能中心在清單的位置寫的原因。 */
function whyNoCatalog(page: Page): Locator {
  return page.getByRole("alert").filter({ hasText: `隨 Touka 附的「${TEMPLATE}」讀不懂（位置：line 1, column 14）` });
}

/** 淺色、深色各一張。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
}

test("更新後看得到新技能，按安裝先確認；裝好記下每個檔", async ({ page }, info) => {
  const installs: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/skills/catalog/install")) installs.push(request.postData() ?? "");
  });
  await openSkillCenter(page);
  await expect(page.getByText(/真技能（capability skill）含可執行腳本.*你自己加進目錄.*Touka 沒有審過/)).toBeVisible();
  await expect(card(page, SVG)).toContainText("MIT");
  await expect(card(page, OWN)).toBeVisible();
  await expect(page.getByRole("button", { name: INSTALL })).toHaveCount(6);

  await page.getByRole("button", { name: "創意", exact: true }).click();
  await expect(card(page, OWN)).toHaveCount(0);
  await expect(card(page, SVG)).toContainText("照參考圖把角色");
  await lookAt(page, info, "svg-card", card(page, SVG));

  await card(page, SVG).getByRole("button", { name: INSTALL }).click();
  const question = page.getByRole("listitem").filter({ hasText: `「${SVG}」含可執行腳本` });
  await expect(question).toContainText("確定安裝");
  await lookAt(page, info, "svg-confirm", question);
  await question.getByRole("button", { name: "取消" }).click();
  await expect(question).toHaveCount(0);
  expect(installs).toEqual([]);

  await page.getByRole("button", { name: "全部", exact: true }).click();
  await card(page, OWN).getByRole("button", { name: INSTALL }).click();
  await page.getByRole("button", { name: CONFIRM }).click();
  await expect(page.getByText(/安裝成功/)).toBeVisible();
  await expect(card(page, OWN).getByRole("button", { name: "已安裝（最新）" })).toBeDisabled();
  expect(installs).toEqual([JSON.stringify({ catalog_id: OWN_ID })]);
  const record = JSON.parse(sandboxConfigText(`skills/${OWN_ID}/.touka_source.json`)) as { commit: string; files: object };
  expect(record).toMatchObject({ commit: ownEntry.commit });
  expect(record.files).toEqual(digests);
});

test("下載不到檔案：說是從 GitHub 下載不到，沒有裝起來", async ({ page }) => {
  await openSkillCenter(page);
  await card(page, SVG).getByRole("button", { name: INSTALL }).click();
  await page.getByRole("button", { name: CONFIRM }).click();
  await expect(page.getByText(/從 GitHub 下載不到這個技能的檔案/)).toBeVisible();
  await expect(card(page, SVG).getByRole("button", { name: INSTALL })).toBeEnabled();
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機寬看得完新技能的卡片與確認", async ({ page }, info) => {
    await openSkillCenter(page, true);
    await page.getByRole("button", { name: "創意", exact: true }).click();
    await card(page, SVG).scrollIntoViewIfNeeded();
    await lookAt(page, info, "svg-card-375", card(page, SVG));
    const tooWide = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
    expect(tooWide).toBe(false);
    await card(page, SVG).getByRole("button", { name: INSTALL }).click();
    await expect(page.getByRole("button", { name: CONFIRM })).toBeInViewport();
    await lookAt(page, info, "svg-confirm-375", card(page, SVG));
    await page.getByRole("button", { name: "取消" }).click();
  });

  test("手機寬看得完範本讀不懂的原因", async ({ page }, info) => {
    sandboxConfigText(TEMPLATE, '{"catalog": [');
    await openSkillCenter(page, true);
    await lookAt(page, info, "template-broken-375", whyNoCatalog(page));
    const tooWide = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
    expect(tooWide).toBe(false);
  });
});

test("範本讀不懂：原因一直留在技能中心，也不拿這台的舊目錄充數；換回來就看得到", async ({ page }, info) => {
  const template = sandboxConfigText(TEMPLATE);
  sandboxConfigText(TEMPLATE, '{"catalog": [');
  await openSkillCenter(page);
  const notice = whyNoCatalog(page);
  await expect(notice).toContainText("不要只是把它移走");
  await expect(card(page, OWN)).toHaveCount(0);
  await expect(page.getByText("目前沒有可用的真技能")).toHaveCount(0);
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
  await lookAt(page, info, "template-broken", notice);

  sandboxConfigText(TEMPLATE, template);
  await page.reload();
  await openSkillCenter(page);
  await expect(card(page, SVG)).toBeVisible();
  await expect(notice).toHaveCount(0);
});

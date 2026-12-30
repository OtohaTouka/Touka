import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { adminLogin, setRelaxation } from "./lib/api";
import { pretendExecutor, projectSpace } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 專案頁「建一個新資料夾」（ADR-0397）：填名稱、按儲存，專用空間裡就有資料夾、清單上就有專案。
// 沙盒沒有執行器：要建成功的那幾步用旗標檔假裝它準備好了，平常照舊說不能用。擁有者與權限由容器檢查驗。
const card = (page: Page, name: string) => page.locator(".group").filter({ has: page.getByRole("heading", { name, exact: true }) });
const make = (page: Page) => page.getByRole("radio", { name: "建一個新資料夾" });
const folderName = (page: Page) => page.getByLabel("新資料夾的名稱");
const save = (page: Page) => page.getByRole("button", { name: "儲存專案" }).click();

async function newForm(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "專案管理" }).click();
  await page.getByRole("button", { name: "新增專案" }).click();
}

test("填名稱按儲存就建好、開得了對話；中文名稱自己填資料夾；同名的請人換一個，不蓋掉", async ({ page }, info) => {
  await adminLogin();
  await loginInBrowser(page);
  const withdraw = pretendExecutor();
  try {
    await newForm(page);
    await expect(make(page)).toBeChecked(); // 能建就預設建
    await page.getByLabel("專案名稱").fill("Block Game");
    await expect(folderName(page)).toHaveValue("Block-Game");
    await expect(page.getByText(/^儲存時，Touka 會在專用空間（.*\/touka-projects）建好這個資料夾。/)).toBeVisible();
    for (const theme of ["light", "dark"]) {
      await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
      await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
      await shot(page, info, `form-${theme}`);
    }
    await save(page);
    await expect(card(page, "Block Game")).toContainText("touka-projects/Block-Game");
    const made = path.join(projectSpace(), "Block-Game");
    expect(fs.readdirSync(made)).toEqual([]);
    await shot(page, info, "made");
    await card(page, "Block Game").getByRole("button", { name: "開啟專案對話" }).click();
    await expect(page.getByRole("status", { name: /^專案 Block Game/ })).toBeVisible();

    fs.writeFileSync(path.join(made, "keep.txt"), "mine");
    await newForm(page);
    await page.getByLabel("專案名稱").fill("方塊二號");
    await expect(folderName(page)).toHaveValue("");
    await save(page);
    await expect(page.getByRole("alert").filter({ hasText: "請填新資料夾的名稱。" })).toBeVisible();
    await expect(folderName(page)).toBeFocused();
    await folderName(page).fill("block-game");
    await save(page);
    await expect(page.getByText(/^專用空間裡已經有這個名稱的資料夾或檔案了/)).toBeVisible();
    await shot(page, info, "name-taken");
    expect(fs.readFileSync(path.join(made, "keep.txt"), "utf8")).toBe("mine");
    await folderName(page).fill("block-two");
    await save(page);
    await expect(card(page, "方塊二號")).toContainText("touka-projects/block-two");
    const second = path.join(projectSpace(), "block-two");
    expect(fs.existsSync(second)).toBe(true);

    fs.rmdirSync(second); // 資料夾不見了、登記還在：一樣請人換一個名稱
    await page.getByRole("button", { name: "新增專案" }).click();
    await page.getByLabel("專案名稱").fill("Block Two");
    await folderName(page).fill("block-two");
    await save(page);
    await expect(page.getByText(/^這個名稱已經有專案登記了.*請換一個名稱。$/)).toBeVisible();
    await shot(page, info, "name-registered");
    expect(fs.existsSync(second)).toBe(false);
    fs.mkdirSync(second);
    await page.getByRole("button", { name: "取消" }).click();

    // 換成窄的整頁會重新掛上，一開始是側欄蓋著
    await page.setViewportSize({ width: 768, height: 844 });
    await page.getByRole("dialog", { name: "導覽選單" }).press("Escape");
    await page.getByRole("button", { name: "新增專案" }).click();
    await page.getByLabel("專案名稱").fill("Block Game 3");
    for (const width of [768, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(folderName(page)).toHaveValue("Block-Game-3");
      await shot(page, info, `form-${width}`, folderName(page));
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    }
  } finally {
    withdraw();
  }
});

test("執行器沒好：先說，什麼都沒建，填的還在；管理員關掉之後只剩路徑，說得出為什麼", async ({ page }, info) => {
  const admin = await adminLogin();
  await loginInBrowser(page);
  await newForm(page);
  await page.getByLabel("專案名稱").fill("Never Made");
  await save(page);
  await expect(page.getByText(/^執行器還沒準備好，或清不掉同名舊專案留下的東西，所以資料夾沒有建。/)).toBeVisible({ timeout: 30_000 });
  await expect(folderName(page)).toHaveValue("Never-Made");
  await shot(page, info, "no-executor");
  expect(fs.existsSync(path.join(projectSpace(), "Never-Made"))).toBe(false);
  await expect(card(page, "Never Made")).toHaveCount(0);
  await page.getByRole("button", { name: "取消" }).click();

  await setRelaxation(admin, "new_project_folder", false);
  try {
    await page.getByRole("button", { name: "新增專案" }).click();
    await expect(page.getByText(/^管理員關掉了「專案頁可以建新資料夾」/)).toBeVisible();
    await expect(page.getByLabel("Touka 裡的資料夾路徑 (絕對路徑)")).toBeVisible();
    await expect(make(page)).toHaveCount(0);
    await shot(page, info, "switched-off");
  } finally {
    await setRelaxation(admin, "new_project_folder", true);
  }
});

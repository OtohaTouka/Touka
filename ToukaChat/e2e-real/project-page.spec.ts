import { expect, test, type Page } from "@playwright/test";
import path from "node:path";
import { adminLogin, createProject, createSoul } from "./lib/api";
import { ENV_SANDBOX_ROOT, FAKE_TEXT_REPLY } from "./lib/constants";
import { expectNoSaveNotice, loginInBrowser, openSideMenu, selectSoul, sendMessage, shot } from "./lib/ui";

// 專案頁和聊天用同一份專案清單（彩排第 1 點）、專案可以編輯（第 7 點）、路徑範例照這個部署寫（第 8 點）。
const SOUL = "ProjectPageSoul";

async function openProjects(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "專案管理" }).click();
  await expect(page.getByRole("heading", { name: "專案管理" })).toBeVisible();
}

/** 點清單上開著的那一段：只換畫面，不重新載入那段對話。 */
async function backToChat(page: Page): Promise<void> {
  await page.locator('aside [role="treeitem"][aria-current]').click();
}

test("新增、編輯、刪除專案後，聊天那邊不用重新整理就跟上", async ({ page }, info) => {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  await createSoul(await adminLogin(), SOUL);
  await loginInBrowser(page);
  // 之後一次都不重新載入頁面：新名字只能來自清單重抓
  await page.evaluate(() => { document.body.dataset.sameLoad = "yes"; });

  const replies = page.getByText(FAKE_TEXT_REPLY);

  await openProjects(page);
  await page.getByRole("button", { name: "新增專案" }).click();
  await page.getByRole("radio", { name: "用現成的資料夾" }).check(); // 預設是建一個新的（new-project-folder.spec.ts）
  const folder = page.getByLabel("Touka 裡的資料夾路徑 (絕對路徑)");
  // 沙盒有專用空間：範例是它底下的資料夾，下面說要先建好
  await expect(folder).toHaveAttribute("placeholder", /\/workspace\/touka-projects\/MyApp$/);
  await expect(page.getByText(/專案請放在專用空間（.*touka-projects）的第一層/)).toBeVisible();
  await page.getByLabel("專案名稱").fill("方塊一號");
  await folder.fill(path.join(root, "project-page-one"));
  await shot(page, info, "new-form");
  await page.getByRole("button", { name: "儲存專案" }).click();
  await expect(page.getByRole("heading", { name: "方塊一號" })).toBeVisible();

  const card = page.locator(".group").filter({ has: page.getByRole("heading", { name: "方塊一號" }) });
  await card.getByRole("button", { name: "開啟專案對話" }).click();
  await expect(page.getByRole("status", { name: /^專案 方塊一號/ })).toBeVisible();

  await openProjects(page);
  await page.getByRole("heading", { name: "方塊一號" }).hover();
  await page.getByRole("button", { name: "編輯專案 方塊一號" }).click();
  await expect(page.getByLabel("專案名稱")).toHaveValue("方塊一號");
  await page.getByLabel("專案名稱").fill("落磚");
  await expect(page.getByText(/檔案不會搬過去/)).toHaveCount(0);
  await folder.fill(path.join(root, "project-page-two"));
  await expect(page.getByText(/檔案不會搬過去/)).toBeVisible();
  await shot(page, info, "edit-form");
  await page.getByRole("button", { name: "儲存專案" }).click();
  await expect(page.getByRole("heading", { name: "落磚" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "方塊一號" })).toHaveCount(0); // 是改，不是多一個
  await expect(page.getByText(path.join(root, "project-page-two"))).toBeVisible();

  await backToChat(page);
  await expect(page.getByRole("status", { name: /^專案 落磚/ })).toBeVisible();
  await shot(page, info, "chat");
  await selectSoul(page, SOUL);
  await sendMessage(page, "專案還在的時候");
  await expect(replies).toHaveCount(1);

  // 刪掉這段對話綁的專案：對話版本在後端變了，回來照樣送得出去、不跳保存失敗
  await openProjects(page);
  await page.getByRole("heading", { name: "落磚" }).hover();
  await page.getByRole("button", { name: "刪除專案 落磚" }).click();
  // 刪之前就說：資料夾和檔案會留著，之後誰登記得到（ADR-0332）
  await expect(page.getByText(/資料夾和裡面的檔案會留著.*專用空間.*只有專案主人和管理員.*其他使用者也登記得到/)).toBeVisible();
  await shot(page, info, "delete-confirm");
  await page.getByRole("button", { name: "確認刪除" }).click();
  await expect(page.getByRole("heading", { name: "落磚" })).toHaveCount(0);
  await backToChat(page);
  await expect(page.getByRole("status", { name: /^專案 / })).toHaveCount(0);
  await sendMessage(page, "專案刪掉之後");
  await expect(replies).toHaveCount(2);
  await expectNoSaveNotice(page);
  expect(await page.evaluate(() => document.body.dataset.sameLoad)).toBe("yes");
});

test("專案很多、畫面捲到最下面時按編輯：表單在畫面裡，焦點在名稱欄", async ({ page }, info) => {
  const admin = await adminLogin();
  for (let n = 1; n <= 12; n += 1) await createProject(admin, `many-${n}`, `很多 ${n}`, `many-${n}`);
  await loginInBrowser(page);
  await openProjects(page);

  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 844 });
    if (width < 768) await page.getByRole("dialog", { name: "導覽選單" }).press("Escape"); // 手機寬度一開始是側欄蓋著
    // 新的排前面，最下面是最早登記的那張；先確定捲下去之後看不到頁首
    const last = page.getByRole("button", { name: "編輯專案 很多 1", exact: true });
    await last.scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "新增專案" })).not.toBeInViewport();
    await last.click();
    const name = page.getByLabel("專案名稱");
    await expect(name).toBeFocused();
    await expect(name).toHaveValue("很多 1");
    await expect(name).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("heading", { name: "編輯專案連結" })).toBeInViewport();
    await shot(page, info, `edit-last-${width}`);
    await page.getByRole("button", { name: "取消" }).click();
  }
});

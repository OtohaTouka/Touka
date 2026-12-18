import { expect, test } from "@playwright/test";
import { adminLogin, disableHooks } from "./lib/api";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 拿掉外掛之後，工具頁照常列出內建與記憶工具（ADR-0362）。

test("工具頁列得出內建與記憶工具，沒有外掛分類", async ({ page }, info) => {
  await disableHooks(await adminLogin());
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of ["代理人能力", "工具調用"]) await page.getByText(label, { exact: true }).first().click();

  await expect(page.getByText("execute_command", { exact: true })).toBeVisible();
  await expect(page.getByText("memory_tools", { exact: true })).toHaveCount(1);
  await expect(page.getByText("系統核心", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("擴充插件", { exact: true })).toHaveCount(0);
  await shot(page, info, "tools");

  const search = page.getByPlaceholder("搜尋工具 (名稱、分類)...");
  await search.fill("記憶層");
  await expect(page.getByText("memory_tools", { exact: true })).toBeVisible();
  await expect(page.getByText("execute_command", { exact: true })).toHaveCount(0);
});

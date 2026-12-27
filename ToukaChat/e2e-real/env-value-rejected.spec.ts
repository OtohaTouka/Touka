import { expect, test } from "@playwright/test";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 值寫不進 .env 時後端回 422、detail 是清單：精靈不能整頁空白，三個地方都要說原因（ADR-0151 修訂）。
// 每次送出都會被擋下，沙盒的 .env 不變。

const REASON = "值不能有 $、空白後面的 #、換行，不能用引號或「# 」開頭，"
  + "前後也不能有全形空白之類的特殊空白，所以沒有存檔。";
const BAD_KEY = "e2e-key # my note";

test("設定頁：金鑰有不能用的字元時說原因", async ({ page }, info) => {
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of ["模型與供應商", "API 金鑰"]) await page.getByText(label, { exact: true }).first().click();
  await page.locator('input[type="password"]').first().fill(BAD_KEY);
  await page.getByRole("button", { name: "儲存金鑰" }).click();
  await expect(page.getByText(REASON)).toBeVisible();
  await shot(page, info, "settings-key-rejected");
});

test("設定精靈：金鑰與資料目錄被擋下時說原因，畫面還在", async ({ page }, info) => {
  // 只替掉下載嵌入模型：沙盒不連外
  await page.route(/\/setup\/embedding\/download/, (route) => route.fulfill({ json: { status: "done", state: "done", pct: 100 } }));
  await loginInBrowser(page);
  await page.getByRole("button", { name: "立即設定" }).click();
  await page.getByRole("button", { name: /下一步|下載並繼續/ }).click();
  await page.getByRole("button", { name: "保留目前密碼" }).click();

  await page.locator('input[type="password"]').first().fill(BAD_KEY);
  await page.getByRole("button", { name: "儲存並繼續" }).click();
  await expect(page.getByText(REASON)).toBeVisible();
  await shot(page, info, "wizard-key-rejected");
  await page.locator('input[type="password"]').first().fill("");
  await page.getByRole("button", { name: /^(暫時略過|繼續)$/ }).click();
  await page.getByRole("button", { name: "下一步" }).click();

  await page.getByLabel(/資料目錄路徑/).fill("D:/my files #1");
  await page.getByRole("button", { name: "儲存並繼續" }).click();
  await expect(page.getByText(REASON)).toBeVisible();
  await shot(page, info, "wizard-path-rejected");
});

import { expect, test } from "@playwright/test";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// ADR-0356：在專用空間的專案裡工作時，審查員看得到的訊息變多，設定頁要照實寫會送出什麼。
// 新標準本身用後端測試與 cite-owner-message.spec.ts 涵蓋。

test("設定頁寫明審查員會收到哪些內容", async ({ page }, info) => {
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("系統管理", { exact: true }).first().click();
  await page.getByText("安全設定", { exact: true }).first().click();
  const notice = page.getByText("Auto 會把你最近 3 則訊息和要做的動作送到所選模型的廠商審查。", { exact: false });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText("最多 20 則、合計 8,000 字，加上專案資料夾的位置");
  await expect(notice).toContainText("你在這個專案的授權清單（完整原話，合計最多 6,000 字）"); // ADR-0357
  await expect(notice).toContainText("你較早說過的話（每一輪最多 3 則，每則最多 1,000 字）");
  await notice.scrollIntoViewIfNeeded();
  await shot(page, info, "data-notice");
});

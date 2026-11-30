import { expect, test, type Page } from "@playwright/test";
import { WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, shot } from "./lib/ui";

// 同一個帳號在兩個瀏覽器登入（login-refresh PR 2）。以前一個帳號只記一張續期卡：後登入的那處讓先登入那處的卡過期，
// 先登入那處重新整理時被當成卡被偷，兩邊一起登出。現在每處一張卡，各自重新整理、輪流續期都還在登入狀態。
async function reloadStillLoggedIn(page: Page): Promise<void> {
  await page.reload();
  // 登出時會停在載入或登入頁，不用等到整個測試的時限
  await composer(page).waitFor({ timeout: 30_000 });
  expect(new URL(page.url()).pathname).not.toContain("login");
}

test("同一個帳號在兩個瀏覽器登入，各自重新整理都不會登出", async ({ browser }, info) => {
  const first = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const second = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const a = await first.newPage();
    const b = await second.newPage();
    await loginInBrowser(a);
    await loginInBrowser(b);
    await reloadStillLoggedIn(a);
    await reloadStillLoggedIn(b);
    // A 續期之後 B 再續期，再輪一次
    await reloadStillLoggedIn(a);
    await reloadStillLoggedIn(b);
    await shot(a, info, "first-browser");
    await shot(b, info, "second-browser");
  } finally {
    await first.close();
    await second.close();
  }
});

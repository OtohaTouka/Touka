import { expect, test } from "@playwright/test";
import { composer, loginInBrowser, shot } from "./lib/ui";

// 還沒登入的人：直接打開或重新整理登入頁、註冊頁都看得到表單，而且在畫面中間；打錯網址會回到登入頁。
test("登入頁和註冊頁重新整理後還在，表單在畫面中間", async ({ page }, info) => {
  for (const [path, title] of [["/login", "Login to Touka"], ["/register", "Register"]] as const) {
    await page.goto(path);
    await page.reload();
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
    await shot(page, info, path.slice(1));
    const box = await page.locator("main form").boundingBox();
    const width = page.viewportSize()?.width ?? 0;
    expect(Math.abs((box?.x ?? 0) + (box?.width ?? 0) / 2 - width / 2)).toBeLessThan(2);
  }
  await page.goto("/no-such-page");
  await page.waitForURL("**/login");
  await expect(page.getByPlaceholder("Password")).toBeVisible();
});

test("登入後打錯網址會回到首頁", async ({ page }) => {
  await loginInBrowser(page);
  await page.goto("/no-such-page");
  await composer(page).waitFor();
  expect(new URL(page.url()).pathname).toBe("/");
});

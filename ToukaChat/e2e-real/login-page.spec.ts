import { expect, test } from "@playwright/test";
import { WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, openSideMenu, shot } from "./lib/ui";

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

// ADR-0381：管理員在設定頁關掉之後，已經開著的註冊表單送不出去，新開的登入頁不再給註冊。
test("管理員關掉自己註冊：開著的舊表單送不出去，登入頁改說找管理員", async ({ page, browser }, info) => {
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const visitor = await context.newPage();
  await visitor.goto("/register");
  await visitor.getByPlaceholder("Email").fill("visitor@example.com");
  await visitor.getByPlaceholder("Password").fill("Made-up-pass-1");
  await loginInBrowser(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("系統管理", { exact: true }).first().click();
  await page.getByText("使用者管理", { exact: true }).first().click();
  const toggle = page.getByRole("switch", { name: "開放自己註冊帳號", exact: true });
  await expect(toggle).toBeChecked();
  const closed = visitor.getByText("這台 Touka 沒有開放自己註冊，需要帳號請找管理員。");
  try {
    await toggle.press("Space");
    await expect(toggle).not.toBeChecked();
    await expect(toggle).toBeFocused(); // 用鍵盤的人存完還能接著按
    await shot(page, info, "switch-off", toggle);
    await visitor.getByRole("button", { name: "Register" }).click();
    await expect(closed).toBeVisible();
    // 從頁面上的按鈕回登入頁，和重新打開登入頁，看到的一樣
    for (const open of [() => visitor.getByRole("button", { name: "Login" }).click(), () => visitor.reload()]) {
      await open();
      await visitor.waitForURL("**/login");
      await expect(closed).toBeVisible();
      await expect(visitor.getByRole("button", { name: "Register" })).toHaveCount(0);
    }
    await shot(visitor, info, "login-closed");
  } finally {
    // 不論停在哪一步都還原成開著；開關存好才會動，check() 等不到
    if (!(await toggle.isChecked())) await toggle.click();
    await expect(toggle).toBeChecked();
    await context.close();
  }
});

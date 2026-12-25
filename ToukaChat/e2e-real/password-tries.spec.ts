import { expect, test, type Locator, type Page } from "@playwright/test";
import { logOut, newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { loginInBrowser, openSideMenu, shot, submitLogin } from "./lib/ui";

// 重打密碼的上限（ADR-0380）：同一處登入連錯 10 次就先不驗。這個上限是固定的，
// 沙盒放寬的登入次數影響不到它。用專用帳號：最後會真的改掉密碼。
const WRONG_TRIES = 10;
const CHANGE_PASSWORD_PATH = "/v1/auth/change-password";
const NEW_PASSWORD = "Password-tries-2!";

async function openChangePassword(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "一般設定", exact: true }).click();
  await page.getByLabel("新密碼", { exact: true }).fill(NEW_PASSWORD);
  await page.getByLabel("確認新密碼", { exact: true }).fill(NEW_PASSWORD);
}

/** 填目前密碼、按「變更密碼」，回傳後端的狀態碼。送出中按鈕上沒有字，下一次會等到它回來才按。 */
async function submitWith(page: Page, current: string): Promise<number> {
  await page.getByLabel("目前密碼", { exact: true }).fill(current);
  const answered = page.waitForResponse((response) =>
    response.url().endsWith(CHANGE_PASSWORD_PATH) && response.request().method() === "POST");
  await page.getByRole("button", { name: "變更密碼", exact: true }).click();
  return (await answered).status();
}

function tooMany(page: Page): Locator {
  return page.getByText(/^密碼打錯太多次了，請等 15 分鐘再試。.*「登出所有地方」。$/);
}

test("改密碼連錯 10 次：畫面說怎麼繼續，沒有被登出；重新登入就能改", async ({ page }, info) => {
  const admin = await adminLogin();
  const { email } = await newSoulAccount(admin, "password-tries", ["PasswordTriesSoul"]);
  await loginInBrowser(page, email, PASSWORD);
  await openChangePassword(page);

  for (let tried = 1; tried <= WRONG_TRIES; tried++) {
    expect(await submitWith(page, `wrong-password-${tried}`)).toBe(403);
    await expect(page.getByText("目前密碼不正確。", { exact: true })).toBeVisible();
  }
  await expect(tooMany(page)).toHaveCount(0);

  // 這時才想起密碼：打對也先不驗，畫面要說怎麼辦
  expect(await submitWith(page, PASSWORD)).toBe(429);
  await expect(tooMany(page)).toBeVisible();
  await expect(page.getByText("目前密碼不正確。", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "一般設定", selected: true })).toBeVisible();
  expect(new URL(page.url()).pathname).not.toContain("login");
  await shot(page, info, "too-many", tooMany(page));

  // 照畫面說的做：登出再登入，馬上能改
  await logOut(page);
  await submitLogin(page, email, PASSWORD);
  await openChangePassword(page);
  expect(await submitWith(page, PASSWORD)).toBe(200);
  await page.waitForURL((url) => url.pathname.includes("login"));
  await submitLogin(page, email, NEW_PASSWORD);
});

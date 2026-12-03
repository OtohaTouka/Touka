import { expect, test } from "@playwright/test";
import { ENV_EMAIL, ENV_PASSWORD, LOOPBACK, WEB_PORT } from "./lib/constants";
import { composer, shot, submitLogin } from "./lib/ui";

// 網頁開在 localhost、後端在 127.0.0.1：瀏覽器當成兩個網站，續期 cookie 存不下，重新整理就登出。
// 網頁要先換成後端的名字（login-refresh PR 1）。前端照實際驗證的設定建置，後端網址是 http://127.0.0.1:<API_PORT>（預設 4902）。
test("用 localhost 打開會換成後端的名字，登入後重新整理不會登出", async ({ page }, info) => {
  await page.goto(`http://localhost:${WEB_PORT}/login`);
  await page.waitForURL((url) => url.hostname === LOOPBACK && !url.search.includes("touka_loopback"), {
    timeout: 15_000,
  });
  expect(new URL(page.url()).pathname).toBe("/login");

  await submitLogin(page, process.env[ENV_EMAIL] ?? "", process.env[ENV_PASSWORD] ?? "");
  await page.reload();
  // 登出時會停在載入或登入頁，不用等到整個測試的時限
  await composer(page).waitFor({ timeout: 30_000 });
  expect(new URL(page.url()).hostname).toBe(LOOPBACK);
  expect(new URL(page.url()).pathname).not.toContain("login");
  await shot(page, info, "after-reload");
});

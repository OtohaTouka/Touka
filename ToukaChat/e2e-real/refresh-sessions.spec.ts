import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { logOut, newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { API_ORIGIN, FAKE_TEXT_REPLY, WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, selectSoul, sendMessage, shot, sideMenuButton, submitLogin } from "./lib/ui";

const REFRESH_COOKIE = "refresh_token";
const PROJECT_LIST_URL = "**/v1/ui/projects/list";

// 同一個帳號在兩個瀏覽器登入（login-refresh PR 2）。以前一個帳號只記一張續期卡：後登入的那處讓先登入那處的卡過期，
// 先登入那處重新整理時被當成卡被偷，兩邊一起登出。現在每處一張卡，各自重新整理、輪流續期都還在登入狀態。
async function reloadStillLoggedIn(page: Page): Promise<void> {
  await page.reload();
  // 登出時會停在載入或登入頁，不用等到整個測試的時限
  await composer(page).waitFor({ timeout: 30_000 });
  expect(new URL(page.url()).pathname).not.toContain("login");
}

async function reloadLoggedOut(page: Page): Promise<void> {
  await page.reload();
  await page.waitForURL((url) => url.pathname.includes("login"), { timeout: 30_000 });
}

async function refreshCookie(context: BrowserContext): Promise<string | undefined> {
  return (await context.cookies()).find((cookie) => cookie.name === REFRESH_COOKIE)?.value;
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

// session-revoke PR B（ADR-0336）：選單的「登出」只登出這個瀏覽器，別處照樣登入著。
test("選單的登出只登出這個瀏覽器，另一個瀏覽器照樣登入", async ({ browser }, info) => {
  const first = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const second = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const a = await first.newPage();
    const b = await second.newPage();
    await loginInBrowser(a);
    await loginInBrowser(b);
    await logOut(a);
    await reloadLoggedOut(a);
    await reloadStillLoggedIn(b);
    await shot(b, info, "other-browser-after-logout-here");
  } finally {
    await first.close();
    await second.close();
  }
});

// 「登出所有地方」會讓這個帳號所有地方都登出，用專用帳號，不影響其他測試共用的帳號。
test("登出所有地方：兩個瀏覽器都登出", async ({ browser }, info) => {
  const { email } = await newSoulAccount(await adminLogin(), "logout-all", ["LogoutAllSoul"]);
  const first = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const second = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const a = await first.newPage();
    const b = await second.newPage();
    await loginInBrowser(a, email, PASSWORD);
    await loginInBrowser(b, email, PASSWORD);
    await sideMenuButton(a).click();
    await a.getByRole("menuitem", { name: "登出所有地方", exact: true }).click();
    await a.getByRole("menuitem", { name: "確認登出所有地方？", exact: true }).click();
    await a.waitForURL((url) => url.pathname.includes("login"));
    // 提示元件會隨畫面卸載，結果寫在登入頁上
    await expect(a.getByText("已登出所有地方。", { exact: true })).toBeVisible();
    await shot(a, info, "login-page-after-logout-everywhere");
    await reloadLoggedOut(b);
    await shot(b, info, "other-browser-after-logout-everywhere");
  } finally {
    await first.close();
    await second.close();
  }
});

// 這處的登入已經失效（例如同一個瀏覽器另一個分頁按了登出）時按「登出所有地方」：後端認不出是誰，
// 沒辦法確認其他地方有沒有登出；登入頁要說清楚，不能看起來和成功一樣（ADR-0336）。
test("這處已經失效時按登出所有地方，登入頁說沒辦法確認其他地方", async ({ browser }, info) => {
  const { email } = await newSoulAccount(await adminLogin(), "logout-stale", ["LogoutStaleSoul"]);
  const first = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const a = await first.newPage();
    await loginInBrowser(a, email, PASSWORD);
    // 這處失效之後，畫面的背景請求拿到 401 會先把人送去登入頁；只放行登出所有地方，其他打後端的請求擋掉
    const apiPort = new URL(API_ORIGIN).port;
    await a.route((url) => url.port === apiPort, (route) =>
      route.request().url().endsWith("/v1/auth/logout/all") ? route.continue() : route.abort());
    // 用這處自己的 cookie 先只登出這一處（瀏覽器環境的 request 和頁面共用 cookie）
    const logout = await first.request.post(`${API_ORIGIN}/v1/auth/logout`);
    expect(await logout.json()).toEqual({ message: "Logged out", revoked: true });

    await sideMenuButton(a).click();
    await a.getByRole("menuitem", { name: "登出所有地方", exact: true }).click();
    await a.getByRole("menuitem", { name: "確認登出所有地方？", exact: true }).click();
    await a.waitForURL((url) => url.pathname.includes("login"));
    await expect(a.getByText(/這個瀏覽器的登入在按下之前就已經失效/)).toBeVisible();
    await shot(a, info, "login-page-stale-notice");
  } finally {
    await first.close();
  }
});

// session-revoke PR A（ADR-0334 修訂）：登出只認帳號裡現存那一處的卡。那一處重新登入之後，手上留下的舊卡
// 再拿去打兩個登出端點，後端都回 revoked: false、什麼都不做，別處照樣登入著。用專用帳號：程式壞掉時
// 「登出所有地方」會撤銷這個帳號全部登入，不能連帶登出其他測試共用的帳號。
test("那一處重新登入之後，留下的舊卡不能再把別處登出", async ({ browser, playwright }, info) => {
  const { email } = await newSoulAccount(await adminLogin(), "stale-card", ["StaleCardSoul"]);
  const first = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const second = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const outsider = await playwright.request.newContext();
  try {
    const a = await first.newPage();
    const b = await second.newPage();
    await loginInBrowser(a, email, PASSWORD);
    await loginInBrowser(b, email, PASSWORD);
    const old = await refreshCookie(first);
    expect(old).toBeTruthy();
    // 同一個瀏覽器重新登入：帶著原本的 cookie，後端換掉那處原本那筆，舊卡作廢
    const relogin = await first.request.post(`${API_ORIGIN}/v1/auth/login`, {
      data: { email, password: PASSWORD },
    });
    expect(relogin.ok()).toBe(true);
    expect(await refreshCookie(first)).not.toBe(old);

    for (const path of ["/v1/auth/logout", "/v1/auth/logout/all"]) {
      const logout = await outsider.post(`${API_ORIGIN}${path}`, {
        headers: { cookie: `${REFRESH_COOKIE}=${old}` },
      });
      expect(logout.ok()).toBe(true);
      expect(await logout.json()).toEqual({ message: "Logged out", revoked: false });
    }

    await reloadStillLoggedIn(b);
    await reloadStillLoggedIn(a);
    await shot(b, info, "other-browser-after-stale-logout");
  } finally {
    await outsider.dispose();
    await first.close();
    await second.close();
  }
});

// 登出後馬上在同一頁換帳號（ADR-0144 2026-12-17 修訂）：上一個帳號還沒回來的請求帶著已登出的卡，晚到的 401
// 以前會讓前端替「現在的登入」續期；那時登出的回應剛好較晚到、把續期 cookie 清掉的話，剛登入的人就被踢回登入頁。
test("登出後換帳號：上一個帳號晚到的 401 不會把新登入踢出去", async ({ page, context }, info) => {
  const admin = await adminLogin();
  const first = await newSoulAccount(admin, "late-401-first", ["LateFirstSoul"]);
  const second = await newSoulAccount(admin, "late-401-second", ["LateSecondSoul"]);
  await loginInBrowser(page, first.email, PASSWORD);

  let release!: () => void;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  let firstCard: string | undefined;
  await page.route(PROJECT_LIST_URL, async (route) => {
    const card = route.request().headers()["authorization"];
    firstCard ??= card;
    if (card && card === firstCard) await released;
    await route.continue();
  });
  await reloadStillLoggedIn(page);
  await expect.poll(() => firstCard).toBeTruthy();
  await logOut(page);
  await submitLogin(page, second.email, PASSWORD);

  await context.clearCookies({ name: REFRESH_COOKIE }); // 登出的回應比登入晚到時的樣子
  const sentAfterRelease: string[] = [];
  page.on("request", (request) => sentAfterRelease.push(new URL(request.url()).pathname));
  const late = page.waitForResponse((response) => response.url().endsWith("/v1/ui/projects/list") && response.status() === 401);
  release();
  await late;
  // 被踢出去的話幾秒內就會出現登入頁；沒有的話新登入照樣能聊
  await expect(page.getByPlaceholder("Password").waitFor({ timeout: 3_000 })).rejects.toThrow();
  await selectSoul(page, "LateSecondSoul");
  await sendMessage(page, "換了帳號之後的一則");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();
  expect(new URL(page.url()).pathname).not.toContain("login");
  expect(sentAfterRelease).not.toContain("/v1/auth/refresh");
  expect(sentAfterRelease).not.toContain("/v1/ui/projects/list");
  await shot(page, info, "second-account-stays");
});

import { expect, test, type BrowserContext } from "@playwright/test";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { API_ORIGIN, LOOPBACK, WEB_ORIGIN } from "./lib/constants";
import { WITHOUT_SERVE_HEADERS } from "./lib/static_web";
import { composer, loginInBrowser, shot } from "./lib/ui";

const REFRESH_COOKIE = "refresh_token";

// ui-origin（ADR-0337）：同一台電腦其他埠的網頁（開發伺服器、下載來的網頁專案、代理人起的預覽頁）
// 和 Touka 算同站，瀏覽器會幫它帶上登入用的 cookie。以前它能續期讀到登入卡；現在後端只信任
// Touka 自己的網頁：讀不到卡、換不掉續期卡、不能把人登出。把 Touka 框起來時，正式網頁的標頭（serve.json）
// 讓瀏覽器直接擋下；不經過 serve 的開發模式（這裡用 WITHOUT_SERVE_HEADERS 模擬）只看到 FrameGuard 的一行提示。

interface OtherPortPage {
  origin: string;
  close: () => Promise<void>;
}

/** 隨機埠的小網頁，主機名稱和後端相同（cookie 掛在主機名稱上；換成 localhost 就是跨站，cookie 根本不會送）。 */
async function startOtherPortPage(): Promise<OtherPortPage> {
  const server = http.createServer((_req, res) => {
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    res.writeHead(200).end("<!doctype html><title>other port</title><p>other port</p>");
  });
  await new Promise<void>((resolve) => server.listen(0, LOOPBACK, resolve));
  const { port } = server.address() as AddressInfo;
  return {
    origin: `http://${LOOPBACK}:${port}`,
    close: () => new Promise((resolve) => {
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}

async function refreshCookie(context: BrowserContext): Promise<string | undefined> {
  return (await context.cookies()).find((cookie) => cookie.name === REFRESH_COOKIE)?.value;
}

test("同一台電腦其他埠的網頁拿不到登入卡，也不能經由後端換卡或登出", async ({ browser }, info) => {
  // 用自己的帳號：萬一擋不住登出所有地方，也不會把其他測試的登入一起登出
  const { email } = await newSoulAccount(await adminLogin(), "other-port", ["OtherPortSoul"]);
  const other = await startOtherPortPage();
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    expect(new URL(other.origin).hostname).toBe(new URL(API_ORIGIN).hostname);
    const touka = await context.newPage();
    await loginInBrowser(touka, email, PASSWORD);

    // Touka 那一頁到最後才重新載入：每次載入都會續期換卡，比對前不能動它
    const otherPage = await context.newPage();
    await otherPage.goto(other.origin);
    const before = await refreshCookie(context);
    expect(before).toBeTruthy();

    const read = await otherPage.evaluate(async (api) => {
      try {
        // eslint-disable-next-line no-restricted-globals -- 扮演其他埠的網頁，在那個網頁裡直接打後端
        const response = await fetch(`${api}/v1/auth/refresh`, { method: "POST", credentials: "include" });
        return { readable: true, body: await response.text() };
      } catch {
        return { readable: false, body: "" };
      }
    }, API_ORIGIN);
    expect(read.readable).toBe(false);
    expect(read.body).not.toContain("access_token");

    // 看不到回應也照樣送得出去的請求：後端要先查來源，不能換卡、不能登出
    await otherPage.evaluate(async (api) => {
      for (const path of ["/v1/auth/refresh", "/v1/auth/logout/all", "/v1/auth/logout"]) {
        // eslint-disable-next-line no-restricted-globals -- 扮演其他埠的網頁，在那個網頁裡直接打後端
        await fetch(`${api}${path}`, { method: "POST", mode: "no-cors", credentials: "include" });
      }
    }, API_ORIGIN);
    expect(await refreshCookie(context)).toBe(before);

    // 把 Touka 框起來：正式網頁被瀏覽器擋下，開發模式只顯示提示；都不連後端（不續期，所以卡還是同一張）
    const frameTouka = (id: string, src: string) => otherPage.evaluate(([frameId, web]) => {
      const frame = document.createElement("iframe");
      frame.id = frameId;
      frame.src = web;
      frame.width = "900";
      frame.height = "600";
      document.body.appendChild(frame);
    }, [id, src] as const);
    const frameUrl = async (id: string) => (await (await otherPage.locator(`#${id}`).elementHandle())?.contentFrame())?.url();

    // 正式網頁（serve.json 的 X-Frame-Options 與 frame-ancestors）：瀏覽器直接擋下，框裡是錯誤頁、什麼都沒掛上
    await frameTouka("touka", WEB_ORIGIN);
    await expect.poll(() => frameUrl("touka"), { timeout: 30_000 }).toContain("chrome-error://");
    await expect(otherPage.frameLocator("#touka").getByRole("textbox")).toHaveCount(0);
    await shot(otherPage, info, "framed-touka-blocked");
    expect(await refreshCookie(context)).toBe(before);

    // 不經過 serve（開發模式）：網頁最外層的 FrameGuard 只顯示一行提示，底下什麼都不掛上、不續期
    await frameTouka("touka-dev", `${WEB_ORIGIN}/?${WITHOUT_SERVE_HEADERS}`);
    const framed = otherPage.frameLocator("#touka-dev");
    // Next 每頁另有一個 role="alert" 的換頁播報元素（空的），所以用文字挑出 FrameGuard 的提示
    await expect(framed.getByRole("alert").filter({ hasText: "Touka" })).toBeVisible({ timeout: 30_000 });
    // 已登入的 Touka 沒被框住時會出現輸入框；被框時什麼都不掛上
    await expect(framed.getByRole("textbox")).toHaveCount(0);
    await shot(otherPage, info, "framed-touka");
    expect(await refreshCookie(context)).toBe(before);

    // 最後才重新整理 Touka：仍是登入狀態，沒被當成偷卡
    await touka.reload();
    await composer(touka).waitFor({ timeout: 30_000 });
    expect(new URL(touka.url()).pathname).not.toContain("login");
    await shot(touka, info, "still-logged-in");
  } finally {
    await context.close();
    await other.close();
  }
});

/**
 * 網頁和後端都在這台電腦、只是一邊寫 localhost、一邊寫 127.0.0.1 時，網頁換成後端的名字（login-refresh）。
 *
 * 瀏覽器把兩個名字當成不同網站，後端給的續期 cookie（SameSite=Lax）存不下，重新整理就登出。
 * 只在這個名字底下生效的後端網址等於建置預設時換（使用者在設定頁改過就不動）。新名字底下的瀏覽器資料
 * 是另一份，那邊另外存過的後端設定會照那邊的生效。換過去的網址帶一次性記號，到了新名字只拿掉記號、
 * 不再換，所以最多換一次、不會來回跳。
 */
import { normalizeProxyUrl } from "./connections";
import { CSRF_LOOPBACK_HOSTS } from "./loopback";

export const LOOPBACK_REDIRECT_MARKER = "touka_loopback";

const MARKER_PARAM = `${LOOPBACK_REDIRECT_MARKER}=1`;
const WEB_PROTOCOLS: ReadonlySet<string> = new Set(["http:", "https:"]);
// 只在 localhost 與 127.0.0.1 之間換；`[::1]` 不換（後端名單也信任它，換名字只處理這兩種常見寫法）。
const SWITCHABLE_HOSTS: ReadonlySet<string> = new Set(CSRF_LOOPBACK_HOSTS);

function parseUrl(value: string): URL | null {
  try {
    return new URL(value);
  } catch {
    return null;
  }
}

// 查詢字串照原樣切開，不經 URLSearchParams，免得其他參數被重新編碼。
function queryParts(url: URL): string[] {
  return url.search ? url.search.slice(1).split("&") : [];
}

/** 要換到的完整網址；不用換時回 null。 */
export function loopbackRedirectTarget(pageHref: string, activeProxyUrl: string, defaultProxyUrl: string): string | null {
  if (!activeProxyUrl || normalizeProxyUrl(activeProxyUrl) !== normalizeProxyUrl(defaultProxyUrl)) return null;
  const page = parseUrl(pageHref);
  const backend = parseUrl(activeProxyUrl);
  if (!page || !backend || queryParts(page).includes(MARKER_PARAM)) return null;
  if (!WEB_PROTOCOLS.has(page.protocol) || page.protocol !== backend.protocol) return null;
  if (!SWITCHABLE_HOSTS.has(page.hostname) || !SWITCHABLE_HOSTS.has(backend.hostname)) return null;
  if (page.hostname === backend.hostname) return null;
  const target = new URL(page.href);
  target.hostname = backend.hostname;
  target.search = [...queryParts(page), MARKER_PARAM].join("&");
  return target.href;
}

function withoutRedirectMarker(href: string): string | null {
  const url = parseUrl(href);
  const parts = url ? queryParts(url) : [];
  if (!url || !parts.includes(MARKER_PARAM)) return null;
  url.search = parts.filter((part) => part !== MARKER_PARAM).join("&");
  return url.href;
}

export interface PageNavigation {
  href: string;
  /** 換到另一個網址，不留上一頁。 */
  replace(url: string): void;
  /** 只改網址列，不重新載入。 */
  replaceUrl(url: string): void;
}

export function browserNavigation(): PageNavigation {
  return {
    href: window.location.href,
    replace: (url) => window.location.replace(url),
    // 這時 Next.js 還沒接手 history（它在根元件的 effect 才改寫），保留它寫進去的狀態，
    // 否則之後按「上一頁」回到這一筆時路由器不會動。
    replaceUrl: (url) => window.history.replaceState(window.history.state, "", url),
  };
}

/** 登入啟動時呼叫。回 true 代表網頁正要換到後端的名字，呼叫端不要再續期。 */
export function settleLoopbackHost(
  activeProxyUrl: string,
  defaultProxyUrl: string,
  nav: PageNavigation = browserNavigation(),
): boolean {
  const cleaned = withoutRedirectMarker(nav.href);
  if (cleaned) {
    nav.replaceUrl(cleaned);
    return false;
  }
  const target = loopbackRedirectTarget(nav.href, activeProxyUrl, defaultProxyUrl);
  if (!target) return false;
  nav.replace(target);
  return true;
}

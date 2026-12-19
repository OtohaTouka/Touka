import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { API_ORIGIN, CHAT_ROOT, WEB_ORIGIN } from "./constants";

const WEB_ROOT = path.join(CHAT_ROOT, "out");
const MIME: Record<string, string> = {
  ".html": "text/html",
  ".js": "text/javascript",
  ".css": "text/css",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".wasm": "application/wasm",
  ".ico": "image/x-icon",
  ".txt": "text/plain",
};

function resolveFile(urlPath: string): string | null {
  for (const candidate of [urlPath, `${urlPath}.html`, path.posix.join(urlPath, "index.html")]) {
    const file = path.join(WEB_ROOT, candidate);
    const inside = !path.relative(WEB_ROOT, file).startsWith("..");
    if (inside && fs.existsSync(file) && fs.statSync(file).isFile()) return file;
  }
  return null;
}

/** 前端建置時把後端網址寫進打包好的程式；換了埠（或被平常的 next build 蓋掉）就對不上。 */
function builtFor(origin: string): boolean {
  const chunks = path.join(WEB_ROOT, "_next", "static");
  if (!fs.existsSync(chunks)) return false;
  const pattern = new RegExp(`${origin.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?!\\d)`);
  return fs.readdirSync(chunks, { recursive: true, encoding: "utf8" }).some((entry) => {
    const file = path.join(chunks, entry);
    return entry.endsWith(".js") && pattern.test(fs.readFileSync(file, "utf8"));
  });
}

/**
 * 正式映像的 `serve` 照 `public/serve.json` 給每個回應加的標頭（ADR-0337；frame-src 見它的 2026-12-08 修訂）。
 * 這裡照樣加，實際驗證才是在正式的標頭下跑。只照搬得了「一條 `source: "**"` 的標頭」與「不列出資料夾」：
 * serve.json 多了別的設定（針對路徑的標頭、rewrites、cleanUrls…）就直接報錯，要先教這裡照做，
 * 免得實際驗證又和正式網頁不一樣。
 */
function servedHeaders(): ReadonlyArray<readonly [string, string]> {
  const config = JSON.parse(fs.readFileSync(path.join(CHAT_ROOT, "public", "serve.json"), "utf8")) as Record<string, unknown>;
  const rules = config.headers as Array<{ source?: unknown; headers?: unknown }> | undefined;
  const others = Object.keys(config).filter((key) => key !== "headers" && key !== "directoryListing");
  const [rule] = Array.isArray(rules) ? rules : [];
  const fields = Array.isArray(rule?.headers) ? (rule.headers as Array<Record<string, unknown>>) : null;
  if (others.length || config.directoryListing !== false || !Array.isArray(rules) || rules.length !== 1 || rule.source !== "**" || !fields
    || fields.some((h) => Object.keys(h).sort().join() !== "key,value" || typeof h.key !== "string" || typeof h.value !== "string")) {
    throw new Error("public/serve.json has settings static_web.ts does not copy; teach it before relying on them in e2e");
  }
  return fields.map((header) => [header.key as string, header.value as string] as const);
}

/**
 * 網址帶這個查詢參數時，那一次回應不加 serve.json 的標頭：模擬不經過 serve 的開發模式（`npm run dev`），
 * 給 other-port.spec.ts 驗頁面端的 FrameGuard。只有實際驗證的網頁伺服器認得它。
 */
export const WITHOUT_SERVE_HEADERS = "serve-headers=off";

/** 送打包好的正式版畫面（`out/`），不是開發模式。 */
export function createStaticWeb(): http.Server {
  if (!fs.existsSync(path.join(WEB_ROOT, "index.html"))) {
    throw new Error(`${WEB_ROOT} has no build; run npm run test:e2e:real (it builds first)`);
  }
  if (!builtFor(API_ORIGIN)) {
    throw new Error(`${WEB_ROOT} was not built for ${API_ORIGIN}; rebuild with the same E2E_REAL_PORT_BASE`);
  }
  const headers = servedHeaders();
  return http.createServer((req, res) => {
    const url = new URL(req.url ?? "/", WEB_ORIGIN);
    if (url.search.slice(1) !== WITHOUT_SERVE_HEADERS) for (const [key, value] of headers) res.setHeader(key, value);
    const file = resolveFile(decodeURIComponent(url.pathname));
    // 找不到時和 serve 一樣送 404 的網頁
    res.statusCode = file ? 200 : 404;
    const served = file ?? path.join(WEB_ROOT, "404.html");
    res.setHeader("content-type", MIME[path.extname(served)] ?? "application/octet-stream");
    fs.createReadStream(served).pipe(res);
  });
}

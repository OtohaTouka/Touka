// @vitest-environment node
/**
 * public/serve.json（ADR-0337）：正式映像與 Owner 的 Docker 用 `serve -s out` 送網頁，
 * 這份設定讓每個回應都帶「不准被框住」的標頭，以及「頁面裡的框不能換到任何網址」（frame-src，
 * ADR-0337 2026-12-08 修訂：成品框自己換頁帶不出資料；成品與流程圖的框都是 srcdoc，不受影響）。
 * 實際驗證的網頁伺服器（e2e-real/lib/static_web.ts）照這份加同樣的標頭。
 *
 * `serve` 啟動時用 Ajv 檢查設定，格式不對就結束行程，網頁容器會一直重啟；實際驗證的網頁伺服器
 * 不經過 serve，所以這裡用 serve 自己載入的那份 Ajv 與 schema、同樣的選項檢查。
 */
import { describe, it, expect } from 'vitest';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const chatRoot = fileURLToPath(new URL('../..', import.meta.url));
// 從 serve 自己的位置解析依賴，和 serve 執行時拿到的是同一份
const fromServe = createRequire(path.join(chatRoot, 'node_modules', 'serve', 'package.json'));
const ajvModule = fromServe('ajv');
const Ajv = ajvModule.default ?? ajvModule;
const schema = fromServe('@zeit/schemas/deployment/config-static.js');

const config = JSON.parse(readFileSync(path.join(chatRoot, 'public', 'serve.json'), 'utf8'));

describe('public/serve.json', () => {
    it('通過 serve 自己的格式檢查（寫錯會讓網頁容器起不來）', () => {
        const validate = new Ajv({ allowUnionTypes: true }).compile(schema);
        // serve 檢查前會補上 public（送出的資料夾）
        const ok = validate({ ...config, public: 'out' });
        expect(validate.errors ?? []).toEqual([]);
        expect(ok).toBe(true);
    });

    it('所有回應都帶不准框住、框不能換網址的標頭', () => {
        const rule = config.headers.find((entry: { source: string }) => entry.source === '**');
        expect(rule).toBeDefined();
        const headers = Object.fromEntries(
            rule.headers.map((h: { key: string; value: string }) => [h.key.toLowerCase(), h.value]),
        );
        expect(headers['x-frame-options']).toBe('DENY');
        expect(headers['content-security-policy']).toBe("frame-ancestors 'none'; frame-src 'none'");
    });
});

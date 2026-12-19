// @vitest-environment node
/**
 * public/serve.json（ADR-0337）：正式映像與 Owner 的 Docker 用 `serve out` 送網頁，
 * 這份設定讓每個回應都帶「不准被框住」的標頭，以及「頁面裡的框不能換到任何網址」（frame-src，
 * ADR-0337 2026-12-08 修訂：成品框自己換頁帶不出資料；成品與流程圖的框都是 srcdoc，不受影響）。
 * 實際驗證的網頁伺服器（e2e-real/lib/static_web.ts）照這份加同樣的標頭。
 *
 * `serve` 啟動時用 Ajv 檢查設定，格式不對就結束行程，網頁容器會一直重啟；實際驗證的網頁伺服器
 * 不經過 serve，所以這裡用 serve 自己載入的那份 Ajv 與 schema、同樣的選項檢查。
 */
import { afterAll, beforeAll, describe, it, expect } from 'vitest';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { createRequire } from 'node:module';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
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

// 每個網址要拿到自己的頁面：映像曾經帶 `-s`（所有網址都給首頁），重新整理登入頁就卡在空的聊天頁。
describe('正式網頁伺服器送的頁面', () => {
    const handler = fromServe('serve-handler');
    const command = /^CMD (\[.*\])$/m.exec(readFileSync(path.join(chatRoot, 'Dockerfile.prod'), 'utf8'))?.[1];
    // 啟動指令換成認不得的寫法時，JSON.parse 直接丟錯，不當成「沒有 -s」
    const single = (JSON.parse(command ?? '') as string[]).some((arg) => arg === '-s' || arg === '--single');
    const root = mkdtempSync(path.join(tmpdir(), 'touka-serve-'));
    let server: http.Server;

    beforeAll(async () => {
        for (const name of ['login', '_next']) mkdirSync(path.join(root, name)); // 匯出時每一頁都有同名資料夾
        for (const name of ['index', 'login', '404']) writeFileSync(path.join(root, `${name}.html`), `page:${name}`);
        // serve 收到 `-s` 時就是把這一條加在 serve.json 自己的 rewrites 前面
        const rewrites = [...(single ? [{ source: '**', destination: '/index.html' }] : []), ...(config.rewrites ?? [])];
        server = http.createServer((req, res) => handler(req, res, { ...config, rewrites, public: root }));
        await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
    });
    afterAll(() => {
        server.close();
        rmSync(root, { recursive: true, force: true });
    });

    it.each([
        ['/', 200, 'page:index'],
        ['/login', 200, 'page:login'],
        ['/no-such-page', 404, 'page:404'],
        ['/_next/', 404, 'page:404'], // 不列出資料夾裡有哪些檔案
    ])('%s', async (url, status, body) => {
        const res = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}${url}`);
        expect([res.status, await res.text()]).toEqual([status, body]);
        expect(res.headers.get('x-frame-options')).toBe('DENY');
    });
});

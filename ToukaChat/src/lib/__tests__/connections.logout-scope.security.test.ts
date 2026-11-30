/**
 * 兩種登出（ADR-0336）：只登出這裡（logoutTouka 預設）、登出所有地方（換後端用 logoutTouka 的
 * 'everywhere'；選單用 logoutEverywhereTouka）。只有 fetch 是假的；localStorage 用測試環境的記憶體版本。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  LOGOUT_EVERYWHERE_TIMEOUT_MS,
  clearAccessToken,
  getAccessToken,
  logoutEverywhereTouka,
  logoutTouka,
  refreshAccessToken,
  setAccessToken,
} from '../connections';
import type { Connection } from '../types';

const A = 'http://a.test:8000';
const B = 'http://b.test:9000';
const b64 = (value: object) => btoa(JSON.stringify(value)).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_');
const jwt = (sub: string) => `${b64({ alg: 'none' })}.${b64({ type: 'access', sub, exp: 4_000_000_000 })}.sig`;
const CARD = jwt('u1');
const OTHER_CARD = jwt('u2');
const proxy = (url: string) =>
  ({ id: 'proxy', name: 'proxy', url, provider: 'proxy', protocol: 'openai', enabled: true, apiKey: '' } as Connection);
const useLocal = (url: string) => window.localStorage.setItem('touka_connections', JSON.stringify([proxy(url)]));
const json = (body: unknown, init: ResponseInit = {}) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' }, ...init });

const fetchMock = vi.fn<typeof fetch>();
const sentUrls = () => fetchMock.mock.calls.map(([url]) => String(url));
const sentInit = (index = 0) => fetchMock.mock.calls[index]?.[1];

beforeEach(() => {
  clearAccessToken();
  window.localStorage.clear();
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => json({ message: 'ok', revoked: true }));
  vi.stubGlobal('fetch', fetchMock);
  useLocal(A);
  setAccessToken(CARD);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  clearAccessToken();
});

describe('logoutTouka 的範圍', () => {
  it('預設只登出這裡', async () => {
    await logoutTouka();
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout`]);
    expect(getAccessToken()).toBeNull();
  });

  it("換後端用的 'everywhere'：打登出所有地方，帶卡、cookie 和取消信號", async () => {
    const { signal } = new AbortController();
    await logoutTouka(A, signal, 'everywhere');
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout/all`]);
    expect(sentInit()?.method).toBe('POST');
    expect(sentInit()?.credentials).toBe('include');
    expect(new Headers(sentInit()?.headers).get('Authorization')).toBe(`Bearer ${CARD}`);
    expect(sentInit()?.signal).toBe(signal);
    expect(getAccessToken()).toBeNull();
  });

  it('舊版後端沒有登出所有地方（404）：改打舊的登出；舊版的登出本來就是全部登出', async () => {
    fetchMock.mockImplementation(async (url) =>
      String(url).endsWith('/logout/all') ? new Response('', { status: 404 }) : json({ message: 'ok' }));
    await logoutTouka(A, undefined, 'everywhere');
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout/all`, `${A}/v1/auth/logout`]);
    expect(getAccessToken()).toBeNull();
  });

  it('其他錯誤不改打只登出這裡，本機的卡照樣清', async () => {
    fetchMock.mockImplementation(async () => json({ detail: 'boom' }, { status: 500 }));
    await logoutTouka(A, undefined, 'everywhere');
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout/all`]);
    expect(getAccessToken()).toBeNull();
  });

  it('只登出這裡回 404 不會再打別的', async () => {
    fetchMock.mockImplementation(async () => new Response('', { status: 404 }));
    await logoutTouka();
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout`]);
  });

  it('後端連不上也清本機的卡，不丟錯', async () => {
    fetchMock.mockImplementation(async () => { throw new TypeError('Failed to fetch'); });
    await expect(logoutTouka(A, undefined, 'everywhere')).resolves.toBeUndefined();
    expect(getAccessToken()).toBeNull();
  });
});

describe('logoutEverywhereTouka', () => {
  it('打登出所有地方、帶卡與 cookie、有逾時；成功就清卡', async () => {
    const timeout = vi.spyOn(AbortSignal, 'timeout');
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'revoked', cleared: true });
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout/all`]);
    expect(sentInit()?.method).toBe('POST');
    expect(sentInit()?.credentials).toBe('include');
    expect(new Headers(sentInit()?.headers).get('Authorization')).toBe(`Bearer ${CARD}`);
    expect(timeout).toHaveBeenCalledWith(LOGOUT_EVERYWHERE_TIMEOUT_MS);
    expect(sentInit()?.signal).toBe(timeout.mock.results[0].value);
    expect(getAccessToken()).toBeNull();
  });

  it('這處本來就失效（revoked: false）：回 stale，也清卡', async () => {
    fetchMock.mockImplementation(async () => json({ message: 'ok', revoked: false }));
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'stale', cleared: true });
    expect(getAccessToken()).toBeNull();
  });

  it.each([
    ['後端錯誤', () => json({ detail: 'boom' }, { status: 500 })],
    ['舊版後端沒有這個端點', () => new Response('', { status: 404 })],
    ['回應不是 JSON', () => new Response('<html>', { status: 200 })],
    ['少了 revoked', () => json({ message: 'ok' })],
    ['revoked 不是布林', () => json({ message: 'ok', revoked: 'yes' })],
  ])('%s：回 failed，卡留著讓使用者再試', async (_name, answer) => {
    fetchMock.mockImplementation(async () => answer());
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'failed', cleared: false });
    expect(getAccessToken()).toBe(CARD);
  });

  it('連不上：回 failed，卡留著', async () => {
    fetchMock.mockImplementation(async () => { throw new TypeError('Failed to fetch'); });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'failed', cleared: false });
    expect(getAccessToken()).toBe(CARD);
  });

  it.each(['TimeoutError', 'AbortError'])('送出後 %s：不確定後端有沒有處理，回 uncertain，卡留著', async (name) => {
    fetchMock.mockImplementation(async () => { throw new DOMException('stopped', name); });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'uncertain', cleared: false });
    expect(getAccessToken()).toBe(CARD);
  });

  it.each(['TimeoutError', 'AbortError'])('收到狀態碼後讀內容時才 %s：後端可能已處理完，回 uncertain，卡留著', async (name) => {
    fetchMock.mockImplementation(async () => {
      const res = new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
      vi.spyOn(res, 'json').mockRejectedValue(new DOMException('stopped', name));
      return res;
    });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'uncertain', cleared: false });
    expect(getAccessToken()).toBe(CARD);
  });

  it('算認證端點：卡快過期也不先續期，被拒也不續期重送', async () => {
    const expired = `${b64({ alg: 'none' })}.${b64({ type: 'access', sub: 'u1', exp: 1 })}.sig`;
    setAccessToken(expired);
    fetchMock.mockImplementation(async () => json({ detail: 'no' }, { status: 401 }));
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'failed', cleared: false });
    expect(sentUrls()).toEqual([`${A}/v1/auth/logout/all`]);
    expect(getAccessToken()).toBe(expired);
  });

  it('送出中同一個帳號續期換了卡：照樣清卡（後端先換卡、再撤銷全部，新卡也已失效）', async () => {
    const renewed = `${b64({ alg: 'none' })}.${b64({ type: 'access', sub: 'u1', exp: 4_000_000_001 })}.sig`;
    fetchMock.mockImplementation(async (url) => {
      if (String(url).endsWith('/v1/auth/refresh')) return json({ access_token: renewed, token_type: 'bearer' });
      await refreshAccessToken(A);
      expect(getAccessToken()).toBe(renewed);
      return json({ message: 'ok', revoked: true });
    });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'revoked', cleared: true });
    expect(getAccessToken()).toBeNull();
  });

  it('送出中重新登入：成功也不清掉新的卡', async () => {
    fetchMock.mockImplementation(async () => {
      setAccessToken(OTHER_CARD);
      return json({ message: 'ok', revoked: true });
    });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'revoked', cleared: false });
    expect(getAccessToken()).toBe(OTHER_CARD);
  });

  it('送出中換了後端：不動換過去之後的狀態', async () => {
    fetchMock.mockImplementation(async () => {
      useLocal(B);
      return json({ message: 'ok', revoked: true });
    });
    await expect(logoutEverywhereTouka()).resolves.toEqual({ outcome: 'revoked', cleared: false });
    expect(getAccessToken()).toBe(CARD);
  });
});

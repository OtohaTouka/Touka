/**
 * 離開超過 1 小時才回來，登入憑證多半過期了：`fetchTouka` 會先續期，那一段不看中止（ADR-0374 決定 23）。
 * 這裡用真的 `connections`，只換掉網路：續期卡住也是 20 秒後就說不知道，續期後來好了也不會補送。
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import { clearAccessToken, getActiveProxyUrl, setAccessToken } from '@/lib/connections';
import { getSystemEpoch } from '@/lib/time_utils';
import { useAwayPermit, type OpenResult } from '../useAwayPermit';

vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));

const PERMIT = {
  goal: 'g', max_total_usd: 3, max_rounds: 200, spent_usd: 0, opened_at: 400, expires_at: 43_600,
  ended_at: null, ended_reason: null, expires_in_seconds: 43_200,
};
const card = (seconds: number) => {
  const exp = Math.floor(getSystemEpoch() / 1000) + seconds;
  return `h.${btoa(JSON.stringify({ sub: 'u1', type: 'access', exp }))}.s`;
};
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
const settle = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const sent: { call: string; type: string | null }[] = [];
let renewed: (response: Response) => void = () => {};

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(AbortSignal, 'timeout').mockImplementation((ms) => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(new DOMException('timed out', 'TimeoutError')), ms);
    return controller.signal;
  });
  sent.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (init.signal?.aborted) throw init.signal.reason;
    if (url.endsWith('/auth/refresh')) return new Promise<Response>(resolve => { renewed = resolve; });
    sent.push({ call: `${init.method ?? 'GET'} ${url.replace(/^.*\/v1/, '/v1')}`, type: new Headers(init.headers).get('Content-Type') });
    return json({ blocked_reason: 'already_open', maximum_usd: 5, permit: PERMIT });
  }));
  usePresenceTurns.setState({ turns: {} });
  act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 0, touch: 1 }));
});
afterEach(() => { clearAccessToken(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); });

it('續期卡住：20 秒後許可標成讀不到，按「開始」也不會一直停在開啟中；之後續期好了，那一次不會補送', async () => {
  setAccessToken(card(3600), getActiveProxyUrl());
  const { result } = renderHook(() => useAwayPermit('s1', 'r1'));
  await settle(0);
  expect(result.current).toMatchObject({ failed: false, status: { permit: PERMIT } });

  setAccessToken(card(-60), getActiveProxyUrl()); // 過期了
  await settle(2_000 + 20_000);
  expect(result.current).toMatchObject({ failed: true, status: { permit: PERMIT } });

  let got: OpenResult | null = null;
  const request = { goal: 'x', max_total_usd: 1, hours: 1, max_rounds: 1 };
  act(() => { void result.current.open(request).then((answer) => { got = answer; }); });
  await settle(40_000); // 開啟 20 秒，重讀再 20 秒
  expect(got).toEqual({ opened: false, unsure: true, late: true });

  await act(async () => { renewed(json({ access_token: card(3600) })); });
  await settle(30_000);
  expect(result.current.failed).toBe(false);
  const posts = () => sent.filter(({ call }) => call.startsWith('POST'));
  expect(posts()).toEqual([]);
  await act(async () => { await result.current.open(request); }); // 再按一次就送得出去
  expect(posts()).toEqual([{ call: 'POST /v1/ui/sessions/s1/away-permit?stream_id=st-1', type: 'application/json' }]);
});

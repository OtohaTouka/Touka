/**
 * 離開許可的開與結束（ADR-0374）：伺服器明白拒絕（4xx）一律不是開成功；出錯或沒有回音才重讀一次、
 * 絕不自動重送，而且要讀到「我送的那一張」才算；不知道結果時記下來，後來讀到就知道開成了。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import type { AwayPermitStatus, AwayPermitView } from '@/lib/types';
import { useAwayPermit, type OpenResult } from '../useAwayPermit';

const { fetchTouka, scope } = vi.hoisted(() => ({ fetchTouka: vi.fn(), scope: { proxyOrigin: 'http://proxy' } }));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));

const REQUEST = { goal: '可以跑測試', max_total_usd: 3, hours: 12, max_rounds: 200 };
const view = (over: Partial<AwayPermitView> = {}): AwayPermitView => ({
  goal: REQUEST.goal, max_total_usd: 3, max_rounds: 200, spent_usd: 0, opened_at: 200, expires_at: 43_400,
  ended_at: null, ended_reason: null, expires_in_seconds: 43_200, ...over,
});
const OLD = view({ opened_at: 100, ended_at: 150, ended_reason: 'closed', expires_in_seconds: 0 });
const status = (permit: AwayPermitView | null, over: Partial<AwayPermitStatus> = {}): AwayPermitStatus => ({
  blocked_reason: permit && permit.ended_at === null ? 'already_open' : null, maximum_usd: 5, permit, ...over,
});
const reply = (code: number, body: unknown = {}) => new Response(JSON.stringify(body), { status: code });
const refusal = (code: string, extra: object = {}) => ({ detail: { code, id: 1, ...extra } });

/** 伺服器現在的狀態；`null`＝讀不到。`post` 是下一次開的回應。 */
const server = { now: null as AwayPermitStatus | null, post: async (): Promise<Response> => reply(500) };
const posts = () => fetchTouka.mock.calls.filter(([, , init]) => init.method === 'POST');
const settle = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

async function mount(first: AwayPermitStatus = status(OLD)) {
  server.now = first;
  const view = renderHook(() => useAwayPermit('s1', 'r1'));
  await settle();
  return view.result;
}
async function open(result: Awaited<ReturnType<typeof mount>>): Promise<OpenResult> {
  let got: OpenResult = { opened: false };
  await act(async () => { got = await result.current.open(REQUEST); });
  return got;
}

describe('useAwayPermit', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchTouka.mockReset();
    fetchTouka.mockImplementation(async (_origin: string, _path: string, init: RequestInit) => {
      if (init.method === 'POST') return server.post();
      if (init.method === 'DELETE') { server.now = status(OLD); return reply(200, { status: 'success' }); }
      return server.now ? reply(200, server.now) : reply(503);
    });
    server.post = async () => reply(500);
    usePresenceTurns.setState({ turns: {} });
    act(() => applyPresenceTouch('s1', 'st 1', { lapseInSeconds: 3600, touch: 4 }));
  });
  afterEach(() => vi.useRealTimers());

  it('送到這段對話、指名這一輪；開成功就先放回來的那張，重讀失敗也看得到；不自己改在場倒數', async () => {
    const result = await mount();
    server.post = async () => { server.now = null; return reply(201, view()); };
    await expect(open(result)).resolves.toEqual({ opened: true });
    const [origin, path, init] = posts()[0];
    expect([origin, path]).toEqual(['http://proxy', '/v1/ui/sessions/s1/away-permit?stream_id=st%201']);
    expect(JSON.parse(init.body)).toEqual(REQUEST);
    expect(init.headers).toEqual({ 'Content-Type': 'application/json' });
    await settle();
    expect(result.current.status).toMatchObject({ permit: view(), maximum_usd: 5 });
    expect(result.current.failed).toBe(true);
    expect(usePresenceTurns.getState().turns.s1).toMatchObject({ touch: 4, streamId: 'st 1' });
  });

  it('沒有正在回覆的一輪：不送', async () => {
    const result = await mount();
    act(() => usePresenceTurns.setState({ turns: {} }));
    await expect(open(result)).resolves.toEqual({ opened: false, reason: 'no_active_turn' });
    expect(posts()).toHaveLength(0);
  });

  it.each([
    ['別人那張的目標不同', view({ goal: '別的', opened_at: 300 })],
    ['別人那張剛好一樣', view({ opened_at: 300 })],
  ])('409 已經有一張（%s）：不是開成功，帶回原因，狀態換成現有那張', async (_name, theirs) => {
    const result = await mount();
    server.post = async () => {
      server.now = status(theirs);
      return reply(409, refusal('AWAY_PERMIT_NOT_USABLE', { reason: 'already_open' }));
    };
    await expect(open(result)).resolves.toEqual({
      opened: false, code: 'AWAY_PERMIT_NOT_USABLE', reason: 'already_open',
    });
    expect(result.current.status?.permit).toEqual(theirs);
    expect(result.current.landed).toBe(false);
  });

  it.each([
    [403, 'AWAY_PERMIT_NOT_ALLOWED'], [422, 'AWAY_PERMIT_OVER_MAXIMUM'], [422, 'VALIDATION_ERROR'], [404, 'STREAM_NOT_FOUND'],
  ])('%i %s：不是開成功，只送一次', async (code, name) => {
    const result = await mount();
    server.post = async () => { server.now = status(view()); return reply(code, refusal(name)); };
    await expect(open(result)).resolves.toMatchObject({ opened: false, code: name });
    expect(result.current.landed).toBe(false);
    expect(posts()).toHaveLength(1);
  });

  const lost = {
    '500': async () => reply(500),
    沒有回音: async () => { throw new Error('offline'); },
    回應讀不完整: async () => new Response('{"goal":', { status: 201 }),
  };
  it.each(Object.entries(lost))('%s，重讀讀到我送的那一張：開成功，而且只送一次', async (_name, answer) => {
    const result = await mount();
    server.post = async () => { server.now = status(view()); return answer(); };
    await expect(open(result)).resolves.toEqual({ opened: true });
    expect(posts()).toHaveLength(1);
  });

  it.each([
    ['沒有新的', status(OLD)],
    ['別人開的（目標不同）', status(view({ goal: '別的' }))],
    ['別人開的（總額不同）', status(view({ max_total_usd: 4 }))],
    ['我那張已經結束', status(view({ ended_at: 201, ended_reason: 'stopped' }))],
  ])('出錯後重讀，讀到的是%s：沒有開成功', async (_name, seen) => {
    const result = await mount();
    server.post = async () => { server.now = seen; return reply(500); };
    await expect(open(result)).resolves.toEqual({ opened: false });
    expect(result.current.landed).toBe(false);
  });

  it('送出前就有的那張（內容剛好一樣、還沒結束）不算我剛送的', async () => {
    const result = await mount(status(view({ opened_at: 100 })));
    await expect(open(result)).resolves.toEqual({ opened: false });
  });

  it('也讀不到：說不確定、不重送；後來讀到我送的那一張，就知道開成了', async () => {
    const result = await mount();
    server.post = async () => { server.now = null; return reply(502); };
    await expect(open(result)).resolves.toEqual({ opened: false, unsure: true });
    expect(result.current).toMatchObject({ failed: true, landed: false });
    server.now = status(view());
    await settle(30_000);
    expect(result.current).toMatchObject({ failed: false, landed: true });
    expect(posts()).toHaveLength(1);
  });

  it('結束：送 DELETE 後重讀；沒結束掉就丟出去，狀態留著', async () => {
    const result = await mount(status(view()));
    await act(async () => { await result.current.end(); });
    expect(fetchTouka).toHaveBeenCalledWith(
      'http://proxy', '/v1/ui/sessions/s1/away-permit', expect.objectContaining({ method: 'DELETE' }),
    );
    expect(result.current.status?.permit).toEqual(OLD);
    fetchTouka.mockImplementation(async () => reply(500));
    await act(async () => { await expect(result.current.end()).rejects.toThrow('500'); });
    expect(result.current.status?.permit).toEqual(OLD);
  });

  it('開著時每 30 秒跟上；沒有開著的就不一直讀', async () => {
    const result = await mount(status(view()));
    server.now = status(view({ spent_usd: 1.5 }));
    await settle(30_000);
    expect(result.current.status?.permit?.spent_usd).toBe(1.5);
    server.now = status(OLD);
    await settle(30_000);
    const reads = fetchTouka.mock.calls.length;
    await settle(120_000);
    expect(fetchTouka).toHaveBeenCalledTimes(reads);
  });
});

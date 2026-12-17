/** 子代理做了什麼的讀取（ADR-0359 PR 3）：打哪個入口、什麼時候重讀與停、換帳號後的舊回應丟掉、讀不到留舊的。 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { loadSubagentOutput, SUBAGENT_RUN_POLL_MS, SUBAGENT_RUN_RETRY_MS, useSubagentRun } from '../useSubagentRun';

const scope = vi.hoisted(() => ({ current: { proxyOrigin: 'http://proxy.test' } as object | null }));
vi.mock('@/lib/connections', () => ({
  fetchTouka: vi.fn(),
  captureRequestScope: () => scope.current,
  isRequestScopeCurrent: (s: unknown) => s !== null && s === scope.current,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

const run = (state: string, steps = 0) => ({
  state, label: 't', outcome: null, started_at: 1, finished_at: null, steps_dropped: 0, notices: [], output_chars: 0,
  steps: Array.from({ length: steps }, (_, i) => ({ id: `s${i}`, tool: 'read', args: {}, status: 'success' })),
});
const answers = (...bodies: unknown[]) => {
  for (const body of bodies) vi.mocked(fetchTouka).mockResolvedValueOnce(new Response(JSON.stringify(body)));
};
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const hidden = (value: boolean) => vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(value ? 'hidden' : 'visible');
const calls = () => vi.mocked(fetchTouka).mock.calls.length;
const show = (open: boolean, running: boolean) =>
  renderHook(({ o, r }) => useSubagentRun('s 1', 'call_1#2', o, r), { initialProps: { o: open, r: running } });

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(fetchTouka).mockReset();
  vi.mocked(logSSOTError).mockReset();
  scope.current = { proxyOrigin: 'http://proxy.test' };
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('useSubagentRun', () => {
  it('沒打開不讀；打開讀一次，編號經過編碼，跑完的不再讀', async () => {
    const { result, rerender } = show(false, false);
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(calls()).toBe(0);
    answers(run('finished', 2));
    rerender({ o: true, r: false });
    await pass(0);
    const [proxy, path, options] = vi.mocked(fetchTouka).mock.calls[0];
    expect([proxy, path]).toEqual(['http://proxy.test', '/v1/ui/sessions/s%201/subagent-run?call_id=call_1%232']);
    expect(options?.requestScope).toBe(scope.current);
    expect(options?.signal).toBeInstanceOf(AbortSignal); // 掛住的讀取會逾時
    expect(result.current.view?.steps).toHaveLength(2);
    await pass(SUBAGENT_RUN_POLL_MS * 3);
    expect(calls()).toBe(1);
  });

  it('還在跑時每 3 秒讀一次；工作狀態說停了，紀錄還寫著在跑就再讀到它寫完', async () => {
    answers(run('running', 1), run('running', 2), run('running', 2), run('finished', 3));
    const { result, rerender } = show(true, true);
    await pass(0);
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(result.current.view?.steps).toHaveLength(2);
    rerender({ o: true, r: false });
    await pass(0);
    expect(result.current.view?.state).toBe('running');
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(result.current.view).toMatchObject({ state: 'finished' });
    await pass(SUBAGENT_RUN_POLL_MS * 3);
    expect(calls()).toBe(4);
  });

  it('分頁看不見時不讀，回來接著讀', async () => {
    hidden(true);
    show(true, true);
    await pass(SUBAGENT_RUN_POLL_MS * 2);
    expect(calls()).toBe(0);
    hidden(false);
    answers(run('running'));
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(calls()).toBe(1);
  });

  it('分頁看不見時打開已經跑完的：回來也讀得到', async () => {
    hidden(true);
    const { result } = show(true, false);
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(calls()).toBe(0);
    hidden(false);
    answers(run('finished', 1));
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(result.current.view?.steps).toHaveLength(1);
  });

  it('排隊時打開、切到別的分頁，回來時已經跑完：讀得到結果', async () => {
    answers(run('none'));
    const { result, rerender } = show(true, true);
    await pass(0);
    expect(result.current.view?.state).toBe('none');
    hidden(true);
    rerender({ o: true, r: false });
    await pass(SUBAGENT_RUN_POLL_MS * 3);
    expect(calls()).toBe(1);
    hidden(false);
    answers(run('finished', 2));
    await pass(SUBAGENT_RUN_POLL_MS);
    expect(result.current.view).toMatchObject({ state: 'finished' });
  });

  it.each(['回應', '失敗'])('讀到一半離開，之後才%s：不再讀', async (kind) => {
    let settle: () => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve, reject) => {
      settle = () => (kind === '回應' ? resolve(new Response(JSON.stringify(run('running')))) : reject(new TypeError('network')));
    }));
    const { unmount } = show(true, true);
    await pass(0);
    unmount();
    await act(async () => { settle(); });
    await pass(SUBAGENT_RUN_RETRY_MS * 5);
    expect(calls()).toBe(1);
    expect(logSSOTError).not.toHaveBeenCalled();
  });

  it('收起來或離開就停', async () => {
    answers(run('running'));
    const { rerender, unmount } = show(true, true);
    await pass(0);
    rerender({ o: false, r: true });
    await pass(SUBAGENT_RUN_POLL_MS * 2);
    expect(calls()).toBe(1);
    unmount();
    await pass(SUBAGENT_RUN_POLL_MS * 2);
    expect(calls()).toBe(1);
  });

  it('讀不到、看不懂：標讀不到，留著上一次的，隔久一點再讀', async () => {
    answers(run('running', 1));
    vi.mocked(fetchTouka).mockResolvedValueOnce(new Response(JSON.stringify(run('running', 9)), { status: 500 }));
    answers({ odd: true }, run('running', 2));
    const { result } = show(true, true);
    await pass(0);
    for (const wait of [SUBAGENT_RUN_POLL_MS, SUBAGENT_RUN_RETRY_MS]) {
      await pass(wait);
      expect(result.current.failed).toBe(true);
      expect(result.current.view?.steps).toHaveLength(1);
    }
    expect(logSSOTError).toHaveBeenCalledTimes(2);
    await pass(SUBAGENT_RUN_RETRY_MS);
    expect(result.current).toMatchObject({ failed: false });
    expect(result.current.view?.steps).toHaveLength(2);
  });

  it('工作狀態說停了、收尾那一讀剛好失敗：會自己再試到讀完', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new TypeError('network'));
    answers(run('finished', 3));
    const { result } = show(true, false);
    await pass(0);
    expect(result.current.failed).toBe(true);
    await pass(SUBAGENT_RUN_RETRY_MS);
    expect(result.current.view?.steps).toHaveLength(3);
    await pass(SUBAGENT_RUN_RETRY_MS * 3);
    expect(calls()).toBe(2);
  });

  it.each([200, 500])('讀的期間換了帳號（回 %i）：回來的結果不用，也不算讀不到', async (status) => {
    let finish: (value: Response) => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { result } = show(true, false);
    await pass(0);
    scope.current = { proxyOrigin: 'http://proxy.test' };
    await act(async () => { finish(new Response(JSON.stringify(run('finished', 1)), { status })); });
    expect(result.current).toEqual({ view: null, failed: false });
  });
});

describe('loadSubagentOutput', () => {
  it('讀全文的入口', async () => {
    const output = { state: 'finished', text: '全文', total_chars: 2, cut: false };
    answers(output);
    await expect(loadSubagentOutput('s1', 'c1')).resolves.toEqual(output);
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/sessions/s1/subagent-run/output?call_id=c1');
  });

  it('讀不到或看不懂就往外丟，沒登入回 null', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(new Response('{}', { status: 500 }));
    await expect(loadSubagentOutput('s1', 'c1')).rejects.toThrow();
    answers({ odd: true });
    await expect(loadSubagentOutput('s1', 'c1')).rejects.toThrow();
    scope.current = null;
    await expect(loadSubagentOutput('s1', 'c1')).resolves.toBeNull();
  });
});

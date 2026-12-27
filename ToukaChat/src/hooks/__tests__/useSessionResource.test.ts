/**
 * 離開許可與「等你回來」清單共用的讀取（ADR-0374）：什麼時候重讀、什麼時候不讀、讀不到時留著舊的、
 * 晚到的舊回應與換過帳號的回應都不寫。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { applyPresenceTouch, clearPresence, usePresenceTurns } from '@/lib/chat/presenceStore';
import { sendToSession, useSessionResource } from '../useSessionResource';

const { fetchTouka, logSSOTError, scope, clock } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), logSSOTError: vi.fn(), clock: { now: 1_800_000_000_000 },
  scope: { now: { proxyOrigin: 'http://proxy' } as { proxyOrigin: string } | null },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope.now, fetchTouka, isRequestScopeCurrent: (seen: unknown) => seen === scope.now,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError }));
vi.mock('@/lib/time_utils', () => ({ getSystemEpoch: () => clock.now }));

interface Data { value: number; live?: boolean }
const isLive = (data: Data) => data.live === true;
const reply = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status });
const answers = (body: Data) => fetchTouka.mockImplementation(async () => reply(200, body));
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
/** 照真的瀏覽器：時間到就中止；假時鐘管不到 `AbortSignal.timeout`，所以換成聽假時鐘的。 */
const fakeTimeout = () => vi.spyOn(AbortSignal, 'timeout').mockImplementation((ms) => {
  const controller = new AbortController();
  setTimeout(() => controller.abort(new DOMException('timed out', 'TimeoutError')), ms);
  return controller.signal;
});
/** 伺服器接了連線就不回；只有請求自己中止才會結束。 */
const hangs = (_origin: string, _path: string, init: RequestInit) => new Promise<Response>((_done, fail) => {
  init.signal?.addEventListener('abort', () => fail(init.signal?.reason));
});
const mount = (revision = 'r1') => renderHook(
  (props: { revision: string }) => useSessionResource<Data>('s 1', 'waiting', props.revision, isLive),
  { initialProps: { revision } },
);

describe('useSessionResource', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchTouka.mockReset();
    logSSOTError.mockReset();
    scope.now = { proxyOrigin: 'http://proxy' };
    usePresenceTurns.setState({ turns: {} });
  });
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

  it('打開就讀這段對話的（編號經過編碼），記下讀到的時間', async () => {
    answers({ value: 1 });
    const { result } = mount();
    expect(result.current).toMatchObject({ data: null, failed: false, readAt: null });
    await pass(0);
    expect(result.current).toMatchObject({ data: { value: 1 }, failed: false, readAt: clock.now });
    expect(fetchTouka).toHaveBeenCalledExactlyOnceWith(
      'http://proxy', '/v1/ui/sessions/s%201/waiting', expect.objectContaining({ cache: 'no-store', nonStreaming: true }),
    );
  });

  it('一輪開始、離開或回來、結束、對話重新讀取：各重讀一次', async () => {
    answers({ value: 1 });
    const { rerender } = mount();
    await pass(0);
    act(() => applyPresenceTouch('s 1', 'st-1', { lapseInSeconds: 3600, touch: 0 }));
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(2);
    act(() => applyPresenceTouch('s 1', 'st-1', { lapseInSeconds: 0, touch: 1 }));
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(3);
    act(() => clearPresence('s 1'));
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(4);
    rerender({ revision: 'r2' });
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(5);
  });

  it('要跟著看的：2 秒後補讀一次，之後每 30 秒；不用跟著看的就不再讀', async () => {
    answers({ value: 1, live: true });
    const live = mount();
    await pass(1_999);
    expect(fetchTouka).toHaveBeenCalledTimes(1);
    await pass(1);
    expect(fetchTouka).toHaveBeenCalledTimes(2);
    await pass(28_000);
    expect(fetchTouka).toHaveBeenCalledTimes(3);
    await pass(30_000);
    expect(fetchTouka).toHaveBeenCalledTimes(4);
    live.unmount();
    await pass(60_000);
    expect(fetchTouka).toHaveBeenCalledTimes(4);

    fetchTouka.mockReset();
    answers({ value: 1 });
    mount();
    await pass(120_000);
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it('分頁看不見時不讀，看得見的那一刻重讀', async () => {
    answers({ value: 1, live: true });
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    mount();
    await pass(60_000);
    expect(fetchTouka).not.toHaveBeenCalled();
    visibility.mockReturnValue('visible');
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it.each([403, 404])('%i：當成沒有，不算讀不到、不記錄、不一直重讀', async (status) => {
    fetchTouka.mockImplementation(async () => reply(status));
    const { result } = mount();
    await pass(60_000);
    expect(result.current).toMatchObject({ data: null, failed: false });
    expect(logSSOTError).not.toHaveBeenCalled();
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it('分頁先看得見、後來切走：不再每 30 秒讀；切回來才讀', async () => {
    answers({ value: 1, live: true });
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    mount();
    await pass(2_000);
    expect(fetchTouka).toHaveBeenCalledTimes(2);
    visibility.mockReturnValue('hidden');
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    await pass(300_000);
    expect(fetchTouka).toHaveBeenCalledTimes(2);
    visibility.mockReturnValue('visible');
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    await pass(0);
    expect(fetchTouka).toHaveBeenCalledTimes(3);
  });

  it('伺服器接了連線卻一直不回：20 秒後標成讀不到，舊的留著；之後回得了就恢復', async () => {
    fakeTimeout();
    fetchTouka.mockResolvedValueOnce(reply(200, { value: 1, live: true }));
    const { result } = mount();
    await pass(0);
    fetchTouka.mockImplementation(hangs);
    await pass(2_000); // 補讀的那一次掛住
    await pass(19_999);
    expect(result.current.failed).toBe(false);
    await pass(1);
    expect(result.current).toMatchObject({ data: { value: 1, live: true }, failed: true });
    expect(logSSOTError).toHaveBeenCalledTimes(1);
    answers({ value: 2 });
    await pass(30_000);
    expect(result.current).toMatchObject({ data: { value: 2 }, failed: false });
  });

  it('登入憑證到期、續期卡住（請求還沒送出去，不看中止）：一樣 20 秒後標成讀不到', async () => {
    fakeTimeout();
    fetchTouka.mockImplementation(() => new Promise<Response>(() => {}));
    const { result } = mount();
    await pass(19_999);
    expect(result.current.failed).toBe(false);
    await pass(1);
    expect(result.current.failed).toBe(true);
    expect(fetchTouka.mock.calls[0][2].signal.aborted).toBe(true); // 續期之後看到已經中止，不會再送
  });

  it('舊的那一次讀失敗得比較晚：後面那次已經讀到，不改成讀不到', async () => {
    fakeTimeout();
    fetchTouka.mockImplementationOnce(hangs);
    const { result, rerender } = mount();
    await pass(10_000);
    answers({ value: 2 });
    rerender({ revision: 'r2' });
    await pass(10_000); // 第一次的 20 秒到了
    expect(fetchTouka).toHaveBeenCalledTimes(2);
    expect(result.current).toMatchObject({ data: { value: 2 }, failed: false });
    expect(logSSOTError).not.toHaveBeenCalled();
  });

  it('讀不到：舊的留著、標記讀不到、只記錄一次；讀到了就恢復', async () => {
    fetchTouka.mockResolvedValueOnce(reply(200, { value: 1 }));
    const { result, rerender } = mount();
    await pass(0);
    fetchTouka.mockImplementation(async () => reply(500));
    clock.now += 5_000;
    rerender({ revision: 'r2' });
    await pass(62_000);
    expect(fetchTouka.mock.calls.length).toBeGreaterThan(3);
    expect(result.current).toMatchObject({ data: { value: 1 }, failed: true, readAt: clock.now - 5_000 });
    expect(logSSOTError).toHaveBeenCalledTimes(1);
    answers({ value: 2 });
    await pass(30_000);
    expect(result.current).toMatchObject({ data: { value: 2 }, failed: false });
  });

  it('晚到的舊回應丟掉；手上放進新的之後，之前發出的讀取也作廢', async () => {
    const waiting: ((response: Response) => void)[] = [];
    fetchTouka.mockImplementation(() => new Promise<Response>(resolve => { waiting.push(resolve); }));
    const { result, rerender } = mount();
    await pass(0);
    rerender({ revision: 'r2' });
    await pass(0);
    await act(async () => { waiting[1](reply(200, { value: 2 })); });
    await act(async () => { waiting[0](reply(200, { value: 1 })); });
    expect(result.current.data).toEqual({ value: 2 });
    rerender({ revision: 'r3' });
    await pass(0);
    act(() => result.current.setData({ value: 9 }));
    await act(async () => { waiting[2](reply(200, { value: 3 })); });
    expect(result.current.data).toEqual({ value: 9 });
  });

  it('等的時候換了帳號或後端：回應不用；沒有帳號就不送', async () => {
    let finish: (response: Response) => void = () => {};
    fetchTouka.mockImplementation(() => new Promise<Response>(resolve => { finish = resolve; }));
    const { result } = mount();
    await pass(0);
    scope.now = { proxyOrigin: 'http://other' };
    await act(async () => { finish(reply(200, { value: 1 })); });
    expect(result.current).toMatchObject({ data: null, failed: false });
    scope.now = null;
    await expect(sendToSession('s1', 'waiting')).resolves.toBeNull();
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it('自己叫它重讀時：讀到回內容、沒有回 null、讀不到回 undefined', async () => {
    answers({ value: 1 });
    const { result } = mount();
    await pass(0);
    const reload = async () => { let got: unknown = 'none'; await act(async () => { got = await result.current.reload(); }); return got; };
    await expect(reload()).resolves.toEqual({ value: 1 });
    fetchTouka.mockResolvedValueOnce(reply(404));
    await expect(reload()).resolves.toBeNull();
    fetchTouka.mockRejectedValueOnce(new Error('offline'));
    await expect(reload()).resolves.toBeUndefined();
  });
});

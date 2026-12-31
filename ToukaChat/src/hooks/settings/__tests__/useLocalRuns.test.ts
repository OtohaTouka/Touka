/**
 * ADR-0353 PR 7b：設定頁讀租約與在跑的程式，以及要求結束、停止——沒收到回覆就說不確定，送完馬上重讀。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

import { fetchTouka } from '@/lib/connections';
import { LOCAL_HELPER_REFRESH_MS } from '../useLocalHelper';
import { LOCAL_BRIDGE_HURRY_MS } from '../useLocalBridgeRead';
import { useLocalLease, type LeaseTold } from '../useLocalLease';
import { useLocalRuns } from '../useLocalRuns';
import type { LocalRunView } from '@/lib/types';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const LEASE = '/v1/local-bridge/lease';
const END = '/v1/local-bridge/lease/end';
const RUNS = '/v1/local-bridge/runs';
const STOP = '/v1/local-bridge/runs/stop';

/** 每個路徑回什麼；`Error` 是連不上。 */
function answer(replies: Record<string, { status?: number; body?: unknown } | Error>) {
    mockFetch.mockImplementation(async (_base: string, path: string) => {
        const reply = replies[path];
        if (reply instanceof Error) throw reply;
        const { status = 200, body = {} } = reply;
        return { ok: status < 400, status, json: async () => body };
    });
}
const calls = (path: string) => mockFetch.mock.calls.filter((call) => call[1] === path);

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.useRealTimers());

describe('useLocalLease', () => {
    const active = { state: 'active', lease_id: 'L1', remaining_seconds: 60 };

    it.each([
        ['小幫手收到了', { body: { status: 'ending' } }, null],
        ['租約換過了', { body: { status: 'changed' } }, 'changed'],
        ['被拒絕', { status: 403 }, 'failed'],
        ['伺服器出錯，不看它寫了什麼', { status: 500, body: { status: 'ending' } }, 'failed'],
        ['連不上', new Error('down'), 'failed'],
    ])('要求結束，%s', async (_name, reply, problem) => {
        answer({ [LEASE]: { body: active }, [END]: reply });
        const { result } = renderHook(() => useLocalLease());
        await waitFor(() => expect(result.current.lease).toEqual({ kind: 'loaded', data: active }));
        await act(() => result.current.end('L1'));
        expect(calls(END)[0][2]).toMatchObject({ method: 'POST', body: JSON.stringify({ lease_id: 'L1' }) });
        expect(result.current.problem).toBe(problem);
        expect(result.current.sending).toBe(false);
        await waitFor(() => expect(calls(LEASE).length).toBe(2)); // 不等 10 秒，馬上重讀
    });

    it('資料夾那邊說租約也開始了：馬上重讀，2 秒後再一次，不讓同一頁說兩句相反的話；沒開始的不重讀', async () => {
        vi.useFakeTimers();
        answer({ [LEASE]: { body: { state: 'none' } } });
        const { result, rerender } = renderHook(({ told }) => useLocalLease(true, told), {
            initialProps: { told: undefined as LeaseTold },
        });
        const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
        await pass(0);
        for (const told of ['waiting', 'not_started', 'already', null] as const) {
            rerender({ told });
            await pass(0);
        }
        expect(calls(LEASE)).toHaveLength(1);
        rerender({ told: 'started' });
        await pass(0);
        expect(calls(LEASE)).toHaveLength(2); // 小幫手下一次輪詢才帶新租約：這次可能還看不到
        answer({ [LEASE]: { body: active } });
        await pass(LOCAL_BRIDGE_HURRY_MS);
        expect(calls(LEASE)).toHaveLength(3);
        expect(result.current.lease).toEqual({ kind: 'loaded', data: active });
        await pass(LOCAL_HELPER_REFRESH_MS - 1);
        expect(calls(LEASE)).toHaveLength(3);
    });

    it.each([
        ['還是那一個', active, 'failed', true],
        ['看不到現在怎麼樣', { state: 'unknown', lease_id: null }, 'failed', true],
        ['換成新的了', { ...active, lease_id: 'L2' }, 'failed', false],
        ['已經在等它結束', { ...active, state: 'ending' }, 'failed', false],
        ['已經結束', { state: 'ended', lease_id: null }, 'failed', false],
        ['結束了還沒存好', { state: 'unsaved', lease_id: null }, 'failed', false],
        ['換成新的了', { ...active, lease_id: 'L2' }, 'changed', true],
        ['沒有租約了', { state: 'none', lease_id: null }, 'changed', false],
    ])('要求結束沒成功，後來%s：該清掉的真的清掉，之後看不到時也不再出現（%j、%s）', async (_name, later, kind, stays) => {
        vi.useFakeTimers();
        const reply = kind === 'failed' ? { status: 502 } : { body: { status: 'changed' } };
        answer({ [LEASE]: { body: active }, [END]: reply });
        const { result } = renderHook(() => useLocalLease());
        await act(() => vi.advanceTimersByTimeAsync(0));
        answer({ [LEASE]: { body: later }, [END]: reply });
        await act(() => result.current.end('L1'));
        await act(() => vi.advanceTimersByTimeAsync(0));
        answer({ [LEASE]: { body: { state: 'unknown', lease_id: null } } });
        await act(() => vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS));
        expect(result.current.lease).toMatchObject({ data: { state: 'unknown' } });
        expect(result.current.problem).toBe(stays ? kind : null);
    });
});

describe('useLocalRuns', () => {
    const run = (job: string) => ({ job, command: `run ${job}` }) as LocalRunView;
    const list = { state: 'ok', waiting: null, running: [run('J1'), run('J2')], recent: [] };

    it.each([
        ['停掉了', { body: { status: 'stopped' } }, 'stopped'],
        ['去說了還沒確認', { body: { status: 'asked' } }, 'asked'],
        ['早就沒在跑', { body: { status: 'gone' } }, 'gone'],
        ['被拒絕', { status: 403 }, 'failed'],
        ['伺服器出錯，不看它寫了什麼', { status: 500, body: { status: 'stopped' } }, 'failed'],
        ['連不上', new Error('down'), 'failed'],
    ])('停止，%s', async (_name, reply, expected) => {
        answer({ [RUNS]: { body: list }, [STOP]: reply });
        const { result } = renderHook(() => useLocalRuns());
        await waitFor(() => expect(result.current.runs).toEqual({ kind: 'loaded', data: list }));
        await act(() => result.current.stop(run('J1')));
        expect(calls(STOP)[0][2]).toMatchObject({ method: 'POST', body: JSON.stringify({ id: 'J1' }) });
        expect(result.current.answers).toEqual([{ job: 'J1', command: 'run J1', status: expected }]);
        await waitFor(() => expect(calls(RUNS).length).toBe(2));
    });

    it('兩個一起按：各自「停止中」，回答各記各的；再按一次才換掉那一個的', async () => {
        const waiting: Record<string, () => void> = {};
        mockFetch.mockImplementation((_base: string, path: string, init?: { body: string }) => {
            const reply = (body: unknown, ok = true) => ({ ok, status: ok ? 200 : 502, json: async () => body });
            if (path !== STOP) return Promise.resolve(reply(list));
            return new Promise((resolve) => {
                const { id } = JSON.parse(init!.body) as { id: string };
                waiting[id] = () => resolve(reply({ status: 'stopped' }, id === 'J2'));
            });
        });
        const { result } = renderHook(() => useLocalRuns());
        await waitFor(() => expect(result.current.runs.kind).toBe('loaded'));
        act(() => {
            void result.current.stop(run('J1'));
            void result.current.stop(run('J2'));
        });
        expect(result.current.sending).toEqual(['J1', 'J2']);
        await act(async () => waiting.J1());
        expect(result.current.sending).toEqual(['J2']);
        await act(async () => waiting.J2());
        expect(result.current.sending).toEqual([]);
        const said = () => result.current.answers.map(({ job, status }) => [job, status]);
        expect(said()).toEqual([['J1', 'failed'], ['J2', 'stopped']]);
        act(() => void result.current.stop(run('J1')));
        expect(said()).toEqual([['J2', 'stopped']]);
    });

    it('從在跑的清單消失就清掉回答，之後看不到清單也不再出現；還在的留著', async () => {
        vi.useFakeTimers();
        const offline = { state: 'offline', waiting: null, running: null, recent: null };
        answer({ [RUNS]: { body: list }, [STOP]: { body: { status: 'asked' } } });
        const { result } = renderHook(() => useLocalRuns());
        await act(() => vi.advanceTimersByTimeAsync(0));
        await act(() => result.current.stop(run('J1')));
        await act(() => result.current.stop(run('J2')));
        for (const body of [{ ...list, running: [run('J2')] }, offline]) {
            answer({ [RUNS]: { body } });
            await act(() => vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS));
            expect(result.current.runs).toEqual({ kind: 'loaded', data: body });
            expect(result.current.answers.map(({ job }) => job)).toEqual(['J2']);
        }
    });

    it('送出也有期限：卡住的連線最後會說不確定', async () => {
        const timeout = vi.spyOn(AbortSignal, 'timeout');
        answer({ [RUNS]: { body: list }, [STOP]: { body: { status: 'asked' } } });
        const { result } = renderHook(() => useLocalRuns());
        await act(() => result.current.stop(run('J1')));
        const { signal } = calls(STOP)[0][2] as { signal: AbortSignal };
        expect(timeout.mock.results.map((one) => one.value)).toContain(signal);
        timeout.mockRestore();
    });

    it('不是配對的人：之後不再一直讀', async () => {
        vi.useFakeTimers();
        answer({ [RUNS]: { status: 403 } });
        const { result } = renderHook(() => useLocalRuns());
        await act(() => vi.advanceTimersByTimeAsync(0));
        expect(result.current.runs.kind).toBe('denied');
        await act(() => vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS * 3));
        expect(calls(RUNS).length).toBe(1);
    });

    it('慢的舊回應不蓋掉新的；一直沒回來就說讀不到', async () => {
        vi.useFakeTimers();
        const replies: ((body: unknown) => void)[] = [];
        const signals: AbortSignal[] = [];
        const timeout = vi.spyOn(AbortSignal, 'timeout');
        mockFetch.mockImplementation((_base: string, _path: string, init: { signal: AbortSignal }) => {
            signals.push(init.signal);
            return new Promise((resolve) => {
                replies.push((body) => resolve({ ok: true, status: 200, json: async () => body }));
            });
        });
        const { result } = renderHook(() => useLocalRuns());
        await act(() => vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS));
        const newer = { ...list, waiting: 'new' };
        await act(async () => replies[1](newer));
        await act(async () => replies[0](list));
        expect(result.current.runs).toEqual({ kind: 'loaded', data: newer });
        expect(signals).toEqual(timeout.mock.results.map((one) => one.value)); // 每次都有期限
        expect(timeout).toHaveBeenCalledWith(30_000);
        timeout.mockRestore();
    });
});

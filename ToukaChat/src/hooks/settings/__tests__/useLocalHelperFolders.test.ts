/**
 * ADR-0330：設定頁讀小幫手回報的開放名單——只在需要時讀、不是配對的人就停、只放記憶體。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async (actual) => ({ ...await actual<typeof import('@/lib/error_handler')>(), logSSOTError: vi.fn() }));

import { fetchTouka } from '@/lib/connections';
import { LOCAL_HELPER_REFRESH_MS } from '../useLocalHelper';
import { LOCAL_BRIDGE_HURRY_MS } from '../useLocalBridgeRead';
import { useLocalHelperFolders } from '../useLocalHelperFolders';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const LISTED = {
    state: 'ok',
    exposed: false,
    folders: [{ name: 'Notes', path: 'D:\\Example\\Notes', writable: false, usable: true }],
    omitted: 0,
};

function reply(body: unknown, ok = true, status = 200) {
    const answer = { ok, status, json: async () => body };
    return Promise.resolve({ ...answer, clone: () => answer });
}

describe('useLocalHelperFolders（ADR-0330）', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.useRealTimers());

    it('需要時才讀，讀到的清單照原樣給畫面', async () => {
        mockFetch.mockImplementation(() => reply(LISTED));
        const { result } = renderHook(() => useLocalHelperFolders(true));
        await waitFor(() => expect(result.current.kind).toBe('loaded'));
        expect(result.current).toEqual({ kind: 'loaded', data: LISTED });
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/local-bridge/folders', { signal: expect.any(AbortSignal) });
    });

    it('沒配對或小幫手沒開時不讀', async () => {
        mockFetch.mockImplementation(() => reply(LISTED));
        const { result } = renderHook(() => useLocalHelperFolders(false));
        await act(async () => {
            await Promise.resolve();
        });
        expect(mockFetch).not.toHaveBeenCalled();
        expect(result.current.kind).toBe('loading');
    });

    it('不是配對的人：說清楚，之後也不再一直讀', async () => {
        vi.useFakeTimers();
        mockFetch.mockImplementation(() => reply({}, false, 403));
        const { result } = renderHook(() => useLocalHelperFolders(true));
        await act(async () => {
            await vi.advanceTimersByTimeAsync(0);
        });
        expect(result.current.kind).toBe('denied');
        const calls = mockFetch.mock.calls.length;
        await act(async () => {
            await vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS * 3);
        });
        expect(mockFetch.mock.calls.length).toBe(calls);
    });

    it('拿掉或改成只能讀之後（重讀編號變了）馬上再讀一次（ADR-0330 2b）', async () => {
        mockFetch.mockImplementation(() => reply(LISTED));
        const { rerender } = renderHook(({ refresh }) => useLocalHelperFolders(true, refresh), {
            initialProps: { refresh: 0 },
        });
        await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1));
        rerender({ refresh: 1 });
        await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(2));
    });

    it('重讀之前就在路上的舊回應：丟掉，不當成新的（ADR-0384）', async () => {
        const answer: ((body: unknown) => void)[] = [];
        mockFetch.mockImplementation(() => new Promise((resolve) => { answer.push((body) => resolve(reply(body))); }));
        const { result, rerender } = renderHook(({ refresh }) => useLocalHelperFolders(true, refresh), {
            initialProps: { refresh: 0 },
        });
        rerender({ refresh: 1 });
        await act(async () => { answer[0]({ ...LISTED, omitted: 9 }); });
        expect(result.current.kind).toBe('loading');
        await act(async () => { answer[1](LISTED); });
        expect(result.current).toEqual({ kind: 'loaded', data: LISTED });
    });

    it('內容一樣，重讀到的也是新的一份：畫面靠它知道重讀好了（ADR-0376）', async () => {
        mockFetch.mockImplementation(() => reply(LISTED));
        const { result, rerender } = renderHook(({ refresh }) => useLocalHelperFolders(true, refresh), {
            initialProps: { refresh: 0 },
        });
        await waitFor(() => expect(result.current.kind).toBe('loaded'));
        const before = result.current;
        rerender({ refresh: 1 });
        await waitFor(() => expect(result.current).not.toBe(before));
        expect(result.current).toEqual(before);
    });

    it('沒有配對：說出是這個原因；配對好了，下一次更新就讀到（ADR-0378）', async () => {
        vi.useFakeTimers();
        mockFetch.mockImplementation(() => reply({ detail: { code: 'LOCAL_HELPER_NOT_PAIRED', id: 1 } }, false, 409));
        const { result } = renderHook(() => useLocalHelperFolders(true));
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(result.current).toEqual({ kind: 'failed', code: 'LOCAL_HELPER_NOT_PAIRED' });
        mockFetch.mockImplementation(() => reply(LISTED));
        await act(async () => { await vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS); });
        expect(result.current).toEqual({ kind: 'loaded', data: LISTED });
    });

    it('讀不到時標失敗', async () => {
        mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
        const { result } = renderHook(() => useLocalHelperFolders(true));
        await waitFor(() => expect(result.current.kind).toBe('failed'));
    });

    describe('送出去的設定還在做：2 秒看一次（ADR-0398）', () => {
        const at = (state: string) => () => reply({ ...LISTED, workspace: { state } });
        const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
        const calls = () => mockFetch.mock.calls.length;

        it.each(['asking', 'checking'])('%s 就快，有結論回到 10 秒；換節奏時不多讀', async (state) => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at(state));
            renderHook(() => useLocalHelperFolders(true));
            await pass(0);
            expect(calls()).toBe(1);
            await pass(LOCAL_BRIDGE_HURRY_MS - 1);
            expect(calls()).toBe(1);
            await pass(1);
            expect(calls()).toBe(2);
            mockFetch.mockImplementation(at('done'));
            await pass(LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(3);
            await pass(LOCAL_HELPER_REFRESH_MS - 1);
            expect(calls()).toBe(3);
            await pass(1);
            expect(calls()).toBe(4);
        });

        it.each(['done', 'not_done', 'unsure'])('%s、沒有送過的：一直是 10 秒', async (state) => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at(state));
            renderHook(() => useLocalHelperFolders(true));
            await pass(0);
            await pass(LOCAL_HELPER_REFRESH_MS * 2);
            expect(calls()).toBe(3);
        });

        it('讀失敗回到 10 秒，不會每 2 秒記一次錯；又讀到還在做就再快', async () => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at('checking'));
            renderHook(() => useLocalHelperFolders(true));
            await pass(0);
            mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
            await pass(LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(2);
            await pass(LOCAL_HELPER_REFRESH_MS - 1);
            expect(calls()).toBe(2);
            mockFetch.mockImplementation(at('checking'));
            await pass(1);
            expect(calls()).toBe(3);
            await pass(LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(4);
        });

        it('上一次還沒回來就先不送；卡滿 10 秒照送', async () => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at('checking'));
            renderHook(() => useLocalHelperFolders(true));
            await pass(0);
            mockFetch.mockImplementation(() => new Promise(() => {}));
            await pass(LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(2);
            await pass(LOCAL_HELPER_REFRESH_MS - LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(2);
            await pass(LOCAL_BRIDGE_HURRY_MS);
            expect(calls()).toBe(3);
        });

        it('看得勤的時候離開，也停下來', async () => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at('checking'));
            const hook = renderHook(() => useLocalHelperFolders(true));
            await pass(LOCAL_BRIDGE_HURRY_MS);
            const before = calls();
            hook.unmount();
            await pass(LOCAL_HELPER_REFRESH_MS * 2);
            expect(calls()).toBe(before);
        });

        /** 送出去的先不回，照編號一個一個答。 */
        const byHand = () => {
            const answer: ((body: unknown, ok?: boolean, status?: number) => void)[] = [];
            mockFetch.mockImplementation(() => new Promise((resolve) => {
                answer.push((...given) => resolve(reply(...given)));
            }));
            return async (turn: number, ...given: Parameters<typeof reply>) => {
                await act(async () => { answer[turn](...given); });
            };
        };
        const checking = { ...LISTED, workspace: { state: 'checking' } };

        it('看得勤的時候變成不能看：停下來，路上還沒回來的也不要', async () => {
            vi.useFakeTimers();
            mockFetch.mockImplementation(at('checking'));
            const { result } = renderHook(() => useLocalHelperFolders(true));
            await pass(0);
            const answer = byHand();
            await pass(LOCAL_BRIDGE_HURRY_MS + LOCAL_HELPER_REFRESH_MS);
            expect(calls()).toBe(3);
            await answer(0, {}, false, 403);
            await answer(1, checking);
            expect(result.current.kind).toBe('denied');
            await pass(LOCAL_HELPER_REFRESH_MS * 2);
            expect(calls()).toBe(3);
        });

        it('慢的舊回應晚到：不蓋掉新的，也不改變多久看一次', async () => {
            vi.useFakeTimers();
            const answer = byHand();
            const { result } = renderHook(() => useLocalHelperFolders(true));
            await pass(LOCAL_HELPER_REFRESH_MS);
            expect(calls()).toBe(2);
            const done = { ...LISTED, workspace: { state: 'done' } };
            await answer(1, done);
            await answer(0, checking);
            expect(result.current).toEqual({ kind: 'loaded', data: done });
            await pass(LOCAL_HELPER_REFRESH_MS - 1);
            expect(calls()).toBe(2);
            await pass(1);
            expect(calls()).toBe(3);
        });
    });

    it('定時更新，離開後停止', async () => {
        vi.useFakeTimers();
        mockFetch.mockImplementation(() => reply(LISTED));
        const hook = renderHook(() => useLocalHelperFolders(true));
        await act(async () => {
            await vi.advanceTimersByTimeAsync(0);
        });
        const before = mockFetch.mock.calls.length;
        await act(async () => {
            await vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS);
        });
        expect(mockFetch.mock.calls.length).toBe(before + 1);
        hook.unmount();
        await act(async () => {
            await vi.advanceTimersByTimeAsync(LOCAL_HELPER_REFRESH_MS * 2);
        });
        expect(mockFetch.mock.calls.length).toBe(before + 1);
    });
});

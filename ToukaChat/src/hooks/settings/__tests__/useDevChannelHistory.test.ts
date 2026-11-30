/**
 * ADR-0335 PR 2：開發者通道設定頁讀全部回報與公告；讀不到照實標示，晚回來的舊結果不蓋新的。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

import { fetchTouka } from '@/lib/connections';
import { useDevChannelHistory } from '../useDevChannelHistory';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const EMPTY = { reports: [], announcements: [], unreadable: false, set_aside_files: 0 };

function history(id: number) {
    return { ...EMPTY, announcements: [{ id, created_at: 1, text: `a${id}`, targets: null }] };
}

function reply(body: unknown, ok = true, status = 200) {
    return Promise.resolve({ ok, status, json: async () => body });
}

describe('useDevChannelHistory（ADR-0335 PR 2）', () => {
    beforeEach(() => vi.clearAllMocks());

    it('一開始讀全部歷史', async () => {
        mockFetch.mockImplementation(() => reply(history(1)));
        const { result } = renderHook(() => useDevChannelHistory());
        await waitFor(() => expect(result.current.history).not.toBeNull());
        expect(result.current.history).toEqual(history(1));
        expect(result.current.failed).toBe(false);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/history');
    });

    it('讀不到時標失敗，不當成沒有回報', async () => {
        mockFetch.mockImplementation(() => reply({}, false, 500));
        const { result } = renderHook(() => useDevChannelHistory());
        await waitFor(() => expect(result.current.failed).toBe(true));
        expect(result.current.history).toBeNull();
    });

    it('連線失敗也標失敗', async () => {
        mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
        const { result } = renderHook(() => useDevChannelHistory());
        await waitFor(() => expect(result.current.failed).toBe(true));
    });

    it('重新整理時，晚回來的舊請求不蓋掉新結果', async () => {
        mockFetch.mockImplementation(() => reply(history(1)));
        const { result } = renderHook(() => useDevChannelHistory());
        await waitFor(() => expect(result.current.history).toEqual(history(1)));

        let releaseSlow: () => void = () => undefined;
        const slow = new Promise<unknown>((resolve) => {
            releaseSlow = () => resolve({ ok: true, status: 200, json: async () => history(2) });
        });
        mockFetch.mockImplementationOnce(() => slow).mockImplementationOnce(() => reply(history(3)));
        await act(async () => {
            const first = result.current.refresh();
            await result.current.refresh();
            releaseSlow();
            await first;
        });
        expect(result.current.history).toEqual(history(3));
    });

    it('之前讀得到、這次讀不到：標失敗', async () => {
        mockFetch.mockImplementation(() => reply(history(1)));
        const { result } = renderHook(() => useDevChannelHistory());
        await waitFor(() => expect(result.current.history).not.toBeNull());
        mockFetch.mockImplementation(() => reply({}, false, 503));
        await act(async () => {
            await result.current.refresh();
        });
        expect(result.current.failed).toBe(true);
    });
});

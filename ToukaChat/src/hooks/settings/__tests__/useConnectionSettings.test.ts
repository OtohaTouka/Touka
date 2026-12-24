import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';

// 這些測試存的清單都沒有 Proxy 項目，算出來的網址是預設值（測試環境是空字串），所以目前網址也用空字串：同網址存檔。
vi.mock('@/lib/connections', async importOriginal => ({
    ...await importOriginal<typeof import('@/lib/connections')>(),
    fetchTouka: vi.fn(),
    getActiveProxyUrl: vi.fn(() => ''),
}));
vi.mock('@/lib/error_handler', async importOriginal => ({
    ...await importOriginal<typeof import('@/lib/error_handler')>(),
    logSSOTError: vi.fn(),
    errorMsg: () => '儲存失敗',
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), loading: vi.fn(), dismiss: vi.fn() } }));

import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { toast } from 'sonner';
import { useConnectionSettings } from '../useConnectionSettings';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const mockProxyUrl = getActiveProxyUrl as ReturnType<typeof vi.fn>;
const conn = { id: 'c1', name: 'A', url: 'http://a', apiKey: '', provider: 'custom', protocol: 'openai', enabled: true };

const refusal = (code: string, extra: object = {}) => new Response(
    JSON.stringify({ detail: { code, message: 'x', ...extra } }), { status: 409 });

describe('設定檔讀不出來（ADR-0361）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockProxyUrl.mockReturnValue('');
        window.localStorage.setItem('touka_connections', JSON.stringify([conn]));
    });

    it('說出哪個檔、哪裡，而且同網址的存檔不送出', async () => {
        mockFetch.mockResolvedValue(refusal('CONFIG_UNREADABLE', { file: 'connections.json', where: 'connections[1].url' }));
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.fetchConnections(); });
        expect(result.current.loadProblem).toContain('connections.json');
        expect(result.current.loadProblem).toContain('connections[1].url');
        mockFetch.mockClear();

        let saved = true;
        await act(async () => { saved = await result.current.saveConnections([{ ...conn, name: 'B' }]); });

        expect(saved).toBe(false);
        expect(mockFetch).not.toHaveBeenCalled();
        expect(toast.error).toHaveBeenCalledWith(result.current.loadProblem);
        expect(result.current.connections).toEqual([conn]);
    });

    it.each([
        ['沒有回應', () => mockFetch.mockRejectedValue(new Error('down'))],
        ['其他錯誤', () => mockFetch.mockResolvedValue(new Response('', { status: 500 }))],
    ])('%s：也不能存', async (_name, fail) => {
        fail();
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.fetchConnections(); });
        expect(result.current.loadProblem).toBeTruthy();
        mockFetch.mockClear();

        await act(async () => { await result.current.saveConnections([]); });

        expect(mockFetch).not.toHaveBeenCalled();
    });

    it('重讀成功就能再存', async () => {
        mockFetch.mockResolvedValueOnce(refusal('PERSISTENCE_ERROR'));
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.fetchConnections(); });
        expect(result.current.loadProblem).toContain('稍後再試');

        mockFetch.mockImplementation(async () => new Response(JSON.stringify([conn])));
        await act(async () => { await result.current.fetchConnections(); });
        expect(result.current.loadProblem).toBeNull();

        let saved = false;
        await act(async () => { saved = await result.current.saveConnections([conn]); });
        expect(saved).toBe(true);
    });

    it('換 Touka 網址照常：先問，確認才換', async () => {
        mockFetch.mockResolvedValue(refusal('CONFIG_UNREADABLE', { file: 'connections.json', where: 'top level' }));
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.fetchConnections(); });

        await act(async () => {
            await result.current.saveConnections([{ ...conn, id: 'p', provider: 'proxy', protocol: 'proxy', url: 'http://other:8000' }]);
        });

        expect(toast.error).not.toHaveBeenCalledWith(result.current.loadProblem);
    });

    it('存檔時才發現：錯誤說出原因', async () => {
        mockFetch.mockResolvedValue(refusal('CONFIG_UNREADABLE', { file: 'connections.json', where: 'connections' }));
        const { result } = renderHook(() => useConnectionSettings());

        await act(async () => { await result.current.saveConnections([conn]); });

        expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('connections.json'));
    });
});

describe('存檔時金鑰沒跟過去（ADR-0361 決定 14 修訂）', () => {
    const keyed = { ...conn, apiKey: '••••••••' };
    beforeEach(() => {
        vi.clearAllMocks();
        mockProxyUrl.mockReturnValue('');
        window.localStorage.setItem('touka_connections', JSON.stringify([keyed]));
    });
    /** 存檔回 `saved`；之後的模型刷新、讀回清單、讀狀態由 `after` 決定。 */
    const backend = (saved: () => Response, after: (path: string) => Promise<Response>) =>
        mockFetch.mockImplementation(async (_u: string, path: string, init?: RequestInit) =>
            path === '/v1/ui/connections' && init?.method === 'POST' ? saved() : after(path));
    const moved = { ...conn, name: 'B', url: 'http://b' };

    it('後端要求重填（409）：說出是哪條連線，回 false，畫面還原', async () => {
        backend(
            () => refusal('SECRET_REENTRY_REQUIRED', { names: 'a, b' }),
            async () => new Response('[]'));
        const { result } = renderHook(() => useConnectionSettings());

        let ok = true;
        await act(async () => { ok = await result.current.updateConnection('c1', moved, false); });

        expect(ok).toBe(false);
        expect(toast.error).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('「a, b」'));
        expect(result.current.connections).toEqual([keyed]);
    });

    it('存好了但有連線沒有金鑰：提醒是哪幾條', async () => {
        backend(
            () => new Response(JSON.stringify({ keys_missing: ['公司的', '家裡的'] })),
            async () => new Response('[]'));
        const { result } = renderHook(() => useConnectionSettings());

        let ok = false;
        await act(async () => { ok = await result.current.updateConnection('c1', moved, true); });

        expect(ok).toBe(true);
        expect(toast.warning).toHaveBeenCalledExactlyOnceWith(
            '已存檔，但這些連線沒有金鑰：公司的, 家裡的。用得到的話，請按編輯重新填。');
        expect(toast.success).not.toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it.each([
        ['模型刷新沒有回應', '/v1/models/refresh'],
        ['讀回清單沒有回應', '/v1/ui/connections'],
        ['讀狀態沒有回應', '/v1/ui/connections/status'],
    ])('後端已存好，只是%s：仍算存檔成功，不還原', async (_name, down) => {
        backend(
            () => new Response(JSON.stringify({ status: 'success', keys_missing: [] })),
            async path => {
                if (path === down) throw new Error('down');
                return new Response('[]');
            });
        const { result } = renderHook(() => useConnectionSettings());

        let ok = false;
        await act(async () => { ok = await result.current.updateConnection('c1', moved, true); });

        expect(ok).toBe(true);
        expect(result.current.connections).toEqual([{ ...moved }]);
        expect(toast.error).not.toHaveBeenCalled();
        expect(toast.success).toHaveBeenCalledTimes(1);
        expect(logSSOTError).toHaveBeenCalled(); // 沒有不聲不響
    });

    it('換 Touka 網址還沒確認：回 false，表單才會留著', async () => {
        const proxy = { ...conn, id: 'p', provider: 'proxy', protocol: 'proxy', url: '' };
        window.localStorage.setItem('touka_connections', JSON.stringify([proxy]));
        const { result } = renderHook(() => useConnectionSettings());

        let ok = true;
        await act(async () => {
            const draft = { ...proxy, url: 'http://other:8000' };
            ok = await result.current.updateConnection('p', draft, false);
        });

        expect(ok).toBe(false);
        expect(mockFetch).not.toHaveBeenCalled();
    });
});

describe('useConnectionSettings 健康狀態與存檔回饋', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockProxyUrl.mockReturnValue('');
        window.localStorage.clear();
    });

    it('同網址存檔失敗：網址還是同一個就還原', async () => {
        window.localStorage.setItem('touka_connections', JSON.stringify([conn]));
        mockFetch.mockResolvedValue({ ok: false, status: 500, json: async () => ({}) });
        const { result } = renderHook(() => useConnectionSettings());

        await act(async () => { await result.current.saveConnections([{ ...conn, name: 'B' }]); });

        expect(result.current.connections).toEqual([conn]);
    });

    it('同網址存檔失敗：網址已被別處換掉就不蓋回舊的', async () => {
        window.localStorage.setItem('touka_connections', JSON.stringify([conn]));
        mockFetch.mockImplementation(async () => {
            mockProxyUrl.mockReturnValue('http://elsewhere');
            return { ok: false, status: 500, json: async () => ({}) };
        });
        const { result } = renderHook(() => useConnectionSettings());

        await act(async () => { await result.current.saveConnections([{ ...conn, name: 'B' }]); });

        expect(result.current.connections).toEqual([{ ...conn, name: 'B' }]);
    });

    it('fetchConnectionStatus 從 /status 填入連線狀態（以 id 為 key）', async () => {
        mockFetch.mockImplementation((_u: string, path: string) => {
            if (path === '/v1/ui/connections/status') {
                return Promise.resolve({ ok: true, json: async () => ({ 'conn-1': 'connection_error' }) });
            }
            return Promise.resolve({ ok: true, json: async () => [] });
        });

        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.fetchConnectionStatus(); });
        await waitFor(() => expect(result.current.connectionStatus).toEqual({ 'conn-1': 'connection_error' }));
    });

    it('saveConnections 成功時提示成功並回傳 true', async () => {
        mockFetch.mockResolvedValue({ ok: true, json: async () => [] });
        const { result } = renderHook(() => useConnectionSettings());

        let ok = false;
        await act(async () => { ok = await result.current.saveConnections([]); });
        expect(ok).toBe(true);
        expect(toast.success).toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('saveConnections 失敗時提示錯誤、回傳 false（不再靜默）', async () => {
        mockFetch.mockImplementation((_u: string, path: string) => {
            if (path === '/v1/ui/connections' ) {
                return Promise.resolve({ ok: false, status: 500, json: async () => ({}) });
            }
            return Promise.resolve({ ok: true, json: async () => [] });
        });
        const { result } = renderHook(() => useConnectionSettings());

        let ok = true;
        await act(async () => { ok = await result.current.saveConnections([{ id: 'c1', name: 'A', url: 'http://a', apiKey: '', provider: 'custom', protocol: 'openai', enabled: true }]); });
        expect(ok).toBe(false);
        expect(toast.error).toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('testConnection 無掃描錯誤時提示成功', async () => {
        mockFetch.mockImplementation((_u: string, path: string) => {
            if (path === '/v1/ui/connections/status') {
                return Promise.resolve({ ok: true, json: async () => ({ c1: 'ok' }) });
            }
            return Promise.resolve({ ok: true, json: async () => ({}) });
        });
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.testConnection('c1'); });
        expect(toast.success).toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('testConnection 偵測到 connection_error 時提示失敗', async () => {
        mockFetch.mockImplementation((_u: string, path: string) => {
            if (path === '/v1/ui/connections/status') {
                return Promise.resolve({ ok: true, json: async () => ({ c1: 'connection_error' }) });
            }
            return Promise.resolve({ ok: true, json: async () => ({}) });
        });
        const { result } = renderHook(() => useConnectionSettings());
        await act(async () => { await result.current.testConnection('c1'); });
        expect(toast.error).toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
    });
});

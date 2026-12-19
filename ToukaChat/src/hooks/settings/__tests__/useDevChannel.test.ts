/**
 * ADR-0335 PR 2：開發者通道設定頁的資料層——開關、憑證只在記憶體、錯誤碼帶回。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', () => ({
    logSSOTError: vi.fn(),
    getResponseErrorCode: async (res: { json: () => Promise<{ detail?: { code?: string } }> }) =>
        (await res.json()).detail?.code,
}));

import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { useDevChannel } from '../useDevChannel';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const mockLog = logSSOTError as ReturnType<typeof vi.fn>;
const OFF = { enabled: false, enabled_by: null, enabled_at: null, has_credential: false };
const ON = { enabled: true, enabled_by: 'owner-1', enabled_at: 1, has_credential: false };
const WITH_TOKEN = { ...ON, has_credential: true };
const TOKEN = 'tok_secret_value';

function reply(body: unknown, ok = true, status = 200) {
    return Promise.resolve({ ok, status, json: async () => body, clone() { return this; } });
}

function failure(code: string, status: number) {
    return reply({ detail: { code } }, false, status);
}

type Handlers = { status?: unknown; post?: (path: string) => Promise<unknown>; del?: () => Promise<unknown> };

function route(handlers: Handlers) {
    mockFetch.mockImplementation((_url: string, path: string, init?: RequestInit) => {
        if (init?.method === 'POST') return handlers.post ? handlers.post(path) : reply(ON);
        if (init?.method === 'DELETE') return handlers.del ? handlers.del() : reply(ON);
        return reply(handlers.status ?? OFF);
    });
}

async function loaded() {
    const hook = renderHook(() => useDevChannel());
    await waitFor(() => expect(hook.result.current.status).not.toBeNull());
    return hook;
}

describe('useDevChannel（ADR-0335 PR 2）', () => {
    beforeEach(() => vi.clearAllMocks());

    it('一開始讀狀態', async () => {
        route({ status: ON });
        const { result } = await loaded();
        expect(result.current.status).toEqual(ON);
        expect(result.current.failed).toBe(false);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/status');
    });

    it('讀不到狀態時標失敗，不當成關著', async () => {
        mockFetch.mockImplementation(() => reply({}, false, 403));
        const { result } = renderHook(() => useDevChannel());
        await waitFor(() => expect(result.current.failed).toBe(true));
        expect(result.current.status).toBeNull();
    });

    it('連線失敗也標失敗', async () => {
        mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
        const { result } = renderHook(() => useDevChannel());
        await waitFor(() => expect(result.current.failed).toBe(true));
    });

    it('開關送 JSON，用回應更新狀態', async () => {
        route({ status: OFF, post: () => reply(ON) });
        const { result } = await loaded();
        let outcome: unknown;
        await act(async () => {
            outcome = await result.current.setSwitch(true);
        });
        expect(outcome).toEqual({ ok: true });
        expect(result.current.status).toEqual(ON);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/switch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: true }),
        });
    });

    it('關閉送 enabled: false', async () => {
        route({ status: ON, post: () => reply(OFF) });
        const { result } = await loaded();
        await act(async () => {
            await result.current.setSwitch(false);
        });
        expect(result.current.status).toEqual(OFF);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/switch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: false }),
        });
    });

    it('產生憑證後明文只在記憶體、不碰瀏覽器儲存，隱藏後清掉', async () => {
        const setItem = vi.spyOn(Storage.prototype, 'setItem');
        route({ status: ON, post: () => reply({ token: TOKEN }) });
        const { result } = await loaded();
        route({ status: WITH_TOKEN, post: () => reply({ token: TOKEN }) });
        await act(async () => {
            await result.current.createCredential();
        });
        expect(result.current.token).toBe(TOKEN);
        expect(result.current.status).toEqual(WITH_TOKEN);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/credential', { method: 'POST' });
        expect(setItem).not.toHaveBeenCalled();
        act(() => result.current.hideToken());
        expect(result.current.token).toBeNull();
        setItem.mockRestore();
    });

    it('產生成功但補讀狀態失敗：明文照樣看得到，不變成讀取失敗', async () => {
        route({ status: ON, post: () => reply({ token: TOKEN }) });
        const { result } = await loaded();
        mockFetch.mockImplementation((_url: string, _path: string, init?: RequestInit) =>
            init?.method === 'POST' ? reply({ token: TOKEN }) : reply({}, false, 503),
        );
        let outcome: unknown;
        await act(async () => {
            outcome = await result.current.createCredential();
        });
        expect(outcome).toEqual({ ok: true });
        expect(result.current.token).toBe(TOKEN);
        expect(result.current.failed).toBe(false);
        expect(result.current.status).toEqual(WITH_TOKEN);
    });

    it('重新讀取狀態', async () => {
        mockFetch.mockImplementation(() => reply({}, false, 503));
        const { result } = renderHook(() => useDevChannel());
        await waitFor(() => expect(result.current.failed).toBe(true));
        route({ status: ON });
        await act(async () => {
            await result.current.reload();
        });
        expect(result.current.failed).toBe(false);
        expect(result.current.status).toEqual(ON);
    });

    it('出錯記 log 時不會帶到明文', async () => {
        route({ status: ON, post: () => reply({ token: TOKEN }) });
        const { result } = await loaded();
        route({ status: WITH_TOKEN, post: () => reply({ token: TOKEN }) });
        await act(async () => {
            await result.current.createCredential();
        });
        mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
        await act(async () => {
            await result.current.revokeCredential();
            await result.current.setSwitch(false);
            await result.current.reload();
        });
        expect(mockLog).toHaveBeenCalled();
        expect(JSON.stringify(mockLog.mock.calls.map((call) => call.map(String)))).not.toContain(TOKEN);
    });

    it('作廢後明文也清掉', async () => {
        route({ status: ON, post: () => reply({ token: TOKEN }) });
        const { result } = await loaded();
        route({ status: WITH_TOKEN, post: () => reply({ token: TOKEN }), del: () => reply(ON) });
        await act(async () => {
            await result.current.createCredential();
        });
        await act(async () => {
            await result.current.revokeCredential();
        });
        expect(result.current.token).toBeNull();
        expect(result.current.status).toEqual(ON);
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/dev-channel/admin/credential', { method: 'DELETE' });
    });

    it('換人打開、舊憑證作廢時，記憶體裡的明文也清掉', async () => {
        route({ status: ON, post: () => reply({ token: TOKEN }) });
        const { result } = await loaded();
        route({ status: WITH_TOKEN, post: () => reply({ token: TOKEN }) });
        await act(async () => {
            await result.current.createCredential();
        });
        route({ post: () => reply({ ...ON, enabled_by: 'owner-2' }) });
        await act(async () => {
            await result.current.setSwitch(true);
        });
        expect(result.current.token).toBeNull();
    });

    it.each([
        ['DEV_CHANNEL_NOT_ENABLER', 403],
        ['DEV_CHANNEL_SWITCH_OFF', 409],
        ['DEV_CHANNEL_BUSY', 503],
    ])('失敗時帶回錯誤碼 %s', async (code, httpStatus) => {
        route({ status: ON, post: () => failure(code, httpStatus) });
        const { result } = await loaded();
        let outcome: unknown;
        await act(async () => {
            outcome = await result.current.createCredential();
        });
        expect(outcome).toEqual({ ok: false, code });
        expect(result.current.token).toBeNull();
    });

    it('連線失敗時回失敗、沒有錯誤碼', async () => {
        route({ status: ON });
        const { result } = await loaded();
        mockFetch.mockImplementation(() => Promise.reject(new Error('down')));
        let outcome: unknown;
        await act(async () => {
            outcome = await result.current.revokeCredential();
        });
        expect(outcome).toEqual({ ok: false });
    });
});

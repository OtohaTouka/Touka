/**
 * ADR-0377：設定頁給或拿掉能用一個資料夾的靈魂。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), getResponseErrorCode: vi.fn() }));

import { fetchTouka } from '@/lib/connections';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import { useLocalFolderSouls } from '../useLocalFolderSouls';

const mockFetch = vi.mocked(fetchTouka);
const mockCode = vi.mocked(getResponseErrorCode);

function reply(body: unknown, status = 200): Promise<Response> {
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
}

async function send(give: boolean) {
    const { result } = renderHook(() => useLocalFolderSouls());
    await act(() => result.current.change('a1', ['Hana', 'Yuki'], give));
    return result.current;
}

describe('useLocalFolderSouls（ADR-0377）', () => {
    beforeEach(() => vi.clearAllMocks());

    it.each([
        [true, '/v1/local-bridge/folders/souls'],
        [false, '/v1/local-bridge/folders/souls/remove'],
    ])('給是 %s：送到 %s', async (give, path) => {
        mockFetch.mockImplementation(() => reply({ still_stopping: 2, unseen: true }));
        const after = await send(give);
        expect(mockFetch).toHaveBeenCalledWith('http://x', path, {
            method: 'POST',
            body: JSON.stringify({ id: 'a1', souls: ['Hana', 'Yuki'] }),
            signal: expect.any(AbortSignal), // Touka 卡住時勾選框不會一直停用
        });
        expect(after.outcome).toEqual({ kind: 'done', stillStopping: 2, unseen: true });
        expect(after.target).toBe('a1');
        expect(after.pending).toBe(false);
    });

    it('被拒絕：帶回原因的代碼', async () => {
        mockFetch.mockImplementation(() => reply({}, 409));
        mockCode.mockResolvedValue('LOCAL_HELPER_FOLDER_NOT_LISTED');
        expect((await send(true)).outcome).toEqual({ kind: 'refused', code: 'LOCAL_HELPER_FOLDER_NOT_LISTED' });
    });

    it('不認得的錯誤、送不出去：當成不確定', async () => {
        mockFetch.mockImplementationOnce(() => reply({}, 502));
        mockCode.mockResolvedValue(undefined);
        expect((await send(true)).outcome).toEqual({ kind: 'failed' });
        mockFetch.mockImplementationOnce(() => Promise.reject(new Error('offline')));
        const after = await send(false);
        expect(after.outcome).toEqual({ kind: 'failed' });
        expect(after.pending).toBe(false);
        expect(logSSOTError).toHaveBeenCalledTimes(1);
    });
});

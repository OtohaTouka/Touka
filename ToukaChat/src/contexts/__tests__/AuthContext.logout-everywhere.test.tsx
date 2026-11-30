/**
 * AuthContext.logoutEverywhere()（ADR-0336）：只有成功（或這處本來就失效）才清登入狀態、回登入頁；
 * 沒成功留在原畫面讓使用者再試；送出中換過卡（重新登入）不動新的登入。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import React from 'react';

const mockPush = vi.fn();
const mockLogoutEverywhereTouka = vi.hoisted(() => vi.fn());
const mockLogoutTouka = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', () => ({
    useRouter: () => ({ push: mockPush }),
    usePathname: () => '/',
}));

const card = (sub: string) => `e30.${btoa(JSON.stringify({ sub, type: 'access', exp: 9999999999 }))}.synthetic`;
const CARD = card('u1');
const OTHER_CARD = card('u2');

vi.mock('@/lib/api/authService', async (importOriginal) => ({
    ...await importOriginal<typeof import('@/lib/api/authService')>(),
    authService: {
        refresh: vi.fn(async () => ({ access_token: CARD, token_type: 'bearer' })),
        login: vi.fn(),
    },
}));

vi.mock('@/lib/connections', async (importOriginal) => ({
    ...await importOriginal<typeof import('@/lib/connections')>(),
    getActiveProxyUrl: vi.fn().mockReturnValue('http://localhost:8000'),
    fetchTouka: vi.fn().mockResolvedValue({
        ok: true,
        headers: new Headers(),
        json: async () => ({ id: 'u1', email: 'a@b.c', role: 'admin' }),
    }),
    logoutTouka: mockLogoutTouka,
    logoutEverywhereTouka: mockLogoutEverywhereTouka,
    setSessionExpiredHandler: vi.fn(),
    markHasLoggedIn: vi.fn(),
}));

vi.mock('sonner', () => ({ toast: { warning: vi.fn(), success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('@/lib/i18n', () => ({ default: { t: (k: string) => k } }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

import { AuthProvider, useAuth } from '../AuthContext';
import { clearAccessToken, getAccessToken, setAccessToken } from '@/lib/connections';

const wrapper = ({ children }: { children: React.ReactNode }) =>
    React.createElement(AuthProvider, null, children);

async function signedIn() {
    const hook = renderHook(() => useAuth(), { wrapper });
    await waitFor(() => expect(hook.result.current.isLoading).toBe(false));
    expect(hook.result.current.isAuthenticated).toBe(true);
    return hook;
}

beforeEach(() => {
    vi.clearAllMocks();
    clearAccessToken();
    window.localStorage.setItem('touka_connections', JSON.stringify([{ id: 'p', provider: 'proxy', enabled: true, url: 'http://localhost:8000' }]));
});

describe('AuthContext.logoutEverywhere()', () => {
    it.each(['revoked', 'stale'] as const)('%s：清登入狀態、回登入頁', async (outcome) => {
        // 真的 logoutEverywhereTouka 在這兩種結果會先清卡
        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return outcome; });
        const { result } = await signedIn();

        let returned: string | undefined;
        await act(async () => { returned = await result.current.logoutEverywhere(); });

        expect(returned).toBe(outcome);
        expect(result.current.isAuthenticated).toBe(false);
        expect(result.current.user).toBeNull();
        expect(getAccessToken()).toBeNull();
        expect(mockPush).toHaveBeenCalledWith('/login');
        expect(mockLogoutTouka).not.toHaveBeenCalled();
    });

    it.each(['failed', 'uncertain'] as const)('%s：留在原畫面，登入狀態和卡都不動', async (outcome) => {
        mockLogoutEverywhereTouka.mockResolvedValue(outcome);
        const { result } = await signedIn();

        let returned: string | undefined;
        await act(async () => { returned = await result.current.logoutEverywhere(); });

        expect(returned).toBe(outcome);
        expect(result.current.isAuthenticated).toBe(true);
        expect(result.current.user).not.toBeNull();
        expect(getAccessToken()).toBe(CARD);
        expect(mockPush).not.toHaveBeenCalled();
    });

    it('送出中重新登入：成功也不清掉新的卡、不跳回登入頁', async () => {
        mockLogoutEverywhereTouka.mockImplementation(async () => { setAccessToken(OTHER_CARD); return 'revoked'; });
        const { result } = await signedIn();

        await act(async () => { await result.current.logoutEverywhere(); });

        expect(getAccessToken()).toBe(OTHER_CARD);
        expect(mockPush).not.toHaveBeenCalled();
    });
});

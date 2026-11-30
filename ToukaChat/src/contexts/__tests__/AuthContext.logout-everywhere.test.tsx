/**
 * AuthContext.logoutEverywhere()（ADR-0336）：只有這次真的清了卡（成功，或這處本來就失效）才回登入頁，
 * 並把結果留給登入頁顯示（logoutNotice；提示元件會隨畫面卸載，ADR-0297 決定 8）；
 * 沒成功留在原畫面讓使用者再試；送出中別的動作先動了卡（重新登入、登出、換後端）就不動之後的狀態。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import React from 'react';

const mockPush = vi.fn();
const mockLogoutEverywhereTouka = vi.hoisted(() => vi.fn());
const mockLogoutTouka = vi.hoisted(() => vi.fn());
const mockLogin = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', () => ({
    useRouter: () => ({ push: mockPush }),
    usePathname: () => '/',
}));

const card = (sub: string) => `e30.${btoa(JSON.stringify({ sub, type: 'access', exp: 9999999999 }))}.synthetic`;
const CARD = card('u1');

vi.mock('@/lib/api/authService', async (importOriginal) => ({
    ...await importOriginal<typeof import('@/lib/api/authService')>(),
    authService: {
        refresh: vi.fn(async () => ({ access_token: CARD, token_type: 'bearer' })),
        login: mockLogin,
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
import { clearAccessToken, getAccessToken, getActiveProxyUrl } from '@/lib/connections';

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
    mockLogoutTouka.mockResolvedValue(undefined);
    window.localStorage.setItem('touka_connections', JSON.stringify([{ id: 'p', provider: 'proxy', enabled: true, url: 'http://localhost:8000' }]));
});

describe('AuthContext.logoutEverywhere()', () => {
    it.each([
        ['revoked', 'everywhere'],
        ['stale', 'stale'],
    ] as const)('%s 而且這次清了卡：清登入狀態、回登入頁，結果留給登入頁（%s）', async (outcome, notice) => {
        // 真的 logoutEverywhereTouka 在這兩種結果、中途沒換過卡時會清卡
        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return { outcome, cleared: true }; });
        const { result } = await signedIn();
        expect(result.current.logoutNotice).toBeNull();

        let returned: string | undefined;
        await act(async () => { returned = await result.current.logoutEverywhere(); });

        expect(returned).toBe(outcome);
        expect(result.current.isAuthenticated).toBe(false);
        expect(result.current.user).toBeNull();
        expect(getAccessToken()).toBeNull();
        expect(result.current.logoutNotice).toBe(notice);
        expect(mockPush).toHaveBeenCalledWith('/login');
        expect(mockLogoutTouka).not.toHaveBeenCalled();
    });

    it.each(['failed', 'uncertain'] as const)('%s：留在原畫面，登入狀態和卡都不動', async (outcome) => {
        mockLogoutEverywhereTouka.mockResolvedValue({ outcome, cleared: false });
        const { result } = await signedIn();

        let returned: string | undefined;
        await act(async () => { returned = await result.current.logoutEverywhere(); });

        expect(returned).toBe(outcome);
        expect(result.current.isAuthenticated).toBe(true);
        expect(result.current.user).not.toBeNull();
        expect(getAccessToken()).toBe(CARD);
        expect(result.current.logoutNotice).toBeNull();
        expect(mockPush).not.toHaveBeenCalled();
    });

    it('送出中按了登出、接著開始登入：回來時不中止那次登入、不留結果、不再跳頁', async () => {
        let finishEverywhere: (value: unknown) => void = () => {};
        mockLogoutEverywhereTouka.mockReturnValue(new Promise((resolve) => { finishEverywhere = resolve; }));
        let finishLogin: (value: unknown) => void = () => {};
        mockLogin.mockReturnValue(new Promise((resolve) => { finishLogin = resolve; }));
        const { result } = await signedIn();

        let everywhere: Promise<unknown> = Promise.resolve();
        act(() => { everywhere = result.current.logoutEverywhere(); });
        await act(async () => { await result.current.logout(); });
        mockPush.mockClear();
        let login: Promise<void> = Promise.resolve();
        act(() => { login = result.current.login('a@b.c', 'pw'); });

        // 另一處的登出先清了卡：logoutEverywhereTouka 不清卡，回 cleared: false
        await act(async () => { finishEverywhere({ outcome: 'revoked', cleared: false }); await everywhere; });
        await act(async () => { finishLogin({ access_token: CARD, token_type: 'bearer' }); await login; });

        expect(result.current.isAuthenticated).toBe(true);
        expect(getAccessToken()).toBe(CARD);
        expect(result.current.logoutNotice).toBeNull();
        expect(mockPush).not.toHaveBeenCalledWith('/login');
    });

    it('留下的結果在下一次登入時清掉', async () => {
        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return { outcome: 'stale', cleared: true }; });
        mockLogin.mockResolvedValue({ access_token: CARD, token_type: 'bearer' });
        const { result } = await signedIn();
        await act(async () => { await result.current.logoutEverywhere(); });
        expect(result.current.logoutNotice).toBe('stale');

        await act(async () => { await result.current.login('a@b.c', 'pw'); });

        expect(result.current.logoutNotice).toBeNull();
    });

    it('登入失敗時結果留著（說明正是叫人重新登入再按一次）', async () => {
        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return { outcome: 'stale', cleared: true }; });
        mockLogin.mockRejectedValue(new Error('bad password'));
        const { result } = await signedIn();
        await act(async () => { await result.current.logoutEverywhere(); });

        await act(async () => { await result.current.login('a@b.c', 'wrong').catch(() => undefined); });

        expect(result.current.logoutNotice).toBe('stale');
    });

    it('換後端時清掉結果（登入頁不在新網址旁邊留著舊後端的結果）', async () => {
        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return { outcome: 'revoked', cleared: true }; });
        const { result } = await signedIn();
        await act(async () => { await result.current.logoutEverywhere(); });
        expect(result.current.logoutNotice).toBe('everywhere');

        try {
            vi.mocked(getActiveProxyUrl).mockReturnValue('http://other.test:9000');
            act(() => { window.dispatchEvent(new Event('touka_connections_updated')); });
            expect(result.current.logoutNotice).toBeNull();
        } finally {
            vi.mocked(getActiveProxyUrl).mockReturnValue('http://localhost:8000');
        }
    });

    it('一般登出不留結果，也清掉之前留下的', async () => {
        const { result } = await signedIn();
        await act(async () => { await result.current.logout(); });
        expect(result.current.logoutNotice).toBeNull();

        mockLogoutEverywhereTouka.mockImplementation(async () => { clearAccessToken(); return { outcome: 'revoked', cleared: true }; });
        await act(async () => { await result.current.logoutEverywhere(); });
        expect(result.current.logoutNotice).toBe('everywhere');
        await act(async () => { await result.current.logout(); });

        expect(result.current.logoutNotice).toBeNull();
    });
});

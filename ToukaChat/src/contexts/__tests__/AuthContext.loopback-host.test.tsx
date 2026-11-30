/**
 * 登入啟動時先處理網頁與後端的本機名字（login-refresh PR 1）：要換頁就不打 /auth/refresh、保持載入中；
 * 不用換才照常續期。換不換由 `settleLoopbackHost` 判斷（`canonical_host.test.ts` 測各情形）。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import React from 'react';
import { CONFIG } from '@/lib/config';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => '/',
}));

const mockRefresh = vi.fn();
vi.mock('@/lib/api/authService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/api/authService')>(),
  authService: {
    refresh: (...args: unknown[]) => mockRefresh(...args),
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
  logoutTouka: vi.fn().mockResolvedValue(undefined),
  setSessionExpiredHandler: vi.fn(),
  markHasLoggedIn: vi.fn(),
}));

const mockSettle = vi.fn();
vi.mock('@/lib/canonical_host', () => ({
  settleLoopbackHost: (...args: unknown[]) => mockSettle(...args),
}));

vi.mock('sonner', () => ({ toast: { warning: vi.fn(), success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('@/lib/i18n', () => ({ default: { t: (k: string) => k } }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

import { AuthProvider, useAuth } from '../AuthContext';

const syntheticToken = `e30.${btoa(JSON.stringify({ sub: 'u1', type: 'access', exp: 9999999999 }))}.synthetic`;
const wrapper = ({ children }: { children: React.ReactNode }) => React.createElement(AuthProvider, null, children);

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.setItem('touka_connections', JSON.stringify([{ id: 'p', provider: 'proxy', enabled: true, url: 'http://localhost:8000' }]));
  mockRefresh.mockResolvedValue({ access_token: syntheticToken, token_type: 'bearer' });
});

describe('AuthContext 啟動時的本機名字', () => {
  it('要換頁：不打 /auth/refresh，保持載入中', async () => {
    mockSettle.mockReturnValue(true);
    const { result } = renderHook(() => useAuth(), { wrapper });
    await waitFor(() => expect(mockSettle).toHaveBeenCalledWith('http://localhost:8000', CONFIG.PROXY_URL));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(mockRefresh).not.toHaveBeenCalled();
    expect(result.current.isLoading).toBe(true);
    expect(result.current.isAuthenticated).toBe(false);
  });

  it('不用換：照常續期並登入', async () => {
    mockSettle.mockReturnValue(false);
    const { result } = renderHook(() => useAuth(), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(mockSettle).toHaveBeenCalledTimes(1);
    expect(mockRefresh).toHaveBeenCalledTimes(1);
    expect(result.current.isAuthenticated).toBe(true);
  });
});

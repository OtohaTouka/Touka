/**
 * 登入頁顯示「登出所有地方」的結果（ADR-0336）：回登入頁時 AuthGuard 會卸載整棵樹（含 Toaster），
 * 提示會消失（ADR-0297 決定 8），所以結果由 AuthContext 的 logoutNotice 帶到登入頁自己顯示。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import LoginPage from '@/app/login/page';
import * as AuthContextModule from '@/contexts/AuthContext';
import type { LogoutNotice } from '@/contexts/AuthContext';

vi.mock('@/lib/SystemStatusContext', () => ({ useSystemStatus: () => ({ status: {}, checkStatus: vi.fn() }) }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));

const DONE = /已登出所有地方/;
const STALE = /這個瀏覽器的登入在按下之前就已經失效/;

function renderLogin(logoutNotice: LogoutNotice | null) {
  vi.spyOn(AuthContextModule, 'useAuth').mockReturnValue({
    isAuthenticated: false, isLoading: false, accessToken: null, user: null,
    login: vi.fn(), logout: vi.fn(), logoutEverywhere: vi.fn(), logoutNotice, refreshUser: vi.fn(),
  });
  return render(<LoginPage />);
}

describe('登入頁顯示登出所有地方的結果', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it('成功：用 role="status" 說已登出所有地方', () => {
    renderLogin('everywhere');
    expect(screen.getByRole('status')).toHaveTextContent(DONE);
    expect(screen.queryByText(STALE)).toBeNull();
  });

  it('這處本來就失效：說沒辦法確認其他地方，並建議重新登入再按或改密碼', () => {
    renderLogin('stale');
    const notice = screen.getByRole('status');
    expect(notice).toHaveTextContent(STALE);
    expect(notice).toHaveTextContent(/改密碼/);
    expect(screen.queryByText(DONE)).toBeNull();
  });

  it('沒有結果（一般登出、第一次打開）：不顯示', () => {
    renderLogin(null);
    expect(screen.queryByText(DONE)).toBeNull();
    expect(screen.queryByText(STALE)).toBeNull();
  });
});

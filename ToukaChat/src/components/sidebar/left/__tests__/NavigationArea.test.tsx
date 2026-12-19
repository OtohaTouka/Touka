/**
 * NavigationArea：左側邊欄底部的選單（2026-11-05 起其他選項都收在這裡）。
 *
 * 登出的 Bug 修復：handleLogout 必須呼叫 useAuth().logout()，
 * 而非直接呼叫 connections.logoutTouka()，以確保
 * AuthContext 的 React state 正確清空。
 * 「登出所有地方」（ADR-0336）走 useAuth().logoutEverywhere()，結果用提示告訴使用者。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, fireEvent, screen, createEvent } from '@testing-library/react';
import React from 'react';

// vi.mock() calls are hoisted — use vi.hoisted() to ensure variables
// are available when the mock factory runs.
const mockLogout = vi.hoisted(() => vi.fn());
const mockLogoutEverywhere = vi.hoisted(() => vi.fn());
const mockToast = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn(), info: vi.fn(), success: vi.fn() }));
const mockLogoutTouka = vi.hoisted(() => vi.fn());
const mockUser = vi.hoisted(() => ({
    current: null as { email: string; display_name?: string | null } | null,
}));
const menu = vi.hoisted(() => ({
    modal: undefined as boolean | undefined,
    onOpenChange: undefined as ((open: boolean) => void) | undefined,
}));

vi.mock('@/contexts/AuthContext', () => ({
    useAuth: () => ({ logout: mockLogout, logoutEverywhere: mockLogoutEverywhere, user: mockUser.current }),
}));

vi.mock('sonner', () => ({ toast: mockToast }));

vi.mock('@/lib/connections', () => ({
    logoutTouka: mockLogoutTouka,
}));

// 把 Radix 下拉攤平（與 SessionItemDeletion 測試相同手法）；開關與真實選單的行為由實際驗證走。
vi.mock('@/components/ui/dropdown-menu', () => ({
    DropdownMenu: ({ children, modal, onOpenChange }: {
        children: React.ReactNode;
        modal?: boolean;
        onOpenChange?: (open: boolean) => void;
    }) => {
        menu.modal = modal;
        menu.onOpenChange = onOpenChange;
        return <div>{children}</div>;
    },
    DropdownMenuTrigger: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    DropdownMenuContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    DropdownMenuItem: ({ children, onSelect, 'aria-current': ariaCurrent }: {
        children: React.ReactNode;
        onSelect?: (event: React.MouseEvent) => void;
        'aria-current'?: 'page';
    }) => (
        <div role="menuitem" aria-current={ariaCurrent} onClick={(event) => onSelect?.(event)}>
            {children}
        </div>
    ),
}));

import { NavigationArea } from '../NavigationArea';

const defaultProps = {
    activeMode: 'chat',
    isHybrid: false,
    onProjectsClick: vi.fn(),
    onSoulClick: vi.fn(),
    onStudioClick: vi.fn(),
    onPulseClick: vi.fn(),
    onVaultClick: vi.fn(),
    onSettingsClick: vi.fn(),
};

const item = (name: string) => screen.getByRole('menuitem', { name });

beforeEach(() => {
    vi.clearAllMocks();
    mockUser.current = { email: 'otoha@example.test', display_name: 'Otoha' };
    mockLogoutEverywhere.mockResolvedValue('revoked');
});

describe('NavigationArea — 登出按鈕', () => {
    afterEach(() => {
        vi.useRealTimers();
    });

    it('第一次選登出顯示確認提示，選單不關、不立即登出', () => {
        render(<NavigationArea {...defaultProps} />);
        const logout = item('登出');
        const select = createEvent.click(logout);
        fireEvent(logout, select);
        expect(select.defaultPrevented).toBe(true);
        expect(item('確認登出這個瀏覽器？')).toBeTruthy();
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it('第二次選呼叫 useAuth().logout()，選單仍不自動關（登出後整頁會換掉）', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        const confirm = item('確認登出這個瀏覽器？');
        const select = createEvent.click(confirm);
        fireEvent(confirm, select);
        expect(select.defaultPrevented).toBe(true);
        expect(mockLogout).toHaveBeenCalledTimes(1);
    });

    it('不直接呼叫 connections.logoutTouka()', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        fireEvent.click(item('確認登出這個瀏覽器？'));
        expect(mockLogoutTouka).not.toHaveBeenCalled();
    });

    it('關掉選單就清掉確認狀態，也清掉計時器', () => {
        vi.useFakeTimers();
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        expect(vi.getTimerCount()).toBe(1);
        act(() => menu.onOpenChange?.(false));
        expect(item('登出')).toBeTruthy();
        expect(vi.getTimerCount()).toBe(0);
    });

    it('打開選單不清確認狀態', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        act(() => menu.onOpenChange?.(true));
        expect(item('確認登出這個瀏覽器？')).toBeTruthy();
    });

    it('確認狀態 3 秒後自己消失', () => {
        vi.useFakeTimers();
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        act(() => { vi.advanceTimersByTime(3000); });
        expect(item('登出')).toBeTruthy();
    });

    it('元件卸載時清掉計時器', () => {
        vi.useFakeTimers();
        const { unmount } = render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        unmount();
        expect(vi.getTimerCount()).toBe(0);
    });
});

describe('NavigationArea — 登出所有地方（ADR-0336）', () => {
    afterEach(() => {
        vi.useRealTimers();
    });

    const toastCalls = () => Object.values(mockToast).reduce((n, fn) => n + fn.mock.calls.length, 0);

    it('第一次選顯示確認提示，選單不關、不立即登出', () => {
        render(<NavigationArea {...defaultProps} />);
        const everywhere = item('登出所有地方');
        const select = createEvent.click(everywhere);
        fireEvent(everywhere, select);
        expect(select.defaultPrevented).toBe(true);
        expect(item('確認登出所有地方？')).toBeTruthy();
        expect(mockLogoutEverywhere).not.toHaveBeenCalled();
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it('第二次選呼叫 useAuth().logoutEverywhere()，不呼叫只登出這裡', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        const confirm = item('確認登出所有地方？');
        const select = createEvent.click(confirm);
        fireEvent(confirm, select);
        expect(select.defaultPrevented).toBe(true);
        expect(mockLogoutEverywhere).toHaveBeenCalledTimes(1);
        expect(mockLogout).not.toHaveBeenCalled();
        expect(mockLogoutTouka).not.toHaveBeenCalled();
    });

    it('先按登出再按登出所有地方：確認換到後者，前者回到原字，不會一按就登出', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        fireEvent.click(item('登出所有地方'));
        expect(item('登出')).toBeTruthy();
        expect(item('確認登出所有地方？')).toBeTruthy();
        expect(mockLogoutEverywhere).not.toHaveBeenCalled();
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it('反過來先按登出所有地方再按登出：確認換到只登出這裡', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        fireEvent.click(item('登出'));
        expect(item('登出所有地方')).toBeTruthy();
        fireEvent.click(item('確認登出這個瀏覽器？'));
        expect(mockLogout).toHaveBeenCalledTimes(1);
        expect(mockLogoutEverywhere).not.toHaveBeenCalled();
    });

    it('換確認對象時重算 3 秒，舊計時器不會把新確認清掉', () => {
        vi.useFakeTimers();
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出'));
        act(() => { vi.advanceTimersByTime(2000); });
        fireEvent.click(item('登出所有地方'));
        expect(vi.getTimerCount()).toBe(1);
        act(() => { vi.advanceTimersByTime(2000); });
        expect(item('確認登出所有地方？')).toBeTruthy();
        act(() => { vi.advanceTimersByTime(1000); });
        expect(item('登出所有地方')).toBeTruthy();
    });

    it('關掉選單清掉確認狀態', () => {
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        act(() => menu.onOpenChange?.(false));
        expect(item('登出所有地方')).toBeTruthy();
    });

    it.each(['revoked', 'stale'] as const)('結果是 %s 時不跳提示（畫面換成登入頁，提示會跟著卸載，結果顯示在登入頁）', async (outcome) => {
        mockLogoutEverywhere.mockResolvedValue(outcome);
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        await act(async () => { fireEvent.click(item('確認登出所有地方？')); });
        expect(toastCalls()).toBe(0);
    });

    it.each([
        ['failed', 'error', '登出所有地方沒有成功'],
        ['uncertain', 'warning', '不確定有沒有登出所有地方'],
    ] as const)('結果是 %s 時用 toast.%s 告訴使用者', async (outcome, kind, text) => {
        mockLogoutEverywhere.mockResolvedValue(outcome);
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        await act(async () => { fireEvent.click(item('確認登出所有地方？')); });
        expect(mockToast[kind]).toHaveBeenCalledTimes(1);
        expect(String(mockToast[kind].mock.calls[0][0])).toContain(text);
        expect(toastCalls()).toBe(1);
    });

    it('送出後確認狀態清掉，沒成功時可以再按兩下重試', async () => {
        mockLogoutEverywhere.mockResolvedValue('failed');
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        await act(async () => { fireEvent.click(item('確認登出所有地方？')); });
        expect(item('登出所有地方')).toBeTruthy();
        fireEvent.click(item('登出所有地方'));
        await act(async () => { fireEvent.click(item('確認登出所有地方？')); });
        expect(mockLogoutEverywhere).toHaveBeenCalledTimes(2);
    });

    it('送出中兩種登出都不動、項目顯示處理中；回來後恢復', async () => {
        let resolve: (value: string) => void = () => {};
        mockLogoutEverywhere.mockReturnValue(new Promise((r) => { resolve = r; }));
        render(<NavigationArea {...defaultProps} />);
        fireEvent.click(item('登出所有地方'));
        fireEvent.click(item('確認登出所有地方？'));
        const sending = item('正在登出所有地方…');
        fireEvent.click(sending);
        fireEvent.click(sending);
        fireEvent.click(item('登出'));
        fireEvent.click(item('登出'));
        expect(mockLogoutEverywhere).toHaveBeenCalledTimes(1);
        expect(mockLogout).not.toHaveBeenCalled();
        await act(async () => { resolve('failed'); });
        expect(item('登出所有地方')).toBeTruthy();
    });
});

describe('NavigationArea — 選單按鈕', () => {
    const trigger = () => screen.getByRole('button', { name: /選單/ });

    it('顯示使用者名稱；沒有名稱顯示 email；都沒有只寫選單', () => {
        const { unmount } = render(<NavigationArea {...defaultProps} />);
        expect(trigger()).toHaveTextContent('Otoha');
        unmount();

        mockUser.current = { email: 'otoha@example.test', display_name: null };
        const second = render(<NavigationArea {...defaultProps} />);
        expect(trigger()).toHaveTextContent('otoha@example.test');
        second.unmount();

        mockUser.current = null;
        render(<NavigationArea {...defaultProps} />);
        expect(trigger()).toHaveTextContent('選單');
    });

    it('在其他畫面時標出目前畫面，名稱也念得到；回聊天就消失', () => {
        const { rerender } = render(<NavigationArea {...defaultProps} activeMode="settings" />);
        expect(trigger()).toHaveTextContent('設定');
        expect(screen.getByRole('button', { name: /選單.*設定/ })).toBeTruthy();
        rerender(<NavigationArea {...defaultProps} activeMode="chat" />);
        expect(trigger()).not.toHaveTextContent('設定');
    });

    it('不用強制對話模式（防手機抽屜關掉後畫面卡住，實際驗證沒重現，靠這條釘住）', () => {
        render(<NavigationArea {...defaultProps} />);
        expect(menu.modal).toBe(false);
    });
});

// 上導覽列拿掉後（2026-10-28），這裡是唯一的分頁入口：接手上導覽列的「目前分頁」標示與只有整合模式才有的分頁。
describe('NavigationArea — 分頁入口', () => {
    it('目前分頁標 aria-current="page"，其他分頁不標', () => {
        render(<NavigationArea {...defaultProps} activeMode="settings" />);
        expect(item('設定')).toHaveAttribute('aria-current', 'page');
        expect(item('專案管理')).not.toHaveAttribute('aria-current');
        expect(item('登出')).not.toHaveAttribute('aria-current');
        expect(item('登出所有地方')).not.toHaveAttribute('aria-current');
    });

    it('整合模式才有靈魂核心、系統脈搏、記憶寶庫', () => {
        const hybridOnly = ['靈魂核心', '系統脈搏', '記憶寶庫'];
        const always = ['專案管理', '模型工坊', '設定'];
        const { unmount } = render(<NavigationArea {...defaultProps} isHybrid />);
        for (const name of [...always, ...hybridOnly]) expect(item(name)).toBeTruthy();
        unmount();
        render(<NavigationArea {...defaultProps} isHybrid={false} />);
        for (const name of always) expect(item(name)).toBeTruthy();
        for (const name of hybridOnly) expect(screen.queryByRole('menuitem', { name })).toBeNull();
    });

    it('選單裡沒有聊天大廳', () => {
        render(<NavigationArea {...defaultProps} isHybrid />);
        expect(screen.queryByRole('menuitem', { name: '聊天大廳' })).toBeNull();
    });

    it('每個項目各走自己的 handler', () => {
        render(<NavigationArea {...defaultProps} isHybrid />);
        const cases: [string, keyof typeof defaultProps][] = [
            ['專案管理', 'onProjectsClick'],
            ['靈魂核心', 'onSoulClick'],
            ['模型工坊', 'onStudioClick'],
            ['系統脈搏', 'onPulseClick'],
            ['記憶寶庫', 'onVaultClick'],
            ['設定', 'onSettingsClick'],
        ];
        for (const [name, handler] of cases) {
            fireEvent.click(item(name));
            expect(defaultProps[handler]).toHaveBeenCalledTimes(1);
        }
    });
});

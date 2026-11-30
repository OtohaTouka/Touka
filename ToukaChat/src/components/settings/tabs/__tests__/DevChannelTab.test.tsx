import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';

type History = {
    reports: unknown[];
    announcements: unknown[];
    unreadable: boolean;
    set_aside_files: number;
};

const EMPTY: History = { reports: [], announcements: [], unreadable: false, set_aside_files: 0 };
const state = {
    history: EMPTY as History | null,
    failed: false,
    refresh: vi.fn(async () => undefined),
};
vi.mock('@/hooks/settings/useDevChannelHistory', () => ({ useDevChannelHistory: () => state }));
// 開關與憑證、兩份清單各有自己的測試
vi.mock('../DevChannelSwitchCard', () => ({ DevChannelSwitchCard: () => <div>switch-card</div> }));
vi.mock('../DevChannelReports', () => ({ DevChannelReports: () => <div>reports-list</div> }));
vi.mock('../DevChannelAnnouncements', () => ({ DevChannelAnnouncements: () => <div>announcements-list</div> }));

import { DevChannelTab } from '../DevChannelTab';

describe('DevChannelTab（ADR-0335 PR 2）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        state.history = EMPTY;
        state.failed = false;
    });

    it('有開關卡片與兩份清單，可以重新整理', () => {
        render(<DevChannelTab />);
        expect(screen.getByText('switch-card')).toBeDefined();
        expect(screen.getByText('reports-list')).toBeDefined();
        expect(screen.getByText('announcements-list')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '重新整理' }));
        expect(state.refresh).toHaveBeenCalledOnce();
    });

    it('讀不到：照實說，不顯示成沒有回報', () => {
        state.failed = true;
        render(<DevChannelTab />);
        expect(screen.getByText('讀不到回報與公告，請稍後再試。')).toBeDefined();
        expect(screen.queryByText('reports-list')).toBeNull();
    });

    it('之前讀得到、這次讀不到：不留舊清單', () => {
        state.failed = true;
        state.history = { ...EMPTY, reports: [{}] };
        render(<DevChannelTab />);
        expect(screen.queryByText('reports-list')).toBeNull();
    });

    it('回報檔壞了：照實說，不顯示清單（不會出現「還沒有回報」）', () => {
        state.history = { ...EMPTY, unreadable: true };
        render(<DevChannelTab />);
        expect(screen.getByText('回報檔讀不出來，清單沒辦法顯示；Touka 下次寫入時會把它改名留著。')).toBeDefined();
        expect(screen.queryByText('reports-list')).toBeNull();
        expect(screen.queryByText('announcements-list')).toBeNull();
    });

    it('有改名留著的舊紀錄：說有幾份', () => {
        state.history = { ...EMPTY, set_aside_files: 2 };
        render(<DevChannelTab />);
        expect(
            screen.getByText('有 2 份讀不出來的舊紀錄被改名留著，裡面的回報不在下面的清單。'),
        ).toBeDefined();
    });
});

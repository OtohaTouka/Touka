import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import React from 'react';
import i18n from '@/lib/i18n';
import type { DevAnnouncement } from '@/lib/types';
import { DevChannelAnnouncements } from '../DevChannelAnnouncements';

const BS = String.fromCharCode(92);

function announcement(id: number, extra: Partial<DevAnnouncement> = {}): DevAnnouncement {
    return { id, created_at: 1_800_000_000, text: `note ${id}`, targets: null, ...extra };
}

describe('DevChannelAnnouncements（ADR-0335 PR 2）', () => {
    it('沒有公告：空狀態', () => {
        render(<DevChannelAnnouncements announcements={[]} />);
        expect(screen.getByText('還沒有公告。')).toBeDefined();
    });

    it('最新的在上，對象寫清楚', () => {
        render(
            <DevChannelAnnouncements
                announcements={[announcement(1), announcement(2, { targets: ['Hana', 'Yuki'] })]}
            />,
        );
        const texts = screen.getAllByText(/^note /).map((p) => p.textContent);
        expect(texts).toEqual(['note 2', 'note 1']);
        expect(screen.getByText('公告（2）')).toBeDefined();
        expect(screen.getByText('對象：全部靈魂')).toBeDefined();
        expect(screen.getByText('Hana、Yuki')).toBeDefined();
    });

    it('對象的分隔符照語言（英文用逗號）', async () => {
        await i18n.changeLanguage('en');
        try {
            render(<DevChannelAnnouncements announcements={[announcement(4, { targets: ['Hana', 'Yuki'] })]} />);
            expect(screen.getByText('Hana, Yuki')).toBeDefined();
        } finally {
            await i18n.changeLanguage('zh-TW');
        }
    });

    it('保留換行與 tab，其他看不見的字元變成跳脫碼', () => {
        const text = `a\tb\nc${String.fromCodePoint(0x200b)}d`;
        const { container } = render(<DevChannelAnnouncements announcements={[announcement(3, { text })]} />);
        const body = Array.from(container.querySelectorAll('p')).find((p) => p.textContent?.startsWith('a'));
        expect(body?.textContent).toBe(`a\tb\nc${BS}u200bd`);
    });
});

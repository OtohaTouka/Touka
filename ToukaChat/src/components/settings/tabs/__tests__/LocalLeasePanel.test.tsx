import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';

const held = {
    lease: { kind: 'loading' } as { kind: string; data?: Record<string, unknown> },
    sending: false,
    problem: null as { lease: string; kind: 'changed' | 'failed' } | null,
    end: vi.fn(async () => undefined),
};
vi.mock('@/hooks/settings/useLocalLease', () => ({ useLocalLease: () => held }));

import { LocalLeasePanel } from '../LocalLeasePanel';

const DAY = 24 * 60 * 60;

function lease(data: Record<string, unknown>) {
    held.lease = { kind: 'loaded', data: { lease_id: null, remaining_seconds: null, paused: [], last_end: null, blocked: [], ...data } };
}
const shown = (programFolder = false) => render(<LocalLeasePanel programFolder={programFolder} />);
const active = { state: 'active', lease_id: 'L1', remaining_seconds: 6 * DAY + 3 * 3600 };

describe('LocalLeasePanel（ADR-0353 PR 7b）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        held.sending = false;
        held.problem = null;
    });

    it.each([
        [active, '租約開著，還剩 6 天 3 小時。'],
        [{ ...active, remaining_seconds: 59.5 }, '租約開著，還剩 1 分。'],
        [{ ...active, state: 'paused', paused: ['lease_no_contact'] },
            '租約暫停中，還剩 6 天 3 小時：小幫手現在沒連上 Touka。暫停的時候不能開新的程式，正在跑的也可能會停。'],
        [{ ...active, state: 'ending' }, /已經要求結束，正在等小幫手說結束了/],
        [{ state: 'none' }, /現在沒有租約.*開始租約/],
        [{ state: 'ended', lease_id: 'L1' }, /現在沒有租約/],
        [{ state: 'unreadable' }, /租約檔讀不到或刪不掉/],
        [{ state: 'unsaved' }, /還沒把這件事存好/],
        [{ state: 'unknown' }, /看不到租約現在怎麼樣，也看不到有沒有結束/],
    ])('一種狀態一句話：%j', (data, text) => {
        lease(data);
        shown();
        expect(screen.getAllByText(text)).toHaveLength(1);
    });

    it.each([
        ['expired', '上一個租約到期了。'],
        ['clock', /時間被往回調過/],
        ['touka', '上一個租約是從 Touka 結束的。'],
        ['pairing', '配對換了，上一個租約結束了。'],
        ['account', /不是你做的話，先改密碼/],
        ['stopped', '上一個租約是在小幫手收回的。'],
        ['something_new', '上一個租約結束了。'],
    ])('說上一個為什麼結束（%s）', (reason, text) => {
        lease({ state: 'none', last_end: { id: 'L0', reason } });
        shown();
        expect(screen.getByText(text)).toBeDefined();
        expect(screen.getByText(/現在沒有租約/)).toBeDefined();
    });

    it('租約還開著就不提上一個', () => {
        lease({ ...active, last_end: { id: 'L0', reason: 'expired' } });
        shown();
        expect(screen.queryByText('上一個租約到期了。')).toBeNull();
    });

    it.each([
        ['lease_exposed', /被看見/],
        ['lease_no_contact', /沒連上 Touka/],
        ['lease_touka_old', /先更新 Touka/],
        ['lease_account_unread', /讀不到你的帳號資料/],
        ['lease_folder_open', /Touka 資料夾的權限有問題/],
        ['lease_folder_unchecked', /Touka 資料夾的權限有問題/],
        ['run_not_stopped', /還沒停乾淨/],
        ['run_crowded', /視窗太多/],
        ['run_too_many', /跑太多了/],
        ['run_too_often', /跑太多了/],
        ['helper_closing', /正在結束/],
        ['something_new', /原因寫在小幫手主視窗/],
    ])('不能開新程式的原因（%s）', (code, text) => {
        lease({ ...active, blocked: [code] });
        shown();
        expect(screen.getByText(/^現在不能開新的程式：/).textContent).toMatch(text);
    });

    it('要人按的暫停自己一句：不是全部都不能開', () => {
        lease({ ...active, blocked: ['asks_paused'] });
        shown();
        expect(screen.getByText(/要你按的清單與指令暫停中/)).toBeDefined();
        expect(screen.queryByText(/^現在不能開新的程式/)).toBeNull();
    });

    it('同一個原因不說兩次：暫停說過的、意思一樣的', () => {
        lease({ ...active, state: 'paused', paused: ['lease_no_contact'], blocked: ['lease_no_contact', 'run_too_many', 'run_too_often'] });
        shown();
        expect(screen.getAllByText(/沒連上 Touka/)).toHaveLength(1);
        expect(screen.getAllByText(/^現在不能開新的程式/)).toHaveLength(1);
    });

    it('結束要先確認，取消就不送', () => {
        lease(active);
        shown();
        fireEvent.click(screen.getByRole('button', { name: '結束租約' }));
        expect(screen.getByText(/正在跑的程式會一起停.*搬移或刪除的那一批不會停/)).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        expect(held.end).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: '結束租約' }));
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        expect(held.end).toHaveBeenCalledExactlyOnceWith('L1');
        expect(screen.queryByRole('button', { name: '確定' })).toBeNull();
    });

    it('確認到一半租約換了：收起來，不會結束到新的', () => {
        lease(active);
        const { rerender } = shown();
        fireEvent.click(screen.getByRole('button', { name: '結束租約' }));
        lease({ ...active, lease_id: 'L2' });
        rerender(<LocalLeasePanel programFolder={false} />);
        expect(screen.queryByRole('button', { name: '確定' })).toBeNull();
    });

    it('暫停中的也可以結束；其他狀態沒有按鈕', () => {
        lease({ ...active, state: 'paused', paused: ['lease_no_contact'] });
        const { rerender } = shown();
        expect(screen.getByRole('button', { name: '結束租約' })).toBeDefined();
        for (const state of ['ending', 'none', 'ended', 'unreadable', 'unsaved', 'unknown']) {
            lease({ ...active, state });
            rerender(<LocalLeasePanel programFolder={false} />);
            expect(screen.queryByRole('button', { name: '結束租約' })).toBeNull();
        }
    });

    it('送出中按鈕停用；沒送成照實說', () => {
        lease(active);
        held.sending = true;
        const { rerender } = shown();
        expect((screen.getByRole('button', { name: '結束租約' }) as HTMLButtonElement).disabled).toBe(true);
    });

    it.each([
        ['還是那一個', active, 'failed', true],
        ['看不到現在怎麼樣', { state: 'unknown' }, 'failed', true],
        ['換成新的了', { ...active, lease_id: 'L2' }, 'failed', false],
        ['已經在等它結束', { ...active, state: 'ending' }, 'failed', false],
        ['已經結束', { state: 'ended' }, 'failed', false],
        ['換成新的了', { ...active, lease_id: 'L2' }, 'changed', true],
        ['已經結束', { state: 'none' }, 'changed', false],
    ] as const)('要求結束沒成功，現在%s：不留舊的話（%j、%s）', (_name, data, kind, shows) => {
        lease(data);
        held.problem = { lease: active.lease_id, kind };
        shown();
        const text = kind === 'failed' ? /不確定有沒有送到/ : '租約已經換過或沒有了，這次沒有結束什麼。';
        expect(screen.queryByText(text) !== null).toBe(shows);
    });

    it('還沒讀到什麼都不顯示；讀不到、不是配對的人各說一句', () => {
        held.lease = { kind: 'loading' };
        const { container, rerender } = shown();
        expect(container.textContent).toBe('');
        held.lease = { kind: 'failed' };
        rerender(<LocalLeasePanel programFolder={false} />);
        expect(screen.getByText('現在讀不到租約，等一下會再試。')).toBeDefined();
        held.lease = { kind: 'denied' };
        rerender(<LocalLeasePanel programFolder={false} />);
        expect(screen.getByText('只有產生配對碼的人看得到租約和在跑的程式。')).toBeDefined();
        expect(screen.queryByText('裝好之後你要做的')).toBeNull();
    });

    it.each([
        [{ state: 'none' }, false, 0],
        [active, false, 1],
        [{ ...active, state: 'paused', paused: ['lease_no_contact'] }, true, 2],
        [{ state: 'none' }, true, 1],
    ])('四個步驟，看得到做完沒有的才打勾（%j，有資料夾 %s）', (data, programFolder, ticks) => {
        lease(data);
        shown(programFolder);
        expect(screen.getByText('裝好之後你要做的')).toBeDefined();
        expect(screen.getAllByRole('listitem')).toHaveLength(4);
        expect(screen.queryAllByText('（做完了）')).toHaveLength(ticks);
    });
});

/**
 * ADR-0378：設定頁勾哪些靈魂能用一個開放的資料夾；現在沒有開放的可以清掉。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';
import type { SoulsOutcome } from '@/hooks/settings/useLocalFolderSouls';

const souls = {
    pending: false,
    outcome: null as SoulsOutcome | null,
    change: vi.fn(async (_id: string, _souls: string[], _give: boolean): Promise<void> => undefined),
};
vi.mock('@/hooks/settings/useLocalFolderSouls', () => ({ useLocalFolderSouls: () => souls }));

import { LocalFolderSouls } from '../LocalFolderSouls';
import { LocalRememberedFolders } from '../LocalRememberedFolders';

const FOLDER = { id: 'a1', name: 'Games', path: 'D:\\Games', writable: true, usable: true, executable: true, souls: [] as string[] };
const CHOICES = [
    { id: 'Hana', shared: false, missing_tools: [] },
    { id: 'Shared', shared: true, missing_tools: [] },
    { id: 'Yuki', shared: false, missing_tools: ['local_terminal'] },
];
const onChanged = vi.fn();

function show(changes: Partial<typeof FOLDER> = {}) {
    render(<LocalFolderSouls folder={{ ...FOLDER, ...changes }} choices={CHOICES} onChanged={onChanged} />);
    fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Games」' }));
}

const box = (name: RegExp) => screen.getByRole<HTMLButtonElement>('checkbox', { name });

describe('LocalFolderSouls（ADR-0378）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        souls.pending = false;
        souls.outcome = null;
    });

    it('還沒選：說現在誰都不能用，勾了就送出、重讀名單', async () => {
        show();
        expect(screen.getByText('還沒選靈魂，現在誰都不能用。')).toBeDefined();
        fireEvent.click(box(/Hana/));
        expect(souls.change).toHaveBeenCalledWith('a1', ['Hana'], true);
        await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    });

    it('選過的打勾，取消就拿掉', () => {
        show({ souls: ['Hana'] });
        expect(screen.getByText('可以用的靈魂：Hana')).toBeDefined();
        expect(box(/Hana/).getAttribute('data-state')).toBe('checked');
        fireEvent.click(box(/Hana/));
        expect(souls.change).toHaveBeenCalledWith('a1', ['Hana'], false);
    });

    it('還有別的擁有者的勾不起來，說原因；已經在名單上的可以拿掉', () => {
        show();
        expect(box(/Shared/).disabled).toBe(true);
        expect(screen.getByText(/還有別的擁有者，不能用你的電腦/)).toBeDefined();
    });

    it('名單上的靈魂後來多了擁有者：還是可以拿掉', () => {
        show({ souls: ['Shared'] });
        expect(box(/Shared/).disabled).toBe(false);
    });

    it('能力沒有勾這個資料夾要用的工具：說去哪裡勾；用別的工具的資料夾不說', () => {
        show();
        expect(screen.getByText(/它的能力沒有勾 local_terminal.*靈魂核心 → 編輯靈魂 → 能力/)).toBeDefined();
    });

    it('只看檔案的資料夾不提跑程式的工具', () => {
        show({ executable: false });
        expect(screen.queryByText(/它的能力沒有勾/)).toBeNull();
    });

    it('全部勾選：只送還沒選、而且可以用的', () => {
        show({ souls: ['Hana'] });
        fireEvent.click(screen.getByRole('button', { name: '全部勾選' }));
        expect(souls.change).toHaveBeenCalledWith('a1', ['Yuki'], true);
    });

    it('送出中全部停用', () => {
        souls.pending = true;
        show();
        expect(box(/Hana/).disabled).toBe(true);
        expect(screen.getByRole<HTMLButtonElement>('button', { name: '全部勾選' }).disabled).toBe(true);
    });

    it.each([
        [{ kind: 'done', stillStopping: 2 }, /還有 2 個沒有確認停下來/],
        [{ kind: 'failed' }, /不確定有沒有改/],
        [{ kind: 'refused', code: 'LOCAL_HELPER_FOLDER_NOT_LISTED' }, /名單上沒有這個資料夾，沒有改/],
        [{ kind: 'refused', code: 'LOCAL_HELPER_SOULS_NOT_SAVED' }, /現在存不了，沒有改/],
    ] as [SoulsOutcome, RegExp][])('結果 %j', (outcome, text) => {
        souls.outcome = outcome;
        show();
        expect(screen.getByText(text)).toBeDefined();
    });

    it('沒有問題就不多說', () => {
        souls.outcome = { kind: 'done', stillStopping: 0 };
        show();
        expect(screen.queryByText(/沒有確認停下來/)).toBeNull();
    });
});

describe('LocalRememberedFolders（ADR-0378）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        souls.pending = false;
        souls.outcome = null;
    });

    it('列出名稱與靈魂，清掉就全部拿掉', async () => {
        render(<LocalRememberedFolders remembered={[{ id: 'b2', name: 'Old', souls: ['Hana', 'Yuki'] }]} onChanged={onChanged} />);
        expect(screen.getByText('「Old」：Hana、Yuki')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '清掉「Old」記得的靈魂' }));
        expect(souls.change).toHaveBeenCalledWith('b2', ['Hana', 'Yuki'], false);
        await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    });

    it('沒有就不顯示', () => {
        const { container } = render(<LocalRememberedFolders remembered={[]} onChanged={onChanged} />);
        expect(container.textContent).toBe('');
    });
});

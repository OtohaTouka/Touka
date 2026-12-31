/**
 * ADR-0376：設定頁勾哪些靈魂能用一個開放的資料夾；現在沒有開放的可以清掉。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';
import type { SoulsOutcome } from '@/hooks/settings/useLocalFolderSouls';
import type { LocalFolderView } from '@/lib/types';

import { LocalFolderSouls, LocalSoulsNotice } from '../LocalFolderSouls';
import { LocalRememberedFolders } from '../LocalRememberedFolders';

const FOLDER = { id: 'a1', name: 'Games', path: 'D:\\Games', writable: true, usable: true, executable: true, souls: [] as string[] };
const CHOICES = [
    { id: 'Hana', shared: false, missing_tools: [] },
    { id: 'Shared', shared: true, missing_tools: [] },
    { id: 'Yuki', shared: false, missing_tools: ['local_terminal'] },
];
const onChange = vi.fn<(souls: string[], give: boolean) => void>();

const [ALPHA, BETA] = [{ id: 'p1', name: 'Alpha' }, { id: 'p2', name: 'Beta' }];

type Known = { projectsUnread?: boolean; soulsUnreadable?: boolean };

function show(changes: Partial<LocalFolderView> = {}, pending = false, known: Known = {}, looks = false, choices = CHOICES) {
    render(
        <LocalFolderSouls
            folder={{ ...FOLDER, ...changes }}
            choices={choices}
            looks={looks}
            projectsUnread={known.projectsUnread ?? false}
            soulsUnreadable={known.soulsUnreadable ?? false}
            pending={pending}
            onChange={onChange}
        />,
    );
    fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Games」' }));
}

const box = (name: RegExp) => screen.getByRole<HTMLButtonElement>('checkbox', { name });

describe('LocalFolderSouls（ADR-0376）', () => {
    // 小幫手 0.19.0 起，可以跑程式的資料夾用 local_files 就看得到（ADR-0353）
    it.each([
        [true, true, ['local_terminal'], /只能看檔案，不能跑程式/],
        [true, false, ['local_terminal'], /沒有勾 local_terminal，選了也用不到/],
        [true, true, ['local_terminal', 'local_files'], /沒有勾 local_terminal，選了也用不到/],
        [true, true, ['local_files'], null],
        [false, true, ['local_files'], /沒有勾 local_files，選了也用不到/],
        [false, true, ['local_terminal'], null],
    ])('能跑程式 %s、小幫手看得到 %s、少勾 %j：照實說會怎樣', (executable, looks, missing_tools, expected) => {
        show({ executable, souls: [] }, false, {}, looks, [{ id: 'Rin', shared: false, missing_tools }]);
        const label = box(/^Rin/).closest('label')!;
        if (expected) expect(label).toHaveTextContent(expected);
        else expect(label.textContent).toBe('Rin');
    });

    beforeEach(() => vi.clearAllMocks());

    it('還沒選：說現在誰都不能用，勾了就送出', () => {
        show();
        expect(screen.getByText('還沒選靈魂，現在誰都不能用。')).toBeDefined();
        fireEvent.click(box(/Hana/));
        expect(onChange).toHaveBeenCalledWith(['Hana'], true);
    });

    describe('專案也在用（ADR-0378）', () => {
        const NOBODY = '還沒選靈魂，現在誰都不能用。';
        const shown = (...texts: string[]) => texts.map((one) => screen.queryByText(one)?.className ?? null);
        const red = 'text-xs text-destructive';
        const grey = 'text-xs text-muted-foreground';

        it('挑了靈魂：另外說哪些專案的對話也能用', () => {
            show({ souls: ['Hana'], projects: [ALPHA, BETA] });
            expect(shown('可以用的靈魂：Hana', '專案「Alpha」、「Beta」的對話也能用。')).toEqual([grey, grey]);
        });

        it('沒挑靈魂但有專案在用：不能說誰都不能用', () => {
            show({ projects: [ALPHA] });
            expect(shown('沒有另外挑靈魂，只有專案「Alpha」的對話能用。', NOBODY)).toEqual([grey, null]);
        });

        it('讀不到有沒有專案在用：說讀不到，也不說誰都不能用', () => {
            show({}, false, { projectsUnread: true });
            expect(shown('還沒選靈魂；現在讀不到有沒有專案在用它。', NOBODY)).toEqual([red, null]);
        });

        it('挑了靈魂、讀不到專案', () => {
            show({ souls: ['Hana'] }, false, { projectsUnread: true });
            expect(shown('可以用的靈魂：Hana', '現在讀不到有沒有專案也在用它。')).toEqual([grey, grey]);
        });

        it('選過的靈魂讀不出來：不說沒有挑，專案照樣說', () => {
            show({ projects: [ALPHA] }, false, { soulsUnreadable: true });
            expect(shown('專案「Alpha」的對話也能用。')).toEqual([grey]);
            expect(screen.queryByText(/沒有另外挑靈魂|還沒選靈魂/)).toBeNull();
        });

        it('選過的靈魂讀不出來、也沒有專案：這一列不再說一次', () => {
            show({}, false, { soulsUnreadable: true });
            expect(screen.queryByText(/還沒選靈魂|誰都不能用|專案/)).toBeNull();
        });
    });

    it('勾選框有說是哪個資料夾', () => {
        show();
        const group = screen.getByRole('group', { name: '選哪些靈魂可以用「Games」' });
        expect(within(group).getAllByRole('checkbox')).toHaveLength(3);
    });

    it('名單上的靈魂已經不在了：看得到、可以拿掉，「全部勾選」不算它', () => {
        show({ souls: ['Ghost'] });
        expect(screen.getByText(/這個靈魂已經不在了/)).toBeDefined();
        fireEvent.click(box(/Ghost/));
        expect(onChange).toHaveBeenCalledWith(['Ghost'], false);
        fireEvent.click(screen.getByRole('button', { name: '全部勾選' }));
        expect(onChange).toHaveBeenLastCalledWith(['Hana', 'Yuki'], true);
    });

    it('選過的打勾，取消就拿掉', () => {
        show({ souls: ['Hana'] });
        expect(screen.getByText('可以用的靈魂：Hana')).toBeDefined();
        expect(box(/Hana/).getAttribute('data-state')).toBe('checked');
        fireEvent.click(box(/Hana/));
        expect(onChange).toHaveBeenCalledWith(['Hana'], false);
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
        expect(onChange).toHaveBeenCalledWith(['Yuki'], true);
    });

    it('送出中按了沒有用，勾選框留著鍵盤焦點', () => {
        show({}, true);
        // 只擋按下去，不停用：停用的框會丟掉鍵盤焦點，用鍵盤的人要從頭再找一次
        expect([box(/Hana/).disabled, box(/Hana/).getAttribute('aria-disabled')]).toEqual([false, 'true']);
        fireEvent.click(box(/Hana/));
        expect(onChange).not.toHaveBeenCalled();
        expect(screen.getByRole<HTMLButtonElement>('button', { name: '全部勾選' }).disabled).toBe(true);
    });

    it.each([
        [{ kind: 'done', stillStopping: 2, unseen: true }, /還有 2 個沒有確認停下來/],
        [{ kind: 'done', stillStopping: 0, unseen: true }, /看不到小幫手在跑哪些程式.*可能還沒停/],
        [{ kind: 'failed' }, /不確定有沒有改/],
        [{ kind: 'refused', code: 'LOCAL_HELPER_FOLDER_NOT_LISTED' }, /名單上沒有這個資料夾，沒有改/],
        [{ kind: 'refused', code: 'LOCAL_HELPER_SOULS_NOT_SAVED' }, /現在存不了，沒有改/],
    ] as [SoulsOutcome, RegExp][])('結果 %j', (outcome, text) => {
        render(<LocalSoulsNotice outcome={outcome} />);
        expect(screen.getByRole('status').textContent).toMatch(text);
    });

    it.each([null, { kind: 'done', stillStopping: 0, unseen: false } as SoulsOutcome])('沒有問題就不多說 %j', (outcome) => {
        render(<LocalSoulsNotice outcome={outcome} />);
        expect(screen.getByRole('status').textContent).toBe('');
    });
});

describe('LocalRememberedFolders（ADR-0376）', () => {
    const OLD = { id: 'b2', name: 'Old', souls: ['Hana', 'Yuki'] };
    const onForget = vi.fn();

    it('列出名稱與靈魂，可以清掉；送出中停用', () => {
        const { rerender } = render(<LocalRememberedFolders remembered={[OLD]} pending={false} onForget={onForget} />);
        expect(screen.getByText('「Old」：Hana、Yuki')).toBeDefined();
        const clear = screen.getByRole<HTMLButtonElement>('button', { name: '清掉「Old」記得的靈魂' });
        fireEvent.click(clear);
        expect(onForget).toHaveBeenCalledWith(OLD);
        rerender(<LocalRememberedFolders remembered={[OLD]} pending onForget={onForget} />);
        expect(clear.disabled).toBe(true);
    });

    it('沒有就不顯示', () => {
        const { container } = render(<LocalRememberedFolders remembered={[]} pending={false} onForget={onForget} />);
        expect(container.textContent).toBe('');
    });
});

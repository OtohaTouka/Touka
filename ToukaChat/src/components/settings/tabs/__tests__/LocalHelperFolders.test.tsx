import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act, within } from '@testing-library/react';
import React from 'react';
import i18n from '@/lib/i18n';
import type { SoulsOutcome } from '@/hooks/settings/useLocalFolderSouls';
import type { LocalWorkspaces, WorkspaceRefusal } from '@/hooks/settings/useLocalWorkspace';

type Folders =
    | { kind: 'loading' }
    | { kind: 'denied' }
    | { kind: 'failed' }
    | { kind: 'loaded'; data: Record<string, unknown> };

type RevokeOutcome =
    | { kind: 'result'; result: Record<string, unknown> }
    | { kind: 'denied'; code: string | null }
    | { kind: 'failed' };

const state: { folders: Folders; work: LocalWorkspaces; onChanged: ReturnType<typeof vi.fn<() => void>> } = {
    folders: { kind: 'loading' },
    work: { available: true, blocked: null, progress: null, own: null, choices: [], sending: false, send: vi.fn(async () => null), creates: false, places: [] },
    onChanged: vi.fn<() => void>(),
};

const revoking = {
    pending: false,
    outcome: null as RevokeOutcome | null,
    revoke: vi.fn(async (_folder: { name: string; path: string }, _change: string): Promise<RevokeOutcome | null> => null),
};
vi.mock('@/hooks/settings/useLocalFolderRevoke', () => ({ useLocalFolderRevoke: () => revoking }));

const souls = {
    pending: false,
    outcome: null as SoulsOutcome | null,
    target: '',
    change: vi.fn(async (_id: string, _souls: string[], _give: boolean): Promise<void> => undefined),
};
vi.mock('@/hooks/settings/useLocalFolderSouls', () => ({ useLocalFolderSouls: () => souls }));

import { LocalHelperFolders } from '../LocalHelperFolders';

const ONLINE = {
    paired: true, online: true, helper_version: '0.6.0', version_problem: null, runs_programs: false, reports_runs: false,
};

/** 名單由這一頁讀好傳進來（租約那一塊也要用）。 */
function Shown({ status }: { status: typeof ONLINE }) {
    const folders = state.folders as React.ComponentProps<typeof LocalHelperFolders>['folders'];
    return <LocalHelperFolders status={status} folders={folders} work={state.work} onChanged={state.onChanged} />;
}

function listed(changes: Record<string, unknown> = {}): Folders {
    return {
        kind: 'loaded',
        data: {
            state: 'ok',
            exposed: false,
            folders: [
                { id: 'n1', name: 'Notes', path: 'D:\\Example\\Notes', writable: false, usable: true, souls: [] },
                { id: 'd1', name: 'Drafts', path: 'E:\\Drafts', writable: true, usable: false, souls: [] },
            ],
            omitted: 0,
            ...changes,
        },
    };
}

function done(changes: Record<string, unknown>): RevokeOutcome {
    return { kind: 'result', result: { status: 'done', code: null, name: 'Notes', removed: null, writable: null, ...changes } };
}

function failed(code: string): RevokeOutcome {
    return { kind: 'result', result: { status: 'error', code, name: null, removed: null, writable: null } };
}

describe('LocalHelperFolders（ADR-0330）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        state.folders = { kind: 'loading' };
        state.work = { ...state.work, available: true, own: null, blocked: null };
        revoking.pending = false;
        revoking.outcome = null;
        souls.pending = false;
        souls.outcome = null;
        souls.target = '';
    });

    it('還沒配對時不顯示', () => {
        const { container } = render(<Shown status={{ ...ONLINE, paired: false, online: false }} />);
        expect(container.textContent).toBe('');
    });

    it('小幫手沒連上：不顯示舊清單，但看得到還記得給誰、清得掉，剛才的結果也還在', async () => {
        state.folders = listed({ remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        souls.outcome = { kind: 'done', stillStopping: 2, unseen: false };
        souls.target = 'n1';
        render(<Shown status={{ ...ONLINE, online: false }} />);
        expect(screen.getByText('小幫手沒有連線，看不到目前開放的資料夾。')).toBeDefined();
        expect(screen.queryByText('Notes')).toBeNull();
        const said = screen.getAllByRole('status').map((one) => one.textContent).join('');
        expect(said).toMatch(/還有 2 個沒有確認停下來/);
        await act(async () => {
            fireEvent.click(screen.getByRole('button', { name: '清掉「Old」記得的靈魂' }));
        });
        expect(souls.change).toHaveBeenCalledWith('b2', ['Hana'], false);
        expect(state.onChanged).toHaveBeenCalledTimes(1);
    });

    it('列出名稱、完整路徑、權限與暫停中', () => {
        state.folders = listed();
        render(<Shown status={ONLINE} />);
        expect(screen.getByText('開放中的資料夾')).toBeDefined();
        expect(screen.getByText('Notes')).toBeDefined();
        expect(screen.getByText('D:\\Example\\Notes')).toBeDefined();
        expect(screen.getByText('E:\\Drafts')).toBeDefined();
        expect(screen.getByText('只能看')).toBeDefined();
        expect(screen.getByText('可以改')).toBeDefined();
        expect(screen.getByText('暫停中')).toBeDefined();
        // 以主視窗為準，並說怎麼叫出主視窗
        expect(screen.getByText(/ToukaLocal\.cmd/)).toBeDefined();
    });

    it('小幫手被看見時警告，也不能在這裡改', () => {
        state.folders = listed({ exposed: true });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/為了安全，小幫手停止服務中/)).toBeDefined();
        expect(screen.queryByRole('button', { name: /拿掉/ })).toBeNull();
        expect(screen.queryByRole('button', { name: /改成只能看/ })).toBeNull();
    });

    it('每個資料夾都能選靈魂；送完才重讀', async () => {
        let finish = () => {};
        souls.change.mockReturnValueOnce(new Promise<void>((resolve) => (finish = resolve)));
        state.folders = listed({ choices: [{ id: 'Hana' }, { id: 'Yuki' }] });
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Drafts」' }));
        fireEvent.click(screen.getByRole('checkbox', { name: /Yuki/ }));
        expect(souls.change).toHaveBeenCalledWith('d1', ['Yuki'], true);
        expect(state.onChanged).not.toHaveBeenCalled();
        await act(async () => finish());
        expect(state.onChanged).toHaveBeenCalledTimes(1);
    });

    it('改完、還沒重讀好之前不能再勾：畫面上還是改之前的', async () => {
        const choices = [{ id: 'Hana' }, { id: 'Yuki' }];
        state.folders = listed({ choices, remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        const { rerender } = render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Drafts」' }));
        // 送出去之後、收到結果之前剛好又讀到一份：那也是改之前的
        let finish = () => {};
        souls.change.mockReturnValueOnce(new Promise<void>((resolve) => (finish = resolve)));
        fireEvent.click(screen.getByRole('checkbox', { name: /Yuki/ }));
        state.folders = listed({ choices, remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        rerender(<Shown status={ONLINE} />);
        await act(async () => finish());
        const box = () => screen.getByRole('checkbox', { name: /Yuki/ });
        const forget = () => screen.getByRole('button', { name: '清掉「Old」記得的靈魂' });
        // 打勾的地方只標成不能按：真的停用會丟掉鍵盤的位置
        expect([box().getAttribute('aria-disabled'), forget().hasAttribute('disabled')]).toEqual(['true', true]);
        souls.change.mockClear();
        fireEvent.click(box());
        expect(souls.change).not.toHaveBeenCalled();
        state.folders = listed({ choices, remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        rerender(<Shown status={ONLINE} />);
        expect([box().getAttribute('aria-disabled'), forget().hasAttribute('disabled')]).toEqual(['false', false]);
    });

    it('結果顯示在改的那一列；前面的資料夾不見了，打開的名單還開著', () => {
        state.folders = listed({ choices: [{ id: 'Hana' }] });
        souls.outcome = { kind: 'failed' };
        souls.target = 'd1';
        const { rerender } = render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Drafts」' }));
        const rows = screen.getAllByRole('listitem');
        expect(rows[1].textContent).toMatch(/不確定有沒有改/);
        expect(rows[0].textContent).not.toMatch(/不確定有沒有改/);
        const { folders } = (state.folders as { data: Record<string, unknown[]> }).data;
        state.folders = listed({ choices: [{ id: 'Hana' }], folders: folders.slice(1) });
        rerender(<Shown status={ONLINE} />);
        expect(screen.getByRole('checkbox', { name: /Hana/ })).toBeDefined();
    });

    it('選過的靈魂讀不出來時說出來；沒開放但還記得的列出來', () => {
        state.folders = listed({ souls_unreadable: true, remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/選過的靈魂讀不出來：除了專案在用的，現在哪個靈魂都不能用這些資料夾/)).toBeDefined();
        expect(screen.queryByText(/還沒選靈魂/)).toBeNull(); // 可能選過，只是讀不到
        expect(screen.getByText('「Old」：Hana')).toBeDefined();
    });

    describe('專案也在用（ADR-0378）', () => {
        const PROJECTS = [{ id: 'p1', name: 'Alpha' }, { id: 'p2', name: 'Beta' }];
        const used = (changes: Record<string, unknown> = {}) => {
            const { folders } = (listed() as { data: Record<string, unknown[]> }).data;
            return listed({ folders: [{ ...(folders[0] as object), projects: PROJECTS, ...changes }, folders[1]], choices: CHOICES });
        };
        const CHOICES = [
            { id: 'Hana', shared: false },
            { id: 'Shared', shared: true },
            { id: 'Plain', shared: false, missing_tools: ['local_files'] },
        ];

        it('哪一個資料夾有專案在用，就寫在那一列', () => {
            state.folders = used();
            render(<Shown status={ONLINE} />);
            const rows = screen.getAllByRole('listitem').map((row) => row.textContent);
            expect(rows[0]).toMatch(/只有專案「Alpha」、「Beta」的對話能用/);
            expect(rows[1]).toMatch(/現在誰都不能用/);
        });

        it('讀不到有哪些專案在用：每一列都不說誰都不能用', () => {
            state.folders = listed({ projects_unread: true });
            render(<Shown status={ONLINE} />);
            expect(screen.getAllByText(/讀不到有沒有專案在用它/)).toHaveLength(2);
            expect(screen.queryByText(/誰都不能用/)).toBeNull();
        });

        async function takeOff(soul: string, outcome: SoulsOutcome) {
            state.folders = used({ souls: [soul] });
            souls.target = 'n1';
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Notes」' }));
            await act(async () => {
                fireEvent.click(screen.getByRole('checkbox', { name: new RegExp(soul) }));
            });
            souls.outcome = outcome;
            state.folders = used();
            rerender(<Shown status={ONLINE} />);
            return screen.getAllByRole('status')[0].textContent;
        }

        it('拿掉靈魂之後，它從專案還用得到：說是哪個專案，程式沒停的也照說', async () => {
            const text = await takeOff('Hana', { kind: 'done', stillStopping: 1, unseen: false });
            expect(text).toMatch(/還有 1 個沒有確認停下來.*「Hana」在專案「Alpha」、「Beta」的對話裡還用得到它。/);
        });

        it.each(['Shared', 'Gone', 'Plain'])('%s 連專案的也不能用（共有的、不在了、能力沒勾）：不說還用得到', async (soul) => {
            expect(await takeOff(soul, { kind: 'done', stillStopping: 0, unseen: false })).toBe('');
        });

        it('拿掉之後又勾回來：不再說還用得到', async () => {
            const nothing: SoulsOutcome = { kind: 'done', stillStopping: 0, unseen: false };
            expect(await takeOff('Hana', nothing)).toMatch(/還用得到/);
            await act(async () => {
                fireEvent.click(screen.getByRole('checkbox', { name: /Hana/ }));
            });
            expect(screen.getAllByRole('status')[0].textContent).toBe('');
        });

        it('沒收到結果：不說還用得到', async () => {
            expect(await takeOff('Hana', { kind: 'failed' })).not.toMatch(/還用得到/);
        });

        it('拿掉資料夾之前列出哪些專案在用；改成只能看不說', () => {
            state.folders = used({ writable: true });
            render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
            const warning = '專案「Alpha」、「Beta」也不再用它；之後重新開放，要在專案裡再選一次。';
            expect(screen.getByText(warning)).toBeDefined();
            fireEvent.click(screen.getByRole('button', { name: '把「Notes」改成只能看' }));
            expect(screen.queryByText(warning)).toBeNull();
        });

        it('拿掉資料夾之前讀不到專案：說讀不到，不當成沒有', () => {
            state.folders = listed({ projects_unread: true });
            render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
            expect(screen.getByText(/現在讀不到有沒有專案在用它；有的話也不再用它/)).toBeDefined();
        });

        it('確認框開著時名單更新了：照新的說', () => {
            state.folders = listed({ projects_unread: true });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
            state.folders = used();
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/^專案「Alpha」、「Beta」也不再用它/)).toBeDefined();
        });

        it('沒有專案在用：確認框不提專案', () => {
            state.folders = listed();
            render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
            expect(screen.queryByText(/^專案/)).toBeNull();
        });

        it.each([
            [{}, []],
            [{ projects: ['Alpha', 'Beta'] }, ['專案「Alpha」、「Beta」也不再用它。']],
            [{ projects_kept: true }, ['專案那邊沒有清掉：再開放同一個位置，用它的專案馬上又能用。']],
        ])('拿掉之後說專案那邊怎麼了 %j', (changes, texts) => {
            state.folders = listed({ folders: [] });
            revoking.outcome = done({ removed: true, ...changes });
            const { rerender } = render(<Shown status={ONLINE} />);
            expect(screen.getByText('已從開放名單拿掉「Notes」。')).toBeDefined();
            expect(screen.queryAllByText(/^專案/).map((one) => one.textContent)).toEqual(texts);
            revoking.outcome = done({ removed: true, souls_kept: true, ...changes });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/選過的靈魂沒清掉/)).toBeDefined();
            expect(screen.queryAllByText(/^專案/).map((one) => one.textContent)).toEqual(texts);
        });

        it('英文也說那是專案的名稱', async () => {
            await i18n.changeLanguage('en');
            try {
                state.folders = used();
                revoking.outcome = done({ removed: true, projects: ['Alpha'] });
                render(<Shown status={ONLINE} />);
                expect(screen.getByText(/only conversations in these projects may use it: "Alpha", "Beta"\.$/)).toBeDefined();
                expect(screen.getByText('These projects no longer use it either: "Alpha".')).toBeDefined();
                fireEvent.click(screen.getByRole('button', { name: 'Remove "Notes"' }));
                expect(screen.getByText(/^These projects will stop using it too: "Alpha", "Beta"\./)).toBeDefined();
            } finally {
                await i18n.changeLanguage('zh-TW');
            }
        });
    });

    it('沒列出的個數，也說靈魂用不到', () => {
        state.folders = listed({ omitted: 3 });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/還有 3 個沒有列出.*哪個靈魂都用不到/)).toBeDefined();
    });

    it.each([
        ['waiting', '正在等小幫手回報開放中的資料夾。等很久的話，請看小幫手主視窗。'],
        ['stale', '小幫手一陣子沒有回報，看不到目前開放的資料夾。原因請看小幫手主視窗。'],
        ['offline', '小幫手沒有連線，看不到目前開放的資料夾。'],
    ])('%s：不顯示舊清單', (listState, text) => {
        state.folders = { kind: 'loaded', data: { state: listState, exposed: false, folders: null, omitted: 0 } };
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(text)).toBeDefined();
        expect(screen.queryByText('Notes')).toBeNull();
    });

    it('一個都沒開放', () => {
        state.folders = listed({ folders: [] });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText('還沒有開放任何資料夾。')).toBeDefined();
    });

    it.each<[string, Folders]>([
        ['讀取中', { kind: 'loading' }],
        ['讀不到', { kind: 'failed' }],
        ['一個都沒開放', listed({ folders: [] })],
        ['有開放的', listed()],
    ])('看得到圖片、會送給廠商那一段一直都在：%s（ADR-0399）', (_when, folders) => {
        state.folders = folders;
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/看得懂圖的靈魂，也看得到這些資料夾裡的圖片.*照片裡記的拍攝地點也一起送。$/)).toBeDefined();
    });

    it('不是配對的人', () => {
        state.folders = { kind: 'denied' };
        souls.outcome = { kind: 'done', stillStopping: 2, unseen: false }; // 配對剛被別人換掉
        souls.target = 'n1';
        render(<Shown status={ONLINE} />);
        expect(screen.getByText('只有產生配對碼的人看得到開放中的資料夾。')).toBeDefined();
        expect(screen.queryAllByRole('status').map((one) => one.textContent).join('')).toBe('');
    });

    it('讀不到', () => {
        state.folders = { kind: 'failed' };
        render(<Shown status={ONLINE} />);
        expect(screen.getByText('讀不到開放中的資料夾，請稍後再試。')).toBeDefined();
    });

    // --- 拿掉、改成只能看（ADR-0330 2b） ---

    it('可以改的有兩個按鈕，只能看的只有「拿掉」', () => {
        state.folders = listed();
        render(<Shown status={ONLINE} />);
        expect(screen.getByRole('button', { name: '把「Drafts」改成只能看' })).toBeDefined();
        expect(screen.getByRole('button', { name: '拿掉「Drafts」' })).toBeDefined();
        expect(screen.getByRole('button', { name: '拿掉「Notes」' })).toBeDefined();
        expect(screen.queryByRole('button', { name: '把「Notes」改成只能看' })).toBeNull();
    });

    describe('可以跑程式的資料夾（ADR-0353 PR 7b）', () => {
        const program = { id: 'g1', souls: [], name: 'Game', path: 'D:\\Game', writable: true, executable: true, usable: true };

        it.each([
            [true, '可以上網'],
            [false, '不能上網'],
            [null, null],
            [undefined, null],
        ])('能不能上網照小幫手說的（%s）；沒說就寫看不到，也不能關', (network, text) => {
            state.folders = listed({ folders: [{ ...program, network }] });
            render(<Shown status={ONLINE} />);
            const said = screen.queryByText(/(可以|不能)上網$/);
            expect(said?.textContent?.replace(/^\W*· /, '') ?? null).toBe(text);
            const button = screen.queryByRole('button', { name: '關掉「Game」上網' });
            expect(button !== null).toBe(network === true);
            expect(screen.queryByText(/現在看不到能不能上網.*0\.19\.0/) !== null).toBe(network == null);
        });

        it('不能跑程式的資料夾不提上網', () => {
            state.folders = listed({ folders: [{ ...program, executable: false, network: null }] });
            render(<Shown status={ONLINE} />);
            expect(screen.queryByText(/上網/, { selector: 'li *' })).toBeNull();
        });

        it.each([
            [false, true],
            [true, false],
            [null, false],
        ])('拿掉時提醒重新開放會變回可以上網：只有關著的才說（%s），照最新的清單', (network, told) => {
            const reminder = /之後從小幫手主視窗重新開放，會變回可以上網；從這裡新增的話，要不要上網再選一次。/;
            state.folders = listed({ folders: [{ ...program, network: told }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Game」' }));
            expect(screen.queryByText(reminder) !== null).toBe(!told);
            state.folders = listed({ folders: [{ ...program, network }] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByText(reminder) !== null).toBe(told);
        });

        /** 按了、確定了，小幫手回 ``answer``。 */
        async function press(button: string, answer: RevokeOutcome) {
            revoking.revoke.mockResolvedValueOnce(answer);
            fireEvent.click(screen.getByRole('button', { name: button }));
            await act(async () => {
                fireEvent.click(screen.getByRole('button', { name: '確定' }));
            });
        }

        it.each([
            ['已經關掉了', '關掉「Game」上網', { ...program, network: true }, { ...program, network: false }],
            ['變成可以跑程式', '把「Game」改成只能看', { ...program, executable: false }, { ...program, network: true }],
            ['已經只能看了', '把「Game」改成只能看', { ...program, executable: false }, { ...program, executable: false, writable: false }],
        ])('問題開著時清單變了（%s）：收起來，之後也不再冒出來', (_why, button, before, after) => {
            state.folders = listed({ folders: [before] });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: button }));
            expect(screen.getByRole('button', { name: '確定' })).toBeDefined();
            state.folders = listed({ folders: [after] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByRole('button', { name: '確定' })).toBeNull();
            state.folders = listed({ folders: [before] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByRole('button', { name: '確定' })).toBeNull();
        });

        it('問要不要拿掉時變成可以跑程式：照最新的說', () => {
            state.folders = listed({ folders: [{ ...program, executable: false }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: /拿掉/ }));
            expect(screen.queryByText(/正在跑的程式/)).toBeNull();
            state.folders = listed({ folders: [{ ...program, network: false }] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/確定.*「Game」.*程式/)).toBeDefined();
            expect(screen.getByText(/變回可以上網/)).toBeDefined();
        });

        it('剛收到結果就畫出一份舊的清單：「已關掉」還在；資料夾從清單拿掉之後才不再說', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            await press('關掉「Game」上網', done({ name: 'Game', network: false }));
            revoking.outcome = done({ name: 'Game', network: false });
            state.folders = listed({ folders: [{ ...program, network: true }] }); // 改之前就算好的
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/已關掉「Game」上網/)).toBeDefined();
            state.folders = listed({ folders: [] });
            rerender(<Shown status={ONLINE} />);
            state.folders = listed({ folders: [{ ...program, network: null }] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByText(/已關掉「Game」上網/)).toBeNull();
        });

        it('關掉之後一直讀不到清單，讀到時已經又可以上網：不再說「已關掉」', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            await press('關掉「Game」上網', done({ name: 'Game', network: false }));
            revoking.outcome = done({ name: 'Game', network: false });
            state.folders = { kind: 'failed' };
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/已關掉「Game」上網/)).toBeDefined();
            state.folders = listed({ folders: [{ ...program, network: true }] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByText(/已關掉「Game」上網/)).toBeNull();
        });

        it('改成只能看時剛好變成可以跑程式、又沒存成：小幫手是整筆拿掉，照拿掉的說', async () => {
            state.folders = listed({ folders: [{ ...program, executable: false, network: null }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            await press('把「Game」改成只能看', failed('stopped_not_saved'));
            revoking.outcome = failed('stopped_not_saved');
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/「Game」已經停用.*選過的靈魂和用它的專案還記著/)).toBeDefined();
        });

        it('重新開放成可以上網之後，不再留著「已關掉」', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            await press('關掉「Game」上網', done({ name: 'Game', network: false }));
            revoking.outcome = done({ name: 'Game', network: false });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/已關掉「Game」上網/)).toBeDefined();
            for (let round = 0; round < 3; round += 1) {
                state.folders = listed({ folders: [{ ...program, network: false }] });
                rerender(<Shown status={ONLINE} />);
                expect(screen.getByText(/已關掉「Game」上網/)).toBeDefined();
            }
            state.folders = listed({ folders: [{ ...program, network: true }] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByText(/已關掉「Game」上網/)).toBeNull();
            for (const later of [{ kind: 'failed' } as const, listed({ folders: [{ ...program, network: null }] })]) {
                state.folders = later; // 清單讀不到、說不清楚時也不能又冒出來
                rerender(<Shown status={ONLINE} />);
                expect(screen.queryByText(/已關掉「Game」上網/)).toBeNull();
            }
        });

        it('等小幫手回覆時剛好重讀到還沒改的清單：收到之後照樣說「已關掉」', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            const answer = done({ name: 'Game', network: false });
            let reply: (outcome: RevokeOutcome) => void = () => {};
            revoking.revoke.mockReturnValueOnce(new Promise<RevokeOutcome>((resolve) => { reply = resolve; }));
            fireEvent.click(screen.getByRole('button', { name: '關掉「Game」上網' }));
            fireEvent.click(screen.getByRole('button', { name: '確定' }));
            state.folders = listed({ folders: [{ ...program, network: true }] });
            rerender(<Shown status={ONLINE} />);
            revoking.outcome = answer;
            await act(async () => reply(answer));
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/已關掉「Game」上網/)).toBeDefined();
        });

        it('停了但沒存成：拿掉的說靈魂還記著，關掉上網的不說', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            await press('拿掉「Game」', failed('stopped_not_saved'));
            revoking.outcome = failed('stopped_not_saved');
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/「Game」已經停用.*選過的靈魂和用它的專案還記著/)).toBeDefined();
            await press('關掉「Game」上網', failed('stopped_not_saved'));
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/裡面的程式會停下，但小幫手存不了名單/)).toBeDefined();
            expect(screen.queryByText(/還記著/)).toBeNull();
        });

        it('關掉上網：先說清楚會怎樣，確定了才送，結果照實說', async () => {
            state.folders = listed({ folders: [{ ...program, network: true }] });
            revoking.revoke.mockResolvedValueOnce(done({ name: 'Game', network: false }));
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '關掉「Game」上網' }));
            const asked = screen.getByText(/確定關掉「Game」上網/).textContent ?? '';
            expect(asked).toMatch(/正在跑的程式會停/);
            expect(asked).toMatch(/靈魂自己的上網工具不受影響/);
            expect(asked).toMatch(/要再打開，按那一列的「放寬設定」。/);
            expect(revoking.revoke).not.toHaveBeenCalled();
            await act(async () => {
                fireEvent.click(screen.getByRole('button', { name: '確定' }));
            });
            expect(revoking.revoke).toHaveBeenCalledWith({ name: 'Game', path: 'D:\\Game' }, 'no_network');
            expect(state.onChanged).toHaveBeenCalledTimes(1);
            revoking.outcome = done({ name: 'Game', network: false });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText('已關掉「Game」上網：關掉之前開始的程式會停下，之後在裡面跑的都連不出去。')).toBeDefined();
        });

        it('寫「可以跑程式」，只能拿掉，旁邊有使用規則', () => {
            state.folders = listed({ folders: [program] });
            render(<Shown status={ONLINE} />);
            expect(screen.getByText('可以跑程式')).toBeDefined();
            expect(screen.queryByText('可以改')).toBeNull();
            expect(screen.queryByRole('button', { name: /改成只能看/ })).toBeNull();
            expect(screen.getByText(/不要用你自己的身分執行/)).toBeDefined();
        });

        it('拿掉時說清楚：檔案不動、程式會停、權限不會改回來', () => {
            state.folders = listed({ folders: [program] });
            render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '拿掉「Game」' }));
            expect(screen.getByText(/檔案不會動，但裡面正在跑的程式會停.*權限不會自動改回/)).toBeDefined();
        });

        it('沒有這種資料夾就不顯示使用規則', () => {
            state.folders = listed();
            render(<Shown status={ONLINE} />);
            expect(screen.queryByText(/不要用你自己的身分執行/)).toBeNull();
        });
    });

    describe('放寬設定（ADR-0384）', () => {
        const one = { id: 'g1', souls: [], name: 'Game', path: 'D:\\Game', writable: true, executable: false, usable: true, network: null };
        const program = { ...one, executable: true };
        const more = () => screen.queryAllByRole('button', { name: /^(放寬|重新開放)/ }).map((button) => button.getAttribute('aria-label'));

        it.each([
            ['只能看的', { ...one, writable: false }, ['放寬「Game」的設定']],
            ['可以改的', one, ['放寬「Game」的設定']],
            ['暫停中的一般資料夾：還能改成可以跑程式', { ...one, usable: false }, ['放寬「Game」的設定']],
            ['可以跑程式、不能上網', { ...program, network: false }, ['放寬「Game」的設定']],
            ['已經最寬', { ...program, network: true }, []],
            ['停用中', { ...program, network: true, usable: false }, ['重新開放「Game」']],
            ['不知道能不能上網：Touka 一定會請人重看', { ...program, network: null, usable: false }, []],
        ])('%s：按鈕是 %j', (_, folder, expected) => {
            state.folders = listed({ folders: [folder] });
            render(<Shown status={ONLINE} />);
            expect(more()).toEqual(expected);
        });

        it.each([false, null])('小幫手還不收（%s）：沒有按鈕', (available) => {
            state.work = { ...state.work, available };
            state.folders = listed({ folders: [one] });
            render(<Shown status={ONLINE} />);
            expect(more()).toEqual([]);
        });

        it('小幫手被看見時也不能放寬', () => {
            state.folders = listed({ folders: [one], exposed: true });
            render(<Shown status={ONLINE} />);
            expect(more()).toEqual([]);
        });

        it('填到一半斷線、被拒絕之後讀不到名單：表單、選好的和原因都還在；關掉後回到清單', async () => {
            const send = vi.fn(async (): Promise<WorkspaceRefusal | null> => ({ kind: 'not_done', code: 'helper_offline' }));
            state.work = { ...state.work, send };
            state.folders = listed({ folders: [{ ...one, writable: false }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '放寬「Game」的設定' }));
            fireEvent.click(screen.getByRole('radio', { name: /^可以改/ }));
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '送到小幫手' })); });
            state.folders = { kind: 'failed' };
            state.work = { ...state.work, blocked: 'offline' };
            rerender(<Shown status={{ ...ONLINE, online: false }} />);
            expect(screen.getByRole('alert').textContent).toBe('沒有送出。小幫手沒有開著。');
            expect(screen.getByRole<HTMLInputElement>('radio', { name: /^可以改/ }).checked).toBe(true);
            fireEvent.click(screen.getByRole('button', { name: '取消' }));
            expect(screen.queryByRole('dialog')).toBeNull();
        });

        it('表單開著時別處把它改寬了：照新的名單，不會送出比現在窄的', () => {
            state.folders = listed({ folders: [{ ...one, writable: false }] });
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '放寬「Game」的設定' }));
            state.folders = listed({ folders: [one] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getAllByRole('radio').map((radio) => radio.closest('label')?.textContent)).toEqual([
                expect.stringMatching(/^可以改（現在）/), expect.stringMatching(/^可以跑程式/),
            ]);
        });

        const OWN = { ticket: 't1', state: 'done', code: null, id: 'g1', name: 'Game', adding: false, souls_saved: null, mine: true, program: false } as const;
        it.each([
            ['同一個改好了', OWN, false],
            ['還在等電腦上的人', { ...OWN, state: 'asking' } as const, true],
            ['改好的是別的資料夾', { ...OWN, id: 'x9' }, true],
        ])('改成只能看之後又放寬，%s：上次的結果才收掉', async (_, own, stays) => {
            const said = () => screen.queryByText(/已把「Game」改成只能看/) !== null;
            state.folders = listed({ folders: [one] });
            const { rerender } = render(<Shown status={ONLINE} />);
            /** 改成只能看，做好了。 */
            const shrink = async () => {
                revoking.revoke.mockImplementationOnce(async () => (revoking.outcome = done({ name: 'Game', writable: false })));
                fireEvent.click(screen.getByRole('button', { name: '把「Game」改成只能看' }));
                await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            };
            await shrink();
            expect(said()).toBe(true);
            state.work = { ...state.work, own };
            rerender(<Shown status={ONLINE} />);
            expect(said()).toBe(stays);
            await shrink(); // 再縮小一次：上一件放寬是更早的事，照樣要說
            expect(said()).toBe(true);
        });

        it.each([
            [true, /只能看檔案，不能跑程式/],
            [false, /選了也用不到/],
        ])('少勾 local_terminal 的靈魂：小幫手看得到裡面（%s）才說還能看', (looks, note) => {
            state.folders = listed({ folders: [program], choices: [{ id: 'Yuki', missing_tools: ['local_terminal'] }], sets_workspaces: looks });
            render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Game」' }));
            expect(screen.getByRole('checkbox').closest('label')?.textContent).toMatch(note);
        });

        it('拿掉只能看的靈魂：從專案還看得到，也要說', async () => {
            const used = { ...program, projects: [{ id: 'p1', name: 'Alpha' }] };
            const told = { choices: [{ id: 'Yuki', shared: false, missing_tools: ['local_terminal'] }], sets_workspaces: true };
            state.folders = listed({ folders: [{ ...used, souls: ['Yuki'] }], ...told });
            souls.target = 'g1';
            const { rerender } = render(<Shown status={ONLINE} />);
            fireEvent.click(screen.getByRole('button', { name: '選哪些靈魂可以用「Game」' }));
            await act(async () => { fireEvent.click(screen.getByRole('checkbox')); });
            souls.outcome = { kind: 'done', stillStopping: 0, unseen: false };
            state.folders = listed({ folders: [used], ...told });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getAllByRole('status')[0].textContent).toMatch(/「Yuki」在專案「Alpha」的對話裡還用得到它/);
        });
    });

    it('按了先確認，取消就不送', () => {
        state.folders = listed();
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
        expect(screen.getByText('確定從開放名單拿掉「Notes」？代理人就用不到它了，選過的靈魂也會清掉；要加回，按「新增工作區」；沒看到這個按鈕，就到小幫手主視窗，再重新選靈魂。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        expect(revoking.revoke).not.toHaveBeenCalled();
        expect(screen.queryByText(/確定從開放名單拿掉/)).toBeNull();
    });

    describe('按了之後看得到、也念得到', () => {
        const row = (name: string) => screen.getByText(name).closest('li') as HTMLElement;
        const press = (name: string) => {
            const button = screen.getByRole('button', { name });
            button.focus();
            fireEvent.click(button);
            return button;
        };

        it('問題就在按的那一列，焦點也過去；取消就回到按的按鈕', () => {
            state.folders = listed();
            render(<Shown status={ONLINE} />);
            const button = press('拿掉「Notes」');
            const question = within(row('Notes')).getByText(/確定從開放名單拿掉「Notes」/);
            expect(question).toHaveFocus();
            fireEvent.click(screen.getByRole('button', { name: '取消' }));
            expect(button).toHaveFocus();
        });

        it('改按另一個：問新的那一個，焦點跟著過去', () => {
            state.folders = listed();
            render(<Shown status={ONLINE} />);
            press('拿掉「Drafts」');
            press('把「Drafts」改成只能看');
            expect(within(row('Drafts')).getByText(/確定把「Drafts」改成只能看/)).toHaveFocus();
            press('拿掉「Notes」');
            expect(within(row('Notes')).getByText(/確定從開放名單拿掉「Notes」/)).toHaveFocus();
            expect(screen.getAllByRole('button', { name: '確定' })).toHaveLength(1);
        });

        it('按了確定：焦點不會不見，等的時候和結果都在那一列會念的區塊裡', async () => {
            state.folders = listed();
            let answer = (_outcome: RevokeOutcome) => {};
            revoking.revoke.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
            const { rerender } = render(<Shown status={ONLINE} />);
            press('把「Drafts」改成只能看');
            const before = within(row('Drafts')).getAllByRole('status');
            fireEvent.click(screen.getByRole('button', { name: '確定' }));
            revoking.pending = true;
            rerender(<Shown status={ONLINE} />);
            const waiting = within(row('Drafts')).getByText('正在請小幫手改，通常 30 秒內。').closest('[role="status"]');
            // 是同一個區塊：後來才出現的，讀螢幕的軟體不會念
            expect(before).toContain(waiting);
            expect(waiting).toHaveFocus();
            revoking.pending = false;
            revoking.outcome = failed('io_error');
            await act(async () => { answer(failed('io_error')); });
            rerender(<Shown status={ONLINE} />);
            expect(waiting).toHaveTextContent('小幫手存不了名單，沒有改');
            expect(within(row('Notes')).queryByText(/小幫手存不了名單/)).toBeNull();
        });

        it('那一列不在了：結果在清單下面會念的區塊裡', async () => {
            state.folders = listed();
            revoking.revoke.mockResolvedValueOnce(done({ removed: true }));
            const { rerender } = render(<Shown status={ONLINE} />);
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = done({ removed: true });
            state.folders = listed({ folders: [{ id: 'd1', name: 'Drafts', path: 'E:\\Drafts', writable: true, usable: false, souls: [] }] });
            rerender(<Shown status={ONLINE} />);
            const said = screen.getByText('已從開放名單拿掉「Notes」。');
            expect(said.closest('[role="status"]')).toHaveFocus(); // 焦點跟著過去，手機上才看得到
            expect(said.closest('li')).toBeNull();
            // 只搬一次：之後斷線又連回來，不能把人的畫面拉過去
            (document.activeElement as HTMLElement).blur();
            rerender(<Shown status={{ ...ONLINE, online: false }} />);
            rerender(<Shown status={ONLINE} />);
            expect(document.body).toHaveFocus();
        });

        it('結果出來時人已經在別的地方：不搶焦點', async () => {
            state.folders = listed();
            revoking.revoke.mockResolvedValueOnce(done({ removed: true }));
            const { rerender } = render(<Shown status={ONLINE} />);
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            const elsewhere = screen.getByRole('button', { name: '拿掉「Drafts」' });
            elsewhere.focus();
            revoking.outcome = done({ removed: true });
            state.folders = listed({ folders: [{ id: 'd1', name: 'Drafts', path: 'E:\\Drafts', writable: true, usable: false, souls: [] }] });
            rerender(<Shown status={ONLINE} />);
            expect(elsewhere).toHaveFocus();
        });

        it('提醒的話和「確定」綁在一起：直接按 Tab 過去的人也聽得到', () => {
            state.folders = listed({ folders: [{
                id: 'g1', name: 'Game', path: 'D:\\Game', writable: true, usable: true, executable: true, network: false,
                souls: [], projects: [{ id: 'p1', name: '企劃' }],
            }] });
            render(<Shown status={ONLINE} />);
            press('拿掉「Game」');
            const sure = screen.getByRole('button', { name: '確定' });
            expect(sure).toHaveAccessibleDescription(/變回可以上網.*「企劃」/);
            fireEvent.click(screen.getByRole('button', { name: '取消' }));
        });

        it('還在問要不要拿掉，那一列就先不見了：問題收起來，不搶焦點', () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            press('拿掉「Notes」');
            const elsewhere = screen.getByRole('button', { name: '拿掉「Drafts」' });
            elsewhere.focus();
            state.folders = listed({ folders: [DRAFTS] });
            rerender(<Shown status={ONLINE} />);
            expect(elsewhere).toHaveFocus();
            expect(screen.queryByRole('button', { name: '確定' })).toBeNull();
        });

        it('沒有改成，過很久那一列才不見：畫面不會自己跳到那一句', async () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            revoking.revoke.mockResolvedValueOnce(failed('io_error'));
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = failed('io_error');
            rerender(<Shown status={ONLINE} />);
            (document.activeElement as HTMLElement).blur();
            state.folders = listed({ folders: [DRAFTS] }); // 人照提示到主視窗拿掉了
            rerender(<Shown status={ONLINE} />);
            expect(document.body).toHaveFocus();
        });

        it('停了卻沒存成，那一列也馬上不見：焦點照樣跟過去', async () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            revoking.revoke.mockResolvedValueOnce(failed('stopped_not_saved'));
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = failed('stopped_not_saved');
            state.folders = listed({ folders: [DRAFTS] });
            rerender(<Shown status={ONLINE} />);
            expect(screen.getByText(/「Notes」已經停用/).closest('[role="status"]')).toHaveFocus();
        });

        it('拿掉了、靈魂沒清掉：「清掉」真的在下面，按了就不再說沒清掉', async () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            revoking.revoke.mockResolvedValueOnce(done({ removed: true, souls_kept: true }));
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = done({ removed: true, souls_kept: true });
            const reread = () => {
                state.folders = listed({
                    folders: [DRAFTS],
                    remembered: [{ id: 'n1', name: 'Notes', souls: ['Hana'] }, { id: 'b2', name: 'Old', souls: ['Hana'] }],
                });
                rerender(<Shown status={ONLINE} />);
            };
            reread();
            const said = screen.getByText(/選過的靈魂沒清掉.*請在下面按「清掉」/);
            const clear = screen.getByRole('button', { name: '清掉「Notes」記得的靈魂' });
            expect(said.compareDocumentPosition(clear) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '清掉「Old」記得的靈魂' })); });
            reread();
            expect(screen.getByText(/選過的靈魂沒清掉/)).toBeDefined(); // 清的是別的
            await act(async () => { fireEvent.click(clear); });
            expect(screen.queryByText(/選過的靈魂沒清掉/)).toBeNull();
        });

        it('停了卻沒存成，再按「清掉」：要人重開後再看的那一句還在', async () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            revoking.revoke.mockResolvedValueOnce(failed('stopped_not_saved'));
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = failed('stopped_not_saved');
            state.folders = listed({ folders: [DRAFTS], remembered: [{ id: 'n1', name: 'Notes', souls: ['Hana'] }] });
            rerender(<Shown status={ONLINE} />);
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '清掉「Notes」記得的靈魂' })); });
            expect(screen.getByText(/「Notes」已經停用/)).toBeDefined();
        });

        it('沒有改成的，名單再怎麼變也照樣說', async () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            revoking.revoke.mockResolvedValueOnce(failed('stopped_not_saved'));
            press('拿掉「Drafts」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = failed('stopped_not_saved');
            for (let round = 0; round < 3; round += 1) {
                state.folders = listed({ folders: [NOTES] });
                rerender(<Shown status={ONLINE} />);
                expect(screen.getByText(/「Drafts」已經停用/)).toBeDefined();
            }
        });

        const NOTES = { id: 'n1', name: 'Notes', path: 'D:\\Example\\Notes', writable: false, usable: true, souls: [] };
        const DRAFTS = { id: 'd1', name: 'Drafts', path: 'E:\\Drafts', writable: true, usable: true, souls: [] };
        it.each([
            ['拿掉的又開放了', '拿掉「Notes」', { removed: true }, /已從開放名單拿掉「Notes」/, [DRAFTS], [NOTES, DRAFTS]],
            ['又改回可以改', '把「Drafts」改成只能看', { name: 'Drafts', writable: false }, /已把「Drafts」改成只能看/,
                [NOTES, { ...DRAFTS, writable: false }], [NOTES, DRAFTS]],
            ['改成只能看之後又拿掉了', '把「Drafts」改成只能看', { name: 'Drafts', writable: false }, /已把「Drafts」改成只能看/,
                [NOTES, { ...DRAFTS, writable: false }], [NOTES]],
        ])('人在小幫手主視窗把%s：那一列不再寫舊的結果', async (_what, button, result, said, after, again) => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            const show = (folders: object[]) => {
                state.folders = listed({ folders });
                rerender(<Shown status={ONLINE} />);
            };
            revoking.revoke.mockResolvedValueOnce(done(result));
            press(button);
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            revoking.outcome = done(result);
            show([NOTES, DRAFTS]); // 改之前就在路上的那一份，不算
            expect(screen.getByText(said)).toBeDefined();
            show(after);
            show(after);
            expect(screen.getByText(said)).toBeDefined();
            show(again);
            expect(screen.queryByText(said)).toBeNull();
            if (!again.some((one) => button.includes(one.name))) expect(document.body).toHaveFocus(); // 沒有話要說，不搬焦點
        });

        it.each([
            ['那一列還在', ONLINE],
            ['小幫手斷線了', { ...ONLINE, online: false }],
        ])('按完點了空白處，結果才出來，而且%s：不搬焦點，畫面不會自己跳走', async (_what, status) => {
            state.folders = listed();
            revoking.revoke.mockResolvedValueOnce(done({ removed: true }));
            const { rerender } = render(<Shown status={ONLINE} />);
            press('拿掉「Notes」');
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: '確定' })); });
            (document.activeElement as HTMLElement).blur();
            revoking.outcome = done({ removed: true });
            rerender(<Shown status={status} />);
            expect(screen.getByText(/已從開放名單拿掉「Notes」/)).toBeDefined();
            expect(document.body).toHaveFocus();
        });

        it('斷線時收起來的問題，連回來不會自己又跳出來搶焦點', () => {
            state.folders = listed();
            const { rerender } = render(<Shown status={ONLINE} />);
            press('拿掉「Notes」');
            rerender(<Shown status={{ ...ONLINE, online: false }} />);
            rerender(<Shown status={ONLINE} />);
            expect(screen.queryByText(/確定從開放名單拿掉/)).toBeNull();
        });
    });

    it('確認後送出名稱、路徑與改法，成功就馬上重讀清單', async () => {
        state.folders = listed();
        revoking.revoke.mockResolvedValueOnce(done({ name: 'Drafts', writable: false }));
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '把「Drafts」改成只能看' }));
        expect(screen.getByText('確定把「Drafts」改成只能看？代理人就不能改裡面的東西；要改回可以改，按那一列的「放寬設定」；沒看到這個按鈕，就到小幫手主視窗。')).toBeDefined();
        await act(async () => {
            fireEvent.click(screen.getByRole('button', { name: '確定' }));
        });
        expect(revoking.revoke).toHaveBeenCalledWith({ name: 'Drafts', path: 'E:\\Drafts' }, 'read_only');
        expect(state.onChanged).toHaveBeenCalledOnce();
    });

    it('沒有成功就不重讀', async () => {
        state.folders = listed();
        revoking.revoke.mockResolvedValueOnce(failed('not_found'));
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
        await act(async () => {
            fireEvent.click(screen.getByRole('button', { name: '確定' }));
        });
        expect(revoking.revoke).toHaveBeenCalledWith({ name: 'Notes', path: 'D:\\Example\\Notes' }, 'remove');
        expect(state.onChanged).not.toHaveBeenCalled();
    });

    it('送出中按鈕停用', () => {
        state.folders = listed();
        revoking.pending = true;
        render(<Shown status={ONLINE} />);
        expect((screen.getByRole('button', { name: '拿掉「Notes」' }) as HTMLButtonElement).disabled).toBe(true);
        expect(screen.getByText('正在請小幫手改，通常 30 秒內。')).toBeDefined();
    });

    it('有結果時小幫手斷線：結果照樣看得到，清單與按鈕不顯示', () => {
        state.folders = listed();
        revoking.outcome = failed('result_unknown');
        render(<Shown status={{ ...ONLINE, online: false }} />);
        expect(screen.getByText('不確定有沒有改，請看清單或小幫手主視窗。')).toBeDefined();
        expect(screen.queryByText('Notes')).toBeNull();
        expect(screen.queryByRole('button', { name: /拿掉/ })).toBeNull();
    });

    it('送出中小幫手斷線：仍寫正在請小幫手改', () => {
        state.folders = listed();
        revoking.pending = true;
        render(<Shown status={{ ...ONLINE, online: false }} />);
        expect(screen.getByText('正在請小幫手改，通常 30 秒內。')).toBeDefined();
        expect(screen.queryByText('Notes')).toBeNull();
    });

    it('確認到一半小幫手斷線：確認收起來，上次的結果還在', () => {
        state.folders = listed();
        revoking.outcome = failed('not_found');
        const { rerender } = render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
        expect(screen.getByText(/確定從開放名單拿掉「Notes」/)).toBeDefined();
        rerender(<Shown status={{ ...ONLINE, online: false }} />);
        expect(screen.queryByText(/確定從開放名單拿掉/)).toBeNull();
        expect(screen.getByText('名單已經變了，沒有改。請重新整理。')).toBeDefined();
    });

    it.each([
        [done({ removed: true }), '已從開放名單拿掉「Notes」。'],
        [done({ name: 'Drafts', writable: false }), '已把「Drafts」改成只能看。'],
        [failed('not_found'), '名單已經變了，沒有改。請重新整理。'],
        [failed('helper_exposed'), '小幫手為了安全停止服務中，沒有改。'],
        [failed('bad_signature'), '小幫手驗不過 Touka 的章，沒有改。請重新產生配對碼。'],
        [failed('needs_new_pairing'), '這個配對沒有鑰匙，沒有改。請重新產生配對碼。'],
        [failed('io_error'), '小幫手存不了名單，沒有改（看小幫手主視窗）。'],
        [failed('run_not_executable'), '名單已經變了，沒有改。請重新整理。'],
        [failed('stopped_not_saved'), /裡面的程式會停下，但小幫手存不了名單/],
        [failed('helper_offline'), '小幫手沒有連線，沒有改。請打開小幫手後再按一次。'],
        [failed('helper_busy'), '小幫手正忙，沒有改。請稍後再試。'],
        [failed('timed_out'), '還沒交給小幫手，沒有改。'],
        [failed('pairing_changed'), '還沒交給小幫手，沒有改。'],
        [failed('result_unknown'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [failed('bad_result'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [failed('something_new'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [{ kind: 'denied', code: 'LOCAL_HELPER_NOT_PAIRED_HUMAN' }, '只有產生配對碼的人可以改，沒有改。'],
        [{ kind: 'denied', code: null }, '沒有權限，沒有改。'],
        [{ kind: 'failed' }, '不確定有沒有改，請看清單或小幫手主視窗。'],
    ] as [RevokeOutcome, string | RegExp][])('結果 %j', (outcome, text) => {
        state.folders = listed();
        revoking.outcome = outcome;
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(text)).toBeDefined();
    });
});

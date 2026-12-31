/**
 * ADR-0384：從 Touka 新增、放寬工作區的表單。送出去的要剛好是人看到、選好的那幾樣：
 * 不能比現在窄，也不能多帶沒問過的（Python、上網）；沒送出去時，填好的不能不見。
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import '@/lib/i18n';
import en from '@/locales/en/translation.json';
import type { LocalWorkspaces, WorkspaceRefusal } from '@/hooks/settings/useLocalWorkspace';
import type { LocalFolderView, LocalSoulChoice, LocalWorkspaceWish } from '@/lib/types';

const held = vi.hoisted(() => ({ lease: {} as { kind: string; data?: Record<string, unknown> }, reads: [] as boolean[] }));
vi.mock('@/hooks/settings/useLocalLease', () => ({
    useLocalLease: (enabled: boolean) => { held.reads.push(enabled); return { lease: held.lease }; },
}));

import { LocalWorkspaceAdd, LocalWorkspaceDialog } from '../LocalWorkspaceDialog';

const send = vi.fn<(wish: LocalWorkspaceWish) => Promise<WorkspaceRefusal | null>>();
const CHOICES: LocalSoulChoice[] = [
    { id: 'Hana', missing_tools: [], shared: false },
    { id: 'Looker', missing_tools: ['local_terminal'], shared: false },
    { id: 'Shared', missing_tools: [], shared: true },
];
const WORK: LocalWorkspaces = {
    available: true, blocked: null, progress: null, own: null, choices: CHOICES, sending: false, send,
    creates: false, places: [],
};
const FOLDER: LocalFolderView = {
    id: 'k1', name: 'Games', path: 'x/Games', writable: false, executable: false, network: null, usable: true, souls: ['Hana'],
};
const PLAIN = { network: false, python: false, adding: false, souls: [] };

interface Shown { work?: Partial<LocalWorkspaces>; folder?: LocalFolderView; project?: string }

/** 新增用自己的按鈕；放寬的按鈕在那一列上，這裡用一個假的。 */
function Host({ work, folder, project }: Shown) {
    const [widening, setWidening] = useState(false);
    const now = { ...WORK, ...work };
    if (!folder) return <LocalWorkspaceAdd work={now} project={project} />;
    return (
        <>
            <button onClick={() => setWidening(true)}>放寬</button>
            {widening && <LocalWorkspaceDialog work={now} folder={folder} onClose={() => setWidening(false)} />}
        </>
    );
}

function open(props: Shown, title: string) {
    const view = render(<Host {...props} />);
    const button = screen.getByRole('button');
    button.focus();
    fireEvent.click(button);
    expect(screen.getByRole('dialog', { name: title })).toBeInTheDocument();
    return { again: (now: Shown) => view.rerender(<Host {...props} {...now} />) };
}
const add = (props: Shown = {}) => open(props, '新增工作區');
const widen = (more: Partial<LocalFolderView>, title = '放寬「Games」的設定') => open({ folder: { ...FOLDER, ...more } }, title);

const radio = (name: string) => screen.getByRole<HTMLInputElement>('radio', { name: new RegExp(`^${name}`) });
const radios = () => screen.queryAllByRole('radio').map((one) => one.closest('label')?.querySelector('span')?.firstChild?.textContent);
const tick = (name: string) => screen.queryByRole('checkbox', { name: new RegExp(`^${name}`) });
const type = (path: string) => fireEvent.change(screen.getByLabelText('資料夾路徑'), { target: { value: path } });
const submit = () => screen.getByRole<HTMLButtonElement>('button', { name: '送到小幫手' });
const press = () => act(async () => { fireEvent.click(submit()); });
const sent = () => send.mock.calls.at(-1)?.[0];

/** 租約現在怎樣；沒有特別說的測試都是「租約開著」，表單裡沒有那一格。 */
const leaseIs = (state: string, blocked: string[] = []) => { held.lease = { kind: 'loaded', data: { state, blocked, paused: [], lease_id: null } }; };

beforeEach(() => {
    send.mockReset();
    send.mockResolvedValue(null);
    leaseIs('active');
    held.reads = [];
});

describe('新增', () => {
    it('預設只能看、誰都沒勾；沒填路徑不能送；前後的空白與引號去掉', async () => {
        add();
        expect(radios()).toEqual(['只能看', '可以改', '可以跑程式']);
        expect(radio('只能看').checked).toBe(true);
        expect([tick('可以上網'), tick('放一份 Python')]).toEqual([null, null]);
        expect(submit().disabled).toBe(true);
        type('  ');
        expect(submit().disabled).toBe(true);
        type(' "x/My Files" ');
        await press();
        expect(sent()).toEqual({ ...PLAIN, path: 'x/My Files', writable: false, executable: false, adding: true });
        expect(screen.queryByRole('dialog')).toBeNull(); // 送出去了就關，進度在頁面上
    });

    it('可以跑程式：上網要自己打開，Python 預設放；一起挑靈魂', async () => {
        add();
        type('x/ComfyUI');
        fireEvent.click(radio('可以跑程式'));
        expect(tick('可以上網')).not.toBeChecked();
        expect(tick('放一份 Python')).toBeChecked();
        fireEvent.click(tick('Hana')!);
        await press();
        expect(sent()).toEqual({ path: 'x/ComfyUI', writable: true, executable: true, network: false, python: true, adding: true, souls: ['Hana'] });
    });

    it('打開上網、勾了又取消的靈魂：照最後的樣子送', async () => {
        add();
        type('x/ComfyUI');
        fireEvent.click(radio('可以跑程式'));
        fireEvent.click(tick('可以上網')!);
        fireEvent.click(screen.getByRole('button', { name: '全部勾選' }));
        fireEvent.click(tick('Hana')!);
        await press();
        expect(sent()).toMatchObject({ network: true, python: true, souls: ['Looker'] });
    });

    it('打開上網之後又改回可以改：不帶上網，也不放 Python', async () => {
        add();
        type('x/ComfyUI');
        fireEvent.click(radio('可以跑程式'));
        fireEvent.click(tick('可以上網')!);
        fireEvent.click(radio('可以改'));
        await press();
        expect(sent()).toMatchObject({ writable: true, executable: false, network: false, python: false });
    });

    it('靈魂少勾能力時照選的權限說；別的擁有者的勾不起來', () => {
        add();
        const lack = () => tick('Looker')!.closest('label')!.textContent;
        expect(lack()).toBe('Looker');
        fireEvent.click(radio('可以跑程式'));
        expect(lack()).toMatch(/沒有勾 local_terminal，只能看檔案，不能跑程式/);
        expect(tick('Shared')).toBeDisabled();
    });

    it('從專案表單來的：帶專案的名稱，說專案的對話不用勾；太長的截短', async () => {
        add({ project: '長'.repeat(300) });
        expect(screen.getByText(/在這個專案的對話裡，你的靈魂都用得到，不用勾/)).toBeInTheDocument();
        type('x/A');
        await press();
        expect(sent()?.project).toBe('長'.repeat(200));
    });

    describe('請小幫手建一個新的（ADR-0398）', () => {
        const NEW = { creates: true, places: ['D:\\', 'E:\\AI'] };
        const where = () => screen.getByLabelText<HTMLInputElement>('放在哪裡');
        const name = () => screen.getByLabelText<HTMLInputElement>('新資料夾的名稱');
        const fill = (box: HTMLInputElement, value: string) => fireEvent.change(box, { target: { value } });

        it('預設建新的：一定是可以跑程式，說得出為什麼；位置先填好，名稱要自己填', async () => {
            add({ work: NEW });
            expect(radios()).toEqual(['建一個新的', '用已經有的']); // 沒有權限的選項
            expect(radio('建一個新的').checked).toBe(true);
            expect(screen.getByText(/新資料夾會開放成「可以跑程式」/)).toBeInTheDocument();
            expect(where().value).toBe('D:\\');
            expect(submit().disabled).toBe(true);
            fill(name(), ' ComfyUI ');
            fireEvent.click(tick('Hana')!);
            await press();
            expect(sent()).toEqual({
                path: 'D:\\ComfyUI', writable: true, executable: true, network: false, python: true, adding: true, souls: ['Hana'], create: true,
            });
        });

        it.each([
            ['D:\\', 'D:\\New'], ['D:', 'D:\\New'], ['D:\\AI\\', 'D:\\AI\\New'], [' "D:\\My Files" ', 'D:\\My Files\\New'], ['D:/AI/', 'D:/AI\\New'],
        ])('位置「%s」加名稱：送出 %s', async (parent, path) => {
            add({ work: NEW });
            fill(where(), parent);
            fill(name(), 'New');
            await press();
            expect(sent()?.path).toBe(path);
        });

        it('按了旁邊的位置：填進去，游標留在那一格（按鈕不見了）', () => {
            add({ work: NEW });
            const near = screen.getByRole('button', { name: 'E:\\AI' });
            near.focus();
            fireEvent.click(near);
            expect(where().value).toBe('E:\\AI');
            expect(screen.queryByRole('button', { name: 'E:\\AI' })).toBeNull();
            expect(document.activeElement).toBe(where());
        });

        it.each(['', '  ', 'a\\b', 'a/b', 'a:b', 'a*', 'a?', 'a"', '<a', 'a>', 'a|b', 'a.', '..'])('名稱是「%s」不能送', (bad) => {
            add({ work: NEW });
            fill(name(), bad);
            expect(submit().disabled).toBe(true);
            // 還沒填的不算寫錯
            expect(screen.queryByText(/名稱裡不能有/) !== null).toBe(bad.trim() !== '');
        });

        it('沒有填位置不能送', () => {
            add({ work: { ...NEW, places: [] } });
            fill(name(), 'New');
            expect(where().value).toBe('');
            expect(submit().disabled).toBe(true);
        });

        it('改用已經有的：和沒有這個功能時送的一樣', async () => {
            add({ work: NEW });
            fill(name(), 'New');
            fireEvent.click(radio('用已經有的'));
            expect(screen.queryByLabelText('放在哪裡')).toBeNull();
            expect(radio('只能看').checked).toBe(true);
            type('x/A');
            await press();
            expect(sent()).toEqual({ ...PLAIN, path: 'x/A', writable: false, executable: false, adding: true });
            expect(sent()).not.toHaveProperty('create');
        });

        it('附近的位置：按了就填進去，填好的那一個不列；之後讀不到名單，打好的字還在', () => {
            const { again } = add({ work: NEW });
            expect(screen.queryByRole('button', { name: 'D:\\' })).toBeNull();
            fireEvent.click(screen.getByRole('button', { name: 'E:\\AI' }));
            expect(where().value).toBe('E:\\AI');
            expect(screen.getByRole('button', { name: 'D:\\' })).toBeInTheDocument();
            fill(where(), 'e:\\ai\\'); // 同一個位置的另一種寫法
            expect(screen.queryByRole('button', { name: 'E:\\AI' })).toBeNull();
            fill(where(), 'E:\\AI');
            fill(name(), 'New');
            again({ work: { ...NEW, places: [] } });
            expect([where().value, name().value]).toEqual(['E:\\AI', 'New']);
        });

        it('路徑打到一半小幫手更新：格子和字都還在，清空重打也不會不見', () => {
            const { again } = add();
            type('x/A');
            again({ work: NEW });
            expect(radio('用已經有的').checked).toBe(true);
            expect(screen.getByLabelText<HTMLInputElement>('資料夾路徑').value).toBe('x/A');
            type('');
            expect(screen.getByLabelText<HTMLInputElement>('資料夾路徑').value).toBe('');
        });

        it('還沒動過就更新：換成建新的；又換回舊版，就變回路徑格，不能送', () => {
            const { again } = add();
            again({ work: NEW });
            fireEvent.click(screen.getByRole('button', { name: 'D:\\' }));
            fill(name(), 'New');
            expect(submit().disabled).toBe(false);
            again({ work: { creates: false } });
            expect(radios()).toEqual(['只能看', '可以改', '可以跑程式']);
            expect(submit().disabled).toBe(true);
        });

        it('放寬已經開放的：沒有「建一個新的」', () => {
            open({ folder: FOLDER, work: NEW }, '放寬「Games」的設定');
            expect(radios()).not.toContain('建一個新的');
        });
    });

    describe('順便開租約（ADR-0398）', () => {
        const NEW = { creates: true, places: ['D:\\'] };
        const LEASE = '順便開始租約';
        /** 選了用已經有的、可以跑程式，其他都不動。 */
        const runs = (props: Shown = {}) => {
            const view = add({ work: NEW, ...props });
            fireEvent.click(radio('用已經有的'));
            type('x/A');
            fireEvent.click(radio('可以跑程式'));
            return view;
        };

        it.each(['none', 'ended'])('現在沒有租約（%s）：先勾好，說得出範圍和多久；一起送', async (state) => {
            leaseIs(state);
            runs();
            expect(tick(LEASE)).toBeChecked();
            expect(tick(LEASE)).toBeEnabled();
            expect(tick(LEASE)).toHaveAccessibleName('順便開始租約（7 天）');
            expect(tick(LEASE)).toHaveAccessibleDescription(/7 天內.*每一個|7 天內.*不只這一個/);
            await press();
            expect(sent()).toEqual({
                path: 'x/A', writable: true, executable: true, network: false, python: true, adding: true, souls: [], start_lease: true,
            });
        });

        it('建一個新的、從專案表單來的也一樣', async () => {
            leaseIs('none');
            add({ work: NEW, project: '生圖' });
            fireEvent.change(screen.getByLabelText('新資料夾的名稱'), { target: { value: 'New' } });
            expect(tick(LEASE)).toBeChecked();
            await press();
            expect(sent()).toMatchObject({ create: true, start_lease: true, project: '生圖' });
        });

        it('自己取消的：不帶這一格（小幫手收到 false 會整件拒絕）', async () => {
            leaseIs('none');
            runs();
            fireEvent.click(tick(LEASE)!);
            expect(tick(LEASE)).not.toBeChecked();
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it.each(['active', 'paused'])('已經有租約（%s）：不出現，也不帶', async (state) => {
            leaseIs(state);
            runs();
            expect(tick(LEASE)).toBeNull();
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it('不能看租約的人：不出現，照樣能送', () => {
            held.lease = { kind: 'denied' };
            runs();
            expect(tick(LEASE)).toBeNull();
            expect(submit().disabled).toBe(false);
        });

        it('只給看、可以改的不出現；選過又改回來的也不帶', async () => {
            leaseIs('none');
            runs();
            expect(tick(LEASE)).toBeChecked();
            fireEvent.click(radio('可以改'));
            expect(tick(LEASE)).toBeNull();
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it('舊的小幫手：不出現、不讀租約、不帶', async () => {
            leaseIs('none');
            add();
            type('x/A');
            fireEvent.click(radio('可以跑程式'));
            expect(tick(LEASE)).toBeNull();
            expect(held.reads).not.toContain(true);
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it('還沒讀到：灰掉、說正在看，先不能送；讀到就好了', async () => {
            held.lease = { kind: 'loading' };
            const { again } = runs();
            expect(tick(LEASE)).toBeDisabled();
            expect(tick(LEASE)).not.toBeChecked();
            expect(tick(LEASE)).toHaveAccessibleDescription(/正在看有沒有租約/);
            expect(submit().disabled).toBe(true);
            // 灰掉的格子鍵盤按不到：為什麼還不能送，另外念出來
            expect(screen.getByRole('status')).toHaveTextContent('正在看有沒有租約');
            leaseIs('none');
            again({ work: NEW });
            expect(screen.getByRole('status')).toBeEmptyDOMElement();
            expect(tick(LEASE)).toBeChecked();
            expect(submit().disabled).toBe(false);
        });

        it('還沒讀到，但不用問租約的照樣能送', () => {
            held.lease = { kind: 'loading' };
            runs();
            fireEvent.click(radio('可以改'));
            expect(submit().disabled).toBe(false);
        });

        it.each([
            ['讀取失敗', () => { held.lease = { kind: 'failed' }; }],
            ...['ending', 'unreadable', 'unsaved', 'unknown', 'something_new'].map((state) => [state, () => leaseIs(state)] as const),
        ] as const)('看不出來（%s）：灰掉、說之後怎麼開，資料夾照樣送得出去', async (_, set) => {
            set();
            runs();
            expect(tick(LEASE)).toBeDisabled();
            expect(tick(LEASE)).not.toBeChecked();
            expect(tick(LEASE)).toHaveAccessibleDescription(/現在看不出租約怎麼樣.*資料夾照樣可以送.*「開始租約」/);
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it.each([
            [['run_not_stopped'], /現在不能一起開租約：有上次的程式還沒停乾淨/],
            [['lease_folder_open'], /現在不能一起開租約：Touka 資料夾的權限有問題/],
            [['helper_closing'], /現在不能一起開租約：小幫手正在結束/],
            [['lease_exposed', 'run_too_many'], /現在不能一起開租約：小幫手處在「被看見」的狀態，為了安全先停止。/],
            [['lease_folder_open', 'lease_folder_unknown', 'run_not_stopped'], /權限有問題，或還沒檢查完，看小幫手主視窗的說明；有上次的程式/],
        ])('現在開不了（%j）：灰掉、說為什麼，資料夾照樣送得出去', async (blocked, why) => {
            leaseIs('none', blocked);
            runs();
            expect(tick(LEASE)).toBeDisabled();
            expect(tick(LEASE)).not.toBeChecked();
            expect(tick(LEASE)).toHaveAccessibleDescription(why);
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });

        it.each(['run_too_often', 'run_too_many', 'run_crowded', 'asks_paused'])('擋的只是開新的程式（%s）：租約照樣可以開', (code) => {
            leaseIs('none', [code]);
            runs();
            expect(tick(LEASE)).toBeChecked();
            expect(tick(LEASE)).toBeEnabled();
        });

        it('開著表單的時候有了租約：那一格不見，也不帶', async () => {
            leaseIs('none');
            const { again } = runs();
            leaseIs('active');
            again({ work: NEW });
            expect(tick(LEASE)).toBeNull();
            await press();
            expect(sent()).not.toHaveProperty('start_lease');
        });
    });

    it('太長的名稱照字切，不切壞表情符號（後端照字數）', async () => {
        add({ project: `${'長'.repeat(199)}😀尾` });
        type('x/A');
        await press();
        expect(sent()?.project).toBe(`${'長'.repeat(199)}😀`);
    });

    it('新增可以跑程式的：不說「不能直接改回來」，那是改既有的才要說', () => {
        add();
        fireEvent.click(radio('可以跑程式'));
        expect(screen.queryByText(/不能直接改回來/)).toBeNull();
    });

    it('選了、打開了才會有的後果，讀螢幕的軟體也念得到', () => {
        widen({});
        const live = document.querySelector('[aria-live="polite"]')!; // 一直都在，字出現了才會念
        expect(live).toBeEmptyDOMElement();
        fireEvent.click(radio('可以跑程式'));
        expect(live).toHaveTextContent(/不能直接改回來/);
    });

    it('打開上網會停掉在跑的程式、沒勾的靈魂會先拿掉：接在那一格上', () => {
        widen({ writable: true, executable: true, network: false });
        expect(tick('可以上網')).toHaveAccessibleDescription(/同一個網路的其他裝置.*裡面的東西也就傳得出去。 打開時，正在這個資料夾裡跑的程式會停。/);
    });

    it('英文也說可能連得到同一個網路的其他裝置', () => {
        expect(en.settings.local_helper_tab.workspace.network_help).toContain('other devices on the same network');
    });

    it('新增時沒勾的靈魂會先拿掉：接在那一組上', () => {
        add();
        expect(screen.getByRole('group', { name: '給哪些靈魂用' })).toHaveAccessibleDescription(/這次沒勾的，送出時就先拿掉/);
    });

    it('一個一個勾：勾第二個，第一個還在', async () => {
        add({ work: { choices: ['Hana', 'Rin'].map((id) => ({ id, shared: false })) } });
        type('x/A');
        fireEvent.click(tick('Hana')!);
        fireEvent.click(tick('Rin')!);
        await press();
        expect(sent()?.souls).toEqual(['Hana', 'Rin']);
    });
});

describe('放寬', () => {
    it('只能看的：現在的和更寬的都列，沒變不能送；改成可以改不帶別的', async () => {
        widen({});
        expect(radios()).toEqual(['只能看（現在）', '可以改', '可以跑程式']);
        expect(screen.queryByLabelText('資料夾路徑')).toBeNull();
        expect(tick('Hana')).toBeNull();
        expect(screen.getByText(/給哪些靈魂用不會變/)).toBeInTheDocument();
        expect(submit().disabled).toBe(true);
        fireEvent.click(radio('可以改'));
        await press();
        expect(sent()).toEqual({ ...PLAIN, path: 'x/Games', writable: true, executable: false });
    });

    it('一般的改成可以跑程式：說改不回來，問上網與 Python', async () => {
        widen({ writable: true });
        expect(radios()).toEqual(['可以改（現在）', '可以跑程式']);
        fireEvent.click(radio('可以跑程式'));
        expect(screen.getByText(/不能直接改回來/)).toBeInTheDocument();
        fireEvent.click(tick('放一份 Python')!);
        await press();
        expect(sent()).toEqual({ ...PLAIN, path: 'x/Games', writable: true, executable: true });
    });

    it('改成可以跑程式的也問租約；本來就可以的不問，也不去讀（ADR-0398）', async () => {
        leaseIs('none');
        open({ folder: { ...FOLDER, writable: true }, work: { creates: true } }, '放寬「Games」的設定');
        fireEvent.click(radio('可以跑程式'));
        expect(tick('順便開始租約')).toBeChecked();
        await press();
        expect(sent()).toMatchObject({ executable: true, adding: false, start_lease: true });
        held.reads = [];
        fireEvent.click(screen.getByRole('button', { name: '放寬' }));
        expect(held.reads).toContain(true);
    });

    it('本來就可以跑程式的：不問租約', () => {
        leaseIs('none');
        open({ folder: { ...FOLDER, writable: true, executable: true, network: false }, work: { creates: true } }, '放寬「Games」的設定');
        expect(tick('順便開始租約')).toBeNull();
        expect(held.reads).not.toContain(true);
        fireEvent.click(tick('可以上網')!);
        expect(submit().disabled).toBe(false);
    });

    it('打開上網：不問權限，也不放 Python；說正在跑的會停', async () => {
        widen({ writable: true, executable: true, network: false });
        expect(radios()).toEqual([]);
        expect(tick('放一份 Python')).toBeNull();
        expect(submit().disabled).toBe(true);
        expect(screen.getByText(/正在這個資料夾裡跑的程式會停/)).toBeInTheDocument();
        fireEvent.click(tick('可以上網')!);
        await press();
        expect(sent()).toEqual({ ...PLAIN, path: 'x/Games', writable: true, executable: true, network: true });
    });

    it.each([true, false])('重新開放停用的（上網 %s）：什麼都不改也能送，原本能上網的關不掉，不放 Python', async (network) => {
        widen({ writable: true, executable: true, network, usable: false }, '重新開放「Games」');
        expect(tick('放一份 Python')).toBeNull();
        if (network) expect(tick('可以上網')).toBeDisabled();
        await press();
        expect(sent()).toEqual({ ...PLAIN, path: 'x/Games', writable: true, executable: true, network });
    });

    it('一般資料夾暫停中：不說重新開放，沒變也不能送（小幫手不會跳視窗）', () => {
        widen({ writable: true, usable: false });
        expect(submit().disabled).toBe(true);
        fireEvent.click(radio('可以跑程式'));
        expect(submit().disabled).toBe(false);
    });

    it('開著的時候它變寬了：不會送出比現在窄的', async () => {
        const { again } = widen({});
        fireEvent.click(radio('可以改'));
        again({ folder: { ...FOLDER, writable: true, executable: true, network: true, usable: false } });
        await press();
        expect(sent()).toMatchObject({ writable: true, executable: true, network: true });
    });
});

describe('送不出去', () => {
    it.each([['offline', /小幫手沒有連線/], ['busy', /上一件還沒結束/]] as const)('%s：說為什麼，填好的還在，好了就能送', async (blocked, why) => {
        const { again } = add();
        type('x/A');
        again({ work: { blocked } });
        expect(within(screen.getByRole('dialog')).getByText(why)).toBeInTheDocument();
        expect(submit().disabled).toBe(true);
        again({});
        await press();
        expect(sent()?.path).toBe('x/A');
    });

    it('被拒絕：留著，說原因；改了就收掉那一句，關掉再開不會還在', async () => {
        send.mockResolvedValue({ kind: 'not_done', code: 'workspace_listed' });
        add();
        type('x/A');
        await press();
        expect(screen.getByRole('alert')).toHaveTextContent('沒有送出。這個資料夾已經在開放的名單上');
        expect(screen.getByLabelText('資料夾路徑')).toHaveValue('x/A');
        type('x/B');
        expect(screen.queryByRole('alert')).toBeNull();
        await press();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        fireEvent.click(screen.getByRole('button', { name: '新增工作區' }));
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.getByLabelText('資料夾路徑')).toHaveValue('');
    });

    it('這次沒讀到靈魂的清單、勾了的靈魂不在了：看得到、取消得了', async () => {
        const { again } = add();
        type('x/A');
        fireEvent.click(tick('Hana')!);
        again({ work: { choices: CHOICES.slice(1) } });
        expect(tick('Hana')!.closest('label')).toHaveTextContent('這個靈魂已經不在了');
        fireEvent.click(tick('Hana')!);
        expect(tick('Hana')).toBeNull();
        await press();
        expect(sent()?.souls).toEqual([]);
    });

    it('關掉之後，焦點回到按的那個按鈕', async () => {
        add();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        await waitFor(() => expect(screen.getByRole('button', { name: '新增工作區' })).toHaveFocus());
    });

    it('正在送的時候關不掉：關了就看不到沒有送出', () => {
        const { again } = add();
        type('x/A');
        again({ work: { sending: true } });
        expect(screen.getByRole('button', { name: '正在送出…' })).toBeDisabled();
        expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();
        fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
        expect(screen.getByRole('dialog')).toBeInTheDocument();
    });

    it('正在送的時候改不了：不然上一份的拒絕原因會寫在新填的路徑底下，或剛填的跟著表單不見', () => {
        const { again } = add();
        type('x/A');
        fireEvent.click(radio('可以跑程式'));
        const cells = () => [screen.getByLabelText('資料夾路徑'), ...screen.getAllByRole('radio'), ...screen.getAllByRole('checkbox')];
        const count = cells().length;
        again({ work: { sending: true } });
        expect(cells()).toHaveLength(count);
        for (const cell of cells()) expect(cell).toBeDisabled();
        again({ work: { sending: false } });
        expect(screen.getByLabelText('資料夾路徑')).toBeEnabled();
        expect(screen.getByLabelText('資料夾路徑')).toHaveValue('x/A');
        expect(radio('可以跑程式').checked).toBe(true);
    });
});

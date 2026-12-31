/**
 * ADR-0384：從 Touka 新增、放寬工作區。送出後要說的是「哪一件、做到哪裡」：不能把別件當成自己的，
 * 也不能把舊的回應當成新的；看不到結果時說不確定，不說沒有做。
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async (original) => ({ ...(await original<object>()), logSSOTError: vi.fn() }));

import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import type { LocalFolderPage, LocalFolderView, LocalWorkspaceProgress, LocalWorkspaceWish } from '@/lib/types';
import type { LocalHelperFolders } from '../useLocalHelperFolders';
import { useLocalWorkspace, type WorkspaceRefusal } from '../useLocalWorkspace';

const mockFetch = vi.mocked(fetchTouka);
const onSent = vi.fn();

const WISH: LocalWorkspaceWish = {
    path: 'x/ComfyUI', writable: true, executable: true, network: false, python: true, adding: true, souls: ['Hana'],
};
const MINE: LocalWorkspaceProgress = { ticket: 't1', state: 'asking', code: null, id: 'k1', name: 'ComfyUI', adding: true, souls_saved: null };
const OTHER: LocalWorkspaceProgress = { ...MINE, ticket: 't2', id: 'k2', name: 'models' };
const LISTED: LocalFolderView = { id: 'k1', name: 'ComfyUI', path: 'x/ComfyUI', writable: true, executable: true, network: false, usable: true, souls: [] };

/** 一次讀到的名單；每次都是新的一份。 */
function page(workspace: LocalWorkspaceProgress | null = null, more: Partial<LocalFolderPage> = {}): LocalHelperFolders {
    return {
        kind: 'loaded',
        data: {
            state: 'ok', exposed: false, folders: [], omitted: 0, souls_unreadable: false, projects_unread: false,
            sets_workspaces: true, workspace: workspace && { ...workspace }, ...more, // 每次讀到的都是新的一份
        },
    };
}

function answers(body: unknown, status = 200): void {
    mockFetch.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
}

function open(folders: LocalHelperFolders | null = page()) {
    const view = renderHook((props: { folders: LocalHelperFolders | null }) => useLocalWorkspace(props.folders, onSent), {
        initialProps: { folders },
    });
    const sent = async (wish = WISH) => {
        let refusal: WorkspaceRefusal | null = null;
        await act(async () => { refusal = await view.result.current.send(wish); });
        return refusal as WorkspaceRefusal | null;
    };
    return { sent, now: () => view.result.current, read: (next: LocalHelperFolders | null) => view.rerender({ folders: next }) };
}

beforeEach(() => { mockFetch.mockReset(); onSent.mockReset(); vi.mocked(logSSOTError).mockReset(); });

describe('送出', () => {
    it('整份照給的送，收下了就是送出去了，馬上重讀', async () => {
        answers(MINE);
        const { sent, now } = open();
        expect(await sent()).toBeNull();
        expect(mockFetch).toHaveBeenCalledWith('http://x', '/v1/local-bridge/workspaces', {
            method: 'POST', body: JSON.stringify(WISH), signal: expect.any(AbortSignal),
        });
        expect(onSent).toHaveBeenCalledOnce();
        expect(now().sending).toBe(false);
        expect(now().progress).toMatchObject({ ticket: 't1', state: 'asking', mine: true });
    });

    it('還沒收到回覆：正在送', async () => {
        let finish = (_: Response) => {};
        mockFetch.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
        const { now } = open();
        let done: Promise<unknown> = Promise.resolve();
        act(() => { done = now().send(WISH); });
        expect(now().sending).toBe(true);
        await act(async () => { finish(new Response(JSON.stringify(MINE))); await done; });
        expect(now().sending).toBe(false);
    });

    const code = (name: string) => ({ detail: { code: name } });
    it.each<[string, unknown, number, WorkspaceRefusal]>([
        ['沒有送出的原因', { ...MINE, state: 'not_done', code: 'workspace_listed' }, 200, { kind: 'not_done', code: 'workspace_listed' }],
        ['路徑不合格式', code('VALIDATION_ERROR'), 422, { kind: 'invalid' }],
        ['不是配對的人', code('LOCAL_HELPER_NOT_PAIRED_HUMAN'), 403, { kind: 'refused', code: 'LOCAL_HELPER_NOT_PAIRED_HUMAN' }],
        ['靈魂名單存不了', code('LOCAL_HELPER_SOULS_NOT_SAVED'), 503, { kind: 'refused', code: 'LOCAL_HELPER_SOULS_NOT_SAVED' }],
        ['被拒絕，沒說為什麼', {}, 403, { kind: 'refused', code: null }],
        ['對不上現在的狀況，沒說為什麼', {}, 409, { kind: 'refused', code: null }],
        ['Touka 出錯：不知道有沒有登記', code('SYSTEM_ERROR'), 500, { kind: 'failed' }],
        ['中間的伺服器出錯', 'x', 502, { kind: 'failed' }],
    ])('%s：說得出來，也重讀一次', async (_, body, status, expected) => {
        answers(body, status);
        const { sent, now } = open();
        expect(await sent()).toEqual(expected);
        expect(onSent).toHaveBeenCalledOnce();
        expect(now().progress).toBeNull(); // 沒有送出的，不會變成一件「進行中」
    });

    it('斷線、回的不是 JSON：不確定有沒有送出', async () => {
        const { sent } = open();
        mockFetch.mockRejectedValueOnce(new Error('offline'));
        expect(await sent()).toEqual({ kind: 'failed' });
        mockFetch.mockResolvedValueOnce(new Response('<html>', { status: 200 }));
        expect(await sent()).toEqual({ kind: 'failed' });
        expect(logSSOTError).toHaveBeenCalledTimes(2);
    });

    it('沒送出去時，之前那一件照舊看得到', async () => {
        const { sent, now, read } = open();
        answers(MINE);
        await sent();
        read(page(MINE));
        answers({ ...OTHER, state: 'not_done', code: 'workspace_busy' });
        expect(await sent()).toEqual({ kind: 'not_done', code: 'workspace_busy' });
        expect(now().progress).toMatchObject({ ticket: 't1', mine: true });
    });
});

describe('現在顯示哪一件', () => {
    it('這一頁沒送過：顯示 Touka 說的那一件，但不是自己的', () => {
        expect(open(page(OTHER)).now().progress).toMatchObject({ ticket: 't2', mine: false });
        expect(open(page()).now().progress).toBeNull();
        expect(open(null).now().progress).toBeNull();
    });

    it('照新讀到的走到做好了，帶著現在可不可以跑程式', async () => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state: 'checking' }));
        expect(now().progress).toMatchObject({ state: 'checking', mine: true, program: false });
        read(page({ ...MINE, state: 'done', souls_saved: true }, { folders: [LISTED] }));
        expect(now().progress).toMatchObject({ state: 'done', souls_saved: true, mine: true, program: true });
    });

    it.each([[LISTED, true], [{ ...LISTED, executable: false }, false], [{ ...LISTED, id: 'k2' }, false]])(
        '名單上是 %o：能不能跑程式是 %s', (folder, program) => {
            const { now } = open(page({ ...MINE, state: 'done' }, { folders: [folder] }));
            expect(now().progress?.program).toBe(program);
        });

    it('送出時手上那一份是舊的：上面沒有這一件也不算不見', async () => {
        const { sent, now, read } = open(page(OTHER));
        answers(MINE);
        await sent();
        expect(now().progress).toMatchObject({ ticket: 't1', state: 'asking' });
        read({ kind: 'failed' });
        expect(now().progress).toMatchObject({ ticket: 't1', state: 'asking' });
    });

    it.each(['asking', 'checking'] as const)('還在 %s 就從 Touka 那裡不見了：說不確定，不說沒有做', async (state) => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state }));
        read(page());
        expect(now().progress).toMatchObject({ ticket: 't1', state: 'unsure', code: null, mine: true });
    });

    it.each(['done', 'not_done'] as const)('有結論（%s）之後不見了：不再說', async (state) => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state, souls_saved: state === 'done' ? false : null }));
        expect(now().progress).toMatchObject({ state, mine: true });
        read(page());
        expect(now().progress).toBeNull();
        expect(now().own).toMatchObject({ ticket: 't1', state }); // 專案表單還要用
    });

    it.each<[string, LocalHelperFolders]>([
        ['解除了配對', { kind: 'failed', code: 'LOCAL_HELPER_NOT_PAIRED' }],
        ['換成別人配對', { kind: 'denied' }],
    ])('等的時候%s：不會再有消息，說不確定，不叫人一直等', async (_, next) => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(next);
        expect(now().own).toMatchObject({ ticket: 't1', state: 'unsure' });
        expect(now().blocked).toBeNull();
    });

    it.each([
        ['asking', 'unsure'], ['done', undefined],
    ] as const)('在 %s 時不見了，之後又讀不到：說法不會退回去', async (state, expected) => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state }));
        read(page());
        read({ kind: 'failed' });
        expect(now().progress?.state).toBe(expected);
        expect(now().blocked).toBeNull();
        read(page({ ...MINE, state: 'checking' })); // 又看得到了，照它說的
        read({ kind: 'failed' });
        expect(now().progress?.state).toBe('checking');
    });

    describe('勾的靈魂沒有存好', () => {
        const LOST = { ...MINE, state: 'done', souls_saved: false } as const;
        const saved = (souls: string[], workspace: LocalWorkspaceProgress | null, more: Partial<LocalFolderPage> = {}) =>
            page(workspace, { folders: [{ ...LISTED, souls }], ...more });
        async function lost(...souls: string[]) {
            answers(MINE);
            const view = open();
            await view.sent({ ...WISH, souls });
            view.read(page({ ...MINE, state: 'done' })); // 還在存
            view.read(page(LOST));
            return view;
        }

        it('做好之後才知道的也記得：別的分頁又送了，還是要說', async () => {
            const { now, read } = await lost('Hana');
            read(page(OTHER));
            expect(now().own).toMatchObject({ state: 'done', souls_saved: false });
        });

        it('後來在設定頁選好了，Touka 才忘了這一件：不再叫人重選，讀不到也不會又冒出來', async () => {
            const { now, read } = await lost('Hana');
            read(saved([], null));
            expect(now().own?.souls_saved).toBe(false);
            read(saved(['Hana'], null));
            expect(now().own?.souls_saved).toBeNull();
            read({ kind: 'failed' });
            expect(now().own?.souls_saved).toBeNull();
        });

        it.each<[string, LocalWorkspaceProgress | null]>([
            ['又收了別件', OTHER], ['重開或過期', null],
        ])('Touka %s才忘了它：以前就記得一個，不算都選好了', async (_, next) => {
            const { now, read } = await lost('Hana', 'Rin');
            read(saved([], next, { souls_unreadable: true })); // 名單檔讀不到，都是空的
            read(saved(['Hana'], next));
            expect(now().own?.souls_saved).toBe(false);
            read(saved(['Hana', 'Rin'], next));
            expect(now().own?.souls_saved).toBeNull();
        });

        it('改選別的靈魂也算選好了：沒勾的在送出前就拿掉了，會有就是後來選的', async () => {
            const { now, read } = await lost('Hana', 'Rin');
            read(saved(['Kai'], null));
            expect(now().own?.souls_saved).toBeNull();
        });

        it('別的資料夾有了勾的靈魂：和這一件無關，照樣提醒', async () => {
            const { now, read } = await lost('Hana');
            read(page(null, { folders: [{ ...LISTED, id: 'k2', souls: ['Hana'] }, { ...LISTED, souls: [] }] }));
            expect(now().own?.souls_saved).toBe(false);
        });

        it('Touka 還說沒存成：名單上有也照樣提醒', async () => {
            const { now, read } = await lost('Hana');
            read(saved(['Hana'], LOST));
            expect(now().own?.souls_saved).toBe(false);
            expect(now().progress?.souls_saved).toBe(false);
        });
    });

    it('換成別的分頁送的那一件：不當成自己的', async () => {
        answers({ ...MINE });
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state: 'not_done', code: 'not_opened' }));
        read(page({ ...OTHER, state: 'done' }));
        expect(now().progress).toMatchObject({ ticket: 't2', mine: false });
        expect(now().own).toMatchObject({ ticket: 't1', state: 'not_done', code: 'not_opened', mine: true });
    });

    it('還沒看到結果就被別的分頁換掉：自己的那一件說不確定', async () => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        expect(now().own).toMatchObject({ ticket: 't1', state: 'asking' });
        read(page(OTHER));
        expect(now().progress).toMatchObject({ ticket: 't2', mine: false });
        expect(now().own).toMatchObject({ ticket: 't1', state: 'unsure', mine: true });
    });

    it.each([['waiting', 'unsure'], [null, null]] as const)('忘了還在等的那一件：租約 %s 變成 %s（ADR-0398）', async (before, after) => {
        const mine = { ...MINE, lease: before };
        answers(mine);
        const { sent, now, read } = open();
        await sent();
        read(page(mine));
        read(page(OTHER));
        expect(now().own).toMatchObject({ ticket: 't1', state: 'unsure', lease: after });
    });

    it('再送一件：換成新的', async () => {
        answers(MINE);
        const { sent, now, read } = open();
        await sent();
        read(page({ ...MINE, state: 'done' }));
        answers({ ...OTHER });
        await sent();
        expect(now().progress).toMatchObject({ ticket: 't2', state: 'asking', mine: true });
        read(page({ ...OTHER, state: 'checking' }));
        expect(now().progress).toMatchObject({ ticket: 't2', state: 'checking', mine: true });
    });
});

describe('收不收、能不能送', () => {
    it('小幫手離線、這次沒讀到：記得上次收不收；不是配對的人就不算', () => {
        const { now, read } = open({ kind: 'loading' });
        expect(now().available).toBeNull();
        read(page());
        expect(now().available).toBe(true);
        read(page(null, { sets_workspaces: null }));
        expect(now()).toMatchObject({ available: true, blocked: 'offline' });
        read({ kind: 'failed' });
        expect(now()).toMatchObject({ available: true, blocked: null }); // 讀不到不等於離線
        read(page(null, { sets_workspaces: false }));
        expect(now().available).toBe(false);
        read({ kind: 'denied' });
        expect(now().available).toBeNull();
    });

    it('這次沒讀到：靈魂的清單留著上次的，勾了的才看得出來', () => {
        const { now, read } = open(page(null, { choices: [{ id: 'Hana', shared: false }] }));
        read({ kind: 'failed' });
        expect(now().choices).toEqual([{ id: 'Hana', shared: false }]);
        read(page(null, { choices: [] }));
        expect(now().choices).toEqual([]);
    });

    it('會不會建資料夾：連著就照這一次說的；離線、這次沒讀到就照上次的（ADR-0398）', () => {
        const { now, read } = open({ kind: 'loading' });
        expect(now().creates).toBe(false);
        read(page(null, { creates_folders: true }));
        expect(now().creates).toBe(true);
        read(page(null, { sets_workspaces: null, creates_folders: null }));
        expect(now().creates).toBe(true);
        read({ kind: 'failed' });
        expect(now().creates).toBe(true);
        read(page()); // 連著卻沒有這一格：Touka 換回舊版了
        expect(now().creates).toBe(false);
        read(page(null, { creates_folders: true }));
        read({ kind: 'denied' });
        expect(now().creates).toBe(false);
    });

    it('放在哪裡的建議：已開放資料夾的上一層，跑程式的排前面，不重複，不列使用者資料夾，最多 3 個', () => {
        const at = (...paths: [string, boolean][]) =>
            page(null, { folders: paths.map(([path, executable], n) => ({ ...LISTED, id: `f${n}`, path, executable })) });
        const { now, read } = open(at(['D:\\Notes', false], ['E:\\AI\\ComfyUI', true], ['e:\\ai\\Train', true], ['C:\\Users\\Me\\Docs', false]));
        expect(now().places).toEqual(['E:\\AI', 'D:\\']);
        read(at(['F:\\a\\1', true], ['F:\\b\\1', true], ['F:\\c\\1', true], ['F:\\d\\1', true]));
        expect(now().places).toEqual(['F:\\a', 'F:\\b', 'F:\\c']);
        read(at(['c:/users/Me/x', true], ['D:/AI/one', true]));
        expect(now().places).toEqual(['D:\\AI']);
        read({ kind: 'failed' });
        expect(now().places).toEqual([]);
        expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('AI');
    });

    it.each([
        ['asking', 'busy'], ['checking', 'busy'], ['done', null], ['not_done', null], ['unsure', null],
    ] as const)('手上那一件在 %s：擋住的原因是 %s', (state, blocked) => {
        expect(open(page({ ...OTHER, state })).now().blocked).toBe(blocked);
    });
});

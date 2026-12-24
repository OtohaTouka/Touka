import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';

type Folders =
    | { kind: 'loading' }
    | { kind: 'denied' }
    | { kind: 'failed' }
    | { kind: 'loaded'; data: Record<string, unknown> };

type RevokeOutcome =
    | { kind: 'result'; result: Record<string, unknown> }
    | { kind: 'denied'; code: string | null }
    | { kind: 'failed' };

const state: { folders: Folders; onChanged: ReturnType<typeof vi.fn<() => void>> } = {
    folders: { kind: 'loading' },
    onChanged: vi.fn<() => void>(),
};

const revoking = {
    pending: false,
    outcome: null as RevokeOutcome | null,
    revoke: vi.fn(async (_folder: { name: string; path: string }, _change: string): Promise<RevokeOutcome | null> => null),
};
vi.mock('@/hooks/settings/useLocalFolderRevoke', () => ({ useLocalFolderRevoke: () => revoking }));

// 給哪些靈魂用（ADR-0378）有自己的測試；這裡只看有沒有把資料交過去
vi.mock('../LocalFolderSouls', () => ({
    LocalSoulsNotice: () => null,
    LocalFolderSouls: ({ folder, choices, onChanged }: { folder: { name: string }; choices: unknown[]; onChanged: () => void }) => (
        <button onClick={onChanged}>{`靈魂 ${folder.name} ${choices.length}`}</button>
    ),
}));

import { LocalHelperFolders } from '../LocalHelperFolders';

const ONLINE = {
    paired: true, online: true, helper_version: '0.6.0', version_problem: null, runs_programs: false, reports_runs: false,
};

/** 名單由這一頁讀好傳進來（租約那一塊也要用）。 */
function Shown({ status }: { status: typeof ONLINE }) {
    const folders = state.folders as React.ComponentProps<typeof LocalHelperFolders>['folders'];
    return <LocalHelperFolders status={status} folders={folders} onChanged={state.onChanged} />;
}

function listed(changes: Record<string, unknown> = {}): Folders {
    return {
        kind: 'loaded',
        data: {
            state: 'ok',
            exposed: false,
            folders: [
                { name: 'Notes', path: 'D:\\Example\\Notes', writable: false, usable: true },
                { name: 'Drafts', path: 'E:\\Drafts', writable: true, usable: false },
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
        revoking.pending = false;
        revoking.outcome = null;
    });

    it('小幫手沒開著時不顯示', () => {
        const { container } = render(
            <Shown status={{ ...ONLINE, online: false }} />,
        );
        expect(container.textContent).toBe('');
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

    it('每個資料夾都能選靈魂；改了就重讀', () => {
        state.folders = listed({ choices: [{ id: 'Hana' }, { id: 'Yuki' }] });
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '靈魂 Drafts 2' }));
        expect(state.onChanged).toHaveBeenCalledTimes(1);
    });

    it('選過的靈魂讀不出來時說出來；沒開放但還記得的列出來', () => {
        state.folders = listed({ souls_unreadable: true, remembered: [{ id: 'b2', name: 'Old', souls: ['Hana'] }] });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/選過的靈魂讀不出來，現在哪個靈魂都不能用這些資料夾/)).toBeDefined();
        expect(screen.getByText('「Old」：Hana')).toBeDefined();
    });

    it('沒列出的個數，也說靈魂用不到', () => {
        state.folders = listed({ omitted: 3 });
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(/還有 3 個沒有列出.*哪個靈魂都用不到/)).toBeDefined();
    });

    it.each([
        ['waiting', '正在等小幫手回報開放中的資料夾。'],
        ['stale', '小幫手一陣子沒有回報，看不到目前開放的資料夾。'],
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

    it('不是配對的人', () => {
        state.folders = { kind: 'denied' };
        render(<Shown status={ONLINE} />);
        expect(screen.getByText('只有產生配對碼的人看得到開放中的資料夾。')).toBeDefined();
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
        const program = { name: 'Game', path: 'D:\\Game', writable: true, executable: true, usable: true };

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

    it('按了先確認，取消就不送', () => {
        state.folders = listed();
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '拿掉「Notes」' }));
        expect(screen.getByText('確定從開放名單拿掉「Notes」？代理人就用不到它了；要加回請到小幫手主視窗。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        expect(revoking.revoke).not.toHaveBeenCalled();
        expect(screen.queryByText(/確定從開放名單拿掉/)).toBeNull();
    });

    it('確認後送出名稱、路徑與改法，成功就馬上重讀清單', async () => {
        state.folders = listed();
        revoking.revoke.mockResolvedValueOnce(done({ name: 'Drafts', writable: false }));
        render(<Shown status={ONLINE} />);
        fireEvent.click(screen.getByRole('button', { name: '把「Drafts」改成只能看' }));
        expect(screen.getByText('確定把「Drafts」改成只能看？代理人就不能改裡面的東西；要改回可以改，請到小幫手主視窗。')).toBeDefined();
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
        expect(screen.getByText('正在請小幫手改，最多等 30 秒。')).toBeDefined();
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
        expect(screen.getByText('正在請小幫手改，最多等 30 秒。')).toBeDefined();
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
        [failed('helper_offline'), '小幫手沒有連線，沒有改。'],
        [failed('helper_busy'), '小幫手正忙，沒有改。請稍後再試。'],
        [failed('timed_out'), '還沒交給小幫手，沒有改。'],
        [failed('pairing_changed'), '還沒交給小幫手，沒有改。'],
        [failed('result_unknown'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [failed('bad_result'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [failed('something_new'), '不確定有沒有改，請看清單或小幫手主視窗。'],
        [{ kind: 'denied', code: 'LOCAL_HELPER_NOT_PAIRED_HUMAN' }, '只有產生配對碼的人可以改，沒有改。'],
        [{ kind: 'denied', code: null }, '沒有權限，沒有改。'],
        [{ kind: 'failed' }, '不確定有沒有改，請看清單或小幫手主視窗。'],
    ] as [RevokeOutcome, string][])('結果 %j', (outcome, text) => {
        state.folders = listed();
        revoking.outcome = outcome;
        render(<Shown status={ONLINE} />);
        expect(screen.getByText(text)).toBeDefined();
    });
});

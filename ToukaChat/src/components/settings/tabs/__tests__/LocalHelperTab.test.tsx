import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';

type Status = {
    paired: boolean;
    online: boolean;
    helper_version: string | null;
    version_problem?: 'helper_older' | 'touka_older' | null;
    runs_programs?: boolean;
};

const helper = {
    status: { paired: false, online: false, helper_version: null } as Status | null,
    failed: false,
    code: null as string | null,
    busy: false,
    createPairing: vi.fn(async () => true),
    revokePairing: vi.fn(async () => true),
};
vi.mock('@/hooks/settings/useLocalHelper', () => ({ useLocalHelper: () => helper }));
// 開放名單（ADR-0330）有自己的測試；這裡不讓它去讀
const folders = { value: { kind: 'loading' } as unknown, enabledWith: [] as boolean[], refresh: 0 };
vi.mock('@/hooks/settings/useLocalHelperFolders', () => ({
    useLocalHelperFolders: (enabled: boolean, refresh: number) => {
        folders.refresh = refresh;
        folders.enabledWith.push(enabled);
        return folders.value;
    },
}));
// 租約與在跑的程式（ADR-0353 PR 7b）也是；這裡只看什麼時候顯示
vi.mock('../LocalLeasePanel', () => ({
    LocalLeasePanel: ({ programFolder, told }: { programFolder: boolean; told?: string }) => (
        <><p>{`租約 ${programFolder}`}</p>{told && <p>{`一起問的 ${told}`}</p>}</>
    ),
}));
vi.mock('@/hooks/settings/useLocalLease', () => ({ useLocalLease: () => ({ lease: { kind: 'loading' } }) }));
const mounted = vi.fn();
vi.mock('../LocalRunsPanel', () => ({
    LocalRunsPanel: () => {
        React.useEffect(() => mounted(), []);
        return <p>在跑的程式</p>;
    },
}));
const listed = vi.fn();
vi.mock('../LocalHelperFolders', () => ({
    LocalHelperFolders: ({ onChanged }: { onChanged: () => void }) => {
        React.useEffect(() => listed(), []);
        return <button onClick={onChanged}>名單變了</button>;
    },
}));
const work = { available: false as boolean | null, blocked: null, progress: null as unknown, own: null, choices: [], sending: false, send: vi.fn(async () => null), creates: false, places: [] as string[] };
const asked = { with: [] as unknown[], reread: () => {} };
vi.mock('@/hooks/settings/useLocalWorkspace', () => ({
    useLocalWorkspace: (read: unknown, onSent: () => void) => {
        asked.with.push(read);
        asked.reread = onSent;
        return work;
    },
}));
const refreshProjects = vi.fn();
vi.mock('@/lib/providers/ProjectProvider', () => ({ useRefreshProjects: () => refreshProjects }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { toast } from 'sonner';
import { LocalHelperTab } from '../LocalHelperTab';

describe('LocalHelperTab（ADR-0312）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        helper.status = { paired: false, online: false, helper_version: null };
        helper.failed = false;
        helper.code = null;
        helper.busy = false;
        folders.value = { kind: 'loading' };
        folders.enabledWith = [];
        work.available = false;
        work.progress = null;
        helper.createPairing.mockResolvedValue(true);
        helper.revokePairing.mockResolvedValue(true);
    });

    it('之前讀得到、這次讀不到：照實顯示，不留舊的已連線', () => {
        helper.status = { paired: true, online: true, helper_version: '0.1.0' };
        helper.failed = true;
        render(<LocalHelperTab />);
        expect(screen.getByText('讀不到小幫手的狀態，請稍後再試。')).toBeDefined();
        expect(screen.queryByText(/已連線/)).toBeNull();
    });

    it('沒配對：可以產生配對碼，沒有解除的按鈕', () => {
        render(<LocalHelperTab />);
        expect(screen.getByText('還沒有配對')).toBeDefined();
        expect(screen.queryByRole('button', { name: '解除配對' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '產生配對碼' }));
        expect(helper.createPairing).toHaveBeenCalledOnce();
    });

    it('已配對但小幫手沒開', () => {
        helper.status = { paired: true, online: false, helper_version: null };
        render(<LocalHelperTab />);
        expect(screen.getByText('已配對，但小幫手沒有連上（例如沒有開著，或還沒貼上新的配對碼）')).toBeDefined();
    });

    it.each([
        ['helper_older', '已配對，小幫手版本太舊：請在小幫手主視窗按「檢查更新」；沒有這個按鈕的話，請到 GitHub 的 ToukaLocal 頁面複製安裝指令重新安裝'],
        ['touka_older', '已配對，Touka 比小幫手舊：請更新 Touka'],
    ] as const)('版本不符（%s）時說要更新哪一邊，不說沒有開著（ADR-0330）', (problem, text) => {
        helper.status = { paired: true, online: false, helper_version: null, version_problem: problem };
        render(<LocalHelperTab />);
        expect(screen.getByText(text)).toBeDefined();
        expect(screen.queryByText(/小幫手沒有連上/)).toBeNull();
    });

    it('已連線時顯示版本', () => {
        helper.status = { paired: true, online: true, helper_version: '1.2' };
        render(<LocalHelperTab />);
        expect(screen.getByText('已連線（小幫手版本 1.2）')).toBeDefined();
    });

    it('讀不到狀態時照實說，不顯示操作', () => {
        helper.status = null;
        helper.failed = true;
        render(<LocalHelperTab />);
        expect(screen.getByText('讀不到小幫手的狀態，請稍後再試。')).toBeDefined();
        expect(screen.queryByRole('button', { name: '產生配對碼' })).toBeNull();
    });

    it('顯示配對碼並可複製', async () => {
        helper.code = 'SECRET-CODE';
        const writeText = vi.fn(async () => undefined);
        Object.assign(navigator, { clipboard: { writeText } });
        render(<LocalHelperTab />);
        expect(screen.getByText('SECRET-CODE')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '複製' }));
        await waitFor(() => expect(writeText).toHaveBeenCalledWith('SECRET-CODE'));
        await waitFor(() => expect(toast.success).toHaveBeenCalled());
    });

    it('換新配對碼要先確認', () => {
        helper.status = { paired: true, online: true, helper_version: '1' };
        render(<LocalHelperTab />);
        fireEvent.click(screen.getByRole('button', { name: '換一組配對碼' }));
        expect(helper.createPairing).not.toHaveBeenCalled();
        expect(screen.getByText(/舊的配對碼馬上失效/)).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        expect(helper.createPairing).toHaveBeenCalledOnce();
    });

    it('解除配對要先確認，取消就不動', () => {
        helper.status = { paired: true, online: true, helper_version: '1' };
        render(<LocalHelperTab />);
        fireEvent.click(screen.getByRole('button', { name: '解除配對' }));
        expect(helper.revokePairing).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        expect(helper.revokePairing).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: '解除配對' }));
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        expect(helper.revokePairing).toHaveBeenCalledOnce();
    });

    it('操作失敗時提示', async () => {
        helper.createPairing.mockResolvedValue(false);
        render(<LocalHelperTab />);
        fireEvent.click(screen.getByRole('button', { name: '產生配對碼' }));
        await waitFor(() => expect(toast.error).toHaveBeenCalled());
    });

    it('處理中時按鈕停用', () => {
        helper.busy = true;
        render(<LocalHelperTab />);
        expect(screen.getByRole('button', { name: '產生配對碼' }).hasAttribute('disabled')).toBe(true);
    });

    it('小幫手開著時才有開放資料夾的區塊（ADR-0320），狀態由這一頁傳下去', () => {
        helper.status = { paired: true, online: false, helper_version: null };
        const { rerender } = render(<LocalHelperTab />);
        expect(screen.queryByText('請小幫手開放資料夾')).toBeNull();
        helper.status = { paired: true, online: true, helper_version: '0.2.0' };
        rerender(<LocalHelperTab />);
        expect(screen.getByText('請小幫手開放資料夾')).toBeDefined();
    });

    describe('新增工作區（ADR-0384）', () => {
        const ways = () => [screen.queryByRole('button', { name: '新增工作區' }) !== null, screen.queryByText('請小幫手開放資料夾') !== null];

        it.each([
            [true, true, [true, false]],
            [true, false, [true, false]], // 離線：還能先填，送出的按鈕會說為什麼不能送
            [false, true, [false, true]],
            [null, true, [false, false]], // 還沒讀到：不先給舊的，免得一閃就換掉
        ])('小幫手收不收是 %s、連著是 %s：新舊入口 %j', (available, online, expected) => {
            helper.status = { paired: true, online, helper_version: online ? '0.19.0' : null };
            work.available = available;
            render(<LocalHelperTab />);
            expect(ways()).toEqual(expected);
        });

        it('還在等電腦上的人：說離開這一頁沒關係（專案表單不能這樣說）', () => {
            helper.status = { paired: true, online: true, helper_version: '0.19.0' };
            work.progress = { ticket: 't', state: 'asking', code: null, id: 'k', name: 'ComfyUI', adding: true, souls_saved: null, mine: true, program: false };
            render(<LocalHelperTab />);
            // 讀螢幕的軟體也要念得到；對話框還開著時，只有明寫 aria-live 的不會被藏起來
            expect(screen.getByRole('status')).toHaveAttribute('aria-live', 'polite');
            expect(screen.getByRole('status').textContent).toMatch(/^「ComfyUI」已經送給小幫手.*離開這一頁沒關係/);
        });

        it('一起問的租約有結果：上面的租約那一塊也知道，才不會說相反的話', () => {
            work.progress = { ticket: 't', state: 'done', code: null, id: 'k', name: 'ComfyUI', adding: true, souls_saved: true, mine: true, program: true, lease: 'started' };
            helper.status = { paired: true, online: true, helper_version: '0.20.0', runs_programs: true };
            render(<LocalHelperTab />);
            expect(screen.getByText('一起問的 started')).toBeDefined();
        });

        it('表單開著時小幫手換成舊版：表單和填好的還在', () => {
            helper.status = { paired: true, online: true, helper_version: '0.19.0' };
            work.available = true;
            const { rerender } = render(<LocalHelperTab />);
            fireEvent.click(screen.getByRole('button', { name: '新增工作區' }));
            fireEvent.change(screen.getByLabelText('資料夾路徑'), { target: { value: 'x/A' } });
            work.available = false;
            rerender(<LocalHelperTab />);
            expect(screen.getByRole('dialog').querySelector('input')?.value).toBe('x/A');
        });

        it('原本可以請小幫手建，換回不會建的那一版：變回路徑格（ADR-0398）', () => {
            helper.status = { paired: true, online: true, helper_version: '0.20.0' };
            Object.assign(work, { available: true, creates: true });
            const { rerender } = render(<LocalHelperTab />);
            fireEvent.click(screen.getByRole('button', { name: '新增工作區' }));
            expect(screen.getByLabelText('新資料夾的名稱')).toBeDefined();
            work.creates = false;
            rerender(<LocalHelperTab />);
            expect(screen.queryByLabelText('新資料夾的名稱')).toBeNull();
            expect(screen.getByLabelText('資料夾路徑')).toBeDefined();
        });

        it('沒配對：兩個入口都沒有', () => {
            work.available = true;
            render(<LocalHelperTab />);
            expect(ways()).toEqual([false, false]);
        });

        it('送出的那一件照這一頁讀到的名單說，不管小幫手在不在線；送出後名單和專案都重讀', () => {
            helper.status = { paired: true, online: false, helper_version: null };
            work.progress = { ticket: 't', state: 'unsure', code: null, id: 'k', name: 'ComfyUI', adding: true, souls_saved: null, mine: false, program: false };
            folders.value = { kind: 'failed' };
            render(<LocalHelperTab />);
            expect(asked.with.at(-1)).toBe(folders.value);
            expect(screen.getByText(/不確定上次送的「ComfyUI」有沒有開好/)).toBeDefined();
            expect(screen.queryByText(/離開這一頁沒關係/)).toBeNull();
            const before = folders.refresh;
            React.act(() => asked.reread());
            expect(folders.refresh).toBe(before + 1);
            expect(refreshProjects).toHaveBeenCalledTimes(1);
        });
    });

    it('配對了就讀開放名單：小幫手沒連上也要看得到還記得給誰用', () => {
        const { rerender } = render(<LocalHelperTab />);
        expect(folders.enabledWith.at(-1)).toBe(false);
        helper.status = { paired: true, online: false, helper_version: null };
        rerender(<LocalHelperTab />);
        expect(folders.enabledWith.at(-1)).toBe(true);
    });

    it.each([undefined, 'helper_older', 'touka_older'] as const)(
        '小幫手沒連上（%s）：租約與在跑的程式還在，讓它們說「看不到」——程式可能還在跑',
        (version_problem) => {
            helper.status = { paired: true, online: false, helper_version: null, runs_programs: false, version_problem };
            render(<LocalHelperTab />);
            expect(screen.getByText('租約 false')).toBeDefined();
            expect(screen.getByText('在跑的程式')).toBeDefined();
            expect(screen.queryByText(/這一版小幫手還不能跑程式/)).toBeNull();
        },
    );

    it('換成自己配對之後重新讀：之前說過「不是你」的不留著', () => {
        helper.status = { paired: true, online: false, helper_version: null };
        const { rerender } = render(<LocalHelperTab />);
        rerender(<LocalHelperTab />);
        expect([mounted.mock.calls.length, listed.mock.calls.length]).toEqual([1, 1]);
        helper.code = 'new.code';
        rerender(<LocalHelperTab />);
        // 上一次選靈魂的結果、按到一半的確認框也不留
        expect([mounted.mock.calls.length, listed.mock.calls.length]).toEqual([2, 2]);
    });

    it('這一版小幫手不能跑程式：只說一句，不顯示租約', () => {
        helper.status = { paired: true, online: true, helper_version: '0.11.0', runs_programs: false };
        render(<LocalHelperTab />);
        expect(screen.getByText(/這一版小幫手還不能跑程式/)).toBeDefined();
        expect(screen.queryByText(/租約 /)).toBeNull();
    });

    it.each([
        [{ executable: true, usable: true, souls: ['Hana'] }, true],
        [{ executable: true, usable: true, souls: [] }, false],
        [{ executable: true, usable: true, souls: [], projects: [] }, false],
        [{ executable: true, usable: true, souls: [], projects: [{ id: 'p1', name: 'Alpha' }] }, true],
        [{ executable: true, usable: false, souls: ['Hana'] }, false],
        [{ executable: false, usable: true, souls: ['Hana'] }, false],
    ])('能跑程式時顯示租約，並說有沒有開放好、也有誰能用的資料夾（%j）', (folder, expected) => {
        helper.status = { paired: true, online: true, helper_version: '0.18.0', runs_programs: true };
        folders.value = {
            kind: 'loaded',
            data: { state: 'ok', exposed: false, folders: [{ name: 'Game', path: 'D:\\Game', writable: true, ...folder }], omitted: 0 },
        };
        render(<LocalHelperTab />);
        expect(screen.getByText(`租約 ${expected}`)).toBeDefined();
        expect(screen.getByText('在跑的程式')).toBeDefined();
    });

    it('資料夾名單變了：專案也重抓（拿掉的資料夾，用它的專案也少一個）', () => {
        helper.status = { paired: true, online: true, helper_version: '0.18.0' };
        render(<LocalHelperTab />);
        expect(refreshProjects).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: '名單變了' }));
        expect(refreshProjects).toHaveBeenCalledTimes(1);
    });

    it('沒配對：說只有 Windows、去哪裡裝', () => {
        render(<LocalHelperTab />);
        expect(screen.getByText(/只有 Windows/)).toBeDefined();
        expect(screen.getByText(/到 GitHub 的 ToukaLocal 頁面複製安裝指令/)).toBeDefined();
    });

    it('有配對碼時提醒：先看 Touka 真的在跑，只貼自己產生的', () => {
        helper.code = 'SECRET-CODE';
        render(<LocalHelperTab />);
        expect(screen.getByText(/先看 Touka 真的在跑.*只貼自己在 Touka 設定頁產生的/)).toBeDefined();
    });

    it.each([
        ['解除配對', /正在跑的程式不會馬上停，最多還會跑 10 分鐘.*全部停止並收回租約/],
        ['換一組配對碼', /貼上之後租約會結束.*最多還會跑 10 分鐘/],
    ])('%s 的確認說清楚正在跑的程式會怎樣', (name, text) => {
        helper.status = { paired: true, online: true, helper_version: '0.18.0', runs_programs: true };
        render(<LocalHelperTab />);
        fireEvent.click(screen.getByRole('button', { name }));
        expect(screen.getByText(text)).toBeDefined();
    });
});

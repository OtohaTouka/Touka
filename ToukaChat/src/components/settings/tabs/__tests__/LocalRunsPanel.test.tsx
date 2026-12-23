import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';

const seen = {
    runs: { kind: 'loading' } as { kind: string; data?: Record<string, unknown> },
    sending: [] as string[],
    answers: [] as { job: string; command: string; status: string }[],
    stop: vi.fn(async () => undefined),
};
vi.mock('@/hooks/settings/useLocalRuns', () => ({ useLocalRuns: () => seen }));
vi.mock('@/lib/providers/AgentProvider', () => ({ useAgents: () => ({ agents: [{ id: 'soul-1', name: '透華' }] }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
    useSessionList: () => ({ sessions: [{ id: 's1', title: '做遊戲' }, { id: 's2', title: '' }] }),
}));

import { LocalRunsPanel } from '../LocalRunsPanel';

const RUN = {
    job: 'J1', command: 'python main.py', soul: 'soul-1', conversation: '舊標題', session_id: 's1',
    folder: 'Game', subfolder: null, decided_by: 'helper_window', seconds: 125, stopping: false,
};
const ENDED = { ...RUN, job: 'E1', ended_seconds_ago: 30, why: 'ended', code: 0 };

function list(data: Record<string, unknown>) {
    seen.runs = { kind: 'loaded', data: { state: 'ok', waiting: null, running: [], recent: [], ...data } };
}

describe('LocalRunsPanel（ADR-0353 PR 7b）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        seen.sending = [];
        seen.answers = [];
    });

    it('列出指令、靈魂、對話、資料夾、誰放行的、跑了多久', () => {
        list({ running: [{ ...RUN, subfolder: 'src' }] });
        render(<LocalRunsPanel />);
        expect(screen.getByText('python main.py')).toBeDefined();
        expect(screen.getByText('透華・做遊戲・Game\\src')).toBeDefined();
        // 誰放行的不和小幫手給的名字放在同一行
        expect(screen.getByText('你在小幫手按了核准・已經跑了 2 分')).toBeDefined();
        expect(screen.getByText('按停止算你說不；只是想收掉用完的程式，請靈魂去停。')).toBeDefined();
    });

    it.each([
        [{ session_id: null }, '透華・舊標題'],
        [{ session_id: 's2' }, '透華・舊標題'],
        [{ soul: 'gone' }, 'gone・做遊戲'],
        [{ decided_by: 'auto_review' }, '審查員放行'],
        [{ decided_by: 'yolo' }, 'YOLO 直接跑'],
    ])('Touka 不知道的用小幫手給的（%j）', (changes, text) => {
        list({ running: [{ ...RUN, ...changes }] });
        render(<LocalRunsPanel />);
        expect(screen.getByText(new RegExp(text))).toBeDefined();
    });

    it('指令與名稱裡看不見的字元標出來', () => {
        list({ running: [{ ...RUN, command: 'echo a\u202eb', session_id: null, conversation: 'x\u200by' }] });
        render(<LocalRunsPanel />);
        expect(document.body.textContent).not.toMatch(/[\u202e\u200b]/);
        const button = screen.getByRole('button');
        expect(button.getAttribute('aria-label')).not.toMatch(/[\u202e]/);
    });

    it('停止：送出的是那一個；送出中、小幫手正在停的都不能再按', () => {
        list({ running: [RUN, { ...RUN, job: 'J2', command: 'two' }, { ...RUN, job: 'J3', command: 'three', stopping: true }] });
        seen.sending = ['J2'];
        render(<LocalRunsPanel />);
        const [one, two, three] = screen.getAllByRole('button') as HTMLButtonElement[];
        expect([one.disabled, two.disabled, three.disabled]).toEqual([false, true, true]);
        expect(two.textContent).toBe(three.textContent);
        expect(two.textContent).not.toBe(one.textContent);
        fireEvent.click(one);
        expect(seen.stop).toHaveBeenCalledExactlyOnceWith(RUN);
    });

    it.each([
        ['stopped', '「python main.py」：小幫手收到了，正在停。', true],
        ['asked', /^「python main.py」：.*小幫手還沒確認，Touka 會再送一陣子.*再按一次/, false],
        ['gone', '「python main.py」：已經沒在跑了。', false],
        ['failed', /^「python main.py」：不確定停止有沒有送到/, false],
    ])('停止的結果（%s）：寫是哪一個；從在跑的清單消失才算停了，就不再說', (status, text, disabled) => {
        list({ running: [RUN] });
        seen.answers = [{ job: 'J1', command: RUN.command, status }];
        const { rerender } = render(<LocalRunsPanel />);
        expect(screen.getByText(text)).toBeDefined();
        expect((screen.getByRole('button') as HTMLButtonElement).disabled).toBe(disabled);
        list({ recent: [{ ...ENDED, job: 'J1', why: 'withdrawn' }] });
        rerender(<LocalRunsPanel />);
        expect(screen.queryByText(text)).toBeNull();
    });

    it('停了兩個：各說各的；之後看不到清單也留著，看不見的字元標出來', () => {
        list({ state: 'offline', running: null, recent: null });
        seen.answers = [{ job: 'J1', command: 'one\u202e', status: 'failed' }, { job: 'J2', command: 'two', status: 'stopped' }];
        render(<LocalRunsPanel />);
        expect(screen.getByText(/^「one.*不確定停止有沒有送到/).textContent).not.toContain('\u202e');
        expect(screen.getByText('「two」：小幫手收到了，正在停。')).toBeDefined();
    });

    it.each([
        [{}, '跑完了'],
        [{ code: 3 }, '跑完了，但失敗（結束碼 3）'],
        [{ code: null }, '跑完了，不知道結束碼'],
        [{ why: 'not_started', code: null }, '沒有跑起來'],
        [{ why: 'stopped', code: 1 }, '在小幫手停掉的（你按了停止，或它為了安全自己停）'],
        [{ why: 'withdrawn' }, 'Touka 叫它停下'],
        [{ why: 'paused' }, '租約結束、暫停，或連不上 Touka，所以停了'],
        [{ why: 'folder' }, '它的資料夾不再開放跑程式，所以停了'],
        [{ why: 'screen' }, '它可能碰得到你的畫面，為了安全停掉了'],
        [{ why: 'crowded' }, '視窗開太多，所以停了'],
        [{ why: 'unwatched' }, '小幫手看不住它，所以停了'],
        [{ why: 'something_new' }, '停下了，原因寫在小幫手主視窗'],
    ])('跑完的說怎麼結束的（%j）', (changes, text) => {
        list({ recent: [{ ...ENDED, ...changes }] });
        render(<LocalRunsPanel />);
        const row = screen.getByRole('listitem');
        expect(within(row).getByText(`你在小幫手按了核准・30 秒前結束：${text}`)).toBeDefined();
        expect(within(row).queryByRole('button')).toBeNull();
        expect(screen.getByText('最近跑完的（小幫手重開或換配對就清空）')).toBeDefined();
        expect(screen.getByText('清單上沒有在跑的程式。')).toBeDefined();
    });

    it('小幫手的視窗在等人：只提示，沒有停止的按鈕', () => {
        list({ waiting: 'W1' });
        render(<LocalRunsPanel />);
        expect(screen.getByText('小幫手的視窗正在等你決定，請到小幫手看。')).toBeDefined();
        expect(screen.queryByRole('button')).toBeNull();
    });

    it.each(['offline', 'waiting', 'stale'])('看不到時不說「沒有在跑」（%s）', (state) => {
        list({ state, running: null, recent: null });
        render(<LocalRunsPanel />);
        expect(screen.getByText(/看不到有沒有程式在跑.*可能還在跑.*10 分鐘.*全部停止並收回租約/)).toBeDefined();
        expect(screen.queryByText('清單上沒有在跑的程式。')).toBeNull();
    });

    it('讀不到照實說；還沒讀到、不是配對的人就不顯示', () => {
        seen.runs = { kind: 'failed' };
        const { container, rerender } = render(<LocalRunsPanel />);
        expect(screen.getByText('現在讀不到在跑的程式，等一下會再試。')).toBeDefined();
        for (const kind of ['loading', 'denied']) {
            seen.runs = { kind };
            rerender(<LocalRunsPanel />);
            expect(container.textContent).toBe('');
        }
    });
});

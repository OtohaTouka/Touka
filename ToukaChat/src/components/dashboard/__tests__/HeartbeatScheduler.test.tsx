import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { HeartbeatScheduler } from '../HeartbeatScheduler';
import React from 'react';
import { useAuth } from '@/contexts/AuthContext';
import { useHeartbeatSchedules, type Schedule } from '@/hooks/useHeartbeatSchedules';
import { useAgents } from '@/lib/providers/AgentProvider';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { toast } from 'sonner';

// 現在是台北 2026-12-30 12:00；真的時鐘會讓寫死的單次時間有一天變成過去
const NOW = Date.UTC(2026, 11, 30, 4, 0);
vi.mock('@/lib/time_utils', async importOriginal => ({
    ...await importOriginal<typeof import('@/lib/time_utils')>(), getSystemEpoch: () => NOW,
}));

function authState(role = 'normal'): ReturnType<typeof useAuth> {
    return {
        user: { id: 'owned-user', email: 'owned@example.com', status: 'active', role, owned_agents: ['AgentAlpha'] },
        isAuthenticated: true, isLoading: false, accessToken: 'synthetic',
        login: vi.fn(), logout: vi.fn(), logoutEverywhere: vi.fn(), logoutNotice: null, refreshUser: vi.fn(),
    };
}

vi.mock('@/contexts/AuthContext', () => ({
    useAuth: vi.fn(() => ({ user: { role: 'normal', owned_agents: ['AgentAlpha'] } })),
}));
vi.mock('@/hooks/useHeartbeatSchedules', () => ({
    useHeartbeatSchedules: vi.fn(),
}));

// Mock dependencies
vi.mock('@/lib/connections', () => ({
    getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
    getActiveHeartbeatUrl: vi.fn(() => 'http://localhost:8082'),
    fetchTouka: vi.fn().mockResolvedValue({
        ok: true,
        json: () => Promise.resolve({ data: [] })
    }),
}));

vi.mock('sonner', () => ({ toast: { warning: vi.fn() } }));
vi.mock('@/lib/providers/AgentProvider', () => ({ useAgents: vi.fn() }));

vi.mock('@/lib/providers/SessionListProvider', () => ({
    useSessionList: vi.fn(() => ({ sessions: [] })),
}));

// Mock window.fetch for Heartbeat API
global.fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: () => Promise.resolve([])
});

/** 左側欄的對話。 */
const withTalks = (...sessions: Partial<ReturnType<typeof useSessionList>['sessions'][number]>[]) =>
    vi.mocked(useSessionList).mockReturnValue({ sessions } as ReturnType<typeof useSessionList>);

/** 靈魂清單，照這個順序。 */
const withAgents = (...ids: string[]) =>
    vi.mocked(useAgents).mockReturnValue({ agents: ids.map(id => ({ id, name: id })) } as ReturnType<typeof useAgents>);

describe('HeartbeatScheduler', () => {
    const save = vi.fn();
    const remove = vi.fn();
    const confirm = vi.fn();
    beforeEach(() => {
        vi.clearAllMocks();
        save.mockResolvedValue(false);
        vi.mocked(useHeartbeatSchedules).mockReturnValue({
            schedules: [], isLoading: false, isSaving: false, loadError: null, mutationError: null,
            mutationState: 'idle', loadSchedules: vi.fn(), saveSchedule: save, deleteSchedule: remove, confirmSchedules: confirm,
        } as ReturnType<typeof useHeartbeatSchedules>);
        vi.mocked(useAuth).mockReturnValue(authState());
        withAgents('AgentAlpha', 'Other');
        withTalks();
    });
    it('應該能在每日模式下新增、顯示與刪除時間點標籤', async () => {
        render(<HeartbeatScheduler />);

        // 切換到新增模式
        const addBtn = screen.getByText(/新增任務/i);
        fireEvent.click(addBtn);

        // 切換到每日模式
        const dailyBtn = screen.getByText(/每日固定/i);
        fireEvent.click(dailyBtn);

        // 尋找輸入框並新增時間
        const timeInput = screen.getByLabelText(/新增時間點/i);
        fireEvent.change(timeInput, { target: { value: '12:30' } });

        const plusBtn = screen.getByRole('button', { name: /plus/i });
        fireEvent.click(plusBtn);

        // 1. 驗證標籤是否出現
        expect(screen.getByText('12:30')).toBeDefined();

        // 2. 驗證「已設定的時間清單」標題是否出現
        expect(screen.getByText(/已設定的時間清單/i)).toBeDefined();

        // 3. 測試刪除功能
        const removeBtn = screen.getByLabelText(/remove 12:30/i);
        fireEvent.click(removeBtn);

        // 4. 驗證標籤是否消失
        expect(screen.queryByText('12:30')).toBeNull();
    });

    it('只提供真人可管理的 agent，admin 可選全部', () => {
        const view = render(<HeartbeatScheduler />);
        fireEvent.click(screen.getByText(/新增任務/i));
        expect(screen.queryByRole('option', { name: 'Other' })).toBeNull();
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        view.rerender(<HeartbeatScheduler />);
        expect(screen.getByRole('option', { name: 'Other' })).toBeDefined();
    });

    it('每日儲存失敗保留編輯值，不修改原 state 陣列', async () => {
        render(<HeartbeatScheduler />);
        fireEvent.click(screen.getByText(/新增任務/i));
        fireEvent.click(screen.getByText(/每日固定/i));
        const input = screen.getByLabelText(/新增時間點/i);
        fireEvent.change(input, { target: { value: '12:30' } });
        fireEvent.click(screen.getByRole('button', { name: /plus/i }));
        fireEvent.change(input, { target: { value: '13:45' } });
        fireEvent.click(screen.getByRole('button', { name: /建立排程|新增排程|啟動排程/i }));
        await waitFor(() => expect(save).toHaveBeenCalled());
        fireEvent.change(screen.getByRole('textbox'), { target: { value: 'retained edit' } });
        expect(screen.getByDisplayValue('retained edit')).toBeDefined();
        expect(screen.getByText('12:30')).toBeDefined();
        expect(screen.queryByText('13:45')).toBeNull();
        expect(save.mock.calls[0][1].daily_times).toEqual(['12:30', '13:45']);
    });

    it('模式標籤和後端對應一致：safe→Auto、full→YOLO、看不懂→Manual（ADR-0246）', () => {
        const base = { agent_id: 'AgentAlpha', active: true, mode: 'interval' as const, interval_minutes: 60,
            pulse_count: 1, session_mode: 'pulse', session_id: 'x', needs_confirm: false };
        const current = vi.mocked(useHeartbeatSchedules).getMockImplementation()!();
        vi.mocked(useHeartbeatSchedules).mockReturnValue({ ...current, schedules: [
            { ...base, id: 'a', security_level: 'safe' },
            { ...base, id: 'b', security_level: 'full' },
            { ...base, id: 'c', security_level: 'readonly' },
        ] });
        render(<HeartbeatScheduler />);
        expect(screen.getAllByText('Auto')).toHaveLength(1);
        expect(screen.getAllByText('YOLO')).toHaveLength(1);
        expect(screen.getAllByText('Manual')).toHaveLength(1);
        expect(screen.queryByText('safe')).toBeNull();
        fireEvent.click(screen.getByText(/新增任務/i));
        expect(screen.getByRole('option', { name: 'Auto（無人在場時不跑指令）' })).toHaveValue('safe');
        expect(screen.getByRole('option', { name: 'YOLO（⚠️ 有風險）' })).toHaveValue('full');
        expect(screen.queryByText(/唯讀/)).toBeNull();
    });

    it('清單失敗顯示錯誤和重試，不能當成空排程', () => {
        const view = render(<HeartbeatScheduler />);
        expect(screen.getByText(/尚未建立任何/)).toBeInTheDocument();
        hook({ loadError: 'owned visible error' });
        view.rerender(<HeartbeatScheduler />);
        expect(screen.getByRole('alert')).toHaveTextContent('owned visible error');
        expect(screen.getByRole('button', { name: /重新載入/ })).toBeDefined();
        expect(screen.queryByText(/尚未建立任何/)).toBeNull();
    });

    it.each([['清單沒讀到', { loadError: '讀不到' }], ['正在存', { isSaving: true }]])('%s：不能開關、刪除，表單也不能存', (_name, state) => {
        const { edit, relist } = withSchedules({});
        edit();
        const buttons = ['停用排程', '刪除排程', '確認修改排程'].map(name => screen.getByRole('button', { name }));
        buttons.forEach(button => expect(button).toBeEnabled());
        hook(state);
        relist({});
        buttons.forEach(button => expect(button).toBeDisabled());
    });

    it('按電源鍵只換開關：開著的停用，停用的打開，其他欄位原樣送回', () => {
        const { rows } = withSchedules({ ...CHANGED, ...EVERY_TIME, weekdays: [0] }, { active: false });
        click('停用排程');
        expect(save).toHaveBeenLastCalledWith('job-0', { ...rows()[0], active: false });
        click('打開排程');
        expect(save).toHaveBeenLastCalledWith('job-1', { ...rows()[1], active: true });
    });

    it('按刪除要先確認，刪的是那一筆', () => {
        withSchedules({}, {}, {});
        fireEvent.click(screen.getAllByRole('button', { name: '刪除排程' })[1]);
        expect(remove).not.toHaveBeenCalled();
        const { action } = vi.mocked(toast.warning).mock.calls[0][1] as { action: { label: string; onClick: () => void } };
        expect(action.label).toBe('確認刪除');
        action.onClick();
        expect(remove.mock.calls).toEqual([['job-1']]);
    });

    // 編輯與新增的表單：存進去的只能是看得到、改過的
    const DEFAULTS = {
        agent_id: 'AgentAlpha', mode: 'interval', interval_minutes: 60, pulse_count: 1, pulse_slots: null,
        security_level: 'safe', init_prompt: '妳最近過得好嗎？請檢查一下記憶與進度。', active: true,
        session_mode: 'home', session_id: 'home', model_override: null, weekdays: [],
    };
    /** 每一格都和預設值不同；`mode` 與時間另外給。 */
    const CHANGED: Partial<Schedule> = {
        agent_id: 'Other', security_level: 'full', pulse_count: 5, pulse_slots: 9,
        session_mode: 'independent', session_id: 'pulse_channel_default', init_prompt: '改過的話', model_override: 'model-x',
    };
    // 2026-12-31 08:15（台北）
    const ONCE_MS = Date.UTC(2026, 11, 31, 0, 15);
    // Heartbeat 換模式時留著舊的時間，所以一筆可以三種都有
    const EVERY_TIME: Partial<Schedule> = { interval_minutes: 5, daily_times: ['22:00'], once_datetime: ONCE_MS };

    /** 換掉 hook 回的幾個欄位，其他照舊；回傳換好的樣子。 */
    function hook(part: Partial<ReturnType<typeof useHeartbeatSchedules>> = {}) {
        const next = { ...vi.mocked(useHeartbeatSchedules).getMockImplementation()!(), ...part };
        vi.mocked(useHeartbeatSchedules).mockReturnValue(next);
        return next;
    }
    /** 清單上放這些排程；沒寫的欄位是一筆普通的每小時一次。 */
    const listed = (...rows: Partial<Schedule>[]) => hook({
        schedules: rows.map((row, n) => ({ id: `job-${n}`, agent_id: 'AgentAlpha', active: true, mode: 'interval',
            interval_minutes: 60, pulse_count: 1, security_level: 'safe', session_mode: 'home', session_id: 'home',
            needs_confirm: false, ...row })),
    });
    /** 清單上放這些排程，畫出來；`edit(n)` 按第 n 筆的編輯；`relist` 換掉清單（別處改了、刪了）。 */
    function withSchedules(...rows: Partial<Schedule>[]) {
        listed(...rows);
        const { container, rerender } = render(<HeartbeatScheduler />);
        return {
            edit: (n = 0) => fireEvent.click(screen.getAllByRole('button', { name: '編輯排程' })[n]),
            rows: () => hook().schedules,
            when: () => container.querySelector<HTMLInputElement>('input[type="datetime-local"]')!,
            relist: (...next: Partial<Schedule>[]) => { listed(...next); rerender(<HeartbeatScheduler />); },
        };
    }
    const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
    const timeBox = () => screen.getByLabelText(/新增時間點/);
    const pickTime = (value: string) => fireEvent.change(timeBox(), { target: { value } });
    /** 按下送出，回傳這次送出去的內容。 */
    const submit = async (name: '確認修改排程' | '確認建立排程') => {
        const before = save.mock.calls.length;
        click(name);
        await waitFor(() => expect(save).toHaveBeenCalledTimes(before + 1));
        return save.mock.calls[before][1];
    };
    const choose = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    const choices = (label: RegExp) =>
        Array.from(screen.getByLabelText<HTMLSelectElement>(label).options, option => option.value);
    /** 送出鍵變灰，而且說得出是哪一欄、為什麼。 */
    const blocked = (why: RegExp) => {
        expect(screen.getByRole('button', { name: /^確認(修改|建立)排程$/ })).toBeDisabled();
        expect(screen.getByRole('status')).toHaveTextContent(why);
    };
    const ready = () => {
        expect(screen.getByRole('button', { name: /^確認(修改|建立)排程$/ })).toBeEnabled();
        expect(screen.queryByRole('status')).toBeNull();
    };

    it.each([[false, false], [true, true], [undefined, true]])('編輯不動開關：原本是 %s，存成 %s', async (active, saved) => {
        const { edit } = withSchedules({ active });
        edit();
        expect((await submit('確認修改排程')).active).toBe(saved);
    });

    it.each<Partial<Schedule>>([
        { mode: 'interval', interval_minutes: 5 }, { mode: 'daily', daily_times: ['22:00'] }, { mode: 'once', once_datetime: ONCE_MS },
        { mode: 'daily', daily_times: ['22:00'], weekdays: [0, 2, 4] },
    ])('編輯不改就存，每一格都原樣送回：$mode', async (kind) => {
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        const { edit } = withSchedules({ ...CHANGED, ...EVERY_TIME, ...kind });
        edit();
        expect(await submit('確認修改排程')).toEqual({ id: 'job-0', active: true, ...CHANGED, weekdays: [], ...kind });
    });

    it.each(['取消編輯', '存好', '新增後取消'])('%s之後再按新增，每一格都是預設值', async (how) => {
        save.mockResolvedValue(true);
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        const { edit, when } = withSchedules({ ...CHANGED, ...EVERY_TIME, mode: 'daily' });
        if (how === '新增後取消') {
            click('新增任務');
            fireEvent.change(screen.getByRole('option', { name: /^YOLO/ }).closest('select')!, { target: { value: 'full' } });
            fireEvent.change(screen.getByRole('textbox'), { target: { value: '改過的話' } });
            click('每日固定');
            pickTime('12:30');
            click('plus');
            pickTime('13:00');
            click('取消');
        } else {
            edit();
            if (how === '存好') await submit('確認修改排程');
            else click(how);
            await screen.findByRole('button', { name: '新增任務' });
        }
        click('新增任務');
        expect(await submit('確認建立排程')).toEqual({ id: undefined, ...DEFAULTS });
        await screen.findByRole('button', { name: '新增任務' });
        click('新增任務');
        click('每日固定');
        expect(timeBox()).toHaveValue('08:00');
        expect(screen.queryByText('已設定的時間清單')).toBeNull();
        expect(screen.getByRole('button', { name: '確認建立排程' })).toBeDisabled();
        click('單次觸發');
        expect(when()).toHaveValue('');
        choose(/發送目標/, 'independent');
        expect(screen.getByLabelText(/選擇目標對話/)).toHaveValue('pulse_channel_default');
    });

    it('編輯另一筆時，不會帶著上一筆的時間', () => {
        const { edit, when } = withSchedules({ ...EVERY_TIME, mode: 'daily' }, {});
        edit(0);
        edit(1);
        click('單次觸發');
        expect(when()).toHaveValue('');
        click('每日固定');
        expect(screen.queryByText('已設定的時間清單')).toBeNull();
    });

    describe.each(['Asia/Taipei', 'America/New_York', 'UTC'])('單次排程，瀏覽器在 %s', (zone) => {
        beforeEach(() => { vi.stubEnv('TZ', zone); });
        afterEach(() => { vi.unstubAllEnvs(); });

        it.each([
            [ONCE_MS, '2026-12-31T08:15', '2026/12/31 上午8:15:00'],
            [Date.UTC(2026, 11, 31, 17, 0), '2027-01-01T01:00', '2027/1/1 上午1:00:00'], // 台北已經是隔天
            [ONCE_MS + 30_000, '2026-12-31T08:15:30.000', '2026/12/31 上午8:15:30'], // jsdom 會補上 .000
            [ONCE_MS + 30_123, '2026-12-31T08:15:30.123', '2026/12/31 上午8:15:30'],
        ])('打開不改再存，%i 一毫秒都不變；欄位和清單是同一個時間', async (ms, shown, listed) => {
            const { edit, when } = withSchedules({ mode: 'once', once_datetime: ms });
            edit();
            expect(when()).toHaveValue(shown);
            expect(screen.getByText(`單次觸發: ${listed}`)).toBeInTheDocument();
            expect((await submit('確認修改排程')).once_datetime).toBe(ms);
        });

        it('改過的時間照台北時間存；清空就不能存', async () => {
            const { edit, when } = withSchedules({ mode: 'once', once_datetime: ONCE_MS });
            edit();
            fireEvent.change(when(), { target: { value: '2027-01-02T09:30' } });
            expect((await submit('確認修改排程')).once_datetime).toBe(Date.UTC(2027, 0, 2, 1, 30));
            fireEvent.change(when(), { target: { value: '' } });
            blocked(/執行時間/);
        });
    });

    it('編輯每天的排程：沒動過新增那一格，時間和順序都不變', async () => {
        const { edit } = withSchedules({ mode: 'daily', daily_times: ['22:00', '09:00'] });
        edit();
        expect((await submit('確認修改排程')).daily_times).toEqual(['22:00', '09:00']);
        pickTime('09:00'); // 清單上已經有的不重複加，重複的後端會拒絕
        expect((await submit('確認修改排程')).daily_times).toEqual(['22:00', '09:00']);
    });

    it('編輯每天的排程：挑了時間還沒按加就存，幫他加；按過加又刪掉的不再加回來', async () => {
        const { edit } = withSchedules({ mode: 'daily', daily_times: ['09:00'] });
        edit();
        pickTime('07:30');
        expect((await submit('確認修改排程')).daily_times).toEqual(['07:30', '09:00']);
        click('plus');
        fireEvent.click(screen.getByLabelText('remove 07:30'));
        expect((await submit('確認修改排程')).daily_times).toEqual(['09:00']);
    });

    it('新增每天的排程：一個時間都沒有不能送出，挑好時間就可以', async () => {
        withSchedules();
        click('新增任務');
        click('每日固定');
        const create = screen.getByRole('button', { name: '確認建立排程' });
        blocked(/挑好時間.*右邊的＋/); // 格子裡已經寫著 08:00，要說得出下一步
        pickTime('12:30');
        expect(create).toBeEnabled();
        expect((await submit('確認建立排程')).daily_times).toEqual(['12:30']);
        pickTime('');
        blocked(/還沒有時間點/);
    });

    // 每週幾：0＝週一，和後端一樣；都沒選就是每天
    const day = (name: string) => screen.getByRole('button', { name });
    const pressed = () => within(screen.getByRole('group', { name: /星期幾/ })).getAllByRole('button', { pressed: true })
        .map(button => button.textContent);

    it('每週一三五：選了照順序存，卡片寫得出是哪幾天；再按一次取消', async () => {
        const { edit } = withSchedules({ mode: 'daily', daily_times: ['09:00'], weekdays: [0, 2, 4] },
            { mode: 'daily', daily_times: ['22:00'], weekdays: [] });
        expect(screen.getByText('週一 週三 週五: 09:00')).toBeInTheDocument();
        expect(screen.getByText('每日固定時段: 22:00')).toBeInTheDocument();
        edit(1);
        fireEvent.click(day('週五'));
        fireEvent.click(day('週日'));
        fireEvent.click(day('週一'));
        expect(pressed()).toEqual(['週一', '週五', '週日']);
        fireEvent.click(day('週日'));
        expect((await submit('確認修改排程')).weekdays).toEqual([0, 4]);
    });

    it('七天全選等於每天，存成空的；換成別的模式也清掉', async () => {
        const { edit } = withSchedules({ mode: 'daily', daily_times: ['09:00'], weekdays: [0, 1, 2, 3, 4, 5] });
        edit();
        fireEvent.click(day('週日'));
        expect(await submit('確認修改排程')).toMatchObject({ mode: 'daily', weekdays: [] });
        edit();
        expect(pressed()).toHaveLength(6);
        click('時間間隔');
        expect(await submit('確認修改排程')).toMatchObject({ mode: 'interval', weekdays: [] });
        edit();
        click('單次觸發');
        expect(screen.queryByRole('group', { name: /星期幾/ })).toBeNull();
    });

    it('星期幾有重複的（只有從 API 存得進去），不會被當成七天全選', async () => {
        const { edit } = withSchedules({ active: false, mode: 'daily', daily_times: ['09:00'], weekdays: [0, 0, 1, 1, 2, 2, 3] });
        edit();
        expect((await submit('確認修改排程')).weekdays).toEqual([0, 1, 2, 3]);
    });

    it('三個模式按鈕說得出目前選的是哪一個', () => {
        withSchedules();
        click('新增任務');
        const chosen = () => screen.getAllByRole('button', { pressed: true }).map(button => button.textContent?.trim());
        expect(chosen()).toEqual(['時間間隔']);
        click('單次觸發');
        expect(chosen()).toEqual(['單次觸發']);
    });

    it.each(['', '0', '-5', '1.5'])('間隔填「%s」不能存，說得出是哪一欄；填對就可以', async (value) => {
        withSchedules();
        click('新增任務');
        choose(/^間隔/, value);
        blocked(/間隔.*1 以上的整數/);
        choose(/^間隔/, '15');
        ready();
        expect((await submit('確認建立排程')).interval_minutes).toBe(15);
    });

    it('脈衝次數、工具輪上限填負數不能存，說得出是哪一欄；工具輪上限原本是 0 的照樣存得了', async () => {
        const { edit } = withSchedules({ pulse_slots: 0 });
        edit();
        choose(/^脈衝次數/, '-3');
        blocked(/脈衝次數.*1 以上的整數/);
        choose(/^脈衝次數/, '3');
        choose(/^工具輪上限/, '-1');
        blocked(/工具輪上限.*1 以上的整數/);
        choose(/^工具輪上限/, '0');
        ready();
        expect(await submit('確認修改排程')).toMatchObject({ pulse_count: 3, pulse_slots: 0 });
    });

    it('單次的年份多打一位：說年份不對，不說還沒選', () => {
        const { edit, when } = withSchedules({ mode: 'once', once_datetime: ONCE_MS, active: false });
        edit();
        fireEvent.change(when(), { target: { value: '12026-12-31T08:15' } });
        blocked(/執行時間.*年份/);
        expect(screen.getByRole('status')).not.toHaveTextContent('還沒選');
    });

    it('單次的時間已經過了不能存，改成之後的就可以；停用的照樣存得了', async () => {
        const passed = { mode: 'once' as const, once_datetime: NOW - 1000 };
        const { edit, when } = withSchedules(passed, { ...passed, active: false });
        edit(0);
        blocked(/執行時間.*已經過了/);
        fireEvent.change(when(), { target: { value: '2026-12-30T12:00' } }); // 剛好現在
        blocked(/執行時間.*已經過了/);
        fireEvent.change(when(), { target: { value: '2026-12-30T12:01' } });
        ready();
        edit(1);
        ready();
        expect(await submit('確認修改排程')).toMatchObject({ active: false, once_datetime: NOW - 1000 });
    });

    it('過了的單次寫「時間已過」，不說它還在等；卡片不再寫從來沒跑過', () => {
        withSchedules({ mode: 'once', once_datetime: NOW - 1 }, { mode: 'once', once_datetime: NOW - 1, active: false });
        const passed = screen.getAllByText('時間已過');
        expect(passed).toHaveLength(2);
        passed.forEach(text => expect(text.closest('.rounded-3xl')).toHaveClass('opacity-60')); // 開著的也不亮
        expect(screen.queryByText('Monitoring...')).toBeNull();
        expect(screen.queryByText(/Never|上次執行/)).toBeNull();
        expect(screen.getByText(/有沒有跑過，這裡還看不到/)).toBeInTheDocument();
    });

    it('還沒到的單次和重複的照舊寫在等；清單是空的就不提有沒有跑過', () => {
        const { relist } = withSchedules({ mode: 'once', once_datetime: NOW + 1 }, {}, { active: false });
        expect(screen.getAllByText('Monitoring...')).toHaveLength(2);
        expect(screen.queryByText('時間已過')).toBeNull();
        relist();
        expect(screen.queryByText(/有沒有跑過/)).toBeNull();
    });

    it('單次改成每日之後留著舊的時間，不寫「時間已過」；換掉的星期幾也不寫', () => {
        withSchedules({ mode: 'daily', daily_times: ['22:00'], once_datetime: NOW - 1 }, { weekdays: [0], once_datetime: NOW - 1 });
        expect(screen.queryByText('時間已過')).toBeNull();
        expect(screen.queryByText(/週一/)).toBeNull();
        expect(screen.getAllByText('Monitoring...')).toHaveLength(2);
    });

    it('卡片寫得出誰排的；要確認的、停了的說得出原因，不說它在等（ADR-0400）', () => {
        withSchedules({ made_by: 'you' }, { made_by: 'other' }, { made_by: 'unknown' }, { needs_confirm: true },
            { made_by: 'you', stopped_reason: 'conversation_gone' }, { made_by: 'unknown', stopped_reason: 'changed_outside' });
        const cards = screen.getAllByText('Agent: AgentAlpha').map(title => title.closest<HTMLElement>('.rounded-3xl')!);
        const said = [/你排的/, /另一位主人或管理員排的/, /更新前就有，沒有記下是誰排的/, /還沒確認，現在不會跑/,
            /指定的那段對話刪掉了，所以停了/, /Touka 讀不到它的內容，所以停了/];
        cards.forEach((card, n) => {
            expect(card).toHaveTextContent(said[n]);
            expect(within(card).queryAllByText('Monitoring...')).toHaveLength(n < 3 ? 1 : 0);
            expect(card).not.toHaveClass('opacity-60'); // 停下的原因變淡就看不清楚
        });
        expect(cards[3]).not.toHaveTextContent(/排的$/);
    });

    it('別人排的、停用中的：寫明打開之後用我的身分跑，整段提示都看得到，也不變淡', () => {
        withSchedules({ made_by: 'other', active: false, init_prompt: '別人寫的' }, { made_by: 'other', init_prompt: '開著的' },
            { made_by: 'you', active: false, init_prompt: '我寫的' }, { init_prompt: null });
        const card = (text: string) => screen.getByText(text).closest('.rounded-3xl')!;
        expect(card('別人寫的')).toHaveTextContent('你改了或打開它，之後就用你的身分跑');
        expect(card('別人寫的')).not.toHaveClass('opacity-60');
        expect(card('我寫的')).toHaveClass('opacity-60');
        expect(screen.getByText('別人寫的')).not.toHaveClass('line-clamp-2');
        ['開著的', '我寫的', '（沒有寫提示，會用預設的那一句）'].forEach(text => expect(screen.getByText(text)).toHaveClass('line-clamp-2'));
    });

    it('要確認的集中列在上面：靈魂、時間、模式、在哪裡跑、幾個脈衝、模型、整段提示都看得到，一顆按鈕只送出這幾個', () => {
        const long = `先看信${'，再看一下'.repeat(40)}，最後說晚安`;
        withTalks({ id: 'talk-7', title: '工作的那段' });
        withSchedules({ made_by: 'you', init_prompt: '不在裡面' },
            { needs_confirm: true, init_prompt: long, security_level: 'full', mode: 'daily', daily_times: ['22:00'], weekdays: [0] },
            { needs_confirm: true, agent_id: 'Other', init_prompt: null, session_mode: 'independent', session_id: 'talk-7',
                pulse_count: 500, model_override: 'pricey-model' },
            ...['talk-8', 'pulse_channel_default', ''].map(session_id => ({ needs_confirm: true, session_mode: 'independent', session_id })));
        const box = screen.getByRole('region', { name: '有 5 個排程要你確認' });
        const rows = within(box).getAllByRole('listitem');
        expect(rows).toHaveLength(5);
        ['AgentAlpha', '週一', '22:00', 'YOLO', 'Home', 'Pulses: 1', long].forEach(text => expect(rows[0]).toHaveTextContent(text));
        ['Other', '每 60 分鐘', 'Auto', '工作的那段', 'Pulses: 500', 'pricey-model', '（沒有寫提示，會用預設的那一句）']
            .forEach(text => expect(rows[1]).toHaveTextContent(text));
        ['talk-8', '預設獨立通道', '預設獨立通道'].forEach((text, n) => expect(rows[n + 2]).toHaveTextContent(text));
        expect(within(rows[0]).getByText(long)).not.toHaveClass('line-clamp-2');
        expect(box).not.toHaveTextContent('不在裡面');
        fireEvent.click(within(box).getByRole('button', { name: '這 5 個都記到我名下' }));
        expect(confirm.mock.calls).toEqual([[['job-1', 'job-2', 'job-3', 'job-4', 'job-5']]]);
    });

    it('管理員只確認得到自己靈魂的；別人的留著，不會一按就全部記到他名下', () => {
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        const { relist } = withSchedules({ needs_confirm: true }, { needs_confirm: true, agent_id: 'Other' });
        const box = screen.getByRole('region', { name: '有 1 個排程要你確認' });
        expect(box).not.toHaveTextContent('Other');
        fireEvent.click(within(box).getByRole('button', { name: '記到我名下' }));
        expect(confirm.mock.calls).toEqual([[['job-0']]]);
        expect(screen.getAllByText('還沒確認，現在不會跑')).toHaveLength(2);
        relist({ needs_confirm: true, agent_id: 'Other' });
        expect(screen.queryByRole('region')).toBeNull();
    });

    it('沒有要確認的就不出現；正在存、清單沒讀到時按不下去', () => {
        const { relist } = withSchedules({ made_by: 'you' });
        expect(screen.queryByRole('region')).toBeNull();
        relist({ needs_confirm: true });
        const button = () => screen.getByRole('button', { name: '記到我名下' });
        expect(button()).toBeEnabled();
        for (const state of [{ isSaving: true }, { loadError: '讀不到' }, { isLoading: true }]) {
            hook(state);
            relist({ needs_confirm: true });
            expect(button()).toBeDisabled();
            hook({ isSaving: false, loadError: null, isLoading: false });
        }
    });

    it('編輯中按了確認：內容沒有變，不說別處改過', () => {
        const { edit, relist } = withSchedules({ needs_confirm: true, stopped_reason: null });
        edit();
        relist({ made_by: 'you', needs_confirm: false, stopped_reason: 'conversation_gone' });
        ready();
    });

    it('指定對話只列這個靈魂的、叫得醒的；換靈魂就改回預設獨立通道', async () => {
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        withTalks({ id: 'mine-1', title: '我的', agent_id: 'AgentAlpha' }, { id: 'mine-2', title: '舊寫法', agent_id: 'ToukaSoulAgentAlpha' },
            { id: 'other', title: '別的靈魂', agent_id: 'Other' }, { id: 'plain', title: '沒有靈魂' },
            { id: 'ghost', title: '無痕', agent_id: 'AgentAlpha', incognito: true },
            { id: 'past', title: '舊家', agent_id: 'AgentAlpha', is_old_home: true },
            { id: 'touka.sns.v1.x', title: '社群', agent_id: 'AgentAlpha' });
        withSchedules();
        click('新增任務');
        choose(/發送目標/, 'independent');
        expect(choices(/選擇目標對話/)).toEqual(['pulse_channel_default', 'mine-1', 'mine-2']);
        choose(/選擇目標對話/, 'mine-1');
        expect(await submit('確認建立排程')).toMatchObject({ session_mode: 'independent', session_id: 'mine-1' });
        choose(/目標 Agent/, 'Other');
        expect(choices(/選擇目標對話/)).toEqual(['pulse_channel_default', 'other']);
        expect(await submit('確認建立排程')).toMatchObject({ agent_id: 'Other', session_mode: 'independent', session_id: 'pulse_channel_default' });
    });

    it('新增時選好對話，靈魂清單的順序變了，也不會換成別的靈魂', async () => {
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        withTalks({ id: 'mine-1', title: '我的', agent_id: 'AgentAlpha' });
        const { relist } = withSchedules();
        click('新增任務');
        choose(/發送目標/, 'independent');
        choose(/選擇目標對話/, 'mine-1');
        withAgents('Other', 'AgentAlpha');
        relist();
        expect(await submit('確認建立排程')).toMatchObject({ agent_id: 'AgentAlpha', session_id: 'mine-1' });
    });

    it('靈魂、對話、模型、安全等級不在選單裡時照原樣列出來，存了也不換成別的', async () => {
        const gone: Partial<Schedule> = { agent_id: 'Deleted', session_mode: 'independent', session_id: 'gone-talk',
            model_override: 'gone-model', security_level: 'readonly' };
        const { edit } = withSchedules(gone);
        edit();
        expect(screen.getByLabelText(/目標 Agent/)).toHaveValue('Deleted');
        expect(screen.getByLabelText(/選擇目標對話/)).toHaveValue('gone-talk');
        expect(screen.getByLabelText(/大腦選擇/)).toHaveValue('gone-model');
        expect(screen.getByLabelText(/安全等級/)).toHaveValue('readonly');
        expect(await submit('確認修改排程')).toMatchObject(gone);
    });

    it.each([
        ['pulse', 'talk-1', 'independent'], ['independent', '', 'independent'],
        ['independent', 'home', 'home'], ['home', 'talk-1', 'home'], // 對話填成 home 的，後端也是回家跑
    ])('發送目標照後端的意思顯示，沒動就原樣送回：%s／%s', async (session_mode, session_id, shown) => {
        const { edit } = withSchedules({ session_mode, session_id });
        expect(screen.getByText(shown === 'home' ? 'Home' : 'Pulse')).toBeInTheDocument();
        edit();
        expect(screen.getByLabelText(/發送目標/)).toHaveValue(shown);
        expect(await submit('確認修改排程')).toMatchObject({ session_mode, session_id });
    });

    it('編輯中那筆被刪掉：不能存，不會重新建立一個開著的', () => {
        const { edit, relist } = withSchedules({ active: false }, {});
        edit(0);
        ready();
        relist();
        blocked(/已經.*刪掉/);
    });

    it('編輯途中在清單上停用，存了也不會打開', async () => {
        const { edit, relist } = withSchedules({});
        edit();
        relist({ active: false });
        ready(); // 開關本來就看清單上的，不算別處改過
        expect((await submit('確認修改排程')).active).toBe(false);
    });

    it.each<Partial<Schedule>>([{ security_level: 'full' }, { init_prompt: '別人改的' }, { mode: 'daily', daily_times: ['09:00'] }])(
        '編輯中那筆在別處改過（%o）：說存下去會蓋掉，還是可以存；取消再打開就是新的', async (change) => {
            const { edit, relist } = withSchedules({ init_prompt: '本來的' });
            edit();
            relist({ init_prompt: '本來的', ...change });
            expect(screen.getByRole('status')).toHaveTextContent(/改過了.*蓋掉.*安全等級/);
            expect((await submit('確認修改排程')).init_prompt).toBe('本來的');
            click('取消編輯');
            edit();
            ready();
            expect(await submit('確認修改排程')).toMatchObject(change);
        });

    it('存檔還沒回來就取消、再打開新增：存好之後新的表單還在，填的也還在', async () => {
        let done = (_ok: boolean) => {};
        save.mockImplementation(() => new Promise<boolean>(resolve => { done = resolve; }));
        const { edit } = withSchedules({});
        edit();
        await submit('確認修改排程');
        click('取消編輯');
        click('新增任務');
        fireEvent.change(screen.getByLabelText(/初始提示詞/), { target: { value: '新的一筆' } });
        await act(async () => done(true));
        expect(screen.getByLabelText(/初始提示詞/)).toHaveValue('新的一筆');
        await submit('確認建立排程');
        await act(async () => done(true));
        expect(screen.queryByLabelText(/初始提示詞/)).toBeNull();
    });
});

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { HeartbeatScheduler } from '../HeartbeatScheduler';
import React from 'react';
import { useAuth } from '@/contexts/AuthContext';
import { useHeartbeatSchedules, type Schedule } from '@/hooks/useHeartbeatSchedules';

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

vi.mock('@/lib/providers/AgentProvider', () => ({
    useAgents: vi.fn(() => ({ agents: [{ id: 'AgentAlpha', name: 'AgentAlpha' }, { id: 'Other', name: 'Other' }] })),
}));

vi.mock('@/lib/providers/SessionListProvider', () => ({
    useSessionList: vi.fn(() => ({ sessions: [] })),
}));

// Mock window.fetch for Heartbeat API
global.fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: () => Promise.resolve([])
});

describe('HeartbeatScheduler', () => {
    const save = vi.fn();
    beforeEach(() => {
        vi.clearAllMocks();
        save.mockResolvedValue(false);
        vi.mocked(useHeartbeatSchedules).mockReturnValue({
            schedules: [], isLoading: false, isSaving: false, loadError: null, mutationError: null,
            mutationState: 'idle', loadSchedules: vi.fn(), saveSchedule: save, deleteSchedule: vi.fn(),
        } as ReturnType<typeof useHeartbeatSchedules>);
        vi.mocked(useAuth).mockReturnValue(authState());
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
            pulse_count: 1, session_mode: 'pulse', session_id: 'x' };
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
        const current = vi.mocked(useHeartbeatSchedules).getMockImplementation()!();
        vi.mocked(useHeartbeatSchedules).mockReturnValue({ ...current, loadError: 'owned visible error' });
        render(<HeartbeatScheduler />);
        expect(screen.getByRole('alert')).toHaveTextContent('owned visible error');
        expect(screen.getByRole('button', { name: /重新載入/ })).toBeDefined();
        expect(screen.queryByText(/目前沒有|沒有排程/)).toBeNull();
    });

    // 編輯與新增的表單：存進去的只能是看得到、改過的
    const DEFAULTS = {
        agent_id: 'AgentAlpha', mode: 'interval', interval_minutes: 60, pulse_count: 1, pulse_slots: null,
        security_level: 'safe', init_prompt: '妳最近過得好嗎？請檢查一下記憶與進度。', active: true,
        session_mode: 'home', session_id: 'home', model_override: null,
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

    /** 清單上放這些排程，畫出來；`edit(n)` 按第 n 筆的鉛筆。 */
    function withSchedules(...rows: Partial<Schedule>[]) {
        const current = vi.mocked(useHeartbeatSchedules).getMockImplementation()!();
        vi.mocked(useHeartbeatSchedules).mockReturnValue({
            ...current,
            schedules: rows.map((row, n) => ({ id: `job-${n}`, agent_id: 'AgentAlpha', active: true, mode: 'interval',
                interval_minutes: 60, pulse_count: 1, security_level: 'safe', session_mode: 'home', session_id: 'home', ...row })),
        });
        const { container } = render(<HeartbeatScheduler />);
        return {
            edit: (n = 0) => fireEvent.click(container.querySelectorAll('svg.lucide-pen')[n].closest('button')!),
            when: () => container.querySelector<HTMLInputElement>('input[type="datetime-local"]')!,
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

    it.each([[false, false], [true, true], [undefined, true]])('編輯不動開關：原本是 %s，存成 %s', async (active, saved) => {
        const { edit } = withSchedules({ active });
        edit();
        expect((await submit('確認修改排程')).active).toBe(saved);
    });

    it.each<Partial<Schedule>>([
        { mode: 'interval', interval_minutes: 5 }, { mode: 'daily', daily_times: ['22:00'] }, { mode: 'once', once_datetime: ONCE_MS },
    ])('編輯不改就存，每一格都原樣送回：$mode', async (kind) => {
        vi.mocked(useAuth).mockReturnValue(authState('admin'));
        const { edit } = withSchedules({ ...CHANGED, ...EVERY_TIME, ...kind });
        edit();
        expect(await submit('確認修改排程')).toEqual({ id: 'job-0', active: true, ...CHANGED, ...kind });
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
        fireEvent.change(screen.getByDisplayValue(/家對話/), { target: { value: 'independent' } });
        expect(screen.getByRole('option', { name: '請選擇一個對話...' }).closest('select')).toHaveValue('');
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

        it('改過的時間照台北時間存；清空就是沒有時間', async () => {
            const { edit, when } = withSchedules({ mode: 'once', once_datetime: ONCE_MS });
            edit();
            fireEvent.change(when(), { target: { value: '2027-01-02T09:30' } });
            expect((await submit('確認修改排程')).once_datetime).toBe(Date.UTC(2027, 0, 2, 1, 30));
            fireEvent.change(when(), { target: { value: '' } });
            expect((await submit('確認修改排程')).once_datetime).toBeNull();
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
        expect(create).toBeDisabled();
        pickTime('12:30');
        expect(create).toBeEnabled();
        expect((await submit('確認建立排程')).daily_times).toEqual(['12:30']);
        pickTime('');
        expect(create).toBeDisabled();
    });
});

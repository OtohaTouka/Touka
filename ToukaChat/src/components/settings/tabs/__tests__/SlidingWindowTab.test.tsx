import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import { SlidingWindowTab } from '../SlidingWindowTab';

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
import { toast } from 'sonner';

// 可變 mock：每個案例先 setConfig 再 render，故與隨機測試次序無關。
const mockState: {
    config: Record<string, unknown>; recall: { enabled?: boolean; unavailable: boolean };
    notes: { enabled?: boolean; chars?: number };
    loading: boolean; saving: boolean; saveConfig: ReturnType<typeof vi.fn>;
} = {
    config: {}, recall: { enabled: true, unavailable: false }, notes: { enabled: false, chars: 4500 }, loading: false, saving: false, saveConfig: vi.fn(),
};
vi.mock('@/hooks/settings/useSlidingWindowSettings', () => ({
    useSlidingWindowSettings: () => mockState,
}));

// 摘要模型選項（ADR-0305）：只列已設定金鑰的模型
const modelState: { models: Array<{ id: string; name: string; provider: string }> | null; loadFailed: boolean } = {
    models: [], loadFailed: false,
};
vi.mock('@/hooks/settings/useKeyedModels', () => ({
    useKeyedModels: () => modelState,
}));

// Radix Select 在 jsdom 不支援 fireEvent.change，換成原生 <select>
vi.mock('@/components/ui/select', async () => {
    const { createElement, Fragment } = await import('react');
    const Select = ({ children, value, onValueChange }: { children: React.ReactNode; value?: string; onValueChange?: (v: string) => void }) =>
        createElement('select', { value, onChange: (e: React.ChangeEvent<HTMLSelectElement>) => onValueChange?.(e.target.value) }, children);
    const Pass = ({ children }: { children?: React.ReactNode }) => createElement(Fragment, null, children);
    const SelectItem = ({ children, value }: { children: React.ReactNode; value: string }) => createElement('option', { value }, children);
    return { Select, SelectTrigger: Pass, SelectValue: () => null, SelectContent: Pass, SelectItem };
});

function setConfig(over: Record<string, unknown>) {
    mockState.config = {
        enabled: true, trigger_pct: 85, target_floor_pct: 60,
        summary_budget_pct: 10, summary_model: 'haiku', prelude_summary_enabled: true, ...over,
    };
}

const HAIKU_45 = { id: 'claude-haiku-4-5', name: 'Claude Haiku 4.5', provider: 'anthropic' };
const HAIKU_55 = { id: 'claude-haiku-5-5', name: 'Claude Haiku 5.5', provider: 'anthropic' };

describe('SlidingWindowTab summary line (<Trans> interpolation, i18n Phase 1)', () => {
    it('with-summary: composes the sentence with interpolated percentages + mono spans', () => {
        setConfig({ summary_budget_pct: 10 });
        const { container } = render(<SlidingWindowTab />);
        const text = container.textContent || '';
        expect(text).toContain('當前設定：context 占用達');
        expect(text).toContain('85%'); // trigger
        expect(text).toContain('60%'); // floor
        expect(text).toContain('10%'); // summary
        expect(text).toContain('70%'); // after = floor + summary
        expect(text).toContain('的摘要，剪後約');
    });

    it('no-summary: shows the pure-lossless-trim sentence (no summary fragment)', () => {
        setConfig({ summary_budget_pct: 0 });
        const { container } = render(<SlidingWindowTab />);
        const text = container.textContent || '';
        expect(text).toContain('（不摘要，純無損剪裁）');
        expect(text).toContain('85%');
        expect(text).toContain('60%');
        expect(text).not.toContain('的摘要，剪後約');
    });
});

describe('SlidingWindowTab P2 feedback (F4/F7/F8)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('F4: 存檔成功跳 toast.success', async () => {
        setConfig({});
        mockState.saving = false;
        mockState.saveConfig = vi.fn().mockResolvedValue(true);
        render(<SlidingWindowTab />);
        // 先動滑桿 → dirty=true 解鎖存檔鈕
        fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: '80' } });
        fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));
        await waitFor(() => expect(toast.success).toHaveBeenCalled());
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('F7: 伺服器存檔失敗跳 toast.error（非僅 inline）', async () => {
        setConfig({});
        mockState.saving = false;
        mockState.saveConfig = vi.fn().mockResolvedValue(false);
        render(<SlidingWindowTab />);
        fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: '80' } });
        fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));
        await waitFor(() => expect(toast.error).toHaveBeenCalled());
    });

    it('F8: 降低 trigger 至低於 floor 時，state 即時收斂以維持不變式（不脫鉤）', () => {
        setConfig({ trigger_pct: 85, target_floor_pct: 60, summary_budget_pct: 10 });
        mockState.saveConfig = vi.fn();
        const { container } = render(<SlidingWindowTab />);
        // 把 trigger 拉到 55（低於原 floor 60；trigger 滑桿 min=50）
        fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: '55' } });
        const sliders = screen.getAllByRole('slider') as HTMLInputElement[];
        const trigger = Number(sliders[0].value);
        const floor = Number(sliders[1].value);
        const summary = Number(sliders[2].value);
        // 不變式維持：floor + summary < trigger，且 floor 已從 60 收斂下來
        expect(floor).toBeLessThan(trigger);
        expect(floor + summary).toBeLessThan(trigger);
        expect(floor).toBeLessThan(60);
        // 顯示值與 slider 一致（無 desync）
        expect(container.textContent || '').toContain(`${floor}%`);
    });

    it('A1: 啟用開關為可及 switch（role=switch + 可及名稱）', () => {
        setConfig({});
        render(<SlidingWindowTab />);
        expect(screen.getByRole('switch', { name: /啟用滑動視窗/ })).toBeTruthy();
    });

    it('A2: 三個滑桿皆有可及名稱（aria-label）', () => {
        setConfig({});
        render(<SlidingWindowTab />);
        expect(screen.getByRole('slider', { name: /觸發百分比/ })).toBeTruthy();
        expect(screen.getByRole('slider', { name: /地板百分比/ })).toBeTruthy();
        expect(screen.getByRole('slider', { name: /摘要百分比/ })).toBeTruthy();
    });

    it('F8: 多次連續調整（升/降交錯）後不變式恆成立', () => {
        setConfig({ trigger_pct: 90, target_floor_pct: 60, summary_budget_pct: 20 });
        mockState.saveConfig = vi.fn();
        render(<SlidingWindowTab />);
        const inv = () => {
            const s = screen.getAllByRole('slider') as HTMLInputElement[];
            return { trigger: Number(s[0].value), floor: Number(s[1].value), summary: Number(s[2].value) };
        };
        const seq = ['55', '99', '50', '70', '51'];
        for (const v of seq) {
            fireEvent.change(screen.getAllByRole('slider')[0], { target: { value: v } }); // 反覆動 trigger
            const { trigger, floor, summary } = inv();
            expect(floor + summary).toBeLessThan(trigger); // 不變式每步都成立
            expect(floor).toBeGreaterThanOrEqual(0);
            expect(summary).toBeGreaterThanOrEqual(0);
        }
    });
});

describe('SlidingWindowTab 自動想起（ADR-0385）', () => {
    const recallSwitch = () => screen.getByRole('switch', { name: '自動想起以前的對話' });
    const save = () => fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));

    beforeEach(() => {
        vi.clearAllMocks();
        mockState.saving = false;
        mockState.recall = { enabled: true, unavailable: false };
        mockState.saveConfig = vi.fn().mockResolvedValue(true);
    });

    it('滑動視窗沒開時也按得到；動過才送', async () => {
        setConfig({ enabled: false });
        render(<SlidingWindowTab />);
        expect(recallSwitch()).toBeChecked();
        expect(recallSwitch().closest('.pointer-events-none')).toBeNull();
        fireEvent.click(recallSwitch());
        expect(recallSwitch()).not.toBeChecked();
        save();
        await waitFor(() => expect(mockState.saveConfig).toHaveBeenCalledWith(
            expect.objectContaining({ recall_enabled: false }),
        ));
    });

    it('只改別的：不送這個開關', async () => {
        setConfig({});
        render(<SlidingWindowTab />);
        fireEvent.click(screen.getByRole('switch', { name: /啟用滑動視窗/ }));
        save();
        await waitFor(() => expect(mockState.saveConfig).toHaveBeenCalledTimes(1));
        expect(mockState.saveConfig.mock.calls[0][0]).not.toHaveProperty('recall_enabled');
    });

    it('讀不到設定時不知道是開還是關：停用', () => {
        setConfig({});
        mockState.recall = { unavailable: false };
        render(<SlidingWindowTab />);
        expect(recallSwitch()).toBeDisabled();
        expect(screen.queryByText(/現在不能用/)).not.toBeInTheDocument();
    });

    it('這台現在不能用：說明一行，開關照樣能按', () => {
        setConfig({});
        mockState.recall = { enabled: false, unavailable: true };
        render(<SlidingWindowTab />);
        expect(screen.getByText('現在不能用，原因在紀錄檔。下次有人說話時會再試。')).toBeInTheDocument();
        expect(recallSwitch()).toBeEnabled();
        expect(recallSwitch()).not.toBeChecked();
    });
});

describe('SlidingWindowTab 眼前的筆記（ADR-0402）', () => {
    const notesSwitch = () => screen.getByRole('switch', { name: '把靈魂記下的事放在它眼前' });
    const chars = () => screen.getByRole('spinbutton', { name: '兩份合計最多幾個字' }) as HTMLInputElement;
    const save = () => fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));
    const sent = async () => {
        await waitFor(() => expect(mockState.saveConfig).toHaveBeenCalledTimes(1));
        return mockState.saveConfig.mock.calls[0][0];
    };

    beforeEach(() => {
        vi.clearAllMocks();
        mockState.saving = false;
        mockState.notes = { enabled: false, chars: 4500 };
        mockState.saveConfig = vi.fn().mockResolvedValue(true);
    });

    it('滑動視窗沒開時也按得到；打開後才能改數字；只送動過的', async () => {
        setConfig({ enabled: false });
        render(<SlidingWindowTab />);
        expect(notesSwitch()).not.toBeChecked();
        expect(notesSwitch().closest('.pointer-events-none')).toBeNull();
        expect(chars()).toBeDisabled();
        expect(chars().value).toBe('4500');
        fireEvent.click(notesSwitch());
        expect(chars()).toBeEnabled();
        save();
        expect(await sent()).toHaveProperty('notes_in_view_enabled', true);
        expect(mockState.saveConfig.mock.calls[0][0]).not.toHaveProperty('notes_in_view_chars');
    });

    it.each([['1999', 2000], ['10001', 10000], ['', 4500], ['3000', 3000], ['2500.6', 2501]])(
        '數字打成「%s」，離開框之後是 %i', async (typed, kept) => {
            setConfig({});
            mockState.notes = { enabled: true, chars: 4500 };
            render(<SlidingWindowTab />);
            fireEvent.change(chars(), { target: { value: typed } });
            expect(chars().value).toBe(typed);
            fireEvent.blur(chars());
            expect(chars().value).toBe(String(kept));
            save();
            expect(await sent()).toHaveProperty('notes_in_view_chars', kept);
        },
    );

    it('只改別的、或只是點過那一格：都不送', async () => {
        setConfig({});
        mockState.notes = { enabled: true, chars: 3000 };
        render(<SlidingWindowTab />);
        fireEvent.blur(chars());
        expect(screen.getByRole('button', { name: /儲存設定/ })).toBeDisabled();
        fireEvent.click(screen.getByRole('switch', { name: /啟用滑動視窗/ }));
        save();
        expect(await sent()).not.toHaveProperty('notes_in_view_enabled');
        expect(mockState.saveConfig.mock.calls[0][0]).not.toHaveProperty('notes_in_view_chars');
    });

    it('讀不到設定時不知道是開還是關：兩個都停用', () => {
        setConfig({});
        mockState.notes = {};
        render(<SlidingWindowTab />);
        expect(notesSwitch()).toBeDisabled();
        expect(chars()).toBeDisabled();
    });
});

describe('SlidingWindowTab 摘要模型與前情摘要（ADR-0305）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        modelState.models = [HAIKU_45, HAIKU_55];
        modelState.loadFailed = false;
        mockState.saving = false;
    });

    it('換摘要模型之後存檔，送出新的模型', async () => {
        setConfig({ summary_model: 'claude-haiku-4-5' });
        mockState.saveConfig = vi.fn().mockResolvedValue(true);
        const { container } = render(<SlidingWindowTab />);
        const select = container.querySelector('select') as HTMLSelectElement;
        expect(select.value).toBe('claude-haiku-4-5');
        fireEvent.change(select, { target: { value: 'claude-haiku-5-5' } });
        fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));
        await waitFor(() => expect(mockState.saveConfig).toHaveBeenCalledWith(
            expect.objectContaining({ summary_model: 'claude-haiku-5-5' }),
        ));
    });

    it('前情摘要開關：關掉後存檔送 false；滑動視窗沒開時也能改', async () => {
        setConfig({ enabled: false, prelude_summary_enabled: true });
        mockState.saveConfig = vi.fn().mockResolvedValue(true);
        render(<SlidingWindowTab />);
        const toggle = screen.getByRole('switch', { name: /前情摘要/ });
        expect(toggle.getAttribute('aria-checked')).toBe('true');
        expect(toggle.closest('.pointer-events-none')).toBeNull();
        fireEvent.click(toggle);
        fireEvent.click(screen.getByRole('button', { name: /儲存設定/ }));
        await waitFor(() => expect(mockState.saveConfig).toHaveBeenCalledWith(
            expect.objectContaining({ prelude_summary_enabled: false }),
        ));
    });

    it('目前的模型不在有金鑰的清單裡時，照樣列出並提醒（本機模型不用金鑰可以忽略）', () => {
        setConfig({ summary_model: 'claude-opus-4' });
        const { container } = render(<SlidingWindowTab />);
        const values = Array.from(container.querySelectorAll('option')).map(o => o.getAttribute('value'));
        expect(values).toEqual(expect.arrayContaining(['claude-opus-4', 'claude-haiku-5-5']));
        const text = container.textContent || '';
        expect(text).toContain('claude-opus-4 不在已設定金鑰的模型清單裡');
        expect(text).toContain('本機模型');
    });

    it('模型清單讀不到時顯示提示，目前的模型照樣留著', () => {
        modelState.models = null;
        modelState.loadFailed = true;
        setConfig({ summary_model: 'claude-haiku-5-5' });
        const { container } = render(<SlidingWindowTab />);
        expect(screen.getByRole('alert').textContent).toContain('讀不到模型清單');
        expect((container.querySelector('select') as HTMLSelectElement).value).toBe('claude-haiku-5-5');
        expect(container.textContent || '').not.toContain('不在已設定金鑰的模型清單裡');
    });
});

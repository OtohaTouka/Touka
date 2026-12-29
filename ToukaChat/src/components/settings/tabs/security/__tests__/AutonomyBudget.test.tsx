import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { AutonomyBudget } from '../AutonomyBudget';
import type { AutonomyConfig } from '@/lib/types';

// i18n：回傳 key 以便穩定斷言（ADR-0094 成本上限卡）
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

// Radix Slider 在 jsdom 需要 ResizeObserver；替換為原生 range（比照 SecurityTab.test）。
vi.mock('@/components/ui/slider', async () => {
  const { createElement } = await import('react');
  const Slider = ({ onValueChange, value, min = 0, max = 100, step = 1 }: {
    onValueChange?: (v: number[]) => void;
    value?: number[];
    min?: number;
    max?: number;
    step?: number;
  }) =>
    createElement('input', {
      type: 'range',
      min,
      max,
      step,
      value: value?.[0] ?? 0,
      onChange: (e: React.ChangeEvent<HTMLInputElement>) => onValueChange?.([Number(e.target.value)]),
    });
  return { Slider };
});

function makeConfig(cap?: { enabled: boolean; max_total_cost_usd: number | null }): AutonomyConfig {
  return {
    // ADR-0146：工具輪保險絲（0＝不限）；nudge 舊鍵已隨機制移除
    react_loop: { max_tool_rounds: 0 },
    self_repair: { enabled: true, max_attempts: 3, repair_prompt: '' },
    ...(cap ? { cap } : {}),
  } as unknown as AutonomyConfig;
}

describe('AutonomyBudget cost cap (ADR-0094)', () => {
  it('cap 關閉時不顯示 USD 輸入；切換開關會以 enabled=true 回呼', () => {
    const setAutonomyConfig = vi.fn();
    render(
      <AutonomyBudget
        autonomyConfig={makeConfig({ enabled: false, max_total_cost_usd: null })}
        setAutonomyConfig={setAutonomyConfig}
        isSavingAutonomy={false}
        saveAutonomy={vi.fn().mockResolvedValue(true)}
      />,
    );
    // 關閉時無 USD 上限輸入
    expect(screen.queryByText('settings.autonomy_budget.cost_cap_limit_label')).toBeNull();

    fireEvent.click(screen.getByRole('switch', { name: 'settings.autonomy_budget.cost_cap_enable_label' }));
    expect(setAutonomyConfig).toHaveBeenCalledWith(
      expect.objectContaining({ cap: { enabled: true, max_total_cost_usd: null } }),
    );
  });

  it('cap 啟用時顯示 USD 輸入；修改數值會回呼新的 max_total_cost_usd', () => {
    const setAutonomyConfig = vi.fn();
    render(
      <AutonomyBudget
        autonomyConfig={makeConfig({ enabled: true, max_total_cost_usd: 5 })}
        setAutonomyConfig={setAutonomyConfig}
        isSavingAutonomy={false}
        saveAutonomy={vi.fn().mockResolvedValue(true)}
      />,
    );
    const input = screen.getAllByRole('spinbutton')[0] as HTMLInputElement;
    expect(input.value).toBe('5');

    fireEvent.change(input, { target: { value: '12.5' } });
    expect(setAutonomyConfig).toHaveBeenCalledWith(
      expect.objectContaining({ cap: { enabled: true, max_total_cost_usd: 12.5 } }),
    );
  });
});

describe('AutonomyBudget save (ADR-0371)', () => {
  it('never sends the relaxation switches: an old tab would turn them back on', () => {
    const save = vi.fn().mockResolvedValue(true);
    const current = makeConfig();
    render(
      <AutonomyBudget
        autonomyConfig={{
          ...current,
          relaxations: { card_waits_for_owner: true, readonly_commands: true, dynamic_shell_review: true, yolo_chains: true, new_project_folder: true },
        }}
        setAutonomyConfig={vi.fn()}
        isSavingAutonomy={false}
        saveAutonomy={save}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'settings.autonomy_budget.save_button' }));
    expect(save).toHaveBeenCalledWith(current);
  });
});

describe('AutonomyBudget 工具輪保險絲（ADR-0146）', () => {
  it('max_tool_rounds=0 顯示「不限」；拉動滑桿只寫 nested 新鍵', () => {
    const setAutonomyConfig = vi.fn();
    render(
      <AutonomyBudget
        autonomyConfig={makeConfig()}
        setAutonomyConfig={setAutonomyConfig}
        isSavingAutonomy={false}
        saveAutonomy={vi.fn().mockResolvedValue(true)}
      />,
    );
    expect(screen.getByText('settings.autonomy_budget.unlimited')).toBeDefined();

    const sliders = screen.getAllByRole('slider');
    fireEvent.change(sliders[0], { target: { value: '100' } });
    expect(setAutonomyConfig).toHaveBeenCalled();
    const callArg = setAutonomyConfig.mock.calls[0][0];
    expect(callArg.react_loop).toEqual({ max_tool_rounds: 100 });
    expect('max_react_slots' in callArg).toBe(false);
  });
});

describe('AutonomyBudget 一輪的花費上限（ADR-0372）', () => {
  function renderCap(turnCap?: AutonomyConfig['turn_cap']) {
    const setAutonomyConfig = vi.fn();
    render(
      <AutonomyBudget
        autonomyConfig={{ ...makeConfig(), ...(turnCap && { turn_cap: turnCap }) }}
        setAutonomyConfig={setAutonomyConfig}
        isSavingAutonomy={false}
        saveAutonomy={vi.fn().mockResolvedValue(true)}
      />,
    );
    return setAutonomyConfig;
  }
  const amount = () => screen.getByLabelText('settings.autonomy_budget.turn_cap_limit_label') as HTMLInputElement;
  const toggle = () => screen.getByRole('switch', { name: 'settings.autonomy_budget.turn_cap_enable_label' });

  it('沒有這段設定時顯示預設：開著、5 美元', () => {
    renderCap();
    expect(toggle()).toBeChecked();
    expect(amount().value).toBe('5');
  });

  it('改金額、關掉各只動自己那個欄位', () => {
    const set = renderCap({ enabled: true, max_cost_usd: 5 });
    fireEvent.change(amount(), { target: { value: '12.5' } });
    expect(set).toHaveBeenLastCalledWith(expect.objectContaining({ turn_cap: { enabled: true, max_cost_usd: 12.5 } }));
    fireEvent.click(toggle());
    expect(set).toHaveBeenLastCalledWith(expect.objectContaining({ turn_cap: { enabled: false, max_cost_usd: 5 } }));
  });

  it.each(['', '0', '-1', '1000.5'])('不合法的金額「%s」不寫進設定，離開輸入框就回到原本的值', raw => {
    const set = renderCap({ enabled: true, max_cost_usd: 3 });
    fireEvent.change(amount(), { target: { value: raw } });
    expect(set).not.toHaveBeenCalled();
    expect(amount().value).toBe(raw);
    fireEvent.blur(amount());
    expect(amount().value).toBe('3');
  });

  it('關掉時不顯示金額', () => {
    renderCap({ enabled: false, max_cost_usd: 5 });
    expect(screen.queryByLabelText('settings.autonomy_budget.turn_cap_limit_label')).toBeNull();
  });
});

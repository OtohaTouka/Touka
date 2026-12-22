/**
 * 放寬類的開關（第二批 C 段；C4 卡片等到這一輪結束，ADR-0370）。
 *
 * 顯示後端給的實際生效值；切換只改那一欄，其他設定原樣；經 saveAutonomy 一起儲存。用真的 zh-TW 翻譯。
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { useState } from 'react';
import { RelaxationSwitches } from '../RelaxationSwitches';
import type { AutonomyConfig } from '@/lib/types';
import zhTW from '@/locales/zh-TW/translation.json';

const BASE = {
  quota: { daily_max: 7 },
  relaxations: { card_waits_for_owner: true },
} as unknown as AutonomyConfig;

function Harness({ initial, save }: { initial: AutonomyConfig | null; save: (a: AutonomyConfig) => Promise<boolean> }) {
  const [config, setConfig] = useState<AutonomyConfig | null>(initial);
  return <RelaxationSwitches autonomyConfig={config} setAutonomyConfig={setConfig} isSavingAutonomy={false} saveAutonomy={save} />;
}

describe('RelaxationSwitches', () => {
  it('shows the value in effect and saves only that field changed', () => {
    const save = vi.fn().mockResolvedValue(true);
    render(<Harness initial={BASE} save={save} />);
    const toggle = screen.getByRole('switch', { name: zhTW.settings.relaxations.card_waits_for_owner });
    expect(toggle.getAttribute('data-state')).toBe('checked');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('data-state')).toBe('unchecked');
    fireEvent.click(screen.getByRole('button', { name: zhTW.settings.relaxations.save_button }));
    expect(save).toHaveBeenCalledWith({ quota: { daily_max: 7 }, relaxations: { card_waits_for_owner: false } });
  });

  it('a config without the section cannot be edited; no config draws nothing', () => {
    const save = vi.fn();
    const { container, unmount } = render(<Harness initial={null} save={save} />);
    expect(container.innerHTML).toBe('');
    unmount();
    render(<Harness initial={{ quota: { daily_max: 7 } } as unknown as AutonomyConfig} save={save} />);
    expect(screen.getByRole('switch').hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: zhTW.settings.relaxations.save_button }).hasAttribute('disabled')).toBe(true);
  });
});

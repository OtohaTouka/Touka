/**
 * 放寬類的開關（第二批 C 段，ADR-0370）：每一列都跑同樣的檢查。
 *
 * 顯示後端給的實際生效值；切換只改那一欄，其他設定原樣；經 saveAutonomy 一起儲存。用真的 zh-TW 翻譯。
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { useState } from 'react';
import { RelaxationSwitches } from '../RelaxationSwitches';
import { visibleSettingsTabs } from '@/components/settings/config';
import type { AutonomyConfig } from '@/lib/types';
import en from '@/locales/en/translation.json';
import zhTW from '@/locales/zh-TW/translation.json';

const KEYS = ['card_waits_for_owner', 'readonly_commands', 'dynamic_shell_review', 'yolo_chains', 'new_project_folder'] as const;
const ALL_ON = Object.fromEntries(KEYS.map(key => [key, true]));
const BASE = { quota: { daily_max: 7 }, relaxations: ALL_ON } as unknown as AutonomyConfig;

function Harness({ initial, save }: { initial: AutonomyConfig | null; save: (a: AutonomyConfig) => Promise<boolean> }) {
  const [config, setConfig] = useState<AutonomyConfig | null>(initial);
  return <RelaxationSwitches autonomyConfig={config} setAutonomyConfig={setConfig} isSavingAutonomy={false} saveAutonomy={save} />;
}

describe('RelaxationSwitches', () => {
  it.each(KEYS)('%s: shows the value in effect and saves only that field changed', (key) => {
    const save = vi.fn().mockResolvedValue(true);
    render(<Harness initial={BASE} save={save} />);
    expect(screen.getAllByRole('switch')).toHaveLength(KEYS.length);
    const toggle = screen.getByRole('switch', { name: zhTW.settings.relaxations[key] });
    expect(screen.getByText(zhTW.settings.relaxations[`${key}_help`])).toBeTruthy();
    expect(toggle.getAttribute('data-state')).toBe('checked');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('data-state')).toBe('unchecked');
    fireEvent.click(screen.getByRole('button', { name: zhTW.settings.relaxations.save_button }));
    expect(save).toHaveBeenCalledWith({ quota: { daily_max: 7 }, relaxations: { ...ALL_ON, [key]: false } });
  });

  it('says in both languages what turning each one off does', () => {
    for (const key of KEYS) {
      expect(zhTW.settings.relaxations[`${key}_help`]).toMatch(/^關掉後/);
      expect(en.settings.relaxations[`${key}_help`]).toMatch(/^Turned off/);
    }
  });

  it('the read-only switch and the YOLO switch point to each other by name', () => {
    for (const { settings: { relaxations } } of [zhTW, en]) {
      expect(relaxations.readonly_commands_help).toContain(relaxations.yolo_chains);
      expect(relaxations.yolo_chains_help).toContain(relaxations.readonly_commands);
    }
  });

  it('the read-only switch says it covers the files of a skill that is on (ADR-0394)', () => {
    expect(zhTW.settings.relaxations.readonly_commands_help).toContain('讀開著的技能附的檔');
    expect(en.settings.relaxations.readonly_commands_help).toContain('the files of a skill that is on');
  });

  it('the reviewer rules screen says read-only commands skip the rules, and names the switch', () => {
    for (const locale of [zhTW, en]) {
      const text = locale.projects.reviewer_rules.explain;
      expect(text).toContain('ls');
      expect(text).toContain(locale.settings.relaxations.title);
      expect(text).toContain(locale.settings.relaxations.readonly_commands);
    }
  });

  it('only an admin gets the tab these switches are on', () => {
    expect(visibleSettingsTabs(false).map(tab => tab.id)).not.toContain('security');
    expect(visibleSettingsTabs(true).map(tab => tab.id)).toContain('security');
  });

  it('a config without the section cannot be edited; no config draws nothing', () => {
    const save = vi.fn();
    const { container, unmount } = render(<Harness initial={null} save={save} />);
    expect(container.innerHTML).toBe('');
    unmount();
    render(<Harness initial={{ quota: { daily_max: 7 } } as unknown as AutonomyConfig} save={save} />);
    for (const toggle of screen.getAllByRole('switch')) expect(toggle.hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: zhTW.settings.relaxations.save_button }).hasAttribute('disabled')).toBe(true);
  });
});

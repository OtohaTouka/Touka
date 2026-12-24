/** 「離開許可」設定（ADR-0374）：開關、哪些帳號能用、一張最多多少。用真的 zh-TW 翻譯。 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

const settings = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('@/hooks/settings/useAwayPermitSettings', () => ({ useAwayPermitSettings: () => settings.current }));

import type { User } from '@/lib/types';
import zhTW from '@/locales/zh-TW/translation.json';
import { AwayPermitSettings } from '../AwayPermitSettings';

const text = zhTW.settings.away_permit;
const USERS = [
  { id: 'boss', role: 'admin', display_name: '管理的人', email: 'boss@x' },
  { id: 'u1', role: 'normal', display_name: '小明', email: 'ming@x' },
  { id: 'u2', role: 'normal', display_name: null, email: 'noname@x' },
] as User[];
const actions = { setEnabled: vi.fn(), setAccount: vi.fn(), save: vi.fn() };

function show(over: Record<string, unknown> = {}) {
  settings.current = {
    config: { enabled: true, accounts: { u1: { max_total_usd: 5 } } }, users: USERS, loading: false,
    draft: { accounts: {} }, saving: false, hasReviewer: true, ...actions, ...over,
  };
  return render(<AwayPermitSettings othersSaving={false} />);
}
const box = (name: string) => screen.getByRole('checkbox', { name });
const amount = (name: string) => screen.queryByLabelText(text.limit_label.replace('{{name}}', name)) as HTMLInputElement | null;

beforeEach(() => { vi.clearAllMocks(); });

describe('AwayPermitSettings', () => {
  it('目前的開關、勾了誰、各自最多多少；沒有名字的寫信箱', () => {
    show();
    expect(screen.getByRole('switch', { name: text.enabled }).getAttribute('data-state')).toBe('checked');
    expect(box('小明').getAttribute('data-state')).toBe('checked');
    expect(amount('小明')!.value).toBe('5');
    expect(box('noname@x').getAttribute('data-state')).toBe('unchecked');
    expect(amount('noname@x')).toBeNull();
  });

  it('管理員一律能用：打勾、不能取消、沒有金額欄', () => {
    show();
    expect(box('管理的人')).toHaveProperty('disabled', true);
    expect(box('管理的人').getAttribute('data-state')).toBe('checked');
    expect(screen.getByText(text.admin_note)).toBeTruthy();
    expect(amount('管理的人')).toBeNull();
  });

  it('勾選預設 20、取消是拿掉；改過的蓋過讀到的', () => {
    show();
    fireEvent.click(box('noname@x'));
    expect(actions.setAccount).toHaveBeenLastCalledWith('u2', 20);
    fireEvent.click(box('小明'));
    expect(actions.setAccount).toHaveBeenLastCalledWith('u1', null);
    fireEvent.click(screen.getByRole('switch', { name: text.enabled }));
    expect(actions.setEnabled).toHaveBeenCalledWith(false);
  });

  it('還沒儲存的改動看得到', () => {
    show({ draft: { enabled: false, accounts: { u1: null, u2: 20 } } });
    expect(screen.getByRole('switch', { name: text.enabled }).getAttribute('data-state')).toBe('unchecked');
    expect(box('小明').getAttribute('data-state')).toBe('unchecked');
    expect(amount('noname@x')!.value).toBe('20');
  });

  it('金額打到一半時，畫面上照打的（空的就是空的，不會自己變成 0）', () => {
    show();
    const field = amount('小明')!;
    for (const typed of ['7.5', '', '0', '0.5']) {
      fireEvent.change(field, { target: { value: typed } });
      expect(actions.setAccount).toHaveBeenLastCalledWith('u1', Number(typed));
      expect(field.value).toBe(typed);
    }
  });

  it.each([
    ['超過 1,000', ['5', '50', '500', '5000'], 5000],
    ['用倒退鍵清空', ['5', ''], 0],
    ['改成 0', ['0'], 0],
    ['負的', ['-5'], -5],
  ])('金額%s：不會悄悄存成打到一半的數字；離開欄位後也說要填多少、不能存', (_name, typed, last) => {
    const { unmount } = show({ config: { enabled: true, accounts: { u1: { max_total_usd: 50 } } } });
    expect(screen.queryByRole('alert')).toBeNull();
    for (const value of typed) fireEvent.change(amount('小明')!, { target: { value } });
    expect(actions.setAccount).toHaveBeenLastCalledWith('u1', last);
    unmount();
    show({ draft: { accounts: { u1: last } } }); // 離開欄位之後
    expect(amount('小明')!.value).toBe(String(last));
    expect(screen.getByRole('alert').textContent).toBe(text.bad_amount);
    expect(text.bad_amount).toContain('US$1,000');
    expect(screen.getByRole('button', { name: text.save_button })).toHaveProperty('disabled', true);
  });

  it('剛好 1,000 或很小的金額可以存；填錯的那個帳號取消勾選後也可以存', () => {
    for (const most of [1000, 0.01, null]) {
      const { unmount } = show({ draft: { accounts: { u1: most } } });
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.getByRole('button', { name: text.save_button })).toHaveProperty('disabled', false);
      unmount();
    }
    expect(text.accounts_help).toContain('US$1,000');
  });

  it('沒有改動也能按儲存（上次沒查完時再按一次）；儲存中不能再按', () => {
    const { unmount } = show();
    fireEvent.click(screen.getByRole('button', { name: text.save_button }));
    expect(actions.save).toHaveBeenCalledTimes(1);
    unmount();
    show({ saving: true });
    expect(screen.getByRole('button')).toHaveProperty('disabled', true);
  });

  it('讀取中不畫名單、不說讀不到、不能存', () => {
    const { unmount } = show({ config: null, users: null, loading: true });
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(text.load_failed)).toBeNull();
    expect(screen.getByRole('button', { name: text.save_button })).toHaveProperty('disabled', true);
    unmount();
    show({ users: null, loading: true }); // 設定先回來，帳號還在讀
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(text.users_failed)).toBeNull();
  });

  it('讀不到帳號：說明只能改開關；讀不到設定：說讀不到、沒有開關', () => {
    const { unmount } = show({ users: null });
    expect(screen.getByText(text.users_failed)).toBeTruthy();
    expect(screen.getByRole('switch', { name: text.enabled })).toBeTruthy();
    unmount();
    show({ config: null });
    expect(screen.getByText(text.load_failed)).toBeTruthy();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('沒選審查員的模型才警告', () => {
    const { unmount } = show({ hasReviewer: false });
    expect(screen.getByText(text.no_reviewer)).toBeTruthy();
    unmount();
    show();
    expect(screen.queryByText(text.no_reviewer)).toBeNull();
  });
});

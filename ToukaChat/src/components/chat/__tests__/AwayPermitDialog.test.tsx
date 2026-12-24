/**
 * 開離開許可的表單（ADR-0374）：目標一開始是空的、說清楚誰看得到這段話與什麼不經過審查員、
 * 不合範圍不能按、每一種原因兩種語言都有字、已經有一張時說「你還沒離開」。
 */
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { EMPTY_FORM, readForm, type AwayPermitForm } from '@/lib/chat/awayPermitForm';
import type { AwayPermitStatus, AwayPermitView } from '@/lib/types';
import { AwayPermitDialog } from '../AwayPermitDialog';

const FILLED: AwayPermitForm = { goal: '可以跑測試', max_total_usd: '2.5', hours: '12', max_rounds: '200' };
const EXISTING: AwayPermitView = {
  goal: '<b>別的</b>', max_total_usd: 7, max_rounds: 200, spent_usd: 0, opened_at: 1, expires_at: 2,
  ended_at: null, ended_reason: null, expires_in_seconds: 1,
};
const BLOCKED: NonNullable<AwayPermitStatus['blocked_reason']>[] = [
  'not_allowed', 'needs_project', 'needs_auto_mode', 'already_open', 'turn_started_manual', 'turn_not_supported',
  'reviewer_stopped', 'no_active_turn',
];
const ENDED: NonNullable<AwayPermitView['ended_reason']>[] = [
  'closed', 'stopped', 'expired', 'spent', 'manual_mode', 'conversation_changed', 'project_changed',
  'account_changed', 'not_allowed', 'other',
];
const onSubmit = vi.fn();
const onClose = vi.fn();

type Over = Partial<React.ComponentProps<typeof AwayPermitDialog>>;
function Host({ form: first = EMPTY_FORM, ...over }: Over) {
  const [form, setForm] = useState(first);
  return (
    <AwayPermitDialog
      open form={form} onChange={setForm} onClose={onClose} onSubmit={onSubmit} returnFocus={() => {}}
      blocked={null} existing={null} maximumUsd={5} notice={null} busy={false} {...over}
    />
  );
}
const start = () => screen.getByRole<HTMLButtonElement>('button', { name: i18n.t('chat.away.start') });
const field = (name: string) => screen.getByLabelText<HTMLInputElement>(i18n.t(`chat.away.${name}_label`));

describe('AwayPermitDialog', () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(async () => { await i18n.changeLanguage('zh-TW'); });

  it('目標與金額一開始是空的，不能按；填好就送出打的內容', () => {
    render(<Host />);
    expect(field('goal').value).toBe('');
    expect(field('budget').value).toBe('');
    expect([field('hours').value, field('rounds').value]).toEqual(['12', '200']);
    expect(start().disabled).toBe(true);
    fireEvent.change(field('goal'), { target: { value: '可以跑測試' } });
    expect(start().disabled).toBe(true);
    fireEvent.change(field('budget'), { target: { value: '2.5' } });
    fireEvent.click(start());
    expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ goal: '可以跑測試', max_total_usd: 2.5, hours: 12, max_rounds: 200 });
  });

  it('說清楚：這段話它自己看不到、改檔案不經過審查員、每一輪都有效、沒有審查員就都被拒絕', () => {
    render(<Host />);
    const dialog = screen.getByRole('dialog');
    for (const words of ['它自己看不到', '改檔案不經過審查員', '每一輪都有效', '每條指令都會被拒絕', '會花 API 費用',
      '不算在總額裡', '你插的話只有那一輪算數', '每次離開都重新算']) {
      expect(dialog.textContent).toContain(words);
    }
    for (const part of ['intro', 'can', 'never', 'needs', 'caution', 'cost', 'ends']) {
      expect(screen.getByText(i18n.t(`chat.away.${part}`))).toBeTruthy();
    }
    expect(field('budget').getAttribute('aria-describedby')).toBeTruthy();
    expect(document.getElementById(field('budget').getAttribute('aria-describedby')!)?.textContent).toContain('$5.00');
  });

  it.each([
    [{ max_total_usd: '' }], [{ max_total_usd: '0' }], [{ max_total_usd: '-1' }], [{ max_total_usd: '5.01' }],
    [{ hours: '1.5' }], [{ hours: '0' }], [{ hours: '169' }], [{ hours: '' }],
    [{ max_rounds: '0' }], [{ max_rounds: '1001' }], [{ max_rounds: '2.5' }], [{ goal: '  \n ' }],
  ])('不合範圍不能按：%o', (wrong) => {
    expect(readForm({ ...FILLED, ...wrong }, 5)).toBeNull();
    render(<Host form={{ ...FILLED, ...wrong }} />);
    expect(start().disabled).toBe(true);
  });

  it('剛好在界線上可以', () => {
    expect(readForm({ goal: 'x', max_total_usd: '5', hours: '168', max_rounds: '1000' }, 5)).toEqual({
      goal: 'x', max_total_usd: 5, hours: 168, max_rounds: 1000,
    });
    expect(readForm({ ...FILLED, hours: '1', max_rounds: '1' }, 5)).not.toBeNull();
  });

  it('現在不能開：上面寫原因、不能按，打的字還在', () => {
    render(<Host form={FILLED} blocked="needs_project" />);
    expect(screen.getByText(i18n.t('chat.away.blocked.needs_project'))).toBeTruthy();
    expect(start().disabled).toBe(true);
    expect(field('goal').value).toBe('可以跑測試');
  });

  it('已經有一張：寫出那一張的內容（照字面）與「你還沒離開」，不能按', () => {
    render(<Host form={FILLED} blocked="already_open" existing={EXISTING} />);
    const text = screen.getByText(/你也還沒離開/).textContent;
    expect(text).toContain('$7.00');
    expect(text).toContain('<b>別的</b>');
    expect(start().disabled).toBe(true);
    expect(field('goal').value).toBe('可以跑測試');
  });

  it('沒開成功的說明會被念出來，字還在；開啟中不能再按', () => {
    const view = render(<Host form={FILLED} notice="沒有開成功" />);
    expect(screen.getByRole('alert').textContent).toBe('沒有開成功');
    expect(field('goal').value).toBe('可以跑測試');
    view.unmount();
    render(<Host form={FILLED} busy />);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: i18n.t('chat.away.starting') }).disabled).toBe(true);
  });

  it('取消與 Esc 都只是關掉', () => {
    render(<Host form={FILLED} />);
    fireEvent.click(screen.getByRole('button', { name: i18n.t('chat.away.cancel') }));
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it.each(['zh-TW', 'en'])('不能開的 8 種原因、結束的 10 種原因都有字（%s）', async (language) => {
    await i18n.changeLanguage(language);
    for (const key of [...BLOCKED.map(code => `blocked.${code}`), ...ENDED.map(code => `ended.${code}`)]) {
      expect(i18n.exists(`chat.away.${key}`), key).toBe(true);
    }
  });
});

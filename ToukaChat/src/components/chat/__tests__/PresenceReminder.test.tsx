/**
 * 「在場」提醒（ADR-0366）：剩 5 分鐘以下才顯示；「我還在」經 fetchTouka 送出，回應的倒數讓提醒收起；
 * 別的分頁按卡送來的事件也讓這裡的倒數重設；到點後改說已改用沒人在場的規則。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import { PresenceReminder } from '../PresenceReminder';

const { fetchTouka, toastError, scope, clock } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), toastError: vi.fn(), scope: { proxyOrigin: 'http://proxy' },
  clock: { now: 1_800_000_000_000 },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));
vi.mock('@/lib/time_utils', () => ({ getSystemEpoch: () => clock.now }));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

const stillHere = () => screen.queryByRole('button', { name: i18n.t('chat.presence.still_here') });

describe('PresenceReminder', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clock.now = 1_800_000_000_000;
    usePresenceTurns.setState({ turns: {} });
  });
  afterEach(() => vi.useRealTimers());

  it('沒有倒數、或剩 5 分鐘以上：什麼都不畫', () => {
    const view = render(<PresenceReminder sessionId="s1" />);
    expect(view.container.innerHTML).toBe('');
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 301, touch: 0 }));
    expect(view.container.innerHTML).toBe('');
  });

  it('剩 5 分鐘：預告與「我還在」；按了送出這一輪，回應的倒數讓它收起', async () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 300, touch: 2 }));
    render(<PresenceReminder sessionId="s1" />);
    expect(screen.getByText(i18n.t('chat.presence.warning', { minutes: 5 }))).toBeTruthy();
    fetchTouka.mockResolvedValue({ ok: true, status: 200, json: async () => ({ lapse_in_seconds: 3600, touch: 3 }) });
    fireEvent.click(stillHere()!);
    await waitFor(() => expect(stillHere()).toBeNull());
    expect(fetchTouka).toHaveBeenCalledWith(
      'http://proxy', '/v1/ui/sessions/s1/presence?stream_id=st-1',
      expect.objectContaining({ method: 'POST', requestScope: scope }),
    );
    expect(usePresenceTurns.getState().turns.s1).toMatchObject({ touch: 3, streamId: 'st-1' });
  });

  it('送不出去：說一聲，提醒還在', async () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 10, touch: 0 }));
    render(<PresenceReminder sessionId="s1" />);
    fetchTouka.mockResolvedValue({ ok: false, status: 404 });
    fireEvent.click(stillHere()!);
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(i18n.t('chat.presence.failed')));
    expect(stillHere()).toBeTruthy();
  });

  it('別的分頁按了卡（事件帶較新的 touch）：這裡的倒數重設、提醒收起', () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 120, touch: 1 }));
    render(<PresenceReminder sessionId="s1" />);
    expect(stillHere()).toBeTruthy();
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 2 }));
    expect(stillHere()).toBeNull();
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it('到點之後：改說已改用沒人在場的規則，「我還在」照樣在', () => {
    vi.useFakeTimers();
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 1, touch: 0 }));
    render(<PresenceReminder sessionId="s1" />);
    expect(screen.getByText(i18n.t('chat.presence.warning', { minutes: 1 }))).toBeTruthy();
    clock.now += 2000;
    act(() => { vi.advanceTimersByTime(1000); });
    expect(screen.getByText(i18n.t('chat.presence.lapsed'))).toBeTruthy();
    expect(stillHere()).toBeTruthy();
  });
});

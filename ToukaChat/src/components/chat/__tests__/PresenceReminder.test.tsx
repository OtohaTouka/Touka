/**
 * 「在場」提醒（ADR-0366）：剩 5 分鐘以下才顯示；「我還在」經 fetchTouka 送出，回應的倒數讓提醒收起；
 * 別的分頁按卡送來的事件也讓這裡的倒數重設；到點後改說已改用沒人在場的規則。
 * 「我先離開」（C4）：剩很多時間時只有這一顆小按鈕；快到點時和「我還在」並列；按了回 0 秒就降級。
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
const leaveNow = () => screen.queryByRole('button', { name: i18n.t('chat.presence.leave') });

describe('PresenceReminder', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clock.now = 1_800_000_000_000;
    usePresenceTurns.setState({ turns: {} });
  });
  afterEach(() => vi.useRealTimers());

  it('沒有倒數：什麼都不畫；剩 5 分鐘以上：只有「我先離開」，沒有提醒', () => {
    const view = render(<PresenceReminder sessionId="s1" />);
    expect(view.container.innerHTML).toBe('');
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 301, touch: 0 }));
    expect(leaveNow()).toBeTruthy();
    expect(stillHere()).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('按「我先離開」：送出這一輪，回 0 秒就改說已降級，只留「我還在」', async () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3000, touch: 1 }));
    render(<PresenceReminder sessionId="s1" />);
    fetchTouka.mockResolvedValue({ ok: true, status: 200, json: async () => ({ lapse_in_seconds: 0, touch: 2 }) });
    fireEvent.click(leaveNow()!);
    await waitFor(() => expect(screen.getByText(i18n.t('chat.presence.lapsed'))).toBeTruthy());
    expect(fetchTouka).toHaveBeenCalledWith(
      'http://proxy', '/v1/ui/sessions/s1/presence/leave?stream_id=st-1',
      expect.objectContaining({ method: 'POST', requestScope: scope }),
    );
    expect(stillHere()).toBeTruthy();
    expect(leaveNow()).toBeNull();
  });

  it('剩 5 分鐘：「我還在」和「我先離開」並列', () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 300, touch: 0 }));
    render(<PresenceReminder sessionId="s1" />);
    expect(stillHere()).toBeTruthy();
    expect(leaveNow()).toBeTruthy();
  });

  it('剩 5 分鐘：預告與「我還在」；按了送出這一輪，回應的倒數讓它收起', async () => {
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 300, touch: 2 }));
    render(<PresenceReminder sessionId="s1" />);
    expect(screen.getByText(i18n.t('chat.presence.warning', { minutes: 5 }))).toBeTruthy();
    fetchTouka.mockResolvedValue({ ok: true, status: 200, json: async () => ({ lapse_in_seconds: 3600, touch: 3 }) });
    fireEvent.click(stillHere()!);
    await waitFor(() => expect(stillHere()).toBeNull());
    expect(leaveNow()).toBeTruthy();  // 收起之後只剩「我先離開」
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

  it('預告在 Manual、Auto、YOLO 都對：不再開始新的指令，刪檔、派子代理、要核准的不做，已經在跑的繼續', () => {
    const warning = (lng: string) => i18n.t('chat.presence.warning', { lng, minutes: 3 });
    expect(warning('zh-TW')).toBe(
      '再 3 分鐘沒操作，就當你離開了：之後不再開始新的指令，刪檔、派子代理和要你核准的動作也直接不做；已經在跑的指令會繼續。',
    );
    expect(warning('en')).toMatch(/won't start new commands, delete files, start subagents or do anything that needs your approval\. Commands already running carry on/);
  });

  describe('有離開許可時（ADR-0374）', () => {
    const open = <button type="button">離開時繼續工作…</button>;
    const draw = (lapseInSeconds: number, props: object = {}) => {
      act(() => applyPresenceTouch('s1', `st-${lapseInSeconds}`, { lapseInSeconds, touch: 0 }));
      return render(<PresenceReminder sessionId="s1" {...props} />);
    };

    it.each([
      [3600, 'attended_permit', null], [300, 'warning_permit', 'warning'], [0, 'lapsed_permit', 'lapsed'],
    ])('用得到：剩 %i 秒時改說照離開許可做', (seconds, now, usual) => {
      draw(seconds, { permit: 'permit' });
      expect(screen.getByText(i18n.t(`chat.presence.${now}`, { minutes: 5 }))).toBeTruthy();
      if (usual) expect(screen.queryByText(i18n.t(`chat.presence.${usual}`, { minutes: 5 }))).toBeNull();
      expect(stillHere() === null).toBe(seconds > 300);
    });

    it.each(['zh-TW', 'en'])('現在讀不到許可（%s）：兩種可能都說；還有很多時間時不說照許可做', (lng) => {
      const say = (key: string) => i18n.t(`chat.presence.${key}`, { lng, minutes: 5 });
      for (const key of ['warning_unsure', 'lapsed_unsure']) {
        expect(say(key)).toMatch(lng === 'en' ? /can't be read.*under the permit.*new commands/ : /讀不到離開許可.*照許可.*不再開始新的指令/);
      }
      draw(3600, { permit: 'unsure' });
      expect(screen.queryByText(i18n.t('chat.presence.attended_permit'))).toBeNull();
    });

    it('還有很多時間時的那句是一般文字，不會被念出來', () => {
      draw(3600, { permit: 'permit' });
      expect(screen.queryByRole('status')).toBeNull();
    });

    it.each([3600, 300, 0])('剩 %i 秒：開啟按鈕都在；沒給就和以前一樣', (seconds) => {
      const usual = draw(seconds);
      expect(screen.queryByRole('button', { name: '離開時繼續工作…' })).toBeNull();
      expect(screen.queryByText(i18n.t('chat.presence.attended_permit'))).toBeNull();
      usual.unmount();
      draw(seconds, { permitButton: open });
      expect(screen.getByRole('button', { name: '離開時繼續工作…' })).toBeTruthy();
    });
  });

  it('快到點與已降級畫在輸入框上方固定的位置，不跟著訊息捲走；剩很多時間的留在原處', () => {
    vi.useFakeTimers();
    const area = document.createElement('div');
    document.body.append(area);
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 301, touch: 0 }));
    const view = render(<PresenceReminder sessionId="s1" noticeArea={area} />);
    expect(area.textContent).toBe('');
    expect(view.container.contains(leaveNow())).toBe(true);
    clock.now += 2_000;
    act(() => { vi.advanceTimersByTime(1000); });
    expect(area.textContent).toContain(i18n.t('chat.presence.warning', { minutes: 5 }));
    expect(area.contains(stillHere())).toBe(true);
    expect(view.container.textContent).toBe('');
    clock.now += 300_000;
    act(() => { vi.advanceTimersByTime(1000); });
    expect(area.textContent).toContain(i18n.t('chat.presence.lapsed'));
    view.unmount();
    area.remove();
  });
});

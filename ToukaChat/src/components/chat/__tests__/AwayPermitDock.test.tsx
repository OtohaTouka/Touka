/**
 * 離開許可的橫幅與開啟按鈕（ADR-0374）：有沒有按鈕、還有多久只看伺服器給的秒數、現在用不到或讀不到時
 * 不說「正照許可做」、結束的說明只看一次、開失敗時不說開好了。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import type { AwayPermitStatus, AwayPermitView } from '@/lib/types';
import { AwayPermitDock } from '../AwayPermitDock';

const { fetchTouka, toastError, scope, clock } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), toastError: vi.fn(), scope: { proxyOrigin: 'http://proxy' }, clock: { now: 1_800_000_000_000 },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));
vi.mock('@/lib/time_utils', async (original) => ({
  ...(await original<typeof import('@/lib/time_utils')>()), getSystemEpoch: () => clock.now,
}));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

const view = (over: Partial<AwayPermitView> = {}): AwayPermitView => ({
  goal: '可以跑 <b>測試</b>', max_total_usd: 3, max_rounds: 200, spent_usd: 1.2, opened_at: 200, expires_at: 9_000,
  ended_at: null, ended_reason: null, expires_in_seconds: 2 * 3600 + 5 * 60, ...over,
});
const ended = (reason: AwayPermitView['ended_reason'], over: Partial<AwayPermitView> = {}) =>
  view({ ended_at: 300, ended_reason: reason, expires_in_seconds: 0, ...over });
const status = (permit: AwayPermitView | null, over: Partial<AwayPermitStatus> = {}): AwayPermitStatus => ({
  blocked_reason: permit && permit.ended_at === null ? 'already_open' : null, maximum_usd: 5, permit, ...over,
});
const reply = (code: number, body: unknown = {}) => new Response(JSON.stringify(body), { status: code });

/** 伺服器現在的狀態（`null`＝讀不到）與開、結束的回應。 */
const server = {
  now: null as AwayPermitStatus | null,
  post: async (): Promise<Response> => reply(500),
  end: async (): Promise<Response> => reply(500),
};
const text = (key: string, values: object = {}) => i18n.t(`chat.away.${key}`, values);
const button = (key: string) => screen.queryByRole<HTMLButtonElement>('button', { name: text(key) });
const banner = (title = 'running_title') => screen.queryByRole('region', { name: text(title) });

let revision = 0;
/** 換一個 revision＝叫它重讀一次。 */
function show(now: AwayPermitStatus | null) {
  server.now = now;
  const ui = () => <AwayPermitDock sessionId="s1" revision={`r${revision += 1}`} noticeArea={null} />;
  const rendered = render(ui());
  return { ...rendered, reread: (next: AwayPermitStatus | null) => { server.now = next; rendered.rerender(ui()); } };
}
const fill = () => {
  fireEvent.click(button('button')!);
  fireEvent.change(screen.getByLabelText(text('goal_label')), { target: { value: '可以跑測試' } });
  fireEvent.change(screen.getByLabelText(text('budget_label')), { target: { value: '3' } });
};
const submit = () => fireEvent.click(button('start')!);
const mine = view({ goal: '可以跑測試', opened_at: 400 });

describe('AwayPermitDock', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    clock.now = 1_800_000_000_000;
    server.post = async () => reply(500);
    server.end = async () => reply(500);
    fetchTouka.mockImplementation(async (_origin: string, path: string, init: RequestInit) => {
      if (init.method === 'POST') return server.post();
      if (init.method === 'DELETE') return server.end();
      expect(path).toBe('/v1/ui/sessions/s1/away-permit');
      return server.now ? reply(200, server.now) : reply(503);
    });
    usePresenceTurns.setState({ turns: {} });
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 0 }));
  });
  afterEach(() => vi.useRealTimers());

  it('帳號不能用：沒有開啟按鈕，「我先離開」照舊', async () => {
    show(status(null, { maximum_usd: null, blocked_reason: 'not_allowed' }));
    await waitFor(() => expect(fetchTouka).toHaveBeenCalled());
    await act(async () => {});
    expect(button('button')).toBeNull();
    expect(screen.getByRole('button', { name: i18n.t('chat.presence.leave') })).toBeTruthy();
    expect(banner()).toBeNull();
  });

  it('能用、正在回覆：有開啟按鈕；沒有正在回覆的一輪就沒有', async () => {
    show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    act(() => usePresenceTurns.setState({ turns: {} }));
    expect(button('button')).toBeNull();
  });

  it('開著：還有多久只用伺服器給的秒數（本機時鐘快 10 分鐘也一樣）、花費、目標照字面', async () => {
    clock.now += 600_000;
    show(status(view()));
    await waitFor(() => expect(banner()).toBeTruthy());
    const shown = banner()!.textContent;
    expect(shown).toContain(text('time_hours', { hours: 2, minutes: 5 }));
    expect(shown).toContain(text('money', { spent: '$1.20', max: '$3.00' }));
    expect(shown).toContain('可以跑 <b>測試</b>');
    expect(button('end')!.title).toBe(text('end_hint'));
    expect(screen.getByText(i18n.t('chat.presence.attended_permit'))).toBeTruthy();
    expect(button('button')).toBeNull();
  });

  it('不到一小時只寫分鐘；管理員調低上限，馬上照小的顯示', async () => {
    show(status(view({ expires_in_seconds: 61 }), { maximum_usd: 2 }));
    await waitFor(() => expect(banner()).toBeTruthy());
    expect(banner()!.textContent).toContain(text('time_minutes', { minutes: 2 }));
    expect(banner()!.textContent).toContain(text('money', { spent: '$1.20', max: '$2.00' }));
  });

  it('只有標題會被念出來，時間和金額不會', async () => {
    show(status(view()));
    await waitFor(() => expect(banner()).toBeTruthy());
    const spoken = [...banner()!.querySelectorAll('[aria-live], [role="status"]')].map(node => node.textContent);
    expect(spoken).toEqual([text('running_title')]);
  });

  it('許可在、但現在用不到：寫出原因，下面不說照許可做', async () => {
    show(status(view(), { blocked_reason: 'needs_auto_mode' }));
    const reason = text('blocked.needs_auto_mode');
    await waitFor(() => expect(screen.getByText(text('unusable', { reason }))).toBeTruthy());
    expect(screen.queryByText(i18n.t('chat.presence.attended_permit'))).toBeNull();
    expect(button('end')).toBeTruthy();
  });

  it('現在讀不到：標題改成不確定，數字和結束鍵還在，下面不說照許可做', async () => {
    const { reread } = show(status(view()));
    await waitFor(() => expect(banner()).toBeTruthy());
    reread(null);
    await waitFor(() => expect(banner('unknown_title')).toBeTruthy());
    expect(banner()).toBeNull();
    expect(screen.queryByText(text('running_title'))).toBeNull();
    expect(banner('unknown_title')!.textContent).toContain(text('money', { spent: '$1.20', max: '$3.00' }));
    expect(screen.queryByText(i18n.t('chat.presence.attended_permit'))).toBeNull();
    expect(button('end')).toBeTruthy();
  });

  it('從來沒讀到過：不說不確定', async () => {
    show(null);
    await waitFor(() => expect(fetchTouka).toHaveBeenCalled());
    await act(async () => {});
    expect(banner()).toBeNull();
    expect(screen.queryByText(text('unknown_title'))).toBeNull();
  });

  it('結束的說明：原因與花費；按「知道了」後重新掛上也不再出現，下一張照樣會說', async () => {
    const first = show(status(ended('spent')));
    await waitFor(() => expect(screen.getByText(text('ended.spent'))).toBeTruthy());
    expect(screen.getByText(text('spent_total', { spent: '$1.20' }))).toBeTruthy();
    fireEvent.click(button('seen')!);
    expect(screen.queryByText(text('ended.spent'))).toBeNull();
    first.unmount();
    // 還沒寫進資料庫的那一張，每次讀到的結束時間都不同：認的是同一張，不是結束時間
    const again = show(status(ended('spent', { ended_at: 301 })));
    await waitFor(() => expect(button('button')).toBeTruthy());
    expect(screen.queryByText(text('ended.spent'))).toBeNull();
    again.reread(status(ended('expired', { opened_at: 500 })));
    await waitFor(() => expect(screen.getByText(text('ended.expired'))).toBeTruthy());
  });

  it('你自己按結束的：不另外說明', async () => {
    show(status(ended('closed')));
    await waitFor(() => expect(button('button')).toBeTruthy());
    expect(button('seen')).toBeNull();
  });

  it('按結束：成功後橫幅收起；沒結束掉就說一聲，橫幅還在', async () => {
    show(status(view()));
    await waitFor(() => expect(button('end')).toBeTruthy());
    fireEvent.click(button('end')!);
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(text('end_failed')));
    expect(banner()).toBeTruthy();
    server.end = async () => { server.now = status(ended('closed')); return reply(200); };
    fireEvent.click(button('end')!);
    await waitFor(() => expect(banner()).toBeNull());
    expect(toastError).toHaveBeenCalledTimes(1);
  });

  it('開成功：對話框收起、橫幅出現；下次打開是空的', async () => {
    const { reread } = show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => { server.now = status(mine); return reply(201, mine); };
    submit();
    await waitFor(() => expect(banner()).toBeTruthy());
    expect(screen.queryByRole('dialog')).toBeNull();
    reread(status(ended('closed', { opened_at: 400 })));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fireEvent.click(button('button')!);
    expect(screen.getByLabelText<HTMLTextAreaElement>(text('goal_label')).value).toBe('');
  });

  it('關掉再打開，打的字還在', async () => {
    show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(button('button')!);
    expect(screen.getByLabelText<HTMLTextAreaElement>(text('goal_label')).value).toBe('可以跑測試');
  });

  it('別的分頁先開了（409）：對話框與字都在，顯示現有那張與「你還沒離開」，不能再按', async () => {
    show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => {
      server.now = status(view({ goal: '別人的', opened_at: 400 }));
      return reply(409, { detail: { code: 'AWAY_PERMIT_NOT_USABLE', reason: 'already_open' } });
    };
    submit();
    await waitFor(() => expect(screen.getByText(/你也還沒離開/).textContent).toContain('別人的'));
    expect(screen.getByRole('alert').textContent).toBe(text('blocked.already_open'));
    expect(button('start')!.disabled).toBe(true);
    expect(screen.getByLabelText<HTMLTextAreaElement>(text('goal_label')).value).toBe('可以跑測試');
  });

  it.each([
    [404, { code: 'STREAM_NOT_FOUND' }, () => text('blocked.no_active_turn')],
    [403, { code: 'AWAY_PERMIT_NOT_ALLOWED' }, () => i18n.t('error.away_permit.not_allowed')],
    [409, { code: 'AWAY_PERMIT_NOT_USABLE', reason: 'needs_project' }, () => text('blocked.needs_project')],
    [409, { code: 'AWAY_PERMIT_NOT_USABLE', reason: 'from_the_future' }, () => i18n.t('error.away_permit.not_usable')],
    [422, { code: 'AWAY_PERMIT_OVER_MAXIMUM' }, () => i18n.t('error.away_permit.over_maximum')],
    [422, { code: 'VALIDATION_ERROR' }, () => text('goal_hidden')],
    [500, { code: 'PERSISTENCE_ERROR' }, () => text('open_failed')],
  ])('沒開成功（%i %o）：說原因，不說開好了', async (code, detail, words) => {
    show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => reply(code, { detail });
    submit();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(words()));
    expect(banner()).toBeNull();
  });

  it('不確定有沒有開成：先說不確定；後來讀到我那張就收起，之後它結束了也不會再跳出來', async () => {
    const { reread } = show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => { server.now = null; return reply(502); };
    submit();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(text('open_unsure')));
    reread(status(mine));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(banner()).toBeTruthy();
    reread(status({ ...mine, ended_at: 500, ended_reason: 'expired', expires_in_seconds: 0 }));
    await waitFor(() => expect(button('button')).toBeTruthy());
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(button('button')!);
    expect(screen.getByLabelText<HTMLTextAreaElement>(text('goal_label')).value).toBe('');
  });

  it('不確定時先關掉了，後來才知道開成了：下次打開也是空的', async () => {
    const { reread } = show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => { server.now = null; return reply(502); };
    submit();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(text('open_unsure')));
    fireEvent.click(button('cancel')!);
    reread(status(mine));
    await waitFor(() => expect(banner()).toBeTruthy());
    reread(status({ ...mine, ended_at: 500, ended_reason: 'closed', expires_in_seconds: 0 }));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fireEvent.click(button('button')!);
    expect(screen.getByLabelText<HTMLTextAreaElement>(text('goal_label')).value).toBe('');
  });

  it('不確定有沒有開成：後來讀到沒有，改說沒開成功', async () => {
    const { reread } = show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    server.post = async () => { server.now = null; return reply(502); };
    submit();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(text('open_unsure')));
    reread(status(null));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(text('open_failed')));
  });

  it('關掉對話框後焦點回到開啟按鈕；開成功後在「結束許可」上', async () => {
    show(status(null));
    await waitFor(() => expect(button('button')).toBeTruthy());
    fill();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await waitFor(() => expect(document.activeElement).toBe(button('button')));
    fireEvent.click(button('button')!);
    server.post = async () => { server.now = status(mine); return reply(201, mine); };
    submit();
    await waitFor(() => expect(banner()).toBeTruthy());
    await waitFor(() => expect(document.activeElement).toBe(button('end')));
  });
});

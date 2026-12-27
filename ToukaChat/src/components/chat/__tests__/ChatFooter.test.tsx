/**
 * 最新訊息下面的停靠列（ADR-0374）：無痕只有「我先離開」，不讀離開許可和「等你回來」清單；
 * 一般對話兩塊都拿到 revision，換對話就整個重掛；按了會讓自己消失的按鈕之後，焦點留在這一列。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import { ChatFooter, ChatFooterContext } from '../ChatFooter';

const { fetchTouka, scope } = vi.hoisted(() => ({ fetchTouka: vi.fn(), scope: { proxyOrigin: 'http://proxy' } }));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));
vi.mock('../TaskListDock', () => ({ TaskListDock: () => null }));
vi.mock('../BackgroundCommandsDock', () => ({ BackgroundCommandsDock: () => null }));

const PERMIT = {
  goal: 'g', max_total_usd: 3, max_rounds: 200, spent_usd: 1, opened_at: 200, expires_at: 9_000,
  ended_at: null, ended_reason: null, expires_in_seconds: 60,
};
const ITEM = { id: 1, tool: 'bash', preview: 'run', reason_code: 'human_only', created_at: 1_800_000_000_000 };
const footer = (sessionId: string, over: { revision?: string; incognito?: boolean } = {}) => (
  <ChatFooterContext.Provider value={{ sessionId, lastUserMessageId: null, incognito: false, noticeArea: null, revision: 'r1', ...over }}>
    <ChatFooter />
  </ChatFooterContext.Provider>
);
const paths = () => fetchTouka.mock.calls.map(call => call[1]);
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });

describe('ChatFooter', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchTouka.mockReset();
    fetchTouka.mockImplementation(async () => new Response('{}', { status: 404 }));
    usePresenceTurns.setState({ turns: {} });
    act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 0 }));
    return () => { vi.useRealTimers(); };
  });

  it('無痕：只有「我先離開」，一個請求都不送', async () => {
    render(footer('s1', { incognito: true }));
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(screen.getAllByRole('button').map(node => node.textContent)).toEqual([i18n.t('chat.presence.leave')]);
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it('一般對話：讀清單與許可；換對話讀新的那一段', async () => {
    const view = render(footer('s1'));
    await settle();
    expect(paths()).toEqual(['/v1/ui/sessions/s1/waiting', '/v1/ui/sessions/s1/away-permit']);
    view.rerender(footer('s1', { revision: 'r2' }));
    await settle();
    expect(paths()).toHaveLength(4);
    view.rerender(footer('s2'));
    await settle();
    expect(paths().slice(4)).toEqual(['/v1/ui/sessions/s2/waiting', '/v1/ui/sessions/s2/away-permit']);
  });

  it.each([
    ['都看過了，清掉', 'chat.waiting.clear', 'waiting'],
    ['結束許可', 'chat.away.end', 'running'],
    ['知道了', 'chat.away.seen', 'ended'],
  ])('用鍵盤按「%s」之後，焦點不會掉回整頁開頭', async (_name, key, shown) => {
    const items = [ITEM];
    const over = { ended_at: 300, ended_reason: 'closed' };
    const permit = { ...PERMIT, ...(shown === 'ended' && { ...over, ended_reason: 'spent' }) };
    let done = false;
    fetchTouka.mockImplementation(async (_origin: string, path: string, init: RequestInit) => {
      if (init.method === 'DELETE') { done = true; return new Response('{}'); }
      if (path.endsWith('/waiting')) return new Response(JSON.stringify({ items: shown === 'waiting' && !done ? items : [] }));
      if (shown === 'waiting') return new Response('{}', { status: 404 });
      return new Response(JSON.stringify({ blocked_reason: null, maximum_usd: 5, permit: done ? { ...permit, ...over } : permit }));
    });
    const { container } = render(footer('s1'));
    await settle();
    if (shown === 'waiting') fireEvent.click(screen.getByRole('button', { name: i18n.t('chat.waiting.title', { count: 1 }) }));
    const pressed = screen.getByRole('button', { name: i18n.t(key) });
    pressed.focus();
    fireEvent.click(pressed);
    await settle();
    expect(screen.queryByRole('button', { name: i18n.t(key) })).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(container.contains(document.activeElement)).toBe(true);
  });

  it.each([
    ['清掉清單', 'chat.waiting.clear', 's1'],
    ['結束許可', 'chat.away.end', 's1'],
    ['結束許可、換到別的對話', 'chat.away.end', 's2'],
  ])('按了%s，伺服器回來時人已經在輸入框打字：游標不會被搶走', async (_name, key, then) => {
    let finish = () => {};
    let done = false;
    fetchTouka.mockImplementation(async (_origin: string, path: string, init: RequestInit) => {
      if (init.method === 'DELETE') {
        await new Promise<void>(resolve => { finish = resolve; });
        done = true;
        return new Response('{}');
      }
      if (path.endsWith('/waiting')) return new Response(JSON.stringify({ items: done ? [] : [ITEM] }));
      return new Response(JSON.stringify({ blocked_reason: null, maximum_usd: 5, permit: done ? null : PERMIT }));
    });
    const page = (sessionId: string) => <><textarea aria-label="輸入框" />{footer(sessionId)}</>;
    const view = render(page('s1'));
    await settle();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('chat.waiting.title', { count: 1 }) }));
    const pressed = screen.getByRole('button', { name: i18n.t(key) });
    pressed.focus();
    fireEvent.click(pressed);
    view.rerender(page(then));
    screen.getByLabelText('輸入框').focus();
    await act(async () => { finish(); });
    await settle();
    expect(done).toBe(true);
    expect(document.activeElement).toBe(screen.getByLabelText('輸入框'));
  });

  it('對話框開著時那一輪結束了：關掉之後焦點還在這一列，不會掉回整頁開頭', async () => {
    fetchTouka.mockImplementation(async (_origin: string, path: string) => (
      path.endsWith('/waiting') ? new Response('{}', { status: 404 })
        : new Response(JSON.stringify({ blocked_reason: null, maximum_usd: 5, permit: null }))
    ));
    const { container } = render(footer('s1'));
    await settle();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('chat.away.button') }));
    act(() => usePresenceTurns.setState({ turns: {} }));
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await settle();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('button', { name: i18n.t('chat.away.button') })).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(container.contains(document.activeElement)).toBe(true);
  });

  it('換對話的那一刻，不會先畫出上一段的清單', async () => {
    const items = [ITEM];
    fetchTouka.mockImplementation(async (_origin: string, path: string) => (
      path.endsWith('/s1/waiting') ? new Response(JSON.stringify({ items })) : new Response('{}', { status: 404 })
    ));
    const view = render(footer('s1'));
    await settle();
    const title = i18n.t('chat.waiting.title', { count: 1 });
    expect(screen.getByText(title)).toBeTruthy();
    view.rerender(footer('s2')); // 還沒讀到 s2 的
    expect(screen.queryByText(title)).toBeNull();
  });
});

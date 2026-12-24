/**
 * 「等你回來」清單（ADR-0374）：靈魂寫的字照字面顯示、每一種原因都有字、只清打開時清單上有的、沒清掉就留著。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import type { WaitingListResponse } from '@/lib/types';
import { WaitingListDock } from '../WaitingListDock';

type Item = WaitingListResponse['items'][number];
const { fetchTouka, toastError, scope } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), toastError: vi.fn(), scope: { proxyOrigin: 'http://proxy' },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

const item = (id: number, over: Partial<Item> = {}): Item => ({
  id, tool: 'execute_command', preview: `run ${id}`, reason_code: 'human_only', created_at: 1_800_000_000_000, ...over,
});
const REASONS: Item['reason_code'][] = [
  'presence_lapsed', 'human_only', 'hook', 'breaker', 'review_denied', 'review_unavailable', 'review_escalated',
  'approval_required',
];
const reply = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status });
const server = { items: [] as Item[], down: false, clear: 200 };
const text = (key: string, values: Record<string, unknown> = {}) => i18n.t(`chat.waiting.${key}`, values);
const title = (count: number) => screen.queryByRole('button', { name: text('title', { count }) });
const cleared = () => fetchTouka.mock.calls.filter(([, , init]) => init.method === 'DELETE').map(call => call[1]);

const dock = (revision = 'r1') => <WaitingListDock sessionId="s1" revision={revision} refocus={() => {}} />;
const clearButton = () => screen.getByRole<HTMLButtonElement>('button', { name: text('clear') });
async function openList(items: Item[]) {
  server.items = items;
  const view = render(dock());
  await waitFor(() => expect(title(items.length)).toBeTruthy());
  fireEvent.click(title(items.length)!);
  return view;
}

describe('WaitingListDock', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.assign(server, { items: [], down: false, clear: 200 });
    usePresenceTurns.setState({ turns: {} });
    fetchTouka.mockImplementation(async (_origin: string, path: string, init: RequestInit) => {
      if (init.method !== 'DELETE') return server.down ? reply(503) : reply(200, { items: server.items });
      const through = Number(new URLSearchParams(path.split('?')[1]).get('through_id'));
      if (server.clear === 200) server.items = server.items.filter(row => row.id > through);
      return reply(server.clear);
    });
  });

  it('沒有東西：不畫', async () => {
    const { container } = render(dock());
    await waitFor(() => expect(fetchTouka).toHaveBeenCalled());
    await act(async () => {});
    expect(container.innerHTML).toBe('');
  });

  it('先收成一行，點開才看得到每一件', async () => {
    server.items = [item(2), item(1)];
    render(dock());
    await waitFor(() => expect(title(2)).toBeTruthy());
    expect(title(2)!.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByRole('listitem')).toBeNull();
    fireEvent.click(title(2)!);
    expect(title(2)!.getAttribute('aria-expanded')).toBe('true');
    expect(document.getElementById(title(2)!.getAttribute('aria-controls')!)).toBeTruthy();
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
  });

  it('靈魂寫的字照字面顯示：不變成連結或格式；指令都叫「指令」', async () => {
    await openList([
      item(3, { preview: '<b>x</b> [a](javascript:1) http://evil.test' }),
      item(2, { tool: 'bash' }), item(1, { tool: 'mcp__x__y', preview: '' }),
    ]);
    const rows = screen.getAllByRole('listitem');
    expect(rows[0].textContent).toContain('指令：<b>x</b> [a](javascript:1) http://evil.test');
    expect(rows[1].textContent).toContain('指令：run 2');
    expect(rows[2].textContent).toContain('mcp__x__y');
    expect(rows[2].textContent).not.toContain('：');
    expect(screen.queryByRole('link')).toBeNull();
    expect(document.querySelector('li b')).toBeNull();
  });

  it('8 種原因兩種語言都有字', async () => {
    await openList(REASONS.map((reason_code, index) => item(9 - index, { reason_code })));
    const rows = screen.getAllByRole('listitem');
    REASONS.forEach((code, index) => expect(rows[index].textContent).toContain(text(`reason.${code}`)));
    for (const lng of ['zh-TW', 'en']) {
      for (const code of REASONS) expect(i18n.exists(`chat.waiting.reason.${code}`, { lng, fallbackLng: [] })).toBe(true);
    }
  });

  it('清掉：只清打開時清單上有的（送那時最大的編號），清完收成一行', async () => {
    await openList([item(7), item(5)]);
    server.items = [item(8), item(7), item(5)]; // 按下去之前才進來，畫面上還沒有
    fireEvent.click(clearButton());
    await waitFor(() => expect(title(1)).toBeTruthy());
    expect(cleared()).toEqual(['/v1/ui/sessions/s1/waiting?through_id=7']);
    expect(title(1)!.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByRole('listitem')).toBeNull();
  });

  it('打開之後才多出來的：看得到，但清掉時留著；再打開一次才清得掉', async () => {
    const view = await openList([item(7), item(5)]);
    server.items = [item(8), item(7), item(5)];
    view.rerender(dock('r2'));
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(3));
    fireEvent.click(clearButton());
    await waitFor(() => expect(title(1)).toBeTruthy());
    expect(cleared()).toEqual(['/v1/ui/sessions/s1/waiting?through_id=7']);
    fireEvent.click(title(1)!);
    expect(screen.getByRole('listitem').textContent).toContain('run 8');
    fireEvent.click(clearButton());
    await waitFor(() => expect(title(1)).toBeNull());
    expect(cleared().at(-1)).toBe('/v1/ui/sessions/s1/waiting?through_id=8');
  });

  it('清除中不能再按，只送一次', async () => {
    await openList([item(1)]);
    let finish: (response: Response) => void = () => {};
    fetchTouka.mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    fireEvent.click(clearButton());
    const clearing = screen.getByRole<HTMLButtonElement>('button', { name: text('clearing') });
    expect(clearing.disabled).toBe(true);
    fireEvent.click(clearing);
    expect(cleared()).toHaveLength(1);
    server.items = [];
    await act(async () => { finish(reply(200)); });
    expect(title(1)).toBeNull();
  });

  it('沒清掉：說一聲，清單還在', async () => {
    await openList([item(1)]);
    server.clear = 500;
    fireEvent.click(screen.getByRole('button', { name: text('clear') }));
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(text('clear_failed')));
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
  });

  it('讀不到：說一聲，看過的還在', async () => {
    const view = await openList([item(1)]);
    server.down = true;
    view.rerender(dock('r2'));
    await waitFor(() => expect(screen.getByText(text('read_failed'))).toBeTruthy());
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
  });

  it('從來沒讀到過：只說讀不到，不說 0 件', async () => {
    server.down = true;
    const { container } = render(dock());
    await waitFor(() => expect(screen.getByText(text('read_failed'))).toBeTruthy());
    expect(container.innerHTML).not.toContain(text('title', { count: 0 }));
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('只有收合和清掉兩顆按鈕：不能從這裡叫它再做一次', async () => {
    await openList([item(1)]);
    expect(screen.getAllByRole('button').map(node => node.textContent)).toEqual([
      text('title', { count: 1 }), text('clear'),
    ]);
  });

  it('你離開之後每 30 秒跟上；你還在就不一直讀', async () => {
    vi.useFakeTimers();
    try {
      act(() => applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 40, touch: 0 }));
      render(dock());
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(fetchTouka).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(fetchTouka).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

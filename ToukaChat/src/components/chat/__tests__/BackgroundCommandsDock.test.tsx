/**
 * 最新訊息下面的背景指令（ADR-0363 PR 2b）：工作狀態說有才讀、每次查到重讀、逐條停、換對話不留舊的。
 * 10 分鐘內結束的也列：成功、失敗帶結束碼，沒有停止鈕（ADR-0365）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { formatToTaipeiTime } from '@/lib/time_utils';
import type { BackgroundCommand } from '@/lib/types';
import { BackgroundCommandsDock } from '../BackgroundCommandsDock';

const { fetchTouka, polls, toastError, scope } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), polls: {} as Record<string, number>, toastError: vi.fn(), scope: { proxyOrigin: 'http://proxy' },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope, fetchTouka, isRequestScopeCurrent: () => true,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({
  useSessionActivity: () => ({ commandsOf: (id: string) => polls[id] ?? null }),
}));
vi.mock('sonner', () => ({ toast: { error: toastError } }));

const row = (id: string, over: Partial<BackgroundCommand> = {}): BackgroundCommand => ({
  execution_id: id, command: `run ${id}`, status: 'running', started_at: 1_800_000_000_000, last_line: null,
  exit_code: null, finished_at: null, ...over,
});
const FINISHED_AT = 1_800_000_600_000;
const answer = (commands: BackgroundCommand[], ok = true) => ({ ok, status: ok ? 200 : 500, json: async () => ({ commands }) });
const stopped = { ok: true, status: 204 };
const paths = () => fetchTouka.mock.calls.map(call => call[1]);
const stopButton = (id: string) => screen.getByRole('button', { name: i18n.t('chat.commands.stop_one', { command: `run ${id}` }) });

describe('BackgroundCommandsDock', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    for (const id of Object.keys(polls)) delete polls[id];
  });
  afterEach(() => vi.useRealTimers());

  it('工作狀態沒說有：不讀也不畫', () => {
    const { container } = render(<BackgroundCommandsDock sessionId="s1" />);
    expect(container.innerHTML).toBe('');
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it('列出還在跑的與等核准的，文字當純文字', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValue(answer([
      row('a', { last_line: '<b>50%</b>' }), row('b', { status: 'approval_pending' }),
    ]));
    render(<BackgroundCommandsDock sessionId="s1" />);
    expect(await screen.findByText(/<b>50%<\/b>/)).toBeTruthy();
    expect(screen.getByText(i18n.t('chat.commands.count', { count: 2 }))).toBeTruthy();
    expect(screen.getAllByRole('listitem')[1].textContent).toContain(
      i18n.t('chat.commands.approval_pending', { time: '' }).trim(),
    );
    expect(paths()).toEqual(['/v1/ui/sessions/s1/commands']);
  });

  it('結束的一列：成功、失敗帶結束碼，沒有停止鈕；標題只數還沒結束的', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValue(answer([
      row('a'),
      row('b', { status: 'succeeded', exit_code: 0, finished_at: FINISHED_AT, last_line: 'all good' }),
      row('c', { status: 'failed', exit_code: 3, finished_at: FINISHED_AT }),
      row('d', { status: 'failed', exit_code: null, finished_at: FINISHED_AT }),
    ]));
    render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run b');
    expect(screen.getByText(i18n.t('chat.commands.count', { count: 1 }))).toBeTruthy();
    const items = screen.getAllByRole('listitem');
    const time = formatToTaipeiTime(FINISHED_AT, { hour: '2-digit', minute: '2-digit' });
    expect(items[1].textContent).toContain(i18n.t('chat.commands.succeeded', { time }));
    expect(items[1].textContent).toContain('all good');
    expect(items[2].textContent).toContain(i18n.t('chat.commands.failed_code', { time, code: 3 }));
    expect(items[3].textContent).toContain(i18n.t('chat.commands.failed', { time }));
    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(stopButton('a')).toBeTruthy();
  });

  it('全部都結束：標題是最近結束的', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValue(answer([
      row('b', { status: 'succeeded', exit_code: 0, finished_at: FINISHED_AT }),
    ]));
    render(<BackgroundCommandsDock sessionId="s1" />);
    expect(await screen.findByText(i18n.t('chat.commands.recent_title'))).toBeTruthy();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('每次查到就重讀；查到沒有了就不畫', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a', { last_line: 'one' })]));
    const view = render(<BackgroundCommandsDock sessionId="s1" />);
    expect(await screen.findByText(/one/)).toBeTruthy();
    polls.s1 = 2;
    fetchTouka.mockResolvedValueOnce(answer([row('a', { last_line: 'two' })]));
    view.rerender(<BackgroundCommandsDock sessionId="s1" />);
    expect(await screen.findByText(/two/)).toBeTruthy();
    delete polls.s1;
    view.rerender(<BackgroundCommandsDock sessionId="s1" />);
    expect(view.container.innerHTML).toBe('');
    expect(fetchTouka).toHaveBeenCalledTimes(2);
  });

  it('停掉一條：那一條拿掉、其他留著，停的時候按鈕不能再按', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a'), row('b')]));
    render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    let finish: (value: unknown) => void = () => {};
    fetchTouka.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    fireEvent.click(stopButton('a'));
    expect((stopButton('a') as HTMLButtonElement).disabled).toBe(true);
    expect((stopButton('b') as HTMLButtonElement).disabled).toBe(false);
    await act(async () => finish(stopped));
    expect(screen.queryByText('run a')).toBeNull();
    expect(screen.getByText('run b')).toBeTruthy();
    expect(fetchTouka.mock.calls[1][1]).toBe('/v1/ui/sessions/s1/commands/a/stop');
    expect(fetchTouka.mock.calls[1][2]).toMatchObject({ method: 'POST' });
  });

  it('停掉之前就發出的查詢晚到：不會讓那一條又出現', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a'), row('b')]));
    const view = render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    let late: (value: unknown) => void = () => {};
    fetchTouka.mockReturnValueOnce(new Promise(resolve => { late = resolve; }));
    polls.s1 = 2;
    view.rerender(<BackgroundCommandsDock sessionId="s1" />);
    fetchTouka.mockResolvedValueOnce(stopped);
    fireEvent.click(stopButton('a'));
    await waitFor(() => expect(screen.queryByText('run a')).toBeNull());
    await act(async () => late(answer([row('a'), row('b')])));
    expect(screen.queryByText('run a')).toBeNull();
    expect(screen.getByText('run b')).toBeTruthy();
  });

  it('停不掉：說出來，那一條還在、可以再按', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a')]));
    render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    fetchTouka.mockResolvedValueOnce(answer([], false));
    fireEvent.click(stopButton('a'));
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(i18n.t('chat.commands.stop_failed')));
    expect((stopButton('a') as HTMLButtonElement).disabled).toBe(false);
  });

  it('停止還在路上就換對話：新對話的清單照常', async () => {
    polls.s1 = 1;
    polls.s2 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a')]));
    const view = render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    let late: (value: unknown) => void = () => {};
    fetchTouka.mockReturnValueOnce(new Promise(resolve => { late = resolve; }));
    fireEvent.click(stopButton('a'));
    fetchTouka.mockResolvedValueOnce(answer([row('c')]));
    view.rerender(<BackgroundCommandsDock sessionId="s2" />);
    expect(await screen.findByText('run c')).toBeTruthy();
    await act(async () => late(stopped));
    expect(screen.getByText('run c')).toBeTruthy();
  });

  it('都結束之後又開新的：讀到內容之前不先畫出舊的', async () => {
    polls.s1 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a')]));
    const view = render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    delete polls.s1;
    view.rerender(<BackgroundCommandsDock sessionId="s1" />);
    polls.s1 = 3;
    fetchTouka.mockReturnValueOnce(new Promise(() => {}));
    view.rerender(<BackgroundCommandsDock sessionId="s1" />);
    expect(view.container.innerHTML).toBe('');
  });

  it('換對話：不留上一段的', async () => {
    polls.s1 = 1;
    polls.s2 = 1;
    fetchTouka.mockResolvedValueOnce(answer([row('a')]));
    const view = render(<BackgroundCommandsDock sessionId="s1" />);
    await screen.findByText('run a');
    fetchTouka.mockReturnValueOnce(new Promise(() => {}));
    view.rerender(<BackgroundCommandsDock sessionId="s2" />);
    expect(view.container.innerHTML).toBe('');
  });
});

/** 讓靈魂想得起以前的對話（ADR-0277）：真的卡片與 hook，只換掉網路、對話清單和提示框。 */
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { ERRORS } from '@/lib/error_codes';
import { errorMsg } from '@/lib/error_handler';

const { fetchTouka, sessions } = vi.hoisted(() => ({ fetchTouka: vi.fn(), sessions: { list: [] as unknown[] } }));
vi.mock('@/lib/connections', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/connections')>(), fetchTouka,
}));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: sessions.list }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));

import { ClosedTalksCard } from '../ClosedTalksCard';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const talk = (id: string, title: string) => ({ id, title, agent_id: 'ToukaSoulMio', updatedAt: 1_785_000_000_000, round_count: 7 });
let closed: string[];
let leftOut: number;
const posts = () => fetchTouka.mock.calls.filter(call => call[2].method === 'POST').map(call => JSON.parse(call[2].body));
/** 按確認框上的「確定」。 */
const confirm = () => vi.mocked(toast.warning).mock.lastCall![1]!.action as unknown as { onClick: () => void };

beforeEach(() => {
  vi.clearAllMocks();
  closed = ['a', 'b'];
  leftOut = 0;
  sessions.list = [talk('a', '八月的旅行'), talk('b', '工作'), talk('c', '今天')];
  fetchTouka.mockImplementation(async (_url: string, _path: string, init: RequestInit) => {
    if (init.method !== 'POST') return json({ session_ids: closed, left_out: leftOut });
    const { session_ids } = JSON.parse(String(init.body));
    closed = closed.filter(id => !session_ids.includes(id));
    return json({ opened: session_ids.length });
  });
});

const button = (name: RegExp) => screen.getByRole('button', { name });

it('列出想不起來的：名稱、靈魂、幾則；一開始都不勾，挑了、確認後才送', async () => {
  render(<ClosedTalksCard />);
  expect(await screen.findByText('八月的旅行')).toBeInTheDocument();
  expect(screen.queryByText('今天')).toBeNull();
  expect(screen.getAllByText(/^Mio · .* · 7 /)).toHaveLength(2);
  expect(button(/想得起來/)).toBeDisabled();
  fireEvent.click(screen.getAllByRole('checkbox')[0]);
  fireEvent.click(button(/想得起來/));
  expect(posts()).toEqual([]);
  confirm().onClick();
  await waitFor(() => expect(screen.queryByText('八月的旅行')).toBeNull());
  expect(posts()).toEqual([{ session_ids: ['a'] }]);
  expect(screen.getByText('工作')).toBeInTheDocument(); // 沒挑的還在，也沒有被勾起來
  expect(button(/想得起來/)).toBeDisabled();
});

it('打開過、又回到清單的（中途又換了靈魂），不會已經勾好；等的時候勾的別段還在', async () => {
  render(<ClosedTalksCard />);
  await screen.findByText('工作');
  fetchTouka.mockImplementation(async (_url: string, _path: string, init: RequestInit) =>
    json(init.method === 'POST' ? { opened: 1 } : { session_ids: closed, left_out: 0 }));
  fireEvent.click(screen.getAllByRole('checkbox')[0]);
  fireEvent.click(button(/想得起來/));
  confirm().onClick();
  fireEvent.click(screen.getAllByRole('checkbox')[1]);
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  await waitFor(() => expect(screen.getAllByRole('checkbox')[0]).not.toBeChecked());
  expect(screen.getAllByRole('checkbox')[1]).toBeChecked();
});

it('全選一次就好；再按一次取消', async () => {
  render(<ClosedTalksCard />);
  await screen.findByText('工作');
  fireEvent.click(button(/^全選/));
  fireEvent.click(button(/取消全選/));
  expect(button(/想得起來/)).toBeDisabled();
  fireEvent.click(button(/^全選/));
  fireEvent.click(button(/想得起來/));
  confirm().onClick();
  await waitFor(() => expect(posts()).toEqual([{ session_ids: ['a', 'b'] }]));
});

it('一段都沒有就不出現；只有不能打開的只說一句，沒有按鈕', async () => {
  closed = [];
  const view = render(<ClosedTalksCard />);
  await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(1));
  expect(view.container).toBeEmptyDOMElement();
  view.unmount();
  leftOut = 3;
  render(<ClosedTalksCard />);
  expect(await screen.findByText(/3/, { selector: 'p' })).toBeInTheDocument();
  expect(screen.queryAllByRole('button')).toEqual([]);
});

it('讀不到、打不開都說原因，按鈕還能再按', async () => {
  render(<ClosedTalksCard />);
  await screen.findByText('工作');
  fetchTouka.mockImplementation(async () => json({ detail: { id: ERRORS.SESSION_SAVE_FAILED.id, code: 'SESSION_SAVE_FAILED' } }, 500));
  fireEvent.click(button(/^全選/));
  fireEvent.click(button(/想得起來/));
  confirm().onClick();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(errorMsg('SESSION_SAVE_FAILED')));
  await waitFor(() => expect(button(/想得起來/)).toBeEnabled());
  expect(toast.success).not.toHaveBeenCalled();
});

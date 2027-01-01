/**
 * 他的記憶頁（ADR-0403）：靈魂記了他什麼、現在放在它眼前的字，可以收起來、放回。
 * 讀不到和沒有記是兩種畫面；收起來的先不印內容；按完焦點跟著那一件走。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import type { SoulNote, SoulNotePart, SoulNotes } from '@/lib/types';
import { SoulNotesDialog } from '../SoulNotesDialog';

vi.mock('@/lib/connections', () => ({ getActiveProxyUrl: () => 'http://proxy.test', fetchTouka: vi.fn() }));
vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));
vi.mock('@/lib/providers/AgentProvider', () => ({ useAgents: () => ({ agents: [{ id: 'Sumi', name: '小澄' }] }) }));

const JAN_1 = 1_798_765_200_000;
const part = (id: string, text: string, more: Partial<SoulNotePart> = {}): SoulNotePart =>
  ({ id, text, origin: 'he_said', at: JAN_1, state: 'counts', joined: null, ...more });
const note = (...parts: SoulNotePart[]): SoulNote => {
  const last = parts[parts.length - 1];
  return { id: last.id, ids: parts.map(one => one.id), title: '', away: last.state.startsWith('away'), parts };
};
const MOVED: SoulNote = {
  ...note(part('run1', '晨跑都在學校操場', { state: 'replaced' }), part('run2', '晨跑都在河濱公園', { joined: 'changed' })),
  title: '晨跑的地方',
};
const COFFEE = note(part('coffee', '他每天喝三杯咖啡', { origin: 'my_thought' }));
const JOB = note(part('job', '想離職', { state: 'away_by_him' }));
const page = (...notes: SoulNote[]): SoulNotes => ({ in_view_on: false, in_view_text: '', notes });
const answer = (body: SoulNotes) => new Response(JSON.stringify(body), { status: 200 });
const refused = (status: number, code: string) => new Response(JSON.stringify({ detail: { code, id: 1 } }), { status });

const returnFocus = vi.fn();
/** 打開，照順序回這幾個答案；`ids`＝從灰字打開。 */
async function open(answers: (SoulNotes | Response)[], ids?: string[]) {
  for (const one of answers) vi.mocked(fetchTouka).mockResolvedValueOnce(one instanceof Response ? one : answer(one));
  render(<SoulNotesDialog soul="ToukaSoulSumi" ids={ids} onClose={vi.fn()} returnFocus={returnFocus} />);
  await waitFor(() => expect(screen.queryByText('讀取中…')).not.toBeInTheDocument());
}
const press = (name: string | RegExp, where: HTMLElement = document.body) =>
  fireEvent.click(within(where).getByRole('button', { name }));
const cardOf = (heading: string) => screen.getByRole('heading', { name: heading, level: 4 }).closest('li')!;
const AWAY = '收起來的一件（2027/1/1 記的）';
const sent = () => vi.mocked(fetchTouka).mock.calls.slice(1).map(([, path, init]) => [path, init?.body]);

describe('SoulNotesDialog：整頁', () => {
  beforeEach(() => { vi.mocked(fetchTouka).mockReset(); });

  it('一件一格：標題、日期、誰說的、原文；改掉的寫「後來改了」', async () => {
    await open([page(MOVED, COFFEE)]);
    expect(screen.getByRole('dialog', { name: '小澄 記得的事' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '全部的事（2 件）' })).toBeInTheDocument();
    const moved = cardOf('晨跑的地方');
    expect(within(moved).getByText('晨跑都在學校操場').parentElement).toHaveTextContent('2027/1/1 · 你說的 · 後來改了');
    expect(within(moved).getByText('晨跑都在河濱公園').parentElement).toHaveTextContent(/2027\/1\/1 · 你說的(?! · 後來改了)/);
    // 沒有標題的，拿還算數的第一句
    expect(within(cardOf('他每天喝三杯咖啡')).getByText(/它想的/)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /^收起來的（/ })).not.toBeInTheDocument();
    expect(screen.queryByText('它還沒有記下任何事。')).not.toBeInTheDocument();
  });

  it('沒有標題、後來改過的：標題拿現在算數的那一句，不是舊的', async () => {
    await open([page({ ...MOVED, title: '' })]);
    expect(screen.getByRole('heading', { level: 4 })).toHaveTextContent('晨跑都在河濱公園');
  });

  it('沒記是誰說的、分不清的、讀不出日期的，照實寫', async () => {
    await open([page(note(part('a', '甲', { origin: null, at: null })), note(part('b', '乙', { origin: 'unsure' })))]);
    expect(within(cardOf('甲')).getByText('沒記是誰說的')).toBeInTheDocument();
    expect(within(cardOf('乙')).getByText('2027/1/1 · 分不清是誰說的')).toBeInTheDocument();
  });

  it('收起來的沒有日期：不留空白', async () => {
    await open([page(note(part('a', '甲', { at: null, state: 'away_by_soul' })))]);
    expect(screen.getByRole('heading', { level: 4 })).toHaveTextContent('收起來的一件（— 記的）');
  });

  it('收起來：送那一件的編號，換到「收起來的」，內容不印出來，焦點跟著它走', async () => {
    const put = note({ ...COFFEE.parts[0], state: 'away_by_him' });
    await open([page(MOVED, COFFEE), page(MOVED, put)]);
    press('收起來', cardOf('他每天喝三杯咖啡'));
    await screen.findByRole('heading', { name: '收起來的（1 件）' });
    expect(sent()).toEqual([['/v1/ui/soul-notes/ToukaSoulSumi/coffee', '{"action":"put_away"}']]);
    expect(screen.queryByText(/三杯咖啡/)).not.toBeInTheDocument();
    expect(within(cardOf(AWAY)).getByText('記成你不要再提的')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('heading', { name: AWAY })).toHaveFocus());
  });

  it('收起來的：按了「看內容」才印，按「放回」回到全部的事', async () => {
    const back = note({ ...JOB.parts[0], state: 'counts' });
    await open([page(JOB), page(back)]);
    expect(screen.queryByText('想離職')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '看內容' })).toHaveAttribute('aria-expanded', 'false');
    press('看內容');
    expect(screen.getByText('想離職')).toBeInTheDocument();
    press('放回');
    await waitFor(() => expect(screen.getByRole('heading', { name: '想離職' })).toHaveFocus());
    expect(sent()).toEqual([['/v1/ui/soul-notes/ToukaSoulSumi/job', '{"action":"bring_back"}']]);
    expect(screen.getByRole('heading', { name: '全部的事（1 件）' })).toBeInTheDocument();
  });

  it('只有舊的那一句收起來：在它那一件裡，不印出來、不拿來當標題，自己放得回來', async () => {
    const old = part('run1', '晨跑都在學校操場', { state: 'away_by_soul' });
    await open([page({ ...MOVED, title: '', parts: [old, MOVED.parts[1]] }), page(MOVED)]);
    const card = cardOf('晨跑都在河濱公園');
    expect(screen.queryByText(/學校操場/)).not.toBeInTheDocument();
    expect(within(card).getByText('只是收著')).toBeInTheDocument();
    press('放回', card);
    await waitFor(() => expect(sent()).toEqual([['/v1/ui/soul-notes/ToukaSoulSumi/run1', '{"action":"bring_back"}']]));
  });

  it('做的時候那一格寫正在做、按鈕停用；沒做成寫紅字和原因，焦點留在那顆按鈕', async () => {
    let done!: (value: Response) => void;
    await open([page(COFFEE, MOVED)]);
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise(resolve => { done = resolve; })).mockResolvedValueOnce(answer(page(COFFEE, MOVED)));
    const button = within(cardOf('他每天喝三杯咖啡')).getByRole('button', { name: '收起來' });
    button.focus();
    fireEvent.click(button);
    expect(within(cardOf('他每天喝三杯咖啡')).getByRole('status')).toHaveTextContent('正在做，剛開機時可能要等一下…');
    expect(within(cardOf('晨跑的地方')).getByRole('status')).toBeEmptyDOMElement();
    for (const one of screen.getAllByRole('button', { name: '收起來' })) expect(one).toHaveAttribute('aria-disabled', 'true');
    done(refused(409, 'SYSTEM_RESTORE_IN_PROGRESS'));
    expect(await screen.findByRole('alert')).toHaveTextContent(/^沒有做成，什麼都沒有改。.+/);
    expect(button).toHaveFocus();
  });

  it('那一件剛剛變了：說已經重新讀過，清單是新的', async () => {
    await open([page(COFFEE, MOVED), refused(404, 'RESOURCE_NOT_FOUND'), page(MOVED)]);
    press('收起來', cardOf('他每天喝三杯咖啡'));
    expect(await screen.findByRole('alert')).toHaveTextContent('這一件剛剛變了，已經重新讀過。');
    expect(screen.queryByText('他每天喝三杯咖啡')).not.toBeInTheDocument();
  });

  it('看不見的字元標出來', async () => {
    await open([page(note(part('a', '好\u202e的')))]);
    expect(screen.getAllByText('好\\u202e的')).toHaveLength(2); // 標題和那一句
  });
});

describe('SoulNotesDialog：讀不到和沒有記', () => {
  beforeEach(() => { vi.mocked(fetchTouka).mockReset(); });

  it('沒有記：說還沒有記下任何事，不說讀不到', async () => {
    await open([page()]);
    expect(screen.getByText('它還沒有記下任何事。')).toBeInTheDocument();
    expect(screen.queryByText(/現在讀不到/)).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /^全部的事/ })).not.toBeInTheDocument();
  });

  it('讀不到：說讀不到，不說沒有記；再試一次讀得到', async () => {
    await open([refused(500, 'PERSISTENCE_ERROR')]);
    expect(screen.getByRole('alert')).toHaveTextContent('現在讀不到。這不代表它沒有記。');
    expect(screen.queryByText('它還沒有記下任何事。')).not.toBeInTheDocument();
    vi.mocked(fetchTouka).mockResolvedValueOnce(answer(page(COFFEE)));
    press('再試一次');
    expect(await screen.findByRole('heading', { name: '他每天喝三杯咖啡' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('不是他的靈魂：用現有的「沒有權限」，不給再試一次', async () => {
    await open([refused(403, 'AUTH_PERMISSION_DENIED')]);
    expect(screen.getByRole('alert')).toHaveTextContent('沒有存取此資源的權限');
    expect(screen.queryByText(/現在讀不到/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '再試一次' })).not.toBeInTheDocument();
  });
});

describe('SoulNotesDialog：現在放在它眼前的', () => {
  beforeEach(() => { vi.mocked(fetchTouka).mockReset(); });

  it('預設收著；打開先說是寫給它看的，再放全文', async () => {
    await open([{ ...page(COFFEE), in_view_on: true, in_view_text: '# USER.md\n\n你的主人每天喝咖啡' }]);
    expect(screen.queryByText(/USER\.md/)).not.toBeInTheDocument();
    press('現在放在它眼前的');
    expect(screen.getByRole('button', { name: '現在放在它眼前的' })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/^這是寫給它看的/)).toBeInTheDocument();
    expect(screen.getByText(/USER\.md/)).toHaveTextContent('你的主人每天喝咖啡');
  });

  it.each([
    ['關著：說關著和在哪裡打開', false, /設定 → 滑動視窗/],
    ['打開了、還沒有東西', true, /^還沒有東西可以放。$/],
  ])('%s', async (_name, on, words) => {
    await open([{ ...page(), in_view_on: on }]);
    press('現在放在它眼前的');
    expect(screen.getByText(words)).toBeInTheDocument();
  });
});

describe('SoulNotesDialog：從灰字打開', () => {
  beforeEach(() => { vi.mocked(fetchTouka).mockReset(); });

  it('只列這一則動到的；改掉的那一句也對得上；收起來的不給看內容', async () => {
    await open([page(MOVED, COFFEE, JOB)], ['run1', 'job']);
    expect(screen.getByRole('heading', { name: '這一則回覆動到的' })).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 4 }).map(one => one.textContent)).toEqual(['晨跑的地方', AWAY]);
    expect(screen.queryByText('想離職')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '看內容' })).not.toBeInTheDocument();
    expect(screen.queryByText(/^沒列在這裡的/)).not.toBeInTheDocument(); // 都列了
    expect(screen.getByRole('button', { name: '放回' })).toBeInTheDocument();
  });

  it('有對不上的：說可能刪掉或看不到；「看它記得的全部」換成整頁，不重讀', async () => {
    await open([page(MOVED, COFFEE)], ['gone']);
    expect(screen.getByText('沒列在這裡的，可能已經刪掉或現在看不到。')).toBeInTheDocument();
    press('看它記得的全部');
    expect(screen.getByRole('heading', { name: '全部的事（2 件）' })).toBeInTheDocument();
    expect(screen.queryByText(/^沒列在這裡的/)).not.toBeInTheDocument();
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });
});

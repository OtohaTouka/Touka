/**
 * 「系統當時想起」的灰字（ADR-0385）：收合一行，點開看是哪幾則；按名稱只能打開那段對話。
 * 參數來自存檔（瀏覽器寫的樹）：壞掉的只少那一點，不能讓整段對話畫不出來。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { TurnNoticeList } from '../TurnNoticeList';

const handleSwitchSession = vi.fn();
let list: { sessions: { id: string; title: string }[]; listLoaded: boolean };
let activeSessionId: string;

vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId, handleSwitchSession }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => list }));

const DAY = 1_789_200_000_000; // 2026/9/12
const text = (key: string, options?: Record<string, unknown>) => i18n.t(`chat.turn_notice.${key}`, options);
const note = (params: unknown) => ({ kind: 'recalled', params }) as TurnNotice;
const one = { session_1: 'old', title_1: '週末', at_1: DAY, ref_1: '3fa9c1d2e4b5a697' };
const often = { word: '小滿', times: 47, first: DAY, last: DAY + 86_400_000 };
const show = (params: unknown) => render(<TurnNoticeList notices={[note(params)]} />);
const toggle = () => screen.getByRole('button', { expanded: false });

describe('RecalledNotice', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    list = { sessions: [{ id: 'old', title: '週末' }], listLoaded: true };
    activeSessionId = 'here';
  });

  it('starts as one quiet line, not a warning', () => {
    show({ count: 2, ...one, session_2: 'b', title_2: '看醫生', at_2: DAY });
    expect(toggle()).toHaveTextContent('想起了 2 則以前說過的話');
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument();
    expect(screen.queryByText('週末')).not.toBeInTheDocument();
  });

  it('opens to the day, the conversation and what it means, and opens that conversation', () => {
    show({ count: 1, ...one, ...often });
    const button = toggle();
    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
    const [first, last] = screen.getAllByRole('listitem');
    expect(first).toHaveTextContent('2026/9/12');
    expect(last).toHaveTextContent('以前提過「小滿」47 次');
    expect(last).toHaveTextContent('最早 2026/9/12、最近 2026/9/13');
    expect(screen.getByText(text('recalled_hint'))).toBeInTheDocument();
    fireEvent.click(within(first).getByRole('button', { name: '打開對話「週末」' }));
    expect(handleSwitchSession).toHaveBeenCalledWith('old');
  });

  it('lists all eight by the name each conversation has now, and counts what it lists', () => {
    const ids = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
    list = { sessions: ids.map(id => ({ id, title: `現在的${id}` })), listLoaded: true };
    show(Object.assign({ count: 9 }, ...ids.map((id, i) => ({
      [`session_${i + 1}`]: id, [`title_${i + 1}`]: `當時的${id}`, [`at_${i + 1}`]: DAY + i * 86_400_000,
    }))));
    expect(toggle()).toHaveTextContent('想起了 8 則以前說過的話');
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual(
      ids.map((id, i) => `2026/9/${12 + i}現在的${id}`));
  });

  it('says it is this conversation instead of a name that opens nothing', () => {
    activeSessionId = 'old';
    show({ count: 1, ...one });
    fireEvent.click(toggle());
    expect(screen.getByRole('listitem')).toHaveTextContent('2026/9/12這段對話較早的部分', { normalizeWhitespace: false });
    expect(screen.getAllByRole('button')).toHaveLength(1); // 只有收合的那顆
  });

  it('uses real buttons, so the keyboard reaches both', () => {
    show({ count: 1, ...one });
    toggle().focus();
    expect(toggle()).toHaveFocus();
    expect(toggle()).toHaveAttribute('type', 'button');
    fireEvent.click(toggle());
    const open = screen.getByRole('button', { name: '打開對話「週末」' });
    open.focus();
    expect(open).toHaveFocus();
  });

  it('says a conversation is gone only once the list is loaded', () => {
    list = { sessions: [], listLoaded: false };
    const { rerender } = show({ count: 1, ...one });
    fireEvent.click(toggle());
    expect(screen.getByRole('listitem')).toHaveTextContent('週末');
    expect(screen.getByRole('listitem')).not.toHaveTextContent(text('recalled_gone'));
    list = { sessions: [], listLoaded: true };
    rerender(<TurnNoticeList notices={[note({ count: 1, ...one })]} />);
    expect(screen.getByRole('listitem')).toHaveTextContent('週末（已刪除）');
    expect(screen.queryByRole('button', { name: /打開對話/ })).not.toBeInTheDocument();
  });

  it('never says zero messages when it was only a word he often mentions', () => {
    show({ count: 0, ...often });
    expect(toggle()).toHaveTextContent('想起以前常提到「小滿」');
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
  });

  it('says so when it was only something the soul had noted itself', () => {
    show({ count: 0, noted: 1, noted_1: DAY, ...often });
    expect(toggle()).toHaveTextContent('想起了自己記下的 1 件事');
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual([
      '2026/9/12 靈魂自己記下的事', '以前提過「小滿」47 次最早 2026/9/12、最近 2026/9/13']);
  });

  it('names the project, and lists what it noted after what he said', () => {
    list = { sessions: [{ id: 'old', title: '週末' }, { id: 'b', title: '看醫生' }], listLoaded: true };
    show({
      count: 2, ...one, project_1: '甲站', session_2: 'b', title_2: '看醫生', at_2: DAY, project_2: '',
      noted: 2, noted_1: DAY, noted_2: DAY + 86_400_000,
    });
    expect(toggle()).toHaveTextContent(/^想起了 2 則以前說過的話$/); // 收合時只寫一件
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual([
      '2026/9/12週末（專案「甲站」）', '2026/9/12看醫生',
      '2026/9/12 靈魂自己記下的事', '2026/9/13 靈魂自己記下的事']);
    expect(screen.getByRole('button', { name: '打開對話「週末」' })).toBeInTheDocument();
  });

  it.each([9e18, 0, -5])('still counts something it noted on a day it cannot read: %s', (at) => {
    show({ count: 0, noted: 1, noted_1: at });
    expect(toggle()).toHaveTextContent('想起了自己記下的 1 件事');
    fireEvent.click(toggle());
    expect(screen.getByRole('listitem')).toHaveTextContent(/^靈魂自己記下的事$/);
  });

  it('says both what it brought back and which days it looked through', () => {
    show({
      count: 1, ...one, noted: 1, noted_1: DAY, ...often,
      day_from: DAY - 5 * 86_400_000, day_to: DAY,
    });
    expect(toggle()).toHaveTextContent(/^想起了 1 則以前說過的話 · 翻了 2026\/9\/7～2026\/9\/12 的對話$/);
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual([
      '2026/9/12週末', '2026/9/12 靈魂自己記下的事', '以前提過「小滿」47 次最早 2026/9/12、最近 2026/9/13']);
  });

  it('writes one day once, and has nothing to list when it was only that day', () => {
    show({ count: 0, day_from: DAY, day_to: DAY + 3_600_000 });
    expect(toggle()).toHaveTextContent(/^翻了 2026\/9\/12 的對話$/);
    fireEvent.click(toggle());
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);
    expect(screen.getByText(text('recalled_hint'))).toBeInTheDocument();
  });

  it('says something it noted next to the day, and nothing extra for a word he often mentions', () => {
    show({ count: 0, noted: 1, noted_1: DAY, day_from: DAY, day_to: DAY });
    expect(toggle().textContent).toBe('想起了自己記下的 1 件事 · 翻了 2026/9/12 的對話');
    cleanup();
    show({ count: 0, ...often, day_from: DAY, day_to: DAY });
    expect(toggle().textContent).toBe('翻了 2026/9/12 的對話');
  });

  it.each([
    [{ day_from: '昨天', day_to: DAY }, '想起了 1 則以前說過的話 · 翻了 2026/9/12 的對話'],
    [{ day_from: 9e18, day_to: -5 }, '想起了 1 則以前說過的話'],
    [{ day_from: null }, '想起了 1 則以前說過的話'],
  ])('leaves out only the day it cannot read: %j', (days, line) => {
    show({ count: 1, ...one, ...days });
    expect(toggle()).toHaveTextContent(line);
    expect(toggle().textContent).toBe(line);
  });

  it('leaves out only the part it cannot read', () => {
    show({ count: 1, ...one, project_1: 7, noted: 'x', noted_1: '明天', noted_2: DAY });
    fireEvent.click(toggle());
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual([
      '2026/9/12週末', '2026/9/12 靈魂自己記下的事']);
  });

  it('counts in English too', async () => {
    await i18n.changeLanguage('en');
    try {
      show({ count: 1, ...one });
      expect(toggle()).toHaveTextContent('Brought back 1 earlier message');
      cleanup();
      show({ count: 0, noted: 1, noted_1: DAY });
      expect(toggle()).toHaveTextContent('Remembered 1 thing it had noted');
      cleanup();
      show({ count: 0, noted: 2, noted_1: DAY, noted_2: DAY });
      expect(toggle()).toHaveTextContent('Remembered 2 things it had noted');
      cleanup();
      show({ count: 0, day_from: DAY, day_to: DAY });
      expect(toggle()).toHaveTextContent('Looked through the conversations of 2026/9/12');
    } finally {
      await i18n.changeLanguage('zh-TW');
    }
  });

  it.each([
    ['nothing at all', undefined], ['text', 'x'], ['a list', [1]], ['empty', {}],
    ['only a count', { count: 4 }], ['ids that are not text', { count: 1, session_1: 7, title_1: 'x' }],
    ['only how many it noted', { count: 0, noted: 2 }], ['a day it noted that is not a number', { noted_1: '明天' }],
    ['a day that is not a number', { count: 0, day_from: '昨天', day_to: {} }],
    ['times that are not a number', { ...often, times: '47' }], ['a word that is not text', { ...often, word: 7 }],
  ])('draws nothing for params that are %s', (_name, params) => {
    show(params);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it.each([9e18, 1e15, -5, '明天', null, undefined])('leaves out a day it cannot read: %s', (at) => {
    show({ ...one, count: 'many', title_1: 5, at_1: at, word: '小滿', times: 9, first: at, last: at });
    fireEvent.click(toggle());
    const [first, last] = screen.getAllByRole('listitem');
    expect(first).toHaveTextContent(/^週末$/); // 名稱壞了用清單裡現在的
    expect(last).toHaveTextContent(/^以前提過「小滿」9 次$/);
  });

  it('keeps the old notices working next to it', () => {
    render(<TurnNoticeList notices={[
      note({ count: 1, ...one }), { kind: 'rounds_exhausted', params: { rounds: 3 } },
    ]} />);
    expect(screen.getByTestId('turn-warning-list').querySelectorAll('li')).toHaveLength(1);
    expect(toggle()).toHaveTextContent('想起了 1 則以前說過的話');
  });
});

/**
 * 回覆下面那一行小灰字（ADR-0403）：靈魂真的記下、改了、收起幾件；只寫件數，點開才去查是哪幾件。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import i18n from '@/lib/i18n';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { OwnNotesScope } from '../OwnNotesLine';
import { TurnNoticeList } from '../TurnNoticeList';

vi.mock('@/lib/connections', () => ({ getActiveProxyUrl: () => 'http://proxy.test', fetchTouka: vi.fn() }));
vi.mock('@/lib/providers/AgentProvider', () => ({ useAgents: () => ({ agents: [] }) }));

const did = (done: unknown, id: unknown, soul: unknown = 'Sumi') =>
  ({ kind: 'own_notes', params: { soul, done, id } }) as TurnNotice;
const line = () => screen.queryByTestId('own-notes-line');
/** 和聊天畫面一樣：視窗畫在訊息清單外面；`null`＝那一則捲出畫面，清單把它拿掉了。 */
const shown = (notices: TurnNotice[] | null) => (
  <OwnNotesScope><div data-virtuoso-scroller tabIndex={0}>{notices && <TurnNoticeList notices={notices} />}</div></OwnNotesScope>
);
const written = (...notices: TurnNotice[]) => { render(shown(notices)); return line()?.textContent; };
const OPEN = '看是哪幾件';

describe('OwnNotesLine', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset().mockResolvedValue(
      new Response(JSON.stringify({ in_view_on: false, in_view_text: '', notes: [{ id: 'a', ids: ['a'], title: '晨跑', away: false, parts: [] }] }), { status: 200 }));
  });

  it('一則回覆合成一行，照固定的順序寫；同一件算一次', () => {
    expect(written(did('away', 'c'), did('saved', 'a'), did('changed', 'd'), did('saved', 'b'), did('saved', 'a')))
      .toBe(`記下 2 件、更動 1 件、收起 1 件${OPEN}`);
    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument(); // 不是警告
  });

  it('過敏這種一直有效的被收起來，寫得比較明白；早就記得的也有一行', () => {
    expect(written(did('known', 'a'), did('away_always', 'b'), did('away', 'c')))
      .toBe(`收起 1 件、收起 1 件一直有效的事、早就記得 1 件${OPEN}`);
  });

  it('英文：只有一件和好幾件', async () => {
    await act(async () => { await i18n.changeLanguage('en'); });
    try {
      expect(written(did('away_always', 'b'), did('saved', 'a'))).toBe('Noted 1, Put away 1 standing noteSee which ones');
    } finally {
      await act(async () => { await i18n.changeLanguage('zh-TW'); });
    }
  });

  it.each([
    ['沒有動到筆記', []],
    ['以後才有的種類', [did('detached', 'a')]],
    ['存檔壞掉的', [did('saved', 7), did('saved', 'a', 3), { kind: 'own_notes' } as TurnNotice]],
  ])('%s：什麼都不畫', (_name, notices) => {
    written(...notices);
    expect(screen.queryByTestId('turn-notice-list')?.textContent ?? '').toBe('');
  });

  it('沒點開不去查；點開只查一次這個靈魂的；Esc 關掉，焦點回到那一行', async () => {
    written(did('saved', 'a'));
    expect(fetchTouka).not.toHaveBeenCalled();
    fireEvent.click(line()!);
    expect(await screen.findByRole('heading', { name: '這一則回覆動到的' })).toBeInTheDocument();
    expect(vi.mocked(fetchTouka).mock.calls.map(call => call[1])).toEqual(['/v1/ui/soul-notes/Sumi']);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await waitFor(() => expect(line()).toHaveFocus());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('點開之後那一則捲出畫面：視窗還在、不重讀；關掉時焦點交給訊息清單', async () => {
    const { rerender } = render(shown([did('saved', 'a')]));
    fireEvent.click(line()!);
    await screen.findByRole('heading', { name: '晨跑' });
    rerender(shown(null));
    expect(line()).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '晨跑' })).toBeInTheDocument();
    expect(fetchTouka).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await waitFor(() => expect(document.querySelector('[data-virtuoso-scroller]')).toHaveFocus());
  });
});

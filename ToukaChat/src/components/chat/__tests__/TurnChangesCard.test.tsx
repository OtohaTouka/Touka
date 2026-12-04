/**
 * ADR-0341 PR 3：回覆下方的回合卡片。列檔、+／− 行數、各種說明；點檔名用回合開始的 commit 與
 * 回合結束的內容編號開 diff；另一個 repo 與名稱不安全的不能點；形狀不對不畫。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { TurnChangesCard } from '../TurnChangesCard';

const opened: Array<Record<string, unknown>> = [];
vi.mock('@/components/git/DiffViewer', () => ({
  DiffViewer: (props: Record<string, unknown>) => {
    opened.push(props);
    return null;
  },
}));

const BASE = 'a'.repeat(40);
const HASH = 'b'.repeat(40);
const CARD = {
  project: 'p1', state: 'ok', base: BASE, head: 'c'.repeat(40), commits: 1,
  config_changed: false, truncated: false, approximate: false, unlisted: 0,
  files: [
    { path: 'game.js', change: 'modified', additions: 2, deletions: 1, hash: HASH },
    { path: '.env', change: 'added', additions: null, deletions: null, hash: null },
    { path: 'vendor/lib/', change: 'modified', additions: null, deletions: null, hash: null },
    { path: "'bad\\x01name'", change: 'unreadable', additions: null, deletions: null, hash: null },
    { path: 'evil\u202Etxt.js', change: 'deleted', additions: 0, deletions: 3, hash: null },
  ],
};

describe('TurnChangesCard', () => {
  beforeEach(async () => {
    opened.length = 0;
    await i18n.changeLanguage('zh-TW');
  });

  it('lists the files with their change and lines', () => {
    render(<TurnChangesCard changed={CARD} />);
    const card = screen.getByRole('region', { name: '這一回合改的檔' });
    expect(card).toHaveTextContent('這一回合改了 5 個檔');
    expect(card).toHaveTextContent('新增 1 個 commit');
    expect(screen.getByRole('button', { name: '看 game.js 的 diff' })).toHaveTextContent('修改game.js+2 −1');
    expect(screen.getByRole('button', { name: '看 .env 的 diff' })).not.toHaveTextContent('+');
    // 名稱照 git 畫面的規則跳脫：改變文字方向的字寫成跳脫碼
    expect(screen.getByRole('button', { name: '看 evil\\u202etxt.js 的 diff' })).toBeInTheDocument();
  });

  it('opens the diff from the commit the turn started on, expecting the content it ended with', () => {
    render(<TurnChangesCard changed={CARD} />);
    fireEvent.click(screen.getByRole('button', { name: '看 game.js 的 diff' }));
    expect(opened.at(-1)).toMatchObject({ projectId: 'p1', path: 'game.js', base: BASE, expect: HASH });
    fireEvent.click(screen.getByRole('button', { name: '看 evil\\u202etxt.js 的 diff' }));
    expect(opened.at(-1)).toMatchObject({ path: 'evil\u202Etxt.js', base: BASE, expect: null });
  });

  it('opens a file with no content details (hidden, too large) against HEAD', () => {
    // 隱藏檔的 diff 只收 HEAD：帶回合開始的 commit 會被拒絕，看不到「不顯示內容」
    render(<TurnChangesCard changed={CARD} />);
    fireEvent.click(screen.getByRole('button', { name: '看 .env 的 diff' }));
    expect(opened.at(-1)).toMatchObject({ projectId: 'p1', path: '.env', expect: null });
    expect(opened.at(-1)?.base).toBeUndefined();
  });

  it('lists the files but offers no diff when the card has no project', () => {
    render(<TurnChangesCard changed={{ ...CARD, project: null }} />);
    expect(screen.getByRole('region')).toHaveTextContent('game.js');
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('says HEAD moved when there is no new commit', () => {
    render(<TurnChangesCard changed={{ ...CARD, commits: 0 }} />);
    expect(screen.getByRole('region')).toHaveTextContent('HEAD 換了，但沒有新的 commit');
  });

  it('does not say HEAD moved when it did not', () => {
    render(<TurnChangesCard changed={{ ...CARD, commits: 0, head: BASE }} />);
    expect(screen.getByRole('region')).not.toHaveTextContent('HEAD 換了');
  });

  it('titles a card with only commits by its label, not "changed 0 files"', () => {
    render(<TurnChangesCard changed={{ ...CARD, files: [] }} />);
    const card = screen.getByRole('region', { name: '這一回合改的檔' });
    expect(card).toHaveTextContent('這一回合改的檔');
    expect(card).toHaveTextContent('新增 1 個 commit');
    expect(card).not.toHaveTextContent('改了 0');
  });

  it('says there were more files when the list was cut', () => {
    render(<TurnChangesCard changed={{ ...CARD, truncated: true }} />);
    expect(screen.getByRole('region')).toHaveTextContent('這一回合改了 5 個以上的檔');
  });

  it('does not offer a diff for another repo or an unsafe name', () => {
    render(<TurnChangesCard changed={CARD} />);
    expect(screen.getByText('另一個 repo')).toBeInTheDocument();
    expect(screen.getByText('不讀')).toBeInTheDocument();
    expect(screen.getAllByRole('button')).toHaveLength(3);
  });

  it.each([
    [{ commits: null }, '算不出這一回合新增了幾個 commit（例如改寫了歷史）'],
    [{ commits: 50 }, '新增 50 個以上的 commit'],
    [{ config_changed: true }, 'git 設定或忽略規則改了：可能有改動沒列出來'],
    [{ truncated: true }, '只列前 5 個檔'],
    [{ unlisted: 2 }, '另有 2 個名稱不安全或太長的項目沒列'],
    [{ approximate: true }, '這個 repo 有 Touka 不讀的設定'],
  ])('says what it could not see (%o)', (change, text) => {
    render(<TurnChangesCard changed={{ ...CARD, ...change }} />);
    expect(screen.getByRole('region')).toHaveTextContent(text);
  });

  it('says the turn was not compared instead of listing nothing', () => {
    render(<TurnChangesCard changed={{ ...CARD, state: 'busy', commits: null, files: [] }} />);
    const card = screen.getByRole('region', { name: '這一回合改的檔' });
    expect(card).toHaveTextContent('同時有好幾個回合在比對，這一回合沒有比對');
    expect(card).not.toHaveTextContent('改了');
  });

  it('says comparing failed instead of staying silent', () => {
    render(<TurnChangesCard changed={{ ...CARD, state: 'failed', commits: null, files: [] }} />);
    expect(screen.getByRole('region')).toHaveTextContent('比對時出了錯，這一回合沒有比對');
  });

  it('draws nothing for a stored card of the wrong shape', () => {
    const { container } = render(<TurnChangesCard changed={{ ...CARD, files: 'game.js' }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('reads in English too', async () => {
    await i18n.changeLanguage('en');
    render(<TurnChangesCard changed={{ ...CARD, files: CARD.files.slice(0, 1) }} />);
    expect(screen.getByRole('region', { name: 'Files changed this turn' })).toHaveTextContent('Changed 1 file this turn');
  });

  it.each([
    [1, '1 more item with an unsafe or over-long name is not listed'],
    [2, '2 more items with unsafe or over-long names are not listed'],
  ])('counts unlisted items in English (%i)', async (unlisted, text) => {
    await i18n.changeLanguage('en');
    render(<TurnChangesCard changed={{ ...CARD, unlisted }} />);
    expect(screen.getByRole('region')).toHaveTextContent(text);
  });
});

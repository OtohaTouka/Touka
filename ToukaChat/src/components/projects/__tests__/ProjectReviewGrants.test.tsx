/**
 * 專案側欄的授權清單（ADR-0357）：完整原話、審查員的理解、出處；刪之前要確認；沒有就不佔位置。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import { errorMsg } from '@/lib/error_handler';
import type { ReviewGrantView } from '@/lib/types';
import ProjectReviewGrants from '../ProjectReviewGrants';

const remove = vi.fn();
const handleSwitchSession = vi.fn();
let state: { grants: ReviewGrantView[]; failed: boolean; code?: 'AUTH_STEP_UP_REQUIRED' };

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/hooks/useProjectReviewGrants', () => ({
  useProjectReviewGrants: () => ({ ...state, remove }),
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ handleSwitchSession }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({ sessions: [{ id: 's1', title: '做遊戲' }] }),
}));

const T = 'projects.review_grants';
const text = (key: string, options?: Record<string, unknown>) => i18n.t(`${T}.${key}`, options);
const deleteButton = (index = 0) =>
  within(screen.getAllByRole('listitem')[index]).getByRole('button', { name: text('delete_named', { scope: '在這個專案跑 npm test' }) });
const grant = (changes: Partial<ReviewGrantView> = {}): ReviewGrantView => ({
  id: 'g1',
  quote: '以後 npm test\n不用問',
  scope_text: '在這個專案跑 npm test',
  session_only: false,
  source_session_id: 's1',
  created_at: 1_765_000_000_000,
  ...changes,
});

describe('ProjectReviewGrants', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    state = { grants: [grant()], failed: false };
  });

  it('沒有任何一筆 → 什麼都不顯示', () => {
    state = { grants: [], failed: false };
    const { container } = render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('讀不到 → 說讀不到', () => {
    state = { grants: [], failed: true };
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    expect(screen.getByText(text('load_failed'))).toBeInTheDocument();
  });

  it('讀不到而且有原因（例如要先完成本人驗證）→ 一起說', () => {
    state = { grants: [], failed: true, code: 'AUTH_STEP_UP_REQUIRED' };
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    expect(screen.getByRole('region')).toHaveTextContent(errorMsg('AUTH_STEP_UP_REQUIRED'));
  });

  it('每一筆：完整原話、標明是審查員的理解、有效範圍、出處', () => {
    const long = '字'.repeat(1000);
    state.grants = [grant({ quote: long }), grant({ id: 'g2', session_only: true, source_session_id: 'gone' })];
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    const [first, second] = screen.getAllByRole('listitem');
    expect(within(first).getByText(long)).toBeInTheDocument();
    expect(first).toHaveTextContent(text('understood_as'));
    expect(first).toHaveTextContent('在這個專案跑 npm test');
    expect(first).toHaveTextContent(text('whole_project'));
    expect(second).toHaveTextContent(text('this_session_only'));
    // 出處：還在清單裡的對話可以點過去，不在的只說明
    fireEvent.click(within(first).getByRole('button', { name: text('open_source', { title: '做遊戲' }) }));
    expect(handleSwitchSession).toHaveBeenCalledWith('s1');
    expect(second).toHaveTextContent(text('source_gone'));
  });

  it('看不見的字元標出來；表情符號用的照留', () => {
    state.grants = [grant({ quote: '只有\u200btest\u3164 ❤\ufe0f', scope_text: '範圍\u202e' })];
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    const item = screen.getByRole('listitem');
    expect(item.textContent).not.toMatch(/[\u200b\u202e]/);
    expect(item).toHaveTextContent('\\u200b');
    expect(item).toHaveTextContent('\\u3164'); // 韓文填充字：看起來就是空白
    expect(item).toHaveTextContent('\\u202e');
    expect(item).toHaveTextContent('❤\ufe0f');
  });

  it.each([' ', '\t', '\u3000', '\u00a0'])('貼上的一長串空行（含 %j）縮成一行，後面的字不會被推到看不見', (blank) => {
    state.grants = [grant({ quote: `看日誌${`\n${blank}\n`.repeat(30)}以後都不用問` })];
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    expect(screen.getByRole('listitem').querySelector('blockquote')?.textContent).toBe('看日誌\n\n以後都不用問');
  });

  it('確認視窗寫出範圍：兩筆原話一樣時分得出是哪一筆', () => {
    state.grants = [grant(), grant({ id: 'g2', scope_text: '推到 GitHub', session_only: true })];
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(screen.getByRole('button', { name: text('delete_named', { scope: '推到 GitHub' }) }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('推到 GitHub');
    expect(dialog).toHaveTextContent(text('this_session_only'));
  });

  it('視窗開著時那一筆不見了 → 視窗跟著關，之後也不會自己跳出來', () => {
    const { rerender } = render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(deleteButton());
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    state.grants = [];
    rerender(<ProjectReviewGrants projectId="p1" refresh={1} />);
    state.grants = [grant()];
    rerender(<ProjectReviewGrants projectId="p1" refresh={2} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('刪除送出去還沒回來時不能再按一次', async () => {
    remove.mockReturnValueOnce(new Promise(() => {}));
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(deleteButton());
    fireEvent.click(screen.getByRole('button', { name: text('confirm') }));
    await waitFor(() => expect(deleteButton()).toHaveAttribute('aria-disabled', 'true'));
    fireEvent.click(deleteButton());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(remove).toHaveBeenCalledTimes(1);
  });

  it('按刪除先問；取消就不刪', () => {
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(deleteButton());
    const dialog = screen.getByRole('dialog', { name: text('confirm_title') });
    expect(dialog).toHaveTextContent('以後 npm test');
    fireEvent.click(within(dialog).getByRole('button', { name: text('keep') }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();
  });

  it('確認 → 關掉視窗、刪那一筆、說刪掉了；焦點不掉到頁面最前面', async () => {
    let finish: (result: { ok: boolean }) => void = () => {};
    remove.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    state.grants = [grant({ id: 'g0' }), grant()];
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(deleteButton(1));
    fireEvent.click(screen.getByRole('button', { name: text('confirm') }));
    await waitFor(() => expect(deleteButton(1)).toHaveFocus());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
    finish({ ok: true });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(text('deleted')));
    expect(remove).toHaveBeenCalledTimes(1);
    expect(remove).toHaveBeenCalledWith('g1');
    expect(screen.getByRole('heading', { name: text('title') })).toHaveFocus();
  });

  it.each([
    [{ ok: false, code: 'AUTH_PERMISSION_DENIED' }, () => errorMsg('AUTH_PERMISSION_DENIED')],
    [{ ok: false }, () => text('delete_failed')],
  ])('刪不掉 → 說原因', async (result, message) => {
    remove.mockResolvedValueOnce(result);
    render(<ProjectReviewGrants projectId="p1" refresh={0} />);
    fireEvent.click(deleteButton());
    fireEvent.click(screen.getByRole('button', { name: text('confirm') }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message()));
    expect(deleteButton()).toHaveFocus();
    expect(toast.success).not.toHaveBeenCalled();
  });
});

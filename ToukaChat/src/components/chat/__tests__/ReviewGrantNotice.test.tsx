/**
 * 審查員記下或取消授權的提示（ADR-0357）：提示只存前 300 字，展開才去清單取完整原話、可以直接刪。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { errorMsg } from '@/lib/error_handler';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import type { ReviewGrantView } from '@/lib/types';
import { TurnNoticeList } from '../TurnNoticeList';

const remove = vi.fn();
const asked = vi.fn();
let state: { grants: ReviewGrantView[]; ready: boolean; failed: boolean; denied?: true; code?: 'SYSTEM_RESTORE_IN_PROGRESS' };

vi.mock('@/hooks/useProjectReviewGrants', () => ({
  useProjectReviewGrants: (...args: unknown[]) => { asked(...args); return { ...state, remove }; },
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ handleSwitchSession: vi.fn() }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: [] }) }));

const text = (key: string, options?: Record<string, unknown>) => i18n.t(`chat.turn_notice.${key}`, options);
const notice = (kind: 'review_grant_created' | 'review_grant_revoked', params = {}): TurnNotice => ({
  kind,
  params: { project_id: 'p 1', grant_id: 'g1', scope: '在這個專案跑 npm test', quote: '以後 npm test 不用問', quote_cut: 0, ...params },
});
const stored = (id: string): ReviewGrantView => ({
  id, quote: `${id} 的完整原話`, scope_text: '範圍', session_only: false, source_session_id: 's1', created_at: 1,
});
const open = () => fireEvent.click(screen.getByRole('button', { name: text('review_grant_open') }));

describe('ReviewGrantNotice', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    remove.mockResolvedValue({ ok: true });
    state = { grants: [stored('g0'), stored('g1')], ready: true, failed: false };
  });

  it('記下：說記了什麼、依據哪句話；不是警告', () => {
    render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    expect(screen.getByText(text('review_grant_created', { scope: '在這個專案跑 npm test' }))).toBeInTheDocument();
    expect(screen.getByText(text('review_grant_quote', { quote: '以後 npm test 不用問' }))).toBeInTheDocument();
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument();
    expect(asked).not.toHaveBeenCalled(); // 沒展開就不去讀
  });

  it('展開 → 去那個專案的清單取完整原話，能直接刪', () => {
    render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    open();
    expect(asked).toHaveBeenCalledWith('p 1', 0);
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
    expect(screen.getByText('g1 的完整原話')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('projects.review_grants.delete_named', { scope: '範圍' }) }));
    fireEvent.click(screen.getByRole('button', { name: i18n.t('projects.review_grants.confirm') }));
    expect(remove).toHaveBeenCalledWith('g1');
  });

  it('刪掉之後焦點回到展開的按鈕', async () => {
    render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    open();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('projects.review_grants.delete_named', { scope: '範圍' }) }));
    fireEvent.click(screen.getByRole('button', { name: i18n.t('projects.review_grants.confirm') }));
    await waitFor(() => expect(screen.getByRole('button', { name: text('review_grant_open') })).toHaveFocus());
  });

  it('清單裡已經沒有 → 說已經刪除；還在讀的時候先不說', () => {
    state = { grants: [], ready: false, failed: false };
    const { rerender } = render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    open();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    state = { grants: [stored('g0')], ready: true, failed: false };
    rerender(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    expect(screen.getByRole('status')).toHaveTextContent(text('review_grant_gone'));
  });

  it('讀不到 → 說讀不到與原因，不說成已經刪除', () => {
    state = { grants: [], ready: true, failed: true, code: 'SYSTEM_RESTORE_IN_PROGRESS' };
    render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    open();
    expect(screen.getByRole('status')).toHaveTextContent(text('review_grant_unreadable'));
    expect(screen.getByRole('status')).toHaveTextContent(errorMsg('SYSTEM_RESTORE_IN_PROGRESS'));
  });

  it('沒有權限看清單 → 照實說，不說成已經刪除', () => {
    state = { grants: [], ready: true, failed: false, denied: true };
    render(<TurnNoticeList notices={[notice('review_grant_created')]} />);
    open();
    expect(screen.getByRole('status')).toHaveTextContent(text('review_grant_denied'));
  });

  it('取消：只說明，沒有東西可以展開', () => {
    render(<TurnNoticeList notices={[notice('review_grant_revoked')]} />);
    expect(screen.getByText(text('review_grant_revoked', { scope: '在這個專案跑 npm test' }))).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('原話太長會說後面還有；看不見的字標出來', () => {
    render(<TurnNoticeList notices={[notice('review_grant_created', { quote: '以後\u200b不用問', quote_cut: 1 })]} />);
    const list = screen.getByTestId('turn-notice-list');
    expect(list).toHaveTextContent(text('review_grant_cut'));
    expect(list).toHaveTextContent('\\u200b');
  });
});

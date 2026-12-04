/**
 * 專案側欄的 git 區塊（ADR-0341 PR 2）：分支、最近的 commit、檔案分組、點檔名開 diff、
 * 推到 main 的提醒、讀不了與忙碌時的說明。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { GitStatusView } from '@/lib/types';
import GitPanel from '../GitPanel';

const refresh = vi.fn();
let state: { status: GitStatusView | null; loading: boolean; busy: boolean; failed: boolean };
const opened: Array<string | null> = [];

vi.mock('@/hooks/useProjectGit', () => ({
  useTurnEndKey: () => 0,
  useProjectGitStatus: () => ({ ...state, refresh }),
}));
vi.mock('@/components/git/DiffViewer', () => ({
  DiffViewer: ({ path }: { path: string | null }) => {
    opened.push(path);
    return null;
  },
}));

const STATUS: GitStatusView = {
  state: 'ok', branch: 'feature', detached: null, head: null, worktrees: [], push_to_main: false,
  recent_commits: [{ id: 'a'.repeat(40), short: 'aaaaaaa', subject: 'first\u202Etxt', time: 1_700_000_000, author: 't' }],
  counts: { staged: 1, unstaged: 2, untracked: 1, conflicts: 1 },
  files: [
    { path: 'both.js', staged: 'M', worktree: 'M' },
    { path: 'clash.js', staged: 'U', worktree: 'U' },
    { path: 'new\n.js', staged: '?', worktree: '?' },
    { path: 'newdir/', staged: '?', worktree: '?' },
  ],
  truncated: false, approximate: false, untracked_listed: true,
};

describe('GitPanel', () => {
  beforeEach(() => {
    refresh.mockReset();
    opened.length = 0;
    state = { status: STATUS, loading: false, busy: false, failed: false };
  });

  it('分支、commit 與檔案分組；commit 訊息與檔名跳脫', () => {
    render(<GitPanel projectId="p" />);
    expect(screen.getByText(i18n.t('git.branch', { branch: 'feature' }))).toBeInTheDocument();
    expect(screen.getByText('first\\u202etxt')).toBeInTheDocument();
    for (const [group, count] of [['conflicts', 1], ['staged', 1], ['unstaged', 1], ['untracked', 2]] as const) {
      expect(screen.getByText(`${i18n.t(`git.group.${group}`)} (${count})`)).toBeInTheDocument();
    }
    expect(screen.getAllByRole('button', { name: i18n.t('git.open_diff', { path: 'both.js' }) })).toHaveLength(2);
    expect(screen.getByRole('button', { name: i18n.t('git.open_diff', { path: 'new\\u000a.js' }) })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: i18n.t('git.open_diff', { path: 'newdir/' }) })).toBeNull();
  });

  it('讀得到時也一定說：自己打 git 會照 repo 的設定執行程式', () => {
    render(<GitPanel projectId="p" />);
    expect(screen.getByText(i18n.t('git.run_warning'))).toBeInTheDocument();
  });

  it('點檔名用原本的路徑開 diff', () => {
    render(<GitPanel projectId="p" />);
    fireEvent.click(screen.getByRole('button', { name: i18n.t('git.open_diff', { path: 'new\\u000a.js' }) }));
    expect(opened.at(-1)).toBe('new\n.js');
  });

  it('推到 main 的提醒、可能不準、新檔沒列、只列一部分', () => {
    state.status = { ...STATUS, push_to_main: true, approximate: true, untracked_listed: false, truncated: true };
    render(<GitPanel projectId="p" />);
    expect(screen.getByRole('note').textContent).toBe(i18n.t('git.push_to_main'));
    expect(screen.getByText(i18n.t('git.approximate'))).toBeInTheDocument();
    expect(screen.getByText(i18n.t('git.untracked_not_listed'))).toBeInTheDocument();
    expect(screen.getByText(i18n.t('git.truncated', { count: 4 }))).toBeInTheDocument();
  });

  it('沒在分支上時寫短編號', () => {
    state.status = { ...STATUS, branch: null, detached: 'b'.repeat(40) };
    render(<GitPanel projectId="p" />);
    expect(screen.getByText(i18n.t('git.detached', { commit: 'bbbbbbb' }))).toBeInTheDocument();
  });

  it.each([
    ['no_git', null, 'git.state.no_git', false],
    ['too_large', 'git_zone', 'git.state.git_zone', true],
    ['outside', 'gitdir_outside', 'git.state.outside', true],
    ['unsupported', 'config', 'git.state.unsupported', true],
  ])('讀不了（%s／%s）照狀態說明；沒有 git 以外的都說看不出 push 會推到哪裡', (s, reason, key, unknown) => {
    state.status = { ...STATUS, state: s, reason };
    render(<GitPanel projectId="p" />);
    expect(screen.getByText(i18n.t(key))).toBeInTheDocument();
    expect(screen.queryByText(i18n.t('git.changes'))).toBeNull();
    expect(screen.queryByText(i18n.t('git.push_unknown')) !== null).toBe(unknown);
    // 自己在資料夾打 git 會照 repo 的設定執行程式：一律說（沒有 git 時上層資料夾也可能有）
    expect(screen.getByText(i18n.t('git.run_warning'))).toBeInTheDocument();
  });

  it('忙碌時說忙碌、照樣顯示舊的；按重新整理', () => {
    state.busy = true;
    render(<GitPanel projectId="p" />);
    expect(screen.getByRole('status').textContent).toBe(i18n.t('error.project.git_busy'));
    expect(screen.getByText(i18n.t('git.branch', { branch: 'feature' }))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('git.refresh') }));
    expect(refresh).toHaveBeenCalled();
  });

  it('讀不到又沒有舊的結果時說讀不到', () => {
    state = { status: null, loading: false, busy: false, failed: true };
    render(<GitPanel projectId="p" />);
    expect(screen.getByRole('alert').textContent).toBe(i18n.t('git.failed'));
    expect(screen.getByText(i18n.t('git.run_warning'))).toBeInTheDocument();
  });

  it('第一次讀就忙碌時也說：自己打 git 會照 repo 的設定執行程式', () => {
    state = { status: null, loading: false, busy: true, failed: false };
    render(<GitPanel projectId="p" />);
    expect(screen.getByText(i18n.t('git.run_warning'))).toBeInTheDocument();
  });
});

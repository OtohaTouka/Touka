/**
 * 對話上方的「專案名・分支」（ADR-0341 PR 2）：沒綁專案不顯示；沒有 git 只寫專案名；
 * worktree 標記與推到 main 的提醒；名稱跳脫。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { GitHeadView } from '@/lib/types';
import { ProjectBranchChip } from '../ProjectBranchChip';

let head: GitHeadView | null;
let projectId: string | null;
const seen: Array<string | null> = [];

vi.mock('@/hooks/useProjectGit', () => ({
  useTurnEndKey: () => 0,
  useProjectGitHead: (id: string | null) => {
    seen.push(id);
    return head;
  },
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: 's1' }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({ sessions: [{ id: 's1', project_id: projectId }] }),
}));
vi.mock('@/lib/providers/ProjectProvider', () => ({
  useProjects: () => ({ projects: [{ id: 'p1', name: '方塊\u202E遊戲' }] }),
}));

const OK: GitHeadView = { state: 'ok', branch: 'feature', detached: null, head: null, worktrees: [], push_to_main: false };

describe('ProjectBranchChip', () => {
  beforeEach(() => {
    head = OK;
    projectId = 'p1';
    seen.length = 0;
  });

  it('沒綁專案不顯示', () => {
    projectId = null;
    const { container } = render(<ProjectBranchChip />);
    expect(container).toBeEmptyDOMElement();
    expect(seen).toEqual([null]);
  });

  it('專案名・分支；名稱跳脫', () => {
    render(<ProjectBranchChip />);
    const label = i18n.t('git.chip_label', { project: '方塊\\u202e遊戲', branch: 'feature' });
    expect(screen.getByRole('status', { name: label })).toBeInTheDocument();
    expect(screen.getByText('・feature')).toBeInTheDocument();
    expect(seen).toEqual(['p1']);
  });

  it('沒有 git 時只寫專案名', () => {
    head = { ...OK, state: 'no_git', branch: null };
    render(<ProjectBranchChip />);
    const label = i18n.t('git.chip_label_no_branch', { project: '方塊\\u202e遊戲' });
    expect(screen.getByRole('status', { name: label })).toBeInTheDocument();
  });

  it('沒在分支上時寫短編號', () => {
    head = { ...OK, branch: null, detached: 'c'.repeat(40) };
    render(<ProjectBranchChip />);
    expect(screen.getByText('・ccccccc')).toBeInTheDocument();
  });

  it('另外開了 worktree：小標記，滑過去看名稱與分支', () => {
    head = { ...OK, worktrees: [{ name: 'wt1', branch: 'x', path: '/p/wt1' }, { name: 'wt2', branch: null, path: '/p/wt2' }] };
    render(<ProjectBranchChip />);
    const marker = screen.getByLabelText(i18n.t('git.worktrees', { count: 2 }));
    expect(marker.getAttribute('title')).toBe(
      [i18n.t('git.worktree_item', { name: 'wt1', branch: 'x' }), i18n.t('git.worktree_detached', { name: 'wt2' })].join('\n'),
    );
  });

  it('設定會推到 main 時有提醒', () => {
    head = { ...OK, push_to_main: true };
    render(<ProjectBranchChip />);
    expect(screen.getByLabelText(i18n.t('git.push_to_main'))).toBeInTheDocument();
  });
});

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
let onComputer: boolean;
let owner: string | undefined;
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
  useProjects: () => ({ projects: [{ id: 'p1', name: '方塊\u202E遊戲', on_computer: onComputer, owned_by: owner }] }),
}));

const OK: GitHeadView = { state: 'ok', branch: 'feature', detached: null, head: null, worktrees: [], push_to_main: false };

describe('ProjectBranchChip', () => {
  beforeEach(() => {
    head = OK;
    projectId = 'p1';
    onComputer = false;
    owner = undefined;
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

  it('分支名連表情符號的選擇符也跳脫（看起來和 main 一樣的分支）', () => {
    head = { ...OK, branch: `main${String.fromCodePoint(0xfe0f)}` };
    render(<ProjectBranchChip />);
    expect(screen.getByText('・main\\ufe0f')).toBeInTheDocument();
  });

  it('資料夾在電腦上：不問 git，寫「在電腦上」（ADR-0378）', () => {
    onComputer = true;
    owner = 'you';
    head = null;
    render(<ProjectBranchChip />);
    const label = i18n.t('git.chip_label_no_branch', { project: '方塊\\u202e遊戲' });
    const chip = screen.getByRole('status', { name: [label, i18n.t('git.on_computer')].join(i18n.t('git.label_separator')) });
    expect(chip).toHaveTextContent(i18n.t('git.on_computer'));
    expect(seen).toEqual([null]);
  });

  it('不知道資料夾在哪裡（沒有主人的）：不說在電腦上，也不問 git', () => {
    onComputer = true;
    owner = 'nobody';
    head = null;
    render(<ProjectBranchChip />);
    expect(screen.getByRole('status', { name: i18n.t('git.chip_label_no_branch', { project: '方塊\\u202e遊戲' }) })).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(i18n.t('git.on_computer')))).not.toBeInTheDocument();
    expect(seen).toEqual([null]);
  });

  it('沒有 git 時只寫專案名', () => {
    head = { ...OK, state: 'no_git', branch: null };
    render(<ProjectBranchChip />);
    const label = i18n.t('git.chip_label_no_branch', { project: '方塊\\u202e遊戲' });
    expect(screen.getByRole('status', { name: label })).toBeInTheDocument();
  });

  it('讀不了時多一個問號，報讀器讀得到看不出 push 會推到哪裡；沒有 git 時不加', () => {
    head = { ...OK, state: 'too_large', branch: null };
    const { unmount } = render(<ProjectBranchChip />);
    expect(screen.getByTitle(i18n.t('git.push_unknown'))).toBeInTheDocument();
    expect(screen.getByRole('status').getAttribute('aria-label')).toContain(i18n.t('git.push_unknown'));
    unmount();
    head = { ...OK, state: 'no_git', branch: null };
    render(<ProjectBranchChip />);
    expect(screen.queryByTitle(i18n.t('git.push_unknown'))).toBeNull();
  });

  it('沒在分支上時寫短編號', () => {
    head = { ...OK, branch: null, detached: 'c'.repeat(40) };
    render(<ProjectBranchChip />);
    expect(screen.getByText('・ccccccc')).toBeInTheDocument();
  });

  it('另外開了 worktree：小標記（滑過去看名稱與分支），報讀器讀得到數量', () => {
    head = { ...OK, worktrees: [{ name: 'wt1', branch: 'x', path: '/p/wt1' }, { name: 'wt2', branch: null, path: '/p/wt2' }] };
    render(<ProjectBranchChip />);
    const items = [i18n.t('git.worktree_item', { name: 'wt1', branch: 'x' }), i18n.t('git.worktree_detached', { name: 'wt2' })];
    expect(document.querySelector('[title*="wt1"]')?.getAttribute('title')).toBe(items.join('\n'));
    expect(screen.getByRole('status').getAttribute('aria-label')).toContain(i18n.t('git.worktrees', { count: 2 }));
  });

  it('設定會推到 main 時有提醒，報讀器也讀得到', () => {
    head = { ...OK, push_to_main: true };
    render(<ProjectBranchChip />);
    expect(screen.getByTitle(i18n.t('git.push_to_main'))).toBeInTheDocument();
    expect(screen.getByRole('status').getAttribute('aria-label')).toContain(i18n.t('git.push_to_main'));
  });
});

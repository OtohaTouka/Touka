/**
 * 右欄的任務清單完整版（ADR-0343 PR 4）：完整欄位、0 步不算百分比、已拿掉的步驟、產出路徑只是文字、
 * 沒有清單／讀取中／讀不到可重試、打開時讀、看到比完整版新的事件時再讀。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import {
  applyTaskListEvent, applyTaskListView, clearTaskLists, setTaskListFailed, setTaskListLoading, taskListVersion,
} from '@/lib/chat/taskListStore';
import type { TaskListView } from '@/lib/types';
import { loadTaskList } from '@/hooks/useTaskList';
import TaskListPanel from '../TaskListPanel';

vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: 's1' }) }));
vi.mock('@/hooks/useTaskList', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/hooks/useTaskList')>()),
  loadTaskList: vi.fn(async () => {}),
}));

type ViewStep = TaskListView['tasks'][number];
const viewStep = (id: string, extra: Partial<ViewStep> = {}): ViewStep => ({
  id, description: `step ${id}`, status: 'TODO', reason: null, dependencies: [], review_required: false,
  review_status: null, verification_cmd: null, test_log: null, blocker_detail: null,
  artifact_ref: null, artifact_refs: [], ...extra,
});
const VIEW: TaskListView = {
  goal: 'Ship the feature', status: 'DOING', updated_at: 5, removed_count: 1, final_verdict: 'looks good',
  tasks: [
    viewStep('t1', { status: 'DONE', test_log: '12 passed', verification_cmd: 'pytest -q', artifact_ref: 'out/report.md' }),
    viewStep('t2', {
      status: 'BLOCKED', reason: 'needs key', blocker_detail: 'needs the API key from the owner',
      dependencies: ['t1'], review_required: true, review_status: 'REVISING',
      artifact_refs: ['javascript:alert(1)', 'docs/a.md'],
    }),
  ],
  removed_tasks: [{ id: 'r1', description: 'dropped step', removed_at: 1 }],
};

const show = (view: TaskListView | null) => applyTaskListView('s1', view, taskListVersion('s1'));

describe('TaskListPanel', () => {
  beforeEach(() => {
    clearTaskLists();
    vi.mocked(loadTaskList).mockClear();
  });

  it('打開時讀這段對話的完整版', () => {
    render(<TaskListPanel />);
    expect(loadTaskList).toHaveBeenCalledWith('s1');
  });

  it('顯示目標、進度、驗收結論與每步的完整欄位', () => {
    show(VIEW);
    render(<TaskListPanel />);
    expect(screen.getByText('Ship the feature')).toBeTruthy();
    expect(screen.getByText(i18n.t('task_list.panel.progress', { done: 1, total: 2 }))).toBeTruthy();
    expect(screen.getByText('looks good')).toBeTruthy();
    expect(screen.getByText('needs the API key from the owner')).toBeTruthy();
    expect(screen.getByText(i18n.t('task_list.step.dependencies', { ids: 't1' }))).toBeTruthy();
    const revising = i18n.t('task_list.review.REVISING');
    expect(revising).not.toBe('task_list.review.REVISING');
    expect(screen.getByText(i18n.t('task_list.step.review_status', { status: revising }))).toBeTruthy();
    expect(screen.getByText('pytest -q')).toBeTruthy();
    expect(screen.getByRole('progressbar')).toBeTruthy();
  });

  it('測試紀錄預設收起，按了才看得到', () => {
    show(VIEW);
    render(<TaskListPanel />);
    expect(screen.queryByText('12 passed')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.step.show_test_log') }));
    expect(screen.getByText('12 passed')).toBeTruthy();
  });

  it('產出路徑只是文字：沒有連結，javascript: 也只是字', () => {
    show(VIEW);
    const { container } = render(<TaskListPanel />);
    expect(screen.getByText('out/report.md')).toBeTruthy();
    expect(screen.getByText('javascript:alert(1)')).toBeTruthy();
    expect(screen.getByText('docs/a.md')).toBeTruthy();
    expect(container.querySelector('a')).toBeNull();
  });

  it('已拿掉的步驟', () => {
    show(VIEW);
    render(<TaskListPanel />);
    expect(screen.getByText(i18n.t('task_list.removed.title', { count: 1 }))).toBeTruthy();
    expect(screen.getByText('dropped step')).toBeTruthy();
  });

  it('0 步：沒有 NaN、不畫進度條', () => {
    show({ ...VIEW, tasks: [], removed_count: 0, removed_tasks: [], final_verdict: null });
    const { container } = render(<TaskListPanel />);
    expect(container.textContent).not.toContain('NaN');
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByText(i18n.t('task_list.panel.progress', { done: 0, total: 0 }))).toBeTruthy();
  });

  it('沒有清單', () => {
    show(null);
    render(<TaskListPanel />);
    expect(screen.getByText(i18n.t('task_list.panel.empty_title'))).toBeTruthy();
  });

  it('讀取中', () => {
    setTaskListLoading('s1', true);
    render(<TaskListPanel />);
    expect(screen.getByText(i18n.t('task_list.panel.loading'))).toBeTruthy();
  });

  it('讀不到可以重試', () => {
    setTaskListFailed('s1');
    render(<TaskListPanel />);
    vi.mocked(loadTaskList).mockClear();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.panel.retry') }));
    expect(loadTaskList).toHaveBeenCalledWith('s1');
  });

  it('收到比完整版新的事件時再讀一次（精簡版沒有審查狀態與產出）', () => {
    show(VIEW);
    render(<TaskListPanel />);
    vi.mocked(loadTaskList).mockClear();
    act(() => applyTaskListEvent('s1', { ...VIEW, updated_at: 9 }));
    expect(loadTaskList).toHaveBeenCalledWith('s1');
  });
});

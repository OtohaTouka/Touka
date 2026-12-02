/**
 * 最新訊息下面的任務清單（ADR-0343 PR 4）：收合一行、展開逐步列、狀態圖示與原因、超過 8 列可捲動、
 * 展開狀態在重新掛上後還在、做完的只在你下一則訊息前顯示、「看完整版」打開右欄、清單文字當純文字。
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { useArtifacts } from '@/hooks/useArtifacts';
import {
  applyTaskListEvent, applyTaskListView, clearTaskLists, taskListVersion, useTaskLists,
} from '@/lib/chat/taskListStore';
import type { TaskListSummary, TaskListView } from '@/lib/types';
import { TaskListDock } from '../TaskListDock';

type Step = TaskListSummary['tasks'][number];
const step = (id: string, status: Step['status'], description = `step ${id}`, reason: string | null = null): Step => ({
  id, description, status, reason,
});
const board = (tasks: Step[], status: TaskListSummary['status'] = 'DOING', updated_at = 1): TaskListSummary => ({
  goal: 'goal', status, updated_at, removed_count: 0, tasks,
});
const TASKS = [step('t1', 'DONE'), step('t2', 'DOING', 'second'), step('t3', 'TODO')];

const summaryLine = () => screen.getByText(i18n.t('task_list.dock.summary_now', { done: 1, total: 3, step: 'second' }));
const toggle = () => screen.getByRole('button', { name: /task_list|任務清單|Tasks/i });

describe('TaskListDock', () => {
  beforeEach(() => {
    clearTaskLists();
    useArtifacts.setState({ isOpen: false, activeTab: 'system', isManuallyClosed: false });
  });

  it('沒有清單時什麼都不畫', () => {
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(container.innerHTML).toBe('');
  });

  it('收合那一行：做完幾步、正在做哪一步；有 aria-live', () => {
    applyTaskListEvent('s1', board(TASKS));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(summaryLine().closest('[aria-live="polite"]')).not.toBeNull();
  });

  it('沒做完預設展開；收合後重新掛上仍是收合', () => {
    applyTaskListEvent('s1', board(TASKS));
    const first = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByText('step t3')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.dock.collapse') }));
    expect(screen.queryByText('step t3')).toBeNull();
    first.unmount();
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.queryByText('step t3')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.dock.expand') }));
    expect(screen.getByText('step t3')).toBeTruthy();
  });

  it('每步的狀態有字；卡住、失敗附原因', () => {
    applyTaskListEvent('s1', board([
      step('t1', 'BLOCKED', 'waiting', 'needs the key'),
      step('t2', 'FAILED', 'broken', 'tests fail'),
    ]));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByText('needs the key')).toBeTruthy();
    expect(screen.getByText('tests fail')).toBeTruthy();
    expect(screen.getByTitle(i18n.t('task_list.status.BLOCKED'))).toBeTruthy();
    expect(screen.getByTitle(i18n.t('task_list.status.FAILED'))).toBeTruthy();
  });

  it('超過 8 列可以捲動', () => {
    const many = Array.from({ length: 9 }, (_, i) => step(`t${i}`, 'TODO'));
    applyTaskListEvent('s1', board(many));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByRole('list').className).toContain('overflow-y-auto');
  });

  it('8 步以內也有高度上限（描述裡大量換行時不把對話推走）', () => {
    const tall = Array.from({ length: 8 }, (_, i) => step(`t${i}`, 'TODO', 'line\n'.repeat(250)));
    applyTaskListEvent('s1', board(tall));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByRole('list').className).toContain('max-h-64');
    expect(screen.getByRole('list').className).toContain('overflow-y-auto');
  });

  it('0 步：不畫空的清單', () => {
    applyTaskListEvent('s1', board([]));
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(container.innerHTML).not.toBe('');
    expect(container.querySelector('ol')).toBeNull();
  });

  it('不認得的步驟狀態：用後備圖示，照原文標示，不讓整列壞掉', () => {
    const odd = ['WEIRD', 'constructor'] as unknown as Step['status'][];
    applyTaskListEvent('s1', board(odd.map((status, i) => step(`t${i}`, status))));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByTitle('WEIRD')).toBeTruthy();
    expect(screen.getByTitle('constructor')).toBeTruthy();
  });

  it('在眼前做完的那張：你下一則訊息之前顯示，之後不顯示', () => {
    applyTaskListEvent('s1', board([step('t1', 'DONE')], 'DONE'), 'u1');
    const { rerender, container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(container.innerHTML).not.toBe('');
    rerender(<TaskListDock sessionId="s1" lastUserMessageId="u2" />);
    expect(container.innerHTML).toBe('');
  });

  it('重新整理後（只從入口讀到做完的）不顯示', () => {
    const view: TaskListView = {
      ...board([step('t1', 'DONE')], 'DONE'),
      tasks: [{
        ...step('t1', 'DONE'), dependencies: [], review_required: false, review_status: null,
        verification_cmd: null, test_log: null, blocker_detail: null, artifact_ref: null, artifact_refs: [],
      }],
      final_verdict: null, removed_tasks: [],
    };
    applyTaskListView('s1', view, taskListVersion('s1'));
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(container.innerHTML).toBe('');
  });

  it('別段對話的清單不出現', () => {
    applyTaskListEvent('s2', board(TASKS));
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(container.innerHTML).toBe('');
  });

  it('「看完整版」打開右欄的任務清單分頁', () => {
    applyTaskListEvent('s1', board(TASKS));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.dock.open_full') }));
    expect(useArtifacts.getState()).toMatchObject({ isOpen: true, activeTab: 'mission' });
  });

  it('清單文字照原文顯示，不當成 HTML 或 Markdown', () => {
    applyTaskListEvent('s1', board([step('t1', 'TODO', '<b>bold</b> **x**')]));
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(screen.getByText('<b>bold</b> **x**')).toBeTruthy();
    expect(container.querySelector('b')).toBeNull();
    expect(container.querySelector('strong')).toBeNull();
  });

  // 取代已拆掉的「任務計畫」卡的 postMessage 來源檢查（P10）：清單只從串流事件與讀取入口來，
  // 視窗訊息不論來源都不會變出清單。
  it('視窗訊息（postMessage、VS Code、橋接）不會變出清單，同源也一樣', () => {
    const { container } = render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    const plan = { type: 'plan_created', title: 'Injected plan', steps: ['do things'] };
    act(() => {
      window.dispatchEvent(new MessageEvent('message', { data: plan, origin: 'https://evil.example.com' }));
      window.dispatchEvent(new MessageEvent('message', { data: plan, origin: window.location.origin }));
      window.dispatchEvent(new CustomEvent('vscode-message', { detail: plan }));
      window.dispatchEvent(new CustomEvent('touka_bridge_message', { detail: plan }));
    });
    expect(container.innerHTML).toBe('');
    expect(useTaskLists.getState().lists).toEqual({});
  });

  it('切換按鈕可以用鍵盤操作（是 button）', () => {
    applyTaskListEvent('s1', board(TASKS));
    render(<TaskListDock sessionId="s1" lastUserMessageId="u1" />);
    expect(toggle().tagName).toBe('BUTTON');
  });
});

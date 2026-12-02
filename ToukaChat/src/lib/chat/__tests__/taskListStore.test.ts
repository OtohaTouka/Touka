/**
 * 任務清單的畫面資料（ADR-0343 PR 4）：以對話分開、事件順序顛倒時留較新的、完整版、
 * 讀取期間有新事件時讀到的「沒有清單」不蓋掉、做完的記號、展開狀態、換帳號清空。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchChatStream } from '@/lib/connections';
import type { TaskListSummary, TaskListView } from '@/lib/types';
import {
  applyTaskListEvent,
  applyTaskListView,
  clearTaskLists,
  setTaskListExpanded,
  setTaskListFailed,
  setTaskListLoading,
  taskListVersion,
  TASK_LIST_EVENT,
  useTaskLists,
} from '../taskListStore';

const summary = (goal: string, updated_at: number, status: TaskListSummary['status'] = 'DOING'): TaskListSummary => ({
  goal, status, updated_at, removed_count: 0,
  tasks: [{ id: 't1', description: 'first', status, reason: null }],
});

const view = (goal: string, updated_at: number, status: TaskListView['status'] = 'DOING'): TaskListView => ({
  ...summary(goal, updated_at, status),
  tasks: [{
    id: 't1', description: 'first', status, reason: null, dependencies: [], review_required: false,
    review_status: null, verification_cmd: null, test_log: null, blocker_detail: null,
    artifact_ref: null, artifact_refs: [],
  }],
  final_verdict: null, removed_tasks: [],
});

const entry = (sessionId: string) => useTaskLists.getState().lists[sessionId];

describe('taskListStore', () => {
  beforeEach(() => clearTaskLists());

  it('每段對話各一張', () => {
    applyTaskListEvent('a', summary('A', 1));
    applyTaskListEvent('b', summary('B', 1));
    expect(entry('a').summary?.goal).toBe('A');
    expect(entry('b').summary?.goal).toBe('B');
  });

  it('事件順序顛倒時留較新的（同時間的照收）', () => {
    applyTaskListEvent('a', summary('newer', 5));
    applyTaskListEvent('a', summary('older', 4));
    expect(entry('a').summary?.goal).toBe('newer');
    applyTaskListEvent('a', summary('same time', 5));
    expect(entry('a').summary?.goal).toBe('same time');
  });

  it('完整版：存下來，也是最新的那張', () => {
    applyTaskListEvent('a', summary('event', 1));
    applyTaskListView('a', view('full', 2), taskListVersion('a'));
    expect(entry('a').view?.goal).toBe('full');
    expect(entry('a').summary?.goal).toBe('full');
  });

  it('比事件舊的完整版不蓋掉精簡版（畫面會看出完整版過時、再讀一次）', () => {
    applyTaskListEvent('a', summary('event', 9));
    applyTaskListView('a', view('stale full', 3), taskListVersion('a'));
    expect(entry('a').summary?.goal).toBe('event');
    expect(entry('a').view?.goal).toBe('stale full');
  });

  it('讀到「沒有清單」：讀取期間沒有新事件才清掉', () => {
    applyTaskListEvent('a', summary('kept', 1));
    const before = taskListVersion('a');
    applyTaskListEvent('a', summary('arrived while reading', 2));
    applyTaskListView('a', null, before);
    expect(entry('a').summary?.goal).toBe('arrived while reading');
    applyTaskListView('a', null, taskListVersion('a'));
    expect(entry('a').summary).toBeNull();
    expect(entry('a').view).toBeNull();
  });

  it('做完的記號：在哪一則你的訊息之後做完；沒做完就沒有記號', () => {
    applyTaskListEvent('a', summary('g', 1), 'u1');
    expect(entry('a').doneAfter).toBeUndefined();
    applyTaskListEvent('a', summary('g', 2, 'DONE'), 'u1');
    expect(entry('a').doneAfter).toBe('u1');
    applyTaskListView('a', view('g', 2, 'DONE'), taskListVersion('a'));
    expect(entry('a').doneAfter).toBe('u1');
    applyTaskListEvent('a', summary('g', 3, 'DOING'), 'u2');
    expect(entry('a').doneAfter).toBeUndefined();
  });

  it('只從讀取入口讀到做完的清單：沒有記號（重新整理後不釘）', () => {
    applyTaskListView('a', view('g', 1, 'DONE'), taskListVersion('a'));
    expect(entry('a').doneAfter).toBeUndefined();
  });

  it('展開狀態放在 store，清單更新也留著', () => {
    applyTaskListEvent('a', summary('g', 1));
    setTaskListExpanded('a', false);
    applyTaskListEvent('a', summary('g', 2));
    expect(entry('a').expanded).toBe(false);
  });

  it('讀取中與讀不到', () => {
    setTaskListLoading('a', true);
    expect(entry('a')).toMatchObject({ loading: true, failed: false, summary: null });
    setTaskListFailed('a');
    expect(entry('a')).toMatchObject({ loading: false, failed: true });
    applyTaskListView('a', view('g', 1), taskListVersion('a'));
    expect(entry('a')).toMatchObject({ loading: false, failed: false });
  });

  it('換帳號或換後端時整份清空', () => {
    applyTaskListEvent('a', summary('g', 1));
    clearTaskLists();
    expect(useTaskLists.getState().lists).toEqual({});
  });
});

describe('串流白名單收得到 task_list 事件', () => {
  const fetchMock = vi.fn();
  beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal('fetch', fetchMock); });
  afterEach(() => vi.unstubAllGlobals());

  it('經 onEvent 分發（不然整則事件被丟掉）', async () => {
    const event = { type: TASK_LIST_EVENT, session_id: 's1', board: summary('g', 1) };
    const body = `data: ${JSON.stringify(event)}
data: [DONE]
`;
    fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
    const events: Record<string, unknown>[] = [];
    await new Promise<void>((resolve) => {
      void fetchChatStream(
        [{ role: 'user', content: 'hi' }],
        { provider: 'proxy', baseUrl: 'http://proxy.test', model: 'm', protocol: 'openai' },
        () => {}, () => resolve(), () => resolve(), (e) => events.push(e),
      );
    });
    expect(events).toEqual([event]);
  });
});

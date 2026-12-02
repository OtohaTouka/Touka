/**
 * 任務清單的畫面資料（ADR-0343 PR 4），以對話編號為 key。
 *
 * 清單的正本在後端（每段對話一張）；這裡只放畫面要的：串流事件給的精簡版、讀取入口給的完整版、
 * 展開狀態、做完的記號。不進對話樹、不存進回覆。換帳號或換後端時整份清空。
 */
import { create } from 'zustand';
import type { TaskListEvent, TaskListSummary, TaskListView } from '@/lib/types';

/** 串流事件的型別：對應後端 `models/task_list.py` 的 `TASK_LIST_EVENT_TYPE`（型別由合約檢查）。 */
export const TASK_LIST_EVENT: TaskListEvent['type'] = 'task_list';

export interface TaskListEntry {
  /** 最新的那張（事件或完整版，以 `updated_at` 較新的為準）；沒有清單是 null。 */
  summary: TaskListSummary | null;
  /** 讀取入口讀到的完整版；比 `summary` 舊時表示又有新事件，要再讀。 */
  view: TaskListView | null;
  /** 收到幾則事件：讀取期間有新事件時，讀到的「沒有清單」不蓋掉。 */
  version: number;
  /** 在哪一則你的訊息之後變成做完（只在眼前做完時有；重新整理後沒有）。 */
  doneAfter?: string;
  /** 停靠列展開與否；沒設時沒做完的展開、做完的收合。 */
  expanded?: boolean;
  loading: boolean;
  failed: boolean;
}

interface TaskListState {
  lists: Record<string, TaskListEntry>;
}

const EMPTY: TaskListEntry = { summary: null, view: null, version: 0, loading: false, failed: false };

export const useTaskLists = create<TaskListState>(() => ({ lists: {} }));

function update(sessionId: string, change: (entry: TaskListEntry) => TaskListEntry): void {
  useTaskLists.setState(({ lists }) => ({ lists: { ...lists, [sessionId]: change(lists[sessionId] ?? EMPTY) } }));
}

const isOlder = (incoming: TaskListSummary, current: TaskListSummary | null): boolean =>
  current !== null && incoming.updated_at < current.updated_at;

/** 串流事件：留較新的；做完時記下這一輪你的訊息，沒做完就沒有記號。 */
export function applyTaskListEvent(sessionId: string, board: TaskListSummary, userMessageId?: string): void {
  update(sessionId, (entry) => {
    const version = entry.version + 1;
    if (isOlder(board, entry.summary)) return { ...entry, version };
    const doneAfter = board.status === 'DONE' ? userMessageId : undefined;
    return { ...entry, version, summary: board, doneAfter };
  });
}

/** 讀取入口的結果。`sinceVersion` 是送出請求時的事件數。 */
export function applyTaskListView(sessionId: string, view: TaskListView | null, sinceVersion: number): void {
  update(sessionId, (entry) => {
    const settled = { ...entry, loading: false, failed: false };
    if (view === null) {
      return entry.version === sinceVersion ? { ...settled, summary: null, view: null, doneAfter: undefined } : settled;
    }
    if (isOlder(view, entry.summary)) return { ...settled, view };
    const doneAfter = view.status === 'DONE' ? entry.doneAfter : undefined;
    return { ...settled, view, summary: view, doneAfter };
  });
}

export function setTaskListLoading(sessionId: string, loading: boolean): void {
  update(sessionId, (entry) => ({ ...entry, loading, failed: loading ? false : entry.failed }));
}

export function setTaskListFailed(sessionId: string): void {
  update(sessionId, (entry) => ({ ...entry, loading: false, failed: true }));
}

export function setTaskListExpanded(sessionId: string, expanded: boolean): void {
  update(sessionId, (entry) => ({ ...entry, expanded }));
}

export function taskListVersion(sessionId: string): number {
  return useTaskLists.getState().lists[sessionId]?.version ?? 0;
}

/** 換帳號或換後端時清掉：清單只給當時的身分看。 */
export function clearTaskLists(): void {
  useTaskLists.setState({ lists: {} });
}

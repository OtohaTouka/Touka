/**
 * 任務清單的畫面資料（ADR-0343 PR 4），以對話編號為 key。
 *
 * 清單的正本在後端（每段對話一張）；這裡只放畫面要的：串流事件給的精簡版、讀取入口給的完整版、
 * 展開狀態、做完的記號。不進對話樹、不存進回覆。換帳號或換後端時整份清空。
 */
import { create } from 'zustand';
import type { TaskListSummary, TaskListView } from '@/lib/types';

export interface TaskListEntry {
  /** 最新的那張（事件或完整版）；沒有清單是 null。 */
  summary: TaskListSummary | null;
  /** 讀取入口讀到的完整版。 */
  view: TaskListView | null;
  /** 收到幾則事件：讀取期間有沒有新事件，看它變了沒有。 */
  version: number;
  /** 完整版是在第幾則事件時送出讀取的；和 `version` 不同就是讀完又有事件，右欄要再讀。 */
  viewVersion: number;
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

const EMPTY: TaskListEntry = { summary: null, view: null, version: 0, viewVersion: 0, loading: false, failed: false };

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

/** 同一張做完的清單：做完的記號只跟著它（換成別張、在串流外做完的，不算在你眼前做完）。 */
const sameFinishedList = (current: TaskListSummary | null, read: TaskListSummary): boolean =>
  current?.status === 'DONE' && read.status === 'DONE' && current.updated_at === read.updated_at;

/**
 * 讀取入口的結果。`sinceVersion` 是送出請求時的事件數。送出後沒有新事件時以讀回的為準（伺服器處理
 * 請求時，之前送來的事件都已寫好；時鐘倒退、事件被丟掉也由這裡修回來）；有新事件時只收比事件新的。
 */
export function applyTaskListView(sessionId: string, view: TaskListView | null, sinceVersion: number): void {
  update(sessionId, (entry) => {
    const quiet = entry.version === sinceVersion;
    const settled = { ...entry, loading: false, failed: false, viewVersion: sinceVersion };
    if (view === null) return quiet ? { ...settled, summary: null, view: null, doneAfter: undefined } : settled;
    if (!quiet && entry.summary && view.updated_at <= entry.summary.updated_at) return { ...settled, view };
    const doneAfter = sameFinishedList(entry.summary, view) ? entry.doneAfter : undefined;
    return { ...settled, view, summary: view, doneAfter };
  });
}

/** 右欄要不要再讀完整版：有清單，但還沒讀過，或讀完之後又收到事件。 */
export const needsFullRead = (entry: TaskListEntry): boolean =>
  entry.summary !== null && (entry.view === null || entry.viewVersion !== entry.version);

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

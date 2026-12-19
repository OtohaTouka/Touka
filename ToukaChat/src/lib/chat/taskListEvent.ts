/**
 * 串流事件 `task_list` 的型別字串（ADR-0343 PR 4），對應後端 `models/task_list.py` 的 `TASK_LIST_EVENT_TYPE`
 * （型別由合約檢查）。放在不含 store 的小檔：傳輸層（`connections.ts`）只要這個字串，不匯入 store。
 */
import type { TaskListEvent } from '../types';

export const TASK_LIST_EVENT: TaskListEvent['type'] = 'task_list';

"use client";
/**
 * 任務清單的讀取（ADR-0343 PR 4）：元件只經這裡讀，不直接打 API（禁令 45）。
 *
 * - `useTaskList(sessionId)`：這段對話的清單（store 的那一格）。
 * - `useTaskListSync(...)`：在換對話、串流結束、對話重新讀取（revision 變了）時重讀；放在 `ChatArea`
 *   （它知道串流狀態與 revision），停靠列只讀 store。
 * - `loadTaskList(sessionId)`：右欄打開、重試、右欄開著時看到比完整版新的事件時呼叫。每段對話同時只跑
 *   一個讀取，讀的期間又要讀就記著、跑完再讀一次：結果照順序寫，不會倒退，也不會一則事件讀一次。
 *   每次讀最多等 `TASK_LIST_READ_TIMEOUT_MS`，掛住的讀取不會一直擋住後面的。
 */
import { useEffect, useRef } from 'react';
import { captureRequestScope, fetchTouka, getActiveProxyUrl, isRequestScopeCurrent } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import {
  applyTaskListView, setTaskListFailed, setTaskListLoading, taskListVersion, useTaskLists,
  type TaskListEntry,
} from '@/lib/chat/taskListStore';
import type { TaskListResponse } from '@/lib/types';

function taskListPath(sessionId: string): string {
  return `/v1/ui/sessions/${encodeURIComponent(sessionId)}/task-list`;
}

/**
 * 一次讀取最多等多久（含讀回應內容）：逾時就標讀不到、可以重試，後面排著的讀取接著跑。
 * `fetchTouka` 送出前若要先續期憑證，續期那一步自己沒有逾時，掛住時這裡也等（所有請求共用的路徑）。
 */
const TASK_LIST_READ_TIMEOUT_MS = 20_000;

/** 正在讀的對話；`again` 是讀的期間又有人要讀。 */
const reading = new Map<string, { again: boolean }>();

export async function loadTaskList(sessionId: string): Promise<void> {
  const running = reading.get(sessionId);
  if (running) {
    running.again = true;
    return;
  }
  const run = { again: true };
  reading.set(sessionId, run);
  try {
    while (run.again) {
      run.again = false;
      await readTaskList(sessionId);
    }
  } finally {
    reading.delete(sessionId);
  }
}

/** 讀一次這段對話的完整版；讀的期間換了帳號或後端，回來的結果不寫。讀不到時留著舊的。 */
async function readTaskList(sessionId: string): Promise<void> {
  const scope = captureRequestScope();
  if (!scope) return; // 沒登入：fetchTouka 也會直接擋下，不標讀取中
  const since = taskListVersion(sessionId);
  setTaskListLoading(sessionId, true);
  try {
    const res = await fetchTouka(getActiveProxyUrl(), taskListPath(sessionId), {
      requestScope: scope, signal: AbortSignal.timeout(TASK_LIST_READ_TIMEOUT_MS),
    });
    if (!isRequestScopeCurrent(scope)) return;
    if (!res.ok) throw new Error(`task list load failed: HTTP ${res.status}`);
    const body = (await res.json()) as TaskListResponse;
    if (!isRequestScopeCurrent(scope)) return;
    applyTaskListView(sessionId, body.board, since);
  } catch (error) {
    if (!isRequestScopeCurrent(scope)) return;
    logSSOTError(error, 'useTaskList:load');
    setTaskListFailed(sessionId);
  }
}

export function useTaskList(sessionId: string | null | undefined): TaskListEntry | undefined {
  return useTaskLists((state) => (sessionId ? state.lists[sessionId] : undefined));
}

export function useTaskListSync(sessionId: string | null | undefined, sending: boolean, revision?: string): void {
  const wasSending = useRef(sending);

  useEffect(() => {
    if (sessionId) void loadTaskList(sessionId);
  }, [sessionId, revision]);

  useEffect(() => {
    const finished = wasSending.current && !sending;
    wasSending.current = sending;
    if (finished && sessionId) void loadTaskList(sessionId);
  }, [sending, sessionId]);
}

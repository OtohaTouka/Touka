"use client";
/**
 * 子代理做了什麼的讀取（ADR-0359 PR 3）：元件只經這裡讀，不直接打 API（禁令 45）。
 *
 * - `useSubagentRun(...)`：清單打開時讀一次；子代理還在跑時每 `SUBAGENT_RUN_POLL_MS` 讀一次
 *   （分頁看不見時不讀），後端說跑完了、工作狀態也沒有它，就停。讀不到時每 `SUBAGENT_RUN_RETRY_MS` 再試，
 *   收起來就停。
 * - `loadSubagentOutput(...)`：完整輸出，按開才讀。
 * 讀的期間換了帳號或後端，回來的結果不用。每次讀最多等 `READ_TIMEOUT_MS`。
 */
import { useEffect, useState } from 'react';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { parseSubagentRun, type SubagentRunView } from '@/lib/chat/subagentRun';
import type { SubagentOutputResponse } from '@/lib/types';

export const SUBAGENT_RUN_POLL_MS = 3_000;
export const SUBAGENT_RUN_RETRY_MS = 10_000;
const READ_TIMEOUT_MS = 20_000;

/** 讀一個入口；換了帳號、沒登入回 undefined（不算讀不到），其他讀不到的往外丟。 */
async function read(sessionId: string, callId: string, output: '' | '/output'): Promise<unknown> {
  const scope = captureRequestScope();
  if (!scope) return undefined;
  const path = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/subagent-run${output}`;
  try {
    const res = await fetchTouka(scope.proxyOrigin, `${path}?${new URLSearchParams({ call_id: callId })}`, {
      cache: 'no-store', nonStreaming: true, requestScope: scope, signal: AbortSignal.timeout(READ_TIMEOUT_MS),
    });
    if (!res.ok) throw new Error(`subagent run load failed: HTTP ${res.status}`);
    const body: unknown = await res.json();
    return isRequestScopeCurrent(scope) ? body : undefined;
  } catch (error) {
    if (!isRequestScopeCurrent(scope)) return undefined;
    throw error;
  }
}

export interface SubagentRunState {
  view: SubagentRunView | null;
  /** 最近一次讀不到（`view` 留著上一次讀到的）。 */
  failed: boolean;
}

const EMPTY: SubagentRunState = { view: null, failed: false };

/** `live`：還在跑或還在排隊，要一直讀。 */
export function useSubagentRun(sessionId: string, callId: string, open: boolean, live: boolean): SubagentRunState {
  const [state, setState] = useState<SubagentRunState>(EMPTY);

  useEffect(() => {
    if (!open) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const tick = async () => {
      let next = live ? SUBAGENT_RUN_POLL_MS : 0; // 0：不再讀
      if (document.visibilityState === 'visible') {
        try {
          const body = await read(sessionId, callId, '');
          if (stopped) return;
          if (body !== undefined) {
            const view = parseSubagentRun(body);
            if (!view) throw new Error('subagent run load failed: unexpected response');
            setState({ view, failed: false });
            if (view.state === 'running') next = SUBAGENT_RUN_POLL_MS; // 工作狀態說停了，紀錄可能還在寫
          }
        } catch (error) {
          if (stopped) return;
          logSSOTError(error, 'useSubagentRun:load');
          setState((last) => ({ ...last, failed: true }));
          next = SUBAGENT_RUN_RETRY_MS;
        }
      } else {
        next = SUBAGENT_RUN_POLL_MS; // 看不見時不讀，回來再讀
      }
      if (next) timer = setTimeout(() => { void tick(); }, next);
    };

    timer = setTimeout(() => { void tick(); }, 0);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [sessionId, callId, open, live]);

  return state;
}

/** 完整輸出；讀不到往外丟，讀的期間換了帳號回 null。 */
export async function loadSubagentOutput(sessionId: string, callId: string): Promise<SubagentOutputResponse | null> {
  const body = (await read(sessionId, callId, '/output')) as SubagentOutputResponse | undefined;
  if (body === undefined) return null;
  if (typeof body?.text !== 'string') throw new Error('subagent output load failed: unexpected response');
  return body;
}

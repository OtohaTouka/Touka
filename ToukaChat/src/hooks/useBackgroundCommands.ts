"use client";
/**
 * 這段對話還沒結束的背景指令（ADR-0363 PR 2b）：工作狀態的查詢說「有」時才讀內容，不另開計時器。
 * 停掉一條之後用後端回的剩下那幾條；讀不到就照舊的顯示，下一次查詢再讀。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { useSessionActivity } from '@/lib/providers/SessionActivityProvider';
import type { BackgroundCommand, BackgroundCommandsResponse } from '@/lib/types';

const NONE: readonly BackgroundCommand[] = [];

/** 讀或停；換了帳號或後端時回 null（結果不能用），失敗丟出去。 */
async function request(path: string, init: RequestInit): Promise<readonly BackgroundCommand[] | null> {
  const scope = captureRequestScope();
  if (!scope) return null;
  const response = await fetchTouka(scope.proxyOrigin, path, { ...init, nonStreaming: true, requestScope: scope });
  if (!isRequestScopeCurrent(scope)) return null;
  if (!response.ok) throw new Error(`background commands: HTTP ${response.status}`);
  const body = (await response.json()) as BackgroundCommandsResponse;
  return isRequestScopeCurrent(scope) ? body.commands : null;
}

export function useBackgroundCommands(sessionId: string) {
  const polled = useSessionActivity().commandsOf(sessionId);
  const [known, setKnown] = useState({ sessionId, rows: NONE });
  const stops = useRef(0); // 停掉之前就發出的查詢，回來時還寫著它在跑：不用
  const base = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/commands`;

  useEffect(() => {
    if (polled === null) return;
    const controller = new AbortController();
    const before = stops.current;
    request(base, { cache: 'no-store', signal: controller.signal }).then(
      rows => { if (rows && !controller.signal.aborted && stops.current === before) setKnown({ sessionId, rows }); },
      error => { if (!controller.signal.aborted) logSSOTError(error, 'useBackgroundCommands:read'); },
    );
    return () => controller.abort();
  }, [base, polled, sessionId]);

  /** 停不掉時丟出去，由畫面說。 */
  const stop = useCallback(async (executionId: string) => {
    const rows = await request(`${base}/${encodeURIComponent(executionId)}/stop`, { method: 'POST' });
    if (!rows) return;
    stops.current += 1;
    setKnown({ sessionId, rows });
  }, [base, sessionId]);

  return { commands: polled === null || known.sessionId !== sessionId ? NONE : known.rows, stop };
}

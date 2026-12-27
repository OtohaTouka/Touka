"use client";
/**
 * 這段對話還沒結束、或 10 分鐘內結束的背景指令（ADR-0363 PR 2b、ADR-0365）：工作狀態每查到一次（`polled` 換一個數）就重讀內容，
 * 不另開計時器。讀不到就照舊的顯示，下一次再讀。換對話要用新的元件（`key`），不會留著上一段的。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import type { BackgroundCommand, BackgroundCommandsResponse } from '@/lib/types';

/** 換了帳號或後端時回 null（結果不能用），失敗丟出去。 */
async function request(path: string, init: RequestInit): Promise<Response | null> {
  const scope = captureRequestScope();
  if (!scope) return null;
  const response = await fetchTouka(scope.proxyOrigin, path, { ...init, nonStreaming: true, requestScope: scope });
  if (!isRequestScopeCurrent(scope)) return null;
  if (!response.ok) throw new Error(`background commands: HTTP ${response.status}`);
  return response;
}

export function useBackgroundCommands(sessionId: string, polled: number) {
  const [commands, setCommands] = useState<readonly BackgroundCommand[]>([]);
  const stops = useRef(0); // 停掉之前就發出的查詢，回來時還寫著它在跑：不用
  const base = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/commands`;

  useEffect(() => {
    const controller = new AbortController();
    const before = stops.current;
    const read = async () => {
      const response = await request(base, { cache: 'no-store', signal: controller.signal });
      const body = (await response?.json()) as BackgroundCommandsResponse | undefined;
      if (body && !controller.signal.aborted && stops.current === before) setCommands(body.commands);
    };
    read().catch(error => { if (!controller.signal.aborted) logSSOTError(error, 'useBackgroundCommands:read'); });
    return () => controller.abort();
  }, [base, polled]);

  /** 停不掉時丟出去，由畫面說。 */
  const stop = useCallback(async (executionId: string) => {
    if (!await request(`${base}/${encodeURIComponent(executionId)}/stop`, { method: 'POST' })) return;
    stops.current += 1;
    setCommands(rows => rows.filter(row => row.execution_id !== executionId));
  }, [base]);

  return { commands, stop };
}

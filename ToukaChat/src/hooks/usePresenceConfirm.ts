"use client";
/**
 * 「在場」倒數、「我還在」與「我先離開」（ADR-0366、C4）：倒數從 `presenceStore` 讀；按鈕送出後用回應的
 * 倒數更新，不等串流把事件送回來（「我先離開」回 0 秒，馬上變成已降級）。只做這件事：不送給模型、
 * 不算插話。只在人按按鈕時呼叫，不要加自動送出（自動送出等於沒人也算在場）。
 */
import { useCallback } from 'react';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import type { PresenceEntry } from '@/lib/chat/presenceStore';
import type { PresenceTouchResponse } from '@/lib/types';

export function usePresenceConfirm(sessionId: string): {
  entry: PresenceEntry | undefined;
  confirm: () => Promise<boolean>;
  leave: () => Promise<boolean>;
} {
  const entry = usePresenceTurns(state => state.turns[sessionId]);

  /** 這一輪已結束、換了帳號或後端時回 false；送不出去時丟出去，由畫面說。 */
  const send = useCallback(async (action: 'presence' | 'presence/leave'): Promise<boolean> => {
    const current = usePresenceTurns.getState().turns[sessionId];
    const scope = captureRequestScope();
    if (!current || !scope) return false;
    const path = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/${action}`
      + `?stream_id=${encodeURIComponent(current.streamId)}`;
    const response = await fetchTouka(scope.proxyOrigin, path, {
      method: 'POST', nonStreaming: true, requestScope: scope,
    });
    if (!isRequestScopeCurrent(scope)) return false;
    if (!response.ok) throw new Error(`${action}: HTTP ${response.status}`);
    const body = (await response.json()) as PresenceTouchResponse;
    applyPresenceTouch(sessionId, current.streamId, { lapseInSeconds: body.lapse_in_seconds, touch: body.touch });
    return true;
  }, [sessionId]);

  const confirm = useCallback(() => send('presence'), [send]);
  const leave = useCallback(() => send('presence/leave'), [send]);

  return { entry, confirm, leave };
}

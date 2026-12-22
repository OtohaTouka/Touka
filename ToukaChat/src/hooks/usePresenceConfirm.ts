"use client";
/**
 * 「在場」倒數與「我還在」（ADR-0366）：倒數從 `presenceStore` 讀；按鈕送出後用回應的倒數更新，
 * 不等串流把事件送回來。只做這件事：不送給模型、不算插話。只在人按按鈕時呼叫，不要加自動送出
 * （自動送出等於沒人也算在場）。
 */
import { useCallback } from 'react';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { applyPresenceTouch, usePresenceTurns } from '@/lib/chat/presenceStore';
import type { PresenceEntry } from '@/lib/chat/presenceStore';
import type { PresenceTouchResponse } from '@/lib/types';

export function usePresenceConfirm(sessionId: string): {
  entry: PresenceEntry | undefined;
  confirm: () => Promise<boolean>;
} {
  const entry = usePresenceTurns(state => state.turns[sessionId]);

  /** 這一輪已結束、換了帳號或後端時回 false；送不出去時丟出去，由畫面說。 */
  const confirm = useCallback(async (): Promise<boolean> => {
    const current = usePresenceTurns.getState().turns[sessionId];
    const scope = captureRequestScope();
    if (!current || !scope) return false;
    const path = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/presence`
      + `?stream_id=${encodeURIComponent(current.streamId)}`;
    const response = await fetchTouka(scope.proxyOrigin, path, {
      method: 'POST', nonStreaming: true, requestScope: scope,
    });
    if (!isRequestScopeCurrent(scope)) return false;
    if (!response.ok) throw new Error(`presence: HTTP ${response.status}`);
    const body = (await response.json()) as PresenceTouchResponse;
    applyPresenceTouch(sessionId, current.streamId, { lapseInSeconds: body.lapse_in_seconds, touch: body.touch });
    return true;
  }, [sessionId]);

  return { entry, confirm };
}

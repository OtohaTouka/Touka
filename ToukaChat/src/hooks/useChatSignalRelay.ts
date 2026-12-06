/**
 * 把對話狀態送進成品框（ADR-0348）。只在這次執行說了「我在」之後送（`liveRun`），值或執行換了才重送。
 * 目標只能寫 "*"：srcdoc 沙箱框是不透明來源。只送固定值，不送對話內容；「我在」之後才送不是防線，
 * 成品可以先送假的「我在」再跳走（見 ADR-0348「修不到的」）。
 */
import { useEffect, type RefObject } from 'react';
import { useChatSignal } from './useChatSignal';
import { buildChatSignalMessage } from '@/lib/artifacts/chatSignal';

export function useChatSignalRelay(
  frameRef: RefObject<HTMLIFrameElement | null>, nonce: string, liveRun: string | null, sessionId: string | undefined,
): void {
  const state = useChatSignal((s) => s.state);
  const emotion = useChatSignal((s) => s.emotion);
  // 成品不是目前這段對話的（例如切到正在送的對話時清單還沒換）就不送（ADR-0348 修訂 B1）
  const current = useChatSignal((s) => s.sessionId);
  const mine = sessionId !== undefined && sessionId === current;
  useEffect(() => {
    if (liveRun === null || !mine) return;
    frameRef.current?.contentWindow?.postMessage(buildChatSignalMessage(nonce, { state, emotion }), '*');
  }, [frameRef, nonce, liveRun, mine, state, emotion]);
}

/**
 * 「在場」倒數的畫面資料（ADR-0366），以對話編號為 key：截止時間、時鐘記過幾次、哪一輪的串流。
 *
 * 只收比已知新的（`touch` 較大，或還沒有已知值）：接回串流時重播的舊事件不會把倒數設回去。
 * 這一輪結束就清掉。不進對話樹、不存進回覆。
 */
import { create } from 'zustand';
import { deadlineFrom } from './presence';
import type { PresenceTouch } from './presence';

export interface PresenceEntry {
  /** 什麼時候降級（本機時鐘，毫秒）。 */
  deadline: number;
  touch: number;
  /** 這一輪的串流編號：按「我還在」要指名它。 */
  streamId: string;
}

interface PresenceState {
  turns: Record<string, PresenceEntry>;
}

export const usePresenceTurns = create<PresenceState>(() => ({ turns: {} }));

/** 收到一次（事件、串流狀態或按鈕的回應）；換了一輪就重來，同一輪只收較新的。 */
export function applyPresenceTouch(sessionId: string, streamId: string, touched: PresenceTouch): void {
  usePresenceTurns.setState(({ turns }) => {
    const known = turns[sessionId];
    if (known && known.streamId === streamId && touched.touch <= known.touch) return { turns };
    const entry = { deadline: deadlineFrom(touched.lapseInSeconds), touch: touched.touch, streamId };
    return { turns: { ...turns, [sessionId]: entry } };
  });
}

/** 這一輪結束（或換了一輪）：倒數不留。 */
export function clearPresence(sessionId: string): void {
  usePresenceTurns.setState(({ turns }) => {
    if (!(sessionId in turns)) return { turns };
    const next = { ...turns };
    delete next[sessionId];
    return { turns: next };
  });
}

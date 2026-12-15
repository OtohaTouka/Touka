/**
 * ChatProvider 給成品框點擊用的送出口（ADR-0348 修訂 B2）。和頁→框的對話狀態（useChatSignal）分開放。
 *
 * - `touchAllowed`：目前的對話開不開放點擊（`touchAllowedFor`）。
 * - `sendFixed(sessionId, text)`：送一句固定的話；不帶附件、不動輸入框、不附預覽結果。
 *   送出前在這裡再算一次能不能送，不行就回 false、不送。
 * - `inFlight`：打字送出與點擊送出從進入到 startStream 回來的件數；`streak`：連續幾則點擊之間沒打字送出
 *   （你自己送出一則就歸零，`resetTouchStreak`）；
 *   `sentAt`：點擊送出的時間（每分鐘上限的滑動時間窗）。全域一份，預覽框重掛不歸零。
 * - `parentInputAt`：上層頁面自己最後一次收到鍵盤、輸入法或指標操作的時間。框裡的操作不會傳到上層，
 *   所以這裡記到的都不是點框。比瀏覽器算真人操作的事件多記一些，只會更嚴。
 * - `focusEntry`：上層失去焦點那一刻焦點進了哪個元素，只在那時有真人操作、上層自己 `ACTIVATION_WINDOW_MS`
 *   內沒操作才記（真人點框）；框自己 `focus()` 搶的、點了上層後馬上被搶回的都記 null。焦點回到上層就清掉。
 */
import { useCallback, useEffect, useRef } from 'react';
import { create } from 'zustand';
import type { Session } from '@/lib/types';
import { getSystemEpoch } from '@/lib/time_utils';
import { useInterjectionStore } from '@/lib/chat/interjectionStore';
import { ACTIVATION_WINDOW_MS, touchAllowedFor } from '@/lib/artifacts/chatTouch';
import type { useChatStream } from './useChatStream';

export interface ChatTouchPortState {
  touchAllowed: boolean;
  sendFixed: ((sessionId: string, text: string) => boolean) | null;
  parentInputAt: number;
  focusEntry: Element | null;
  sentAt: number[];
  streak: number;
  inFlight: number;
}

export const useChatTouchPort = create<ChatTouchPortState>(() => ({
  touchAllowed: false, sendFixed: null, parentInputAt: 0, focusEntry: null, sentAt: [], streak: 0, inFlight: 0,
}));

/** 上層自己有操作（或使用者剛打開開關）：這段時間內框裡的真人操作不算點框。 */
export function markParentInput(): void {
  useChatTouchPort.setState({ parentInputAt: getSystemEpoch() });
}

/** 你自己送出了一則（打字、重新產生、編輯）：連續點擊次數歸零。 */
export function resetTouchStreak(): void {
  useChatTouchPort.setState({ streak: 0 });
}

/** 記下一則點擊送出；回傳累計的連續次數。 */
export function recordTouchSent(now: number): number {
  const { sentAt, streak } = useChatTouchPort.getState();
  useChatTouchPort.setState({ sentAt: [...sentAt, now].slice(-10), streak: streak + 1 });
  return streak + 1;
}

const PARENT_INPUT_EVENTS = ['keydown', 'beforeinput', 'compositionend', 'mousedown', 'pointerdown', 'pointerup', 'touchend'] as const;

/**
 * 上層失去焦點（焦點進了框或別處）：那一刻像真人點進去的才記下進了哪個元素。掛在 window、不用 capture：
 * blur／focus 不往上傳，收到的只有 window 自己的（元素的不會到這裡）。
 */
function recordFocusEntry(): void {
  const clean = navigator.userActivation?.isActive === true
    && getSystemEpoch() - useChatTouchPort.getState().parentInputAt >= ACTIVATION_WINDOW_MS;
  useChatTouchPort.setState({ focusEntry: clean ? document.activeElement : null });
}
/** 焦點回到上層：清掉，也算一次上層操作（框能 `parent.focus()` 把焦點彈回上層再搶回，之後要等滿 5.5 秒才算乾淨）。 */
const clearFocusEntry = () => useChatTouchPort.setState({ focusEntry: null, parentInputAt: getSystemEpoch() });

type SendStream = ReturnType<typeof useChatStream>['handleSendStream'];

export interface ChatTouchPortInput {
  sessionId: string;
  session: Session | undefined;
  selectedModel: string;
  /** 畫面上的模式。 */
  authLevel: string;
  incognito: boolean;
  isSending: boolean;
  sendStream: SendStream;
}

/** ChatProvider 用：寫入 store、提供 `sendFixed`、記上層操作；回傳包住打字送出的 `trackSend`（算進送出進行中）。 */
export function useChatTouchPortSync(input: ChatTouchPortInput): <T>(run: () => Promise<T>) => Promise<T> {
  const latest = useRef(input);
  useEffect(() => { latest.current = input; });

  const { session, selectedModel, authLevel, incognito } = input;
  useEffect(() => {
    useChatTouchPort.setState({ touchAllowed: touchAllowedFor({ session, selectedModel, authLevel, incognito }) });
  }, [session, selectedModel, authLevel, incognito]);

  const track = useCallback(async <T,>(run: () => Promise<T>): Promise<T> => {
    useChatTouchPort.setState((s) => ({ inFlight: s.inFlight + 1 }));
    try {
      return await run();
    } finally {
      useChatTouchPort.setState((s) => ({ inFlight: s.inFlight - 1 }));
    }
  }, []);

  useEffect(() => {
    const sendFixed = (sessionId: string, text: string): boolean => {
      const now = latest.current;
      if (sessionId !== now.sessionId || now.isSending || useChatTouchPort.getState().inFlight > 0) return false;
      if ((useInterjectionStore.getState().bySession[sessionId]?.length ?? 0) > 0) return false;
      if (!touchAllowedFor({ session: now.session, selectedModel: now.selectedModel, authLevel: now.authLevel, incognito: now.incognito })) {
        return false;
      }
      void track(() => now.sendStream(text, null, undefined, undefined, undefined, { skipArtifactChecks: true, origin: 'touch' }));
      return true;
    };
    useChatTouchPort.setState({ sendFixed });
    const onInput = () => markParentInput();
    for (const type of PARENT_INPUT_EVENTS) window.addEventListener(type, onInput, true);
    window.addEventListener('blur', recordFocusEntry);
    window.addEventListener('focus', clearFocusEntry);
    return () => {
      for (const type of PARENT_INPUT_EVENTS) window.removeEventListener(type, onInput, true);
      window.removeEventListener('blur', recordFocusEntry);
      window.removeEventListener('focus', clearFocusEntry);
      useChatTouchPort.setState({ sendFixed: null, touchAllowed: false });
    };
  }, [track]);

  return track;
}

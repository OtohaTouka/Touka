/**
 * 「在場」倒數（ADR-0366）：距離你最後一次操作滿 1 小時，這一輪改用沒人在場的規則。
 *
 * 後端每次記下一次操作（插話、回答、按卡、送訊息、按「我還在」）就送一個 `presence_touched`
 * 事件，帶伺服器算好的「還有幾秒」（不帶絕對時間：接回串流時會重播）。前端從收到的那一刻倒數，
 * 截止時間用本機的 `getSystemEpoch()`（毫秒）加上那幾秒，用戶端時鐘偏差不影響。
 * `touch` 每記一次加 1：接回串流時重播的舊事件比已知的小，不會把倒數設回去。
 */
import { getSystemEpoch } from '@/lib/time_utils';

/** 串流事件的型別字串，對應後端 `stream_buffer_service.PRESENCE_TOUCHED_EVENT`。 */
export const PRESENCE_TOUCHED_EVENT = 'presence_touched';
/** 剩這麼多秒以下才顯示預告與「我還在」。 */
export const PRESENCE_WARN_SECONDS = 300;

export interface PresenceTouch {
  /** 還有幾秒降級（伺服器算的）。 */
  lapseInSeconds: number;
  /** 時鐘記過幾次；越大越新。 */
  touch: number;
}

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0;

/** `presence_touched` 事件；形狀不對回 null。 */
export function parsePresenceTouched(event: unknown): PresenceTouch | null {
  if (!event || typeof event !== 'object') return null;
  const { type, lapse_in_seconds: seconds, touch } = event as Record<string, unknown>;
  if (type !== PRESENCE_TOUCHED_EVENT || !isCount(seconds) || !isCount(touch) || !Number.isInteger(touch)) {
    return null;
  }
  return { lapseInSeconds: seconds, touch };
}

/** 從現在起算的截止時間（毫秒）。 */
export function deadlineFrom(lapseInSeconds: number, now: number = getSystemEpoch()): number {
  return now + lapseInSeconds * 1000;
}

/** 截止時間還剩幾秒（不會小於 0）。 */
export function secondsLeft(deadline: number, now: number = getSystemEpoch()): number {
  return Math.max(0, (deadline - now) / 1000);
}

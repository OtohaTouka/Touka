import { getSystemEpoch } from '@/lib/time_utils';

/** 廠商忙線、正在等（後端 progress_events.py 的同名種類，ADR-0373）：畫成倒數，不進活動列。 */
export const PROVIDER_WAIT_KIND = 'provider_wait';

/**
 * 替「開始等」的事件加上本機時鐘的結束時間 `deadline`，其他事件原樣回傳。
 * `clockOffset`＝伺服器時鐘減本機時鐘，只有接回串流才有：重播的是之前開始等的，照伺服器寫的結束
 * 時間換算；時鐘差算錯也不會比原本要等的更久。
 */
export function stampWaitDeadline(event: Record<string, unknown>, clockOffset?: number): Record<string, unknown> {
  const { kind, seconds, until_ms } = event;
  if (kind !== PROVIDER_WAIT_KIND || typeof seconds !== 'number') return event;
  const fresh = getSystemEpoch() + seconds * 1000;
  const replayed = clockOffset !== undefined && typeof until_ms === 'number';
  return { ...event, deadline: replayed ? Math.min(fresh, until_ms - clockOffset) : fresh };
}

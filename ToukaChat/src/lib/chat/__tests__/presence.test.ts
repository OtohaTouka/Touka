/**
 * 「在場」倒數（ADR-0366）：解析事件、只收較新的、用戶端時鐘偏差不影響、毫秒換算。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { clock } = vi.hoisted(() => ({ clock: { now: 1_800_000_000_000 } }));
vi.mock('@/lib/time_utils', () => ({ getSystemEpoch: () => clock.now }));

import {
  PRESENCE_TOUCHED_EVENT, PRESENCE_WARN_SECONDS, deadlineFrom, parsePresenceTouched, secondsLeft,
} from '../presence';
import { applyPresenceTouch, clearPresence, usePresenceTurns } from '../presenceStore';

const turn = (id = 's1') => usePresenceTurns.getState().turns[id];

describe('presence', () => {
  beforeEach(() => {
    clock.now = 1_800_000_000_000;
    usePresenceTurns.setState({ turns: {} });
  });

  it('解析事件；形狀不對的不收', () => {
    expect(parsePresenceTouched({ type: PRESENCE_TOUCHED_EVENT, lapse_in_seconds: 3599.5, touch: 2 }))
      .toEqual({ lapseInSeconds: 3599.5, touch: 2 });
    for (const bad of [
      null, 'x', { type: 'turn_notice', lapse_in_seconds: 1, touch: 1 },
      { type: PRESENCE_TOUCHED_EVENT, lapse_in_seconds: -1, touch: 1 },
      { type: PRESENCE_TOUCHED_EVENT, lapse_in_seconds: '3600', touch: 1 },
      { type: PRESENCE_TOUCHED_EVENT, lapse_in_seconds: 3600, touch: 1.5 },
      { type: PRESENCE_TOUCHED_EVENT, lapse_in_seconds: Number.NaN, touch: 1 },
    ]) expect(parsePresenceTouched(bad)).toBeNull();
  });

  it('秒換成毫秒；剩下的不會小於 0', () => {
    expect(deadlineFrom(2, 1000)).toBe(3000);
    expect(secondsLeft(3000, 1500)).toBe(1.5);
    expect(secondsLeft(3000, 9000)).toBe(0);
  });

  it('同一輪只收較新的：重播的舊事件不把倒數設回去', () => {
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 3 });
    const deadline = turn().deadline;
    clock.now += 60_000;
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 0 }); // 接回串流時重播的起始事件
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 3 });
    expect(turn()).toEqual({ deadline, touch: 3, streamId: 'st-1' });
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 4 });
    expect(turn().deadline).toBe(clock.now + 3_600_000);
  });

  it('換了一輪就重來；結束就清掉', () => {
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 100, touch: 9 });
    applyPresenceTouch('s1', 'st-2', { lapseInSeconds: 3600, touch: 0 });
    expect(turn()).toMatchObject({ touch: 0, streamId: 'st-2' });
    clearPresence('s1');
    expect(turn()).toBeUndefined();
    clearPresence('s1'); // 再清一次不出錯
  });

  it('用戶端時鐘快 10 分鐘：預告仍在剩 5 分鐘時出現', () => {
    clock.now = 1_800_000_000_000 + 10 * 60_000;
    applyPresenceTouch('s1', 'st-1', { lapseInSeconds: 3600, touch: 0 });
    clock.now += (3600 - PRESENCE_WARN_SECONDS - 1) * 1000;
    expect(secondsLeft(turn().deadline)).toBeGreaterThan(PRESENCE_WARN_SECONDS);
    clock.now += 1000;
    expect(secondsLeft(turn().deadline)).toBe(PRESENCE_WARN_SECONDS);
  });
});

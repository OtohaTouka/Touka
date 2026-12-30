import type { components } from '@/types/api';
import type { HeartbeatSchedule } from '@/lib/types';

type AuthMode = components['schemas']['SessionDocument']['auth_level'];

/** 心跳排程 security_level → 模式；和後端 heartbeat 的對應一致（ADR-0246）。 */
const HEARTBEAT_MODES: Record<string, AuthMode> = { safe: 'Auto', full: 'YOLO' };

/** 看不懂的值一律顯示最嚴的 Manual，和後端的失敗預設相同。 */
export function heartbeatMode(securityLevel: string | null | undefined): AuthMode {
  return securityLevel && Object.hasOwn(HEARTBEAT_MODES, securityLevel)
    ? HEARTBEAT_MODES[securityLevel]
    : 'Manual';
}

/** 到點時是不是在家對話跑；和後端 `_wants_home` 同一個判斷：對話填成 home 的也是。 */
export const wakesAtHome = (schedule: Pick<HeartbeatSchedule, 'session_mode' | 'session_id'>): boolean =>
  schedule.session_mode === 'home' || schedule.session_id === 'home';

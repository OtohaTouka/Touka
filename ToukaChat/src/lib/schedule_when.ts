import type { TFunction } from 'i18next';
import type { HeartbeatSchedule } from '@/lib/types';
import { formatToTaipeiTime } from '@/lib/time_utils';

/** 一個排程什麼時候跑，寫成一句話（台北時間）。 */
export function scheduleWhen(t: TFunction, s: HeartbeatSchedule): string {
  if (s.mode === 'interval') return t('dashboard.heartbeat_scheduler.interval_every', { minutes: s.interval_minutes });
  if (s.mode === 'daily') {
    const days = s.weekdays?.map(day => t(`dashboard.env_settings.schedule_wd_${day}`)).join(' ');
    return `${days ? `${days}:` : t('dashboard.heartbeat_scheduler.daily_times_label')} ${s.daily_times?.join(', ')}`;
  }
  return `${t('dashboard.heartbeat_scheduler.once_trigger_label')} ${s.once_datetime ? formatToTaipeiTime(s.once_datetime) : 'Unknown'}`;
}

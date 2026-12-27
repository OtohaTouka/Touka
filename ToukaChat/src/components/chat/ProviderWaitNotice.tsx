"use client";

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Hourglass } from 'lucide-react';
import type { AgentProgress } from '@/lib/tree_history';
import { getSystemEpoch } from '@/lib/time_utils';

/** 多久重算一次剩幾秒。 */
const TICK_MS = 1000;

function Countdown({ wait, deadline }: { wait: AgentProgress; deadline: number }) {
  const { t } = useTranslation();
  const [now, setNow] = useState(() => getSystemEpoch());

  useEffect(() => {
    const timer = setInterval(() => setNow(getSystemEpoch()), TICK_MS);
    return () => clearInterval(timer);
  }, []);

  const left = Math.max(0, Math.ceil((deadline - now) / 1000));
  const time = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  return (
    <div role="timer" aria-live="off" className="my-2 flex items-center gap-1.5 text-sm text-muted-foreground">
      <Hourglass size={14} className="shrink-0" />
      <span>{t('chat.provider_wait', { time, attempt: wait.attempt, max: wait.max })}</span>
    </div>
  );
}

/** 廠商忙線時的倒數（ADR-0373）：等多久、第幾次；不在等就什麼都不畫。 */
export function ProviderWaitNotice({ wait }: { wait?: AgentProgress }) {
  if (wait?.state !== 'waiting' || wait.deadline === undefined) return null;
  return <Countdown key={wait.deadline} wait={wait} deadline={wait.deadline} />; // 換了一次等待就重新開始數
}

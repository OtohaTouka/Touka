"use client";
/**
 * 「在場」提醒（ADR-0366）：距離你最後一次操作快滿 1 小時時，先說「再幾分鐘沒操作就停止跑指令」，
 * 給一個「我還在」；到點之後改說已改用沒人在場的規則，「我還在」照樣在（按了就恢復）。
 * 「我先離開」（C4）：這一輪立刻改用沒人在場的規則、等著的卡收回；剩 5 分鐘以上只放這一顆小按鈕，
 * 快到點時和「我還在」並列，已降級時不放。倒數只用本機時鐘（後端給的是「還有幾秒」）。
 */
import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { PRESENCE_WARN_SECONDS, secondsLeft } from '@/lib/chat/presence';
import { logSSOTError } from '@/lib/error_handler';
import { getSystemEpoch } from '@/lib/time_utils';
import { usePresenceConfirm } from '@/hooks/usePresenceConfirm';

/** 多久重算一次剩幾秒。 */
const TICK_MS = 1000;

export function PresenceReminder({ sessionId }: { sessionId: string }) {
  const { t } = useTranslation();
  const { entry, confirm, leave } = usePresenceConfirm(sessionId);
  const [now, setNow] = useState(() => getSystemEpoch());
  const [sending, setSending] = useState(false);

  useEffect(() => {
    if (!entry) return;
    // 換了一輪或剛按過：馬上重算一次，不等下一秒
    const first = setTimeout(() => setNow(getSystemEpoch()), 0);
    const timer = setInterval(() => setNow(getSystemEpoch()), TICK_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [entry]);

  if (!entry) return null;
  const left = secondsLeft(entry.deadline, now);

  const press = async (action: () => Promise<boolean>, where: string) => {
    setSending(true);
    try {
      await action();
    } catch (error) {
      logSSOTError(error, `PresenceReminder:${where}`);
      toast.error(t('chat.presence.failed'));
    } finally {
      setSending(false);
    }
  };
  const leaveButton = (
    <Button type="button" size="sm" variant="ghost" disabled={sending} onClick={() => { void press(leave, 'leave'); }}>
      {t('chat.presence.leave')}
    </Button>
  );
  if (left > PRESENCE_WARN_SECONDS) {
    return <div className="flex justify-end">{leaveButton}</div>;
  }

  return (
    <section
      role="status"
      aria-live="polite"
      className="flex items-center gap-3 rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm"
    >
      <p className="min-w-0 flex-1 text-foreground">
        {left > 0
          ? t('chat.presence.warning', { minutes: Math.max(1, Math.ceil(left / 60)) })
          : t('chat.presence.lapsed')}
      </p>
      <Button type="button" size="sm" variant="outline" disabled={sending} onClick={() => { void press(confirm, 'confirm'); }}>
        {t('chat.presence.still_here')}
      </Button>
      {left > 0 && leaveButton}
    </section>
  );
}

"use client";
/**
 * 「在場」提醒（ADR-0366）：距離你最後一次操作快滿 1 小時時，先說之後不再開始新的指令、要核准的不做，
 * 給一個「我還在」；到點之後改說已改用沒人在場的規則，「我還在」照樣在（按了就恢復）。
 * 「我先離開」（C4）：這一輪立刻改用沒人在場的規則、等著的卡收回；剩 5 分鐘以上只放這一顆小按鈕，
 * 快到點時和「我還在」並列，已降級時不放。倒數只用本機時鐘（後端給的是「還有幾秒」）。
 * 有離開許可時改說照許可做；許可現在讀不到時，說不確定會照哪一種（ADR-0374）。
 */
import { useEffect, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { PRESENCE_WARN_SECONDS, secondsLeft } from '@/lib/chat/presence';
import { getSystemEpoch } from '@/lib/time_utils';
import { usePresenceConfirm } from '@/hooks/usePresenceConfirm';
import { useSending } from '@/hooks/useSending';

/** 多久重算一次剩幾秒。 */
const TICK_MS = 1000;

interface PresenceReminderProps {
  sessionId: string;
  /** 輸入框上方的固定位置：快到點與已降級畫在那裡，訊息往上捲也看得到；沒有就畫在原處。 */
  noticeArea?: HTMLElement | null;
  /** `permit`＝離開許可現在用得到，離開後照許可做；`unsure`＝最後讀到時開著、現在讀不到。 */
  permit?: 'permit' | 'unsure';
  /** 放在「我先離開」旁邊。 */
  permitButton?: ReactNode;
}

export function PresenceReminder({ sessionId, noticeArea, permit, permitButton }: PresenceReminderProps) {
  const { t } = useTranslation();
  const { entry, confirm, leave } = usePresenceConfirm(sessionId);
  const [now, setNow] = useState(() => getSystemEpoch());
  const { sending, send } = useSending('PresenceReminder');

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

  const press = (action: () => Promise<boolean>) => { void send(action, t('chat.presence.failed')); };
  const leaveButton = (
    <Button type="button" size="sm" variant="ghost" disabled={sending} onClick={() => press(leave)}>
      {t('chat.presence.leave')}
    </Button>
  );
  if (left > PRESENCE_WARN_SECONDS) {
    return (
      <div className="flex flex-wrap items-center justify-end gap-2">
        {permit === 'permit' && <p className="min-w-48 flex-1 text-sm">{t('chat.presence.attended_permit')}</p>}
        {permitButton}
        {leaveButton}
      </div>
    );
  }

  const stage = left > 0 ? 'warning' : 'lapsed';
  const text = permit ? `chat.presence.${stage}_${permit}` : `chat.presence.${stage}`;
  const notice = (
    <section
      role="status"
      aria-live="polite"
      className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm"
    >
      <p className="min-w-48 flex-1 text-foreground">{t(text, { minutes: Math.ceil(left / 60) })}</p>
      <Button type="button" size="sm" variant="outline" disabled={sending} onClick={() => press(confirm)}>
        {t('chat.presence.still_here')}
      </Button>
      {permitButton}
      {left > 0 && leaveButton}
    </section>
  );
  return noticeArea ? createPortal(notice, noticeArea) : notice;
}

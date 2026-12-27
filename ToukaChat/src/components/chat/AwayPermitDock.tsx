"use client";
/**
 * 離開許可（ADR-0374）：開著時的橫幅、結束後的說明、開啟按鈕與表單。還有多久只用伺服器給的秒數；
 * 現在用不到或讀不到時，不說「正照許可做」。你在不在場由下面的 `PresenceReminder` 說。
 */
import { useEffect, useRef, useState, type MouseEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { useAwayPermit, type OpenResult } from '@/hooks/useAwayPermit';
import { useLocalStorage } from '@/hooks/useLocalStorage';
import { formatUsd } from '@/hooks/useProgress';
import { useSending } from '@/hooks/useSending';
import { EMPTY_FORM, readForm } from '@/lib/chat/awayPermitForm';
import { errorMsg } from '@/lib/error_handler';
import { formatToTaipeiTime } from '@/lib/time_utils';
import type { AwayPermitOpenRequest } from '@/lib/types';
import { AwayPermitDialog } from './AwayPermitDialog';
import { PresenceReminder } from './PresenceReminder';

type TFunction = ReturnType<typeof useTranslation>['t'];
type Refusal = Extract<OpenResult, { opened: false }>;
const FRAME = 'space-y-1 rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm';

/** 沒開成功的說明；`failed`＝現在還讀不到，不能說沒開成。 */
function refusalText(t: TFunction, { code, reason, unsure, late }: Refusal, failed: boolean): string {
  if (code === 'VALIDATION_ERROR') return t('chat.away.goal_hidden');
  const why = code === 'STREAM_NOT_FOUND' ? 'no_active_turn' : reason;
  const known = why ? t(`chat.away.blocked.${why}`, { defaultValue: '' }) : '';
  if (known || code) return known || errorMsg(code!);
  if (unsure && failed) return t('chat.away.open_unsure');
  return t(late ? 'chat.away.open_late' : 'chat.away.open_failed');
}

function timeLeft(t: TFunction, seconds: number): string {
  const total = Math.ceil(seconds / 60);
  const hours = Math.floor(total / 60);
  return t(hours > 0 ? 'chat.away.time_hours' : 'chat.away.time_minutes', { hours, minutes: total % 60 });
}

interface AwayPermitDockProps {
  sessionId: string;
  revision: string | undefined;
  noticeArea: HTMLElement | null;
  /** 按的那顆不見時，把掉了的焦點放到還在的地方；按下就不見的那顆先自己放掉焦點。 */
  refocus: () => void;
}

export function AwayPermitDock({ sessionId, revision, noticeArea, refocus }: AwayPermitDockProps) {
  const { t } = useTranslation();
  const { status, failed, readAt, landed, open, end } = useAwayPermit(sessionId, revision);
  const [form, setForm] = useState(EMPTY_FORM);
  const [asking, setAsking] = useState(false);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [opening, setOpening] = useState(false);
  const closed = useRef(false); // 對話框已經不在（關掉，或換版面整個重新掛上）：沒開成就改用提示說，不會自己消失
  useEffect(() => () => { closed.current = true; }, []);
  const ending = useSending('AwayPermitDock:end');
  const [seen, setSeen] = useLocalStorage<number>(`touka_away_seen:${sessionId}`, 0);
  const openButton = useRef<HTMLButtonElement>(null);
  const endButton = useRef<HTMLButtonElement>(null);

  const permit = status?.permit ?? null;
  const running = permit !== null && permit.ended_at === null;
  /** 後端先查「現在能不能用」，最後才說已經有一張：所以 already_open 就是現在用得到。 */
  const usable = running && !failed && status?.blocked_reason === 'already_open';

  let presence: 'permit' | 'unsure' | undefined;
  if (usable) presence = 'permit';
  else if (running && failed) presence = 'unsure';

  const title = t(failed ? 'chat.away.unknown_title' : 'chat.away.running_title');
  const done = () => {
    setAsking(false);
    setForm(EMPTY_FORM);
  };
  // 不知道結果的那一次其實開成了；內容已經改過就不收，讓人看到開著的是哪一張
  if (landed && JSON.stringify(landed) === JSON.stringify(readForm(form, Infinity))) done();

  const onSubmit = async (request: AwayPermitOpenRequest) => {
    setOpening(true);
    setRefusal(null);
    const result = await open(request);
    setOpening(false);
    if (result.opened) done();
    else if (!closed.current) setRefusal(result);
    else {
      const description = refusalText(t, result, result.unsure === true);
      toast.error(t('chat.away.title'), { description, duration: Infinity, closeButton: true });
    }
  };

  const openDialog = () => {
    setRefusal(null);
    setAsking(true);
    closed.current = false;
  };
  const closeDialog = () => {
    setAsking(false);
    closed.current = true;
  };
  const returnFocus = () => {
    (endButton.current ?? openButton.current)?.focus();
    refocus();
  };
  const markSeen = (event: MouseEvent<HTMLButtonElement>, openedAt: number) => {
    event.currentTarget.blur();
    setSeen(openedAt);
    refocus();
  };

  return (
    <>
      {running && (
        <section aria-label={title} className={FRAME}>
          <div className="flex flex-wrap items-center gap-3">
            <p aria-live="polite" className="min-w-48 flex-1 font-medium text-foreground">{title}</p>
            <Button
              ref={endButton}
              type="button"
              size="sm"
              variant="outline"
              disabled={ending.sending}
              onClick={() => { void ending.send(() => end().then(refocus), t('chat.away.end_failed')); }}
            >
              {t(ending.sending ? 'chat.away.ending' : 'chat.away.end')}
            </Button>
          </div>
          {failed && readAt !== null && <p>{t('chat.away.read_failed', { time: formatToTaipeiTime(readAt) })}</p>}
          {!failed && !usable && status?.blocked_reason && (
            <p>{t('chat.away.unusable', { reason: t(`chat.away.blocked.${status.blocked_reason}`) })}</p>
          )}
          <p className="flex flex-wrap gap-x-3">
            <span>{timeLeft(t, permit.expires_in_seconds)}</span>
            <span>
              {t('chat.away.money', {
                spent: formatUsd(permit.spent_usd),
                max: formatUsd(Math.min(permit.max_total_usd, status?.maximum_usd ?? permit.max_total_usd)),
              })}
            </span>
          </p>
          <p className="max-h-24 overflow-y-auto whitespace-pre-wrap break-words">{t('chat.away.goal', { goal: permit.goal })}</p>
          <p className="text-xs text-muted-foreground">{t('chat.away.end_hint')}</p>
        </section>
      )}
      {permit && !running && permit.ended_reason !== 'closed' && permit.opened_at !== seen && (
        <section aria-label={t('chat.away.ended.other')} className={`${FRAME} flex flex-wrap items-center gap-3`}>
          <div className="min-w-48 flex-1">
            <p>{t(`chat.away.ended.${permit.ended_reason ?? 'other'}`)}</p>
            <p>{t('chat.away.spent_total', { spent: formatUsd(permit.spent_usd) })}</p>
          </div>
          <Button type="button" size="sm" variant="outline" onClick={event => markSeen(event, permit.opened_at)}>
            {t('chat.away.seen')}
          </Button>
        </section>
      )}
      <PresenceReminder
        sessionId={sessionId}
        noticeArea={noticeArea}
        permit={presence}
        permitButton={!running && status?.maximum_usd != null && (
          <Button ref={openButton} type="button" size="sm" variant="ghost" onClick={openDialog}>
            {t('chat.away.button')}
          </Button>
        )}
      />
      <AwayPermitDialog
        open={asking}
        onClose={closeDialog}
        form={form}
        onChange={setForm}
        blocked={opening ? null : (status?.blocked_reason ?? null)}
        existing={running && !opening ? permit : null}
        maximumUsd={status?.maximum_usd ?? 0}
        notice={refusal && refusalText(t, refusal, failed)}
        busy={opening}
        onSubmit={request => { void onSubmit(request); }}
        returnFocus={returnFocus}
      />
    </>
  );
}

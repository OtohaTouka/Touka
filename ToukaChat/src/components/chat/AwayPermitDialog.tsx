"use client";
/** 開離開許可的表單（ADR-0374）：先說清楚它能做什麼、什麼不經過審查員，再填給審查員看的話、金額與時間。 */
import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { formatUsd } from '@/hooks/useProgress';
import { readForm, type AwayPermitForm } from '@/lib/chat/awayPermitForm';
import type { AwayPermitOpenRequest, AwayPermitStatus, AwayPermitView } from '@/lib/types';

const SCOPE = ['intro', 'can', 'never', 'needs', 'caution', 'cost', 'ends'] as const;
const NUMBERS = [
  { field: 'max_total_usd', name: 'budget', step: 'any' },
  { field: 'hours', name: 'hours', step: 1 },
  { field: 'max_rounds', name: 'rounds', step: 1 },
] as const;

interface AwayPermitDialogProps {
  open: boolean;
  onClose: () => void;
  form: AwayPermitForm;
  onChange: (form: AwayPermitForm) => void;
  /** 現在為什麼不能開；null＝可以，或正在開（那時看到的可能就是自己這一張）。 */
  blocked: AwayPermitStatus['blocked_reason'];
  existing: AwayPermitView | null;
  maximumUsd: number;
  /** 沒開成功的說明；現在不能開時，按鈕旁邊改說不能開的原因。 */
  notice: string | null;
  busy: boolean;
  onSubmit: (request: AwayPermitOpenRequest) => void;
  /** 這個視窗不是從 Trigger 打開的，關掉時由呼叫端把焦點放回去。 */
  returnFocus: () => void;
}

export function AwayPermitDialog({
  open, onClose, form, onChange, blocked, existing, maximumUsd, notice, busy, onSubmit, returnFocus,
}: AwayPermitDialogProps) {
  const { t } = useTranslation();
  const id = useId();
  const request = readForm(form, maximumUsd);
  const why = blocked && t(`chat.away.blocked.${blocked}`);
  const obstacle = existing
    ? t('chat.away.existing', { max: formatUsd(existing.max_total_usd), goal: existing.goal })
    : why;
  return (
    <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }}>
      <DialogContent
        onCloseAutoFocus={event => { event.preventDefault(); returnFocus(); }}
        className="bg-card border-border max-h-full w-11/12 max-w-lg scroll-pb-32 space-y-4 overflow-y-auto rounded-3xl border p-6 shadow-2xl"
      >
        <DialogTitle className="text-foreground text-lg font-black">{t('chat.away.title')}</DialogTitle>
        {obstacle && (
          <p className="whitespace-pre-wrap break-words rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm font-medium text-foreground">
            {obstacle}
          </p>
        )}
        <DialogDescription asChild>
          <div className="text-foreground/80 space-y-2 text-sm leading-relaxed">
            {SCOPE.map(part => <p key={part}>{t(`chat.away.${part}`)}</p>)}
          </div>
        </DialogDescription>
        <div className="space-y-2">
          <Label htmlFor={`${id}-goal`}>{t('chat.away.goal_label')}</Label>
          <Textarea
            id={`${id}-goal`}
            aria-describedby={`${id}-goal-help`}
            maxLength={1000}
            disabled={busy}
            placeholder={t('chat.away.goal_placeholder')}
            value={form.goal}
            onChange={event => onChange({ ...form, goal: event.target.value })}
            className="h-28"
          />
          <p id={`${id}-goal-help`} className="text-xs text-muted-foreground">{t('chat.away.goal_help')}</p>
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          {NUMBERS.map(({ field, name, step }) => (
            <div key={field} className="space-y-2">
              <Label htmlFor={`${id}-${name}`}>{t(`chat.away.${name}_label`)}</Label>
              <Input
                id={`${id}-${name}`}
                type="number"
                min={0}
                step={step}
                disabled={busy}
                aria-describedby={`${id}-${name}-help`}
                value={form[field]}
                onChange={event => onChange({ ...form, [field]: event.target.value })}
              />
              <p id={`${id}-${name}-help`} className="text-xs text-muted-foreground">
                {t(`chat.away.${name}_help`, { max: formatUsd(maximumUsd) })}
              </p>
            </div>
          ))}
        </div>
        {(why || notice) && (
          <p
            role="alert"
            className="sticky -bottom-5 rounded-xl border border-border bg-card px-3 py-2 text-sm text-status-error"
          >
            {why || notice}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-3">
          <Button type="button" variant="outline" onClick={onClose}>{t(busy || notice ? 'chat.away.close' : 'chat.away.cancel')}</Button>
          <Button
            type="button"
            disabled={busy || blocked !== null || !request}
            onClick={() => { if (request) onSubmit(request); }}
          >
            {t(busy ? 'chat.away.starting' : 'chat.away.start')}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

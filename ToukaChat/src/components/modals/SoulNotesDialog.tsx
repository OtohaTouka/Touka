"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, X } from 'lucide-react';
import { SoulNoteCard } from '@/components/modals/SoulNoteCard';
import { Button } from '@/components/ui/button';
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { useSoulNotes } from '@/hooks/useSoulNotes';
import { errorMsg } from '@/lib/error_handler';
import { useAgents } from '@/lib/providers/AgentProvider';
import { canonicalSoulId } from '@/lib/session_tree';
import type { SoulNote, SoulNotes } from '@/lib/types';
import { showWords } from '@/lib/visible_text';

const QUIET = 'text-xs leading-relaxed text-muted-foreground';

interface SoulNotesDialogProps {
  soul: string;
  /** 從回覆下面的灰字打開：只列那一則動到的幾件。 */
  ids?: string[];
  onClose: () => void;
  /** 不是從 Trigger 打開的，關掉時由呼叫端把焦點放回去。 */
  returnFocus: () => void;
}

/** 靈魂記了他什麼（ADR-0403）：放在它眼前的字、全部的事、收起來的；可以收起來、放回。 */
export function SoulNotesDialog({ soul, ids, onClose, returnFocus }: SoulNotesDialogProps) {
  const { t } = useTranslation();
  const { agents } = useAgents();
  const [only, setOnly] = useState(ids); // 沒有＝整頁
  const notes = useSoulNotes(soul);
  const { page, failed, code, pressed, retry } = notes;
  const id = canonicalSoulId(soul);
  const denied = code === 'AUTH_PERMISSION_DENIED';
  const all = page?.notes ?? [];
  const has = (note: SoulNote, one: string) => note.ids.includes(one);
  const pick = (away: boolean) => all.filter(note => note.away === away);
  const groups = only
    ? [{ title: t('own_notes.from_reply'), list: all.filter(note => only.some(one => has(note, one))) }]
    : [
      { title: t('own_notes.all', { count: pick(false).length }), list: pick(false) },
      { title: t('own_notes.put_away_list', { count: pick(true).length }), list: pick(true) },
    ];
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
      <DialogContent
        onCloseAutoFocus={event => { event.preventDefault(); returnFocus(); }}
        className="flex max-h-full w-full max-w-2xl flex-col gap-3 rounded-3xl border border-border bg-card p-4 text-sm text-foreground shadow-2xl sm:p-6"
      >
        <div className="flex items-start gap-2">
          <DialogTitle className="min-w-0 flex-1 break-words py-1 text-lg font-black">
            {t('own_notes.title', { name: agents.find(agent => agent.id === id)?.name ?? id })}
          </DialogTitle>
          <DialogClose asChild>
            <Button variant="ghost" className="h-10 w-10" aria-label={t('pictures.close')}><X /></Button>
          </DialogClose>
        </div>
        <div className="flex min-h-0 flex-col items-stretch gap-4 overflow-y-auto custom-scrollbar">
          <DialogDescription className={QUIET}>{t('own_notes.only_you')}</DialogDescription>
          {!page && !failed && <p role="status">{t('git.loading')}</p>}
          {failed && <p role="alert" className="text-destructive">{!denied && t('own_notes.load_failed')} {code && errorMsg(code)}</p>}
          {failed && !denied && <Button variant="outline" className="h-10 self-start" onClick={() => void retry()}>{t('pictures.retry')}</Button>}
          {page && !only && <InView page={page} />}
          {page && !only && all.length === 0 && <p>{t('own_notes.none')}</p>}
          {all.length > 0 && <p className={QUIET}>{t('own_notes.origin_note')} {t('own_notes.put_away_means')}</p>}
          {groups.map(({ title, list }) => list.length > 0 && (
            <section key={title} className="flex flex-col gap-2">
              <h3 className="font-black">{title}</h3>
              <ul className="flex flex-col gap-2">
                {list.map(note => <SoulNoteCard key={note.id} note={note} notes={notes} peek={!only} />)}
              </ul>
            </section>
          ))}
          {page && !only && <p className={QUIET}>{t('own_notes.not_all')}</p>}
          {page && only?.some(one => !all.some(note => has(note, one))) && <p className={QUIET}>{t('own_notes.not_listed')}</p>}
          {page && only && <Button variant="outline" className="h-10 self-start" onClick={() => setOnly(undefined)}>{t('own_notes.show_all')}</Button>}
        </div>
        {page && pressed?.wrong && (
          <p role="alert" className="text-destructive">
            {t(`own_notes.${pressed.wrong}`)} {pressed.wrong === 'act_failed' && pressed.code && errorMsg(pressed.code)}
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** 現在放在它眼前的全文，預設收著；這份字是寫給靈魂看的，先說「你」是誰。 */
function InView({ page }: { page: SoulNotes }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const Arrow = open ? ChevronDown : ChevronRight;
  const text = page.in_view_text;
  return (
    <section className="flex flex-col gap-2">
      <Button variant="outline" aria-expanded={open} onClick={() => setOpen(!open)} className="h-10 w-full justify-between">
        {t('own_notes.in_view')}<Arrow />
      </Button>
      {open && <p className={QUIET}>{t(`own_notes.in_view_${text ? 'for_it' : page.in_view_on ? 'empty' : 'off'}`)}</p>}
      {open && text && <p className="max-h-80 overflow-y-auto whitespace-pre-wrap break-words rounded-xl bg-muted p-3 custom-scrollbar">{showWords(text)}</p>}
    </section>
  );
}

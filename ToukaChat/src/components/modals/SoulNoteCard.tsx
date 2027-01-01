"use client";

import { useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import type { useSoulNotes } from '@/hooks/useSoulNotes';
import type { SoulNote, SoulNotePart } from '@/lib/types';
import { formatToTaipeiDate } from '@/lib/time_utils';
import { cn } from '@/lib/utils';
import { showWords } from '@/lib/visible_text';

const isAway = (part: SoulNotePart) => part.state.startsWith('away');
const dayOf = (part: SoulNotePart) => (part.at ? formatToTaipeiDate(part.at) : '');

interface SoulNoteCardProps {
  note: SoulNote;
  notes: ReturnType<typeof useSoulNotes>;
  /** 收起來的給不給「看內容」；從灰字打開的不給。 */
  peek: boolean;
}

/** 靈魂記得的一件事（ADR-0403）：每一句一行；收起來的先不印內容，只收掉舊的那一句時也一樣。 */
export function SoulNoteCard({ note, notes: { busy, pressed, act }, peek }: SoulNoteCardProps) {
  const { t } = useTranslation();
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  const justDone = !!pressed && !pressed.wrong && note.ids.includes(pressed.id);
  // 做完那一格會換樣子、換地方：焦點跟著它走，不掉到頁面最前面
  useEffect(() => { if (justDone) heading.current?.focus(); }, [justDone]);

  const title = note.title || note.parts.find(part => part.state === 'counts')?.text || '';
  const press = (part: SoulNotePart | SoulNote, action: 'put_away' | 'bring_back') => (
    // 用 aria-disabled：焦點留在按下的那個，沒做成可以直接再按
    <Button variant="outline" aria-disabled={!!busy} aria-describedby={id} onClick={() => void act(part.id, action)} className="h-10 aria-disabled:cursor-default aria-disabled:opacity-50">
      {t(`own_notes.${action}`)}
    </Button>
  );
  return (
    <li className="flex min-w-0 flex-col gap-2 rounded-xl border border-border bg-background p-3">
      <h4 ref={heading} id={id} tabIndex={-1} className={cn("rounded font-bold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary", note.away ? 'text-muted-foreground' : 'truncate')}>
        {note.away ? t('own_notes.put_away_one', { date: dayOf(note.parts[0]) || '—' }) : showWords(title)}
      </h4>
      {note.away
        ? <PutAway parts={note.parts} peek={peek}>{press(note, 'bring_back')}</PutAway>
        : note.parts.map(part => (isAway(part)
          ? (
            <div key={part.id} className="flex flex-col gap-1 text-muted-foreground">
              <p>{t('own_notes.put_away_one', { date: dayOf(part) || '—' })}</p>
              <PutAway parts={[part]} peek={peek}>{press(part, 'bring_back')}</PutAway>
            </div>
          )
          : <Words key={part.id} part={part} />))}
      {!note.away && <div className="flex justify-end">{press(note, 'put_away')}</div>}
      <p role="status" className="text-xs text-muted-foreground empty:sr-only">{busy && note.ids.includes(busy) && t('own_notes.working')}</p>
    </li>
  );
}

/** 收起來的：誰收的、看內容、放回（`children`）。 */
function PutAway({ parts, peek, children }: { parts: SoulNotePart[]; peek: boolean; children: React.ReactNode }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <p className="text-xs text-muted-foreground">{t(parts[parts.length - 1].state === 'away_by_him' ? 'own_notes.by_him' : 'own_notes.by_soul')}</p>
      {open && parts.map(part => <Words key={part.id} part={part} />)}
      <div className="flex flex-wrap justify-end gap-2">
        {peek && <Button variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)} className="h-10">{t('own_notes.show_words')}</Button>}
        {children}
      </div>
    </>
  );
}

/** 一句：日期、誰說的、原文；改掉的用淡色。 */
function Words({ part }: { part: SoulNotePart }) {
  const { t } = useTranslation();
  const about = [dayOf(part), t(`own_notes.${part.origin ?? 'not_recorded'}`), part.state === 'replaced' && t('own_notes.replaced')];
  return (
    <div className={cn("min-w-0", part.state === 'replaced' && 'text-muted-foreground')}>
      <p className="text-xs text-muted-foreground">{about.filter(Boolean).join(' · ')}</p>
      <p className="whitespace-pre-wrap break-words">{showWords(part.text)}</p>
    </div>
  );
}

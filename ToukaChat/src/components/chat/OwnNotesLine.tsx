"use client";

import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronRight, NotebookPen } from 'lucide-react';
import { SoulNotesDialog } from '@/components/modals/SoulNotesDialog';
import type { TurnNotice } from '@/lib/chat/turnNotices';

const KINDS = ['saved', 'changed', 'away', 'away_always', 'known'] as const; // 照這個順序寫

/**
 * 靈魂在這一則裡真的記下、改了、收起幾件（ADR-0403）：合成一行，只寫件數；點開才去查是哪幾件。
 * 存檔裡只有編號，忘掉以後這裡不會再說出來；參數來自存檔，壞掉的那一則略過。
 */
export function OwnNotesLine({ notices }: { notices: TurnNotice[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const done = notices.flatMap(({ params }) => {
    const kind = KINDS.find(one => one === params?.done);
    return kind && typeof params.soul === 'string' && typeof params.id === 'string' ? [{ kind, soul: params.soul, id: params.id }] : [];
  });
  if (done.length === 0) return null;
  const said = KINDS.map(kind => ({ kind, count: new Set(done.filter(one => one.kind === kind).map(one => one.id)).size }))
    .filter(({ count }) => count > 0)
    .map(({ kind, count }) => t(`own_notes.line.${kind}`, { count }));
  return (
    <>
      <button
        ref={button}
        type="button"
        data-testid="own-notes-line"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className="flex min-h-6 items-center gap-1 self-start text-left text-muted-foreground hover:text-foreground transition-colors"
      >
        <NotebookPen className="w-3.5 h-3.5 shrink-0" />
        <span className="min-w-0 break-words">{said.join(t('own_notes.line.join'))}</span>
        <span className="sr-only">{t('own_notes.line.open')}</span>
        <ChevronRight className="w-3.5 h-3.5 shrink-0" />
      </button>
      {open && (
        <SoulNotesDialog soul={done[0].soul} ids={done.map(one => one.id)} onClose={() => setOpen(false)} returnFocus={() => button.current?.focus()} />
      )}
    </>
  );
}

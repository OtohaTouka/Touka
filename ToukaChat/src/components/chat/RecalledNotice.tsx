"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, History } from 'lucide-react';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { useChat } from '@/lib/providers/ChatProvider';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { formatToTaipeiDate } from '@/lib/time_utils';

const MOST = [1, 2, 3, 4, 5, 6, 7, 8]; // 一輪最多放八則（平常的四則、他問的那段時間四則）；自己記下的最多兩件
const LAST_MS = 253_402_271_999_000; // 台北 9999 年最後一天：存檔裡的怪數字不印成日期

const textOf = (value: unknown) => (typeof value === 'string' ? value : '');
const dayOf = (at: unknown) => (typeof at === 'number' && at > 0 && at <= LAST_MS ? formatToTaipeiDate(at) : '');

/**
 * 這一輪系統想起了以前的哪幾則（ADR-0385）：收合一行灰字，點開看日期、哪段對話、靈魂自己記下的、提過幾次；他問某一段時間時，收合那行也寫翻了哪幾天。
 * 只能打開那段對話，不能跳到那一則。參數來自存檔，壞掉的只少那一點。
 */
export function RecalledNotice({ notice }: { notice: TurnNotice }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const params: Record<string, unknown> = notice.params ?? {};
  const shown = MOST.map(n => ({ id: textOf(params[`session_${n}`]), title: textOf(params[`title_${n}`]), project: textOf(params[`project_${n}`]), day: dayOf(params[`at_${n}`]) }))
    .filter(one => one.id);
  const { word, times } = params;
  const often = typeof word === 'string' && typeof times === 'number' ? { word, times } : null;
  const noted = MOST.map(n => params[`noted_${n}`]).filter(at => typeof at === 'number').map(dayOf);
  const days = [...new Set([dayOf(params.day_from), dayOf(params.day_to)])].filter(Boolean).join('～');
  if (shown.length === 0 && !often && noted.length === 0 && !days) return null;
  const said = [
    shown.length > 0 ? t('chat.turn_notice.recalled', { count: shown.length })
      : noted.length > 0 && t('chat.turn_notice.recalled_noted_only', { count: noted.length }),
    days && t('chat.turn_notice.recalled_days', { days }),
  ].filter(Boolean).join(' · ') || t('chat.turn_notice.recalled_often_only', often ?? {});
  const [first, last] = [dayOf(params.first), dayOf(params.last)];
  const Arrow = open ? ChevronDown : ChevronRight;
  return (
    <div data-testid="recalled-notice" className="text-muted-foreground">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex min-h-6 items-center gap-1 text-left hover:text-foreground transition-colors"
      >
        <History className="w-3.5 h-3.5 shrink-0" />
        <span className="min-w-0 break-words">{said}</span>
        <Arrow className="w-3.5 h-3.5 shrink-0" />
      </button>
      {open && (
        <div className="mt-1 flex flex-col gap-1 border-l-2 border-border/50 pl-3">
          <ul className="flex flex-col gap-0.5">
            {shown.map((one, index) => (
              <li key={index} className="flex min-w-0 flex-wrap items-center gap-x-2">
                <span className="flex min-h-6 min-w-0 items-center gap-2">
                  {one.day && <span className="shrink-0">{one.day}</span>}
                  <SourceTalk id={one.id} title={one.title} />
                </span>
                {one.project && <span className="min-w-0 truncate">{t('chat.turn_notice.recalled_project', { name: one.project })}</span>}
              </li>
            ))}
            {noted.map((day, index) => (
              <li key={`noted-${index}`} className="min-h-6 break-words">{t('chat.turn_notice.recalled_noted', { day })}</li>
            ))}
            {often && (
              <li className="min-h-6 break-words">
                {t('chat.turn_notice.recalled_often', often)}
                {first && last && <span className="ml-2">{t('chat.turn_notice.recalled_often_days', { first, last })}</span>}
              </li>
            )}
          </ul>
          <p className="break-words">{t('chat.turn_notice.recalled_hint')}</p>
        </div>
      )}
    </div>
  );
}

/** 那段對話：還在就能按名稱打開；清單讀好了還找不到，才說已刪除。就是現在這一段時按了不會動，只寫明是這段。 */
function SourceTalk({ id, title }: { id: string; title: string }) {
  const { t } = useTranslation();
  const { sessions, listLoaded } = useSessionList();
  const { activeSessionId, handleSwitchSession } = useChat();
  const source = sessions.find(session => session.id === id);
  const name = source?.title || title || t('projects.project_sidebar_view.untitled_session');
  if (id === activeSessionId) return <span className="min-w-0 break-words">{t('chat.turn_notice.recalled_here')}</span>;
  if (!source) return <span className="min-w-0 truncate">{name}{listLoaded && t('chat.turn_notice.recalled_gone')}</span>;
  return (
    <button
      type="button"
      onClick={() => handleSwitchSession(id)}
      aria-label={t('chat.turn_notice.recalled_open', { title: name })}
      className="min-h-6 min-w-0 truncate text-left underline underline-offset-2 hover:text-foreground transition-colors"
    >
      {name}
    </button>
  );
}

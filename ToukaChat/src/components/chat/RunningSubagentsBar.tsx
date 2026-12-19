"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Loader2 } from 'lucide-react';
import { useRunningSubagents } from './RunningSubagentsContext';

/** 最新一則回覆上方：「目前 N 個子代理在跑」，點開列出代號與目標（無痕對話不給目標）。 */
export function RunningSubagentsBar() {
  const { t } = useTranslation();
  const rows = useRunningSubagents();
  const [open, setOpen] = useState(false);
  if (rows.length === 0) return null;

  return (
    <div className="text-xs text-muted-foreground">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
        className="inline-flex items-center gap-1.5 rounded px-1 py-0.5 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <Loader2 className="animate-spin" size={12} aria-hidden />
        {t('chat.subagent.running_count', { count: rows.length })}
        {open ? <ChevronDown size={12} aria-hidden /> : <ChevronRight size={12} aria-hidden />}
      </button>
      {open && (
        <ul className="ml-5 mt-1 flex flex-col gap-0.5">
          {rows.map((row, index) => (
            <li key={`${index}:${row.call_id ?? ''}`} className="break-words">
              <span className="font-bold">{row.label}</span>
              {t('chat.subagent.separator')}
              <span>{row.goal_preview ?? t('chat.subagent.goal_hidden')}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

"use client";

import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';

interface HistoryDividerProps {
  /** 整理過的內容，要細節時由誰自己去翻；沒有靈魂的對話不給。 */
  name?: string;
  /** 接在後面的一句。 */
  hint?: string;
  className?: string;
}

/** 對話整理過的位置留的細線：這裡以前的，模型這一輪已經沒有原文。只有一行高，太長就截短。 */
export function HistoryDivider({ name, hint, className }: HistoryDividerProps) {
  const { t } = useTranslation();
  const text = name ? t('chat.history_divider.tidied_by', { name }) : t('chat.history_divider.tidied');
  const full = hint ? `${text} · ${hint}` : text;
  return (
    <div role="separator" aria-label={full} title={full}
      className={cn('flex w-full items-center gap-2 text-xs text-muted-foreground', className)}>
      <span className="h-px min-w-4 flex-1 bg-border" />
      <span className="truncate leading-4">
        {text}{hint && <span className="hidden sm:inline"> · {hint}</span>}
      </span>
      <span className="h-px min-w-4 flex-1 bg-border" />
    </div>
  );
}

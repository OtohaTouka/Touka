"use client";
/** 右欄任務清單的總覽（ADR-0343 PR 4）：目標、進度（0 步不畫進度條）、驗收結論、重新讀取。 */
import { RefreshCcw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';
import type { TaskListView } from '@/lib/types';
import { TaskStatusIcon } from './TaskStatusIcon';

interface TaskListHeaderProps {
  view: TaskListView;
  loading: boolean;
  onReload: () => void;
}

export function TaskListHeader({ view, loading, onReload }: TaskListHeaderProps) {
  const { t } = useTranslation();
  const total = view.tasks.length;
  const done = view.tasks.filter((task) => task.status === 'DONE').length;
  const progress = t('task_list.panel.progress', { done, total });
  return (
    <header className="space-y-3 border-b border-border p-4">
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-2">
          <TaskStatusIcon status={view.status} className="mt-0.5" />
          <h2 className="whitespace-pre-wrap break-words font-semibold text-foreground">{view.goal}</h2>
        </div>
        <button
          type="button"
          onClick={onReload}
          aria-label={t('task_list.panel.reload')}
          className="shrink-0 p-1 text-muted-foreground hover:text-primary"
        >
          <RefreshCcw aria-hidden className={cn('w-3.5 h-3.5', loading && 'animate-spin')} />
        </button>
      </div>
      <p className="text-xs text-muted-foreground">{progress}</p>
      {total > 0 && (
        <div
          role="progressbar"
          aria-label={progress}
          aria-valuemin={0}
          aria-valuemax={total}
          aria-valuenow={done}
          className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
        >
          <div className="h-full rounded-full bg-primary" style={{ width: `${(done / total) * 100}%` }} />
        </div>
      )}
      {view.final_verdict && (
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted-foreground">{t('task_list.panel.final_verdict')}</p>
          <p className="whitespace-pre-wrap break-words text-sm text-foreground">{view.final_verdict}</p>
        </div>
      )}
    </header>
  );
}

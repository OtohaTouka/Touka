"use client";
/**
 * 最新訊息下面的任務清單（ADR-0343 PR 4）：讀 store 的精簡版，不自己打 API。
 *
 * 放在 Virtuoso 的 Footer：Footer 每次重畫都會重新掛上，所以展開狀態放 store。做完的清單只在
 * 「在眼前做完的那一則你的訊息」還是最後一則時顯示；重新整理後沒有記號，就不顯示（右欄照樣看得到）。
 * 清單是模型寫的，一律當純文字顯示。
 */
import { ChevronDown, ChevronRight, ListChecks } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';
import { useArtifacts } from '@/hooks/useArtifacts';
import { useTaskList } from '@/hooks/useTaskList';
import { setTaskListExpanded } from '@/lib/chat/taskListStore';
import { TaskStatusIcon } from '@/components/task-list/TaskStatusIcon';

/** 超過這麼多步就在清單裡捲動，不把對話推得太遠。 */
const SCROLL_AFTER_STEPS = 8;

interface TaskListDockProps {
  sessionId: string;
  /** 最後一則你的訊息；做完的清單只在它就是做完那一輪的訊息時顯示。 */
  lastUserMessageId?: string | null;
}

function openFullList(): void {
  const artifacts = useArtifacts.getState();
  artifacts.setActiveTab('mission');
  artifacts.setIsOpen(true);
}

export function TaskListDock({ sessionId, lastUserMessageId }: TaskListDockProps) {
  const { t } = useTranslation();
  const entry = useTaskList(sessionId);
  const board = entry?.summary;
  if (!entry || !board) return null;
  const done = board.status === 'DONE';
  if (done && (!entry.doneAfter || entry.doneAfter !== lastUserMessageId)) return null;

  const expanded = entry.expanded ?? !done;
  const doneCount = board.tasks.filter((task) => task.status === 'DONE').length;
  const current = board.tasks.find((task) => task.status === 'DOING');
  const counts = { done: doneCount, total: board.tasks.length };
  const summary = current
    ? t('task_list.dock.summary_now', { ...counts, step: current.description })
    : t('task_list.dock.summary', counts);

  return (
    <section aria-label={t('task_list.tab')} className="rounded-xl border border-border bg-muted/30 text-sm">
      <div className="flex items-center gap-2 px-3 py-2">
        <button
          type="button"
          onClick={() => setTaskListExpanded(sessionId, !expanded)}
          aria-expanded={expanded}
          aria-label={t(expanded ? 'task_list.dock.collapse' : 'task_list.dock.expand')}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          {expanded
            ? <ChevronDown aria-hidden className="w-4 h-4 shrink-0 text-muted-foreground" />
            : <ChevronRight aria-hidden className="w-4 h-4 shrink-0 text-muted-foreground" />}
          <ListChecks aria-hidden className="w-4 h-4 shrink-0 text-primary" />
          <span aria-live="polite" className="truncate font-medium text-foreground">{summary}</span>
        </button>
        <button
          type="button"
          onClick={openFullList}
          className="shrink-0 text-xs text-muted-foreground hover:text-foreground"
        >
          {t('task_list.dock.open_full')}
        </button>
      </div>
      {expanded && (
        <ol className={cn(
          'space-y-1 border-t border-border px-3 py-2',
          board.tasks.length > SCROLL_AFTER_STEPS && 'max-h-64 overflow-y-auto',
        )}>
          {board.tasks.map((task) => (
            <li key={task.id} className="flex items-start gap-2">
              <TaskStatusIcon status={task.status} className="mt-0.5" />
              <div className="min-w-0">
                <p className={cn('whitespace-pre-wrap break-words', task.status === 'DONE' && 'text-muted-foreground')}>
                  {task.description}
                </p>
                {task.reason && (task.status === 'BLOCKED' || task.status === 'FAILED') && (
                  <p className="whitespace-pre-wrap break-words text-xs text-muted-foreground">{task.reason}</p>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

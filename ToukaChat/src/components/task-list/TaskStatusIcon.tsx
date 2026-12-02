"use client";
/** 任務清單每一步的狀態圖示（ADR-0343 PR 4）：停靠列與右欄共用，狀態字走翻譯。 */
import { AlertCircle, CheckCircle2, Circle, Loader2, PauseCircle, type LucideIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';
import type { TaskListSummary } from '@/lib/types';

export type TaskStatus = TaskListSummary['status'];

const ICONS: Record<TaskStatus, { icon: LucideIcon; className: string }> = {
  TODO: { icon: Circle, className: 'text-muted-foreground' },
  DOING: { icon: Loader2, className: 'text-primary animate-spin' },
  DONE: { icon: CheckCircle2, className: 'text-status-success' },
  BLOCKED: { icon: PauseCircle, className: 'text-status-warning' },
  FAILED: { icon: AlertCircle, className: 'text-status-error' },
};

export function TaskStatusIcon({ status, className }: { status: TaskStatus; className?: string }) {
  const { t } = useTranslation();
  const { icon: Icon, className: tone } = ICONS[status];
  const label = t(`task_list.status.${status}`);
  return (
    <span title={label} className="inline-flex shrink-0">
      <Icon aria-hidden className={cn('w-4 h-4', tone, className)} />
      <span className="sr-only">{label}</span>
    </span>
  );
}

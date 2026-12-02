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

/** 不認得的狀態（後端加了新的、或資料不對）：後備圖示、照原文標示，不讓整列丟錯。 */
const FALLBACK = { icon: Circle, className: 'text-muted-foreground' };

export function TaskStatusIcon({ status, className }: { status: TaskStatus; className?: string }) {
  const { t } = useTranslation();
  const known = Object.hasOwn(ICONS, status);
  const { icon: Icon, className: tone } = known ? ICONS[status] : FALLBACK;
  const label = known ? t(`task_list.status.${status}`) : String(status);
  return (
    <span title={label} className="inline-flex shrink-0">
      <Icon aria-hidden className={cn('w-4 h-4', tone, className)} />
      <span className="sr-only">{label}</span>
    </span>
  );
}

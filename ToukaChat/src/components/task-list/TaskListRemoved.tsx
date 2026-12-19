"use client";
/** 右欄任務清單的「已拿掉的步驟」（ADR-0343 PR 4）：拿掉了幾步、最近拿掉的編號與描述。 */
import { useTranslation } from 'react-i18next';
import type { TaskListView } from '@/lib/types';

export function TaskListRemoved({ view }: { view: TaskListView }) {
  const { t } = useTranslation();
  const removed = view.removed_tasks ?? [];
  if (view.removed_count === 0 && removed.length === 0) return null;
  return (
    <section className="space-y-2 border-t border-border p-4">
      <h3 className="text-xs font-medium text-muted-foreground">
        {t('task_list.removed.title', { count: view.removed_count })}
      </h3>
      <ul className="space-y-1">
        {removed.map((step, index) => (
          <li key={`${index}-${step.id}`} className="flex gap-2 text-xs text-muted-foreground">
            <span className="shrink-0 font-mono">{step.id}</span>
            <span className="whitespace-pre-wrap break-words line-through">{step.description}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

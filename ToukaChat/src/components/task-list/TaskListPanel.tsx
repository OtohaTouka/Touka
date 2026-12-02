"use client";
/**
 * 右欄的任務清單完整版（ADR-0343 PR 4），取代舊的任務看板。
 *
 * 打開時讀這段對話的完整版；之後收到比完整版新的事件（精簡版沒有審查狀態、測試紀錄與產出）再讀一次。
 * 清單是模型寫的，一律當純文字。
 */
import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { ListChecks, Loader2 } from 'lucide-react';
import { useChat } from '@/lib/providers/ChatProvider';
import { loadTaskList, useTaskList } from '@/hooks/useTaskList';
import { TaskListHeader } from './TaskListHeader';
import { TaskListStepCard } from './TaskListStepCard';
import { TaskListRemoved } from './TaskListRemoved';

function PanelMessage({ children }: { children: React.ReactNode }) {
  return <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">{children}</div>;
}

export default function TaskListPanel() {
  const { t } = useTranslation();
  const { activeSessionId } = useChat();
  const entry = useTaskList(activeSessionId);
  const stale = !!entry?.summary && (!entry.view || entry.summary.updated_at > entry.view.updated_at);

  useEffect(() => {
    if (activeSessionId) void loadTaskList(activeSessionId);
  }, [activeSessionId]);

  useEffect(() => {
    if (activeSessionId && stale) void loadTaskList(activeSessionId);
  }, [activeSessionId, stale, entry?.summary?.updated_at]);

  const reload = () => {
    if (activeSessionId) void loadTaskList(activeSessionId);
  };
  const view = entry?.view;

  if (view) {
    return (
      <div className="flex min-h-full flex-col">
        <TaskListHeader view={view} loading={!!entry?.loading} onReload={reload} />
        <ol className="space-y-2 p-4">
          {view.tasks.map((step) => <TaskListStepCard key={step.id} step={step} />)}
        </ol>
        <TaskListRemoved view={view} />
      </div>
    );
  }
  if (entry?.failed) {
    return (
      <PanelMessage>
        <p className="text-sm text-muted-foreground">{t('task_list.panel.load_failed')}</p>
        <button type="button" onClick={reload} className="text-sm text-primary hover:underline">
          {t('task_list.panel.retry')}
        </button>
      </PanelMessage>
    );
  }
  if (entry?.loading || (stale && !entry?.view)) {
    return (
      <PanelMessage>
        <Loader2 aria-hidden className="w-5 h-5 animate-spin text-primary" />
        <p className="text-sm text-muted-foreground">{t('task_list.panel.loading')}</p>
      </PanelMessage>
    );
  }
  return (
    <PanelMessage>
      <ListChecks aria-hidden className="w-6 h-6 text-muted-foreground" />
      <p className="text-sm font-medium text-foreground">{t('task_list.panel.empty_title')}</p>
      <p className="text-xs text-muted-foreground">{t('task_list.panel.empty_description')}</p>
    </PanelMessage>
  );
}

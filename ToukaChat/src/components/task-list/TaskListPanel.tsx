"use client";
/**
 * 右欄的任務清單完整版（ADR-0343 PR 4），取代舊的任務看板。
 *
 * 右欄打開時讀這段對話的完整版；開著時收到比完整版新的事件（精簡版沒有審查狀態、測試紀錄與產出）再讀。
 * 收起時不讀。讀不到時照樣畫舊的完整版，標頭下面提示可以重試。對話編號由上層傳（不用 `useChat()`：每個串流片段、每次打字都會讓整個右欄重畫）。
 * 清單是模型寫的，一律當純文字。
 */
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { ListChecks, Loader2 } from 'lucide-react';
import { loadTaskList, useTaskList } from '@/hooks/useTaskList';
import { needsFullRead } from '@/lib/chat/taskListStore';
import { TaskListHeader } from './TaskListHeader';
import { TaskListStepCard } from './TaskListStepCard';
import { TaskListRemoved } from './TaskListRemoved';

function PanelMessage({ children }: { children: React.ReactNode }) {
  return <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">{children}</div>;
}

/** 讀不到與重試：沒有完整版時佔滿右欄，有舊的完整版時放在標頭下面。 */
function LoadFailed({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <>
      <p className="text-sm text-muted-foreground">{t('task_list.panel.load_failed')}</p>
      <button type="button" onClick={onRetry} className="text-sm text-primary hover:underline">
        {t('task_list.panel.retry')}
      </button>
    </>
  );
}

interface TaskListPanelProps {
  sessionId?: string | null;
  /** 右欄有沒有打開：收起時不讀。 */
  isOpen: boolean;
}

export default function TaskListPanel({ sessionId, isOpen }: TaskListPanelProps) {
  const { t } = useTranslation();
  const entry = useTaskList(sessionId);
  const staleAt = entry && needsFullRead(entry) ? entry.version : null;
  const stale = staleAt !== null;
  // 這次打開後讀過的對話：打開（或換對話）時讀一次，之後只在又有新事件時讀
  const readFor = useRef<string | null>(null);

  useEffect(() => {
    if (!sessionId || !isOpen) {
      readFor.current = null;
      return;
    }
    if (staleAt === null && readFor.current === sessionId) return;
    readFor.current = sessionId;
    void loadTaskList(sessionId);
  }, [sessionId, isOpen, staleAt]);

  const reload = () => {
    if (sessionId) void loadTaskList(sessionId);
  };
  const view = entry?.view;

  if (view) {
    return (
      <div className="flex min-h-full flex-col">
        <TaskListHeader view={view} loading={!!entry?.loading} onReload={reload} />
        {entry?.failed && (
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2">
            <LoadFailed onRetry={reload} />
          </div>
        )}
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
        <LoadFailed onRetry={reload} />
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

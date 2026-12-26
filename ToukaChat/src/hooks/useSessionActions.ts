import { useState, useCallback, useEffect, useRef } from 'react';
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { Session } from '@/lib/types';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { useModels } from '@/lib/providers/ModelProvider';
import { formatToOpenWebUI, triggerDownload } from '@/lib/export-utils';
import { getSystemEpoch, formatToTaipeiDate } from '@/lib/time_utils';
import { errorMsg } from '@/lib/error_handler';
import { isOldHomeRefused, isSaved } from '@/lib/session_persistence';

/**
 * Hook for session operations (SOLID: SRP, DIP)
 */
export function useSessionActions() {
  const { t } = useTranslation();
  const { deleteSession: handleDeleteSession, updateSessionTitle: handleUpdateSessionTitle, sessions, splitSession } = useSessionList();
  const { selectedModel } = useModels();

  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const pendingDeletes = useRef(new Set<string>());
  const pendingTitles = useRef(new Set<string>());
  const deleteConfirmTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancelDeleteConfirmTimer = useCallback(() => {
    if (deleteConfirmTimer.current !== null) {
      clearTimeout(deleteConfirmTimer.current);
      deleteConfirmTimer.current = null;
    }
  }, []);
  useEffect(() => cancelDeleteConfirmTimer, [cancelDeleteConfirmTimer]);

  const handleDelete = useCallback(async (id: string) => {
    const session = sessions.find(s => s.id === id);
    if (session?.is_home) {
      toast.warning(t('hooks.use_session_actions.home_session_cannot_delete'));
      return;
    }
    if (pendingDeletes.current.has(id)) return;
    
    if (deleteConfirmId === id) {
      // ref 在第一個 await 前設好，包含同一次事件迴圈內的連按。
      pendingDeletes.current.add(id);
      cancelDeleteConfirmTimer();
      try {
        if (await handleDeleteSession(id)) {
          setDeleteConfirmId(current => current === id ? null : current);
        }
      } catch {
        toast.error(errorMsg("DB_DELETE_FAILED"), { id: "session-delete-failed" });
      } finally {
        pendingDeletes.current.delete(id);
      }
    } else {
      cancelDeleteConfirmTimer();
      setDeleteConfirmId(id);
      deleteConfirmTimer.current = setTimeout(() => {
        setDeleteConfirmId(current => current === id ? null : current);
        deleteConfirmTimer.current = null;
      }, 3000);
    }
  }, [sessions, deleteConfirmId, handleDeleteSession, cancelDeleteConfirmTimer, t]);

  const handleStartEdit = useCallback((session: Session) => {
    setEditingSessionId(session.id);
    setEditTitle(session.title);
  }, []);

  const handleSaveTitle = useCallback(async (id: string) => {
    if (pendingTitles.current.has(id)) return;
    pendingTitles.current.add(id);
    try {
      const result = await handleUpdateSessionTitle(id, editTitle);
      // 舊家交接開始後改不了名（ADR-0307）：標題已退回，輸入框要關，不然關不掉、一直重送
      if (isSaved(result) || isOldHomeRefused(result)) setEditingSessionId(current => current === id ? null : current);
    } catch {
      toast.error(errorMsg('SESSION_SAVE_FAILED'), { id: 'session-sync-failed' });
    } finally {
      pendingTitles.current.delete(id);
    }
  }, [editTitle, handleUpdateSessionTitle]);

  const handleExport = useCallback((session: Session) => {
    const openWebUIExport = [formatToOpenWebUI(session, selectedModel)];
    triggerDownload(openWebUIExport, `chat-export-${session.title}-${formatToTaipeiDate(getSystemEpoch())}.json`);
  }, [selectedModel]);

  const handleSplitExport = useCallback((session: Session) => splitSession(session.id), [splitSession]);

  const clearDeleteConfirm = useCallback(() => {
    cancelDeleteConfirmTimer();
    setDeleteConfirmId(null);
  }, [cancelDeleteConfirmTimer]);

  return {
    deleteConfirmId,
    editingSessionId,
    editTitle,
    setEditTitle,
    handleDelete,
    handleStartEdit,
    handleSaveTitle,
    handleExport,
    handleSplitExport,
    clearDeleteConfirm
  };
}

import { useState, useCallback, useEffect, useRef } from 'react';
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { Session, type DeleteOutcome, type SoulCopyView } from '@/lib/types';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { useModels } from '@/lib/providers/ModelProvider';
import { formatToOpenWebUI, triggerDownload } from '@/lib/export-utils';
import { getSystemEpoch, formatToTaipeiDate } from '@/lib/time_utils';
import { errorMsg } from '@/lib/error_handler';
import { isOldHomeRefused, isSaved } from '@/lib/session_persistence';

/** 刪除對話的視窗：靈魂那裡另外留了一份，問他要不要一起刪。 */
export interface SoulCopyRequest {
  id: string;
  title: string;
  view: SoulCopyView;
  state?: 'busy' | 'failed' | 'half' | 'changed';
}

/**
 * Hook for session operations (SOLID: SRP, DIP)
 */
export function useSessionActions() {
  const { t } = useTranslation();
  const { deleteSession: handleDeleteSession, findSoulCopy, updateSessionTitle: handleUpdateSessionTitle, sessions } = useSessionList();
  const { selectedModel } = useModels();

  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [soulCopy, setSoulCopy] = useState<SoulCopyRequest | null>(null);
  const asking = useRef<string | null>(null); // 正在問伺服器的那一段；選單關掉就不問了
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

  const remove = useCallback(async (id: string, soulToo?: boolean): Promise<DeleteOutcome> => {
    // ref 在第一個 await 前設好，包含同一次事件迴圈內的連按。
    pendingDeletes.current.add(id);
    try {
      return await handleDeleteSession(id, soulToo);
    } catch {
      toast.error(errorMsg("DB_DELETE_FAILED"), { id: "session-delete-failed" });
      return false;
    } finally {
      pendingDeletes.current.delete(id);
    }
  }, [handleDeleteSession]);

  /** 回傳函式：靈魂那裡另外有一份，選單完全關掉之後叫它打開視窗。沒有就照舊，再按一次才刪。 */
  const handleDelete = useCallback(async (id: string): Promise<(() => void) | undefined> => {
    const session = sessions.find(s => s.id === id);
    if (session?.is_home) {
      toast.warning(t('hooks.use_session_actions.home_session_cannot_delete'));
      return;
    }
    if (pendingDeletes.current.has(id) || asking.current === id) return;

    if (deleteConfirmId === id) {
      cancelDeleteConfirmTimer();
      if (await remove(id) === true) setDeleteConfirmId(current => current === id ? null : current);
      return;
    }
    asking.current = id;
    const view = await findSoulCopy(id);
    if (asking.current !== id) return;
    asking.current = null;
    if (!view) return; // 現在不能刪，原因已經說了
    if (view.kind !== 'none') return () => setSoulCopy({ id, title: session?.title ?? '', view });
    cancelDeleteConfirmTimer();
    setDeleteConfirmId(id);
    deleteConfirmTimer.current = setTimeout(() => {
      setDeleteConfirmId(current => current === id ? null : current);
      deleteConfirmTimer.current = null;
    }, 3000);
  }, [sessions, deleteConfirmId, remove, findSoulCopy, cancelDeleteConfirmTimer, t]);

  const answerSoulCopy = useCallback(async (soulToo: boolean) => {
    if (!soulCopy || soulCopy.state === 'busy' || pendingDeletes.current.has(soulCopy.id)) return;
    setSoulCopy({ ...soulCopy, state: 'busy' });
    const removed = await remove(soulCopy.id, soulToo);
    const now = removed === 'changed' ? await findSoulCopy(soulCopy.id) : null; // 視窗說的（有沒有別人說的話）也重查
    const view = now && now.kind !== 'none' ? now : soulCopy.view;
    setSoulCopy(removed === true ? null : { ...soulCopy, view, state: removed || 'failed' });
  }, [soulCopy, remove, findSoulCopy]);
  // 已經開始刪就停不下來：這時候按取消不關視窗，不然像是沒刪
  const cancelSoulCopy = useCallback(() => setSoulCopy(current => current?.state === 'busy' ? current : null), []);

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

  const clearDeleteConfirm = useCallback(() => {
    cancelDeleteConfirmTimer();
    asking.current = null;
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
    clearDeleteConfirm,
    soulCopy,
    answerSoulCopy,
    cancelSoulCopy
  };
}

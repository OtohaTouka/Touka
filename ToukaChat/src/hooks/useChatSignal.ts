/**
 * 這段對話現在的狀態與表情（ADR-0348）。ChatProvider 用 `useChatSignalSync` 寫，成品框讀（不必依賴
 * `useChat()`）。值沒變不寫，免得每打一個字都通知訂閱者。
 */
import { useEffect } from 'react';
import { create } from 'zustand';
import { chatSignalOf, IDLE_SIGNAL, type ChatSignal } from '@/lib/artifacts/chatSignal';
import { getLinearMessages, type TreeHistory } from '@/lib/tree_history';

interface ChatSignalStore extends ChatSignal {
  /** 目前這段對話（ADR-0348 修訂 B1）；只送給屬於它的成品。 */
  sessionId: string | null;
  update: (next: ChatSignal, sessionId: string | null) => void;
}

export const useChatSignal = create<ChatSignalStore>((set, get) => ({
  ...IDLE_SIGNAL,
  sessionId: null,
  update: (next, sessionId) => {
    const now = get();
    if (now.state !== next.state || now.emotion !== next.emotion || now.sessionId !== sessionId) {
      set({ state: next.state, emotion: next.emotion, sessionId });
    }
  },
}));

export function useChatSignalSync(isSending: boolean, history: TreeHistory, sessionId: string | null): void {
  useEffect(() => {
    useChatSignal.getState().update(chatSignalOf(getLinearMessages(history), isSending), sessionId);
  }, [isSending, history, sessionId]);
}

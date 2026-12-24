"use client";
/** 「等你回來」清單（ADR-0374）：你離開之後，這段對話裡沒有做的事；清到哪一筆由畫面說。 */
import { useCallback } from 'react';
import { usePresenceTurns } from '@/lib/chat/presenceStore';
import { getSystemEpoch } from '@/lib/time_utils';
import type { WaitingListResponse } from '@/lib/types';
import { sendToSession, useSessionResource } from './useSessionResource';

export function useWaitingList(sessionId: string, revision: string | undefined) {
  /** 這一輪已經改用沒人在場的規則：清單隨時會多，每 30 秒跟上。 */
  const isAway = useCallback(() => {
    const deadline = usePresenceTurns.getState().turns[sessionId]?.deadline;
    return deadline !== undefined && deadline <= getSystemEpoch();
  }, [sessionId]);
  const { data, failed, reload } = useSessionResource<WaitingListResponse>(sessionId, 'waiting', revision, isAway);
  const items = data?.items ?? [];

  /** 清掉這個編號和更早的；新的在前，第一筆編號最大。沒清掉就丟出去，由畫面說。 */
  const clear = async (throughId: number): Promise<void> => {
    const response = await sendToSession(sessionId, `waiting?through_id=${throughId}`, { method: 'DELETE' });
    if (response && !response.ok) throw new Error(`waiting: HTTP ${response.status}`);
    await reload();
  };

  return { items, failed, clear };
}

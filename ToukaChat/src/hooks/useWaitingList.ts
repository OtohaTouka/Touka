"use client";
/** 「等你回來」清單（ADR-0374）：你離開之後，這段對話裡沒有做的事；清掉只清畫面上看到的。 */
import { useCallback } from 'react';
import { usePresenceTurns } from '@/lib/chat/presenceStore';
import { getSystemEpoch } from '@/lib/time_utils';
import type { WaitingListResponse } from '@/lib/types';
import { sendToSession, useSessionResource } from './useSessionResource';

const NOTHING: WaitingListResponse['items'] = [];

export function useWaitingList(sessionId: string, revision: string | undefined) {
  /** 這一輪已經改用沒人在場的規則：清單隨時會多，每 30 秒跟上。 */
  const isAway = useCallback(() => {
    const deadline = usePresenceTurns.getState().turns[sessionId]?.deadline;
    return deadline !== undefined && deadline <= getSystemEpoch();
  }, [sessionId]);
  const { data, failed, reload } = useSessionResource<WaitingListResponse>(sessionId, 'waiting', revision, isAway);
  const items = data?.items ?? NOTHING;

  /** 新的在前，第一筆編號最大；之後才進來的留著。沒清掉就丟出去，由畫面說。 */
  const clear = async (): Promise<void> => {
    const response = await sendToSession(sessionId, `waiting?through_id=${items[0].id}`, { method: 'DELETE' });
    if (response && !response.ok) throw new Error(`waiting: HTTP ${response.status}`);
    await reload();
  };

  return { items, failed, clear };
}

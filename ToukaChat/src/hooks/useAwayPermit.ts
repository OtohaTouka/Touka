"use client";
/**
 * 離開許可的狀態、開啟與結束（ADR-0374）。伺服器明白拒絕（4xx）就是沒開成；出錯或太久沒有回音才重讀一次，
 * 絕不自動重送。不自己改「在場」倒數：伺服器會推 `presence_touched`。
 */
import { useState } from 'react';
import { usePresenceTurns } from '@/lib/chat/presenceStore';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { AwayPermitOpenRequest, AwayPermitStatus, AwayPermitView } from '@/lib/types';
import { sendToSession, useSessionResource } from './useSessionResource';

export type OpenResult =
  | { opened: true }
  /** `unsure`＝重讀也讀不到；`late`＝等太久不等了，伺服器可能還在做，之後才開好。 */
  | { opened: false; code?: ErrorCode; reason?: string; unsure?: boolean; late?: boolean };

interface Sent {
  /** 送出前那一張的開啟時間；沒有是 0。 */
  before: number;
  request: AwayPermitOpenRequest;
}

const isLive = ({ permit }: AwayPermitStatus) => permit !== null && permit.ended_at === null;

/** 開著的、而且是我剛送的那一張：不是送出前就有的，每一項都和送出的一樣（幾小時是算回來的，取整數）。 */
function isMine(permit: AwayPermitView | null | undefined, sent: Sent | null): boolean {
  return !!permit && !!sent && permit.ended_at === null && permit.opened_at !== sent.before
    && permit.goal === sent.request.goal && permit.max_total_usd === sent.request.max_total_usd
    && permit.max_rounds === sent.request.max_rounds && Math.round((permit.expires_at - permit.opened_at) / 3600) === sent.request.hours;
}

export function useAwayPermit(sessionId: string, revision: string | undefined) {
  const { data: status, failed, readAt, reload, setData } =
    useSessionResource<AwayPermitStatus>(sessionId, 'away-permit', revision, isLive);
  const [lost, setLost] = useState<Sent | null>(null); // 送出後不知道結果的那一次

  const open = async (request: AwayPermitOpenRequest): Promise<OpenResult> => {
    const turn = usePresenceTurns.getState().turns[sessionId];
    if (!turn) return { opened: false, reason: 'no_active_turn' };
    const sent = { before: status?.permit?.opened_at ?? 0, request };
    let late = false;
    try {
      const path = `away-permit?stream_id=${encodeURIComponent(turn.streamId)}`;
      const response = await sendToSession(sessionId, path, { method: 'POST', body: JSON.stringify(request) });
      if (!response) return { opened: false };
      if (response.ok) {
        const permit = (await response.json()) as AwayPermitView;
        // 先放進畫面：就算重讀失敗，橫幅和「結束許可」也看得到
        setData({ blocked_reason: 'already_open', maximum_usd: status?.maximum_usd ?? null, permit });
        void reload();
        return { opened: true };
      }
      if (response.status < 500) {
        const why = { code: await getResponseErrorCode(response), reason: await getResponseDetailString(response, 'reason') };
        await reload(); // 先讀完原因才重讀：重讀卡住時，這個回應也會到期、讀不出內容
        return { opened: false, ...why };
      }
    } catch (error) {
      late = error instanceof DOMException && error.name === 'TimeoutError';
      logSSOTError(error, 'useAwayPermit:open');
    }
    setLost(sent);
    const seen = await reload();
    return isMine(seen?.permit, sent) ? { opened: true } : { opened: false, unsure: seen === undefined, late };
  };

  /** 沒結束掉就丟出去，由畫面說。 */
  const end = async (): Promise<void> => {
    const response = await sendToSession(sessionId, 'away-permit', { method: 'DELETE' });
    if (response && !response.ok) throw new Error(`away-permit: HTTP ${response.status}`);
    await reload();
  };

  /** `landed`：之前不知道結果的那一次送出的內容，後來讀到其實開成了。 */
  return { status, failed, readAt, landed: isMine(status?.permit, lost) ? lost?.request : undefined, open, end };
}

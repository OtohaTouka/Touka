"use client";
/**
 * 離開許可與「等你回來」清單共用的讀取（ADR-0374）：打開對話、對話重新讀取、一輪開始／離開／回來／結束、
 * 分頁變成看得見時重讀；還要跟著看的，2 秒後補讀一次，之後每 30 秒一次。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { usePresenceTurns } from '@/lib/chat/presenceStore';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { getSystemEpoch } from '@/lib/time_utils';

const POLL_MS = 30_000;
/** 卡片 0.5 秒內收回，寫進清單最多再等 1 秒左右：離開之後補讀一次才看得到。 */
const SETTLE_MS = 2_000;
/** 伺服器一直不回時最多等這麼久（和 `useTaskList` 一樣），才會標成讀不到、按鈕才不會卡在「…中」。 */
const TIMEOUT_MS = 20_000;

/** 送到這段對話底下，太久沒有回音就丟出 `TimeoutError`；換了帳號或後端時回 null（結果不能用）。 */
export async function sendToSession(sessionId: string, path: string, init?: RequestInit): Promise<Response | null> {
  const scope = captureRequestScope();
  if (!scope) return null;
  const url = `/v1/ui/sessions/${encodeURIComponent(sessionId)}/${path}`;
  const signal = AbortSignal.timeout(TIMEOUT_MS);
  // 憑證到期時 fetchTouka 先續期，那一段不看 signal：時間到就不等了，續期好了也不會再送出去
  const late = new Promise<never>((_, fail) => { signal.addEventListener('abort', () => fail(signal.reason)); });
  const request = fetchTouka(scope.proxyOrigin, url, { ...init, nonStreaming: true, requestScope: scope, signal });
  const response = await Promise.race([late, request]);
  return isRequestScopeCurrent(scope) ? response : null;
}

interface Reading<T> {
  data: T | null;
  /** 最近一次讀不到；`data` 留著舊的。 */
  failed: boolean;
  /** 最後一次讀到的本機時間，只拿來顯示。 */
  readAt: number | null;
}

/** `isLive`：要不要一直重讀，到點時才問；要傳穩定的函式。換對話要用新的元件（`key`）。 */
export function useSessionResource<T>(
  sessionId: string, name: 'away-permit' | 'waiting', revision: string | undefined, isLive: (data: T) => boolean,
) {
  const [reading, setReading] = useState<Reading<T>>({ data: null, failed: false, readAt: null });
  const latest = useRef(reading); // 計時器要看的是現在的，不是掛上那一刻的
  const sequence = useRef(0); // 晚到的舊回應不用
  const turn = usePresenceTurns(({ turns }) => {
    const entry = turns[sessionId];
    return entry ? `${entry.streamId}:${entry.touch}` : '';
  });

  const show = useCallback((next: Reading<T>) => {
    latest.current = next;
    setReading(next);
  }, []);

  /** 手上已有伺服器給的新資料時用；之前發出的讀取作廢。 */
  const setData = useCallback((data: T | null) => {
    sequence.current += 1;
    show({ data, failed: false, readAt: getSystemEpoch() });
  }, [show]);

  /** undefined＝讀不到；null＝沒有（403、404 也算）。 */
  const reload = useCallback(async (): Promise<T | null | undefined> => {
    const mine = sequence.current += 1;
    try {
      const response = await sendToSession(sessionId, name, { cache: 'no-store' });
      if (!response) return undefined;
      const absent = response.status === 403 || response.status === 404;
      if (!absent && !response.ok) throw new Error(`${name}: HTTP ${response.status}`);
      const data = absent ? null : (await response.json()) as T;
      if (sequence.current === mine) setData(data);
      return data;
    } catch (error) {
      if (sequence.current !== mine) return undefined;
      if (!latest.current.failed) logSSOTError(error, `useSessionResource:${name}`); // 斷線一整晚只記一次
      show({ ...latest.current, failed: true });
      return undefined;
    }
  }, [sessionId, name, setData, show]);

  useEffect(() => {
    const read = () => { if (document.visibilityState === 'visible') void reload(); };
    const again = () => {
      const { data, failed } = latest.current;
      if (failed || (data !== null && isLive(data))) read();
    };
    const first = setTimeout(read, 0);
    const settle = setTimeout(again, SETTLE_MS);
    const timer = setInterval(again, POLL_MS);
    document.addEventListener('visibilitychange', read);
    return () => {
      clearTimeout(first);
      clearTimeout(settle);
      clearInterval(timer);
      document.removeEventListener('visibilitychange', read);
    };
  }, [reload, isLive, turn, revision]);

  return { ...reading, reload, setData };
}

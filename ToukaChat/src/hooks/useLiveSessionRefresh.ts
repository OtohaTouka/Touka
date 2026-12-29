import { useCallback, useEffect, useRef } from 'react';
import { subscribeCredentialScope } from '@/lib/connections';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { useStreamRegistry } from '@/lib/providers/StreamRegistryProvider';
import { LIVE_PULL_THROTTLE_MS } from '@/lib/session_activity';
import { getSystemEpoch } from '@/lib/time_utils';

export interface LiveSessionRefreshInput {
  /** 開著的對話。 */
  sessionId: string;
  /** 對話畫面開著。 */
  enabled: boolean;
  /** 活動查詢看到別處正在跑的對話（已濾掉本頁自己的）。 */
  remoteStreams: readonly string[];
  /** 開著的這段有背景活動（心跳）在跑。 */
  inBackground: boolean;
  /** 開著的這段在別處結束或被寫入（「有新內容，點一下更新」）。 */
  staleSessionId: string | null;
  clearStale: () => void;
}

type Signal = 'remote' | 'background' | 'stale' | 'foreground';

/**
 * 開著的對話跟上別處（live-refresh，ADR-0081 修訂 2026-12-08）。不另開計時器，只在有訊號時做事：
 * 別處正在跑 → 接上（沿用接回）；別處結束或被寫入、開始有背景活動 → 讀存檔換上；切回前景 → 兩件各做一次（讀存檔有節流）。
 * 本頁有這段的串流、分頁藏著、對話畫面沒開時都不做；同時只跑一個，跑的期間來的訊號排隊。
 */
export function useLiveSessionRefresh(input: LiveSessionRefreshInput): void {
  const { getStream, checkSessionStream } = useStreamRegistry();
  const { pullStoredSession } = useSessionList();
  const latest = useRef({ ...input, getStream, checkSessionStream, pullStoredSession });
  useEffect(() => { latest.current = { ...input, getStream, checkSessionStream, pullStoredSession }; });

  const running = useRef(false);
  const queued = useRef(new Set<Signal>());
  const epoch = useRef(0); // 換帳號或換後端時加一：進行中與排隊的作廢
  const order = useRef(0); // 提示之後才發出的讀取，結果才能拿來清提示
  const staleAt = useRef(0);
  const lastPull = useRef(new Map<string, number>());

  const step = useCallback(async (signal: Signal, started: number) => {
    const { sessionId: id, enabled, getStream: streamOf, checkSessionStream: check, pullStoredSession: pull } = latest.current;
    if (!enabled || !id || document.visibilityState !== 'visible' || streamOf(id)) return;
    if ((signal === 'remote' || signal === 'foreground') && (await check(id, { recheck: true }) || signal === 'remote')) return;
    if (epoch.current !== started || (signal === 'stale' && !staleAt.current)) return;
    const now = getSystemEpoch();
    if (signal === 'foreground' && now - (lastPull.current.get(id) ?? -Infinity) < LIVE_PULL_THROTTLE_MS) return;
    lastPull.current.set(id, now);
    const issued = ++order.current;
    const outcome = await pull(id);
    if (epoch.current !== started || !staleAt.current || issued < staleAt.current || outcome === 'skipped') return;
    staleAt.current = 0;
    if (outcome === 'current' && latest.current.staleSessionId === id) latest.current.clearStale();
  }, []);

  const run = useCallback(async (signal: Signal) => {
    queued.current.add(signal);
    if (running.current) return;
    running.current = true;
    try {
      for (let next = signal; queued.current.delete(next); next = queued.current.values().next().value ?? next) {
        const started = epoch.current;
        try { await step(next, started); } catch { /* 下一個訊號再試；失敗不能當作已跟上 */ }
      }
    } finally { running.current = false; }
  }, [step]);

  const { sessionId, enabled, remoteStreams, inBackground, staleSessionId } = input;
  useEffect(() => {
    if (enabled && sessionId && remoteStreams.includes(sessionId)) void run('remote');
  }, [enabled, sessionId, remoteStreams, run]);

  // 開始時心跳剛寫了提示：先讀進來，你的下一句才接在它後面（ADR-0388）
  useEffect(() => {
    if (enabled && sessionId && inBackground) void run('background');
  }, [enabled, sessionId, inBackground, run]);

  useEffect(() => {
    if (!enabled || !sessionId || staleSessionId !== sessionId) return;
    staleAt.current = order.current + 1;
    void run('stale');
  }, [enabled, sessionId, staleSessionId, run]);

  useEffect(() => {
    const pending = queued.current;
    const foreground = () => { if (document.visibilityState === 'visible') void run('foreground'); };
    document.addEventListener('visibilitychange', foreground);
    window.addEventListener('focus', foreground);
    const unsubscribe = subscribeCredentialScope(() => {
      epoch.current += 1;
      pending.clear();
      staleAt.current = 0;
    });
    return () => {
      document.removeEventListener('visibilitychange', foreground);
      window.removeEventListener('focus', foreground);
      unsubscribe();
      epoch.current += 1;
      pending.clear();
    };
  }, [run]);
}

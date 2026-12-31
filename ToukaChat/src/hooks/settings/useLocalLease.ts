import { useCallback, useEffect, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalLeaseEndRequest, LocalLeaseEndResult, LocalLeaseStatus, LocalWorkspaceProgress } from '@/lib/types';
import { askLocalBridge, LOCAL_BRIDGE_HURRY_MS, useLocalBridgeRead } from './useLocalBridgeRead';

const requestLease = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/lease', { signal });

/** 說得出那個租約不在了的狀態。 */
const SETTLED: readonly string[] = ['none', 'ended', 'ending', 'unsaved'];

/** 資料夾那邊說的：一起問的租約怎麼樣了（ADR-0398）。 */
export type LeaseTold = LocalWorkspaceProgress['lease'];

/**
 * 租約現在怎麼樣，以及要求小幫手結束它（ADR-0353 PR 7b）。有沒有結束只看重讀回來的狀態。
 * ``told`` 變成有租約了就馬上重讀；小幫手下一次輪詢才帶新租約，所以稍後再讀一次。
 */
export function useLocalLease(enabled = true, told?: LeaseTold) {
    const [refresh, setRefresh] = useState(0);
    const [sending, setSending] = useState(false);
    const [problem, setProblem] = useState<{ lease: string; kind: 'changed' | 'failed' } | null>(null);
    const lease = useLocalBridgeRead<LocalLeaseStatus>(requestLease, enabled, refresh);

    const startedNow = told === 'started' || told === 'paused';
    useEffect(() => {
        if (!startedNow) return undefined;
        const soon = [0, LOCAL_BRIDGE_HURRY_MS].map((ms) => setTimeout(() => setRefresh((value) => value + 1), ms));
        return () => soon.forEach(clearTimeout);
    }, [startedNow]);

    const end = useCallback(async (leaseId: string) => {
        setSending(true);
        setProblem(null);
        const body: LocalLeaseEndRequest = { lease_id: leaseId };
        const result = await askLocalBridge<LocalLeaseEndResult>((signal) =>
            fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/lease/end', {
                method: 'POST',
                signal,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            }),
        );
        if (result?.status !== 'ending') setProblem({ lease: leaseId, kind: result?.status ?? 'failed' });
        setSending(false);
        setRefresh((value) => value + 1);
    }, []);

    // 那個租約已經在結束、換掉了就不用再說；看不到時留著
    const seen = lease.kind === 'loaded' ? lease.data : null;
    const replaced = problem?.kind === 'failed' && !!seen?.lease_id && seen.lease_id !== problem.lease;
    if (problem && seen && (replaced || SETTLED.includes(seen.state))) setProblem(null);

    return { lease, sending, problem: problem?.kind ?? null, end };
}

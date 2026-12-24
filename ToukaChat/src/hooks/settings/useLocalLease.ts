import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalLeaseEndRequest, LocalLeaseEndResult, LocalLeaseStatus } from '@/lib/types';
import { askLocalBridge, useLocalBridgeRead } from './useLocalBridgeRead';

const requestLease = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/lease', { signal });

/** 說得出那個租約不在了的狀態。 */
const SETTLED: readonly string[] = ['none', 'ended', 'ending', 'unsaved'];

/** 租約現在怎麼樣，以及要求小幫手結束它（ADR-0353 PR 7b）。有沒有結束只看重讀回來的狀態。 */
export function useLocalLease(enabled = true) {
    const [refresh, setRefresh] = useState(0);
    const [sending, setSending] = useState(false);
    const [problem, setProblem] = useState<{ lease: string; kind: 'changed' | 'failed' } | null>(null);
    const lease = useLocalBridgeRead<LocalLeaseStatus>(requestLease, enabled, refresh);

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

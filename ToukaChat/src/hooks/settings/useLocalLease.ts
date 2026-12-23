import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalLeaseEndRequest, LocalLeaseEndResult, LocalLeaseStatus } from '@/lib/types';
import { askLocalBridge, useLocalBridgeRead } from './useLocalBridgeRead';

const requestLease = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/lease', { signal });

/** 租約現在怎麼樣，以及要求小幫手結束它（ADR-0353 PR 7b）。有沒有結束只看重讀回來的狀態。 */
export function useLocalLease() {
    const [refresh, setRefresh] = useState(0);
    const [sending, setSending] = useState(false);
    const [problem, setProblem] = useState<{ lease: string; kind: 'changed' | 'failed' } | null>(null);
    const lease = useLocalBridgeRead<LocalLeaseStatus>(requestLease, true, refresh);

    const end = useCallback(async (leaseId: string) => {
        setSending(true);
        setProblem(null);
        const body: LocalLeaseEndRequest = { lease_id: leaseId };
        const result = await askLocalBridge<LocalLeaseEndResult>(() =>
            fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/lease/end', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            }),
        );
        if (result?.status !== 'ending') setProblem({ lease: leaseId, kind: result?.status ?? 'failed' });
        setSending(false);
        setRefresh((value) => value + 1);
    }, []);

    return { lease, sending, problem, end };
}

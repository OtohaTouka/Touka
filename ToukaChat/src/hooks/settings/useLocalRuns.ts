import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalRunList, LocalRunStopRequest, LocalRunStopResult } from '@/lib/types';
import { askLocalBridge, useLocalBridgeRead } from './useLocalBridgeRead';

const requestRuns = () => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/runs');

/** 在使用者電腦上跑的程式，以及停掉其中一個（ADR-0353 PR 7b）；``failed`` 是不確定有沒有送到。 */
export function useLocalRuns() {
    const [refresh, setRefresh] = useState(0);
    const [sending, setSending] = useState<readonly string[]>([]);
    const [answer, setAnswer] = useState<LocalRunStopResult['status'] | 'failed' | null>(null);
    const runs = useLocalBridgeRead<LocalRunList>(requestRuns, true, refresh);

    const stop = useCallback(async (job: string) => {
        setSending((jobs) => [...jobs, job]);
        setAnswer(null);
        const body: LocalRunStopRequest = { id: job };
        const result = await askLocalBridge<LocalRunStopResult>(() =>
            fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/runs/stop', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            }),
        );
        setAnswer(result?.status ?? 'failed');
        setSending((jobs) => jobs.filter((one) => one !== job));
        setRefresh((value) => value + 1);
    }, []);

    return { runs, sending, answer, stop };
}

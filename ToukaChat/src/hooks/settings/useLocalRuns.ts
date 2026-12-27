import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalRunList, LocalRunStopRequest, LocalRunStopResult, LocalRunView } from '@/lib/types';
import { askLocalBridge, useLocalBridgeRead } from './useLocalBridgeRead';

const requestRuns = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/runs', { signal });

/** 停止的回答，一個程式一份；``failed`` 是不確定有沒有送到。 */
interface StopAnswer {
    job: string;
    command: string;
    status: LocalRunStopResult['status'] | 'failed';
}

/** 在使用者電腦上跑的程式，以及停掉其中一個（ADR-0353 PR 7b）。 */
export function useLocalRuns() {
    const [refresh, setRefresh] = useState(0);
    const [sending, setSending] = useState<readonly string[]>([]);
    const [answers, setAnswers] = useState<readonly StopAnswer[]>([]);
    const runs = useLocalBridgeRead<LocalRunList>(requestRuns, true, refresh);

    const stop = useCallback(async ({ job, command }: LocalRunView) => {
        setSending((jobs) => [...jobs, job]);
        setAnswers((all) => all.filter((one) => one.job !== job));
        const body: LocalRunStopRequest = { id: job };
        const result = await askLocalBridge<LocalRunStopResult>((signal) =>
            fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/runs/stop', {
                method: 'POST',
                signal,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            }),
        );
        setAnswers((all) => [...all, { job, command, status: result?.status ?? 'failed' }]);
        setSending((jobs) => jobs.filter((one) => one !== job));
        setRefresh((value) => value + 1);
    }, []);

    // 從在跑的清單消失才算停了，那時就不用再說；看不到清單時留著
    const running = runs.kind === 'loaded' && runs.data.state === 'ok' ? (runs.data.running ?? []) : null;
    const left = answers.filter((one) => !running || running.some((row) => row.job === one.job));
    if (left.length < answers.length) setAnswers(left);

    return { runs, sending, answers, stop };
}

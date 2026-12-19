import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import type { DevChannelHistory } from '@/lib/types';

const HISTORY_PATH = '/v1/dev-channel/admin/history';

async function requestHistory(): Promise<DevChannelHistory | null> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), HISTORY_PATH);
        return res.ok ? ((await res.json()) as DevChannelHistory) : null;
    } catch (err) {
        logSSOTError(err, 'useDevChannelHistory');
        return null;
    }
}

/**
 * 開發者通道的全部回報與公告（ADR-0335 PR 2）。讀不到時標 `failed`，不當成沒有回報；
 * 連按重新整理時只採用最後一次請求的結果。
 */
export function useDevChannelHistory() {
    const [history, setHistory] = useState<DevChannelHistory | null>(null);
    const [failed, setFailed] = useState(false);
    const latest = useRef(0);

    const apply = useCallback((mine: number, next: DevChannelHistory | null) => {
        if (mine !== latest.current) return; // 之後又發了請求，這個結果作廢
        setFailed(next === null);
        if (next !== null) setHistory(next);
    }, []);

    const refresh = useCallback(async () => {
        latest.current += 1;
        const mine = latest.current;
        apply(mine, await requestHistory());
    }, [apply]);

    useEffect(() => {
        latest.current += 1;
        const mine = latest.current;
        void requestHistory().then((next) => apply(mine, next));
        return () => {
            latest.current += 1; // 離開分頁後回來的結果不再套用
        };
    }, [apply]);

    return { history, failed, refresh };
}

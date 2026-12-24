import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { LocalFolderSoulsRequest, LocalFolderSoulsResult } from '@/lib/types';
import { LOCAL_BRIDGE_TIMEOUT_MS } from './useLocalBridgeRead';

const SOULS_PATH = '/v1/local-bridge/folders/souls';

/** 設定頁自己的畫面狀態：改好了、被拒絕（有原因）、沒收到結果（不知道有沒有改）。 */
export type SoulsOutcome =
    | { kind: 'done'; stillStopping: number; unseen: boolean }
    | { kind: 'refused'; code: ErrorCode }
    | { kind: 'failed' };

async function outcomeFrom(res: Response): Promise<SoulsOutcome> {
    if (res.ok) {
        const { still_stopping, unseen } = (await res.json()) as LocalFolderSoulsResult;
        return { kind: 'done', stillStopping: still_stopping, unseen };
    }
    const code = await getResponseErrorCode(res);
    return code ? { kind: 'refused', code } : { kind: 'failed' };
}

/**
 * 給或拿掉能用一個資料夾的靈魂（ADR-0377）；在 Touka 改了就生效，不用到小幫手按。
 * ``target`` 是最近一次改的資料夾：結果顯示在它那一列，那一列不在了就放別的地方。
 */
export function useLocalFolderSouls() {
    const [pending, setPending] = useState(false);
    const [outcome, setOutcome] = useState<SoulsOutcome | null>(null);
    const [target, setTarget] = useState('');

    const change = useCallback(async (id: string, souls: string[], give: boolean): Promise<void> => {
        setPending(true);
        setOutcome(null);
        setTarget(id);
        let next: SoulsOutcome;
        try {
            const body: LocalFolderSoulsRequest = { id, souls };
            const res = await fetchTouka(getActiveProxyUrl(), give ? SOULS_PATH : `${SOULS_PATH}/remove`, {
                method: 'POST',
                body: JSON.stringify(body),
                signal: AbortSignal.timeout(LOCAL_BRIDGE_TIMEOUT_MS),
            });
            next = await outcomeFrom(res);
        } catch (err) {
            logSSOTError(err, 'useLocalFolderSouls');
            next = { kind: 'failed' };
        }
        setOutcome(next);
        setPending(false);
    }, []);

    return { pending, outcome, target, change };
}

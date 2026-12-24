import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { LocalFolderSoulsRequest, LocalFolderSoulsResult } from '@/lib/types';

const SOULS_PATH = '/v1/local-bridge/folders/souls';

/** 設定頁自己的畫面狀態：改好了、被拒絕（有原因）、沒收到結果（不知道有沒有改）。 */
export type SoulsOutcome =
    | { kind: 'done'; stillStopping: number }
    | { kind: 'refused'; code: ErrorCode }
    | { kind: 'failed' };

async function outcomeFrom(res: Response): Promise<SoulsOutcome> {
    if (res.ok) {
        const { still_stopping } = (await res.json()) as LocalFolderSoulsResult;
        return { kind: 'done', stillStopping: still_stopping };
    }
    const code = await getResponseErrorCode(res);
    return code ? { kind: 'refused', code } : { kind: 'failed' };
}

/** 給或拿掉能用一個資料夾的靈魂（ADR-0378）；在 Touka 改了就生效，不用到小幫手按。 */
export function useLocalFolderSouls() {
    const [pending, setPending] = useState(false);
    const [outcome, setOutcome] = useState<SoulsOutcome | null>(null);

    const change = useCallback(async (id: string, souls: string[], give: boolean): Promise<void> => {
        setPending(true);
        setOutcome(null);
        let next: SoulsOutcome;
        try {
            const body: LocalFolderSoulsRequest = { id, souls };
            const res = await fetchTouka(getActiveProxyUrl(), give ? SOULS_PATH : `${SOULS_PATH}/remove`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            next = await outcomeFrom(res);
        } catch (err) {
            logSSOTError(err, 'useLocalFolderSouls');
            next = { kind: 'failed' };
        }
        setOutcome(next);
        setPending(false);
    }, []);

    return { pending, outcome, change };
}

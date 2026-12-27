import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { errorMsg, getErrorMessage, logSSOTError } from '@/lib/error_handler';
import type { ClosedTalks, OpenedTalks } from '@/lib/types';

const PATH = '/v1/ui/closed-talks';

/** 靈魂想不起來的舊對話，和打開它們（ADR-0277）；還沒讀到、讀不到是空的，讀不到另外說。 */
export function useClosedTalks() {
    const { t } = useTranslation();
    const [found, setFound] = useState<ClosedTalks>({ session_ids: [], left_out: 0 });
    const [busy, setBusy] = useState(false);

    const ask = useCallback(async <T,>(path: string, init: RequestInit): Promise<T | null> => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), path, init);
            if (res.ok) return (await res.json()) as T;
            toast.error(await getErrorMessage(res));
        } catch (err) {
            logSSOTError(err, 'useClosedTalks');
            toast.error(errorMsg('SYSTEM_ERROR'));
        }
        return null;
    }, []);

    const load = useCallback(() => ask<ClosedTalks>(PATH, { method: 'GET' }).then(now => {
        if (now) setFound(now);
    }), [ask]);
    useEffect(() => { void load(); }, [load]);

    const open = async (ids: string[]) => {
        setBusy(true);
        const done = await ask<OpenedTalks>(`${PATH}/open`, { method: 'POST', body: JSON.stringify({ session_ids: ids }) });
        if (done) toast.success(t('settings.general_tab.closed_talks_opened', { count: done.opened }));
        await load(); // 沒打開的還在清單上；沒收到結果時也重看一次
        setBusy(false);
        return done !== null;
    };

    return { ids: found.session_ids, leftOut: found.left_out, busy, open };
}

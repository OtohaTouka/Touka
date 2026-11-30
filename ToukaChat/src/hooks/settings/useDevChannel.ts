import { useCallback, useEffect, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { DevChannelStatus, DevCredentialCreated } from '@/lib/types';

const STATUS_PATH = '/v1/dev-channel/admin/status';
const SWITCH_PATH = '/v1/dev-channel/admin/switch';
const CREDENTIAL_PATH = '/v1/dev-channel/admin/credential';

/** 動作的結果；失敗時盡量帶回後端錯誤碼，畫面照錯誤碼說原因。 */
export type DevChannelActionResult = { ok: true } | { ok: false; code?: ErrorCode };

type Sent = { done: true; res: Response } | { done: false; result: DevChannelActionResult };

async function send(path: string, init: RequestInit, label: string): Promise<Sent> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), path, init);
        if (res.ok) return { done: true, res };
        const code = await getResponseErrorCode(res);
        return { done: false, result: code ? { ok: false, code } : { ok: false } };
    } catch (err) {
        logSSOTError(err, `useDevChannel:${label}`);
        return { done: false, result: { ok: false } };
    }
}

async function requestStatus(): Promise<DevChannelStatus | null> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), STATUS_PATH);
        return res.ok ? ((await res.json()) as DevChannelStatus) : null;
    } catch (err) {
        logSSOTError(err, 'useDevChannel:status');
        return null;
    }
}

/**
 * 開發者通道設定頁的開關與憑證（ADR-0335 PR 2）。憑證明文只放在這個 hook 的記憶體，
 * 不寫進瀏覽器儲存；狀態顯示沒有憑證時（作廢或換人打開）一併清掉。
 */
export function useDevChannel() {
    const [status, setStatus] = useState<DevChannelStatus | null>(null);
    const [failed, setFailed] = useState(false);
    const [token, setToken] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);

    const applyStatus = useCallback((next: DevChannelStatus | null) => {
        setFailed(next === null);
        if (next === null) return;
        setStatus(next);
        if (!next.has_credential) setToken(null);
    }, []);

    useEffect(() => {
        let active = true;
        void requestStatus().then((next) => {
            if (active) applyStatus(next);
        });
        return () => {
            active = false;
        };
    }, [applyStatus]);

    const perform = useCallback(
        async (
            path: string,
            init: RequestInit,
            label: string,
            onDone: (res: Response) => Promise<void>,
        ): Promise<DevChannelActionResult> => {
            setBusy(true);
            try {
                const sent = await send(path, init, label);
                if (!sent.done) return sent.result;
                await onDone(sent.res);
                return { ok: true };
            } catch (err) {
                logSSOTError(err, `useDevChannel:${label}`);
                return { ok: false };
            } finally {
                setBusy(false);
            }
        },
        [],
    );

    const setSwitch = useCallback(
        (enabled: boolean) =>
            perform(
                SWITCH_PATH,
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled }),
                },
                'switch',
                async (res) => applyStatus((await res.json()) as DevChannelStatus),
            ),
        [perform, applyStatus],
    );

    const createCredential = useCallback(
        () =>
            perform(CREDENTIAL_PATH, { method: 'POST' }, 'create', async (res) => {
                setToken(((await res.json()) as DevCredentialCreated).token);
                const next = await requestStatus();
                // 補讀失敗時不改成「讀取失敗」：明文已產生、舊的已作廢，要讓人看得到這唯一一次
                if (next) applyStatus(next);
                else setStatus((prev) => (prev ? { ...prev, has_credential: true } : prev));
            }),
        [perform, applyStatus],
    );

    const revokeCredential = useCallback(
        () =>
            perform(CREDENTIAL_PATH, { method: 'DELETE' }, 'revoke', async (res) => {
                setToken(null);
                applyStatus((await res.json()) as DevChannelStatus);
            }),
        [perform, applyStatus],
    );

    const hideToken = useCallback(() => setToken(null), []);

    const reload = useCallback(async () => applyStatus(await requestStatus()), [applyStatus]);

    return { status, failed, token, busy, setSwitch, createCredential, revokeCredential, hideToken, reload };
}

import { useLayoutEffect, useState } from 'react';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import { LOCAL_HELPER_REFRESH_MS } from './useLocalHelper';

const FORBIDDEN = 403;
/** 這麼久沒有回來就當沒收到：不一直顯示舊的，按鈕也不一直停用。 */
export const LOCAL_BRIDGE_TIMEOUT_MS = 30_000;
/** 有事情正在做的時候，隔這麼久看一次。 */
export const LOCAL_BRIDGE_HURRY_MS = 2_000;

type BridgeRequest = (signal: AbortSignal) => Promise<Response>;

export type LocalBridgeRead<T> =
    | { kind: 'loading' }
    | { kind: 'denied' }
    | { kind: 'failed'; code?: ErrorCode }
    | { kind: 'loaded'; data: T };

async function readOnce<T>(request: BridgeRequest): Promise<LocalBridgeRead<T>> {
    try {
        const res = await request(AbortSignal.timeout(LOCAL_BRIDGE_TIMEOUT_MS));
        if (res.status === FORBIDDEN) return { kind: 'denied' };
        if (!res.ok) return { kind: 'failed', code: await getResponseErrorCode(res) };
        return { kind: 'loaded', data: (await res.json()) as T };
    } catch (err) {
        logSSOTError(err, 'useLocalBridgeRead');
        return { kind: 'failed' };
    }
}

/**
 * 定時讀一樣只給配對的人看的東西（開放名單、租約、在跑的程式）：只放在這裡的記憶體，不寫進瀏覽器
 * 儲存。不是配對的人就停止讀取，不每 10 秒記一次錯。``refresh`` 變了就馬上再讀一次。
 * ``hurry`` 說這一份還沒有結論時改成 2 秒看一次；讀不到就回到 10 秒，不每 2 秒記一次錯。
 * ``request`` 和 ``hurry`` 要寫在元件外面：每次都是同一個函式，才不會一直重讀。
 * 每次讀完都是新的一份，內容一樣也是：畫面靠它知道重讀好了，才讓人再改。
 */
export function useLocalBridgeRead<T>(
    request: BridgeRequest,
    enabled: boolean,
    refresh: number,
    hurry?: (data: T) => boolean,
): LocalBridgeRead<T> {
    const [read, setRead] = useState<LocalBridgeRead<T>>({ kind: 'loading' });

    // 換 refresh 的那一次畫面一畫好就丟掉路上的舊回應：之後換的每一份，都是換了之後才問的
    useLayoutEffect(() => {
        if (!enabled) return undefined;
        let active = true;
        let sent = 0;
        let shown = 0;
        let pace = LOCAL_HELPER_REFRESH_MS;
        let waited = 0;
        const load = () => {
            const turn = (sent += 1);
            waited = 0;
            void readOnce<T>(request).then((next) => {
                if (!active || turn < shown) return; // 慢的舊回應不蓋掉新的
                shown = turn;
                setRead(next);
                if (next.kind === 'denied') {
                    // 路上還沒回來的也不用了
                    active = false;
                    clearInterval(timer);
                    return;
                }
                const wanted = next.kind === 'loaded' && hurry?.(next.data) ? LOCAL_BRIDGE_HURRY_MS : LOCAL_HELPER_REFRESH_MS;
                if (wanted === pace) return;
                clearInterval(timer);
                pace = wanted;
                timer = setInterval(tick, pace);
            });
        };
        const tick = () => {
            waited += pace;
            // 上一個還沒回來就先不送；卡住的話，等滿 10 秒照送
            if (shown === sent || waited >= LOCAL_HELPER_REFRESH_MS) load();
        };
        // load 的回呼是非同步的，一定在 timer 設好之後才跑
        let timer = setInterval(tick, pace);
        load();
        return () => {
            active = false;
            clearInterval(timer);
        };
    }, [request, enabled, refresh, hurry]);

    return read;
}

/** 送一個要求；被拒或沒收到回覆都是 ``null``，那時畫面要說「不確定」。 */
export async function askLocalBridge<T>(request: BridgeRequest): Promise<T | null> {
    try {
        const res = await request(AbortSignal.timeout(LOCAL_BRIDGE_TIMEOUT_MS));
        return res.ok ? ((await res.json()) as T) : null;
    } catch (err) {
        logSSOTError(err, 'askLocalBridge');
        return null;
    }
}

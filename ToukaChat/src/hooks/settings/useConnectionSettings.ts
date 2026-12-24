import { useCallback, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { useConfirmToast } from '@/hooks/useConfirmToast';
import { useStoredConnections } from '@/hooks/useStoredConnections';
import { Connection, ConnectionsSaved } from '@/lib/types';
import { applyConnectionEdit, type ConnectionDraft } from '@/lib/connectionEdit';
import {
    PROXY_PROBE_TIMEOUT_MS,
    activeProxyUrlOf,
    captureRequestScope,
    fetchTouka,
    getActiveProxyUrl,
    isProxyReachable,
    isRequestScopeCurrent,
    keepActiveProxy,
    logoutTouka,
    maskConnectionKeys,
    proxyDisplayUrl,
    publishConnections,
    type RequestScope,
} from '@/lib/connections';
import { getSystemEpoch } from '@/lib/time_utils';
import { logSSOTError, errorMsg, getConfigProblem } from '@/lib/error_handler';

export function useConnectionSettings(onConnectionsUpdated?: () => void) {
    const { t } = useTranslation();
    const { confirmToast } = useConfirmToast();
    // 瀏覽器裡只存遮罩（useStoredConnections）；這次輸入的金鑰真值只在記憶體裡，隨下面的 POST 送給後端。
    const [connections, setConnections] = useStoredConnections();
    // 後端 GET /status 以 connection id 為 key，值為已消毒的 'ok' / 'connection_error'（禁令 23）。
    const [connectionStatus, setConnectionStatus] = useState<Record<string, string>>({});
    // 最近一次讀取失敗的原因；這時畫面上是瀏覽器記得的舊清單，存回去會蓋掉後端那份（ADR-0361）。
    const [loadProblem, setLoadProblem] = useState<string | null>(null);
    const switching = useRef(false);

    const fetchConnections = useCallback(async () => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const cRes = await fetchTouka(proxyUrl, "/v1/ui/connections");
            if (!cRes.ok) {
                const problem = await getConfigProblem(cRes) ?? errorMsg('CONFIG_LOAD_FAILED');
                if (proxyUrl === getActiveProxyUrl()) setLoadProblem(problem);
            } else {
                const conns = await cRes.json();
                if (proxyUrl === getActiveProxyUrl()) setLoadProblem(null);
                // 等回應的時候已換後端，這份清單就不是現在這台的了。
                if (conns && Array.isArray(conns) && conns.length > 0 && proxyUrl === getActiveProxyUrl()) {
                    setConnections(keepActiveProxy(conns)); // useLocalStorage 自動持久化
                }
            }
        } catch (err) {
            logSSOTError(err, "useConnectionSettings:fetch");
            setLoadProblem(errorMsg('CONFIG_LOAD_FAILED'));
        }
    }, [setConnections]);

    const fetchConnectionStatus = useCallback(async (): Promise<Record<string, string>> => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, "/v1/ui/connections/status");
            if (res.ok) {
                const data = await res.json();
                if (data && typeof data === 'object') {
                    const statusMap = data as Record<string, string>;
                    setConnectionStatus(statusMap);
                    return statusMap;
                }
            }
        } catch (err) {
            logSSOTError(err, "useConnectionSettings:status");
        }
        return {};
    }, []);

    // 主動測試已儲存的連線：重用既有 refresh→status 鏈（零新後端）。
    // 注意語意：後端被動掃描「抓不到模型不報錯」，故成功＝「連線可達/無掃描錯誤」而非「確認可用」。
    const testConnection = async (id: string): Promise<void> => {
        const proxyUrl = getActiveProxyUrl();
        try {
            await fetchTouka(proxyUrl, "/v1/models/refresh", { method: 'POST' });
            const statusMap = await fetchConnectionStatus();
            if (statusMap[id] === 'connection_error') {
                toast.error(t('settings.connection_item.test_failed'));
            } else {
                toast.success(t('settings.connection_item.test_ok'));
            }
        } catch (err) {
            logSSOTError(err, "useConnectionSettings:test");
            toast.error(errorMsg('NETWORK_CONNECTION_ERROR'));
        }
    };

    // 換後端：確認新網址是 Touka → 向舊後端登出 → 切過去（AuthGuard 回登入頁，登入頁顯示目前網址）。
    // 清單不送給任何後端：舊的快要不算數，新的還沒登入。這次輸入、還沒存到後端的金鑰不會帶過去，
    // 本機只留遮罩；新後端收到遮罩時沒有真值可保留，存成沒有金鑰，要在新後端重新輸入。
    const switchProxy = async (newConns: Connection[], next: string, scope: RequestScope | null) => {
        if (switching.current || !scope || !isRequestScopeCurrent(scope)) return;
        switching.current = true;
        const url = proxyDisplayUrl(next);
        const toastId = toast.loading(t('settings.connections_tab.proxy_checking', { url }));
        try {
            if (!await isProxyReachable(next)) {
                toast.error(t('settings.connections_tab.proxy_unreachable', { url }), { id: toastId });
                return;
            }
            // 探測最長幾秒，這段時間可能已登出或別的分頁已換網址；那時已經不是當初確認的狀態。
            if (!isRequestScopeCurrent(scope)) {
                toast.dismiss(toastId);
                return;
            }
            // 舊後端刪掉 cookie 才切，新網址第一個請求就不帶 cookie；舊後端連不上時等到上限照樣切。
            // 換網址就是登出舊後端的所有地方（ADR-0297）；不丟錯，舊後端連不上時等到上限照樣切
            await logoutTouka(scope.proxyOrigin, AbortSignal.timeout(PROXY_PROBE_TIMEOUT_MS), 'everywhere');
            toast.dismiss(toastId);
            if (getActiveProxyUrl() !== scope.proxyOrigin) return;
            publishConnections(newConns);
            setConnections(newConns);
        } finally {
            switching.current = false;
        }
    };

    const saveConnections = async (newConns: Connection[]): Promise<boolean> => {
        if (switching.current) return false;
        const proxyUrl = getActiveProxyUrl();
        const next = activeProxyUrlOf(newConns);
        if (next !== proxyUrl) {
            const scope = captureRequestScope();
            confirmToast(
                t('settings.connections_tab.proxy_switch_confirm', { url: proxyDisplayUrl(next) }),
                () => switchProxy(newConns, next, scope),
                t('settings.connections_tab.proxy_switch_confirm_label'),
            );
            return false;
        }

        if (loadProblem) {
            toast.error(loadProblem);
            return false;
        }
        const prev = connections; // 失敗時還原樂觀更新，避免 UI 與後端不一致
        publishConnections(newConns);
        setConnections(newConns); // useLocalStorage 自動持久化

        let reason: string | undefined;
        try {
            const res = await fetchTouka(proxyUrl, "/v1/ui/connections", {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(newConns)
            });
            if (!res.ok) {
                reason = await getConfigProblem(res);
                throw new Error(`save connections ${res.status}`);
            }
            const saved = (await res.json().catch(() => ({}))) as Partial<ConnectionsSaved>;
            // 後端已收下真值：記憶體裡也只留遮罩，之後的存檔不會再送一次舊值（讀回清單失敗或回空清單時也一樣）。
            if (getActiveProxyUrl() === proxyUrl) setConnections(maskConnectionKeys(newConns));
            // 已經存好了：下面三步失敗只記錄，不還原畫面、不說存檔失敗（後兩步自己會接住錯誤）。
            await fetchTouka(proxyUrl, "/v1/models/refresh", { method: 'POST' })
                .catch(err => logSSOTError(err, "useConnectionSettings:refresh"));
            if (onConnectionsUpdated) onConnectionsUpdated();
            await fetchConnections();
            await fetchConnectionStatus();
            const names = saved.keys_missing?.join(', ');
            if (names) toast.warning(t('settings.connections_tab.keys_missing', { names }));
            else toast.success(t('settings.connections_tab.saved'));
            return true;
        } catch (_err) {
            logSSOTError(_err, "useConnectionSettings:sync");
            if (getActiveProxyUrl() === proxyUrl) setConnections(prev); // 還原；網址已被別處換掉就不蓋回舊的
            toast.error(reason ?? errorMsg('CONFIG_SAVE_FAILED'));
            return false;
        }
    };

    const addConnection = (conn: Omit<Connection, 'id'>) => {
        const newConns = [...connections, { ...conn, id: "conn-" + getSystemEpoch() }];
        saveConnections(newConns);
    };

    const removeConnection = (id: string) => {
        saveConnections(connections.filter(c => c.id !== id));
    };

    // 編輯：金鑰保留邏輯交給共用純函式 applyConnectionEdit（changeKey=false 時保留既有金鑰）。
    // 回傳有沒有存好，表單才知道能不能關。
    const updateConnection = (id: string, draft: ConnectionDraft, changeKey: boolean) => {
        return saveConnections(
            connections.map(c => c.id === id ? applyConnectionEdit(c, draft, changeKey) : c));
    };

    return {
        connections,
        connectionStatus,
        loadProblem,
        fetchConnections,
        fetchConnectionStatus,
        testConnection,
        saveConnections,
        addConnection,
        removeConnection,
        updateConnection
    };
}

"use client";
import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ErrorCode } from '@/lib/error_codes';
import type { ReviewGrantList, ReviewGrantView } from '@/lib/types';

export type ReviewGrantRemoval = { ok: true } | { ok: false; code?: ErrorCode };

/**
 * `ready`：讀過了；`failed`：讀不到（不當成沒有）；`code` 是伺服器說的原因，
 * 例如要先完成本人驗證、還原還沒收尾；`denied`：不是專案主人或管理員。
 */
type Loaded = { grants: ReviewGrantView[]; ready: boolean; failed: boolean; denied?: true; code?: ErrorCode };

const NOTHING: Loaded = { grants: [], ready: true, failed: false };

function grantsPath(projectId: string, grantId?: string): string {
    const base = `/v1/ui/projects/${encodeURIComponent(projectId)}/review-grants`;
    return grantId === undefined ? base : `${base}/${encodeURIComponent(grantId)}`;
}

async function fetchGrants(projectId: string): Promise<Loaded> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), grantsPath(projectId));
        if (!res.ok) {
            const code = await getResponseErrorCode(res);
            // 只有專案主人和管理員能看：其他看得到專案的人就是沒有這一區，不是錯誤
            if (code === 'AUTH_PERMISSION_DENIED') return { ...NOTHING, denied: true };
            logSSOTError(new Error(`load failed: HTTP ${res.status}`), 'useProjectReviewGrants:load');
            return { grants: [], ready: true, failed: true, code };
        }
        return { grants: ((await res.json()) as ReviewGrantList).grants, ready: true, failed: false };
    } catch (error) {
        logSSOTError(error, 'useProjectReviewGrants:load');
        return { grants: [], ready: true, failed: true };
    }
}

/**
 * 專案的授權清單（ADR-0357）：讀與刪；新增只有審查員能做，這裡沒有。
 * `refresh` 變了就重讀。
 */
export function useProjectReviewGrants(projectId: string, refresh: number) {
    const [loaded, setLoaded] = useState<Loaded>({ ...NOTHING, ready: false });
    const newest = useRef(0); // 只收最後一次讀取的結果，晚到的舊回應不會把刪掉的放回來

    const load = useCallback(async () => {
        newest.current += 1;
        const turn = newest.current;
        const next = await fetchGrants(projectId);
        if (turn === newest.current) setLoaded(next);
    }, [projectId]);

    useEffect(() => {
        void load();
    }, [load, refresh]);

    const remove = useCallback(async (grantId: string): Promise<ReviewGrantRemoval> => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), grantsPath(projectId, grantId), { method: 'DELETE' });
            const code = res.ok ? undefined : await getResponseErrorCode(res);
            // 已經不在了（別的分頁刪的、專案換了資料夾）：要的結果已經達成
            if (res.ok || code === 'SESSION_NOT_FOUND') {
                setLoaded((state) => ({ ...state, grants: state.grants.filter((item) => item.id !== grantId) }));
                return { ok: true };
            }
            logSSOTError(new Error(`remove failed: HTTP ${res.status}`), 'useProjectReviewGrants:remove');
            return { ok: false, code };
        } catch (error) {
            logSSOTError(error, 'useProjectReviewGrants:remove');
            return { ok: false };
        } finally {
            void load(); // 成功或失敗都重讀一次
        }
    }, [projectId, load]);

    return { ...loaded, remove };
}

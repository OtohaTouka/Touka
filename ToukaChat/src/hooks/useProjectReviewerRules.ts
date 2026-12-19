"use client";
import { useCallback, useEffect, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ErrorCode } from '@/lib/error_codes';
import type { ReviewerRulesImport, ReviewerRulesView } from '@/lib/types';

/** 存或匯入失敗：帶伺服器給的錯誤碼（斷線時沒有）。 */
export type ReviewerRulesFailure = { ok: false; code?: ErrorCode };
export type ReviewerRulesSaveResult = { ok: true } | ReviewerRulesFailure;
export type ReviewerRulesImportResult = ({ ok: true } & ReviewerRulesImport) | ReviewerRulesFailure;

function rulesPath(projectId: string, suffix = ''): string {
    return `/v1/ui/projects/${encodeURIComponent(projectId)}/reviewer-rules${suffix}`;
}

async function failure(res: Response, context: string): Promise<ReviewerRulesFailure> {
    logSSOTError(new Error(`${context} failed: HTTP ${res.status}`), `useProjectReviewerRules:${context}`);
    return { ok: false, code: await getResponseErrorCode(res) };
}

async function fetchView(projectId: string): Promise<ReviewerRulesView | null> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), rulesPath(projectId));
        if (!res.ok) {
            await failure(res, 'load');
            return null;
        }
        return (await res.json()) as ReviewerRulesView;
    } catch (error) {
        logSSOTError(error, 'useProjectReviewerRules:load');
        return null;
    }
}

type Loaded = { projectId: string; view: ReviewerRulesView | null };

/**
 * 專案的「給審查員的規則」（ADR-0340 E3）：讀、存、從專案根目錄的 AGENTS.md 匯入。
 * 匯入只回檔案內容，不存；存的時候才寫進欄位。讀不到時 view 是 null。
 */
export function useProjectReviewerRules(projectId: string | null | undefined) {
    const [loaded, setLoaded] = useState<Loaded | null>(null);

    useEffect(() => {
        if (!projectId) return;
        let live = true;
        void fetchView(projectId).then((view) => {
            if (live) setLoaded({ projectId, view });
        });
        return () => {
            live = false;
        };
    }, [projectId]);

    const current = projectId && loaded?.projectId === projectId ? loaded : null;

    const save = useCallback(async (rules: string): Promise<ReviewerRulesSaveResult> => {
        if (!projectId) return { ok: false };
        try {
            const res = await fetchTouka(getActiveProxyUrl(), rulesPath(projectId), {
                method: 'PUT',
                body: JSON.stringify({ rules }),
            });
            if (!res.ok) return failure(res, 'save');
            setLoaded((state) =>
                state?.projectId === projectId && state.view
                    ? { projectId, view: { ...state.view, rules } }
                    : state,
            );
            return { ok: true };
        } catch (error) {
            logSSOTError(error, 'useProjectReviewerRules:save');
            return { ok: false };
        }
    }, [projectId]);

    const importFromAgentsFile = useCallback(async (): Promise<ReviewerRulesImportResult> => {
        if (!projectId) return { ok: false };
        try {
            const res = await fetchTouka(getActiveProxyUrl(), rulesPath(projectId, '/import'));
            if (!res.ok) return failure(res, 'import');
            return { ok: true, ...((await res.json()) as ReviewerRulesImport) };
        } catch (error) {
            logSSOTError(error, 'useProjectReviewerRules:import');
            return { ok: false };
        }
    }, [projectId]);

    return {
        view: current?.view ?? null,
        isLoading: Boolean(projectId) && current === null,
        save,
        importFromAgentsFile,
    };
}

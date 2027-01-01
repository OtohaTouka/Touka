import { useState, useCallback, useEffect } from 'react';
import { getActiveProxyUrl, fetchTouka } from '@/lib/connections';
import { logSSOTError, errorMsg } from '@/lib/error_handler';
import type { SlidingWindowConfig } from '@/lib/types';

// 讀到設定之前（或讀不到時）先顯示的值，對齊後端 SlidingWindowConfig 的預設（ADR-0092、ADR-0305）
const DEFAULT_CONFIG: SlidingWindowConfig = {
    enabled: false,
    keep_rounds: 100,
    upper_limit_rounds: 150,
    trigger_pct: 90,
    target_floor_pct: 50,
    summary_budget_pct: 0,
    min_keep_pairs: 2,
    summary_model: 'claude-haiku-5-5',
    prelude_summary_enabled: true,
    prelude_max_tokens: 4000,
};

/** 自動想起現在的狀態（ADR-0385）；讀不到設定時不知道是開還是關，enabled 沒有值。 */
interface RecallState { enabled?: boolean; unavailable: boolean }
/** 眼前的筆記現在的狀態（ADR-0402）；讀不到設定時兩個都沒有值。 */
interface NotesState { enabled?: boolean; chars?: number }

/**
 * Hook for reading and writing the sliding-window config (SRP, SSOT).
 * Config is persisted server-side in sliding_window.json.
 *
 * `config` 裡沒有 `recall_enabled` 和 `notes_in_view_*`：設定頁把它加進要存的那份，才是人這次真的動過，才會送出去；
 * 先開著的舊分頁存別的設定時，不會把舊的選擇存回去。
 */
export function useSlidingWindowSettings() {
    const [config, setConfig] = useState<SlidingWindowConfig>(DEFAULT_CONFIG);
    const [recall, setRecall] = useState<RecallState>({ unavailable: false });
    const [notes, setNotes] = useState<NotesState>({});
    const [loading, setLoading] = useState(false);
    const [saving, setSaving] = useState(false);

    const show = useCallback(({
        recall_enabled, recall_unavailable, notes_in_view_enabled, notes_in_view_chars, ...settings
    }: Record<string, unknown>) => {
        setRecall({ enabled: recall_enabled as boolean | undefined, unavailable: recall_unavailable === true });
        setNotes({
            enabled: notes_in_view_enabled as boolean | undefined, chars: notes_in_view_chars as number | undefined,
        });
        setConfig({ ...DEFAULT_CONFIG, ...settings });
    }, []);

    const fetchConfig = useCallback(async () => {
        setLoading(true);
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, '/v1/system/sliding_window');
            if (res.ok) {
                show(await res.json());
            }
        } catch (err) {
            logSSOTError(err, 'useSlidingWindowSettings:fetch');
        } finally {
            setLoading(false);
        }
    }, [show]);

    const saveConfig = useCallback(async (next: SlidingWindowConfig): Promise<boolean> => {
        if (next.target_floor_pct + next.summary_budget_pct >= next.trigger_pct) {
            logSSOTError(
                new Error(errorMsg("SYSTEM_ERROR")),
                'useSlidingWindowSettings:validate',
            );
            return false;
        }
        setSaving(true);
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, '/v1/system/sliding_window', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(next),
            });
            if (res.ok) {
                show((await res.json()).config);
                return true;
            }
            return false;
        } catch (err) {
            logSSOTError(err, 'useSlidingWindowSettings:save');
            return false;
        } finally {
            setSaving(false);
        }
    }, [show]);

    useEffect(() => {
        fetchConfig();
    }, [fetchConfig]);

    return { config, recall, notes, loading, saving, fetchConfig, saveConfig };
}

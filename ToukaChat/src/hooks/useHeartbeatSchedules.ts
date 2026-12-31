import { useState, useRef, useCallback, useEffect } from 'react';
import { getActiveProxyUrl, fetchTouka } from '@/lib/connections';
import { errorMsg } from '@/lib/error_handler';
import { ERRORS, type ErrorCode } from '@/lib/error_codes';
import type { HeartbeatSchedule, ScheduleView } from '@/lib/types';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';

// Persisted schedules refine the generated optional creation id.
export type Schedule = ScheduleView & { id: string };
type MutationState = 'idle' | 'saved' | 'deleted' | 'saved_refresh_failed' | 'deleted_refresh_failed' | 'failed';
const PATH = '/v1/heartbeat/schedules';

async function safeResponseMessage(response: Response, fallback: ErrorCode): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (!body || typeof body !== 'object') return errorMsg(fallback);
    const envelope = body as Record<string, unknown>;
    const detail = envelope.detail && typeof envelope.detail === 'object'
      ? envelope.detail as Record<string, unknown> : envelope;
    const match = (Object.keys(ERRORS) as ErrorCode[]).find(code =>
      (detail.code === code && (detail.id === undefined || detail.id === ERRORS[code].id)) ||
      (detail.code === undefined && detail.id === ERRORS[code].id));
    return errorMsg(match ?? fallback);
  } catch {
    return errorMsg(fallback);
  }
}

export function useHeartbeatSchedules() {
  const { t } = useTranslation();
  const [schedules, setSchedules] = useState<Schedule[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [mutationState, setMutationState] = useState<MutationState>('idle');
  const revision = useRef<string | null>(null);
  const loadingGeneration = useRef(0);
  const mutating = useRef(false);

  /** 讀到了就把上一次沒存成的原因收掉；被拒絕之後自動重讀的不收（`keepReason`），人還沒看到。 */
  const loadSchedules = useCallback(async (keepReason = false): Promise<boolean> => {
    const generation = ++loadingGeneration.current;
    revision.current = null;
    setIsLoading(true);
    let failureMessage = errorMsg('HEARTBEAT_UPSTREAM_FAILED');
    try {
      const res = await fetchTouka(getActiveProxyUrl(), PATH);
      if (!res.ok) {
        failureMessage = await safeResponseMessage(res, 'HEARTBEAT_UPSTREAM_FAILED');
        throw new Error();
      }
      const data: unknown = await res.json();
      const nextRevision = res.headers.get('ETag');
      if (!Array.isArray(data) || !nextRevision || data.some(item =>
        !item || typeof item.id !== 'string' || !item.id || typeof item.agent_id !== 'string')) {
        throw new Error(errorMsg('HEARTBEAT_UPSTREAM_FAILED'));
      }
      if (generation !== loadingGeneration.current) return false;
      setSchedules(data as Schedule[]);
      revision.current = nextRevision;
      setLoadError(null);
      if (!keepReason) setMutationError(null);
      return true;
    } catch {
      if (generation === loadingGeneration.current) {
        setLoadError(failureMessage);
      }
      return false;
    } finally {
      if (generation === loadingGeneration.current) setIsLoading(false);
    }
  }, []);

  const mutate = async (method: 'POST' | 'DELETE', path: string, done: string, body?: object) => {
    if (mutating.current) {
      // 正在存的時候按鈕都是灰的，只有早就開著的刪除確認框走得到這裡
      if (method === 'DELETE') toast.warning(t('hooks.use_heartbeat_schedules.not_deleted_while_saving'));
      return false;
    }
    if (!revision.current) {
      const message = errorMsg('HEARTBEAT_REVISION_REQUIRED');
      setMutationError(message);
      toast.error(message);
      return false;
    }
    mutating.current = true;
    setIsSaving(true);
    setMutationError(null);
    let failureMessage = errorMsg('HEARTBEAT_OUTCOME_UNKNOWN');
    let refused = false;
    try {
      const res = await fetchTouka(getActiveProxyUrl(), path, {
        method,
        headers: { 'Content-Type': 'application/json', 'If-Match': revision.current },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      if (!res.ok) {
        refused = res.status < 500;
        failureMessage = await safeResponseMessage(res, 'HEARTBEAT_OUTCOME_UNKNOWN');
        throw new Error();
      }
      const refreshed = await loadSchedules();
      const state = method === 'POST' ? 'saved' : 'deleted';
      setMutationState(refreshed ? state : `${state}_refresh_failed`);
      if (!refreshed) {
        toast.warning(t('hooks.use_heartbeat_schedules.saved_refresh_failed', {
          defaultValue: '變更已完成，但清單刷新失敗；請重新載入，勿重複送出。',
        }));
      } else {
        toast.success(t(`hooks.use_heartbeat_schedules.${done}`));
      }
      return true;
    } catch {
      revision.current = null;
      setMutationState('failed');
      setMutationError(failureMessage);
      toast.error(failureMessage);
      // 4xx 一定沒有存：重讀清單，改好就能直接存。結果不明的要人自己重新載入、看過再決定
      if (refused) await loadSchedules(true);
      return false;
    } finally {
      mutating.current = false;
      setIsSaving(false);
    }
  };

  const saveSchedule = (id: string | null, payload: Partial<HeartbeatSchedule>) =>
    mutate('POST', PATH, id ? 'schedule_updated' : 'schedule_created', { ...payload, ...(id ? { id } : {}) });
  const deleteSchedule = (id: string) =>
    mutate('DELETE', `${PATH}/${encodeURIComponent(id).replace(/\./g, '%2E')}`, 'schedule_deleted');
  /** 看過之後，把這幾個一次都記到自己名下。 */
  const confirmSchedules = (ids: string[]) => mutate('POST', `${PATH}/confirm`, 'schedules_confirmed', { ids });
  // eslint-disable-next-line react-hooks/set-state-in-effect -- 掛載時讀一次清單（非同步 setState 屬預期）
  useEffect(() => { void loadSchedules(); }, [loadSchedules]);
  return { schedules, isLoading, isSaving, loadError, mutationError, mutationState, loadSchedules, saveSchedule, deleteSchedule, confirmSchedules };
}

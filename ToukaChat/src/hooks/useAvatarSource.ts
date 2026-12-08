/**
 * 設定或清掉靈魂的形象來源（ADR-0351 PR 4）：對話列選單用。成功後叫形象重讀；結果用提示框說。
 * 被拒時照錯誤碼說（例如專案不在專用空間、不是你的專案），原因代碼附在後面。
 */
import { useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { useAvatarStatus } from './useAvatarSync';
import { captureRequestScope, fetchTouka } from '@/lib/connections';
import { errorMsg, getResponseDetailString, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import { canonicalSoulId } from '@/lib/session_tree';

export function useAvatarSource() {
  const { t } = useTranslation();

  const send = useCallback(async (method: 'PUT' | 'DELETE', agentId: string, projectId: string | null) => {
    const scope = captureRequestScope();
    if (!scope) return;
    const agent = canonicalSoulId(agentId);
    try {
      const res = method === 'PUT'
        ? await fetchTouka(scope.proxyOrigin, '/v1/ui/avatar-source', {
          method, nonStreaming: true, requestScope: scope,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ agent_id: agent, project_id: projectId }),
        })
        : await fetchTouka(scope.proxyOrigin, `/v1/ui/avatar-source?${new URLSearchParams({ agent })}`, {
          method, nonStreaming: true, requestScope: scope,
        });
      if (!res.ok) {
        const code = await getResponseErrorCode(res);
        const reason = await getResponseDetailString(res, 'reason');
        const error = code ? errorMsg(code) : errorMsg('SYSTEM_ERROR');
        toast.error(t('sidebar.session_item.avatar_source_refused', { error, reason: reason ?? '-' }));
        return;
      }
      toast.success(t(method === 'PUT' ? 'sidebar.session_item.avatar_source_set' : 'sidebar.session_item.avatar_source_cleared'));
      useAvatarStatus.getState().reload();
    } catch (error) {
      logSSOTError(error, 'useAvatarSource');
      toast.error(errorMsg('SYSTEM_ERROR'));
    }
  }, [t]);

  const setAvatarSource = useCallback((agentId: string, projectId: string) => send('PUT', agentId, projectId), [send]);
  const clearAvatarSource = useCallback((agentId: string) => send('DELETE', agentId, null), [send]);
  return { setAvatarSource, clearAvatarSource };
}

/**
 * 離開許可的開關與名單（ADR-0374，只有人類管理員）。草稿只放改過的，儲存前先重讀再套上去：
 * 早先開著的設定分頁不會把別處取消的帳號、關掉的開關帶回來。
 */
import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { errorMsg, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { AutonomyConfig, AwayPermitConfig, User } from '@/lib/types';

export interface AwayPermitDraft {
  /** 沒有＝沒動過。 */
  enabled?: boolean;
  /** 只放改過的；null＝取消勾選。 */
  accounts: Record<string, number | null>;
}

const UNCHANGED: AwayPermitDraft = { accounts: {} };

async function read<T>(path: string): Promise<T> {
  const response = await fetchTouka(getActiveProxyUrl(), path, { cache: 'no-store' });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return (await response.json()) as T;
}

/** 把改過的套在剛讀到的設定上；沒動過的一律照剛讀到的。 */
function applyDraft(fresh: AwayPermitConfig | undefined, draft: AwayPermitDraft): AwayPermitConfig {
  const accounts = { ...fresh?.accounts };
  for (const [id, most] of Object.entries(draft.accounts)) {
    if (most === null) delete accounts[id];
    else accounts[id] = { max_total_usd: most };
  }
  return { enabled: draft.enabled ?? fresh?.enabled ?? false, accounts };
}

export function useAwayPermitSettings() {
  const { t } = useTranslation();
  const [config, setConfig] = useState<AwayPermitConfig | null>(null);
  const [users, setUsers] = useState<User[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState(UNCHANGED);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const note = (error: unknown) => logSSOTError(error, 'useAwayPermitSettings:load');
    void Promise.all([
      read<AutonomyConfig>('/v1/autonomy').then((fresh) => setConfig(applyDraft(fresh.away_permit, UNCHANGED))).catch(note),
      read<User[]>('/v1/admin/users').then(setUsers).catch(note),
    ]).then(() => setLoading(false));
  }, []);

  const setEnabled = useCallback((enabled: boolean) => setDraft((old) => ({ ...old, enabled })), []);
  const setAccount = useCallback((id: string, maxUsd: number | null) => {
    setDraft((old) => ({ ...old, accounts: { ...old.accounts, [id]: maxUsd } }));
  }, []);

  const save = async (): Promise<void> => {
    setSaving(true);
    try {
      const fresh = await read<AutonomyConfig>('/v1/autonomy');
      const permit = applyDraft(fresh.away_permit, draft);
      const response = await fetchTouka(getActiveProxyUrl(), '/v1/autonomy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // 放寬開關不送，後端沿用現值；這一段每次都送，上次沒查完的許可才會再查一次
        body: JSON.stringify({ ...fresh, relaxations: undefined, away_permit: permit }),
      });
      const code = response.ok ? undefined : await getResponseErrorCode(response);
      if (!response.ok && code !== 'PERSISTENCE_ERROR') {
        toast.error(errorMsg(code ?? 'CONFIG_SAVE_FAILED'));
        return;
      }
      setConfig(permit);
      setDraft(UNCHANGED);
      if (response.ok) toast.success(t('settings.away_permit.saved'));
      else toast.error(t('settings.away_permit.save_unsure'));
    } catch (error) {
      logSSOTError(error, 'useAwayPermitSettings:save');
      toast.error(errorMsg('CONFIG_SAVE_FAILED'));
    } finally {
      setSaving(false);
    }
  };

  return { config, users, loading, draft, setEnabled, setAccount, saving, save };
}

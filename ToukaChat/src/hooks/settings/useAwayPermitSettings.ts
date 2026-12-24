/**
 * 離開許可的開關與名單（ADR-0374，只有人類管理員）。草稿只放改過的，儲存前先重讀再套上去：
 * 早先開著的設定分頁不會把別處取消的帳號、關掉的開關帶回來。
 */
import { useEffect, useState } from 'react';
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

/** 把改過的套在剛讀到的設定上；沒動過的一律照剛讀到的。`known`＝畫面上原本的：原本有、現在沒有的是別處取消的，不加回去。 */
function applyDraft(
  fresh: AwayPermitConfig | undefined, draft: AwayPermitDraft, known: AwayPermitConfig | null = null,
): AwayPermitConfig {
  const accounts = { ...fresh?.accounts };
  for (const [id, most] of Object.entries(draft.accounts)) {
    if (most === null) delete accounts[id];
    else if (accounts[id] || !known?.accounts?.[id]) accounts[id] = { max_total_usd: most };
  }
  return { enabled: draft.enabled ?? fresh?.enabled ?? false, accounts };
}

/** `othersSaving`：同一頁別的卡片正在存；存好再看一次有沒有審查員。 */
export function useAwayPermitSettings(othersSaving: boolean) {
  const { t } = useTranslation();
  const [config, setConfig] = useState<AwayPermitConfig | null>(null);
  const [hasReviewer, setHasReviewer] = useState(false); // 只看伺服器存的，不看別的卡片還沒存的
  const [users, setUsers] = useState<User[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState(UNCHANGED);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (othersSaving) return;
    const note = (error: unknown) => logSSOTError(error, 'useAwayPermitSettings:load');
    void Promise.all([
      read<AutonomyConfig>('/v1/autonomy').then((fresh) => {
        setConfig((opened) => opened ?? applyDraft(fresh.away_permit, UNCHANGED));
        setHasReviewer(!!fresh.auto_review?.model);
      }).catch(note),
      read<User[]>('/v1/admin/users').then(setUsers).catch(note),
    ]).then(() => setLoading(false));
  }, [othersSaving]);

  /** 切回原本的「開」就當沒動過；選了關一律照關送（只會變嚴）。還在存的時候不知道之後的「原本」，照按的記。 */
  const setEnabled = (enabled: boolean) => {
    const untouched = enabled && config?.enabled && !saving;
    setDraft((old) => ({ ...old, enabled: untouched ? undefined : enabled }));
  };
  const setAccount = (id: string, maxUsd: number | null) =>
    setDraft((old) => ({ ...old, accounts: { ...old.accounts, [id]: maxUsd } }));

  const save = async (): Promise<void> => {
    setSaving(true);
    let failure = errorMsg('CONFIG_SAVE_FAILED');
    try {
      const fresh = await read<AutonomyConfig>('/v1/autonomy');
      const permit = applyDraft(fresh.away_permit, draft, config);
      failure = t('settings.away_permit.save_unsure'); // 送出之後才斷線，不知道有沒有存進去
      const response = await fetchTouka(getActiveProxyUrl(), '/v1/autonomy', {
        method: 'POST',
        // 放寬開關不送，後端沿用現值；這一段每次都送，上次沒查完的許可才會再查一次
        body: JSON.stringify({ ...fresh, relaxations: undefined, away_permit: permit }),
      });
      if (!response.ok) {
        const code = await getResponseErrorCode(response) ?? (response.status < 500 ? 'CONFIG_SAVE_FAILED' : 'PERSISTENCE_ERROR');
        // 這個錯在存之前、存好之後都可能出現（沒有代號的 5xx 也是），分不出來：改過的留著，再按一次會送一樣的
        toast.error(code === 'PERSISTENCE_ERROR' ? failure : errorMsg(code));
        return;
      }
      setConfig(permit);
      setDraft((now) => (now === draft ? UNCHANGED : now)); // 還在存的時候又改的，留到下一次儲存
      toast.success(t('settings.away_permit.saved'));
    } catch (error) {
      logSSOTError(error, 'useAwayPermitSettings:save');
      toast.error(failure);
    } finally {
      setSaving(false);
    }
  };

  return { config, hasReviewer, users, loading, draft, setEnabled, setAccount, saving, save };
}

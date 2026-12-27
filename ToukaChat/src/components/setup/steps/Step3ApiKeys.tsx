'use client';

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import { SetupStatus } from '@/hooks/useSetupStatus';
import { PROVIDER_KEYS } from '@/lib/providerKeys';
import { ProviderKeyInputs } from '@/components/common/ProviderKeyInputs';
import { getActiveProxyUrl, fetchTouka } from '@/lib/connections';
import { envSaveError, getConfigProblem, logSSOTError } from '@/lib/error_handler';

interface Props {
  status: SetupStatus | null;
  /** 儲存成功或無輸入（略過）後前進；apply 失敗時不呼叫（停在本步顯示錯誤）。 */
  onNext: () => void;
}

export function Step3ApiKeys({ status, onNext }: Props) {
  const { t } = useTranslation();
  // 在這一步存好的鍵（精靈打開後 status 不會重讀），和其中要重建容器才開始用的供應商。
  const [saved, setSaved] = useState<string[]>([]);
  const [waiting, setWaiting] = useState("");
  const configured = new Set(status?.api_keys_configured ?? []);
  // SetupStatus.api_keys_configured 以 provider id 表示；轉成 env→已設定 供共用元件使用。
  const statuses: Record<string, boolean> = {};
  for (const p of PROVIDER_KEYS) statuses[p.env] = configured.has(p.id) || saved.includes(p.env);

  // 新值輸入（write-only；既有金鑰永不回填）。
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasInput = Object.values(inputs).some(v => v && v.trim());

  const handleChange = (env: string, val: string) =>
    setInputs(prev => ({ ...prev, [env]: val }));

  // 自帶 apply（對齊 Step2/Step5 SSOT 模式）：無輸入＝略過直接前進；有輸入則只送非空鍵，
  // res.ok=false 或網路錯誤時停在本步並顯示錯誤，嚴禁默默 onNext 吞掉失敗（root-cause-C）。
  async function handleContinue() {
    const settings: Record<string, string> = {};
    for (const [env, val] of Object.entries(inputs)) {
      if (val && val.trim()) settings[env] = val.trim();
    }
    if (Object.keys(settings).length === 0) { onNext(); return; }
    setSaving(true);
    setError(null);
    try {
      const res = await fetchTouka(getActiveProxyUrl(), "/v1/config/env", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings }),
      });
      if (!res.ok) {
        const problem = await getConfigProblem(res);
        const d = await res.json().catch(() => ({}));
        setError(problem ?? envSaveError(d, t("setup.step3.errors.save_failed")));
        return;
      }
      const probe = (await res.json().catch(() => null))?.key_probe ?? {};
      const names = PROVIDER_KEYS.filter(p => probe[p.env] === "pending_restart").map(p => p.label);
      if (names.length === 0) { onNext(); return; }
      // 存好了但還沒開始用：留在這一步讓人看到，再按一次就到下一步
      setSaved([...saved, ...Object.keys(settings)]);
      setWaiting(names.join(", "));
      setInputs({});
    } catch (err) {
      logSSOTError(err, "Step3ApiKeys");
      setError(t("setup.step3.errors.generic"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        {t('setup.step3.description')}
      </p>

      <ProviderKeyInputs statuses={statuses} values={inputs} onChange={handleChange} />

      {waiting && (
        <p role="status" className="text-sm text-status-warning">
          {waiting}: {t('settings.provider_keys_tab.probe_pending_restart')}
        </p>
      )}
      {error && <p id="step3-error" className="text-destructive text-sm">{error}</p>}

      <button
        onClick={handleContinue}
        disabled={saving}
        className="px-4 py-2 bg-primary-button text-primary-foreground rounded hover:opacity-90 disabled:opacity-50"
      >
        {saving ? (
          <span className="flex items-center justify-center gap-2"><Loader2 className="w-4 h-4 animate-spin" />{t('setup.common.saving')}</span>
        ) : hasInput
          ? t('setup.step3.save_continue')
          : configured.size > 0 || waiting
            ? t('setup.step3.continue')
            : t('setup.step3.skip')}
      </button>
    </div>
  );
}

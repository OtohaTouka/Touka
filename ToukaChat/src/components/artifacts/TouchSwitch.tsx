import { useTranslation } from 'react-i18next';
import { Switch } from '@/components/ui/switch';
import type { TouchNotice } from '@/hooks/useChatTouch';

/** 預覽下方的「讓點擊送進對話」開關與提示（ADR-0348 修訂 B2）。 */
export function TouchSwitch({ enabled, onChange, notice }: {
  enabled: boolean;
  onChange: (on: boolean) => void;
  notice: TouchNotice | null;
}) {
  const { t } = useTranslation();
  const hint = t('artifacts.touch.hint');
  return (
    <div className="flex shrink-0 items-center gap-2 border-t border-border px-3 py-1 text-xs text-muted-foreground">
      <Switch checked={enabled} onCheckedChange={onChange} aria-label={t('artifacts.touch.switch')} title={hint} />
      <span className="shrink-0" title={hint}>{t('artifacts.touch.switch')}</span>
      {notice ? (
        <span className="truncate" aria-live="polite">{t(`artifacts.touch.${notice}`)}</span>
      ) : enabled ? (
        <span className="truncate" title={hint}>{hint}</span>
      ) : null}
    </div>
  );
}

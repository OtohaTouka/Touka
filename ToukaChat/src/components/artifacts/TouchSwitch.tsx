import { useTranslation } from 'react-i18next';
import { Switch } from '@/components/ui/switch';
import type { TouchNotice } from '@/hooks/useChatTouch';
import { MAX_TOUCH_PER_MINUTE, TOUCH_STREAK_LIMIT, TOUCH_WAIT_SECONDS } from '@/lib/artifacts/chatTouch';

const COUNTS = { seconds: TOUCH_WAIT_SECONDS, perMinute: MAX_TOUCH_PER_MINUTE, limit: TOUCH_STREAK_LIMIT };

/**
 * 預覽下方的「讓點擊送進對話」開關與提示（ADR-0348 修訂 B2）。文字在開關下方自己一行（預覽最窄約 192 px，
 * 跟開關擠同一行會被截掉或擠成直欄）：提示完整顯示、放在常駐的 live region；沒提示時才顯示說明，最多兩行、全文在 title。
 */
export function TouchSwitch({ enabled, onChange, notice }: {
  enabled: boolean;
  onChange: (on: boolean) => void;
  notice: TouchNotice | null;
}) {
  const { t } = useTranslation();
  const hint = t('artifacts.touch.hint', COUNTS);
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-x-2 border-t border-border px-3 py-1 text-xs text-muted-foreground">
      <Switch checked={enabled} onCheckedChange={onChange} aria-label={t('artifacts.touch.switch')} title={hint} />
      <span className="shrink-0" title={hint}>{t('artifacts.touch.switch')}</span>
      <span className="basis-full break-words" aria-live="polite">{notice ? t(`artifacts.touch.${notice}`, COUNTS) : ''}</span>
      {!notice && enabled ? <span className="basis-full break-words line-clamp-2" title={hint}>{hint}</span> : null}
    </div>
  );
}

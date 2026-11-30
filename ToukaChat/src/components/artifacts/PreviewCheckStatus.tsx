import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';
import type { ArtifactCheckStatus } from '@/lib/artifacts/renderCheck';

/** 預覽下方一行小字：這次檢查的結果（ADR-0339）。null＝檢查中。 */
export function PreviewCheckStatus({ status, problems }: { status: ArtifactCheckStatus | null; problems: string[] }) {
  const { t } = useTranslation();
  const text = status === null ? t('artifacts.check.checking')
    : status === 'error' ? t('artifacts.check.error', { count: problems.length })
    : t(`artifacts.check.${status}`);
  return (
    <p
      role="status"
      title={problems.length > 0 ? problems.join('\n') : undefined}
      className={cn(
        'shrink-0 truncate border-t border-border px-3 py-1 text-xs',
        status === 'error' ? 'text-status-error' : 'text-muted-foreground',
      )}
    >
      {text}
    </p>
  );
}

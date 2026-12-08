import { useTranslation } from 'react-i18next';
import { RefreshCw, UserRound } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useArtifacts } from '@/hooks/useArtifacts';
import { useAvatarStatus } from '@/hooks/useAvatarSync';
import { errorMsg } from '@/lib/error_handler';

/**
 * 成品面板底下的形象列（ADR-0351 PR 4）：家對話有形象來源時才出現。切到形象、重新載入，
 * 讀不到時說原因（錯誤碼的翻譯加原因代碼），有圖抓不到時說張數。圖片名稱不顯示。
 */
export function AvatarBar() {
  const { t } = useTranslation();
  const avatar = useArtifacts((s) => s.avatar);
  const selected = useArtifacts((s) => s.avatar !== null && s.currentArtifactId === s.avatar.id);
  const setCurrentArtifact = useArtifacts((s) => s.setCurrentArtifact);
  const problem = useAvatarStatus((s) => s.problem);
  const missing = useAvatarStatus((s) => s.missing);
  const reload = useAvatarStatus((s) => s.reload);
  if (!avatar && !problem) return null;

  const notice = problem
    ? t('artifacts.avatar.unavailable', {
      error: problem.code ? errorMsg(problem.code) : errorMsg('SYSTEM_ERROR'), reason: problem.reason ?? '-',
    })
    : missing > 0 ? t('artifacts.avatar.missing_images', { count: missing }) : null;

  return (
    <div className="p-2 border-t border-border flex items-center gap-2 bg-muted/30 shrink-0">
      {avatar && (
        <Button
          variant={selected ? 'secondary' : 'ghost'}
          size="sm"
          className="h-7 text-xs px-2"
          onClick={() => setCurrentArtifact(avatar.id)}
          disabled={selected}
        >
          <UserRound className="w-3 h-3 mr-1" /> {t('artifacts.avatar.show')}
        </Button>
      )}
      {notice && <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={notice}>{notice}</span>}
      <Button variant="ghost" size="sm" className="h-7 text-xs px-2 ml-auto" onClick={() => reload()}>
        <RefreshCw className="w-3 h-3 mr-1" /> {t('artifacts.avatar.reload')}
      </Button>
    </div>
  );
}

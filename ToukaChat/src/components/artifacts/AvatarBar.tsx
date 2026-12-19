import { useTranslation } from 'react-i18next';
import { RefreshCw, UserRound } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useArtifacts } from '@/hooks/useArtifacts';
import { useAvatarStatus } from '@/hooks/useAvatarSync';
import { errorMsg } from '@/lib/error_handler';

/**
 * 成品面板底下的形象列（ADR-0351 PR 4）：家對話有形象來源時才出現。切到形象、重新載入，
 * 讀不到時說原因（錯誤碼的翻譯加原因代碼），有圖抓不到時說張數，清單略過檔案時說個數與原因代碼。圖片名稱不顯示。
 * 說明另起一行、整段顯示（面板窄時也看得到）。
 */
export function AvatarBar() {
  const { t } = useTranslation();
  const avatar = useArtifacts((s) => s.avatar);
  const selected = useArtifacts((s) => s.avatar !== null && s.currentArtifactId === s.avatar.id);
  const setCurrentArtifact = useArtifacts((s) => s.setCurrentArtifact);
  const problem = useAvatarStatus((s) => s.problem);
  const missing = useAvatarStatus((s) => s.missing);
  const skipped = useAvatarStatus((s) => s.skipped);
  const reload = useAvatarStatus((s) => s.reload);
  if (!avatar && !problem) return null;

  const notice = [
    problem && t('artifacts.avatar.unavailable', {
      error: problem.code ? errorMsg(problem.code) : errorMsg('SYSTEM_ERROR'), reason: problem.reason ?? '-',
    }),
    missing > 0 && t('artifacts.avatar.missing_images', { count: missing }),
    skipped.count > 0 && t('artifacts.avatar.skipped_files', { count: skipped.count, reasons: skipped.reasons.join(', ') }),
  ].filter(Boolean).join(' · ') || null;

  // 面板可能很窄：按鈕一行（放不下就換行），說明另起一行、整段換行顯示，不截斷
  return (
    <div className="p-2 border-t border-border flex flex-col gap-1 bg-muted/30 shrink-0">
      <div className="flex flex-wrap items-center gap-2">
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
        <Button variant="ghost" size="sm" className="h-7 text-xs px-2 ml-auto" onClick={() => reload()}>
          <RefreshCw className="w-3 h-3 mr-1" /> {t('artifacts.avatar.reload')}
        </Button>
      </div>
      {notice && <p className="text-xs text-muted-foreground break-words">{notice}</p>}
    </div>
  );
}

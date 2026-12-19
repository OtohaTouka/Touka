import { useTranslation } from 'react-i18next';
import { ARTIFACT_SANDBOX } from '@/lib/artifacts/sandbox';
import { useArtifactRenderReport, type CheckTarget } from '@/hooks/useArtifactRenderReport';
import { useChatSignalRelay } from '@/hooks/useChatSignalRelay';
import { useChatTouch } from '@/hooks/useChatTouch';
import { useAvatarFrame, type AvatarFrameInput } from '@/hooks/useAvatarFrame';
import { PreviewCheckStatus } from './PreviewCheckStatus';
import { TouchSwitch } from './TouchSwitch';

/**
 * 成品預覽的沙箱框加上檢查結果（ADR-0339）。框的隔離照 ADR-0114（`ARTIFACT_SANDBOX`、文件裡的 CSP）。
 * 框換到別的網址時移除框、說明原因（可能是點了連結），不算出錯。
 * 開放的對話裡，下方有「讓點擊送進對話」開關（ADR-0348 修訂 B2）。
 * 形象框（`avatar`，ADR-0351 PR 4）另外送圖、收記住的檢視。
 */
export function CheckedFrame({ title, target, docKey, build, avatar = null }: {
  title: string;
  target: CheckTarget;
  /** 框的內容換了才不同（內容、縮放、轉譯結果）。 */
  docKey: string;
  build: (nonce: string) => string;
  avatar?: AvatarFrameInput | null;
}) {
  const { t } = useTranslation();
  const { frameRef, srcDoc, nonce, liveRun, onLoad, status, problems } = useArtifactRenderReport(target, docKey, build);
  useChatSignalRelay(frameRef, nonce, liveRun, target.sessionId);
  const touch = useChatTouch(frameRef, nonce, liveRun, target);
  useAvatarFrame(frameRef, nonce, liveRun, avatar);
  return (
    <div className="flex h-full w-full flex-col">
      {status === 'navigated' ? (
        <p className="flex-1 p-4 text-xs text-muted-foreground">{t('artifacts.check.navigated_notice')}</p>
      ) : (
        <iframe
          ref={frameRef}
          title={title}
          className="min-h-0 w-full flex-1 border-0 bg-transparent"
          sandbox={ARTIFACT_SANDBOX}
          srcDoc={srcDoc}
          onLoad={onLoad}
        />
      )}
      {touch.available && <TouchSwitch enabled={touch.enabled} onChange={touch.setEnabled} notice={touch.notice} />}
      <PreviewCheckStatus status={status} problems={problems} />
    </div>
  );
}

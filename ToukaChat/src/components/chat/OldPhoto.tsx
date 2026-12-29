"use client";
/** 靈魂這一步拿出來看的是哪一張以前的照片（ADR-0277 修訂）。 */
import type { TFunction } from 'i18next';
import Image from 'next/image';
import { useTranslation } from 'react-i18next';
import { useOldPhoto } from '@/hooks/useOldPhoto';
import type { ToolStep } from '@/lib/tree_history';
import { useSubagentSession } from './RunningSubagentsContext';

/** 這一步是看以前的照片時，回那一則的編號。 */
export function oldPhotoRef(step: ToolStep): string | null {
  const args = step.tool === 'memory_tools' && step.args ? step.args as Record<string, unknown> : {};
  return args.photo === true && typeof args.message_ref === 'string' ? args.message_ref : null;
}

/** 工具結果裡那一則的開頭：時間與哪一段對話；沒有給成的（失敗）沒有這一行。 */
const HEADING = /^\((.+?)(?: Asia\/Taipei)?\) \[[^\]]*\] \[[^\]]*\] 對話「(.*)」$/m;

/** 這一步看了哪一天、哪一段對話的照片；不是看照片的步驟回 null。 */
export function describeOldPhoto(step: ToolStep, t: TFunction): string | null {
  if (!oldPhotoRef(step)) return null;
  const [, when, title] = HEADING.exec(typeof step.result === 'string' ? step.result : '') ?? [];
  return when ? t('chat.old_photo.step_from', { when, title }) : t('chat.old_photo.step');
}

export function OldPhoto({ messageRef }: { messageRef: string }) {
  const { t } = useTranslation();
  const url = useOldPhoto(useSubagentSession(), messageRef);
  if (url === null) return null;
  if (url === 'missing') return <p className="ml-5 text-xs text-muted-foreground">{t('chat.old_photo.missing')}</p>;
  return (
    <Image
      src={url} alt={t('chat.old_photo.alt')} width={800} height={600} unoptimized
      className="ml-5 mt-1 h-auto w-full max-w-sm rounded-xl border border-border"
    />
  );
}

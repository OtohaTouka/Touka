import { useTranslation } from 'react-i18next';
import { readEmotionTag } from '@/lib/artifacts/emotionTag';

/** 回覆裡的情緒標籤（ADR-0348）顯示成一行小字；回覆原文照留，看得到成品裡的形象為什麼是這個表情。 */
export function EmotionMarker({ content }: { content: string }) {
  const { t } = useTranslation();
  const emotion = readEmotionTag(content);
  if (!emotion) return null;
  return (
    <p className="mt-1 text-xs text-muted-foreground">
      {t('chat.emotion_marker.label', { emotion: t(`chat.emotion_marker.${emotion}`) })}
    </p>
  );
}

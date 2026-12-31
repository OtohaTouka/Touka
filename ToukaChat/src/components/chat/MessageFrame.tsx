"use client";

import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { PastMessage } from '@/lib/chat/earlierMessages';
import { cn } from '@/lib/utils';
import { PastMessageContext } from './PastMessageContext';

interface MessageFrameProps {
  /** 往上滑才拿到的舊訊息；對話裡的那些不給，外框和以前一樣。 */
  past?: PastMessage;
  /** 清單裡緊接在下面的那一則，如果也是舊訊息。 */
  below?: PastMessage;
  /** 最後一則舊訊息下緣的細線（和還在對話裡的交界）。 */
  divider: ReactNode;
  isIDE: boolean;
  compact: boolean;
  children: ReactNode;
}

/** 以前只存文字：這一則當時的圖片、附件、步驟都沒有了，文字也是空的，畫出來只會是一個空泡泡。 */
const nothingLeft = ({ node, whole }: PastMessage): boolean => (
  !whole && !node.content?.trim() && !node.attachment && !node.steps?.length && !node.thinking
);

/** 清單裡每一則的外框：間距，和舊訊息的標示。 */
export function MessageFrame({ past, below, divider, isIDE, compact, children }: MessageFrameProps) {
  const { t } = useTranslation();
  return (
    <div className={cn(
      "w-full min-w-0 overflow-hidden", isIDE ? "px-3 pb-2" : compact ? "px-6 pb-4" : "px-6 pb-8", past && "relative",
    )}>
      <PastMessageContext.Provider value={!!past}>
        {past && nothingLeft(past)
          ? <p className={cn("text-xs text-muted-foreground", past.node.role === 'user' && "text-right")}>{t('chat.earlier.nothing_left')}</p>
          : children}
      </PastMessageContext.Provider>
      {past && !past.whole && below?.whole !== false && (
        <p className="pt-2 text-center text-xs text-muted-foreground">{t('chat.earlier.text_only')}</p>
      )}
      {/* 放在原有的留白裡，不讓這一列變高：剛好在剪的那一刻，正在看的位置才不會動 */}
      {past && !below && (
        <div className={cn("absolute inset-x-6 flex items-center", compact ? "bottom-1 h-4" : isIDE ? "bottom-0 h-4" : "bottom-0 h-8")}>{divider}</div>
      )}
    </div>
  );
}

"use client";

import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';

interface EarlierStatusProps {
  /** 往上拿到幾則了。 */
  loaded: number;
  failed: boolean;
  onRetry: () => void;
}

/** 往上拿較早的訊息拿得怎樣：讀屏的一句；拿不到時可以再試。浮在清單上面，清單頂端多出東西會讓載入時閃一下。 */
export function EarlierStatus({ loaded, failed, onRetry }: EarlierStatusProps) {
  const { t } = useTranslation();
  return (
    <>
      <p role="status" className="sr-only">
        {failed ? t('chat.earlier.failed') : loaded > 0 ? t('chat.earlier.loaded', { count: loaded }) : ''}
      </p>
      {failed && (
        <div className="pointer-events-none absolute inset-x-0 top-2 z-10 flex justify-center">
          <Button size="sm" variant="outline" onClick={onRetry} className="pointer-events-auto">
            {t('chat.earlier.failed')} {t('chat.earlier.retry')}
          </Button>
        </div>
      )}
    </>
  );
}

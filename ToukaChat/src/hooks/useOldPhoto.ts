"use client";
/** 靈魂拿出來看的那張以前的照片，給人看是哪一張（ADR-0277 修訂）；拿不到是 'missing'。 */
import { useEffect, useState } from 'react';
import { sendToSession } from '@/hooks/useSessionResource';
import { logSSOTError } from '@/lib/error_handler';

export function useOldPhoto(sessionId: string | null, messageRef: string): string | 'missing' | null {
  const [url, setUrl] = useState<string | 'missing' | null>(null);
  useEffect(() => {
    let live = true;
    let made = '';
    const load = async () => {
      const response = sessionId && await sendToSession(sessionId, `photos/${encodeURIComponent(messageRef)}`, { cache: 'no-store' });
      if (!response || !response.ok) throw new Error(`photos: HTTP ${response ? response.status : 'none'}`);
      const blob = await response.blob();
      if (!live) return;
      made = URL.createObjectURL(blob);
      setUrl(made);
    };
    load().catch(error => {
      logSSOTError(error, 'useOldPhoto');
      if (live) setUrl('missing');
    });
    return () => {
      live = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [sessionId, messageRef]);
  return url;
}

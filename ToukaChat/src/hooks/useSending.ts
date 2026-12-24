"use client";
/** 按了要等伺服器的按鈕：送出時停用、擋連點；失敗就記下來並跳提示，畫面留著。 */
import { useState } from 'react';
import { toast } from 'sonner';
import { logSSOTError } from '@/lib/error_handler';

export function useSending(where: string) {
  const [sending, setSending] = useState(false);
  const send = async (action: () => Promise<unknown>, failure: string): Promise<void> => {
    setSending(true);
    try {
      await action();
    } catch (error) {
      logSSOTError(error, where);
      toast.error(failure);
    } finally {
      setSending(false);
    }
  };
  return { sending, send };
}

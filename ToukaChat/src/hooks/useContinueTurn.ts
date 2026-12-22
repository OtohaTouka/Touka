"use client";
import { useCallback } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { ERRORS, type ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import { parseSaveResult } from '@/lib/session_persistence';
import type { ContinueTurnResponse } from '@/lib/types';

export type ContinueResult = { ok: true; userParentId: string } | { ok: false; code: ErrorCode };

const FAILED: ContinueResult = { ok: false, code: 'SESSION_SAVE_FAILED' };

/** 409／503 的 `{persistence}` 轉成錯誤碼；認不得的一律當保存不明。 */
function persistenceCode(body: unknown): ErrorCode {
  const result = parseSaveResult((body as { persistence?: unknown } | null)?.persistence);
  const id = result && 'error_code' in result ? result.error_code : undefined;
  const found = Object.entries(ERRORS).find(([, error]) => error.id === id);
  return (found?.[0] as ErrorCode | undefined) ?? 'SESSION_SAVE_FAILED';
}

async function postContinue(sessionId: string, revision: string, nodeId: string): Promise<ContinueResult> {
  try {
    const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/sessions/${encodeURIComponent(sessionId)}/continue`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ revision, interrupted_node_id: nodeId }),
    });
    if (res.status === 409 || res.status === 503) return { ok: false, code: persistenceCode(await res.json()) };
    if (!res.ok) return { ok: false, code: (await getResponseErrorCode(res)) ?? 'SESSION_SAVE_FAILED' };
    const body = (await res.json()) as Partial<ContinueTurnResponse> | null;
    return typeof body?.user_parent_id === 'string' && body.user_parent_id
      ? { ok: true, userParentId: body.user_parent_id } : FAILED;
  } catch (error) {
    logSSOTError(error, 'useContinueTurn');
    return FAILED;
  }
}

/** 按「繼續」（ADR-0367）：請伺服器在被打斷那則底下接提示；那一輪由呼叫端照一般送出開始。 */
export function useContinueTurn() {
  return useCallback((sessionId: string, revision: string, nodeId: string) => postContinue(sessionId, revision, nodeId), []);
}

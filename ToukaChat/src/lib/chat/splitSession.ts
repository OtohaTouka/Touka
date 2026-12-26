import type { components } from '../../types/api';
import { fetchTouka } from '../connections';
import type { RequestScope } from '../connections';
import type { ErrorCode } from '../error_codes';
import { errorMsg, getResponseErrorCode } from '../error_handler';
import i18n from '../i18n';

type Split = components['schemas']['SplitSessionResponse'];

// 這幾種照各自的說法；其他的一律說「沒有成功，對話沒有動」
const OWN_WORDS: ReadonlySet<ErrorCode> = new Set<ErrorCode>(['SESSION_SPLIT_UNAVAILABLE', 'SESSION_NOT_FOUND',
  'SESSION_OLD_HOME_READ_ONLY', 'AGENT_RESET_IN_PROGRESS', 'AUTH_PERMISSION_DENIED']);

/**
 * 請伺服器切分（ADR-0264）：切哪裡、搬進哪裡由它決定，這裡只說還沒存進去的有多大。沒切成時回代碼；
 * 斷線、逾時不知道切了沒有，和伺服器說「沒有確認」（SESSION_SAVE_FAILED）一樣。
 */
export async function requestSplit(scope: RequestScope, id: string, pendingBytes: number): Promise<Split | ErrorCode> {
  try {
    const response = await fetchTouka(scope.proxyOrigin, `/v1/ui/sessions/${encodeURIComponent(id)}/split`,
      { method: 'POST', body: JSON.stringify({ pending_bytes: pendingBytes }), requestScope: scope });
    if (response.ok) return await response.json() as Split;
    return await getResponseErrorCode(response) ?? (response.status >= 500 ? 'SESSION_SAVE_FAILED' : 'SYSTEM_ERROR');
  } catch { return 'SESSION_SAVE_FAILED'; }
}

export function splitRefusal(code: ErrorCode): string {
  if (code === 'SESSION_TURN_RUNNING') return i18n.t('chat.split.busy');
  if (code === 'SESSION_SAVE_FAILED') return i18n.t('chat.split.unconfirmed');
  return OWN_WORDS.has(code) ? errorMsg(code) : i18n.t('chat.split.failed');
}

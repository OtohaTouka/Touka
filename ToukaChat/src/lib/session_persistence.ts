import type { SaveResult, Session, SessionSnapshot, BufferedStreamState, StreamStartedEvent, StreamTerminalEvent } from './types';
import { ERRORS } from './error_codes';
import { migrateFlatToTree } from './tree_history';
import { canonicalSoulId } from './session_tree';
import type { components } from '../types/api';

/** 僅前端生命週期；傳輸結果仍由 Pydantic 生成的 SaveResult 定義。 */
export type PersistenceState = SaveResult | { status: 'pending' };
export type SessionChange = (current: Readonly<Session>) => Session;

export const unknownSave = (): SaveResult => ({ status: 'unknown', error_code: ERRORS.SESSION_SAVE_FAILED.id });
export const rejectedSave = (): SaveResult => ({ status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id });
export const isSaved = (result: PersistenceState): boolean =>
  (result.status === 'saved' && result.representation === 'full') ||
  (result.status === 'skipped' && result.reason === 'incognito');

/** 舊家交接開始後，存檔閘擋下的結果（ADR-0306）。 */
export const isOldHomeRefused = (result: PersistenceState): boolean =>
  result.status === 'failed' && result.error_code === ERRORS.SESSION_OLD_HOME_READ_ONLY.id;

/**
 * 大過一次請求的上限（413，ADR-0264）：再存幾次都一樣。
 * `overflow`＝比存檔多出多少位元組，切分要多空出這麼大；切分幫不上忙的就沒有這個數字：
 * 只送有變的還太大（這一則自己太大，ADR-0387，最常見），以及匯入的（新的、或整份蓋掉舊的）。
 */
type TooLarge = { status: 'failed'; error_code: number; overflow?: number };
export const isTooLarge = (result: PersistenceState | undefined): result is TooLarge =>
  result?.status === 'failed' && result.error_code === ERRORS.REQUEST_TOO_LARGE.id;
/** 「太大了」提示的編號；它不會自己消失，事情過去了要收掉。 */
export const tooLargeToast = (id: string) => `session-too-large-${id}`;

/** 不能把對話放進電腦上的專案，再存幾次都一樣（ADR-0378）；`projects.place.refused` 底下有說明。 */
const PROJECT_REFUSALS: ReadonlySet<unknown> = new Set([
  'project_has_no_owner', 'not_your_project', 'conversation_has_no_owner', 'not_your_conversation',
]);
type ProjectRefused = { status: 'failed'; error_code: number; refused: string };

export function parseProjectRefused(httpStatus: number, body: unknown): ProjectRefused | null {
  const reason = (body as { detail?: { reason?: unknown } } | null)?.detail?.reason;
  if (httpStatus !== 403 || typeof reason !== 'string' || !PROJECT_REFUSALS.has(reason)) return null;
  return { status: 'failed', error_code: ERRORS.AUTH_PERMISSION_DENIED.id, refused: reason };
}
export const projectRefusedReason = (result: SaveResult): string | null =>
  'refused' in result && typeof result.refused === 'string' ? result.refused : null;

/** 不接受額外欄位，尤其不將伺服器的原始 detail／輸入反射到 UI。 */
export function parseSaveResult(value: unknown): SaveResult | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const data = value as Record<string, unknown>;
  const keys = Object.keys(data).sort().join(',');
  if (data.status === 'saved' && keys === 'representation,revision,status' &&
      (data.representation === 'text' || data.representation === 'full') &&
      typeof data.revision === 'string' && data.revision.length > 0) {
    return { status: 'saved', representation: data.representation, revision: data.revision };
  }
  if (data.status === 'skipped' && keys === 'reason,status' &&
      (data.reason === 'incognito' || data.reason === 'no_text' || data.reason === 'generation_failed')) {
    return { status: 'skipped', reason: data.reason };
  }
  if ((data.status === 'failed' || data.status === 'unknown') && keys === 'error_code,status' &&
      typeof data.error_code === 'number' && Object.values(ERRORS).some(error => error.id === data.error_code)) {
    return { status: data.status, error_code: data.error_code };
  }
  return null;
}

export function applySessionChange(current: Session, change: SessionChange): Session {
  const next = change(structuredClone(current));
  // 命令不能改身分 key 或將記憶體無痕轉為可持久化資料。
  return { ...next, id: current.id, ...(current.incognito ? { incognito: true } : {}) };
}

export function replaceSession(list: Session[], session: Session): Session[] {
  return list.some(item => item.id === session.id)
    ? list.map(item => item.id === session.id ? session : item)
    : [session, ...list];
}

/**
 * 設家、取消家成功後的本機內容。規則和後端 set_home 一致（看 home_for_agent，含舊前綴；存下的是不帶前綴的 ID），
 * 重新核對時才對得上存檔。沒有變動的對話回傳原物件。
 */
export function applySetHome(list: Session[], sessionId: string, agentId: string, isHome = true): Session[] {
  const owner = canonicalSoulId(agentId);
  return list.map(session => {
    if (isHome && session.id === sessionId) return { ...session, is_home: true, home_for_agent: owner,
      ...(session.is_old_home ? { is_old_home: false } : {}) }; // 設回家立刻不算舊家（ADR-0306）
    return session.home_for_agent && canonicalSoulId(session.home_for_agent) === owner
      ? { ...session, is_home: false, home_for_agent: null } : session;
  });
}

/**
 * 重新整理後接回已結束的一輪：存檔已經比這一輪新就不重播，重播只會用舊版本存回去而被擋下（ADR-0231）。
 * 這一輪有文字版本時比版本；沒有（沒有文字、不確定、失敗）時看存檔裡是否已有這則回覆。
 */
export function savedPastTerminal(terminal: StreamTerminalEvent, session: Session): boolean {
  const { persistence } = terminal;
  if (persistence.status === 'saved') return !!session.revision && session.revision !== persistence.revision;
  return !!migrateFlatToTree(session.messages).messages[terminal.assistant_node_id];
}

/** 家標記的三個欄位：由設家和對話清單決定（ADR-0301；例外見決定 3），不是使用者改的內容。 */
export const homeFieldsOf = (session: Session) =>
  ({ is_home: session.is_home, home_for_agent: session.home_for_agent, is_old_home: session.is_old_home });
const sameHome = (a: Session, b: Session) => !!a.is_home === !!b.is_home && !!a.is_old_home === !!b.is_old_home &&
  (a.home_for_agent ?? null) === (b.home_for_agent ?? null);

export function mergeSessionRefresh(local: Session[], remote: Session[], protectedIds: ReadonlySet<string>, knowsHome = true): Session[] {
  const stored = new Map(remote.map(session => [session.id, session]));
  // 內容留本機，家標記跟著清單（ADR-0301、ADR-0306）；設家前送出的清單（knowsHome 為否）不跟，無痕對話只在本機
  const retained = local.filter(session => session.incognito || protectedIds.has(session.id)).map(session => {
    const latest = stored.get(session.id);
    return knowsHome && latest && !session.incognito && !sameHome(latest, session) ? { ...session, ...homeFieldsOf(latest) } : session;
  });
  const retainedIds = new Set(retained.map(session => session.id));
  return [...retained, ...remote.filter(session => !retainedIds.has(session.id))]
    .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
}

/**
 * UI 可覆寫欄位；不把 revision、owner 或 server 衍生值當作可寫內容。缺席仍是缺席。
 * 家的兩欄只由設家改、不算進版本（ADR-0301），存檔不送、比對內容也不算。
 */
const writableFields = ['id', 'title', 'messages', 'updatedAt', 'agent_id',
  'project_id', 'auth_level', 'active_mcp_servers', 'active_skills', 'context_summary'] as const satisfies readonly (keyof Session)[];

export function sessionWritePayload(session: Session): Record<string, unknown> {
  return Object.fromEntries(writableFields.filter(key => session[key] !== undefined).map(key => [key, session[key]]));
}

export function sessionContentKey(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(sessionContentKey).join(',')}]`;
  if (value && typeof value === 'object') return `{${Object.entries(value).filter(([, item]) => item !== undefined)
    .sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => `${JSON.stringify(key)}:${sessionContentKey(item)}`).join(',')}}`;
  return JSON.stringify(value);
}

export function matchesSessionContent(intended: Session, actual: Session): boolean {
  const fields = sessionWritePayload(intended);
  return Object.entries(fields).every(([key, value]) => sessionContentKey(value) ===
    sessionContentKey(actual[key as keyof Session]));
}

/**
 * 重試前比對（ADR-0313）：存檔和失敗那次存檔根據的底，在重試會送出的每個欄位都一樣，才算這段時間沒人寫過。
 * 只比重試會送出的欄位：後端只改有送出的欄位，沒送的不會被蓋掉。比的是內容不是版本號：後端重啟後版本號會變。
 * 底缺了要比的欄位就當判斷不了。
 */
export function sameStoredBase(base: Session, stored: Session, draft: Session): boolean {
  const fields = sessionWritePayload(base);
  return Object.keys(sessionWritePayload(draft)).every(key => key in fields &&
    sessionContentKey(fields[key]) === sessionContentKey(stored[key as keyof Session]));
}

export function parseSessionSnapshot(value: unknown, id: string): SessionSnapshot | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const data = value as Record<string, unknown>;
  if (Object.keys(data).sort().join(',') !== 'exists,revision,session' || typeof data.revision !== 'string' || !data.revision) return null;
  if (data.exists === false && data.session === null) return data as SessionSnapshot;
  if (data.exists !== true || !data.session || typeof data.session !== 'object' || Array.isArray(data.session)) return null;
  const session = data.session as Record<string, unknown>;
  const authLevels = { Manual: true, Auto: true, YOLO: true } satisfies
    Record<components['schemas']['SessionDocument']['auth_level'], true>;
  if (session.id !== id || typeof session.title !== 'string' || !Number.isSafeInteger(session.updatedAt) ||
      !Number.isSafeInteger(session.last_activity_at) || typeof session.is_home !== 'boolean' ||
      !['home_for_agent', 'agent_id', 'project_id', 'context_summary'].every(key =>
        session[key] === null || typeof session[key] === 'string') ||
      typeof session.auth_level !== 'string' || !Object.hasOwn(authLevels, session.auth_level) ||
      !['active_mcp_servers', 'active_skills'].every(key => Array.isArray(session[key]) &&
        (session[key] as unknown[]).every(item => typeof item === 'string')) ||
      !session.messages || typeof session.messages !== 'object' ||
      Array.isArray(session.messages)) return null;
  const tree = session.messages as Record<string, unknown>;
  if (!tree.messages || typeof tree.messages !== 'object' || Array.isArray(tree.messages) ||
      (tree.currentId !== null && typeof tree.currentId !== 'string')) return null;
  return data as SessionSnapshot;
}

/** 狀態 GET 仍是未信任輸入；只有同一組座標可供 decoder 恢復游標。 */
export function parseBufferedStreamState(value: unknown, id: string): BufferedStreamState | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const state = value as Record<string, unknown>;
  if (state.session_id !== id || typeof state.stream_id !== 'string' || !state.stream_id ||
      !['active', 'done', 'error', 'cancelled'].includes(String(state.status)) ||
      !Number.isSafeInteger(state.last_seq) || typeof state.started_at !== 'number' || !Number.isFinite(state.started_at)) return null;
  const started = state.started as StreamStartedEvent | null;
  if (!started || started.type !== 'touka_stream_started' || started.session_id !== id || started.stream_id !== state.stream_id ||
      typeof started.user_parent_id !== 'string' || !started.user_parent_id ||
      typeof started.assistant_node_id !== 'string' || !started.assistant_node_id) return null;
  if (state.terminal !== null && state.terminal !== undefined) {
    const terminal = state.terminal as Record<string, unknown>;
    if (terminal.type !== 'touka_stream_terminal' || terminal.session_id !== id || terminal.stream_id !== state.stream_id ||
        terminal.user_parent_id !== started.user_parent_id || terminal.assistant_node_id !== started.assistant_node_id ||
        !['completed', 'error', 'cancelled'].includes(String(terminal.generation)) || !parseSaveResult(terminal.persistence)) return null;
  }
  return state as BufferedStreamState;
}

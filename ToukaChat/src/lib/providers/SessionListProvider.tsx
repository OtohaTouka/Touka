"use client";

import React, { createContext, useContext, useState, useEffect, useCallback, useRef, useMemo } from "react";
import type { DeleteOutcome, Session, SaveResult, SoulCopyView, SplitResult, StreamTerminalEvent, SessionSnapshot } from "../types";
import { captureRequestScope, isRequestScopeCurrent, subscribeCredentialScope, fetchTouka } from "../connections";
import type { RequestScope } from "../connections";
import { logSSOTError, errorMsg, getResponseErrorCode } from "@/lib/error_handler";
import i18n from "@/lib/i18n";
import { useRefreshProjects } from "./ProjectProvider";
import { toast } from "sonner";
import { ERRORS } from '../error_codes';
import type { ErrorCode } from '../error_codes';
import { countRounds } from '../context_usage';
import { getLinearMessages, migrateFlatToTree } from '../tree_history';
import { applySessionChange, applySetHome, replaceSession, mergeSessionRefresh, parseSaveResult,
  unknownSave, rejectedSave, isSaved, isOldHomeRefused, isTooLarge, sessionWritePayload, sessionContentKey, matchesSessionContent, parseSessionSnapshot,
  sameStoredBase, homeFieldsOf, parseProjectRefused, projectRefusedReason, tooLargeToast } from '../session_persistence';
import type { PersistenceState, SessionChange } from '../session_persistence';
import { diffTree } from '../message_patch';
import type { TreeHistory } from '../tree_history';
import { graftOntoTrim } from '../trim_graft';
import { graftOverSystem, someoneSpoke } from '../system_graft';
import { clearFailureDetails } from '../chat/failureDetailStore';
import { clearTaskLists } from '../chat/taskListStore';
import { clearInterjections } from '../chat/interjectionStore';

/**
 * 下載一段清單上沒有的對話的結果：
 * 不存在（通常是剛被刪）、暫時失敗（網路、500，之後再試）、永久拒絕（這次掛載內不再試）、
 * 後端讀不出來（舊格式被嚴格讀取擋下就再試也一樣，資料庫暫時忙則下次會好，由呼叫端決定試幾次）。
 */
export type DiscoverResult = 'added' | 'known' | 'absent' | 'retry' | 'denied' | 'unreadable';
/** 讀單筆存檔跟上別處的結果：換上了、本來就一樣、這次不動（受保護、讀的期間被改、讀不到）。 */
export type StoredPull = 'replaced' | 'current' | 'skipped';
type SnapshotOutcome = { kind: 'found'; snapshot: SessionSnapshot } | { kind: 'retry' } | { kind: 'denied' }
  | { kind: 'unreadable' };

export interface SessionProducer {
  readonly sessionId: string;
  readonly scope: RequestScope | null;
  readonly generation: number;
}
interface PendingChange { change: SessionChange }
/**
 * 失敗那次存檔根據的底（ADR-0313）：重試前拿存檔和它比，對得上才代表這段時間沒人寫過。
 * 後端先存了回覆文字版的那種，畫面拿不到文字版的內容，只能比版本號。沒有底就是判斷不了，不准重試。
 */
type FailedBase = { kind: 'content'; session: Session } | { kind: 'revision'; revision: string };
interface SessionWriter {
  unconfirmed?: boolean;
  intent: number;
  /** `true`：在重新核對、重試或換上存檔。物件：在讀存檔（重新整理後確認要不要接回上一輪、按「繼續」）；別的動作照樣等它，只有開始新的一輪不等，而且讓它作廢。 */
  recoveryBusy?: boolean | object;
  splitting?: boolean;
  requireAbsence?: boolean;
  savedHere?: boolean; // 這一頁存過；畫面更新會清掉 revision，不能用 revision 判斷
  recovery?: SessionSnapshot;
  failedBase?: FailedBase;
  retryable?: boolean; // 重新核對時算一次（ADR-0313）；草稿一變 recovery 就清掉，不會用到舊結果
  confirmed: Session;
  tail: Promise<unknown>;
  pending: PendingChange[];
  result?: PersistenceState;
  generation: number;
  halted: boolean;
  producer?: { token: SessionProducer; done: Promise<void>; release: () => void };
}
interface SessionContextType {
  sessions: Session[];
  setSessions: React.Dispatch<React.SetStateAction<Session[]>>;
  applySavedHome: (id: string, agentId: string, isHome: boolean) => void;
  getSession: (id: string) => Session | undefined;
  refreshSessions: () => Promise<Session[]>;
  /** 這個身分的清單成功讀過了；還沒讀到時不能判斷哪段對話是新的。 */
  listLoaded: boolean;
  /** 下載單筆加進清單，不重抓整份（重抓會讓其他對話更容易存不進去）。 */
  discoverSession: (id: string) => Promise<DiscoverResult>;
  /** 開著的對話跟上別處（live-refresh）：存檔比畫面新、這段沒受保護、讀的期間本頁沒動它，才換上。 */
  pullStoredSession: (id: string) => Promise<StoredPull>;
  updateSessionTitle: (id: string, title: string) => Promise<SaveResult>;
  /** 刪除之前問：靈魂那裡有沒有另外留一份；問不出來回 `unknown`，不當成沒有。現在不能刪（原因已經說了）回 null。 */
  findSoulCopy: (id: string) => Promise<SoulCopyView | null>;
  /** `soulToo`：靈魂那份也刪，它的先刪；沒刪成對話還在。 */
  deleteSession: (id: string, soulToo?: boolean) => Promise<DeleteOutcome>;
  /** `overwrite`：匯入時使用者在確認視窗同意覆蓋同編號的對話；只對這一次存檔有效（ADR-0313）。 */
  syncSession: (session: Session, operation?: object, options?: { overwrite?: boolean }) => Promise<SaveResult>;
  /** `backOut`：送出一則用；太大存不進去就把這個修改拿掉，不停住整段對話（ADR-0264）。 */
  updateSession: (id: string, change: SessionChange, operation?: object, options?: { backOut?: boolean }) => Promise<SaveResult>;
  getPersistence: (id: string) => PersistenceState | undefined;
  recheckSession: (id: string) => Promise<SaveResult>;
  retrySaveSession: (id: string) => Promise<SaveResult>;
  /** 重新核對發現存檔不同，而且存檔沒有別人的新內容（ADR-0313）。 */
  canRetrySave: (id: string) => boolean;
  /** 重新核對發現存檔不同：可以捨棄這一頁沒存進去的修改，換上伺服器的版本。 */
  canAdoptStored: (id: string) => boolean;
  adoptStoredSession: (id: string) => Promise<SaveResult>;
  /** 手動切分（ADR-0264）：較早的搬進舊對話庫，切好之後把這一頁接回去；結果自己出提示。 */
  splitSession: (id: string) => Promise<void>;
  prepareResume: (id: string) => Promise<Session | undefined>;
  beginProducer: (id: string) => SessionProducer | null;
  completeProducer: (token: SessionProducer, change: SessionChange, result: SaveResult,
    generation?: StreamTerminalEvent['generation']) => Promise<SaveResult>;
  scopeKey: string;
}

const SessionListContext = createContext<SessionContextType | undefined>(undefined);
const scopeId = (scope: RequestScope | null) => JSON.stringify(scope);
// 有沒存好、正在寫、停住、自己在跑或核對中的內容：外來的版本（清單重抓、讀存檔）不能蓋它
const writerBusy = (writer: SessionWriter): boolean =>
  !!(writer.unconfirmed || writer.halted || writer.producer || writer.pending.length || writer.recoveryBusy);
// 第一次存好之後，存檔裡當然有它；之後照常重讀存檔、比對內容才存（ADR-0231）。
const markSavedHere = (writer: SessionWriter) => { writer.requireAbsence = false; writer.savedHere = true; };
// 沒切成的原因；沒列在這裡的用代碼自己的說法
const SPLIT_REFUSED: Partial<Record<ErrorCode, string>> = {
  SESSION_TURN_RUNNING: 'chat.split.busy', SESSION_SAVE_FAILED: 'chat.split.unconfirmed', SYSTEM_ERROR: 'chat.split.failed' };
const soulCopy = (kind: SoulCopyView['kind']): SoulCopyView =>
  ({ kind, messages: 0, may_delete: false, merged: false, others_wrote: false, import_file: false });
const SOUL_COPY_TIMEOUT_MS = 15_000; // 有一個舊對話庫被占住時，伺服器自己要等七秒多
/** 刪不掉的原因；不認得的就說刪除失敗。 */
const whyNotDeleted = (code?: ErrorCode) =>
  code === 'SESSION_TURN_RUNNING' ? i18n.t('sidebar.soul_copy.busy')
    : code === 'SESSION_NOT_FOUND' ? i18n.t('sidebar.soul_copy.already_gone')
      : errorMsg(code === 'SESSION_OLD_HOME_NOT_DELETABLE' || code === 'AUTH_PERMISSION_DENIED' ? code : 'DB_DELETE_FAILED');
const sayNotDeleted = (why: string) => { toast.error(why, { id: 'session-delete-failed' }); };
const isTree = (messages: unknown): messages is TreeHistory => !!(messages as TreeHistory | undefined)?.messages;
const bytesOf = (session: Session) => new Blob([JSON.stringify(sessionWritePayload(session))]).size;
// 家標記由設家和清單決定（ADR-0301）：保存與讀單筆存檔回來時保留現在的標記，不換成送出時或單筆存檔裡的。
const withSavedHome = (session: Session, writer: SessionWriter): Session => ({ ...session, ...homeFieldsOf(writer.confirmed) });
// 「僅重試保存」只在存檔沒有別人的新內容時可用（ADR-0313）：剪裁接得上（ADR-0302），或存檔還是失敗那次的底
const retryAllowed = (writer: SessionWriter, draft: Session): boolean => {
  const recovery = writer.recovery;
  if (!recovery?.exists) return false;
  if (graftOntoTrim(recovery.session, writer.confirmed, draft)) return true;
  const base = writer.failedBase;
  if (!base) return false;
  return base.kind === 'revision' ? recovery.revision === base.revision : sameStoredBase(base.session, recovery.session, draft);
};

export function SessionListProvider({ children }: { children: React.ReactNode }) {
  const refreshProjects = useRefreshProjects();
  const [sessions, renderSessions] = useState<Session[]>([]);
  const sessionsRef = useRef<Session[]>([]);
  const writers = useRef(new Map<string, SessionWriter>());
  const operations = useRef(new WeakMap<object, Map<string, Promise<SaveResult>>>());
  const requests = useRef(new Set<AbortController>());
  const fromRefresh = useRef(new WeakSet<Session>());
  const asked = useRef(new Map<string, Session>()); // 按下刪除時（或上次說「剛有新內容」時）這一頁的那一份：之後多的要先說
  // 清單請求的先後（ADR-0301）：最後送出的號碼、已換上的號碼、設家當下已送出的號碼
  const listOrder = useRef({ sent: 0, applied: 0, beforeHome: 0 });
  const deleted = useRef(new Map<string, number>()); // 這一頁刪掉的 → 那時已送出到幾號：那些清單裡還有它
  const splitRef = useRef<SessionContextType['splitSession'] | null>(null); // 提示上的「切分」按下去時才讀
  const scopeRef = useRef<RequestScope | null>(captureRequestScope());
  const [scopeKey, setScopeKey] = useState(() => scopeId(scopeRef.current));
  const [loadedScopeKey, setLoadedScopeKey] = useState<string | null>(null);

  // 全部 ingress 共用此同步 transition。React 只收到值，不執行帶副作用的 updater。
  const setSessions = useCallback<React.Dispatch<React.SetStateAction<Session[]>>>((action) => {
    const next = typeof action === 'function' ? action(sessionsRef.current) : action;
    sessionsRef.current = next;
    renderSessions(next);
  }, []);
  const getSession = useCallback((id: string) => sessionsRef.current.find(session => session.id === id), []);

  const ensureScope = useCallback(() => {
    const current = captureRequestScope();
    if (scopeId(current) !== scopeId(scopeRef.current)) {
      for (const controller of requests.current) controller.abort();
      requests.current.clear();
      for (const writer of writers.current.values()) writer.producer?.release();
      writers.current.clear();
      operations.current = new WeakMap();
      scopeRef.current = current;
      clearFailureDetails();
      clearTaskLists();
      clearInterjections();
      setSessions([]);
      setScopeKey(scopeId(current));
    }
    return current;
  }, [setSessions]);

  const getWriter = useCallback((session: Session) => {
    let writer = writers.current.get(session.id);
    if (!writer) {
      writer = { confirmed: structuredClone(session), tail: Promise.resolve(), pending: [], generation: 0, intent: 0, halted: false };
      writers.current.set(session.id, writer);
    }
    return writer;
  }, []);

  // set_home 成功後存檔的家欄位變了。這是存檔的事實，不是外部輸入：有未確認草稿的對話也跟著改，其他內容照留。
  // 家欄位不算進版本（ADR-0301）：版本和待恢復的版本都照用，不必重讀存檔。
  const applySavedHome = useCallback((id: string, agentId: string, isHome: boolean) => {
    listOrder.current.beforeHome = listOrder.current.sent;
    const previous = sessionsRef.current;
    setSessions(applySetHome(previous, id, agentId, isHome).map((session, index) => {
      if (session === previous[index]) return session;
      const writer = getWriter(session);
      writer.confirmed = { ...writer.confirmed, ...homeFieldsOf(session) };
      return session;
    }));
  }, [getWriter, setSessions]);

  const report = useCallback((id: string, result: SaveResult, what: 'send' | 'edit' | 'reply' = 'edit') => {
    if (isOldHomeRefused(result)) { toast.error(errorMsg('SESSION_OLD_HOME_READ_ONLY')); return; }
    if (isTooLarge(result)) {
      const canSplit = result.overflow !== undefined;
      const action = canSplit ? { label: i18n.t('chat.split.action'), onClick: () => { void splitRef.current?.(id); } } : undefined;
      toast.error(i18n.t(`chat.too_large.${canSplit ? what : 'import'}`), // 不會自己消失：放上面，右下角會蓋住「傳送」
        { id: tooLargeToast(id), duration: Infinity, closeButton: true, position: 'top-center', action });
      return;
    }
    if (!isSaved(result)) {
      logSSOTError(new Error('Session persistence was not confirmed'), `SessionListProvider:syncSession:${id}`);
      toast.error(errorMsg('SESSION_SAVE_FAILED'), { id: 'session-sync-failed' });
    }
  }, []);

  const rejectChange = useCallback((id: string, writer: SessionWriter, pending?: PendingChange): SaveResult => {
    const result = rejectedSave();
    writer.halted = !writer.confirmed.incognito;
    writer.result = result;
    if (pending) writer.pending = writer.pending.filter(item => item !== pending);
    // 保留最後可呈現草稿；後續只允許明示核對，不自動重放失效語意。
    setSessions(previous => [...previous]);
    report(id, result);
    return result;
  }, [report, setSessions]);

  const fetchSnapshot = useCallback(async (id: string, scope: RequestScope | null): Promise<SnapshotOutcome> => {
    if (!isRequestScopeCurrent(scope)) return { kind: 'retry' };
    const controller = new AbortController();
    requests.current.add(controller);
    try {
      const response = await fetchTouka(scope!.proxyOrigin, `/v1/ui/sessions/${encodeURIComponent(id)}?snapshot=true`,
        { requestScope: scope, signal: controller.signal });
      if (response.ok && response.status === 200) {
        const body: unknown = await response.json();
        if (!isRequestScopeCurrent(scope) || controller.signal.aborted) return { kind: 'retry' };
        const snapshot = parseSessionSnapshot(body, id);
        return snapshot ? { kind: 'found', snapshot } : { kind: 'denied' };
      }
      if (response.status === 403) return { kind: 'denied' };
      // 後端讀取時的任何錯誤都回這個代碼：舊格式被嚴格讀取擋下（async_db `_parse_session_row`），或只是資料庫暫時忙
      if (await getResponseErrorCode(response) === 'SESSION_SAVE_FAILED') return { kind: 'unreadable' };
      return { kind: 'retry' };
    } catch { return { kind: 'retry' }; }
    finally { requests.current.delete(controller); }
  }, []);

  const readSnapshot = useCallback(async (id: string, scope: RequestScope | null): Promise<SessionSnapshot | null> => {
    const outcome = await fetchSnapshot(id, scope);
    return outcome.kind === 'found' ? outcome.snapshot : null;
  }, [fetchSnapshot]);

  const discoverSession = useCallback(async (id: string): Promise<DiscoverResult> => {
    const scope = ensureScope();
    if (getSession(id)) return 'known';
    const outcome = await fetchSnapshot(id, scope);
    if (outcome.kind !== 'found') return outcome.kind;
    if (!outcome.snapshot.exists) return 'absent';
    // 清單已經有了（重新整理帶回來）就不蓋掉；身分換了的回應 fetchSnapshot 已經丟掉
    if (getSession(id)) return 'known';
    const { revision, session: stored } = outcome.snapshot;
    const round_count = countRounds(getLinearMessages(migrateFlatToTree(stored.messages)));
    const session: Session = { ...stored, round_count, revision };
    // 不走對外的 setSessions：它會拿掉版本、標成未確認，新對話的下一則就存不進去
    const writer = writers.current.get(id);
    if (writer && !writer.halted && !writer.unconfirmed && !writer.producer && !writer.pending.length && !writer.recoveryBusy) {
      writer.confirmed = structuredClone(session);
    }
    setSessions(previous => replaceSession(previous, session));
    return 'added';
  }, [ensureScope, fetchSnapshot, getSession, setSessions]);

  const bindBase = useCallback(async (writer: SessionWriter, scope: RequestScope | null,
    allowAbsentDelete = false): Promise<SaveResult | null> => {
    if (writer.confirmed.incognito || writer.confirmed.revision) return null;
    const snapshot = await readSnapshot(writer.confirmed.id, scope);
    if (!snapshot) return unknownSave();
    if (snapshot.exists) {
      if (writer.requireAbsence || !matchesSessionContent(writer.confirmed, snapshot.session)) return rejectedSave();
      writer.confirmed = withSavedHome({ ...writer.confirmed, ...snapshot.session, revision: snapshot.revision }, writer);
    } else {
      if (!writer.requireAbsence && !allowAbsentDelete) return { status: 'failed', error_code: ERRORS.SESSION_NOT_FOUND.id };
      writer.confirmed = { ...writer.confirmed, revision: snapshot.revision };
    }
    writer.unconfirmed = false;
    return null;
  }, [readSnapshot]);

  const save = useCallback(async (session: Session, scope: RequestScope | null, writer: SessionWriter,
    base: Session | null = writer.requireAbsence ? null : writer.confirmed): Promise<SaveResult> => {
    if (session.incognito) return { status: 'skipped', reason: 'incognito' };
    if (!isRequestScopeCurrent(scope)) return rejectedSave();
    const controller = new AbortController();
    requests.current.add(controller);
    const post = (payload: Record<string, unknown>) => fetchTouka(scope!.proxyOrigin, `/v1/ui/sessions/${session.id}`, {
      method: 'POST', body: JSON.stringify({ ...payload, revision: session.revision }), requestScope: scope, signal: controller.signal,
    });
    try {
      // `base` 就是 `revision` 那份存檔：只送有變的，請求大小和對話多長無關（ADR-0387）
      const patch = isTree(base?.messages) && isTree(session.messages) ? diffTree(base.messages, session.messages) : null;
      const { messages, ...others } = sessionWritePayload(session);
      let res = await post(patch ? { ...others, message_patch: patch } : { ...others, messages });
      const refusedPatch = patch !== null && res.status === 422; // 接不上，或伺服器是不認得它的舊版：照舊送整棵，版本照樣核對
      if (refusedPatch && isRequestScopeCurrent(scope)) res = await post({ ...others, messages });
      if (!isRequestScopeCurrent(scope)) return unknownSave();
      if (res.status === 413) { // 代理伺服器擋的內容不是 JSON：先看狀態碼
        const splitHelps = base && (!patch || refusedPatch); // 只送有變的還太大：是這一則自己太大，切分幫不上忙
        return { status: 'failed', error_code: ERRORS.REQUEST_TOO_LARGE.id, ...(splitHelps && { overflow: Math.max(0, bytesOf(session) - bytesOf(base)) }) };
      }
      const body: unknown = await res.json();
      if (!isRequestScopeCurrent(scope) || controller.signal.aborted) return unknownSave();
      const refused = parseProjectRefused(res.status, body);
      if (refused) return refused;
      if (res.status !== 200 || !res.ok || !body || typeof body !== 'object' ||
          !('status' in body) || body.status !== 'success' || !('session_id' in body) ||
          body.session_id !== session.id || !('persistence' in body)) return unknownSave();
      const result = parseSaveResult(body.persistence);
      // 一般全樹保存不能以 text/no_text 當作本次全樹已保存。
      return result?.status === 'saved' && result.representation === 'full' ? result :
        result?.status === 'failed' || result?.status === 'unknown' ? result : unknownSave();
    } catch {
      return unknownSave();
    } finally {
      requests.current.delete(controller);
    }
  }, []);

  // 不能放進這個專案（ADR-0378）：說原因；手上的專案清單也舊了
  const sayRefused = useCallback((reason: string, also = '') => {
    toast.error(i18n.t(`projects.place.refused.${reason}`) + also);
    void refreshProjects?.();
  }, [refreshProjects]);

  // 版本舊被擋：是聊天側剪裁或心跳寫的提示造成的，就以存檔為底接上去再存一次；只接一次（ADR-0302、ADR-0393）
  const saveOverTrim = useCallback(async (result: SaveResult, writer: SessionWriter, intended: Session,
    scope: RequestScope | null): Promise<[SaveResult, Session]> => {
    if (result.status !== 'failed' || intended.incognito) return [result, intended];
    const snapshot = await readSnapshot(intended.id, scope);
    const grafted = snapshot?.exists ? graftOntoTrim(snapshot.session, writer.confirmed, intended) ??
      graftOverSystem(snapshot.session, writer.confirmed, intended) : null;
    if (!snapshot?.exists || !grafted) return [result, intended];
    const next = { ...grafted, revision: snapshot.revision };
    return [await save(next, scope, writer, snapshot.session), next];
  }, [readSnapshot, save]);

  // 兩個視窗接著同一輪（live-refresh）：後存的那邊被版本擋下，存檔已是同一個回覆（同 id、同上一則、同文字）就換上存檔，
  // 不當成保存失敗。只看版本衝突（後端回通用的保存失敗碼，且存檔版本確實不是送出的那個）；其他照舊（ADR-0231、0313）。
  const adoptSameTurn = useCallback(async (result: SaveResult, intended: Session,
    scope: RequestScope | null): Promise<(Session & { revision: string }) | null> => {
    if (result.status !== 'failed' || result.error_code !== ERRORS.SESSION_SAVE_FAILED.id || intended.incognito) return null;
    const mine = migrateFlatToTree(intended.messages).messages;
    const reply = mine[migrateFlatToTree(intended.messages).currentId ?? ''];
    const asked = reply?.parentId ? mine[reply.parentId] : undefined;
    if (reply?.role !== 'assistant' || !asked) return null;
    const snapshot = await readSnapshot(intended.id, scope);
    if (!snapshot?.exists || snapshot.revision === intended.revision) return null;
    const stored = migrateFlatToTree(snapshot.session.messages).messages;
    return stored[reply.id]?.parentId === asked.id && stored[reply.id].content === reply.content &&
      stored[asked.id]?.content === asked.content ? { ...intended, ...snapshot.session, revision: snapshot.revision } : null;
  }, [readSnapshot]);

  const updateSession = useCallback((id: string, change: SessionChange, operation: object = {},
    { overwrite = false, backOut = false } = {}): Promise<SaveResult> => {
    const scope = ensureScope();
    const current = getSession(id);
    if (!current) return Promise.resolve(rejectedSave());
    const writer = getWriter(current);
    const operationScope = JSON.stringify([id, writer.generation]);
    const sessionOperations = operations.current.get(operation) ?? new Map<string, Promise<SaveResult>>();
    const existingOperation = sessionOperations.get(operationScope);
    if (existingOperation) return existingOperation;
    writer.intent++;
    writer.recovery = undefined;
    const pending = { change };
    writer.pending.push(pending);
    if (!writer.halted) writer.result = { status: 'pending' };
    let optimistic: Session;
    try { optimistic = applySessionChange(current, change); }
    catch { return Promise.resolve(rejectChange(id, writer, pending)); }
    setSessions(previous => replaceSession(previous, optimistic));
    const generation = writer.generation;
    const run = writer.tail.then(async (): Promise<SaveResult> => {
      if (writer.producer) await writer.producer.done;
      if (writers.current.get(id) !== writer || writer.generation !== generation ||
          (!current.incognito && !isRequestScopeCurrent(scope))) return rejectedSave();
      // 這個修改存不進去：拿掉它，畫面退回最後確認的內容加上還在等的，不停住
      const drop = (result: SaveResult): SaveResult => {
        writer.pending = writer.pending.filter(item => item !== pending);
        writer.result = writer.pending.length ? { status: 'pending' } : isTooLarge(result) ? result : writer.confirmed.revision
          ? { status: 'saved', representation: 'full', revision: writer.confirmed.revision } : undefined;
        try {
          const kept = writer.pending.reduce<Session>((state, item) => applySessionChange(state, item.change), writer.confirmed);
          setSessions(previous => replaceSession(previous, kept));
        } catch { return rejectChange(id, writer); }
        return result;
      };
      if (writer.halted) {
        writer.pending = writer.pending.filter(item => item !== pending);
        const stopped = writer.result?.status === 'failed' || writer.result?.status === 'unknown' ? writer.result : unknownSave();
        if (backOut && isTooLarge(stopped)) { // 已經因為太大停住：送出的這一則不留在畫面，其他沒存的照留
          if (getSession(id) === optimistic) setSessions(previous => replaceSession(previous, current));
          report(id, stopped, 'send');
        }
        return stopped;
      }
      let overwriteError: SaveResult | null = null;
      if (overwrite && !current.incognito) {
        // 匯入時同意覆蓋（ADR-0313）：以讀到的存檔為底送出；讀完到送出之間有人寫，後端照樣擋下
        const stored = await readSnapshot(id, scope);
        if (writers.current.get(id) !== writer || writer.generation !== generation || !isRequestScopeCurrent(scope)) return rejectedSave();
        if (!stored) overwriteError = unknownSave();
        else if (stored.exists) {
          writer.confirmed = withSavedHome({ ...writer.confirmed, ...stored.session, revision: stored.revision }, writer);
          writer.requireAbsence = false;
          writer.unconfirmed = false;
        }
      }
      const baseError = overwriteError ?? await bindBase(writer, scope);
      if (writers.current.get(id) !== writer || writer.generation !== generation ||
          (!current.incognito && !isRequestScopeCurrent(scope))) return rejectedSave();
      let intended: Session;
      const sentBase = writer.confirmed;
      try { intended = { ...applySessionChange(writer.confirmed, change), revision: writer.confirmed.revision }; }
      catch { return rejectChange(id, writer, pending); }
      let result = baseError ?? await save(intended, scope, writer, overwrite ? null : undefined); // 整份蓋掉的：切原本那段沒有用
      const sent = intended;
      // 第一次存之前就對不上的（清單給的沒有版本）也試一次；匯入的不算，要人決定
      if (!baseError || !writer.requireAbsence) [result, intended] = await saveOverTrim(result, writer, intended, scope);
      const grafted = intended !== sent;
      if (writers.current.get(id) !== writer || writer.generation !== generation) return result;
      const refused = projectRefusedReason(result);
      const unlinked = refused !== null && writer.requireAbsence === true;
      if (refused && (unlinked || intended.project_id !== sentBase.project_id)) {
        // 這個修改永遠存不進去：說原因，不停住
        sayRefused(refused, unlinked ? i18n.t('projects.place.refused.unlinked') : '');
        if (!unlinked) return drop(result);
        // 全新的對話：改成一般對話再存一次；畫面先改，下一次又沒存到時說的話還是真的
        const { project_id } = intended;
        setSessions(previous => previous.map(one => one.id === id && one.project_id === project_id ? { ...one, project_id: null } : one));
        intended = { ...intended, project_id: null };
        result = await save(intended, scope, writer);
        if (writers.current.get(id) !== writer || writer.generation !== generation) return result;
      }
      // 舊家唯讀（ADR-0307）、送出的這一則太大：退回存檔的內容，不留等人核對的保存失敗
      if (isOldHomeRefused(result) || (backOut && isTooLarge(result))) {
        report(id, result, 'send');
        return drop(result);
      }
      intended = withSavedHome(intended, writer);
      if (isSaved(result)) {
        writer.unconfirmed = false;
        writer.failedBase = undefined;
        markSavedHere(writer);
        writer.confirmed = { ...intended, ...(result.status === 'saved' ? { revision: result.revision } : {}) };
      } else {
        writer.halted = true;
        // 底沒對上（bindBase 擋下）或接過剪裁：判斷不了，不留底。存檔前讀存檔失敗只是沒讀到，底照樣是最後確認的內容（ADR-0313）
        writer.failedBase = grafted || (overwrite && isTooLarge(result)) || (baseError && baseError.status !== 'unknown') ? undefined : { kind: 'content', session: unlinked ? { ...sentBase, project_id: null } : sentBase };
      }
      writer.result = result;
      writer.pending = writer.pending.filter(item => item !== pending);
      if (isSaved(result)) {
        const latest = getSession(id);
        let preview: Session | undefined;
        try { preview = grafted ? writer.pending.reduce<Session>((state, item) => applySessionChange(state, item.change), intended) : latest; }
        catch { return rejectChange(id, writer); }
        if (preview) setSessions(previous => replaceSession(previous, { ...preview,
          ...(result.status === 'saved' ? { revision: result.revision } : {}) }));
      } else setSessions(previous => [...previous]);
      report(id, result);
      return result;
    });
    writer.tail = run;
    sessionOperations.set(operationScope, run);
    operations.current.set(operation, sessionOperations);
    return run;
  }, [ensureScope, getSession, getWriter, setSessions, save, saveOverTrim, report, bindBase, rejectChange, readSnapshot, sayRefused]);

  const syncSession = useCallback((session: Session, operation?: object, options: { overwrite?: boolean } = {}) => {
    ensureScope();
    if (!getSession(session.id)) setSessions(previous => replaceSession(previous, session));
    const writer = getWriter(getSession(session.id)!);
    if (!writer.confirmed.revision && !writer.savedHere) writer.requireAbsence = true;
    // 只有建立／明確匯入使用 snapshot；既有 session 的操作改走 semantic change。
    return updateSession(session.id, () => session, operation, { overwrite: options.overwrite });
  }, [ensureScope, getSession, getWriter, setSessions, updateSession]);

  const getPersistence = useCallback((id: string) => writers.current.get(id)?.result, []);
  const beginProducer = useCallback((id: string): SessionProducer | null => {
    const scope = ensureScope();
    const session = getSession(id);
    if (!session) return null;
    const writer = getWriter(session);
    if (writer.halted || writer.pending.length || writer.producer || writer.recoveryBusy === true) return null;
    writer.recoveryBusy = false;
    let release!: () => void;
    const done = new Promise<void>(resolve => { release = resolve; });
    const token = { sessionId: id, scope, generation: writer.generation };
    writer.producer = { token, done, release };
    return token;
  }, [ensureScope, getSession, getWriter]);

  const completeProducer = useCallback(async (token: SessionProducer, change: SessionChange, terminal: SaveResult,
    generation: StreamTerminalEvent['generation'] = 'completed') => {
    const writer = writers.current.get(token.sessionId);
    if (!writer?.producer || writer.producer.token !== token || writer.generation !== token.generation ||
        (!writer.confirmed.incognito && !isRequestScopeCurrent(token.scope))) return rejectedSave();
    const producer = writer.producer;
    try {
      let intended: Session;
      const sentBase = writer.confirmed;
      let grafted = false;
      try { intended = applySessionChange(writer.confirmed, change); }
      catch { return rejectChange(token.sessionId, writer); }
      // 後端已存文字版：正常結束的那則，或模型失敗時存的失敗那則（ADR-0364）
      const backendSaved = terminal.status === 'saved' && (generation === 'completed' || generation === 'error');
      let result: SaveResult = writer.confirmed.incognito ? { status: 'skipped', reason: 'incognito' } :
        generation === 'completed' || backendSaved || terminal.status === 'unknown' || terminal.status === 'failed' ? terminal : unknownSave();
      // 後端沒寫這一輪（沒有文字、Hook 擋下、模型失敗但版本已對不上）：用 user 保存拿到的版本把畫面這一則存一次（ADR-0231 決定 6）
      const backendSkipped = terminal.status === 'skipped' && (generation === 'completed'
        ? terminal.reason === 'no_text' || writer.confirmed.incognito
        : generation === 'error' && terminal.reason === 'generation_failed');
      if (backendSaved || backendSkipped) {
        if (terminal.status === 'saved') intended.revision = terminal.revision;
        result = await save(intended, token.scope, writer);
        const sent = intended;
        [result, intended] = await saveOverTrim(result, writer, intended, token.scope);
        grafted = intended !== sent;
        const adopted = grafted ? null : await adoptSameTurn(result, intended, token.scope);
        if (adopted) [result, intended] = [{ status: 'saved', representation: 'full', revision: adopted.revision }, adopted];
        // 舊家交接開始後存不進去（ADR-0307）：這一輪後端沒寫，或已經存了文字，都沒有東西能再改，不算保存失敗
        const settled = terminal.status === 'saved' ? terminal.revision : backendSkipped ? writer.confirmed.revision : undefined;
        if (isOldHomeRefused(result) && settled) result = { status: 'saved', representation: 'full', revision: settled };
      } else if (generation === 'completed') {
        // 這一輪進行中別處改過標題或模式：後端接在最新的存檔上存好、仍回「被拒」（ADR-0372），換上那份存檔
        const adopted = await adoptSameTurn(result, intended, token.scope);
        if (adopted) [result, intended] = [{ status: 'saved', representation: 'full', revision: adopted.revision }, adopted];
      }
      if (writers.current.get(token.sessionId) !== writer || writer.producer !== producer) return result;
      intended = withSavedHome(intended, writer);
      writer.result = result;
      writer.halted = !isSaved(result);
      // 後端已存回覆文字版：畫面拿不到文字版的內容，只能比版本號；其他情況根據的是最後確認的版本（ADR-0313）
      writer.failedBase = !writer.halted || grafted ? undefined
        : backendSaved ? { kind: 'revision', revision: terminal.revision }
          : { kind: 'content', session: sentBase };
      if (isSaved(result)) writer.confirmed = { ...intended,
        ...(result.status === 'saved' ? { revision: result.revision } : {}) };
      // 先合併真終態富樹，再重播尚未送出的純語意命令；不能覆蓋晚到的 UI 選擇。
      let preview: Session;
      try { preview = writer.pending.reduce((state, item) => applySessionChange(state, item.change), intended); }
      catch { return rejectChange(token.sessionId, writer); }
      setSessions(previous => replaceSession(previous, preview));
      report(token.sessionId, result, 'reply');
      return result;
    } finally {
      if (writer.producer === producer) writer.producer = undefined;
      producer.release();
    }
  }, [save, saveOverTrim, adoptSameTurn, setSessions, report, rejectChange]);

  const recheckSession = useCallback(async (id: string): Promise<SaveResult> => {
    const scope = ensureScope();
    const writer = writers.current.get(id);
    const draft = getSession(id);
    if (!writer || !draft || writer.producer || writer.pending.length || writer.recoveryBusy) return rejectedSave();
    if (draft.incognito) return { status: 'skipped', reason: 'incognito' };
    const generation = writer.generation;
    const intent = writer.intent;
    const tail = writer.tail;
    writer.recoveryBusy = true;
    writer.recovery = undefined;
    const snapshot = await readSnapshot(id, scope);
    writer.recoveryBusy = false;
    if (writers.current.get(id) !== writer || writer.generation !== generation || !isRequestScopeCurrent(scope)) return unknownSave();
    if (writer.intent !== intent || writer.tail !== tail) {
      setSessions(previous => [...previous]);
      return rejectedSave();
    }
    // 太大是確定沒存進去：讀不到存檔、或之後還存得回去的，照舊說太大，「切分」才一直按得到
    let result: SaveResult = isTooLarge(writer.result) ? writer.result : unknownSave();
    if (snapshot?.exists) {
      if (matchesSessionContent(draft, snapshot.session)) {
        result = { status: 'saved', representation: 'full', revision: snapshot.revision };
        writer.unconfirmed = false;
        writer.failedBase = undefined;
        markSavedHere(writer);
        writer.confirmed = withSavedHome({ ...draft, ...snapshot.session, revision: snapshot.revision }, writer);
        setSessions(previous => replaceSession(previous, writer.confirmed));
      } else {
        writer.recovery = snapshot;
        writer.retryable = retryAllowed(writer, draft);
        if (!writer.retryable || !isTooLarge(result)) result = rejectedSave();
      }
    } else if (snapshot?.exists === false) result = { status: 'failed', error_code: ERRORS.SESSION_NOT_FOUND.id };
    writer.halted = !isSaved(result) && (writer.halted || result !== writer.result);
    writer.result = result;
    setSessions(previous => [...previous]);
    return result;
  }, [ensureScope, getSession, readSnapshot, setSessions]);

  const retrySaveSession = useCallback((id: string): Promise<SaveResult> => {
    const scope = ensureScope();
    const writer = writers.current.get(id);
    const draft = getSession(id);
    if (!writer || !draft || writer.producer || writer.pending.length || writer.recoveryBusy || writer.result?.status !== 'failed' ||
        !writer.recovery?.exists || !retryAllowed(writer, draft)) return Promise.resolve(rejectedSave());
    const recovery = writer.recovery;
    writer.recovery = undefined; // 一次人工指令只送一次；雙按不加入第二個 POST。
    writer.recoveryBusy = true;
    writer.result = { status: 'pending' };
    setSessions(previous => [...previous]);
    const generation = writer.generation;
    const run = writer.tail.then(async () => {
      if (writers.current.get(id) !== writer || writer.generation !== generation || !isRequestScopeCurrent(scope)) return rejectedSave();
      // 存檔是剪裁造成的：接上去，不把剪掉的寫回去（ADR-0302）
      const grafted = graftOntoTrim(recovery.session, writer.confirmed, draft);
      let intended = { ...(grafted ?? draft), revision: recovery.revision };
      let result = await save(intended, scope, writer, recovery.session);
      const refused = projectRefusedReason(result);
      if (refused && intended.project_id !== recovery.session.project_id) {
        sayRefused(refused); // 再試幾次都一樣：放回原本的專案，其他修改照樣存
        intended = { ...intended, project_id: recovery.session.project_id };
        result = await save(intended, scope, writer, recovery.session);
      }
      if (writers.current.get(id) !== writer || writer.generation !== generation) return result;
      writer.recoveryBusy = false;
      writer.result = result;
      writer.halted = !isSaved(result);
      // 這次重試根據的是重新核對讀到的存檔；再失敗就拿它當下一次的底。接過剪裁的不留底，免得之後整棵寫回、撤銷剪裁
      writer.failedBase = writer.halted && !grafted ? { kind: 'content', session: recovery.session } : undefined;
      if (result.status === 'saved' && result.representation === 'full') {
        writer.unconfirmed = false;
        markSavedHere(writer);
        writer.confirmed = { ...withSavedHome(intended, writer), revision: result.revision };
        let preview: Session;
        try { preview = writer.pending.reduce((state, item) => applySessionChange(state, item.change), writer.confirmed); }
        catch { return rejectChange(id, writer); }
        setSessions(previous => replaceSession(previous, preview));
      } else setSessions(previous => [...previous]);
      report(id, result);
      return result;
    });
    writer.tail = run;
    return run;
  }, [ensureScope, getSession, setSessions, save, report, rejectChange, sayRefused]);

  // 存檔有別人的新內容時，捨棄這一頁沒存進去的修改、換上伺服器的版本（ADR-0313）。重讀一次，不用核對時留下的舊快照。
  const adoptStoredSession = useCallback(async (id: string): Promise<SaveResult> => {
    const scope = ensureScope();
    const writer = writers.current.get(id);
    const draft = getSession(id);
    if (!writer || !draft || writer.producer || writer.pending.length || writer.recoveryBusy || writer.result?.status !== 'failed' ||
        !writer.recovery?.exists) return rejectedSave();
    const generation = writer.generation;
    const intent = writer.intent;
    writer.recoveryBusy = true;
    setSessions(previous => [...previous]);
    const snapshot = await readSnapshot(id, scope);
    writer.recoveryBusy = false;
    if (writers.current.get(id) !== writer || writer.generation !== generation || !isRequestScopeCurrent(scope)) return unknownSave();
    if (writer.intent !== intent || writer.pending.length || writer.producer || !snapshot) {
      const failed = snapshot ? rejectedSave() : unknownSave();
      setSessions(previous => [...previous]);
      report(id, failed);
      return failed;
    }
    if (!snapshot.exists) {
      writer.recovery = undefined;
      writer.result = { status: 'failed', error_code: ERRORS.SESSION_NOT_FOUND.id };
      setSessions(previous => [...previous]);
      report(id, writer.result);
      return writer.result;
    }
    const round_count = countRounds(getLinearMessages(migrateFlatToTree(snapshot.session.messages)));
    writer.confirmed = withSavedHome({ ...draft, ...snapshot.session, round_count, revision: snapshot.revision }, writer);
    const result: SaveResult = { status: 'saved', representation: 'full', revision: snapshot.revision };
    writer.result = result;
    writer.halted = false;
    writer.unconfirmed = false;
    writer.recovery = undefined;
    writer.failedBase = undefined;
    markSavedHere(writer);
    setSessions(previous => replaceSession(previous, writer.confirmed));
    return result;
  }, [ensureScope, getSession, readSnapshot, setSessions, report]);

  const prepareResume = useCallback(async (id: string): Promise<Session | undefined> => {
    const scope = ensureScope();
    const current = getSession(id);
    if (!current) return undefined;
    const writer = getWriter(current);
    if (writer.unconfirmed || writer.halted || writer.pending.length || writer.producer || writer.recoveryBusy) return undefined;
    if (current.incognito) return current;
    const intent = writer.intent;
    const generation = writer.generation;
    const reading = {};
    writer.recoveryBusy = reading;
    const snapshot = await readSnapshot(id, scope);
    if (writer.recoveryBusy !== reading) return undefined; // 讀的期間已經開始新的一輪
    writer.recoveryBusy = false;
    if (!isRequestScopeCurrent(scope) || writers.current.get(id) !== writer || writer.generation !== generation ||
        writer.intent !== intent || writer.pending.length || writer.producer) return undefined;
    if (!snapshot?.exists) {
      writer.result = snapshot ? { status: 'failed', error_code: ERRORS.SESSION_NOT_FOUND.id } : unknownSave();
      writer.halted = true;
      setSessions(previous => [...previous]);
      return undefined;
    }
    writer.confirmed = withSavedHome({ ...current, ...snapshot.session, revision: snapshot.revision }, writer);
    setSessions(previous => replaceSession(previous, writer.confirmed));
    return writer.confirmed;
  }, [ensureScope, getSession, getWriter, readSnapshot, setSessions]);

  // 開著的對話跟上別處（live-refresh）：背景讀取，不設 recoveryBusy（不能擋住使用者送出）；讀的期間本頁動過就不換
  const pullStoredSession = useCallback(async (id: string): Promise<StoredPull> => {
    const scope = ensureScope();
    const before = getSession(id);
    if (!before || before.incognito) return 'skipped';
    const writer = getWriter(before);
    if (writerBusy(writer)) return 'skipped';
    const { intent, generation, tail } = writer;
    const snapshot = await readSnapshot(id, scope);
    if (!snapshot?.exists || !isRequestScopeCurrent(scope) || writers.current.get(id) !== writer || writerBusy(writer) ||
        writer.intent !== intent || writer.generation !== generation || writer.tail !== tail || getSession(id) !== before) return 'skipped';
    if (before.revision === snapshot.revision) return 'current';
    const round_count = countRounds(getLinearMessages(migrateFlatToTree(snapshot.session.messages)));
    writer.confirmed = { ...before, ...snapshot.session, round_count, revision: snapshot.revision, is_old_home: writer.confirmed.is_old_home };
    setSessions(previous => replaceSession(previous, writer.confirmed));
    return matchesSessionContent(before, snapshot.session) ? 'current' : 'replaced';
  }, [ensureScope, getSession, getWriter, readSnapshot, setSessions]);

  const splitSession = useCallback(async (id: string): Promise<void> => {
    const scope = ensureScope();
    const session = getSession(id);
    if (!scope || !session) return;
    if (session.incognito) { toast.info(i18n.t('chat.split.incognito')); return; }
    const writer = getWriter(session);
    if (writer.splitting) return;
    if (writer.producer || writer.pending.length || writer.recoveryBusy) { toast.info(i18n.t('chat.split.busy')); return; }
    const pending_bytes = isTooLarge(writer.result) ? writer.result.overflow ?? 0 : 0;
    const shown = { id: `session-split-${id}` }; // 「正在切分」換成結果
    writer.splitting = true;
    toast.loading(i18n.t('chat.split.working'), shown);
    let said: SplitResult | ErrorCode = 'SESSION_SAVE_FAILED'; // 斷線、逾時不知道切了沒有：和伺服器說「沒有確認」一樣
    try {
      const res = await fetchTouka(scope.proxyOrigin, `/v1/ui/sessions/${encodeURIComponent(id)}/split`, {
        method: 'POST', body: JSON.stringify({ pending_bytes }), requestScope: scope,
      });
      if (res.ok) said = await res.json() as SplitResult;
      else said = await getResponseErrorCode(res) ?? (res.status >= 500 ? said : 'SYSTEM_ERROR');
    } catch { /* 照上面說的 */ }
    const mine = () => isRequestScopeCurrent(scope) && writers.current.get(id) === writer;
    const fits = typeof said !== 'string' && said.status !== 'too_large';
    let unsaved = false;
    if (mine() && (fits || said === 'SESSION_SAVE_FAILED')) {
      // 還沒存進去的內容只重新核對、接得上才再存一次；絕不自動換成存檔（會丟掉它）
      if (!writer.halted && !writer.unconfirmed) await pullStoredSession(id);
      else unsaved = !isSaved(await recheckSession(id)) &&
        !(writer.recovery && writer.retryable && isSaved(await retrySaveSession(id)));
    }
    writer.splitting = false;
    toast.dismiss(tooLargeToast(id)); // 再存一次又太大會再說：只留下面的結果
    if (!mine()) { toast.dismiss(shown.id); return; }
    if (fits && !unsaved && isTooLarge(writer.result)) writer.result = undefined; // 有空間了，送得出去
    setSessions(previous => [...previous]);
    const why = typeof said === 'string' && SPLIT_REFUSED[said];
    if (typeof said === 'string') toast.error(why ? i18n.t(why) : errorMsg(said), shown);
    else if (unsaved) toast.warning(i18n.t(isTooLarge(writer.result) && writer.result.overflow !== undefined ? 'chat.split.still_too_large' : 'chat.split.unsaved'), shown);
    else if (said.status !== 'split') toast.info(i18n.t(`chat.split.${said.status}`), shown);
    else { // 家對話搬走的那幾輪往上滑還看得到（ADR-0302）；只搬走沒在用的版本時，那些看不到
      const how = session.is_home && said.moved_rounds ? 'done_home' : said.to_soul ? 'done' : 'done_model';
      toast.success(i18n.t(`chat.split.${how}`, { count: said.moved_rounds, kept: said.kept_rounds }), shown);
    }
  }, [ensureScope, getSession, getWriter, setSessions, pullStoredSession, recheckSession, retrySaveSession]);
  useEffect(() => { splitRef.current = splitSession; }, [splitSession]);

  const refreshSessions = useCallback(async () => {
    const scope = ensureScope();
    if (!scope) return sessionsRef.current;
    const controller = new AbortController();
    requests.current.add(controller);
    const sent = new Map(sessionsRef.current.map(session => [session.id, session]));
    const order = ++listOrder.current.sent;
    try {
      const res = await fetchTouka(scope.proxyOrigin, '/v1/ui/sessions', { requestScope: scope, signal: controller.signal });
      const parsed: unknown = res.ok ? await res.json() : null;
      // 比較晚送出的那份已經換上：這份比較舊，整份不用
      if (!isRequestScopeCurrent(scope) || !Array.isArray(parsed) || order < listOrder.current.applied) return sessionsRef.current;
      listOrder.current.applied = order;
      const protectedIds = new Set([...writers.current].filter(([, writer]) => writerBusy(writer)).map(([id]) => id));
      // 請求送出後本頁自己改過或新建的那段：這份清單比它舊，不拿來蓋（另一次重抓換上的不算，live-refresh）
      for (const session of sessionsRef.current) {
        if (sent.get(session.id) !== session && !fromRefresh.current.has(session)) protectedIds.add(session.id);
      }
      const knowsHome = order > listOrder.current.beforeHome; // 設家前送出的清單，家標記也是設家前的
      const listed = (parsed as Session[]).filter(({ id }) => order > (deleted.current.get(id) ?? 0)); // 剛刪掉的不放回來
      const merged = mergeSessionRefresh(sessionsRef.current, listed, protectedIds, knowsHome);
      for (const session of merged) if (!protectedIds.has(session.id)) fromRefresh.current.add(session);
      for (const session of listed) {
        const writer = writers.current.get(session.id);
        if (writer) writer.confirmed = !protectedIds.has(session.id) ? structuredClone(session)
          : knowsHome ? { ...writer.confirmed, ...homeFieldsOf(session) } : writer.confirmed;
      }
      setSessions(merged);
      setLoadedScopeKey(scopeId(scope));
      return merged;
    } catch {
      return sessionsRef.current;
    } finally {
      requests.current.delete(controller);
    }
  }, [ensureScope, setSessions]);

  const updateSessionTitle = useCallback((id: string, title: string) =>
    updateSession(id, current => ({ ...current, title })), [updateSession]);

  const findSoulCopy = useCallback(async (id: string): Promise<SoulCopyView | null> => {
    const scope = ensureScope();
    const session = getSession(id);
    if (session) asked.current.set(id, session);
    if (!scope || session?.incognito) return soulCopy('none');
    try {
      const res = await fetchTouka(scope.proxyOrigin, `/v1/ui/sessions/${encodeURIComponent(id)}/soul-copy`,
        { requestScope: scope, signal: AbortSignal.timeout(SOUL_COPY_TIMEOUT_MS) });
      const body: unknown = res.ok ? await res.json() : null;
      if (body && typeof body === 'object' && 'kind' in body) return body as SoulCopyView;
      if (res.status === 403 || res.status === 409) { // 現在不能刪：當場說原因，不走到「再按一次」
        sayNotDeleted(whyNotDeleted(await getResponseErrorCode(res)));
        return null;
      }
    } catch { /* 不知道 */ }
    return soulCopy('unknown');
  }, [ensureScope, getSession]);

  const deleteSession = useCallback(async (id: string, soulToo?: boolean): Promise<DeleteOutcome> => {
    const scope = ensureScope();
    const session = getSession(id);
    if (!session) {
      if (soulToo) sayNotDeleted(whyNotDeleted('SESSION_NOT_FOUND')); // 視窗開著時已經在別處刪掉
      return soulToo !== undefined; // 視窗裡按的：已經是他要的樣子
    }
    const writer = getWriter(session);
    if (writer.producer || writer.halted || writer.recoveryBusy) {
      sayNotDeleted(i18n.t(writer.producer ? 'chat.split.busy' : 'sidebar.soul_copy.unsaved'));
      return false;
    }
    const generation = writer.generation;
    const unsure: DeleteOutcome = soulToo ? 'half' : false; // 不知道停在哪：靈魂那份可能已經刪了一部分
    const changed = (): DeleteOutcome => { // 這一頁已經換成新的：說一聲，再按一次就是刪這一份
      asked.current.set(id, getSession(id) ?? session);
      sayNotDeleted(i18n.t('sidebar.soul_copy.changed'));
      return 'changed';
    };
    const run = writer.tail.then(async (): Promise<DeleteOutcome> => {
      if (writers.current.get(id) !== writer || writer.generation !== generation || writer.halted ||
          (!session.incognito && !isRequestScopeCurrent(scope))) return false;
      if (!session.incognito) {
        await pullStoredSession(id); // 這一頁沒有沒存好的內容：刪存檔現在的版本
        const [latest, seen] = [getSession(id), asked.current.get(id) ?? session];
        if (latest && latest !== seen && someoneSpoke(latest, seen)) return changed(); // 心跳寫的不擋；他按下刪除之後有人說的，先說
        const baseError = await bindBase(writer, scope, true);
        if (baseError || writers.current.get(id) !== writer || writer.generation !== generation) {
          writer.result = baseError ?? unknownSave(); writer.halted = true;
          setSessions(previous => [...previous]);
          return false;
        }
        const tried = writer.confirmed;
        const controller = new AbortController();
        requests.current.add(controller);
        try {
          const res = await fetchTouka(scope!.proxyOrigin, `/v1/ui/sessions/${id}${soulToo ? '?with_soul_copy=true' : ''}`, {
            method: 'DELETE', headers: { 'If-Match': tried.revision! }, requestScope: scope, signal: controller.signal,
          });
          const body: unknown = res.status === 200 && res.ok ? await res.json() : null;
          if (!isRequestScopeCurrent(scope) || controller.signal.aborted) return false;
          if (!body || typeof body !== 'object' ||
              !('status' in body) || body.status !== 'success' || !('session_id' in body) || body.session_id !== id) {
            const code = await getResponseErrorCode(res);
            if (code === 'SESSION_SAVE_FAILED') { // 剛好又寫了新的：再按一次就是新的那份。看內容：刪到最後沒存成時只有版本會變
              await pullStoredSession(id);
              if (!matchesSessionContent(tried, getSession(id) ?? tried)) return changed();
            }
            sayNotDeleted(whyNotDeleted(code));
            // 已經在別處刪掉的照樣從清單拿掉
            if (code !== 'SESSION_NOT_FOUND') return res.status === 403 || res.status === 409 ? false : unsure;
          }
        } catch {
          if (isRequestScopeCurrent(scope)) sayNotDeleted(whyNotDeleted());
          return unsure;
        } finally {
          requests.current.delete(controller);
        }
      }
      writer.generation++;
      writer.halted = true;
      // 心跳對話的編號固定，刪掉後下次心跳會重建同一個編號：退役的 writer 不能留著等它回來
      writers.current.delete(id);
      asked.current.delete(id);
      deleted.current.set(id, listOrder.current.sent);
      setSessions(previous => previous.filter(item => item.id !== id));
      return true;
    });
    writer.tail = run;
    return run;
  }, [ensureScope, getSession, getWriter, setSessions, bindBase, pullStoredSession]);

  useEffect(() => {
    const activeRequests = requests.current;
    const handleScopeChanged = () => { ensureScope(); void refreshSessions(); };
    const unsubscribe = subscribeCredentialScope(handleScopeChanged);
    // 非同步載入；所有實際 state transition 在單一同步入口。
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 清單讀到後才標「讀過」（在 await 之後，非同步 setState 屬預期）
    void refreshSessions();
    window.addEventListener('touka_auth_changed', handleScopeChanged);
    window.addEventListener('touka_connections_updated', handleScopeChanged);
    window.addEventListener('storage', handleScopeChanged);
    return () => {
      for (const controller of activeRequests) controller.abort();
      unsubscribe();
      window.removeEventListener('touka_auth_changed', handleScopeChanged);
      window.removeEventListener('touka_connections_updated', handleScopeChanged);
      window.removeEventListener('storage', handleScopeChanged);
    };
  }, [ensureScope, refreshSessions]);

  const value = useMemo<SessionContextType>(() => {
    // 舊元件在 await 之後仍可能持有命令；不能重新捕獲新登入的 scope 來送舊內容。
    const current = () => scopeId(captureRequestScope()) === scopeKey && scopeId(scopeRef.current) === scopeKey;
    return {
      sessions, scopeKey,
      listLoaded: loadedScopeKey === scopeKey,
      discoverSession: id => current() ? discoverSession(id) : Promise.resolve('retry' as const),
      pullStoredSession: id => current() ? pullStoredSession(id) : Promise.resolve('skipped' as const),
      setSessions: action => {
        if (!current()) return;
        const previous = sessionsRef.current;
        const proposed = typeof action === 'function' ? action(previous) : action;
        const retained = new Map<string, Session>();
        for (const local of previous) {
          const writer = writers.current.get(local.id);
          if (writer && writerBusy(writer)) retained.set(local.id, local);
        }
        const next = proposed.map(session => {
          const protectedSession = retained.get(session.id);
          if (protectedSession) {
            retained.delete(session.id);
            return { ...protectedSession, deepResearch: session.deepResearch, mcpDispatcher: session.mcpDispatcher };
          }
          const writer = writers.current.get(session.id);
          const previousSession = writer?.confirmed ?? previous.find(item => item.id === session.id);
          if (previousSession && sessionContentKey(sessionWritePayload(session)) !== sessionContentKey(sessionWritePayload(previousSession))) {
            // 外部整樹是 UI 輸入，不是保存證據；下一個命令必須重新核對其基底。
            const unconfirmed = { ...session, revision: undefined };
            const unconfirmedWriter = writer ?? getWriter(unconfirmed);
            unconfirmedWriter.confirmed = structuredClone(unconfirmed);
            unconfirmedWriter.unconfirmed = true;
            unconfirmedWriter.intent++;
            unconfirmedWriter.recovery = undefined;
            return unconfirmed;
          }
          return session;
        });
        setSessions([...next, ...retained.values()]);
      },
      applySavedHome: (id, agentId, isHome) => { if (current()) applySavedHome(id, agentId, isHome); },
      getSession: id => current() ? getSession(id) : undefined,
      getPersistence: id => current() ? getPersistence(id) : undefined,
      recheckSession: id => current() ? recheckSession(id) : Promise.resolve(rejectedSave()),
      retrySaveSession: id => current() ? retrySaveSession(id) : Promise.resolve(rejectedSave()),
      canRetrySave: id => {
        const writer = writers.current.get(id);
        return current() && !!writer && !writer.recoveryBusy && !!writer.recovery?.exists && writer.retryable === true;
      },
      canAdoptStored: id => {
        const writer = writers.current.get(id);
        return current() && !!writer && !writer.recoveryBusy && !writer.producer && !writer.pending.length &&
          writer.result?.status === 'failed' && !!writer.recovery?.exists;
      },
      adoptStoredSession: id => current() ? adoptStoredSession(id) : Promise.resolve(rejectedSave()),
      splitSession: id => current() ? splitSession(id) : Promise.resolve(),
      prepareResume: id => current() ? prepareResume(id) : Promise.resolve(undefined),
      refreshSessions: () => current() ? refreshSessions() : Promise.resolve([]),
      updateSessionTitle: (id, title) => current() ? updateSessionTitle(id, title) : Promise.resolve(rejectedSave()),
      findSoulCopy: id => current() ? findSoulCopy(id) : Promise.resolve(soulCopy('unknown')),
      deleteSession: (id, soulToo) => current() ? deleteSession(id, soulToo) : Promise.resolve(false),
      syncSession: (session, operation, options) => current() ? syncSession(session, operation, options) : Promise.resolve(rejectedSave()),
      updateSession: (id, change, operation, options) => current() ? updateSession(id, change, operation, options) : Promise.resolve(rejectedSave()),
      beginProducer: id => current() ? beginProducer(id) : null,
      completeProducer: (token, change, result, generation) => current()
        ? completeProducer(token, change, result, generation) : Promise.resolve(rejectedSave()),
    };
  }, [sessions, scopeKey, loadedScopeKey, discoverSession, pullStoredSession, setSessions, applySavedHome, getSession, getWriter, getPersistence, refreshSessions, updateSessionTitle,
    findSoulCopy, deleteSession, syncSession, updateSession, beginProducer, completeProducer, recheckSession, retrySaveSession, adoptStoredSession, splitSession, prepareResume]);

  return (
    <SessionListContext.Provider value={value}>
      {/* 換 scope 重新建立 view/stream 子樹，包含 Chat 的私有 input、history、attachments 與 drafts refs。 */}
      <React.Fragment key={scopeKey}>{children}</React.Fragment>
    </SessionListContext.Provider>
  );
}

export function useSessionList() {
  const context = useContext(SessionListContext);
  if (!context) throw new Error("useSessionList must be used within SessionListProvider");
  return context;
}

"use client";

/**
 * ADR-0080 背景續跑：進行中串流的 per-session 登錄表（SSOT）。
 *
 * 設計：
 * - 每個進行中的對話 session 對應一個 StreamState（自有 AbortController + 累積樹 + status）。
 * - 串流回調（onChunk/onEvent/onDone）以函數式 setState 更新「對應 sid」的 entry，
 *   與「前端正在顯示哪個 session」完全無關 → 切走後背景續跑、切回從登錄表衍生顯示。
 * - 防污染由 per-session 隔離達成：chunk 只寫進自己 sid 的樹，碰不到別的對話
 *   （取代 2026-06-11 review #1 的 abort-based 防污染）。
 *
 * SRP：本 provider 只負責進行中串流的生命週期與累積 + 完成時寫回 sessions。
 * 顯示綁定（active session 衍生）與 artifact 面板由 ChatProvider 處理。
 */
import React, { createContext, useContext, useState, useRef, useCallback, useEffect } from "react";
import { fetchChatStream, fetchTouka, resumeChatStream, ChatMessage,
  captureRequestScope, isRequestScopeCurrent } from "../connections";
import type { RequestScope } from '../connections';
import { useSessionList } from "./SessionListProvider";
import type { SessionProducer } from './SessionListProvider';
import { useDebug } from "./DebugProvider";
import { buildUserTurnTree, continueFromUserNode, appendAssistantNode, restoreAssistantNode, applyChunkToTree, applyThinkingToTree, applyEventToTree, markGenerationFailed, markGenerationStopped, recordInterjection, stampNodeTime, dropBlockedReply, dropBlockedTurn, hasPendingApproval, stopWaiting } from "../stream_tree";
import { lostTrackStep } from "../chat/interruptedTurn";
import { applyInterjectionEvent, unclaimedInterjections } from "../chat/interjectionStore";
import { rememberFailureDetail } from "../chat/failureDetailStore";
import { applyTaskListEvent } from "../chat/taskListStore";
import { TASK_LIST_EVENT } from "../chat/taskListEvent";
import { PRESENCE_TOUCHED_EVENT, parsePresenceTouched } from "../chat/presence";
import { applyPresenceTouch, clearPresence } from "../chat/presenceStore";
import { stampWaitDeadline } from "../chat/providerWait";
import { INTERJECTION_EVENT_TYPES } from "../chat/interjections";
import { getLinearMessages, migrateFlatToTree, MessageNode, TreeHistory } from "../tree_history";
import { getSystemEpoch } from "../time_utils";
import { BackendProtocol, SkillInstallRequest, AskUserRequest, BufferedStreamState, SaveResult, StreamTerminalEvent, StreamStartedEvent, TaskListEvent } from "../types";
import { useAgentBrainNotice } from "@/hooks/useAgentBrainNotice";
import { useHookBlockNotice } from "@/hooks/useHookBlockNotice";
import { useOldHomeNotice } from "@/hooks/useOldHomeNotice";
import { usePromptStoppedNotice } from "@/hooks/usePromptStoppedNotice";
import { logSSOTError, errorMsg, getResponseErrorCode } from "@/lib/error_handler";
import { toast } from "sonner";
import type { ChatAttachment } from "@/lib/chat/attachment";
import { buildApiHistory } from "@/lib/chat/buildApiMessage";
import { GROUP_CHAT_ID } from "@/lib/chat/messageNavigation";
import { renderChecksBefore } from "@/lib/artifacts/renderCheckResults";
import { isSaved, isOldHomeRefused, isTooLarge, unknownSave, parseBufferedStreamState, savedPastTerminal } from '../session_persistence';
import { canonicalSoulId } from '../session_tree';
import { useTranslation } from 'react-i18next';

/** 同時可背景生成的對話數上限（溫和上限，SSOT）。 */
export const MAX_CONCURRENT_STREAMS = 5;

export type StreamStatus = "saving" | "waiting" | "streaming" | "done" | "error";

export interface StreamState {
  sessionId: string;
  controller: AbortController;
  tree: TreeHistory;
  assistantMsgId: string;
  aiText: string;
  /** ADR-0152 思考分頻：delta.reasoning_content 的累積（寫入節點 thinking）。 */
  aiThinking: string;
  status: StreamStatus;
  model: string;
  incognito?: boolean;
  producer?: SessionProducer;
  requestScope: RequestScope | null;
  persistence?: SaveResult;
  started?: StreamStartedEvent;
  settling?: boolean;
  /** 重新產生（沿用原本那則）才有：開始前停在哪一則，被擋下時放回去。 */
  regeneratedFrom?: string | null;
}

export interface StartStreamParams {
  sessionId: string;
  baseTree: TreeHistory;
  userText: string;
  resolvedInput: string; // resolveMentions 後的文字，送 API 用（樹存原文 userText）
  attachment: ChatAttachment | null;
  parentId: string | null;
  model: string;
  protocol: BackendProtocol;
  proxyUrl: string;
  authLevel: string;
  activeSkills: string[];
  onBeforeSend?: (payload: Record<string, unknown>) => Promise<boolean | void>;
  onSkillInstallRequest?: (req: SkillInstallRequest) => void;
  onAskUser?: (req: AskUserRequest) => void;
  /** ADR-0292：UserPromptSubmit hook 擋下這則訊息（這一輪已從對話拿掉）；`tooLarge`：對話太大沒送出（ADR-0264）。 */
  onHookBlocked?: (tooLarge?: boolean) => void;
  incognito?: boolean;
  deepResearch?: boolean;
  mcpDispatcher?: boolean;
  /** 這段對話選的思考強度（ADR-0363 PR 7）。 */
  effort?: string;
  /** 成品框的點擊送出（ADR-0348 修訂 B2）：不附預覽結果，框寫得到的錯誤文字不能借點擊送進模型。 */
  skipArtifactChecks?: boolean;
  /** 不是打字送出的（點成品框）：寫在這一輪的 user 節點上。 */
  origin?: MessageNode['origin'];
  /** 這則剛從輸入框送出（含沒送達、回合結束後自動送出的插話）：伺服器據此記下是你說的（ADR-0357）。 */
  typed?: boolean;
  /** 這則是改了哪一則之後重送的；`text` 是打開編輯框時看到的原文，和現在那則不同就不告訴伺服器。 */
  editedFrom?: { id: string; text: string };
  /** 重新產生：沿用這則 user 訊息，不建新的；`userText`、`attachment` 照那則給。 */
  reuseUserId?: string;
}

/** 這一輪那則是怎麼來的；ChatProvider → useChatStream → startStream 原樣傳下去。 */
export type TurnSource = Pick<StartStreamParams, 'origin' | 'typed' | 'editedFrom' | 'reuseUserId' | 'skipArtifactChecks'>;

interface StreamRegistryContextType {
  startStream: (params: StartStreamParams) => Promise<boolean>;
  stopStream: (sessionId: string) => void;
  getStream: (sessionId: string) => StreamState | undefined;
  /** 查這段有沒有回合在跑，有就接上；回傳有沒有接上。`recheck`：開著的對話跟上別處（live-refresh）。 */
  checkSessionStream: (sessionId: string, options?: { recheck?: boolean }) => Promise<boolean>;
  streamingSessionIds: string[];
  /** 進行中、有核准卡或外掛工具表單在等人回應的對話。 */
  awaitingApprovalSessionIds: string[];
  activeCount: number;
}

const StreamRegistryContext = createContext<StreamRegistryContextType | undefined>(undefined);

/** 停止最多等這麼久：連得上卻不回應的，也算沒有送到。 */
const STOP_TIMEOUT_MS = 15_000;

/**
 * 停止用：讀這個對話的串流登記（進行中，或剛結束的）。`gone`＝確定沒有登記；都沒有＝讀不到。
 * 回 `null`＝不要再動（帳號或連線已切換，或後端回的狀態看不懂）。
 */
async function readStream(s: StreamState, signal: AbortSignal): Promise<{ stream: BufferedStreamState | null; gone: boolean } | null> {
  const scope = s.requestScope!;
  const response = await fetchTouka(scope.proxyOrigin,
    `/v1/ui/sessions/${encodeURIComponent(s.sessionId)}/stream/state`, { requestScope: scope, signal });
  const body: unknown = response.ok ? await response.json() : null;
  if (!isRequestScopeCurrent(scope)) return null;
  // 無痕沒有存檔：沒有登記時，後端查不到對話，回沒有權限
  if (!response.ok) return { stream: null, gone: !!s.incognito && await getResponseErrorCode(response) === 'AUTH_PERMISSION_DENIED' };
  if (!body || typeof body !== 'object' || !('state' in body)) return null;
  const stream = parseBufferedStreamState(body.state, s.sessionId);
  return stream || body.state === null ? { stream, gone: !stream } : null;
}

/**
 * 把停止送到後端。回 `false`＝沒有送到、後端沒有答應，或不知道該停哪一輪：這一輪可能還在做。
 * 看得到這一輪已經結束，也算停好了。`again`＝從提示再按一次：可能隔了很久，看到這一輪真的在跑才送，
 * 不然會停到同一段對話裡別的東西（心跳、別的分頁剛送的）。
 */
async function sendStop(s: StreamState, again: boolean, signal: AbortSignal): Promise<boolean> {
  const scope = s.requestScope!;
  const isThisTurn = (one: StreamStartedEvent | null | undefined) => one?.assistant_node_id === s.assistantMsgId &&
    one.user_parent_id === s.tree.messages[s.assistantMsgId]?.parentId;
  let started: StreamStartedEvent | null | undefined = s.started;
  if (again || !started) {
    let found = await readStream(s, signal);
    if (!found) return false;
    if (found.stream?.status !== 'active' || !isThisTurn(found.stream.started)) {
      if (started) return found.gone || !!found.stream; // 開始過，現在沒在跑
      if (isThisTurn(found.stream?.started)) return true;
      if (again || found.stream?.status === 'active') return false;
      // 還沒有進行中的串流（例如 UserPromptSubmit hook 還在跑；無痕查不到對話、上一則的
      // 結束登記還留著也一樣）：送不指名的停止，後端認這個人還沒開始的請求（ADR-0292）。
      // 回 404 表示兩次呼叫之間串流開始了：再讀一次，是這一輪才指名停止。
      const response = await fetchTouka(scope.proxyOrigin,
        `/v1/ui/sessions/${encodeURIComponent(s.sessionId)}/stop`, { method: 'POST', requestScope: scope, signal });
      if (response.status !== 404) return response.ok;
      found = await readStream(s, signal);
      if (found?.stream?.status !== 'active') return isThisTurn(found?.stream?.started);
    }
    started = found.stream.started;
  }
  if (!started || !isThisTurn(started) || !isRequestScopeCurrent(scope)) return false;
  const response = await fetchTouka(scope.proxyOrigin,
    `/v1/ui/sessions/${encodeURIComponent(s.sessionId)}/stop?stream_id=${encodeURIComponent(started.stream_id)}`,
    { method: 'POST', requestScope: scope, signal });
  // 現在是別的一輪在跑：這一輪早就結束了。別的 404（不是 Touka 回的）不算
  return response.ok || await getResponseErrorCode(response) === 'STREAM_NOT_FOUND';
}

export function StreamRegistryProvider({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation();
  const { sessions, getSession, updateSession, beginProducer, completeProducer, prepareResume, getPersistence } = useSessionList();
  const { registerSimHandlers } = useDebug();
  const notifyBrainNotSet = useAgentBrainNotice();
  const notifyHookBlocked = useHookBlockNotice();
  const notifyOldHome = useOldHomeNotice();
  const notifyPromptStopped = usePromptStoppedNotice();

  const [streams, setStreams] = useState<Record<string, StreamState>>({});
  // ref 鏡像：讓 onDone/stopStream 能讀到最新 controller/tree，而不在 setState updater 內做副作用
  const streamsRef = useRef<Record<string, StreamState>>(streams);

  // 從 ref（唯一真相）同步計算下一狀態、立即寫回 ref，再排程 render。
  // streams 只由 registry 自己變更，故以 ref 為準可保證同步迴圈內連續呼叫讀到最新值。
  const commit = useCallback((updater: (prev: Record<string, StreamState>) => Record<string, StreamState>) => {
    const next = updater(streamsRef.current);
    streamsRef.current = next;
    setStreams(next);
  }, []);

  /** 停下來而且存好了，之後看存檔。沒有 persistence＝還在等後端說停好了沒有：照樣顯示這一則、不收下一則。 */
  const isSettled = useCallback((state: StreamState | undefined) => state?.status === 'error' && !!state.persistence &&
    isSaved(getPersistence(state.sessionId) ?? unknownSave()), [getPersistence]);

  const getStream = useCallback((sessionId: string) => {
    const state = streams[sessionId];
    return isSettled(state) ? undefined : state;
  }, [streams, isSettled]);

  // 存好了（當下存好，或之後重新核對、換上存檔）就不再登記：留著會跟不上別處的下一輪，之後改標題時畫面也會跳回這一則
  useEffect(() => {
    if (Object.values(streams).some(isSettled)) {
      commit(prev => Object.fromEntries(Object.entries(prev).filter(([, state]) => !isSettled(state))));
    }
  }, [streams, sessions, isSettled, commit]);

  // 完成時把最終樹寫回 session（沿用既有 useChatStream onDone 的寫回模式）
  // blockedText：hook 擋下的訊息（ADR-0292）；對話標題是用它開頭建的就一起換掉。
  const persistDone = useCallback(async (s: StreamState, terminal: SaveResult,
    generation: StreamTerminalEvent['generation'], blockedText?: string) => {
    const updatedAt = getSystemEpoch();
    // 助理回覆的完成時間；已有時間（例如重整後接回的節點）就保留。
    const kept = recordInterjection(s.tree, s.assistantMsgId, ...unclaimedInterjections(s.sessionId, s.tree));
    const treeMessages = stampNodeTime(kept, s.assistantMsgId, updatedAt);
    const linear = getLinearMessages(treeMessages);
    const firstUserTitle = linear.find(m => m.role === "user")?.content.slice(0, 20) || "新對話";
    const retitle = (title: string) => title === '新對話' ||
      (blockedText !== undefined && title === blockedText.slice(0, 20));
    if (!s.producer) return unknownSave();
    // 同一個靈魂的舊名字留著原字串，和後端存的一樣；不一樣的話剪裁之後接不上（trim_graft）
    const bound = (id?: string | null) => id && canonicalSoulId(id) === canonicalSoulId(s.model) ? id : s.model;
    return completeProducer(s.producer, current => ({ ...current, messages: treeMessages,
      title: retitle(current.title) ? firstUserTitle : current.title, agent_id: bound(current.agent_id), updatedAt }), terminal, generation);
  }, [completeProducer]);

  // 共用回調（一般串流與 ADR-0081 resume 接回都走同一套，解析語意一致）
  const createStreamCallbacks = useCallback((
    sessionId: string,
    controller: AbortController,
    onSkillInstallRequest?: (req: SkillInstallRequest) => void,
    onAskUser?: (req: AskUserRequest) => void,
    onHookBlocked?: () => void,
    clockOffset?: number, // 接回串流才有：伺服器時鐘減本機時鐘
  ) => {
    const ownsStream = () => streamsRef.current[sessionId]?.controller === controller &&
      isRequestScopeCurrent(streamsRef.current[sessionId]?.requestScope);
    const onChunk = (chunk: string) => {
      if (!ownsStream() || streamsRef.current[sessionId]?.settling) return;
      commit(prev => {
        const s = prev[sessionId];
        if (!s || s.controller !== controller) return prev;
        const aiText = s.aiText + chunk;
        return { ...prev, [sessionId]: { ...s, aiText, status: "streaming", tree: applyChunkToTree(s.tree, s.assistantMsgId, aiText) } };
      });
    };

    // ADR-0152 思考分頻：reasoning 累積寫入節點 thinking（與 onChunk 同構、獨立頻道）。
    const onThinking = (chunk: string) => {
      if (!ownsStream() || streamsRef.current[sessionId]?.settling) return;
      commit(prev => {
        const s = prev[sessionId];
        if (!s || s.controller !== controller) return prev;
        const aiThinking = s.aiThinking + chunk;
        return { ...prev, [sessionId]: { ...s, aiThinking, status: "streaming", tree: applyThinkingToTree(s.tree, s.assistantMsgId, aiThinking) } };
      });
    };

    const onEvent = (event: Record<string, unknown>) => {
      if (!ownsStream() || streamsRef.current[sessionId]?.settling) return;
      if (event.type === 'touka_stream_started') {
        const s = streamsRef.current[sessionId];
        if (event.session_id === sessionId && event.assistant_node_id === s.assistantMsgId &&
            event.user_parent_id === s.tree.messages[s.assistantMsgId]?.parentId &&
            typeof event.stream_id === 'string' && event.stream_id && !s.started) {
          commit(prev => ({ ...prev, [sessionId]: { ...s, started: event as unknown as StreamStartedEvent } }));
        }
        return;
      }
      // ADR-0249：插話——送達的寫進助理節點 interjections[]；未送達的留在佇列，回合結束後送出，
      // 這一頁沒有的才寫進節點。
      if (INTERJECTION_EVENT_TYPES.includes(event.type as string)) {
        const records = applyInterjectionEvent(sessionId, event);
        if (records.length) commit(prev => {
          const s = prev[sessionId];
          if (!s || s.controller !== controller) return prev;
          return { ...prev, [sessionId]: { ...s, tree: recordInterjection(s.tree, s.assistantMsgId, ...records) } };
        });
        return;
      }
      // 安裝申請（skill_install_approval_request）與演化部署（skill_creation_approval_request，
      // ADR-0149）同走 EvolutionModal：前者收 env 輸入、後者呈現 source_code 供審。
      if (event.type === "skill_install_approval_request" || event.type === "skill_creation_approval_request") {
        onSkillInstallRequest?.(event as unknown as SkillInstallRequest);
        return;
      }
      // HAX G10（ADR-0085）：AI 詢問使用者 → 觸發 AskUserModal（不更新樹）
      if (event.type === "ask_user_request") {
        onAskUser?.(event as unknown as AskUserRequest);
        return;
      }
      // ADR-0366：「在場」倒數只進倒數 store（不進對話樹）；舊的（重播）由 store 擋掉
      if (event.type === PRESENCE_TOUCHED_EVENT) {
        const touched = parsePresenceTouched(event);
        const streamId = streamsRef.current[sessionId]?.started?.stream_id;
        if (touched && streamId) applyPresenceTouch(sessionId, streamId, touched);
        return;
      }
      // ADR-0343 PR 4：任務清單事件只進清單 store（不進對話樹、不存進回覆）；不是這段對話的丟掉。
      // 做完時記下這一輪你的訊息（助理節點的 parent），停靠列在你下一則訊息之前才顯示做完的清單。
      if (event.type === TASK_LIST_EVENT) {
        const { session_id, board } = event as unknown as TaskListEvent;
        if (session_id === sessionId && board) {
          const s = streamsRef.current[sessionId];
          applyTaskListEvent(sessionId, board, s?.tree.messages[s.assistantMsgId]?.parentId ?? undefined);
        }
        return;
      }
      rememberFailureDetail(streamsRef.current[sessionId].assistantMsgId, event);
      const stamped = stampWaitDeadline(event, clockOffset);
      commit(prev => {
        const s = prev[sessionId];
        if (!s || s.controller !== controller) return prev;
        return { ...prev, [sessionId]: { ...s, tree: applyEventToTree(s.tree, s.assistantMsgId, stamped) } };
      });
    };

    const onDone = async (terminal?: StreamTerminalEvent) => {
      const last = streamsRef.current[sessionId];
      if (!last || !ownsStream() || last.settling) return;
      const latest = { ...last, tree: stopWaiting(last.tree, last.assistantMsgId) };
      if (terminal && (!latest.started || terminal.stream_id !== latest.started.stream_id ||
          terminal.session_id !== sessionId || terminal.assistant_node_id !== latest.assistantMsgId ||
          terminal.user_parent_id !== latest.started.user_parent_id)) return;
      clearPresence(sessionId);
      // 後端說這一輪失敗（模型回錯、例外）或被停止：標在回覆上，保存狀態另外算（ADR-0231、0318）
      const s = terminal?.generation === 'error'
        ? { ...latest, tree: markGenerationFailed(latest.tree, latest.assistantMsgId) }
        : terminal?.generation === 'cancelled'
          ? { ...latest, tree: markGenerationStopped(latest.tree, latest.assistantMsgId) } : latest;
      commit(prev => ({ ...prev, [sessionId]: { ...s, settling: true, status: 'saving' } }));
      // EOF／DONE 沒有保存證據；無痕只代表記憶體內容，不需要持久化核對。
      const result = await persistDone(s, terminal?.persistence ?? (s.incognito ?
        { status: 'skipped', reason: 'incognito' } : unknownSave()), terminal?.generation ?? 'error');
      if (!ownsStream()) return;
      commit(prev => {
        if (!isSaved(result)) return { ...prev, [sessionId]: { ...s, settling: true, status: 'error', persistence: result } };
        const next = { ...prev };
        delete next[sessionId];
        return next;
      });
    };

    // stopArrived：自己按停止時，後端有沒有說停好了
    const onError = async (err: unknown, stopArrived?: Promise<boolean>) => {
      const last = streamsRef.current[sessionId];
      if (!last || !ownsStream() || last.settling) return;
      const current = { ...last, tree: stopWaiting(last.tree, last.assistantMsgId) };
      clearPresence(sessionId);
      const aborted = (err as { name?: string })?.name === "AbortError";
      // 別處停止了這個對話、這一則還沒開始串流（PROMPT_STOPPED，ADR-0292）：和自己按停止一樣
      // 當成中止，只顯示一次停止的提示。
      const cancelled = aborted || notifyPromptStopped(err);
      // 使用者主動中止（AbortError）不提示；其餘為串流/連線錯誤，明確提示（P5b 失效可見化）。
      // 沒設主要模型（model-p0 U7）與 hook 擋下（ADR-0292）由專屬通知處理，其餘照舊顯示連線錯誤。
      const brainNotice = !cancelled && notifyBrainNotSet(err);
      // 舊家（ADR-0306）也在送模型之前就被擋：和 hook 擋下走同一條路
      const hookBlocked = !cancelled && !brainNotice && (notifyHookBlocked(err) || notifyOldHome(err));
      // hook 擋下的這一輪從樹裡拿掉再存回去：之後心跳、摘要等讀存檔的地方都看不到它（ADR-0292）
      const blockedText = hookBlocked ? current.tree.messages[current.tree.messages[current.assistantMsgId]?.parentId ?? '']?.content : undefined;
      // 被停止的標在回覆上（ADR-0318）；網路錯誤不標：不知道後端有沒有跑完。自己按的先不動步驟，停好了再說
      const s = hookBlocked ? { ...current, tree: current.regeneratedFrom !== undefined
        ? dropBlockedReply(current.tree, current.assistantMsgId, current.regeneratedFrom)
        : dropBlockedTurn(current.tree, current.assistantMsgId) }
        : cancelled ? { ...current, tree: markGenerationStopped(current.tree, current.assistantMsgId, stopArrived ? null : undefined) } : current;
      if (hookBlocked) onHookBlocked?.();
      commit(prev => ({ ...prev, [sessionId]: { ...s, settling: true, status: 'error' } }));
      if (!cancelled) {
        logSSOTError(new Error('Stream delivery failed'), `StreamRegistry:onError:${sessionId}`);
        if (!brainNotice && !hookBlocked) toast.error(errorMsg("NETWORK_CONNECTION_ERROR"));
      }
      // hook 或舊家擋下時後端什麼都沒存（請求在送模型前就被拒）：和沒有文字的完成一樣，由這裡把
      // 拿掉這一輪的樹照 revision 存回去；其他錯誤照舊不存，等人核對後再明示重試。
      // 停好了也一樣：由這裡存富版，後端一分鐘後才補（ADR-0364）；沒停成的照舊等人核對（它可能還在做、之後自己存）
      const stopped = cancelled && !!(await stopArrived);
      const ended = stopped ? { ...s, tree: markGenerationStopped(s.tree, s.assistantMsgId) } : s;
      const result = hookBlocked || (stopped && !s.incognito)
        ? await persistDone(ended, { status: 'skipped', reason: 'no_text' }, 'completed', hookBlocked ? blockedText ?? '' : undefined)
        : await persistDone(ended, unknownSave(), cancelled ? 'cancelled' : 'error');
      if (ownsStream()) commit(prev => {
        if (s.incognito && isSaved(result)) { const next = { ...prev }; delete next[sessionId]; return next; }
        return { ...prev, [sessionId]: { ...ended, settling: true, status: 'error', persistence: result } };
      });
    };

    return { onChunk, onThinking, onEvent, onDone, onError };
  }, [commit, persistDone, notifyBrainNotSet, notifyHookBlocked, notifyOldHome, notifyPromptStopped]);

  const startStream = useCallback(async (params: StartStreamParams): Promise<boolean> => {
    const { sessionId, baseTree, userText, resolvedInput, attachment, parentId,
      model, protocol, proxyUrl, authLevel, activeSkills,
      onBeforeSend, onSkillInstallRequest, onAskUser, onHookBlocked, incognito, deepResearch, mcpDispatcher, effort,
      skipArtifactChecks, origin, typed, editedFrom, reuseUserId } = params;

    const existing = streamsRef.current;
    // 同 session 已在進行中 → 不重入；達並發上限且為新 session → 拒絕
    const last = existing[sessionId];
    if (last && !isSettled(last)) {
      // 還在等後端說停好了沒有：畫面上沒有別的提示，要說為什麼沒送出去
      if (last.status === 'error' && !last.persistence) toast.warning(t('hooks.use_chat_stream.still_stopping'));
      return false;
    }
    if (Object.values(existing).filter(stream => ['saving', 'waiting', 'streaming'].includes(stream.status)).length >= MAX_CONCURRENT_STREAMS) {
      toast.warning(t('hooks.use_chat_stream.background_limit_reached'));
      return false;
    }
    const requestScope = captureRequestScope();

    // ADR-0081：user 回合先行持久化——重整後 resume 的重建基底，
    // 也讓 user 訊息不再因重整消失；後端完成持久化以 currentId=user 為掛點。
    const userMsgId = reuseUserId ?? crypto.randomUUID();
    const assistantMsgId = crypto.randomUUID();
    // 送出時間只取一次：保存重試時重算的樹必須相同。
    const sentAt = getSystemEpoch();
    const initial = getSession(sessionId);
    const initialTree = initial ? migrateFlatToTree(initial.messages) : baseTree;
    const withUserTurn = (base: TreeHistory) => reuseUserId ? continueFromUserNode(base, reuseUserId, userText)
      : buildUserTurnTree(base, { userText, attachment, parentId, userMsgId, timestamp: sentAt, origin }).tree;
    let userTree: TreeHistory;
    try { userTree = withUserTurn(initialTree); }
    catch { toast.error(errorMsg('SESSION_SAVE_FAILED')); return false; }
    let tree = appendAssistantNode(userTree, assistantMsgId).tree;
    const controller = new AbortController();

    commit(prev => ({
      ...prev,
      [sessionId]: { sessionId, controller, tree, assistantMsgId, aiText: "", aiThinking: "", status: "saving", model, incognito, requestScope,
        ...(reuseUserId && { regeneratedFrom: initialTree.currentId }) },
    }));
    const updatedAt = sentAt;
    const ownsStream = () => streamsRef.current[sessionId]?.controller === controller;
    const fail = (result: SaveResult) => {
      if (ownsStream()) commit(prev => ({ ...prev, [sessionId]: { ...prev[sessionId], status: 'error', persistence: result } }));
      return false;
    };
    let saved: SaveResult;
    try {
      saved = await updateSession(sessionId, current => ({ ...current, messages:
        withUserTurn(migrateFlatToTree(current.messages)), updatedAt }), {}, { backOut: true });
    } catch { return fail(unknownSave()); }
    if (!ownsStream()) return false;
    if (isOldHomeRefused(saved) || isTooLarge(saved)) { // 舊家（ADR-0307）、太大：提示由保存那邊出，文字放回輸入框，這一輪不留下來
      onHookBlocked?.(isTooLarge(saved));
      commit(prev => { const next = { ...prev }; delete next[sessionId]; return next; });
      return false;
    }
    if (!isSaved(saved) || controller.signal.aborted || (!incognito && !isRequestScopeCurrent(requestScope))) {
      return fail(saved);
    }
    let producer: SessionProducer | null;
    try { producer = beginProducer(sessionId); } catch { return fail(unknownSave()); }
    if (!producer) return fail(unknownSave());
    const latest = getSession(sessionId);
    if (!latest) return fail(unknownSave());
    tree = appendAssistantNode(migrateFlatToTree(latest.messages), assistantMsgId).tree;
    commit(prev => ({ ...prev, [sessionId]: { ...prev[sessionId], status: 'waiting', producer, tree } }));

    // 組 API 訊息序列（線性路徑去掉待填的 assistant；user 節點以 resolvedInput 送出）。
    // 訊息組裝、插話標註（ADR-0249）與工具紀錄（ADR-0319，群聊不加）集中於 buildApiHistory（SSOT、純函式）。
    // 會存檔的對話只送這一則，歷史由伺服器從剛存好的那份組（ADR-0386）；無痕沒有存檔，照舊送整段。
    const isGroup = model.toLowerCase() === GROUP_CHAT_ID.toLowerCase();
    const messagesForStream = (stored: boolean): ChatMessage[] => stored ? [{ role: 'user', content: resolvedInput }]
      : buildApiHistory(getLinearMessages(tree).slice(0, -1), userMsgId, resolvedInput, { toolRecords: !isGroup });
    // 上一則回覆的成品預覽結果（ADR-0339）；點擊送出不附（ADR-0348 修訂 B2）
    const artifactChecks = skipArtifactChecks ? undefined
      : renderChecksBefore(tree, userMsgId, { group: isGroup, incognito: !!incognito });

    const { onChunk, onThinking, onEvent, onDone, onError } = createStreamCallbacks(sessionId, controller, onSkillInstallRequest, onAskUser,
      onHookBlocked);

    // debug 模擬模式：sim handlers 餵資料給本串流的回調（需在 fetchChatStream 之前註冊）
    registerSimHandlers({ onChunk, onEvent, onDone });

    const send = (stored: boolean): Promise<void> => fetchChatStream(
      messagesForStream(stored),
      { provider: "proxy", baseUrl: proxyUrl, model, protocol, project_id: latest.project_id ?? undefined, session_id: sessionId,
        auth_level: authLevel, active_skills: activeSkills, incognito, deepResearch, mcpDispatcher, requestScope, artifactChecks,
        effort: isGroup ? undefined : effort, // 群聊沒有選單：換過去之前選的不能套到每一位成員
        ui_persistence: incognito ? { mode: 'incognito', user_parent_id: userMsgId, assistant_node_id: assistantMsgId } :
          { mode: 'persistent', revision: saved.status === 'saved' ? saved.revision : '',
            user_parent_id: userMsgId, assistant_node_id: assistantMsgId, ...(stored && { stored_history: true }),
            typed: typed === true, ...(editedFrom && initialTree.messages[editedFrom.id]?.content === editedFrom.text
              && { edited_from: editedFrom.id }) } },
      onChunk, onDone,
      // 伺服器是還不認得 stored_history 的舊版（退版後沒重新整理的分頁）：422、什麼都還沒做，整段再送一次
      err => (stored && (err as { status?: unknown } | null)?.status === 422 ? void send(false) : onError(err)),
      onEvent, controller.signal, onBeforeSend, onThinking,
    );
    void send(!incognito);

    return true;
  }, [commit, createStreamCallbacks, registerSimHandlers, updateSession, beginProducer, getSession, isSettled, t]);

  // ── ADR-0081：重整後接回進行中的串流 ──────────────────────────────
  const resumeStream = useCallback(async (sessionId: string, value: unknown) => {
    if (streamsRef.current[sessionId]) return; // 已有 entry（本分頁已在跑）不重複接
    const atCapacity = () => Object.values(streamsRef.current).filter(stream =>
      ['saving', 'waiting', 'streaming'].includes(stream.status)).length >= MAX_CONCURRENT_STREAMS;
    if (atCapacity()) return;
    const state = parseBufferedStreamState(value, sessionId);
    if (!state?.started) return;
    const clockOffset = typeof state.server_now_ms === 'number' ? state.server_now_ms - getSystemEpoch() : undefined;
    const requestScope = captureRequestScope();
    if (!isRequestScopeCurrent(requestScope)) return;
    const sess = await prepareResume(sessionId);
    if (!sess) return;
    if (!isRequestScopeCurrent(requestScope) || streamsRef.current[sessionId] || atCapacity()) return;
    if (state.terminal && savedPastTerminal(state.terminal, sess)) return;
    const assistantMsgId = state.started.assistant_node_id;
    let tree: TreeHistory;
    try { tree = restoreAssistantNode(migrateFlatToTree(sess.messages), state.started.user_parent_id, assistantMsgId); }
    catch { return; }
    // 從頭重播只重建本回合的串流欄位；保留既有節點其餘擴充、附件及其他分支。
    tree = { ...tree, messages: { ...tree.messages, [assistantMsgId]: {
      ...tree.messages[assistantMsgId], content: '', thinking: '', steps: [], progress: {}, interjections: [], interruptions: [], notices: [],
      generationStopped: undefined, // 停止沒送到、之後接回來：真的停了結尾會再標
    } } };
    const producer = beginProducer(sessionId);
    if (!producer) return;
    const controller = new AbortController();

    commit(prev => ({
      ...prev,
      [sessionId]: { sessionId, controller, tree, assistantMsgId, aiText: "", aiThinking: "", status: "streaming", model: sess.agent_id || "",
        requestScope, producer, started: state.started ?? undefined, incognito: sess.incognito },
    }));

    const { onChunk, onThinking, onEvent, onDone, onError } = createStreamCallbacks(sessionId, controller, undefined, undefined, undefined, clockOffset);
    // ADR-0366：先用狀態帶的倒數設起點，重播的舊事件（touch 較小）不會再把它設回去
    if (typeof state.lapse_in_seconds === 'number' && typeof state.presence_touch === 'number') {
      applyPresenceTouch(sessionId, state.stream_id, { lapseInSeconds: state.lapse_in_seconds, touch: state.presence_touch });
    }
    // 從頭重播（前端記憶體已因重整丟失，需完整重建），之後跟流至終態
    void resumeChatStream(
      requestScope!.proxyOrigin, sessionId, -1,
      onChunk, onDone, onError, onEvent, controller.signal, onThinking,
      { started: state.started, requestScope },
    );
  }, [prepareResume, beginProducer, commit, createStreamCallbacks]);

  const checkedSessions = useRef(new Set<string>());
  const checkSessionStream = useCallback(async (sessionId: string, options: { recheck?: boolean } = {}): Promise<boolean> => {
    const session = getSession(sessionId);
    if (!session || streamsRef.current[sessionId] || session.incognito ||
        (!options.recheck && checkedSessions.current.has(sessionId))) return false;
    const scope = captureRequestScope();
    if (!isRequestScopeCurrent(scope)) return false;
    checkedSessions.current.add(sessionId);
    try {
      const response = await fetchTouka(scope!.proxyOrigin, `/v1/ui/sessions/${encodeURIComponent(sessionId)}/stream/state`, { requestScope: scope });
      const body: unknown = response.ok ? await response.json() : null;
      if (!isRequestScopeCurrent(scope) || !body || typeof body !== 'object' || !('state' in body)) return false;
      // 跟上別處只接還在跑的；已結束、還在緩衝裡的由讀存檔處理（不重播，也不進會擋送出的 prepareResume）
      if (options.recheck && parseBufferedStreamState(body.state, sessionId)?.status !== 'active') return false;
      await resumeStream(sessionId, body.state);
      return !!streamsRef.current[sessionId];
    } catch { return false; /* 狀態不可用不能當作已保存，也不自動重送模型。 */ }
  }, [getSession, resumeStream]);

  const resumedRef = useRef(false);
  useEffect(() => {
    // sessions 載入後執行一次：查詢進行中串流並逐條接回（含背景多條，側欄 spinner 隨之恢復）
    if (resumedRef.current || sessions.length === 0) return;
    resumedRef.current = true;
    void (async () => {
      try {
        const scope = captureRequestScope();
        if (!isRequestScopeCurrent(scope)) return;
        const res = await fetchTouka(scope!.proxyOrigin, "/v1/ui/streams/active", { requestScope: scope });
        if (!res.ok) return;
        const data = await res.json();
        if (!isRequestScopeCurrent(scope)) return;
        for (const st of (data.streams ?? [])) {
          void resumeStream(st.session_id as string, st);
        }
      } catch (e) {
        logSSOTError(e, "StreamRegistry:resumeActiveStreams");
      }
    })();
  }, [sessions, resumeStream]);

  /** 送出停止；沒送到就說到人關掉為止，旁邊可以再停一次（不用重新整理：無痕一整理就沒了）。 */
  const deliverStop = useCallback((s: StreamState): Promise<boolean> => {
    let sending = false;
    const send = async (again: boolean): Promise<boolean> => {
      if (sending) return false;
      sending = true;
      // 自己數時間：途中要續登入的話，那一段不看 signal
      const signal = AbortSignal.timeout(STOP_TIMEOUT_MS);
      const late = new Promise<boolean>(resolve => { signal.addEventListener('abort', () => resolve(false)); });
      // 後端停的是整段對話：這裡剛送出、還沒開始的下一則會一起被停掉，等它開始再說
      const next = streamsRef.current[s.sessionId];
      const waiting = next && next.controller !== s.controller && !next.started;
      const stopped = !waiting && await Promise.race([sendStop(s, again, signal), late]).catch(() => false);
      sending = false;
      // 換了帳號或重新登入：自動送的那次不說；人按的要說，但這裡停不到它了
      const reachable = isRequestScopeCurrent(s.requestScope);
      if (!reachable && !again) return stopped;
      if (!stopped) {
        toast.error(t('hooks.use_chat_stream.stop_not_sent'), { duration: Infinity, closeButton: true,
          action: reachable && { label: t('hooks.use_chat_stream.stop_again'), onClick: () => { void send(true); } } });
      } else if (again) {
        toast.success(t('hooks.use_chat_stream.stop_sent'));
        // 第一次沒送到時步驟先不標；現在真的停了，畫面和還沒存的草稿都補標（無痕沒有登記，只有草稿）。
        // 登記不在（已經存好、換上存檔）或換了一條（接回去、下一則）：不知道的比那邊多，不動
        const held = streamsRef.current[s.sessionId];
        if (held ? held.controller !== s.controller || isSettled(held) : !s.incognito) return stopped;
        const mark = (tree: TreeHistory) => markGenerationStopped(tree, s.assistantMsgId, lostTrackStep);
        if (held) commit(prev => ({ ...prev, [s.sessionId]: { ...held, tree: mark(held.tree) } }));
        void updateSession(s.sessionId, current => ({ ...current, messages: mark(migrateFlatToTree(current.messages)) }));
      }
      return stopped;
    };
    return send(false);
  }, [t, commit, isSettled, updateSession]);

  const stopStream = useCallback((sessionId: string) => {
    const s = streamsRef.current[sessionId];
    if (!s || s.settling || !isRequestScopeCurrent(s.requestScope)) return;
    if (!s.producer) {
      s.controller.abort();
      commit(prev => { const next = { ...prev }; delete next[sessionId]; return next; });
      return;
    }
    const stopArrived = deliverStop(s);
    const callbacks = createStreamCallbacks(sessionId, s.controller);
    // 先退休回調接收權，再 abort；讀取層的晚到 AbortError 不得完成第二次。
    void callbacks.onError({ name: 'AbortError' }, stopArrived);
    s.controller.abort();
  }, [commit, createStreamCallbacks, deliverStop]);

  useEffect(() => () => {
    for (const stream of Object.values(streamsRef.current)) stream.controller.abort();
    streamsRef.current = {};
  }, []);

  const activeStreams = Object.values(streams).filter(stream =>
    ['saving', 'waiting', 'streaming'].includes(stream.status));
  const streamingSessionIds = activeStreams.map(stream => stream.sessionId);
  const awaitingApprovalSessionIds = activeStreams.filter(stream =>
    hasPendingApproval(stream.tree, stream.assistantMsgId)).map(stream => stream.sessionId);

  const value = React.useMemo(() => ({
    startStream, stopStream, getStream, checkSessionStream, streamingSessionIds, awaitingApprovalSessionIds, activeCount: streamingSessionIds.length,
  }), [startStream, stopStream, getStream, checkSessionStream, streamingSessionIds, awaitingApprovalSessionIds]);

  return (
    <StreamRegistryContext.Provider value={value}>
      {children}
    </StreamRegistryContext.Provider>
  );
}

export function useStreamRegistry() {
  const ctx = useContext(StreamRegistryContext);
  if (!ctx) throw new Error("useStreamRegistry must be used within StreamRegistryProvider");
  return ctx;
}

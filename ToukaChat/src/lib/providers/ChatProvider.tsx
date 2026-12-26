"use client";

import React, { createContext, useContext, useState, useCallback, useRef, useEffect } from "react";
import { TreeHistory, MessageNode, lastVisibleId, migrateFlatToTree } from "../tree_history";
import { editNodeContent } from "../stream_tree";
import { getActiveProxyUrl, fetchTouka, captureRequestScope, isRequestScopeCurrent } from "../connections";
import { useArtifacts } from "@/hooks/useArtifacts";
import { useModels, ModelInfo } from "./ModelProvider";
import { pickDefaultModel } from "../default_model";
import { useSessionList } from "./SessionListProvider";
import { canonicalSoulId, fixedSoulOf } from "../session_tree";
import { Session, SkillInstallRequest, AskUserRequest, SaveResult } from "../types";
import { getSystemEpoch } from "../time_utils";
import { useArtifactExtractor } from "@/hooks/useArtifactExtractor";
import { useChatSignalSync } from "@/hooks/useChatSignal";
import { useChatStream } from "@/hooks/useChatStream";
import { resetTouchStreak, useChatTouchPortSync } from "@/hooks/useChatTouchPort";
import { useAvatarSync } from "@/hooks/useAvatarSync";
import { useContinueTurn } from "@/hooks/useContinueTurn";
import { CONTINUE_ORIGIN, canContinue, danglingContinue, isContinuePrompt } from "@/lib/chat/interruptedTurn";
import type { ErrorCode } from "@/lib/error_codes";
import { usePendingRequestQueue } from "@/hooks/usePendingRequestQueue";
import { useStreamRegistry, type TurnSource } from "./StreamRegistryProvider";
import { logSSOTError, errorMsg, getResponseErrorCode } from "@/lib/error_handler";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";

import type { ChatAttachment as Attachment } from "@/lib/chat/attachment";

interface ChatContextType {
  activeSessionId: string;
  setActiveSessionId: (id: string) => void;
  history: TreeHistory;
  setHistory: React.Dispatch<React.SetStateAction<TreeHistory>>;
  isSending: boolean;
  isUploading: boolean;
  isWaiting: boolean;
  inputValue: string;
  setInputValue: (val: string) => void;
  attachment: Attachment | null;
  setAttachment: (val: Attachment | null) => void;
  /** 送出輸入框的文字，或沒送達的插話（`customText`）；兩種都是人打的字。 */
  handleSend: (customText?: string, parentIdOverride?: string | null) => Promise<void>;
  handleStopGeneration: () => void;
  handleNewSession: (projectId?: string, incognito?: boolean) => void;
  handleSwitchSession: (id: string) => void;
  handleSetHome: (id: string) => Promise<void>;
  handleUnsetHome: (id: string) => Promise<void>;
  handleDeleteMessage: (id: string) => void;
  handleSwitchMessage: (id: string) => void;
  handleRegenerate: (id: string) => void;
  /** 按「繼續」被打斷的那一輪（ADR-0367）；`id` 是被打斷那則或沒送成的提示那則。無痕對話沒有存檔，不提供。 */
  handleContinue?: (id: string) => Promise<void>;
  /** `openedWith`：打開編輯框時看到的原文。 */
  handleEditMessage: (id: string, newContent: string, openedWith: string) => void;
  handleUpdateSessionMessages: (id: string, newMessages: MessageNode[], expectedBase?: Session) => Promise<SaveResult>;
  handleSetProject: (sessionId: string, projectId: string | null) => Promise<SaveResult>;
  authLevel: string;
  /** 無痕對話無法追溯，後端一律以 Manual 執行（ADR-0246 U2c-9）。 */
  isIncognito: boolean;
  handleSetAuthLevel: (level: string) => void;
  pendingInstall: SkillInstallRequest | null;
  /** 關掉這筆（依編號），跳下一筆。 */
  dismissPendingInstall: (id: string) => void;
  /** HAX G10（ADR-0085）：ask_user 工具的待答提問（觸發 AskUserModal）。 */
  pendingAsk: AskUserRequest | null;
  /** 答完或關掉這筆（依編號），跳下一筆。 */
  dismissPendingAsk: (id: string) => void;
  /** 有提問或技能安裝等人回答的對話（一段可能出現多次）。 */
  pendingRequestSessionIds: string[];
  /** ADR-0080：進行中（含背景）串流的 session id 清單。 */
  streamingSessionIds: string[];
}

const ChatContext = createContext<ChatContextType | undefined>(undefined);

/** 還沒有任何訊息的對話（第一句前換模型要算數，R-2c ②）。 */
const isEmptySession = (sess?: Session) => Object.keys(migrateFlatToTree(sess?.messages).messages).length === 0;

export function ChatProvider({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation();
  const { availableModels, selectedModel, setSelectedModel } = useModels();
  const { sessions, setSessions, applySavedHome, syncSession, updateSession, refreshSessions, prepareResume } = useSessionList();
  const requestContinue = useContinueTurn();

  const { getStream, streamingSessionIds, checkSessionStream } = useStreamRegistry();

  const [activeSessionId, setActiveSessionId] = useState<string>("");

  useEffect(() => {
    if (typeof window !== 'undefined') {
      const params = new URLSearchParams(window.location.search);
      const session = params.get('session');
      // eslint-disable-next-line react-hooks/set-state-in-effect -- mount-once URL 初始化
      if (session) setActiveSessionId(session);
    }
  }, []);
  // staticHistory：無進行中串流時的顯示樹，亦為 edit/delete/branch 結構操作的來源（SSOT）。
  // 進行中串流的顯示樹由 StreamRegistry 衍生（見下方 history）。
  const [staticHistory, setStaticHistory] = useState<TreeHistory>({ messages: {}, currentId: null });
  const setHistory = setStaticHistory; // 結構操作沿用既有 setHistory 介面，實際作用於 staticHistory
  const [authLevel, setAuthLevel] = useState<string>("Manual");

  // ── 顯示衍生（ADR-0080）：active session 若有進行中串流 → 顯示登錄表即時樹；否則靜態樹 ──
  const activeStream = getStream(activeSessionId);
  const storedSession = sessions.find(session => session.id === activeSessionId);
  const storedSessionId = storedSession?.id;
  const isIncognito = !!storedSession?.incognito;
  const history = activeStream ? activeStream.tree : storedSession ? migrateFlatToTree(storedSession.messages) : staticHistory;
  const isSending = !!activeStream && ['saving', 'waiting', 'streaming'].includes(activeStream.status);
  const isWaiting = !!activeStream && activeStream.status === 'waiting';
  useEffect(() => {
    if (activeSessionId && storedSessionId) void checkSessionStream(activeSessionId);
  }, [activeSessionId, storedSessionId, checkSessionStream]);

  const [syncedId, setSyncedId] = useState("");
  
  // 當 session ID 確定且 session 清單載入後，進行狀態同步
  // 使用 React 18+ 推薦的 "Adjusting state during render" 模式來避免 useEffect 的連鎖渲染
  if (activeSessionId && activeSessionId !== syncedId && sessions.length > 0) {
    const sess = sessions.find(s => s.id === activeSessionId);
    if (sess) {
      setSyncedId(activeSessionId);
      setHistory(migrateFlatToTree(sess.messages));
      setAuthLevel(sess.auth_level || "Manual");
    }
  }

  // 僅保留外部 Provider 的連動 (如 ModelProvider)，因為在渲染階段修改外部狀態是不安全的
  // 還沒有訊息的對話不拉回：第一句前換模型要算數（R-2c ②）；家和內部頻道不能換綁，空的也拉回
  const fixedSoul = fixedSoulOf(storedSession);
  const boundAgent = storedSession?.agent_id && (fixedSoul || !isEmptySession(storedSession)) ? canonicalSoulId(storedSession.agent_id) : null;
  useEffect(() => { // 只看這段綁的對象：清單為了別的事更新時，選好還沒送的模型要留著
    if (boundAgent) setSelectedModel(boundAgent);
  }, [activeSessionId, boundAgent, fixedSoul, setSelectedModel]);
  const [inputValue, _setInputValue] = useState("");
  const inputValueRef = useRef("");
  const selectedModelRef = useRef(selectedModel);
  useEffect(() => {
    selectedModelRef.current = selectedModel;
  }, [selectedModel]);
  const draftsRef = useRef<Map<string, { text: string; modelId: string }>>(new Map());
  const setInputValue = useCallback((val: string) => {
    _setInputValue(val);
    inputValueRef.current = val;
  }, []);

  const [attachment, setAttachment] = useState<Attachment | null>(null);
  const { current: pendingInstall, sessionIds: installSessionIds, enqueue: enqueueInstall,
    dismiss: dismissPendingInstall, dropSession: dropInstallsOf } = usePendingRequestQueue<SkillInstallRequest>();
  const { current: pendingAsk, sessionIds: askSessionIds, enqueue: enqueueAsk,
    dismiss: dismissPendingAsk, dropSession: dropAsksOf } = usePendingRequestQueue<AskUserRequest>();
  const pendingRequestSessionIds = React.useMemo(() => [...askSessionIds, ...installSessionIds], [askSessionIds, installSessionIds]);

  // 串流結束，那段對話等著的問題也作廢（後端不會再收答案），不能排到之後才跳出來
  const previousStreamingIds = useRef(streamingSessionIds);
  useEffect(() => {
    for (const id of previousStreamingIds.current) {
      if (!streamingSessionIds.includes(id)) {
        dropAsksOf(id);
        dropInstallsOf(id);
      }
    }
    previousStreamingIds.current = streamingSessionIds;
  }, [streamingSessionIds, dropAsksOf, dropInstallsOf]);

  const { processStreamChunk, finalizeStream } = useArtifactExtractor(activeSessionId, isSending, history);
  useChatSignalSync(isSending, history, activeSessionId || null); // ADR-0348：成品框收得到這段對話的狀態與表情

  // HAX G17 加固（批2 ⑤a）：無痕 session「誕生即登記」。無痕 session 僅存前端記憶體
  // （syncSession 依 ADR-0086 永不落盤），refreshSessions 整批覆蓋會把它洗出 sessions；
  // 發送時的旗標若只回查清單，wipe 競態下會以一般模式送出（後端零殘留閘門失守）。
  // 此 ref 保存本分頁建立過的無痕 id（壽命與分頁一致、id 為 epoch-ms 不重用），供
  // useChatStream 兜底查詢。
  const incognitoIdsRef = useRef<Set<string>>(new Set());
  const isIncognitoSession = useCallback((id: string) => incognitoIdsRef.current.has(id), []);

  const { handleSendStream, handleStopGeneration, isUploading } = useChatStream({
    staticHistory, activeSessionId, setActiveSessionId, enqueueInstall, enqueueAsk,
    isIncognitoSession,
  });
  // 換了模型：先重綁 agent_id 再送，讓後端照新的 agent 重驗模式，畫面顯示存下的模式（R-2c ②）。已有訊息的也要：
  // 後端認不出模型名稱時照對話綁的靈魂認人，等這一輪結束才改綁的話，這一則仍由原本的靈魂回
  const activeIdRef = useRef(activeSessionId);
  useEffect(() => { activeIdRef.current = activeSessionId; }, [activeSessionId]);
  const rebindingRef = useRef(new Set<string>());
  const sendBound = useCallback(async (...turn: Parameters<typeof handleSendStream>) => {
    const id = activeSessionId;
    if (rebindingRef.current.has(id)) { // 上一次送出還在重綁：這次不送，字留在輸入框
      toast.info(t('chat.provider.still_switching'));
      return;
    }
    const sess = sessions.find(s => s.id === id);
    if (sess?.agent_id && selectedModel && !isIncognito && canonicalSoulId(sess.agent_id) !== canonicalSoulId(selectedModel)) {
      rebindingRef.current.add(id);
      try {
        const updatedAt = getSystemEpoch();
        const saved = await updateSession(id, current => ({ ...current, agent_id: selectedModel, updatedAt }));
        if (saved.status !== 'saved') return;
        const level = (await refreshSessions()).find(s => s.id === id)?.auth_level || 'Manual';
        if (activeIdRef.current === id) setAuthLevel(level);
        const { deepResearch, mcpDispatcher } = sess; // 這兩個只在記憶體裡，重讀清單會洗掉；這一則還要用
        if (deepResearch || mcpDispatcher) setSessions(prev => prev.map(s => s.id === id ? { ...s, deepResearch, mcpDispatcher } : s));
      } finally {
        rebindingRef.current.delete(id);
      }
    }
    return handleSendStream(...turn);
  }, [sessions, activeSessionId, selectedModel, isIncognito, updateSession, refreshSessions, setSessions, setAuthLevel, handleSendStream, t]);
  // ADR-0348 修訂 B2：成品框點擊的送出口；打字送出經 trackSend（送出進行中旗標）
  const trackSend = useChatTouchPortSync({ sessionId: activeSessionId, session: storedSession, selectedModel, authLevel,
    incognito: isIncognito, isSending, sendStream: handleSendStream });
  // ADR-0351 PR 4：家對話的形象（掛在專案上）
  useAvatarSync({ session: storedSession, incognito: isIncognito });

  // ── ADR-0080 artifact 協調：active session 串流即時更新 + 完成回填 staticHistory ──
  // 即時 artifact 只對 active session 生效（背景串流不打擾面板），且只在還在送的時候餵
  // （結束或出錯後 entry 可能還留著，那時清單已照歷史重新擷取，不能再用串流中記的 id）；
  // 串流完成（active 的 entry 消失）時 finalize（指定這則回覆的成品）並把已寫回
  // sessions 的完成樹回填 staticHistory，使顯示無縫接續。
  const prevStreamRef = useRef<{ had: boolean; aiText: string; nodeId?: string }>({ had: false, aiText: '' });
  useEffect(() => {
    if (activeStream) {
      if (isSending && activeStream.aiText) processStreamChunk(activeStream.aiText);
      prevStreamRef.current = { had: true, aiText: activeStream.aiText, nodeId: activeStream.assistantMsgId };
    } else if (prevStreamRef.current.had && activeSessionId) {
      finalizeStream(prevStreamRef.current.aiText, prevStreamRef.current.nodeId);
      const sess = sessions.find(s => s.id === activeSessionId);
      // eslint-disable-next-line react-hooks/set-state-in-effect -- 同步串流完成結果回 staticHistory
      if (sess) setStaticHistory(migrateFlatToTree(sess.messages));
      prevStreamRef.current = { had: false, aiText: '' };
    }
  }, [activeStream, activeSessionId, isSending, sessions, processStreamChunk, finalizeStream]);

  const sendTurn = useCallback(async (source: TurnSource, customText?: string, parentIdOverride?: string | null) => {
    const textToSend = customText ?? inputValueRef.current;
    if ((!textToSend.trim() && !attachment) || isSending) return;
    
    useArtifacts.getState().setManuallyClosed(false);

    return sendBound(textToSend, isUploading ? null : attachment, parentIdOverride, () => { // 存檔期間送出的都不帶附件：夾著的可能正是別段對話在存的那個
        resetTouchStreak(); // 你自己送出了一則：連續點擊次數歸零（ADR-0348 修訂 B2）
        if (!customText) { // 讀檔要一點時間：那時又打的字不清掉；切走了就清那段對話留著的草稿
          if (inputValueRef.current === textToSend) setInputValue("");
          const draft = draftsRef.current.get(activeSessionId);
          if (draft?.text === textToSend) draft.text = "";
        }
        setAttachment(current => (current === attachment && !isUploading ? null : current));
    }, !source.typed ? undefined : sessionId => {
        // 沒送出（hook 擋下，ADR-0292；檔案沒存成）：打的放回還空著的輸入框，排隊的接在現有的字後面；切走了就放進那段對話的草稿
        const here = activeIdRef.current === sessionId;
        const draft = draftsRef.current.get(sessionId);
        const now = (here ? inputValueRef.current : draft?.text) || '';
        const text = now && customText ? `${now}\n\n${customText}` : now || textToSend;
        if (here) setInputValue(text);
        else draftsRef.current.set(sessionId, { modelId: selectedModel, ...draft, text });
    }, source);
  }, [isSending, isUploading, attachment, activeSessionId, selectedModel, sendBound, setInputValue]);
  const handleSend = useCallback((customText?: string, parentIdOverride?: string | null) =>
    trackSend(() => sendTurn({ typed: true }, customText, parentIdOverride)), [trackSend, sendTurn]);

  // 後端只讓 admin 或靈魂擁有者存成 Auto／YOLO，其他人會被存成 Manual（ADR-0246）。
  // 存檔後重讀清單，顯示後端實際存下的模式，不等重新載入。
  const authRequestRef = useRef(0);
  const handleSetAuthLevel = useCallback((level: string) => {
    if (isIncognito && level !== 'Manual') { // 無痕無法追溯，後端一律 Manual（U2c-9）
      setAuthLevel('Manual');
      toast.warning(t('chat.auth_switcher.incognito_manual'));
      return;
    }
    setAuthLevel(level);
    if (!activeSessionId) return;
    const sessionId = activeSessionId;
    const request = ++authRequestRef.current; // 之後又換模式時，舊的回覆不覆蓋顯示
    const updatedAt = getSystemEpoch();
    // 新對話還沒發第一句就切模式：選的是靈魂才一起帶上，後端才能驗擁有權（R-2c ②）。一般模型
    // 沒有工具、模式對它沒有意義，不綁，免得之後選靈魂時被拉回預設模型。
    const agentId = availableModels.find(m => m.id === selectedModel)?.is_agent ? selectedModel : '';
    void (async () => {
      const result = await updateSession(sessionId, current => ({
        ...current, auth_level: level, updatedAt,
        ...(!current.agent_id && agentId ? { agent_id: agentId } : {}),
      }));
      if (result.status !== 'saved' || level === 'Manual') return;
      const actual = (await refreshSessions()).find(s => s.id === sessionId)?.auth_level;
      if (actual !== 'Manual' || authRequestRef.current !== request || activeIdRef.current !== sessionId) return;
      setAuthLevel(actual);
      toast.warning(t('chat.auth_switcher.downgraded', { requested: level, actual }));
    })().catch(e => logSSOTError(e, "ChatProvider:setAuthLevel"));
  }, [activeSessionId, isIncognito, availableModels, selectedModel, updateSession, refreshSessions, setAuthLevel, t]);

  const handleNewSession = useCallback((projectId?: string, incognito?: boolean) => {
    // ADR-0080：開新對話不再中止進行中的串流（背景續跑）；防污染由 per-session 隔離達成
    // 如果目前選取的是靈魂代理人，開啟新對話時自動切換回預設模型，避免污染
    const currentModelInfo = availableModels.find((m: ModelInfo) => m.id === selectedModel);
    // 找不到可用的一般模型就不切換、不提示（不寫死模型名，ADR-0250）。
    const defaultM = currentModelInfo?.is_agent || selectedModel.startsWith("ToukaSoul")
        ? pickDefaultModel(availableModels) : undefined;
    if (defaultM) {
        setSelectedModel(defaultM.id);
        // HAX G14（H3）：離開代理人對話、自動重設模型時也明示，避免靜默的行為變動。
        toast.info(t('chat.provider.model_switched_to_default', { model: defaultM.name || defaultM.id }));
    }

    const newId = `session-${getSystemEpoch()}`;
    if (incognito) incognitoIdsRef.current.add(newId); // HAX G17 加固（⑤a）：誕生即登記
    const newSess: Session = {
      id: newId, title: incognito ? "無痕對話" : "新對話", messages: [], updatedAt: getSystemEpoch(),
      project_id: projectId, incognito
      // 不在此時寫死 agent_id，留待第一次發言時決定
    };
    setSessions(prev => [newSess, ...prev]);
    setActiveSessionId(newId);
    setHistory({ messages: {}, currentId: null });
    setInputValue("");
    draftsRef.current.delete(newId);
    setAttachment(null);
    void syncSession(newSess);
  }, [t, availableModels, selectedModel, setSelectedModel, setSessions, syncSession, setInputValue, setHistory]);

  const switchGeneration = useRef(0);
  const handleSwitchSession = useCallback(async (id: string) => {
    const scope = captureRequestScope();
    const generation = ++switchGeneration.current;
    // ADR-0080：切換對話不再中止串流——離開的對話在背景續跑，切回時從登錄表衍生顯示。
    // 防污染由 per-session 隔離達成（chunk 只寫進自己 sid 的樹）。
    // Save current draft and model before switching
    if (activeSessionId) {
      draftsRef.current.set(activeSessionId, { 
        text: inputValueRef.current, 
        modelId: selectedModelRef.current 
      });
    }
    setActiveSessionId(id);
    const targetSess = sessions.find(s => s.id === id);
    if (targetSess) {
      setHistory(migrateFlatToTree(targetSess.messages));
      
      // Restore draft for target session if exists
      const draft = draftsRef.current.get(id);
      if (draft) {
        setInputValue(draft.text);
        setSelectedModel(draft.modelId);
      } else if (targetSess.agent_id) {
        setSelectedModel(targetSess.agent_id);
      }
      setAuthLevel(targetSess.auth_level || "Manual");
    }

    // 進行背景刷新以取得可能由 Heartbeat 在背景生成的最新訊息
    try {
      const freshSessions = await refreshSessions();
      if (!isRequestScopeCurrent(scope) || generation !== switchGeneration.current) return;
      const freshSess = freshSessions.find(s => s.id === id);
      if (freshSess && JSON.stringify(freshSess.messages) !== JSON.stringify(targetSess?.messages)) {
        setHistory(migrateFlatToTree(freshSess.messages));
      }
      // 別處改過模式，或剛改用存檔內容（ADR-0313）：畫面模式跟著重抓到的結果
      if (freshSess && freshSess.auth_level !== targetSess?.auth_level) setAuthLevel(freshSess.auth_level || "Manual");
    } catch (e) {
      logSSOTError(e, "ChatProvider:refreshSession");
    }
  }, [sessions, setSelectedModel, activeSessionId, setInputValue, setAuthLevel, refreshSessions, setHistory]);

  const saveHome = useCallback(async (id: string, isHome: boolean) => {
    const sess = sessions.find(s => s.id === id);
    if (!sess?.agent_id) {
      toast.error(errorMsg("SESSION_SAVE_FAILED"));
      return;
    }
    // 後端只收正式靈魂 ID
    const agentId = canonicalSoulId(sess.agent_id);
    try {
      const res = await fetchTouka(getActiveProxyUrl(), '/v1/ui/sessions/set_home', {
        method: "POST",
        body: JSON.stringify({ session_id: id, agent_id: agentId, is_home: isHome })
      });
      if (!res.ok) {
        toast.error(errorMsg((await getResponseErrorCode(res)) ?? "SESSION_SAVE_FAILED"));
        return;
      }
      applySavedHome(id, agentId, isHome);
      void refreshSessions(); // 誰變成舊家由後端的交接紀錄決定（ADR-0306）
    } catch (err) {
      logSSOTError(err, "ChatProvider:saveHome");
      toast.error(errorMsg("NETWORK_CONNECTION_ERROR"));
    }
  }, [sessions, applySavedHome, refreshSessions]);

  const handleSetHome = useCallback((id: string) => saveHome(id, true), [saveHome]);
  const handleUnsetHome = useCallback((id: string) => saveHome(id, false), [saveHome]);

  const handleUpdateSessionMessages = useCallback(async (id: string, newMessages: MessageNode[], expectedBase?: Session) => {
    const updatedAt = getSystemEpoch();
    const pending = updateSession(id, current => ({ ...current, messages: newMessages, updatedAt }), {}, expectedBase);
    if (expectedBase === undefined && id === activeSessionId) {
      setHistory(migrateFlatToTree(newMessages));
    }
    return pending;
  }, [updateSession, activeSessionId, setHistory]);

  const handleSetProject = useCallback(async (sessionId: string, projectId: string | null) => {
    const updatedAt = getSystemEpoch();
    return updateSession(sessionId, current => ({ ...current, project_id: projectId, updatedAt }));
  }, [updateSession]);

  // 遞迴收集所有子孫 ID (含分支)
  const getAllDescendantIds = useCallback((messages: Record<string, MessageNode>, id: string): string[] => {
    const ids: string[] = [];
    const queue = [...(messages[id]?.childrenIds || [])];
    while (queue.length > 0) {
      const cid = queue.shift()!;
      ids.push(cid);
      if (messages[cid]?.childrenIds) queue.push(...messages[cid].childrenIds);
    }
    return ids;
  }, []);

  const handleDeleteMessage = useCallback((id: string) => {
    const changeTree = (prev: TreeHistory): TreeHistory => {
      const msg = prev.messages[id];
      if (!msg) return prev;

      const parent = msg.parentId ? prev.messages[msg.parentId] : null;

      // 安全刪除條件：
      // 1. 葉節點 (沒有子訊息) — 類似退格鍵撤回
      // 2. 有平行分支 (父節點有多個孩子) — 可安全剪取此分支
      const isLeaf = msg.childrenIds.length === 0;
      const hasSiblings = parent ? parent.childrenIds.length > 1 : false;

      if (!isLeaf && !hasSiblings) {
        // 中間的唯一鏈結節點，刪除會造成對話斷裂，拒絕操作
        return prev;
      }

      const newMessages = { ...prev.messages };
      const descendants = getAllDescendantIds(newMessages, id);

      // 刪除目標節點及其所有後代
      [id, ...descendants].forEach(targetId => {
        delete newMessages[targetId];
      });

      // currentId 切換回父節點
      let newCurrentId = prev.currentId;
      if (id === prev.currentId || descendants.includes(prev.currentId as string)) {
        newCurrentId = msg.parentId;
      }

      // 從父節點的子清單中移除自己
      if (msg.parentId && newMessages[msg.parentId]) {
        newMessages[msg.parentId] = {
          ...newMessages[msg.parentId],
          childrenIds: newMessages[msg.parentId].childrenIds.filter(cid => cid !== id)
        };
      }

      // 刪掉重新產生的回覆後，停在畫面上看到的舊回覆，不停在中間那則（後端寫進對話時也接在這裡）
      return { messages: newMessages, currentId: lastVisibleId({ messages: newMessages, currentId: newCurrentId }) };
    };
    const updatedAt = getSystemEpoch();
    setHistory(changeTree);
    if (activeSessionId) void updateSession(activeSessionId, current => ({ ...current,
      messages: changeTree(migrateFlatToTree(current.messages)), updatedAt }));
  }, [activeSessionId, updateSession, getAllDescendantIds, setHistory]);

  const handleSwitchMessage = useCallback((id: string) => {
    const changeTree = (previous: TreeHistory) => previous.messages[id]
      ? { ...previous, currentId: lastVisibleId({ ...previous, currentId: id }) } : previous;
    const updatedAt = getSystemEpoch();
    setHistory(changeTree);
    if (activeSessionId) void updateSession(activeSessionId, current => ({ ...current,
      messages: changeTree(migrateFlatToTree(current.messages)), updatedAt }));
  }, [activeSessionId, updateSession, setHistory]);

  const handleRegenerate = useCallback((id: string) => {
    const msg = history.messages[id];
    const parentId = msg?.parentId;
    if (!parentId) return;
    const parentMsg = history.messages[parentId];
    if (!parentMsg || isSending) return;
    if (parentMsg.role === 'user') { // 沿用原本那則（ADR-0357）：文字、附件照那則的，不動輸入框
      useArtifacts.getState().setManuallyClosed(false);
      void trackSend(() => sendBound(parentMsg.content, parentMsg.attachment ?? null, parentMsg.parentId,
        resetTouchStreak, undefined, { reuseUserId: parentId }));
      return;
    }
    // 上一則不是你的訊息（例如靈魂連續說了兩則）：照舊複製成新的一則，不算你打的字
    void trackSend(() => sendTurn({ origin: parentMsg.origin }, parentMsg.content, msg.parentId));
  }, [history, isSending, trackSend, sendBound, sendTurn]);

  // 按「繼續」（ADR-0367）：先讀存檔拿版本（清單沒有版本），請伺服器接好提示，再讀一次、照重新產生
  // 沿用那則送出；`id` 是被打斷那則，或上次沒送成的提示那則（只做最後一步）
  const continuingRef = useRef(false);
  const handleContinue = useCallback(async (id: string) => {
    const sessionId = activeSessionId;
    if (!sessionId || isSending || continuingRef.current) return;
    if (rebindingRef.current.has(sessionId)) { // 上一次送出還在換綁：等它換好
      toast.info(t('chat.provider.still_switching'));
      return;
    }
    continuingRef.current = true;
    const fail = (code: ErrorCode = 'SESSION_SAVE_FAILED') => {
      toast.error(code === 'SESSION_SAVE_FAILED' ? t('chat.interrupted_turn.continue_failed') : errorMsg(code));
    };
    try {
      let stored = await prepareResume(sessionId);
      if (!stored) return fail();
      let promptId = id;
      const before = migrateFlatToTree(stored.messages);
      if (isContinuePrompt(before, id)) {
        // 上次沒送成的提示再按：這條不經端點，409 管不到，先看別處有沒有正在跑的一輪（有就接上，不送）；
        // 沒有也要在查完之後再讀一次：那一輪可能剛好在第一次讀和查之間做完
        if (await checkSessionStream(sessionId, { recheck: true })) return;
      } else {
        if (!stored.revision || !canContinue(before, id)) return fail();
        const asked = await requestContinue(sessionId, stored.revision, id);
        if (!asked.ok) return fail(asked.code);
        promptId = asked.userParentId;
      }
      stored = await prepareResume(sessionId);
      // 重讀的存檔裡，目前位置要是這則提示、底下還沒有東西：別的分頁接著做了就不再送
      const tree = stored && migrateFlatToTree(stored.messages);
      if (!stored || !tree || !danglingContinue(tree) || tree.currentId !== promptId || activeIdRef.current !== sessionId) return fail();
      const prompt = tree.messages[promptId];
      // 帶 origin：不是你打的字，不讀 `@檔案`；不帶 hook 擋下的處理：提示不倒回輸入框。
      // 用這段對話綁的靈魂接手，不看模型選單、不換綁（被打斷的事由原本的靈魂做完）
      const soul = stored.agent_id ? canonicalSoulId(stored.agent_id) : undefined;
      await trackSend(() => handleSendStream(prompt.content, null, prompt.parentId, resetTouchStreak, undefined,
        { reuseUserId: prompt.id, origin: CONTINUE_ORIGIN, model: soul }));
    } finally {
      continuingRef.current = false;
    }
  }, [activeSessionId, isSending, prepareResume, requestContinue, checkSessionStream, trackSend, handleSendStream, t]);

  const handleEditMessage = useCallback((id: string, newContent: string, openedWith: string) => {
    const msg = history.messages[id];
    if (!msg) return;
    if (msg.content === newContent) return;
    if (msg.role === 'user') {
      // 點成品框送出的，改過重送後仍然不算你打的字
      void trackSend(() => sendTurn({ origin: msg.origin, editedFrom: { id: msg.id, text: openedWith } }, newContent, msg.parentId));
      return;
    }
    if (isSending || !newContent.trim()) return;
    // 改 AI 的回覆：就地改，不送出（ADR-0357；以前會把改過的字當成你的訊息送出去）
    const changeTree = (tree: TreeHistory) => editNodeContent(tree, id, newContent);
    const updatedAt = getSystemEpoch();
    setHistory(changeTree);
    if (activeSessionId) void updateSession(activeSessionId, current => ({ ...current,
      messages: changeTree(migrateFlatToTree(current.messages)), updatedAt }));
  }, [history, isSending, trackSend, sendTurn, activeSessionId, updateSession, setHistory]);

  const continueHere = isIncognito ? undefined : handleContinue;
  const value = React.useMemo(() => ({
    activeSessionId, setActiveSessionId, history, setHistory, 
    isSending, isUploading, isWaiting, inputValue, setInputValue, attachment, setAttachment,
    handleSend, handleStopGeneration, handleNewSession, handleSwitchSession,
    handleSetHome, handleUnsetHome,
    handleDeleteMessage, handleSwitchMessage, handleRegenerate, handleContinue: continueHere, handleEditMessage,
    handleUpdateSessionMessages, handleSetProject,
    authLevel, isIncognito, handleSetAuthLevel, pendingInstall, dismissPendingInstall,
    pendingAsk, dismissPendingAsk, pendingRequestSessionIds,
    streamingSessionIds,
  }), [
    activeSessionId, history, isSending, isUploading, isWaiting, inputValue, attachment, setInputValue, setHistory,
    setAttachment, handleSend, handleStopGeneration, handleNewSession, handleSwitchSession,
    handleSetHome, handleUnsetHome,
    handleDeleteMessage, handleSwitchMessage, handleRegenerate, continueHere, handleEditMessage,
    handleUpdateSessionMessages, handleSetProject,
    authLevel, isIncognito, handleSetAuthLevel, pendingInstall, dismissPendingInstall,
    pendingAsk, dismissPendingAsk, pendingRequestSessionIds,
    streamingSessionIds,
  ]);

  return (
    <ChatContext.Provider value={value}>
      {children}
    </ChatContext.Provider>
  );
}

export function useChat() {
  const context = useContext(ChatContext);
  if (!context) throw new Error("useChat must be used within ChatProvider");
  return context;
}

import { useCallback, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { getSystemEpoch } from '../lib/time_utils';
import { toast } from 'sonner';
import { getActiveConnection, getActiveProxyUrl, captureRequestScope, isRequestScopeCurrent } from '../lib/connections';
import { effortOf } from '@/lib/effort';
import { noFilesText, resolveMentions } from '../lib/mentions';
import { migrateFlatToTree, type TreeHistory } from '../lib/tree_history';
import { typedParentOf } from '../lib/chat/interruptedTurn';
import type { ChatAttachment } from '../lib/chat/attachment';
import { storeAttachment } from '../lib/chat/uploadFile';
import { Session, BackendProtocol, SkillInstallRequest, AskUserRequest } from '../lib/types';
import { useModels } from '../lib/providers/ModelProvider';
import { useSessionList } from '../lib/providers/SessionListProvider';
import { useDebug } from '../lib/providers/DebugProvider';
import { useStreamRegistry, type TurnSource } from '../lib/providers/StreamRegistryProvider';
import { isSaved } from '../lib/session_persistence';
import { errorMsg, getErrorCode, logSSOTError } from '../lib/error_handler';

interface UseChatStreamOptions {
  /** 當前顯示樹（建節點基底）；無進行中串流時等同 staticHistory。 */
  staticHistory: TreeHistory;
  activeSessionId: string;
  setActiveSessionId: (id: string) => void;
  enqueueInstall: (sessionId: string, request: SkillInstallRequest) => void;
  enqueueAsk: (sessionId: string, request: AskUserRequest) => void;
  /**
   * HAX G17 加固（批2 ⑤a）：無痕 id 兜底查詢（ChatProvider 誕生登記）。
   * 無痕 session 僅存前端記憶體，refreshSessions 整批覆蓋會把它洗出清單；
   * 發送時若只回查 sessions 會在 wipe 競態下遺失旗標 → 以一般模式送出（隱私缺口）。
   */
  isIncognitoSession?: (id: string) => boolean;
}

/**
 * ADR-0080 背景續跑：useChatStream 瘦身為「發送前準備 + 委派 StreamRegistry」。
 *
 * 串流的生命週期、累積、完成寫回、debug 模擬皆下沉至 StreamRegistry（per-session SSOT）。
 * 本 hook 只負責：解析 mention、建立新對話（無 active 時）、組裝啟動參數、委派 startStream。
 * 切換對話不再中止串流（背景續跑）；停止改為 per-session 的 stopStream(activeSessionId)。
 */
export function useChatStream({
  staticHistory, activeSessionId, setActiveSessionId, enqueueInstall, enqueueAsk,
  isIncognitoSession,
}: UseChatStreamOptions) {
  const { t } = useTranslation();
  const { selectedModel, modelsStatus } = useModels();
  const { getSession, syncSession, updateSession } = useSessionList();
  const { setLastRequestPayload, setIsSimulationMode } = useDebug();
  const { startStream, stopStream } = useStreamRegistry();

  const handleStopGeneration = useCallback(() => {
    if (activeSessionId) stopStream(activeSessionId);
  }, [activeSessionId, stopStream]);

  const readingFor = useRef(new Set<string>()); // 這些對話正在讀 `@檔案`，還沒開始送
  const [isUploading, setIsUploading] = useState(false); // 正在存選好的文件：傳送鈕與移除附件先停用

  const handleSendStream = useCallback(async (
    textToSend: string,
    attachment: ChatAttachment | null,
    parentIdOverride?: string | null,
    onSuccessResetInput?: () => void,
    // 檔案沒存成、無痕不收檔、對話太大（`tooLarge`）也走這裡：呼叫端把字放回
    onHookBlocked?: (sessionId: string, tooLarge?: boolean) => void,
    // 這一輪那則怎麼來的：打字、改了哪一則、重新產生沿用哪一則（ADR-0357）、點成品框（ADR-0348 修訂 B2）；
    // `model`：這一輪用哪個靈魂，沒給就照模型選單（「繼續」用對話綁的，ADR-0367）
    source: TurnSource & { model?: string } = {},
  ) => {
    const { model: chosenModel, ...turnSource } = source;
    const model = chosenModel || selectedModel;
    const scope = captureRequestScope();
    let sessionId = activeSessionId;
    // 已存的對話以清單裡最新的那份為準（startStream 也用它）：心跳或別的視窗寫進來的訊息只更新清單
    const stored = sessionId ? getSession(sessionId) : undefined;
    const baseTree: TreeHistory = stored ? migrateFlatToTree(stored.messages)
      : sessionId ? staticHistory : { messages: {}, currentId: null };
    // 「繼續」的提示沒送成時，打字接在被打斷那則底下（ADR-0367）
    const finalParentId = parentIdOverride !== undefined ? parentIdOverride : typedParentOf(baseTree);

    // 還不知道要用哪個模型就不送（不管有沒有開著對話）：剛載入時清單還沒回來、剛開的新對話也還沒綁模型。
    // 不建對話、不寫回空白模型、不清輸入框；提示照清單狀態說清楚是哪一種。
    if (!model) {
      toast.warning(modelsStatus === 'loading' ? t('hooks.use_chat_stream.models_loading')
        : modelsStatus === 'failed' ? t('hooks.use_chat_stream.models_unavailable')
        : t('hooks.use_chat_stream.select_agent_first'));
      return;
    }

    // 無 active session → 建立新對話
    if (!sessionId) {
      const newId = `session-${getSystemEpoch()}`;
      const newSess: Session = {
        id: newId, title: textToSend.slice(0, 20) || t('hooks.use_chat_stream.new_conversation_title'), messages: [],
        updatedAt: getSystemEpoch(), agent_id: model,
      };
      setActiveSessionId(newId);
      if (!isSaved(await syncSession(newSess)) || !isRequestScopeCurrent(scope)) return;
      sessionId = newId;
    } else {
      let current = getSession(sessionId);
      if (!current && isIncognitoSession?.(sessionId)) {
        // 誕生登記只可重建記憶體無痕，不能據缺席一般 session 自動重建遠端資料。
        const restored: Session = { id: sessionId, title: '無痕對話', messages: baseTree,
          updatedAt: getSystemEpoch(), incognito: true, agent_id: model };
        if (!isSaved(await syncSession(restored))) return;
        current = getSession(sessionId);
      }
      if (!current) { toast.error(errorMsg('SESSION_SAVE_FAILED')); return; }
      if (!current.agent_id) {
        const updatedAt = getSystemEpoch();
        if (!isSaved(await updateSession(sessionId, session => ({ ...session, agent_id: model, updatedAt })))) return;
      }
    }
    if (!isRequestScopeCurrent(scope)) return;

    const conn = getActiveConnection();
    const proxyUrl = getActiveProxyUrl();
    const protocol = (conn?.protocol as BackendProtocol) || 'openai';
    // 只有你寫的字才去讀檔：點成品框送出的、複製靈魂的話重送的都不算
    const yours = !turnSource.origin && (turnSource.typed || turnSource.editedFrom || turnSource.reuseUserId);
    // HAX G17：無痕旗標出口＝清單 ∪ 誕生登記（⑤a：清單被 refreshSessions 整批覆蓋
    // 洗掉無痕 session 時，登記兜底確保旗標不遺失、後端零殘留閘門不失守）。
    const incognito = (getSession(sessionId)?.incognito || isIncognitoSession?.(sessionId)) || undefined;
    if (incognito && attachment?.file) { // 無痕不存檔（ADR-0086）；在別的對話夾好再切過來的也算
      toast.warning(t('chat.chat_area.upload_incognito'));
      return onHookBlocked?.(sessionId);
    }
    const readingId = sessionId;
    if (readingFor.current.has(readingId)) return; // 前一則還在讀檔：這次不送，字留在輸入框
    readingFor.current.add(readingId);
    if (attachment?.file) setIsUploading(true); // 別段對話不帶檔的送出不動它
    const [mentions, attached] = await Promise.all([
      resolveMentions(textToSend, yours ? getSession(sessionId)?.project_id : null),
      storeAttachment(attachment, sessionId).catch(e => {
        logSSOTError(e, "useChatStream:storeAttachment");
        return getErrorCode(e) ?? 'UPLOAD_FAILED';
      }),
    ]).finally(() => { readingFor.current.delete(readingId); if (attachment?.file) setIsUploading(false); });
    if (!isRequestScopeCurrent(scope)) return;
    if (typeof attached === 'string') { // 沒存成就不送，說原因；字和檔都留著（排隊的那句由呼叫端放回）
      toast.error(errorMsg(attached));
      return onHookBlocked?.(sessionId);
    }
    if (mentions.notAttached.length) {
      const files = mentions.notAttached.join(', ');
      toast.warning(mentions.onComputer
        ? `${t('projects.place.not_attached', { files })}${noFilesText(t, { ...getSession(sessionId), agent_id: model })}`
        : t('hooks.use_chat_stream.files_not_attached', { files }));
    }

    const currentSess = getSession(sessionId); // 讀檔時可能改了模式或技能：用現在的
    const authLevel = currentSess?.auth_level || "Manual";
    const activeSkills = currentSess?.active_skills ?? [];
    const deepResearch = currentSess?.deepResearch; // ADR-0087：深入研究旗標出口
    const mcpDispatcher = currentSess?.mcpDispatcher; // ADR-0161：MCP 動態掛載旗標出口

    const onBeforeSend = async (payload: Record<string, unknown>) => {
      setLastRequestPayload(payload);
      // DebugAgent：攔截真實連線、改走模擬模式
      if (model === "DebugAgent") {
        setIsSimulationMode(true);
        return false;
      }
    };

    const sentSessionId = sessionId;
    const started = await startStream({
      sessionId, baseTree, userText: textToSend, resolvedInput: mentions.text, attachment: attached, parentId: finalParentId,
      model, protocol, proxyUrl, authLevel, activeSkills,
      onBeforeSend, incognito, deepResearch, mcpDispatcher, effort: effortOf(sessionId), ...turnSource,
      onSkillInstallRequest: request => enqueueInstall(sentSessionId, request),
      onAskUser: request => enqueueAsk(sentSessionId, request),
      onHookBlocked: onHookBlocked ? tooLarge => onHookBlocked(sentSessionId, tooLarge) : undefined,
    });

    if (!isRequestScopeCurrent(scope)) return;
    // 額滿提示屬 registry 的 admission；保存失敗由保存狀態顯示，不能誤稱額滿。
    if (started) onSuccessResetInput?.();
  }, [
    selectedModel, modelsStatus, getSession, activeSessionId, staticHistory,
    updateSession, syncSession, setActiveSessionId, enqueueInstall, enqueueAsk,
    setLastRequestPayload, setIsSimulationMode, startStream, isIncognitoSession, t,
  ]);

  return { handleSendStream, handleStopGeneration, isUploading };
}

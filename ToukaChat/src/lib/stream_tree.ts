/**
 * ADR-0080 背景續跑：串流對話樹的純函式操作（不依賴 React）。
 *
 * 把「串流回調如何把 chunk / event 變成對話樹更新」抽離為純函式，
 * 供 StreamRegistryProvider 的 per-session 串流使用，並可獨立單測。
 *
 * SSOT：樹的變更邏輯集中於此，registry 只負責呼叫；progress 收斂沿用
 * 既有 SSOT `reduceProgress`（useProgress.ts），不另實作。
 */
import { TreeHistory, MessageNode, ToolStep, ToolStepApproval, ToolStepIsolation, ToolStepPreview } from './tree_history';
import { isReviewCode } from './review_codes';
import { GENERATION_FAILURE_KIND, reduceProgress } from '@/hooks/useProgress';
import type { ChatAttachment } from '@/lib/chat/attachment';
import type { Interjection } from '@/lib/types';
import { ROUND_INTERRUPTED_EVENT, parseRoundInterruptedEvent } from '@/lib/chat/interjections';
import { endedStep, isSystemEnd, markTurnEnded } from '@/lib/chat/interruptedTurn';
import { TURN_NOTICE_EVENT, addNotice, parseTurnNoticeEvent } from '@/lib/chat/turnNotices';
import { CHANGED_FILES_FIELD, TURN_FILES_EVENT, parseTurnFiles } from '@/lib/chat/turnFiles';
import { waitsAtHelper } from '@/lib/chat/localProgram';
import { getSystemEpoch } from './time_utils';

/** 這一輪有核准卡、外掛工具的表單或小幫手的視窗還在等人；決定送出後要等工具開始跑才換狀態，所以看 decision。 */
export function hasPendingApproval(tree: TreeHistory, assistantId: string): boolean {
  return (tree.messages[assistantId]?.steps ?? []).some(step =>
    (step.status === 'awaiting_approval' && !step.approval?.decision && !step.notRun) || waitsAtHelper(step));
}

/** 不再等小幫手的視窗：整個欄位拿掉，存檔的內容才和後端一樣。 */
function notWaiting({ waitingAtHelper: _previous, ...step }: ToolStep): ToolStep {
  return step;
}

/** 串流不管怎麼結束都要叫：後端「不等了」的事件收不到了。 */
export function stopWaiting(tree: TreeHistory, assistantId: string): TreeHistory {
  const node = tree.messages[assistantId];
  if (!node?.steps) return tree;
  return { ...tree, messages: { ...tree.messages, [assistantId]: { ...node, steps: node.steps.map(notWaiting) } } };
}

function flagNode(tree: TreeHistory, assistantId: string, flag: 'generationFailed' | 'generationStopped'): TreeHistory {
  const node = tree.messages[assistantId];
  if (!node) return tree;
  return { ...tree, messages: { ...tree.messages, [assistantId]: { ...node, [flag]: true } } };
}

/** 串流以錯誤結束：在那則回覆記下，畫面才看得出是模型沒有回成功（ADR-0292）。 */
export function markGenerationFailed(tree: TreeHistory, assistantId: string): TreeHistory {
  return flagNode(tree, assistantId, 'generationFailed');
}

/**
 * 使用者按了停止：在那則回覆記下，下一輪送給模型時帶記號（ADR-0318）。
 * `markStep`：沒做完的步驟怎麼標，真的停了就和系統結束的一樣；還不知道停了沒有給 null，核准卡可能還在等人按。
 */
export function markGenerationStopped(tree: TreeHistory, assistantId: string,
  markStep: ((step: ToolStep) => ToolStep) | null = endedStep): TreeHistory {
  const marked = flagNode(tree, assistantId, 'generationStopped');
  const node = marked.messages[assistantId];
  if (!markStep || !node?.steps) return marked;
  return { ...marked, messages: { ...marked.messages, [assistantId]: { ...node, steps: node.steps.map(markStep) } } };
}

export interface BuildStreamNodesParams {
  userText: string;
  attachment: ChatAttachment | null;
  parentId: string | null;
  /** 受控寫入重播時沿用同一操作建立的 ID。 */
  userMsgId?: string;
  /** 送出時間（毫秒）；同一次送出重算樹時沿用同一個值。預設現在。 */
  timestamp?: number;
  /** 不是打字送出的（點成品框）：寫在 user 節點上。 */
  origin?: MessageNode['origin'];
}

export interface BuildStreamNodesResult {
  tree: TreeHistory;
  userMsgId: string;
  assistantMsgId: string;
}

/**
 * ADR-0081：在 baseTree 上只接出 user 回合（不含 assistant 佔位）。
 *
 * 此樹用於「送出時先行持久化」——重整後 resume 以它為重建基底，
 * 後端完成時的伺服器端 append 也以 currentId=user 為掛點。
 */
export function buildUserTurnTree(
  baseTree: TreeHistory,
  { userText, attachment, parentId, userMsgId = crypto.randomUUID(), timestamp = getSystemEpoch(), origin }: BuildStreamNodesParams,
): { tree: TreeHistory; userMsgId: string } {
  if (parentId && !baseTree.messages[parentId]) throw new Error('Stream parent is no longer present');
  if (baseTree.messages[userMsgId]) throw new Error('Stream node already exists');
  const userMsg: MessageNode = {
    id: userMsgId,
    parentId,
    childrenIds: [],
    role: 'user',
    content: userText,
    // 保留全部欄位（name/text/size…）——text 附件需在送出時 fork 內嵌（不可只留 type/url）。
    attachment: attachment ? { ...attachment } : undefined,
    timestamp,
    ...(origin && { origin }),
  };

  const messages: Record<string, MessageNode> = {
    ...baseTree.messages,
    [userMsgId]: userMsg,
  };
  // 維護分支父節點的 childrenIds（不可變更新）
  if (parentId && messages[parentId]) {
    messages[parentId] = {
      ...messages[parentId],
      childrenIds: [...messages[parentId].childrenIds, userMsgId],
    };
  }
  return { tree: { ...baseTree, messages, currentId: userMsgId }, userMsgId };
}

/** 重新產生（ADR-0357）：沿用原本那則 user 訊息當這一輪的基底，不建新節點。`text` 是要送給模型的文字，和那則不同就不送。 */
export function continueFromUserNode(tree: TreeHistory, userId: string, text: string): TreeHistory {
  const node = tree.messages[userId];
  if (node?.role !== 'user' || node.content !== text) throw new Error('Stream parent is no longer present');
  return { ...tree, currentId: userId };
}

/**
 * 就地改一則的文字（ADR-0357：改 AI 的回覆）。工具步驟記的位置是照舊文字算的，拿掉、照舊版面排在文字之後。
 * 靈魂原本寫的留在 `replacedContent`；改回原樣就拿掉。
 */
export function editNodeContent(tree: TreeHistory, id: string, content: string): TreeHistory {
  const node = tree.messages[id];
  if (!node) return tree;
  const steps = node.steps?.map(step => ({ ...step, textAt: undefined }));
  const { replacedContent, ...rest } = node;
  const original = replacedContent ?? node.content;
  return { ...tree, messages: { ...tree.messages,
    [id]: { ...rest, content, ...(steps && { steps }), ...(original !== content && { replacedContent: original }) } } };
}

/**
 * ADR-0081：在 currentId 下接出待填的空 assistant 節點（resume 重建與發送共用）。
 */
export function appendAssistantNode(
  tree: TreeHistory,
  assistantMsgId = crypto.randomUUID(),
): { tree: TreeHistory; assistantMsgId: string } {
  const parentId = tree.currentId;
  const assistantMsg: MessageNode = {
    id: assistantMsgId,
    parentId,
    childrenIds: [],
    role: 'assistant',
    content: '',
  };
  const messages: Record<string, MessageNode> = {
    ...tree.messages,
    [assistantMsgId]: assistantMsg,
  };
  if (parentId && messages[parentId]) {
    messages[parentId] = {
      ...messages[parentId],
      childrenIds: [...messages[parentId].childrenIds, assistantMsgId],
    };
  }
  return { tree: { ...tree, messages, currentId: assistantMsgId }, assistantMsgId };
}

/** 蓋完成時間：節點已有時間（含後端寫的）就不動，節點不存在回原樹。 */
export function stampNodeTime(tree: TreeHistory, nodeId: string, at: number): TreeHistory {
  const node = tree.messages[nodeId];
  if (!node || node.timestamp !== undefined) return tree;
  return { ...tree, messages: { ...tree.messages, [nodeId]: { ...node, timestamp: at } } };
}

/**
 * ADR-0292：hook 擋下了這一輪，拿掉送出的 user 訊息和它的空回覆，目前位置回到 user 訊息的上一則。
 * 擋下的是第一則（編輯第一則後重送）時沒有上一則：接到剩下最新的第一則那條分支的末端，
 * 沒有其他分支才清空。不是「剛送出、還沒接任何東西」的一輪就回原樹。
 */
export function dropBlockedTurn(tree: TreeHistory, assistantMsgId: string): TreeHistory {
  const assistant = tree.messages[assistantMsgId];
  const userId = assistant?.parentId;
  const user = userId ? tree.messages[userId] : undefined;
  if (!userId || user?.role !== 'user' || assistant.childrenIds.length > 0 ||
      user.childrenIds.some(id => id !== assistantMsgId)) return tree;
  const messages = { ...tree.messages };
  delete messages[assistantMsgId];
  delete messages[userId];
  const parentId = user.parentId ?? null;
  const parent = parentId ? messages[parentId] : undefined;
  if (parentId && parent) messages[parentId] = { ...parent, childrenIds: parent.childrenIds.filter(id => id !== userId) };
  const currentId = parentId ? (parent ? parentId : null) : latestRootLeaf(messages);
  return { ...tree, messages, currentId };
}

/** 重新產生的那一輪被擋下：只拿掉新的空回覆，目前位置放回原處；原本那則和它其他的回覆都留著。 */
export function dropBlockedReply(tree: TreeHistory, assistantMsgId: string, previousId: string | null): TreeHistory {
  const assistant = tree.messages[assistantMsgId];
  if (!assistant || assistant.childrenIds.length > 0) return tree;
  const messages = { ...tree.messages };
  delete messages[assistantMsgId];
  const userId = assistant.parentId;
  if (userId && messages[userId]) {
    messages[userId] = { ...messages[userId], childrenIds: messages[userId].childrenIds.filter(id => id !== assistantMsgId) };
  }
  return { ...tree, messages, currentId: previousId && messages[previousId] ? previousId : userId };
}

/** 最新的第一則（和切換分支列出的順序一樣）沿第一個子節點走到底；沒有第一則回 null。 */
function latestRootLeaf(messages: Record<string, MessageNode>): string | null {
  const roots = Object.keys(messages).filter(id => !messages[id].parentId && messages[id].role === 'user');
  let id = roots[roots.length - 1];
  if (!id) return null;
  const seen = new Set<string>([id]);
  for (let next = messages[id].childrenIds[0]; next && messages[next] && !seen.has(next); next = messages[id].childrenIds[0]) {
    seen.add(next);
    id = next;
  }
  return id;
}

/** 重播只接回已授權的固定節點，不能把舊生成接到新的分支。 */
export function restoreAssistantNode(tree: TreeHistory, parentId: string, assistantId: string): TreeHistory {
  const parent = tree.messages[parentId];
  const assistant = tree.messages[assistantId];
  if (parent?.role !== 'user' || (tree.currentId !== parentId && tree.currentId !== assistantId) ||
      (assistant && (assistant.role !== 'assistant' || assistant.parentId !== parentId))) {
    throw new Error('Stream base no longer matches');
  }
  return assistant ? tree : appendAssistantNode({ ...tree, currentId: parentId }, assistantId).tree;
}

/**
 * 在 baseTree 上接出 user 訊息與待填的 assistant 節點，回傳新樹與兩節點 id。
 * 維護 parentId 下的 childrenIds 雙向連結（支援分支），currentId 指向 assistant。
 * （組合 buildUserTurnTree + appendAssistantNode，行為與 ADR-0080 原版一致。）
 */
export function buildStreamNodes(
  baseTree: TreeHistory,
  params: BuildStreamNodesParams,
): BuildStreamNodesResult {
  const { tree: userTree, userMsgId } = buildUserTurnTree(baseTree, params);
  const { tree, assistantMsgId } = appendAssistantNode(userTree);
  return { tree, userMsgId, assistantMsgId };
}

/**
 * 把累積文字寫入指定 assistant 節點的 content。
 * 防污染：目標節點不存在（已刪/已停）→ 原樹返回，不塞殘缺節點。
 */
export function applyChunkToTree(
  tree: TreeHistory,
  assistantMsgId: string,
  fullText: string,
): TreeHistory {
  const node = tree.messages[assistantMsgId];
  if (!node) return tree;
  return {
    ...tree,
    messages: { ...tree.messages, [assistantMsgId]: { ...node, content: fullText } },
  };
}

/**
 * 把累積思考文字寫入指定 assistant 節點的 thinking（ADR-0152 思考分頻）。
 * 與 applyChunkToTree 同構：收「全量累積字串」而非增量；目標節點不存在 → 原樹返回。
 */
export function applyThinkingToTree(
  tree: TreeHistory,
  assistantMsgId: string,
  fullThinking: string,
): TreeHistory {
  const node = tree.messages[assistantMsgId];
  if (!node) return tree;
  return {
    ...tree,
    messages: { ...tree.messages, [assistantMsgId]: { ...node, thinking: fullThinking } },
  };
}

/** ADR-0249：把插話寫進 assistant 節點 interjections[]（同 id 取代）；沒有東西、節點不存在 → 原樹返回。 */
export function recordInterjection(tree: TreeHistory, assistantMsgId: string, ...items: Interjection[]): TreeHistory {
  const node = tree.messages[assistantMsgId];
  if (!node || !items.length) return tree;
  const interjections = [...(node.interjections ?? []).filter(i => !items.some(item => item.id === i.id)), ...items];
  return { ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...node, interjections } } };
}

const ISOLATION_LEVELS: readonly unknown[] = ['none', 'landlock', 'executor'];
const ISOLATION_FALLBACKS: readonly unknown[] = ['executor', 'landlock', 'direct'];
// 卡片文案要的事實：事件欄位 → 卡片欄位（只收字串，其他型別略過）
const ISOLATION_FACTS = [
  ['reason', 'reason'], ['reason_detail', 'reasonDetail'], ['net', 'net'],
  ['block_ports_issue', 'blockPortsIssue'], ['local_issue', 'localIssue'],
] as const;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/**
 * ADR-0317：審批事件的 `preview`（小幫手掃描到的清單）。形狀不對就當作沒有；
 * 卡片沒完整顯示（complete 不是 true）時不收 ack，核准就送不出「看過了」。
 */
function parsePreview(raw: unknown): ToolStepPreview | null {
  if (!raw || typeof raw !== 'object') return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.text !== 'string' || typeof obj.complete !== 'boolean') return null;
  const preview: ToolStepPreview = {
    text: obj.text,
    complete: obj.complete,
    helperWindow: obj.helper_window === true,
  };
  if (obj.complete && typeof obj.ack === 'string' && obj.ack) preview.ack = obj.ack;
  return preview;
}

function withoutAck(preview: ToolStepPreview): ToolStepPreview {
  const { ack: _ack, ...rest } = preview;
  return rest;
}

/**
 * iso-c2：審批事件的 `isolation`。沒帶（或 null）照舊；看不懂的層級當 none（同後端
 * normalize_isolation），none 卻沒有合法 fallback 時保留 null，卡片據此不讓核准。
 * features 收名稱清單或 `{name: true}`。
 */
function parseIsolation(raw: unknown): ToolStepIsolation | undefined {
  if (raw === undefined || raw === null) return undefined;
  const obj = isRecord(raw) ? raw : {};
  const level = ISOLATION_LEVELS.includes(obj.level) ? (obj.level as ToolStepIsolation['level']) : 'none';
  const fallback =
    level === 'none' && ISOLATION_FALLBACKS.includes(obj.fallback)
      ? (obj.fallback as ToolStepIsolation['fallback'])
      : null;
  const features = Array.isArray(obj.features)
    ? obj.features.filter((name): name is string => typeof name === 'string')
    : isRecord(obj.features)
      ? Object.keys(obj.features).filter(name => (obj.features as Record<string, unknown>)[name] === true)
      : [];
  const isolation: ToolStepIsolation = { level, fallback, features };
  if (ISOLATION_LEVELS.includes(obj.expected)) isolation.expected = obj.expected as ToolStepIsolation['level'];
  for (const [from, to] of ISOLATION_FACTS) {
    const value = obj[from];
    if (typeof value === 'string') isolation[to] = value;
  }
  // C2-3：後端只在未隔離卡不完整時送 false；有這個鍵卻不是 true 一律當不完整（卡片不讓核准）
  if (obj.complete !== undefined && obj.complete !== true) isolation.complete = false;
  return isolation;
}

/**
 * chat-readability A2：結果帶的完成時間（epoch 毫秒整數）與耗時（數字）。跟著這次的結果：
 * 事件沒帶或帶的不是數字就不留舊的（同後端 ToolStepCollector）。
 */
function withTimes(step: ToolStep, event: Record<string, unknown>): ToolStep {
  const { finishedAt: _finished, durationMs: _duration, ...rest } = step;
  const finished = event.finished_at;
  const duration = event.duration_ms;
  return {
    ...rest,
    ...(typeof finished === 'number' && Number.isInteger(finished) && finished >= 0 ? { finishedAt: finished } : {}),
    ...(typeof duration === 'number' && Number.isFinite(duration) && duration >= 0 ? { durationMs: duration } : {}),
  };
}

/**
 * 把一筆結構化串流事件套用到指定 assistant 節點（steps / progress）。
 * 防污染：目標節點不存在 → 原樹返回。
 * 註：skill_install_approval_request 不在此處理（不更新樹），由 registry 以回調分發。
 */
export function applyEventToTree(
  tree: TreeHistory,
  assistantMsgId: string,
  event: Record<string, unknown>,
): TreeHistory {
  const node = tree.messages[assistantMsgId];
  if (!node) return tree;

  if (event.type === 'touka_progress') {
    const newProgress = reduceProgress(node.progress, event);
    const next = {
      ...tree,
      messages: { ...tree.messages, [assistantMsgId]: { ...node, progress: newProgress } },
    };
    // 系統結束了這一輪（ADR-0372）：和 Touka 重開一樣標成停在一半，另外記原因
    return event.kind === GENERATION_FAILURE_KIND && isSystemEnd(event.error_type)
      ? markTurnEnded(next, assistantMsgId, event.error_type) : next;
  }

  // ADR-0322 PR 2b：小提示存在節點上（有上限），不進回覆文字
  if (event.type === TURN_NOTICE_EVENT) {
    const notice = parseTurnNoticeEvent(event);
    if (!notice) return tree;
    return { ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...node, notices: addNotice(node.notices ?? [], notice) } } };
  }

  // ADR-0341 PR 3：回合卡片（這一回合改了哪些檔），整份換掉
  if (event.type === TURN_FILES_EVENT) {
    const changedFiles = parseTurnFiles(event);
    if (!changedFiles) return tree;
    return { ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...node, [CHANGED_FILES_FIELD]: changedFiles } } };
  }

  if (event.type === ROUND_INTERRUPTED_EVENT) {
    const interruption = parseRoundInterruptedEvent(event);
    if (!interruption) return tree;
    const interruptions = [...(node.interruptions ?? []), interruption];
    return { ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...node, interruptions } } };
  }

  let newSteps: ToolStep[] = [...(node.steps || [])];
  // chat-readability A2：新的一步記下回覆到這時寫了多少字（畫面照它把文字和工具穿插）
  const textAt = typeof node.content === 'string' ? node.content.length : 0;
  if (event.type === 'tool_start') {
    // H3：若審批卡已為同一 call_id 建立步驟（awaiting_approval），核准後的
    // tool_start 就地升級為 running——不重複建行。
    const existing = newSteps.some(s => s.id === event.id);
    if (existing) {
      newSteps = newSteps.map(s =>
        s.id !== event.id
          ? s
          // 同一個編號先被擋下、後來真的開始（例如舊版群聊兩位 Gemini 成員都用 gcall_1）：那一步讓給後來的
          : s.blocked
            ? { id: s.id, tool: (event.tool as string) || '', args: event.args as unknown, status: 'running', textAt }
            : { ...s, status: 'running', args: (event.args as unknown) ?? s.args },
      );
    } else {
      newSteps.push({
        id: (event.id as string) || '',
        tool: (event.tool as string) || '',
        args: event.args as unknown,
        status: 'running',
        textAt,
      });
    }
  } else if (event.type === 'tool_approval_request') {
    // H3：統一審批卡（hitl-unification H2 broker）——以 call_id 建 awaiting 步驟；
    // 事件 id＝exec_id（approve/reject 解算鍵）掛進 approval 附載。
    const isolation = parseIsolation(event.isolation);
    const preview = parsePreview(event.preview);
    // 同一個編號先前被擋下的那一步讓給這張卡（同 tool_start）：在原位置換掉，和後端存的順序一樣
    const reused = newSteps.findIndex(s => s.blocked && s.id === event.call_id);
    const card: ToolStep = {
      id: (event.call_id as string) || '',
      tool: (event.tool as string) || '',
      args: event.args as unknown,
      status: 'awaiting_approval',
      textAt,
      approval: {
        execId: (event.id as string) || '',
        risk: event.risk as string | undefined,
        timeout: typeof event.timeout === 'number' ? event.timeout : undefined,
        // C4：等到你回來的卡（timeout 是 null）
        ...(event.waits_for_owner === true ? { waitsForOwner: true } : {}),
        // ADR-0246：只在有值時帶；非預期型別一律不顯示
        ...(typeof event.review_reason === 'string' ? { reviewReason: event.review_reason } : {}),
        // ADR-0355：只收已知的分類碼；其他一律當沒有碼（卡上寫中性的第一句）
        ...(isReviewCode(event.review_code) ? { reviewCode: event.review_code } : {}),
        ...(typeof event.hook_reason === 'string' ? { hookReason: event.hook_reason } : {}),
        ...(event.human_only === true ? { humanOnly: true } : {}),
        ...(isolation ? { isolation } : {}),
        ...(preview ? { preview } : {}),
      },
    };
    if (reused >= 0) newSteps[reused] = card;
    else newSteps.push(card);
  } else if (event.type === 'tool_approval_resolved') {
    // 解算（approved/rejected/timeout）：記進 approval.decision——卡片據此收斂；
    // 最終行狀態由後續 tool_start（核准）或 tool_result error（拒絕/逾時）決定。
    newSteps = newSteps.map(s =>
      s.id === event.call_id
        ? {
            ...s,
            approval: {
              ...s.approval,
              execId: (event.id as string) || s.approval?.execId || '',
              decision: event.decision as ToolStepApproval['decision'],
              // ack 只在這張卡等人按時有用，答完就不留
              ...(s.approval?.preview ? { preview: withoutAck(s.approval.preview) } : {}),
            },
          }
        : s,
    );
  } else if (event.type === 'mcp_interaction_request') {
    newSteps.push({
      id: (event.id as string) || '',
      tool: (event.tool as string) || '',
      args: null,
      status: 'awaiting_approval',
      textAt,
      interaction: {
        execId: (event.id as string) || '',
        kind: 'elicitation_form',
        message: (event.message as string) || '',
        schema: (event.schema as Record<string, unknown>) || {},
        timeout: event.timeout as number | undefined,
      },
    });
  } else if (event.type === 'mcp_interaction_resolved') {
    newSteps = newSteps.map(s =>
      s.id === event.id
        ? {
            ...s,
            status: event.decision === 'timeout' ? 'error' : 'success',
            interaction: s.interaction
              ? {
                  ...s.interaction,
                  decision: event.decision as
                    | 'accepted'
                    | 'declined'
                    | 'cancelled'
                    | 'timeout',
                }
              : undefined,
          }
        : s,
    );
  } else if (event.type === 'tool_result') {
    // chat-readability A2：沒有開始事件的結果（被擋下、叫了不存在的工具）也建成一步；失敗的標沒有執行
    const id = typeof event.id === 'string' ? event.id : '';
    if (id && !newSteps.some(s => s.id === id)) {
      newSteps.push({ id, tool: typeof event.tool === 'string' ? event.tool : '', args: {}, status: 'error',
        textAt, ...(event.status === 'error' ? { blocked: true } : {}) });
    }
    newSteps = newSteps.map(s => {
      if (s.id !== event.id) return s;
      // ADR-0319：工具紀錄寫「失敗（種類）」用；跟著這次的結果，事件沒帶就不留舊的
      const { errorClass: _previous, ...step } = notWaiting(s);
      return { ...withTimes(step, event), status: event.status === 'error' ? 'error' : 'success', result: event.result,
        ...(typeof event.error_class === 'string' ? { errorClass: event.error_class } : {}) };
    });
  } else if (event.type === 'tool_stream') {
    newSteps = newSteps.map(s =>
      s.id === event.id
        ? { ...s, result: (typeof s.result === 'string' ? s.result : '') + ((event.chunk as string) || '') }
        : s,
    );
  } else if (event.type === 'tool_waiting') {
    newSteps = newSteps.map(s =>
      s.id !== event.id || s.status !== 'running'
        ? s
        : { ...notWaiting(s), ...(event.waiting === true && { waitingAtHelper: true }) },
    );
  } else if (event.type === 'error') {
    newSteps = newSteps.map(s =>
      s.id === event.id ? { ...withTimes(notWaiting(s), event), status: 'error', result: event.message } : s,
    );
  } else {
    // 非樹更新類事件（如 skill_install_approval_request）：不動樹
    return tree;
  }

  return {
    ...tree,
    messages: { ...tree.messages, [assistantMsgId]: { ...node, steps: newSteps } },
  };
}

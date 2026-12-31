import type { ChatAttachment } from '@/lib/chat/attachment';
import type { Interjection, ReviewCode } from '@/lib/types';
import type { RoundInterruption } from '@/lib/chat/interjections';
import type { TurnNotice } from '@/lib/chat/turnNotices';

// iso-c2：審批卡上的隔離狀態。level 為 none 時 fallback 是人核准後的執行方式；
// 事件看不懂時一律成 level none、fallback null，卡片據此不讓核准（fail-closed）。
export type IsolationLevelName = 'none' | 'landlock' | 'executor';
export interface ToolStepIsolation {
  level: IsolationLevelName;
  fallback: 'executor' | 'landlock' | 'direct' | null;
  features: string[];                               // 生效的權利（tcp、signal…）
  reason?: string;                                  // 後端原因代碼
  reasonDetail?: string;                            // 原因細節（如 not_writable）
  expected?: IsolationLevelName;                    // 部署預期的層級（C2-2）
  net?: string;                                     // 降級去處那一層的網路設定問題
  blockPortsIssue?: string;                         // 封鎖埠擋不全（讀不到設定或溢位）
  localIssue?: string;                              // 讓降級只能「未隔離」的本機原因
  complete?: boolean;                               // false＝未隔離卡沒有完整顯示要執行的內容（C2-3）
}

// hitl-unification H3：統一審批卡（tool_approval_request/resolved 事件）的步驟附載。
// ADR-0317：小幫手核准前掃描到的清單。ack 只在卡片完整顯示時有，核准時送回；卡片答完就丟掉
export interface ToolStepPreview {
  text: string;
  complete: boolean;                                // 卡片放得下整份清單
  helperWindow: boolean;                            // 核准後小幫手還會在電腦上跳視窗
  ack?: string;
}

export interface ToolStepApproval {
  execId?: string;                                  // approve/reject 端點的解算鍵；後端存的步驟（心跳、SNS、ADR-0319）沒有
  risk?: string;                                    // read_only | safe | dangerous
  timeout?: number;                                 // 逾時秒數（倒數顯示用）
  waitsForOwner?: boolean;                          // 等到你回來、不倒數（C4）
  // 解算結果（含逾時自動拒；isolation_* 是核准沒算數的兩種隔離結果，approval_flow 的 verdict）
  // lapsed：改用沒人在場的規則而收回（ADR-0366）；card_stale：等待期間情況變了而作廢（C4）
  decision?: 'approved' | 'rejected' | 'cancelled' | 'timeout' | 'isolation_unacknowledged' | 'isolation_incomplete' | 'lapsed' | 'card_stale';
  reviewReason?: string;                            // Auto 審查員轉人的理由（ADR-0246）
  reviewCode?: ReviewCode;                          // 審查員分類碼：卡上第一句依它寫（ADR-0355）
  hookReason?: string;                              // 管理員設定的 hook 要人確認（可為空字串，ADR-0292）
  humanOnly?: boolean;                              // 只有人能核准（底線；審查員與 YOLO 不能放行）
  isolation?: ToolStepIsolation;                    // 事件沒帶就照舊顯示（iso-c2）
  preview?: ToolStepPreview;                        // 小幫手掃描到的清單（ADR-0317）
}

export interface ToolStepInteraction {
  execId: string;
  kind: 'elicitation_form';
  message: string;
  schema: Record<string, unknown>;
  timeout?: number;
  decision?: 'accepted' | 'declined' | 'cancelled' | 'timeout';
}

export interface ToolStep {
  id: string;
  tool: string;
  args: unknown;
  // awaiting_approval：H3 審批卡狀態——人類批准後由 tool_start 就地升級為 running
  status: 'awaiting_approval' | 'running' | 'success' | 'error';
  result?: unknown;
  /** tool_result 事件的 error_class（ADR-0319：組下一輪的工具紀錄用；舊資料沒有）。 */
  errorClass?: string;
  /**
   * chat-readability A2（舊資料沒有）：textAt＝這一步建立時回覆已經寫了多少字（UTF-16，和字串長度一樣），
   * 畫面照它把文字和工具穿插；finishedAt＝完成時間（epoch 毫秒）；durationMs＝耗時；
   * blocked＝沒有對應開始事件的失敗結果——被擋下、沒有執行。
   */
  textAt?: number;
  finishedAt?: number;
  durationMs?: number;
  blocked?: boolean;
  /** 這一輪停下時（Touka 重開 ADR-0364、系統結束 ADR-0372）這一步正在跑：可能做了，也可能沒做。 */
  resultUnknown?: boolean;
  /** 這一輪停下時這一步還在等核准（同上）：核准卡隨著結束、沒有執行。 */
  notRun?: boolean;
  /** 小幫手的視窗正在等人按（ADR-0353 PR 7b）；只給畫面看、不存檔，不等了就拿掉，不留 false。 */
  waitingAtHelper?: boolean;
  approval?: ToolStepApproval;
  interaction?: ToolStepInteraction;
}

// context 用量分解（ADR-0092 Phase B）：各類別 token 與占用百分比。
export interface ContextBreakdown {
  usage_pct: number;                 // input_tokens / 模型 window（封頂 100）
  window: number;                    // 模型 context window（token）
  total_tokens: number;              // 本回合輸入 token（authoritative）
  breakdown: Record<string, number>; // 類別（persona/capabilities/tools/conversation…）→ token 數
}

// 結構化進度（touka_progress）：Agent 複數行動的可觀察狀態，依 kind 收斂。
export interface AgentProgress {
  kind: string;            // react_slots | repair | group | creation_stage | tool_retry | token_usage | review_usage | turn_spend | compaction | provider_wait | generation_failure
  current?: number;
  total?: number;
  attempt?: number;
  max?: number;
  index?: number;
  agent?: string;
  stage?: string;
  status?: string;
  tool?: string;
  target_kind?: string;
  cost?: number;
  cap?: number | null;             // turn_spend：這一輪的上限（美元）；關掉是 null
  estimated?: boolean;             // turn_spend：有任何一筆的價格是估的
  usage_pct?: number;              // ADR-0092 Phase B：context window 占用百分比
  context_breakdown?: ContextBreakdown; // 分類別 token 分解（Claude 路徑提供）
  error_type?: string;             // generation_failure：失敗類型
  state?: string;                  // compaction：running | done | failed（ADR-0369）；provider_wait：waiting | done
  deadline?: number;               // provider_wait：等到什麼時候（本機時鐘，前端加的；ADR-0373）
}

// 以 kind 為鍵的進度表（每種機制只保留最新狀態）。
export type ProgressMap = Record<string, AgentProgress>;

export interface MessageNode {
  id: string;
  parentId: string | null;
  childrenIds: string[];
  role: "user" | "assistant" | "system";
  content: string;
  /** 後端寫入的發言者名稱；心跳補的「請繼續」是 user 角色、name 為 SYSTEM_SPEAKER（lib/chat/messageNavigation.ts）。 */
  name?: string;
  model?: string;
  createdAt?: number;
  /** 訊息實際時間（毫秒）：使用者訊息在送出時、助理回覆在完成時由前端蓋；
   *  後端寫的節點（心跳等）也用這個欄位。已有的值寫回時一律保留；匯入舊檔可能是秒。 */
  timestamp?: number;
  attachment?: ChatAttachment;
  steps?: ToolStep[];
  progress?: ProgressMap;
  /** ADR-0152 思考分頻：SSE delta.reasoning_content 的累積思考內容。
   *  隨樹進 session 持久化（後端 MessageNode extra:allow 原樣收存），
   *  MessageItem 以摺疊區塊顯示（預設收合）。 */
  thinking?: string;
  /** 使用者訊息不是打字送出的：點成品框送出（'touch'），或按「繼續」時伺服器寫的提示（'continue'，ADR-0367）。後端原樣收存，那一輪的審查不放寬；
   *  重新產生、編輯重送時照抄。打字送出的沒有這個欄位。 */
  origin?: 'touch' | 'continue';
  /** 靈魂原本寫的（使用者就地改過這則回覆）：只給畫面點開看，不送給模型；中間改過幾次不留。 */
  replacedContent?: string;
  /** ADR-0249：這一回合中的插話；不算回合，已送達的（第 N 步）組歷史時加成標註，`undelivered` 的不送（靈魂自己去讀那一則時才看得到）。 */
  interjections?: Interjection[];
  /** ADR-0249 第 4b 段：這一回合被 Ctrl+Enter 打斷的那幾輪（第 N 步）。 */
  interruptions?: RoundInterruption[];
  /** ADR-0292：串流以錯誤結束；畫面標「這一輪回覆失敗」，組歷史時加記號（ADR-0318；後端原樣收存）。 */
  generationFailed?: boolean;
  /** ADR-0364：這一輪被 Touka 重開打斷，重開時由後端合併回來（同時有 generationFailed）；畫面在那則上方標示、可以按「繼續」（InterruptedTurnNotice，ADR-0367）。 */
  interrupted?: boolean;
  /** ADR-0372：系統結束這一輪的原因（interruptedTurn.ts 的 SYSTEM_ENDS，同時有 interrupted）；Touka 重開打斷的沒有。 */
  endedBy?: string;
  /** 後端存的步驟太多時，沒記下的步數。 */
  stepsDropped?: number;
  /** ADR-0318：這一輪被停止；畫面寫「這一則停在這裡」，組歷史時加記號（後端原樣收存）。 */
  generationStopped?: boolean;
  /** ADR-0322：SNS 回覆送不出去（後端寫入）；畫面標「沒有完整送到」，組歷史時加記號。 */
  deliveryFailed?: boolean;
  /** ADR-0322：送不出去的平台代號（discord、telegram…）；只用來對到固定名稱。 */
  deliveryPlatform?: string;
  /** ADR-0322 PR 2b：這一輪的小提示（工具計時、攔截、中斷、警告）；只給畫面看，不送給模型。 */
  notices?: TurnNotice[];
  /** ADR-0341 PR 3：這一回合改了哪些檔（回合卡片）；只給畫面看，不送給模型。顯示前照 parseTurnFiles 讀。 */
  changedFiles?: unknown;
}

export interface TreeHistory {
  messages: Record<string, MessageNode>;
  currentId: string | null;
}

export const getLinearMessages = (hist: TreeHistory): MessageNode[] => {
  if (!hist || !hist.currentId || !hist.messages) return [];
  const linear: MessageNode[] = [];
  // 環路防禦：記錄已訪節點，遇到損毀樹（parent/children 形成迴圈）時安全中止，避免無限迴圈卡死 UI。
  const visited = new Set<string>();

  // 1. 向上尋找所有祖先 (到 Root)
  let currUp: string | null = hist.currentId;
  while (currUp && hist.messages[currUp]) {
    if (visited.has(currUp)) break; // parent 鏈成環 → 中止
    visited.add(currUp);
    linear.unshift(hist.messages[currUp]);
    currUp = hist.messages[currUp].parentId;
  }

  // 2. 向下尋找預設路徑 (到 Leaf)
  let currDown: string | null = hist.currentId;
  // currentId 已於上行加入 visited，故此處檢查「下一個」子節點以防環路（檢查 currDown 會誤砍正常路徑）。
  while (currDown && hist.messages[currDown]?.childrenIds?.length > 0) {
    const nextId: string = hist.messages[currDown].childrenIds[0];
    if (visited.has(nextId)) break; // children 鏈指回已訪節點 → 中止
    const nextMsg = hist.messages[nextId];
    if (nextMsg) {
      visited.add(nextId);
      linear.push(nextMsg);
      currDown = nextId;
    } else {
      break;
    }
  }

  return linear;
};

/**
 * 畫面上的最後一則：下一則接在它後面。`currentId` 不一定是它——刪掉重新產生的回覆、切到中間的分支後，
 * `currentId` 停在有子節點的那一則，畫面卻照預設路徑顯示到底；照它接會讓看得到的回覆從對話裡消失。
 */
export const lastVisibleId = (hist: TreeHistory): string | null => getLinearMessages(hist).at(-1)?.id ?? null;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export const migrateFlatToTree = (flatOrTree: any): TreeHistory => {
  if (!flatOrTree) return { messages: {}, currentId: null };
  
  // 如果已經是樹狀結構且包含 messages 物件
  if (!Array.isArray(flatOrTree) && typeof flatOrTree === 'object') {
    const rawMessages = flatOrTree.messages || flatOrTree;
    const currentId = flatOrTree.currentId || null;

    // 如果內部 messages 是字典格式 (Open WebUI 格式)
    if (typeof rawMessages === 'object' && !Array.isArray(rawMessages)) {
      const history: Record<string, MessageNode> = {};
      const keys = Object.keys(rawMessages);
      
      keys.forEach(id => {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const msg: any = rawMessages[id];
        history[id] = {
          ...msg,
          id, // 一律用編號本身：節點自己寫的 id 可能指到別則（ADR-0357）
          parentId: msg.parentId || null,
          childrenIds: [...(msg.childrenIds || [])] // 下面會補，不能動到傳進來的：存檔差異拿它當底（ADR-0387）
        };
      });

      // 再次確保 childrenIds 雙向關聯正確 (有些匯出檔只有 parentId)
      keys.forEach(id => {
        const msg = history[id];
        if (msg.parentId && history[msg.parentId]) {
          if (!history[msg.parentId].childrenIds.includes(id)) {
            history[msg.parentId].childrenIds.push(id);
          }
        }
      });

      let finalCurrentId = currentId;
      if (!finalCurrentId && keys.length > 0) {
        // 找到沒有子節點的最後一個作為預設
        const leaf = keys.reverse().find(k => history[k].childrenIds.length === 0);
        finalCurrentId = leaf || keys[0];
      }

      return { ...(flatOrTree.messages ? flatOrTree : {}), messages: history, currentId: finalCurrentId };
    }
  }

  // 處理扁平陣列格式
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const messagesArray: any[] = Array.isArray(flatOrTree) ? flatOrTree : [];
  const history: Record<string, MessageNode> = {};

  // 1. 先為所有沒有 id 的訊息生成 id，並建立映射
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const processedArray = messagesArray.map((msg: any) => {
    return {
      ...msg,
      id: msg.id || crypto.randomUUID()
    };
  });

  // 2. 遍歷並建立 parentId (如果原本就沒有 parentId)
  for (let i = 0; i < processedArray.length; i++) {
    const msg = processedArray[i];
    const parentId = msg.parentId || (i > 0 ? processedArray[i - 1].id : null);
    history[msg.id] = {
      ...msg,
      parentId,
      childrenIds: []
    };
  }

  // 3. 建立 childrenIds 雙向連結
  Object.keys(history).forEach(id => {
    const msg = history[id];
    if (msg.parentId && history[msg.parentId]) {
      if (!history[msg.parentId].childrenIds.includes(id)) {
        history[msg.parentId].childrenIds.push(id);
      }
    }
  });

  // 4. 計算 leafNodes 與 currentId
  const leafNodes = Object.keys(history).filter(id => history[id].childrenIds.length === 0);
  let currentId: string | null = null;
  if (leafNodes.length > 0) {
    currentId = leafNodes[leafNodes.length - 1];
  } else if (processedArray.length > 0) {
    currentId = processedArray[processedArray.length - 1].id;
  }

  return { messages: history, currentId };
};

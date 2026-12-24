/**
 * 還沒做完就停下的那一輪——Touka 重開（ADR-0364），或系統結束（到了一輪的上限等，ADR-0372）——與「繼續」（ADR-0367）：
 * 畫面要判斷的部分（純函式）。
 *
 * `canContinue` 和後端 ToukaProxy/src/utils/interrupted_turn.py 的 `continuable` 相同；`isContinuePrompt`
 * 比後端的 `is_continue_prompt` 寬（不比對提示的字），只管畫面怎麼畫。伺服器在交易裡再驗一次，
 * 這裡只決定按鈕要不要出現、提示那則怎麼畫。
 */
import { lastVisibleId, type MessageNode, type ToolStep, type TreeHistory } from '@/lib/tree_history';
import { GROUP_CHAT_ID, SYSTEM_SPEAKER } from './messageNavigation';

/** 雙端常數：後端 interrupted_turn.py 的 CONTINUE_ORIGIN（tests/unit/test_system_speaker_contract.py 核對）。 */
export const CONTINUE_ORIGIN = "continue";

/** 到了一輪的上限（ADR-0372），或廠商忙線、額度用完（ADR-0373）：後端 progress_events.py 的同名常數。 */
const TURN_LIMIT_ENDS = ['turn_time_limit', 'turn_spend_cap', 'turn_buffer_full', 'turn_provider_busy', 'turn_provider_quota'] as const;
/** 系統結束一輪的原因（節點 `endedBy` 的值；後端同名常數）：到了上限，或開這一輪的人被停用、登出。 */
export const SYSTEM_ENDS = [...TURN_LIMIT_ENDS, 'turn_signed_out'] as const;
export type SystemEnd = (typeof SYSTEM_ENDS)[number];

export const isSystemEnd = (value: unknown): value is SystemEnd => (SYSTEM_ENDS as readonly unknown[]).includes(value);

/** 一輪停下時的一個步驟；和後端 interrupted_turn.py 的 `_marked_step` 相同（共用黃金案例 turnEndedSteps.golden.json）。 */
export function endedStep(step: ToolStep): ToolStep {
  const awaiting = step.status === 'awaiting_approval';
  if (step.status === 'running' || (awaiting && step.approval?.decision === 'approved')) {
    return { ...step, status: 'running', resultUnknown: true };
  }
  return awaiting ? { ...step, notRun: true } : step;
}

/** 這一頁先斷了線、那一輪後來才停：中間批准過沒有、做完沒有都不知道，沒做完的都算結果不明（被拒絕、已經標過的照舊）。 */
export const lostTrackStep = (step: ToolStep): ToolStep =>
  endedStep(step.status === 'awaiting_approval' && !step.approval?.decision && !step.notRun ? { ...step, status: 'running' } : step);

/** 系統結束了這一輪：在那則回覆記下原因與沒做完的步驟。這份之後會整份蓋掉後端存的，所以標法要一樣。 */
export function markTurnEnded(tree: TreeHistory, id: string, endedBy: SystemEnd): TreeHistory {
  const node = tree.messages[id];
  if (!node) return tree;
  return { ...tree, messages: { ...tree.messages, [id]: {
    ...node, interrupted: true, endedBy, ...(node.steps && { steps: node.steps.map(endedStep) }),
  } } };
}

const hasNodeUnder = (tree: TreeHistory, id: string): boolean =>
  !!tree.messages[id]?.childrenIds?.length || Object.values(tree.messages).some(node => node.parentId === id);

/** 這則可以按「繼續」：目前位置就是它、是被打斷的回覆、底下沒有任何節點、不是群聊寫的。 */
export function canContinue(tree: TreeHistory, id: string): boolean {
  const node = tree.messages[id];
  return tree.currentId === id && node?.role === 'assistant' && node.interrupted === true
    && (node.name ?? '').toLowerCase() !== GROUP_CHAT_ID.toLowerCase() && !hasNodeUnder(tree, id);
}

/**
 * 伺服器寫的「繼續」提示：接在被打斷的回覆底下；編輯重送會照抄 origin 但不帶發言者，所以兩個都要看。
 * 不比對字（後端比），只管畫面：一則不在被打斷那則底下的，照一般泡泡畫。
 */
export function isContinuePrompt(tree: TreeHistory, id: string): boolean {
  const node: MessageNode | undefined = tree.messages[id];
  const parent = node?.parentId ? tree.messages[node.parentId] : undefined;
  return node?.role === 'user' && node.origin === CONTINUE_ORIGIN && node.name === SYSTEM_SPEAKER
    && parent?.role === 'assistant' && parent.interrupted === true;
}

/** 提示接好了、那一輪卻沒開始（第二步沒送成）：目前位置是提示那則，底下沒有東西。 */
export function danglingContinue(tree: TreeHistory): boolean {
  const id = tree.currentId;
  return !!id && isContinuePrompt(tree, id) && !hasNodeUnder(tree, id);
}

/** 直接打字時接在哪：提示懸空時接在被打斷那則底下（不出現兩則 user 連著），否則照舊。 */
export function typedParentOf(tree: TreeHistory): string | null {
  return danglingContinue(tree) ? tree.messages[tree.currentId as string].parentId : lastVisibleId(tree);
}

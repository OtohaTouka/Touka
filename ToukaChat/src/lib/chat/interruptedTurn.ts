/**
 * 被 Touka 重開打斷的那一輪（ADR-0364）與「繼續」（ADR-0367）：畫面要判斷的部分（純函式）。
 *
 * `canContinue` 和後端 ToukaProxy/src/utils/interrupted_turn.py 的 `continuable` 相同；`isContinuePrompt`
 * 比後端的 `is_continue_prompt` 寬（不比對提示的字），只管畫面怎麼畫。伺服器在交易裡再驗一次，
 * 這裡只決定按鈕要不要出現、提示那則怎麼畫。
 */
import { lastVisibleId, type MessageNode, type TreeHistory } from '@/lib/tree_history';
import { GROUP_CHAT_ID, SYSTEM_SPEAKER } from './messageNavigation';

/** 雙端常數：後端 interrupted_turn.py 的 CONTINUE_ORIGIN（tests/unit/test_system_speaker_contract.py 核對）。 */
export const CONTINUE_ORIGIN = "continue";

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

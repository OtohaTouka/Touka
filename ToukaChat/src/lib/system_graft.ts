import type { Session } from './types';
import type { MessageNode } from './tree_history';
import { CONTINUE_ORIGIN } from './chat/interruptedTurn';
import { SYSTEM_SPEAKER } from './chat/messageNavigation';
import { matchesSessionContent } from './session_persistence';
import { treeOf, unlinked } from './trim_graft';

/** 雙端常數：後端 user_intent.py 的 HEARTBEAT_INIT_PREFIX（tests/unit/test_system_speaker_contract.py 核對）。 */
const HEARTBEAT_PROMPT_PREFIX = '【目前系統時間：';

/** 系統寫進對話的提示（心跳的初始提示沒有名字，只能看開頭）；「繼續」是人按的，不算。 */
const isSystemPrompt = (node?: MessageNode) => node?.role === 'user' && node.origin !== CONTINUE_ORIGIN &&
  (node.name === SYSTEM_SPEAKER || node.content.startsWith(HEARTBEAT_PROMPT_PREFIX));

/** 心跳寫的：系統提示，或靈魂對它的回覆。 */
const fromHeartbeat = (node: MessageNode, all: Record<string, MessageNode>) =>
  isSystemPrompt(node) || (node.role === 'assistant' && isSystemPrompt(all[node.parentId ?? '']));

/** 心跳寫的那則裡有人的字：回覆被改寫、途中插了話、回答了它的問題或填了表單，或提示被改過重送（開頭沒變，同一處就有兩則提示）。 */
const hasHumanWords = (node: MessageNode, all: Record<string, MessageNode>) =>
  node.replacedContent != null || !!node.interjections?.length || !!node.steps?.some(step => step.tool === 'ask_user' || step.interaction) ||
  (isSystemPrompt(node) && Object.values(all).some(other => other.id !== node.id && other.parentId === node.parentId && isSystemPrompt(other)));

/** 存檔比 `base` 多了心跳以外的內容（有人說話、改了原本就有的、換了靈魂），或看不出來：刪除前要先說（ADR-0390）。 */
export function someoneSpoke(stored: Session, base: Session): boolean {
  try {
    const [now, old] = [stored, base].map(session => treeOf(session).messages);
    const seen = Object.keys(old);
    // 看過的一則都不剩：中間說過的話也可能一起被剪掉了，看不出來
    return (stored.agent_id ?? null) !== (base.agent_id ?? null) || (seen.length > 0 && !seen.some(id => now[id])) ||
      !Object.values(now).every(node => old[node.id] ? unlinked(old[node.id]) === unlinked(node)
        : fromHeartbeat(node, now) && !hasHumanWords(node, now));
  } catch {
    return true;
  }
}

/** 心跳開的技能、連上的 MCP 伺服器接在原本的後面：`stored` 比 `base` 多的那幾個也放進 `session`。 */
const withOpened = (session: Session, base: Session, stored: Session): Session => ({ ...session,
  ...Object.fromEntries((['active_skills', 'active_mcp_servers'] as const).flatMap(key => {
    const more = stored[key]?.slice(base[key]?.length ?? 0) ?? [];
    return more.length ? [[key, [...new Set([...(session[key] ?? []), ...more])]]] : [];
  })) });

/**
 * 存檔因版本舊被擋，而多出來的只有系統提示和靈魂對它的回覆（心跳寫的）時，以存檔為底，
 * 把這一頁新說的話接上去（ADR-0393）。其他情形、或樹讀不懂就回 null，照舊提示。
 *
 * 其他欄位都要一樣，只有開著的技能、連上的 MCP 伺服器可以多（一則都沒多、只多了這兩種也算）；多的留著。
 * 只搬人說的話：回覆要留在它的問題下面，那個問題還是存檔的最後一則才接。改內容、刪訊息、切換版本不接。
 */
export function graftOverSystem(stored: Session, base: Session, local: Session): Session | null {
  try {
    return graft(stored, base, local);
  } catch {
    return null;
  }
}

function graft(stored: Session, base: Session, local: Session): Session | null {
  const [theirs, before, mine] = [stored, base, local].map(treeOf);
  const [kept, old, now] = [theirs, before, mine].map(tree => tree.messages);
  const rest = { ...base, messages: undefined, updatedAt: undefined } as unknown as Session;
  const opened = withOpened(rest, base, stored);
  const extra = Object.values(kept).filter(node => !old[node.id]);
  if ((!extra.length && matchesSessionContent(opened, rest)) || !matchesSessionContent(opened, stored) ||
    !extra.every(node => fromHeartbeat(node, kept))) return null;
  // 往上跳過多出來的那幾則：原本的每一則都還在、內容與上一則都沒變，兩邊都是
  const above = (id: string | null): string | null => {
    for (let left = extra.length; id && !old[id] && left > 0; left -= 1) id = kept[id].parentId;
    return id;
  };
  if (!Object.values(old).every(node => unlinked(kept[node.id]) === unlinked(node) && above(kept[node.id].parentId) === node.parentId &&
    unlinked(now[node.id]) === unlinked(node) && now[node.id].parentId === node.parentId)) return null;

  const added = Object.values(now).filter(node => !old[node.id]);
  const first = added.filter(node => !node.parentId || old[node.parentId]);
  const regenerates = mine.currentId !== before.currentId && now[mine.currentId ?? '']?.role === 'user';
  if (first.length ? first.some(node => node.role !== 'user' && node.parentId !== theirs.currentId) : !regenerates) return null;
  const messages = { ...kept, ...Object.fromEntries(added.map(node => [node.id, node])) };
  const wasLast = above(theirs.currentId);
  for (const node of first) {
    if (node.parentId === wasLast) node.parentId = theirs.currentId; // 接在較早地方的不動，兩支都留
    if (node.parentId) messages[node.parentId].childrenIds.push(node.id);
  }
  return withOpened({ ...local, messages: { messages, currentId: mine.currentId } }, base, stored);
}

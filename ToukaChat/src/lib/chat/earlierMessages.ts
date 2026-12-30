/**
 * 家對話剪掉的部分，往上滑還看得到（ADR-0302 修訂）：較早的那幾則怎麼接在對話上面（純函式）。
 *
 * 較早的只在畫面上：不進 `history`，所以不存檔、不送給模型、不算用量與回合數。
 */
import { endedStep } from '@/lib/chat/interruptedTurn';
import { getLinearMessages, type MessageNode, type TreeHistory } from '@/lib/tree_history';
import type { EarlierMessage, EarlierMessagesResponse } from '@/lib/types';

/** 清單第一則的索引從這裡往下減：上面多了幾則就減幾則，Virtuoso 才知道原本那幾則沒有動。 */
const FIRST_ITEM_INDEX = 1_000_000;

export interface PastMessage {
  node: MessageNode;
  /** false＝以前的版本存的，可能只留下文字。 */
  whole: boolean;
}

/** 開著的那段家對話，加上它上面已經拿到的。 */
export interface HomeView {
  /** 空字串＝現在開著的不是家，不問也不接。 */
  sessionId: string;
  /** 上一次畫出來的對話；和新的比，才知道有沒有被剪。 */
  tree: TreeHistory;
  /** 由舊到新，最後一則緊接在對話的第一則上面。 */
  earlier: PastMessage[];
  /** 上一頁最舊的那則，下一頁從它問起；還沒問過是 undefined。 */
  cursor?: string;
  more: boolean;
  failed: boolean;
  /** 往上拿到幾則，給讀屏說。 */
  loaded: number;
  /** 換對話也不歸零：歸零時清單會整片空白。 */
  firstItemIndex: number;
  /** 變了就捲到最底（人往上捲了就不動）：則數和最後一則都換了，或從頭來過。 */
  scrollKey: number;
  /** 打開或從頭來過幾次：變了就當成剛打開，人往上捲了也捲到最底。 */
  opened: number;
}

export function openHomeView(sessionId: string, tree: TreeHistory, previous?: HomeView): HomeView {
  return {
    sessionId, tree, earlier: [], cursor: undefined, more: sessionId !== '', failed: false, loaded: 0,
    firstItemIndex: previous?.firstItemIndex ?? FIRST_ITEM_INDEX,
    scrollKey: (previous?.scrollKey ?? 0) + 1,
    opened: (previous?.opened ?? 0) + 1,
  };
}

/** 停下來的樣子：不會有能按的核准卡或一直轉的步驟。 */
const settled = ({ node, whole }: PastMessage): PastMessage => (
  { node: node.steps ? { ...node, steps: node.steps.map(endedStep) } : node, whole }
);

/** 對話換成新的內容，可能剛好被剪過。 */
export function followTree(view: HomeView, tree: TreeHistory): HomeView {
  const [before, now] = [getLinearMessages(view.tree), getLinearMessages(tree)];
  const grew = before.length !== now.length && before.at(-1)?.id !== now.at(-1)?.id;
  const next = { ...view, tree, scrollKey: view.scrollKey + (grew ? 1 : 0) };
  const [oldFirst, first] = [before[0]?.id, now[0]?.id];
  if (!oldFirst || !first || oldFirst === first) return next;
  if (tree.messages[oldFirst]) {
    // 沒有剪（改寫第一則），或剪掉的又整份寫回來：同一則只留對話裡的
    return { ...next, earlier: view.earlier.filter(({ node }) => !tree.messages[node.id]) };
  }
  const shown = [...view.earlier, ...before.map(node => ({ node, whole: true }))];
  const cut = shown.findIndex(({ node }) => node.id === first);
  // 中間剪了不只一次，新的第一則畫面上沒有：硬接會無聲少一段，從現在的第一則重新往上拿
  if (cut < 0) return openHomeView(view.sessionId, tree, view);
  return { ...next, earlier: shown.slice(0, cut).map(settled) };
}

/** 下一頁從哪一則問起；對話還是空的就沒得問。 */
export function askFrom({ cursor, earlier, tree }: HomeView): string | undefined {
  return cursor ?? earlier[0]?.node.id ?? getLinearMessages(tree)[0]?.id;
}

/** 收進一頁。已經在對話裡或已經拿過的略過；整頁都是也照樣往更舊的問，不會停在這裡。 */
export function addPage(view: HomeView, { messages, more }: EarlierMessagesResponse): HomeView {
  const have = new Set([...Object.keys(view.tree.messages), ...view.earlier.map(({ node }) => node.id)]);
  const page = messages.map(({ node, whole }: EarlierMessage) => ({ node: node as unknown as MessageNode, whole }));
  const fresh = page.filter(({ node }) => !have.has(node.id)).map(settled);
  return {
    ...view, earlier: [...fresh, ...view.earlier], cursor: page[0]?.node.id ?? view.cursor,
    more: more && page.length > 0, loaded: view.loaded + fresh.length,
    firstItemIndex: view.firstItemIndex - fresh.length,
  };
}

/**
 * 只給顯示的樹：把較早的接到對話的根上面。畫一則訊息要看它的上一則與下一則（「繼續」那行小字、
 * 分支切換），沒有這份就認不出來。不存、不送；沒有較早的就是原本那份。
 */
export function displayTree({ tree, earlier }: Pick<HomeView, 'tree' | 'earlier'>): TreeHistory {
  const last = earlier.at(-1)?.node.id;
  if (!last) return tree;
  const messages = { ...tree.messages };
  const roots = Object.values(messages).filter(node => !node.parentId || !messages[node.parentId]);
  earlier.forEach(({ node }, index) => {
    const below = earlier.slice(index + 1, index + 2).map(item => item.node.id);
    messages[node.id] = { ...node, parentId: earlier[index - 1]?.node.id ?? null, childrenIds: below };
  });
  roots.forEach(node => { messages[node.id] = { ...node, parentId: last }; });
  messages[last].childrenIds = roots.filter(node => node.role === 'user').map(node => node.id);
  return { ...tree, messages };
}

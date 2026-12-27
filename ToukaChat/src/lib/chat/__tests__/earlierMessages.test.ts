/**
 * 家對話剪掉的部分在畫面上怎麼接（ADR-0302 修訂）：開著的對話剛好被剪的三種情況、收進一頁、只給顯示的樹。
 */
import { describe, expect, it } from 'vitest';
import { isContinuePrompt } from '@/lib/chat/interruptedTurn';
import { getLinearMessages, type MessageNode, type ToolStep, type TreeHistory } from '@/lib/tree_history';
import type { EarlierMessage } from '@/lib/types';
import {
  addPage, askFrom, displayTree, followTree, openHomeView, type HomeView, type PastMessage,
} from '../earlierMessages';

type Extra = Partial<MessageNode>;
const ids = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => `n${from + i}`);
const roleOf = (id: string) => (Number(id.replace(/\D/g, '')) % 2 === 0 ? 'user' : 'assistant');

/** 一條主幹；`more` 補上個別節點的欄位。 */
function chain(names: string[], more: Record<string, Extra> = {}): TreeHistory {
  const messages: Record<string, MessageNode> = {};
  names.forEach((id, i) => {
    messages[id] = {
      id, role: roleOf(id), content: `text ${id}`, parentId: names[i - 1] ?? null,
      childrenIds: names[i + 1] ? [names[i + 1]] : [], ...more[id],
    };
  });
  return { messages, currentId: names.at(-1) ?? null };
}
/** 在 `above` 底下多一條沒走的分支；`currentId` 不變。 */
function fork(tree: TreeHistory, above: string, branch: string[]): TreeHistory {
  const parent = tree.messages[above];
  const { messages } = chain(branch);
  messages[branch[0]].parentId = above;
  const forked = { ...parent, childrenIds: [...parent.childrenIds, branch[0]] };
  return { ...tree, messages: { ...tree.messages, [above]: forked, ...messages } };
}
const page = (names: string[], more: boolean, whole = true): { messages: EarlierMessage[]; more: boolean } => ({
  messages: names.map(id => ({ node: { id, role: roleOf(id), content: `old ${id}` }, whole })), more,
});
const names = (past: PastMessage[]) => past.map(item => item.node.id);
/** 畫面上由上到下看到的。 */
const shown = (view: HomeView) => [...names(view.earlier), ...getLinearMessages(view.tree).map(node => node.id)];

describe('開著的對話剛好被剪', () => {
  it('新的第一則本來就在畫面上：前面那幾則移到較早的，索引不變、不捲動', () => {
    const before = openHomeView('s', chain(ids(0, 9)));
    const after = followTree(before, chain(ids(6, 9)));
    expect(names(after.earlier)).toEqual(ids(0, 5));
    expect(shown(after)).toEqual(ids(0, 9));
    expect(after.firstItemIndex).toBe(before.firstItemIndex);
    expect(after.scrollKey).toBe(before.scrollKey);
    expect(after.earlier.every(item => item.whole)).toBe(true);
  });

  it('載過一頁之後連剪兩次：一則不少、順序對', () => {
    let view = addPage(openHomeView('s', chain(ids(4, 12))), page(ids(0, 3), true));
    view = followTree(view, chain(ids(8, 14)));
    view = followTree(view, chain(ids(12, 16)));
    expect(shown(view)).toEqual(ids(0, 16));
    expect(askFrom(view)).toBe('n0');
  });

  it('只留下文字的那幾則，剪過之後還是記成只留下文字；剛剪下來的是完整的', () => {
    const before = addPage(openHomeView('s', chain(ids(4, 9))), page(ids(2, 3), true, false));
    const after = followTree(before, chain(ids(6, 9)));
    expect(after.earlier.map(item => [item.node.id, item.whole])).toEqual(
      [['n2', false], ['n3', false], ['n4', true], ['n5', true]],
    );
  });

  it('剪的時候剛好多了新的一輪：新的接在後面、捲到最底', () => {
    const before = openHomeView('s', chain(ids(0, 9)));
    const after = followTree(before, chain(ids(6, 11)));
    expect(shown(after)).toEqual(ids(0, 11));
    expect(after.scrollKey).not.toBe(before.scrollKey);
  });

  it('舊的第一則還在對話裡（改寫第一則）：不動', () => {
    const before = addPage(openHomeView('s', chain(ids(4, 7))), page(ids(2, 3), true));
    const edited = chain(ids(4, 7));
    edited.messages.x4 = { id: 'x4', role: 'user', content: 'edited', parentId: null, childrenIds: [] };
    const after = followTree(before, { ...edited, currentId: 'x4' });
    expect(names(after.earlier)).toEqual(['n2', 'n3']);
    expect(shown(after)).toEqual(['n2', 'n3', 'x4']);
  });

  it('中間剪了兩次以上，新的第一則畫面上沒有：清掉、從現在的第一則重新往上拿、捲到最底', () => {
    const before = addPage(openHomeView('s', chain(ids(4, 9))), page(ids(0, 3), false));
    const after = followTree(before, chain(ids(20, 25)));
    expect(after.earlier).toEqual([]);
    expect(after.more).toBe(true); // 之前記下「沒有了」的是另一段的
    expect(askFrom(after)).toBe('n20');
    expect(after.scrollKey).not.toBe(before.scrollKey);
    expect(after.firstItemIndex).toBe(before.firstItemIndex); // 不歸零：歸零會整片空白
    expect(after.loaded).toBe(0);
  });

  it('留下的樹帶著沒走的分支：往上接的只有畫面上那條線，留下的版本照樣切得過去', () => {
    const before = openHomeView('s', fork(fork(chain(ids(0, 9)), 'n2', ['x3', 'x4']), 'n8', ['y9']));
    const after = followTree(before, fork(chain(ids(6, 9)), 'n8', ['y9']));
    expect(names(after.earlier)).toEqual(ids(0, 5));
    expect(shown(after)).toEqual(ids(0, 9));
    const { messages } = displayTree(after);
    expect(Object.keys(messages).sort()).toEqual([...ids(0, 9), 'y9'].sort()); // 剪掉的分支 x3、x4 不在
    expect(messages.n2.childrenIds).toEqual(['n3']);
    expect(messages.n8.childrenIds).toEqual(['n9', 'y9']);
    const switched = followTree(after, { ...after.tree, currentId: 'y9' });
    expect(shown(switched)).toEqual([...ids(0, 8), 'y9']);
    expect(switched.earlier).toEqual(after.earlier);
  });

  it('新的第一則在手上的樹裡，但不在目前顯示的那條線上：清掉重新往上拿，不硬接', () => {
    // 這一頁停在 x 那條，別的分頁走 n 那條，然後剪了
    const before = openHomeView('s', { ...fork(chain(ids(0, 9)), 'n2', ['x3', 'x4']), currentId: 'x4' });
    expect(shown(before)).toEqual(['n0', 'n1', 'n2', 'x3', 'x4']);
    expect(before.tree.messages.n6).toBeDefined();
    const after = followTree(before, chain(ids(6, 9)));
    expect(after.earlier).toEqual([]);
    expect(after.more).toBe(true);
    expect(askFrom(after)).toBe('n6');
  });

  it('存檔整份寫回來（撤銷剪裁）：同一則只留對話裡的，不出現兩次', () => {
    const trimmed = followTree(openHomeView('s', chain(ids(0, 9))), chain(ids(6, 9)));
    const back = followTree(trimmed, chain(ids(0, 9)));
    expect(back.earlier).toEqual([]);
    expect(shown(back)).toEqual(ids(0, 9));
  });

  it('對話還沒讀到就先空著：讀到之後從第一則開始', () => {
    const view = followTree(openHomeView('s', { messages: {}, currentId: null }), chain(ids(6, 9)));
    expect(view.earlier).toEqual([]);
    expect(askFrom(view)).toBe('n6');
  });

  it('剪掉的那幾則用畫面上最後的內容，不是剛打開時的', () => {
    let view = openHomeView('s', chain(ids(0, 5)));
    view = followTree(view, chain(ids(0, 5), { n1: { content: 'edited in place' } }));
    view = followTree(view, chain(ids(2, 5)));
    expect(view.earlier.map(item => item.node.content)).toEqual(['text n0', 'edited in place']);
  });

  it('則數沒變或最後一則沒換就不捲（換分支、中間插進一則）', () => {
    const before = openHomeView('s', chain(ids(0, 5)));
    const switched = followTree(before, chain([...ids(0, 4), 'x5']));
    expect(switched.scrollKey).toBe(before.scrollKey);
    const inserted = followTree(before, chain(['n0', 'n1', 'x9', ...ids(2, 5)]));
    expect(inserted.scrollKey).toBe(before.scrollKey);
    expect(followTree(before, chain(ids(0, 7))).scrollKey).not.toBe(before.scrollKey);
  });
});

describe('收進一頁', () => {
  it('放在最前面、索引往前移幾則，下一頁從這一頁最舊的那則問起', () => {
    const start = openHomeView('s', chain(ids(6, 9)));
    expect(askFrom(start)).toBe('n6');
    const view = addPage(start, page(ids(3, 5), true));
    expect(shown(view)).toEqual(ids(3, 9));
    expect(view.firstItemIndex).toBe(start.firstItemIndex - 3);
    expect(askFrom(view)).toBe('n3');
    expect(view.loaded).toBe(3);
    const last = addPage(view, page(ids(0, 2), false));
    expect(shown(last)).toEqual(ids(0, 9));
    expect(last.more).toBe(false);
    expect(last.loaded).toBe(6);
  });

  it('重複的略過，以對話裡的為準；整頁都重複時照樣往更舊的問', () => {
    const start = addPage(openHomeView('s', chain(ids(4, 9))), page(ids(2, 3), true));
    const view = addPage(start, page(ids(1, 5), true));
    expect(shown(view)).toEqual(ids(1, 9));
    expect(view.firstItemIndex).toBe(start.firstItemIndex - 1);
    const again = addPage(view, page(ids(3, 6), true));
    expect(shown(again)).toEqual(ids(1, 9));
    expect(again.firstItemIndex).toBe(view.firstItemIndex);
    expect(again.more).toBe(true);
    expect(askFrom(again)).toBe('n3');
  });

  it('不在目前路徑上、但還在對話裡的也略過', () => {
    const tree = chain(ids(4, 7));
    tree.messages.x3 = { id: 'x3', role: 'user', content: 'other branch', parentId: null, childrenIds: [] };
    expect(names(addPage(openHomeView('s', tree), page(['x3', 'n2'], false)).earlier)).toEqual(['n2']);
  });

  it('空的一頁就是沒有了，不管它說還有沒有', () => {
    const view = addPage(openHomeView('s', chain(ids(4, 7))), page([], true));
    expect(view.more).toBe(false);
    expect(view.earlier).toEqual([]);
  });

  it('還在跑、還在等核准的步驟照「停下來」的樣子收好，不會出現能按的核准卡', () => {
    const steps = [
      { id: 'a', tool: 'write', args: {}, status: 'awaiting_approval', approval: { execId: 'e1' } },
      { id: 'b', tool: 'read', args: {}, status: 'running' },
      { id: 'c', tool: 'read', args: {}, status: 'success' },
    ] as ToolStep[];
    const old = { node: { id: 'n1', role: 'assistant', content: '', steps }, whole: true };
    const fromPage = addPage(openHomeView('s', chain(ids(2, 5))), { messages: [old], more: false });
    const trimmed = followTree(openHomeView('s', chain(ids(1, 5), { n1: { steps } })), chain(ids(2, 5)));
    for (const view of [fromPage, trimmed]) {
      expect(view.earlier[0].node.steps).toEqual([
        expect.objectContaining({ id: 'a', notRun: true }),
        expect.objectContaining({ id: 'b', resultUnknown: true }),
        expect.objectContaining({ id: 'c', status: 'success' }),
      ]);
    }
  });
});

describe('換對話', () => {
  it('重新開始，但索引不歸零', () => {
    const first = addPage(openHomeView('a', chain(ids(4, 7))), page(ids(0, 3), false));
    const next = openHomeView('b', chain(ids(20, 23)), first);
    expect(next).toMatchObject({ sessionId: 'b', earlier: [], more: true, failed: false, loaded: 0 });
    expect(next.firstItemIndex).toBe(first.firstItemIndex);
    expect(next.scrollKey).not.toBe(first.scrollKey);
  });

  it('不是家：什麼都不問', () => {
    const view = openHomeView('', chain(ids(0, 3)));
    expect(view.more).toBe(false);
  });
});

describe('只給顯示的樹', () => {
  it('沒有較早的：就是原本那份', () => {
    const tree = chain(ids(0, 3));
    expect(displayTree(openHomeView('s', tree))).toBe(tree);
  });

  it('由上到下接成一條，原本那份不動', () => {
    const tree = chain(ids(4, 7));
    const copy = structuredClone(tree);
    const view = addPage(openHomeView('s', tree), page(ids(1, 3), false));
    const shownTree = displayTree(view);
    expect(getLinearMessages(shownTree).map(node => node.id)).toEqual(ids(1, 7));
    expect(shownTree.messages.n1).toMatchObject({ parentId: null, childrenIds: ['n2'] });
    expect(shownTree.messages.n3.childrenIds).toEqual(['n4']);
    expect(tree).toEqual(copy);
  });

  it('第一則有兩個版本時，切換分支看到的還是那兩個', () => {
    const tree = chain(ids(4, 7));
    tree.messages.x4 = { id: 'x4', role: 'user', content: 'edited', parentId: null, childrenIds: [] };
    const shownTree = displayTree(addPage(openHomeView('s', tree), page(['n3'], false)));
    expect(shownTree.messages.n3.childrenIds).toEqual(['n4', 'x4']);
    expect(shownTree.messages.x4.parentId).toBe('n3');
  });

  it('沒有上一則的回覆不算成第一則的另一個版本', () => {
    const tree = chain(ids(4, 6));
    tree.messages.a9 = { id: 'a9', role: 'assistant', content: 'alone', parentId: null, childrenIds: [] };
    const view = addPage(openHomeView('s', tree), page(ids(2, 3), false));
    expect(displayTree(view).messages.n3.childrenIds).toEqual(['n4']);
  });

  it('被打斷的那則剪掉了，「繼續」那行小字仍認得出來', () => {
    const more = {
      n5: { interrupted: true }, n6: { origin: 'continue' as const, name: 'System' },
    };
    const whole = followTree(openHomeView('s', chain(ids(4, 9), more)), chain(ids(4, 9), more));
    const cut = followTree(whole, chain(ids(6, 9), more));
    expect(isContinuePrompt(whole.tree, 'n6')).toBe(true);
    expect(isContinuePrompt(cut.tree, 'n6')).toBe(false); // 沒有這份樹就會變成一大塊藍色泡泡
    expect(isContinuePrompt(displayTree(cut), 'n6')).toBe(true);
  });
});

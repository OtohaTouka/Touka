import type { components } from '@/types/api';
import type { TreeHistory } from './tree_history';

export type MessagePatch = components['schemas']['MessagePatch'];

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);

/**
 * 從存檔那份（`base`）到要存的這份（`next`），對話樹變了哪些（ADR-0387）；後端 `utils/message_patch.py` 接回去。
 *
 * 只有接法變了的那則不送內容：接一則新的在一張 7 MB 的照片後面，不必再送一次照片。
 * 欄位順序不同也算改過，只是多送那一則，結果一樣。
 */
export function diffTree(base: TreeHistory, next: TreeHistory): MessagePatch {
  const patch: Required<MessagePatch> = { put: {}, links: {}, removed: [], currentId: next.currentId };
  for (const [id, node] of Object.entries(next.messages)) {
    const { parentId, childrenIds, ...content } = node;
    const { parentId: oldParent, childrenIds: oldChildren, ...oldContent } = base.messages[id] ?? {};
    if (!base.messages[id] || !same(content, oldContent)) patch.put[id] = { ...node };
    else if (parentId !== oldParent || !same(childrenIds, oldChildren)) patch.links[id] = { parentId, childrenIds };
  }
  patch.removed = Object.keys(base.messages).filter(id => !Object.hasOwn(next.messages, id));
  return patch;
}

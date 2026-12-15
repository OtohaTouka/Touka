/** 點成品框送出的訊息在 user 節點上帶來源（第二批 PR-A）：後端那一輪的審查不放寬。 */
import { describe, expect, it } from 'vitest';
import { buildUserTurnTree } from '../stream_tree';
import type { TreeHistory } from '../tree_history';

const empty: TreeHistory = { messages: {}, currentId: null };

describe('buildUserTurnTree 的來源標記', () => {
  it('點擊送出寫 touch', () => {
    const { tree, userMsgId } = buildUserTurnTree(empty, { userText: 'x', attachment: null, parentId: null, origin: 'touch' });
    expect(tree.messages[userMsgId].origin).toBe('touch');
  });

  it('打字送出的節點沒有這個欄位', () => {
    const { tree, userMsgId } = buildUserTurnTree(empty, { userText: 'x', attachment: null, parentId: null });
    expect(tree.messages[userMsgId]).not.toHaveProperty('origin');
  });
});

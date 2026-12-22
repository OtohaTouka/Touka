import { describe, expect, it } from 'vitest';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';
import { CONTINUE_ORIGIN, canContinue, danglingContinue, isContinuePrompt, typedParentOf } from '../interruptedTurn';

const node = (id: string, role: MessageNode['role'], parentId: string | null, extra: Partial<MessageNode> = {}): MessageNode => ({
  id, role, parentId, childrenIds: [], content: id, ...extra,
});

function cutTree(): TreeHistory {
  const user = node('u', 'user', null, { childrenIds: ['a'] });
  const reply = node('a', 'assistant', 'u', { interrupted: true, generationFailed: true });
  return { messages: { u: user, a: reply }, currentId: 'a' };
}

function withPrompt(tree: TreeHistory): TreeHistory {
  const prompt = node('p', 'user', 'a', { name: 'System', origin: CONTINUE_ORIGIN });
  return {
    messages: { ...tree.messages, a: { ...tree.messages.a, childrenIds: ['p'] }, p: prompt },
    currentId: 'p',
  };
}

describe('canContinue', () => {
  it('is true for the interrupted reply at the current position with nothing under it', () => {
    expect(CONTINUE_ORIGIN).toBe('continue');
    expect(canContinue(cutTree(), 'a')).toBe(true);
  });

  it('is false when the reply is not interrupted, not current, has children or was written by the group', () => {
    const plain = cutTree();
    plain.messages.a = { ...plain.messages.a, interrupted: undefined };
    expect(canContinue(plain, 'a')).toBe(false);
    expect(canContinue({ ...cutTree(), currentId: 'u' }, 'a')).toBe(false);
    expect(canContinue(withPrompt(cutTree()), 'a')).toBe(false);
    const orphan = cutTree();
    orphan.messages.x = node('x', 'user', 'a'); // childrenIds 沒寫也算底下有
    expect(canContinue(orphan, 'a')).toBe(false);
    const group = cutTree();
    group.messages.a = { ...group.messages.a, name: 'ToukaGroup' };
    expect(canContinue(group, 'a')).toBe(false);
  });
});

describe('isContinuePrompt', () => {
  const changed = (tree: TreeHistory, id: string, extra: Partial<MessageNode>): TreeHistory => ({
    ...tree, messages: { ...tree.messages, [id]: { ...tree.messages[id], ...extra } },
  });

  it('needs both the origin and the system speaker', () => {
    const tree = withPrompt(cutTree());
    expect(isContinuePrompt(tree, 'p')).toBe(true);
    // 編輯重送照抄 origin，但不帶 name：你改過字的那則照一般泡泡畫
    expect(isContinuePrompt(changed(tree, 'p', { name: undefined }), 'p')).toBe(false);
    expect(isContinuePrompt(changed(tree, 'p', { origin: undefined }), 'p')).toBe(false);
    expect(isContinuePrompt(changed(tree, 'p', { role: 'assistant' }), 'p')).toBe(false);
    expect(isContinuePrompt(tree, 'missing')).toBe(false);
  });

  it('needs to sit under an interrupted reply', () => {
    const tree = withPrompt(cutTree());
    // 父節點沒被打斷、不是回覆、或根本沒有父節點：照一般泡泡畫
    expect(isContinuePrompt(changed(tree, 'a', { interrupted: undefined }), 'p')).toBe(false);
    expect(isContinuePrompt(changed(tree, 'a', { role: 'user' }), 'p')).toBe(false);
    expect(isContinuePrompt(changed(tree, 'p', { parentId: null }), 'p')).toBe(false);
    expect(danglingContinue(changed(tree, 'a', { interrupted: undefined }))).toBe(false);
  });
});

describe('typedParentOf', () => {
  it('puts typed text under the interrupted reply when the prompt is dangling', () => {
    const tree = withPrompt(cutTree());
    expect(danglingContinue(tree)).toBe(true);
    expect(typedParentOf(tree)).toBe('a');
  });

  it('is the last visible message otherwise', () => {
    expect(danglingContinue(cutTree())).toBe(false);
    expect(typedParentOf(cutTree())).toBe('a');
    const answered = withPrompt(cutTree());
    answered.messages.p = { ...answered.messages.p, childrenIds: ['r'] };
    answered.messages.r = node('r', 'assistant', 'p');
    answered.currentId = 'r';
    expect(danglingContinue(answered)).toBe(false);
    expect(typedParentOf(answered)).toBe('r');
  });
});

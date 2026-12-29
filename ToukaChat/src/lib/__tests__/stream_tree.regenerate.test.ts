/**
 * ADR-0357：重新產生沿用原本那則 user 訊息（不再複製一則）；被 hook 擋下時只拿掉新的空回覆；
 * 改 AI 的回覆是就地改文字。
 */
import { describe, it, expect } from 'vitest';
import { appendAssistantNode, continueFromUserNode, dropBlockedReply, editNodeContent } from '../stream_tree';
import { getLinearMessages, type MessageNode, type TreeHistory } from '../tree_history';

const node = (id: string, parentId: string | null, role: MessageNode['role'], childrenIds: string[] = [], extra = {}): MessageNode =>
  ({ id, parentId, childrenIds, role, content: id, ...extra });

const tree = (): TreeHistory => ({
  messages: {
    u1: node('u1', null, 'user', ['a1']), a1: node('a1', 'u1', 'assistant', ['u2']),
    u2: node('u2', 'a1', 'user', ['a2']), a2: node('a2', 'u2', 'assistant'),
  },
  currentId: 'a2',
});

const texts = (value: TreeHistory) => getLinearMessages(value).map(message => message.id);

describe('continueFromUserNode', () => {
  it('停在原本那則、不加新的訊息；接上的新回覆和舊回覆並列', () => {
    const base = continueFromUserNode(tree(), 'u2', 'u2');
    expect(base.currentId).toBe('u2');
    expect(Object.keys(base.messages)).toHaveLength(4);
    const next = appendAssistantNode(base, 'a3').tree;
    expect(next.messages.u2.childrenIds).toEqual(['a2', 'a3']);
    expect(texts(next)).toEqual(['u1', 'a1', 'u2', 'a3']);
  });

  it.each(['a1', 'gone'])('%s 不是一則 user 訊息就丟例外', (id) => {
    expect(() => continueFromUserNode(tree(), id, id)).toThrow();
  });

  it('那則的文字和要送的不同（中途被別人換掉）就丟例外', () => {
    expect(() => continueFromUserNode(tree(), 'u2', '別的字')).toThrow();
  });
});

describe('dropBlockedReply', () => {
  it('只拿掉新的空回覆，位置放回原處；原本那則和舊回覆都在', () => {
    const started = appendAssistantNode(continueFromUserNode(tree(), 'u2', 'u2'), 'a3').tree;
    expect(dropBlockedReply(started, 'a3', 'a2')).toEqual(tree());
  });

  it('原處已經不在：停在那則 user 訊息', () => {
    const started = appendAssistantNode(continueFromUserNode(tree(), 'u2', 'u2'), 'a3').tree;
    expect(dropBlockedReply(started, 'a3', 'gone').currentId).toBe('u2');
    expect(dropBlockedReply(started, 'a3', null).currentId).toBe('u2');
  });

  it('後面已經接了東西、或找不到那則：原樹', () => {
    expect(dropBlockedReply(tree(), 'a1', null)).toEqual(tree());
    expect(dropBlockedReply(tree(), 'gone', null)).toEqual(tree());
  });
});

describe('editNodeContent', () => {
  it('只改那一則的文字，不加訊息、不動位置；原本寫的留著', () => {
    const edited = editNodeContent(tree(), 'a1', '改過');
    const first = tree().messages.a1.content;
    expect(edited.messages.a1).toEqual({ ...tree().messages.a1, content: '改過', replacedContent: first });
    // 再改一次還是留最早那份；改回原樣就不留
    const again = editNodeContent(edited, 'a1', '又改');
    expect(again.messages.a1).toMatchObject({ content: '又改', replacedContent: first });
    expect(editNodeContent(again, 'a1', first).messages.a1).toEqual(tree().messages.a1);
    expect(edited.currentId).toBe('a2');
    expect(Object.keys(edited.messages)).toHaveLength(4);
  });

  it('工具步驟留著，但不再照舊文字的位置穿插；原本寫的一樣留', () => {
    const base = tree();
    base.messages.a2 = { ...base.messages.a2, steps: [{ id: 's', tool: 'read', args: {}, status: 'success', textAt: 2 }] };
    const edited = editNodeContent(base, 'a2', '改過').messages.a2;
    expect(edited.replacedContent).toBe(base.messages.a2.content);
    const steps = edited.steps!;
    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({ id: 's', status: 'success' });
    expect(steps[0].textAt).toBeUndefined();
    expect(base.messages.a2.steps![0].textAt).toBe(2);
  });

  it('原本沒有字（還沒寫就停下來）：再改一次，也不會把他自己寫的當成原本寫的', () => {
    const base = tree();
    base.messages.a2 = { ...base.messages.a2, content: '' };
    const again = editNodeContent(editNodeContent(base, 'a2', '他寫的'), 'a2', '又改');
    expect(again.messages.a2).toMatchObject({ content: '又改', replacedContent: '' });
  });

  it('找不到那則：原樹', () => {
    const base = tree();
    expect(editNodeContent(base, 'gone', 'x')).toBe(base);
  });
});

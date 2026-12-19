/**
 * ADR-0348：對話狀態（待機／在想／在回覆）與表情，照畫面上的那條路（getLinearMessages）算。
 */
import { describe, it, expect } from 'vitest';
import { buildChatSignalMessage, CHAT_SIGNAL_CHANNEL, chatSignalOf } from '../chatSignal';
import { getLinearMessages, type MessageNode, type TreeHistory } from '@/lib/tree_history';

function node(id: string, role: MessageNode['role'], content: string, parentId: string | null, childrenIds: string[] = [],
  extra: Partial<MessageNode> = {}): MessageNode {
  return { id, role, content, parentId, childrenIds, ...extra };
}

const linear = (...nodes: MessageNode[]) => nodes;

describe('chatSignalOf', () => {
  const u1 = node('u1', 'user', '嗨', null);
  const a1 = node('a1', 'assistant', '你好【開心】', 'u1');
  const u2 = node('u2', 'user', '再一則', 'a1');

  it('沒在送是待機，表情看最後一則回覆；沒有回覆或沒有標籤是平常', () => {
    expect(chatSignalOf(linear(u1, a1), false)).toEqual({ state: 'idle', emotion: 'happy' });
    expect(chatSignalOf(linear(u1), false)).toEqual({ state: 'idle', emotion: 'neutral' });
    expect(chatSignalOf(linear(u1, node('a1', 'assistant', '沒標籤', 'u1')), false).emotion).toBe('neutral');
  });

  it('送出中：還沒有助理節點、或正文還空（只有思考）是在想；有字是在回覆；表情都跳過正在串流的那則', () => {
    expect(chatSignalOf(linear(u1, a1, u2), true)).toEqual({ state: 'thinking', emotion: 'happy' });
    const empty = node('a2', 'assistant', '', 'u2', [], { thinking: '想一下' });
    expect(chatSignalOf(linear(u1, a1, u2, empty), true)).toEqual({ state: 'thinking', emotion: 'happy' });
    const streaming = node('a2', 'assistant', '好啦【害羞】', 'u2');
    expect(chatSignalOf(linear(u1, a1, u2, streaming), true)).toEqual({ state: 'replying', emotion: 'happy' });
  });

  it('停止或出錯後回到待機：停止時看已經出的那一半；出錯沒標籤是平常', () => {
    const stopped = node('a2', 'assistant', '說到一半【難過】', 'u2', [], { generationStopped: true });
    expect(chatSignalOf(linear(u1, a1, u2, stopped), false)).toEqual({ state: 'idle', emotion: 'sad' });
    const failed = node('a2', 'assistant', '', 'u2', [], { generationFailed: true });
    expect(chatSignalOf(linear(u1, a1, u2, failed), false)).toEqual({ state: 'idle', emotion: 'neutral' });
  });

  it('內容不是字串（匯入的舊資料、後端的 None）也不丟錯，當成沒有字', () => {
    const odd = (content: unknown) => ({ ...node('a2', 'assistant', '', 'u2'), content } as unknown as MessageNode);
    expect(chatSignalOf(linear(u1, a1, u2, odd(null)), false)).toEqual({ state: 'idle', emotion: 'neutral' });
    expect(chatSignalOf(linear(u1, a1, u2, odd(undefined)), true)).toEqual({ state: 'thinking', emotion: 'happy' });
  });

  it('中段切版本後，取的是畫面最下方那則（不是 currentId 往上找到的）', () => {
    // u1 → a1 → u2 →（版本 A：a2【開心】）；u2 另一個版本 u2b → a2b【生氣】，下面接著 u3 → a3【害羞】
    const tree: TreeHistory = {
      messages: {
        u1: node('u1', 'user', '嗨', null, ['a1']),
        a1: node('a1', 'assistant', '【平常】', 'u1', ['u2', 'u2b']),
        u2: node('u2', 'user', 'A', 'a1', ['a2']),
        a2: node('a2', 'assistant', '【開心】', 'u2'),
        u2b: node('u2b', 'user', 'B', 'a1', ['a2b']),
        a2b: node('a2b', 'assistant', '【生氣】', 'u2b', ['u3']),
        u3: node('u3', 'user', 'C', 'a2b', ['a3']),
        a3: node('a3', 'assistant', '【害羞】', 'u3'),
      },
      currentId: 'u2b', // 切了使用者訊息的版本：currentId 在中段
    };
    expect(chatSignalOf(getLinearMessages(tree), false).emotion).toBe('shy');
    // 切到下面還有後續的回覆版本
    expect(chatSignalOf(getLinearMessages({ ...tree, currentId: 'a2b' }), false).emotion).toBe('shy');
  });

  it('送給框的訊息格式', () => {
    expect(buildChatSignalMessage('n1', { state: 'thinking', emotion: 'shy' }))
      .toEqual({ channel: CHAT_SIGNAL_CHANNEL, nonce: 'n1', type: 'state', state: 'thinking', emotion: 'shy' });
  });
});

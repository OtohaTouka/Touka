/**
 * ADR-0348：ChatProvider 把這段對話的狀態與表情寫進 store，成品框從 store 讀。
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useChatSignal, useChatSignalSync } from '../useChatSignal';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';

function tree(nodes: MessageNode[], currentId: string | null = nodes.at(-1)?.id ?? null): TreeHistory {
  return { messages: Object.fromEntries(nodes.map((n) => [n.id, n])), currentId };
}
const n = (id: string, role: MessageNode['role'], content: string, parentId: string | null, childrenIds: string[] = []): MessageNode =>
  ({ id, role, content, parentId, childrenIds });

const sessionA = tree([n('u1', 'user', '嗨', null, ['a1']), n('a1', 'assistant', '你好【開心】', 'u1')]);
const sessionB = tree([n('v1', 'user', '在嗎', null, ['b1']), n('b1', 'assistant', '在【難過】', 'v1')]);

beforeEach(() => { useChatSignal.setState({ state: 'idle', emotion: 'neutral', sessionId: null }); });

describe('useChatSignalSync', () => {
  it('跟著送出狀態與畫面上的回覆更新 store；切對話就換成那段的', () => {
    const { rerender } = renderHook(({ sending, history, id }) => useChatSignalSync(sending, history, id),
      { initialProps: { sending: false, history: sessionA, id: 'A' } });
    expect(useChatSignal.getState()).toMatchObject({ state: 'idle', emotion: 'happy', sessionId: 'A' });

    const sending = tree([...Object.values(sessionA.messages).map((m) => (m.id === 'a1' ? { ...m, childrenIds: ['u2'] } : m)),
      n('u2', 'user', '再來', 'a1', ['a2']), n('a2', 'assistant', '', 'u2')]);
    rerender({ sending: true, history: sending, id: 'A' });
    expect(useChatSignal.getState()).toMatchObject({ state: 'thinking', emotion: 'happy' });

    rerender({ sending: false, history: sessionB, id: 'B' });
    expect(useChatSignal.getState()).toMatchObject({ state: 'idle', emotion: 'sad', sessionId: 'B' });
  });

  it('狀態與表情都一樣、只換了對話：store 的對話也換（新對話的成品才收得到）', () => {
    const { rerender } = renderHook(({ id }) => useChatSignalSync(false, sessionA, id), { initialProps: { id: 'A' } });
    rerender({ id: 'A2' });
    expect(useChatSignal.getState()).toMatchObject({ state: 'idle', emotion: 'happy', sessionId: 'A2' });
  });

  it('hook 擋下、這一輪被拿掉：回到上一則的表情', () => {
    const { rerender } = renderHook(({ sending, history }) => useChatSignalSync(sending, history, 'A'),
      { initialProps: { sending: true, history: tree([...Object.values(sessionA.messages), n('u2', 'user', 'x', 'a1')]) } });
    rerender({ sending: false, history: sessionA });
    expect(useChatSignal.getState()).toMatchObject({ state: 'idle', emotion: 'happy' });
  });

  it('值沒變就不寫 store（每打一個字 ChatProvider 都會重畫）', () => {
    let writes = 0;
    const stop = useChatSignal.subscribe(() => { writes += 1; });
    const { rerender } = renderHook(({ history }) => useChatSignalSync(false, history, 'A'), { initialProps: { history: sessionA } });
    const before = writes;
    rerender({ history: { ...sessionA } });
    rerender({ history: { ...sessionA } });
    expect(writes).toBe(before);
    stop();
  });
});

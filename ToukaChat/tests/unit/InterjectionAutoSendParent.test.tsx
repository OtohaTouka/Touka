/**
 * ADR-0249（R-4 ② HIGH）：回合正常結束後自動送出未送達的補充，新的 user 節點必須掛在剛答完的
 * assistant 節點下面，靈魂看到的歷史要包含剛答完的那一問一答（不能分岔）。
 * 聊天請求只有這一則，前面的由後端從存檔照 `user_parent_id` 往上接（ADR-0386），所以看存檔裡這一則的整條上文。
 *
 * 用真的 ChatProvider＋StreamRegistryProvider，只 mock 對話清單、模型與連線（仿照 reviewer 的探針）。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { StreamRegistryProvider } from '@/lib/providers/StreamRegistryProvider';
import { ChatProvider, useChat } from '@/lib/providers/ChatProvider';
import { useInterjectionComposer } from '@/hooks/useInterjectionComposer';
import { useInterjectionStore } from '@/lib/chat/interjectionStore';
import { getLinearMessages } from '@/lib/tree_history';
import type { Session, SaveResult, StreamStartedEvent, StreamTerminalEvent } from '@/lib/types';
import type { SessionChange } from '@/lib/session_persistence';

const mocks = vi.hoisted(() => ({
  syncSession: vi.fn(),
  // 存檔被版本擋下、換上後端存好的那份（adoptSameTurn，ADR-0372）；沒設就照終態
  adopt: undefined as ((messages: unknown, replyId: string) => unknown) | undefined,
}));

let sessionsArr: Session[] = [];

vi.mock('@/lib/providers/ModelProvider', () => ({
  useModels: () => ({ availableModels: [{ id: 'm1', is_agent: false, status: 'online' }], selectedModel: 'm1',
    setSelectedModel: vi.fn() }),
}));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({
    sessions: sessionsArr,
    setSessions: vi.fn(),
    syncSession: mocks.syncSession,
    getSession: (id: string) => sessionsArr.find(session => session.id === id),
    getPersistence: () => undefined,
    updateSession: (id: string, change: SessionChange) => {
      const next = change(sessionsArr.find(session => session.id === id)!);
      sessionsArr = sessionsArr.map(session => session.id === id ? next : session);
      return mocks.syncSession(next);
    },
    beginProducer: (id: string) => ({ sessionId: id }),
    completeProducer: async (token: { sessionId: string }, change: SessionChange, result: SaveResult) => {
      const next = change(sessionsArr.find(session => session.id === token.sessionId)!);
      sessionsArr = sessionsArr.map(session => session.id === token.sessionId ? next : session);
      if (mocks.adopt) {
        const adopted = { ...next, messages: mocks.adopt(next.messages, captures[0].started.assistant_node_id) } as Session;
        sessionsArr = sessionsArr.map(session => session.id === token.sessionId ? adopted : session);
        return mocks.syncSession(adopted);
      }
      if (result.status !== 'saved') return result;
      return mocks.syncSession(next);
    },
    refreshSessions: vi.fn(async () => sessionsArr),
  }),
}));
vi.mock('@/lib/providers/DebugProvider', () => ({
  useDebug: () => ({ registerSimHandlers: vi.fn(), setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn() }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({
  useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }),
}));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: { getState: () => ({ setManuallyClosed: vi.fn(), setActiveTab: vi.fn(), setIsOpen: vi.fn() }) },
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(), errorMsg: vi.fn(() => 'e'), getErrorMessage: vi.fn(async () => 'e'),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

interface Capture {
  onChunk: (chunk: string) => void;
  onDone: (terminal: StreamTerminalEvent) => Promise<void>;
  onEvent: (event: Record<string, unknown>) => void;
  started: StreamStartedEvent;
  messages: { role: string; content: unknown }[];
}
const captures: Capture[] = [];

vi.mock('@/lib/connections', () => ({
  getActiveConnection: () => ({ protocol: 'openai' }),
  getActiveProxyUrl: () => 'http://localhost:8000',
  captureRequestScope: () => ({ proxyOrigin: 'http://localhost:8000', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: () => true,
  fetchTouka: vi.fn(async () => ({ ok: true, json: async () => ({ state: null, streams: [] }) })),
  fetchChatStream: vi.fn((messages: Capture['messages'],
    opts: { session_id?: string; ui_persistence: { user_parent_id: string; assistant_node_id: string } },
    onChunk: Capture['onChunk'], onDone: Capture['onDone'], _onError: unknown,
    onEvent: (event: Record<string, unknown>) => void) => {
    const started: StreamStartedEvent = { type: 'touka_stream_started', session_id: opts.session_id!,
      stream_id: `stream-${captures.length}`, user_parent_id: opts.ui_persistence.user_parent_id,
      assistant_node_id: opts.ui_persistence.assistant_node_id };
    captures.push({ onChunk, onDone, onEvent, started, messages });
    onEvent(started);
    return new Promise<void>(() => {});
  }),
}));

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <StreamRegistryProvider><ChatProvider>{children}</ChatProvider></StreamRegistryProvider>
);

function useChatWithComposer() {
  const chat = useChat();
  useInterjectionComposer({
    sessionId: chat.activeSessionId, isSending: chat.isSending, disabled: false,
    inputValue: chat.inputValue, setInputValue: chat.setInputValue,
    send: chat.handleSend, stop: chat.handleStopGeneration,
    lastMessage: getLinearMessages(chat.history).at(-1), // 同 ChatArea
  });
  return chat;
}

type Tree = { messages: Record<string, { parentId: string | null; role: string; content: string }> };

/** 送出這一則時，存檔裡從第一則到它的整條：後端就是照這條組歷史。 */
function pathTo(id: string): Tree['messages'][string][] {
  const { messages } = sessionsArr[0].messages as unknown as Tree;
  return messages[id] ? [...pathTo(messages[id].parentId ?? ''), messages[id]] : [];
}

async function answerWithLeftover(question: string, answer: string, leftover: string) {
  const { result } = renderHook(() => useChatWithComposer(), { wrapper });
  act(() => { result.current.setActiveSessionId('sess-A'); });
  await act(async () => { await result.current.handleSend(question); });
  const first = captures[0];
  act(() => {
    useInterjectionStore.getState().add('sess-A', { id: 'loc-1', text: leftover, urgent: false,
      status: 'undelivered', step: null, created_at: 1, local: true });
  });
  act(() => { first.onChunk(answer); });
  await act(async () => {
    await first.onDone({ ...first.started, type: 'touka_stream_terminal', generation: 'completed',
      persistence: { status: 'saved', representation: 'text', revision: 'text' } });
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
  expect(captures).toHaveLength(2);
  const second = captures[1];
  const tree = sessionsArr[0].messages as unknown as Tree;
  return {
    firstAssistant: first.started.assistant_node_id,
    autoUser: tree.messages[second.started.user_parent_id],
    sent: second.messages.map(m => `${m.role}:${String(m.content)}`),
    path: pathTo(second.started.user_parent_id).map(m => `${m.role}:${m.content}`),
  };
}

describe('回合結束自動送出：掛在剛答完的 assistant 節點下', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    captures.length = 0;
    useInterjectionStore.setState({ bySession: {} });
    mocks.syncSession.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'full' });
  });

  it('新對話', async () => {
    sessionsArr = [{ id: 'sess-A', title: 'A', messages: [], updatedAt: 1, agent_id: 'm1' }];
    const { firstAssistant, autoUser, sent, path } = await answerWithLeftover('first question', 'answer one', 'follow-up');
    expect(autoUser.content).toBe('follow-up');
    expect(autoUser.parentId).toBe(firstAssistant);
    expect(sent).toEqual(['user:follow-up']);
    expect(path).toEqual(['user:first question', 'assistant:answer one', 'user:follow-up']);
  });

  it('已有歷史', async () => {
    sessionsArr = [{ id: 'sess-A', title: 'A', updatedAt: 1, agent_id: 'm1', messages: {
      currentId: 'a0', messages: {
        u0: { id: 'u0', parentId: null, childrenIds: ['a0'], role: 'user', content: 'q0' },
        a0: { id: 'a0', parentId: 'u0', childrenIds: [], role: 'assistant', content: 'r0' },
      } } as unknown as Session['messages'] }];
    const { firstAssistant, autoUser, sent, path } = await answerWithLeftover('q1', 'r1', 'more');
    expect(autoUser.parentId).toBe(firstAssistant);
    expect(sent).toEqual(['user:more']);
    expect(path).toEqual(['user:q0', 'assistant:r0', 'user:q1', 'assistant:r1', 'user:more']);
  });
});

describe('回覆失敗或被系統停下、存好了：不自動開新的一輪（ADR-0372）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    captures.length = 0;
    useInterjectionStore.setState({ bySession: {} });
    mocks.syncSession.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'full' });
    sessionsArr = [{ id: 'sess-A', title: 'A', messages: [], updatedAt: 1, agent_id: 'm1' }];
  });

  it.each([['turn_spend_cap', true], ['overloaded', undefined]])('%s：文字放回輸入框，原因存進那則', async (reason, interrupted) => {
    const { result } = renderHook(() => useChatWithComposer(), { wrapper });
    act(() => { result.current.setActiveSessionId('sess-A'); });
    await act(async () => { await result.current.handleSend('q'); });
    const first = captures[0];
    act(() => {
      useInterjectionStore.getState().add('sess-A', { id: 'loc-1', text: '補充', urgent: false,
        status: 'undelivered', step: null, created_at: 1, local: true });
      first.onChunk('half');
      first.onEvent({ type: 'touka_progress', kind: 'generation_failure', error_type: reason });
    });
    await act(async () => {
      await first.onDone({ ...first.started, type: 'touka_stream_terminal', generation: 'error',
        persistence: { status: 'saved', representation: 'text', revision: 'text' } });
    });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(captures).toHaveLength(1);
    expect(result.current.inputValue).toBe('補充');
    const reply = (sessionsArr[0].messages as unknown as Tree).messages[first.started.assistant_node_id];
    expect(reply).toMatchObject({ content: 'half', generationFailed: true });
    expect((reply as { interrupted?: boolean }).interrupted).toBe(interrupted);
  });
});

/** 後端把這一輪的回覆插在問題與外人訊息之間（SNS 在家模式）：主線最後是靈魂回外人的那則。 */
function withOutsiderAfter(messages: unknown, replyId: string) {
  const tree = messages as { messages: Record<string, { childrenIds: string[] }> };
  return { currentId: 'sns-a', messages: { ...tree.messages,
    [replyId]: { ...tree.messages[replyId], childrenIds: ['sns-u'] },
    'sns-u': { id: 'sns-u', parentId: replyId, childrenIds: ['sns-a'], role: 'user', content: '外人的訊息' },
    'sns-a': { id: 'sns-a', parentId: 'sns-u', childrenIds: [], role: 'assistant', content: '回外人的話' },
  } };
}

describe('這一輪的回覆後面已經有外人的訊息（ADR-0372）：不自動送出，外人的訊息留在主線', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    captures.length = 0;
    useInterjectionStore.setState({ bySession: {} });
    mocks.syncSession.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'full' });
    mocks.adopt = withOutsiderAfter;
    sessionsArr = [{ id: 'sess-A', title: 'A', messages: [], updatedAt: 1, agent_id: 'm1' }];
  });
  afterEach(() => { mocks.adopt = undefined; });

  it.each(['completed', 'turn_spend_cap'])('%s：文字放回輸入框；自己再送就接在最後', async (ending) => {
    const { result } = renderHook(() => useChatWithComposer(), { wrapper });
    act(() => { result.current.setActiveSessionId('sess-A'); });
    await act(async () => { await result.current.handleSend('q'); });
    const first = captures[0];
    act(() => {
      useInterjectionStore.getState().add('sess-A', { id: 'loc-1', text: '補充', urgent: false,
        status: 'undelivered', step: null, created_at: 1, local: true });
      first.onChunk('half');
      if (ending !== 'completed') first.onEvent({ type: 'touka_progress', kind: 'generation_failure', error_type: ending });
    });
    await act(async () => {
      await first.onDone({ ...first.started, type: 'touka_stream_terminal',
        ...(ending === 'completed'
          ? { generation: 'completed', persistence: { status: 'failed', error_code: 1307 } }
          : { generation: 'error', persistence: { status: 'skipped', reason: 'generation_failed' } }),
      } as StreamTerminalEvent);
    });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(captures).toHaveLength(1);
    expect(result.current.inputValue).toBe('補充');
    expect(getLinearMessages(result.current.history).map(m => m.content)).toEqual(['q', 'half', '外人的訊息', '回外人的話']);
    mocks.adopt = undefined;
    await act(async () => { await result.current.handleSend(); });
    expect(captures[1].messages.map(m => m.content)).toEqual(['補充']);
    expect(pathTo(captures[1].started.user_parent_id).map(m => m.content)).toEqual(
      ['q', 'half', '外人的訊息', '回外人的話', '補充']);
  });
});

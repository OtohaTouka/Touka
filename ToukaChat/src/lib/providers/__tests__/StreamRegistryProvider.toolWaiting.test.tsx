/**
 * ADR-0353 PR 7b：串流不管怎麼結束，「等你到小幫手按」都要拿掉——後端「不等了」的事件收不到了。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session } from '@/lib/types';
import type { StartStreamParams } from '../StreamRegistryProvider';

type Updater = (current: Session) => Session;

const h = vi.hoisted(() => ({
  sessions: [] as Session[], saved: [] as Session[], wire: vi.fn(),
  scope: { proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 },
}));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions,
  getSession: (id: string) => h.sessions.find(session => session.id === id),
  updateSession: async (id: string, update: Updater) => {
    h.sessions = h.sessions.map(session => (session.id === id ? update(session) : session));
    return { status: 'saved', representation: 'full', revision: 'user' };
  },
  beginProducer: () => ({ sessionId: 's1', scope: h.scope, generation: 0 }),
  completeProducer: async (_producer: unknown, update: Updater) => {
    h.saved.push(update(h.sessions[0]));
    return { status: 'unknown', error_code: 1307 };
  },
  prepareResume: vi.fn(), getPersistence: () => ({ status: 'unknown', error_code: 1307 }),
}) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: vi.fn() }) }));
vi.mock('../../connections', () => ({
  fetchChatStream: h.wire, fetchTouka: async () => ({ ok: true, json: async () => ({ streams: [] }) }),
  resumeChatStream: vi.fn(), captureRequestScope: () => h.scope, isRequestScopeCurrent: (s: unknown) => s === h.scope,
}));
vi.mock('@/hooks/useArtifacts', () => ({ useArtifacts: { getState: () => ({}) } }));
vi.mock('@/hooks/useAgentBrainNotice', () => ({ useAgentBrainNotice: () => () => false }));
vi.mock('@/hooks/useHookBlockNotice', () => ({ useHookBlockNotice: () => () => false }));
vi.mock('@/hooks/usePromptStoppedNotice', () => ({ usePromptStoppedNotice: () => () => false }));
vi.mock('@/hooks/useOldHomeNotice', () => ({ useOldHomeNotice: () => () => false }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

import { StreamRegistryProvider, useStreamRegistry } from '../StreamRegistryProvider';

const params: StartStreamParams = {
  sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'hi', resolvedInput: 'hi',
  attachment: null, parentId: null, model: 'synthetic', protocol: 'openai', proxyUrl: 'http://x',
  authLevel: 'Manual', activeSkills: [],
};
const wrapper = ({ children }: { children: React.ReactNode }) => <StreamRegistryProvider>{children}</StreamRegistryProvider>;

const RUN = { type: 'tool_start', id: 'a', tool: 'local_terminal', args: { action: 'run' } };

describe('等小幫手時串流結束', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.sessions = [{ id: 's1', title: 't', messages: [], updatedAt: 1 }];
    h.saved = [];
    h.wire.mockResolvedValue(undefined);
  });

  it.each([
    ['網路斷了', (_onDone: () => void, onError: (err: unknown) => void) => onError(new Error('down'))],
    ['自己按停止', (_onDone: () => void, onError: (err: unknown) => void) => onError(new DOMException('stop', 'AbortError'))],
    ['沒有結尾就斷了', (onDone: () => void) => onDone()],
  ])('%s：畫面與要存檔的內容都不再說在等', async (_name, finish) => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params); });
    const [, body, , onDone, onError, onEvent] = h.wire.mock.calls[0];
    const id = body.ui_persistence.assistant_node_id as string;
    const step = () => result.current.getStream('s1')?.tree.messages[id]?.steps?.[0];
    act(() => { onEvent(RUN); onEvent({ type: 'tool_waiting', id: 'a', waiting: true }); });
    expect(step()?.waitingAtHelper).toBe(true);

    await act(async () => { await finish(onDone, onError); });
    expect(step()).toMatchObject({ id: 'a' });
    expect(step()).not.toHaveProperty('waitingAtHelper');
    expect(JSON.stringify(h.saved)).toContain('local_terminal');
    expect(JSON.stringify(h.saved)).not.toContain('waitingAtHelper');
  });
});

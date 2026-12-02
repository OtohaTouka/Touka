/**
 * 任務看板刷新：mission_tools 成功的結果通知看板，不自動打開側欄（chat-readability A2）。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session } from '@/lib/types';
import type { StartStreamParams } from '../StreamRegistryProvider';

type Updater = (current: Session) => Session;

const h = vi.hoisted(() => ({
  sessions: [] as Session[], wire: vi.fn(),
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
  completeProducer: vi.fn(), prepareResume: vi.fn(), getPersistence: () => ({ status: 'unknown', error_code: 1307 }),
}) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: vi.fn() }) }));
vi.mock('../../connections', () => ({
  fetchChatStream: h.wire, fetchTouka: async () => ({ ok: true, json: async () => ({ streams: [] }) }),
  resumeChatStream: vi.fn(), captureRequestScope: () => h.scope, isRequestScopeCurrent: (s: unknown) => s === h.scope,
}));
const artifacts = vi.hoisted(() => ({ setActiveTab: vi.fn(), setIsOpen: vi.fn() }));
vi.mock('@/hooks/useArtifacts', () => ({ useArtifacts: { getState: () => artifacts } }));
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
describe('mission_tools 結果（chat-readability A2：tool_result 開始帶工具名稱）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.sessions = [{ id: 's1', title: 't', messages: [], updatedAt: 1 }];
    h.wire.mockResolvedValue(undefined);
  });

  it('成功才通知看板刷新，不自動打開側欄', async () => {
    const refreshed = vi.fn();
    window.addEventListener('touka_mission_updated', refreshed);
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params); });
    const onEvent = h.wire.mock.calls[0][5] as (event: Record<string, unknown>) => void;

    act(() => onEvent({ type: 'tool_result', id: 'c1', tool: 'mission_tools', result: 'x', status: 'error' }));
    expect(refreshed).not.toHaveBeenCalled();
    act(() => onEvent({ type: 'tool_result', id: 'c2', tool: 'mission_tools', result: 'ok', status: 'success' }));
    expect(refreshed).toHaveBeenCalledTimes(1);
    expect(artifacts.setActiveTab).not.toHaveBeenCalled();
    expect(artifacts.setIsOpen).not.toHaveBeenCalled();
    window.removeEventListener('touka_mission_updated', refreshed);
  });
});

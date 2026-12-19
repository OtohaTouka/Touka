/**
 * 任務清單事件（ADR-0343 PR 4）：`task_list` 只寫進畫面用的 store，不進對話樹、不存進回覆；
 * 不是這條串流的對話的事件丟掉；做完時記下這一輪你的訊息。`mission_tools` 自己的工具事件照舊進樹，
 * 也不再通知舊看板、不打開右欄。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session, TaskListSummary } from '@/lib/types';
import { clearTaskLists, useTaskLists } from '@/lib/chat/taskListStore';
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
const board = (status: TaskListSummary['status'], updated_at = 1): TaskListSummary => ({
  goal: 'g', status, updated_at, removed_count: 0, tasks: [{ id: 't1', description: 'first', status, reason: null }],
});

async function started() {
  const hook = renderHook(() => useStreamRegistry(), { wrapper });
  await act(async () => { await hook.result.current.startStream(params); });
  const onEvent = h.wire.mock.calls[0][5] as (event: Record<string, unknown>) => void;
  return { ...hook, onEvent };
}

describe('task_list 事件', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearTaskLists();
    h.sessions = [{ id: 's1', title: 't', messages: [], updatedAt: 1 }];
    h.wire.mockResolvedValue(undefined);
  });

  it('寫進這段對話的清單，對話樹不變', async () => {
    const { result, onEvent } = await started();
    const before = JSON.stringify(result.current.getStream('s1')?.tree);
    act(() => onEvent({ type: 'task_list', session_id: 's1', board: board('DOING') }));
    expect(useTaskLists.getState().lists.s1?.summary).toEqual(board('DOING'));
    expect(JSON.stringify(result.current.getStream('s1')?.tree)).toBe(before);
  });

  it('不是這條串流的對話：丟掉', async () => {
    const { onEvent } = await started();
    act(() => onEvent({ type: 'task_list', session_id: 's2', board: board('DOING') }));
    act(() => onEvent({ type: 'task_list', board: board('DOING') }));
    expect(useTaskLists.getState().lists).toEqual({});
  });

  it('做完時記下這一輪你的訊息', async () => {
    const { result, onEvent } = await started();
    const stream = result.current.getStream('s1');
    const userId = stream?.tree.messages[stream.assistantMsgId]?.parentId;
    expect(userId).toBeTruthy();
    act(() => onEvent({ type: 'task_list', session_id: 's1', board: board('DONE') }));
    expect(useTaskLists.getState().lists.s1?.doneAfter).toBe(userId);
  });

  it('mission_tools 的工具結果照舊進對話樹；不通知舊看板、不打開右欄', async () => {
    const refreshed = vi.fn();
    window.addEventListener('touka_mission_updated', refreshed);
    const { result, onEvent } = await started();
    const before = JSON.stringify(result.current.getStream('s1')?.tree);
    act(() => onEvent({ type: 'tool_start', id: 'c1', tool: 'mission_tools', args: {} }));
    act(() => onEvent({ type: 'tool_result', id: 'c1', tool: 'mission_tools', result: 'ok', status: 'success' }));
    expect(JSON.stringify(result.current.getStream('s1')?.tree)).not.toBe(before);
    expect(refreshed).not.toHaveBeenCalled();
    expect(artifacts.setActiveTab).not.toHaveBeenCalled();
    expect(artifacts.setIsOpen).not.toHaveBeenCalled();
    window.removeEventListener('touka_mission_updated', refreshed);
  });
});

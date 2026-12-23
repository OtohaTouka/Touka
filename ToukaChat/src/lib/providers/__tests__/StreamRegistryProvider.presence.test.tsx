/**
 * 「在場」倒數（ADR-0366）：`presence_touched` 只寫進倒數 store，不進對話樹；這一輪的串流編號還不知道時丟掉；
 * 這一輪結束（完成或出錯）就清掉。接回串流時先用狀態帶的倒數設起點，重播的舊事件不會把它設回去。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session } from '@/lib/types';
import { clearPresence, usePresenceTurns } from '@/lib/chat/presenceStore';
import { getSystemEpoch } from '@/lib/time_utils';
import type { StartStreamParams } from '../StreamRegistryProvider';

type Updater = (current: Session) => Session;

const h = vi.hoisted(() => ({
  sessions: [] as Session[], wire: vi.fn(), fetch: vi.fn(), resume: vi.fn(), prepare: vi.fn(),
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
  completeProducer: vi.fn(async () => ({ status: 'unknown', error_code: 1302 })), prepareResume: h.prepare,
  getPersistence: () => ({ status: 'unknown', error_code: 1307 }),
}) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: vi.fn() }) }));
vi.mock('../../connections', () => ({
  fetchChatStream: h.wire, fetchTouka: h.fetch, resumeChatStream: h.resume,
  captureRequestScope: () => h.scope, isRequestScopeCurrent: (s: unknown) => s === h.scope,
}));
vi.mock('@/hooks/useArtifacts', () => ({ useArtifacts: { getState: () => ({}) } }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code, getErrorCode: () => undefined }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

import { StreamRegistryProvider, useStreamRegistry } from '../StreamRegistryProvider';

const params: StartStreamParams = {
  sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'hi', resolvedInput: 'hi',
  attachment: null, parentId: null, model: 'synthetic', protocol: 'openai', proxyUrl: 'http://x',
  authLevel: 'Manual', activeSkills: [],
};
const wrapper = ({ children }: { children: React.ReactNode }) => <StreamRegistryProvider>{children}</StreamRegistryProvider>;
const touched = (touch: number, lapse_in_seconds: number) => ({ type: 'presence_touched', touch, lapse_in_seconds });

async function started() {
  const hook = renderHook(() => useStreamRegistry(), { wrapper });
  await act(async () => { await hook.result.current.startStream(params); });
  const [, , , onDone, onError, onEvent] = h.wire.mock.calls[0] as [
    unknown, unknown, unknown, (terminal?: unknown) => Promise<void>, (error: unknown) => void, (event: Record<string, unknown>) => void,
  ];
  const stream = hook.result.current.getStream('s1')!;
  const start = { type: 'touka_stream_started', session_id: 's1', stream_id: 'st-1',
    user_parent_id: stream.tree.messages[stream.assistantMsgId].parentId, assistant_node_id: stream.assistantMsgId };
  return { ...hook, onDone, onError, onEvent, start };
}

describe('presence_touched 事件', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearPresence('s1');
    h.sessions = [{ id: 's1', title: 't', messages: [], updatedAt: 1 }];
    h.fetch.mockResolvedValue({ ok: true, json: async () => ({ streams: [] }) });
    h.wire.mockResolvedValue(undefined);
  });

  it('寫進倒數 store，對話樹不變；只收較新的', async () => {
    const { result, onEvent, start } = await started();
    act(() => onEvent(start));
    const before = JSON.stringify(result.current.getStream('s1')?.tree);
    const now = getSystemEpoch();
    act(() => onEvent(touched(2, 600)));
    const entry = usePresenceTurns.getState().turns.s1;
    expect(entry).toMatchObject({ touch: 2, streamId: 'st-1' });
    expect(entry.deadline).toBeGreaterThanOrEqual(now + 600_000);
    act(() => onEvent(touched(1, 3600)));  // 重播的舊事件
    expect(usePresenceTurns.getState().turns.s1.touch).toBe(2);
    expect(JSON.stringify(result.current.getStream('s1')?.tree)).toBe(before);
  });

  it('還不知道這一輪的串流編號：丟掉', async () => {
    const { onEvent } = await started();
    act(() => onEvent(touched(0, 3600)));
    expect(usePresenceTurns.getState().turns.s1).toBeUndefined();
  });

  it('這一輪完成就清掉', async () => {
    const { onEvent, onDone, start } = await started();
    act(() => onEvent(start));
    act(() => onEvent(touched(0, 3600)));
    await act(async () => { await onDone({ ...start, type: 'touka_stream_terminal', generation: 'completed' }); });
    expect(usePresenceTurns.getState().turns.s1).toBeUndefined();
  });

  it('這一輪出錯也清掉', async () => {
    const { onEvent, onError, start } = await started();
    act(() => onEvent(start));
    act(() => onEvent(touched(0, 3600)));
    await act(async () => { onError(new Error('x')); });
    expect(usePresenceTurns.getState().turns.s1).toBeUndefined();
  });

  it('接回串流：先用狀態帶的倒數，重播的起始事件不把它設回去', async () => {
    const start = { type: 'touka_stream_started', session_id: 's1', stream_id: 'st-2', user_parent_id: 'user', assistant_node_id: 'reply' };
    h.fetch.mockImplementation(async (_origin: string, path: string) => ({ ok: true, status: 200, json: async () =>
      path.endsWith('/stream/state')
        ? { state: { session_id: 's1', stream_id: 'st-2', status: 'active', last_seq: 3, started_at: 1, started: start, terminal: null,
          lapse_in_seconds: 120, presence_touch: 3 } }
        : { streams: [] } }));
    h.prepare.mockResolvedValue({ id: 's1', title: 't', updatedAt: 1, revision: 'r', messages: { currentId: 'user', messages: {
      user: { id: 'user', role: 'user', content: 'hi', parentId: null, childrenIds: [] } } } });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    const now = getSystemEpoch();
    await act(async () => { await result.current.checkSessionStream('s1'); });
    expect(h.resume).toHaveBeenCalledTimes(1);
    const entry = usePresenceTurns.getState().turns.s1;
    expect(entry).toMatchObject({ touch: 3, streamId: 'st-2' });
    expect(entry.deadline - now).toBeLessThan(121_000);
    const onEvent = h.resume.mock.calls[0][6] as (event: Record<string, unknown>) => void;
    act(() => onEvent(touched(0, 3600)));
    expect(usePresenceTurns.getState().turns.s1.touch).toBe(3);
    expect(usePresenceTurns.getState().turns.s1.deadline - now).toBeLessThan(121_000);
  });

  it('接回串流：等廠商的倒數扣掉伺服器與本機時鐘的差，不從頭數（ADR-0373）', async () => {
    const start = { type: 'touka_stream_started', session_id: 's1', stream_id: 'st-3', user_parent_id: 'user', assistant_node_id: 'reply' };
    const serverNow = getSystemEpoch() + 3_600_000; // 伺服器快一小時
    h.fetch.mockImplementation(async (_origin: string, path: string) => ({ ok: true, status: 200, json: async () =>
      path.endsWith('/stream/state')
        ? { state: { session_id: 's1', stream_id: 'st-3', status: 'active', last_seq: 3, started_at: 1, started: start, terminal: null,
          server_now_ms: serverNow } }
        : { streams: [] } }));
    h.prepare.mockResolvedValue({ id: 's1', title: 't', updatedAt: 1, revision: 'r', messages: { currentId: 'user', messages: {
      user: { id: 'user', role: 'user', content: 'hi', parentId: null, childrenIds: [] } } } });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.checkSessionStream('s1'); });
    const onEvent = h.resume.mock.calls[0][6] as (event: Record<string, unknown>) => void;
    act(() => onEvent({ type: 'touka_progress', kind: 'provider_wait', state: 'waiting', seconds: 120,
      until_ms: serverNow + 30_000, attempt: 1, max: 8 }));
    const left = result.current.getStream('s1')!.tree.messages.reply.progress!.provider_wait.deadline! - getSystemEpoch();
    expect(left).toBeGreaterThan(20_000);
    expect(left).toBeLessThanOrEqual(30_000);
  });

  it('正在收的串流：倒數用本機時鐘加剩下的秒數', async () => {
    const { result, onEvent, start } = await started();
    act(() => onEvent(start));
    const now = getSystemEpoch();
    act(() => onEvent({ type: 'touka_progress', kind: 'provider_wait', state: 'waiting', seconds: 80, until_ms: 5, attempt: 1, max: 8 }));
    const stream = result.current.getStream('s1')!;
    expect(stream.tree.messages[stream.assistantMsgId].progress!.provider_wait.deadline).toBeGreaterThanOrEqual(now + 80_000);
  });
});

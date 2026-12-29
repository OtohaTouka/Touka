import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session } from '@/lib/types';
import type { SessionChange } from '@/lib/session_persistence';
import type { StartStreamParams } from '../StreamRegistryProvider';
import { getSystemEpoch } from '@/lib/time_utils';

const h = vi.hoisted(() => ({
  sessions: [] as Session[], save: vi.fn(), wire: vi.fn(), fetch: vi.fn(),
  register: vi.fn(), complete: vi.fn(), begin: vi.fn(), prepare: vi.fn(), resume: vi.fn(),
  scope: { proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 },
}));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions,
  getSession: (id: string) => h.sessions.find(session => session.id === id),
  setSessions: (action: React.SetStateAction<Session[]>) => {
    if (typeof action === 'function') { action(h.sessions); h.sessions = action(h.sessions); } else h.sessions = action;
  },
  syncSession: h.save,
  updateSession: (id: string, change: SessionChange) => {
    const current = h.sessions.find(session => session.id === id)!;
    const first = change(current);
    expect(change(current)).toEqual(first);
    h.sessions = h.sessions.map(session => session.id === id ? first : session);
    return h.save(first);
  },
  beginProducer: h.begin, completeProducer: h.complete, prepareResume: h.prepare, scopeKey: 'scope-a',
  getPersistence: () => ({ status: 'unknown', error_code: 1307 }),
}) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: h.register }) }));
vi.mock('../../connections', () => ({
  fetchChatStream: h.wire, fetchTouka: h.fetch, getActiveProxyUrl: () => 'http://x', resumeChatStream: h.resume,
  captureRequestScope: () => h.scope, isRequestScopeCurrent: (scope: unknown) => scope === h.scope,
}));
vi.mock('@/hooks/useArtifacts', () => ({ useArtifacts: { getState: () => ({}) } }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code, getErrorCode: () => undefined,
  getResponseErrorCode: async (res: { errorCode?: string }) => res.errorCode }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

import { toast } from 'sonner';
import { StreamRegistryProvider, useStreamRegistry } from '../StreamRegistryProvider';
import { useInterjectionStore } from '@/lib/chat/interjectionStore';

const params = (): StartStreamParams => ({
  sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'user', resolvedInput: 'user',
  attachment: null, parentId: null, model: 'synthetic', protocol: 'openai', proxyUrl: 'http://x',
  authLevel: 'Manual', activeSkills: [],
});
const wrapper = ({ children }: { children: React.ReactNode }) => <StreamRegistryProvider>{children}</StreamRegistryProvider>;
describe('actual registry user-turn persistence barrier', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.sessions = [{ id: 's1', title: 'title', messages: [], updatedAt: 1 }];
    h.fetch.mockResolvedValue({ ok: true, json: async () => ({ streams: [] }) });
    h.wire.mockResolvedValue(undefined);
    h.begin.mockReturnValue({ sessionId: 's1', scope: h.scope, generation: 0 });
    h.save.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'user' });
    h.complete.mockResolvedValue({ status: 'unknown', error_code: 1302 });
  });
  it('waits for a full user save; repeated start during the wait sends only once', async () => {
    let finish!: (value: unknown) => void;
    h.save.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let start!: ReturnType<typeof result.current.startStream>;
    act(() => { start = result.current.startStream(params()); });
    await act(async () => {});
    const sentEarly = h.wire.mock.calls.length;
    let second: unknown;
    await act(async () => { second = await result.current.startStream(params()); });
    await act(async () => { finish({ status: 'saved', representation: 'full', revision: 'user' }); await start; });
    expect(sentEarly).toBe(0);
    expect(h.save).toHaveBeenCalledTimes(1);
    expect(second).toBe(false);
    expect(h.wire).toHaveBeenCalledTimes(1);
  });
  it('專案用存好之後的：排在前面的「放進專案」被拒絕，送給模型的不能還是那一個（ADR-0378）', async () => {
    h.sessions[0].project_id = 'theirs';
    h.save.mockImplementation(async () => {
      h.sessions = h.sessions.map(session => ({ ...session, project_id: 'old' }));
      return { status: 'saved', representation: 'full', revision: 'user' };
    });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    expect(h.wire.mock.calls[0][1]).toMatchObject({ project_id: 'old', session_id: 's1' });
  });
  it.each([
    { status: 'failed', error_code: 1302 }, { status: 'unknown', error_code: 1302 },
    { status: 'saved', representation: 'text', revision: 'text' }, { status: 'skipped', reason: 'no_text' },
  ])('does not send a model request after $status/$representation/$reason', async outcome => {
    h.save.mockResolvedValue(outcome);
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let started: unknown;
    await act(async () => { started = await result.current.startStream(params()); });
    expect(h.wire).not.toHaveBeenCalled();
    expect(started).toBe(false);
    expect(h.sessions[0].messages.currentId).toBeTruthy();
  });
  it.each(['null', 'throw'])('producer admission %s stops the active indicator without a model call', async mode => {
    if (mode === 'null') h.begin.mockReturnValue(null);
    else h.begin.mockImplementation(() => { throw new Error('synthetic admission failure'); });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let outcome: unknown;
    await act(async () => { outcome = await result.current.startStream(params()).catch(() => 'rejected'); });
    expect(h.wire).not.toHaveBeenCalled();
    expect(result.current.activeCount).toBe(0);
    expect(result.current.getStream('s1')?.status).toBe('error');
    expect(outcome).toBe(false);
  });
  it('a late user save cannot recreate an entry removed by stop', async () => {
    let finish!: (value: unknown) => void;
    h.save.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let pending!: Promise<boolean>;
    act(() => { pending = result.current.startStream(params()); });
    act(() => result.current.stopStream('s1'));
    await act(async () => { finish({ status: 'saved', representation: 'full', revision: 'r1' }); await pending; });
    expect(h.wire).not.toHaveBeenCalled();
    expect(result.current.getStream('s1')).toBeUndefined();
    expect(result.current.activeCount).toBe(0);
  });
  it('user append preserves nodes newer than the displayed base snapshot', async () => {
    const node = { id: 'new', role: 'assistant', content: 'newer', parentId: null, childrenIds: [] };
    h.sessions[0].messages = { messages: { new: node }, currentId: 'new' };
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    expect(h.save.mock.calls[0][0].messages.messages.new).toEqual(node);
    expect(result.current.getStream('s1')?.tree.messages.new).toEqual(node);
  });
  it('user turn and finished reply carry their times; existing times are never replaced', async () => {
    const node = { id: 'hb', role: 'assistant', content: 'heartbeat', parentId: null, childrenIds: [], timestamp: 42 };
    h.sessions[0].messages = { messages: { hb: node }, currentId: 'hb' };
    const before = getSystemEpoch();
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream({ ...params(), parentId: 'hb' }); });
    const state = result.current.getStream('s1')!;
    const userId = state.tree.messages[state.assistantMsgId].parentId!;
    const saved = h.save.mock.calls[0][0].messages;
    const sentAt = saved.messages[userId].timestamp;
    expect(sentAt).toBeGreaterThanOrEqual(before);
    expect(saved.messages.hb).toEqual({ ...node, childrenIds: [userId] });
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: userId, assistant_node_id: state.assistantMsgId };
    await act(async () => {
      h.wire.mock.calls[0][5](started);
      h.wire.mock.calls[0][2]('answer');
      await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'completed',
        persistence: { status: 'saved', representation: 'text', revision: 'text' } });
    });
    const change: SessionChange = h.complete.mock.calls[0][1];
    const final = change(h.sessions[0]).messages;
    expect(final.messages[state.assistantMsgId].timestamp).toBeGreaterThanOrEqual(sentAt);
    expect(final.messages[userId].timestamp).toBe(sentAt);
    expect(final.messages.hb).toEqual({ ...node, childrenIds: [userId] });
  });
  it('會存檔的對話只送這一則；舊版伺服器認不得（422）就整段再送一次，只有一次（ADR-0386）', async () => {
    // 後端在家對話本身不再插一份家對話（2026-10-29），靠的是整條線性路徑：伺服器從存檔組，或這裡送整段
    const node = (id: string, role: 'user' | 'assistant', parentId: string | null, child: string | null) =>
      ({ id, role, content: `${id}-text`, parentId, childrenIds: child ? [child] : [] });
    h.sessions[0].messages = { currentId: 'a2', messages: {
      u1: node('u1', 'user', null, 'a1'), a1: node('a1', 'assistant', 'u1', 'u2'),
      u2: node('u2', 'user', 'a1', 'a2'), a2: node('a2', 'assistant', 'u2', null),
    } };
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream({ ...params(), parentId: 'a2', resolvedInput: 'latest' }); });
    expect(h.wire.mock.calls[0][0]).toEqual([{ role: 'user', content: 'latest' }]);
    expect(h.wire.mock.calls[0][1].ui_persistence).toMatchObject({ mode: 'persistent', stored_history: true });
    const refused = Object.assign(new Error('HTTP Error 422'), { status: 422 });
    await act(async () => { h.wire.mock.calls[0][4](refused); });
    expect(h.wire).toHaveBeenCalledTimes(2);
    expect(result.current.getStream('s1')?.status).not.toBe('error'); // 補送那一次還在跑，不能先說出錯
    expect(h.wire.mock.calls[1][0]).toEqual([
      { role: 'user', content: 'u1-text' }, { role: 'assistant', content: 'a1-text' },
      { role: 'user', content: 'u2-text' }, { role: 'assistant', content: 'a2-text' },
      { role: 'user', content: 'latest' },
    ]);
    const { stored_history: asked, ...first } = h.wire.mock.calls[0][1].ui_persistence;
    expect(asked).toBe(true);
    expect(h.wire.mock.calls[1][1].ui_persistence).toEqual(first); // 同一輪、同樣的編號與版本
    await act(async () => { h.wire.mock.calls[1][4](refused); });
    expect(h.wire).toHaveBeenCalledTimes(2);
    expect(result.current.getStream('s1')?.status).toBe('error');
  });
  it.each([undefined, 400, 401, 409, 413, 429, 500, 503])('只有 422 才補送：%s 不再送一次，這一則標成出錯', async (status) => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    await act(async () => { h.wire.mock.calls[0][4](Object.assign(new Error('refused'), { status })); });
    expect(h.wire).toHaveBeenCalledTimes(1);
    expect(result.current.getStream('s1')?.status).toBe('error');
  });
  it('actual request carries the confirmed revision and fixed user/assistant ids', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    expect(h.wire.mock.calls[0][1]).toMatchObject({ requestScope: h.scope, ui_persistence: {
      mode: 'persistent', revision: 'user', assistant_node_id: state.assistantMsgId,
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId,
    } });
  });
  it('actual typed terminal waits for full persistence before removing the rich entry', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
    let resolve!: (value: unknown) => void;
    h.complete.mockReturnValue(new Promise(done => { resolve = done; }));
    let terminal!: Promise<void>;
    act(() => {
      h.wire.mock.calls[0][5](started);
      h.wire.mock.calls[0][2]('answer');
      terminal = h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'completed',
        persistence: { status: 'saved', representation: 'text', revision: 'text' } });
    });
    expect(h.complete).toHaveBeenCalledWith(expect.anything(), expect.any(Function),
      { status: 'saved', representation: 'text', revision: 'text' }, 'completed');
    expect(result.current.getStream('s1')?.tree.messages[state.assistantMsgId].content).toBe('answer');
    await act(async () => { resolve({ status: 'saved', representation: 'full', revision: 'full' }); await terminal; });
    expect(result.current.getStream('s1')).toBeUndefined();
  });
  // ADR-0231 決定 6：模型失敗、後端沒寫，畫面把標成失敗的這一則交去存一次；存好就收掉，下一則直接送
  it('a model failure the backend did not write is handed over marked as failed and the next turn can start', async () => {
    h.complete.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'full' });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
    const persistence = { status: 'skipped', reason: 'generation_failed' } as const;
    await act(async () => {
      h.wire.mock.calls[0][5](started);
      h.wire.mock.calls[0][2]('part');
      await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'error', persistence });
    });
    expect(h.complete).toHaveBeenCalledTimes(1);
    expect(h.complete.mock.calls[0][2]).toEqual(persistence);
    expect(h.complete.mock.calls[0][3]).toBe('error');
    const change: SessionChange = h.complete.mock.calls[0][1];
    expect(change(h.sessions[0]).messages.messages[state.assistantMsgId]).toMatchObject({ content: 'part', generationFailed: true });
    expect(result.current.getStream('s1')).toBeUndefined();
    await act(async () => { expect(await result.current.startStream(params())).toBe(true); });
  });
  // ADR-0318：被停止的這一則標 generationStopped，下一輪送給模型時帶記號
  it('a reply the backend reports as cancelled is handed over marked as stopped', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
    await act(async () => {
      h.wire.mock.calls[0][5](started);
      h.wire.mock.calls[0][2]('part');
      await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'cancelled',
        persistence: { status: 'skipped', reason: 'no_text' } });
    });
    const change: SessionChange = h.complete.mock.calls[0][1];
    expect(change(h.sessions[0]).messages.messages[state.assistantMsgId])
      .toMatchObject({ content: 'part', generationStopped: true });
  });
  // 背景跑完的那段沒有人會接手佇列：關掉網頁就沒了，所以記在那一則；正在看的那段由輸入框送出或放回
  it.each([['s2', ['沒送達的']], ['s1', undefined]])('輸入框開著 %s：存回去的那則帶著 %j', async (composing, expected) => {
    useInterjectionStore.setState({ composing, bySession: { s1: [
      { id: 'i1', text: '沒送達的', urgent: false, status: 'queued', step: null, created_at: 1 }] } });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
    await act(async () => {
      h.wire.mock.calls[0][5](started);
      await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'completed',
        persistence: { status: 'saved', representation: 'text', revision: 'text' } });
    });
    const change: SessionChange = h.complete.mock.calls[0][1];
    const saved = change(h.sessions[0]).messages.messages[state.assistantMsgId].interjections;
    expect(saved?.map(({ text }: { text: string }) => text)).toEqual(expected);
    expect(useInterjectionStore.getState().bySession.s1).toHaveLength(1);
    useInterjectionStore.setState({ composing: null, bySession: {} });
  });
  it('在背景做完兩輪：同一句只記在第一則；送達過、回應晚到才放回佇列的，不改成沒送達', async () => {
    const item = (id: string) => ({ id, text: id, urgent: false, status: 'queued' as const, step: null, created_at: 1 });
    useInterjectionStore.setState({ composing: 's2', bySession: {} });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    const turn = async (n: number, during: (send: (event: object) => void) => void) => {
      await act(async () => { await result.current.startStream(params()); });
      const state = result.current.getStream('s1')!;
      const [, , , done, , event] = h.wire.mock.calls[n];
      const started = { type: 'touka_stream_started', session_id: 's1', stream_id: `stream${n}`,
        user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
      await act(async () => {
        event(started);
        during(event);
        await done({ ...started, type: 'touka_stream_terminal', generation: 'completed',
          persistence: { status: 'saved', representation: 'text', revision: 'text' } });
      });
      h.sessions = [(h.complete.mock.calls[n][1] as SessionChange)(h.sessions[0])];
      return h.sessions[0].messages.messages[state.assistantMsgId].interjections
        ?.map((one: { id: string; status: string }) => [one.id, one.status]);
    };
    h.complete.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'full' });
    const { add } = useInterjectionStore.getState();
    expect(await turn(0, event => {
      event({ type: 'interjection_delivered', interjection_id: 'heard', step: 1, urgent: false, text: 'heard' });
      add('s1', item('heard'));
      add('s1', item('late'));
    })).toEqual([['heard', 'delivered'], ['late', 'undelivered']]);
    expect(await turn(1, () => {})).toBeUndefined();
    useInterjectionStore.setState({ composing: null, bySession: {} });
  });
  // 後端遇到同一個靈魂的舊名字會留著原字串；本機寫成別的字串，剪裁之後就接不上（trim_graft 比 agent_id）
  it.each([['ToukaSoulAlice', 'Alice', 'ToukaSoulAlice'], ['Bob', 'Alice', 'Alice'], [undefined, 'Alice', 'Alice']])(
    '收尾存檔：原本綁 %s、這一輪用 %s，存成 %s', async (bound, model, expected) => {
      h.sessions = [{ ...h.sessions[0], agent_id: bound }];
      const { result } = renderHook(() => useStreamRegistry(), { wrapper });
      await act(async () => { await result.current.startStream({ ...params(), model }); });
      const state = result.current.getStream('s1')!;
      const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
        user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
      await act(async () => {
        h.wire.mock.calls[0][5](started);
        h.wire.mock.calls[0][2]('answer');
        await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation: 'completed',
          persistence: { status: 'saved', representation: 'text', revision: 'text' } });
      });
      const change: SessionChange = h.complete.mock.calls[0][1];
      expect(change(h.sessions[0]).agent_id).toBe(expected);
    });
  // 自己中止算停止；網路錯誤不標（不知道後端有沒有跑完）
  it.each([['AbortError', true], ['TypeError', undefined]] as const)('onError %s marks stopped=%s', async (name, stopped) => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    await act(async () => { await h.wire.mock.calls[0][4](Object.assign(new Error('x'), { name })); });
    expect(result.current.getStream('s1')?.tree.messages[state.assistantMsgId].generationStopped).toBe(stopped);
  });
  it.each(['error', 'cancelled'] as const)('incognito %s has skipped persistence and can start another turn', async generation => {
    h.sessions[0].incognito = true;
    h.save.mockResolvedValue({ status: 'skipped', reason: 'incognito' });
    h.complete.mockResolvedValue({ status: 'skipped', reason: 'incognito' });
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream({ ...params(), incognito: true }); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId };
    await act(async () => {
      h.wire.mock.calls[0][5](started);
      await h.wire.mock.calls[0][3]({ ...started, type: 'touka_stream_terminal', generation,
        persistence: { status: 'skipped', reason: 'incognito' } });
    });
    expect(h.complete.mock.calls[0][3]).toBe(generation);
    expect(result.current.activeCount).toBe(0);
    expect(h.fetch.mock.calls.some(([, path]) => /\/sessions\//.test(path))).toBe(false);
    await act(async () => { expect(await result.current.startStream({ ...params(), incognito: true })).toBe(true); });
    expect(h.wire).toHaveBeenCalledTimes(2);
  });
  it('stopping a known stream fences the request and retains its unsaved tree', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    act(() => {
      h.wire.mock.calls[0][5]({ type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
        user_parent_id: state.tree.messages[state.assistantMsgId].parentId, assistant_node_id: state.assistantMsgId });
      h.wire.mock.calls[0][2]('partial');
    });
    h.fetch.mockClear().mockResolvedValue({ ok: true, json: async () => ({ status: 'success' }) });
    await act(async () => { result.current.stopStream('s1'); });
    expect(h.fetch.mock.calls[0][1]).toBe('/v1/ui/sessions/s1/stop?stream_id=stream');
    expect(h.fetch.mock.calls[0][2]).toMatchObject({ requestScope: h.scope, method: 'POST' });
    expect(result.current.getStream('s1')?.tree.messages[state.assistantMsgId].content).toBe('partial');
    expect(result.current.activeCount).toBe(0);
  });
  it.each([true, false])('stop before started resolves the exact admitted coordinates; matching=%s', async matching => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId,
      assistant_node_id: matching ? state.assistantMsgId : 'different-turn' };
    h.fetch.mockClear().mockResolvedValue({ ok: true, status: 200, json: async () => ({ state: {
      session_id: 's1', stream_id: 'stream', status: 'active', last_seq: 0, started_at: 1, started, terminal: null,
    } }) });
    await act(async () => { result.current.stopStream('s1'); result.current.stopStream('s1'); });
    expect(h.fetch.mock.calls.filter(([, path]) => path.endsWith('/stream/state'))).toHaveLength(1);
    const stops = h.fetch.mock.calls.filter(([, , options]) => options?.method === 'POST');
    expect(stops).toHaveLength(matching ? 1 : 0);
    if (matching) expect(stops[0][1]).toBe('/v1/ui/sessions/s1/stop?stream_id=stream');
    expect(h.complete).toHaveBeenCalledTimes(1);
    expect(state.controller.signal.aborted).toBe(true);
    expect(result.current.activeCount).toBe(0);
  });
  it('stop before any stream is registered still tells the server to stop this conversation', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    h.fetch.mockClear().mockResolvedValue({ ok: true, status: 200, json: async () => ({ state: null }) });
    await act(async () => { result.current.stopStream('s1'); });
    const stops = h.fetch.mock.calls.filter(([, , options]) => options?.method === 'POST');
    expect(stops).toHaveLength(1);
    expect(stops[0][1]).toBe('/v1/ui/sessions/s1/stop');
    expect(stops[0][2]).toMatchObject({ requestScope: h.scope, method: 'POST' });
    expect(state.controller.signal.aborted).toBe(true);
    expect(result.current.activeCount).toBe(0);
  });
  it.each([
    ['the conversation cannot be read yet (incognito)', () => ({ ok: false, status: 403, json: async () => ({}) })],
    ['only the previous turn\'s finished stream is left', () => ({ ok: true, status: 200, json: async () => ({ state: {
      session_id: 's1', stream_id: 'old', status: 'done', last_seq: 3, started_at: 1, terminal: null,
      started: { type: 'touka_stream_started', session_id: 's1', stream_id: 'old', user_parent_id: 'old-user', assistant_node_id: 'old-reply' },
    } }) })],
  ])('stop with no running stream still sends the conversation stop when %s', async (_case, stateResponse) => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    h.fetch.mockClear().mockImplementation(async (_origin: string, path: string) =>
      path.endsWith('/stream/state') ? stateResponse() : { ok: true, status: 200, json: async () => ({ status: 'success' }) });
    await act(async () => { result.current.stopStream('s1'); });
    const stops = h.fetch.mock.calls.filter(([, , options]) => options?.method === 'POST');
    expect(stops.map(([, path]) => path)).toEqual(['/v1/ui/sessions/s1/stop']);
  });
  it.each([true, false])('a stream that starts between reading and stopping is stopped by name only if it is this turn; matching=%s', async matching => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params()); });
    const state = result.current.getStream('s1')!;
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
      user_parent_id: state.tree.messages[state.assistantMsgId].parentId,
      assistant_node_id: matching ? state.assistantMsgId : 'different-turn' };
    let reads = 0;
    h.fetch.mockClear().mockImplementation(async (_origin: string, path: string) => {
      if (path.endsWith('/stream/state')) {
        reads += 1;
        return { ok: true, status: 200, json: async () => ({ state: reads === 1 ? null : {
          session_id: 's1', stream_id: 'stream', status: 'active', last_seq: 0, started_at: 1, started, terminal: null,
        } }) };
      }
      return path.endsWith('/stop') ? { ok: false, status: 404, json: async () => ({}) }
        : { ok: true, status: 200, json: async () => ({ status: 'success' }) };
    });
    await act(async () => { result.current.stopStream('s1'); });
    const stops = h.fetch.mock.calls.filter(([, , options]) => options?.method === 'POST');
    expect(stops.map(([, path]) => path)).toEqual(matching
      ? ['/v1/ui/sessions/s1/stop', '/v1/ui/sessions/s1/stop?stream_id=stream']
      : ['/v1/ui/sessions/s1/stop']);
  });
  describe('whether the stop arrived', () => {
    const NOT_SENT = /^停止沒有送到/;
    const ok = { ok: true, status: 200, json: async () => ({ status: 'success' }) };
    const failed = { ok: false, status: 500, json: async () => ({}) };
    const notFound = { ...failed, status: 404 };
    type Turn = { user: string; assistant: string };
    const other: Turn = { user: 'x', assistant: 'y' };
    /** 依序讀到的登記；函式收到這一輪的座標。 */
    const reads = (...states: unknown[]) => {
      let next = 0;
      return (turn: Turn) => {
        const state = states[Math.min(next++, states.length - 1)];
        return { ok: true, status: 200, json: async () => ({ state: typeof state === 'function' ? state(turn) : state }) };
      };
    };
    const stream = (status: string, { user, assistant }: Turn) => ({ session_id: 's1', stream_id: 'found', status, last_seq: 0,
      started_at: 1, terminal: null, started: { type: 'touka_stream_started', session_id: 's1', stream_id: 'found',
        user_parent_id: user, assistant_node_id: assistant } });
    /** 送一則、按停止；`known` 是這一頁已經收到開始座標。回停止之後說了什麼。 */
    let registry: () => ReturnType<typeof useStreamRegistry>;
    type Answers = { state?: (turn: Turn) => unknown; stop: (path: string, signal: AbortSignal) => unknown };
    async function stop(known: boolean, answers: Answers, incognito = false) {
      if (incognito) h.complete.mockResolvedValue({ status: 'skipped', reason: 'incognito' });
      const { result } = renderHook(() => useStreamRegistry(), { wrapper });
      await act(async () => { await result.current.startStream({ ...params(), incognito }); });
      const state = result.current.getStream('s1')!;
      const turn = { user: state.tree.messages[state.assistantMsgId].parentId!, assistant: state.assistantMsgId };
      if (known) act(() => { h.wire.mock.calls[0][5]({ type: 'touka_stream_started', session_id: 's1', stream_id: 'stream',
        user_parent_id: turn.user, assistant_node_id: turn.assistant }); });
      h.fetch.mockClear().mockImplementation(async (_origin: string, path: string, options: { signal: AbortSignal }) =>
        path.endsWith('/stream/state') ? answers.state!(turn) : answers.stop(path, options.signal));
      await act(async () => { result.current.stopStream('s1'); });
      // 不管有沒有送到，畫面都先停下來
      expect(result.current.activeCount).toBe(0);
      registry = () => result.current;
      return vi.mocked(toast.error).mock.calls;
    }
    const offline = () => { throw new TypeError('Failed to fetch'); };
    const clickAgain = (times = 1) => act(async () => {
      const { onClick } = vi.mocked(toast.error).mock.lastCall![1]!.action as unknown as { onClick: () => void };
      for (let n = 0; n < times; n++) onClick();
    });
    it.each<[string, boolean, Answers]>([
      ['the network is down', true, { stop: offline }],
      ['the server answers with an error', true, { stop: () => failed }],
      ['something that is not Touka answers 404', true, { stop: () => notFound }],
      ['nothing had started and the network is down', false, { state: offline, stop: offline }],
      ['nothing had started and the server answers with an error', false, { state: reads(null), stop: () => failed }],
      ['the state cannot be understood', false, { state: reads({ odd: true }), stop: () => ok }],
      ['the state cannot be understood after the server says something is running', false,
        { state: reads(null, { odd: true }), stop: () => notFound }],
      ['another turn is running, so nothing was sent', false, { state: reads(stream('active', other)), stop: () => ok }],
      ['something that is not Touka answers 404 to everything', false, { state: () => notFound, stop: () => notFound }],
      ['only the turn before this one is known to be over', false, { state: reads(stream('done', other)), stop: () => notFound }],
    ])('says so when %s', async (_case, known, answers) => {
      const said = await stop(known, answers);
      expect(said).toHaveLength(1);
      expect(said[0][0]).toMatch(NOT_SENT);
      // 要人看到：不會自己消失
      expect(said[0][1]).toMatchObject({ duration: Infinity, closeButton: true });
    });
    const active = (turn: Turn) => stream('active', turn);
    it('says so when nothing answers at all', async () => {
      const limit = new AbortController();
      const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(limit.signal);
      try {
        // 連 signal 都不理的（例如卡在續登入）也一樣
        const never = vi.fn<Answers['stop']>(() => new Promise(() => {}));
        const said = await stop(true, { stop: never });
        expect(said).toHaveLength(0);
        await act(async () => { limit.abort(); });
        expect(said).toHaveLength(1);
        expect(timeout).toHaveBeenCalledWith(15_000);
        expect(h.fetch.mock.calls.map(([, , options]) => options.signal)).toEqual([limit.signal]);
      } finally { timeout.mockRestore(); }
    });
    it('every request of one stop shares its time limit', async () => {
      const timeout = vi.spyOn(AbortSignal, 'timeout');
      try {
        await stop(false, { state: reads(null, active), stop: () => notFound });
        expect(timeout).toHaveBeenCalledTimes(1);
        const signals = h.fetch.mock.calls.map(([, , options]) => options.signal);
        expect(signals).toEqual(Array(4).fill(timeout.mock.results[0].value));
      } finally { timeout.mockRestore(); }
    });
    it.each([true, false])('the button sends the stop again until it arrives (incognito: %s)', async incognito => {
      const answers = { state: reads(active), stop: vi.fn<Answers['stop']>(() => failed) };
      const said = await stop(true, answers, incognito);
      // 無痕那一輪這時已經從登錄表拿掉了
      expect(!!registry().getStream('s1')).toBe(!incognito);
      await clickAgain(2); // 連按只送一次
      expect(said).toHaveLength(2);
      expect(toast.success).not.toHaveBeenCalled();
      answers.stop.mockReturnValue(ok);
      await clickAgain();
      expect(said).toHaveLength(2);
      expect(toast.success).toHaveBeenCalledTimes(1);
      expect(answers.stop.mock.calls.map(([path]) => path.split('=')[1])).toEqual(['stream', 'found', 'found']);
    });
    const denied = { ...failed, status: 403, errorCode: 'AUTH_PERMISSION_DENIED' };
    it.each<[string, boolean, NonNullable<Answers['state']>]>([
      ['this turn is over', false, reads((turn: Turn) => stream('done', turn))],
      ['nothing is registered any more', false, reads(null)],
      ['nothing is registered any more (incognito)', true, () => denied],
      ['another turn is running', false, reads(stream('active', other))],
    ])('a late press stops nothing else when %s', async (_case, incognito, state) => {
      const answers = { state, stop: vi.fn<Answers['stop']>(() => failed) };
      const said = await stop(true, answers, incognito);
      await clickAgain();
      expect(answers.stop).toHaveBeenCalledTimes(1);
      expect(said).toHaveLength(1);
      expect(toast.success).toHaveBeenCalledTimes(1);
    });
    it.each<[string, boolean, NonNullable<Answers['state']>]>([
      ['the state cannot be read', false, () => failed],
      ['the state cannot be read (incognito)', true, () => failed],
      ['this account may not read it', false, () => denied],
      ['the network is down', false, offline],
    ])('a late press says so again when %s', async (_case, incognito, state) => {
      const answers = { state, stop: vi.fn<Answers['stop']>(() => failed) };
      const said = await stop(true, answers, incognito);
      await clickAgain();
      expect(answers.stop).toHaveBeenCalledTimes(1);
      expect(said).toHaveLength(2);
      expect(toast.success).not.toHaveBeenCalled();
    });
    it('a late press waits while the next message of this chat has not started', async () => {
      // 後端停的是整段對話，下一則會一起被停掉
      const answers = { state: reads(active), stop: vi.fn<Answers['stop']>(() => failed) };
      const said = await stop(true, answers, true);
      await act(async () => { expect(await registry().startStream({ ...params(), incognito: true })).toBe(true); });
      await clickAgain();
      expect(answers.stop).toHaveBeenCalledTimes(1);
      expect(said).toHaveLength(2);
      const next = registry().getStream('s1')!;
      act(() => { h.wire.mock.lastCall![5]({ type: 'touka_stream_started', session_id: 's1', stream_id: 'next',
        user_parent_id: next.tree.messages[next.assistantMsgId].parentId, assistant_node_id: next.assistantMsgId }); });
      await clickAgain();
      expect(answers.stop).toHaveBeenCalledTimes(2);
    });
    it('a press after signing in again says so, without a button that cannot work', async () => {
      const scope = h.scope;
      try {
        const said = await stop(true, { stop: offline });
        h.scope = { ...scope, authEpoch: 2 };
        await clickAgain();
        expect(said).toHaveLength(2);
        expect(said[1][0]).toMatch(NOT_SENT);
        expect(said[1][1]!.action).toBeFalsy();
      } finally { h.scope = scope; }
    });
    it('a late press before this turn had started waits until it is seen running', async () => {
      // 不指名的停止會停到別的分頁剛送的、或正在跑的心跳
      const answers = { state: reads(null, null, stream('active', other), active), stop: vi.fn<Answers['stop']>(() => failed) };
      const said = await stop(false, answers);
      await clickAgain();
      await clickAgain();
      expect(answers.stop).toHaveBeenCalledTimes(1);
      expect(said).toHaveLength(3);
      answers.stop.mockReturnValue(ok);
      await clickAgain();
      expect(answers.stop.mock.lastCall![0]).toBe('/v1/ui/sessions/s1/stop?stream_id=found');
      expect(toast.success).toHaveBeenCalledTimes(1);
    });
    it.each<[string, boolean, Answers]>([
      ['it arrived', true, { stop: () => ok }],
      ['it arrived before anything had started', false, { state: reads(null), stop: () => ok }],
      ['this turn was already over before it was seen to start', false, { state: reads((turn: Turn) => stream('done', turn)), stop: offline }],
      ['this turn was already over and another one runs', true, { stop: () => ({ ...notFound, errorCode: 'STREAM_NOT_FOUND' }) }],
      ['this turn ended between reading and stopping', false, { state: reads(null, (turn: Turn) => stream('done', turn)), stop: () => notFound }],
    ])('says nothing when %s', async (_case, known, answers) => {
      expect(await stop(known, answers)).toHaveLength(0);
      expect(toast.success).not.toHaveBeenCalled();
    });
    it('says nothing about an account that is no longer signed in here', async () => {
      const scope = h.scope;
      try {
        expect(await stop(true, { stop: async () => { await null; h.scope = { ...scope, authEpoch: 2 }; return offline(); } })).toHaveLength(0);
      } finally { h.scope = scope; }
    });
  });
  describe('reload while the finished turn is still in the stream buffer', () => {
    const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'stream', user_parent_id: 'user', assistant_node_id: 'reply' };
    const textSaved = { status: 'saved', representation: 'text', revision: 'r1' };
    const state = (terminal: object | null) => ({ state: { session_id: 's1', stream_id: 'stream', status: terminal ? 'done' : 'active',
      last_seq: 3, started_at: 1, started, terminal: terminal && { ...started, type: 'touka_stream_terminal', generation: 'completed', ...terminal } } });
    const stored = (revision: string) => ({ id: 's1', title: 'title', updatedAt: 1, revision, messages: { currentId: 'user', messages: {
      user: { id: 'user', role: 'user', content: 'user', parentId: null, childrenIds: [] } } } });
    async function reload(terminal: object | null, revision: string) {
      h.fetch.mockImplementation(async (_origin: string, path: string) => ({ ok: true, status: 200, json: async () =>
        path.endsWith('/stream/state') ? state(terminal) : { streams: [] } }));
      h.prepare.mockResolvedValue(stored(revision));
      const rendered = renderHook(() => useStreamRegistry(), { wrapper });
      await act(async () => { await rendered.result.current.checkSessionStream('s1'); });
      return rendered;
    }
    it('the store is already past that turn: no replay, no producer, nothing to save', async () => {
      const { result } = await reload({ persistence: textSaved }, 'r2');
      expect(h.prepare).toHaveBeenCalledWith('s1');
      expect(h.resume).not.toHaveBeenCalled();
      expect(h.begin).not.toHaveBeenCalled();
      expect(h.complete).not.toHaveBeenCalled();
      expect(result.current.getStream('s1')).toBeUndefined();
      expect(result.current.activeCount).toBe(0);
    });
    it('the page closed before its full save (same revision): replays to restore the rich tree', async () => {
      const { result } = await reload({ persistence: textSaved }, 'r1');
      expect(h.begin).toHaveBeenCalledTimes(1);
      expect(h.resume).toHaveBeenCalledTimes(1);
      expect(result.current.getStream('s1')?.assistantMsgId).toBe('reply');
    });
    it('a running stream is always followed', async () => {
      await reload(null, 'r2');
      expect(h.resume).toHaveBeenCalledTimes(1);
    });
    // live-refresh（ADR-0081 修訂 2026-12-08）：別處開始的回合，同一頁之後還能再查、接上
    it('recheck asks again after the once-per-session check, follows a running stream and says so', async () => {
      let running = false;
      h.fetch.mockImplementation(async (_origin: string, path: string) => ({ ok: true, status: 200, json: async () =>
        path.endsWith('/stream/state') ? (running ? state(null) : { state: null }) : { streams: [] } }));
      h.prepare.mockResolvedValue(stored('r1'));
      const { result } = renderHook(() => useStreamRegistry(), { wrapper });
      let outcomes: boolean[] = [];
      await act(async () => { outcomes = [await result.current.checkSessionStream('s1')]; });
      running = true;
      await act(async () => { outcomes.push(await result.current.checkSessionStream('s1')); });
      expect(h.resume).not.toHaveBeenCalled();
      await act(async () => { outcomes.push(await result.current.checkSessionStream('s1', { recheck: true })); });
      expect(outcomes).toEqual([false, false, true]);
      expect(h.resume).toHaveBeenCalledTimes(1);
      expect(result.current.getStream('s1')?.assistantMsgId).toBe('reply');
    });
    it('recheck does not replay a finished turn still in the buffer (the stored copy is read instead)', async () => {
      h.fetch.mockImplementation(async (_origin: string, path: string) => ({ ok: true, status: 200, json: async () =>
        path.endsWith('/stream/state') ? state({ persistence: textSaved }) : { streams: [] } }));
      h.prepare.mockResolvedValue(stored('r1'));
      const { result } = renderHook(() => useStreamRegistry(), { wrapper });
      let outcome: boolean | undefined;
      await act(async () => { outcome = await result.current.checkSessionStream('s1', { recheck: true }); });
      expect(outcome).toBe(false);
      expect(h.prepare).not.toHaveBeenCalled();
      expect(h.resume).not.toHaveBeenCalled();
    });
  });
});

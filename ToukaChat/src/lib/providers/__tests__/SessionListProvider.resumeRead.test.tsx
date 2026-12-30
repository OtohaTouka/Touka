/**
 * 重新整理之後，網頁讀一次存檔、確認要不要接回上一輪（ADR-0081）；讀取還沒回來時：
 * 這時送出的話照常開始新的一輪，晚回來的舊存檔不能蓋掉它，也不會再接回舊的一輪；其他動作照舊等讀完。
 * 假的伺服器真的記著存檔、比版本；兩個 provider 都是真的，只有串流是假的。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchChatStream, fetchTouka, resumeChatStream } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import { getLinearMessages, migrateFlatToTree, type TreeHistory } from '@/lib/tree_history';
import type { Session } from '@/lib/types';
import { patched } from '@/test/patched';
import { SessionListProvider, useSessionList } from '../SessionListProvider';
import { StreamRegistryProvider, useStreamRegistry } from '../StreamRegistryProvider';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(), fetchChatStream: vi.fn(), resumeChatStream: vi.fn(),
  captureRequestScope: () => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: () => true, subscribeCredentialScope: () => () => {},
}));
vi.mock('@/lib/error_handler', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: vi.fn() }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn(), success: vi.fn(), loading: vi.fn(), dismiss: vi.fn() } }));

const never = () => new Promise<void>(() => {});
const json = (body: unknown, status = 200) =>
  ({ ok: status === 200, status, json: async () => body, clone() { return this; } }) as unknown as Response;
const OLD_TURN = { currentId: 'a1', messages: {
  u1: { id: 'u1', role: 'user', content: '上一句', parentId: null, childrenIds: ['a1'] },
  a1: { id: 'a1', role: 'assistant', content: '上一則回覆', parentId: 'u1', childrenIds: [] },
} } as unknown as TreeHistory;
const started = { type: 'touka_stream_started', session_id: 's1', stream_id: 'old', user_parent_id: 'u1', assistant_node_id: 'a1' };
/** 上一輪還在跑：回覆還沒進存檔。 */
const UNANSWERED = { currentId: 'u1', messages: { u1: { ...OLD_TURN.messages.u1, childrenIds: [] } } } as TreeHistory;
const streamState = (status: 'done' | 'active') => ({ session_id: 's1', stream_id: 'old', status, last_seq: 4, started_at: 1, started,
  terminal: status === 'active' ? null : { ...started, type: 'touka_stream_terminal', generation: 'completed',
    persistence: { status: 'saved', representation: 'text', revision: 'r1' } } });

/** 存檔、版本，和要扣住的讀取：`hold` 個讀取拿到當時的存檔，但等放行才交給網頁。 */
const server = { stored: {} as Session, revision: 1, turn: 'done' as 'done' | 'active', hold: 0, held: [] as ((instead?: Response) => void)[] };
const snapshot = () => json({ exists: true, revision: `r${server.revision}`, session: structuredClone({ ...server.stored, last_activity_at: 1 }) });
const write = (body: Session) => { server.stored = { ...server.stored, ...body }; server.revision += 1; };
const calls = (method: string, path = /./) => vi.mocked(fetchTouka).mock.calls
  .filter(([, url, options]) => (options?.method ?? 'GET') === method && path.test(String(url)));

async function answer(path: string, options?: RequestInit): Promise<Response> {
  if (path.endsWith('/streams/active')) return json({ streams: [] });
  if (path.endsWith('/stream/state')) return json({ state: streamState(server.turn) });
  if (path.endsWith('/split')) return json({ status: 'nothing' });
  if (path === '/v1/ui/sessions') return json([server.stored]); // 清單沒有版本
  if (options?.method === 'DELETE') return json({ status: 'success', session_id: 's1' });
  if (options?.method !== 'POST') {
    const now = snapshot();
    if (server.hold <= 0) return now;
    server.hold -= 1;
    return new Promise(resolve => { server.held.push((instead = now) => resolve(instead)); });
  }
  const { revision, ...body } = patched(server.stored.messages, JSON.parse(String(options.body)) as Session & { revision: string });
  const fits = revision === `r${server.revision}`;
  if (fits) write(body as Session);
  return json({ status: 'success', session_id: 's1', persistence: fits
    ? { status: 'saved', representation: 'full', revision: `r${server.revision}` } : { status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id } });
}

const wrapper = ({ children }: { children: React.ReactNode }) =>
  <SessionListProvider><StreamRegistryProvider>{children}</StreamRegistryProvider></SessionListProvider>;
type Ui = { current: { list: ReturnType<typeof useSessionList>; streams: ReturnType<typeof useStreamRegistry> } };

/** 剛重新整理：清單讀好了，確認要不要接回上一輪（或 `read`）的那次讀取還扣著。放行的函式會給那個動作的結果。 */
async function reloaded(read: (ui: Ui) => Promise<unknown> = ui => ui.current.streams.checkSessionStream('s1')):
Promise<{ result: Ui; release: (instead?: Response) => Promise<unknown> }> {
  const { result } = renderHook(() => ({ list: useSessionList(), streams: useStreamRegistry() }), { wrapper });
  await act(async () => {});
  server.hold = 1;
  let checking!: Promise<unknown>;
  act(() => { checking = read(result); });
  await act(async () => {});
  expect(server.held).toHaveLength(1);
  const [deliver] = server.held.splice(0);
  return { result, release: async instead => {
    let outcome: unknown;
    await act(async () => { deliver(instead); outcome = await checking; });
    return outcome;
  } };
}
/** 送出一句；回傳有沒有開始新的一輪。 */
async function say(result: Ui, text: string): Promise<boolean> {
  let sent = false;
  const baseTree = migrateFlatToTree(result.current.list.getSession('s1')?.messages);
  await act(async () => { sent = await result.current.streams.startStream({ sessionId: 's1', baseTree, userText: text, resolvedInput: text,
    attachment: null, parentId: baseTree.currentId, model: 'Alice', protocol: 'openai', proxyUrl: 'http://x', authLevel: 'Manual', activeSkills: [], typed: true }); });
  return sent;
}
/** 靈魂回完這一句，後端存好文字版。 */
async function answered(text: string): Promise<void> {
  const [, config, onChunk, onDone, , onEvent] = vi.mocked(fetchChatStream).mock.calls.at(-1)!;
  const { user_parent_id, assistant_node_id } = (config as { ui_persistence: { user_parent_id: string; assistant_node_id: string } }).ui_persistence;
  const ids = { session_id: 's1', stream_id: 'new', user_parent_id, assistant_node_id };
  await act(async () => {
    onEvent?.({ ...ids, type: 'touka_stream_started' });
    onChunk(text);
    write({ ...server.stored }); // 後端先存了文字版：版本往前
    await onDone({ ...ids, type: 'touka_stream_terminal', generation: 'completed',
      persistence: { status: 'saved', representation: 'text', revision: `r${server.revision}` } } as never);
  });
}
const texts = (session?: Session) => getLinearMessages(migrateFlatToTree(session?.messages)).map(message => message.content);
const shown = (result: Ui) => texts(result.current.list.getSession('s1'));

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(server, { stored: { id: 's1', title: '對話', messages: structuredClone(OLD_TURN), updatedAt: 1, agent_id: 'Alice', project_id: null,
    auth_level: 'Manual', active_mcp_servers: [], active_skills: [], context_summary: null, is_home: false, home_for_agent: null },
  revision: 1, turn: 'done', hold: 0, held: [] });
  vi.mocked(fetchTouka).mockImplementation((_origin, path, options) => answer(String(path), options));
  vi.mocked(fetchChatStream).mockImplementation(never);
  vi.mocked(resumeChatStream).mockImplementation(never);
});

describe('接回上一輪之前的讀取還沒回來就送出', () => {
  it.each([
    ['剛做完', 'done', OLD_TURN, ['上一句', '上一則回覆']], ['還在跑', 'active', UNANSWERED, ['上一句']],
  ] as const)('上一輪%s：靈魂照常被問到、只存一則，讀取晚回來也不接回舊的', async (_case, turn, messages, before) => {
    server.turn = turn;
    server.stored.messages = structuredClone(messages) as TreeHistory;
    const { result, release } = await reloaded();
    expect(await say(result, '接著說')).toBe(true);
    expect(fetchChatStream).toHaveBeenCalledOnce();
    await release();
    expect(resumeChatStream).not.toHaveBeenCalled();
    expect(result.current.streams.activeCount).toBe(1);
    expect(shown(result)).toEqual([...before, '接著說']);
    await answered('新的回覆');
    expect(texts(server.stored)).toEqual([...before, '接著說', '新的回覆']);
    expect(shown(result)).toEqual(texts(server.stored));
    expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'saved' });
  });

  it.each([
    ['舊的存檔', undefined], ['沒讀到', json({}, 500)], ['說沒有這段', json({ exists: false, revision: 'none', session: null })],
  ])('整輪都回完了才回來，%s：不蓋、不說沒存好，下一句照常', async (_case, late) => {
    const { result, release } = await reloaded();
    await say(result, '接著說');
    await answered('新的回覆');
    await release(late);
    expect(shown(result)).toEqual(['上一句', '上一則回覆', '接著說', '新的回覆']);
    expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'saved' });
    expect(resumeChatStream).not.toHaveBeenCalled();
    expect(await say(result, '再一句')).toBe(true);
    expect(texts(server.stored)).toEqual(['上一句', '上一則回覆', '接著說', '新的回覆', '再一句']);
  });

  it('按「繼續」也先做這次讀取：這時自己打字送出，只開這一輪；「繼續」拿不到存檔就不做', async () => {
    const { result, release } = await reloaded(ui => ui.current.list.prepareResume('s1'));
    expect(await say(result, '接著說')).toBe(true);
    expect(await release()).toBeUndefined();
    expect(fetchChatStream).toHaveBeenCalledOnce();
    expect(result.current.streams.activeCount).toBe(1);
    expect(shown(result)).toEqual(['上一句', '上一則回覆', '接著說']);
  });

  it('這一句還在存的時候讀取就回來：一樣不蓋、不接回舊的，存好就開始', async () => {
    const { result, release } = await reloaded();
    let store!: () => void;
    const storing = new Promise<void>(resolve => { store = resolve; });
    vi.mocked(fetchTouka).mockImplementation(async (_origin, path, options) => {
      if (options?.method === 'POST') await storing;
      return answer(String(path), options);
    });
    let sending!: Promise<boolean>;
    act(() => { sending = say(result, '接著說'); });
    await act(async () => {});
    await release();
    expect(shown(result)).toEqual(['上一句', '上一則回覆', '接著說']);
    await act(async () => { store(); expect(await sending).toBe(true); });
    expect(fetchChatStream).toHaveBeenCalledOnce();
    expect(resumeChatStream).not.toHaveBeenCalled();
    expect(texts(server.stored)).toEqual(['上一句', '上一則回覆', '接著說']);
  });

  it('另一頁剛好也寫了：照舊擋下、留著這句，晚回來的讀取不蓋掉它', async () => {
    const { result, release } = await reloaded();
    write({ ...server.stored, title: '別處改的' });
    expect(await say(result, '接著說')).toBe(false);
    await release();
    expect(fetchChatStream).not.toHaveBeenCalled();
    expect(shown(result)).toContain('接著說');
    expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'failed' });
    expect(server.stored.title).toBe('別處改的');
  });

  it('那次讀取一直沒回來：回完這一輪照樣能刪，之後回來也不會把對話帶回來', async () => {
    const { result, release } = await reloaded();
    await say(result, '接著說');
    await answered('新的回覆');
    await act(async () => { expect(await result.current.list.deleteSession('s1')).toBe(true); });
    expect(calls('DELETE')).toHaveLength(1);
    await release();
    expect(result.current.list.sessions).toEqual([]);
  });

  it('那次讀取晚回來時正在重新核對：不會讓下一輪搶在核對之前開始', async () => {
    const { result, release } = await reloaded();
    await say(result, '接著說');
    await answered('新的回覆');
    server.hold = 1;
    let checking!: Promise<unknown>;
    act(() => { checking = result.current.list.recheckSession('s1'); });
    await release();
    expect(result.current.list.beginProducer('s1')).toBeNull();
    await act(async () => { server.held[0](); expect(await checking).toMatchObject({ status: 'saved' }); });
    expect(result.current.list.beginProducer('s1')).not.toBeNull();
  });
});

describe('同一段時間沒有送出：其他動作照舊等讀完，讀完照樣接回', () => {
  type Attempt = [string, (result: Ui) => Promise<unknown>, unknown];
  it.each<Attempt>([
    ['刪除', ui => ui.current.list.deleteSession('s1'), false],
    ['切分', ui => ui.current.list.splitSession('s1'), undefined],
    ['重新核對', ui => ui.current.list.recheckSession('s1'), { status: 'failed' }],
    ['跟上別處', ui => ui.current.list.pullStoredSession('s1'), 'skipped'],
    ['切走再回來', ui => ui.current.streams.checkSessionStream('s1', { recheck: true }), false],
  ])('%s', async (_case, attempt, outcome) => {
    server.turn = 'active';
    const { result, release } = await reloaded();
    vi.mocked(fetchTouka).mockClear();
    let got: unknown;
    await act(async () => { got = await attempt(result); });
    if (outcome && typeof outcome === 'object') expect(got).toMatchObject(outcome);
    else expect(got).toBe(outcome);
    expect(calls('GET', /snapshot=true/)).toEqual([]);
    expect([...calls('POST'), ...calls('DELETE')]).toEqual([]);
    await release();
    expect(resumeChatStream).toHaveBeenCalledOnce();
    expect(shown(result)).toEqual(['上一句', '上一則回覆']);
  });

  it('重抓清單帶來別的內容：接回的還是讀到的那份存檔，版本也對', async () => {
    const { result, release } = await reloaded();
    server.stored = { ...server.stored, title: '清單上的' };
    await act(async () => { await result.current.list.refreshSessions(); });
    expect(result.current.list.getSession('s1')?.title).toBe('對話');
    await release();
    expect(result.current.list.getSession('s1')).toMatchObject({ title: '對話', revision: 'r1' });
    expect(resumeChatStream).toHaveBeenCalledOnce();
  });
});

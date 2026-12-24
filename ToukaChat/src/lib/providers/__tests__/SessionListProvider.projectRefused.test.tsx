/**
 * 不能把對話放進電腦上的專案（ADR-0378）：後端回 403 和原因。這個修改再存幾次都存不進去，所以不能停在
 * 「還沒存好」：原本就有的對話退回去，全新的對話改成一般對話存起來。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { fetchTouka } from '@/lib/connections';
import i18n from '@/lib/i18n';
import type { SaveResult, Session } from '@/lib/types';
import { SessionListProvider, useSessionList } from '../SessionListProvider';

const refreshProjects = vi.fn();
vi.mock('../ProjectProvider', () => ({ useRefreshProjects: () => refreshProjects }));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(),
  captureRequestScope: () => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 }),
  isRequestScopeCurrent: () => true, subscribeCredentialScope: () => () => {},
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(), errorMsg: (code: string) => code, getErrorMessage: vi.fn(), getResponseErrorCode: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const session = (extra: Partial<Session> = {}): Session => ({
  id: 's1', title: 't', messages: { messages: {}, currentId: null }, updatedAt: 1, is_home: false, home_for_agent: null,
  agent_id: null, project_id: 'old', auth_level: 'Manual', active_skills: [], active_mcp_servers: [], context_summary: null, ...extra,
});

/** 假的後端：存檔、版本，和不讓對話放進去的專案。 */
let stored: Session | null;
let revision: number;
let posts: Session[];
let refusal: { status: number; reason: string; always?: boolean };
const waits: Array<Promise<void>> = [];

const saysNo = (reason: string) => i18n.t(`projects.place.refused.${reason}`);

beforeEach(() => {
  vi.clearAllMocks();
  stored = session();
  revision = 1;
  posts = [];
  waits.length = 0;
  refusal = { status: 403, reason: 'not_your_project' };
  vi.mocked(fetchTouka).mockImplementation(async (_url, path, init) => {
    if (path.includes('snapshot=true')) {
      return reply(200, stored ? { exists: true, revision: `r${revision}`, session: { ...stored, last_activity_at: 1 } } : { exists: false, revision: 'none', session: null });
    }
    if (init?.method !== 'POST') return reply(200, []);
    await waits.shift();
    const sent = JSON.parse(String(init.body)) as Session;
    posts.push(sent);
    if (refusal.always || (sent.project_id === 'theirs' && stored?.project_id !== 'theirs')) {
      return reply(refusal.status, { detail: { code: 'AUTH_PERMISSION_DENIED', id: 1, reason: refusal.reason } });
    }
    stored = { ...session(), ...stored, ...sent };
    revision += 1;
    return reply(200, { status: 'success', session_id: 's1', persistence: { status: 'saved', representation: 'full', revision: `r${revision}` } });
  });
});

async function mount(sessions: Session[]) {
  const { result } = renderHook(() => useSessionList(), {
    wrapper: ({ children }: { children: React.ReactNode }) => <SessionListProvider>{children}</SessionListProvider>,
  });
  await act(async () => {});
  act(() => result.current.setSessions(sessions));
  return result;
}
const into = (project_id: string) => (current: Readonly<Session>): Session => ({ ...current, project_id });

describe('原本就有的對話', () => {
  it.each(['project_has_no_owner', 'not_your_project', 'conversation_has_no_owner', 'not_your_conversation'])(
    '%s：退回原本的專案、說原因、重抓專案；之後照樣存得進去', async (reason) => {
      refusal.reason = reason;
      const list = await mount([session()]);
      let result: SaveResult | undefined;
      await act(async () => { result = await list.current.updateSession('s1', into('theirs')); });
      expect(result?.status).toBe('failed');
      expect(list.current.sessions[0].project_id).toBe('old');
      expect(vi.mocked(toast.error).mock.calls).toEqual([[saysNo(reason)]]);
      expect(refreshProjects).toHaveBeenCalledTimes(1);
      expect(list.current.getPersistence('s1')?.status).toBe('saved');
      await act(async () => { result = await list.current.updateSession('s1', (now) => ({ ...now, title: 'new' })); });
      expect(result?.status).toBe('saved');
      expect(stored).toMatchObject({ title: 'new', project_id: 'old' });
    },
  );

  it('後面還排著別的修改：那些留著，也存得進去', async () => {
    let go: () => void = () => {};
    waits.push(new Promise((resolve) => { go = resolve; }));
    const list = await mount([session()]);
    await act(async () => {
      const first = list.current.updateSession('s1', into('theirs'));
      const second = list.current.updateSession('s1', (now) => ({ ...now, title: 'later' }));
      go();
      await first;
      await second;
    });
    expect(list.current.sessions[0]).toMatchObject({ title: 'later', project_id: 'old' });
    expect(stored).toMatchObject({ title: 'later', project_id: 'old' });
  });

  it.each([
    ['讀不到專案在哪裡（500）', 500, 'place_unknown'],
    ['原因一樣但是 500', 500, 'not_your_project'],
    ['403 但不是這四種原因', 403, 'something_else'],
  ])('%s：照舊當成沒確認，修改留著等人核對', async (_name, status, reason) => {
    refusal = { status, reason };
    const list = await mount([session()]);
    await act(async () => { await list.current.updateSession('s1', into('theirs')); });
    expect(list.current.sessions[0].project_id).toBe('theirs');
    expect(list.current.getPersistence('s1')?.status).toBe('unknown');
    expect(refreshProjects).not.toHaveBeenCalled();
  });

  it('沒有換專案的修改被拒：不說成不能放進專案，修改也不丟掉', async () => {
    refusal.always = true;
    const list = await mount([session()]);
    await act(async () => { await list.current.updateSession('s1', (now) => ({ ...now, title: 'new' })); });
    expect(list.current.sessions[0].title).toBe('new');
    expect(list.current.getPersistence('s1')?.status).toBe('failed');
    expect(toast.error).not.toHaveBeenCalledWith(saysNo('not_your_project'));
  });
});

describe('按「僅重試保存」', () => {
  it('被拒絕：說原因，放回原本的專案，其他修改照樣存', async () => {
    const list = await mount([session()]);
    const answers = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementation(async (url, path, init) => {
      if (init?.method === 'POST') throw new TypeError('offline');
      return answers(url, path, init);
    });
    await act(async () => { await list.current.updateSession('s1', (now) => ({ ...now, title: 'new', project_id: 'theirs' })); });
    expect(list.current.getPersistence('s1')?.status).toBe('unknown');
    vi.mocked(fetchTouka).mockImplementation(answers);
    await act(async () => { await list.current.recheckSession('s1'); });
    let result: SaveResult | undefined;
    await act(async () => { result = await list.current.retrySaveSession('s1'); });
    expect(posts.map((one) => one.project_id)).toEqual(['theirs', 'old']);
    expect(result?.status).toBe('saved');
    expect(list.current.getPersistence('s1')?.status).toBe('saved');
    expect(list.current.sessions[0]).toMatchObject({ title: 'new', project_id: 'old' });
    expect(stored).toMatchObject({ title: 'new', project_id: 'old' });
    expect(vi.mocked(toast.error).mock.calls.filter(([text]) => text === saysNo('not_your_project'))).toHaveLength(1);
    expect(refreshProjects).toHaveBeenCalledTimes(1);
  });
});

describe('全新的對話', () => {
  it('改成一般對話存起來，說原因；之後照樣存得進去', async () => {
    stored = null;
    const list = await mount([]);
    let result: SaveResult | undefined;
    await act(async () => { result = await list.current.syncSession(session({ project_id: 'theirs' })); });
    expect(result?.status).toBe('saved');
    expect(posts.map((one) => one.project_id)).toEqual(['theirs', null]);
    expect(list.current.sessions[0].project_id).toBeNull();
    expect(vi.mocked(toast.error).mock.calls).toEqual([[saysNo('not_your_project') + saysNo('unlinked')]]);
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    await act(async () => { result = await list.current.updateSession('s1', (now) => ({ ...now, title: 'new' })); });
    expect(result?.status).toBe('saved');
    expect(stored).toMatchObject({ title: 'new', project_id: null });
  });

  it('改成一般對話那次也沒存成：照舊說沒存好；畫面已經是一般對話，之後重試也不再送原本的專案', async () => {
    stored = null;
    const list = await mount([]);
    vi.mocked(fetchTouka).mockImplementation(async (_url, path, init) => {
      if (path.includes('snapshot=true')) return reply(200, { exists: false, revision: 'none', session: null });
      const sent = JSON.parse(String(init?.body)) as Session;
      posts.push(sent);
      if (!sent.project_id) throw new TypeError('offline');
      return reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED', id: 1, reason: 'not_your_project' } });
    });
    let result: SaveResult | undefined;
    await act(async () => { result = await list.current.syncSession(session({ project_id: 'theirs' })); });
    expect(result?.status).toBe('unknown');
    expect(list.current.getPersistence('s1')?.status).toBe('unknown');
    expect(posts.map((one) => one.project_id)).toEqual(['theirs', null]);
    expect(list.current.sessions[0].project_id).toBeNull();
  });

  it('改成一般對話那次其實存好了、只是沒收到回應：之後改的名稱，核對之後重試得進去', async () => {
    stored = null;
    const list = await mount([]);
    const answers = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementation(async (url, path, init) => {
      const answer = await answers(url, path, init);
      if (init?.method === 'POST' && answer.ok) throw new TypeError('offline');
      return answer;
    });
    await act(async () => { await list.current.syncSession(session({ project_id: 'theirs' })); });
    vi.mocked(fetchTouka).mockImplementation(answers);
    await act(async () => { await list.current.updateSession('s1', (now) => ({ ...now, title: 'new' })); });
    await act(async () => { await list.current.recheckSession('s1'); });
    let result: SaveResult | undefined;
    await act(async () => { result = await list.current.retrySaveSession('s1'); });
    expect(result?.status).toBe('saved');
    expect(stored).toMatchObject({ title: 'new', project_id: null });
  });
});

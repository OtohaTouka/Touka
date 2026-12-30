/**
 * 靈魂那裡有沒有第二份、連它一起刪：問不出來不能當成沒有；沒刪成時對話還在清單。
 */
import React from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { fetchTouka } from '@/lib/connections';
import { ERRORS, type ErrorCode } from '@/lib/error_codes';
import type { TreeHistory } from '@/lib/tree_history';
import type { Session, SoulCopyView } from '@/lib/types';
import { SessionListProvider, useSessionList } from '../SessionListProvider';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(),
  captureRequestScope: () => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: () => true, subscribeCredentialScope: () => () => {},
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

const fetchMock = vi.mocked(fetchTouka);
const session = (id: string, extra: Partial<Session> = {}): Session => ({
  id, title: id, messages: { messages: {}, currentId: null }, updatedAt: 1,
  is_home: false, home_for_agent: null, agent_id: null, project_id: null,
  auth_level: 'Manual', active_skills: [], active_mcp_servers: [], context_summary: null, ...extra,
});
const reply = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const refused = (code: ErrorCode) => reply(ERRORS[code].status, { detail: { code } });
const wrapper = ({ children }: { children: React.ReactNode }) => <SessionListProvider>{children}</SessionListProvider>;
const COPY: SoulCopyView = { kind: 'split', messages: 128, may_delete: true, merged: false, others_wrote: true, import_file: false };
const said = () => vi.mocked(toast.error).mock.calls.map(([text]) => text);

async function mount(extra: Partial<Session> = {}) {
  fetchMock.mockResolvedValue(reply(200, [session('a/1')]));
  const { result } = renderHook(() => useSessionList(), { wrapper });
  await waitFor(() => expect(result.current.sessions).toHaveLength(1));
  if (extra.incognito) act(() => result.current.setSessions([session('a/1', extra)]));
  fetchMock.mockReset();
  return result;
}

async function ask(answer?: Response | Error, extra?: Partial<Session>): Promise<SoulCopyView | null> {
  const result = await mount(extra);
  if (answer instanceof Error) fetchMock.mockRejectedValue(answer);
  else if (answer) fetchMock.mockResolvedValue(answer);
  let found!: SoulCopyView | null;
  await act(async () => { found = await result.current.findSoulCopy('a/1'); });
  return found;
}

/** 存檔照常讀得到，刪除回 `answer`。 */
async function remove(answer: Response | Error, soulToo?: boolean) {
  const result = await mount();
  fetchMock.mockImplementation(async (_origin, _path, options) => {
    if (options?.method === 'DELETE') { if (answer instanceof Error) throw answer; return answer; }
    return reply(200, { exists: true, revision: 'r1', session: { ...session('a/1'), last_activity_at: 1 } });
  });
  let deleted: unknown;
  await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
  const path = fetchMock.mock.calls.find(([, , options]) => options?.method === 'DELETE')?.[1];
  return { deleted, path, left: result.current.sessions.map(item => item.id) };
}

describe('findSoulCopy', () => {
  beforeEach(() => vi.clearAllMocks());

  it('照伺服器說的回', async () => {
    expect(await ask(reply(200, COPY))).toEqual(COPY);
    expect(fetchMock.mock.calls.map(([, path]) => path)).toEqual(['/v1/ui/sessions/a%2F1/soul-copy']);
  });

  it.each([reply(500, {}), reply(429, {}), reply(200, 'not json at all'.length), new Error('offline')])(
    '問不出來就是不知道，不能當成沒有', async answer => {
      const found = await ask(answer);
      expect(found).toMatchObject({ kind: 'unknown', may_delete: false });
      expect(toast.error).not.toHaveBeenCalled();
    });

  it.each([
    ['SESSION_OLD_HOME_NOT_DELETABLE', '以前的家要等交接完成才能刪除'],
    ['AUTH_PERMISSION_DENIED', '沒有存取此資源的權限'],
  ] as const)('伺服器說不能刪（%s）：當場說原因，不當成沒有', async (code, why) => {
    expect(await ask(refused(code))).toBeNull();
    expect(said()).toEqual([expect.stringContaining(why)]);
  });

  it('一直不回：等一段時間就說查不出來', async () => {
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(AbortSignal.abort());
    const result = await mount();
    fetchMock.mockImplementation((_origin, _path, options) => options?.signal?.aborted
      ? Promise.reject(new DOMException('timed out', 'TimeoutError')) : new Promise(() => {}));
    let found: SoulCopyView | null = null;
    await act(async () => { found = await Promise.race([result.current.findSoulCopy('a/1'), new Promise<null>(done => setTimeout(() => done(null), 200))]); });
    expect(found).toMatchObject({ kind: 'unknown' });
    expect(timeout.mock.calls[0][0]).toBeGreaterThanOrEqual(5_000);
    timeout.mockRestore();
  });

  it('無痕對話沒有存過，不問', async () => {
    expect(await ask(undefined, { incognito: true })).toMatchObject({ kind: 'none' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('deleteSession：靈魂那份也刪', () => {
  beforeEach(() => vi.clearAllMocks());
  const gone = () => reply(200, { status: 'success', session_id: 'a/1' });

  it('選了才帶上，刪掉就從清單拿掉', async () => {
    expect(await remove(gone(), true)).toEqual({ deleted: true, path: '/v1/ui/sessions/a/1?with_soul_copy=true', left: [] });
  });

  it.each([undefined, false])('沒選（%s）就和以前送的一樣', async soulToo => {
    expect(await remove(gone(), soulToo)).toEqual({ deleted: true, path: '/v1/ui/sessions/a/1', left: [] });
  });

  it('正在整理：對話還在，說等一下', async () => {
    const { deleted, left } = await remove(refused('SESSION_TURN_RUNNING'), true);
    expect({ deleted, left }).toEqual({ deleted: false, left: ['a/1'] });
    expect(said()).toEqual(['正在整理這段對話，請等一下再刪。']);
  });

  it('對話已經在別處刪掉了：從清單拿掉，也說靈魂那份沒有刪', async () => {
    const { deleted, left } = await remove(refused('SESSION_NOT_FOUND'), true);
    expect({ deleted, left }).toEqual({ deleted: true, left: [] });
    expect(said()).toEqual(['這段對話已經在別處刪掉了；靈魂那份這次沒有刪，可能還在。']);
  });

  it.each([
    [true, true, ['這段對話已經在別處刪掉了；靈魂那份這次沒有刪，可能還在。']],
    [false, true, []], // 「只刪我這邊的」、「從清單拿掉」：已經是他要的樣子
    [undefined, false, []], // 選單裡的，和以前一樣
  ])('視窗開著時清單先少了這段（選了 %s）：不說沒刪成、不叫人再按一次', async (soulToo, outcome, words) => {
    const result = await mount();
    act(() => result.current.setSessions([]));
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(outcome);
    expect(said()).toEqual(words);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    [refused('AUTH_PERMISSION_DENIED'), true, false],
    [refused('SESSION_SAVE_FAILED'), undefined, false],
    [refused('SESSION_SAVE_FAILED'), true, 'half'],
    [new Error('offline'), true, 'half'],
    [new Error('offline'), undefined, false],
  ])('其他沒刪成的：對話還在；選了一起刪又不知道停在哪，另外說', async (answer, soulToo, outcome) => {
    const { deleted, left } = await remove(answer, soulToo);
    expect({ deleted, left }).toEqual({ deleted: outcome, left: ['a/1'] });
    expect(said()).toHaveLength(1);
  });

  // 沒開著的對話被心跳寫了（系統提示和回覆）：清單還是舊的，存檔已經往前
  const beaten = (text: string, extra: Partial<Session> = {}): Session => session('a/1', { updatedAt: 2, ...extra,
    messages: { currentId: text, messages: {
      wake: { id: 'wake', role: 'user', name: 'System', content: 'wake up', parentId: null, childrenIds: [text] },
      [text]: { id: text, role: 'assistant', content: text, parentId: 'wake', childrenIds: [] } } } });
  // 有人在別的視窗、手機或社群說了話
  const spoken = (): Session => session('a/1', { updatedAt: 2, messages: { currentId: 'hi',
    messages: { hi: { id: 'hi', role: 'user', content: 'hi', parentId: null, childrenIds: [] } } } });
  const rewritten = (): Session => {
    const now = beaten('noted');
    Object.assign((now.messages as TreeHistory).messages.noted, { content: 'my own words', replacedContent: 'noted' });
    return now;
  };
  const stored = (now: Session, revision: string) =>
    reply(200, { exists: true, revision, session: { ...now, last_activity_at: 1 } });
  const versions = () => fetchMock.mock.calls.filter(([, , options]) => options?.method === 'DELETE')
    .map(([, , options]) => (options!.headers as Record<string, string>)['If-Match']);

  it.each([true, false, undefined])('頁面還沒讀到的新內容不擋：用存檔現在的版本刪（選了 %s）', async soulToo => {
    const result = await mount();
    fetchMock.mockImplementation(async (_origin, _path, options) =>
      options?.method === 'DELETE' ? gone() : stored(beaten('noted'), 'r7'));
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(true);
    expect(versions()).toEqual(['r7']);
    expect(result.current.sessions).toEqual([]);
    expect(said()).toEqual([]);
  });

  it('這一頁聊過、版本已經舊了：也用現在的版本刪', async () => {
    const result = await mount();
    const saved = { status: 'saved', representation: 'full', revision: 'r2' };
    fetchMock.mockImplementation(async (_origin, _path, options) => options?.method === 'POST'
      ? reply(200, { status: 'success', session_id: 'a/1', persistence: saved }) : stored(session('a/1'), 'r1'));
    await act(async () => { await result.current.updateSession('a/1', now => ({ ...now, title: 'mine' })); });
    expect(result.current.getSession('a/1')).toMatchObject({ title: 'mine', revision: 'r2' });
    fetchMock.mockImplementation(async (_origin, _path, options) =>
      options?.method === 'DELETE' ? gone() : stored({ ...beaten('noted'), title: 'mine' }, 'r3'));
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', true); });
    expect(deleted).toBe(true);
    expect(versions()).toEqual(['r3']);
  });

  it.each<[string, boolean | undefined, Session]>([
    ['連靈魂那份', true, spoken()],
    ['只刪我這邊的', false, spoken()],
    ['點兩下', undefined, spoken()],
    ['換成別的靈魂', true, beaten('noted', { agent_id: 'Other' })],
    ['改寫了心跳的回覆', true, rewritten()],
  ])('有人剛說了話、這一頁還沒讀到：先說、不送出，再按一次才刪（%s）', async (_name, soulToo, now) => {
    const result = await mount();
    fetchMock.mockImplementation(async (_origin, _path, options) => options?.method === 'DELETE' ? gone() : stored(now, 'r7'));
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe('changed');
    expect(versions()).toEqual([]);
    expect(said()).toEqual(['對話剛有新內容，請再按一次。']);
    expect(result.current.getSession('a/1')?.messages).toEqual(now.messages); // 已經換上，看得到
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(true);
    expect(versions()).toEqual(['r7']);
  });

  /** 按下刪除、問過有沒有第二份之後（視窗開著，或等第二下），清單自己重抓帶回 `now`。 */
  async function askThenRefetch(now: Session) {
    const result = await mount();
    let listed = session('a/1');
    fetchMock.mockImplementation(async (_origin, path, options) => {
      if (String(path).endsWith('/soul-copy')) return reply(200, COPY);
      if (String(path).endsWith('/v1/ui/sessions')) return reply(200, [{ ...listed, revision: 'r7' }]);
      return options?.method === 'DELETE' ? gone() : stored(listed, 'r7');
    });
    await act(async () => { await result.current.findSoulCopy('a/1'); });
    listed = now;
    await act(async () => { await result.current.refreshSessions(); });
    expect(result.current.getSession('a/1')?.messages).toEqual(now.messages);
    return { result, press: async (soulToo?: boolean) => {
      let deleted: unknown;
      await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
      return deleted;
    } };
  }

  it.each([true, false, undefined])('問過之後這一頁自己讀到別人說的話：也先說，再按一次才刪（選了 %s）', async soulToo => {
    const { press } = await askThenRefetch(spoken());
    expect(await press(soulToo)).toBe('changed');
    expect(versions()).toEqual([]);
    expect(said()).toEqual(['對話剛有新內容，請再按一次。']);
    expect(await press(soulToo)).toBe(true);
    expect(versions()).toEqual(['r7']);
  });

  it('問過之後讀到的是心跳寫的：按一次就刪；取消之後重新問過的，從那時算起', async () => {
    const beat = await askThenRefetch(beaten('noted'));
    expect(await beat.press(true)).toBe(true);
    fetchMock.mockReset();
    vi.mocked(toast.error).mockClear();
    const { result, press } = await askThenRefetch(spoken());
    await act(async () => { await result.current.findSoulCopy('a/1'); });
    expect(await press(true)).toBe(true);
    expect(said()).toEqual([]);
  });

  it.each([true, undefined])('問過之後，按下去的同時又有新內容：說一次就好，再按就刪（選了 %s）', async soulToo => {
    const result = await mount();
    let now = session('a/1');
    fetchMock.mockImplementation(async (_origin, path, options) => {
      if (String(path).endsWith('/soul-copy')) return reply(200, COPY);
      if (options?.method !== 'DELETE') return stored(now, now.updatedAt === 1 ? 'r1' : 'r8');
      if (versions().length > 1) return gone();
      now = spoken();
      return refused('SESSION_SAVE_FAILED');
    });
    let deleted: unknown;
    await act(async () => { await result.current.findSoulCopy('a/1'); });
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe('changed');
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(true);
    expect(versions()).toEqual(['r1', 'r8']);
  });

  it.each([[true, 'half'], [undefined, false]])('版本往前、內容沒變（最後一步沒存成）：不說有新內容（選了 %s）', async (soulToo, outcome) => {
    const result = await mount();
    let revision = 'r7';
    fetchMock.mockImplementation(async (_origin, _path, options) => {
      if (options?.method !== 'DELETE') return stored(session('a/1'), revision);
      revision = 'r8';
      return refused('SESSION_SAVE_FAILED');
    });
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(outcome);
    expect(said()).not.toContain('對話剛有新內容，請再按一次。');
  });

  it.each<[string, Session, number, unknown]>([
    ['內容一樣、又讀不到存檔', session('a/1'), 500, 'half'],
    ['清單帶回新內容', beaten('noted'), 200, 'changed'],
  ])('刪的途中清單重抓了（%s）', async (_name, listed, status, outcome) => {
    const result = await mount();
    let refusedOnce = false;
    fetchMock.mockImplementation(async (_origin, path, options) => {
      if (String(path).endsWith('/v1/ui/sessions')) return reply(200, [listed]);
      if (options?.method !== 'DELETE') return refusedOnce && status !== 200 ? reply(status, {}) : stored(refusedOnce ? listed : session('a/1'), 'r7');
      refusedOnce = true;
      await result.current.refreshSessions();
      return refused('SESSION_SAVE_FAILED');
    });
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', true); });
    expect(versions()).toEqual(['r7']);
    expect(deleted).toBe(outcome);
  });

  it.each([true, undefined])('按下去的同時又有新內容：說實話，再按一次就刪得掉（選了 %s）', async soulToo => {
    const result = await mount();
    let now = stored(beaten('first'), 'r7');
    fetchMock.mockImplementation(async (_origin, _path, options) => {
      if (options?.method !== 'DELETE') return now.clone();
      if (versions().length > 1) return gone();
      now = stored(beaten('second'), 'r8');
      return refused('SESSION_SAVE_FAILED');
    });
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe('changed');
    expect(said()).toEqual(['對話剛有新內容，請再按一次。']);
    expect(result.current.sessions.map(item => item.id)).toEqual(['a/1']);
    await act(async () => { deleted = await result.current.deleteSession('a/1', soulToo); });
    expect(deleted).toBe(true);
    expect(versions()).toEqual(['r7', 'r8']);
  });

  it('這一頁有還沒存好的內容：照舊不刪，也不換成存檔的樣子', async () => {
    const result = await mount();
    fetchMock.mockImplementation(async (_origin, _path, options) =>
      options?.method === 'POST' ? refused('SESSION_SAVE_FAILED') : stored(session('a/1'), 'r1'));
    await act(async () => { await result.current.updateSession('a/1', now => ({ ...now, title: 'mine' })); });
    vi.mocked(toast.error).mockClear();
    fetchMock.mockImplementation(async () => stored(beaten('noted'), 'r7'));
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', true); });
    expect(deleted).toBe(false);
    expect(versions()).toEqual([]);
    expect(result.current.getSession('a/1')).toMatchObject({ title: 'mine' });
    expect(said()).toEqual(['這一頁的內容還沒存好，先把它存好（或換成存檔的版本）才能刪。']);
  });

  it('正在回覆：不送出，說等一下', async () => {
    const result = await mount();
    act(() => { result.current.beginProducer('a/1'); });
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', true); });
    expect(deleted).toBe(false);
    expect(fetchMock.mock.calls.filter(([, , options]) => options?.method === 'DELETE')).toEqual([]);
    expect(said()).toEqual(['這段對話正在回覆，或剛講完還在存。等幾秒再按一次。']);
  });

  it('這一頁的內容還沒存好、已經停住：說為什麼按了沒有用', async () => {
    const result = await mount();
    fetchMock.mockRejectedValue(new Error('offline'));
    await act(async () => { await result.current.deleteSession('a/1', true); }); // 讀不到存檔，停住
    vi.mocked(toast.error).mockClear();
    let deleted: unknown;
    await act(async () => { deleted = await result.current.deleteSession('a/1', true); });
    expect(deleted).toBe(false);
    expect(said()).toEqual(['這一頁的內容還沒存好，先把它存好（或換成存檔的版本）才能刪。']);
  });
});

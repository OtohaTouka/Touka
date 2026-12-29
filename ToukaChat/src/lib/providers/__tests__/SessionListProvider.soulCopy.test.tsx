/**
 * 靈魂那裡有沒有第二份、連它一起刪：問不出來不能當成沒有；沒刪成時對話還在清單。
 */
import React from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { fetchTouka } from '@/lib/connections';
import { ERRORS, type ErrorCode } from '@/lib/error_codes';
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

async function ask(answer?: Response | Error, extra?: Partial<Session>): Promise<SoulCopyView> {
  const result = await mount(extra);
  if (answer instanceof Error) fetchMock.mockRejectedValue(answer);
  else if (answer) fetchMock.mockResolvedValue(answer);
  let found!: SoulCopyView;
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
      expect(found.kind).toBe('unknown');
      expect(found.may_delete).toBe(false);
      expect(toast.error).not.toHaveBeenCalled();
    });

  it.each(['SESSION_OLD_HOME_NOT_DELETABLE', 'AUTH_PERMISSION_DENIED'] as const)(
    '伺服器說不能刪（%s）：照舊走，按下去會說原因', async code => {
      expect((await ask(refused(code))).kind).toBe('none');
    });

  it('無痕對話沒有存過，不問', async () => {
    expect((await ask(undefined, { incognito: true })).kind).toBe('none');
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

  it.each([refused('SESSION_SAVE_FAILED'), refused('AUTH_PERMISSION_DENIED'), new Error('offline')])(
    '其他沒刪成的：對話還在', async answer => {
      const { deleted, left } = await remove(answer, true);
      expect({ deleted, left }).toEqual({ deleted: false, left: ['a/1'] });
      expect(said()).toHaveLength(1);
    });
});

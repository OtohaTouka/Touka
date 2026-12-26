/**
 * 手動切分（ADR-0264）：切哪裡由伺服器決定，這一頁只接回去；還沒存進去的內容絕不自動丟掉。
 * 假的伺服器真的記著存檔、比版本，切分時換成剪過的樹（夾具和後端 `cut_tree` 對過）。
 */
import React from 'react';
import { beforeEach, describe, it, expect, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import fixture from '../../../../../tests/fixtures/sliding_window_trim.json';
import { SessionListProvider, useSessionList } from '../SessionListProvider';
import { fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import type { ErrorCode } from '@/lib/error_codes';
import { errorMsg } from '@/lib/error_handler';
import i18n from '@/lib/i18n';
import { toast } from 'sonner';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://x'),
  fetchTouka: vi.fn(),
  captureRequestScope: vi.fn(() => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 })),
  isRequestScopeCurrent: vi.fn(() => true),
  subscribeCredentialScope: vi.fn(() => () => {}),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn(), success: vi.fn(), dismiss: vi.fn() } }));

const reply = (body: unknown, status = 200) => ({ ok: status === 200, status, json: async () => body, clone() { return this; } }) as unknown as Response;
const refused = (code: ErrorCode) => reply({ detail: { code } }, ERRORS[code].status);
const treeOf = (session: Session | undefined) => session!.messages as TreeHistory;
const ids = (session: Session | undefined) => Object.keys(treeOf(session).messages).sort();
const AFTER = Object.keys(fixture.after.messages).sort();
const SPLIT = { status: 'split', moved_rounds: 2, kept_rounds: 2, to_soul: true };

const server = { stored: {} as Session, revision: 1, split: async (): Promise<Response> => reply(SPLIT) };
const cut = (session: Session): Session => {
  const messages = structuredClone(fixture.after) as unknown as TreeHistory;
  for (const [id, node] of Object.entries(treeOf(session).messages)) {
    if (!(id in fixture.before.messages)) {
      messages.messages[id] = structuredClone(node);
      messages.messages[node.parentId!].childrenIds.push(id);
      messages.currentId = id;
    }
  }
  return { ...session, messages };
};
const doSplit = async () => { server.stored = cut(server.stored); server.revision++; return reply(SPLIT); };

const calls = (path: RegExp, method: string) => vi.mocked(fetchTouka).mock.calls
  .filter(([, url, options]) => path.test(String(url)) && (options?.method ?? 'GET') === method);
const splits = () => calls(/\/split$/, 'POST').map(([, , options]) => JSON.parse(options!.body as string));
const saves = () => calls(/\/sessions\/s1$/, 'POST');

async function mount(over: Partial<Session> = {}) {
  server.stored = { id: 's1', title: 'home', messages: structuredClone(fixture.before) as unknown as TreeHistory, updatedAt: 1,
    agent_id: 'Alice', project_id: null, auth_level: 'Manual', active_mcp_servers: [], active_skills: [], context_summary: null, ...over };
  const rendered = renderHook(() => useSessionList(), { wrapper: ({ children }: { children: React.ReactNode }) =>
    <SessionListProvider>{children}</SessionListProvider> });
  await act(async () => {});
  await act(async () => { expect(await rendered.result.current.discoverSession('s1')).toBe('added'); });
  vi.mocked(fetchTouka).mockClear();
  return rendered;
}

const editReply = (current: Readonly<Session>): Session => {
  const messages = structuredClone(treeOf(current as Session));
  messages.messages.n7.content = 'my edit';
  return { ...current, messages };
};
const said = () => (['error', 'info', 'warning', 'success'] as const).flatMap(kind => vi.mocked(toast[kind]).mock.calls.map(call => [kind, call[0]]));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  Object.assign(server, { revision: 1, split: doSplit });
  vi.mocked(fetchTouka).mockImplementation(async (_proxy, url, options) => {
    const path = String(url);
    if (path.endsWith('/split')) return server.split();
    if (path.endsWith('?snapshot=true')) return reply({ exists: true, revision: `r${server.revision}`,
      session: { is_home: false, home_for_agent: null, last_activity_at: 1, ...structuredClone(server.stored) } });
    if (options?.method !== 'POST') return reply([]);
    const { revision, ...body } = JSON.parse(options.body as string);
    if (revision !== `r${server.revision}`) return reply({ status: 'success', session_id: 's1', persistence: { status: 'failed', error_code: 1301 } });
    server.stored = { ...server.stored, ...body };
    server.revision++;
    return reply({ status: 'success', session_id: 's1', persistence: { status: 'saved', representation: 'full', revision: `r${server.revision}` } });
  });
});

describe('手動切分（ADR-0264）', () => {
  it.each([['靈魂', true, 'chat.split.done'], ['一般模型', false, 'chat.split.done_model']])(
    '沒有等著存的：請伺服器切，畫面換成留下的；對象是%s時說的話', async (_who, to_soul, key) => {
      const { result } = await mount();
      server.split = async () => { await doSplit(); return reply({ ...SPLIT, to_soul }); };
      await act(async () => { await result.current.splitSession('s1'); });
      expect(splits()).toEqual([{ pending_bytes: 0 }]);
      expect(ids(result.current.getSession('s1'))).toEqual(AFTER);
      expect(saves()).toHaveLength(0);
      expect(said()).toEqual([['success', i18n.t(key, { count: 2, kept: 2 })]]);
      // 接著聊：以切過的存檔為底，照常存得進去
      await act(async () => { await result.current.updateSession('s1', editReply); });
      expect(treeOf(server.stored).messages.n7.content).toBe('my edit');
      expect(ids(server.stored)).toEqual(AFTER);
    });

  it('只搬走沒在用的版本：不說「0 輪」', async () => {
    const { result } = await mount();
    server.split = async () => { await doSplit(); return reply({ ...SPLIT, moved_rounds: 0 }); };
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said()).toEqual([['success', i18n.t('chat.split.done_zero', { kept: 2 })]]);
  });

  it.each<[string, () => Promise<Response>, string, string]>([
    ['短，不用切', async () => reply({ status: 'not_needed', moved_rounds: 0, kept_rounds: 1 }), 'info', 'chat.split.not_needed'],
    ['最近這一則就太大', async () => reply({ status: 'too_large', moved_rounds: 0, kept_rounds: 1 }), 'info', 'chat.split.too_large'],
    ['正在回覆', async () => refused('SESSION_TURN_RUNNING'), 'error', 'chat.split.busy'],
    ['沒有確認', async () => refused('SESSION_SAVE_FAILED'), 'error', 'chat.split.unconfirmed'],
    ['連線斷了，不知道切了沒有', async () => { throw new TypeError('Failed to fetch'); }, 'error', 'chat.split.unconfirmed'],
    ['中間的伺服器回 502', async () => reply('<html>', 502), 'error', 'chat.split.unconfirmed'],
    ['歸檔失敗', async () => refused('SYSTEM_ERROR'), 'error', 'chat.split.failed'],
    ['舊後端沒有這個端點', async () => reply({ detail: 'Not Found' }, 404), 'error', 'chat.split.failed'],
  ])('%s：照實說，對話一則都沒動', async (_name, split, kind, key) => {
    const { result } = await mount();
    const before = structuredClone(server.stored);
    server.split = split;
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said()).toEqual([[kind, i18n.t(key)]]);
    expect(i18n.t(key)).not.toBe(key);
    expect(ids(result.current.getSession('s1'))).toEqual(ids(before));
    expect(saves()).toHaveLength(0);
  });

  it.each<ErrorCode>(['SESSION_SPLIT_UNAVAILABLE', 'SESSION_NOT_FOUND', 'SESSION_OLD_HOME_READ_ONLY', 'AGENT_RESET_IN_PROGRESS',
    'AUTH_PERMISSION_DENIED'])('%s：用這個代碼自己的說法', async code => {
    const { result } = await mount();
    server.split = async () => refused(code);
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said()).toEqual([['error', errorMsg(code)]]);
  });

  it('回來的是「沒有確認」而其實切好了：重讀就看得到', async () => {
    const { result } = await mount();
    server.split = async () => { await doSplit(); throw new TypeError('Failed to fetch'); };
    await act(async () => { await result.current.splitSession('s1'); });
    expect(ids(result.current.getSession('s1'))).toEqual(AFTER);
  });

  it('還在回覆、還有沒存完的、無痕：說原因，不送', async () => {
    const { result } = await mount();
    let token = result.current.beginProducer('s1');
    await act(async () => { await result.current.splitSession('s1'); });
    await act(async () => { await result.current.completeProducer(token!, current => current, { status: 'skipped', reason: 'no_text' }); });
    token = null;
    await act(async () => {
      const saving = result.current.updateSession('s1', editReply);
      await result.current.splitSession('s1');
      await saving;
    });
    act(() => { result.current.setSessions(previous => [...previous, { ...server.stored, id: 's2', incognito: true }]); });
    await act(async () => { await result.current.splitSession('s2'); });
    expect(splits()).toEqual([]);
    expect(said()).toEqual([['info', i18n.t('chat.split.busy')], ['info', i18n.t('chat.split.busy')], ['info', i18n.t('chat.split.incognito')]]);
  });

  it('等的時候換了人：不說結果，也不拿新的身分去讀', async () => {
    const { result } = await mount();
    server.split = async () => { vi.mocked(isRequestScopeCurrent).mockReturnValue(false); return doSplit(); };
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said()).toEqual([]);
    expect(calls(/snapshot=true$/, 'GET')).toHaveLength(0);
  });

  it('切分後讀到別人新增的內容：不重試、不換掉這一頁的，說還有沒存的', async () => {
    const { result } = await mount();
    vi.mocked(fetchTouka).mockImplementationOnce(async () => { throw new TypeError('offline'); });
    await act(async () => { await result.current.updateSession('s1', editReply); });
    server.split = async () => {
      treeOf(server.stored).messages.n7.childrenIds.push('sns');
      treeOf(server.stored).messages.sns = { id: 'sns', role: 'user', content: 'from elsewhere', parentId: 'n7', childrenIds: [] };
      treeOf(server.stored).currentId = 'sns';
      return doSplit();
    };
    vi.mocked(toast.error).mockClear();
    const saved = saves().length;
    await act(async () => { await result.current.splitSession('s1'); });
    expect(saves()).toHaveLength(saved);
    expect(treeOf(result.current.getSession('s1')).messages.n7.content).toBe('my edit');
    expect(treeOf(server.stored).messages.sns.content).toBe('from elsewhere');
    expect(said()).toEqual([['warning', i18n.t('chat.split.unsaved')]]);
  });
});

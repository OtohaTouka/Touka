/**
 * 存檔只送有變的（ADR-0387）：請求大小和對話多長無關；接不上、或伺服器是舊版時送整棵，不會停在那裡。
 * 假的伺服器真的記著存檔、比版本；每次重開版本都換。
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { MessagePatch } from '@/lib/message_patch';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';
import type { Session } from '@/lib/types';
import { patched } from '@/test/patched';
import { SessionListProvider, useSessionList } from '../SessionListProvider';
import { fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import { ERRORS } from '@/lib/error_codes';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://x'), fetchTouka: vi.fn(),
  captureRequestScope: vi.fn(() => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 })),
  isRequestScopeCurrent: vi.fn(() => true), subscribeCredentialScope: vi.fn(() => () => {}),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn(), success: vi.fn(), loading: vi.fn(), dismiss: vi.fn() } }));

type Body = { revision: string; messages?: TreeHistory; message_patch?: MessagePatch; title?: string };
const PHOTO = `data:image/png;base64,${'A'.repeat(50_000)}`;
const node = (id: string, parentId: string | null, childrenIds: string[] = [], over: Partial<MessageNode> = {}): MessageNode =>
  ({ id, parentId, childrenIds, role: id.startsWith('u') ? 'user' : 'assistant', content: id, ...over });
const server = { stored: {} as Session, epoch: 'a', count: 1, answer: null as ((body: Body) => Response | null) | null };
const revision = () => `${server.epoch}${server.count}`;
const tree = () => server.stored.messages as TreeHistory;
const reply = (body: unknown, status = 200) => ({ ok: status === 200, status, json: async () => body, clone() { return this; } }) as unknown as Response;
const result = (persistence: object) => reply({ status: 'success', session_id: 's1', persistence });
const posts = () => vi.mocked(fetchTouka).mock.calls.filter(([, , o]) => o?.method === 'POST').map(([, , o]) => JSON.parse(o!.body as string) as Body);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  Object.assign(server, { epoch: 'a', count: 1, answer: null, stored: {
    id: 's1', title: 't', agent_id: null, project_id: null, auth_level: 'Manual', active_mcp_servers: [], active_skills: [],
    context_summary: null, updatedAt: 1, messages: { currentId: 'a1', messages: {
      u1: node('u1', null, ['a1'], { attachment: { type: 'image', url: PHOTO } }), a1: node('a1', 'u1') } } } });
  vi.mocked(fetchTouka).mockImplementation(async (_origin, path, options) => {
    if (String(path).endsWith('?snapshot=true')) return reply(!server.stored.id ? { exists: false, revision: revision(), session: null } : { exists: true, revision: revision(),
      session: { is_home: false, home_for_agent: null, last_activity_at: 1, ...structuredClone(server.stored) } });
    if (options?.method !== 'POST') return reply([]);
    const body = JSON.parse(options.body as string) as Body;
    const refused = server.answer?.(body);
    if (refused) return refused;
    const { revision: base, ...rest } = patched(server.stored.messages, body);
    if (base !== revision()) return result({ status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id });
    server.stored = { ...server.stored, ...rest } as Session;
    server.count += 1;
    return result({ status: 'saved', representation: 'full', revision: revision() });
  });
});

async function mount(known = true) {
  const { result: hook } = renderHook(() => useSessionList(), { wrapper: ({ children }: { children: React.ReactNode }) =>
    <SessionListProvider>{children}</SessionListProvider> });
  await act(async () => {});
  if (known) await act(async () => { await hook.current.discoverSession('s1'); });
  vi.mocked(fetchTouka).mockClear();
  return hook;
}
const say = (id: string, parent: string) => (current: Readonly<Session>): Session => {
  const next = structuredClone(current.messages) as TreeHistory;
  next.messages[parent].childrenIds.push(id);
  next.messages[id] = node(id, parent);
  next.currentId = id;
  return { ...current, messages: next, updatedAt: 2 };
};

describe('存檔只送有變的（ADR-0387）', () => {
  it('接一則新的：只送那一則和上一則的接法；存檔等於畫面', async () => {
    const hook = await mount();
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1')); });
    const [sent] = posts();
    expect(sent.messages).toBeUndefined();
    expect(sent.message_patch).toEqual({ put: { u2: node('u2', 'a1') }, links: { a1: { parentId: 'u1', childrenIds: ['u2'] } }, removed: [], currentId: 'u2' });
    expect(tree()).toEqual(hook.current.getSession('s1')!.messages);
    expect(tree().messages.u1.attachment?.url).toBe(PHOTO);
  });

  it('改標題：樹一則都不送', async () => {
    const hook = await mount();
    await act(async () => { await hook.current.updateSession('s1', current => ({ ...current, title: 'new' })); });
    expect(posts()[0]).toMatchObject({ title: 'new', message_patch: { put: {}, links: {}, removed: [], currentId: 'a1' } });
    expect(server.stored.title).toBe('new');
  });

  it('接不上，或伺服器是不認得它的舊版（422）：同一個版本改送整棵，只多送一次', async () => {
    const hook = await mount();
    server.answer = body => (body.message_patch ? reply({ detail: {} }, 422) : null);
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'saved' }); });
    expect(posts().map(one => [one.revision, !!one.messages])).toEqual([['a1', false], ['a1', true]]);
    expect(tree()).toEqual(hook.current.getSession('s1')!.messages);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('連整棵也被拒：照舊算沒有確認，停住，不再送第三次', async () => {
    const hook = await mount();
    server.answer = () => reply({ detail: {} }, 422);
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'unknown' }); });
    expect(posts()).toHaveLength(2);
  });

  it('補送之前換了帳號：不用新的身分把整段送出去', async () => {
    const hook = await mount();
    server.answer = () => { vi.mocked(isRequestScopeCurrent).mockReturnValue(false); return reply({ detail: {} }, 422); };
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1')); });
    expect(posts()).toHaveLength(1);
  });

  it('這一頁新建的對話：第一次就送整棵，存好之後才只送有變的', async () => {
    const fresh = structuredClone(server.stored);
    server.stored = {} as Session;
    const hook = await mount(false);
    await act(async () => { expect(await hook.current.syncSession(fresh)).toMatchObject({ status: 'saved' }); });
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'saved' }); });
    expect(posts().map(one => !!one.messages)).toEqual([true, false]);
    expect(tree()).toEqual(hook.current.getSession('s1')!.messages);
  });

  it.each([403, 500])('其他失敗（%s）不多送一次', async status => {
    const hook = await mount();
    server.answer = () => reply({ detail: {} }, status);
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'unknown' }); });
    expect(posts()).toHaveLength(1);
  });

  it('改送整棵之後才太大（413）：是整段太大，切分有用', async () => {
    const hook = await mount();
    server.answer = body => reply({}, body.message_patch ? 422 : 413);
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1'), {}, { backOut: true }); });
    expect(posts()).toHaveLength(2);
    const [said, options] = vi.mocked(toast.error).mock.calls[0];
    expect(said).toBe(i18n.t('chat.too_large.send'));
    expect(options?.action).toBeTruthy();
  });

  it('這一則自己就太大（413）：退回去、照實說，沒有「切分」', async () => {
    const hook = await mount();
    server.answer = () => reply({}, 413);
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1'), {}, { backOut: true }); });
    expect(posts()).toHaveLength(1);
    const [said, options] = vi.mocked(toast.error).mock.calls[0];
    expect(said).toBe(i18n.t('chat.too_large.import'));
    expect(options?.action).toBeUndefined();
    expect(Object.keys((hook.current.getSession('s1')!.messages as TreeHistory).messages)).toEqual(['u1', 'a1']);
    server.answer = null;
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'saved' }); });
  });

  it('伺服器重開（版本全換）：不蓋掉、不卡住；重新核對、重試之後接在存檔上', async () => {
    const hook = await mount();
    server.epoch = 'b';
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'failed' }); });
    expect(Object.keys(tree().messages)).toEqual(['u1', 'a1']);
    await act(async () => { await hook.current.recheckSession('s1'); });
    await act(async () => { expect(await hook.current.retrySaveSession('s1')).toMatchObject({ status: 'saved' }); });
    expect(posts().at(-1)).toMatchObject({ revision: 'b1', message_patch: { put: { u2: node('u2', 'a1') } } });
    expect(Object.keys(tree().messages)).toEqual(['u1', 'a1', 'u2']);
  });

  it('別的分頁先寫了一則：這一頁的不蓋掉它', async () => {
    const hook = await mount();
    server.stored = say('u9', 'a1')(server.stored);
    server.count += 1;
    await act(async () => { expect(await hook.current.updateSession('s1', say('u2', 'a1'))).toMatchObject({ status: 'failed' }); });
    expect(Object.keys(tree().messages)).toEqual(['u1', 'a1', 'u9']);
  });
});

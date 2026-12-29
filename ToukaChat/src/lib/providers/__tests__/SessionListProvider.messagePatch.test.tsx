/**
 * 存檔只送有變的（ADR-0387）：請求大小和對話多長無關；接不上、或伺服器是舊版時送整棵，不會停在那裡。
 * 假的伺服器真的記著存檔、比版本；每次重開版本都換。
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { MessagePatch } from '@/lib/message_patch';
import { buildUserTurnTree, editNodeContent } from '@/lib/stream_tree';
import { migrateFlatToTree } from '@/lib/tree_history';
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
const server = { stored: {} as Session, epoch: 'a', count: 1, listed: false, answer: null as ((body: Body) => Response | null) | null };
const revision = () => `${server.epoch}${server.count}`;
const tree = () => server.stored.messages as TreeHistory;
const reply = (body: unknown, status = 200) => ({ ok: status === 200, status, json: async () => body, clone() { return this; } }) as unknown as Response;
const result = (persistence: object) => reply({ status: 'success', session_id: 's1', persistence });
const posts = () => vi.mocked(fetchTouka).mock.calls.filter(([, , o]) => o?.method === 'POST').map(([, , o]) => JSON.parse(o!.body as string) as Body);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  Object.assign(server, { epoch: 'a', count: 1, listed: false, answer: null, stored: {
    id: 's1', title: 't', agent_id: null, project_id: null, auth_level: 'Manual', active_mcp_servers: [], active_skills: [],
    context_summary: null, updatedAt: 1, messages: { currentId: 'a1', messages: {
      u1: node('u1', null, ['a1'], { attachment: { type: 'image', url: PHOTO } }), a1: node('a1', 'u1') } } } });
  vi.mocked(fetchTouka).mockImplementation(async (_origin, path, options) => {
    if (String(path).endsWith('?snapshot=true')) return reply(!server.stored.id ? { exists: false, revision: revision(), session: null } : { exists: true, revision: revision(),
      session: { is_home: false, home_for_agent: null, last_activity_at: 1, ...structuredClone(server.stored) } });
    if (options?.method !== 'POST') return reply(server.listed ? [structuredClone(server.stored)] : []);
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

  it('改過的回覆：原本寫的存得進去；沒走完、沒送達的那些欄位之後沒再送也還在；改回原樣就拿掉', async () => {
    Object.assign(tree().messages.a1, { generationStopped: true, interjections: [
      { id: 'i1', text: '快一點', urgent: false, status: 'undelivered', step: null, created_at: 1 }] }); // 後端補回來的那一則
    const kept = structuredClone(tree().messages.a1);
    const hook = await mount();
    const edit = (text: string) => act(async () => { await hook.current.updateSession('s1', current =>
      ({ ...current, messages: editNodeContent(current.messages as TreeHistory, 'a1', text) })); });
    await edit('改過的');
    expect(Object.keys(posts()[0].message_patch!.put!)).toEqual(['a1']);
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1')); });
    expect(posts()[1].message_patch!.put).toEqual({ u2: node('u2', 'a1') });
    expect(tree().messages.a1).toEqual({ ...kept, childrenIds: ['u2'], content: '改過的', replacedContent: 'a1' });
    await edit('a1');
    expect(tree().messages.a1).toEqual({ ...kept, childrenIds: ['u2'] });
    expect(tree()).toEqual(hook.current.getSession('s1')!.messages);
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

  it('回覆的步驟自己就太大：核對後換回存檔的文字版，下一則照樣存得進去', async () => {
    const hook = await mount();
    await act(async () => { await hook.current.updateSession('s1', say('u2', 'a1')); });
    const producer = hook.current.beginProducer('s1')!;
    server.stored = say('a2', 'u2')(server.stored); // 後端先存好的文字版
    server.count += 1;
    server.answer = () => reply({}, 413);
    const rich = say('a2', 'u2')(hook.current.getSession('s1')!).messages as TreeHistory;
    rich.messages.a2.steps = [{ id: 'big', tool: 'x', args: {}, status: 'success' }];
    await act(async () => { await hook.current.completeProducer(producer, current => ({ ...current, messages: rich }),
      { status: 'saved', representation: 'text', revision: revision() }); });
    expect(vi.mocked(toast.error).mock.calls[0][0]).toBe(i18n.t('chat.too_large.import'));
    server.answer = null;
    await act(async () => { await hook.current.recheckSession('s1'); });
    expect(hook.current.canAdoptStored('s1')).toBe(true);
    await act(async () => { await hook.current.adoptStoredSession('s1'); });
    await act(async () => { expect(await hook.current.updateSession('s1', say('u3', 'a2'))).toMatchObject({ status: 'saved' }); });
    expect(Object.keys(tree().messages)).toEqual(['u1', 'a1', 'u2', 'a2', 'u3']);
    expect(tree().messages.a2.steps).toBeUndefined();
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

/** 後端心跳寫的兩則：上一則的 `childrenIds` 沒跟著改，自己也沒有這一欄（`TreeMessageManager.append_node`）。 */
function heartbeat() {
  const { messages, currentId } = tree();
  const beat = (id: string, parentId: string | null, role: string) => ({ id, parentId, role, content: id, timestamp: 1 }) as MessageNode;
  Object.assign(messages, { h1: beat('h1', currentId, 'user'), hb1: beat('hb1', 'h1', 'assistant') });
  tree().currentId = 'hb1';
  server.count += 1;
}
/** 和畫面、送出時一樣：先把存檔的樹整理過，再接上去。 */
const talk = (id: string, parentId: string) => (current: Readonly<Session>): Session => ({ ...current, updatedAt: 3,
  messages: buildUserTurnTree(migrateFlatToTree(current.messages), { userText: id, attachment: null, parentId, userMsgId: id, timestamp: 3 }).tree });

describe('心跳寫過的對話：比的底要和存檔一樣，不能是畫面整理過的那份（ADR-0387 決定 2）', () => {
  /** 對話開著時心跳來了，畫面跟上，再說一句。 */
  async function talkedAfterHeartbeat() {
    const hook = await mount();
    heartbeat();
    await act(async () => { expect(await hook.current.pullStoredSession('s1')).toBe('replaced'); });
    await act(async () => { expect(await hook.current.updateSession('s1', talk('u2', 'hb1'))).toMatchObject({ status: 'saved' }); });
    return hook;
  }
  /** 重新打開網頁：清單讀回來，畫面畫一次。 */
  async function reopened() {
    server.listed = true;
    const hook = await mount(false);
    migrateFlatToTree(hook.current.getSession('s1')!.messages);
    return hook;
  }

  it('說一句話就把少的接法補進存檔；重新打開後說的第一句存得進去', async () => {
    const hook = await talkedAfterHeartbeat();
    expect(tree()).toEqual(hook.current.getSession('s1')!.messages);
    expect([tree().messages.a1.childrenIds, tree().messages.h1.childrenIds]).toEqual([['h1'], ['hb1']]);
    const again = await reopened();
    await act(async () => { expect(await again.current.updateSession('s1', talk('u3', 'u2'))).toMatchObject({ status: 'saved' }); });
    expect(tree().messages.u3).toBeTruthy();
  });

  it('心跳是最後寫的，才打開網頁：說的第一句存得進去', async () => {
    heartbeat();
    const hook = await reopened();
    await act(async () => { expect(await hook.current.updateSession('s1', talk('u2', 'hb1'))).toMatchObject({ status: 'saved' }); });
    expect(tree().messages.a1.childrenIds).toEqual(['h1']);
  });

  it('伺服器重開後照樣能重試；其實存好了、只是沒收到回應，核對後算存好', async () => {
    const hook = await talkedAfterHeartbeat();
    server.epoch = 'b';
    await act(async () => { expect(await hook.current.updateSession('s1', talk('u3', 'u2'))).toMatchObject({ status: 'failed' }); });
    await act(async () => { await hook.current.recheckSession('s1'); });
    expect(hook.current.canRetrySave('s1')).toBe(true);
    await act(async () => { expect(await hook.current.retrySaveSession('s1')).toMatchObject({ status: 'saved' }); });
    const answer = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementationOnce(async (...request) => { await answer(...request); throw new TypeError('gone'); });
    await act(async () => { expect(await hook.current.updateSession('s1', talk('u4', 'u3'))).toMatchObject({ status: 'unknown' }); });
    await act(async () => { expect(await hook.current.recheckSession('s1')).toMatchObject({ status: 'saved' }); });
  });
});

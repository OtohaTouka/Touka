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
import { isTooLarge, sessionWritePayload, tooLargeToast } from '@/lib/session_persistence';
import type { PersistenceState } from '@/lib/session_persistence';
import { toast } from 'sonner';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';

import { patched } from '@/test/patched';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://x'),
  fetchTouka: vi.fn(),
  captureRequestScope: vi.fn(() => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 })),
  isRequestScopeCurrent: vi.fn(() => true),
  subscribeCredentialScope: vi.fn(() => () => {}),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn(), success: vi.fn(), loading: vi.fn(), dismiss: vi.fn() } }));

const reply = (body: unknown, status = 200) => ({ ok: status === 200, status, json: async () => body, clone() { return this; } }) as unknown as Response;
const refused = (code: ErrorCode) => reply({ detail: { code } }, ERRORS[code].status);
const treeOf = (session: Session | undefined) => session!.messages as TreeHistory;
const ids = (session: Session | undefined) => Object.keys(treeOf(session).messages).sort();
const AFTER = Object.keys(fixture.after.messages).sort();
const SPLIT = { status: 'split', moved_rounds: 2, kept_rounds: 2, to_soul: true };

const server = { stored: {} as Session, revision: 1, wholeOnly: false, split: async (): Promise<Response> => reply(SPLIT) };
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
/** 存檔的請求；`limitTo` 的伺服器不收只送有變的那種（422），那幾次不算。 */
const saves = () => calls(/\/sessions\/s1$/, 'POST')
  .filter(([, , options]) => !server.wholeOnly || 'messages' in JSON.parse(options!.body as string));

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

/** 這段對話切分的提示：先「正在切分」，再換成結果；`gone` 是有沒有被收掉。 */
const RESULT = { id: 'session-split-s1' };
const gone = (id: string) => vi.mocked(toast.dismiss).mock.calls.some(([one]) => one === id);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  Object.assign(server, { revision: 1, wholeOnly: false, split: doSplit });
  vi.mocked(fetchTouka).mockImplementation(async (_proxy, url, options) => {
    const path = String(url);
    if (path.endsWith('/split')) return server.split();
    if (path.endsWith('?snapshot=true')) return reply({ exists: true, revision: `r${server.revision}`,
      session: { is_home: false, home_for_agent: null, last_activity_at: 1, ...structuredClone(server.stored) } });
    if (options?.method !== 'POST') return reply([]);
    const { revision, ...body } = patched(server.stored.messages, JSON.parse(options.body as string));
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
      expect(vi.mocked(toast.loading).mock.calls).toEqual([[i18n.t('chat.split.working'), RESULT]]);
      expect(vi.mocked(toast.success).mock.calls[0][1]).toEqual(RESULT); // 換掉「正在切分」那則，沒有按鈕
      expect(gone(RESULT.id)).toBe(false);
      // 接著聊：以切過的存檔為底，照常存得進去
      await act(async () => { await result.current.updateSession('s1', editReply); });
      expect(treeOf(server.stored).messages.n7.content).toBe('my edit');
      expect(ids(server.stored)).toEqual(AFTER);
    });

  it.each([
    ['搬走幾輪：多說一句往上滑還看得到', { moved_rounds: 2 }, 'chat.split.done_home', { count: 2, kept: 2 }],
    ['只搬走沒在用的版本：往上滑看不到那些，不說', { moved_rounds: 0 }, 'chat.split.done_zero', { kept: 2 }],
  ])('切家對話——%s', async (_name, more, key, words) => {
    const { result } = await mount({ is_home: true, home_for_agent: 'Alice' });
    server.split = async () => { await doSplit(); return reply({ ...SPLIT, ...more }); };
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said()).toEqual([['success', i18n.t(key, words)]]);
    expect(String(said()[0][1]).includes('往上滑還看得到')).toBe(more.moved_rounds > 0);
  });

  it.each([{}, { is_home: true, home_for_agent: 'Alice' }])('英文只搬走 1 輪：不說「1 earlier rounds」（%o）', async over => {
    await i18n.changeLanguage('en');
    try {
      const { result } = await mount(over);
      server.split = async () => { await doSplit(); return reply({ ...SPLIT, moved_rounds: 1 }); };
      await act(async () => { await result.current.splitSession('s1'); });
      server.split = async () => reply({ ...SPLIT, moved_rounds: 1, to_soul: false });
      await act(async () => { await result.current.splitSession('s1'); });
      const texts = said().map(([, text]) => String(text));
      expect(texts).toHaveLength(2);
      for (const text of texts) expect(text).toMatch(/the earlier round is now/);
    } finally { await i18n.changeLanguage('zh-TW'); }
  });

  it('連按兩下：只送一次，也不說「正在回覆」；切完可以再按', async () => {
    const { result } = await mount();
    let finish!: () => void;
    server.split = async () => { await new Promise<void>(done => { finish = done; }); return doSplit(); };
    await act(async () => { void result.current.splitSession('s1'); void result.current.splitSession('s1'); });
    expect(splits()).toHaveLength(1);
    expect(said()).toEqual([]);
    await act(async () => { finish(); });
    expect(said()).toEqual([['success', i18n.t('chat.split.done', { count: 2, kept: 2 })]]);
    server.split = async () => reply({ status: 'not_needed', moved_rounds: 0, kept_rounds: 2 });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(splits()).toHaveLength(2);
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
    expect(gone(RESULT.id)).toBe(true); // 「正在切分」不能留在新的人的畫面上
  });

  it('切好了、重新讀的時候換了人：一樣不說結果', async () => {
    const { result } = await mount();
    const inner = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementation(async (proxy, url, options) => {
      if (String(url).endsWith('?snapshot=true')) vi.mocked(isRequestScopeCurrent).mockReturnValue(false);
      return inner(proxy, url, options);
    });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(splits()).toHaveLength(1);
    expect(said()).toEqual([]);
    expect(gone(RESULT.id)).toBe(true);
  });

  it('正在重新核對：先不切，說等一下', async () => {
    const { result } = await mount();
    await act(async () => { await result.current.updateSession('s1', editReply); });
    let finish!: (value: Response) => void;
    vi.mocked(fetchTouka).mockImplementationOnce(() => new Promise<Response>(done => { finish = done; }));
    await act(async () => { void result.current.recheckSession('s1'); });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(splits()).toHaveLength(0);
    expect(said()).toEqual([['info', i18n.t('chat.split.busy')]]);
    await act(async () => { finish(reply({}, 500)); });
  });

  it('請求帶著按下去那一刻的身分', async () => {
    const { result } = await mount();
    await act(async () => { await result.current.splitSession('s1'); });
    const [[, , options]] = calls(/\/split$/, 'POST');
    expect(options?.requestScope).toMatchObject({ authenticatedPrincipalId: 'access:a' });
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

/** 代理伺服器擋下的 413：內容不是 JSON，一讀就丟例外。 */
const tooLarge = () => ({ ok: false, status: 413, json: async () => { throw new SyntaxError('<html>'); } }) as unknown as Response;
const addTurn = (id: string, content: string) => (current: Readonly<Session>): Session => {
  const messages = structuredClone(treeOf(current as Session));
  const parentId = messages.currentId!;
  messages.messages[parentId].childrenIds.push(id);
  messages.messages[id] = { id, role: 'user', content, parentId, childrenIds: [] };
  messages.currentId = id;
  return { ...current, messages };
};
const bytes = (value: unknown) => new Blob([JSON.stringify(value)]).size;

describe('存檔太大（413）', () => {
  /** 上限是現在的存檔再多 `room` 個位元組：再大就回 413。伺服器是不認得只送有變的那種的舊版，才有整棵太大這回事。 */
  const limitTo = (room: number) => {
    const inner = vi.mocked(fetchTouka).getMockImplementation()!;
    const limit = bytes(treeOf(server.stored)) + room;
    server.wholeOnly = true;
    vi.mocked(fetchTouka).mockImplementation(async (proxy, url, options) => {
      if (options?.method === 'POST' && 'message_patch' in JSON.parse(options.body as string)) return refused('VALIDATION_ERROR');
      if (options?.method === 'POST' && !String(url).endsWith('/split') &&
          bytes(JSON.parse(options.body as string).messages) > limit) return tooLarge();
      return inner(proxy, url, options);
    });
  };
  /** 很大的一則在最前面：切分會把它搬走。 */
  const mountFull = async (over: Partial<Session> = {}) => {
    const messages = structuredClone(fixture.before) as unknown as TreeHistory;
    messages.messages.n0.content = '照'.repeat(4_000);
    const rendered = await mount({ messages, ...over });
    limitTo(300);
    return rendered;
  };
  const tooLargeSaid = (what: string) => ['error', i18n.t(`chat.too_large.${what}`)];
  const lastToast = () => vi.mocked(toast.error).mock.calls.at(-1)![1] as unknown as { id: string; duration: number; action?: { label: string; onClick: () => void } };
  const canSplit = (state: PersistenceState | undefined) => isTooLarge(state) && state.overflow !== undefined;
  const send = (id: string) => [addTurn(id, '新'.repeat(500)), {}, { backOut: true }] as const;

  it('送出一則太大：不停住、不留在清單；按提示上的「切分」之後，同一則再送就成功', async () => {
    const { result } = await mountFull();
    const before = structuredClone(server.stored);
    await act(async () => { expect(await result.current.updateSession('s1', ...send('u8'))).toMatchObject({ status: 'failed', error_code: 4001 }); });
    expect(server.stored).toEqual(before);
    expect(ids(result.current.getSession('s1'))).toEqual(ids(before));
    expect(canSplit(result.current.getPersistence('s1'))).toBe(true);
    expect(said()).toEqual([tooLargeSaid('send')]);
    // 不會自己消失，所以不能擋在右下角的「傳送」上
    expect(lastToast()).toMatchObject({ id: tooLargeToast('s1'), duration: Infinity, closeButton: true, position: 'top-center',
      action: { label: i18n.t('chat.split.action') } });

    await act(async () => { lastToast().action!.onClick(); });
    expect(gone(tooLargeToast('s1'))).toBe(true);
    expect(gone(RESULT.id)).toBe(false); // 另一個編號：收掉「太大了」不會連結果一起收掉
    const [{ pending_bytes }] = splits();
    expect(pending_bytes).toBeGreaterThan(1_500); // 位元組，不是字數（500 個字）
    expect(pending_bytes).toBeLessThan(2_000);
    expect(ids(result.current.getSession('s1'))).toEqual(AFTER);
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    await act(async () => { expect(await result.current.updateSession('s1', ...send('u8'))).toMatchObject({ status: 'saved' }); });
    expect(ids(server.stored)).toEqual([...AFTER, 'u8'].sort());
  });

  it('送出太大時還有別的修改在等：只拿掉送出的那則，別的照樣存', async () => {
    const { result } = await mountFull();
    await act(async () => {
      const sending = result.current.updateSession('s1', ...send('u8'));
      const renaming = result.current.updateSessionTitle('s1', 'renamed');
      await Promise.all([sending, renaming]);
    });
    expect(server.stored.title).toBe('renamed');
    expect(result.current.getSession('s1')!.title).toBe('renamed');
    expect(ids(result.current.getSession('s1'))).toEqual(ids(server.stored));
    expect(ids(server.stored)).not.toContain('u8');
  });

  it('改了 AI 的回覆太大：停住、改的字還在；切分之後接著存進去，搬走的沒有回來', async () => {
    const { result } = await mountFull();
    const edit = (current: Readonly<Session>): Session => {
      const next = editReply(current);
      treeOf(next).messages.n7.content = '改'.repeat(500);
      return next;
    };
    await act(async () => { expect(await result.current.updateSession('s1', edit)).toMatchObject({ status: 'failed', error_code: 4001 }); });
    expect(treeOf(result.current.getSession('s1')).messages.n7.content).toBe('改'.repeat(500));
    expect(result.current.getPersistence('s1')).toMatchObject({ status: 'failed' });
    expect(said()).toEqual([tooLargeSaid('edit')]);

    // 已經停住了再送一則：說同一件事，清單不多一則，也不送出去
    const sent = saves().length;
    await act(async () => { await result.current.updateSession('s1', ...send('u8')); });
    expect(saves()).toHaveLength(sent);
    expect(ids(result.current.getSession('s1'))).not.toContain('u8');
    expect(treeOf(result.current.getSession('s1')).messages.n7.content).toBe('改'.repeat(500));
    expect(said().at(-1)).toEqual(tooLargeSaid('send'));

    await act(async () => { await result.current.splitSession('s1'); });
    expect(treeOf(server.stored).messages.n7.content).toBe('改'.repeat(500));
    expect(ids(server.stored)).toEqual(AFTER);
    expect(ids(result.current.getSession('s1'))).toEqual(AFTER);
    expect(result.current.getPersistence('s1')).toMatchObject({ status: 'saved' });
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    expect(said().at(-1)![0]).toBe('success');
  });

  it('改到一半就送出：修改太大停住，排在後面的那則也不留在清單，修改還在', async () => {
    const { result } = await mountFull();
    const grow = (current: Readonly<Session>): Session => ({ ...addTurn('note', '長'.repeat(500))(current), title: 'mine' });
    await act(async () => {
      const editing = result.current.updateSession('s1', grow);
      const sending = result.current.updateSession('s1', ...send('u8'));
      expect(await sending).toMatchObject({ status: 'failed', error_code: 4001 });
      await editing;
    });
    expect(ids(result.current.getSession('s1'))).toContain('note');
    expect(ids(result.current.getSession('s1'))).not.toContain('u8');
    expect(result.current.getSession('s1')!.title).toBe('mine');
  });

  it('回覆做完、細節太大：畫面留完整的；切分之後步驟存進去，搬走的前段沒有回來', async () => {
    const { result } = await mountFull();
    const token = result.current.beginProducer('s1')!;
    const done = (current: Readonly<Session>): Session => {
      const next = addTurn('a8', '好')(current);
      Object.assign(treeOf(next).messages.a8, { role: 'assistant', steps: [{ id: 't', tool: 'read', args: {}, status: 'success', result: '長'.repeat(500) }] });
      return next;
    };
    await act(async () => { await result.current.completeProducer(token, done, { status: 'skipped', reason: 'no_text' }); });
    expect(said()).toEqual([tooLargeSaid('reply')]);
    expect(treeOf(result.current.getSession('s1')).messages.a8.steps).toHaveLength(1);
    await act(async () => { await result.current.splitSession('s1'); });
    expect(treeOf(server.stored).messages.a8.steps).toHaveLength(1);
    expect(ids(server.stored)).toEqual([...AFTER, 'a8'].sort());
    expect(result.current.getPersistence('s1')).toMatchObject({ status: 'saved' });
  });

  // 切分途中斷線、或自己按「重新核對」：太大是確定的，不能變成「不知道存了沒有」，「切分」要一直按得到
  const offline = async () => { throw new TypeError('offline'); };
  const growReply = (current: Readonly<Session>): Session => {
    const next = editReply(current);
    treeOf(next).messages.n7.content = '改'.repeat(500);
    return next;
  };
  it.each<[string, (list: ReturnType<typeof useSessionList>) => Promise<unknown>]>([
    ['切分時斷線', list => { vi.mocked(fetchTouka).mockImplementation(offline); return list.splitSession('s1'); }],
    ['伺服器說沒有確認、對話沒變', list => { server.split = async () => refused('SESSION_SAVE_FAILED'); return list.splitSession('s1'); }],
    ['按重新核對', list => list.recheckSession('s1')],
    ['斷線時按重新核對', list => { vi.mocked(fetchTouka).mockImplementation(offline); return list.recheckSession('s1'); }],
  ])('修改太大停住之後，%s：「切分」還在，再按一次就存進去', async (_case, step) => {
    const { result } = await mountFull();
    const online = vi.mocked(fetchTouka).getMockImplementation()!;
    await act(async () => { await result.current.updateSession('s1', growReply); });
    const before = result.current.getPersistence('s1');
    await act(async () => { await step(result.current); });
    expect(canSplit(result.current.getPersistence('s1'))).toBe(true);
    expect(result.current.getPersistence('s1')).toEqual(before);
    expect(treeOf(result.current.getSession('s1')).messages.n7.content).toBe('改'.repeat(500));

    vi.mocked(fetchTouka).mockImplementation(online);
    server.split = doSplit;
    await act(async () => { await result.current.splitSession('s1'); });
    expect(treeOf(server.stored).messages.n7.content).toBe('改'.repeat(500));
    expect(ids(server.stored)).toEqual(AFTER);
    expect(result.current.getPersistence('s1')).toMatchObject({ status: 'saved' });
  });

  it('送出太大（沒有停住）之後斷線按重新核對：不會變成停住，小的一則照樣送得出去', async () => {
    const { result } = await mountFull();
    const online = vi.mocked(fetchTouka).getMockImplementation()!;
    await act(async () => { await result.current.updateSession('s1', ...send('u8')); });
    vi.mocked(fetchTouka).mockImplementation(offline);
    await act(async () => { await result.current.recheckSession('s1'); });
    expect(canSplit(result.current.getPersistence('s1'))).toBe(true);
    vi.mocked(fetchTouka).mockImplementation(online);
    await act(async () => { expect(await result.current.updateSession('s1', addTurn('u9', '好'), {}, { backOut: true })).toMatchObject({ status: 'saved' }); });
  });

  it('別的分頁已經切好、伺服器說不需要切：畫面跟上之後就不再說太大', async () => {
    const { result } = await mountFull();
    await act(async () => { await result.current.updateSession('s1', ...send('u8')); });
    await doSplit();
    server.split = async () => reply({ status: 'not_needed', moved_rounds: 0, kept_rounds: 2 });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(ids(result.current.getSession('s1'))).toEqual(AFTER);
    expect(result.current.getPersistence('s1')).toBeUndefined();
    expect(said().at(-1)).toEqual(['info', i18n.t('chat.split.not_needed')]);
  });

  it('最近這一則自己就太大：不重新讀，也還是說太大', async () => {
    const { result } = await mountFull();
    await act(async () => { await result.current.updateSession('s1', growReply); });
    vi.mocked(fetchTouka).mockClear();
    server.split = async () => reply({ status: 'too_large', moved_rounds: 0, kept_rounds: 4 });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(calls(/snapshot=true$/, 'GET')).toHaveLength(0);
    expect(canSplit(result.current.getPersistence('s1'))).toBe(true);
  });

  it('改的是會被搬走的那一則：接不上就照實說，改的字還在畫面上，也不再叫人按「切分」', async () => {
    const { result } = await mountFull();
    const edit = (current: Readonly<Session>): Session => {
      const messages = structuredClone(treeOf(current as Session));
      messages.messages.n1.content = '改'.repeat(500);
      return { ...current, messages };
    };
    await act(async () => { await result.current.updateSession('s1', edit); });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(said().at(-1)).toEqual(['warning', i18n.t('chat.split.unsaved')]);
    expect(treeOf(result.current.getSession('s1')).messages.n1.content).toBe('改'.repeat(500));
    expect(ids(server.stored)).toEqual(AFTER);
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    expect(result.current.canAdoptStored('s1')).toBe(true);
  });

  it('匯入同意覆蓋、整份太大：切的會是伺服器上原本那段，所以不給「切分」；也不給重試', async () => {
    const { result } = await mountFull();
    const stored = structuredClone(server.stored);
    const imported = { ...server.stored, title: 'imported', messages: { messages: {
      x1: { id: 'x1', role: 'user', content: '匯'.repeat(6_000), parentId: null, childrenIds: [] } }, currentId: 'x1' } } as unknown as Session;
    await act(async () => { await result.current.syncSession(imported, {}, { overwrite: true }); });
    expect(said()).toEqual([tooLargeSaid('import')]);
    expect(lastToast()).toHaveProperty('action', undefined); // 要寫出來：同一個編號，不寫會留著上次的按鈕
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    await act(async () => { await result.current.recheckSession('s1'); });
    expect(result.current.canRetrySave('s1')).toBe(false);
    expect(result.current.canAdoptStored('s1')).toBe(true);
    expect(server.stored).toEqual(stored);
  });

  it('匯入的新對話太大：只說存不進去，沒有「切分」', async () => {
    const { result } = await mountFull();
    vi.mocked(fetchTouka).mockImplementation(async (_proxy, url, options) =>
      options?.method === 'POST' ? tooLarge() : String(url).includes('snapshot') ? reply({ exists: false, revision: 'absent', session: null }) : reply([]));
    await act(async () => { await result.current.syncSession({ ...server.stored, id: 's9' }); });
    expect(said()).toEqual([tooLargeSaid('import')]);
    expect(lastToast().action).toBeUndefined();
    expect(canSplit(result.current.getPersistence('s9'))).toBe(false);
  });

  /** 「還差多少」：畫面上這份比伺服器現在那份大多少；算小了，下一次切分空出來的就不夠。 */
  const missing = (page: Session) => bytes(sessionWritePayload(page)) - bytes(sessionWritePayload(server.stored));

  it('別的分頁切過、接上去還是太大：還差多少從切過的那份算', async () => {
    const { result } = await mountFull();
    const page = addTurn('huge', '大'.repeat(9_000));
    await doSplit();
    await act(async () => { await result.current.updateSession('s1', page); });
    expect(result.current.getPersistence('s1')).toMatchObject({ overflow: missing(page(server.stored)) });
  });

  it('切了還是太大：照實說，內容還在畫面上，還可以再切', async () => {
    const { result } = await mountFull();
    await act(async () => { await result.current.updateSession('s1', addTurn('huge', '大'.repeat(9_000))); });
    await act(async () => { await result.current.splitSession('s1'); });
    expect(result.current.getPersistence('s1')).toMatchObject({ overflow: missing(addTurn('huge', '大'.repeat(9_000))(server.stored)) });
    expect(vi.mocked(toast.dismiss).mock.invocationCallOrder.at(-1)).toBeGreaterThan(vi.mocked(toast.error).mock.invocationCallOrder.at(-1)!); // 重試又說的「太大了」收掉，只留結果
    expect(ids(server.stored)).toEqual(AFTER);
    expect(ids(result.current.getSession('s1'))).toContain('huge');
    expect(canSplit(result.current.getPersistence('s1'))).toBe(true);
    expect(said().at(-1)).toEqual(['warning', i18n.t('chat.split.still_too_large')]);
  });

  it('這一則自己就太大，從側欄切：較早的搬走了，但不叫人再切一次（切幾次都一樣）', async () => {
    const { result } = await mountFull();
    const before = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementation(async (...request) => {
      const sent = request[2]?.method === 'POST' && typeof request[2].body === 'string' ? request[2].body : '';
      return sent.includes('"message_patch"') ? tooLarge() : before(...request);
    });
    await act(async () => { await result.current.updateSession('s1', addTurn('huge', '大'.repeat(9_000))); });
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    await act(async () => { await result.current.splitSession('s1'); });
    expect(ids(server.stored)).toEqual(AFTER);
    expect(ids(result.current.getSession('s1'))).toContain('huge');
    expect(said().at(-1)).toEqual(['warning', i18n.t('chat.split.unsaved')]);
  });

  it('別的分頁已經切過：送出照樣接上去存好，不說太大', async () => {
    const { result } = await mountFull();
    await doSplit();
    await act(async () => { expect(await result.current.updateSession('s1', ...send('u8'))).toMatchObject({ status: 'saved' }); });
    expect(ids(server.stored)).toEqual([...AFTER, 'u8'].sort());
    expect(canSplit(result.current.getPersistence('s1'))).toBe(false);
    expect(said()).toEqual([]);
  });
});

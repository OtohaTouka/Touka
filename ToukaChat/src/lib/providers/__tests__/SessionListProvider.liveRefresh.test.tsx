/**
 * 開著的對話跟上別處（live-refresh，ADR-0081 修訂 2026-12-08）在清單 provider 這邊的三件事：
 * 讀單筆存檔換上（受保護的不蓋）、晚到的清單不蓋本頁剛改過的內容、兩個視窗接著同一輪時後存的那邊不算保存失敗。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import { getLinearMessages, migrateFlatToTree, type TreeHistory } from '@/lib/tree_history';
import type { Session } from '@/lib/types';
import { SessionListProvider, useSessionList } from '../SessionListProvider';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(),
  captureRequestScope: () => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: vi.fn(() => true), subscribeCredentialScope: () => () => {},
}));
vi.mock('@/lib/error_handler', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()),
  logSSOTError: vi.fn(), errorMsg: (code: string) => code,
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

type Serve = (path: string) => Response | Promise<Response>;
const fetchMock = vi.mocked(fetchTouka);
const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as unknown as Response;
const node = (id: string, role: string, content: string, parentId: string | null, childrenIds: string[] = []) =>
  ({ id, role, content, parentId, childrenIds });
const turn = (reply?: string, user = 'hi'): TreeHistory => (reply === undefined
  ? { currentId: 'u1', messages: { u1: node('u1', 'user', user, null) } }
  : { currentId: 'a1', messages: { u1: node('u1', 'user', user, null, ['a1']), a1: node('a1', 'assistant', reply, 'u1') } }
) as unknown as TreeHistory;
const session = (messages: TreeHistory, extra: Partial<Session> = {}): Session => ({
  id: 's1', title: 's1', messages, updatedAt: 1, agent_id: null, project_id: null, auth_level: 'Manual',
  active_mcp_servers: [], active_skills: [], context_summary: null, ...extra,
});
const snapshot = (stored: Session | null, revision: string) => json(stored
  ? { exists: true, revision, session: { ...stored, is_home: false, home_for_agent: null, last_activity_at: 1 } }
  : { exists: false, revision, session: null });
const persistence = (value: object, id = 's1') => json({ status: 'success', session_id: id, persistence: value });
const conflict = () => persistence({ status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id });
const saved = (revision: string, id = 's1') => persistence({ status: 'saved', representation: 'full', revision }, id);
const currentId = (value?: Session) => (value?.messages as TreeHistory | undefined)?.currentId;
const snapshotReads = () => fetchMock.mock.calls.filter(([, path]) => String(path).includes('snapshot=true')).length;

let handlers: { list: Serve; snapshot: Serve; post: Serve };
function serve(next: Partial<typeof handlers>) { handlers = { ...handlers, ...next }; }
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(next => { resolve = next; });
  return { promise, resolve };
}
const wrapper = ({ children }: { children: React.ReactNode }) => <SessionListProvider>{children}</SessionListProvider>;

async function mount(list: Session[]) {
  serve({ list: () => json(list) });
  const rendered = renderHook(() => useSessionList(), { wrapper });
  await act(async () => {});
  fetchMock.mockClear();
  return rendered;
}

/** 這段對話先和存檔（版本 `revision`）核對過，像送出 user 那則之後的狀態。 */
async function mountConfirmed(stored: Session, revision = 'r1') {
  const rendered = await mount([]);
  serve({ snapshot: () => snapshot(stored, revision) });
  await act(async () => { await rendered.result.current.discoverSession('s1'); });
  fetchMock.mockClear();
  return rendered;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  handlers = { list: () => json([]), snapshot: () => snapshot(null, 'none'), post: () => saved('r9') };
  fetchMock.mockImplementation(async (_origin, path, options) => (options?.method === 'POST' ? handlers.post(String(path))
    : String(path).includes('snapshot=true') ? handlers.snapshot(String(path)) : handlers.list(String(path))));
});

describe('pullStoredSession', () => {
  it('存檔較新：換上，帶版本與輪數', async () => {
    const { result } = await mountConfirmed(session(turn()));
    serve({ snapshot: () => snapshot(session(turn('yo')), 'r2') });
    let outcome: unknown;
    await act(async () => { outcome = await result.current.pullStoredSession('s1'); });
    expect(outcome).toBe('replaced');
    expect(result.current.getSession('s1')).toMatchObject({ revision: 'r2', round_count: 1 });
    expect(currentId(result.current.getSession('s1'))).toBe('a1');
  });

  it('版本相同：不動', async () => {
    const { result } = await mountConfirmed(session(turn()));
    const before = result.current.getSession('s1');
    let outcome: unknown;
    await act(async () => { outcome = await result.current.pullStoredSession('s1'); });
    expect(outcome).toBe('current');
    expect(result.current.getSession('s1')).toBe(before);
  });

  it('清單拿掉了版本、內容一樣：只補上版本', async () => {
    const { result } = await mount([session(turn())]);
    serve({ snapshot: () => snapshot(session(turn()), 'r1') });
    let outcome: unknown;
    await act(async () => { outcome = await result.current.pullStoredSession('s1'); });
    expect(outcome).toBe('current');
    expect(result.current.getSession('s1')?.revision).toBe('r1');
  });

  type Rendered = Awaited<ReturnType<typeof mountConfirmed>>;
  const protections: [string, (rendered: Rendered) => Promise<void>][] = [
    ['保存失敗停住', async ({ result }) => {
      serve({ post: conflict });
      await act(async () => { await result.current.updateSession('s1', current => ({ ...current, title: 'mine' })); });
    }],
    ['正在寫', async ({ result }) => {
      serve({ post: () => new Promise<Response>(() => {}) });
      act(() => { void result.current.updateSession('s1', current => ({ ...current, title: 'mine' })); });
    }],
    ['自己在跑', async ({ result }) => { act(() => { result.current.beginProducer('s1'); }); }],
    ['外部整樹未確認', async ({ result }) => {
      act(() => { result.current.setSessions(previous => previous.map(item => ({ ...item, title: 'mine' }))); });
    }],
  ];
  it.each(protections)('受保護（%s）：不讀也不蓋', async (_name, protect) => {
    const rendered = await mountConfirmed(session(turn()));
    await protect(rendered);
    fetchMock.mockClear();
    serve({ snapshot: () => snapshot(session(turn('yo')), 'r2') });
    let outcome: unknown;
    await act(async () => { outcome = await rendered.result.current.pullStoredSession('s1'); });
    expect(outcome).toBe('skipped');
    expect(snapshotReads()).toBe(0);
    expect(currentId(rendered.result.current.getSession('s1'))).toBe('u1');
  });

  it('讀的期間本頁改了這段：不蓋', async () => {
    const { result } = await mountConfirmed(session(turn()));
    const late = deferred<Response>();
    serve({ snapshot: () => late.promise, post: () => saved('r2') });
    let pulling!: Promise<unknown>;
    act(() => { pulling = result.current.pullStoredSession('s1'); });
    await act(async () => { await result.current.updateSession('s1', current => ({ ...current, title: 'mine' })); });
    let outcome: unknown;
    await act(async () => { late.resolve(snapshot(session(turn('yo')), 'r3')); outcome = await pulling; });
    expect(outcome).toBe('skipped');
    expect(result.current.getSession('s1')).toMatchObject({ title: 'mine', revision: 'r2' });
    expect(currentId(result.current.getSession('s1'))).toBe('u1');
  });

  it('讀的期間換了帳號或後端：不蓋', async () => {
    const { result } = await mountConfirmed(session(turn()));
    const late = deferred<Response>();
    serve({ snapshot: () => late.promise });
    let pulling!: Promise<unknown>;
    act(() => { pulling = result.current.pullStoredSession('s1'); });
    vi.mocked(isRequestScopeCurrent).mockReturnValue(false);
    let outcome: unknown;
    await act(async () => { late.resolve(snapshot(session(turn('yo')), 'r2')); outcome = await pulling; });
    expect(outcome).toBe('skipped');
    expect(currentId(result.current.getSession('s1'))).toBe('u1');
  });

  it('存檔不存在：不動，也不停住之後的保存', async () => {
    const { result } = await mountConfirmed(session(turn()));
    serve({ snapshot: () => snapshot(null, 'gone') });
    let outcome: unknown;
    await act(async () => { outcome = await result.current.pullStoredSession('s1'); });
    expect(outcome).toBe('skipped');
    expect(result.current.getPersistence('s1')?.status).not.toBe('failed');
    serve({ post: () => saved('r2') });
    let next: unknown;
    await act(async () => { next = await result.current.updateSession('s1', current => ({ ...current, title: 'mine' })); });
    expect(next).toMatchObject({ status: 'saved', revision: 'r2' });
  });
});

describe('晚到的清單不蓋本頁剛改過的內容（live-refresh 3.5）', () => {
  it('請求期間本頁存好的那段：不被送出前的舊清單蓋回去', async () => {
    const { result } = await mountConfirmed(session(turn()));
    const late = deferred<Response>();
    serve({ list: () => late.promise, post: () => saved('r2') });
    let refreshing!: Promise<unknown>;
    act(() => { refreshing = result.current.refreshSessions(); });
    await act(async () => { await result.current.updateSession('s1', current => ({ ...current, messages: turn('yo') })); });
    await act(async () => { late.resolve(json([session(turn())])); await refreshing; });
    expect(currentId(result.current.getSession('s1'))).toBe('a1');
    expect(result.current.getSession('s1')?.revision).toBe('r2');
  });

  it('請求期間本頁新建的對話（舊清單沒有）：不被拿掉', async () => {
    const { result } = await mountConfirmed(session(turn()));
    const late = deferred<Response>();
    serve({ list: () => late.promise, post: () => saved('n-r1', 'n1'),
      snapshot: path => (path.includes('/n1?') ? snapshot(null, 'n-r0') : snapshot(session(turn()), 'r1')) });
    let refreshing!: Promise<unknown>;
    act(() => { refreshing = result.current.refreshSessions(); });
    await act(async () => { await result.current.syncSession(session(turn(), { id: 'n1', title: 'new' })); });
    await act(async () => { late.resolve(json([session(turn())])); await refreshing; });
    expect(result.current.getPersistence('n1')).toMatchObject({ status: 'saved', revision: 'n-r1' });
    expect(result.current.getSession('n1')).toMatchObject({ title: 'new' });
  });

  it('兩次重抓重疊：後回來的那次照常生效', async () => {
    const { result } = await mount([session(turn(), { title: 'v0' })]);
    const [first, second] = [deferred<Response>(), deferred<Response>()];
    const lists = [first.promise, second.promise];
    serve({ list: () => lists.shift()! });
    let one!: Promise<unknown>;
    let two!: Promise<unknown>;
    act(() => { one = result.current.refreshSessions(); two = result.current.refreshSessions(); });
    await act(async () => { first.resolve(json([session(turn(), { title: 'v1' })])); await one; });
    await act(async () => { second.resolve(json([session(turn('yo'), { title: 'v2' })])); await two; });
    expect(result.current.getSession('s1')?.title).toBe('v2');
  });
});

describe('清單請求回來的順序和送出的不同（ADR-0301 修訂 2026-12-15）', () => {
  type Ui = { current: ReturnType<typeof useSessionList> };
  const chat = (id: string, extra: Partial<Session>) => session(turn('yo'), { id, title: id, agent_id: 'Alice', ...extra });
  const homeIs = (home: 'a' | 'b') => ['a', 'b'].map(id => chat(id, id === home
    ? { is_home: true, home_for_agent: 'Alice', is_old_home: false } : { is_home: false, home_for_agent: null, is_old_home: true }));
  const marks = (ui: Ui) => Object.fromEntries(ui.current.sessions.map(item =>
    [item.id, item.is_home ? 'home' : item.is_old_home ? 'old' : 'plain']));

  /** 兩次重抓都還沒回來；`between` 在兩次之間做。 */
  async function twoLists(initial: Session[], between: (ui: Ui) => void = () => {}) {
    const { result } = await mount(initial);
    const [first, second] = [deferred<Response>(), deferred<Response>()];
    const lists = [first.promise, second.promise];
    serve({ list: () => lists.shift()! });
    let one!: Promise<Session[]>;
    let two!: Promise<Session[]>;
    act(() => { one = result.current.refreshSessions(); });
    act(() => { between(result); two = result.current.refreshSessions(); });
    const answer = async (which: typeof first, refresh: Promise<Session[]>, list: Session[]) => {
      let returned!: Session[];
      await act(async () => { which.resolve(json(list)); returned = await refresh; });
      return returned;
    };
    return { result, older: (list: Session[]) => answer(first, one, list), newer: (list: Session[]) => answer(second, two, list) };
  }

  it('先送出的那份最後才回來：整份不用，回傳現在的清單', async () => {
    const { result, older, newer } = await twoLists([session(turn(), { title: 'v0' })]);
    await newer([session(turn('yo'), { title: 'v2' })]);
    const returned = await older([session(turn(), { title: 'v1' })]);
    expect(result.current.getSession('s1')?.title).toBe('v2');
    expect(returned).toBe(result.current.sessions);
  });

  it('換家前送出的清單最後才回來：家不退回前一個', async () => {
    const { result, older, newer } = await twoLists(homeIs('b'), ui => ui.current.applySavedHome('a', 'Alice', true));
    await newer(homeIs('a'));
    expect(marks(result)).toEqual({ a: 'home', b: 'old' });
    await older(homeIs('b'));
    expect(marks(result)).toEqual({ a: 'home', b: 'old' });
  });

  it('換家前送出的清單先回來：新家不會又標成舊家，換家後那份回來就全對', async () => {
    const { result, older, newer } = await twoLists(homeIs('b'), ui => ui.current.applySavedHome('a', 'Alice', true));
    await older(homeIs('b'));
    const isNewHome = { is_home: true, home_for_agent: 'Alice', is_old_home: false };
    expect(result.current.getSession('a')).toMatchObject(isNewHome);
    // 確認過的那一份也要對：這時在新家聊完一輪，畫面換成它
    serve({ post: () => saved('r9', 'a') });
    const producer = result.current.beginProducer('a')!;
    await act(async () => {
      await result.current.completeProducer(producer, current => ({ ...current, title: 'final' }), { status: 'skipped', reason: 'no_text' });
    });
    expect(result.current.getSession('a')).toMatchObject({ title: 'final', ...isNewHome });
    await newer(homeIs('a'));
    expect(marks(result)).toEqual({ a: 'home', b: 'old' });
  });
});

describe('家標記以清單為準（ADR-0301 修訂 2026-12-15）', () => {
  type Ui = { current: ReturnType<typeof useSessionList> };
  const HOME = { is_home: true, home_for_agent: 'Alice', is_old_home: false };
  const OLD = { is_home: false, home_for_agent: null, is_old_home: true };
  const PLAIN = { is_home: false, home_for_agent: null, is_old_home: false };
  const chat = (id: string, extra: Partial<Session> = PLAIN) => session(turn('yo'), { id, title: id, agent_id: 'Alice', ...extra });
  const stored = (value: Session, revision: string) => { // 單筆存檔沒有 is_old_home
    const { is_old_home: _mark, ...rest } = value;
    return json({ exists: true, revision, session: { ...rest, last_activity_at: 1 } });
  };
  const marks = (ui: Ui) => Object.fromEntries(ui.current.sessions.map(item =>
    [item.id, item.is_home ? 'home' : item.is_old_home ? 'old' : 'plain']));
  /** 聊完一輪：畫面換成確認過的那一份，家標記也要對。 */
  async function finishTurn(ui: Ui, id: string) {
    serve({ post: () => saved('r9', id) });
    const producer = ui.current.beginProducer(id)!;
    await act(async () => {
      await ui.current.completeProducer(producer, current => ({ ...current, updatedAt: 3 }), { status: 'skipped', reason: 'no_text' });
    });
  }

  // 別的視窗把家從 w 換成 x；這一頁點其中一段：重抓清單，同時讀那段的存檔接回剛結束的一輪
  it.each([
    ['新家，存檔先回來', 'x', true], ['新家，清單先回來', 'x', false],
    ['舊家，存檔先回來', 'w', true], ['舊家，清單先回來', 'w', false],
  ])('別的視窗換了家，這一頁點%s：兩段的標記都跟上', async (_case, clicked, readFirst) => {
    const { result } = await mount([chat('w', HOME), chat('x')]);
    const now = [chat('w', OLD), chat('x', HOME)];
    const [list, read] = [deferred<Response>(), deferred<Response>()];
    serve({ list: () => list.promise, snapshot: () => read.promise });
    let listing!: Promise<unknown>;
    let reading!: Promise<unknown>;
    act(() => { listing = result.current.refreshSessions(); reading = result.current.prepareResume(clicked); });
    const answers = [
      () => act(async () => { read.resolve(stored(now.find(item => item.id === clicked)!, 'r5')); await reading; }),
      () => act(async () => { list.resolve(json(now)); await listing; }),
    ];
    for (const answer of readFirst ? answers : answers.reverse()) await answer();
    expect(marks(result)).toEqual({ w: 'old', x: 'home' });
    await finishTurn(result, clicked);
    expect(marks(result)).toEqual({ w: 'old', x: 'home' });
  });

  it('存檔失敗停住的那段，別的視窗換了家：改用存檔內容後不會有兩個家', async () => {
    const { result } = await mount([chat('w'), chat('x', HOME)]);
    serve({ snapshot: () => stored(chat('x', HOME), 'r1'),
      post: () => persistence({ status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id }, 'x') });
    await act(async () => { await result.current.updateSessionTitle('x', 'mine'); });
    const theirs = chat('x', { ...PLAIN, title: 'theirs' });
    serve({ list: () => json([chat('w', HOME), theirs]), snapshot: () => stored(theirs, 'r7') });
    await act(async () => { await result.current.refreshSessions(); });
    expect(result.current.getSession('x')?.title).toBe('mine');
    await act(async () => { await result.current.recheckSession('x'); });
    await act(async () => { await result.current.adoptStoredSession('x'); });
    expect(result.current.getSession('x')?.title).toBe('theirs');
    expect(marks(result)).toEqual({ w: 'home', x: 'plain' });
  });

  it.each([
    ['跟上別處的讀取', [chat('x'), chat('y')], (ui: Ui) => ui.current.pullStoredSession('x')],
    ['新出現的對話的下載', [chat('y')], (ui: Ui) => ui.current.discoverSession('x')],
  ])('%s帶回設家前的家，設家後的清單把它改對', async (_case, initial, read) => {
    const { result } = await mount(initial);
    const [list, before] = [deferred<Response>(), deferred<Response>()];
    serve({ list: () => list.promise, snapshot: () => before.promise });
    let listing!: Promise<unknown>;
    let reading!: Promise<unknown>;
    act(() => { reading = read(result); });
    act(() => { result.current.applySavedHome('y', 'Alice', true); listing = result.current.refreshSessions(); });
    await act(async () => { before.resolve(stored(chat('x', HOME), 'r5')); await reading; });
    await act(async () => { list.resolve(json([chat('x'), chat('y', HOME)])); await listing; });
    expect(marks(result)).toEqual({ x: 'plain', y: 'home' });
  });

  it('無痕對話不跟清單，家標記沒變的對話照用原物件', async () => {
    const { result } = await mount([chat('x', HOME)]);
    act(() => { result.current.beginProducer('x'); });
    const before = result.current.getSession('x');
    serve({ list: () => json([chat('x', HOME)]) });
    await act(async () => { await result.current.refreshSessions(); });
    expect(result.current.getSession('x')).toBe(before);
    act(() => { result.current.setSessions(previous => [...previous, { ...chat('n'), incognito: true }]); });
    serve({ list: () => json([chat('x', HOME), chat('n', HOME)]) });
    await act(async () => { await result.current.refreshSessions(); });
    expect(result.current.getSession('n')).toMatchObject({ incognito: true, ...PLAIN });
  });
});

describe('兩個視窗接著同一輪（live-refresh 3.6）', () => {
  const textSaved = { status: 'saved', representation: 'text', revision: 'r2' } as const;

  async function finish(stored: Session | null, post: Serve, during?: (rendered: Awaited<ReturnType<typeof mountConfirmed>>) => void) {
    const rendered = await mountConfirmed(session(turn()));
    serve({ post, snapshot: () => snapshot(stored, 'r3') });
    const producer = rendered.result.current.beginProducer('s1')!;
    let outcome: unknown;
    await act(async () => {
      const done = rendered.result.current.completeProducer(producer, current => ({ ...current, messages: turn('hello') }), textSaved, 'completed');
      during?.(rendered);
      outcome = await done;
    });
    return { result: rendered.result, outcome };
  }

  it('版本衝突、存檔已有同一個回覆（同 id、同上一則、同文字）：換上存檔、當作已保存', async () => {
    const { result, outcome } = await finish(session(turn('hello'), { title: 'other window' }), conflict);
    expect(outcome).toEqual({ status: 'saved', representation: 'full', revision: 'r3' });
    expect(result.current.getPersistence('s1')).toEqual(outcome);
    expect(result.current.getSession('s1')).toMatchObject({ title: 'other window', revision: 'r3' });
  });

  it('文字不同：照舊保存失敗', async () => {
    const { result, outcome } = await finish(session(turn('something else')), conflict);
    expect(outcome).toMatchObject({ status: 'failed' });
    expect(result.current.getPersistence('s1')?.status).toBe('failed');
  });

  it('上一則的內容不同：照舊保存失敗', async () => {
    const { outcome } = await finish(session(turn('hello', 'edited elsewhere')), conflict);
    expect(outcome).toMatchObject({ status: 'failed' });
  });

  it('回覆節點不在存檔裡：照舊保存失敗', async () => {
    const { outcome } = await finish(session(turn()), conflict);
    expect(outcome).toMatchObject({ status: 'failed' });
  });

  it('網路錯誤（結果不明）：不讀存檔，照舊', async () => {
    const { outcome } = await finish(session(turn('hello')), () => ({ ok: false, status: 500, json: async () => ({}) }) as unknown as Response);
    expect(outcome).toMatchObject({ status: 'unknown' });
    expect(snapshotReads()).toBe(0);
  });

  it('本頁還沒送出的變更：換上存檔後照樣重播', async () => {
    const posts = [conflict(), saved('r4')];
    const { result, outcome } = await finish(session(turn('hello'), { title: 'other window' }), () => posts.shift()!, ({ result: list }) => {
      void list.current.updateSession('s1', current => ({ ...current, title: 'mine' }));
    });
    expect(outcome).toMatchObject({ status: 'saved', revision: 'r3' });
    expect(result.current.getSession('s1')?.title).toBe('mine');
    expect(currentId(result.current.getSession('s1'))).toBe('a1');
  });
});

describe('這一輪進行中別處改過標題或模式（ADR-NNNN）：後端接在最新的存檔上存好、仍回被拒', () => {
  const refused = { status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id } as const;

  async function finishRefused(stored: Session | null, generation: 'completed' | 'cancelled' | 'error' = 'completed') {
    const rendered = await mountConfirmed(session(turn()));
    serve({ post: conflict, snapshot: () => snapshot(stored, 'r3') });
    const producer = rendered.result.current.beginProducer('s1')!;
    let outcome: unknown;
    await act(async () => {
      outcome = await rendered.result.current.completeProducer(producer,
        current => ({ ...current, messages: turn('hello') }),
        generation === 'error' ? { status: 'skipped', reason: 'generation_failed' } : refused, generation);
    });
    return { result: rendered.result, outcome };
  }

  it('存檔已有同一個回覆：換上存檔，標題與模式用別處改過的', async () => {
    const { result, outcome } = await finishRefused(session(turn('hello'), { title: 'renamed', auth_level: 'Manual' }));
    expect(outcome).toEqual({ status: 'saved', representation: 'full', revision: 'r3' });
    expect(result.current.getSession('s1')).toMatchObject({ title: 'renamed', auth_level: 'Manual', revision: 'r3' });
  });

  it.each(['completed', 'error'] as const)(
    '回覆插在後來的外人訊息之前（SNS 在家模式；%s）：換上整份存檔，後來的訊息接在回覆後面、不多一個分支', async generation => {
      const stored = { currentId: 's2', messages: {
        u1: node('u1', 'user', 'hi', null, ['a1']), a1: node('a1', 'assistant', 'hello', 'u1', ['s1']),
        s1: node('s1', 'user', 'from outside', 'a1'), s2: node('s2', 'assistant', 'to outside', 's1'),
      } } as unknown as TreeHistory;
      const { result, outcome } = await finishRefused(session(stored), generation);
      expect(outcome).toEqual({ status: 'saved', representation: 'full', revision: 'r3' });
      const shown = migrateFlatToTree(result.current.getSession('s1')!.messages);
      expect(getLinearMessages(shown).map(message => message.id)).toEqual(['u1', 'a1', 's1', 's2']);
      expect(shown.messages.u1.childrenIds).toEqual(['a1']);
    });

  it('存檔沒有這個回覆（真的沒存進去）：照舊保存失敗', async () => {
    const { outcome } = await finishRefused(session(turn()));
    expect(outcome).toMatchObject({ status: 'failed' });
  });

  it('按停止的不試', async () => {
    const { outcome } = await finishRefused(session(turn('hello')), 'cancelled');
    expect(outcome).toMatchObject({ status: 'failed' });
    expect(snapshotReads()).toBe(0);
  });
});

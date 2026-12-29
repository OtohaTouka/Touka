/**
 * 按「停止」之後（ADR-0231 決定 6）：後端答應停好了，就由畫面把停下來的那一則存一次，不跳保存提示；
 * 還沒答應之前照樣顯示（核准卡還能按）、不收下一則；沒送到的照舊提示。用真的兩個 Provider，假的只有伺服器。
 */
import React from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { clearAccessToken, setAccessToken } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import i18n from '@/lib/i18n';
import { DebugProvider } from '@/lib/providers/DebugProvider';
import { SessionListProvider, useSessionList } from '@/lib/providers/SessionListProvider';
import { StreamRegistryProvider, useStreamRegistry } from '@/lib/providers/StreamRegistryProvider';

import { patched } from '@/test/patched';

vi.mock('@/hooks/useLocalStorage', () => ({
  getLocalStorageItem: (key: string, fallback: unknown) => key === 'touka_connections'
    ? [{ id: 'proxy', provider: 'proxy', enabled: true, url: 'http://synthetic.invalid', protocol: 'openai' }] : fallback,
  setLocalStorageItem: vi.fn(),
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(), errorMsg: (code: string) => code, getErrorCode: () => undefined, getResponseErrorCode: async () => undefined,
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn(), success: vi.fn() } }));

interface StoredNode {
  role: string; content: string; generationStopped?: boolean;
  steps?: { id: string; status: string; resultUnknown?: boolean; notRun?: boolean }[];
}
interface Stored { messages: { messages: Record<string, StoredNode>; currentId: string | null } }

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
/** 存檔裡和這裡無關、但讀快照時一定要有的欄位。 */
const META = {
  id: 's1', title: 't', updatedAt: 1, last_activity_at: 1, is_home: false, home_for_agent: null, agent_id: 'm', project_id: null,
  context_summary: null, auth_level: 'Manual', active_mcp_servers: [], active_skills: [],
};
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <SessionListProvider><DebugProvider><StreamRegistryProvider>{children}</StreamRegistryProvider></DebugProvider></SessionListProvider>
);

/** 照版本存檔、會回覆一半、永遠不自己存停下來那一則的伺服器；停止怎麼回由測試決定。 */
function fakeServer(stop: () => Promise<Response>, listed = true) {
  let revision = 1;
  let stored: Stored = { messages: { messages: {}, currentId: null } };
  let started: Record<string, unknown> | null = null;
  let live: Record<string, unknown> | null = null;
  let push: (line: unknown) => void = () => {};
  let held: Promise<void> | undefined;
  let answerStop: () => void = () => {};
  const save = (sent: Stored & { revision: string }) => {
    if (sent.revision !== `r${revision}`) return { status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id };
    stored = { ...stored, ...sent };
    revision += 1;
    return { status: 'saved', representation: 'full', revision: `r${revision}` };
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    const session = { ...META, ...stored };
    if (path === '/v1/ui/sessions') return json(listed ? [{ ...session, revision: `r${revision}` }] : []);
    if (path === '/v1/ui/sessions/s1' && options?.method !== 'POST') return json({ exists: true, revision: `r${revision}`, session });
    if (path === '/v1/ui/sessions/s1/stream') return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } });
    if (path === '/v1/ui/streams/active') return json({ streams: [] });
    if (path.endsWith('/stop')) { await held; return stop(); }
    if (path.endsWith('/stream/state')) {
      return json({ state: live && {
        session_id: 's1', stream_id: live.stream_id, status: 'active', last_seq: 0, started_at: 1, started: live, terminal: null,
      } });
    }
    if (path === '/v1/ui/sessions/s1' && options?.method === 'POST') {
      return json({ status: 'success', session_id: 's1', persistence: save(patched(stored.messages, JSON.parse(String(options.body)))) });
    }
    if (path === '/v1/chat/completions') {
      const { ui_persistence: ui } = JSON.parse(String(options!.body));
      started = {
        type: 'touka_stream_started', session_id: 's1', stream_id: 'st',
        user_parent_id: ui.user_parent_id, assistant_node_id: ui.assistant_node_id,
      };
      live = started;
      return new Response(new ReadableStream({ start(controller) {
        push = line => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(line)}\n\n`));
        push(started);
        options!.signal!.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
      } }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    throw new Error(`unexpected ${path}`);
  }));
  return {
    say: (content: string) => push({ choices: [{ delta: { content } }] }),
    event: (line: Record<string, unknown>) => push(line),
    /** 不經過這一頁的寫入：後端自己存，或別的裝置。 */
    elsewhere: (messages: Stored['messages']) => { stored = { ...stored, messages }; revision += 1; },
    /** 別的裝置開了下一輪，正在回覆。 */
    startElsewhere: (user: string) => {
      live = { type: 'touka_stream_started', session_id: 's1', stream_id: 'st2', user_parent_id: user, assistant_node_id: 'other' };
    },
    messages: () => structuredClone(stored.messages),
    saves: () => revision,
    /** 停止先不回答，等 answerStop。 */
    holdStop: () => { held = new Promise<void>(resolve => { answerStop = resolve; }); },
    answerStop: () => answerStop(),
    nodes: () => Object.values(stored.messages.messages).map(n => [n.role, n.content, n.generationStopped === true]),
  };
}

describe('按停止之後的保存', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setAccessToken(`x.${btoa(JSON.stringify({ sub: 'me', type: 'access', exp: 9999999999 }))}.y`);
  });
  afterEach(() => { act(() => clearAccessToken()); vi.unstubAllGlobals(); });

  async function send(incognito = false) {
    const { result } = renderHook(() => ({ list: useSessionList(), registry: useStreamRegistry() }), { wrapper });
    if (incognito) {
      await act(async () => { await result.current.list.syncSession({ ...META, incognito, messages: { messages: {}, currentId: null } }); });
    }
    await waitFor(() => expect(result.current.list.getSession('s1')).toBeDefined());
    const start = () => result.current.registry.startStream({
      sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'hi', resolvedInput: 'hi', attachment: null,
      parentId: null, model: 'm', protocol: 'openai', proxyUrl: 'http://synthetic.invalid', authLevel: 'Manual', activeSkills: [], incognito,
    });
    await act(async () => { expect(await start()).toBe(true); });
    return { result, start };
  }
  const warnings = () => vi.mocked(toast.error).mock.calls.map(([text]) => text);

  it.each([['第一個字之前', ''], ['寫到一半', '寫到一半的字']])('%s停好了：存一次、標成停止，不跳提示', async (_when, words) => {
    const server = fakeServer(async () => json({ status: 'success' }));
    const { result } = await send();
    if (words) {
      await act(async () => { server.say(words); });
      await waitFor(() => expect(result.current.registry.getStream('s1')?.aiText).toBe(words));
    }
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'saved', revision: 'r3' }));
    expect(server.nodes()).toEqual([['user', 'hi', false], ['assistant', words, true]]);
    expect(result.current.registry.getStream('s1')).toBeUndefined();
    expect(warnings()).toEqual([]);
  });

  it('還沒答應之前：停下來的那一則照樣顯示、下一則先不收、什麼都還沒存；答應了才存', async () => {
    let answer: (response: Response) => void = () => {};
    const server = fakeServer(() => new Promise<Response>(resolve => { answer = resolve; }));
    const { result, start } = await send();
    await act(async () => { result.current.registry.stopStream('s1'); });
    expect(result.current.registry.getStream('s1')).toMatchObject({ status: 'error', settling: true });
    await act(async () => { expect(await start()).toBe(false); });
    expect(vi.mocked(toast.warning)).toHaveBeenCalledWith(i18n.t('hooks.use_chat_stream.still_stopping'));
    expect(server.nodes()).toEqual([['user', 'hi', false]]);
    await act(async () => { answer(json({ status: 'success' })); });
    await waitFor(() => expect(server.nodes()).toHaveLength(2));
    await waitFor(() => expect(result.current.registry.getStream('s1')).toBeUndefined());
    expect(warnings()).toEqual([]);
  });

  it('工具跑到一半、還在等核准時停止：存下來的寫結果不明、沒有執行，不留著執行中', async () => {
    const server = fakeServer(async () => json({ status: 'success' }));
    const { result } = await send();
    await act(async () => {
      server.event({ type: 'tool_start', id: 'done', tool: 'read', args: {} });
      server.event({ type: 'tool_result', id: 'done', tool: 'read', result: 'ok' });
      server.event({ type: 'tool_start', id: 'busy', tool: 'execute_bash', args: {} });
      server.event({ type: 'tool_approval_request', call_id: 'card', exec_id: 'e1', tool: 'write_file', args: {}, timeout: 300 });
      server.event({ type: 'mcp_interaction_request', id: 'form', tool: 'ask', message: 'm', schema: {} });
    });
    const steps = () => result.current.registry.getStream('s1')?.tree.messages;
    await waitFor(() => expect(Object.values(steps() ?? {}).at(-1)?.steps).toHaveLength(4));
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(server.nodes()).toHaveLength(2));
    const saved = Object.values(server.messages().messages).find(node => node.role === 'assistant')?.steps;
    expect(saved?.map(({ id, status, resultUnknown, notRun }) => [id, status, resultUnknown === true, notRun === true])).toEqual([
      ['done', 'success', false, false], ['busy', 'running', true, false],
      ['card', 'awaiting_approval', false, true], ['form', 'awaiting_approval', false, true],
    ]);
  });

  it.each([
    ['畫面上是半截：照舊提示', '前半和後半', 'failed'], ['畫面上也是全文：安靜換上存檔', '前半', 'saved'],
  ])('後端其實已經寫完、存好了：不蓋掉。%s', async (_kind, full, status) => {
    const server = fakeServer(async () => json({ status: 'success' }));
    const { result } = await send();
    await act(async () => { server.say('前半'); });
    await waitFor(() => expect(result.current.registry.getStream('s1')?.aiText).toBe('前半'));
    const { tree, assistantMsgId } = result.current.registry.getStream('s1')!;
    server.elsewhere({ ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...tree.messages[assistantMsgId], content: full } } });
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status }));
    expect(server.nodes()).toEqual([['user', 'hi', false], ['assistant', full, false]]);
    expect(warnings()).toEqual(status === 'failed' ? expect.arrayContaining(['SESSION_SAVE_FAILED']) : []);
  });

  it.each([['當下存好', true], ['沒送到，之後換上存檔', false]])('存好之後不再登記這一輪，別處開的下一輪跟得上：%s', async (_when, arrived) => {
    const server = fakeServer(async () => { if (!arrived) throw new TypeError('offline'); return json({ status: 'success' }); });
    const { result } = await send();
    const { tree } = result.current.registry.getStream('s1')!;
    await act(async () => { result.current.registry.stopStream('s1'); });
    if (!arrived) {
      await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'unknown' }));
      server.elsewhere(tree);
      await act(async () => { await result.current.list.recheckSession('s1'); });
      await act(async () => { await result.current.list.adoptStoredSession('s1'); });
    }
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'saved', revision: 'r3' }));
    const before = server.messages();
    const last = before.currentId as string;
    server.elsewhere({ currentId: 'next', messages: {
      ...before.messages, [last]: { ...before.messages[last], childrenIds: ['next'] } as StoredNode,
      next: { role: 'user', content: '別處的下一則', id: 'next', parentId: last, childrenIds: [] } as StoredNode,
    } });
    server.startElsewhere('next');
    await waitFor(async () => expect(await result.current.registry.checkSessionStream('s1', { recheck: true })).toBe(true));
    await waitFor(() => expect(result.current.registry.getStream('s1')?.assistantMsgId).toBe('other'));
  });

  it('沒送到：靈魂可能還在做、之後自己會存，所以不搶著存，照舊提示；還在等的核准卡不收走', async () => {
    const server = fakeServer(async () => { throw new TypeError('offline'); });
    const { result } = await send();
    const card = () => Object.values(result.current.registry.getStream('s1')?.tree.messages ?? {}).at(-1)?.steps?.[0];
    await act(async () => {
      server.event({ type: 'tool_approval_request', call_id: 'card', exec_id: 'e1', tool: 'write_file', args: {}, timeout: 300 });
    });
    await waitFor(() => expect(card()).toMatchObject({ status: 'awaiting_approval' }));
    await act(async () => { result.current.registry.stopStream('s1'); });
    expect(card()?.notRun).toBeUndefined();
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'unknown' }));
    expect(server.nodes()).toEqual([['user', 'hi', false]]);
    expect(warnings()).toContain(i18n.t('hooks.use_chat_stream.stop_not_sent'));
    expect(card()).toMatchObject({ status: 'awaiting_approval' });
    expect(card()?.notRun).toBeUndefined();
  });

  /** 有一張等核准的卡、第一次停止沒送到；之後的停止送得到。 */
  async function missedOnce(incognito = false) {
    let tries = 0;
    const server = fakeServer(async () => { if (++tries === 1) throw new TypeError('offline'); return json({ status: 'success' }); }, !incognito);
    const { result } = await send(incognito);
    await act(async () => {
      server.event({ type: 'tool_approval_request', call_id: 'card', exec_id: 'e1', tool: 'write_file', args: {}, timeout: 300 });
    });
    const reply = () => Object.values(result.current.registry.getStream('s1')?.tree.messages ?? {}).at(-1);
    await waitFor(() => expect(reply()?.steps).toHaveLength(1));
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(warnings()).toContain(i18n.t('hooks.use_chat_stream.stop_not_sent')));
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: incognito ? 'skipped' : 'unknown' }));
    const save = async () => {
      await act(async () => { await result.current.list.recheckSession('s1'); });
      await act(async () => { await result.current.list.retrySaveSession('s1'); });
      await waitFor(() => expect(server.nodes()).toHaveLength(2));
    };
    return { server, result, reply, save };
  }

  const pressAgain = () => {
    const [, options] = vi.mocked(toast.error).mock.calls.find(([text]) => text === i18n.t('hooks.use_chat_stream.stop_not_sent'))!;
    (options!.action as unknown as { onClick: () => void }).onClick();
  };
  const stoppedNow = () => waitFor(() => expect(toast.success).toHaveBeenCalledWith(i18n.t('hooks.use_chat_stream.stop_sent')));
  async function stopAgain() {
    await act(async () => { pressAgain(); });
    await stoppedNow();
  }
  const UNKNOWN = { id: 'card', status: 'running', resultUnknown: true };

  it('第一次沒送到、「再停一次」停成了：中間可能批准過，畫面和之後存下來的都寫結果不明', async () => {
    const { server, reply, save } = await missedOnce();
    await stopAgain();
    expect(reply()?.steps).toMatchObject([UNKNOWN]);
    expect(server.nodes()).toHaveLength(1);
    await save();
    expect(Object.values(server.messages().messages).at(-1)).toMatchObject({ generationStopped: true, steps: [UNKNOWN] });
  });

  it('無痕沒有登記：「再停一次」停成了，標在對話裡', async () => {
    const { result } = await missedOnce(true);
    const steps = () => Object.values((result.current.list.getSession('s1')!.messages as Stored['messages']).messages).at(-1)?.steps;
    expect(result.current.registry.getStream('s1')).toBeUndefined();
    expect(steps()).toMatchObject([{ id: 'card', status: 'awaiting_approval' }]);
    await stopAgain();
    expect(steps()).toMatchObject([UNKNOWN]);
  });

  it.each([
    ['已經換上存檔', false, false], ['換上存檔的同一刻', false, true], ['已經接回還在跑的那一輪', true, false],
  ])('%s：「再停一次」不動那一則、不多存', async (_kind, resumed, atOnce) => {
    const { server, result, reply, save } = await missedOnce();
    if (resumed) {
      await save();
      await waitFor(async () => expect(await result.current.registry.checkSessionStream('s1', { recheck: true })).toBe(true));
      await waitFor(() => expect(reply()?.content).toBe(''));
    } else {
      const { tree, assistantMsgId } = result.current.registry.getStream('s1')!;
      server.elsewhere({ ...tree, messages: { ...tree.messages, [assistantMsgId]: { ...tree.messages[assistantMsgId], generationStopped: undefined, content: '全文', steps: [] } } });
      await act(async () => { await result.current.list.recheckSession('s1'); });
      if (atOnce) {
        // 換好了、畫面還沒更新：登記要等更新才拿掉，這時還在。act 會先把更新做完，所以關掉
        await act(async () => { server.holdStop(); pressAgain(); });
        vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', false);
        await result.current.list.adoptStoredSession('s1');
      } else await act(async () => { await result.current.list.adoptStoredSession('s1'); });
    }
    const [saves, shown] = [server.saves(), JSON.stringify(result.current.list.getSession('s1')!.messages)];
    if (atOnce) {
      server.answerStop();
      await new Promise(resolve => setTimeout(resolve, 50));
      vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
      await stoppedNow();
    } else await stopAgain();
    expect(reply()?.generationStopped).toBeUndefined();
    expect(JSON.stringify(result.current.list.getSession('s1')!.messages)).toBe(shown);
    expect(server.saves()).toBe(saves);
  });

  it('沒送到、半截先存了，之後接回還在跑的那一輪：不再帶著停止的標示', async () => {
    const { server, result, reply, save } = await missedOnce();
    await save();
    expect(Object.values(server.messages().messages).at(-1)).toMatchObject({ generationStopped: true });
    await waitFor(async () => expect(await result.current.registry.checkSessionStream('s1', { recheck: true })).toBe(true));
    await waitFor(() => expect(reply()).toMatchObject({ role: 'assistant', content: '' }));
    expect(reply()?.generationStopped).toBeUndefined();
  });

  it('停好了但存不進去（別處剛改過）：照舊提示，畫面上的步驟照樣標好', async () => {
    const server = fakeServer(async () => json({ status: 'success' }));
    const { result } = await send();
    await act(async () => {
      server.event({ type: 'tool_approval_request', call_id: 'card', exec_id: 'e1', tool: 'write_file', args: {}, timeout: 300 });
    });
    const steps = () => Object.values(result.current.registry.getStream('s1')?.tree.messages ?? {}).at(-1)?.steps;
    await waitFor(() => expect(steps()).toHaveLength(1));
    server.elsewhere(server.messages());
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'failed' }));
    expect(steps()).toMatchObject([{ id: 'card', notRun: true }]);
  });
});

/**
 * 按「停止」之後（ADR-0231 決定 6）：後端答應停好了，就由畫面把停下來的那一則存一次，不跳保存提示；
 * 還沒答應之前照樣顯示、不收下一則；沒送到的照舊提示。用真的兩個 Provider，假的只有伺服器。
 */
import React from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { clearAccessToken, setAccessToken } from '@/lib/connections';
import i18n from '@/lib/i18n';
import { DebugProvider } from '@/lib/providers/DebugProvider';
import { SessionListProvider, useSessionList } from '@/lib/providers/SessionListProvider';
import { StreamRegistryProvider, useStreamRegistry } from '@/lib/providers/StreamRegistryProvider';

vi.mock('@/hooks/useLocalStorage', () => ({
  getLocalStorageItem: (key: string, fallback: unknown) => key === 'touka_connections'
    ? [{ id: 'proxy', provider: 'proxy', enabled: true, url: 'http://synthetic.invalid', protocol: 'openai' }] : fallback,
  setLocalStorageItem: vi.fn(),
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(), errorMsg: (code: string) => code, getErrorCode: () => undefined, getResponseErrorCode: async () => undefined,
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn(), success: vi.fn() } }));

interface StoredNode { role: string; content: string; generationStopped?: boolean }
interface Stored { messages: { messages: Record<string, StoredNode>; currentId: string | null } }

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <SessionListProvider><DebugProvider><StreamRegistryProvider>{children}</StreamRegistryProvider></DebugProvider></SessionListProvider>
);

/** 照版本存檔、會回覆一半、永遠不自己存停下來那一則的伺服器；停止怎麼回由測試決定。 */
function fakeServer(stop: () => Promise<Response>) {
  let revision = 1;
  let stored: Stored = { messages: { messages: {}, currentId: null } };
  let started: Record<string, unknown> | null = null;
  let push: (line: unknown) => void = () => {};
  const save = (sent: Stored & { revision: string }) => {
    if (sent.revision !== `r${revision}`) return { status: 'failed', error_code: 1302 };
    stored = sent;
    revision += 1;
    return { status: 'saved', representation: 'full', revision: `r${revision}` };
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === '/v1/ui/sessions') {
      return json([{ id: 's1', title: 't', updatedAt: 1, agent_id: 'm', ...stored, revision: `r${revision}` }]);
    }
    if (path === '/v1/ui/streams/active') return json({ streams: [] });
    if (path.endsWith('/stop')) return stop();
    if (path.endsWith('/stream/state')) {
      return json({ state: started && {
        session_id: 's1', stream_id: 'st', status: 'active', last_seq: 0, started_at: 1, started, terminal: null,
      } });
    }
    if (path === '/v1/ui/sessions/s1' && options?.method === 'POST') {
      return json({ status: 'success', session_id: 's1', persistence: save(JSON.parse(String(options.body))) });
    }
    if (path === '/v1/chat/completions') {
      const { ui_persistence: ui } = JSON.parse(String(options!.body));
      started = {
        type: 'touka_stream_started', session_id: 's1', stream_id: 'st',
        user_parent_id: ui.user_parent_id, assistant_node_id: ui.assistant_node_id,
      };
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
    nodes: () => Object.values(stored.messages.messages).map(n => [n.role, n.content, n.generationStopped === true]),
  };
}

describe('按停止之後的保存', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setAccessToken(`x.${btoa(JSON.stringify({ sub: 'me', type: 'access', exp: 9999999999 }))}.y`);
  });
  afterEach(() => { act(() => clearAccessToken()); vi.unstubAllGlobals(); });

  async function send() {
    const { result } = renderHook(() => ({ list: useSessionList(), registry: useStreamRegistry() }), { wrapper });
    await waitFor(() => expect(result.current.list.getSession('s1')).toBeDefined());
    const start = () => result.current.registry.startStream({
      sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'hi', resolvedInput: 'hi', attachment: null,
      parentId: null, model: 'm', protocol: 'openai', proxyUrl: 'http://synthetic.invalid', authLevel: 'Manual', activeSkills: [],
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
    expect(server.nodes()).toEqual([['user', 'hi', false]]);
    await act(async () => { answer(json({ status: 'success' })); });
    await waitFor(() => expect(server.nodes()).toHaveLength(2));
    await waitFor(() => expect(result.current.registry.getStream('s1')).toBeUndefined());
    expect(warnings()).toEqual([]);
  });

  it('沒送到：靈魂可能還在做、之後自己會存，所以不搶著存，照舊提示', async () => {
    const server = fakeServer(async () => { throw new TypeError('offline'); });
    const { result } = await send();
    await act(async () => { result.current.registry.stopStream('s1'); });
    await waitFor(() => expect(result.current.list.getPersistence('s1')).toMatchObject({ status: 'unknown' }));
    expect(server.nodes()).toEqual([['user', 'hi', false]]);
    expect(warnings()).toContain(i18n.t('hooks.use_chat_stream.stop_not_sent'));
  });
});

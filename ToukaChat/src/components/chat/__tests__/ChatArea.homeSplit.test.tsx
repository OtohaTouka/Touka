/**
 * 家對話按「切分」之後往上滑（ADR-0264、ADR-0302 修訂）：往上拿過的那幾頁、剛搬走的、留下的接成一條，
 * 一則不少、不重複。畫面、清單、存檔與切分的程式都是真的；假的伺服器真的記著存檔與搬走的那幾則。
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';
import type { Session } from '@/lib/types';

interface ListProps {
  data: MessageNode[];
  firstItemIndex: number;
  itemContent: (index: number, msg: MessageNode) => React.ReactNode;
  rangeChanged: (range: { startIndex: number; endIndex: number }) => void;
}
const virtuoso = vi.hoisted(() => ({ props: null as unknown, scrolled: vi.fn() }));
vi.mock('react-virtuoso', async () => {
  const react = await import('react');
  const Virtuoso = react.forwardRef((props: ListProps, ref) => {
    react.useImperativeHandle(ref, () => ({ scrollToIndex: virtuoso.scrolled }));
    virtuoso.props = props;
    return <>{props.data.map((msg, i) => <div key={msg.id} data-testid={`item-${msg.id}`}>{props.itemContent(props.firstItemIndex + i, msg)}</div>)}</>;
  });
  Virtuoso.displayName = 'Virtuoso';
  return { Virtuoso };
});

const h = vi.hoisted(() => ({ fetchTouka: vi.fn(), scope: { proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 } }));
vi.mock('@/lib/connections', () => ({
  fetchChatStream: vi.fn(), fetchTouka: h.fetchTouka, resumeChatStream: vi.fn(), getActiveProxyUrl: () => 'http://x',
  getActiveConnection: () => ({ protocol: 'openai' }), captureRequestScope: () => h.scope,
  isRequestScopeCurrent: (scope: unknown) => scope === h.scope, subscribeCredentialScope: () => () => {},
}));
vi.mock('@/lib/providers/ModelProvider', () => {
  const availableModels = [{ id: 'ToukaSoulAlice', name: 'Alice', status: 'online' }];
  const setSelectedModel = vi.fn();
  return { useModels: () => ({ availableModels, selectedModel: 'ToukaSoulAlice', setSelectedModel, modelsStatus: 'ready' }) };
});
vi.mock('@/lib/providers/DebugProvider', () => {
  const debug = { setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn(), registerSimHandlers: vi.fn() };
  return { useDebug: () => debug };
});
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: [] }), useRefreshProjects: () => vi.fn() }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ subagentsOf: () => [], clearStale: vi.fn() }) }));
vi.mock('@/lib/ThemeContext', () => ({ useTheme: () => ({ density: 'comfortable', bubbleStyle: 'rounded' }) }));
vi.mock('@/hooks/useMediaQuery', () => ({ useMediaQuery: () => false }));
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('@/hooks/useFeedback', () => ({ useFeedback: () => ({ feedbackState: {}, submit: vi.fn() }) }));
vi.mock('@/hooks/useTaskList', () => ({ useTaskListSync: () => {} }));
vi.mock('@/lib/bridge', () => ({ bridgeApplyArtifact: vi.fn() }));
vi.mock('../ContextMeter', () => ({ ContextMeter: () => null }));
vi.mock('../AuthSwitcher', () => ({ AuthSwitcher: () => null }));
vi.mock('../SkillSelector', () => ({ SkillSelector: () => null }));
vi.mock('../EffortSelector', () => ({ EffortSelector: () => null }));
vi.mock('../SessionUpdatedNotice', () => ({ SessionUpdatedNotice: () => null }));
vi.mock('../IncognitoHookNotice', () => ({ IncognitoHookNotice: () => null }));
vi.mock('../ModelLifecycleNotice', () => ({ ModelLifecycleNotice: () => null }));
vi.mock('../FeedbackReasonDialog', () => ({ FeedbackReasonDialog: () => null }));
vi.mock('../ChatFooter', async (importOriginal) => ({ ...await importOriginal<typeof import('../ChatFooter')>(), ChatFooter: () => null }));
vi.mock('@/components/ui/MentionInput', () => ({ MentionInput: () => <textarea aria-label="input" /> }));
vi.mock('@/components/ui/select', () => {
  const Plain = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  return { Select: Plain, SelectContent: Plain, SelectItem: Plain, SelectTrigger: Plain, SelectValue: () => null };
});
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn(), loading: vi.fn(), dismiss: vi.fn() } }));

import { toast } from 'sonner';
import { patched } from '@/test/patched';
import { ChatProvider, useChat } from '@/lib/providers/ChatProvider';
import { SessionListProvider, useSessionList } from '@/lib/providers/SessionListProvider';
import { StreamRegistryProvider } from '@/lib/providers/StreamRegistryProvider';
import { ChatArea } from '../ChatArea';

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const names = (first: number, last: number) => Array.from({ length: last - first + 1 }, (_, i) => first + i).flatMap(n => [`u${n}`, `a${n}`]);
const PAGE = 6;

/** 存檔、搬走的（由舊到新）、每一次存進來的；和後端一樣照版本擋、照大小擋。 */
const server = {
  stored: {} as Session, moved: [] as MessageNode[], revision: 1, saves: [] as string[], limit: Infinity,
  tree: () => server.stored.messages as TreeHistory,
  split(first: string) {
    const { messages, currentId } = server.tree();
    const line = Object.values(messages);
    const at = line.findIndex(({ id }) => id === first);
    server.moved.push(...line.slice(0, at));
    const kept = line.slice(at).map((node, i) => (i ? node : { ...node, parentId: null }));
    server.stored = { ...server.stored, messages: { messages: Object.fromEntries(kept.map(node => [node.id, node])), currentId } };
    server.revision += 1;
    return reply({ status: 'split', moved_rounds: at / 2, kept_rounds: kept.length / 2, to_soul: true });
  },
  page(before: string) {
    const at = server.moved.findIndex(({ id }) => id === before);
    const above = server.moved.slice(0, at < 0 ? undefined : at);
    return reply({ messages: above.slice(-PAGE).map(node => ({ node, whole: true })), more: above.length > PAGE });
  },
};
let onSplit = () => server.split('u13');

const hook = { current: null as unknown as ReturnType<typeof useSessionList> };
function Page() {
  const { setActiveSessionId } = useChat();
  const list = useSessionList();
  React.useEffect(() => { hook.current = list; });
  React.useEffect(() => { void list.refreshSessions().then(() => setActiveSessionId('s1')); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return <ChatArea isIDE={false} fileInputRef={React.createRef()} handleScreenshot={vi.fn()} editingMessageId={null}
    setEditingMessageId={vi.fn()} editValue="" setEditValue={vi.fn()} />;
}

const list = () => virtuoso.props as ListProps;
const shown = () => list().data.map(({ id }) => id);
/** 還在對話裡的（要送給模型、會存檔的）。 */
const inChat = () => Object.keys((hook.current.getSession('s1')!.messages as unknown as TreeHistory).messages);
const asked = () => h.fetchTouka.mock.calls.map(([, path]) => /earlier-messages\?before=(.+)$/.exec(String(path))?.[1]).filter(Boolean);
const lookBack = () => act(async () => { list().rangeChanged({ startIndex: list().firstItemIndex, endIndex: list().firstItemIndex + 3 }); });
/** 畫面變了之後晚 200 毫秒才捲到最底：等過那段時間。 */
const settle = () => act(async () => { await new Promise(done => setTimeout(done, 250)); });
/** 在這條細線以上的（只能看、整理過了）的最後一則。 */
const lastPast = () => screen.getByRole('separator', { name: /^這條線以上整理過了/ }).closest('[data-testid]')?.getAttribute('data-testid');

/** 一段家對話：以前已經搬走 1～8 輪，現在開著 9～16 輪。 */
async function open(over: Partial<Session> = {}) {
  const line = names(1, 16);
  const nodes = line.map((id, i): MessageNode => ({
    id, role: id.startsWith('u') ? 'user' : 'assistant', content: `words of ${id}`, timestamp: i,
    parentId: line[i - 1] ?? null, childrenIds: line[i + 1] ? [line[i + 1]] : [],
  }));
  const kept = nodes.slice(16).map((node, i) => (i ? node : { ...node, parentId: null }));
  Object.assign(server, { moved: nodes.slice(0, 16), revision: 1, saves: [], limit: Infinity, stored: {
    id: 's1', title: 's1', agent_id: 'ToukaSoulAlice', is_home: true, home_for_agent: 'ToukaSoulAlice', updatedAt: 1, last_activity_at: 1, project_id: null,
    auth_level: 'Manual', active_mcp_servers: [], active_skills: [], context_summary: null,
    messages: { messages: Object.fromEntries(kept.map(node => [node.id, node])), currentId: 'a16' }, ...over,
  } });
  await act(async () => {
    render(<SessionListProvider><StreamRegistryProvider><ChatProvider><Page /></ChatProvider></StreamRegistryProvider></SessionListProvider>);
  });
  expect(shown()).toEqual(names(9, 16));
}

beforeEach(() => {
  vi.clearAllMocks();
  onSplit = () => server.split('u13');
  h.fetchTouka.mockImplementation(async (_origin: string, path: string, options?: { method?: string; body?: string }) => {
    const before = /earlier-messages\?before=(.+)$/.exec(path)?.[1];
    if (before) return server.page(before);
    if (path.endsWith('/split')) return onSplit();
    const now = { ...structuredClone(server.stored), revision: `r${server.revision}` };
    if (path.endsWith('?snapshot=true')) return reply({ exists: true, revision: now.revision, session: structuredClone(server.stored) });
    if (options?.method === 'POST' && path.endsWith('/sessions/s1')) {
      const sent = JSON.parse(options.body!);
      if (server.limit < Infinity && sent.message_patch) return reply({ detail: 'unknown field' }, 422); // 只收整棵的舊版伺服器
      if (options.body!.length > server.limit) return reply({ detail: 'too large' }, 413);
      const { revision, ...body } = patched(server.stored.messages, sent);
      if (revision !== now.revision) return reply({ status: 'success', session_id: 's1', persistence: { status: 'failed', error_code: 1301 } });
      server.saves.push(options.body!);
      server.stored = { ...server.stored, ...body };
      server.revision += 1;
      return reply({ status: 'success', session_id: 's1', persistence: { status: 'saved', representation: 'full', revision: `r${server.revision}` } });
    }
    return reply(path.endsWith('/ui/sessions') ? [now] : { streams: [] });
  });
});

describe('家對話按切分之後', () => {
  it.each([['還沒往上滑過', 0], ['往上拿過一頁', 1], ['往上拿過兩頁', 2]])('%s：正在看的不動，往上一則不少、不重複', async (_name, pages) => {
    await open();
    for (let i = 0; i < pages; i += 1) await lookBack();
    const [before, top] = [shown(), list().firstItemIndex];
    expect(before).toEqual(names(9 - 3 * pages, 16));
    const reads = asked().length;
    await settle(); // 剛打開的那一次捲完再開始看，慢的電腦上才不會算到切分頭上
    virtuoso.scrolled.mockClear();

    await act(async () => { await hook.current.splitSession('s1'); });
    expect(inChat()).toEqual(names(13, 16));
    expect(shown()).toEqual(before); // 搬走的從對話移到細線上面，畫面上還是同一份
    expect(list().firstItemIndex).toBe(top);
    await settle();
    expect(virtuoso.scrolled).not.toHaveBeenCalled();
    expect(asked()).toHaveLength(reads);
    expect(lastPast()).toBe('item-a12');
    expect(screen.getByTestId('item-a12').querySelector('button[title="編輯"]')).toBeNull();
    expect(screen.getByTestId('item-a13').querySelector('button[title="編輯"]')).not.toBeNull();
    expect(vi.mocked(toast.success).mock.calls.map(([text]) => text)).toEqual([expect.stringContaining('往上滑還看得到')]);

    for (let i = 0; i < 4; i += 1) await lookBack();
    expect(shown()).toEqual(names(1, 16));
    expect(asked()).toHaveLength(3); // 三頁剛好問完，沒有為了切分重問
  });

  it('切好才打開、或重新整理：從頭往上拿，也是同一條', async () => {
    await open();
    server.split('u13');
    await act(async () => { await hook.current.pullStoredSession('s1'); });
    expect(inChat()).toEqual(names(13, 16));
    for (let i = 0; i < 5; i += 1) await lookBack();
    expect(shown()).toEqual(names(1, 16));
  });

  it('那一頁問了還沒回來就切好：回來之後照樣接對', async () => {
    await open();
    let answer!: () => void;
    const inner = h.fetchTouka.getMockImplementation()!;
    h.fetchTouka.mockImplementationOnce(() => new Promise(done => { answer = () => done(server.page('u9')); }));
    await lookBack();
    h.fetchTouka.mockImplementation(inner);
    await act(async () => { await hook.current.splitSession('s1'); });
    expect(inChat()).toEqual(names(13, 16));
    expect(shown()).toEqual(names(9, 16));
    await act(async () => { answer(); });
    expect(shown()).toEqual(names(6, 16));
    for (let i = 0; i < 4; i += 1) await lookBack();
    expect(shown()).toEqual(names(1, 16));
  });

  /** 把這則回覆改得很長：連同較早的一起存就太大，切過才放得下。 */
  const editTooLong = (id: string) => act(async () => {
    server.limit = JSON.stringify(server.stored).length + 1_000;
    await hook.current.updateSession('s1', current => {
      const tree = structuredClone(current.messages) as unknown as TreeHistory;
      tree.messages[id].content = `my edit ${'x'.repeat(1_500)}`;
      return { ...current, messages: tree as unknown as Session['messages'] };
    });
    expect(server.saves).toEqual([]);
  });

  it('太大停住時切：改的字接著存進去，往上也是同一條', async () => {
    await open();
    await lookBack();
    await editTooLong('a15');
    await act(async () => { await hook.current.splitSession('s1'); });
    expect(server.saves).toHaveLength(1);
    expect(inChat()).toEqual(names(13, 16));
    expect(shown()).toEqual(names(6, 16));
    expect(screen.getByTestId('item-a15')).toHaveTextContent('my edit');
    for (let i = 0; i < 4; i += 1) await lookBack();
    expect(shown()).toEqual(names(1, 16));
  });

  it('改的是搬走的那則、接不上：先留著手上那份；改用存檔內容之後也是同一條', async () => {
    await open();
    await lookBack();
    await editTooLong('a10');
    await act(async () => { await hook.current.splitSession('s1'); });
    expect(vi.mocked(toast.warning)).toHaveBeenCalledOnce();
    expect(shown()).toEqual(names(6, 16));
    expect(screen.getByTestId('item-a10')).toHaveTextContent('my edit');
    await act(async () => { await hook.current.adoptStoredSession('s1'); });
    expect(inChat()).toEqual(names(13, 16));
    for (let i = 0; i < 5; i += 1) await lookBack();
    expect(shown()).toEqual(names(1, 16));
  });
});

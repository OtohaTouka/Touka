/**
 * 看過較早的訊息之後（ADR-0302 修訂）：存下去的、送給模型的都沒有它們。
 * 畫面、useChat、送出前的準備、串流註冊都是真的，只有存檔與連線是假的；存檔的內容照真的 updateSession 算。
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { MessageNode } from '@/lib/tree_history';
import type { SessionChange } from '@/lib/session_persistence';
import type { Session } from '@/lib/types';

interface ListProps {
  data: MessageNode[];
  firstItemIndex: number;
  itemContent: (index: number, msg: MessageNode) => React.ReactNode;
  rangeChanged: (range: { startIndex: number; endIndex: number }) => void;
}
const virtuoso = vi.hoisted(() => ({ props: null as unknown }));
vi.mock('react-virtuoso', async () => {
  const react = await import('react');
  const Virtuoso = react.forwardRef((props: ListProps, ref) => {
    react.useImperativeHandle(ref, () => ({ scrollToIndex: () => {} }));
    virtuoso.props = props;
    return <>{props.data.map((msg, i) => <div key={msg.id} data-testid={`item-${msg.id}`}>{props.itemContent(props.firstItemIndex + i, msg)}</div>)}</>;
  });
  Virtuoso.displayName = 'Virtuoso';
  return { Virtuoso };
});

const h = vi.hoisted(() => ({
  sessions: [] as unknown[], changed: () => {}, save: vi.fn(), wire: vi.fn(), fetchTouka: vi.fn(), scope: { proxyOrigin: 'http://x' },
}));
vi.mock('@/lib/providers/SessionListProvider', async () => {
  const react = await import('react');
  const list = () => h.sessions as Session[];
  const put = (next: Session) => { h.sessions = list().map(session => session.id === next.id ? next : session); h.changed(); };
  const updateSession = async (id: string, change: SessionChange) => {
    put(change(list().find(session => session.id === id)!));
    return h.save(list().find(session => session.id === id));
  };
  return { useSessionList: () => {
    const [, redraw] = react.useReducer((n: number) => n + 1, 0);
    react.useEffect(() => { h.changed = redraw; }, []);
    return {
      sessions: h.sessions, getSession: (id: string) => list().find(session => session.id === id), setSessions: vi.fn(), updateSession,
      syncSession: h.save, refreshSessions: vi.fn(), prepareResume: vi.fn(), applySavedHome: vi.fn(), completeProducer: vi.fn(),
      beginProducer: () => ({ sessionId: 's1', scope: h.scope, generation: 0 }), getPersistence: () => ({ status: 'saved' }), scopeKey: 'k',
    };
  } };
});
vi.mock('@/lib/connections', () => ({
  fetchChatStream: h.wire, fetchTouka: h.fetchTouka, resumeChatStream: vi.fn(), getActiveProxyUrl: () => 'http://x',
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
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: [] }) }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ subagentsOf: () => [] }) }));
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
vi.mock('../SessionPersistenceNotice', () => ({ SessionPersistenceNotice: () => null }));
vi.mock('../SessionUpdatedNotice', () => ({ SessionUpdatedNotice: () => null }));
vi.mock('../IncognitoHookNotice', () => ({ IncognitoHookNotice: () => null }));
vi.mock('../ModelLifecycleNotice', () => ({ ModelLifecycleNotice: () => null }));
vi.mock('../FeedbackReasonDialog', () => ({ FeedbackReasonDialog: () => null }));
vi.mock('../ChatFooter', async (importOriginal) => ({ ...await importOriginal<typeof import('../ChatFooter')>(), ChatFooter: () => null }));
vi.mock('@/components/ui/MentionInput', () => ({
  MentionInput: ({ value, onChange, onKeyDown }: React.TextareaHTMLAttributes<HTMLTextAreaElement>) =>
    <textarea aria-label="input" value={value} onChange={onChange} onKeyDown={onKeyDown} />,
}));
vi.mock('@/components/ui/select', () => {
  const Plain = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  return { Select: Plain, SelectContent: Plain, SelectItem: Plain, SelectTrigger: Plain, SelectValue: () => null };
});
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn(), dismiss: vi.fn() } }));

import { ChatProvider, useChat } from '@/lib/providers/ChatProvider';
import { StreamRegistryProvider } from '@/lib/providers/StreamRegistryProvider';
import { ChatArea } from '../ChatArea';

const OLD = ['u1', 'a1'];
const LIVE = ['u5', 'a5'];
const node = (id: string, i: number, ids: string[]) => ({
  id, role: id.startsWith('u') ? 'user' : 'assistant', content: `words of ${id}`,
  parentId: ids[i - 1] ?? null, childrenIds: ids[i + 1] ? [ids[i + 1]] : [], revision: `r-${id}`,
});

function Page() {
  const { setActiveSessionId } = useChat();
  const [editing, setEditing] = React.useState<string | null>(null);
  const [text, setText] = React.useState('');
  React.useEffect(() => { setActiveSessionId('s1'); }, [setActiveSessionId]);
  return <ChatArea isIDE={false} fileInputRef={React.createRef()} handleScreenshot={vi.fn()} editingMessageId={editing}
    setEditingMessageId={setEditing} editValue={text} setEditValue={setText} />;
}

const shown = () => (virtuoso.props as ListProps).data.map(({ id }) => id);

/** 開著家對話、已經往上看過較早的兩則。 */
async function openAndLookBack() {
  await act(async () => { render(<StreamRegistryProvider><ChatProvider><Page /></ChatProvider></StreamRegistryProvider>); });
  const { rangeChanged, firstItemIndex } = virtuoso.props as ListProps;
  await act(async () => { rangeChanged({ startIndex: firstItemIndex, endIndex: firstItemIndex + 1 }); });
  expect(shown()).toEqual([...OLD, ...LIVE]);
  expect(screen.getByTestId('item-a1')).toHaveTextContent('words of a1');
}

beforeEach(() => {
  vi.clearAllMocks();
  h.sessions = [{ id: 's1', title: 's1', agent_id: 'ToukaSoulAlice', is_home: true, updatedAt: 1, revision: 'r',
    messages: { messages: Object.fromEntries(LIVE.map((id, i) => [id, node(id, i, LIVE)])), currentId: 'a5' } }];
  h.save.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'r2' });
  h.wire.mockResolvedValue(undefined);
  h.fetchTouka.mockImplementation(async (_origin: string, path: string) => new Response(JSON.stringify(
    path.includes('earlier-messages') ? { messages: OLD.map((id, i) => ({ node: node(id, i, OLD), whole: true })), more: false } : { streams: [] },
  )));
});

/** 存下去的每一份、送出去的每一次，都只有對話裡的。 */
function expectNoOldWords() {
  expect(h.save).toHaveBeenCalled();
  expect(h.wire).toHaveBeenCalledTimes(1);
  const out = JSON.stringify([...h.save.mock.calls, ...h.wire.mock.calls]);
  for (const id of OLD) {
    expect(out).not.toContain(`words of ${id}`);
    expect(out).not.toContain(`"${id}"`);
  }
}

describe('看過較早的訊息之後', () => {
  it('再送一則：存的與送的只有對話裡的，畫面上較早的還在', async () => {
    await openAndLookBack();
    fireEvent.change(screen.getByLabelText('input'), { target: { value: 'a new question' } });
    await act(async () => { fireEvent.keyDown(screen.getByLabelText('input'), { key: 'Enter' }); });
    expectNoOldWords();
    const saved = h.save.mock.calls[0][0] as Session & { messages: { messages: Record<string, MessageNode> } };
    const added = Object.keys(saved.messages.messages).filter(id => !LIVE.includes(id));
    expect(added).toHaveLength(1);
    expect(saved.messages.messages.u5.parentId).toBeNull(); // 對話的第一則照舊沒有上一則
    expect((h.wire.mock.calls[0][0] as { content: string }[]).map(({ content }) => content))
      .toEqual(['words of u5', 'words of a5', 'a new question']);
    expect(shown().slice(0, 5)).toEqual([...OLD, ...LIVE, added[0]]);
  });

  it('編輯留下來的第一則再送：接在最前面，不接到較早的底下', async () => {
    await openAndLookBack();
    fireEvent.click(screen.getByTestId('item-u5').querySelector('button[title="編輯"]')!);
    fireEvent.change(screen.getByDisplayValue('words of u5'), { target: { value: 'edited first' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /儲存/ })); });
    expectNoOldWords();
    expect((h.wire.mock.calls[0][0] as { content: string }[]).map(({ content }) => content)).toEqual(['edited first']);
    expect(shown().slice(0, 2)).toEqual(OLD);
  });
});

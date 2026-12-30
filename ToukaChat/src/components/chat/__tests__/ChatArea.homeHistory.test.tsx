/**
 * 家對話剪掉的部分在聊天畫面上（ADR-0302 修訂）：誰會往上問、橫幅放哪裡、剪掉的那幾則畫出來和
 * 剪之前一樣（差別只有按鈕）、沒有能按的東西、用量與輸入框照舊只看對話本身、什麼時候捲。
 * 每一則用真的 MessageItem 畫；Virtuoso 用替身，把清單頂端、每一則、清單底端都畫出來。
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { getLinearMessages, type MessageNode, type TreeHistory } from '@/lib/tree_history';

interface ListProps {
  data: MessageNode[];
  firstItemIndex: number;
  itemContent: (index: number, msg: MessageNode) => React.ReactNode;
  skipAnimationFrameInResizeObserver?: boolean;
  rangeChanged: (range: { startIndex: number; endIndex: number }) => void;
  atBottomStateChange: (atBottom: boolean) => void;
  components: { Header: React.ComponentType };
}
const virtuoso = vi.hoisted(() => ({ props: null as unknown, scrollToIndex: vi.fn() }));
vi.mock('react-virtuoso', async () => {
  const react = await import('react');
  const Virtuoso = react.forwardRef((props: ListProps, ref) => {
    react.useImperativeHandle(ref, () => ({ scrollToIndex: virtuoso.scrollToIndex }));
    virtuoso.props = props;
    const { Header } = props.components;
    return (
      <div data-virtuoso-scroller tabIndex={0}>
        <div data-testid="list-top"><Header /></div>
        {props.data.map((msg, i) => (
          <div key={msg.id} data-testid={`item-${msg.id}`}>{props.itemContent(props.firstItemIndex + i, msg)}</div>
        ))}
      </div>
    );
  });
  Virtuoso.displayName = 'Virtuoso';
  return { Virtuoso };
});

const state = vi.hoisted(() => ({
  history: null as unknown, session: {} as Record<string, unknown>, offline: false, isSending: false, project: false,
  handlers: { continue: vi.fn(), regenerate: vi.fn(), feedback: vi.fn() },
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({
  history: state.history, inputValue: '', setInputValue: vi.fn(), attachment: null, setAttachment: vi.fn(),
  isSending: state.isSending, handleSend: vi.fn(), handleStopGeneration: vi.fn(), handleDeleteMessage: vi.fn(),
  handleSwitchMessage: vi.fn(), handleRegenerate: state.handlers.regenerate, handleEditMessage: vi.fn(),
  handleContinue: state.handlers.continue, activeSessionId: state.session.id,
}) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: [state.session], setSessions: vi.fn() }) }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({
  availableModels: [{ id: 'm1', name: 'Model One', status: state.offline ? 'offline' : 'online' }], selectedModel: 'm1', setSelectedModel: vi.fn(),
}) }));
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: state.project ? [{ id: 'p1', name: 'Garden' }] : [] }) }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ subagentsOf: () => [] }) }));
vi.mock('@/lib/providers/StreamRegistryProvider', () => ({ useStreamRegistry: () => ({ getStream: () => undefined }) }));
vi.mock('@/lib/ThemeContext', () => ({ useTheme: () => ({ density: 'comfortable', bubbleStyle: 'rounded' }) }));
vi.mock('@/hooks/useMediaQuery', () => ({ useMediaQuery: () => false }));
vi.mock('@/hooks/useFeedback', () => ({ useFeedback: () => ({ feedbackState: {}, submit: state.handlers.feedback }) }));
vi.mock('@/hooks/useTaskList', () => ({ useTaskListSync: () => {} }));
vi.mock('@/lib/bridge', () => ({ bridgeApplyArtifact: vi.fn() }));
const seen = vi.hoisted(() => ({ meter: [] as string[] }));
vi.mock('../ContextMeter', () => ({ ContextMeter: ({ messages }: { messages: MessageNode[] }) => {
  seen.meter = messages.map(({ id }) => id);
  return null;
} }));
vi.mock('../AuthSwitcher', () => ({ AuthSwitcher: () => null }));
vi.mock('../SkillSelector', () => ({ SkillSelector: () => null }));
vi.mock('../EffortSelector', () => ({ EffortSelector: () => null }));
vi.mock('../ChatFooter', async (importOriginal) => ({ ...await importOriginal<typeof import('../ChatFooter')>(), ChatFooter: () => null }));
vi.mock('../ChatWelcome', () => ({ ChatWelcome: () => <p>welcome</p> }));
vi.mock('../OldHomeNotice', () => ({ OldHomeNotice: () => null }));
vi.mock('../SessionPersistenceNotice', () => ({ SessionPersistenceNotice: () => null }));
vi.mock('../SessionUpdatedNotice', () => ({ SessionUpdatedNotice: () => null }));
vi.mock('../IncognitoHookNotice', () => ({ IncognitoHookNotice: () => null }));
vi.mock('../ModelLifecycleNotice', () => ({ ModelLifecycleNotice: () => null }));
vi.mock('../FeedbackReasonDialog', () => ({ FeedbackReasonDialog: () => null }));
vi.mock('@/components/ui/MentionInput', () => ({ MentionInput: () => <textarea aria-label="input" /> }));
vi.mock('@/components/ui/select', () => {
  const Plain = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  return { Select: Plain, SelectContent: Plain, SelectItem: Plain, SelectTrigger: Plain, SelectValue: () => null };
});
vi.mock('next/image', () => ({ default: ({ src, alt }: { src: string; alt: string }) => <span role="img" aria-label={alt} data-src={src} /> }));
const { fetchTouka, scope } = vi.hoisted(() => ({ fetchTouka: vi.fn(), scope: { proxyOrigin: 'http://x' } }));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka, captureRequestScope: () => scope,
  isRequestScopeCurrent: (seenScope: unknown) => seenScope === scope, subscribeCredentialScope: () => () => {},
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code }));

import { ChatArea } from '../ChatArea';

type Extra = Partial<MessageNode>;
/** 一條主幹：`u` 開頭的是人說的，其他是 AI。 */
function chain(entries: [string, Extra?][]): TreeHistory {
  const names = entries.map(([id]) => id);
  const messages = Object.fromEntries(entries.map(([id, extra], i) => [id, {
    id, role: id.startsWith('u') ? 'user' : 'assistant', content: `text ${id}`, parentId: names[i - 1] ?? null,
    childrenIds: names[i + 1] ? [names[i + 1]] : [], ...extra,
  } as MessageNode]));
  return { messages, currentId: names.at(-1) ?? null };
}
/** 剪成只剩 `first` 以後的：後端 `cut_tree` 留下的樣子，第一則沒有上一則。 */
function trimTo(tree: TreeHistory, first: string): TreeHistory {
  const line = getLinearMessages(tree);
  const kept = line.slice(line.findIndex(({ id }) => id === first));
  return { ...tree, messages: Object.fromEntries(kept.map((node, i) => [node.id, i ? node : { ...node, parentId: null }])) };
}

const list = () => virtuoso.props as ListProps;
const item = (id: string) => screen.getByTestId(`item-${id}`);
const shown = () => list().data.map(({ id }) => id);
const asked = () => fetchTouka.mock.calls.map(call => call[1] as string).filter(path => path.includes('earlier-messages'));
/** 畫面最上面看得到的是清單的第幾則；較早的那一頁回來才往下走。 */
const scrollTo = (index: number) => act(async () => {
  list().rangeChanged({ startIndex: list().firstItemIndex + index, endIndex: list().firstItemIndex + index + 3 });
});

function open(session: Record<string, unknown>, history: TreeHistory) {
  state.session = { id: 's1', agent_id: 'ToukaSoulAlice', ...session };
  state.history = history;
  const view = () => (
    <ChatArea isIDE={false} fileInputRef={React.createRef()} handleScreenshot={vi.fn()} editingMessageId={null}
      setEditingMessageId={vi.fn()} editValue="" setEditValue={vi.fn()} />
  );
  const { rerender } = render(view());
  return (next: TreeHistory) => {
    state.history = next;
    rerender(view());
  };
}
const HOME = { is_home: true };
const OLD_HOME = { is_old_home: true };

let pages: { messages: { node: Extra & { id: string }; whole: boolean }[]; more: boolean }[] = [];
beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(state, { offline: false, isSending: false, project: false });
  pages = [];
  fetchTouka.mockImplementation(async (_origin: string, path: string) => (
    path.includes('earlier-messages')
      ? new Response(JSON.stringify(pages.shift() ?? { messages: [], more: false }))
      : new Response('{}')
  ));
});

describe('誰會往上問', () => {
  const history = chain([['u8'], ['a8'], ['u9'], ['a9']]);

  it.each([['家', HOME], ['以前的家', OLD_HOME]])('%s：滑到頂端就問，拿到的接在上面', async (_name, session) => {
    pages = [{ messages: [{ node: { id: 'u7', role: 'user', content: 'older' }, whole: true }], more: false }];
    open(session, history);
    expect(asked()).toEqual([]); // 開著不動就不多問
    await scrollTo(0);
    expect(asked()).toEqual(['/v1/ui/sessions/s1/earlier-messages?before=u8']);
    expect(shown()).toEqual(['u7', 'u8', 'a8', 'u9', 'a9']);
    expect(item('u7')).toHaveTextContent('older');
  });

  it.each([
    ['一般對話', {}], ['無痕', { incognito: true }], ['心跳頻道', { id: 'touka.hb.v1.abc' }],
  ])('%s：滑到頂端也不問，畫面和以前一樣；切掉前面的就看不到', async (_name, session) => {
    const show = open(session, history);
    await scrollTo(0);
    expect(asked()).toEqual([]);
    expect(shown()).toEqual(['u8', 'a8', 'u9', 'a9']);
    expect(screen.queryByRole('separator')).toBeNull();
    expect(item('u8').firstElementChild).not.toHaveClass('relative');
    show(trimTo(history, 'u9'));
    expect(shown()).toEqual(['u9', 'a9']);
    expect(screen.queryByRole('separator')).toBeNull();
  });
});

describe('對話最上面的橫幅', () => {
  const history = chain([['u1'], ['a1']]);
  const inList = () => within(screen.getByTestId('list-top'));

  it('一般對話：在清單裡面，跟著捲', () => {
    Object.assign(state, { offline: true, project: true });
    open({ project_id: 'p1' }, history);
    expect(inList().getByText('Garden')).toBeInTheDocument();
    expect(inList().getByText('Model One')).toBeInTheDocument();
    expect(screen.getAllByText('Garden')).toHaveLength(1);
  });

  it.each([['家', HOME], ['以前的家', OLD_HOME]])('%s：在清單上方；清單頂端什麼都沒有，往上載入時正在看的那則才不會跳開', (_name, session) => {
    Object.assign(state, { offline: true, project: true });
    open({ ...session, project_id: 'p1' }, history);
    expect(screen.getByTestId('list-top')).toBeEmptyDOMElement();
    expect(screen.getAllByText('Garden')).toHaveLength(1);
    const banner = screen.getAllByText('Model One').find(element => element.closest('.text-status-warning'));
    expect(banner).toBeDefined();
    expect(banner!.compareDocumentPosition(screen.getByTestId('list-top')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('只有模型離線也看得到', () => {
    state.offline = true;
    open(HOME, history);
    expect(screen.getAllByText('Model One').some(element => element.closest('.text-status-warning'))).toBe(true);
  });

  it('家還沒有訊息：歡迎畫面照舊，橫幅只有一條', () => {
    state.project = true;
    open({ ...HOME, project_id: 'p1' }, chain([]));
    expect(inList().getByText('welcome')).toBeInTheDocument();
    expect(screen.getAllByText('Garden')).toHaveLength(1);
    expect(inList().queryByText('Garden')).toBeNull();
  });

  it('清單量到高度當下就補正：晚一格的話，往上滑到剛載入的那段會閃（量測在 e2e-real/home-history.spec.ts）', () => {
    open(HOME, history);
    expect(list().skipAnimationFrameInResizeObserver).toBe(true);
  });

  it('清單頂端那個空的是同一個元件：重畫時不重新掛上', () => {
    const show = open(HOME, history);
    const before = list().components.Header;
    show(chain([['u1'], ['a1'], ['u2']]));
    expect(list().components.Header).toBe(before);
  });
});

/** 各種樣子的訊息，都是已經停下來的。 */
const EVERYTHING: [string, Extra?][] = [
  ['u1', { attachment: { type: 'image', url: 'data:image/png;base64,AAAA', name: 'cat.png' } }],
  ['a1', {
    content: 'First I look. Then I answer.', thinking: 'let me think', childrenIds: ['u2'],
    steps: [{ id: 's1', tool: 'read', args: { path: 'a.txt' }, status: 'success', result: 'notes', textAt: 13, finishedAt: 1_767_000_000_000, durationMs: 1500 }],
    notices: [{ kind: 'tool_finished', params: { tool: 'read', call_id: 's1' } }, { kind: 'cost_exhausted', params: {} }, { kind: 'context_compacted', params: {} }],
    interjections: [{ id: 'i1', text: 'also look at B', urgent: false, status: 'delivered', step: 1, created_at: 1 }],
  }],
  ['u2', { attachment: { type: 'file_ref', url: '', name: '合約.pdf', relpath: 'outputs/uploads/s1/__-2.pdf', mime: 'application/pdf', size: 2048 } }],
  ['a2', {
    interrupted: true, generationFailed: true,
    steps: [
      { id: 's2', tool: 'exec_command', args: {}, status: 'running', resultUnknown: true },
      { id: 's3', tool: 'write_file', args: {}, status: 'awaiting_approval', notRun: true, approval: { execId: 'e3', timeout: 300 } },
    ],
  }],
  ['u3', { origin: 'continue', name: 'System', content: '【系統】繼續' }],
  ['a3', { content: '', generationFailed: true, progress: { generation_failure: { kind: 'generation_failure', error_type: 'rate_limit' }, repair: { kind: 'repair', current: 1, total: 2 } } }],
  ['u4'],
  ['a4', { generationStopped: true, deliveryFailed: true, deliveryPlatform: 'telegram', content: '```js\nlet a = 1;\n```' }],
  ['u5'],
  ['a5'],
];
const OLD = EVERYTHING.slice(0, 8).map(([id]) => id);
/** 只有對話裡的才有的：編輯、重新產生、刪除、切換分支、繼續。 */
const LIVE_BUTTONS = ['編輯', '重新產生', '刪除此訊息及其後續', '上一個分支', '下一個分支', '繼續'];
const buttonName = (button: Element) => button.getAttribute('title') ?? button.getAttribute('aria-label') ?? button.textContent ?? '';

/** 這一則畫出來的樣子：拿掉「只有對話裡的才有」的按鈕，和讀屏馬上唸的標示。 */
function look(id: string): string {
  const drawn = item(id).firstElementChild!.firstElementChild!.cloneNode(true) as HTMLElement;
  drawn.querySelectorAll('button').forEach(button => { if (LIVE_BUTTONS.includes(buttonName(button))) button.remove(); });
  for (const live of [drawn, ...drawn.querySelectorAll('[role="alert"], [role="status"]')]) live.removeAttribute('role');
  return drawn.outerHTML.replace(/ (id|aria-controls)="[^"]*"/g, '');
}
const buttons = (id: string) => [...item(id).querySelectorAll('button')].map(buttonName);

describe('同一則剪掉之前和之後', () => {
  it('畫出來一樣，差別只有按鈕；「繼續」那行小字還是小字', () => {
    const history = chain(EVERYTHING);
    const show = open(HOME, history);
    const before = Object.fromEntries(OLD.map(id => [id, look(id)]));
    const had = Object.fromEntries(OLD.map(id => [id, buttons(id)]));
    // 這幾則真的把要比的東西都畫出來了，下面的「一樣」才算數
    expect(within(item('u1')).getByRole('img')).toHaveAttribute('data-src', 'data:image/png;base64,AAAA');
    for (const text of ['also look at B', 'READ', 'First I look.']) expect(item('a1').textContent!.toUpperCase()).toContain(text.toUpperCase());
    for (const text of ['合約.pdf', '2.0 KB']) expect(item('u2')).toHaveTextContent(text);
    expect(item('a2')).toHaveTextContent('Touka 重開，這一輪做到一半');
    expect(item('u3')).toHaveTextContent(/^已按「繼續」$/);

    show(trimTo(history, 'u5'));
    expect(shown()).toEqual(EVERYTHING.map(([id]) => id));
    for (const id of OLD) {
      expect(look(id), id).toBe(before[id]);
      expect(buttons(id), id).toEqual(had[id].filter(name => !LIVE_BUTTONS.includes(name)));
    }
    expect(OLD.flatMap(id => had[id]).filter(name => LIVE_BUTTONS.includes(name)).length).toBeGreaterThan(OLD.length);
    expect(OLD.flatMap(buttons)).toContain('複製');
    expect(within(item('a5')).getByTitle('重新產生')).toBeInTheDocument(); // 還在對話裡的照舊能改
  });

  it('失敗、停下、沒送到的標示字都在，但不再是讀屏會馬上唸的', () => {
    const history = chain(EVERYTHING);
    const show = open(HOME, history);
    const loud = () => OLD.flatMap(id => [...item(id).querySelectorAll('[role="alert"], [role="status"]')]);
    const said = loud().map(element => element.textContent);
    expect(said).toHaveLength(4); // 做到一半、失敗、失敗那則的進度、沒有完整送到
    show(trimTo(history, 'u5'));
    expect(loud()).toEqual([]);
    for (const text of said) expect(document.body.textContent).toContain(text);
  });

  it('正在等核准的卡、還在轉的步驟、沒做完的那輪：剪掉後都停下來，沒有能按的', () => {
    const waiting: Extra = {
      interrupted: true, content: '', steps: [
        { id: 'w1', tool: 'write_file', args: {}, status: 'awaiting_approval', approval: { execId: 'e1', risk: 'dangerous', timeout: 300 } },
        { id: 'w2', tool: 'read', args: {}, status: 'running' },
      ],
    };
    const history = chain([['u1'], ['a1', waiting], ['u5'], ['a5']]);
    const show = open(HOME, history);
    expect(within(item('a1')).getByRole('button', { name: /批准/ })).toBeInTheDocument();
    show(trimTo(history, 'u5'));
    expect(within(item('a1')).queryByRole('button', { name: /批准|拒絕/ })).toBeNull();
    expect(item('a1').querySelector('.animate-spin, .animate-pulse')).toBeNull();
    expect(item('a1')).toHaveTextContent('沒有執行');
  });

  it('從後端拿到的那一頁也一樣：核准卡、重新產生、編輯、刪除、切換分支、「繼續」都沒有', async () => {
    pages = [{ more: false, messages: EVERYTHING.slice(0, 8).map(([id, extra]) => ({
      whole: true,
      node: { id, role: id.startsWith('u') ? 'user' : 'assistant', content: `text ${id}`, ...extra,
        ...(id === 'a4' && { interrupted: true, steps: [{ id: 'x', tool: 'write_file', args: {}, status: 'awaiting_approval', approval: { execId: 'e' } }] }) },
    })) }];
    open(HOME, chain([['u5'], ['a5']]));
    await scrollTo(0);
    expect(shown()).toEqual(EVERYTHING.map(([id]) => id));
    const names = OLD.flatMap(buttons);
    expect(names).toContain('複製');
    expect(names.filter(name => LIVE_BUTTONS.includes(name) || /批准|拒絕/.test(name))).toEqual([]);
    expect(item('u3')).toHaveTextContent(/^已按「繼續」$/);
  });

  it('讚照舊能按，記的是那一則', () => {
    const history = chain(EVERYTHING);
    open(HOME, history)(trimTo(history, 'u5'));
    fireEvent.click(within(item('a1')).getByRole('button', { name: '讚' }));
    expect(state.handlers.feedback).toHaveBeenCalledWith('a1', 'up');
  });
});

describe('細線與只有文字的說明', () => {
  it.each([
    ['家', HOME, '這條線以上整理過了，Alice要細節會自己翻 · 線以上只能看'],
    ['以前的家（整段都只能看）', OLD_HOME, '這條線以上整理過了，Alice要細節會自己翻'],
  ])('%s：畫在最後一則較早的下緣，只有一條', (_name, session, said) => {
    const history = chain(EVERYTHING);
    const show = open(session, history);
    expect(screen.queryByRole('separator', { name: /整理過了/ })).toBeNull();
    show(trimTo(history, 'u5'));
    expect(screen.getAllByRole('separator', { name: said })).toHaveLength(1);
    expect(within(item('a4')).getByRole('separator', { name: said })).toBeInTheDocument();
  });

  it('以前只存文字的：只在交界說一次，什麼都沒留下的那則不畫空泡泡', async () => {
    pages = [{ more: false, messages: [
      { node: { id: 'u1', role: 'user', content: '' }, whole: false },
      { node: { id: 'a1', role: 'assistant', content: 'only words' }, whole: false },
      { node: { id: 'u2', role: 'user', content: 'whole again' }, whole: true },
    ] }];
    open(HOME, chain([['a2'], ['u5'], ['a5']]));
    await scrollTo(0);
    expect(item('u1')).toHaveTextContent(/^這則只有圖片、附件或工具步驟，當時沒有存下來$/);
    expect(item('u1').querySelector('button')).toBeNull();
    expect(screen.getAllByText('從這裡往上只留下文字，圖片和工具步驟當時沒有存')).toHaveLength(1);
    expect(item('a1')).toHaveTextContent('從這裡往上只留下文字');
  });

  it('換家時存過、有插話的那則：插話只出現一次', async () => {
    // 後端拿掉併進文字裡的那一份（test_an_interjection_kept_by_a_change_of_home_is_not_shown_twice），欄位照給
    const interjections = [{ id: 'i1', text: 'and check the roof', urgent: false, status: 'delivered', step: 2, created_at: 1 }];
    pages = [{ more: false, messages: [
      { node: { id: 'a1', role: 'assistant', content: 'the reply itself', interjections } as unknown as Extra & { id: string }, whole: false },
    ] }];
    open(HOME, chain([['u5'], ['a5']]));
    await scrollTo(0);
    expect(within(item('a1')).getAllByText('and check the roof')).toHaveLength(1);
    expect(item('a1').textContent!.split('and check the roof')).toHaveLength(2);
    expect(item('a1')).toHaveTextContent('the reply itself');
  });
});

describe('其他地方照舊只看對話本身', () => {
  it('用量表不算較早的；導覽列算進去，點了捲到那一則', async () => {
    pages = [{ more: false, messages: [
      { node: { id: 'u1', role: 'user', content: 'very old question' }, whole: true },
      { node: { id: 'a1', role: 'assistant', content: 'old answer' }, whole: true },
    ] }];
    open(HOME, chain([['u5'], ['a5']]));
    expect(screen.queryByRole('navigation')).toBeNull(); // 只有一則你說的話，不用導覽
    await scrollTo(0);
    expect(seen.meter).toEqual(['u5', 'a5']);
    const jump = within(screen.getByRole('navigation')).getAllByRole('button');
    expect(jump.map(button => button.getAttribute('aria-label'))).toEqual(['跳到第 1 則：very old question', '跳到第 2 則：text u5']);
    fireEvent.click(jump[1]);
    expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith(expect.objectContaining({ index: 2, align: 'start' }));
    await scrollTo(0);
    expect(jump.map(button => button.getAttribute('aria-current'))).toEqual(['true', null]);
  });

  it('你畫面上的那份對話沒有被改到', async () => {
    const history = chain([['u5'], ['a5']]);
    const copy = structuredClone(history);
    pages = [{ more: false, messages: [{ node: { id: 'a4', role: 'assistant', content: 'old' }, whole: true }] }];
    open(HOME, history);
    await scrollTo(0);
    expect(shown()).toEqual(['a4', 'u5', 'a5']);
    expect(history).toEqual(copy);
  });
});

describe('什麼時候捲到最底', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });
  const settle = () => act(async () => { vi.advanceTimersByTime(1_000); });
  const history = chain(EVERYTHING);

  it('剛好被剪、上面多了一頁都不捲；多了新的一輪才捲，捲到整份清單的最後一則', async () => {
    const show = open(HOME, history);
    await settle();
    expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith({ index: 'LAST', behavior: 'auto' });
    virtuoso.scrollToIndex.mockClear();
    show(trimTo(history, 'u5'));
    await settle();
    pages = [{ more: false, messages: [{ node: { id: 'u0', role: 'user', content: 'oldest' }, whole: true }] }];
    await scrollTo(0);
    await settle();
    expect(shown()).toEqual(['u0', ...EVERYTHING.map(([id]) => id)]);
    expect(virtuoso.scrollToIndex).not.toHaveBeenCalled();

    state.isSending = true;
    show(trimTo(chain([...EVERYTHING, ['u6'], ['a6']]), 'u5'));
    expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith({ index: 12, align: 'end', behavior: 'auto' }); // 較早的 9 則＋現在的 4 則
  });

  it('往上捲了：多了新的一輪不動；中間剪了不只一次、整份從頭來過的照舊捲到最底', async () => {
    const show = open(HOME, history);
    await settle();
    fireEvent.wheel(item('u5'));
    act(() => list().atBottomStateChange(false));
    virtuoso.scrollToIndex.mockClear();
    const longer = chain([...EVERYTHING, ['u6'], ['a6']]);
    show(longer);
    await settle();
    expect(shown()).toEqual([...EVERYTHING.map(([id]) => id), 'u6', 'a6']);
    expect(virtuoso.scrollToIndex).not.toHaveBeenCalled();
    show(chain([['u8'], ['a8'], ['u9'], ['a9']]));
    await settle();
    expect(shown()).toEqual(['u8', 'a8', 'u9', 'a9']);
    expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith({ index: 'LAST', behavior: 'auto' });
  });

  it('「回到最底」也是整份清單的最後一則', () => {
    open(HOME, history)(trimTo(history, 'u5'));
    act(() => list().atBottomStateChange(false));
    fireEvent.click(screen.getByTitle('跳至底部'));
    expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith({ index: EVERYTHING.length - 1, behavior: 'smooth' });
  });
});

describe('拿不到較早的', () => {
  it('說出來；按了再試，焦點留在清單，拿到的接上去', async () => {
    fetchTouka.mockResolvedValueOnce(new Response('{}', { status: 503 }));
    pages = [{ more: false, messages: [{ node: { id: 'a4', role: 'assistant', content: 'old' }, whole: true }] }];
    open(HOME, chain([['u5'], ['a5']]));
    await scrollTo(0);
    const retry = screen.getByRole('button', { name: '較早的訊息沒有拿到。 再試一次' });
    retry.focus();
    await act(async () => { fireEvent.click(retry); });
    expect(document.activeElement).toHaveAttribute('data-virtuoso-scroller');
    expect(shown()).toEqual(['a4', 'u5', 'a5']);
    expect(screen.queryByRole('button', { name: /再試一次/ })).toBeNull();
    expect(screen.getByText('已經往上載入 1 則較早的訊息')).toHaveAttribute('role', 'status');
  });
});

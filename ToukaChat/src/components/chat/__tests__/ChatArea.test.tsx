/**
 * ChatArea 互動測試（四功能區調查 P4／ADR-0161）。
 *
 * 病史：輸入列六控制項的宿主 ChatArea.tsx 零測試＝「這區常在修 bug/重構後壞掉」的
 * 結構性原因。本檔補六控制項的關鍵互動＋回歸鎖：
 * - 研究鈕 deepResearch toggle **純記憶體**（P4-1 移死碼後不得再依賴 syncSession——
 *   mock 的 useSessionList 刻意不提供 syncSession，若 ChatArea 還呼叫即 crash）。
 * - MCP 動態掛載 toggle（ADR-0161 新增）翻轉 mcpDispatcher。
 * - 截圖鈕呼叫 handleScreenshot prop；模型選單/上傳鈕渲染。
 * - 對話左側的訊息導覽列：顯示條件、點擊跳轉、捲動範圍標亮。
 * - 群聊旗標（ADR-0342）：這段對話的模型是群聊時，回覆照舊排、不照位置穿插。
 * - 會跟著新內容往下捲（清單開頭沒有外距、回覆中捲到結尾）；「快到點」的預告在輸入框上方的固定位置（ADR-0374）。
 * - 多了訊息（心跳、別的裝置寫的）時，人自己往上捲了就不動；剛打開、換對話、自己送出照舊捲到底。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react';

const translation = vi.hoisted(() => ({ current: (key: string) => key }));
vi.mock('react-i18next', async (importOriginal) => ({
  ...await importOriginal<typeof import('react-i18next')>(),
  useTranslation: () => ({ t: translation.current }),
  Trans: ({ children }: { children?: React.ReactNode }) => children ?? null,
}));
// Virtuoso 替身：不畫訊息，只記下 props 並提供 scrollToIndex
const virtuoso = vi.hoisted(() => ({
  props: {} as {
    firstItemIndex?: number;
    rangeChanged?: (range: { startIndex: number; endIndex: number }) => void;
    atBottomStateChange?: (atBottom: boolean) => void;
    totalListHeightChanged?: (height: number) => void;
    components?: { Header?: React.ComponentType; Footer?: React.ComponentType };
  },
  scrollToIndex: vi.fn(),
}));
vi.mock('react-virtuoso', async () => {
  const react = await import('react');
  const Virtuoso = react.forwardRef((props: typeof virtuoso.props, ref) => {
    react.useImperativeHandle(ref, () => ({ scrollToIndex: virtuoso.scrollToIndex }));
    virtuoso.props = props;
    // Footer 照真的 Virtuoso 畫在 ChatArea 底下（拿得到它放的 context）
    const Footer = props.components?.Footer;
    return react.createElement('div', { 'data-testid': 'list', 'data-virtuoso-scroller': true }, Footer && react.createElement(Footer));
  });
  Virtuoso.displayName = 'Virtuoso';
  return { Virtuoso };
});
const chat = vi.hoisted(() => ({
  history: [] as unknown, isSending: false, isUploading: false, activeSessionId: 's1', setAttachment: vi.fn(),
  attachment: null as unknown, stream: undefined as unknown,
}));
const media = vi.hoisted(() => ({ mobile: false }));
const models = vi.hoisted(() => ({ selected: 'm1' }));
vi.mock('@/hooks/useMediaQuery', () => ({ useMediaQuery: () => media.mobile }));

const setSessions = vi.fn();
const setSelectedModel = vi.fn();
const availableModels = [{ id: 'm1', name: 'M1', status: 'online' }];

vi.mock('@/lib/ThemeContext', () => ({ useTheme: () => ({ density: 'comfortable' }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({
  useChat: () => ({
    history: chat.history, inputValue: '', setInputValue: vi.fn(),
    attachment: chat.attachment, setAttachment: chat.setAttachment, isSending: chat.isSending, isUploading: chat.isUploading,
    handleSend: vi.fn(), handleStopGeneration: vi.fn(),
    handleDeleteMessage: vi.fn(), handleSwitchMessage: vi.fn(),
    handleRegenerate: vi.fn(), handleEditMessage: vi.fn(),
    activeSessionId: chat.activeSessionId,
  }),
}));
vi.mock('@/lib/providers/ModelProvider', () => ({
  useModels: () => ({
    availableModels,
    selectedModel: models.selected, setSelectedModel,
  }),
}));
// 刻意不提供 syncSession——回歸鎖：deepResearch/mcpDispatcher toggle 不得依賴它。
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: vi.fn() }));
const subagents = vi.hoisted(() => ({ scopeSession: null as string | null }));
vi.mock('../RunningSubagentsContext', () => ({
  RunningSubagentsScope: ({ sessionId, children }: { sessionId: string; children: React.ReactNode }) => {
    subagents.scopeSession = sessionId;
    return children;
  },
}));
const projects = vi.hoisted(() => ({ list: [] as { id: string; name: string; on_computer?: boolean }[] }));
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: projects.list }) }));
vi.mock('@/hooks/useFeedback', () => ({
  useFeedback: () => ({ feedbackState: {}, submit: vi.fn() }),
}));
// 子元件 stub（各有自己的 provider 依賴，隔離之）。
vi.mock('../AuthSwitcher', () => ({ AuthSwitcher: () => <div data-testid="auth-switcher" /> }));
vi.mock('../SkillSelector', () => ({ SkillSelector: () => <div data-testid="skill-selector" /> }));
vi.mock('../ContextMeter', () => ({ ContextMeter: () => null }));
vi.mock('../SessionPersistenceNotice', () => ({ SessionPersistenceNotice: ({ sessionId }: { sessionId: string }) => <i>saving {sessionId}</i> }));
vi.mock('../SessionUpdatedNotice', () => ({ SessionUpdatedNotice: ({ sessionId }: { sessionId: string }) => <i>updated {sessionId}</i> }));
vi.mock('../IncognitoHookNotice', () => ({ IncognitoHookNotice: ({ sessionId }: { sessionId: string }) => <i>hooks {sessionId}</i> }));
vi.mock('../ModelLifecycleNotice', () => ({
  ModelLifecycleNotice: () => <div data-testid="model-lifecycle-slot" />,
}));
vi.mock('../MessageItem', () => ({ MessageItem: () => null }));
vi.mock('../ChatWelcome', () => ({ ChatWelcome: () => null }));
vi.mock('../FeedbackReasonDialog', () => ({ FeedbackReasonDialog: () => null }));
// 任務清單停靠列替身：記下它收到的對話編號與最後一則你的訊息（ADR-0343 PR 4）
const dock = vi.hoisted(() => ({ props: null as null | Record<string, unknown> }));
/** ChatArea 放進 Footer context 的東西（ADR-0374）。 */
const footerSeen: { value: React.ContextType<typeof ChatFooterContext> | null } = { value: null };
vi.mock('../TaskListDock', () => ({
  TaskListDock: function TaskListDock(props: Record<string, unknown>) {
    dock.props = props;
    footerSeen.value = React.useContext(ChatFooterContext);
    return <div data-testid="task-list-dock" />;
  },
}));
// 這兩塊會自己讀伺服器，由它們自己的測試負責
vi.mock('../WaitingListDock', () => ({ WaitingListDock: () => null }));
vi.mock('../AwayPermitDock', () => ({ AwayPermitDock: () => null }));
const taskListSync = vi.hoisted(() => vi.fn());
vi.mock('@/hooks/useTaskList', () => ({ useTaskListSync: taskListSync }));
vi.mock('@/components/ui/MentionInput', () => ({
  MentionInput: ({ noFiles }: { noFiles?: string }) => <textarea data-testid="mention-input" data-no-files={noFiles} />,
}));
vi.mock('@/components/ui/select', () => ({
  Select: ({ onValueChange, children }: { onValueChange: (id: string) => void; children: React.ReactNode }) => (
    <div><button data-testid="model-select" onClick={() => onValueChange('m1')}>M1</button>{children}</div>
  ),
  SelectContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectItem: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectTrigger: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectValue: () => null,
}));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(), subscribeCredentialScope: () => () => {},
}));
// ADR-0249：輸入框的插話行為會讀目前串流（未在生成時為 undefined）
vi.mock('@/lib/providers/StreamRegistryProvider', () => ({ useStreamRegistry: () => ({ getStream: () => chat.stream }) }));
vi.mock('@/lib/bridge', () => ({ bridgeApplyArtifact: vi.fn() }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));

import { ChatArea } from '../ChatArea';
import { ChatFooterContext } from '../ChatFooter';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { fetchTouka } from '@/lib/connections';
import { toast } from 'sonner';

function renderChatArea(overrides: Partial<Record<string, unknown>> = {}, { isIDE = false } = {}) {
  vi.mocked(useSessionList).mockReturnValue({
    sessions: [{ id: 's1', deepResearch: false, mcpDispatcher: false, ...overrides }],
    setSessions,
  } as unknown as ReturnType<typeof useSessionList>);
  const handleScreenshot = vi.fn();
  const fileInputRef = React.createRef<HTMLInputElement>();
  const view = () => (
    <ChatArea
      isIDE={isIDE}
      fileInputRef={fileInputRef}
      handleScreenshot={handleScreenshot}
      editingMessageId={null}
      setEditingMessageId={vi.fn()}
      editValue=""
      setEditValue={vi.fn()}
    />
  );
  const { rerender } = render(view());
  return { handleScreenshot, rerender: () => rerender(view()) };
}

/** 線性路徑 u1 → a1 → u2 → a2 …（userCount 則使用者訊息，各接一則回覆）。 */
function linearHistory(userCount: number) {
  const ids = Array.from({ length: userCount * 2 }, (_, i) => (i % 2 === 0 ? `u${i / 2 + 1}` : `a${(i + 1) / 2}`));
  const messages = Object.fromEntries(ids.map((id, i) => [id, {
    id, role: i % 2 === 0 ? 'user' : 'assistant', content: id,
    parentId: i === 0 ? null : ids[i - 1], childrenIds: i + 1 < ids.length ? [ids[i + 1]] : [],
  }]));
  return { messages, currentId: ids[ids.length - 1] };
}

// 測試順序會打亂（vitest.config 的 shuffle）：每一條都從同一段對話開始
beforeEach(() => { chat.activeSessionId = 's1'; chat.isSending = false; chat.stream = undefined; });

describe('ChatArea 輸入列六控制項（P4/ADR-0161）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    translation.current = (key: string) => key;
    chat.history = [];
    media.mobile = false;
    virtuoso.props = {};
  });

  it('P11 切換語言後，模型切換提示使用新翻譯', () => {
    translation.current = (key: string) => `before:${key}`;
    const { rerender } = renderChatArea();
    fireEvent.click(screen.getByTestId('model-select'));
    expect(toast.info).toHaveBeenLastCalledWith('before:chat.chat_area.model_switched_style_may_change');

    // 模型清單與 setter 保持同一參照，只替換翻譯函式。
    translation.current = (key: string) => `after:${key}`;
    rerender();
    fireEvent.click(screen.getByTestId('model-select'));
    expect(toast.info).toHaveBeenLastCalledWith('after:chat.chat_area.model_switched_style_may_change');
    expect(setSelectedModel).toHaveBeenLastCalledWith('m1');
  });

  it.each([
    ['家對話', { is_home: true }, 'home_keeps_soul'],
    ['心跳頻道', { id: 'touka.hb.v1.abc' }, 'channel_keeps_soul'],
  ])('%s選別的模型：不換，說明原因；選回同一個靈魂照舊', (_label, patch: { id?: string; is_home?: boolean }, key) => {
    chat.activeSessionId = patch.id ?? 's1';
    renderChatArea({ ...patch, agent_id: 'ToukaSoulAlice' });
    fireEvent.click(screen.getByTestId('model-select'));
    expect(setSelectedModel).not.toHaveBeenCalled();
    expect(toast.warning).toHaveBeenLastCalledWith(`chat.chat_area.${key}`);
    cleanup();
    renderChatArea({ ...patch, agent_id: 'ToukaSoulm1' });
    fireEvent.click(screen.getByTestId('model-select'));
    expect(setSelectedModel).toHaveBeenLastCalledWith('m1');
  });

  it('模型快下架的提示掛在聊天畫面（右側欄預設關閉，放那裡看不到）', () => {
    renderChatArea();
    expect(screen.getByTestId('model-lifecycle-slot')).toBeDefined();
  });

  it('六控制項皆渲染（上傳/截圖/HITL/技能/研究/MCP/模型）', () => {
    renderChatArea();
    expect(screen.getByTitle('chat.chat_area.upload_file')).toBeDefined();
    expect(screen.getByTitle('chat.chat_area.screenshot')).toBeDefined();
    expect(screen.getByTestId('auth-switcher')).toBeDefined();
    expect(screen.getByTestId('skill-selector')).toBeDefined();
    expect(screen.getByTitle('chat.chat_area.deep_research_tooltip')).toBeDefined();
    expect(screen.getByTitle('chat.chat_area.mcp_dispatcher_tooltip')).toBeDefined();
  });

  it('選 PDF 只先拿著、不上傳：送出時才知道要存給誰', () => {
    renderChatArea();
    const file = new File(['%PDF-1.4'], '合約.pdf', { type: 'application/pdf' });
    fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
    expect(chat.setAttachment.mock.calls).toEqual([[
      { type: 'file_ref', url: '', name: '合約.pdf', size: file.size, mime: 'application/pdf', file },
    ]]);
    expect(vi.mocked(fetchTouka).mock.calls.map(call => call[1])).not.toContain('/v1/chat/upload');
  });

  it.each([true, false])('檔案上傳中（%s）：傳送鈕與移除附件停用，不能拿掉已經在送的檔', uploading => {
    chat.attachment = { type: 'file_ref', url: '', name: '合約.pdf', size: 8 };
    chat.isUploading = uploading;
    try {
      renderChatArea();
      for (const name of ['chat.chat_area.send', 'chat.chat_area.remove_attachment']) {
        expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled, name).toBe(uploading);
      }
    } finally {
      chat.attachment = null;
      chat.isUploading = false;
    }
  });

  it('無痕對話選 PDF：當場說不收，不夾上；圖片與小文字檔照收', async () => {
    renderChatArea({ incognito: true });
    const pick = (file: File) =>
      fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
    pick(new File(['%PDF-1.4'], '合約.pdf', { type: 'application/pdf' }));
    expect(chat.setAttachment).not.toHaveBeenCalled();
    expect(toast.warning).toHaveBeenLastCalledWith('chat.chat_area.upload_incognito');
    pick(new File(['hi'], 'a.md', { type: 'text/markdown' }));
    await vi.waitFor(() => expect(chat.setAttachment).toHaveBeenCalledWith(expect.objectContaining({ type: 'text', text: 'hi' })));
  });

  it('回歸鎖：研究鈕 toggle 純記憶體翻轉 deepResearch（不依賴 syncSession）', () => {
    renderChatArea();
    fireEvent.click(screen.getByTitle('chat.chat_area.deep_research_tooltip'));
    expect(setSessions).toHaveBeenCalledTimes(1);
    // 驗 updater：把當前 session 的 deepResearch 由 false 翻成 true
    const updater = setSessions.mock.calls[0][0] as (p: Record<string, unknown>[]) => Record<string, unknown>[];
    const next = updater([{ id: 's1', deepResearch: false }]);
    expect(next[0].deepResearch).toBe(true);
  });

  it('MCP 動態掛載 toggle 翻轉 mcpDispatcher', () => {
    renderChatArea();
    fireEvent.click(screen.getByTitle('chat.chat_area.mcp_dispatcher_tooltip'));
    const updater = setSessions.mock.calls[0][0] as (p: Record<string, unknown>[]) => Record<string, unknown>[];
    const next = updater([{ id: 's1', mcpDispatcher: false }]);
    expect(next[0].mcpDispatcher).toBe(true);
  });

  it('研究鈕 aria-pressed 反映當前 deepResearch 狀態', () => {
    renderChatArea({ deepResearch: true });
    expect(screen.getByTitle('chat.chat_area.deep_research_tooltip').getAttribute('aria-pressed')).toBe('true');
  });

  it('截圖鈕呼叫 handleScreenshot prop', () => {
    const { handleScreenshot } = renderChatArea();
    fireEvent.click(screen.getByTitle('chat.chat_area.screenshot'));
    expect(handleScreenshot).toHaveBeenCalledTimes(1);
  });
});

describe('ChatArea 對話左側的訊息導覽列', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    translation.current = (key: string) => key;
    media.mobile = false;
    virtuoso.props = {};
  });

  const navButtons = () => screen.getAllByRole('button', { name: 'chat.message_nav.jump_to' });

  it('兩條以上才顯示，一條時不顯示但照收捲動範圍', () => {
    chat.history = linearHistory(2);
    const { rerender } = renderChatArea();
    expect(screen.getByRole('navigation', { name: 'chat.message_nav.label' })).toBeDefined();
    expect(navButtons()).toHaveLength(2);

    chat.history = linearHistory(1);
    rerender();
    expect(screen.queryByRole('navigation', { name: 'chat.message_nav.label' })).toBeNull();
    expect(virtuoso.props.rangeChanged).toBeTypeOf('function');
  });

  it.each([
    ['IDE', { isIDE: true }, false],
    ['手機版', { isIDE: false }, true],
  ])('%s 不顯示，捲動範圍照樣交給 Virtuoso', (_name, options, mobile) => {
    media.mobile = mobile;
    chat.history = linearHistory(3);
    renderChatArea({}, options);
    expect(screen.queryByRole('navigation', { name: 'chat.message_nav.label' })).toBeNull();
    expect(virtuoso.props.rangeChanged).toBeTypeOf('function');
  });

  it('點一條就捲到那則訊息的開頭', () => {
    chat.history = linearHistory(3);
    renderChatArea();
    fireEvent.click(navButtons()[1]);
    expect(virtuoso.scrollToIndex).toHaveBeenCalledWith(expect.objectContaining({ index: 2, align: 'start' }));
  });

  it('捲動範圍改變時標亮目前那則', () => {
    chat.history = linearHistory(3);
    renderChatArea();
    const from = virtuoso.props.firstItemIndex!; // Virtuoso 給的索引含這個起點
    act(() => virtuoso.props.rangeChanged?.({ startIndex: from + 3, endIndex: from + 4 }));
    expect(navButtons().map(b => b.getAttribute('aria-current'))).toEqual([null, null, 'true']);
  });

  it('依訊息捲動區的高度決定線數', () => {
    // jsdom 沒有 ResizeObserver：記下觀察對象，由測試觸發高度
    const observed: { target: Element; resize: (height: number) => void }[] = [];
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly callback: ResizeObserverCallback) {}
      observe(target: Element) {
        observed.push({ target, resize: height => this.callback(
          [{ contentRect: { height } } as ResizeObserverEntry], this as unknown as ResizeObserver) });
      }
      unobserve() {}
      disconnect() {}
    });
    try {
      chat.history = linearHistory(5);
      renderChatArea();
      const nav = screen.getByRole('navigation', { name: 'chat.message_nav.label' });
      expect(observed.map(o => o.target)).toEqual([nav.parentElement]);
      act(() => observed[0].resize(16)); // 只排得下最少的 2 條
      expect(screen.getAllByRole('button', { name: /^chat\.message_nav\.jump_to/ })).toHaveLength(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('舊家是唯讀畫面（ADR-0306）', () => {
  beforeEach(() => { chat.isSending = false; });

  it('沒有輸入框，顯示說明和設為家', () => {
    renderChatArea({ is_old_home: true });
    expect(screen.queryByTestId('mention-input')).toBeNull();
    expect(screen.getByTestId('old-home-notice')).toBeInTheDocument();
  });

  it('一般對話照舊有輸入框', () => {
    renderChatArea();
    expect(screen.getByTestId('mention-input')).toBeInTheDocument();
    expect(screen.queryByTestId('old-home-notice')).toBeNull();
  });

  it('還有回覆在跑時留著輸入框，才停得下來', () => {
    chat.isSending = true;
    renderChatArea({ is_old_home: true });
    expect(screen.getByTestId('mention-input')).toBeInTheDocument();
  });
});

describe('ChatArea 對話上方的提示', () => {
  it('換對話就換成新對話的，上一段對話的不留著', () => {
    chat.history = linearHistory(1);
    const { rerender } = renderChatArea();
    for (const id of ['s2', 's3']) { chat.activeSessionId = id; rerender(); }
    expect(screen.getAllByText(/^(saving|updated|hooks) /).map(notice => notice.textContent)).toEqual(['saving s3', 'updated s3', 'hooks s3']);
  });
});

describe('ChatArea 群聊旗標（ADR-0342）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    translation.current = (key: string) => key;
    virtuoso.props = {};
    chat.history = linearHistory(1);
  });
  afterEach(() => { models.selected = 'm1'; });

  /** Virtuoso 替身不畫訊息；直接用它收到的 itemContent 組出第一則，讀 MessageItem 拿到的旗標。 */
  const groupFlag = () => {
    const { itemContent } = virtuoso.props as { itemContent?: (index: number, msg: unknown) => React.ReactElement };
    const item = itemContent?.(0, { id: 'a1', role: 'assistant', content: 'a1', parentId: 'u1', childrenIds: [] });
    return (item?.props as { children: React.ReactElement<{ groupChat?: boolean }> }).children.props.groupChat;
  };

  it.each([['m1', false], ['ToukaGroup', true], ['toukagroup', true]])('模型 %s → groupChat %s', (model, expected) => {
    models.selected = model;
    renderChatArea();
    expect(groupFlag()).toBe(expected);
  });
});

describe('ChatArea 的 @（ADR-0378）：專案在電腦上時帶不了檔案', () => {
  const said = () => screen.getByTestId('mention-input').getAttribute('data-no-files');
  afterEach(() => { projects.list = []; models.selected = 'm1'; });

  it.each([
    ['Touka 裡的專案', false, 'm1', {}, null],
    ['電腦上的', true, 'm1', {}, 'projects.place.no_mention'],
    ['新對話還沒送第一則，選了群聊', true, 'ToukaGroup', {}, 'projects.place.no_mention_apart'],
    ['原本是群聊，換成靈魂', true, 'm1', { agent_id: 'ToukaGroup' }, 'projects.place.no_mention'],
    ['無痕', true, 'm1', { incognito: true }, 'projects.place.no_mention_apart'],
  ])('%s', (_name, on_computer, model, session, expected) => {
    projects.list = [{ id: 'p1', name: 'P', on_computer }];
    models.selected = model;
    renderChatArea({ project_id: 'p1', ...session });
    expect(said()).toBe(expected);
  });
});

describe('ChatArea 子代理在跑（chat-readability A2 PR B）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    translation.current = (key: string) => key;
    virtuoso.props = {};
    chat.history = linearHistory(2);
  });

  /** 同上：用 itemContent 組出那一則，讀 MessageItem 拿到的旗標。 */
  const showsSubagents = (id: string, role: string) => {
    const { itemContent } = virtuoso.props as { itemContent?: (index: number, msg: unknown) => React.ReactElement };
    const item = itemContent?.(0, { id, role, content: id, parentId: null, childrenIds: [] });
    return (item?.props as { children: React.ReactElement<{ showRunningSubagents?: boolean }> }).children.props.showRunningSubagents;
  };

  it('開著的這段對話還在跑的子代理放進去給卡片與回覆上方', () => {
    subagents.scopeSession = null;
    renderChatArea();
    expect(subagents.scopeSession).toBe('s1');
  });

  it('只有最新一則回覆顯示「目前 N 個子代理在跑」', () => {
    renderChatArea();
    expect(showsSubagents('a2', 'assistant')).toBe(true);
    expect(showsSubagents('a1', 'assistant')).toBe(false);
    expect(showsSubagents('u2', 'user')).toBe(false);
  });
});

describe('ChatArea 的任務清單（ADR-0343 PR 4）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    translation.current = (key: string) => key;
    chat.history = [];
    chat.isSending = false;
    virtuoso.props = {};
    dock.props = null;
  });

  it('最新訊息下面（Virtuoso Footer）放這段對話的停靠列，帶最後一則你的訊息', () => {
    chat.history = linearHistory(2);
    renderChatArea();
    expect(virtuoso.props.components?.Footer).toBeTypeOf('function');
    expect(dock.props).toEqual({ sessionId: 's1', lastUserMessageId: 'u2' });
  });

  it('Footer 是固定的元件：ChatArea 重畫時不換成新的（不重新掛上）', () => {
    chat.history = linearHistory(1);
    const { rerender } = renderChatArea();
    const first = virtuoso.props.components?.Footer;
    chat.history = linearHistory(2);
    rerender();
    expect(virtuoso.props.components?.Footer).toBe(first);
    expect(dock.props).toEqual({ sessionId: 's1', lastUserMessageId: 'u2' });
  });

  it('清單開頭的外層沒有外距：量不到的高度會讓捲動停在離底部差一截的地方，之後就不再跟著新內容', () => {
    renderChatArea();
    const Header = virtuoso.props.components!.Header!;
    const { container } = render(<Header />);
    expect(container.firstElementChild!.className).not.toMatch(/(^|\s)-?m[tby]?-/);
  });

  it('回覆中捲到最後一則的結尾：捲到開頭的話，長過畫面的回覆會停在半路，之後就不再跟著新內容', () => {
    vi.useFakeTimers();
    try {
      chat.isSending = true;
      renderChatArea();
      expect(virtuoso.scrollToIndex).toHaveBeenLastCalledWith(expect.objectContaining({ align: 'end' }));
      virtuoso.scrollToIndex.mockClear();
      act(() => { vi.advanceTimersByTime(1_000); });
      expect(virtuoso.scrollToIndex).not.toHaveBeenCalled(); // 晚 200 毫秒的那一次只給剛打開的對話
      chat.isSending = false;
      renderChatArea();
      act(() => { vi.advanceTimersByTime(1_000); });
      expect(virtuoso.scrollToIndex).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('回覆中訊息下面的區塊變高（例如任務清單出現）也跟著捲；人往上捲了、沒在回覆就不動', () => {
    chat.isSending = true;
    const { rerender } = renderChatArea();
    const grow = () => {
      virtuoso.scrollToIndex.mockClear();
      act(() => virtuoso.props.totalListHeightChanged!(500));
      return virtuoso.scrollToIndex.mock.calls;
    };
    expect(grow()).toEqual([[expect.objectContaining({ index: 'LAST', align: 'end' })]]);
    act(() => virtuoso.props.atBottomStateChange!(false));
    expect(grow()).toEqual([]);
    act(() => virtuoso.props.atBottomStateChange!(true));
    expect(grow()).toHaveLength(1);
    chat.isSending = false;
    rerender();
    expect(grow()).toEqual([]);
  });

  it('輸入框上方有固定的位置給「快到點」的預告：不在訊息清單裡面，換一輪也是同一個', () => {
    renderChatArea({ revision: 'r7', incognito: true });
    const { noticeArea, ...rest } = footerSeen.value!;
    expect(rest).toMatchObject({ sessionId: 's1', revision: 'r7', incognito: true });
    expect(noticeArea).toBeInstanceOf(HTMLElement);
    expect(noticeArea!.parentElement!.contains(screen.getByRole('textbox'))).toBe(true);
    const order = noticeArea!.compareDocumentPosition(screen.getByRole('textbox'));
    expect(order & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('讀清單的時機交給 useTaskListSync：對話編號、是否在送、對話的 revision', () => {
    chat.isSending = true;
    renderChatArea({ revision: 'r7' });
    expect(taskListSync).toHaveBeenLastCalledWith('s1', true, 'r7');
  });
});

describe('多了訊息（心跳、社群、別的裝置寫的）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    media.mobile = false;
    chat.history = linearHistory(2);
  });
  afterEach(() => { vi.useRealTimers(); });
  const area = () => screen.getByTestId('task-list-dock');
  const atBottom = (value: boolean) => act(() => virtuoso.props.atBottomStateChange!(value));
  /** 等晚 200 毫秒的那一次過去，回傳這段時間捲了幾次、捲到哪裡。 */
  const settled = () => {
    act(() => { vi.advanceTimersByTime(1_000); });
    const calls = virtuoso.scrollToIndex.mock.calls.map(([to]) => to);
    virtuoso.scrollToIndex.mockClear();
    return calls;
  };
  const TO_LAST = { index: 'LAST', behavior: 'auto' };
  function open() {
    const { rerender } = renderChatArea();
    expect(settled()).toEqual([TO_LAST]); // 剛打開：照舊捲到底
    let rounds = 2;
    return { rerender, more: () => { rounds += 1; chat.history = linearHistory(rounds); rerender(); return settled(); } };
  }
  const GESTURES: [string, () => void][] = [
    ['滾輪', () => fireEvent.wheel(area())], ['手指滑', () => fireEvent.touchMove(area())],
    ['拖捲軸、點導覽列', () => fireEvent.pointerDown(area())], ['鍵盤', () => fireEvent.keyDown(area(), { key: 'PageUp' })],
  ];

  it.each(GESTURES)('人往上捲了（%s）：不動；回到底部之後照舊跟著', (_name, scroll) => {
    const { more } = open();
    scroll();
    atBottom(false);
    expect(more()).toEqual([]);
    expect(more()).toEqual([]);
    atBottom(true);
    atBottom(false); // 回到底部之後沒有再捲過，只是最後一則自己變高（例如圖晚一點才載入）
    expect(more()).toEqual([TO_LAST]);
  });

  it('在底部捲過、點過：照舊跟著。跟過去的那則很長、停在它的開頭，之後又多的也跟著', () => {
    const { more } = open();
    fireEvent.wheel(area());
    expect(more()).toEqual([TO_LAST]);
    atBottom(false); // 最後一則比畫面長：捲到的是它的開頭，不算在底部
    expect(more()).toEqual([TO_LAST]);
  });

  it('在底部捲過、點過，過了一會兒最後一則自己變高（圖晚一點才載入）：照舊跟著；剛捲就離開底部的才算往上捲', () => {
    const { more } = open();
    for (const [, touch] of GESTURES) {
      touch();
      act(() => { vi.advanceTimersByTime(1_500); });
      atBottom(false);
      expect(more()).toEqual([TO_LAST]);
      atBottom(true);
    }
    fireEvent.pointerDown(area());
    act(() => { vi.advanceTimersByTime(500); }); // 按住捲軸，半秒才開始拉
    atBottom(false);
    expect(more()).toEqual([]);
    atBottom(false); // 清單又說一次不在底部：他還在上面
    expect(more()).toEqual([]);
  });

  it('往上捲過、剛回到底部，最後一則馬上就變高：已經重新算起，照舊跟著', () => {
    const { more } = open();
    fireEvent.wheel(area());
    atBottom(false);
    fireEvent.wheel(area());
    atBottom(true);
    atBottom(false); // 離剛才那一下還不到一秒
    expect(more()).toEqual([TO_LAST]);
  });

  it('打開時停在很長的最後一則開頭、人還沒動過：照舊跟著（切過來之後才讀到的新內容）', () => {
    const { more } = open();
    atBottom(false);
    expect(more()).toEqual([TO_LAST]);
  });

  it('按了「回到最底」：之後照舊跟著，即使停在很長的最後一則開頭', () => {
    const { more } = open();
    fireEvent.wheel(area());
    atBottom(false);
    fireEvent.click(screen.getByTitle('chat.chat_area.scroll_to_bottom'));
    expect(settled()).toEqual([{ index: 3, behavior: 'smooth' }]);
    expect(more()).toEqual([TO_LAST]);
  });

  it('在清單上按 End：捲到最後一則的結尾，之後照舊跟著；焦點在清單裡的輸入框、按鈕，或按住 Shift 選字時照瀏覽器自己的', () => {
    const { more } = open();
    const list = screen.getByTestId('list');
    fireEvent.keyDown(list, { key: 'Home' });
    atBottom(false);
    for (const [target, init] of [[area(), {}], [list, { shiftKey: true }]] as const) {
      expect(fireEvent.keyDown(target, { key: 'End', ...init })).toBe(true); // 沒有攔下
      expect(settled()).toEqual([]);
      expect(more()).toEqual([]);
    }
    expect(fireEvent.keyDown(list, { key: 'End' })).toBe(false); // 不讓瀏覽器再捲：它會停在離底一截
    expect(settled()).toEqual([{ index: 7, align: 'end', behavior: 'auto' }]);
    expect(more()).toEqual([TO_LAST]);
  });

  it('往上捲了再換到別段對話：照舊捲到底，則數一樣也是', () => {
    const { rerender } = open();
    fireEvent.wheel(area());
    atBottom(false);
    chat.activeSessionId = 's2';
    rerender();
    expect(settled()).toEqual([TO_LAST]);
  });

  it('往上捲了：自己送出的照舊到底部，接回別的視窗送的那一輪不動', () => {
    const { rerender } = open();
    const send = (started: unknown) => {
      fireEvent.wheel(area());
      atBottom(false);
      Object.assign(chat, { isSending: true, stream: { started }, history: linearHistory(3) });
      rerender();
      const calls = settled();
      Object.assign(chat, { isSending: false, stream: undefined, history: linearHistory(2) });
      rerender();
      settled();
      return calls;
    };
    expect(send({ stream_id: 'st1' })).toEqual([]);
    expect(send(undefined)).toEqual([{ index: 5, align: 'end', behavior: 'auto' }]);
    atBottom(false); // 自己送出之後沒有再捲過，只是下面又多了東西：之後多的照舊跟著
    chat.history = linearHistory(4);
    rerender();
    expect(settled()).toEqual([TO_LAST]);
  });
});

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MessageItem } from '../MessageItem';
import { useFailureDetails } from '@/lib/chat/failureDetailStore';
import React from 'react';
import { RunningSubagentsContext } from '../RunningSubagentsContext';

const translation = vi.hoisted(() => ({ current: null as ((key: string) => string) | null }));
vi.mock('react-i18next', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-i18next')>();
  return {
    ...actual,
    useTranslation: () => {
      const result = actual.useTranslation();
      return { ...result, t: translation.current ?? result.t };
    },
  };
});

// Mock dependencies
vi.mock('../ToolStepTracker', () => ({
  ToolStepTracker: ({ notes }: { notes?: ReadonlyMap<string, { kind: string }[]> }) => (
    <div data-testid="tool-step-tracker">{notes ? [...notes.values()].flat().map(n => n.kind).join(',') : ''}</div>
  ),
}));

vi.mock('next/image', () => ({
  default: (props: any) => <img {...props} />
}));

const mockHistory = {
  messages: {
    '1': { id: '1', role: 'user', content: 'hello', childrenIds: ['2'] },
    '2': { id: '2', role: 'assistant', content: 'hi', parentId: '1', childrenIds: [] }
  },
  currentId: '2'
};

const defaultProps = {
  history: mockHistory as any,
  isSending: false,
  isIDE: false,
  editingMessageId: null,
  setEditingMessageId: vi.fn(),
  editValue: '',
  setEditValue: vi.fn(),
  handleCopy: vi.fn(),
  handleEditMessage: vi.fn(),
  openedWith: { current: '' },
  handleDeleteMessage: vi.fn(),
  handleRegenerate: vi.fn(),
  handleSwitchMessage: vi.fn(),
  handleApplyCode: vi.fn().mockResolvedValue(true)
};

describe('MessageItem', () => {
  beforeEach(() => { translation.current = null; });

  describe('編輯框的儲存鈕（ADR-0357）', () => {
    const edit = (id: '1' | '2', props: object = {}) => {
      const calls = { handleEditMessage: vi.fn(), setEditingMessageId: vi.fn(), openedWith: { current: '原文' } };
      render(<MessageItem {...defaultProps} {...calls} msg={mockHistory.messages[id] as any} editingMessageId={id} editValue="改過" {...props} />);
      const save = screen.getByRole('button', { name: id === '1' ? '儲存並重送' : '儲存修改' });
      fireEvent.click(save);
      return { ...calls, save };
    };

    it('改 AI 的回覆是就地改：存完關掉編輯框', () => {
      const { handleEditMessage, setEditingMessageId } = edit('2');
      expect(handleEditMessage).toHaveBeenCalledWith('2', '改過', '原文');
      expect(setEditingMessageId).toHaveBeenCalledWith(null);
    });

    it('改自己的話是送出新的一則：編輯框照舊', () => {
      const { handleEditMessage, setEditingMessageId } = edit('1');
      expect(handleEditMessage).toHaveBeenCalledWith('1', '改過', '原文');
      expect(setEditingMessageId).not.toHaveBeenCalled();
    });

    it('一起交出打開編輯框時看到的原文，不是後來被換掉的', () => {
      const calls = { handleEditMessage: vi.fn(), setEditingMessageId: vi.fn(), openedWith: { current: '' } };
      const msg = mockHistory.messages['1'] as any;
      const { rerender } = render(<MessageItem {...defaultProps} {...calls} msg={msg} />);
      fireEvent.click(screen.getByTitle('編輯'));
      // 捲出畫面再回來（換一個元件），原文也換過了
      rerender(<MessageItem key="again" {...defaultProps} {...calls} msg={{ ...msg, content: '別人換的字' }} editingMessageId="1" editValue="改過" />);
      fireEvent.click(screen.getByRole('button', { name: '儲存並重送' }));
      expect(calls.handleEditMessage).toHaveBeenCalledWith('1', '改過', msg.content);
    });

    it.each([{ isSending: true }, { editValue: '  ' }])('%o：不能存，改到一半的字還在', (props) => {
      const { handleEditMessage, setEditingMessageId, save } = edit('2', props);
      expect(save).toBeDisabled();
      expect(handleEditMessage).not.toHaveBeenCalled();
      expect(setEditingMessageId).not.toHaveBeenCalled();
    });
  });

  describe('改過重送之後用箭頭切回原本那則', () => {
    const versions = { messages: {
      old: { id: 'old', role: 'user', content: '原本', childrenIds: [] },
      sent: { id: 'sent', role: 'user', content: '改過', childrenIds: [] },
    }, currentId: 'sent' };
    const switchBack = (props: object) => {
      const calls = { setEditingMessageId: vi.fn(), handleSwitchMessage: vi.fn() };
      render(<MessageItem {...defaultProps} {...calls} history={versions as any} msg={versions.messages.sent as any} {...props} />);
      fireEvent.click(screen.getByTitle('上一個分支'));
      expect(calls.handleSwitchMessage).toHaveBeenCalledWith('old');
      return calls.setEditingMessageId;
    };

    it('改的字就是眼前這則：編輯框收起來', () => {
      expect(switchBack({ editingMessageId: 'old', editValue: '改過' })).toHaveBeenCalledWith(null);
    });

    it('改過不只一次、中間隔著別的版本：一路切回原本那則也收起來', () => {
      const three = { messages: { ...versions.messages,
        middle: { id: 'middle', role: 'user', content: '上一次改的', childrenIds: [] } }, currentId: 'middle' };
      const [old, sent, middle] = [three.messages.old, three.messages.sent, three.messages.middle];
      expect(switchBack({ history: { messages: { old, middle, sent }, currentId: 'middle' }, msg: middle,
        editingMessageId: 'old', editValue: '改過' })).toHaveBeenCalledWith(null);
    });

    it.each([
      ['改到一半、還沒送出的字', { editingMessageId: 'old', editValue: '又改了一些' }],
      ['正在改別的一則', { editingMessageId: 'other', editValue: '改過' }],
    ])('%s：編輯框留著', (_case, props) => {
      expect(switchBack(props)).not.toHaveBeenCalled();
    });
  });

  it('P11 切換語言後，程式碼複製按鈕更新翻譯且保留複製行為', () => {
    const msg = { ...mockHistory.messages['2'], role: 'assistant' as const, content: '```python\nprint("hi")\n```' };
    translation.current = (key: string) => `before:${key}`;
    const { rerender } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByTitle('before:chat.message_item.copy_code')).toBeInTheDocument();

    translation.current = (key: string) => `after:${key}`;
    // 新訊息參照觸發 React.memo 重繪；兩個 markdown callback 依賴保持不變。
    rerender(<MessageItem {...defaultProps} msg={{ ...msg }} />);
    fireEvent.click(screen.getByTitle('after:chat.message_item.copy_code'));
    expect(defaultProps.handleCopy).toHaveBeenLastCalledWith('print("hi")');
  });

  it('renders user message correctly', () => {
    const msg = mockHistory.messages['1'] as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByText('hello')).toBeInTheDocument();
    expect(screen.getByText('You')).toBeInTheDocument();
  });

  it.each([
    ['沒有工具步驟', undefined],
    ['有工具步驟', [{ id: 's', tool: 'read', args: {}, status: 'success' }]],
  ])('改過的回覆可以點開看原本寫的；沒改過的沒有這一列（%s）', (_, steps) => {
    const msg = { ...mockHistory.messages['2'], replacedContent: '原本寫的', steps } as any;
    const { rerender } = render(<MessageItem {...defaultProps} msg={msg} readOnly />); // 舊家也看得到
    expect(screen.queryByText('原本寫的')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '這則改過，點開看原本寫的' }));
    expect(screen.getByText('原本寫的')).toBeInTheDocument();
    for (const plain of [mockHistory.messages['2'], { ...msg, role: 'user' }]) { // 只有回覆才有
      rerender(<MessageItem {...defaultProps} msg={plain as any} />);
      expect(screen.queryByRole('button', { name: '這則改過，點開看原本寫的' })).not.toBeInTheDocument();
    }
  });

  it('ADR-0294 外部圖片不自動載入，改顯示佔位連結', () => {
    const msg = { ...mockHistory.messages['2'], content: '![x](https://evil.example/a.png?d=1)' } as any;
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(container.querySelector('img[src*="evil.example"]')).toBeNull();
    expect(screen.getByRole('link', { name: /外部圖片（未載入）/ })).toHaveAttribute('target', '_blank');
  });

  it('最新一則回覆上方顯示還在跑的子代理；其他回覆不顯示（chat-readability A2 PR B）', () => {
    const rows = [{ call_id: 'c1', session_id: 's1', label: 'look-1', goal_preview: null, started_at: 1, waiting: false }];
    const msg = mockHistory.messages['2'] as any;
    const { rerender } = render(
      <RunningSubagentsContext.Provider value={rows}>
        <MessageItem {...defaultProps} msg={msg} showRunningSubagents />
      </RunningSubagentsContext.Provider>,
    );
    expect(screen.getByRole('button', { name: '目前 1 個子代理在跑' })).toBeInTheDocument();
    rerender(
      <RunningSubagentsContext.Provider value={rows}>
        <MessageItem {...defaultProps} msg={msg} />
      </RunningSubagentsContext.Provider>,
    );
    expect(screen.queryByRole('button', { name: '目前 1 個子代理在跑' })).not.toBeInTheDocument();
  });

  it('renders assistant message with markdown', () => {
    const msg = { ...mockHistory.messages['2'], content: '# Head\n**bold**' } as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByRole('heading')).toHaveTextContent('Head');
    expect(screen.getByText('bold').tagName).toBe('STRONG');
  });

  // Owner 11/30：「行距很大」、英文單字被拆成兩行。只有放不下的字才斷開；區塊之間用固定間距，
  // 不再讓 Markdown 夾在區塊之間的換行字元變成空白行；段落裡自己換的行照舊保留
  it.each([
    ['a single reply', 'hello world\nsecond line\n\n- a\n- b'],
    ['a reply with several model parts', '**【A】**：one\ntwo\n\n- a\n---\n**【B】**：three\nfour\n\n- b'],
  ])('lays out %s with block spacing and wraps only where a word does not fit', (_name, content) => {
    const msg = { ...mockHistory.messages['2'], content } as any;
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    const boxes = [...container.querySelectorAll('.prose')];
    expect(boxes.length).toBeGreaterThan(0);
    for (const box of boxes) {
      expect(box).toHaveClass('wrap-anywhere', 'space-y-3');
      expect(box).not.toHaveClass('break-all');
      expect(box).not.toHaveClass('whitespace-pre-wrap');
      expect(box.querySelector('p')).toHaveClass('whitespace-pre-wrap');
      expect(box.querySelector('p')!.textContent).toContain('\n');
      expect(box.querySelector('ul')).toHaveClass('list-disc');
    }
  });

  it('does not put the markdown node on inline code or code blocks', () => {
    const msg = { ...mockHistory.messages['2'], content: 'use `x`\n\n```js\nlet a = 1;\n```' } as any;
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    const codes = container.querySelectorAll('code');
    expect(codes.length).toBe(2);
    for (const code of codes) expect(code.hasAttribute('node')).toBe(false);
  });

  it('keeps the line breaks a user typed in their own message', () => {
    const msg = { ...mockHistory.messages['1'], content: '第一行\n第二行' } as any;
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(container.querySelector('.prose p')!.textContent).toBe('第一行\n第二行');
  });

  it('ADR-0292 串流以錯誤結束的回覆標示回覆失敗', () => {
    const msg = { id: '2', role: 'assistant', content: '', parentId: '1', childrenIds: [], generationFailed: true } as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByRole('alert')).toHaveTextContent('這一輪回覆失敗');
  });

  it('回覆失敗時講得出原因，活動列不多一個膠囊', () => {
    const msg = {
      id: '2', role: 'assistant', content: '', parentId: '1', childrenIds: [], generationFailed: true,
      progress: { generation_failure: { kind: 'generation_failure', error_type: 'model_not_found' } },
    } as any;
    useFailureDetails.setState({ details: { '2': 'gone' } });
    render(<MessageItem {...defaultProps} msg={msg} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('可能已下架或名稱不對');
    expect(alert).toHaveTextContent('gone');
    useFailureDetails.setState({ details: {} });
    expect(screen.queryByTestId('agent-activity-strip')).toBeNull();
  });

  it('ADR-0322 SNS 沒有全部送出去的回覆標示沒有完整送到', () => {
    const msg = {
      id: '2', role: 'assistant', content: 'hi', parentId: '1', childrenIds: [],
      deliveryFailed: true, deliveryPlatform: 'discord',
    } as any;
    const { unmount } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByRole('status')).toHaveTextContent('這則回覆沒有完整送到 Discord');
    unmount();
    for (const platform of ['line', 'constructor']) {
      const { unmount: unmountOther } = render(
        <MessageItem {...defaultProps} msg={{ ...msg, deliveryPlatform: platform }} />,
      );
      expect(screen.getByTestId('delivery-failed-notice')).toHaveTextContent('這則回覆沒有完整送到外部平台。對方可能只看到一部分');
      unmountOther();
    }
  });

  it('ADR-0322 PR 2b 回覆下方顯示小提示，不混進回覆文字', () => {
    const msg = {
      id: '2', role: 'assistant', content: '寫到一半', parentId: '1', childrenIds: [],
      notices: [{ kind: 'interrupted', params: {} }],
    } as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByTestId('turn-notice-list')).toHaveTextContent('已由使用者中斷。');
    expect(screen.getByText('寫到一半')).toBeInTheDocument();
  });

  it('一般的回覆沒有失敗標示', () => {
    const msg = { id: '2', role: 'assistant', content: 'hi', parentId: '1', childrenIds: [] } as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByTestId('delivery-failed-notice')).toBeNull();
  });

  it('renders specialized ToukaGroup multi-model content', () => {
    const msg = { 
        id: 'mock-1',
        role: 'assistant', 
        content: '**【ModelA】**：Content A\n---\n**【ModelB】**：Content B',
        childrenIds: []
    } as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByText('ModelA')).toBeInTheDocument();
    expect(screen.getByText('ModelB')).toBeInTheDocument();
    expect(screen.getByText('Content A')).toBeInTheDocument();
    expect(screen.getByText('Content B')).toBeInTheDocument();
  });

  it('triggers handleCopy when copy button is clicked', () => {
    const msg = mockHistory.messages['1'] as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    
    // In the real code, copy button is visible on hover. 
    // We just find it by title.
    const copyBtn = screen.getByTitle('複製');
    fireEvent.click(copyBtn);
    expect(defaultProps.handleCopy).toHaveBeenCalledWith('hello');
  });

  it('enters edit mode when edit button is clicked', () => {
    const msg = mockHistory.messages['1'] as any;
    render(<MessageItem {...defaultProps} msg={msg} />);
    
    const editBtn = screen.getByTitle('編輯');
    fireEvent.click(editBtn);
    expect(defaultProps.setEditingMessageId).toHaveBeenCalledWith('1');
    expect(defaultProps.setEditValue).toHaveBeenCalledWith('hello');
  });

  it('renders code block with APPLY button and handles apply', async () => {
    const msg = { 
        id: 'mock-2',
        role: 'assistant', 
        content: '```python\nprint("hi")\n```',
        childrenIds: []
    } as any;
    const { rerender } = render(<MessageItem {...defaultProps} msg={msg} />);
    
    expect(screen.getByText('python')).toBeInTheDocument();
    expect(screen.queryByText('APPLY')).toBeNull(); // 瀏覽器裡沒有東西可以套用
    rerender(<MessageItem {...defaultProps} isIDE msg={msg} />);
    const applyBtn = screen.getByText('APPLY');
    fireEvent.click(applyBtn);
    
    expect(defaultProps.handleApplyCode).toHaveBeenCalledWith('print("hi")', 'python');
    
    // Check loading state (simulated)
    expect(await screen.findByText('OK')).toBeInTheDocument();
  });
});

describe('MessageItem 舊家唯讀（ADR-0306）', () => {
  const history = {
    messages: {
      '1': { id: '1', role: 'user', content: 'hello', childrenIds: ['2', '3'] },
      '2': { id: '2', role: 'assistant', content: 'hi', parentId: '1', childrenIds: [] },
      '3': { id: '3', role: 'assistant', content: 'yo', parentId: '1', childrenIds: [] },
    },
    currentId: '2',
  };
  const msg = history.messages['2'] as any;
  beforeEach(() => { translation.current = (key: string) => key; });

  it('只留複製：不能編輯、重新生成、刪除、切分支', () => {
    render(<MessageItem {...defaultProps} history={history as any} msg={msg} readOnly />);
    expect(screen.getByTitle('chat.message_item.copy')).toBeInTheDocument();
    expect(screen.queryByTitle(/chat\.message_item\.edit/)).toBeNull();
    expect(screen.queryByTitle('chat.message_item.regenerate')).toBeNull();
    expect(screen.queryByTitle(/chat\.message_item\.delete/)).toBeNull();
    expect(screen.queryByTitle('chat.message_item.next_branch')).toBeNull();
  });

  it('編輯到一半變成舊家：編輯框收起來', () => {
    render(<MessageItem {...defaultProps} editingMessageId="2" history={history as any} msg={msg} readOnly />);
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByText('hi')).toBeInTheDocument();
    expect(screen.getByTitle('chat.message_item.copy')).toBeInTheDocument();
  });

  it('一般對話照舊', () => {
    render(<MessageItem {...defaultProps} history={history as any} msg={msg} />);
    expect(screen.getByTitle('chat.message_item.regenerate')).toBeInTheDocument();
    expect(screen.getByTitle('chat.message_item.next_branch')).toBeInTheDocument();
  });
});

describe('MessageItem：文字和工具照順序（chat-readability A2）', () => {
  beforeEach(() => { translation.current = null; });

  const reply = (extra: Record<string, unknown>) =>
    ({ ...mockHistory.messages['2'], role: 'assistant' as const, ...extra }) as any;
  const positions = (container: HTMLElement, ...texts: string[]) =>
    texts.map(text => (container.textContent ?? '').indexOf(text));

  it('puts the tools of a round between its text and the next text', () => {
    const msg = reply({
      content: '先看一下。好了。',
      steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success', textAt: 5 }],
    });
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    const [first, tools, second] = positions(container, '先看一下。', '已調用 1 個工具', '好了。');
    expect(first).toBeGreaterThanOrEqual(0);
    expect(tools).toBeGreaterThan(first);
    expect(second).toBeGreaterThan(tools);
    expect(screen.queryByTestId('tool-step-tracker')).toBeNull();
  });

  it('keeps the old layout for a reply saved before positions existed', () => {
    const msg = reply({ content: '舊的回覆', steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success' }] });
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByTestId('tool-step-tracker')).toBeInTheDocument();
    expect(screen.queryByText(/已調用 1 個工具/)).toBeNull();
  });

  it('does not interleave a group chat', () => {
    const msg = reply({ content: '大家好', steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success', textAt: 1 }] });
    render(<MessageItem {...defaultProps} msg={msg} groupChat />);
    expect(screen.getByTestId('tool-step-tracker')).toBeInTheDocument();
    expect(screen.getByText('大家好')).toBeInTheDocument();
  });

  it('does not interleave a reply written by the group, even after switching to a single soul', () => {
    const msg = reply({ name: 'toukagroup', content: '大家好', steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success', textAt: 1 }] });
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByTestId('tool-step-tracker')).toBeInTheDocument();
  });

  it('also moves a tool note onto its row in group chat and in the old layout', () => {
    const blocked = { id: 'c9', tool: 'write', args: {}, status: 'error', blocked: true };
    const notices = [{ kind: 'hook_denied', params: { tool: 'write', call_id: 'c9' } }];
    const { unmount } = render(<MessageItem {...defaultProps} groupChat msg={reply({ content: '大家', steps: [{ ...blocked, textAt: 1 }], notices })} />);
    expect(screen.getByTestId('tool-step-tracker')).toHaveTextContent('hook_denied');
    expect(screen.queryByText(/系統提示/)).toBeNull();
    unmount();
    render(<MessageItem {...defaultProps} msg={reply({ content: '舊', steps: [blocked], notices })} />);
    expect(screen.getByTestId('tool-step-tracker')).toHaveTextContent('hook_denied');
    expect(screen.queryByText(/系統提示/)).toBeNull();
  });

  it('treats **【重點】** in a single reply as text, not as group chat bubbles, once it has positions', () => {
    const msg = reply({
      content: '**【重點】**：記得存檔。',
      steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success', textAt: 0 }],
    });
    const { container } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(container.textContent).toContain('【重點】');
    expect(screen.queryByText('重點', { selector: 'div.absolute' })).toBeNull();
  });

  it('moves the reason for a call that did not run onto its row', () => {
    const msg = reply({
      content: '好',
      steps: [{ id: 'c9', tool: 'write', args: {}, status: 'error', blocked: true, textAt: 1 }],
      notices: [{ kind: 'hook_denied', params: { tool: 'write', call_id: 'c9' } }],
    });
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByTestId('tool-step-tracker')).toHaveTextContent('hook_denied');
    expect(screen.queryByText(/系統提示/)).toBeNull();
  });

  it('does not repeat a tool note for a tool that already has a row', () => {
    const msg = reply({
      content: '好',
      steps: [{ id: 'c1', tool: 'read', args: {}, status: 'success', textAt: 1 }],
      notices: [{ kind: 'tool_finished', params: { tool: 'read', time: '10:00', call_id: 'c1' } }],
    });
    render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.queryByText(/系統提示/)).toBeNull();
  });

  it('ADR-0348 回覆結尾的情緒標籤顯示成小標記（原文照留）；正在串流的那則不顯示', () => {
    translation.current = (key: string) => key;
    const msg = { ...mockHistory.messages['2'], role: 'assistant' as const, content: '好呀【開心】' };
    const { rerender } = render(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.getByText('chat.emotion_marker.label')).toBeTruthy();
    expect(screen.getByText(/好呀【開心】/)).toBeTruthy();
    rerender(<MessageItem {...defaultProps} isSending msg={msg} streamingReply />);
    expect(screen.queryByText('chat.emotion_marker.label')).toBeNull();
    rerender(<MessageItem {...defaultProps} isSending msg={msg} streamingReply={false} />);
    expect(screen.getByText('chat.emotion_marker.label')).toBeTruthy();
    rerender(<MessageItem {...defaultProps} msg={{ ...msg, content: '沒有標籤' }} />);
    expect(screen.queryByText('chat.emotion_marker.label')).toBeNull();
  });

  it('停下來的回覆寫明停在這裡，沒有字的也一樣；沒停的、已經有「由使用者中斷」小提示的不寫', () => {
    translation.current = (key: string) => key;
    const msg = { ...mockHistory.messages['2'], role: 'assistant' as const, content: '' };
    const { rerender } = render(<MessageItem {...defaultProps} msg={{ ...msg, generationStopped: true }} />);
    expect(screen.getByText('chat.message_item.generation_stopped')).toBeTruthy();
    rerender(<MessageItem {...defaultProps} msg={msg} />);
    expect(screen.queryByText('chat.message_item.generation_stopped')).toBeNull();
    rerender(<MessageItem {...defaultProps} msg={{ ...msg, generationStopped: true, notices: [{ kind: 'interrupted', params: {} }] }} />);
    expect(screen.queryByText('chat.message_item.generation_stopped')).toBeNull();
  });
});

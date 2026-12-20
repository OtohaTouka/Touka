import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MessageItem } from '../MessageItem';
import { clearAccessToken } from '@/lib/connections';

// codeblock-collapse：對話裡超過 30 行的程式碼區塊預設只顯示前 15 行，下面有「展開（共 N 行）」；
// 複製、套用一律用全文；捲出畫面重新掛上時記得展開過（換帳號就忘掉）。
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
vi.mock('next/image', () => ({ default: () => null }));

const lines = (n: number, from = 1) => Array.from({ length: n }, (_, i) => `line_${i + from}`).join('\n');
const fence = (lang: string, body: string, closed = true) => `\`\`\`${lang}\n${body}${closed ? '\n```' : ''}`;
const history = { messages: { u: { id: 'u', role: 'user', content: 'q', childrenIds: [] } }, currentId: 'u' };
let nextId = 0;
const newId = () => `fold-${(nextId += 1)}`;

function makeProps() {
  return {
    history: history as never,
    isSending: false,
    isIDE: true, // 「套用」只有 VS Code 裡有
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
    handleApplyCode: vi.fn().mockResolvedValue(true),
  };
}

function message(content: string, id = newId(), role: 'assistant' | 'user' = 'assistant') {
  return { id, role, content, parentId: 'u', childrenIds: [] as string[] };
}

const foldButton = () => screen.getByRole('button', { expanded: false });
const unfoldButton = () => screen.getByRole('button', { expanded: true });
const preText = (container: HTMLElement, index = 0) => container.querySelectorAll('pre')[index]!.textContent ?? '';
const scrollIntoView = vi.fn();

beforeEach(() => {
  translation.current = null;
  scrollIntoView.mockClear();
  window.HTMLElement.prototype.scrollIntoView = scrollIntoView;
});

describe('CodeBlock folding', () => {
  it('leaves a block of 30 lines and inline code as they are', () => {
    const { container } = render(
      <MessageItem {...makeProps()} msg={message(`use \`x\`\n\n${fence('python', lines(30))}`)} />,
    );
    expect(container.querySelector('[aria-expanded]')).toBeNull();
    expect(preText(container)).toBe(`${lines(30)}\n`);
  });

  it('shows the first 15 lines of a long block with the total line count', () => {
    const { container } = render(<MessageItem {...makeProps()} msg={message(fence('html', lines(423)))} />);
    expect(preText(container)).toBe(lines(15));
    const button = screen.getByRole('button', { name: '展開（共 423 行）' });
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(button).toHaveAttribute('type', 'button');
    expect(button.getAttribute('aria-controls')).toBe(container.querySelector('pre')!.id);
  });

  it('expands and collapses again', () => {
    const { container } = render(<MessageItem {...makeProps()} msg={message(fence('html', lines(423)))} />);
    fireEvent.click(foldButton());
    expect(preText(container)).toBe(`${lines(423)}\n`);
    expect(unfoldButton()).toHaveAccessibleName('收起');
    fireEvent.click(unfoldButton());
    expect(preText(container)).toBe(lines(15));
    expect(foldButton()).toHaveAccessibleName('展開（共 423 行）');
  });

  it('copies and applies the whole block whether folded or not', async () => {
    const props = makeProps();
    render(<MessageItem {...props} msg={message(fence('html', lines(423)))} />);
    for (const expand of [false, true]) {
      if (expand) fireEvent.click(foldButton());
      fireEvent.click(screen.getByTitle('複製代碼'));
      expect(props.handleCopy).toHaveBeenLastCalledWith(lines(423));
      fireEvent.click(screen.getByTitle('套用到專案'));
      expect(props.handleApplyCode).toHaveBeenLastCalledWith(lines(423), 'html');
      expect(await screen.findByText('OK')).toBeInTheDocument();
    }
    expect(props.handleApplyCode).toHaveBeenCalledTimes(2);
  });

  // 自己捲會和 Virtuoso 量高度後的修正互相拉扯（實際驗證看過），收起時不捲；焦點留在同一顆按鈕上
  it('does not scroll on its own and keeps focus on the same button', () => {
    render(<MessageItem {...makeProps()} msg={message(fence('html', lines(423)))} />);
    const button = foldButton();
    button.focus();
    fireEvent.click(button);
    expect(unfoldButton()).toBe(button);
    fireEvent.click(button);
    expect(foldButton()).toBe(button);
    expect(document.activeElement).toBe(button);
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it('stays expanded when the message is mounted again, and only that message', () => {
    const msg = message(fence('html', lines(423)));
    const first = render(<MessageItem {...makeProps()} msg={msg} />);
    fireEvent.click(foldButton());
    first.unmount();
    const again = render(<MessageItem {...makeProps()} msg={msg} />);
    expect(preText(again.container)).toBe(`${lines(423)}\n`);
    again.unmount();
    render(<MessageItem {...makeProps()} msg={{ ...msg, id: newId() }} />);
    expect(foldButton()).toBeInTheDocument();
  });

  it('remembers each block of a message on its own, even with the same code', () => {
    const msg = message(`${fence('html', lines(40))}\n\n${fence('html', lines(40))}`);
    const first = render(<MessageItem {...makeProps()} msg={msg} />);
    fireEvent.click(screen.getAllByRole('button', { expanded: false })[0]);
    first.unmount();
    const { container } = render(<MessageItem {...makeProps()} msg={msg} />);
    expect(preText(container, 0)).toBe(`${lines(40)}\n`);
    expect(preText(container, 1)).toBe(lines(15));
  });

  it('forgets expanded blocks after the account changes', () => {
    const msg = message(fence('html', lines(423)));
    const first = render(<MessageItem {...makeProps()} msg={msg} />);
    fireEvent.click(foldButton());
    first.unmount();
    clearAccessToken();
    render(<MessageItem {...makeProps()} msg={msg} />);
    expect(foldButton()).toBeInTheDocument();
  });

  it('folds a block while it streams in and keeps it open once expanded', () => {
    const props = { ...makeProps(), isSending: true, streamingReply: true };
    const msg = message(fence('html', lines(10), false));
    const { container, rerender } = render(<MessageItem {...props} msg={msg} />);
    expect(container.querySelector('[aria-expanded]')).toBeNull();
    rerender(<MessageItem {...props} msg={{ ...msg, content: fence('html', lines(40), false) }} />);
    expect(foldButton()).toHaveAccessibleName('展開（共 40 行）');
    expect(preText(container)).toBe(lines(15));
    fireEvent.click(foldButton());
    rerender(<MessageItem {...props} msg={{ ...msg, content: fence('html', lines(50), false) }} />);
    expect(unfoldButton()).toHaveAccessibleName('收起');
    expect(preText(container)).toContain('line_50');
  });

  it('folds in the IDE too and applies the whole block', async () => {
    const props = { ...makeProps(), isIDE: true };
    render(<MessageItem {...props} msg={message(fence('ts', lines(60)))} />);
    expect(foldButton()).toHaveAccessibleName('展開（共 60 行）');
    fireEvent.click(screen.getByText('APPLY'));
    expect(props.handleApplyCode).toHaveBeenLastCalledWith(lines(60), 'ts');
    expect(await screen.findByText('OK')).toBeInTheDocument();
  });

  it.each([
    ['a message the user pasted', 'user' as const, fence('python', lines(40))],
    ['one part of a group reply', 'assistant' as const, `**【A】**：看這個\n\n${fence('python', lines(40))}`],
  ])('folds a long block in %s', (_name, role, content) => {
    render(<MessageItem {...makeProps()} msg={message(content, newId(), role)} />);
    expect(foldButton()).toHaveAccessibleName('展開（共 40 行）');
  });

  it('keeps the same block on screen when the language changes', () => {
    const props = makeProps();
    const msg = message(fence('html', lines(423)));
    translation.current = (key: string) => `before:${key}`;
    const { container, rerender } = render(<MessageItem {...props} msg={msg} />);
    const pre = container.querySelector('pre');
    translation.current = (key: string) => `after:${key}`;
    rerender(<MessageItem {...props} msg={{ ...msg }} />);
    expect(container.querySelector('pre')).toBe(pre);
    expect(screen.getByTitle('after:chat.message_item.copy_code')).toBeInTheDocument();
  });
});

/**
 * chat-readability A2：回覆照實際順序畫——每段文字之後接那一輪叫的工具（收成一行），沒有位置的工具放最後。
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/react';
import { ReplyTimeline } from '../ReplyTimeline';
import type { ToolStep } from '@/lib/tree_history';

vi.mock('../ToolGroupRow', () => ({
  ToolGroupRow: ({ steps, notes }: { steps: ToolStep[]; notes?: ReadonlyMap<string, unknown[]> }) => (
    <div data-part="tools" data-notes={notes ? [...notes.keys()].join(',') : ''}>{steps.map(s => s.id).join(',')}</div>
  ),
}));

const step = (id: string, textAt?: number): ToolStep =>
  ({ id, tool: 'read', args: {}, status: 'success', ...(textAt === undefined ? {} : { textAt }) });

function order(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll('[data-part]')).map(
    el => `${el.getAttribute('data-part')}:${el.textContent}`);
}

const renderText = (text: string) => <p data-part="text">{text}</p>;

describe('ReplyTimeline', () => {
  it('shows text, then the tools of that round, then the next text', () => {
    const { container } = render(
      <ReplyTimeline content="先看一下。好了。" steps={[step('c1', 5), step('c2', 5)]} renderText={renderText} />);
    expect(order(container)).toEqual(['text:先看一下。', 'tools:c1,c2', 'text:好了。']);
  });

  it('keeps the same group element while more text streams in after it', () => {
    const steps = [step('c1', 2)];
    const { container, rerender } = render(<ReplyTimeline content="先看" steps={steps} renderText={renderText} />);
    const group = container.querySelector('[data-part="tools"]');
    rerender(<ReplyTimeline content="先看好了" steps={steps} renderText={renderText} />);
    expect(container.querySelector('[data-part="tools"]')).toBe(group);
    expect(order(container)).toEqual(['text:先看', 'tools:c1', 'text:好了']);
  });

  it('hands the notes to every tool group', () => {
    const notes = new Map([['c1', []]]);
    const { container } = render(
      <ReplyTimeline content="答" steps={[step('c1', 0)]} notes={notes} renderText={renderText} />);
    expect(container.querySelector('[data-part="tools"]')).toHaveAttribute('data-notes', 'c1');
  });

  it('puts tools without a position after the last text', () => {
    const { container } = render(
      <ReplyTimeline content="答" steps={[step('old'), step('c1', 0)]} renderText={renderText} />);
    expect(order(container)).toEqual(['tools:c1', 'text:答', 'tools:old']);
  });
});

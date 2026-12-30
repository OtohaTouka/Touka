/**
 * chat-readability A2：兩段文字之間的工具收成一行；有狀況（執行中、失敗、沒有執行、等核准、等填表）自動打開，
 * 使用者按過就照使用者的；收起來時等核准的卡片和表單照樣露在外面。
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { ToolGroupRow } from '../ToolGroupRow';
import { RunningSubagentsContext } from '../RunningSubagentsContext';
import type { ToolStep } from '@/lib/tree_history';

vi.mock('../ToolStepTracker', () => ({
  ToolStepTracker: ({ steps, notes }: { steps: ToolStep[]; notes?: ReadonlyMap<string, unknown[]> }) => (
    <div data-testid="tracker" data-notes={notes ? [...notes.keys()].join(',') : ''}>{steps.map(s => s.id).join(',')}</div>
  ),
}));

const step = (id: string, extra: Partial<ToolStep> = {}): ToolStep =>
  ({ id, tool: id.replace(/\d+$/, ''), args: {}, status: 'success', ...extra });

const summary = () => screen.getByRole('button');
const tracker = () => screen.queryByTestId('tracker')?.textContent ?? null;

describe('ToolGroupRow', () => {
  it('folds a group where everything succeeded into one summary line', () => {
    render(<ToolGroupRow steps={[step('read1'), step('write2'), step('read3')]} />);
    expect(summary()).toHaveTextContent('已調用 3 個工具：read、write');
    expect(summary()).toHaveAttribute('aria-expanded', 'false');
    expect(tracker()).toBeNull();
    fireEvent.click(summary());
    expect(tracker()).toBe('read1,write2,read3');
  });

  it.each([
    ['a failure', step('read1', { status: 'error' }), '1 個失敗'],
    ['a step that never ran', step('nope1', { status: 'error', blocked: true }), '1 個沒有執行'],
    ['a running step', step('read1', { status: 'running' }), '1 個執行中'],
    ['a step cut off by a restart', step('exec1', { status: 'running', resultUnknown: true }), '1 個結果不明'],
    ['a card waiting for a person', step('exec1', { status: 'awaiting_approval', approval: { execId: 'e' } }), '1 個等待審批'],
    ['a program waiting at the local helper', step('run1', { status: 'running', waitingAtHelper: true }), '1 個等你到小幫手按'],
    ['a card that a restart ended', step('write1', { status: 'awaiting_approval', notRun: true }), '1 個沒有執行'],
  ])('opens by itself for %s and says so in the summary', (_name, special, note) => {
    render(<ToolGroupRow steps={[step('read0'), special]} />);
    expect(summary()).toHaveTextContent(note);
    expect(summary()).toHaveAttribute('aria-expanded', 'true');
    expect(tracker()).toBe(`read0,${special.id}`);
  });

  it('lists names with the separator of the current language', async () => {
    await i18n.changeLanguage('en');
    try {
      render(<ToolGroupRow steps={[step('read1'), step('write2', { status: 'error' }), step('run3', { status: 'running' })]} />);
      expect(summary().textContent).toContain('read, write, run');
      expect(summary().textContent).toContain('1 failed, 1 running');
      expect(summary().textContent).not.toContain('、');
    } finally {
      await i18n.changeLanguage('zh-TW');
    }
  });

  it('opens for a form that is still waiting', () => {
    const form = step('form1', {
      status: 'awaiting_approval',
      interaction: { execId: 'i', kind: 'elicitation_form', message: 'm', schema: {} },
    });
    render(<ToolGroupRow steps={[form]} />);
    expect(summary()).toHaveAttribute('aria-expanded', 'true');
  });

  it('keeps a program that waits at the local helper visible when the person folds the group', () => {
    render(<ToolGroupRow steps={[step('read1'), step('run2', { status: 'running', waitingAtHelper: true })]} />);
    expect(summary()).not.toHaveTextContent('執行中');
    fireEvent.click(summary());
    expect(tracker()).toBe('run2');
  });

  it("follows the person's choice even when something needs attention later", () => {
    const { rerender } = render(<ToolGroupRow steps={[step('read1')]} />);
    fireEvent.click(summary());
    fireEvent.click(summary());
    rerender(<ToolGroupRow steps={[step('read1'), step('read2', { status: 'error' })]} />);
    expect(summary()).toHaveAttribute('aria-expanded', 'false');
    expect(tracker()).toBeNull();
  });

  it('folding keeps the same rows on screen, so a form being filled in is not reset', () => {
    const form = step('form1', {
      status: 'awaiting_approval',
      interaction: { execId: 'i', kind: 'elicitation_form', message: 'm', schema: {} },
    });
    render(<ToolGroupRow steps={[step('read0'), form]} />);
    const before = screen.getByTestId('tracker');
    fireEvent.click(summary());
    expect(summary()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('tracker')).toBe(before);
    expect(tracker()).toBe('form1');
  });

  it('passes the notes that belong to its tools down to the rows', () => {
    const notes = new Map([['nope1', [{ kind: 'hook_denied' as const, params: { tool: 'nope' } }]]]);
    render(<ToolGroupRow steps={[step('nope1', { status: 'error', blocked: true })]} notes={notes} />);
    expect(screen.getByTestId('tracker')).toHaveAttribute('data-notes', 'nope1');
  });

  it('keeps a waiting card and a waiting form visible when the person folds the group', () => {
    const card = step('exec1', { status: 'awaiting_approval', approval: { execId: 'e' } });
    const decided = step('exec2', { status: 'error', approval: { execId: 'e2', decision: 'rejected' } });
    const form = step('form3', {
      status: 'awaiting_approval',
      interaction: { execId: 'i', kind: 'elicitation_form', message: 'm', schema: {} },
    });
    // 重開結束的卡就算還帶著核准資料也不算在等人（ADR-0364）
    const ended = step('exec4', { status: 'awaiting_approval', notRun: true, approval: { execId: 'e4' } });
    render(<ToolGroupRow steps={[step('read0'), card, decided, form, ended]} />);
    fireEvent.click(summary());
    expect(summary()).toHaveAttribute('aria-expanded', 'false');
    expect(tracker()).toBe('exec1,form3');
  });
});

describe('ToolGroupRow：子代理還在跑（chat-readability A2 PR B）', () => {
  const dispatched = (id: string) => step(id, { tool: 'dispatch_subagent', args: { goal: 'g' } });
  const groupStep = (id: string) => step(id, { tool: 'dispatch_subagent_group', args: { subtasks: [{ goal: 'a' }, { goal: 'b' }] } });
  const running = (callId: string) => ({ call_id: callId, session_id: 's1', label: 'subagent', goal_preview: null, started_at: 1, waiting: false });

  it('背景派出的那一步已經回成功，子代理還在跑：算執行中、自己打開', () => {
    render(
      <RunningSubagentsContext.Provider value={[running('call_1'), running('grp#2')]}>
        <ToolGroupRow steps={[dispatched('call_1'), dispatched('call_2'), groupStep('grp')]} />
      </RunningSubagentsContext.Provider>,
    );
    expect(summary()).toHaveTextContent('2 個執行中');
    expect(summary()).toHaveAttribute('aria-expanded', 'true');
  });

  it('都跑完了就照舊收起來', () => {
    render(
      <RunningSubagentsContext.Provider value={[running('other')]}>
        <ToolGroupRow steps={[dispatched('call_1')]} />
      </RunningSubagentsContext.Provider>,
    );
    expect(summary()).toHaveAttribute('aria-expanded', 'false');
  });
});

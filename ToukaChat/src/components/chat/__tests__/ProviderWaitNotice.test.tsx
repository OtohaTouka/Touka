/**
 * 等廠商的倒數（ADR-0373）：每秒往下數、到 0 不變負的；只在這一則正在產生、而且還在等的時候出現；
 * 等完、停下之後都不留在畫面上。結束的時間用本機時鐘；重播時扣掉伺服器與本機時鐘的差。
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { stampWaitDeadline } from '@/lib/chat/providerWait';
import type { AgentProgress, MessageNode } from '@/lib/tree_history';
import { AgentActivityStrip } from '../AgentActivityStrip';
import { MessageItem } from '../MessageItem';
import { ProviderWaitNotice } from '../ProviderWaitNotice';

const { clock } = vi.hoisted(() => ({ clock: { now: 1_800_000_000_000 } }));
vi.mock('@/lib/time_utils', async original => ({
  ...(await original<typeof import('@/lib/time_utils')>()), getSystemEpoch: () => clock.now,
}));
vi.mock('next/image', () => ({ default: () => null }));

const START = 1_800_000_000_000;
const waiting = (seconds: number, extra: Partial<AgentProgress> = {}): AgentProgress =>
  ({ kind: 'provider_wait', state: 'waiting', seconds, deadline: START + seconds * 1000, attempt: 3, max: 8, ...extra });
const pass = (ms: number) => act(() => { clock.now += ms; vi.advanceTimersByTime(ms); });

describe('ProviderWaitNotice', () => {
  beforeEach(() => { clock.now = START; vi.useFakeTimers(); });
  afterEach(() => vi.useRealTimers());

  it('counts down every second and stops at zero', () => {
    render(<ProviderWaitNotice wait={waiting(80)} />);
    const timer = screen.getByRole('timer');
    expect(timer).toHaveTextContent('等廠商，約 1:20 後重試（第 3／8 次）');
    expect(timer).toHaveAttribute('aria-live', 'off'); // 每秒變一次，螢幕閱讀器不要一直念
    pass(21_000);
    expect(timer).toHaveTextContent('約 0:59 後');
    pass(120_000);
    expect(timer).toHaveTextContent('約 0:00 後');
  });

  it('starts again for the next wait', () => {
    const { rerender } = render(<ProviderWaitNotice wait={waiting(2)} />);
    pass(2000);
    rerender(<ProviderWaitNotice wait={waiting(300, { deadline: clock.now + 300_000, attempt: 4 })} />);
    expect(screen.getByRole('timer')).toHaveTextContent('約 5:00 後重試（第 4／8 次）');
  });

  it('is right from the first frame, however long ago the reply began', () => {
    const { rerender } = render(<ProviderWaitNotice />);
    pass(60_000);
    rerender(<ProviderWaitNotice wait={waiting(2, { deadline: clock.now + 2000 })} />);
    expect(screen.getByRole('timer')).toHaveTextContent('約 0:02 後');
  });

  it.each([
    ['done', { kind: 'provider_wait', state: 'done' }],
    ['nothing yet', undefined],
    ['no deadline', { kind: 'provider_wait', state: 'waiting', seconds: 5 }],
  ] as [string, AgentProgress | undefined][])('draws nothing: %s', (_name, wait) => {
    render(<ProviderWaitNotice wait={wait} />);
    expect(screen.queryByRole('timer')).toBeNull();
  });

  it('shows only in the reply being written, never in the activity strip', () => {
    const msg: MessageNode = { id: 'a', role: 'assistant', parentId: 'u', childrenIds: [], content: '',
      progress: { provider_wait: waiting(80) } };
    const item = (streamingReply: boolean, extra: Partial<MessageNode> = {}) => (
      <MessageItem
        msg={{ ...msg, ...extra }} history={{ messages: { a: msg }, currentId: 'a' }} isSending={streamingReply} isIDE={false}
        editingMessageId={null} setEditingMessageId={vi.fn()} editValue="" setEditValue={vi.fn()}
        handleCopy={vi.fn()} handleEditMessage={vi.fn()} openedWith={{ current: '' }}
        handleDeleteMessage={vi.fn()} handleRegenerate={vi.fn()} handleSwitchMessage={vi.fn()}
        handleApplyCode={vi.fn().mockResolvedValue(true)} streamingReply={streamingReply}
      />);
    const { rerender } = render(item(true));
    expect(screen.getByRole('timer')).toBeInTheDocument();
    // 系統在等的時候結束這一輪：先標原因、存好才算串流完，這段時間不能一邊說停下一邊倒數
    rerender(item(true, { interrupted: true, endedBy: 'turn_time_limit' }));
    expect(screen.queryByRole('timer')).toBeNull();
    rerender(item(true, { generationFailed: true }));
    expect(screen.queryByRole('timer')).toBeNull();
    rerender(item(false)); // 按了停止、或存下來的那則
    expect(screen.queryByRole('timer')).toBeNull();
    const strip = render(<AgentActivityStrip progress={{ provider_wait: waiting(80) }} />);
    expect(strip.container).toBeEmptyDOMElement();
  });
});

describe('stampWaitDeadline', () => {
  const event = { type: 'touka_progress', kind: 'provider_wait', state: 'waiting', seconds: 80, until_ms: START + 500_000 };
  beforeEach(() => { clock.now = START; });

  it('uses the local clock for a live event, whatever the server clock says', () => {
    expect(stampWaitDeadline(event).deadline).toBe(START + 80_000);
  });

  it('takes the clock difference off when replayed, and never waits longer than it was told', () => {
    // 伺服器快 500 秒：50 秒前開始等的，重整之後還剩 30 秒
    expect(stampWaitDeadline({ ...event, until_ms: START + 530_000 }, 500_000).deadline).toBe(START + 30_000);
    expect(stampWaitDeadline(event, -500_000).deadline).toBe(START + 80_000);
    // 第一次等完很久之後才重播
    expect(stampWaitDeadline({ ...event, until_ms: START - 90_000 }, 0).deadline).toBe(START - 90_000);
  });

  it('leaves other events alone', () => {
    const other = { type: 'touka_progress', kind: 'turn_spend', seconds: 3 };
    expect(stampWaitDeadline(other)).toBe(other);
    const done = { type: 'touka_progress', kind: 'provider_wait', state: 'done' };
    expect(stampWaitDeadline(done)).toBe(done);
  });
});

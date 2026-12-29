/** 正在讀子代理的步驟時，子代理結束不會讓工具組自己收起來（ADR-0359；真的卡片與工具組一起測）。 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { SubagentRunView } from '@/lib/chat/subagentRun';
import type { ToolStep } from '@/lib/tree_history';
import type { RunningSubagentActivity } from '@/lib/types';
import { useSubagentRun } from '@/hooks/useSubagentRun';
import { RunningSubagentsScope } from '../RunningSubagentsContext';
import { ToolGroupRow } from '../ToolGroupRow';

const activity = vi.hoisted(() => ({ rows: [] as unknown[] }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ subagentsOf: () => activity.rows }) }));
vi.mock('@/hooks/useSubagentRun', () => ({ useSubagentRun: vi.fn(), loadSubagentOutput: vi.fn() }));

const RUNNING: RunningSubagentActivity = { call_id: 'c1', session_id: 's1', label: 'subagent', goal_preview: null, started_at: 1, waiting: false };
const STEPS: ToolStep[] = [{ id: 'c1', tool: 'dispatch_subagent', args: { goal: 'g' }, status: 'success', result: '{"status":"success"}' }];
const VIEW: SubagentRunView = {
  state: 'finished', outcome: 'done', startedAt: 1, stepsDropped: 0, notes: new Map(), otherNotes: [], outputChars: 0,
  steps: [{ id: 's1', tool: 'read', args: {}, status: 'success', result: '讀到的內容' }],
};
const group = () => screen.getByTestId('tool-group-row').querySelector('button');
const view = () => <RunningSubagentsScope sessionId="s1"><ToolGroupRow steps={[...STEPS]} /></RunningSubagentsScope>;

beforeEach(() => {
  activity.rows = [RUNNING];
  vi.mocked(useSubagentRun).mockReturnValue({ view: VIEW, failed: false });
});

describe('子代理結束時的工具組', () => {
  it('沒碰過就自己收起來', () => {
    const { rerender } = render(view());
    expect(useSubagentRun).toHaveBeenCalledWith('s1', 'c1', true, true); // 對話編號由 RunningSubagentsScope 給
    activity.rows = [];
    rerender(view());
    expect(group()).toHaveAttribute('aria-expanded', 'false');
  });

  it('按開了裡面的步驟就留著，內容還在', () => {
    const { rerender } = render(view());
    fireEvent.click(screen.getByRole('button', { name: /read/ }));
    activity.rows = [];
    rerender(view());
    expect(group()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('讀到的內容')).toBeInTheDocument();
    fireEvent.click(group() as HTMLElement); // 要收還是收得起來
    expect(group()).toHaveAttribute('aria-expanded', 'false');
  });
});

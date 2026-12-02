import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { RunningSubagentActivity } from '@/lib/types';
import { RunningSubagentsContext, RunningSubagentsScope } from '../RunningSubagentsContext';
import { RunningSubagentsBar } from '../RunningSubagentsBar';

const activity = vi.hoisted(() => ({ bySession: {} as Record<string, unknown[]> }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({
  useSessionActivity: () => ({ subagentsOf: (id: string) => activity.bySession[id] ?? [] }),
}));

const row = (callId: string, label: string, goal: string | null): RunningSubagentActivity => ({
  call_id: callId, session_id: 's1', label, goal_preview: goal, started_at: 1,
});

function renderWith(rows: RunningSubagentActivity[]) {
  return render(
    <RunningSubagentsContext.Provider value={rows}>
      <RunningSubagentsBar />
    </RunningSubagentsContext.Provider>,
  );
}

describe('回覆上方的「目前 N 個子代理在跑」（chat-readability A2 PR B）', () => {
  it('沒有在跑的就不顯示', () => {
    const { container } = renderWith([]);
    expect(container).toBeEmptyDOMElement();
  });

  it('寫出數字；點開列出代號與目標，無痕的不顯示目標', () => {
    renderWith([row('call_1', 'look-1', '看一下 a.py'), row('call_2', 'secret', null)]);
    const toggle = screen.getByRole('button', { name: '目前 2 個子代理在跑' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('看一下 a.py')).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('look-1')).toBeInTheDocument();
    expect(screen.getByText('看一下 a.py')).toBeInTheDocument();
    expect(screen.getByText('無痕對話，不顯示目標')).toBeInTheDocument();
  });
});

describe('RunningSubagentsScope：開著的這段對話的子代理', () => {
  it('只放這段對話的，別段對話的不算', () => {
    activity.bySession = { s1: [row('call_1', 'look-1', 'g')], s2: [row('call_2', 'other', 'g'), row('call_3', 'x', 'g')] };
    render(<RunningSubagentsScope sessionId="s1"><RunningSubagentsBar /></RunningSubagentsScope>);
    expect(screen.getByRole('button', { name: '目前 1 個子代理在跑' })).toBeInTheDocument();
  });
});

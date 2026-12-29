import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { RunningSubagentActivity } from '@/lib/types';
import { RunningSubagentsContext, RunningSubagentsScope } from '../RunningSubagentsContext';
import { RunningSubagentsBar } from '../RunningSubagentsBar';

const activity = vi.hoisted(() => ({ bySession: {} as Record<string, unknown[]> }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({
  useSessionActivity: () => ({ subagentsOf: (id: string) => activity.bySession[id] ?? [] }),
}));

const row = (callId: string, label: string, goal: string | null, waiting = false): RunningSubagentActivity => ({
  call_id: callId, session_id: 's1', label, goal_preview: goal, started_at: 1, waiting,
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
    expect(screen.queryByText(/排隊中/)).not.toBeInTheDocument();
  });

  it('有的在排隊：分開寫幾個在跑、幾個排隊中，點開看得出是哪一個', () => {
    renderWith([row('c1', 'a', 'g'), row('c2', 'b', 'g'), row('c3', 'late', 'g', true)]);
    fireEvent.click(screen.getByRole('button', { name: '目前 2 個子代理在跑、1 個排隊中' }));
    const waiting = screen.getAllByRole('listitem').filter(item => item.textContent?.includes('排隊中'));
    expect(waiting.map(item => item.textContent)).toEqual([expect.stringContaining('late')]);
  });

  it('名額都被別的對話用掉：不寫「目前 0 個在跑」', () => {
    renderWith([row('c1', 'a', 'g', true), row('c2', 'b', 'g', true)]);
    expect(screen.getByRole('button', { name: '2 個子代理排隊中' })).toBeInTheDocument();
  });

  it('舊後端沒有 waiting：當成在跑', () => {
    const { waiting: _ignored, ...old } = row('c1', 'a', 'g');
    renderWith([old as RunningSubagentActivity]);
    expect(screen.getByRole('button', { name: '目前 1 個子代理在跑' })).toBeInTheDocument();
  });
});

describe('RunningSubagentsScope：開著的這段對話的子代理', () => {
  it('只放這段對話的，別段對話的不算', () => {
    activity.bySession = { s1: [row('call_1', 'look-1', 'g')], s2: [row('call_2', 'other', 'g'), row('call_3', 'x', 'g')] };
    render(<RunningSubagentsScope sessionId="s1"><RunningSubagentsBar /></RunningSubagentsScope>);
    expect(screen.getByRole('button', { name: '目前 1 個子代理在跑' })).toBeInTheDocument();
  });
});

import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { RunningSubagentActivity } from '@/lib/types';
import { RunningSubagentsContext } from '../RunningSubagentsContext';
import { RunningSubagentsBar } from '../RunningSubagentsBar';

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

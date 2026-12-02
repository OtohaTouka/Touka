import { describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import type { ToolStep } from '@/lib/tree_history';
import type { RunningSubagentActivity } from '@/lib/types';
import { RunningSubagentsContext } from '../RunningSubagentsContext';
import { ToolStepTracker } from '../ToolStepTracker';

const running = (callId: string, sessionId = 's1'): RunningSubagentActivity => ({
  call_id: callId, session_id: sessionId, label: 'subagent', goal_preview: null, started_at: 1,
});

const background = (id: string, goal: string): ToolStep => ({
  id,
  tool: 'dispatch_subagent',
  args: { goal },
  status: 'success',
  result: JSON.stringify({ status: 'success', message: '已派出', dispatch_mode: 'in-process', callback_token: 'secret-token' }),
});

function renderWith(steps: ToolStep[], rows: RunningSubagentActivity[]) {
  return render(
    <RunningSubagentsContext.Provider value={rows}>
      <ToolStepTracker steps={steps} />
    </RunningSubagentsContext.Provider>,
  );
}

describe('子代理卡片（chat-readability A2 PR B）', () => {
  it('背景派出兩個沒取代號的：只有還在跑的那張寫「還在跑」', () => {
    renderWith([background('call_1', '看 a.py'), background('call_2', '看 b.py')], [running('call_2')]);
    const [first, second] = screen.getAllByRole('group', { name: '子代理' });
    expect(within(first).getByText('看 a.py')).toBeInTheDocument();
    expect(within(first).queryByText('還在跑')).not.toBeInTheDocument();
    expect(within(second).getByText('還在跑')).toBeInTheDocument();
    expect(within(first).getByText('subagent')).toBeInTheDocument();
    expect(within(first).getByText('背景執行，之後讀結果')).toBeInTheDocument();
    expect(screen.queryByText(/secret-token/)).not.toBeInTheDocument();
  });

  it('目標只顯示前 80 個字；有代號就寫代號', () => {
    const long = '整理'.repeat(60);
    renderWith([{ ...background('call_1', long), args: { goal: long, task_id: 'docs' } }], []);
    const card = screen.getByRole('group', { name: '子代理' });
    expect(within(card).getByText('docs')).toBeInTheDocument();
    expect(within(card).getByText(long.slice(0, 80))).toBeInTheDocument();
  });

  it('等它做完的寫「等它做完」', () => {
    const step: ToolStep = {
      ...background('call_1', 'g'),
      result: JSON.stringify({ status: 'success', message: '已結束', dispatch_mode: 'in-process-sync' }),
    };
    renderWith([step], []);
    expect(screen.getByText('等它做完')).toBeInTheDocument();
  });

  it('群組：每一項用 <編號>#<序號> 對上，各自顯示還在跑', () => {
    const group: ToolStep = {
      id: 'call_g',
      tool: 'dispatch_subagent_group',
      args: { subtasks: [{ goal: '甲' }, { goal: '乙', task_id: 'two' }] },
      status: 'running',
    };
    renderWith([group], [running('call_g#2')]);
    const items = screen.getAllByRole('listitem');
    expect(within(items[0]).getByText('sub1')).toBeInTheDocument();
    expect(within(items[0]).queryByText('還在跑')).not.toBeInTheDocument();
    expect(within(items[1]).getByText('two')).toBeInTheDocument();
    expect(within(items[1]).getByText('還在跑')).toBeInTheDocument();
    expect(screen.getByText('等全部做完')).toBeInTheDocument();
  });

  it('沒有執行或派不出去的不畫卡片', () => {
    renderWith([
      { ...background('call_1', 'g'), status: 'error', blocked: true, result: '{"status":"error","error_class":"permission_denied","message":"no"}' },
      { ...background('call_2', 'g'), status: 'error', result: '{"status":"error","error_class":"validation_error","message":"bad"}' },
      { ...background('call_3', 'g'), status: 'success' },
    ], []);
    expect(screen.getAllByRole('group', { name: '子代理' })).toHaveLength(1);
  });

  it('代號是數字照樣寫（和後端一樣轉成文字）；只有空白當成沒給', () => {
    const group: ToolStep = {
      id: 'call_g',
      tool: 'dispatch_subagent_group',
      args: { subtasks: [{ goal: '甲', task_id: 7 }, { goal: '乙', task_id: '  ' }, { goal: '丙', task_id: ' docs ' }] },
      status: 'running',
    };
    renderWith([group, { ...background('call_1', 'g'), args: { goal: 'g', task_id: 3 } }], []);
    const items = screen.getAllByRole('listitem');
    expect(within(items[0]).getByText('7')).toBeInTheDocument();
    expect(within(items[1]).getByText('sub2')).toBeInTheDocument();
    expect(within(items[2]).getByText('docs')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();
  });

  it('其他工具沒有卡片；參數壞掉也不出錯', () => {
    renderWith([
      { id: 'c1', tool: 'read', args: { goal: 'x' }, status: 'success' },
      { id: 'c2', tool: 'dispatch_subagent', args: { goal: 3 }, status: 'running' },
      { id: 'c3', tool: 'dispatch_subagent_group', args: { subtasks: 'x' }, status: 'running' },
    ], []);
    expect(screen.getAllByRole('group', { name: '子代理' })).toHaveLength(2);
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);
  });
});

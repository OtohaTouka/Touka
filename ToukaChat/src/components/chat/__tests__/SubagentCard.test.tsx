import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import type { ToolStep } from '@/lib/tree_history';
import type { RunningSubagentActivity } from '@/lib/types';
import { RunningSubagentsContext, SubagentSessionContext } from '../RunningSubagentsContext';
import { ToolStepTracker } from '../ToolStepTracker';

vi.mock('../SubagentSteps', () => ({
  SubagentSteps: (props: object) => <div data-testid="steps">{JSON.stringify(props)}</div>,
}));

const running = (callId: string, sessionId = 's1', waiting = false): RunningSubagentActivity => ({
  call_id: callId, session_id: sessionId, label: 'subagent', goal_preview: null, started_at: 1, waiting,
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

  it('還沒輪到的寫「排隊中」、不寫「還在跑」；輪到之前步驟先收著，但一直讀（ADR-0386）', () => {
    const view = (waiting: boolean) => (
      <SubagentSessionContext.Provider value="s1">
        <RunningSubagentsContext.Provider value={[running('call_1', 's1', waiting)]}>
          <ToolStepTracker steps={[background('call_1', '看 a.py')]} />
        </RunningSubagentsContext.Provider>
      </SubagentSessionContext.Provider>
    );
    const { rerender } = render(view(true));
    const steps = () => JSON.parse(screen.getByTestId('steps').textContent ?? '');
    expect(screen.getByText('排隊中')).toBeInTheDocument();
    expect(screen.queryByText('還在跑')).not.toBeInTheDocument();
    expect(steps()).toMatchObject({ running: false, dispatching: true });
    rerender(view(false));
    expect(screen.getByText('還在跑')).toBeInTheDocument();
    expect(screen.queryByText('排隊中')).not.toBeInTheDocument();
    expect(steps()).toMatchObject({ running: true, dispatching: false });
  });

  it('舊後端的清單沒有 waiting：當成在跑，不寫排隊中', () => {
    const { waiting: _missing, ...old } = running('call_1');
    renderWith([background('call_1', '看 a.py')], [old as RunningSubagentActivity]);
    expect(screen.getByText('還在跑')).toBeInTheDocument();
    expect(screen.queryByText('排隊中')).not.toBeInTheDocument();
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

  it('每個子代理下面都有自己的步驟（ADR-0359）：帶對話、編號、還在不在跑與派工完成的時間', () => {
    const group: ToolStep = {
      id: 'call_g', tool: 'dispatch_subagent_group', args: { subtasks: [{ goal: '甲' }, { goal: '乙' }] },
      status: 'success', finishedAt: 9,
    };
    render(
      <SubagentSessionContext.Provider value="s1">
        <RunningSubagentsContext.Provider value={[running('call_g#2')]}>
          <ToolStepTracker steps={[group]} />
        </RunningSubagentsContext.Provider>
      </SubagentSessionContext.Provider>,
    );
    expect(screen.getAllByTestId('steps').map(node => JSON.parse(node.textContent ?? ''))).toEqual([
      { sessionId: 's1', callId: 'call_g#1', label: 'sub1', running: false, dispatching: false, dispatchedAt: 9 },
      { sessionId: 's1', callId: 'call_g#2', label: 'sub2', running: true, dispatching: false, dispatchedAt: 9 },
    ]);
  });

  it('派工還在跑：告訴步驟區塊，排隊的才不會寫成沒有紀錄；還在等核准的沒有步驟', () => {
    const step: ToolStep = { id: 'c', tool: 'dispatch_subagent', args: { goal: 'g' }, status: 'running' };
    const view = (status: ToolStep['status']) => (
      <SubagentSessionContext.Provider value="s1"><ToolStepTracker steps={[{ ...step, status }]} /></SubagentSessionContext.Provider>
    );
    const { rerender } = render(view('running'));
    expect(JSON.parse(screen.getByTestId('steps').textContent ?? '')).toMatchObject({ dispatching: true });
    rerender(view('awaiting_approval'));
    expect(screen.queryByTestId('steps')).not.toBeInTheDocument();
  });

  it('Touka 重開時正在派工（結果不明）：不再當成還在派出，打開也不一直重讀（ADR-0364）', () => {
    const step: ToolStep = { id: 'c', tool: 'dispatch_subagent', args: { goal: 'g' }, status: 'running', resultUnknown: true };
    render(<SubagentSessionContext.Provider value="s1"><ToolStepTracker steps={[step]} /></SubagentSessionContext.Provider>);
    expect(JSON.parse(screen.getByTestId('steps').textContent ?? '')).toMatchObject({ dispatching: false, running: false });
  });

  it('不在訊息列表裡（不知道是哪一段對話）就沒有步驟', () => {
    renderWith([background('call_1', 'g')], []);
    expect(screen.queryByTestId('steps')).not.toBeInTheDocument();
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
      // 核准卡隨 Touka 重開結束（ADR-0364）：沒有派出去
      { ...background('call_4', 'g'), status: 'awaiting_approval', result: undefined, notRun: true },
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

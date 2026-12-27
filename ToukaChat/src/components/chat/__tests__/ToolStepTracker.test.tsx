import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { ToolStepTracker } from '../ToolStepTracker';
import { ToolStep } from '@/lib/tree_history';

describe('ToolStepTracker — P2b live output', () => {
  it('lets a still-running step with streamed output expand to show it', () => {
    const steps: ToolStep[] = [
      { id: 't1', tool: 'bash', args: { command: 'ls' }, status: 'running', result: 'live-line-1\n' },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    // 折疊時尚未顯示輸出
    expect(screen.queryByText(/live-line-1/)).not.toBeInTheDocument();
    // 執行中（running）仍可展開（canExpand = !!result）
    const header = container.querySelector('.cursor-pointer') as HTMLElement;
    expect(header).toBeTruthy();
    fireEvent.click(header);
    expect(screen.getByText(/live-line-1/)).toBeInTheDocument();
  });

  it('keeps a running step without output non-expandable', () => {
    const steps: ToolStep[] = [
      { id: 't2', tool: 'bash', args: {}, status: 'running' },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(container.querySelector('.cursor-pointer')).toBeNull();
  });

  it('does not spin for a step cut off by a Touka restart (ADR-0364)', () => {
    const steps: ToolStep[] = [
      { id: 't3', tool: 'bash', args: {}, status: 'running', resultUnknown: true },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(container.querySelector('.animate-spin')).toBeNull();
    expect(screen.getByText(/結果不明/)).toBeInTheDocument();
    expect(screen.queryByText(/正在調用/)).not.toBeInTheDocument();
  });

  it('shows a card that a Touka restart ended as not run, not as a card still waiting (ADR-0364)', () => {
    const steps: ToolStep[] = [
      { id: 't4', tool: 'write', args: { path: 'a.md' }, status: 'awaiting_approval', notRun: true },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(screen.getByText(/沒有執行/)).toBeInTheDocument();
    expect(screen.queryByText(/等待審批/)).not.toBeInTheDocument();
    expect(container.querySelector('.animate-pulse')).toBeNull();
    expect(container.querySelector('.text-status-warning')).toBeNull();
  });

  it.each([['notRun', true], ['還在等', false]])('外掛的表單：%s時能不能按', (_kind, notRun) => {
    render(<ToolStepTracker steps={[{
      id: 'f1', tool: 'srv__ask', args: null, status: 'awaiting_approval', ...(notRun && { notRun: true }),
      interaction: { execId: 'f1', kind: 'elicitation_form', message: '選一個', schema: {} },
    }]} />);
    expect(screen.queryAllByRole('button', { name: /送出並繼續|拒絕|取消/ })).toHaveLength(notRun ? 0 : 3);
  });

  // 審查指出：上一則的步驟沒有核准資料，核准卡本來就不會出現，擋不住「沒有執行卻還畫核准卡」。
  // 這裡帶上畫面自己的核准資料（execId、倒數）：步驟一旦標成沒有執行，就不能再出現能按的卡。
  it('never shows a clickable approval card for a step a restart ended, even with approval data (ADR-0364)', () => {
    const steps: ToolStep[] = [{
      id: 't5', tool: 'write', args: { path: 'a.md' }, status: 'awaiting_approval', notRun: true,
      approval: { execId: 'e1', timeout: 300 },
    }];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(screen.getByText(/沒有執行/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /批准/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /拒絕/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/等待審批/)).not.toBeInTheDocument();
    expect(container.querySelector('.animate-pulse')).toBeNull();
  });

  // 後端合併的節點真正會有的樣子：核准只存結果（ToolStepCollector），拒絕後、結果回來前重開。
  it('keeps the decided badge of a step a restart ended after its approval was rejected (ADR-0364)', () => {
    const steps: ToolStep[] = [{
      id: 't6', tool: 'write', args: { path: 'a.md' }, status: 'awaiting_approval', notRun: true,
      approval: { decision: 'rejected' },
    }];
    render(<ToolStepTracker steps={steps} />);
    expect(screen.getByText(/沒有執行/)).toBeInTheDocument();
    expect(screen.getByText(/已拒絕/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /批准/ })).not.toBeInTheDocument();
  });

  it('renders nothing for empty steps', () => {
    const { container } = render(<ToolStepTracker steps={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('ToolStepTracker — steps the backend saved (ADR-0319 PR 2)', () => {
  // 心跳、SNS、分頁關掉時由後端存的步驟：核准只存結果，沒有 execId 等可按的欄位
  it('shows a decided approval as a badge without buttons', () => {
    const steps: ToolStep[] = [{
      id: 'b1', tool: 'execute_command', args: { command: 'rm' }, status: 'error', result: '拒絕',
      errorClass: 'permission_denied', approval: { decision: 'rejected' },
    }];
    render(<ToolStepTracker steps={steps} />);
    expect(screen.getByText(/已拒絕/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /批准/ })).not.toBeInTheDocument();
  });

  it('shows a step left waiting for approval without an approval card', () => {
    const steps: ToolStep[] = [{ id: 'b2', tool: 'write', args: { path: 'x' }, status: 'awaiting_approval' }];
    render(<ToolStepTracker steps={steps} />);
    expect(screen.getByText(/write/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /批准/ })).not.toBeInTheDocument();
  });
});

describe('ToolStepTracker — P3 structured card', () => {
  it('shows permission_denied as warning (拒絕黃) + human message, not raw JSON', () => {
    const steps: ToolStep[] = [
      {
        id: 'd1', tool: 'execute_command', args: {}, status: 'error',
        result: '{"error_class":"permission_denied","message":"Blocked by policy","suggestion":"use file verbs"}',
      },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(container.querySelector('.text-status-warning')).toBeTruthy();
    fireEvent.click(container.querySelector('.cursor-pointer') as HTMLElement);
    expect(screen.getByText(/Blocked by policy/)).toBeInTheDocument();
    expect(screen.getByText(/use file verbs/)).toBeInTheDocument();
    expect(screen.queryByText(/error_class/)).not.toBeInTheDocument(); // 模型面 JSON 不外顯
  });

  it('shows a structured error (non-denied) message in red, not raw JSON', () => {
    const steps: ToolStep[] = [
      {
        id: 'e1', tool: 'write', args: {}, status: 'error',
        result: '{"error_class":"validation_error","message":"missing scope"}',
      },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    expect(container.querySelector('.text-status-error')).toBeTruthy();
    fireEvent.click(container.querySelector('.cursor-pointer') as HTMLElement);
    expect(screen.getByText(/missing scope/)).toBeInTheDocument();
    expect(screen.queryByText(/validation_error/)).not.toBeInTheDocument();
  });

  it('shows structured success preview (回最終狀態、省重讀)', () => {
    const steps: ToolStep[] = [
      {
        id: 's1', tool: 'edit', args: {}, status: 'success',
        result: '{"ok":true,"message":"Edited foo.py","preview":"> 10| changed line"}',
      },
    ];
    const { container } = render(<ToolStepTracker steps={steps} />);
    fireEvent.click(container.querySelector('.cursor-pointer') as HTMLElement);
    expect(screen.getByText(/Edited foo\.py/)).toBeInTheDocument();
    expect(screen.getByText(/changed line/)).toBeInTheDocument();
  });
});

describe('ToolStepTracker — chat-readability A2', () => {
  it('labels a step that never ran and still lets you read why', () => {
    const steps: ToolStep[] = [{
      id: 'c9', tool: 'no_such_tool', args: null, status: 'error', blocked: true,
      result: '{"error_class": "permission_denied", "message": "沒有這個工具", "suggestion": "換一個"}',
      errorClass: 'permission_denied',
    }];
    render(<ToolStepTracker steps={steps} />);
    const row = screen.getByRole('button');
    expect(row).toHaveTextContent('沒有執行：no_such_tool');
    fireEvent.click(row);
    expect(screen.getByText('沒有這個工具')).toBeInTheDocument();
  });

  it('shows the matching note on the row, in words, and skips timing it already shows', () => {
    const steps: ToolStep[] = [
      { id: 'c9', tool: 'write', args: {}, status: 'error', blocked: true, result: '{}' },
      { id: 'c1', tool: 'read', args: {}, status: 'success', result: 'ok', finishedAt: 1796176801000 },
      { id: 'c2', tool: 'read', args: {}, status: 'success', result: 'ok' },
    ];
    const notes = new Map([
      ['c9', [{ kind: 'hook_denied' as const, params: { tool: 'write', call_id: 'c9' } }]],
      ['c1', [{ kind: 'tool_finished' as const, params: { tool: 'read', time: '舊格式', call_id: 'c1' } }]],
      ['c2', [{ kind: 'tool_finished' as const, params: { tool: 'read', time: '十點', call_id: 'c2' } }]],
    ]);
    render(<ToolStepTracker steps={steps} notes={notes} />);
    expect(screen.getByText('hook 拒絕：write')).toBeInTheDocument();
    expect(screen.queryByText('read 完成：舊格式')).not.toBeInTheDocument();
    expect(screen.getByText('read 完成：十點')).toBeInTheDocument();
  });

  it('keeps a timing note that names another tool, so a reused id does not hide the second tool', () => {
    const steps: ToolStep[] = [
      { id: 'gcall_1', tool: 'read', args: {}, status: 'success', result: 'ok', finishedAt: 1796176801000 },
    ];
    const notes = new Map([['gcall_1', [
      { kind: 'tool_finished' as const, params: { tool: 'read', time: '一', call_id: 'gcall_1' } },
      { kind: 'tool_finished' as const, params: { tool: 'write', time: '二', call_id: 'gcall_1' } },
    ]]]);
    render(<ToolStepTracker steps={steps} notes={notes} />);
    expect(screen.queryByText('read 完成：一')).not.toBeInTheDocument();
    expect(screen.getByText('write 完成：二')).toBeInTheDocument();
  });

  it('shows when a step finished and how long it took', () => {
    const steps: ToolStep[] = [
      { id: 'c1', tool: 'read', args: {}, status: 'success', result: 'ok', finishedAt: 1796176801000, durationMs: 12 },
      { id: 'c2', tool: 'read', args: {}, status: 'success', result: 'ok', finishedAt: 1796176809000, durationMs: 2345 },
      { id: 'c3', tool: 'read', args: {}, status: 'success', result: 'ok' },
    ];
    render(<ToolStepTracker steps={steps} />);
    const rows = screen.getAllByRole('button');
    expect(rows[0]).toHaveTextContent(/10:00:01.*12 毫秒/);
    expect(rows[1]).toHaveTextContent(/10:00:09.*2\.3 秒/);
    expect(rows[2].textContent).not.toMatch(/毫秒|秒/);
  });
});

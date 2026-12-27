import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { InterruptedRunsNotice } from '../InterruptedRunsNotice';
import { InterruptedRun } from '@/hooks/useSystemMonitoring';
import * as connections from '@/lib/connections';
import { errorMsg } from '@/lib/error_handler';
import { toast } from 'sonner';

vi.mock('@/lib/connections');

describe('InterruptedRunsNotice', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(connections, 'getActiveProxyUrl').mockReturnValue('http://localhost:8000');
    vi.spyOn(connections, 'fetchTouka').mockResolvedValue({ ok: true } as Response);
  });

  it('renders a warning with the count and agents when there are interrupted runs', () => {
    const runs: InterruptedRun[] = [
      { session_id: 's1', agent: 'Alice', total: 5 },
      { session_id: 's2', agent: 'Bob', total: 2 },
    ];
    render(<InterruptedRunsNotice runs={runs} />);
    expect(screen.getByTestId('interrupted-runs-notice')).toBeInTheDocument();
    expect(screen.getByText(/2 件沒做完/)).toBeInTheDocument();
    expect(screen.getByText('Alice')).toBeInTheDocument();
  });

  it('falls back to session_id and hides the button when agent is missing', () => {
    const runs: InterruptedRun[] = [{ session_id: 'sess-xyz', total: 1 }];
    render(<InterruptedRunsNotice runs={runs} />);
    expect(screen.getByText('sess-xyz')).toBeInTheDocument();
    // 缺 agent → 無法重新觸發，不顯示按鈕
    expect(screen.queryByRole('button', { name: /重新觸發/ })).not.toBeInTheDocument();
  });

  it('renders nothing when there are no interrupted runs', () => {
    const { container } = render(<InterruptedRunsNotice runs={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('posts to the retrigger endpoint and removes the run on success', async () => {
    const successSpy = vi.spyOn(toast, 'success').mockImplementation((() => '') as never);
    const runs: InterruptedRun[] = [{ session_id: 's1', agent: 'Alice', total: 5 }];
    render(<InterruptedRunsNotice runs={runs} />);

    fireEvent.click(screen.getByRole('button', { name: /重新觸發/ }));

    await waitFor(() => {
      expect(connections.fetchTouka).toHaveBeenCalledWith(
        'http://localhost:8000',
        '/v1/heartbeat/retrigger',
        expect.objectContaining({ method: 'POST' }),
      );
    });
    // 送出的 body 含 agent_id 與 session_id
    const body = JSON.parse(
      (vi.mocked(connections.fetchTouka).mock.calls[0][2] as RequestInit).body as string,
    );
    expect(body).toEqual({ agent_id: 'Alice', session_id: 's1' });
    expect(successSpy).toHaveBeenCalled();
    // 成功後該筆自畫面移除 → 整個通知消失
    await waitFor(() => {
      expect(screen.queryByTestId('interrupted-runs-notice')).not.toBeInTheDocument();
    });
  });

  it('舊家不能重跑：提示舊家的說明，不是連線錯誤（ADR-0306）', async () => {
    const errorSpy = vi.spyOn(toast, 'error').mockImplementation((() => '') as never);
    vi.spyOn(connections, 'fetchTouka').mockResolvedValue(
      new Response(JSON.stringify({ detail: { code: 'SESSION_OLD_HOME_READ_ONLY' } }), { status: 409 }),
    );
    render(<InterruptedRunsNotice runs={[{ session_id: 's1', agent: 'Alice', total: 5 }]} />);
    fireEvent.click(screen.getByRole('button', { name: /重新觸發/ }));
    await waitFor(() => expect(errorSpy).toHaveBeenCalledWith(errorMsg('SESSION_OLD_HOME_READ_ONLY')));
  });

  it('shows an error toast when retrigger fails', async () => {
    const errorSpy = vi.spyOn(toast, 'error').mockImplementation((() => '') as never);
    vi.spyOn(connections, 'fetchTouka').mockResolvedValue({ ok: false } as Response);
    const runs: InterruptedRun[] = [{ session_id: 's1', agent: 'Alice', total: 5 }];
    render(<InterruptedRunsNotice runs={runs} />);

    fireEvent.click(screen.getByRole('button', { name: /重新觸發/ }));

    await waitFor(() => {
      expect(errorSpy).toHaveBeenCalled();
    });
    // 失敗 → 該筆仍在
    expect(screen.getByTestId('interrupted-runs-notice')).toBeInTheDocument();
  });

  // A2（ADR-0367）：網頁那一輪沒有「重新觸發」，改成打開那段對話
  it('offers to open the chat for an interrupted web turn instead of re-triggering it', () => {
    const onOpenSession = vi.fn();
    render(<InterruptedRunsNotice runs={[{ kind: 'turn', session_id: 't1', agent: 'Alice' }]} onOpenSession={onOpenSession} />);
    expect(screen.getByText(/網頁對話做到一半/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /重新觸發/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /開啟對話/ }));
    expect(onOpenSession).toHaveBeenCalledWith('t1');
    expect(connections.fetchTouka).not.toHaveBeenCalled();
  });

  it('keeps a heartbeat run and a web turn of the same chat apart', async () => {
    const runs: InterruptedRun[] = [
      { kind: 'heartbeat', session_id: 's1', agent: 'Alice', total: 2 },
      { kind: 'turn', session_id: 's1', agent: 'Alice' },
    ];
    render(<InterruptedRunsNotice runs={runs} onOpenSession={vi.fn()} />);
    expect(screen.getByText(/2 件沒做完/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /重新觸發/ }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /重新觸發/ })).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: /開啟對話/ })).toBeInTheDocument();
  });
});

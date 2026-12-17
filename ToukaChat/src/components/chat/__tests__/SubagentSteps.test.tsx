/** 子代理卡片裡的步驟（ADR-0359 PR 3）：開合、各種狀態的說法、只能看、完整輸出按開才讀。 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import type { SubagentRunView } from '@/lib/chat/subagentRun';
import type { ToolStep } from '@/lib/tree_history';
import { loadSubagentOutput, useSubagentRun, type SubagentRunState } from '@/hooks/useSubagentRun';
import { KeepToolGroupOpenContext } from '../RunningSubagentsContext';
import { SubagentSteps } from '../SubagentSteps';

vi.mock('@/hooks/useSubagentRun', () => ({ useSubagentRun: vi.fn(), loadSubagentOutput: vi.fn() }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

const STEP: ToolStep = { id: 's1', tool: 'read', args: { path: 'a.txt' }, status: 'success', result: '讀到的內容' };
const VIEW: SubagentRunView = {
  state: 'finished', outcome: 'done', startedAt: 1_000, steps: [STEP], stepsDropped: 0,
  notes: new Map(), otherNotes: [], outputChars: 0,
};
const answer = (view: Partial<SubagentRunView> | null, failed = false) =>
  vi.mocked(useSubagentRun).mockReturnValue({ view: view && { ...VIEW, ...view }, failed } satisfies SubagentRunState);
const props = { sessionId: 's1', callId: 'call_1', label: 'docs', running: false };
const toggle = () => screen.getByRole('button', { name: /^子代理做了什麼/ });
const opened = (extra: Partial<Parameters<typeof SubagentSteps>[0]> = {}) => {
  render(<SubagentSteps {...props} {...extra} />);
  if (toggle().getAttribute('aria-expanded') === 'false') fireEvent.click(toggle());
};

beforeEach(() => {
  vi.mocked(loadSubagentOutput).mockReset();
  answer({});
});

describe('開合', () => {
  it('還在跑時自己打開，跑完自己收起', () => {
    const { rerender } = render(<SubagentSteps {...props} running />);
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(useSubagentRun).toHaveBeenLastCalledWith('s1', 'call_1', true, true);
    rerender(<SubagentSteps {...props} />);
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(useSubagentRun).toHaveBeenLastCalledWith('s1', 'call_1', false, false);
  });

  it('使用者按過就照使用者的', () => {
    const { rerender } = render(<SubagentSteps {...props} running />);
    fireEvent.click(toggle());
    fireEvent.click(toggle());
    rerender(<SubagentSteps {...props} />);
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
  });

  it('在裡面按開了什麼也算：子代理結束時不收起來，也叫工具組別收', () => {
    const keepOpen = vi.fn();
    const view = (running: boolean) => (
      <KeepToolGroupOpenContext.Provider value={keepOpen}><SubagentSteps {...props} running={running} /></KeepToolGroupOpenContext.Provider>
    );
    const { rerender } = render(view(true));
    expect(keepOpen).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /read/ }));
    expect(keepOpen).toHaveBeenCalled();
    rerender(view(false));
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('讀到的內容')).toBeInTheDocument();
  });

  it('自己把步驟收起來，不會讓工具組一直開著', () => {
    const keepOpen = vi.fn();
    render(<KeepToolGroupOpenContext.Provider value={keepOpen}><SubagentSteps {...props} running /></KeepToolGroupOpenContext.Provider>);
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(keepOpen).not.toHaveBeenCalled();
    fireEvent.click(toggle());
    expect(keepOpen).toHaveBeenCalledOnce();
  });

  it('報讀器的按鈕名稱帶代號', () => {
    answer({ outputChars: 3 });
    opened();
    expect(toggle()).toHaveAccessibleName('子代理做了什麼（1 步）：docs');
    expect(screen.getByRole('button', { name: '完整輸出（3 字）：docs' })).toBeInTheDocument();
  });

  it('收起來之後，還在跑時記下的步數不寫（不再讀，會過時）；跑完的照寫', () => {
    answer({ state: 'running', outcome: null });
    const { rerender } = render(<SubagentSteps {...props} running />);
    expect(toggle()).toHaveTextContent('（1 步）');
    fireEvent.click(toggle());
    expect(toggle()).toHaveTextContent(/^子代理做了什麼$/);
    answer({});
    rerender(<SubagentSteps {...props} />);
    expect(toggle()).toHaveTextContent('（1 步）');
  });
});

describe('內容', () => {
  it('步驟、步數（含沒記下的）、太多沒記、結果種類', () => {
    answer({ stepsDropped: 4, outcome: 'failed' });
    opened();
    expect(toggle()).toHaveTextContent('子代理做了什麼（5 步）');
    expect(screen.getByText('另有 4 步太多沒有記下')).toBeInTheDocument();
    expect(screen.getByText('結果：失敗')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /read/ }));
    expect(screen.getByText('讀到的內容')).toBeInTheDocument();
  });

  it.each([['done', '完成'], ['partial', '部分完成或未確認'], ['cancelled', '已取消']] as const)('結果種類 %s', (outcome, words) => {
    answer({ outcome });
    opened();
    expect(screen.getByText(`結果：${words}`)).toBeInTheDocument();
  });

  it('沒有執行的步驟寫原因，也寫整段的提示；沒有審批卡與表單', () => {
    answer({
      steps: [{ ...STEP, status: 'error', blocked: true, result: undefined, approval: { execId: 'e', decision: 'rejected' },
        interaction: { execId: 'e', kind: 'elicitation_form', message: '填一下', schema: {} } }],
      notes: new Map([['s1', [{ kind: 'tool_blocked', params: { tool: 'read', call_id: 's1' } }]]]),
      otherNotes: [{ kind: 'refusal', params: { detail: '不行' } }],
    });
    opened();
    expect(screen.getByText(/沒有執行/)).toBeInTheDocument();
    expect(screen.getByRole('list')).toHaveTextContent('read');
    expect(screen.getByText(/不行/)).toBeInTheDocument();
    expect(screen.queryByText('填一下')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /核准|批准|拒絕/ })).not.toBeInTheDocument();
  });

  it.each(['running', 'awaiting_approval'] as const)('子代理結束了、步驟還停在 %s：寫沒有做完，不再轉圈', (status) => {
    const step: ToolStep = { ...STEP, status, result: undefined };
    answer({ steps: [step], outcome: 'cancelled' });
    const { container, unmount } = render(<SubagentSteps {...props} />);
    fireEvent.click(toggle());
    expect(screen.getByText('沒有做完')).toBeInTheDocument();
    expect(container.querySelector('.animate-spin, .animate-pulse')).toBeNull();
    unmount();

    answer({ steps: [step], state: 'running', outcome: null }); // 還在跑的照樣轉圈
    const live = render(<SubagentSteps {...props} running />);
    expect(screen.queryByText('沒有做完')).not.toBeInTheDocument();
    expect(live.container.querySelector('.animate-spin, .animate-pulse')).not.toBeNull();
  });

  it.each([
    ['讀取中', null, false, false, '讀取中…'],
    ['讀不到', null, true, false, '讀不到，會自動再試'],
    ['剛派出去', { state: 'none' }, false, true, '還沒有紀錄：輪到它才開始記，這一輪如果中斷了就不會有'],
    ['沒有紀錄', { state: 'none' }, false, false, /沒有這個子代理的紀錄/],
    ['沒用工具', { steps: [] }, false, false, '沒有用工具'],
    ['還沒用到工具', { steps: [], state: 'running', outcome: null }, false, true, '還沒有用到工具'],
  ] as const)('%s', (_name, view, failed, running, words) => {
    answer(view as Partial<SubagentRunView> | null, failed);
    opened({ running });
    expect(screen.getByText(words)).toBeInTheDocument();
  });

  it('群組裡排隊的：工作狀態還沒有它，派工那一步還沒結束，寫還沒開始', () => {
    answer({ state: 'none' });
    opened({ dispatching: true });
    expect(useSubagentRun).toHaveBeenLastCalledWith('s1', 'call_1', true, true); // 一直讀，輪到它才看得到
    expect(screen.getByText('還沒有紀錄：輪到它才開始記，這一輪如果中斷了就不會有')).toBeInTheDocument();
  });

  it('沒有步驟時標題不寫 0 步', () => {
    answer({ steps: [] });
    opened();
    expect(toggle()).toHaveTextContent(/^子代理做了什麼$/);
  });

  it('有紀錄但最近一次讀不到：步驟留著，另外寫讀不到', () => {
    answer({}, true);
    opened();
    expect(screen.getByRole('button', { name: /read/ })).toBeInTheDocument();
    expect(screen.getByText('讀不到，會自動再試')).toBeInTheDocument();
  });

  it('紀錄比派工晚很多才開始：是同編號的新派工，不拿它的步驟來充數', () => {
    answer({ startedAt: 1_000_000 });
    opened({ dispatchedAt: 1_000_000 - 60_001 });
    expect(screen.getByText('這筆紀錄被同編號的新派工蓋掉了')).toBeInTheDocument();
    expect(toggle()).toHaveTextContent(/^子代理做了什麼$/);
    expect(screen.queryByRole('button', { name: /read/ })).not.toBeInTheDocument();
  });

  it('背景派工晚一點點開始是正常的', () => {
    answer({ startedAt: 1_000_000 });
    opened({ dispatchedAt: 1_000_000 - 60_000 });
    expect(screen.getByRole('button', { name: /read/ })).toBeInTheDocument();
  });
});

describe('完整輸出', () => {
  const button = () => screen.getByRole('button', { name: /^完整輸出（12 字）/ });

  it('按開才讀，再開不重讀；太長寫明', async () => {
    answer({ outputChars: 12 });
    vi.mocked(loadSubagentOutput).mockResolvedValue({ state: 'finished', text: '第一行\n第二行', total_chars: 12, cut: true });
    opened();
    expect(loadSubagentOutput).not.toHaveBeenCalled();
    fireEvent.click(button());
    expect(await screen.findByText(/第一行/)).toHaveClass('whitespace-pre-wrap');
    expect(screen.getByText('太長，中間沒有全部保存')).toBeInTheDocument();
    fireEvent.click(button());
    fireEvent.click(button());
    expect(loadSubagentOutput).toHaveBeenCalledExactlyOnceWith('s1', 'call_1');
  });

  it('按開時紀錄剛好過期：說明沒有紀錄，不是空白', async () => {
    answer({ outputChars: 12 });
    vi.mocked(loadSubagentOutput).mockResolvedValue({ state: 'none', text: '', total_chars: 0, cut: false });
    opened();
    fireEvent.click(button());
    expect(await screen.findByText(/沒有這個子代理的紀錄/)).toBeInTheDocument();
  });

  it('讀的期間換了帳號：不會一直寫讀取中', async () => {
    answer({ outputChars: 12 });
    vi.mocked(loadSubagentOutput).mockResolvedValue(null);
    opened();
    fireEvent.click(button());
    expect(await screen.findByText('讀不到，收起再打開會再讀一次')).toBeInTheDocument();
  });

  it('讀不到寫明，再開一次重讀', async () => {
    answer({ outputChars: 12 });
    vi.mocked(loadSubagentOutput).mockRejectedValueOnce(new Error('x'))
      .mockResolvedValueOnce({ state: 'finished', text: '全文', total_chars: 12, cut: false });
    opened();
    fireEvent.click(button());
    const area = button().parentElement as HTMLElement;
    expect(await within(area).findByText('讀不到，收起再打開會再讀一次')).toBeInTheDocument();
    fireEvent.click(button());
    fireEvent.click(button());
    expect(await within(area).findByText('全文')).toBeInTheDocument();
  });

  it('還沒有輸出就沒有按鈕', () => {
    opened();
    expect(screen.queryByRole('button', { name: /完整輸出/ })).not.toBeInTheDocument();
  });
});

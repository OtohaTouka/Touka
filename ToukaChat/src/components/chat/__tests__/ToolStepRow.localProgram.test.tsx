/** ADR-0353 PR 7b：在使用者電腦上跑程式的那一列——在等小幫手、隔離在哪個資料夾、為什麼沒有跑。 */
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@/lib/i18n';
import type { ToolStep } from '@/lib/tree_history';
import { ToolStepRow } from '../ToolStepRow';

const run = (extra: Partial<ToolStep> = {}): ToolStep => ({
  id: 'a', tool: 'local_terminal', args: { action: 'run', folder: 'Game', command: 'x' }, status: 'running', ...extra,
});
const refused = (reason: string, tool = 'local_terminal') =>
  run({ tool, status: 'error', result: JSON.stringify({ error_class: 'permission_denied', message: 'English', reason }) });

describe('ToolStepRow：在使用者電腦上跑的程式', () => {
  it('在等小幫手：說要到小幫手按，不說正在調用', () => {
    const { container } = render(<ToolStepRow step={run({ waitingAtHelper: true })} />);
    expect(screen.getByText('等你到小幫手按：local_terminal')).toBeInTheDocument();
    expect(screen.queryByText(/正在調用/)).toBeNull();
    expect(container.querySelector('.animate-spin')).toBeNull();
    expect(container.querySelector('svg.text-status-warning')).not.toBeNull(); // 圖示也是等人，不是執行中
  });

  it('沒在等：照舊；Touka 重開後的寫結果不明', () => {
    const { rerender } = render(<ToolStepRow step={run()} />);
    expect(screen.getByText('正在調用：local_terminal')).toBeInTheDocument();
    rerender(<ToolStepRow step={run({ waitingAtHelper: true, resultUnknown: true })} />);
    expect(screen.getByText('結果不明：local_terminal')).toBeInTheDocument();
  });

  it('寫隔離在哪個資料夾，看不見的字元標出來', () => {
    const { rerender } = render(<ToolStepRow step={run()} />);
    expect(screen.getByText('你的電腦・隔離在「Game」')).toBeInTheDocument();
    rerender(<ToolStepRow step={run({ args: { action: 'run', folder: 'Ga\u202eme' } })} />);
    expect(screen.getByText(/隔離在/).textContent).not.toContain('\u202e');
  });

  it.each([
    ['看結果', run({ args: { action: 'result', run: 'r', folder: 'Game' } })],
    ['沒寫資料夾', run({ args: { action: 'run', folder: '' } })],
    ['別的工具', run({ tool: 'bash' })],
    ['開始前就被擋下', run({ blocked: true, status: 'error' })],
    ['參數不是物件', run({ args: null })],
    ['沒有跑', refused('something_new')],
    ['沒有這個資料夾', run({ status: 'error', result: JSON.stringify({ error_class: 'not_found', message: 'English' }) })],
  ])('%s：不寫資料夾', (_name, step) => {
    render(<ToolStepRow step={step} />);
    expect(screen.queryByText(/隔離在/)).toBeNull();
  });

  it('真的跑了但失敗：資料夾照樣寫', () => {
    render(<ToolStepRow step={run({ status: 'error', result: '❌ Run r ended with exit code 3.' })} />);
    expect(screen.getByText(/隔離在「Game」/)).toBeDefined();
  });

  it.each([
    ['presence_lapsed', /超過 1 小時沒有操作/],
    ['no_lease', /沒有可以用的租約/],
    ['run_no_lease', /沒有可以用的租約/],
    ['run_other_lease', '租約換過了，所以沒有跑。請靈魂再跑一次。'],
    ['run_paused', /沒有可以用的租約/],
    ['old_helper', /小幫手版本太舊/],
    ['no_folder', /還沒有可以跑程式的資料夾/],
    ['shared_soul', /這個靈魂還有別的擁有者/],
    ['folder_not_chosen', /按「選靈魂」/],
    ['folder_taken', /從那個資料夾拿掉了/],
    ['folder_unclear', /剛好查不到/],
    ['network_unclear', /現在可能已經可以上網了.*請靈魂再送一次/],
    ['folder_paused', /原因寫在小幫手主視窗/],
    ['folders_unknown', /小幫手還沒說開放了哪些資料夾/],
    ['run_rejected', '你在小幫手按了拒絕，沒有跑。'],
    ['run_no_answer', '時間到了，沒有人在小幫手按，沒有跑。'],
  ])('不用按開就看得到為什麼沒有跑（%s）', (reason, text) => {
    render(<ToolStepRow step={refused(reason)} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it('不認得的代碼、別的工具：不多說，按開看原本的說明', () => {
    const { container, rerender } = render(<ToolStepRow step={refused('something_new')} />);
    expect(container.querySelector('p')).toBeNull();
    rerender(<ToolStepRow step={refused('constructor')} />);
    expect(container.querySelector('p')).toBeNull();
    rerender(<ToolStepRow step={refused('presence_lapsed', 'write')} />);
    expect(container.querySelector('p')).toBeNull();
  });
});

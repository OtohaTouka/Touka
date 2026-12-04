/**
 * diff 對話框（ADR-0341 PR 2）：每一行當純文字、不可印的字跳脫；隱藏、二進位、太大只說原因；
 * 看過之後又改過要提示；讀不了時照原因說明。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { DiffViewer } from '../DiffViewer';

const fetchGitDiff = vi.fn();
vi.mock('@/hooks/useProjectGit', () => ({ fetchGitDiff: (...args: unknown[]) => fetchGitDiff(...args) }));

const ok = (data: Record<string, unknown>) => ({ ok: true, data: { path: 'a.txt', status: 'modified', ...data } });

describe('DiffViewer', () => {
  beforeEach(() => fetchGitDiff.mockReset());

  it('沒有路徑時關著、不讀', () => {
    render(<DiffViewer projectId="p" path={null} onClose={() => {}} />);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fetchGitDiff).not.toHaveBeenCalled();
  });

  it('顯示行數與每一行；控制字元與改變方向的字寫成跳脫碼，不當 HTML', async () => {
    fetchGitDiff.mockResolvedValueOnce(ok({
      additions: 1, deletions: 1,
      lines: ['@@ -1 +1 @@', '-old', '+<b>new</b>\u202Eexe', ' same'],
    }));
    render(<DiffViewer projectId="p" path={'evil\u001b.txt'} onClose={() => {}} />);
    await screen.findByText('+<b>new</b>\\u202eexe');
    expect(fetchGitDiff).toHaveBeenCalledWith('p', 'evil\u001b.txt', { base: undefined, expect: undefined });
    expect(screen.getByRole('heading', { name: 'evil\\u001b.txt' })).toBeInTheDocument();
    expect(screen.getByText('+1')).toBeInTheDocument();
    expect(screen.getByText('−1')).toBeInTheDocument();
    expect(document.querySelector('b')).toBeNull();
    // 上下裁切（疊在一起的組合字元不蓋到別行）；左右不裁（長行捲得到行尾，實際驗證量寬度）
    expect(screen.getByText('-old').className).toContain('overflow-y-clip');
    // 標題與 diff 區不縮：內容太多時由對話框自己捲（不然長檔名被截、diff 區被壓扁；實際驗證量高度）
    expect(screen.getByRole('heading').className).toContain('shrink-0');
    const body = screen.getByText('-old').closest('pre')?.parentElement;
    expect(body?.className).toContain('shrink-0');
    expect(body?.className).not.toContain('min-h-0');
  });

  it.each([
    [{ hidden: true }, 'git.diff.hidden'],
    [{ binary: true }, 'git.diff.binary'],
    [{ too_large: true }, 'git.diff.too_large'],
    [{ changed_since: true, lines: [' x'] }, 'git.diff.changed_since'],
  ])('%j → 說明', async (data, key) => {
    fetchGitDiff.mockResolvedValueOnce(ok(data));
    render(<DiffViewer projectId="p" path="a.txt" onClose={() => {}} />);
    expect(await screen.findByText(i18n.t(key))).toBeInTheDocument();
  });

  it.each([
    [{ ok: false, busy: true }, 'error.project.git_busy'],
    [{ ok: false, busy: false, code: 'PROJECT_GIT_UNSUPPORTED', state: 'too_large', reason: 'git_zone' }, 'git.state.git_zone'],
    [{ ok: false, busy: false, code: 'VALIDATION_ERROR', reason: 'path' }, 'git.diff.not_available'],
    [{ ok: false, busy: false }, 'git.diff.failed'],
  ])('讀不了 %j → 說明', async (result, key) => {
    fetchGitDiff.mockResolvedValueOnce(result);
    render(<DiffViewer projectId="p" path="a.txt" onClose={() => {}} />);
    expect((await screen.findByRole('alert')).textContent).toBe(i18n.t(key));
  });

  it('CRLF 的檔：行尾的 CR 不顯示，另外說一次；tab 照樣顯示', async () => {
    fetchGitDiff.mockResolvedValueOnce(ok({ lines: ['+a\tb\r', '-c\r'] }));
    render(<DiffViewer projectId="p" path="a.txt" onClose={() => {}} />);
    expect(await screen.findByText(i18n.t('git.diff.crlf'))).toBeInTheDocument();
    expect(document.querySelector('pre')?.textContent).toBe('+a\tb-c');
  });

  it('很快換檔：舊檔慢回來的結果不會蓋掉新檔', async () => {
    let release: (value: unknown) => void = () => {};
    fetchGitDiff.mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    fetchGitDiff.mockResolvedValueOnce(ok({ path: 'b.txt', lines: ['+new'] }));
    const view = render(<DiffViewer projectId="p" path="a.txt" onClose={() => {}} />);
    view.rerender(<DiffViewer projectId="p" path="b.txt" onClose={() => {}} />);
    expect(await screen.findByText('+new')).toBeInTheDocument();
    release(ok({ path: 'a.txt', lines: ['+old'] }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText('+old')).toBeNull();
  });

  it('和指定的 commit 比時帶 base 與 expect，說明寫短編號', async () => {
    fetchGitDiff.mockResolvedValueOnce(ok({}));
    const base = 'abcdef1234'.padEnd(40, '0');
    render(<DiffViewer projectId="p" path="a.txt" onClose={() => {}} base={base} expect={'f'.repeat(40)} />);
    await waitFor(() => expect(fetchGitDiff).toHaveBeenCalledWith('p', 'a.txt', { base, expect: 'f'.repeat(40) }));
    expect(screen.getByText(i18n.t('git.diff.against_commit', { commit: 'abcdef1' }))).toBeInTheDocument();
  });
});

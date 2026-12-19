/**
 * 專案的「給審查員的規則」（ADR-0340 E3）：讀、存、從 AGENTS.md 匯入的請求與失敗時帶回的錯誤碼。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { useProjectReviewerRules } from '../useProjectReviewerRules';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
}));

const VIEW = { rules: 'Never push.', can_edit: true, max_chars: 8000 };
const reply = (status: number, body: unknown) =>
  new Response(typeof body === 'string' ? body : JSON.stringify(body), { status });

async function mounted(projectId: string | null = 'proj 1') {
  const hook = renderHook(() => useProjectReviewerRules(projectId));
  await waitFor(() => expect(hook.result.current.isLoading).toBe(false));
  return hook;
}

describe('useProjectReviewerRules', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());

  it('讀專案的規則（專案編號經過編碼）', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, VIEW));
    const { result } = await mounted();
    await waitFor(() => expect(result.current.view).toEqual(VIEW));
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/projects/proj%201/reviewer-rules');
  });

  it('沒有專案就不送請求', async () => {
    const { result } = await mounted(null);
    expect(result.current.view).toBeNull();
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it('存：PUT 規則，成功後畫面上的規則跟著更新', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, VIEW));
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { status: 'success' }));
    const { result } = await mounted();
    await waitFor(() => expect(result.current.view).toEqual(VIEW));
    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.save('Never delete build/.');
    });
    expect(outcome).toEqual({ ok: true });
    const [, path, options] = vi.mocked(fetchTouka).mock.calls[1];
    expect(path).toBe('/v1/ui/projects/proj%201/reviewer-rules');
    expect(options).toMatchObject({ method: 'PUT', body: JSON.stringify({ rules: 'Never delete build/.' }) });
    expect(result.current.view?.rules).toBe('Never delete build/.');
  });

  it('存被拒絕 → 帶回錯誤碼，畫面上的規則不變', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, VIEW));
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED', id: 1102 } }),
    );
    const { result } = await mounted();
    await waitFor(() => expect(result.current.view).toEqual(VIEW));
    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.save('x');
    });
    expect(outcome).toEqual({ ok: false, code: 'AUTH_PERMISSION_DENIED' });
    expect(result.current.view?.rules).toBe('Never push.');
  });

  it('匯入：回檔案內容（不存）；沒有檔案時帶回錯誤碼', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, VIEW));
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(200, { text: '# rules', chars: 7, too_long: false, hidden_removed: 2 }),
    );
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(404, { detail: { code: 'PROJECT_RULES_FILE_MISSING', id: 1229 } }),
    );
    const { result } = await mounted();
    await waitFor(() => expect(result.current.view).toEqual(VIEW));
    let first: unknown;
    let second: unknown;
    await act(async () => {
      first = await result.current.importFromAgentsFile();
      second = await result.current.importFromAgentsFile();
    });
    expect(first).toEqual({ ok: true, text: '# rules', chars: 7, too_long: false, hidden_removed: 2 });
    expect(second).toEqual({ ok: false, code: 'PROJECT_RULES_FILE_MISSING' });
    expect(vi.mocked(fetchTouka).mock.calls[1][1]).toBe('/v1/ui/projects/proj%201/reviewer-rules/import');
    expect(vi.mocked(fetchTouka).mock.calls[1][2]).toBeUndefined();
    expect(result.current.view?.rules).toBe('Never push.');
  });
});

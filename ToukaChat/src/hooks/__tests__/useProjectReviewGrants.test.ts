/**
 * 專案的授權清單（ADR-0357）：讀與刪的請求；沒有權限時不顯示、讀不到時要說，舊的回應不蓋過新的。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { useProjectReviewGrants } from '../useProjectReviewGrants';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
}));
vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()),
  logSSOTError: vi.fn(),
}));

const grant = (id: string) => ({
  id, quote: `原話 ${id}`, scope_text: '範圍', session_only: false, source_session_id: 's1', created_at: 1,
});
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const list = (...ids: string[]) => reply(200, { grants: ids.map(grant) });
const ids = (grants: { id: string }[]) => grants.map((item) => item.id);

describe('useProjectReviewGrants', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset();
    vi.mocked(logSSOTError).mockReset();
  });

  it('讀這個專案的清單（專案編號經過編碼）', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(list('g1', 'g2'));
    const { result } = renderHook(() => useProjectReviewGrants('proj 1', 0));
    expect(result.current.ready).toBe(false); // 還沒讀過：不能當成沒有
    await waitFor(() => expect(ids(result.current.grants)).toEqual(['g1', 'g2']));
    expect(result.current.ready).toBe(true);
    expect(result.current.failed).toBe(false);
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/projects/proj%201/review-grants');
  });

  it('按重新整理 → 再讀一次', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(list()).mockResolvedValueOnce(list('g1'));
    const { result, rerender } = renderHook(({ n }) => useProjectReviewGrants('p1', n), { initialProps: { n: 0 } });
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(1));
    rerender({ n: 1 });
    await waitFor(() => expect(ids(result.current.grants)).toEqual(['g1']));
  });

  it('不是主人或管理員（403）→ 沒有清單，也不當成錯誤', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED', id: 1102 } }));
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await act(async () => {});
    expect(result.current).toMatchObject({ grants: [], ready: true, failed: false, denied: true });
    expect(logSSOTError).not.toHaveBeenCalled();
  });

  it.each([
    ['要先完成本人驗證', 403, 'AUTH_STEP_UP_REQUIRED'],
    ['還原還沒收尾', 409, 'SYSTEM_RESTORE_IN_PROGRESS'],
  ])('%s → 說原因，不悄悄當成沒有', async (_name, status, code) => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(status, { detail: { code, id: 1 } }));
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current).toMatchObject({ grants: [], failed: true, code }));
  });

  it.each([
    ['伺服器錯誤', () => Promise.resolve(reply(500, {}))],
    ['連不上', () => Promise.reject(new Error('offline'))],
  ])('讀不到（%s）→ 說讀不到，不當成沒有', async (_name, answer) => {
    vi.mocked(fetchTouka).mockImplementationOnce(answer);
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current.failed).toBe(true));
    expect(logSSOTError).toHaveBeenCalled();
  });

  it('刪一筆：DELETE 那一筆，馬上從清單拿掉', async () => {
    vi.mocked(fetchTouka)
      .mockResolvedValueOnce(list('g 1', 'g2'))
      .mockResolvedValueOnce(reply(200, { status: 'success' }))
      .mockReturnValueOnce(new Promise(() => {})); // 刪完再讀的那次還沒回來
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current.grants).toHaveLength(2));
    let outcome: unknown;
    await act(async () => { outcome = await result.current.remove('g 1'); });
    expect(outcome).toEqual({ ok: true });
    const [, path, options] = vi.mocked(fetchTouka).mock.calls[1];
    expect(path).toBe('/v1/ui/projects/p1/review-grants/g%201');
    expect(options).toMatchObject({ method: 'DELETE' });
    expect(ids(result.current.grants)).toEqual(['g2']);
  });

  it('那一筆已經不在（別的分頁刪了）→ 算刪掉了', async () => {
    vi.mocked(fetchTouka)
      .mockResolvedValueOnce(list('g1'))
      .mockResolvedValueOnce(reply(404, { detail: { code: 'SESSION_NOT_FOUND', id: 1207 } }))
      .mockReturnValueOnce(new Promise(() => {}));
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current.grants).toHaveLength(1));
    let outcome: unknown;
    await act(async () => { outcome = await result.current.remove('g1'); });
    expect(outcome).toEqual({ ok: true });
    expect(result.current.grants).toEqual([]);
  });

  it('刪不掉 → 帶回錯誤碼、那一筆還在、重讀一次', async () => {
    vi.mocked(fetchTouka)
      .mockResolvedValueOnce(list('g1'))
      .mockResolvedValueOnce(reply(409, { detail: { code: 'SYSTEM_RESTORE_IN_PROGRESS', id: 1414 } }))
      .mockResolvedValueOnce(list('g1'));
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current.grants).toHaveLength(1));
    let outcome: unknown;
    await act(async () => { outcome = await result.current.remove('g1'); });
    expect(outcome).toEqual({ ok: false, code: 'SYSTEM_RESTORE_IN_PROGRESS' });
    expect(ids(result.current.grants)).toEqual(['g1']);
    expect(fetchTouka).toHaveBeenCalledTimes(3);
  });

  it('刪除送不出去 → 失敗，清單照舊', async () => {
    vi.mocked(fetchTouka)
      .mockResolvedValueOnce(list('g1'))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(list('g1'));
    const { result } = renderHook(() => useProjectReviewGrants('p1', 0));
    await waitFor(() => expect(result.current.grants).toHaveLength(1));
    let outcome: unknown;
    await act(async () => { outcome = await result.current.remove('g1'); });
    expect(outcome).toEqual({ ok: false });
    expect(ids(result.current.grants)).toEqual(['g1']);
  });

  it('刪除之前送出的讀取晚到 → 不會把刪掉的放回來', async () => {
    let late: (value: Response) => void = () => {};
    vi.mocked(fetchTouka)
      .mockResolvedValueOnce(list('g1'))
      .mockReturnValueOnce(new Promise((resolve) => { late = resolve; }))
      .mockResolvedValueOnce(reply(200, { status: 'success' }))
      .mockResolvedValueOnce(list());
    const { result, rerender } = renderHook(({ n }) => useProjectReviewGrants('p1', n), { initialProps: { n: 0 } });
    await waitFor(() => expect(result.current.grants).toHaveLength(1));
    rerender({ n: 1 });
    await act(async () => { await result.current.remove('g1'); });
    await act(async () => { late(list('g1')); });
    expect(result.current.grants).toEqual([]);
  });
});

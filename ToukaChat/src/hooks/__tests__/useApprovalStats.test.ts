/**
 * ADR-0355：核准卡統計的資料層——成功、非管理員藏起來、讀不到顯示錯誤；統計頁沒開著不讀。
 */
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
vi.mock('@/lib/connections', () => ({
  fetchTouka: vi.fn(),
  getActiveProxyUrl: () => 'http://proxy.test',
}));
import { fetchTouka } from '@/lib/connections';
import { useApprovalStats } from '../useApprovalStats';

const fetchMock = vi.mocked(fetchTouka);
const reply = (status: number, body: unknown = {}): Response => {
  const make = (): Response =>
    ({ ok: status >= 200 && status < 300, status, json: async () => body, clone: make }) as unknown as Response;
  return make();
};
const denied = (code: string) => reply(403, { detail: { code } });

beforeEach(() => fetchMock.mockReset());

describe('useApprovalStats', () => {
  it('成功時回資料，帶上天數', async () => {
    fetchMock.mockResolvedValue(reply(200, { days: 30, cards_total: 2 }));
    const { result } = renderHook(() => useApprovalStats(true, 30));
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(fetchMock).toHaveBeenCalledWith('http://proxy.test', '/v1/stats/approvals?days=30');
  });

  it.each([
    ['401', () => reply(401)],
    ['403 不是管理員', () => denied('AUTH_ADMIN_REQUIRED')],
    ['403 沒有權限', () => denied('AUTH_PERMISSION_DENIED')],
    ['403 讀不出原因', () => reply(403)],
  ])('%s 時整塊藏起來', async (_name, make) => {
    fetchMock.mockResolvedValue(make());
    const { result } = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(result.current.status).toBe('hidden'));
  });

  it.each(['AUTH_STEP_UP_REQUIRED', 'AUTH_STEP_UP_ENROLL_FIRST'])('%s 不藏起來，帶著原因顯示錯誤', async (code) => {
    fetchMock.mockResolvedValue(denied(code));
    const { result } = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(result.current).toEqual({ status: 'error', code }));
  });

  it('503 或網路錯誤顯示錯誤', async () => {
    fetchMock.mockResolvedValueOnce(reply(503));
    const first = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(first.result.current.status).toBe('error'));
    fetchMock.mockRejectedValueOnce(new TypeError('network'));
    const second = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(second.result.current.status).toBe('error'));
  });

  it('換天數時舊資料留到新結果回來，不回到讀取中（不然整塊會閃掉）', async () => {
    fetchMock.mockResolvedValueOnce(reply(200, { days: 7, cards_total: 2 }));
    const { result, rerender } = renderHook(({ days }: { days: 7 | 30 }) => useApprovalStats(true, days), {
      initialProps: { days: 7 as 7 | 30 },
    });
    await waitFor(() => expect(result.current.status).toBe('ready'));
    fetchMock.mockReturnValueOnce(new Promise<Response>(() => undefined)); // 先不回來
    rerender({ days: 30 });
    expect(fetchMock).toHaveBeenLastCalledWith('http://proxy.test', '/v1/stats/approvals?days=30');
    expect(result.current).toMatchObject({ status: 'ready', data: { days: 7 } });
  });

  it('統計頁沒開著不讀', () => {
    renderHook(() => useApprovalStats(false, 7));
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

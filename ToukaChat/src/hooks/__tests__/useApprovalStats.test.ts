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
const reply = (status: number, body: unknown = {}) =>
  ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;

beforeEach(() => fetchMock.mockReset());

describe('useApprovalStats', () => {
  it('成功時回資料，帶上天數', async () => {
    fetchMock.mockResolvedValue(reply(200, { days: 30, cards_total: 2 }));
    const { result } = renderHook(() => useApprovalStats(true, 30));
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(fetchMock).toHaveBeenCalledWith('http://proxy.test', '/v1/stats/approvals?days=30');
  });

  it.each([401, 403])('%s 時整塊藏起來', async (status) => {
    fetchMock.mockResolvedValue(reply(status));
    const { result } = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(result.current.status).toBe('hidden'));
  });

  it('503 或網路錯誤顯示錯誤', async () => {
    fetchMock.mockResolvedValueOnce(reply(503));
    const first = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(first.result.current.status).toBe('error'));
    fetchMock.mockRejectedValueOnce(new TypeError('network'));
    const second = renderHook(() => useApprovalStats(true, 7));
    await waitFor(() => expect(second.result.current.status).toBe('error'));
  });

  it('統計頁沒開著不讀', () => {
    renderHook(() => useApprovalStats(false, 7));
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

/**
 * 專案的動作（hooks/useProjects）誠實回傳成敗。清單在 ProjectProvider，它的「永遠是陣列」不變式
 * 測試在 src/lib/providers/__tests__/ProjectProvider.list.test.tsx。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useProjects, type ProjectSaveResult } from '@/hooks/useProjects';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://x',
  fetchTouka: vi.fn(),
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(),
  getResponseErrorCode: vi.fn(async () => undefined),
  getResponseDetailString: vi.fn(async () => undefined),
}));

import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';

const mockFetch = fetchTouka as unknown as ReturnType<typeof vi.fn>;
const mockLog = logSSOTError as unknown as ReturnType<typeof vi.fn>;

describe('useProjects save/delete（修復 D：誠實回傳成敗）', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockLog.mockReset();
  });

  const draft = { id: 'p1', name: 'A', root_path: '/x', description: '' };

  it('saveProject：後端 403/422/500 → 回傳 ok: false（不再佯裝成功）', async () => {
    mockFetch.mockImplementation((_url: string, path: string) =>
      path === '/v1/ui/projects/save'
        ? Promise.resolve({ ok: false, status: 403, json: async () => ({ detail: {} }) })
        : Promise.resolve({ ok: true, status: 200, json: async () => [] }),
    );
    const { result } = renderHook(() => useProjects());
    let ret: ProjectSaveResult | undefined;
    await act(async () => {
      ret = await result.current.saveProject(draft);
    });
    expect(ret?.ok).toBe(false);
    expect(mockLog).toHaveBeenCalled();
  });

  it('saveProject：成功 → 回傳 ok: true', async () => {
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: async () => [] });
    const { result } = renderHook(() => useProjects());
    let ret: ProjectSaveResult | undefined;
    await act(async () => {
      ret = await result.current.saveProject(draft);
    });
    expect(ret).toMatchObject({ ok: true });
  });

  it('deleteProject：後端 403 → 不是 ok（不再佯裝成功）', async () => {
    mockFetch.mockImplementation((_url: string, path: string) =>
      path === '/v1/ui/projects/p1'
        ? Promise.resolve({ ok: false, status: 403 })
        : Promise.resolve({ ok: true, status: 200, json: async () => [] }),
    );
    const { result } = renderHook(() => useProjects());
    let ret: ProjectSaveResult | undefined;
    await act(async () => {
      ret = await result.current.deleteProject('p1');
    });
    expect(ret).toMatchObject({ ok: false });
  });

  it('deleteProject：成功 → ok', async () => {
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: async () => [] });
    const { result } = renderHook(() => useProjects());
    let ret: ProjectSaveResult | undefined;
    await act(async () => {
      ret = await result.current.deleteProject('p1');
    });
    expect(ret).toMatchObject({ ok: true });
  });
});

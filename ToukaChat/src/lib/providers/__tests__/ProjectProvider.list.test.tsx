/**
 * 專案清單只有 ProjectProvider 這一份（彩排第 1 點：專案頁和聊天那邊各存一份，新增的專案聊天看不到）。
 *
 * 不變式（原本在 hooks/useProjects，修復 C）：`projects` 永遠是陣列。後端對非 2xx 回的是合法 JSON
 * 錯誤物件（{detail:{...}}），直接放進去會讓 `projects.map` 在畫面上丟例外、整頁白屏。
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { ProjectProvider, useProjects } from '../ProjectProvider';

vi.mock('@/lib/connections', () => ({ getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn() }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

const mockFetch = vi.mocked(fetchTouka);
const mockLog = vi.mocked(logSSOTError);
const LIST = [{ id: 'proj-1', name: 'A', root_path: '/x', description: '', updatedAt: 1 }];

const reply = (status: number, body: unknown): Response =>
  ({ ok: status < 300, status, json: async () => body }) as unknown as Response;

const wrapper = ({ children }: { children: React.ReactNode }) => <ProjectProvider>{children}</ProjectProvider>;

async function mounted() {
  const view = renderHook(() => useProjects(), { wrapper });
  await waitFor(() => expect(view.result.current.isLoading).toBe(false));
  return view;
}

describe('ProjectProvider 的專案清單', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockLog.mockReset();
  });

  it('第一次讀完前是讀取中，讀完是那份清單、不記錯誤', async () => {
    let answer: (value: Response) => void = () => {};
    mockFetch.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    const { result } = renderHook(() => useProjects(), { wrapper });
    expect(result.current.isLoading).toBe(true);
    await act(async () => answer(reply(200, LIST)));
    expect(result.current.isLoading).toBe(false);
    expect(result.current.projects).toEqual(LIST);
    expect(mockLog).not.toHaveBeenCalled();
  });

  it('403 回錯誤物件：清單還是陣列，記下錯誤', async () => {
    mockFetch.mockResolvedValue(reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED' } }));
    const { result } = await mounted();
    expect(result.current.projects).toEqual([]);
    expect(mockLog).toHaveBeenCalled();
  });

  it('200 但不是陣列：收斂成空陣列', async () => {
    mockFetch.mockResolvedValue(reply(200, { detail: 'oops' }));
    const { result } = await mounted();
    expect(result.current.projects).toEqual([]);
  });

  it('重抓失敗：留著上一份，也不回到讀取中（畫面不閃）', async () => {
    mockFetch.mockResolvedValueOnce(reply(200, LIST));
    const { result } = await mounted();
    mockFetch.mockResolvedValueOnce(reply(500, { detail: 'err' }));
    await act(async () => { await result.current.refreshProjects(); });
    expect(result.current.projects).toEqual(LIST);
    expect(result.current.isLoading).toBe(false);
  });

  it('晚到的舊回應不蓋掉新的（連刪兩個專案）', async () => {
    mockFetch.mockResolvedValueOnce(reply(200, LIST));
    const { result } = await mounted();
    let late: (value: Response) => void = () => {};
    mockFetch.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    mockFetch.mockResolvedValueOnce(reply(200, []));
    await act(async () => {
      const first = result.current.refreshProjects();
      await result.current.refreshProjects();
      late(reply(200, LIST));
      await first;
    });
    expect(result.current.projects).toEqual([]);
  });

  it('後送的失敗：先送、晚到的成功照收', async () => {
    let late: (value: Response) => void = () => {};
    mockFetch.mockReturnValueOnce(new Promise((resolve) => { late = resolve; })); // 掛載時那次
    mockFetch.mockResolvedValueOnce(reply(500, { detail: 'err' }));
    const { result } = renderHook(() => useProjects(), { wrapper: ProjectProvider });
    await act(async () => { await result.current.refreshProjects(); });
    await act(async () => late(reply(200, LIST)));
    expect(result.current.projects).toEqual(LIST);
    expect(result.current.isLoading).toBe(false);
  });

  it('換身分時還在路上的舊讀取：不放上去，也不提早結束讀取中', async () => {
    let late: (value: Response) => void = () => {};
    mockFetch.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    const { result } = renderHook(() => useProjects(), { wrapper: ProjectProvider });
    mockFetch.mockReturnValueOnce(new Promise(() => {})); // 新身分的還沒回來
    await act(async () => { window.dispatchEvent(new Event('touka_auth_changed')); });
    await act(async () => late(reply(200, LIST)));
    expect(result.current.projects).toEqual([]);
    expect(result.current.isLoading).toBe(true);
  });

  it('登入狀態翻轉：前一個身分的清單馬上清掉，回到讀取中', async () => {
    mockFetch.mockResolvedValueOnce(reply(200, LIST));
    const { result } = await mounted();
    let answer: (value: Response) => void = () => {};
    mockFetch.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    await act(async () => { window.dispatchEvent(new Event('touka_auth_changed')); });
    expect(result.current.projects).toEqual([]);
    expect(result.current.isLoading).toBe(true);
    await act(async () => answer(reply(200, [{ ...LIST[0], id: 'proj-2' }])));
    expect(result.current.projects.map((p) => p.id)).toEqual(['proj-2']);
    expect(result.current.isLoading).toBe(false);
  });

  it('連線中斷：記下錯誤，清單還是陣列', async () => {
    mockFetch.mockRejectedValue(new Error('network down'));
    const { result } = await mounted();
    expect(result.current.projects).toEqual([]);
    expect(mockLog).toHaveBeenCalled();
  });
});

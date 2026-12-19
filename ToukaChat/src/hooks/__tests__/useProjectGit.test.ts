/**
 * 專案 git 畫面的資料（ADR-0341 PR 2）：網址、這個分頁的請求排成一條（換專案也排）、還沒開始的
 * 同一個網址共用、已經開始的不共用、卡住的請求逾時、忙碌時保留舊的結果、讀不了時帶回狀態與原因、
 * 回合結束時重讀。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import {
  GIT_REQUEST_TIMEOUT_MS, fetchGitDiff, useProjectGitHead, useProjectGitStatus, useTurnEndKey,
} from '../useProjectGit';

let isSending = false;

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ isSending }) }));

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const HEAD = { state: 'ok', branch: 'feature', detached: null, head: null, worktrees: [], push_to_main: false };
const STATUS = { ...HEAD, recent_commits: [], counts: {}, files: [], truncated: false, approximate: false, untracked_listed: true };
const BUSY = { detail: { code: 'PROJECT_GIT_BUSY', id: 1233 } };

describe('useProjectGit', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset();
    isSending = false;
  });

  it('頂列讀 /git/head（專案編號經過編碼）；沒有專案不送請求', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
    const { result } = renderHook(() => useProjectGitHead('proj 1', 0));
    await waitFor(() => expect(result.current).toEqual(HEAD));
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/projects/proj%201/git/head');
    renderHook(() => useProjectGitHead(null, 0));
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it('同一個網址同時要兩次、還沒開始時只送一次', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
    const first = renderHook(() => useProjectGitHead('p', 0));
    const second = renderHook(() => useProjectGitHead('p', 0));
    await waitFor(() => expect(first.result.current).toEqual(HEAD));
    await waitFor(() => expect(second.result.current).toEqual(HEAD));
    expect(fetchTouka).toHaveBeenCalledTimes(1);
  });

  it('同一個分頁的頂列與側欄排隊，一次一個（不同時佔兩個名額）', async () => {
    let release: (value: Response) => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, STATUS));
    const head = renderHook(() => useProjectGitHead('q', 0));
    const status = renderHook(() => useProjectGitStatus('q', 0));
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(fetchTouka).toHaveBeenCalledTimes(1); // 側欄等頂列讀完
    release(reply(200, HEAD));
    await waitFor(() => expect(status.result.current.status).toEqual(STATUS));
    expect(head.result.current).toEqual(HEAD);
    expect(fetchTouka).toHaveBeenCalledTimes(2);
  });

  it('換專案時新專案排在舊的後面（後端每個人同時一個讀取，不會撞到 429）', async () => {
    let release: (value: Response) => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    const other = { ...HEAD, branch: 'other' };
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, other));
    const a = renderHook(() => useProjectGitHead('qa', 0));
    const b = renderHook(() => useProjectGitHead('qb', 0));
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(fetchTouka).toHaveBeenCalledTimes(1); // B 等 A 讀完
    release(reply(200, HEAD));
    await waitFor(() => expect(b.result.current).toEqual(other));
    expect(a.result.current).toEqual(HEAD);
  });

  it('一個請求卡住時逾時當成讀不了（連不理會中止的等待也一樣），後面的請求照樣送出', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      let signal: AbortSignal | undefined;
      // 例如送出前在續期 token：那段等待不看 signal，只能不等它
      vi.mocked(fetchTouka).mockImplementationOnce((_proxy, _path, options) => {
        signal = options?.signal ?? undefined;
        return new Promise(() => {});
      });
      vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
      const stuck = renderHook(() => useProjectGitStatus('ta', 0));
      const next = renderHook(() => useProjectGitHead('tb', 0));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(GIT_REQUEST_TIMEOUT_MS);
      });
      expect(stuck.result.current.failed).toBe(true);
      expect(stuck.result.current.loading).toBe(false);
      expect(next.result.current).toEqual(HEAD);
      expect(signal?.aborted).toBe(true); // 真的送出去的請求也取消
    } finally {
      vi.useRealTimers();
    }
  });

  it('已經開始的讀取不共用：回合結束時再要一次，會在它之後重讀', async () => {
    let release: (value: Response) => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    const later = { ...STATUS, branch: 'after-turn' };
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, later));
    const { result, rerender } = renderHook(({ key }) => useProjectGitStatus('r', key), { initialProps: { key: 0 } });
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(1));
    rerender({ key: 1 }); // 回合結束：第一次讀取還沒回來
    release(reply(200, STATUS));
    await waitFor(() => expect(result.current.status).toEqual(later));
    expect(fetchTouka).toHaveBeenCalledTimes(2);
  });

  it('側欄：讀不了（權限、斷線）時說讀不了，不停在讀取中', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED' } }));
    const { result } = renderHook(() => useProjectGitStatus('s', 0));
    await waitFor(() => expect(result.current.failed).toBe(true));
    expect(result.current.loading).toBe(false);
    expect(result.current.busy).toBe(false);
    expect(result.current.status).toBeNull();
  });

  it('忙碌（429）時保留上一次的結果；其他失敗換成讀不了（頂列顯示問號）', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
    const { result, rerender } = renderHook(({ key }) => useProjectGitHead('p', key), { initialProps: { key: 0 } });
    await waitFor(() => expect(result.current).toEqual(HEAD));
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(429, BUSY));
    rerender({ key: 1 });
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(2));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0)); // 等 429 的結果真的回來
    });
    expect(result.current).toEqual(HEAD);
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED' } }));
    rerender({ key: 2 });
    await waitFor(() => expect(result.current?.state).toBe('unreadable'));
    expect(result.current?.branch).toBeNull();
  });

  it('頂列換專案：不顯示上一個專案的分支；新專案第一次讀就忙碌時是讀不了（顯示問號）', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
    const { result, rerender } = renderHook(({ id }) => useProjectGitHead(id, 0), { initialProps: { id: 'a' } });
    await waitFor(() => expect(result.current).toEqual(HEAD));
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(429, BUSY));
    rerender({ id: 'b' });
    expect(result.current).toBeNull();
    await waitFor(() => expect(fetchTouka).toHaveBeenCalledTimes(2));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(result.current?.state).toBe('unreadable');
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, HEAD));
    rerender({ id: 'a' });
    expect(result.current).toBeNull(); // 只記最後一個專案的結果
    await waitFor(() => expect(result.current).toEqual(HEAD));
    expect(fetchTouka).toHaveBeenCalledTimes(3);
  });

  it('側欄：忙碌時說忙碌、保留舊的；按重新整理再讀', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, STATUS));
    const { result } = renderHook(() => useProjectGitStatus('p', 0));
    await waitFor(() => expect(result.current.status).toEqual(STATUS));
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/projects/p/git');
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(429, BUSY));
    act(() => result.current.refresh());
    await waitFor(() => expect(result.current.busy).toBe(true));
    expect(result.current.status).toEqual(STATUS);
    expect(result.current.loading).toBe(false);
  });

  it('側欄：換專案時先清掉別的專案的結果', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, STATUS));
    const { result, rerender } = renderHook(({ id }) => useProjectGitStatus(id, 0), { initialProps: { id: 'a' } });
    await waitFor(() => expect(result.current.status).toEqual(STATUS));
    let release: (value: Response) => void = () => {};
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    rerender({ id: 'b' });
    expect(result.current.status).toBeNull();
    release(reply(200, STATUS)); // 不留著沒結束的請求（佇列是整個模組共用的）
    await waitFor(() => expect(result.current.status).toEqual(STATUS));
  });

  it('diff：帶路徑、base、expect；讀不了時帶回狀態與原因', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(409, { detail: { code: 'PROJECT_GIT_UNSUPPORTED', state: 'too_large', reason: 'git_zone' } }),
    );
    const found = await fetchGitDiff('p', 'src/a b.js', { base: 'a'.repeat(40), expect: 'b'.repeat(40) });
    expect(found).toEqual({
      ok: false, busy: false, code: 'PROJECT_GIT_UNSUPPORTED', state: 'too_large', reason: 'git_zone',
    });
    const url = new URL(vi.mocked(fetchTouka).mock.calls[0][1] as string, 'http://x');
    expect(url.pathname).toBe('/v1/ui/projects/p/git/diff');
    expect(Object.fromEntries(url.searchParams)).toEqual({ path: 'src/a b.js', base: 'a'.repeat(40), expect: 'b'.repeat(40) });
  });

  it('斷線時回失敗、不丟例外，下一次照樣能再讀', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new Error('offline'));
    expect(await fetchGitDiff('p', 'a.txt')).toEqual({ ok: false, busy: false });
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { path: 'a.txt', status: 'modified' }));
    expect(await fetchGitDiff('p', 'a.txt')).toMatchObject({ ok: true });
  });

  it('回合結束（送出中 → 沒在送）時鍵加一', () => {
    const { result, rerender } = renderHook(() => useTurnEndKey());
    expect(result.current).toBe(0);
    isSending = true;
    rerender();
    expect(result.current).toBe(0);
    isSending = false;
    rerender();
    expect(result.current).toBe(1);
  });
});

/**
 * 任務清單的讀取（ADR-0343 PR 4）：打哪個入口、什麼時候重讀、換帳號後回來的舊回應丟掉、讀不到留舊的。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import { applyTaskListEvent, clearTaskLists, useTaskLists } from '@/lib/chat/taskListStore';
import type { TaskListSummary } from '@/lib/types';
import { loadTaskList, useTaskList, useTaskListSync } from '../useTaskList';

const scope = vi.hoisted(() => ({ current: { id: 1 } as object | null, active: true }));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
  captureRequestScope: () => scope.current,
  // 和真的一樣：沒登入（null）永遠不算目前的
  isRequestScopeCurrent: (s: unknown) => scope.active && s !== null && s === scope.current,
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn() }));

const VIEW = {
  goal: 'full', status: 'DOING', updated_at: 2, removed_count: 0, final_verdict: null, removed_tasks: [],
  tasks: [{
    id: 't1', description: 'first', status: 'DOING', reason: null, dependencies: [], review_required: false,
    review_status: null, verification_cmd: null, test_log: null, blocker_detail: null,
    artifact_ref: null, artifact_refs: [],
  }],
};
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const entry = (sessionId: string) => useTaskLists.getState().lists[sessionId];
const event: TaskListSummary = {
  goal: 'event', status: 'DOING', updated_at: 1, removed_count: 0,
  tasks: [{ id: 't1', description: 'first', status: 'DOING', reason: null }],
};

describe('loadTaskList', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset();
    vi.mocked(logSSOTError).mockReset();
    scope.current = { id: 1 };
    scope.active = true;
    clearTaskLists();
  });

  it('讀這段對話的入口（編號經過編碼、帶 request scope），存成完整版', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { board: VIEW }));
    await loadTaskList('s 1');
    const [proxy, path, options] = vi.mocked(fetchTouka).mock.calls[0];
    expect([proxy, path]).toEqual(['http://proxy.test', '/v1/ui/sessions/s%201/task-list']);
    expect(options?.requestScope).toBe(scope.current);
    expect(entry('s 1')).toMatchObject({ loading: false, failed: false, view: VIEW, summary: VIEW });
  });

  it('沒有清單：board 是 null', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { board: null }));
    await loadTaskList('s1');
    expect(entry('s1')).toMatchObject({ summary: null, view: null, loading: false });
  });

  it('讀不到：留著舊的、標讀不到、記錯', async () => {
    applyTaskListEvent('s1', event);
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(500, {}));
    await loadTaskList('s1');
    expect(entry('s1')).toMatchObject({ failed: true, loading: false, summary: event });
    expect(logSSOTError).toHaveBeenCalled();
  });

  it('斷線也一樣留著舊的', async () => {
    applyTaskListEvent('s1', event);
    vi.mocked(fetchTouka).mockRejectedValueOnce(new TypeError('network'));
    await loadTaskList('s1');
    expect(entry('s1')).toMatchObject({ failed: true, summary: event });
  });

  it('讀的期間換了帳號或後端：回來的結果不寫', async () => {
    vi.mocked(fetchTouka).mockImplementationOnce(async () => {
      scope.active = false;
      return reply(200, { board: VIEW });
    });
    await loadTaskList('s1');
    expect(entry('s1')?.view ?? null).toBeNull();
  });

  it('解析回應的期間才換了帳號：回來的結果不寫', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => { scope.active = false; return { board: VIEW }; },
    } as unknown as Response);
    await loadTaskList('s1');
    expect(entry('s1')?.view ?? null).toBeNull();
  });

  it('換了帳號之後才斷線：不記錯、不標讀不到', async () => {
    applyTaskListEvent('s1', event);
    vi.mocked(fetchTouka).mockImplementationOnce(async () => {
      scope.active = false;
      throw new TypeError('network');
    });
    await loadTaskList('s1');
    expect(logSSOTError).not.toHaveBeenCalled();
    expect(entry('s1').failed).toBe(false);
  });

  it('同時只跑一個讀取；期間又要讀的（例如 50 則事件）併成跑完後的一次', async () => {
    let release!: (value: Response) => void;
    vi.mocked(fetchTouka).mockImplementationOnce(() => new Promise<Response>((done) => { release = done; }));
    vi.mocked(fetchTouka).mockResolvedValue(reply(200, { board: VIEW }));
    const first = loadTaskList('s1');
    for (let i = 0; i < 50; i++) {
      applyTaskListEvent('s1', { ...event, updated_at: 10 + i });
      void loadTaskList('s1');
    }
    expect(fetchTouka).toHaveBeenCalledTimes(1);
    release(reply(200, { board: VIEW }));
    await first;
    expect(fetchTouka).toHaveBeenCalledTimes(2);
  });

  it('第二次讀取等第一次回來才送：結果照順序寫，完整版不倒退', async () => {
    let releaseFirst!: (value: Response) => void;
    vi.mocked(fetchTouka).mockImplementationOnce(() => new Promise<Response>((done) => { releaseFirst = done; }));
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { board: { ...VIEW, goal: 'second', updated_at: 9 } }));
    const first = loadTaskList('s1');
    void loadTaskList('s1');
    expect(fetchTouka).toHaveBeenCalledTimes(1);
    releaseFirst(reply(200, { board: { ...VIEW, goal: 'first', updated_at: 2 } }));
    await first;
    expect(entry('s1').view?.goal).toBe('second');
  });

  it('讀取期間有事件、讀到 null、原本沒有完整版：再讀一次，不停在讀取中', async () => {
    vi.mocked(fetchTouka).mockImplementationOnce(async () => {
      applyTaskListEvent('s1', event);
      void loadTaskList('s1'); // 右欄看到新事件時會再要一次
      return reply(200, { board: null });
    });
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { board: VIEW }));
    await loadTaskList('s1');
    expect(entry('s1')).toMatchObject({ loading: false, view: VIEW });
  });

  it('讀取掛住：逾時後標讀不到、解開佇列，之後的讀取會真的送出', async () => {
    const timer = new AbortController();
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(timer.signal);
    try {
      vi.mocked(fetchTouka).mockImplementationOnce((_proxy, _path, options) => new Promise<Response>((_done, fail) => {
        options?.signal?.addEventListener('abort', () => fail(options.signal?.reason));
      }));
      vi.mocked(fetchTouka).mockResolvedValue(reply(200, { board: VIEW }));
      void loadTaskList('hung'); // 自己的對話編號：舊程式會讓這一格一直卡在 reading 裡
      expect(entry('hung').loading).toBe(true);
      expect(vi.mocked(fetchTouka).mock.calls[0][2]?.signal).toBe(timer.signal);
      expect(timeout).toHaveBeenCalledWith(expect.any(Number));
      expect(timeout.mock.calls[0][0]).toBeGreaterThan(0);
      timer.abort(new DOMException('timed out', 'TimeoutError'));
      await waitFor(() => expect(entry('hung')).toMatchObject({ loading: false, failed: true }));
      expect(logSSOTError).toHaveBeenCalled();
      await loadTaskList('hung');
      expect(fetchTouka).toHaveBeenCalledTimes(2);
      expect(entry('hung')).toMatchObject({ loading: false, failed: false, view: VIEW });
    } finally {
      timeout.mockRestore();
    }
  });

  it('沒登入（沒有 request scope）：不標讀取中，也不送', async () => {
    scope.current = null;
    vi.mocked(fetchTouka).mockRejectedValueOnce(new DOMException('Session request scope changed', 'AbortError'));
    await loadTaskList('s1');
    expect(entry('s1')?.loading ?? false).toBe(false);
    expect(logSSOTError).not.toHaveBeenCalled();
  });
});

describe('useTaskListSync', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset();
    vi.mocked(fetchTouka).mockImplementation(async () => reply(200, { board: VIEW }));
    // 測試順序是亂的：上一組「沒登入」那題把 scope.current 設成 null，這裡也要放回
    scope.current = { id: 1 };
    scope.active = true;
    clearTaskLists();
  });

  const paths = () => vi.mocked(fetchTouka).mock.calls.map((call) => call[1]);

  it('掛上時讀、換對話時讀；沒有對話不讀', async () => {
    const { rerender } = renderHook(
      ({ id }: { id: string }) => useTaskListSync(id, false, 'r1'),
      { initialProps: { id: '' } },
    );
    expect(fetchTouka).not.toHaveBeenCalled();
    rerender({ id: 's1' });
    await waitFor(() => expect(paths()).toEqual(['/v1/ui/sessions/s1/task-list']));
    rerender({ id: 's2' });
    await waitFor(() => expect(paths()).toHaveLength(2));
    expect(paths()[1]).toBe('/v1/ui/sessions/s2/task-list');
  });

  it('串流結束時重讀（開始時不讀）', async () => {
    const { rerender } = renderHook(
      ({ sending }: { sending: boolean }) => useTaskListSync('s1', sending, 'r1'),
      { initialProps: { sending: false } },
    );
    await waitFor(() => expect(paths()).toHaveLength(1));
    rerender({ sending: true });
    await act(async () => {});
    expect(paths()).toHaveLength(1);
    rerender({ sending: false });
    await waitFor(() => expect(paths()).toHaveLength(2));
  });

  it('對話重新讀取（revision 變了）時重讀', async () => {
    const { rerender } = renderHook(
      ({ revision }: { revision?: string }) => useTaskListSync('s1', false, revision),
      { initialProps: { revision: 'r1' as string | undefined } },
    );
    await waitFor(() => expect(paths()).toHaveLength(1));
    rerender({ revision: 'r2' });
    await waitFor(() => expect(paths()).toHaveLength(2));
  });
});

describe('useTaskList', () => {
  beforeEach(() => clearTaskLists());

  it('只看這段對話的那張', () => {
    applyTaskListEvent('other', event);
    const { result } = renderHook(() => useTaskList('s1'));
    expect(result.current).toBeUndefined();
    act(() => applyTaskListEvent('s1', event));
    expect(result.current?.summary).toEqual(event);
  });
});

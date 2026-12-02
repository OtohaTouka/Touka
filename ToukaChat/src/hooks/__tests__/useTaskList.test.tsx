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

const scope = vi.hoisted(() => ({ current: { id: 1 } as object, active: true }));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
  captureRequestScope: () => scope.current,
  isRequestScopeCurrent: (s: unknown) => scope.active && s === scope.current,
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
});

describe('useTaskListSync', () => {
  beforeEach(() => {
    vi.mocked(fetchTouka).mockReset();
    vi.mocked(fetchTouka).mockImplementation(async () => reply(200, { board: VIEW }));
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

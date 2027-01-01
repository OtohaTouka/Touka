/**
 * 他的記憶頁（ADR-0403）：讀一整頁、收起來、放回。讀不到不能變成「沒有記」；晚到的舊結果不蓋掉新的；
 * 沒收到回應時不說「什麼都沒有改」，先看現在是什麼樣子。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import type { SoulNotes } from '@/lib/types';
import { useSoulNotes } from '../useSoulNotes';

vi.mock('@/lib/connections', () => ({ getActiveProxyUrl: () => 'http://proxy.test', fetchTouka: vi.fn() }));
vi.mock('@/lib/error_handler', async (original) => ({
  ...(await original<typeof import('@/lib/error_handler')>()), logSSOTError: vi.fn(),
}));

const PATH = '/v1/ui/soul-notes';
const page = (away: boolean, text = '晨跑都在河濱公園'): SoulNotes => ({
  in_view_on: false, in_view_text: '',
  notes: [{
    id: 'fact_a', ids: ['fact_a'], title: '', away,
    parts: [{ id: 'fact_a', text, origin: 'he_said', at: 1, state: away ? 'away_by_him' : 'counts', joined: null }],
  }],
});
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const error = (status: number, code: string) => reply(status, { detail: { code, id: 1 } });
const asked = () => vi.mocked(fetchTouka).mock.calls.map(([, path, init]) => [init?.method ?? 'GET', path]);

/** 照順序回這幾個，打開這一頁。 */
async function opened(...answers: (Response | Error)[]) {
  for (const answer of answers) {
    if (answer instanceof Error) vi.mocked(fetchTouka).mockRejectedValueOnce(answer);
    else vi.mocked(fetchTouka).mockResolvedValueOnce(answer);
  }
  const { result } = renderHook(() => useSoulNotes('Tou ka'));
  await act(async () => {});
  return result;
}

describe('useSoulNotes', () => {
  beforeEach(() => { vi.mocked(fetchTouka).mockReset(); });

  it('讀這個靈魂的整頁（編號經過編碼）；還沒讀到時不是空的一頁', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, page(false)));
    const { result } = renderHook(() => useSoulNotes('Tou ka'));
    expect(result.current).toMatchObject({ page: null, failed: false });
    await waitFor(() => expect(result.current.page).toEqual(page(false)));
    expect(asked()).toEqual([['GET', `${PATH}/Tou%20ka`]]);
  });

  it.each([
    ['記憶庫壞了', error(500, 'PERSISTENCE_ERROR'), 'PERSISTENCE_ERROR'],
    ['不是他的靈魂', error(403, 'AUTH_PERMISSION_DENIED'), 'AUTH_PERMISSION_DENIED'],
    ['連不上', new Error('offline'), undefined],
  ])('讀不到（%s）→ 說讀不到，不是空的一頁；再試一次讀得到', async (_name, answer, code) => {
    const result = await opened(answer, reply(200, page(false)));
    expect(result.current).toMatchObject({ page: null, failed: true });
    expect(result.current.code).toBe(code);
    await act(async () => { await result.current.retry(); });
    expect(result.current).toMatchObject({ page: page(false), failed: false });
  });

  it('晚到的舊結果不蓋掉新的', async () => {
    let late!: (answer: Response) => void;
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { late = resolve; }))
      .mockResolvedValueOnce(reply(200, page(false, '新的')));
    const { result } = renderHook(() => useSoulNotes('Tou ka'));
    await act(async () => { await result.current.retry(); });
    await act(async () => { late(reply(200, page(false, '舊的'))); });
    expect(result.current.page).toEqual(page(false, '新的'));
  });

  it('收起來：送那一件的編號和動作，用回來的整頁換掉，記得剛按的是哪一件', async () => {
    const result = await opened(reply(200, page(false)), reply(200, page(true)));
    await act(async () => { await result.current.act('fact_a', 'put_away'); });
    expect(asked()[1]).toEqual(['POST', `${PATH}/Tou%20ka/fact_a`]);
    expect(vi.mocked(fetchTouka).mock.calls[1][2]?.body).toBe('{"action":"put_away"}');
    expect(result.current).toMatchObject({ page: page(true), busy: null, pressed: { id: 'fact_a' } });
    expect(result.current.pressed?.wrong).toBeUndefined();
    expect(asked()).toHaveLength(2);
  });

  it('還在做的時候再按：不送第二次', async () => {
    let done!: (answer: Response) => void;
    const result = await opened(reply(200, page(false)));
    vi.mocked(fetchTouka).mockReturnValueOnce(new Promise((resolve) => { done = resolve; }));
    act(() => { void result.current.act('fact_a', 'put_away'); });
    expect(result.current.busy).toBe('fact_a');
    await act(async () => { await result.current.act('fact_b', 'put_away'); });
    expect(asked()).toHaveLength(2);
    await act(async () => { done(reply(200, page(true))); });
    expect(result.current.busy).toBeNull();
  });

  it('這一件已經不一樣了（404）→ 重讀整頁，說清單變了', async () => {
    const now = { ...page(false), notes: [] };
    const result = await opened(reply(200, page(false)), error(404, 'RESOURCE_NOT_FOUND'), reply(200, now));
    await act(async () => { await result.current.act('fact_a', 'put_away'); });
    expect(asked().map(([method]) => method)).toEqual(['GET', 'POST', 'GET']);
    expect(result.current).toMatchObject({ page: now, pressed: { id: 'fact_a', wrong: 'changed_meanwhile' } });
  });

  it('沒做成 → 說沒做成和原因，那一件還在', async () => {
    const result = await opened(reply(200, page(false)), error(409, 'SYSTEM_RESTORE_IN_PROGRESS'), reply(200, page(false)));
    await act(async () => { await result.current.act('fact_a', 'put_away'); });
    expect(result.current).toMatchObject({
      page: page(false), pressed: { wrong: 'act_failed', code: 'SYSTEM_RESTORE_IN_PROGRESS' },
    });
  });

  it.each([
    ['沒收到回應', new Error('offline')],
    ['做完了、整頁讀不出來', error(500, 'PERSISTENCE_ERROR')],
  ])('%s，其實收好了 → 照現在的樣子，不說沒做成', async (_name, answer) => {
    const result = await opened(reply(200, page(false)), answer, reply(200, page(true)));
    await act(async () => { await result.current.act('fact_a', 'put_away'); });
    expect(result.current).toMatchObject({ page: page(true), pressed: { id: 'fact_a' } });
    expect(result.current.pressed?.wrong).toBeUndefined();
  });

  it('沒做成、也重讀不到 → 讀不到，不留著舊的清單', async () => {
    const result = await opened(reply(200, page(false)), new Error('offline'), error(500, 'PERSISTENCE_ERROR'));
    await act(async () => { await result.current.act('fact_a', 'put_away'); });
    expect(result.current).toMatchObject({ page: null, failed: true });
  });
});

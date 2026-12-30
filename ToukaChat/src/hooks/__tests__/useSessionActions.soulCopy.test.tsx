/**
 * 按「刪除對話」先問伺服器靈魂那裡有沒有第二份：沒有照舊再按一次，有就等選單關掉才開視窗。
 */
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SoulCopyDialog } from '@/components/sidebar/left/SoulCopyDialog';
import type { SoulCopyView } from '@/lib/types';
import { useSessionActions } from '../useSessionActions';

const mocks = vi.hoisted(() => ({ deleteSession: vi.fn(), findSoulCopy: vi.fn() }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({
    ...mocks, updateSessionTitle: vi.fn(),
    sessions: [{ id: 'a', title: '去年的旅行' }, { id: 'b', title: 'B' }, { id: 'home', is_home: true }],
  }),
}));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ selectedModel: 'synthetic-model' }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

const view = (over: Partial<SoulCopyView> = {}): SoulCopyView => ({
  kind: 'home', messages: 0, may_delete: true, merged: false, others_wrote: false, import_file: false, ...over,
});
const later = <T,>() => {
  let settle!: (value: T) => void;
  return { promise: new Promise<T>(resolve => { settle = resolve; }), settle: (value: T) => settle(value) };
};

/** 按「刪除對話」，照選單的做法等它關掉再開視窗。 */
async function press(id = 'a') {
  const { result } = renderHook(() => useSessionActions());
  let open: (() => void) | undefined;
  await act(async () => { open = await result.current.handleDelete(id); });
  return { result, open };
}
async function opened() {
  const { result, open } = await press();
  act(() => open!());
  return result;
}

describe('刪除前先問靈魂那裡有沒有第二份', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.findSoulCopy.mockResolvedValue(view());
    mocks.deleteSession.mockResolvedValue(true);
  });

  it('沒有第二份：照舊再按一次就刪，不跳視窗', async () => {
    mocks.findSoulCopy.mockResolvedValue(view({ kind: 'none' }));
    const { result, open } = await press();
    expect(open).toBeUndefined();
    expect(result.current.deleteConfirmId).toBe('a');
    await act(async () => { await result.current.handleDelete('a'); });
    expect(mocks.findSoulCopy).toHaveBeenCalledTimes(1); // 第二下不再問
    expect(mocks.deleteSession.mock.calls).toEqual([['a', undefined]]);
    expect(result.current.soulCopy).toBeNull();
  });

  it.each(['home', 'split', 'unknown', 'left_behind'] as const)('%s：不能再按一次就刪，選單關掉後才開視窗', async kind => {
    mocks.findSoulCopy.mockResolvedValue(view({ kind }));
    const { result, open } = await press();
    expect(result.current.deleteConfirmId).toBeNull();
    expect(result.current.soulCopy).toBeNull();
    act(() => open!());
    expect(result.current.soulCopy).toMatchObject({ id: 'a', title: '去年的旅行', view: { kind } });
    expect(mocks.deleteSession).not.toHaveBeenCalled();
  });

  it('現在不能刪（原因已經說了）：不進入「再按一次」，下次按重新問', async () => {
    mocks.findSoulCopy.mockResolvedValueOnce(null);
    const { result, open: first } = await press();
    expect(first).toBeUndefined();
    expect(result.current.deleteConfirmId).toBeNull();
    let open: (() => void) | undefined;
    await act(async () => { open = await result.current.handleDelete('a'); });
    expect(mocks.findSoulCopy).toHaveBeenCalledTimes(2);
    expect(open).toBeTypeOf('function');
    expect(mocks.deleteSession).not.toHaveBeenCalled();
  });

  it('家對話不問', async () => {
    const { open } = await press('home');
    expect(open).toBeUndefined();
    expect(mocks.findSoulCopy).not.toHaveBeenCalled();
  });

  it('還在問的時候選單關掉了：答案回來什麼都不做', async () => {
    const answer = later<SoulCopyView>();
    mocks.findSoulCopy.mockReturnValue(answer.promise);
    const { result } = renderHook(() => useSessionActions());
    let asked!: Promise<(() => void) | undefined>;
    act(() => { asked = result.current.handleDelete('a'); });
    act(() => { result.current.clearDeleteConfirm(); });
    await act(async () => { answer.settle(view()); await asked; });
    expect(await asked).toBeUndefined();
    act(() => { asked = result.current.handleDelete('a'); });
    act(() => { result.current.clearDeleteConfirm(); });
    await act(async () => { await asked; });
    expect(result.current.deleteConfirmId).toBeNull();
  });

  it('還在問的時候再按：不重複問，也不當成確認', async () => {
    const answer = later<SoulCopyView>();
    mocks.findSoulCopy.mockReturnValue(answer.promise);
    const { result } = renderHook(() => useSessionActions());
    act(() => { void result.current.handleDelete('a'); void result.current.handleDelete('a'); });
    await act(async () => { answer.settle(view({ kind: 'none' })); });
    expect(mocks.findSoulCopy).toHaveBeenCalledTimes(1);
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(result.current.deleteConfirmId).toBe('a');
  });

  it.each([true, false])('選了哪一個就照哪一個刪（靈魂那份也刪：%s），刪掉就關視窗', async soulToo => {
    const result = await opened();
    await act(async () => { await result.current.answerSoulCopy(soulToo); });
    expect(mocks.deleteSession.mock.calls).toEqual([['a', soulToo]]);
    expect(result.current.soulCopy).toBeNull();
  });

  it('沒刪成：視窗留著、說沒刪成，再按一次照樣送得出去', async () => {
    mocks.deleteSession.mockResolvedValueOnce(false).mockRejectedValueOnce(new Error('offline'));
    const result = await opened();
    for (let attempt = 0; attempt < 2; attempt++) {
      await act(async () => { await result.current.answerSoulCopy(true); });
      expect(result.current.soulCopy).toMatchObject({ id: 'a', state: 'failed' });
    }
    await act(async () => { await result.current.answerSoulCopy(true); });
    expect(mocks.deleteSession).toHaveBeenCalledTimes(3);
    expect(result.current.soulCopy).toBeNull();
  });

  it('刪的時候連按只送一次，也不會變成「沒刪成」', async () => {
    const done = later<boolean>();
    mocks.deleteSession.mockReturnValue(done.promise);
    const result = await opened();
    act(() => { void result.current.answerSoulCopy(true); void result.current.answerSoulCopy(false); });
    expect(mocks.deleteSession.mock.calls).toEqual([['a', true]]);
    expect(result.current.soulCopy).toMatchObject({ state: 'busy' });
    await act(async () => { done.settle(true); });
    expect(result.current.soulCopy).toBeNull();
  });

  it.each(['half', 'changed'])('刪到一半不知道停在哪、剛好又有新內容：各自說，和「什麼都沒刪」不一樣（%s）', async outcome => {
    mocks.deleteSession.mockResolvedValue(outcome);
    const result = await opened();
    await act(async () => { await result.current.answerSoulCopy(true); });
    expect(result.current.soulCopy).toMatchObject({ id: 'a', state: outcome });
  });

  it('剛有新內容：視窗說的也重查一次；查好之前不能再按', async () => {
    mocks.deleteSession.mockResolvedValueOnce('changed');
    const result = await opened();
    const answer = later<SoulCopyView | null>();
    mocks.findSoulCopy.mockReturnValue(answer.promise);
    await act(async () => { void result.current.answerSoulCopy(true); });
    expect(result.current.soulCopy).toMatchObject({ state: 'busy' });
    await act(async () => { await result.current.answerSoulCopy(true); });
    expect(mocks.deleteSession).toHaveBeenCalledTimes(1);
    await act(async () => { answer.settle(view({ others_wrote: true })); });
    expect(result.current.soulCopy).toEqual({ id: 'a', title: '去年的旅行', state: 'changed', view: view({ others_wrote: true }) });
    await act(async () => { await result.current.answerSoulCopy(true); });
    expect(result.current.soulCopy).toBeNull();
  });

  it.each([null, view({ kind: 'none' })])('重查說不能刪、或靈魂那份剛好刪光了：視窗照舊寫原本的', async found => {
    mocks.deleteSession.mockResolvedValue('changed');
    const result = await opened();
    mocks.findSoulCopy.mockResolvedValue(found);
    await act(async () => { await result.current.answerSoulCopy(true); });
    expect(result.current.soulCopy).toMatchObject({ state: 'changed', view: view() });
  });

  it('已經開始刪了：取消、Esc、點外面都關不掉視窗，刪完照結果走', async () => {
    const done = later<boolean>();
    mocks.deleteSession.mockReturnValue(done.promise);
    const result = await opened();
    render(<SoulCopyDialog request={result.current.soulCopy} onAnswer={vi.fn()} onCancel={result.current.cancelSoulCopy} returnFocus={vi.fn()} />);
    act(() => { void result.current.answerSoulCopy(true); });
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(result.current.soulCopy).toMatchObject({ id: 'a', state: 'busy' });
    await act(async () => { done.settle(false); });
    expect(result.current.soulCopy).toMatchObject({ state: 'failed' });
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(result.current.soulCopy).toBeNull();
  });
});

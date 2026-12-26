import { ERRORS } from '@/lib/error_codes';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { useSessionActions } from '../useSessionActions';
import { SessionItem } from '@/components/sidebar/left/SessionItem';

const mocks = vi.hoisted(() => ({ deleteSession: vi.fn(), updateSessionTitle: vi.fn(), splitSession: vi.fn() }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({
    deleteSession: mocks.deleteSession, updateSessionTitle: mocks.updateSessionTitle, splitSession: mocks.splitSession,
    sessions: [{ id: 'a' }, { id: 'b' }, { id: 'home', is_home: true }],
  }),
}));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ selectedModel: 'synthetic-model' }) }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn(), info: vi.fn(), success: vi.fn() } }));

describe('刪除確認等待與失敗狀態', () => {
  beforeEach(() => { vi.clearAllMocks(); vi.useFakeTimers(); });
  afterEach(() => vi.useRealTimers());

  it('切分只交給清單那邊做（ADR-0264）：這裡不自己送內容、不自己說結果', async () => {
    const { result } = renderHook(() => useSessionActions());
    await act(async () => result.current.handleSplitExport({ id: 'a', title: 'a', messages: [], updatedAt: 1 }));
    expect(mocks.splitSession.mock.calls).toEqual([['a']]);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('改名等待保存，未知結果保留編輯器與內容', async () => {
    let finish!: (value: unknown) => void;
    mocks.updateSessionTitle.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const { result } = renderHook(() => useSessionActions());
    act(() => result.current.handleStartEdit({ id: 'a', title: 'draft', messages: [], updatedAt: 1 }));
    act(() => { result.current.handleSaveTitle('a'); result.current.handleSaveTitle('a'); });
    expect(result.current.editingSessionId).toBe('a');
    expect(mocks.updateSessionTitle).toHaveBeenCalledTimes(1);
    await act(async () => finish({ status: 'unknown', error_code: 1302 }));
    expect(result.current.editingSessionId).toBe('a');
    expect(result.current.editTitle).toBe('draft');
  });

  it('舊家拒絕改名（ADR-0307）：關掉編輯器，不然輸入框關不掉、一直重送', async () => {
    mocks.updateSessionTitle.mockResolvedValue({ status: 'failed', error_code: ERRORS.SESSION_OLD_HOME_READ_ONLY.id });
    const { result } = renderHook(() => useSessionActions());
    act(() => result.current.handleStartEdit({ id: 'a', title: 'draft', messages: [], updatedAt: 1 }));
    await act(async () => { await result.current.handleSaveTitle('a'); });
    expect(result.current.editingSessionId).toBeNull();
  });

  it('pending 不清 confirmation，雙按只送一次，失敗與原 timer 不隱藏確認', async () => {
    let finish!: (result: boolean) => void;
    mocks.deleteSession.mockReturnValue(new Promise<boolean>(resolve => { finish = resolve; }));
    const { result } = renderHook(() => useSessionActions());
    act(() => { result.current.handleDelete('a'); });
    act(() => { result.current.handleDelete('a'); result.current.handleDelete('a'); });
    expect(mocks.deleteSession).toHaveBeenCalledTimes(1);
    expect(result.current.deleteConfirmId).toBe('a');
    act(() => { vi.advanceTimersByTime(4000); });
    expect(result.current.deleteConfirmId).toBe('a');
    await act(async () => { finish(false); });
    expect(result.current.deleteConfirmId).toBe('a');
  });

  it('成功才清除；使用者主動關閉仍可清除閒置確認', async () => {
    mocks.deleteSession.mockResolvedValue(true);
    const { result } = renderHook(() => useSessionActions());
    act(() => { result.current.handleDelete('a'); });
    await act(async () => { await result.current.handleDelete('a'); });
    expect(result.current.deleteConfirmId).toBeNull();
    act(() => { result.current.handleDelete('b'); });
    act(() => { result.current.clearDeleteConfirm(); });
    expect(result.current.deleteConfirmId).toBeNull();
  });

  it('未預期 rejection 被接住並可見，不清除確認或回傳未處理拒絕', async () => {
    mocks.deleteSession.mockRejectedValue(new Error('synthetic-private-input'));
    const { result } = renderHook(() => useSessionActions());
    act(() => { result.current.handleDelete('a'); });
    await act(async () => { await expect(result.current.handleDelete('a')).resolves.toBeUndefined(); });
    expect(result.current.deleteConfirmId).toBe('a');
    expect(toast.error).toHaveBeenCalledTimes(1);
    const observedMessages = JSON.stringify(vi.mocked(toast.error).mock.calls);
    expect(observedMessages).not.toContain('synthetic-private-input');
  });

  it('home 仍拒絕，首次確認過期仍自動清除', () => {
    const { result } = renderHook(() => useSessionActions());
    act(() => { result.current.handleDelete('home'); });
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(toast.warning).toHaveBeenCalledTimes(1);
    act(() => { result.current.handleDelete('a'); vi.advanceTimersByTime(3000); });
    expect(result.current.deleteConfirmId).toBeNull();
  });

  it('真 Radix 選單於 pending 與失敗保留確認，Escape 仍可由使用者關閉', async () => {
    vi.useRealTimers();
    let finish!: (result: boolean) => void;
    mocks.deleteSession.mockReturnValue(new Promise<boolean>(resolve => { finish = resolve; }));
    function Item() {
      const actions = useSessionActions();
      return <SessionItem
        session={{ id: 'a', title: 'Synthetic session', messages: [], updatedAt: 1 }}
        isActive={false} editingSessionId={null} editTitle="" projects={[]}
        deleteConfirmId={actions.deleteConfirmId} onDelete={actions.handleDelete}
        onClearDeleteConfirm={actions.clearDeleteConfirm}
        onSwitch={vi.fn()} onStartEdit={vi.fn()} onSaveTitle={vi.fn()}
        onEditTitleChange={vi.fn()} onExport={vi.fn()} onSplitExport={vi.fn()}
        onSetHome={vi.fn()} onUnsetHome={vi.fn()} onSetProject={vi.fn()}
      />;
    }
    render(<Item />);
    const trigger = screen.getByRole('button', { expanded: false });
    fireEvent.keyDown(trigger, { key: 'Enter' });
    fireEvent.click(await screen.findByText('刪除對話'));
    fireEvent.click(screen.getByText('確認刪除？不可復原'));
    expect(mocks.deleteSession).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(screen.getByText('確認刪除？不可復原')).toBeInTheDocument();
    await act(async () => { finish(false); });
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(screen.getByText('確認刪除？不可復原')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    fireEvent.keyDown(trigger, { key: 'Enter' });
    expect(await screen.findByText('刪除對話')).toBeInTheDocument();
  });
});

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { useSessionActions } from '@/hooks/useSessionActions';
import type { Session } from '@/lib/types';
import * as SessionProvider from '@/lib/providers/SessionListProvider';
import * as ModelProvider from '@/lib/providers/ModelProvider';

vi.mock('react-i18next', async (importOriginal) => ({
  ...await importOriginal<typeof import('react-i18next')>(),
  useTranslation: vi.fn(),
}));
vi.mock('@/lib/providers/SessionListProvider');
vi.mock('@/lib/providers/ModelProvider');

const homeSession: Session = {
  id: 'home-session', title: 'Home', messages: [], updatedAt: 0, is_home: true,
};
const tA = (key: string) => `A:${key}`;
const tB = (key: string) => `B:${key}`;

describe('P11 useSessionActions 翻譯回呼', () => {
  let deleteSession: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    deleteSession = vi.fn();
    vi.mocked(useTranslation).mockReturnValue({ t: tA } as never);
    vi.mocked(SessionProvider.useSessionList).mockReturnValue({
      sessions: [homeSession],
      deleteSession,
      updateSessionTitle: vi.fn(),
    } as never);
    vi.mocked(ModelProvider.useModels).mockReturnValue({ selectedModel: 'gpt-4o' } as never);
  });

  it('切換語言後，家對話禁止刪除提示使用新翻譯且不刪除', () => {
    const warnSpy = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
    const { result, rerender } = renderHook(() => useSessionActions());

    act(() => { result.current.handleDelete(homeSession.id); });
    expect(warnSpy).toHaveBeenLastCalledWith('A:hooks.use_session_actions.home_session_cannot_delete');

    vi.mocked(useTranslation).mockReturnValue({ t: tB } as never);
    rerender();
    act(() => { result.current.handleDelete(homeSession.id); });

    expect(warnSpy).toHaveBeenLastCalledWith('B:hooks.use_session_actions.home_session_cannot_delete');
    expect(result.current.deleteConfirmId).toBeNull();
    expect(deleteSession).not.toHaveBeenCalled();
  });
});

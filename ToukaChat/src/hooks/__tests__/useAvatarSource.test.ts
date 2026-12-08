/**
 * 設定或清掉靈魂的形象來源（ADR-0351 PR 4）：送什麼、成功後叫形象重讀、被拒時照錯誤碼與原因代碼說、
 * 連不上與沒登入。fetchTouka 換成假的後端。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';

const h = vi.hoisted(() => ({
  fetchTouka: vi.fn(),
  scope: { proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'u1', authEpoch: 1 } as unknown,
  toast: { success: vi.fn(), error: vi.fn() },
  log: vi.fn(),
}));

vi.mock('@/lib/connections', () => ({ captureRequestScope: () => h.scope, fetchTouka: h.fetchTouka }));
vi.mock('sonner', () => ({ toast: h.toast }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string, options?: Record<string, unknown>) => (options ? `${key} ${JSON.stringify(options)}` : key) }),
}));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()),
  errorMsg: (code: string) => shown(code),
  logSSOTError: h.log,
}));

import { useAvatarSource } from '../useAvatarSource';
import { useAvatarStatus } from '../useAvatarSync';

/** 假的錯誤碼翻譯：看得出是哪個碼。 */
function shown(code: string): string {
  return `shown(${code})`;
}
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const reload = vi.fn();

beforeEach(() => {
  h.fetchTouka.mockReset();
  h.toast.success.mockReset();
  h.toast.error.mockReset();
  h.log.mockReset();
  h.scope = { proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'u1', authEpoch: 1 };
  reload.mockReset();
  useAvatarStatus.setState({ reload });
});

const hook = () => renderHook(() => useAvatarSource()).result;

describe('useAvatarSource', () => {
  it('設定：PUT 帶正式靈魂 ID 與專案；成功後提示、叫形象重讀', async () => {
    h.fetchTouka.mockResolvedValue(json({ agent_id: 'Touka', project_id: 'p1' }));
    const result = hook();
    await act(() => result.current.setAvatarSource('ToukaSoulTouka', 'p1'));
    const [origin, path, init] = h.fetchTouka.mock.calls[0];
    expect([origin, path, init.method]).toEqual(['http://synthetic', '/v1/ui/avatar-source', 'PUT']);
    expect(JSON.parse(init.body)).toEqual({ agent_id: 'Touka', project_id: 'p1' });
    expect(init.requestScope).toBe(h.scope);
    expect(h.toast.success).toHaveBeenCalledWith('sidebar.session_item.avatar_source_set');
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('清掉：DELETE 帶 agent 查詢參數，沒有內容；成功後提示、重讀', async () => {
    h.fetchTouka.mockResolvedValue(json({ agent_id: 'Touka', cleared: true }));
    const result = hook();
    await act(() => result.current.clearAvatarSource('ToukaSoulTouka'));
    const [, path, init] = h.fetchTouka.mock.calls[0];
    expect([path, init.method, init.body]).toEqual(['/v1/ui/avatar-source?agent=Touka', 'DELETE', undefined]);
    expect(h.toast.success).toHaveBeenCalledWith('sidebar.session_item.avatar_source_cleared');
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('被拒：照錯誤碼說、附原因代碼；不重讀', async () => {
    h.fetchTouka.mockResolvedValue(json({ detail: { code: 'AUTH_PERMISSION_DENIED', reason: 'not_your_project' } }, 403));
    const result = hook();
    await act(() => result.current.setAvatarSource('ToukaSoulTouka', 'p1'));
    expect(h.toast.error).toHaveBeenCalledWith(
      `sidebar.session_item.avatar_source_refused ${JSON.stringify({ error: shown('AUTH_PERMISSION_DENIED'), reason: 'not_your_project' })}`,
    );
    expect(h.toast.success).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it('被拒但沒有錯誤碼：說系統錯誤，原因「-」', async () => {
    h.fetchTouka.mockResolvedValue(new Response('oops', { status: 500 }));
    const result = hook();
    await act(() => result.current.clearAvatarSource('Touka'));
    expect(h.toast.error).toHaveBeenCalledWith(
      `sidebar.session_item.avatar_source_refused ${JSON.stringify({ error: shown('SYSTEM_ERROR'), reason: '-' })}`,
    );
    expect(reload).not.toHaveBeenCalled();
  });

  it('連不上：記 log、說系統錯誤；不重讀', async () => {
    h.fetchTouka.mockRejectedValue(new TypeError('Failed to fetch'));
    const result = hook();
    await act(() => result.current.setAvatarSource('Touka', 'p1'));
    expect(h.log).toHaveBeenCalledTimes(1);
    expect(h.toast.error).toHaveBeenCalledWith(shown('SYSTEM_ERROR'));
    expect(reload).not.toHaveBeenCalled();
  });

  it('沒有登入（拿不到請求範圍）：不送', async () => {
    h.scope = null;
    const result = hook();
    await act(() => result.current.setAvatarSource('Touka', 'p1'));
    expect(h.fetchTouka).not.toHaveBeenCalled();
    expect(h.toast.error).not.toHaveBeenCalled();
  });
});

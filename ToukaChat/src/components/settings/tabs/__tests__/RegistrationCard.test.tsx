/** 開放自己註冊的開關（ADR-0381）：真的 SystemStatusProvider，只換掉網路。 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { errorMsg } from '@/lib/error_handler';

const { fetchTouka } = vi.hoisted(() => ({ fetchTouka: vi.fn() }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ isAuthenticated: false, isLoading: false }) }));
vi.mock('@/lib/connections', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/connections')>(), fetchTouka,
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

import { SystemStatusProvider } from '@/lib/SystemStatusContext';
import { RegistrationCard } from '../RegistrationCard';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const health = (open?: boolean) => json({
  status: 'healthy', timestamp: '2026-01-01', permission_config_degraded: false,
  permission_config_degraded_reason: '', registration_open: open,
});
const REFUSED = { detail: { id: 1106, code: 'AUTH_ADMIN_REQUIRED' } };

const readHealth = vi.fn<() => Response | Promise<Response>>();
const save = vi.fn<(body: string) => Response | Promise<Response>>();
const toggle = () => screen.getByRole('switch');

async function show() {
  const view = render(<SystemStatusProvider><RegistrationCard /></SystemStatusProvider>);
  await waitFor(() => expect(readHealth).toHaveBeenCalledTimes(1));
  await act(async () => undefined);
  return view;
}

describe('開放自己註冊（ADR-0381）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    readHealth.mockReset().mockImplementation(() => health(true));
    save.mockReset().mockImplementation(body => json(JSON.parse(body)));
    fetchTouka.mockImplementation(async (_url: string, path: string, init: RequestInit) =>
      path === '/v1/admin/registration' && init.method === 'PUT' ? save(String(init.body)) : readHealth());
  });

  it('按了就存，存好後重讀一次，旁邊寫著看不出通道', async () => {
    await show();
    expect(screen.getByText(/通道/)).toBeInTheDocument();
    readHealth.mockImplementation(() => health(false));
    fireEvent.click(toggle());
    await waitFor(() => expect(toggle()).not.toBeChecked());
    expect(save.mock.calls).toEqual([['{"open":false}']]);
    await waitFor(() => expect(readHealth).toHaveBeenCalledTimes(2));
    await act(async () => undefined);
    expect(toggle()).not.toBeChecked();
  });

  it('重讀的空檔和讀不到時照剛存的；讀到了就照伺服器的（別的管理員又打開了）', async () => {
    await show();
    let answer: (reply: Response) => void = () => undefined;
    readHealth.mockImplementation(() => new Promise(resolve => { answer = resolve; }));
    fireEvent.click(toggle());
    await waitFor(() => expect(readHealth).toHaveBeenCalledTimes(2));
    expect(toggle()).not.toBeChecked();
    await act(async () => answer(json({}, 503)));
    expect(toggle()).not.toBeChecked();

    readHealth.mockImplementation(() => health(true));
    act(() => { window.dispatchEvent(new Event('touka_auth_changed')); });
    await waitFor(() => expect(toggle()).toBeChecked());
  });

  it('存的時候再按不重送，開關不停用（鍵盤的焦點留在上面），存好就能再按', async () => {
    await show();
    let answer: (reply: Response) => void = () => undefined;
    save.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
    fireEvent.click(toggle());
    expect(toggle()).toBeEnabled();
    expect(toggle()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(toggle());
    readHealth.mockImplementation(() => health(false));
    await act(async () => answer(json({ open: false })));
    expect(toggle()).toHaveAttribute('aria-disabled', 'false');
    fireEvent.click(toggle());
    await waitFor(() => expect(save.mock.calls).toEqual([['{"open":false}'], ['{"open":true}']]));
  });

  it('存不進去：開關留在原位，說出後端給的原因，可以再試', async () => {
    await show();
    save.mockImplementation(() => json(REFUSED, 403));
    fireEvent.click(toggle());
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(errorMsg('AUTH_ADMIN_REQUIRED')));
    expect(toggle()).toBeChecked();
    fireEvent.click(toggle());
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  });

  it('後端是舊版（沒有這個值）：不顯示', async () => {
    readHealth.mockImplementation(() => health());
    const { container } = await show();
    expect(container).toBeEmptyDOMElement();
  });
});

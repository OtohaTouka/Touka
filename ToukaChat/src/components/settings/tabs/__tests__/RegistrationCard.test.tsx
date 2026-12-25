import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { errorMsg } from '@/lib/error_handler';

const { fetchTouka, status, checkStatus } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), checkStatus: vi.fn(), status: {} as { registrationOpen?: boolean },
}));
vi.mock('@/lib/SystemStatusContext', () => ({ useSystemStatus: () => ({ status, checkStatus }) }));
vi.mock('@/lib/connections', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/connections')>(), fetchTouka,
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

import { RegistrationCard } from '../RegistrationCard';

describe('開放自己註冊（ADR-0381）', () => {
  beforeEach(() => { vi.clearAllMocks(); status.registrationOpen = true; });

  it('按了就存，存好後重讀一次，旁邊寫著看不出通道', async () => {
    fetchTouka.mockResolvedValue(new Response('{"open":false}', { status: 200 }));
    render(<RegistrationCard />);
    expect(screen.getByText(/通道/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch'));
    await waitFor(() => expect(screen.getByRole('switch')).not.toBeChecked());
    expect(fetchTouka).toHaveBeenCalledWith(expect.anything(), '/v1/admin/registration',
      { method: 'PUT', body: '{"open":false}' });
    expect(checkStatus).toHaveBeenCalledTimes(1);
  });

  it('存不進去：開關留在原位，說出原因', async () => {
    fetchTouka.mockResolvedValue(new Response(
      JSON.stringify({ detail: { id: 1106, code: 'AUTH_ADMIN_REQUIRED' } }), { status: 403 }));
    render(<RegistrationCard />);
    fireEvent.click(screen.getByRole('switch'));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByRole('switch')).toBeChecked();
    expect(errorMsg('SYSTEM_ERROR')).toBeTruthy();
  });

  it('後端是舊版（沒有這個值）：不顯示', () => {
    delete status.registrationOpen;
    const { container } = render(<RegistrationCard />);
    expect(container).toBeEmptyDOMElement();
  });
});

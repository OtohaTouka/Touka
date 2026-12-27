/** 管理員關掉自己註冊之後（ADR-0381）：登入頁、註冊頁、還開著的舊表單各看到什麼。 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import LoginPage from '../../src/app/login/page';
import RegisterPage from '../../src/app/register/page';
import { errorMsg } from '../../src/lib/error_handler';

const { fetchTouka, status, checkStatus } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), checkStatus: vi.fn(), status: {} as { registrationOpen?: boolean },
}));
vi.mock('@/lib/SystemStatusContext', () => ({ useSystemStatus: () => ({ status, checkStatus }) }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('../../src/contexts/AuthContext', () => ({ useAuth: () => ({ login: vi.fn(), logoutNotice: null }) }));
vi.mock('../../src/lib/connections', async importOriginal => ({
  ...await importOriginal<typeof import('../../src/lib/connections')>(), fetchTouka,
}));

const CLOSED = errorMsg('AUTH_REGISTRATION_CLOSED');

function sendForm() {
  render(<RegisterPage />);
  fireEvent.change(screen.getByPlaceholderText('Email'), { target: { value: 'a@example.com' } });
  fireEvent.change(screen.getByPlaceholderText('Password'), { target: { value: 'made-up-pass' } });
  fireEvent.click(screen.getByRole('button', { name: 'Register' }));
}

describe('自己註冊的開關', () => {
  beforeEach(() => { delete status.registrationOpen; checkStatus.mockClear(); });

  it('關著：登入頁沒有註冊連結，改說找管理員', () => {
    status.registrationOpen = false;
    render(<LoginPage />);
    expect(screen.getByText(CLOSED)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Register' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Login' })).toBeInTheDocument();
  });

  it('關著：直接開註冊頁看到同一句話，沒有表單，回得去登入', () => {
    status.registrationOpen = false;
    render(<RegisterPage />);
    expect(screen.getByText(CLOSED)).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('Email')).toBeNull();
    expect(screen.getByRole('button', { name: 'Login' })).toBeInTheDocument();
  });

  it.each([true, undefined])('開著或還不知道（%s）：和以前一樣', value => {
    status.registrationOpen = value;
    render(<LoginPage />);
    expect(screen.getByRole('button', { name: 'Register' })).toBeInTheDocument();
    expect(screen.queryByText(CLOSED)).toBeNull();
  });

  it.each([
    [403, { id: 1127, code: 'AUTH_REGISTRATION_CLOSED' }, 'AUTH_REGISTRATION_CLOSED', 1],
    [429, { id: 1116, code: 'AUTH_RATE_LIMITED' }, 'AUTH_RATE_LIMITED', 0],
    [500, {}, 'SYSTEM_ERROR', 0],
  ] as const)('還開著的舊表單送出時說得出原因；沒開放就重查（%s）', async (code, detail, expected, rechecks) => {
    fetchTouka.mockResolvedValue(new Response(JSON.stringify({ detail }), { status: code }));
    sendForm();
    expect(await screen.findByText(errorMsg(expected))).toBeInTheDocument();
    expect(checkStatus).toHaveBeenCalledTimes(rechecks); // 按「Login」回登入頁時才不會又看到註冊
  });

  it('信箱用過或格式不對：叫人看信箱，不是只說驗證失敗', async () => {
    const detail = { id: 3001, code: 'VALIDATION_ERROR', message: 'Email already registered' };
    fetchTouka.mockResolvedValue(new Response(JSON.stringify({ detail }), { status: 422 }));
    sendForm();
    expect(await screen.findByText('沒有註冊成功：這個信箱可能已經註冊過，或格式不對。')).toBeInTheDocument();
  });

  it('連不上：和登入頁一樣說連線錯誤', async () => {
    fetchTouka.mockRejectedValue(new TypeError('Failed to fetch'));
    sendForm();
    expect(await screen.findByText(errorMsg('NETWORK_CONNECTION_ERROR'))).toBeInTheDocument();
  });

  it('密碼要幾個字先寫出來，太短的瀏覽器不讓送', () => {
    render(<RegisterPage />);
    expect(screen.getByPlaceholderText('Password')).toHaveAttribute('minlength', '8');
    expect(screen.getByText('至少 8 個字元')).toBeInTheDocument();
  });
});

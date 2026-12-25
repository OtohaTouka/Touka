/** Step6CreateUser：label 與 input 正確關聯（#4 批次 4）；建立失敗時說得出來、畫面還在。 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { Step6CreateUser } from '../steps/Step6CreateUser';
import { fetchTouka } from '@/lib/connections';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
  fetchTouka: vi.fn(),
}));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()),
  logSSOTError: vi.fn(),
}));

describe('Step6CreateUser a11y', () => {
  it('email 與 password label 與 input 正確關聯', () => {
    render(<Step6CreateUser onNext={vi.fn()} />);
    expect(screen.getByLabelText('電子郵件')).toBeInTheDocument();
    expect(screen.getByLabelText('密碼')).toBeInTheDocument();
  });
});

describe('Step6CreateUser 建立失敗', () => {
  it.each([
    // FastAPI 擋下請求時 detail 是清單，裡面還有送出的內容：直接放上畫面會整頁空白
    ['值被擋下', [{ type: 'value_error', input: 'made-up-password' }], '建立失敗'],
    ['後端的結構化錯誤', { code: 'VALIDATION_ERROR', message: '已經有人用' }, '已經有人用'],
    ['一句話', '沒有權限', '沒有權限'],
    ['沒有說明', undefined, '建立失敗'],
  ])('%s：說得出來、畫面還在、不顯示密碼', async (_name, detail, expected) => {
    const refused = new Response(JSON.stringify({ detail }), { status: 422 });
    vi.mocked(fetchTouka).mockResolvedValue(refused);
    render(<Step6CreateUser onNext={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('電子郵件'), { target: { value: 'someone@example' } });
    fireEvent.change(screen.getByLabelText('密碼'), { target: { value: 'made-up-password' } });
    fireEvent.click(screen.getByRole('button', { name: '建立使用者' }));
    expect(await screen.findByText(expected)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('made-up-password');
    expect(screen.queryByText('已建立的使用者：')).toBeNull();
  });
});

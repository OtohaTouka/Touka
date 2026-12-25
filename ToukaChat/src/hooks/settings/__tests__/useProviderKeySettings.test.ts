/** 存廠商金鑰：值被後端擋下（422）和其他失敗要分得開，畫面才說得出原因。 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { useProviderKeySettings } from '../useProviderKeySettings';
import { fetchTouka } from '@/lib/connections';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
  fetchTouka: vi.fn(),
}));

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

describe('useProviderKeySettings.saveKeys', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    [200, { key_probe: { OPENAI_API_KEY: 'valid' } }, true],
    [422, { detail: [{ type: 'value_error' }] }, 'rejected'],
    [403, { detail: '沒有權限' }, false],
    // 名稱是金鑰的變數名稱：訊息說得出是哪一把
    [409, { detail: { code: 'SECRET_REENTRY_REQUIRED', names: 'OPENAI_API_KEY' } },
      '「OPENAI_API_KEY」的網址、名稱或程式和原本的不同，存好的金鑰不會自動跟過去。'
      + '請把金鑰重新填一次再存；如果你沒有改這些，請重新整理頁面再試。這次沒有存檔。'],
  ])('後端回 %s', async (status, body, expected) => {
    vi.mocked(fetchTouka).mockImplementation(async (_url, _path, init) =>
      init?.method === 'POST' ? json(status, body) : json(200, { definitions: [] }));
    const { result } = renderHook(() => useProviderKeySettings());
    await waitFor(() => expect(result.current.loading).toBe(false));
    let saved: unknown;
    await act(async () => { saved = await result.current.saveKeys({ OPENAI_API_KEY: 'sk-a$b' }); });
    expect(saved).toBe(expected);
    expect(result.current.saving).toBe(false);
  });
});

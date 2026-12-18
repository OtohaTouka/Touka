import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/error_handler')>(),
  logSSOTError: vi.fn(), errorMsg: (c: string) => c,
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { fetchTouka } from '@/lib/connections';
import { toast } from 'sonner';
import { useGroupSettings } from '../useGroupSettings';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;

describe('useGroupSettings 載入失敗回饋（P2）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('fetchWhitelist non-ok → toast.error(CONFIG_LOAD_FAILED)', async () => {
    mockFetch.mockResolvedValue({ ok: false });
    const { result } = renderHook(() => useGroupSettings());
    await act(async () => { await result.current.fetchWhitelist(); });
    expect(toast.error).toHaveBeenCalled();
  });

  it('讀不出來：說出哪個檔，而且存檔不送出（不然會蓋掉全部別名，ADR-0361）', async () => {
    mockFetch.mockResolvedValue(new Response(
      JSON.stringify({ detail: { code: 'CONFIG_UNREADABLE', file: 'group_whitelist.json', where: 'ToukaSoul' } }),
      { status: 409 },
    ));
    const { result } = renderHook(() => useGroupSettings());
    await act(async () => { await result.current.fetchWhitelist(); });
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('group_whitelist.json'));
    mockFetch.mockClear();

    let saved = true;
    await act(async () => { saved = await result.current.saveWhitelist({ ToukaSoul: {} }); });
    expect(saved).toBe(false);
    expect(mockFetch).not.toHaveBeenCalled();

    mockFetch.mockImplementation(async () => new Response(JSON.stringify({ ToukaSoul: { a: 'Aria' } })));
    await act(async () => { await result.current.fetchWhitelist(); });
    await act(async () => { saved = await result.current.saveWhitelist({ ToukaSoul: { a: 'Aria' } }); });
    expect(saved).toBe(true);
  });

  it('fetchModels throw → toast.error(CONFIG_LOAD_FAILED)', async () => {
    mockFetch.mockRejectedValue(new Error('network'));
    const { result } = renderHook(() => useGroupSettings());
    await act(async () => { await result.current.fetchModels(); });
    expect(toast.error).toHaveBeenCalled();
  });
});

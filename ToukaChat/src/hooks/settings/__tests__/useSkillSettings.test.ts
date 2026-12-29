import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/error_handler')>(),
  logSSOTError: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { fetchTouka } from '@/lib/connections';
import { toast } from 'sonner';
import { errorMsg } from '@/lib/error_handler';
import { useSkillSettings } from '../useSkillSettings';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;

describe('useSkillSettings.exportSkill 失敗回饋（P2）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('匯出 fetch throw（離線/連不上）→ toast.error(SYSTEM_ERROR) 且回 false', async () => {
    mockFetch.mockRejectedValue(new Error('network'));
    const { result } = renderHook(() => useSkillSettings());
    let ok = true;
    await act(async () => { ok = await result.current.exportSkill({ id: 's1' } as never); });
    expect(ok).toBe(false);
    expect(toast.error).toHaveBeenCalled();
  });
});

const refusal = (status: number, detail: object) => new Response(JSON.stringify({ detail }), { status });

describe('useSkillSettings 技能目錄（ADR-0074）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('讀得到：放進清單，不跳提示', async () => {
    mockFetch.mockResolvedValue(new Response(JSON.stringify({ catalog: [{ id: 'svg-character-redraw' }] })));
    const { result } = renderHook(() => useSkillSettings());
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(result.current.catalogItems).toEqual([{ id: 'svg-character-redraw' }]);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('範本讀不懂：說出哪個檔、哪個位置，不是空空的什麼都沒說', async () => {
    mockFetch.mockResolvedValue(refusal(409, {
      code: 'CONFIG_UNREADABLE', file: 'skill_catalog.json.example', where: 'line 3, column 5',
    }));
    const { result } = renderHook(() => useSkillSettings());
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/skill_catalog\.json\.example.*line 3, column 5/));
  });

  it('其他原因讀不到：說設定讀不到', async () => {
    mockFetch.mockResolvedValue(new Response('oops', { status: 500 }));
    const { result } = renderHook(() => useSkillSettings());
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(toast.error).toHaveBeenCalledWith(errorMsg('CONFIG_LOAD_FAILED'));
  });

  it.each([
    ['授權不在名單', refusal(422, { code: 'VALIDATION_ERROR', id: 3001, reason: 'license' }), '這個技能的授權不在允許的名單裡，不能安裝'],
    ['內容和釘的不同', refusal(422, { code: 'VALIDATION_ERROR', id: 3001 }), errorMsg('VALIDATION_ERROR')],
    ['下載不到', refusal(500, { code: 'NETWORK_CONNECTION_ERROR', id: 1001 }), errorMsg('NETWORK_CONNECTION_ERROR')],
    ['範本讀不懂', refusal(409, { code: 'CONFIG_UNREADABLE', file: 'skill_catalog.json.example', where: 'catalog' }), 'skill_catalog.json.example'],
    ['沒有錯誤碼', new Response('oops', { status: 500 }), errorMsg('CONFIG_SAVE_FAILED')],
  ])('安裝失敗說原因：%s', async (_case, response, said) => {
    mockFetch.mockResolvedValue(response);
    const { result } = renderHook(() => useSkillSettings());
    let ok = true;
    await act(async () => { ok = await result.current.installCatalogSkill('svg-character-redraw'); });
    expect(ok).toBe(false);
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining(said));
  });
});

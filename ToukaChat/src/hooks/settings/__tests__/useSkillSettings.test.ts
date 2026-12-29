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
import { ERRORS } from '@/lib/error_codes';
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

// 後端真的會回的形狀：少了 id 或 message，getErrorMessage 會把整包轉成字串，說不出原因也會像說了
const TEMPLATE_BROKEN = {
  code: 'CONFIG_UNREADABLE', id: 1313, message: 'A settings file cannot be understood', i18n: 'error.config.unreadable',
  file: 'skill_catalog.json.example', where: 'line 3, column 5',
};
const PUT_IT_BACK = '隨 Touka 附的「skill_catalog.json.example」讀不懂（位置：line 3, column 5），所以現在列不出來，也裝不了新的；'
  + '已經裝好的照用。請換回這一版 Touka 附的那一份（用映像安裝的，照升級說明再換一次）。不要只是把它移走：它不會自己重建。';

describe('useSkillSettings 技能目錄（ADR-0074）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('讀得到：放進清單，不跳提示', async () => {
    mockFetch.mockResolvedValue(new Response(JSON.stringify({ catalog: [{ id: 'svg-character-redraw' }] })));
    const { result } = renderHook(() => useSkillSettings());
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(result.current.catalogItems).toEqual([{ id: 'svg-character-redraw' }]);
    expect(result.current.catalogProblem).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each([
    ['範本讀不懂', () => Promise.resolve(refusal(409, TEMPLATE_BROKEN)), PUT_IT_BACK],
    ['其他原因', () => Promise.resolve(new Response('oops', { status: 500 })), errorMsg('CONFIG_LOAD_FAILED')],
    ['連不上', () => Promise.reject(new Error('offline')), errorMsg('CONFIG_LOAD_FAILED')],
  ])('讀不到（%s）：原因留著給技能中心顯示，不跳會消失的提示；讀到了就清掉', async (_case, answer, said) => {
    mockFetch.mockImplementationOnce(answer);
    const { result } = renderHook(() => useSkillSettings());
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(result.current.catalogProblem).toBe(said);
    expect(toast.error).not.toHaveBeenCalled();

    mockFetch.mockResolvedValue(new Response(JSON.stringify({ catalog: [] })));
    await act(async () => { await result.current.fetchSkillCatalog(); });
    expect(result.current.catalogProblem).toBeNull();
  });

  it.each([
    ['授權不在名單', refusal(422, { code: 'VALIDATION_ERROR', id: 3001, message: 'x', reason: 'license' }), '這個技能的授權不在允許的名單裡，不能安裝'],
    ['內容和釘的不同', refusal(422, { code: 'VALIDATION_ERROR', id: 3001, message: 'x' }), '這個技能沒有通過檢查，所以沒有安裝'],
    ['下載不到', refusal(500, { code: 'NETWORK_CONNECTION_ERROR', id: 1001, message: 'x' }), '從 GitHub 下載不到這個技能的檔案'],
    ['檔案太大', refusal(413, { code: 'REQUEST_TOO_LARGE', id: ERRORS.REQUEST_TOO_LARGE.id, message: 'x' }), errorMsg('REQUEST_TOO_LARGE')],
    ['範本讀不懂', refusal(409, TEMPLATE_BROKEN), PUT_IT_BACK],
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

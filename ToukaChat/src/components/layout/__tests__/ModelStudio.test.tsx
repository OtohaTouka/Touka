/**
 * ModelStudio — 拿掉不會送出的取樣參數拉桿、不寫死基礎引擎（ADR-0250 A2）。
 *
 * 取樣參數三家都不送（ADR-0241 決策 2），拉桿沒有作用；API 欄位與存放值保留，存檔照原值送回。
 * 基礎引擎沒有值時用模型清單裡第一個一般模型（不列 is_agent），不再寫死舊模型名。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import React from 'react';

const { mockFetchTouka } = vi.hoisted(() => ({ mockFetchTouka: vi.fn() }));

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://localhost:8000',
  fetchTouka: mockFetchTouka,
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { errorMsg } from '@/lib/error_handler';
import { ModelStudio } from '../ModelStudio';

const MODEL_LIST = [
  { id: 'Alice', is_agent: true },
  { id: 'm-first' },
  { id: 'm-second' },
];

let customModels: Record<string, unknown>[] = [];

function ok(body: unknown) {
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  customModels = [];
  mockFetchTouka.mockImplementation((_url: string, path: string) => {
    if (path === '/v1/models') return ok({ data: MODEL_LIST });
    if (path === '/v1/ui/custom_models') return ok({ models: customModels });
    if (path === '/v1/tools_stats') return ok({ tools: [] });
    return ok({});
  });
});

/** 等清單載入（基礎引擎選單出現選項）。 */
async function waitForLoaded() {
  await screen.findByRole('option', { name: 'm-first' });
}

/** 按 Save Config，回傳送出的 config。 */
async function saveAndReadConfig(): Promise<Record<string, unknown>> {
  fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
  await waitFor(() => expect(
    mockFetchTouka.mock.calls.some(([, path, opts]) =>
      String(path).startsWith('/v1/ui/custom_models/') && opts?.method === 'POST'),
  ).toBe(true));
  const call = mockFetchTouka.mock.calls.find(([, path, opts]) =>
    String(path).startsWith('/v1/ui/custom_models/') && opts?.method === 'POST')!;
  return JSON.parse(call[2].body as string).config;
}

describe('ModelStudio：沒有取樣參數拉桿（ADR-0250 A2）', () => {
  it('沒有 Temperature／Top P／Top K 拉桿，也沒有「推理參數」區塊', async () => {
    render(<ModelStudio />);
    await waitForLoaded();
    expect(screen.queryAllByRole('slider')).toHaveLength(0);
    expect(screen.queryByText('Temperature')).toBeNull();
    expect(screen.queryByText('Top P')).toBeNull();
    expect(screen.queryByText('Top K')).toBeNull();
    expect(screen.queryByText(/推理參數/)).toBeNull();
  });

  it('API 欄位照 ADR-0241 保留：存檔照原值送回 temperature／top_p／top_k', async () => {
    customModels = [{
      id: 'mine', name: 'mine', description: '', systemPrompt: '',
      config: { base_model: 'm-second', temperature: 0.3, top_p: 0.8, top_k: 12 },
    }];
    render(<ModelStudio />);
    await waitForLoaded();
    const config = await saveAndReadConfig();
    expect(config).toMatchObject({ temperature: 0.3, top_p: 0.8, top_k: 12 });
  });
});

describe('ModelStudio：基礎引擎不寫死（ADR-0250 A2）', () => {
  it('還沒有自訂模型時，新模型的基礎引擎是清單第一個一般模型', async () => {
    render(<ModelStudio />);
    await waitForLoaded();
    const config = await saveAndReadConfig();
    expect(config.base_model).toBe('m-first');
  });

  it('已存的自訂模型沒有基礎引擎時，用清單第一個一般模型', async () => {
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    render(<ModelStudio />);
    await waitForLoaded();
    const config = await saveAndReadConfig();
    expect(config.base_model).toBe('m-first');
  });

  it('已存的基礎引擎照原值保留', async () => {
    customModels = [{
      id: 'mine', name: 'mine', description: '', systemPrompt: '', config: { base_model: 'm-second' },
    }];
    render(<ModelStudio />);
    await waitForLoaded();
    const config = await saveAndReadConfig();
    expect(config.base_model).toBe('m-second');
  });
});

describe('ModelStudio：基礎引擎選單和靈魂頁同一套規則', () => {
  it('不列代理、human 與舊靈魂路由；預設是第一個一般模型', async () => {
    const mixed = [
      { id: 'Alice', owned_by: 'proxy', is_agent: true },
      { id: 'Human', owned_by: 'human' },
      { id: 'ToukaSoulGhost', owned_by: 'touka' },
      { id: 'm-first', owned_by: 'openai' },
      { id: 'm-second', owned_by: 'anthropic' },
    ];
    mockFetchTouka.mockImplementation((_url: string, path: string) =>
      ok(path === '/v1/models' ? { data: mixed } : path === '/v1/ui/custom_models' ? { models: [] } : {}));
    render(<ModelStudio />);
    await waitForLoaded();
    const select = screen.getByRole('option', { name: 'm-first' }).closest('select')!;
    expect(within(select).getAllByRole('option').map(o => o.getAttribute('value')))
      .toEqual(['m-first', 'm-second']);
    expect((await saveAndReadConfig()).base_model).toBe('m-first');
  });
});

describe('ModelStudio：建立時撞名（成果審 R24）', () => {
  it('存檔被撞名擋下時顯示撞到的 ID，不說存好了', async () => {
    const { toast } = await import('sonner');
    mockFetchTouka.mockImplementation((_url: string, path: string, opts?: RequestInit) => {
      if (path === '/v1/models') return ok({ data: MODEL_LIST });
      if (path === '/v1/ui/custom_models') return ok({ models: [] });
      if (path === '/v1/tools_stats') return ok({ tools: [] });
      if (String(path).startsWith('/v1/ui/custom_models/') && opts?.method === 'POST') {
        return Promise.resolve(Response.json({ detail: {
          code: 'AGENT_ID_COLLECTION_COLLISION', id: 1416, collides_with: 'zz_taken',
        } }, { status: 409 }));
      }
      return ok({});
    });
    render(<ModelStudio />);
    await waitForLoaded();
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('zz_taken')));
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe('ModelStudio：改名失敗就停下（舊審查報告丙-2）', () => {
  it('改名回 500 時不再對新 ID 存檔，並顯示錯誤', async () => {
    const { toast } = await import('sonner');
    customModels = [{
      id: 'mine', name: 'mine', description: '', systemPrompt: '', config: { base_model: 'm-first' },
    }];
    mockFetchTouka.mockImplementation((_url: string, path: string) => {
      if (path === '/v1/models') return ok({ data: MODEL_LIST });
      if (path === '/v1/ui/custom_models') return ok({ models: customModels });
      if (path === '/v1/tools_stats') return ok({ tools: [] });
      if (String(path).endsWith('/rename')) {
        return Promise.resolve(Response.json({ detail: { code: 'SYSTEM_ERROR', id: 1000 } }, { status: 500 }));
      }
      return ok({});
    });
    render(<ModelStudio />);
    await waitForLoaded();
    const nameInput = screen.getAllByDisplayValue('mine').find((el) => el.tagName === 'INPUT')!;
    fireEvent.change(nameInput, { target: { value: 'renamed' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    const saves = mockFetchTouka.mock.calls.filter(([, path, opts]) =>
      /^\/v1\/ui\/custom_models\/[^/]+$/.test(String(path)) && opts?.method === 'POST');
    expect(saves).toHaveLength(0);
    expect(toast.success).not.toHaveBeenCalled();
  });

  // 撞名以外的 409（個人空間是連結、別的代理人正在重置，ADR-0293）依錯誤碼說原因，不說 ID 已存在
  it.each([
    ['AGENT_DRIVE_LINKED', 1421, '個人空間被換成了連結'],
    ['AGENT_RESET_IN_PROGRESS', 1415, '正在進行'],
  ])('改名回 409 %s 時說明原因', async (code, id, expected) => {
    const { toast } = await import('sonner');
    customModels = [{
      id: 'mine', name: 'mine', description: '', systemPrompt: '', config: { base_model: 'm-first' },
    }];
    mockFetchTouka.mockImplementation((_url: string, path: string) => {
      if (path === '/v1/models') return ok({ data: MODEL_LIST });
      if (path === '/v1/ui/custom_models') return ok({ models: customModels });
      if (path === '/v1/tools_stats') return ok({ tools: [] });
      if (String(path).endsWith('/rename')) {
        return Promise.resolve(Response.json({ detail: { code, id } }, { status: 409 }));
      }
      return ok({});
    });
    render(<ModelStudio />);
    await waitForLoaded();
    const nameInput = screen.getAllByDisplayValue('mine').find((el) => el.tagName === 'INPUT')!;
    fireEvent.change(nameInput, { target: { value: 'renamed' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining(expected)));
    const saves = mockFetchTouka.mock.calls.filter(([, path, opts]) =>
      /^\/v1\/ui\/custom_models\/[^/]+$/.test(String(path)) && opts?.method === 'POST');
    expect(saves).toHaveLength(0);
  });
});

/** 自訂模型的改名與存檔請求，依送出順序。 */
function renameAndSaveCalls(): string[] {
  return mockFetchTouka.mock.calls
    .filter(([, path, opts]) => String(path).startsWith('/v1/ui/custom_models/') && opts?.method === 'POST')
    .map(([, path, opts]) => {
      const p = String(path);
      return p.endsWith('/rename') ? `${p} -> ${JSON.parse(opts.body as string).new_id}` : p;
    });
}

describe('ModelStudio：改名成功後記下新 ID（舊審查報告丙-2）', () => {
  it('改名成功、存檔失敗之後重試：不再送一次改名，直接存到新 ID，沒存的修改還在', async () => {
    const { toast } = await import('sonner');
    customModels = [{
      id: 'mine', name: 'mine', description: '', systemPrompt: 'old prompt', config: { base_model: 'm-first' },
    }];
    let saves = 0;
    mockFetchTouka.mockImplementation((_url: string, path: string, opts?: RequestInit) => {
      if (path === '/v1/models') return ok({ data: MODEL_LIST });
      if (path === '/v1/ui/custom_models') return ok({ models: customModels });
      if (path === '/v1/tools_stats') return ok({ tools: [] });
      if (String(path).endsWith('/rename')) return ok({ status: 'success' });
      if (String(path).startsWith('/v1/ui/custom_models/') && opts?.method === 'POST') {
        saves += 1;
        if (saves === 1) {
          return Promise.resolve(Response.json({ detail: { code: 'SYSTEM_ERROR', id: 1000 } }, { status: 500 }));
        }
      }
      return ok({});
    });
    window.localStorage.setItem('touka_studio_active_id', JSON.stringify('mine'));
    render(<ModelStudio />);
    await waitForLoaded();
    const nameInput = screen.getAllByDisplayValue('mine').find((el) => el.tagName === 'INPUT')!;
    fireEvent.change(nameInput, { target: { value: 'renamed' } });
    fireEvent.change(screen.getByDisplayValue('old prompt'), { target: { value: 'new prompt' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(renameAndSaveCalls()).toEqual([
      '/v1/ui/custom_models/mine/rename -> renamed',
      '/v1/ui/custom_models/renamed',
      '/v1/ui/custom_models/renamed',
    ]);
    const retried = mockFetchTouka.mock.calls.filter(([, path, opts]) =>
      path === '/v1/ui/custom_models/renamed' && opts?.method === 'POST').at(-1)!;
    expect(JSON.parse(retried[2].body as string).systemPrompt).toBe('new prompt');
  });
});

/** 按存檔，等到第 times 次說存好了。 */
async function save(times = 1) {
  const { toast } = await import('sonner');
  fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(times));
}

const nameInput = () => document.querySelector('input')!;
const typeName = (name: string) => fireEvent.change(nameInput(), { target: { value: name } });
const picker = () => screen.getAllByRole('combobox')[0] as HTMLSelectElement;
const listed = () => within(picker()).getAllByRole('option').map((o) => o.textContent);
const addNew = () => fireEvent.click(screen.getByTitle('建立新模型'));
/** 讓頁面把排隊中的重讀都跑完（有的話）。 */
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 50)); });

describe('ModelStudio：還沒存的不會不見', () => {
  const saved = (id: string, name = id) => ({ id, name, description: '', systemPrompt: `${id} prompt`, config: {} });

  it.each([['沒有自訂模型時', []], ['已經有一個時', [saved('mine')]]])('%s，按「＋」的新模型還在', async (_when, models) => {
    customModels = models;
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    addNew();
    await settle();
    expect(nameInput()).toHaveValue('新建自定義模型');
    expect(listed()).toContain('新建自定義模型');
  });

  it('改到一半切去別的模型再切回來，改的還在', async () => {
    customModels = [saved('one'), saved('two')];
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    fireEvent.change(screen.getByDisplayValue('one prompt'), { target: { value: 'half done' } });
    fireEvent.change(picker(), { target: { value: 'two' } });
    await settle();
    expect(screen.getByDisplayValue('two prompt')).toBeInTheDocument();
    fireEvent.change(picker(), { target: { value: 'one' } });
    await settle();
    expect(screen.getByDisplayValue('half done')).toBeInTheDocument();
  });

  it('存好新模型後停在它上面，別的模型沒存的修改還在', async () => {
    customModels = [saved('one')];
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    fireEvent.change(screen.getByDisplayValue('one prompt'), { target: { value: 'half done' } });
    addNew();
    typeName('fresh');
    const unsaved = picker().value;
    addNew(); // 再加一個：要存的就不是清單第一個，停對地方才看得出來
    fireEvent.change(picker(), { target: { value: unsaved } });
    await save();
    await settle();
    expect(renameAndSaveCalls()).toEqual(['/v1/ui/custom_models/fresh']);
    expect([picker().value, nameInput().value]).toEqual(['fresh', 'fresh']);
    fireEvent.change(picker(), { target: { value: 'one' } });
    await settle();
    expect(screen.getByDisplayValue('half done')).toBeInTheDocument();
  });
});

describe('ModelStudio：刪除時新增的', () => {
  it('存檔和刪除還沒回來時，兩顆按鈕都先不能按', async () => {
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    const saveButton = screen.getByRole('button', { name: /Save Config/ });
    for (const pressed of [saveButton, deleteButton()]) {
      fireEvent.click(pressed);
      expect(saveButton).toBeDisabled();
      expect(deleteButton()).toBeDisabled();
      await settle();
      expect(saveButton).toBeEnabled();
      expect(deleteButton()).toBeEnabled();
    }
  });

  it('刪除還沒回來就按「＋」：新模型還在', async () => {
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    fireEvent.click(deleteButton());
    addNew();
    await settle();
    expect(listed()).toEqual(['新建自定義模型']);
  });
});

describe('ModelStudio：存檔不會把模型換成另一個', () => {
  it('名稱只有假名的新模型：存幾次都是同一個 ID', async () => {
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    typeName('さくら');
    await save();
    await new Promise((r) => setTimeout(r, 5)); // 時間往前走，重新編號的話 ID 會不同
    await save(2);
    const calls = renameAndSaveCalls();
    expect(calls).toHaveLength(2);
    expect(calls[0]).toMatch(/custom-/);
    expect(calls[1]).toBe(calls[0]);
    const created = mockFetchTouka.mock.calls.filter(([, , opts]) => opts?.method === 'POST')
      .map(([, , opts]) => JSON.parse(opts.body as string).create_only);
    expect(created).toEqual([true, false]); // 第二次是更新，不然後端會說已經有了
  });

  it.each([
    ['名稱沒改', 'old-id', 'さくらAI', 'さくらAI', ['/v1/ui/custom_models/old-id']],
    ['改成只有假名', 'mine', 'mine', 'さくら', ['/v1/ui/custom_models/mine']],
    ['改成別的名稱', 'mine', 'mine', 'other', ['/v1/ui/custom_models/mine/rename -> other', '/v1/ui/custom_models/other']],
  ])('%s', async (_case, id, name, typed, expected) => {
    customModels = [{ id, name, description: '', systemPrompt: '', config: {} }];
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    typeName(typed);
    await save();
    expect(renameAndSaveCalls()).toEqual(expected);
  });

  const open = async (...ids: string[]) => {
    customModels = ids.map((id) => ({ id, name: id, description: '', systemPrompt: '', config: {} }));
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
  };
  const clickSave = () => fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));

  it.each([
    ['既有的', () => {}, '/v1/ui/custom_models/one'],
    ['改名的', () => typeName('renamed'), '/v1/ui/custom_models/renamed'],
    ['新的', () => { addNew(); typeName('fresh'); }, '/v1/ui/custom_models/fresh'],
  ])('存檔時切去別的模型：%s存好後不會被拉回來', async (_which, prepare, last) => {
    await open('one', 'two');
    prepare();
    clickSave();
    fireEvent.change(picker(), { target: { value: 'two' } });
    await settle();
    expect(renameAndSaveCalls().at(-1)).toBe(last);
    expect(picker().value).toBe('two');
  });

  it('存檔途中又改名稱：下一次存檔照新的名稱改名', async () => {
    await open('one');
    clickSave();
    typeName('later');
    await settle();
    clickSave();
    await settle();
    expect(renameAndSaveCalls()).toEqual([
      '/v1/ui/custom_models/one', '/v1/ui/custom_models/one/rename -> later', '/v1/ui/custom_models/later',
    ]);
  });

  it('連按兩次存檔只送一次，新模型不會多出一個', async () => {
    await open();
    typeName('さくら');
    clickSave();
    clickSave();
    await settle();
    expect(renameAndSaveCalls()).toHaveLength(1);
    expect(screen.getByRole('button', { name: /Save Config/ })).toBeEnabled();
  });

  it('ID 有特殊字元時照樣存到、刪到它自己', async () => {
    await open('a#b');
    await save();
    expect(renameAndSaveCalls()).toEqual(['/v1/ui/custom_models/a%23b']);
    fireEvent.click(deleteButton());
    await waitFor(() => expect(deleteCalls()).toEqual(['/v1/ui/custom_models/a%23b']));
  });

  it('清單裡的同名模型其實已經不在了：存好後只列一個', async () => {
    await open('one');
    addNew();
    typeName('one');
    await save();
    await settle();
    expect(listed()).toEqual(['one']);
  });

  it('改名成功、存檔失敗後把名稱改回去：後端也改回原本的 ID', async () => {
    const { toast } = await import('sonner');
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    const routes = mockFetchTouka.getMockImplementation()!;
    let failed = false;
    mockFetchTouka.mockImplementation((url: string, path: string, opts?: RequestInit) => {
      if (path !== '/v1/ui/custom_models/renamed' || failed) return routes(url, path, opts);
      failed = true;
      return Promise.resolve(Response.json({ detail: { code: 'SYSTEM_ERROR', id: 1000 } }, { status: 500 }));
    });
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    typeName('renamed');
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    typeName('mine');
    await save();
    expect(renameAndSaveCalls().slice(2)).toEqual([
      '/v1/ui/custom_models/renamed/rename -> mine', '/v1/ui/custom_models/mine',
    ]);
  });

  it('新的要後端擋同名：說 ID 已經有了，新模型還在；存既有的不擋', async () => {
    const { toast } = await import('sonner');
    const routes = mockFetchTouka.getMockImplementation()!;
    mockFetchTouka.mockImplementation((url: string, path: string, opts?: RequestInit) => (
      opts?.method === 'POST' && JSON.parse(opts.body as string).create_only
        ? Promise.resolve(Response.json({ detail: { code: 'MODEL_ALREADY_EXISTS', id: 1403 } }, { status: 409 }))
        : routes(url, path, opts)));
    await open('mine');
    await save();
    addNew();
    typeName('mine');
    clickSave();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(errorMsg('MODEL_ALREADY_EXISTS')));
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(listed()).toEqual(['mine', 'mine']);
    expect(renameAndSaveCalls()).toHaveLength(2);
  });
});

/** 標題列的刪除鈕（只有垃圾桶圖示，沒有文字）。 */
function deleteButton(): HTMLElement {
  return document.querySelector('[class*="lucide-trash"]')!.closest('button')!;
}

function deleteCalls(): string[] {
  return mockFetchTouka.mock.calls
    .filter(([, , opts]) => opts?.method === 'DELETE')
    .map(([, path]) => String(path));
}

describe('ModelStudio：刪除送後端記著的 ID、失敗就留著（舊審查報告丙-2）', () => {
  function serve(handlers: { rename?: number; save?: number; del?: number }) {
    mockFetchTouka.mockImplementation((_url: string, path: string, opts?: RequestInit) => {
      if (path === '/v1/models') return ok({ data: MODEL_LIST });
      if (path === '/v1/ui/custom_models') return ok({ models: customModels });
      if (path === '/v1/tools_stats') return ok({ tools: [] });
      const status = String(path).endsWith('/rename') ? handlers.rename
        : opts?.method === 'DELETE' ? handlers.del
          : opts?.method === 'POST' ? handlers.save : undefined;
      if (status && status >= 400) {
        return Promise.resolve(Response.json({ detail: { code: 'SYSTEM_ERROR', id: 1000 } }, { status }));
      }
      return ok({});
    });
  }

  it('改名成功、存檔失敗之後刪除：刪的是改名後的 ID', async () => {
    const { toast } = await import('sonner');
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    serve({ save: 500 });
    window.localStorage.setItem('touka_studio_active_id', JSON.stringify('mine'));
    render(<ModelStudio />);
    await waitForLoaded();
    const nameInput = screen.getAllByDisplayValue('mine').find((el) => el.tagName === 'INPUT')!;
    fireEvent.change(nameInput, { target: { value: 'renamed' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Config/ }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());

    fireEvent.click(deleteButton());
    await waitFor(() => expect(deleteCalls()).toEqual(['/v1/ui/custom_models/renamed']));
  });

  it('後端刪除失敗：顯示錯誤，模型還在畫面上', async () => {
    const { toast } = await import('sonner');
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    serve({ del: 500 });
    render(<ModelStudio />);
    await waitForLoaded();
    fireEvent.click(deleteButton());
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(deleteCalls()).toEqual(['/v1/ui/custom_models/mine']);
    expect(screen.getAllByDisplayValue('mine').some((el) => el.tagName === 'INPUT')).toBe(true);
  });

  it('後端回 404（已經被刪掉了）：從畫面拿掉，不顯示錯誤', async () => {
    const { toast } = await import('sonner');
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config: {} }];
    serve({ del: 404 });
    render(<ModelStudio />);
    await waitForLoaded();
    customModels = []; // 別的分頁已經刪掉了：之後重新載入的清單裡沒有它
    fireEvent.click(deleteButton());
    await waitFor(() => expect(
      screen.queryAllByDisplayValue('mine').filter((el) => el.tagName === 'INPUT'),
    ).toHaveLength(0));
    expect(deleteCalls()).toEqual(['/v1/ui/custom_models/mine']);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('還沒存過的新模型：只在畫面上拿掉，不送刪除', async () => {
    const { toast } = await import('sonner');
    serve({});
    render(<ModelStudio />);
    await waitForLoaded();
    await act(async () => {
      fireEvent.click(deleteButton());
    });
    expect(deleteCalls()).toEqual([]);
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe('ModelStudio：工具勾選和靈魂頁用同一份清單（ADR-0361 修訂）', () => {
  const STATS = {
    builtin_schemas: [{ function: { name: 'read', description: '讀檔' } }],
    memory_schemas: [{ function: { name: 'memory_tools', description: '記憶' } }],
    mcp_schemas: [], tool_companions: {},
  };
  const base = (config: Record<string, unknown>, extra: Record<string, unknown> = {}) => {
    customModels = [{ id: 'mine', name: 'mine', description: '', systemPrompt: '', config, ...extra }];
    const routes = mockFetchTouka.getMockImplementation()!;
    mockFetchTouka.mockImplementation((url: string, path: string, opts?: RequestInit) =>
      path === '/v1/tools_stats' ? ok(STATS) : routes(url, path, opts));
  };

  it('列得出工具，勾選後存得進去', async () => {
    base({ enabled_tools: [] });
    render(<ModelStudio />);
    await waitForLoaded();
    expect(screen.getByText(/不勾任何工具代表全部可用/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'read' }));
    expect(screen.getByRole('button', { name: 'memory_tools' })).toHaveAttribute('aria-pressed', 'false');
    expect((await saveAndReadConfig()).enabled_tools).toEqual(['read']);
  });

  it('設定檔壞了：提醒要重選；存檔用原本的 ID、不改名，存好提醒就消失', async () => {
    base({}, { id: 'custom-123', name: 'custom-123', config_problem: 'broken' });
    render(<ModelStudio />);
    await waitForLoaded();
    expect(screen.getByRole('alert')).toHaveTextContent('一個工具都不勾就存檔，會變成全部工具都能用');
    await save();
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    await save(2); // 再存一次也不改名：ID 不是從名稱來的
    expect(renameAndSaveCalls()).toEqual(Array(2).fill('/v1/ui/custom_models/custom-123'));
  });

  it('設定檔壞了、重建時順便改名：之後再存也還是原本的 ID', async () => {
    base({}, { id: 'custom-123', name: 'custom-123', config_problem: 'broken' });
    render(<ModelStudio />);
    await waitForLoaded();
    await settle();
    typeName('renamed');
    await save();
    await save(2);
    expect(renameAndSaveCalls()).toEqual(Array(2).fill('/v1/ui/custom_models/custom-123'));
  });

  it('設定檔暫時打不開：不給存，不然原本的工具限制會不見', async () => {
    base({}, { config_problem: 'locked' });
    render(<ModelStudio />);
    await waitForLoaded();
    expect(screen.getByRole('alert')).toHaveTextContent('現在不能存檔');
    expect(screen.getByRole('button', { name: /Save Config/ })).toBeDisabled();
  });

  it('設定檔正常時不提醒', async () => {
    base({}, { config_problem: null });
    render(<ModelStudio />);
    await waitForLoaded();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('button', { name: /Save Config/ })).toBeEnabled();
  });
});

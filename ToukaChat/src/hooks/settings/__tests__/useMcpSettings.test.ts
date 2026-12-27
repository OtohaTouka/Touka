import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()),
  logSSOTError: vi.fn(),
  errorMsg: (c: string) => c,
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

import { fetchTouka } from '@/lib/connections';
import { toast } from 'sonner';
import { useMcpSettings } from '../useMcpSettings';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;

describe('useMcpSettings 隔離重啟', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetch.mockReset();
  });
  const ack = {
    isolation_ack: 'executor' as const,
    features: ['fs', 'signal'],
    generation: 7,
    bound: 'a'.repeat(64),
  };

  it('等待有專屬提示，刷新清單且解除忙碌', async () => {
    mockFetch
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: 'waiting' })),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ servers: [] })));
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => {
      expect(await result.current.restartMcpServer('files')).toBe(false);
    });
    expect(toast.warning).toHaveBeenCalledWith(
      '「files」仍在等待隔離環境，請查看伺服器的隔離狀態與恢復方式。',
    );
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
    expect(mockFetch).toHaveBeenLastCalledWith('http://x', '/v1/mcp/list');
    expect(result.current.restartingKeys.size).toBe(0);
  });

  it('手動啟動送完整同意，後續一般重啟不沿用', async () => {
    mockFetch.mockImplementation(
      async (_url, path) =>
        new Response(
          JSON.stringify(
            path.endsWith('/restart')
              ? { status: 'restarted' }
              : { servers: [] },
          ),
        ),
    );
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => {
      await result.current.restartMcpServer('a/b', ack);
    });
    expect(mockFetch).toHaveBeenCalledWith(
      'http://x',
      '/v1/mcp/a%2Fb/restart',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ack),
      },
    );
    mockFetch.mockClear();
    await act(async () => {
      await result.current.restartMcpServer('a/b');
    });
    expect(mockFetch.mock.calls[0][2]).toEqual({ method: 'POST' });
  });

  it.each([
    [
      'mcp_not_waiting_isolation',
      '這台伺服器現在沒有在等隔離環境，不需要手動啟動。',
    ],
    ['mcp_isolation_ack_mismatch', '啟動方式已經改變，請重新確認後再啟動。'],
    ['mcp_entry_changed', '這台伺服器的設定剛被改過，請重新確認後再試一次。'],
  ])('拒絕 %s 翻譯並刷新，不重送舊同意', async (message, expected) => {
    mockFetch
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: { message } }), { status: 422 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ servers: [] })));
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => {
      expect(await result.current.restartMcpServer('files', ack)).toBe(false);
    });
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(expected);
    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(mockFetch).toHaveBeenLastCalledWith('http://x', '/v1/mcp/list');
    expect(result.current.restartingKeys.size).toBe(0);
  });
});

describe('useMcpSettings 重啟忙碌提示', () => {
  beforeEach(() => vi.clearAllMocks());

  it('busy 顯示專屬翻譯、刷新清單並解除重啟中狀態', async () => {
    mockFetch
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: 'busy' }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ servers: [] }) });
    const { result } = renderHook(() => useMcpSettings());
    let ok: boolean | undefined;
    await act(async () => { ok = await result.current.restartMcpServer('files'); });
    expect(ok).toBe(false);
    expect(toast.warning).toHaveBeenCalledWith('「files」正在重新連線，請稍後再試。');
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
    expect(mockFetch).toHaveBeenLastCalledWith('http://x', '/v1/mcp/list');
    expect(result.current.restartingKeys.has('files')).toBe(false);
  });
});

/** 讀過一次清單的 hook：沒讀到之前不能存檔。 */
async function loaded(config: object = { mcpServers: {} }) {
  const reply = async (path: string) => new Response(JSON.stringify(path.endsWith('/ui/config') ? config : {}));
  const previous = mockFetch.getMockImplementation();
  mockFetch.mockImplementation((_url: string, path: string) => reply(path));
  const hook = renderHook(() => useMcpSettings());
  await act(async () => { await hook.result.current.fetchMcpData(); });
  mockFetch.mockReset();
  if (previous) mockFetch.mockImplementation(previous);
  return hook;
}

describe('設定檔讀不出來或有幾台看不懂（ADR-0361）', () => {
  const good = { command: 'node', args: ['a.js'] };
  const broken = { name: 'broken', where: 'type', kind: 'extra_forbidden' };
  const refusal = () => new Response(
    JSON.stringify({ detail: { code: 'CONFIG_UNREADABLE', file: 'server_config.json', where: 'mcpServers' } }),
    { status: 409 },
  );
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetch.mockReset();
  });

  it.each([
    ['讀不懂', async () => refusal(), 'server_config.json'],
    ['沒有回應', async () => { throw new Error('down'); }, 'CONFIG_LOAD_FAILED'],
    ['其他錯誤', async () => new Response('', { status: 500 }), 'CONFIG_LOAD_FAILED'],
  ])('%s：說明原因，而且存檔不送出（不然會刪掉全部）', async (_name, config, shown) => {
    mockFetch.mockImplementation((_url: string, path: string) =>
      path.endsWith('/ui/config') ? config() : Promise.resolve(new Response('{}')));
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => { await result.current.fetchMcpData(); });
    expect(result.current.mcpLoadProblem).toContain(shown);
    mockFetch.mockClear();

    let ok = true;
    await act(async () => { ok = await result.current.saveMcpConfig({ good }); });

    expect(ok).toBe(false);
    expect(mockFetch).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith(result.current.mcpLoadProblem);
  });

  it('還沒讀到清單就存：不送出', async () => {
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => { await result.current.saveMcpConfig({ good }); });
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('列出看不懂的；存別台時不點名它，它還在清單上', async () => {
    const { result } = await loaded({ mcpServers: { good }, invalid_servers: [broken] });
    expect(result.current.invalidMcpServers).toEqual([broken]);
    expect(result.current.mcpConfig).toEqual({ good });
    mockFetch.mockImplementation(async () => new Response('{}'));

    await act(async () => { await result.current.saveMcpConfig({ good, more: good }); });

    expect(JSON.parse(mockFetch.mock.calls[0][2].body)).toEqual({ mcpServers: { good, more: good } });
    expect(result.current.invalidMcpServers).toEqual([broken]);
  });

  it('點名才刪；同名的新設定也算修好', async () => {
    const other = { ...broken, name: 'other' };
    const { result } = await loaded({ mcpServers: {}, invalid_servers: [broken, other] });
    mockFetch.mockImplementation(async () => new Response('{}'));

    await act(async () => { await result.current.saveMcpConfig({}, ['broken']); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body).remove_invalid).toEqual(['broken']);
    expect(result.current.invalidMcpServers).toEqual([other]);

    await act(async () => { await result.current.saveMcpConfig({ other: good }); });
    expect(result.current.invalidMcpServers).toEqual([]);
  });

  it('存檔或同步時才發現：錯誤說出原因', async () => {
    const { result } = await loaded();
    mockFetch.mockImplementation(async () => refusal());
    await act(async () => { await result.current.saveMcpConfig({}); });
    await act(async () => { await result.current.syncMcpHub(); });
    expect(toast.error).toHaveBeenCalledTimes(2);
    for (const [message] of vi.mocked(toast.error).mock.calls) expect(message).toContain('server_config.json');
  });
});

describe('useMcpSettings 換了去處要重填金鑰（ADR-0361 決定 14 修訂）', () => {
  it('後端拒絕：說出是哪幾台，回 false，畫面上的設定不變', async () => {
    vi.clearAllMocks();
    const old = { mail: { url: 'https://a.test/mcp', env: { K: '••••••••' } } };
    const { result } = await loaded({ mcpServers: old });
    const detail = { code: 'SECRET_REENTRY_REQUIRED', names: 'mail, notes' };
    mockFetch.mockImplementation(
      async () => new Response(JSON.stringify({ detail }), { status: 409 }));

    let ok = true;
    const moved = { mail: { ...old.mail, url: 'https://b.test/mcp' } };
    await act(async () => { ok = await result.current.saveMcpConfig(moved); });

    expect(ok).toBe(false);
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('「mail, notes」'));
    expect(result.current.mcpConfig).toEqual(old);
  });
});

describe('useMcpSettings 失敗回饋（P2）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('saveMcpConfig 非 ok → toast.error(CONFIG_SAVE_FAILED) 且回 false', async () => {
    const { result } = await loaded();
    mockFetch.mockResolvedValue({ ok: false });
    let ok = true;
    await act(async () => { ok = await result.current.saveMcpConfig({}); });
    expect(ok).toBe(false);
    expect(toast.error).toHaveBeenCalled();
  });

  it('saveMcpConfig 成功 → 回 true 且不跳 error toast', async () => {
    const { result } = await loaded();
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({ servers: [] }) });
    let ok = false;
    await act(async () => { ok = await result.current.saveMcpConfig({}); });
    expect(ok).toBe(true);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('syncMcpHub 非 ok → toast.error(CONFIG_SAVE_FAILED)', async () => {
    mockFetch.mockResolvedValue({ ok: false });
    const { result } = renderHook(() => useMcpSettings());
    await act(async () => { await result.current.syncMcpHub(); });
    expect(toast.error).toHaveBeenCalled();
  });
});

// 存檔回應的 isolation_cleared（McpConfigSaveResponse）：程式改了的伺服器，人給的額外資料夾已被清掉。
describe('useMcpSettings 存檔後的 isolation_cleared 提示', () => {
  beforeEach(() => vi.clearAllMocks());

  it('有被清掉的伺服器 → toast.warning 列出每一台', async () => {
    const { result } = await loaded();
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ status: 'success', isolation_cleared: ['files', 'git'] }),
    });
    await act(async () => { await result.current.saveMcpConfig({}); });
    expect(toast.warning).toHaveBeenCalledTimes(1);
    const message = (toast.warning as ReturnType<typeof vi.fn>).mock.calls[0][0] as string;
    expect(message).toContain('額外允許的資料夾');
    expect(message).toContain('files');
    expect(message).toContain('git');
  });

  it('沒有被清掉的（空清單或舊後端沒帶欄位）→ 不提示', async () => {
    const { result } = await loaded();
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({ status: 'success', isolation_cleared: [] }) });
    await act(async () => { await result.current.saveMcpConfig({}); });
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({ status: 'success' }) });
    await act(async () => { await result.current.saveMcpConfig({}); });
    expect(toast.warning).not.toHaveBeenCalled();
  });
});

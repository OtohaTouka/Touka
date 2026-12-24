/**
 * 離開許可的開關與名單（ADR-0374）：儲存前先重讀，只套你改過的，
 * 所以早先開著的設定分頁不會把別處取消的帳號、關掉的開關或放寬帶回來。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/error_handler')>(), logSSOTError: vi.fn(),
}));

import { toast } from 'sonner';
import { fetchTouka } from '@/lib/connections';
import { errorMsg } from '@/lib/error_handler';
import type { AwayPermitConfig, User } from '@/lib/types';
import zhTW from '@/locales/zh-TW/translation.json';
import { useAwayPermitSettings } from '../useAwayPermitSettings';

const text = zhTW.settings.away_permit;
const USERS = [{ id: 'u1' }, { id: 'u2' }] as User[];
const limit = (max_total_usd: number) => ({ max_total_usd });

/** 伺服器現在的樣子；POST 只有 `away_permit` 真的存起來。 */
const server = {
  permit: {} as AwayPermitConfig,
  others: {} as Record<string, unknown>,
  readable: true,
  users: (() => new Response(JSON.stringify(USERS))) as () => Response,
  answer: (() => new Response('{}')) as () => Response,
  sent: [] as Record<string, unknown>[],
};

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(server, {
    permit: { enabled: true, accounts: { u1: limit(5) } },
    others: { quota: { daily_max: 7 }, relaxations: { readonly_commands: true } },
    readable: true,
    users: () => new Response(JSON.stringify(USERS)),
    answer: () => new Response('{}'),
    sent: [],
  });
  vi.mocked(fetchTouka).mockImplementation(async (_origin, path, init) => {
    if (path === '/v1/admin/users') return server.users();
    if (init?.method === 'POST') {
      server.sent.push(JSON.parse(String(init.body)));
      return server.answer();
    }
    if (!server.readable) throw new Error('offline');
    return new Response(JSON.stringify({ ...server.others, away_permit: server.permit }));
  });
});

async function opened() {
  const view = renderHook(() => useAwayPermitSettings());
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  return view.result;
}

const save = (result: Awaited<ReturnType<typeof opened>>) => act(async () => { await result.current.save(); });

describe('useAwayPermitSettings', () => {
  it('讀到設定與帳號；儲存送出改過的，其他設定照剛讀到的，之後畫面就是新的值', async () => {
    const result = await opened();
    expect(result.current).toMatchObject({ config: server.permit, users: USERS, draft: { accounts: {} } });
    act(() => { result.current.setAccount('u2', 3); });
    await save(result);
    const away_permit = { enabled: true, accounts: { u1: limit(5), u2: limit(3) } };
    expect(server.sent).toEqual([{ quota: { daily_max: 7 }, away_permit }]);
    expect(result.current).toMatchObject({ config: away_permit, draft: { accounts: {} }, saving: false });
    expect(toast.success).toHaveBeenCalledWith(text.saved);
  });

  it('舊分頁：別處取消的帳號、關掉的開關、改過的金額與放寬開關都不會回來', async () => {
    const result = await opened();
    server.permit = { enabled: false, accounts: { u3: limit(9) } }; // 別頁關掉開關、取消 u1、加了 u3
    server.others = { quota: { daily_max: 1 }, relaxations: { readonly_commands: false } };
    act(() => { result.current.setAccount('u2', 3); });
    await save(result);
    expect(server.sent).toEqual([
      { quota: { daily_max: 1 }, away_permit: { enabled: false, accounts: { u3: limit(9), u2: limit(3) } } },
    ]);
  });

  it('取消勾選就從名單拿掉；開關只在你動過才送你的', async () => {
    const result = await opened();
    act(() => { result.current.setAccount('u1', null); });
    act(() => { result.current.setEnabled(false); });
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: false, accounts: {} });
  });

  it('設定存好了、但有許可沒查完：說要再按一次；再按一次（沒有新的改動）照樣送', async () => {
    const result = await opened();
    act(() => { result.current.setEnabled(false); });
    server.answer = () => new Response(JSON.stringify({ detail: { code: 'PERSISTENCE_ERROR' } }), { status: 500 });
    await save(result);
    expect(toast.error).toHaveBeenCalledWith(text.save_unsure);
    expect(result.current).toMatchObject({ config: { enabled: false }, draft: { accounts: {} } });
    expect(result.current.draft.enabled).toBeUndefined();
    server.permit = { ...server.permit, enabled: false };
    server.answer = () => new Response('{}');
    await save(result);
    expect(server.sent[1].away_permit).toEqual(server.permit);
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['說得出原因', { detail: { code: 'AUTH_PERMISSION_DENIED' } }, 403, 'AUTH_PERMISSION_DENIED'],
    ['說不出原因', {}, 502, 'CONFIG_SAVE_FAILED'],
  ] as const)('沒存成（%s）：說明原因，改過的留著', async (_name, body, status, code) => {
    const result = await opened();
    act(() => { result.current.setAccount('u2', 3); });
    server.answer = () => new Response(JSON.stringify(body), { status });
    await save(result);
    expect(toast.error).toHaveBeenCalledWith(errorMsg(code));
    expect(result.current).toMatchObject({ config: server.permit, draft: { accounts: { u2: 3 } }, saving: false });
  });

  it('儲存前重讀不到：什麼都不送，改過的留著', async () => {
    const result = await opened();
    act(() => { result.current.setAccount('u2', 3); });
    server.readable = false;
    await save(result);
    expect(server.sent).toEqual([]);
    expect(toast.error).toHaveBeenCalledWith(errorMsg('CONFIG_SAVE_FAILED'));
    expect(result.current.draft.accounts).toEqual({ u2: 3 });
  });

  it('讀不到帳號清單：名單不變，只有開關改了', async () => {
    server.users = () => new Response('{}', { status: 500 });
    const result = await opened();
    expect(result.current).toMatchObject({ config: server.permit, users: null });
    act(() => { result.current.setEnabled(false); });
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: false, accounts: { u1: limit(5) } });
  });

  it('讀不到設定：沒有東西可以改', async () => {
    server.readable = false;
    const result = await opened();
    expect(result.current).toMatchObject({ config: null, users: USERS });
  });
});

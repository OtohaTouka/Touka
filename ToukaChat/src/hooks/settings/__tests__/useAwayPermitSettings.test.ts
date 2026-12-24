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
  answer: (() => new Response('{}')) as () => Response | Promise<Response>,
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
  return (await openedBeside()).result;
}
/** 同一頁還有別的卡片：`others(true)`＝別的卡片正在存。 */
async function openedBeside() {
  const view = renderHook((props: { saving: boolean }) => useAwayPermitSettings(props.saving), { initialProps: { saving: false } });
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  return { result: view.result, others: (saving: boolean) => view.rerender({ saving }) };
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

  it('舊分頁：別處取消的帳號，只改金額不會加回去；存好後畫面照實際的', async () => {
    const result = await opened();
    server.permit = { enabled: true, accounts: {} };
    act(() => { result.current.setAccount('u1', 3); });
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: true, accounts: {} });
    expect(result.current).toMatchObject({ config: { accounts: {} }, draft: { accounts: {} } });
    expect(result.current.config!.accounts).toEqual({});
  });

  it('還在名單上的，改金額照你改的；別處也改過金額時，以你剛存的為準', async () => {
    const result = await opened();
    server.permit = { enabled: true, accounts: { u1: limit(9) } };
    act(() => { result.current.setAccount('u1', 3); });
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: true, accounts: { u1: limit(3) } });
  });

  it.each([
    ['開', '等於沒動過，別處關掉的不會又打開', true],
    ['關', '你最後選的是關、畫面也寫著關，別處打開的照樣關掉', false],
  ] as const)('舊分頁：開關（原本是%s）切過去又切回來：%s', async (_name, _why, before) => {
    server.permit = { enabled: before, accounts: {} };
    const result = await opened();
    act(() => { result.current.setEnabled(!before); });
    expect(result.current.draft.enabled).toBe(!before);
    act(() => { result.current.setEnabled(before); });
    server.permit = { enabled: !before, accounts: {} };
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: false, accounts: {} });
  });

  const uncertain = () => new Response(JSON.stringify({ detail: { code: 'PERSISTENCE_ERROR' } }), { status: 500 });
  it.each([
    ['其實沒存', () => {}, uncertain],
    ['存好了、但有許可沒查完', () => { server.permit = { enabled: false, accounts: {} }; }, uncertain],
    ['存好了才斷線', () => { server.permit = { enabled: false, accounts: {} }; }, () => { throw new TypeError('Failed to fetch'); }],
    ['中間的代理等太久，回 504', () => {}, () => new Response('Gateway Timeout', { status: 504 })],
  ])('不確定有沒有全部生效（%s）：改過的留著，再按一次送出一樣的', async (_name, stored, answer) => {
    const result = await opened();
    act(() => { result.current.setEnabled(false); });
    act(() => { result.current.setAccount('u1', null); });
    server.answer = () => {
      stored();
      return answer();
    };
    await save(result);
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(text.save_unsure);
    expect(result.current.draft).toEqual({ enabled: false, accounts: { u1: null } });
    server.answer = () => new Response('{}');
    await save(result);
    expect(server.sent[1].away_permit).toEqual({ enabled: false, accounts: {} });
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(result.current).toMatchObject({ config: { enabled: false }, draft: { accounts: {} } });
  });

  it.each([
    ['原本開著，存的時候關掉', true, undefined, false],
    ['送出的是打開，存的時候又關掉', false, true, false],
  ] as const)('還在存的時候再改的不會不見（%s）：下一次儲存就送', async (_name, before, sent, last) => {
    server.permit = { enabled: before, accounts: {} };
    const result = await opened();
    act(() => { result.current.setAccount('u2', 3); });
    if (sent !== undefined) act(() => { result.current.setEnabled(sent); });
    let finish: (response: Response) => void = () => {};
    server.answer = () => new Promise<Response>((resolve) => { finish = resolve; });
    let saving = Promise.resolve();
    await act(async () => { saving = result.current.save(); });
    act(() => { result.current.setEnabled(last); });
    await act(async () => { finish(new Response('{}')); await saving; });
    expect(result.current.config).toEqual({ enabled: true, accounts: { u2: limit(3) } });
    expect(result.current.draft.enabled).toBe(last);
    server.permit = { enabled: true, accounts: { u2: limit(3) } };
    server.answer = () => new Response('{}');
    await save(result);
    expect(server.sent[1].away_permit).toEqual({ enabled: last, accounts: { u2: limit(3) } });
    expect(result.current.draft).toEqual({ accounts: {} });
  });

  it.each([
    ['說得出原因', { detail: { code: 'AUTH_PERMISSION_DENIED' } }, 403, 'AUTH_PERMISSION_DENIED'],
    ['伺服器說沒存進去', { detail: { code: 'CONFIG_SAVE_FAILED' } }, 500, 'CONFIG_SAVE_FAILED'],
    ['拒絕、說不出原因', {}, 413, 'CONFIG_SAVE_FAILED'],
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

  it('有沒有審查員看伺服器存的；別的卡片存好就再看一次，改過的和開頁時的名單不動', async () => {
    const { result, others } = await openedBeside();
    expect(result.current.hasReviewer).toBe(false);
    act(() => { result.current.setAccount('u1', 3); });
    server.others = { ...server.others, auto_review: { model: 'openai/gpt-5' } };
    server.permit = { enabled: false, accounts: {} }; // 別處這時也取消了 u1
    others(true);
    await act(async () => {});
    expect(result.current.hasReviewer).toBe(false);
    others(false);
    await waitFor(() => expect(result.current.hasReviewer).toBe(true));
    expect(result.current).toMatchObject({ config: { enabled: true, accounts: { u1: limit(5) } }, draft: { accounts: { u1: 3 } } });
    await save(result);
    expect(server.sent[0].away_permit).toEqual({ enabled: false, accounts: {} });
  });

  it('讀不到設定：沒有東西可以改', async () => {
    server.readable = false;
    const result = await opened();
    expect(result.current).toMatchObject({ config: null, users: USERS });
  });
});

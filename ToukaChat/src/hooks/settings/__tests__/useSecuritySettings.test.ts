/** 沒送放寬開關的存檔（ADR-0371）：請求裡沒有那一段、後端沿用現值，畫面上的值也留著。 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { fetchTouka } from '@/lib/connections';
import type { AutonomyConfig } from '@/lib/types';
import { useSecuritySettings } from '../useSecuritySettings';

const mockFetch = fetchTouka as ReturnType<typeof vi.fn>;
const SWITCHES = { card_waits_for_owner: true, readonly_commands: false };
const config = (daily: number, relaxations?: typeof SWITCHES) =>
  ({ quota: { daily_max: daily }, relaxations }) as unknown as AutonomyConfig;

describe('useSecuritySettings.saveAutonomy', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetch.mockImplementation(async () => new Response('{}'));
  });

  it('without the switches: they are not in the request and stay on screen', async () => {
    const { result } = renderHook(() => useSecuritySettings());
    act(() => result.current.setAutonomyConfig(config(7, SWITCHES)));
    await act(async () => { await result.current.saveAutonomy(config(9)); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body)).toEqual({ quota: { daily_max: 9 } });
    expect(result.current.autonomyConfig).toEqual(config(9, SWITCHES));
  });

  it('an old tab sends only the switch changed in it, not the others it still shows', async () => {
    const loaded = { ...SWITCHES, readonly_commands: true }; // 之後別的分頁把這一項關掉了
    mockFetch.mockImplementation(async (_url, path, options) =>
      new Response(JSON.stringify(path === '/v1/autonomy' && !options ? config(7, loaded) : {})));
    const { result } = renderHook(() => useSecuritySettings());
    await act(async () => { await result.current.fetchSecurityData(); });
    const save = async (switches: typeof SWITCHES) => {
      await act(async () => { await result.current.saveAutonomy(config(7, switches)); });
      return JSON.parse(mockFetch.mock.calls.at(-1)![2].body).relaxations;
    };
    expect(await save({ ...loaded, card_waits_for_owner: false })).toEqual({ card_waits_for_owner: false });
    expect(result.current.autonomyConfig?.relaxations).toEqual({ ...loaded, card_waits_for_owner: false });
    // 存成功的就是新的起點：再存一次別的，不重送上一次打開的；畫面上關著的每次都送
    expect(await save({ card_waits_for_owner: true, readonly_commands: true })).toEqual({ card_waits_for_owner: true });
    expect(await save({ card_waits_for_owner: true, readonly_commands: false })).toEqual({ readonly_commands: false });
  });

  it('a switch shown as off is always sent, so a stale tab really turns it off', async () => {
    // 載入時是關的，之後別的分頁把它打開：這裡看到關、按儲存，就要真的關
    mockFetch.mockImplementation(async (_url, path, options) =>
      new Response(JSON.stringify(path === '/v1/autonomy' && !options ? config(7, SWITCHES) : {})));
    const { result } = renderHook(() => useSecuritySettings());
    await act(async () => { await result.current.fetchSecurityData(); });
    for (let attempt = 0; attempt < 2; attempt += 1) {
      await act(async () => { await result.current.saveAutonomy(config(7, SWITCHES)); });
      expect(JSON.parse(mockFetch.mock.calls.at(-1)![2].body).relaxations).toEqual({ readonly_commands: false });
    }
  });

  it('a switch whose save failed is sent again', async () => {
    mockFetch.mockImplementation(async (_url, path, options) =>
      options ? new Response('{}', { status: 500 }) : new Response(JSON.stringify(path === '/v1/autonomy' ? config(7, SWITCHES) : {})));
    const { result } = renderHook(() => useSecuritySettings());
    await act(async () => { await result.current.fetchSecurityData(); });
    for (let attempt = 0; attempt < 2; attempt += 1) {
      await act(async () => { await result.current.saveAutonomy(config(7, { ...SWITCHES, card_waits_for_owner: false })); });
      expect(JSON.parse(mockFetch.mock.calls.at(-1)![2].body).relaxations).toEqual({ ...SWITCHES, card_waits_for_owner: false });
    }
  });

  it('a switch turned off whose answer got lost is sent when it is turned on again', async () => {
    // 後端存好了、回應沒收到：再打開時和載入時一樣，還是要送，不然後端留著關、畫面卻說開著
    mockFetch.mockImplementation(async (_url, path, options) => {
      if (options) throw new Error('connection lost');
      return new Response(JSON.stringify(path === '/v1/autonomy' ? config(7, SWITCHES) : {}));
    });
    const { result } = renderHook(() => useSecuritySettings());
    await act(async () => { await result.current.fetchSecurityData(); });
    await act(async () => { await result.current.saveAutonomy(config(7, { ...SWITCHES, card_waits_for_owner: false })); });
    await act(async () => { await result.current.saveAutonomy(config(7, SWITCHES)); });
    expect(JSON.parse(mockFetch.mock.calls.at(-1)![2].body).relaxations).toEqual(SWITCHES);
  });

  it('with the switches: they are sent and shown', async () => {
    const { result } = renderHook(() => useSecuritySettings());
    const changed = { ...SWITCHES, readonly_commands: true };
    act(() => result.current.setAutonomyConfig(config(7, SWITCHES)));
    await act(async () => { await result.current.saveAutonomy(config(7, changed)); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body).relaxations).toEqual(changed);
    expect(result.current.autonomyConfig?.relaxations).toEqual(changed);
  });

  // 離開許可（ADR-0374）由它自己那一塊存：舊分頁存別的設定時送出去，會把剛關掉的開關又打開
  it('the away permit section is never sent and what was read stays', async () => {
    const { result } = renderHook(() => useSecuritySettings());
    const read = { ...config(7), away_permit: { enabled: true, accounts: { u1: { max_total_usd: 5 } } } } as AutonomyConfig;
    await act(async () => { await result.current.saveAutonomy(read); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body)).toEqual({ quota: { daily_max: 7 } });
    expect(result.current.autonomyConfig).toEqual(read);
  });
});

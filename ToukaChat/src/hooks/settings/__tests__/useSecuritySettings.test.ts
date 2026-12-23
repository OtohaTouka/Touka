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

  it('with the switches: they are sent and shown', async () => {
    const { result } = renderHook(() => useSecuritySettings());
    const changed = { ...SWITCHES, readonly_commands: true };
    act(() => result.current.setAutonomyConfig(config(7, SWITCHES)));
    await act(async () => { await result.current.saveAutonomy(config(7, changed)); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body).relaxations).toEqual(changed);
    expect(result.current.autonomyConfig?.relaxations).toEqual(changed);
  });

  // 離開許可（ADR-0374）還沒有設定畫面：舊分頁存別的設定時送出去，會把剛關掉的開關又打開
  it('the away permit section is never sent and what was read stays', async () => {
    const { result } = renderHook(() => useSecuritySettings());
    const read = { ...config(7), away_permit: { enabled: true, accounts: { u1: { max_total_usd: 5 } } } } as AutonomyConfig;
    await act(async () => { await result.current.saveAutonomy(read); });
    expect(JSON.parse(mockFetch.mock.calls[0][2].body)).toEqual({ quota: { daily_max: 7 } });
    expect(result.current.autonomyConfig).toEqual(read);
  });
});

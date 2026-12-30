/**
 * 開著的對話跟上別處（live-refresh，ADR-0081 修訂 2026-12-08）：只在有訊號時才做事——
 * 別處正在跑（接上）、別處結束或被寫入（讀存檔換上）、切回前景（各檢查一次）。閒著不打請求。
 */
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LIVE_PULL_THROTTLE_MS } from '@/lib/session_activity';
import { useLiveSessionRefresh, type LiveSessionRefreshInput } from '../useLiveSessionRefresh';

const h = vi.hoisted(() => ({
  now: 1_000_000,
  streams: new Set<string>(),
  check: vi.fn(),
  pull: vi.fn(),
  listeners: [] as (() => void)[],
}));

vi.mock('@/lib/providers/StreamRegistryProvider', () => ({
  useStreamRegistry: () => ({ getStream: (id: string) => (h.streams.has(id) ? { sessionId: id } : undefined), checkSessionStream: h.check }),
}));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ pullStoredSession: h.pull }) }));
vi.mock('@/lib/time_utils', () => ({ getSystemEpoch: () => h.now }));
vi.mock('@/lib/connections', () => ({
  subscribeCredentialScope: (listener: () => void) => {
    h.listeners.push(listener);
    return () => { h.listeners = h.listeners.filter(item => item !== listener); };
  },
}));

const clearStale = vi.fn();
const base = (extra: Partial<LiveSessionRefreshInput> = {}): LiveSessionRefreshInput =>
  ({ sessionId: 'a', enabled: true, remoteStreams: [], inBackground: false, staleSessionId: null, clearStale, ...extra });

function mount(initial = base()) {
  return renderHook((input: LiveSessionRefreshInput) => useLiveSessionRefresh(input), { initialProps: initial });
}

async function settle() {
  await act(async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); });
}

function setVisibility(visibility: 'visible' | 'hidden', fire = true) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: visibility });
  if (fire) document.dispatchEvent(new Event('visibilitychange'));
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(next => { resolve = next; });
  return { promise, resolve };
}

beforeEach(() => {
  h.now = 1_000_000;
  h.streams = new Set();
  h.listeners = [];
  h.check.mockReset().mockResolvedValue(false);
  h.pull.mockReset().mockResolvedValue('current');
  clearStale.mockReset();
  setVisibility('visible', false);
});

afterEach(() => {
  Reflect.deleteProperty(document, 'visibilityState');
});

describe('閒著的對話', () => {
  it('沒有訊號就不打任何請求', async () => {
    mount();
    await settle();
    expect(h.check).not.toHaveBeenCalled();
    expect(h.pull).not.toHaveBeenCalled();
  });
});

describe('別處正在跑開著的這段', () => {
  it('接上（只接正在跑的），不讀存檔；別段在跑不管', async () => {
    const { rerender } = mount();
    rerender(base({ remoteStreams: ['b'] }));
    await settle();
    expect(h.check).not.toHaveBeenCalled();
    h.check.mockResolvedValue(true);
    rerender(base({ remoteStreams: ['b', 'a'] }));
    await settle();
    expect(h.check).toHaveBeenCalledExactlyOnceWith('a', { recheck: true });
    expect(h.pull).not.toHaveBeenCalled();
  });
});

describe('開著的這段開始有背景活動（心跳）', () => {
  it('開始時讀一次存檔，心跳寫的提示才在畫面上；還在跑的期間不重讀，下一次開始再讀', async () => {
    const { rerender } = mount();
    rerender(base({ inBackground: true }));
    await settle();
    expect(h.pull).toHaveBeenCalledExactlyOnceWith('a');
    expect(h.check).not.toHaveBeenCalled();
    rerender(base({ inBackground: true, remoteStreams: ['b'] }));
    await settle();
    expect(h.pull).toHaveBeenCalledOnce();
    rerender(base());
    rerender(base({ inBackground: true }));
    await settle();
    expect(h.pull).toHaveBeenCalledTimes(2);
  });

  it('本頁有這段的回覆在跑時不讀', async () => {
    h.streams.add('a');
    mount(base({ inBackground: true }));
    await settle();
    expect(h.pull).not.toHaveBeenCalled();
  });
});

describe('開著的這段在別處結束或被寫入（提示 stale）', () => {
  it('讀存檔換上；存檔和畫面一樣時清提示', async () => {
    const { rerender } = mount();
    rerender(base({ staleSessionId: 'a' }));
    await settle();
    expect(h.pull).toHaveBeenCalledExactlyOnceWith('a');
    expect(h.check).not.toHaveBeenCalled();
    expect(clearStale).toHaveBeenCalledOnce();
  });

  it.each(['replaced', 'skipped'])('結果是 %s 時不清提示（換上了版本會變；受保護的留給使用者）', async outcome => {
    h.pull.mockResolvedValue(outcome);
    const { rerender } = mount();
    rerender(base({ staleSessionId: 'a' }));
    await settle();
    expect(h.pull).toHaveBeenCalledOnce();
    expect(clearStale).not.toHaveBeenCalled();
  });

  it('提示是別段的不管', async () => {
    const { rerender } = mount();
    rerender(base({ staleSessionId: 'b' }));
    await settle();
    expect(h.pull).not.toHaveBeenCalled();
  });
});

describe('切回前景', () => {
  it('visibilitychange：先查有沒有在跑，沒接上再讀存檔', async () => {
    mount();
    setVisibility('visible');
    await settle();
    expect(h.check).toHaveBeenCalledExactlyOnceWith('a', { recheck: true });
    expect(h.pull).toHaveBeenCalledExactlyOnceWith('a');
  });

  it('接上了就不讀存檔', async () => {
    h.check.mockResolvedValue(true);
    mount();
    act(() => { window.dispatchEvent(new Event('focus')); });
    await settle();
    expect(h.check).toHaveBeenCalledOnce();
    expect(h.pull).not.toHaveBeenCalled();
  });

  it('focus 和 visibilitychange 一起來：節流時間內同一段只讀一次存檔，過了再讀', async () => {
    mount();
    setVisibility('visible');
    act(() => { window.dispatchEvent(new Event('focus')); });
    await settle();
    expect(h.check).toHaveBeenCalledTimes(2);
    expect(h.pull).toHaveBeenCalledOnce();
    h.now += LIVE_PULL_THROTTLE_MS;
    act(() => { window.dispatchEvent(new Event('focus')); });
    await settle();
    expect(h.pull).toHaveBeenCalledTimes(2);
  });

  it('前景讀到「一樣」也不清沒有出現過的提示', async () => {
    mount();
    setVisibility('visible');
    await settle();
    expect(clearStale).not.toHaveBeenCalled();
  });
});

describe('什麼時候不做', () => {
  it('分頁藏著：三種訊號都不做', async () => {
    const { rerender } = mount();
    setVisibility('hidden');
    rerender(base({ remoteStreams: ['a'], staleSessionId: 'a' }));
    act(() => { window.dispatchEvent(new Event('focus')); });
    await settle();
    expect(h.check).not.toHaveBeenCalled();
    expect(h.pull).not.toHaveBeenCalled();
  });

  it('本頁有這段的串流：不做', async () => {
    h.streams.add('a');
    const { rerender } = mount();
    rerender(base({ remoteStreams: ['a'], staleSessionId: 'a' }));
    setVisibility('visible');
    await settle();
    expect(h.check).not.toHaveBeenCalled();
    expect(h.pull).not.toHaveBeenCalled();
  });

  it('對話畫面沒開、或沒有開著的對話：不做', async () => {
    const { rerender } = mount(base({ enabled: false }));
    rerender(base({ enabled: false, remoteStreams: ['a'], staleSessionId: 'a' }));
    setVisibility('visible');
    rerender(base({ sessionId: '', remoteStreams: ['a'], staleSessionId: 'a' }));
    setVisibility('visible');
    await settle();
    expect(h.check).not.toHaveBeenCalled();
    expect(h.pull).not.toHaveBeenCalled();
  });
});

describe('同時只跑一個', () => {
  it('查串流還沒回來時提示出現：等它結束；接著讀的存檔在提示之後，「一樣」就清提示，不重複讀', async () => {
    const first = deferred<boolean>();
    h.check.mockReturnValueOnce(first.promise);
    const { rerender } = mount();
    setVisibility('visible');
    await settle();
    rerender(base({ staleSessionId: 'a' }));
    await settle();
    expect(h.pull).not.toHaveBeenCalled();
    first.resolve(false);
    await settle();
    expect(h.pull).toHaveBeenCalledOnce();
    expect(clearStale).toHaveBeenCalledOnce();
  });

  it('提示出現前就發出的讀取「一樣」不算數：排隊再讀一次，那次一樣才清', async () => {
    const early = deferred<string>();
    h.pull.mockReturnValueOnce(early.promise);
    const { rerender } = mount();
    setVisibility('visible');
    await settle();
    rerender(base({ staleSessionId: 'a' }));
    await settle();
    early.resolve('current');
    await settle();
    expect(h.pull).toHaveBeenCalledTimes(2);
    expect(clearStale).toHaveBeenCalledOnce();
  });
});

describe('換帳號或換後端', () => {
  it('進行中的檢查回來後不再接著讀存檔，排隊的也作廢，不清提示', async () => {
    const first = deferred<boolean>();
    h.check.mockReturnValueOnce(first.promise);
    const { rerender } = mount();
    setVisibility('visible');
    await settle();
    rerender(base({ staleSessionId: 'a' }));
    await settle();
    act(() => { for (const listener of h.listeners) listener(); });
    first.resolve(false);
    await settle();
    expect(h.pull).not.toHaveBeenCalled();
    expect(clearStale).not.toHaveBeenCalled();
  });
});

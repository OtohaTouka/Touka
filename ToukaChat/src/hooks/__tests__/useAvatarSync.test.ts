/**
 * 家對話的形象同步（ADR-0351 PR 4）：清單、只抓沒抓過的圖、同時最多 4 張、409 重抓、429 再試（圖與清單）、
 * 沒設與讀不到、網路錯、換帳號重來、換對話先清、讀到一半換帳號或換對話時舊結果不用、重新載入補圖換節點、
 * 圖片類型、略過的檔案、檢視綁在讀到形象的帳號。fetchTouka 換成假的後端。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { Session } from '@/lib/types';

const net = vi.hoisted(() => ({
  fetchTouka: vi.fn(),
  scopeListeners: [] as (() => void)[],
  scopeCurrent: true,
}));

const SCOPE = { proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'u1', authEpoch: 1 };
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => SCOPE,
  isRequestScopeCurrent: () => net.scopeCurrent,
  subscribeCredentialScope: (fn: () => void) => { net.scopeListeners.push(fn); return () => {}; },
  fetchTouka: net.fetchTouka,
}));

import {
  avatarSoulOf, BUSY_RETRY_MS, MAX_BUSY_RETRIES, MAX_IMAGE_FETCHES, useAvatarStatus, useAvatarSync,
} from '../useAvatarSync';
import { useArtifacts } from '../useArtifacts';
import { signalWorkEnded } from '../useWorkEnded';
import { AVATAR_ARTIFACT_ID, avatarNodeId } from '@/lib/avatar/avatarFrame';
import { avatarViewKey, loadAvatarView } from '@/lib/avatar/avatarView';
import { removeLocalStorageItem } from '../useLocalStorage';

const home = { id: 'home', is_home: true, is_old_home: false, agent_id: 'ToukaSoulTouka' } as unknown as Session;
const otherHome = { id: 'home-b', is_home: true, is_old_home: false, agent_id: 'ToukaSoulMika' } as unknown as Session;

interface Image { name: string; hash: string }
interface Skipped { name: string; reason: string }
let manifest: { version: string; content: string; images: Image[]; skipped?: Skipped[] };
const imageAnswers = new Map<string, () => Response | Promise<Response>>();
const errorBody = (code: string, status: number, reason?: string) =>
  new Response(JSON.stringify({ detail: { code, ...(reason ? { reason } : {}) } }), { status, headers: { 'Content-Type': 'application/json' } });
const png = (label: string, type = 'image/png') => new Response(label, { headers: { 'Content-Type': type } });
const manifestBody = (agent: string | null, since: string | null) => {
  const changed = since !== manifest.version;
  return new Response(JSON.stringify({
    agent_id: agent, project_id: 'p', version: manifest.version, changed,
    ...(changed ? {
      content: manifest.content, images: manifest.images.map((i) => ({ ...i, size: 1 })), skipped: manifest.skipped ?? [],
    } : {}),
  }), { headers: { 'Content-Type': 'application/json' } });
};

function route(_origin: string, path: string): Promise<Response> {
  const url = new URL(path, 'http://synthetic');
  if (url.pathname === '/v1/ui/avatar') {
    if (manifest === null) return Promise.resolve(errorBody('AVATAR_SOURCE_NOT_SET', 404));
    return Promise.resolve(manifestBody(url.searchParams.get('agent'), url.searchParams.get('since')));
  }
  const name = url.searchParams.get('name') ?? '';
  return Promise.resolve((imageAnswers.get(name) ?? (() => png(name)))());
}

const calls = (pathname: string) => net.fetchTouka.mock.calls
  .map(([, path]) => new URL(path as string, 'http://synthetic'))
  .filter((url) => url.pathname === pathname);
const imageCalls = (name: string) => calls('/v1/ui/avatar/image').filter((url) => url.searchParams.get('name') === name);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

const sync = (session: Session = home) =>
  renderHook((props: { session: Session }) => useAvatarSync({ session: props.session, incognito: false }), {
    initialProps: { session },
  });

beforeEach(() => {
  manifest = { version: 'v1', content: 'export default () => null;', images: [{ name: 'a.png', hash: 'h-a' }, { name: 'b.png', hash: 'h-b' }] };
  imageAnswers.clear();
  net.scopeListeners.length = 0;
  net.scopeCurrent = true;
  net.fetchTouka.mockReset().mockImplementation(route);
  useArtifacts.getState().clearArtifacts(true);
  removeLocalStorageItem(avatarViewKey(SCOPE, 'Touka'));
});
afterEach(() => vi.useRealTimers());

describe('avatarSoulOf', () => {
  it('家對話、不是舊家、不是無痕才讀；靈魂用正式 ID', () => {
    expect(avatarSoulOf(home, false)).toBe('Touka');
    expect(avatarSoulOf(home, true)).toBeNull();
    expect(avatarSoulOf({ ...home, is_old_home: true }, false)).toBeNull();
    expect(avatarSoulOf({ ...home, is_home: false }, false)).toBeNull();
    expect(avatarSoulOf({ ...home, agent_id: null } as unknown as Session, false)).toBeNull();
    expect(avatarSoulOf(undefined, false)).toBeNull();
  });
});

describe('useAvatarSync', () => {
  it('讀清單與圖，交給成品清單（合成節點帶版本與第幾次換上）', async () => {
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v1', 1)));
    const avatar = useArtifacts.getState().avatar;
    expect(avatar).toMatchObject({ id: AVATAR_ARTIFACT_ID, type: 'react', content: manifest.content, sessionId: 'home' });
    expect(Object.keys(useAvatarStatus.getState().images).sort()).toEqual(['a.png', 'b.png']);
    expect(calls('/v1/ui/avatar')[0].searchParams.get('agent')).toBe('Touka');
  });

  it('任何一段對話的工作結束帶 since 重讀；沒變就不抓圖；只換一張圖時只抓那一張', async () => {
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    act(() => signalWorkEnded());
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(2));
    expect(calls('/v1/ui/avatar')[1].searchParams.get('since')).toBe('v1');
    expect(calls('/v1/ui/avatar/image')).toHaveLength(2);
    manifest = { ...manifest, version: 'v2', images: [{ name: 'a.png', hash: 'h-a' }, { name: 'b.png', hash: 'h-b2' }] };
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v2', 2)));
    expect(calls('/v1/ui/avatar/image').map((url) => url.searchParams.get('hash'))).toEqual(['h-a', 'h-b', 'h-b2']);
    expect(calls('/v1/ui/avatar').at(-1)?.searchParams.has('since')).toBe(false); // 重新載入不帶 since
  });

  it(`同時最多 ${MAX_IMAGE_FETCHES} 張（後端每人 4 張，routers/avatar.py 的 MAX_IMAGE_READS）`, async () => {
    expect(MAX_IMAGE_FETCHES).toBe(4);
    manifest.images = Array.from({ length: 10 }, (_, i) => ({ name: `x${i}.png`, hash: `h${i}` }));
    let running = 0;
    let peak = 0;
    net.fetchTouka.mockImplementation(async (origin: string, path: string) => {
      if (!path.startsWith('/v1/ui/avatar/image')) return route(origin, path);
      running += 1;
      peak = Math.max(peak, running);
      await new Promise((resolve) => setTimeout(resolve, 5));
      running -= 1;
      return route(origin, path);
    });
    sync();
    await waitFor(() => expect(Object.keys(useAvatarStatus.getState().images)).toHaveLength(10));
    expect(peak).toBe(MAX_IMAGE_FETCHES);
  });

  it('圖片 409（內容換了）就不帶 since 重抓清單一次；抓不到的圖記張數', async () => {
    let first = true;
    imageAnswers.set('b.png', () => {
      if (first) {
        first = false;
        manifest = { ...manifest, version: 'v2', images: [{ name: 'a.png', hash: 'h-a' }, { name: 'b.png', hash: 'h-b2' }] };
        return errorBody('AVATAR_IMAGE_CHANGED', 409);
      }
      return png('b2');
    });
    imageAnswers.set('a.png', () => errorBody('AVATAR_IMAGE_NOT_FOUND', 404));
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v2', 1)));
    expect(calls('/v1/ui/avatar').map((url) => url.searchParams.has('since'))).toEqual([false, false]);
    expect(Object.keys(useAvatarStatus.getState().images)).toEqual(['b.png']);
    expect(useAvatarStatus.getState().missing).toBe(1);
  });

  it('重新載入補到缺的圖：節點換了（框重新掛載拿到新圖）；圖的組合沒變就不換', async () => {
    let broken = true;
    imageAnswers.set('a.png', () => (broken ? errorBody('AVATAR_IMAGE_NOT_FOUND', 404) : png('a')));
    sync();
    await waitFor(() => expect(useAvatarStatus.getState().missing).toBe(1));
    expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v1', 1));
    broken = false;
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v1', 2)));
    expect(useAvatarStatus.getState().missing).toBe(0);
    expect(Object.keys(useAvatarStatus.getState().images).sort()).toEqual(['a.png', 'b.png']);
    const before = useAvatarStatus.getState().images;
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useAvatarStatus.getState().images).not.toBe(before)); // 又換上了一次
    expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v1', 2));
  });

  it('圖片 429 等一下再試', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let busy = 2;
    imageAnswers.set('a.png', () => (busy-- > 0 ? errorBody('AVATAR_SOURCE_BUSY', 429) : png('a')));
    sync();
    await vi.advanceTimersByTimeAsync(BUSY_RETRY_MS * 3);
    await waitFor(() => expect(Object.keys(useAvatarStatus.getState().images).sort()).toEqual(['a.png', 'b.png']));
    expect(imageCalls('a.png')).toHaveLength(3);
  });

  it('清單 429 等一下再試；一直忙：手上的形象留著、形象列說忙', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    let busy = 1;
    net.fetchTouka.mockImplementation((origin: string, path: string) =>
      (path.startsWith('/v1/ui/avatar?') && busy-- > 0 ? Promise.resolve(errorBody('AVATAR_SOURCE_BUSY', 429)) : route(origin, path)));
    manifest = { ...manifest, version: 'v2' };
    act(() => signalWorkEnded());
    await vi.advanceTimersByTimeAsync(BUSY_RETRY_MS * 2);
    await waitFor(() => expect(useAvatarStatus.getState().version).toBe('v2'));
    busy = MAX_BUSY_RETRIES + 1;
    manifest = { ...manifest, version: 'v3' };
    act(() => signalWorkEnded());
    await vi.advanceTimersByTimeAsync(BUSY_RETRY_MS * (MAX_BUSY_RETRIES + 1));
    await waitFor(() => expect(useAvatarStatus.getState().problem).toEqual({ code: 'AVATAR_SOURCE_BUSY' }));
    expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v2', 2));
    expect(calls('/v1/ui/avatar')).toHaveLength(1 + 2 + MAX_BUSY_RETRIES + 1);
  });

  it('沒設：沒有形象、不算問題；讀不到：清掉形象、記下原因', async () => {
    manifest = null as unknown as typeof manifest;
    sync();
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(1));
    expect(useArtifacts.getState().avatar).toBeNull();
    expect(useAvatarStatus.getState().problem).toBeNull();
    net.fetchTouka.mockImplementation(() => Promise.resolve(errorBody('AVATAR_SOURCE_UNAVAILABLE', 409, 'missing_entry')));
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useAvatarStatus.getState().problem).toEqual({ code: 'AVATAR_SOURCE_UNAVAILABLE', reason: 'missing_entry' }));
  });

  it('網路錯：手上的形象留著、形象列說連不上；之後讀得到就清掉', async () => {
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    net.fetchTouka.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')));
    act(() => signalWorkEnded());
    await waitFor(() => expect(useAvatarStatus.getState().problem).toEqual({ code: 'NETWORK_CONNECTION_ERROR' }));
    expect(useArtifacts.getState().avatar).not.toBeNull();
    net.fetchTouka.mockImplementation(route);
    act(() => signalWorkEnded());
    await waitFor(() => expect(useAvatarStatus.getState().problem).toBeNull());
  });

  it('不是合約列的圖片類型（例如 svg）算抓不到', async () => {
    imageAnswers.set('a.png', () => png('<svg/>', 'image/svg+xml'));
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    expect(Object.keys(useAvatarStatus.getState().images)).toEqual(['b.png']);
    expect(useAvatarStatus.getState().missing).toBe(1);
  });

  it('清單略過的檔案：記個數與原因代碼（不帶名稱）', async () => {
    manifest.skipped = [
      { name: 'big.png', reason: 'too_large' }, { name: 'x.svg', reason: 'not_image' }, { name: 'y.png', reason: 'too_large' },
    ];
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    expect(useAvatarStatus.getState().skipped).toEqual({ count: 3, reasons: ['not_image', 'too_large'] });
  });

  it('換帳號或後端：清掉形象重讀；不是家對話不讀、清掉形象', async () => {
    const { rerender } = sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    act(() => net.scopeListeners.forEach((fn) => fn()));
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(2));
    await waitFor(() => expect(calls('/v1/ui/avatar/image')).toHaveLength(4)); // 快取不帶過去
    rerender({ session: { ...home, id: 'other', is_home: false } as Session });
    expect(useArtifacts.getState().avatar).toBeNull();
    expect(calls('/v1/ui/avatar')).toHaveLength(2);
  });

  it('讀圖到一半換帳號：舊的請求中止、晚到的圖不寫回快取，重讀時重抓', async () => {
    const held = deferred<Response>();
    const signals: AbortSignal[] = [];
    let holdA = true;
    imageAnswers.set('a.png', () => {
      if (!holdA) return png('a');
      holdA = false;
      return held.promise;
    });
    net.fetchTouka.mockImplementation((origin: string, path: string, options: { signal?: AbortSignal }) => {
      if (options?.signal) signals.push(options.signal);
      return route(origin, path);
    });
    sync();
    await waitFor(() => expect(imageCalls('a.png')).toHaveLength(1));
    act(() => net.scopeListeners.forEach((fn) => fn()));
    expect(signals[0].aborted).toBe(true);
    await act(async () => { held.resolve(png('old-a')); });
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    expect(imageCalls('a.png')).toHaveLength(2); // 晚到的那張沒進快取
    expect(await (useAvatarStatus.getState().images['a.png'] as Blob).text()).toBe('a');
  });

  it('讀清單到一半帳號不算數了：回應不用', async () => {
    const held = deferred<Response>();
    net.fetchTouka.mockImplementation((origin: string, path: string) =>
      (path.startsWith('/v1/ui/avatar?') ? held.promise : route(origin, path)));
    sync();
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(1));
    net.scopeCurrent = false;
    await act(async () => { held.resolve(manifestBody('Touka', null)); });
    expect(calls('/v1/ui/avatar/image')).toHaveLength(0);
    expect(useArtifacts.getState().avatar).toBeNull();
  });

  it('換到另一個靈魂的家對話：上一個形象馬上清掉；舊的請求中止、晚到的回應不用', async () => {
    const { rerender } = sync();
    await waitFor(() => expect(useArtifacts.getState().avatar?.sessionId).toBe('home'));
    const held = deferred<Response>();
    const signals: AbortSignal[] = [];
    net.fetchTouka.mockImplementation((origin: string, path: string, options: { signal?: AbortSignal }) => {
      const url = new URL(path, 'http://synthetic');
      if (url.pathname === '/v1/ui/avatar' && url.searchParams.get('agent') === 'Touka') {
        if (options?.signal) signals.push(options.signal);
        return held.promise;
      }
      return route(origin, path);
    });
    act(() => signalWorkEnded()); // 舊的對話正在讀
    await waitFor(() => expect(signals).toHaveLength(1));
    const mikaReady = deferred<Response>();
    net.fetchTouka.mockImplementation((origin: string, path: string) => {
      const url = new URL(path, 'http://synthetic');
      if (url.pathname === '/v1/ui/avatar' && url.searchParams.get('agent') === 'Mika') return mikaReady.promise;
      return route(origin, path);
    });
    rerender({ session: otherHome });
    expect(useArtifacts.getState().avatar).toBeNull(); // 新的還沒讀到也不留舊的
    expect(useAvatarStatus.getState().agentId).toBe('Mika');
    expect(signals[0].aborted).toBe(true);
    manifest = { ...manifest, version: 'v-old' };
    await act(async () => { held.resolve(manifestBody('Touka', null)); });
    expect(useArtifacts.getState().avatar).toBeNull();
    manifest = { ...manifest, version: 'v-mika' };
    await act(async () => { mikaReady.resolve(manifestBody('Mika', null)); });
    await waitFor(() => expect(useArtifacts.getState().avatar?.sessionId).toBe('home-b'));
    expect(useAvatarStatus.getState().version).toBe('v-mika');
  });

  it('檢視存在讀到形象的帳號與靈魂名下；帳號不算數了就不存；建框時讀得到', async () => {
    sync();
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    act(() => useAvatarStatus.getState().saveView({ scale: 2, x: 1, y: 1 }));
    expect(loadAvatarView(SCOPE, 'Touka')).toEqual({ scale: 2, x: 1, y: 1 });
    expect(useAvatarStatus.getState().loadView()).toEqual({ scale: 2, x: 1, y: 1 });
    net.scopeCurrent = false;
    act(() => useAvatarStatus.getState().saveView({ scale: 3, x: 0, y: 0 }));
    expect(loadAvatarView(SCOPE, 'Touka')).toEqual({ scale: 2, x: 1, y: 1 });
    expect(useAvatarStatus.getState().loadView()).toBeNull();
  });
});

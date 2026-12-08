/**
 * 家對話的形象同步（ADR-0351 PR 4）：清單、只抓沒抓過的圖、同時最多 4 張、409 重抓、429 再試、
 * 沒設與讀不到、換帳號重來、不是家對話不讀。fetchTouka 換成假的後端。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { Session } from '@/lib/types';

const net = vi.hoisted(() => ({
  fetchTouka: vi.fn(),
  scopeListeners: [] as (() => void)[],
}));

vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => ({ proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'u1', authEpoch: 1 }),
  isRequestScopeCurrent: () => true,
  subscribeCredentialScope: (fn: () => void) => { net.scopeListeners.push(fn); return () => {}; },
  fetchTouka: net.fetchTouka,
}));

import { avatarSoulOf, BUSY_RETRY_MS, MAX_IMAGE_FETCHES, useAvatarStatus, useAvatarSync } from '../useAvatarSync';
import { useArtifacts } from '../useArtifacts';
import { AVATAR_ARTIFACT_ID, avatarNodeId } from '@/lib/avatar/avatarFrame';

const home = { id: 'home', is_home: true, is_old_home: false, agent_id: 'ToukaSoulTouka' } as unknown as Session;

interface Image { name: string; hash: string }
let manifest: { version: string; content: string; images: Image[] };
const imageAnswers = new Map<string, () => Response>();
const errorBody = (code: string, status: number, reason?: string) =>
  new Response(JSON.stringify({ detail: { code, ...(reason ? { reason } : {}) } }), { status, headers: { 'Content-Type': 'application/json' } });
const png = (label: string) => new Response(new Blob([label], { type: 'image/png' }), { headers: { 'Content-Type': 'image/png' } });

function route(_origin: string, path: string): Promise<Response> {
  const url = new URL(path, 'http://synthetic');
  if (url.pathname === '/v1/ui/avatar') {
    if (manifest === null) return Promise.resolve(errorBody('AVATAR_SOURCE_NOT_SET', 404));
    const changed = url.searchParams.get('since') !== manifest.version;
    return Promise.resolve(new Response(JSON.stringify({
      agent_id: url.searchParams.get('agent'), project_id: 'p', version: manifest.version, changed,
      ...(changed ? { content: manifest.content, images: manifest.images.map((i) => ({ ...i, size: 1 })), skipped: [] } : {}),
    }), { headers: { 'Content-Type': 'application/json' } }));
  }
  const name = url.searchParams.get('name') ?? '';
  return Promise.resolve((imageAnswers.get(name) ?? (() => png(name)))());
}

const calls = (pathname: string) => net.fetchTouka.mock.calls
  .map(([, path]) => new URL(path as string, 'http://synthetic'))
  .filter((url) => url.pathname === pathname);

beforeEach(() => {
  manifest = { version: 'v1', content: 'export default () => null;', images: [{ name: 'a.png', hash: 'h-a' }, { name: 'b.png', hash: 'h-b' }] };
  imageAnswers.clear();
  net.scopeListeners.length = 0;
  net.fetchTouka.mockReset().mockImplementation(route);
  useArtifacts.getState().clearArtifacts(true);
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
  it('讀清單與圖，交給成品清單（合成節點帶版本）', async () => {
    renderHook(() => useAvatarSync({ session: home, incognito: false, isSending: false }));
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v1')));
    const avatar = useArtifacts.getState().avatar;
    expect(avatar).toMatchObject({ id: AVATAR_ARTIFACT_ID, type: 'react', content: manifest.content, sessionId: 'home' });
    expect(Object.keys(useAvatarStatus.getState().images).sort()).toEqual(['a.png', 'b.png']);
    expect(calls('/v1/ui/avatar')[0].searchParams.get('agent')).toBe('Touka');
  });

  it('回覆結束帶 since 重讀；沒變就不抓圖；只換一張圖時只抓那一張', async () => {
    const { rerender } = renderHook((props: { isSending: boolean }) =>
      useAvatarSync({ session: home, incognito: false, isSending: props.isSending }), { initialProps: { isSending: false } });
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    rerender({ isSending: true });
    rerender({ isSending: false });
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(2));
    expect(calls('/v1/ui/avatar')[1].searchParams.get('since')).toBe('v1');
    expect(calls('/v1/ui/avatar/image')).toHaveLength(2);
    manifest = { ...manifest, version: 'v2', images: [{ name: 'a.png', hash: 'h-a' }, { name: 'b.png', hash: 'h-b2' }] };
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v2')));
    expect(calls('/v1/ui/avatar/image').map((url) => url.searchParams.get('hash'))).toEqual(['h-a', 'h-b', 'h-b2']);
    expect(calls('/v1/ui/avatar').at(-1)?.searchParams.has('since')).toBe(false); // 重新載入不帶 since
  });

  it(`同時最多 ${MAX_IMAGE_FETCHES} 張`, async () => {
    manifest.images = Array.from({ length: 10 }, (_, i) => ({ name: `x${i}.png`, hash: `h${i}` }));
    let running = 0;
    let peak = 0;
    for (const image of manifest.images) {
      imageAnswers.set(image.name, () => png(image.name));
    }
    net.fetchTouka.mockImplementation(async (origin: string, path: string) => {
      if (!path.startsWith('/v1/ui/avatar/image')) return route(origin, path);
      running += 1;
      peak = Math.max(peak, running);
      await new Promise((resolve) => setTimeout(resolve, 5));
      running -= 1;
      return route(origin, path);
    });
    renderHook(() => useAvatarSync({ session: home, incognito: false, isSending: false }));
    await waitFor(() => expect(Object.keys(useAvatarStatus.getState().images)).toHaveLength(10));
    expect(peak).toBeLessThanOrEqual(MAX_IMAGE_FETCHES);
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
    renderHook(() => useAvatarSync({ session: home, incognito: false, isSending: false }));
    await waitFor(() => expect(useArtifacts.getState().avatar?.nodeId).toBe(avatarNodeId('v2')));
    expect(calls('/v1/ui/avatar').map((url) => url.searchParams.has('since'))).toEqual([false, false]);
    expect(Object.keys(useAvatarStatus.getState().images)).toEqual(['b.png']);
    expect(useAvatarStatus.getState().missing).toBe(1);
  });

  it('圖片 429 等一下再試', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let busy = 2;
    imageAnswers.set('a.png', () => (busy-- > 0 ? errorBody('AVATAR_SOURCE_BUSY', 429) : png('a')));
    renderHook(() => useAvatarSync({ session: home, incognito: false, isSending: false }));
    await vi.advanceTimersByTimeAsync(BUSY_RETRY_MS * 3);
    await waitFor(() => expect(Object.keys(useAvatarStatus.getState().images).sort()).toEqual(['a.png', 'b.png']));
    expect(calls('/v1/ui/avatar/image').filter((url) => url.searchParams.get('name') === 'a.png')).toHaveLength(3);
  });

  it('沒設：沒有形象、不算問題；讀不到：清掉形象、記下原因', async () => {
    manifest = null as unknown as typeof manifest;
    renderHook(() => useAvatarSync({ session: home, incognito: false, isSending: false }));
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(1));
    expect(useArtifacts.getState().avatar).toBeNull();
    expect(useAvatarStatus.getState().problem).toBeNull();
    net.fetchTouka.mockImplementation(() => Promise.resolve(errorBody('AVATAR_SOURCE_UNAVAILABLE', 409, 'missing_entry')));
    act(() => useAvatarStatus.getState().reload());
    await waitFor(() => expect(useAvatarStatus.getState().problem).toEqual({ code: 'AVATAR_SOURCE_UNAVAILABLE', reason: 'missing_entry' }));
  });

  it('換帳號或後端：清掉形象重讀；不是家對話不讀、清掉形象', async () => {
    const { rerender } = renderHook((props: { session: Session }) =>
      useAvatarSync({ session: props.session, incognito: false, isSending: false }), { initialProps: { session: home } });
    await waitFor(() => expect(useArtifacts.getState().avatar).not.toBeNull());
    act(() => net.scopeListeners.forEach((fn) => fn()));
    await waitFor(() => expect(calls('/v1/ui/avatar')).toHaveLength(2));
    expect(calls('/v1/ui/avatar/image')).toHaveLength(4); // 快取不帶過去
    rerender({ session: { ...home, id: 'other', is_home: false } as Session });
    expect(useArtifacts.getState().avatar).toBeNull();
    expect(calls('/v1/ui/avatar')).toHaveLength(2);
  });
});

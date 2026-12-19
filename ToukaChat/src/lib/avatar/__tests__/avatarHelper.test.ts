import { describe, expect, it, vi } from 'vitest';
import { buildChatSignalHelper, buildReactSrcDoc } from '@/lib/artifacts/sandbox';
import { CHECK_CHANNEL } from '@/lib/artifacts/renderCheck';
import { AVATAR_VIEW_CHANNEL, buildAvatarAssetsMessage } from '../avatarFrame';
import type { AvatarView } from '../avatarView';

type Listener = (event: { data: unknown; source: unknown }) => void;
interface AvatarApi {
  onAssets?: (fn: (assets: unknown) => void) => () => void;
  saveView?: (view: unknown) => void;
}

/** 形象框的小幫手（ADR-0351 PR 4）：用假的 window 跑一次。 */
function runHelper(avatar?: { view: AvatarView | null }, nonce = 'n-av') {
  const body = buildChatSignalHelper(nonce, avatar).replace(/^<script>/, '').replace(/<\/script>$/, '');
  const listeners: Listener[] = [];
  const parent = { postMessage: vi.fn() };
  const win: Record<string, unknown> = {
    parent,
    addEventListener: (type: string, fn: Listener) => { if (type === 'message') listeners.push(fn); },
  };
  const later: (() => void)[] = [];
  let made = 0;
  const url = { createObjectURL: () => `blob:null/${(made += 1)}` };
  new Function('window', 'setTimeout', 'URL', body)(win, (fn: () => void) => { later.push(fn); }, url);
  const deliver = (data: unknown, source: unknown = parent) => listeners.forEach((fn) => fn({ data, source }));
  return { win, api: win.toukaChat as AvatarApi, deliver, later, parent };
}

const png = () => new Blob(['png'], { type: 'image/png' });

describe('只有形象框有送圖與記住檢視', () => {
  it('一般成品的小幫手沒有 onAssets、saveView、toukaView', () => {
    const { win, api } = runHelper();
    expect(api.onAssets).toBeUndefined();
    expect(api.saveView).toBeUndefined();
    expect('toukaView' in win).toBe(false);
  });

  it('形象框的 toukaView 是掛載時記住的檢視（凍結），沒有就是 null', () => {
    const { win } = runHelper({ view: { scale: 2, x: 3, y: 4 } });
    expect(win.toukaView).toEqual({ scale: 2, x: 3, y: 4 });
    expect(Object.isFrozen(win.toukaView)).toBe(true);
    expect(runHelper({ view: null }).win.toukaView).toBeNull();
  });

  it('React 文件只有給了 avatar 才帶形象的小幫手，順序照舊在回報程式前', () => {
    const base = { runtime: '/*RT*/', code: '/*USER*/', scaleMode: 'fit' as const, nonce: 'n1',
      messages: { noComponent: 'a', noImportPrefix: 'b', runtimeUnavailable: 'c' } };
    expect(buildReactSrcDoc(base)).not.toContain(AVATAR_VIEW_CHANNEL);
    const doc = buildReactSrcDoc({ ...base, avatar: { view: null } });
    expect(doc.indexOf(AVATAR_VIEW_CHANNEL)).toBeGreaterThan(0);
    expect(doc.indexOf(AVATAR_VIEW_CHANNEL)).toBeLessThan(doc.indexOf(JSON.stringify(CHECK_CHANNEL)));
    expect(doc.indexOf(JSON.stringify(CHECK_CHANNEL))).toBeLessThan(doc.indexOf('/*USER*/'));
  });
});

describe('onAssets', () => {
  it('收 parent 送來的圖、轉成網址；只收第一次，之後註冊的先給一次', () => {
    const { api, deliver } = runHelper({ view: null });
    const seen: unknown[] = [];
    api.onAssets?.((assets) => seen.push(assets));
    deliver(buildAvatarAssetsMessage('n-av', { 'a.png': png(), 'b.png': png() }));
    deliver(buildAvatarAssetsMessage('n-av', { 'c.png': png() }));
    expect(seen).toEqual([{ 'a.png': 'blob:null/1', 'b.png': 'blob:null/2' }]);
    expect(Object.isFrozen(seen[0])).toBe(true);
    const late: unknown[] = [];
    api.onAssets?.((assets) => late.push(assets));
    expect(late).toEqual(seen);
  });

  it('不是 parent、別的 nonce、別的頻道或種類、不是 Blob 的值都不收', () => {
    const { api, deliver } = runHelper({ view: null });
    const seen: unknown[] = [];
    api.onAssets?.((assets) => seen.push(assets));
    const message = buildAvatarAssetsMessage('n-av', { 'a.png': png() });
    deliver(message, {});
    deliver(buildAvatarAssetsMessage('other', { 'a.png': png() }));
    deliver({ ...message, channel: 'touka-chat-signal' });
    deliver({ ...message, type: 'state' });
    deliver({ ...message, assets: 'a.png' });
    expect(seen).toEqual([]);
    deliver({ ...message, assets: { 'a.png': 'data:image/png;base64,AA', 'b.png': png() } });
    expect(seen).toEqual([{ 'b.png': 'blob:null/1' }]);
  });

  it('監聽出錯留到下一個 task 再丟，其他監聽照收；取消後不再收', () => {
    const { api, deliver, later } = runHelper({ view: null });
    const seen: unknown[] = [];
    api.onAssets?.(() => { throw new Error('boom'); });
    const stop = api.onAssets?.((assets) => seen.push(assets));
    stop?.();
    api.onAssets?.((assets) => seen.push(assets));
    deliver(buildAvatarAssetsMessage('n-av', { 'a.png': png() }));
    expect(seen).toHaveLength(1);
    expect(() => later[0]()).toThrow('boom');
  });
});

describe('saveView', () => {
  it('送頻道、nonce 與內容給 parent（目標 "*"）；送不出去（不能複製的值）不讓成品出錯', () => {
    const { api, parent } = runHelper({ view: null });
    api.saveView?.({ scale: 1, x: 2, y: 3 });
    expect(parent.postMessage).toHaveBeenCalledWith(
      { channel: AVATAR_VIEW_CHANNEL, nonce: 'n-av', type: 'view', view: { scale: 1, x: 2, y: 3 } }, '*');
    parent.postMessage.mockImplementation(() => { throw new Error('DataCloneError'); });
    expect(() => api.saveView?.({ scale: () => 1 })).not.toThrow();
  });
});

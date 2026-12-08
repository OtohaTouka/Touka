import { afterEach, describe, expect, it } from 'vitest';
import {
  AVATAR_VIEW_LIMITS, avatarViewKey, loadAvatarView, readAvatarView, storeAvatarView,
} from '../avatarView';
import {
  AVATAR_ASSETS_CHANNEL, AVATAR_VIEW_CHANNEL, avatarNodeId, buildAvatarAssetsMessage, isAvatarImageType, isAvatarNodeId,
  readAvatarViewMessage,
} from '../avatarFrame';
import type { RequestScope } from '@/lib/connections';
import { removeLocalStorageItem, replaceLocalStorageItem } from '@/hooks/useLocalStorage';

const scope = (principal: string, origin = 'http://127.0.0.1:8000'): RequestScope =>
  ({ proxyOrigin: origin, authenticatedPrincipalId: principal, authEpoch: 1 });

const used = [scope('u1'), scope('u2'), scope('u1', 'http://other:8000')];
afterEach(() => used.forEach((s) => ['Touka', 'Other'].forEach((agent) => removeLocalStorageItem(avatarViewKey(s, agent)))));

describe('readAvatarView（ADR-0351 PR 4：框送來的是資料）', () => {
  it('收固定三個欄位、範圍內的有限數字', () => {
    expect(readAvatarView({ scale: 1.5, x: -20, y: 30 })).toEqual({ scale: 1.5, x: -20, y: 30 });
    const [low, high] = AVATAR_VIEW_LIMITS.scale;
    expect(readAvatarView({ scale: low, x: 0, y: 0 })).not.toBeNull();
    expect(readAvatarView({ scale: high, x: 0, y: 0 })).not.toBeNull();
  });

  it.each([
    ['不是物件', 'scale=1'],
    ['null', null],
    ['陣列', [1, 0, 0]],
    ['少欄位', { scale: 1, x: 0 }],
    ['多欄位', { scale: 1, x: 0, y: 0, extra: 1 }],
    ['不是數字', { scale: '1', x: 0, y: 0 }],
    ['NaN', { scale: Number.NaN, x: 0, y: 0 }],
    ['無限大', { scale: 1, x: Number.POSITIVE_INFINITY, y: 0 }],
    ['超出範圍', { scale: AVATAR_VIEW_LIMITS.scale[1] + 1, x: 0, y: 0 }],
    ['低於範圍', { scale: 1, x: 0, y: AVATAR_VIEW_LIMITS.y[0] - 1 }],
  ])('%s 不收', (_label, value) => {
    expect(readAvatarView(value)).toBeNull();
  });

  it('鍵分帳號、後端、靈魂；讀回再驗，壞的丟掉', () => {
    storeAvatarView(scope('u1'), 'Touka', { scale: 2, x: 1, y: 2 });
    expect(loadAvatarView(scope('u1'), 'Touka')).toEqual({ scale: 2, x: 1, y: 2 });
    expect(loadAvatarView(scope('u2'), 'Touka')).toBeNull();
    expect(loadAvatarView(scope('u1', 'http://other:8000'), 'Touka')).toBeNull();
    expect(loadAvatarView(scope('u1'), 'Other')).toBeNull();
    replaceLocalStorageItem(avatarViewKey(scope('u1'), 'Touka'), { scale: 99, x: 0, y: 0 });
    expect(loadAvatarView(scope('u1'), 'Touka')).toBeNull();
    replaceLocalStorageItem(avatarViewKey(scope('u1'), 'Touka'), { scale: 1, x: 0, y: 0, __proto__x: 1 });
    expect(loadAvatarView(scope('u1'), 'Touka')).toBeNull();
  });
});

describe('頁面和形象框之間的訊息', () => {
  it('送圖的訊息帶頻道、nonce 與一份複本', () => {
    const blob = new Blob(['x'], { type: 'image/png' });
    const assets = { 'a.png': blob };
    const message = buildAvatarAssetsMessage('n1', assets);
    expect(message).toMatchObject({ channel: AVATAR_ASSETS_CHANNEL, nonce: 'n1', type: 'assets' });
    expect(message.assets).toEqual(assets);
    expect(message.assets).not.toBe(assets);
  });

  it('記住檢視只認這個頻道、這個 nonce、合格的內容', () => {
    const good = { channel: AVATAR_VIEW_CHANNEL, nonce: 'n1', type: 'view', view: { scale: 1, x: 2, y: 3 } };
    expect(readAvatarViewMessage(good, 'n1')).toEqual({ scale: 1, x: 2, y: 3 });
    expect(readAvatarViewMessage(good, 'n2')).toBeNull();
    expect(readAvatarViewMessage({ ...good, channel: 'touka-chat-touch' }, 'n1')).toBeNull();
    expect(readAvatarViewMessage({ ...good, type: 'touch' }, 'n1')).toBeNull();
    expect(readAvatarViewMessage({ ...good, view: { scale: 1, x: 2 } }, 'n1')).toBeNull();
    expect(readAvatarViewMessage('view', 'n1')).toBeNull();
    expect(readAvatarViewMessage(null, 'n1')).toBeNull();
  });

  it('形象的節點是合成的，認得出來', () => {
    expect(isAvatarNodeId(avatarNodeId('abc', 1))).toBe(true);
    expect(avatarNodeId('abc', 2)).not.toBe(avatarNodeId('abc', 1));
    expect(isAvatarNodeId('msg-123')).toBe(false);
    expect(isAvatarNodeId(undefined)).toBe(false);
  });

  it('形象圖片只收後端合約列的類型', () => {
    for (const type of ['image/png', 'image/jpeg', 'image/webp']) expect(isAvatarImageType(type)).toBe(true);
    for (const type of ['image/svg+xml', 'image/gif', 'text/html', '', 'image/png; charset=x', 'toString']) {
      expect(isAvatarImageType(type)).toBe(false);
    }
  });
});

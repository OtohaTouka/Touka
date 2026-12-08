/**
 * 形象框記住的檢視（ADR-0351 PR 4）：縮放與位置。純函式。
 *
 * - 只收固定三個欄位、都是有限的數字、在範圍內；多一個或少一個欄位都不收（框裡的程式送來的是資料）。
 * - 存在本機儲存，鍵是「帳號＋後端＋靈魂」：換帳號、換後端讀到的是另一份。讀回來再驗一次，壞的丟掉。
 */
import { getLocalStorageItem, setLocalStorageItem } from '@/hooks/useLocalStorage';
import type { RequestScope } from '@/lib/connections';

export interface AvatarView {
  scale: number;
  x: number;
  y: number;
}

export const AVATAR_VIEW_LIMITS: Readonly<Record<keyof AvatarView, readonly [number, number]>> = {
  scale: [0.1, 10],
  x: [-5000, 5000],
  y: [-5000, 5000],
};

/** 框連續回報時，最後一次之後等多久才寫進本機儲存。 */
export const AVATAR_VIEW_SAVE_MS = 1000;

const FIELDS = Object.keys(AVATAR_VIEW_LIMITS) as (keyof AvatarView)[];
const KEY_PREFIX = 'touka_avatar_view';

export function readAvatarView(value: unknown): AvatarView | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record);
  if (keys.length !== FIELDS.length || !FIELDS.every((field) => keys.includes(field))) return null;
  const view = {} as AvatarView;
  for (const field of FIELDS) {
    const number = record[field];
    const [low, high] = AVATAR_VIEW_LIMITS[field];
    if (typeof number !== 'number' || !Number.isFinite(number) || number < low || number > high) return null;
    view[field] = number;
  }
  return view;
}

export function avatarViewKey(scope: RequestScope, agentId: string): string {
  return `${KEY_PREFIX}:${JSON.stringify([scope.authenticatedPrincipalId, scope.proxyOrigin, agentId])}`;
}

export function loadAvatarView(scope: RequestScope, agentId: string): AvatarView | null {
  return readAvatarView(getLocalStorageItem<unknown>(avatarViewKey(scope, agentId), null));
}

export function storeAvatarView(scope: RequestScope, agentId: string, view: AvatarView): void {
  setLocalStorageItem(avatarViewKey(scope, agentId), view);
}

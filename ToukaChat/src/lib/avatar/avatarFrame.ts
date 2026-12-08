/**
 * 頁面和形象框之間的訊息（ADR-0351 PR 4）。純函式。
 *
 * - 送圖：框說「我在」之後，頁面送一次 `{名稱: Blob}`（不用 transfer），框裡轉成網址給 `toukaChat.onAssets`。
 * - 記住檢視：框用 `toukaChat.saveView(v)` 送來，頁面只收形象框的、這個 nonce 的，內容照 `readAvatarView` 驗。
 * - 形象成品的節點是合成的（不是哪一則回覆），預覽結果不記給靈魂。
 */
import { readAvatarView, type AvatarView } from './avatarView';

export const AVATAR_ASSETS_CHANNEL = 'touka-avatar-assets';
export const AVATAR_VIEW_CHANNEL = 'touka-avatar-view';

/** 形象成品在清單裡的編號（固定一個，不和回覆的成品混在一起）。 */
export const AVATAR_ARTIFACT_ID = 'touka-avatar';
const AVATAR_NODE_PREFIX = 'touka-avatar:';

/** 形象成品的節點：版本放進去，只換圖也會重新掛載框。 */
export const avatarNodeId = (version: string): string => `${AVATAR_NODE_PREFIX}${version}`;

export const isAvatarNodeId = (nodeId: string | undefined): boolean =>
  nodeId !== undefined && nodeId.startsWith(AVATAR_NODE_PREFIX);

export function buildAvatarAssetsMessage(nonce: string, assets: Readonly<Record<string, Blob>>) {
  return { channel: AVATAR_ASSETS_CHANNEL, nonce, type: 'assets', assets: { ...assets } };
}

export function readAvatarViewMessage(data: unknown, nonce: string): AvatarView | null {
  if (data === null || typeof data !== 'object') return null;
  const message = data as Record<string, unknown>;
  if (message.channel !== AVATAR_VIEW_CHANNEL || message.nonce !== nonce || message.type !== 'view') return null;
  return readAvatarView(message.view);
}

/**
 * 形象框（ADR-0351 PR 4）：CheckedFrame 用。框說「我在」之後送一次圖；收框送來的檢視，驗過、停手一秒才存。
 *
 * - 送圖只在這次執行說了「我在」（`liveRun`）之後、送給這個框；每次執行（nonce＋run）只送一次。
 *   成品先假裝「我在」再換頁時，圖一樣會送過去（圖本來就是給這個框的，沒有新的外流；ADR-0351「修不到的」）。
 * - 檢視只收這個框、這個 nonce、`liveRun` 在時的；內容照 `readAvatarView` 驗（固定欄位與範圍）。
 *   存檔不改框的內容與成品的鍵：不重新掛載、不關點擊開關。卸載前還沒存的那一次照存。
 */
import { useEffect, useMemo, useRef, type RefObject } from 'react';
import { useAvatarStatus } from './useAvatarSync';
import { captureRequestScope } from '@/lib/connections';
import { buildAvatarAssetsMessage, isAvatarNodeId, readAvatarViewMessage } from '@/lib/avatar/avatarFrame';
import { AVATAR_VIEW_SAVE_MS, loadAvatarView, storeAvatarView, type AvatarView } from '@/lib/avatar/avatarView';

export interface AvatarFrameInput {
  images: Readonly<Record<string, Blob>>;
  onView: (view: AvatarView) => void;
}

export function useAvatarFrame(
  frameRef: RefObject<HTMLIFrameElement | null>, nonce: string, liveRun: string | null, avatar: AvatarFrameInput | null,
): void {
  const images = avatar?.images ?? null;
  const sent = useRef<string | null>(null);
  useEffect(() => {
    if (images === null || liveRun === null) return;
    const key = `${nonce}\u0000${liveRun}`;
    if (sent.current === key) return;
    sent.current = key;
    frameRef.current?.contentWindow?.postMessage(buildAvatarAssetsMessage(nonce, images), '*');
  }, [frameRef, nonce, liveRun, images]);

  const live = useRef({ nonce, liveRun, onView: avatar?.onView ?? null });
  useEffect(() => { live.current = { nonce, liveRun, onView: avatar?.onView ?? null }; });

  const enabled = avatar !== null;
  useEffect(() => {
    if (!enabled) return;
    let pending: AvatarView | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const save = () => {
      timer = undefined;
      if (pending !== null) live.current.onView?.(pending);
      pending = null;
    };
    const onMessage = (event: MessageEvent) => {
      const frame = frameRef.current;
      if (!frame || event.source !== frame.contentWindow || live.current.liveRun === null) return;
      const view = readAvatarViewMessage(event.data, live.current.nonce);
      if (view === null) return;
      pending = view;
      clearTimeout(timer);
      timer = setTimeout(save, AVATAR_VIEW_SAVE_MS);
    };
    window.addEventListener('message', onMessage);
    return () => {
      window.removeEventListener('message', onMessage);
      clearTimeout(timer);
      save();
    };
  }, [enabled, frameRef]);
}

/** 存框送來的檢視：存在目前的帳號、後端、靈魂名下。 */
function saveAvatarView(view: AvatarView): void {
  const scope = captureRequestScope();
  const agent = useAvatarStatus.getState().agentId;
  if (scope && agent) storeAvatarView(scope, agent, view);
}

/** 目前的成品是形象時，形象框要的東西：圖、存檢視的函式、掛載時記住的檢視；不是形象回 null。 */
export function useAvatarFrameInput(nodeId: string | undefined): { input: AvatarFrameInput; view: AvatarView | null } | null {
  const images = useAvatarStatus((s) => s.images);
  const agentId = useAvatarStatus((s) => s.agentId);
  const isAvatar = isAvatarNodeId(nodeId) && agentId !== null;
  // 換版本（節點換了，框重新掛載）時重讀一次記住的檢視
  const view = useMemo(() => {
    const scope = captureRequestScope();
    return isAvatarNodeId(nodeId) && scope && agentId ? loadAvatarView(scope, agentId) : null;
  }, [agentId, nodeId]);
  const input = useMemo(() => ({ images, onView: saveAvatarView }), [images]);
  return isAvatar ? { input, view } : null;
}

/**
 * 形象框（ADR-0351 PR 4）：CheckedFrame 用。框說「我在」之後送一次圖；收框送來的檢視，驗過、停手一秒才存。
 *
 * - 送圖只在這次執行說了「我在」（`liveRun`）之後、送給這個框；每次執行（nonce＋run）只送一次。
 *   圖會交到形象的入口程式手上（寫程式的人可能是 ToukaGame 或外部 repo 的作者）；框自己換頁能把收到的東西帶出去，
 *   見 ADR-0351「修不到的」。
 * - 檢視只收這個框、這個 nonce、`liveRun` 在時的；內容照 `readAvatarView` 驗（固定欄位與範圍）。
 *   收到時就記下存到哪裡（讀到這個形象的帳號、後端、靈魂），停手一秒才存；帳號或後端換了就不存。
 *   存檔不改框的內容與成品的鍵：不重新掛載、不關點擊開關。卸載前還沒存的那一次照存。
 */
import { useEffect, useMemo, useRef, type RefObject } from 'react';
import { useAvatarStatus } from './useAvatarSync';
import { buildAvatarAssetsMessage, readAvatarViewMessage } from '@/lib/avatar/avatarFrame';
import { AVATAR_VIEW_SAVE_MS, type AvatarView } from '@/lib/avatar/avatarView';

export interface AvatarFrameInput {
  images: Readonly<Record<string, Blob>>;
  /** 存檢視；已經綁好存到哪裡。 */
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
    let pending: (() => void) | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const save = () => {
      timer = undefined;
      const run = pending;
      pending = null;
      run?.();
    };
    const onMessage = (event: MessageEvent) => {
      const frame = frameRef.current;
      const { nonce: currentNonce, liveRun: currentRun, onView } = live.current;
      if (!frame || event.source !== frame.contentWindow || currentRun === null || onView === null) return;
      const view = readAvatarViewMessage(event.data, currentNonce);
      if (view === null) return;
      pending = () => onView(view); // 收到時就定好存到哪裡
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

/** 選的是形象時，形象框要的東西：圖、存檢視的函式；不是形象回 null。由成品面板明確告訴，不看節點前綴。 */
export function useAvatarFrameInput(isAvatar: boolean): AvatarFrameInput | null {
  const images = useAvatarStatus((s) => s.images);
  const saveView = useAvatarStatus((s) => s.saveView);
  const agentId = useAvatarStatus((s) => s.agentId);
  const input = useMemo(() => ({ images, onView: saveView }), [images, saveView]);
  return isAvatar && agentId !== null ? input : null;
}

/** 框建置時讀記住的檢視：每次掛載（換版本、切縮放）都讀最新的。 */
export function loadAvatarFrameView(): AvatarView | null {
  return useAvatarStatus.getState().loadView();
}

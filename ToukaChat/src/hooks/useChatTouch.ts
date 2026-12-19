/**
 * 預覽框的點擊送回對話（ADR-0348 修訂 B2）：CheckedFrame 用。開關、收點擊、合併、送出前再檢查、上限與自動關。
 *
 * - 開關跟著這個預覽框（元件自己的狀態），預設關；換了成品、對話變成不開放就關。
 * - 收下一下點擊要全部成立：這個框、這個 nonce、名單內的部位、`liveRun` 在；開關開著；成品是目前的對話、
 *   對話在待機而且已經待機 `ACTIVATION_WINDOW_MS` 以上；過了上一批最後一下之後的冷卻期；像真人（`looksHuman`，
 *   含焦點是真人點進這個框的）。
 *   不成立的點擊只在框裡演，不收，也不重設合併計時。只差焦點不是真人點進框的（`stuckOnFocusEntry`）時，
 *   開關下方說明怎麼解開（`refocus`）；前面幾關不成立時不說明。收下一下點擊就清掉這個說明。
 * - 停手 `TOUCH_MERGE_MS` 後合成一句，送出前再檢查一次，不成立就放棄、不重試。離開待機時取消還沒送的那批。
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { useTranslation } from 'react-i18next';
import type { CheckTarget } from './useArtifactRenderReport';
import { useChatSignal } from './useChatSignal';
import { markParentInput, recordTouchSent, useChatTouchPort } from './useChatTouchPort';
import { useInterjectionStore } from '@/lib/chat/interjectionStore';
import { getSystemEpoch } from '@/lib/time_utils';
import {
  ACTIVATION_WINDOW_MS, addTouch, looksHuman, MAX_TOUCH_PER_MINUTE, readTouchMessage, recentCount,
  stuckOnFocusEntry, TOUCH_MERGE_MS, TOUCH_STREAK_LIMIT, touchSentence, type TouchBatch,
} from '@/lib/artifacts/chatTouch';

export type TouchNotice = 'too_fast' | 'streak_off' | 'hidden_off' | 'refocus';

export function useChatTouch(
  frameRef: RefObject<HTMLIFrameElement | null>, nonce: string, liveRun: string | null, target: CheckTarget,
) {
  const { t } = useTranslation();
  const touchAllowed = useChatTouchPort((s) => s.touchAllowed);
  const currentSession = useChatSignal((s) => s.sessionId);
  const chatState = useChatSignal((s) => s.state);
  const { nodeId, sessionId, kind, content } = target;
  const available = touchAllowed && nodeId !== undefined && sessionId !== undefined && sessionId === currentSession;
  const artifactKey = `${sessionId}\u0000${nodeId}\u0000${kind}\u0000${content}`;

  const [enabled, setEnabledState] = useState(false);
  const [notice, setNotice] = useState<TouchNotice | null>(null);
  const [seenKey, setSeenKey] = useState(artifactKey);
  if (seenKey !== artifactKey) { // 換了成品：開關關掉
    setSeenKey(artifactKey);
    setEnabledState(false);
    setNotice(null);
  }
  if (enabled && !available) { // 對話變成不開放、成品不是目前的對話：關掉；「剛才那下」的說明也清掉
    setEnabledState(false);
    setNotice((n) => (n === 'refocus' ? null : n));
  }

  const live = useRef({ nonce, liveRun, enabled, available, sessionId, artifactKey, t });
  useEffect(() => { live.current = { nonce, liveRun, enabled, available, sessionId, artifactKey, t }; });

  const batch = useRef<{ parts: TouchBatch; key: string; lastAt: number; timer?: ReturnType<typeof setTimeout> }>(
    { parts: [], key: '', lastAt: 0 });
  const cooldownFrom = useRef(Number.NEGATIVE_INFINITY); // 上一批最後一下的時間（送出或放棄都算）
  const idleSince = useRef<number | null>(null);

  const cancel = useCallback(() => {
    clearTimeout(batch.current.timer);
    batch.current = { parts: [], key: '', lastAt: 0 };
  }, []);

  const flush = useCallback(() => {
    const { parts, key, lastAt } = batch.current;
    batch.current = { parts: [], key: '', lastAt: 0 };
    cooldownFrom.current = lastAt;
    const s = live.current;
    const port = useChatTouchPort.getState();
    const signal = useChatSignal.getState();
    if (parts.length === 0 || !s.enabled || !port.touchAllowed || key !== s.artifactKey || s.sessionId === undefined) return;
    if (signal.sessionId !== s.sessionId || signal.state !== 'idle' || port.inFlight > 0) return;
    if ((useInterjectionStore.getState().bySession[s.sessionId]?.length ?? 0) > 0) return;
    const now = getSystemEpoch();
    if (recentCount(port.sentAt, now) >= MAX_TOUCH_PER_MINUTE) {
      setNotice('too_fast');
      return;
    }
    if (!port.sendFixed?.(s.sessionId, touchSentence(parts, s.t))) return;
    setNotice(null);
    if (recordTouchSent(now) >= TOUCH_STREAK_LIMIT) {
      setEnabledState(false);
      setNotice('streak_off');
    }
  }, []);

  // 待機從什麼時候開始（換對話也重算）；離開待機就取消還沒送的那批
  useEffect(() => {
    if (chatState === 'idle') {
      idleSince.current = getSystemEpoch();
      return;
    }
    idleSince.current = null;
    cancel();
  }, [chatState, currentSession, cancel]);

  // 開關關了、框的文件換了、卸載：不送還沒送的那批（卸載時也會跑這個清理）
  useEffect(() => { if (!enabled) cancel(); }, [enabled, cancel]);
  useEffect(() => cancel, [nonce, cancel]);

  useEffect(() => {
    if (!enabled) return;
    const onVisibility = () => {
      if (document.visibilityState === 'visible') return;
      setEnabledState(false);
      setNotice('hidden_off');
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
  }, [enabled]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const frame = frameRef.current;
      if (!frame || event.source !== frame.contentWindow) return;
      const s = live.current;
      const part = readTouchMessage(event.data, s.nonce);
      if (part === null || s.liveRun === null || !s.enabled || !s.available) return;
      const signal = useChatSignal.getState();
      if (signal.state !== 'idle' || signal.sessionId !== s.sessionId) return;
      const now = getSystemEpoch();
      if (idleSince.current === null || now - idleSince.current < ACTIVATION_WINDOW_MS) return; // 剛回完
      if (now - cooldownFrom.current < ACTIVATION_WINDOW_MS) return; // 一次真人操作最多換一則
      const signals = {
        activationActive: navigator.userActivation?.isActive === true,
        activeIsFrame: document.activeElement === frame,
        focusEnteredCleanly: useChatTouchPort.getState().focusEntry === frame,
        hasFocus: document.hasFocus(),
        visible: document.visibilityState === 'visible',
        parentInputAt: useChatTouchPort.getState().parentInputAt,
        now,
      };
      if (!looksHuman(signals)) {
        if (stuckOnFocusEntry(signals)) setNotice('refocus');
        return;
      }
      setNotice((n) => (n === 'refocus' ? null : n));
      const current = batch.current;
      clearTimeout(current.timer);
      batch.current = {
        parts: addTouch(current.parts, part),
        key: current.parts.length === 0 ? s.artifactKey : current.key,
        lastAt: now,
        timer: setTimeout(flush, TOUCH_MERGE_MS),
      };
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [frameRef, flush]);

  const setEnabled = useCallback((on: boolean) => {
    if (on) markParentInput(); // 按開關本身就是上層的操作
    setNotice(null);
    setEnabledState(on);
  }, []);

  return { available, enabled: enabled && available, setEnabled, notice };
}

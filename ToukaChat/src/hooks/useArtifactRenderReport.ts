/**
 * 預覽框的檢查結果（ADR-0339）：只收自己那個框送來的回報，推出這次的狀態，判斷框有沒有換到別的網址。
 *
 * - 每次框的內容換了（`docKey` 不同）就換一個 nonce 重新組文件；文件用 `srcDoc` 在框掛上前就設好，
 *   不會先多一次 about:blank 的 load。
 * - 換頁：框文件每次執行一開始都送「我在」（不同的 run）。load 的次數比執行次數多，而且
 *   RELOAD_HELLO_WAIT_MS 內沒有新的執行，就是換到了別的網址（成品自己重新載入會有新的執行）。
 *   只在成品已綁到回覆節點時判斷：串流中框的內容換得很快，舊文件的 load 可能晚到。
 * - 有綁到回覆節點的結果記進記憶體，下一次送訊息時附給靈魂（renderCheckResults）。
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  keptUp,
  MAX_FRAME_RUNS,
  newCheckNonce,
  readFrameMessage,
  RELOAD_HELLO_WAIT_MS,
  REPORT_TIMEOUT_MS,
  statusFromProblems,
  type ArtifactCheckKind,
  type ArtifactCheckStatus,
} from '@/lib/artifacts/renderCheck';
import { recordRenderCheck } from '@/lib/artifacts/renderCheckResults';
import { isAvatarNodeId } from '@/lib/avatar/avatarFrame';

export interface CheckTarget {
  /** 來源回覆的節點 id；串流中還沒綁到時沒有，那時不記結果、不判斷換頁。 */
  nodeId?: string;
  kind: ArtifactCheckKind;
  title: string;
  content: string;
  /** 成品屬於哪段對話（ADR-0348 修訂 B1）；不是目前這段的就不送對話狀態。 */
  sessionId?: string;
}

interface Tracking {
  nonce: string;
  loads: number;
  runs: Set<string>;
  latestRun: string;
  reported: boolean; // 這次執行的回報收過了（每次執行只收第一則）
  wait?: ReturnType<typeof setTimeout>;
  timeout?: ReturnType<typeof setTimeout>;
}

const fresh = (nonce: string): Tracking => ({ nonce, loads: 0, runs: new Set(), latestRun: '', reported: false });

export function useArtifactRenderReport(target: CheckTarget, docKey: string, build: (nonce: string) => string) {
  const [doc, setDoc] = useState(() => {
    const nonce = newCheckNonce();
    return { key: docKey, nonce, srcDoc: build(nonce) };
  });
  // null＝檢查中
  const [status, setStatus] = useState<ArtifactCheckStatus | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  // 這次執行說了「我在」、之後的 load 都跟上了（ADR-0348：這時才送對話狀態）；null＝不送
  const [liveRun, setLiveRun] = useState<string | null>(null);
  if (doc.key !== docKey) {
    const nonce = newCheckNonce();
    setDoc({ key: docKey, nonce, srcDoc: build(nonce) });
    setStatus(null);
    setProblems([]);
    setLiveRun(null);
  }

  const frameRef = useRef<HTMLIFrameElement>(null);
  const track = useRef<Tracking>(fresh(doc.nonce));
  const watchNavigation = useRef(target.nodeId !== undefined);
  useEffect(() => { watchNavigation.current = target.nodeId !== undefined; }, [target.nodeId]);

  const waitForReport = useCallback((t: Tracking) => {
    clearTimeout(t.timeout);
    t.timeout = setTimeout(() => {
      if (track.current === t) setStatus((s) => s ?? statusFromProblems(null));
    }, REPORT_TIMEOUT_MS);
  }, []);

  // 框的內容換了：重新計數、重新等回報（在 commit 時同步做，load 不會比它早）
  useLayoutEffect(() => {
    const t = fresh(doc.nonce);
    track.current = t;
    waitForReport(t);
    return () => { clearTimeout(t.wait); clearTimeout(t.timeout); };
  }, [doc.nonce, waitForReport]);

  // 在 commit 時就開始聽，框的「我在」不會比這早到
  useLayoutEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const frame = frameRef.current;
      if (!frame || event.source !== frame.contentWindow) return;
      const t = track.current;
      const message = readFrameMessage(event.data, t.nonce);
      if (!message || t.runs.size > MAX_FRAME_RUNS) return;
      if (message.type === 'hello') {
        if (t.runs.has(message.run)) return;
        t.runs.add(message.run);
        t.latestRun = message.run;
        t.reported = false;
        if (t.runs.size > MAX_FRAME_RUNS) { // 一直送新的「我在」：之後都不理
          clearTimeout(t.timeout);
          clearTimeout(t.wait);
          setProblems([]);
          setStatus(statusFromProblems(null));
          setLiveRun(null);
          return;
        }
        setLiveRun(keptUp(t.loads, t.runs.size) ? message.run : null);
        if (t.runs.size > 1) { // 成品自己重新載入：這次執行重新檢查
          setStatus(null);
          setProblems([]);
          waitForReport(t);
        }
        if (t.wait !== undefined && keptUp(t.loads, t.runs.size)) {
          clearTimeout(t.wait);
          t.wait = undefined;
        }
        return;
      }
      if (message.run !== t.latestRun || t.reported) return;
      t.reported = true;
      clearTimeout(t.timeout);
      setProblems(message.problems);
      setStatus(statusFromProblems(message.problems));
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [waitForReport]);

  const onLoad = useCallback(() => {
    const t = track.current;
    t.loads += 1;
    if (!keptUp(t.loads, t.runs.size)) setLiveRun(null); // 可能換了頁：等新的「我在」才再送（不看 watchNavigation）
    if (!watchNavigation.current || t.runs.size > MAX_FRAME_RUNS || keptUp(t.loads, t.runs.size)) return;
    clearTimeout(t.wait);
    t.wait = setTimeout(() => {
      t.wait = undefined;
      if (track.current !== t || keptUp(t.loads, t.runs.size)) return;
      clearTimeout(t.timeout);
      setProblems([]);
      setStatus('navigated');
    }, RELOAD_HELLO_WAIT_MS);
  }, []);

  const { nodeId, kind, title, content } = target;
  useEffect(() => {
    // 形象的節點是合成的（不是哪一則回覆），結果不記給靈魂（ADR-0351 PR 4）
    if (status === null || nodeId === undefined || isAvatarNodeId(nodeId)) return;
    recordRenderCheck(nodeId, content, { kind, title, status, problems });
  }, [status, problems, nodeId, kind, title, content]);

  return { frameRef, srcDoc: doc.srcDoc, nonce: doc.nonce, liveRun, onLoad, status, problems };
}

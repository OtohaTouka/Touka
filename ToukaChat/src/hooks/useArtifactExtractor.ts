import { useRef, useEffect, useCallback } from 'react';
import { useArtifacts } from './useArtifacts';
import { extractArtifacts, ExtractedArtifact } from '../lib/parsers/artifact-extractor';
import { TreeHistory, getLinearMessages } from '../lib/tree_history';
import { logSSOTError } from '@/lib/error_handler';
import { captureRequestScope, isRequestScopeCurrent, subscribeCredentialScope } from '@/lib/connections';
import { clearRenderChecks } from '@/lib/artifacts/renderCheckResults';

export function useArtifactExtractor(activeSessionId: string, isSending: boolean, history: TreeHistory) {
  const activeStreamingArtifacts = useRef<Map<number, string>>(new Map());
  const scope = useRef(captureRequestScope());
  const mounted = useRef(true);
  // 串流中加的成品記著目前的對話（ADR-0348 修訂 B1）；processStreamChunk 是穩定的 callback，從 ref 讀
  const sessionRef = useRef(activeSessionId);
  useEffect(() => { sessionRef.current = activeSessionId; }, [activeSessionId]);

  useEffect(() => {
    mounted.current = true;
    const invalidate = () => {
      if (!isRequestScopeCurrent(scope.current)) {
        activeStreamingArtifacts.current.clear();
        useArtifacts.getState().clearArtifacts(true);
        clearRenderChecks(); // 換帳號、換後端：預覽結果不帶過去（ADR-0339）
      }
    };
    const unsubscribe = subscribeCredentialScope(invalidate);
    window.addEventListener('touka_connections_updated', invalidate);
    window.addEventListener('storage', invalidate);
    invalidate();
    return () => {
      mounted.current = false;
      unsubscribe();
      window.removeEventListener('touka_connections_updated', invalidate);
      window.removeEventListener('storage', invalidate);
    };
  }, []);

  const processStreamChunk = useCallback((aiText: string) => {
    if (!mounted.current || !isRequestScopeCurrent(scope.current)) return;
    try {
      const { artifacts, addArtifact, updateArtifact, setCurrentArtifact } = useArtifacts.getState();
      if (aiText.length > 0 && (aiText.includes("```") || aiText.includes("<touka_artifact"))) {
        const discovered = extractArtifacts(aiText);
        let lastAid = null;
        discovered.forEach((art, idx) => {
          const known = activeStreamingArtifacts.current.get(idx);
          if (known === undefined) {
            const aid = addArtifact({ ...art, sessionId: sessionRef.current });
            activeStreamingArtifacts.current.set(idx, aid);
            lastAid = aid;
          } else if (artifacts.some((a) => a.id === known)) {
            updateArtifact(known, art.content);
            lastAid = known;
          }
          // 記著的 id 已不在清單（中途重新擷取換掉了）：這則回覆的成品已在新清單裡，不重加、不選失效的 id
        });
        if (lastAid) {
            setCurrentArtifact(lastAid);
        }
      }
    } catch (error) {
      logSSOTError(error, "useArtifactExtractor:processStreamChunk");
    }
  }, []);

  /**
   * 回覆結束：不再用串流中記的 id 加、改或選（重新擷取可能已經換掉清單，那些 id 會失效、畫面變空白）。
   * 只把「這則回覆的最後一個成品」（連節點 id）設成待選，由之後照完整歷史的重新擷取選它。
   */
  const finalizeStream = useCallback((aiText: string, nodeId?: string) => {
    if (!mounted.current || !isRequestScopeCurrent(scope.current)) return;
    activeStreamingArtifacts.current.clear();
    const newest = extractArtifacts(aiText).at(-1);
    if (newest) useArtifacts.getState().selectWhenLoaded({ type: newest.type, content: newest.content, nodeId });
    window.dispatchEvent(new CustomEvent("touka_open_artifacts"));
  }, []);

  // 換對話：上一段對話等著要選的成品作廢；串流中記的 id 也是上一段對話的，不能拿來改這段的成品
  useEffect(() => {
    activeStreamingArtifacts.current.clear();
    useArtifacts.getState().selectWhenLoaded(null);
  }, [activeSessionId]);

  useEffect(() => {
    const { clearArtifacts, loadArtifacts } = useArtifacts.getState();
    if (!isRequestScopeCurrent(scope.current)) return;
    if (!activeSessionId) {
      activeStreamingArtifacts.current.clear();
      clearArtifacts();
      return;
    }
    if (isSending) return;
    // 由舊到新、每個記著來源回覆；去重只在同一則回覆裡（extractArtifacts 已做），
    // 不同回覆的成品一字不差也各留一個。loadArtifacts 整批換掉並決定選哪一個。
    const linear = getLinearMessages(history);
    const allExtracted: (ExtractedArtifact & { nodeId: string; sessionId: string })[] = [];
    linear.forEach(m => {
      if (m.role === 'assistant' && m.content) {
        extractArtifacts(m.content).forEach(art => allExtracted.push({ ...art, nodeId: m.id, sessionId: activeSessionId }));
      }
    });
    loadArtifacts(allExtracted);
  }, [activeSessionId, isSending, history]);

  return { processStreamChunk, finalizeStream };
}

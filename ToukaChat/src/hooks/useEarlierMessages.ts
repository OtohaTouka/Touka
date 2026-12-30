"use client";
/**
 * 家對話剪掉的部分，往上滑時一頁一頁跟後端拿（ADR-0302 修訂）。只有家和以前的家會問。
 * 拿到的只放在這裡的狀態，不進對話；怎麼接在 `lib/chat/earlierMessages.ts`。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { sendToSession } from '@/hooks/useSessionResource';
import {
  addPage, askFrom, displayTree, followTree, openHomeView, type HomeView,
} from '@/lib/chat/earlierMessages';
import { captureRequestScope, isRequestScopeCurrent, subscribeCredentialScope } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';
import type { EarlierMessagesResponse } from '@/lib/types';

/** 離清單頂端幾則以內就拿下一頁。 */
const LOAD_WITHIN = 5;

/** `sessionId` 給空字串＝現在開著的不是家；`live` 是對話目前這條路徑（`history` 算出來的）。 */
export function useEarlierMessages(sessionId: string, history: TreeHistory, live: MessageNode[]) {
  const [view, setView] = useState(() => openHomeView(sessionId, history));
  // 在畫之前就接好（React 會丟掉這一次重畫）：剪掉的那幾則和新內容同一次更新，畫面不會先少一段
  if (view.sessionId !== sessionId) setView(openHomeView(sessionId, history, view));
  else if (sessionId && view.tree !== history) setView(followTree(view, history));

  const { earlier, failed, firstItemIndex } = view;
  const topShown = useRef(Infinity); // 畫面最上面那則的索引，Virtuoso 給的
  const asking = useRef('');
  const before = view.more && !failed ? askFrom(view) : undefined;

  const loadPage = useCallback(async () => {
    const question = `${sessionId}\n${before}`;
    if (!before || asking.current === question) return;
    asking.current = question;
    const scope = captureRequestScope();
    // 換了對話、帳號、後端，或中間剪了不只一次：要問的已經不是這一頁，晚到的結果丟掉
    const settle = (change: (current: HomeView) => HomeView) => {
      if (!isRequestScopeCurrent(scope)) return;
      setView(current => (current.sessionId === sessionId && askFrom(current) === before ? change(current) : current));
    };
    try {
      const response = await sendToSession(sessionId, `earlier-messages?before=${encodeURIComponent(before)}`, { cache: 'no-store' });
      if (!response) return;
      if (!response.ok) throw new Error(`earlier-messages: HTTP ${response.status}`);
      const page = (await response.json()) as EarlierMessagesResponse;
      settle(current => addPage(current, page));
    } catch (error) {
      logSSOTError(error, 'useEarlierMessages');
      settle(current => ({ ...current, failed: true }));
    } finally {
      if (asking.current === question) asking.current = '';
    }
  }, [sessionId, before]);

  // 範圍沒變時 Virtuoso 不會再說一次：拿到一頁、換對話、按了再試之後自己再看一次
  useEffect(() => {
    if (topShown.current - firstItemIndex < LOAD_WITHIN) void loadPage();
  }, [loadPage, firstItemIndex]);

  const onRangeChanged = ({ startIndex }: { startIndex: number }) => {
    topShown.current = startIndex;
    if (startIndex - firstItemIndex < LOAD_WITHIN) void loadPage();
    else if (failed) setView(current => ({ ...current, failed: false })); // 離開頂端就收起來，下次滑上去再試
  };

  useEffect(() => {
    if (!sessionId) return;
    return subscribeCredentialScope(() => setView(current => openHomeView(current.sessionId, current.tree, current)));
  }, [sessionId]);

  const tree = useMemo(() => displayTree({ tree: history, earlier }), [history, earlier]);
  const items = useMemo(
    () => (earlier.length ? [...earlier.map(({ node }) => node), ...live].map(({ id }) => tree.messages[id]) : live),
    [earlier, live, tree],
  );
  return {
    items, tree, firstItemIndex, failed, loaded: view.loaded, onRangeChanged,
    /** 清單第幾則（Virtuoso 給的索引）是較早的哪一則；對話裡的是 undefined。 */
    pastAt: (index: number) => earlier[index - firstItemIndex],
    retry: () => setView(current => ({ ...current, failed: false })),
    scrollKey: sessionId ? `home:${view.scrollKey}` : live.length,
    opened: view.opened,
  };
}

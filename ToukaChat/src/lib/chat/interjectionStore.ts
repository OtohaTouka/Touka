/**
 * ADR-0249 第 4a 段：前端的插話佇列（每個對話一份，只在記憶體）。
 *
 * 由 useInterjectionQueue（打 API）與 StreamRegistryProvider（收 SSE 事件）共用。
 * `local` 表示沒送進伺服器佇列（還沒拿到 stream_id 或被拒），回合結束後當成下一則送出。
 */
import { create } from 'zustand';
import type { TreeHistory } from '@/lib/tree_history';
import type { Interjection } from '@/lib/types';
import { getSystemEpoch } from '@/lib/time_utils';
import { parseDeliveredEvent, parseUndeliveredEvent, parseUndeliveredItems } from './interjections';

export type QueuedInterjection = Interjection & { local?: boolean };

interface InterjectionStoreState {
  bySession: Record<string, QueuedInterjection[]>;
  /** 輸入框開著的那段（useInterjectionComposer 設）：回合結束時由它送出或放回輸入框。 */
  composing: string | null;
  add: (sessionId: string, item: QueuedInterjection) => void;
  remove: (sessionId: string, id: string) => void;
  /** 取出並清空該對話的佇列（回合結束時用）。 */
  take: (sessionId: string) => QueuedInterjection[];
}

export const useInterjectionStore = create<InterjectionStoreState>((set, get) => ({
  bySession: {},
  composing: null,
  add: (sessionId, item) => set(s => ({
    bySession: { ...s.bySession, [sessionId]: [...(s.bySession[sessionId] ?? []), item] },
  })),
  remove: (sessionId, id) => set(s => ({
    bySession: { ...s.bySession, [sessionId]: (s.bySession[sessionId] ?? []).filter(i => i.id !== id) },
  })),
  take: (sessionId) => {
    const items = get().bySession[sessionId] ?? [];
    set(s => ({ bySession: { ...s.bySession, [sessionId]: [] } }));
    return items;
  },
}));

/** 換帳號或換後端時清掉：沒送達的插話會自動送出，留著就變成下一個人說的話（ADR-0357）。 */
export function clearInterjections(): void {
  useInterjectionStore.setState({ bySession: {} });
}

/**
 * 回合結束時沒有人會接手的（那段沒開著）：要記在那一則，關掉網頁才不會不見。佇列照留，回來時可收回或修改。
 * 對話裡記過的不再記：上一輪記過的，和已經送達、加入佇列的回應晚到才又放回來的。
 */
export function unclaimedInterjections(sessionId: string, tree: TreeHistory): Interjection[] {
  const { composing, bySession } = useInterjectionStore.getState();
  if (composing === sessionId) return [];
  const noted = new Set(Object.values(tree.messages).flatMap(node => node.interjections ?? []).map(item => item.id));
  return (bySession[sessionId] ?? []).filter(item => !noted.has(item.id)).map(item => ({ ...item, status: 'undelivered' }));
}

/**
 * 套用一筆插話 SSE 事件，回傳要寫進助理節點的紀錄。delivered：移出佇列；undelivered：這一頁有的標成
 * 未送達（回合結束後送出或放回輸入框），沒有的（重整過、別台裝置送的）沒有人會接手，記在那一則。
 */
export function applyInterjectionEvent(sessionId: string, event: Record<string, unknown>): Interjection[] {
  const store = useInterjectionStore.getState();
  const items = store.bySession[sessionId] ?? [];
  const delivered = parseDeliveredEvent(event);
  if (delivered) {
    const known = items.find(i => i.id === delivered.interjectionId);
    store.remove(sessionId, delivered.interjectionId);
    return [{
      id: delivered.interjectionId,
      text: delivered.text ?? known?.text ?? '',
      created_at: known?.created_at ?? getSystemEpoch() / 1000,
      urgent: delivered.urgent,
      status: 'delivered',
      step: delivered.step,
    }];
  }
  const undelivered = parseUndeliveredEvent(event);
  if (undelivered) {
    useInterjectionStore.setState(s => ({
      bySession: {
        ...s.bySession,
        [sessionId]: items.map(i => (undelivered.includes(i.id) ? { ...i, status: 'undelivered' } : i)),
      },
    }));
    return parseUndeliveredItems(event).filter(left => !items.some(i => i.id === left.id));
  }
  return [];
}

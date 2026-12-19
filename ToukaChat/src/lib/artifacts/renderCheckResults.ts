/**
 * 成品預覽結果只放在記憶體（ADR-0339），下一次送訊息時附上「上一則回覆」的那幾筆。
 *
 * 鍵是回覆節點 id（每則回覆建立時的 UUID，不會跨對話重複）＋成品種類＋內容雜湊；同一個成品再看一次
 * 就覆蓋。重新整理網頁就不見，換帳號、換後端時清掉（ADR-0231）。只記綁到回覆節點的成品：串流中、
 * 內容還沒寫完的預覽不記。
 */
import type { TreeHistory } from '@/lib/tree_history';
import { buildSentReports, type ArtifactRenderReport, type ArtifactRenderReports } from './renderCheck';

/** 最多記幾筆；超過就丟最早記的。 */
const MAX_RECORDED = 200;

const results = new Map<string, ArtifactRenderReport & { nodeId: string }>();

/** FNV-1a 32 位元：只用來分辨同一則回覆裡內容不同的成品，不做安全用途。 */
function contentHash(text: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16);
}

export function recordRenderCheck(nodeId: string, content: string, report: ArtifactRenderReport): void {
  const key = `${nodeId}\u0000${report.kind}\u0000${contentHash(content)}`;
  results.set(key, { ...report, problems: [...report.problems], nodeId });
  if (results.size > MAX_RECORDED) {
    const oldest = results.keys().next().value;
    if (oldest !== undefined) results.delete(oldest);
  }
}

export function clearRenderChecks(): void {
  results.clear();
}

/**
 * 這次新訊息要附的結果：只看它前面那一則 assistant 回覆；那則被停止或出錯（程式可能沒寫完）就不附。
 * 群聊（上一則可能是別的靈魂寫的）、無痕也不附。
 */
export function renderChecksBefore(
  tree: TreeHistory, userMsgId: string, turn: { group: boolean; incognito: boolean },
): ArtifactRenderReports | undefined {
  if (turn.group || turn.incognito) return undefined;
  const replyId = tree.messages[userMsgId]?.parentId;
  const reply = replyId ? tree.messages[replyId] : undefined;
  if (!reply || reply.role !== 'assistant' || reply.generationStopped || reply.generationFailed) return undefined;
  const reports = [...results.values()]
    .filter((r) => r.nodeId === reply.id)
    .map(({ kind, title, status, problems }) => ({ kind, title, status, problems }));
  return buildSentReports(reports);
}

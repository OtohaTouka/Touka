/**
 * 回覆照實際順序排（chat-readability A2）：每一步記下建立時回覆寫到哪裡（textAt），
 * 畫面在那個位置把文字切開、放進那一輪的工具。
 *
 * - 同一個位置的工具照開始的順序排在一起；中間只隔著空白的兩組工具併成一組，空白不顯示。
 * - 位置超出文字的收進文字裡；沒有位置（舊資料）或位置不是整數的放在最後一段文字之後。
 */
import type { ToolStep } from '@/lib/tree_history';

export type ReplyTimelinePart =
  | { kind: 'text'; text: string }
  | { kind: 'tools'; steps: ToolStep[] };

function validPosition(step: ToolStep): boolean {
  return typeof step.textAt === 'number' && Number.isInteger(step.textAt);
}

/** 至少有一步帶著可用的位置，才照順序穿插（全是舊資料就照舊版面）。 */
export function hasTimeline(steps: readonly ToolStep[] | undefined): boolean {
  return Array.isArray(steps) && steps.some(validPosition);
}

export function buildReplyTimeline(content: string, steps: readonly ToolStep[]): ReplyTimelinePart[] {
  const end = content.length;
  const placed = steps
    .map((step, index) => {
      const positioned = validPosition(step);
      const at = positioned ? Math.min(Math.max(step.textAt as number, 0), end) : end;
      return { step, index, at, tail: positioned ? 0 : 1 };
    })
    .sort((a, b) => a.at - b.at || a.tail - b.tail || a.index - b.index);

  const parts: ReplyTimelinePart[] = [];
  const pushText = (text: string) => {
    if (text.trim()) parts.push({ kind: 'text', text });
  };
  let cursor = 0;
  for (const { step, at } of placed) {
    if (at > cursor) {
      pushText(content.slice(cursor, at));
      cursor = at;
    }
    const last = parts[parts.length - 1];
    if (last?.kind === 'tools') last.steps.push(step);
    else parts.push({ kind: 'tools', steps: [step] });
  }
  pushText(content.slice(cursor));
  return parts;
}

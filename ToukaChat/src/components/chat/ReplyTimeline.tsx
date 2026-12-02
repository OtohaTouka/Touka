// src/components/chat/ReplyTimeline.tsx
"use client";

import { Fragment, useMemo, type ReactNode } from 'react';
import type { ToolStep } from '@/lib/tree_history';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { buildReplyTimeline } from '@/lib/chat/replyTimeline';
import { ToolGroupRow } from './ToolGroupRow';

interface ReplyTimelineProps {
  content: string;
  steps: ToolStep[];
  /** 工具編號 → 那一列的灰字（被擋下的原因等）。 */
  notes?: ReadonlyMap<string, readonly TurnNotice[]>;
  /** 一段回覆文字怎麼畫（MessageItem 給 Markdown）。 */
  renderText: (text: string) => ReactNode;
}

/**
 * chat-readability A2：回覆照實際順序畫——每段文字之後接那一輪叫的工具（收成一行），
 * 沒有位置的工具放最後。工具組用第一步的編號當 key：串流中後面的文字變長時，
 * 已經在畫面上的那一組不會被換掉（打開或收起的狀態留著）。
 */
export function ReplyTimeline({ content, steps, notes, renderText }: ReplyTimelineProps) {
  const parts = useMemo(() => buildReplyTimeline(content, steps), [content, steps]);
  return (
    <>
      {parts.map((part, index) =>
        part.kind === 'tools' ? (
          <ToolGroupRow key={`tools:${part.steps[0].id || index}`} steps={part.steps} notes={notes} />
        ) : (
          <Fragment key={`text:${index}`}>{renderText(part.text)}</Fragment>
        ),
      )}
    </>
  );
}

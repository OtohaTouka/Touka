// src/components/chat/TurnNoticeList.tsx
"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ChevronDown, ChevronRight, Info } from 'lucide-react';
import { EnvironmentNotice, readEnvironmentNotice } from '@/components/chat/EnvironmentNotice';
import { OwnNotesLine } from '@/components/chat/OwnNotesLine';
import { RecalledNotice } from '@/components/chat/RecalledNotice';
import { ReviewGrantNotice } from '@/components/chat/ReviewGrantNotice';
import { splitNotices, type TurnNotice } from '@/lib/chat/turnNotices';

interface TurnNoticeListProps {
  notices: TurnNotice[];
  /**
   * 畫面上已經有列的工具編號（chat-readability A2）：同一個工具的灰字併進那一列，這裡不重複列出。
   */
  stepIds?: ReadonlySet<string>;
}

const NO_STEPS: ReadonlySet<string> = new Set();

/**
 * ADR-0322 PR 2b：回覆下方的小提示。chat-readability A2 起分兩塊：
 * - 整回合的警告（工具輪或花費用完、中斷、拒答、幻覺警告等）醒目、一律顯示；
 * - 對不上工具列的單一工具灰字（工具計時、攔截等）可收合：全是例行計時預設收合，有失敗或攔截就打開
 *   （它們沒有工具列可看）；使用者按過就照使用者的。參數照純文字顯示。
 */
export function TurnNoticeList({ notices, stepIds }: TurnNoticeListProps) {
  const { t } = useTranslation();
  // 串流中清單會變長：沒按過就照目前內容決定；按過就照使用者的
  const [chosen, setChosen] = useState<boolean | null>(null);
  const { toolNotes, grants, dividers, recalled, environment, ownNotes, warnings } = splitNotices(notices, stepIds ?? NO_STEPS);
  const told = readEnvironmentNotice(environment[0]); // 一則回覆最多一個
  const open = chosen ?? toolNotes.some(n => n.kind !== 'tool_finished');
  if (!told && toolNotes.length + grants.length + dividers.length + recalled.length + ownNotes.length + warnings.length === 0) return null;
  return (
    <div data-testid="turn-notice-list" className="my-2 flex flex-col gap-1.5 text-xs">
      {dividers.map((notice, index) => (
        <div
          key={index}
          role="separator"
          data-testid="turn-compaction-divider"
          className="flex items-center gap-2 text-muted-foreground"
        >
          <span className="h-px flex-1 bg-border" />
          <span>{t(`chat.turn_notice.${notice.kind}`, notice.params)}</span>
          <span className="h-px flex-1 bg-border" />
        </div>
      ))}
      {told && <EnvironmentNotice {...told} />}
      {recalled.map((notice, index) => <RecalledNotice key={index} notice={notice} />)}
      {warnings.length > 0 && (
        <ul
          data-testid="turn-warning-list"
          className="flex flex-col gap-0.5 rounded-md border border-status-warning/40 bg-status-warning/10 px-3 py-1.5 text-status-warning"
        >
          {warnings.map((notice, index) => (
            <li key={index} className="flex items-start gap-1.5 whitespace-pre-wrap break-words">
              <AlertTriangle className="mt-0.5 w-3.5 h-3.5 shrink-0" />
              <span>{t(`chat.turn_notice.${notice.kind}`, notice.params)}</span>
            </li>
          ))}
        </ul>
      )}
      {grants.map((notice, index) => <ReviewGrantNotice key={index} notice={notice} />)}
      {toolNotes.length > 0 && (
        <div className="text-muted-foreground">
          <button
            type="button"
            onClick={() => setChosen(!open)}
            aria-expanded={open}
            className="flex items-center gap-1 font-bold hover:text-foreground transition-colors"
          >
            <Info className="w-3.5 h-3.5 shrink-0" />
            <span>{t('chat.turn_notice.summary', { count: toolNotes.length })}</span>
            {open ? <ChevronDown className="w-3.5 h-3.5 shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 shrink-0" />}
          </button>
          {open && (
            <ul className="flex flex-col gap-0.5 mt-1 border-l-2 border-border/50 pl-3">
              {toolNotes.map((notice, index) => (
                <li key={index} className="whitespace-pre-wrap break-words">
                  {t(`chat.turn_notice.${notice.kind}`, notice.params)}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <OwnNotesLine notices={ownNotes} />
    </div>
  );
}

// src/components/chat/ToolGroupRow.tsx
"use client";

import { useCallback, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Wrench } from 'lucide-react';
import type { ToolStep } from '@/lib/tree_history';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { waitsAtHelper } from '@/lib/chat/localProgram';
import { ToolStepTracker } from './ToolStepTracker';
import { oldPhotoRef } from './OldPhoto';
import { KeepToolGroupOpenContext, useRunningSubagents } from './RunningSubagentsContext';
import { subagentCallIds } from './SubagentCard';

/** 收成一行時摘要最多列幾個工具名稱。 */
const MAX_SUMMARY_TOOLS = 5;

/** 還在等人：等核准的卡片（還沒決定）、等填寫的表單，或小幫手的視窗；重開結束的（notRun）不算。收起來時照樣露在外面。 */
function waitingForPerson(step: ToolStep): boolean {
  if (waitsAtHelper(step)) return true;
  return (
    step.status === 'awaiting_approval' &&
    step.notRun !== true &&
    (!!step.interaction || (!!step.approval && !step.approval.decision))
  );
}

/** 沒有執行：被擋下（沒有開始事件的失敗結果），或核准卡被拒絕、逾時。 */
function neverRan(step: ToolStep): boolean {
  return step.blocked === true || (step.approval?.decision === 'rejected' || step.approval?.decision === 'timeout');
}

interface GroupCounts {
  failed: number;
  notRun: number;
  unknown: number;
  running: number;
  awaiting: number;
  form: number;
  atHelper: number;
}

/** `subagentBusy`：派出的子代理還在跑（背景派出的那一步早就回成功了，chat-readability A2 PR B）。 */
function countSteps(steps: readonly ToolStep[], subagentBusy: (step: ToolStep) => boolean): GroupCounts {
  const counts: GroupCounts = { failed: 0, notRun: 0, unknown: 0, running: 0, awaiting: 0, form: 0, atHelper: 0 };
  for (const step of steps) {
    if (step.notRun === true) counts.notRun += 1; // 核准卡隨 Touka 重開結束（ADR-0364）
    else if (step.status === 'awaiting_approval') {
      if (step.interaction) counts.form += 1;
      else counts.awaiting += 1;
    } else if (step.resultUnknown === true) counts.unknown += 1;
    else if (waitsAtHelper(step)) counts.atHelper += 1;
    else if (step.status === 'running' || subagentBusy(step)) counts.running += 1;
    else if (neverRan(step)) counts.notRun += 1;
    else if (step.status === 'error') counts.failed += 1;
  }
  return counts;
}

/**
 * chat-readability A2：兩段文字之間那一輪的工具收成一行。有狀況（執行中、失敗、沒有執行、等核准、
 * 等填表）自動打開；使用者按過就照使用者的。收起來時等核准的卡片和表單照樣露在外面。
 */
interface ToolGroupRowProps {
  steps: ToolStep[];
  /** 工具編號 → 那一列的灰字（交給 ToolStepTracker 顯示）。 */
  notes?: ReadonlyMap<string, readonly TurnNotice[]>;
}

export function ToolGroupRow({ steps, notes }: ToolGroupRowProps) {
  const { t } = useTranslation();
  const [chosen, setChosen] = useState<boolean | null>(null);
  const keepOpen = useCallback(() => setChosen(true), []);
  const running = useRunningSubagents();
  const counts = countSteps(steps, step => subagentCallIds(step).some(id => running.some(row => row.call_id === id)));
  const attention = Object.values(counts).some(count => count > 0);
  const open = chosen ?? attention;

  const names = Array.from(new Set(steps.map(step => step.tool)));
  const separator = t('chat.tool_group.separator');
  const tools = names.slice(0, MAX_SUMMARY_TOOLS).join(separator) + (names.length > MAX_SUMMARY_TOOLS ? '…' : '');
  const counted = ([
    ['failed', counts.failed],
    ['not_run', counts.notRun],
    ['unknown', counts.unknown],
    ['running', counts.running],
    ['awaiting', counts.awaiting],
    ['form', counts.form],
    ['at_helper', counts.atHelper],
  ] as const)
    .filter(([, count]) => count > 0)
    .map(([key, count]) => t(`chat.tool_group.note.${key}`, { count }));
  // 靈魂看了以前的照片：沒有先問他，所以收起來也要看得到
  const waiting = open ? [] : steps.filter(step => waitingForPerson(step) || (step.status === 'success' && oldPhotoRef(step)));

  return (
    <div data-testid="tool-group-row" className="my-1 text-xs text-muted-foreground">
      <button
        type="button"
        onClick={() => setChosen(!open)}
        aria-expanded={open}
        className="flex items-center gap-1.5 font-bold hover:text-foreground transition-colors text-left"
      >
        <Wrench className="w-3.5 h-3.5 shrink-0" />
        <span className="min-w-0 break-words">
          {t('chat.tool_group.summary', { count: steps.length, tools })}
          {counted.length > 0 && t('chat.tool_group.notes', { notes: counted.join(separator) })}
        </span>
        {open ? <ChevronDown className="w-3.5 h-3.5 shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 shrink-0" />}
      </button>
      {/* 打開與收起用同一個元件：收起時還在等人的那幾列是同一份（填到一半的表單、倒數都留著） */}
      {(open || waiting.length > 0) && (
        <KeepToolGroupOpenContext.Provider value={keepOpen}>
          <ToolStepTracker steps={open ? steps : waiting} notes={notes} />
        </KeepToolGroupOpenContext.Provider>
      )}
    </div>
  );
}
